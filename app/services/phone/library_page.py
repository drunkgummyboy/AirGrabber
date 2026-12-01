"""The window's Library page for the desktop app (contract docs/companion/2026-11-30-old-window-contract.md,
part 2; hello's `"library_page": true`), from the window's own service (app/services/plex_library.py):

- `GET /v1/library-page?shelf=plex|downloaded&kind=show|movie&filter=&sort=&q=`: a shelf's cards as the page
  shows them (`PlexLibraryService.contents` for the device's own person, then `shown_shows` / `shown_films`):
  the shows with their follow, gaps and ended, the films with their quality and Upgrade. Without `shelf`: the main
  one (Plex's first); `kind` defaults to shows, `filter` to all, `sort` to recently added.
- `GET /v1/library-page/continue?shelf=`: the shelf's Continue watching row (Plex's; on Downloaded the device's
  person's places), each with where to go on from.
- `POST /v1/library-page/follow {"shelf", "key"}`: a show card's "+" (`PlexLibraryService.follow`), for the
  device's person.

Any paired device; they need a library (the wiring's `_needs_library`). `thumb` is the Plex server's picture path
(no token in it: the device fetches it with its own Plex token, as the Companion does); `poster_url` a folder
title's TMDB poster. The log gets counts only, never a title or a key.
"""

from __future__ import annotations

import logging
from collections.abc import Sequence
from datetime import datetime
from typing import Any

from app.i18n import N_, t
from app.models.domain import TMDB_IMAGE_BASE
from app.models.plex import PlexContinue, PlexTitle
from app.services.phone.coming_up import person_gone
from app.services.phone.server import Handler, Reply, Request, bad_request, error_reply
from app.services.plex import PlexError, poster_url
from app.services.plex_library import (
    FILM_FILTERS,
    SHOW_FILTERS,
    LibraryFilter,
    LibraryKindTab,
    LibraryShow,
    LibrarySort,
    PlexLibraryService,
    Shelf,
    can_upgrade,
    continue_line,
    film_line,
    gaps_text,
    library_counts,
    show_line,
    shown_films,
    shown_shows,
)
from app.services.profiles import ProfileService

log = logging.getLogger(__name__)

SHELVES: tuple[Shelf, ...] = ("plex", "downloaded")
QUERY_LONGEST = 200
GONE_TEXT = N_("That show isn't in your library any more, so refresh the Library.")


def _when(moment: datetime | None) -> str | None:
    return moment.astimezone().isoformat(timespec="seconds") if moment is not None else None


def _pictures(title: PlexTitle) -> dict[str, str | None]:
    """Plex's picture path (`thumb`) or a folder title's TMDB poster (`poster_url`)."""
    url = poster_url(title)
    if url is not None and url.startswith(TMDB_IMAGE_BASE):
        return {"thumb": None, "poster_url": url}
    return {"thumb": title.thumb or None, "poster_url": None}


def _title(title: PlexTitle) -> dict[str, Any]:
    return {
        "key": title.key,
        "title": title.title,
        "year": title.year,
        **_pictures(title),
        "tmdb_id": title.tmdb_id,
        "imdb_id": title.imdb_id,
        "added_at": _when(title.added_at),
    }


def show_card(card: LibraryShow) -> dict[str, Any]:
    title = card.title
    return {
        **_title(title),
        "line": show_line(title),  # "3 seasons · 34 episodes"
        "seasons": title.seasons,
        "episodes": title.episodes,
        "gaps": card.gaps,
        "gaps_text": gaps_text(card.gaps),  # "2 gaps", "" for none
        "following": card.following,
        "ended": card.ended,
        "show_id": title.show_id,  # TVMaze's
    }


def film_card(title: PlexTitle) -> dict[str, Any]:
    return {
        **_title(title),
        "line": film_line(title),  # the year
        "resolution": title.resolution,
        "can_upgrade": can_upgrade(title),  # "⬆ Upgrade" (Library's Upgrade: /v1/releases kind upgrade)
    }


def continue_card(item: PlexContinue) -> dict[str, Any]:
    video = item.video
    duration = video.duration_ms
    return {
        "kind": item.title.kind,
        **_title(item.title),
        "line": continue_line(item),  # "S02E03 · Title", a film's year
        "video": {
            "key": video.key,
            "season": video.season,
            "episode": video.episode,
            "title": video.title,
            "view_offset_ms": video.view_offset_ms,  # where to go on from
            "duration_ms": duration,
        },
        "progress": (
            round(min(max(video.view_offset_ms / duration, 0.0), 1.0), 3) if duration > 0 else None
        ),
    }


class PhoneLibraryPage:
    def __init__(self, library: PlexLibraryService, profiles: ProfileService) -> None:
        self._library = library
        self._profiles = profiles

    def routes(self) -> dict[tuple[str, str], Handler]:
        return {
            ("GET", "/v1/library-page"): self._page,
            ("GET", "/v1/library-page/continue"): self._continue,
            ("POST", "/v1/library-page/follow"): self._follow,
        }

    @staticmethod
    def _shelf(raw: object) -> tuple[bool, Shelf | None]:
        """(readable, the shelf asked for; None: the main one)."""
        if raw is None or raw == "":
            return True, None
        for shelf in SHELVES:
            if raw == shelf:
                return True, shelf
        return False, None

    async def _page(self, request: Request) -> Reply:
        problem = person_gone(request.phone, self._profiles)
        if problem is not None:
            return problem
        assert request.phone is not None
        query = request.query
        readable, shelf = self._shelf(query.get("shelf"))
        try:
            kind = LibraryKindTab(query.get("kind") or LibraryKindTab.SHOWS)
            chosen = LibraryFilter(query.get("filter") or LibraryFilter.ALL)
            sort = LibrarySort(query.get("sort") or LibrarySort.ADDED)
        except ValueError:
            return bad_request()
        text = query.get("q", "")
        allowed = SHOW_FILTERS if kind is LibraryKindTab.SHOWS else FILM_FILTERS
        if not readable or chosen not in allowed or len(text) > QUERY_LONGEST:
            return bad_request()
        shelves = self._library.shelves()
        contents = await self._library.contents(profile_id=request.phone.profile_id, shelf=shelf)
        shows, films = library_counts(contents)
        if kind is LibraryKindTab.SHOWS:
            items = [show_card(card) for card in shown_shows(contents.shows, chosen, sort, text)]
        else:
            items = [film_card(title) for title in shown_films(contents.films, chosen, sort, text)]
        log.info("Library page: %d cards", len(items))
        return Reply(
            200,
            {
                "shelves": list(shelves),
                "shelf": shelf if shelf is not None else (shelves[0] if shelves else None),
                "checked_at": _when(contents.checked_at),
                "counts": {"shows": shows, "films": films},
                "items": items,
            },
        )

    async def _continue(self, request: Request) -> Reply:
        problem = person_gone(request.phone, self._profiles)
        if problem is not None:
            return problem
        assert request.phone is not None
        readable, shelf = self._shelf(request.query.get("shelf"))
        if not readable:
            return bad_request()
        try:
            items: Sequence[PlexContinue] = await self._library.continue_watching(
                shelf, profile_id=request.phone.profile_id
            )
        except PlexError as exc:  # the window hides the row then (one quiet line)
            log.info("Library page: Continue watching didn't read (%s)", type(exc).__name__)
            items = []
        return Reply(200, {"items": [continue_card(item) for item in items]})

    async def _follow(self, request: Request) -> Reply:
        problem = person_gone(request.phone, self._profiles)
        if problem is not None:
            return problem
        assert request.phone is not None
        body = request.body
        (readable, shelf), key = self._shelf(body.get("shelf")), body.get("key")
        if not readable or not isinstance(key, str) or not key:
            return bad_request()
        person = request.phone.profile_id
        contents = await self._library.contents(profile_id=person, shelf=shelf)
        card = next((one for one in contents.shows if one.title.key == key), None)
        if card is None:
            return error_reply(404, "no_longer_there", t(GONE_TEXT))
        following = card.following or await self._library.follow(card.title, profile_id=person)
        log.info("Library page: a show %s", "followed" if following else "not followed")
        return Reply(200, {"following": following})
