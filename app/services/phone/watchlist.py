"""The film watchlist in the app (docs/companion/2026-11-30-watchlist-contract.md; `/v1/hello` says
`"watchlist": true`): the device's own person's list as the PC's Movies page has it (by release),
adding a film found by `/v1/find` this run, taking one off, and its "Download when it's out"
switch (app/services/watchlist.py's WatchlistService, as the PC changes them).

Every paired device, for its own person (`PairedPhone.profile_id`), as following a show is; a
person who was removed gets `person_gone`. A film that wasn't found this run can't be added
(410 `no_longer_there`: search again). Logs: counts and the device's id, never a title.

Each film also carries the window's own card words (added 2026-11-30, hello's `watchlist_words`;
app/services/watchlist_words.py, the window's functions): `status_text` and its shorter forms
`status_short`, `tone`, `bottom` (the card's main button), the "not yet" button's `date_icon`,
`date_text` (its forms) and `date_tip`, and `downloaded_line` (a downloaded film says "Downloaded
17 Nov" under its title: only with a library, and not when the cover has the library mark), with
the dates they come from (`digital_release`, `theatrical_release`, `downloaded_at`, `last_try`).
"""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable
from datetime import date, datetime
from typing import Any

from app.i18n import N_, t
from app.models import WatchlistEntry
from app.models.plex import PlexFilms
from app.models.domain import TMDB_IMAGE_BASE
from app.services.approvals import Ask, Subject
from app.services.phone.asking import AskRule
from app.services.phone.coming_up import person_gone
from app.services.phone.find import PhoneFind, search_again
from app.models.rights import Allow
from app.services.phone.server import (
    Handler,
    Reply,
    Request,
    auto_download_for,
    bad_request,
    error_reply,
    not_allowed,
)
from app.services.profiles import ProfileService
from app.services.watchlist import WatchlistService, available_on
from app.services.watchlist_words import downloaded_line, watch_status

log = logging.getLogger(__name__)

GONE_TEXT = N_("That isn't on your list any more, so refresh the list.")

POSTER_SIZE = "w342"


def _iso(moment: datetime | None) -> str | None:
    return moment.astimezone().isoformat(timespec="seconds") if moment is not None else None


def _day(day: date | None) -> str | None:
    return day.isoformat() if day is not None else None


def card_words(
    entry: WatchlistEntry, today: date, now: datetime, *, library: bool, films: PlexFilms
) -> dict[str, Any]:
    """The window's card words for a film (watch_status, downloaded_line) and their dates."""
    status = watch_status(entry, today, now)
    later = status.bottom == "later"
    marked = library and films.has(entry.movie.id, entry.imdb_id or entry.movie.imdb_id)
    return {
        "status_text": status.text,
        "status_short": list(status.short),
        "tone": status.tone,
        "bottom": status.bottom,
        "date_icon": status.icon if later else None,
        "date_text": list(status.texts) if later else None,
        "date_tip": status.tip if later else None,
        "downloaded_line": downloaded_line(library=library, marked=marked),
        "digital_release": _day(entry.digital_release),
        "theatrical_release": _day(entry.theatrical_release),
        "downloaded_at": _iso(entry.downloaded_at),
        "last_try": _iso(entry.last_try),
    }


def entry_fields(entry: WatchlistEntry, today: date) -> dict[str, Any]:
    movie = entry.movie
    out_on = available_on(entry)
    return {
        "id": movie.id,
        "title": movie.title,
        "year": movie.release_date.year if movie.release_date is not None else None,
        "poster_url": (
            f"{TMDB_IMAGE_BASE}{POSTER_SIZE}{movie.poster_path}" if movie.poster_path else None
        ),
        "auto_download": entry.auto_download,
        "available_on": out_on.isoformat() if out_on is not None else None,
        "out": out_on is not None and out_on <= today,
        "downloaded": entry.downloaded,
        "gave_up": entry.gave_up,
        "tries": entry.tries,
        "added_at": entry.added_at.astimezone().isoformat(timespec="seconds"),
    }


class PhoneWatchlist:
    def __init__(
        self,
        watchlist: WatchlistService,
        find: PhoneFind,
        profiles: ProfileService,
        *,
        today: Callable[[], date] | None = None,
        now: Callable[[], datetime] | None = None,
        has_library: Callable[[], bool] = lambda: False,
        films: Callable[[], Awaitable[PlexFilms]] | None = None,
    ) -> None:
        """`today`, `now`: for tests. `has_library`: there is a library (Plex or the folders);
        `films`: what it has (LibraryService.plex_films: the cover's library mark)."""
        self._watchlist = watchlist
        self._find = find
        self._profiles = profiles
        self._today = today or (lambda: datetime.now().astimezone().date())
        self._now = now or (lambda: datetime.now().astimezone())
        self._has_library = has_library
        self._films = films

    def routes(self) -> dict[tuple[str, str], Handler]:
        return {
            ("GET", "/v1/watchlist"): self._list,
            ("POST", "/v1/watchlist"): self._add,
            ("PATCH", "/v1/watchlist/{id}"): self._switch,
            ("DELETE", "/v1/watchlist/{id}"): self._remove,
        }

    async def _page(self, person: int) -> Reply:
        today, now = self._today(), self._now()
        entries = await self._watchlist.by_release_of(person)
        library = self._has_library()
        films = await self._films() if library and self._films is not None else PlexFilms()
        return Reply(
            200,
            {
                "films": [
                    {
                        **entry_fields(entry, today),
                        **card_words(entry, today, now, library=library, films=films),
                    }
                    for entry in entries
                ]
            },
        )

    def _person(self, request: Request) -> int | Reply:
        problem = person_gone(request.phone, self._profiles)
        if problem is not None:
            return problem
        assert request.phone is not None
        return request.phone.profile_id

    def _id(self, value: object) -> int | None:
        if isinstance(value, int) and not isinstance(value, bool) and value > 0:
            return value
        if isinstance(value, str) and value.isascii() and value.isdigit() and len(value) <= 9:
            return int(value) or None
        return None

    async def _list(self, request: Request) -> Reply:
        person = self._person(request)
        if isinstance(person, Reply):
            return person
        return await self._page(person)

    async def _add(self, request: Request) -> Reply:
        person = self._person(request)
        if isinstance(person, Reply):
            return person
        movie_id = self._id(request.body.get("id"))
        if movie_id is None:
            return bad_request()
        found = await self._find.film(movie_id)
        if found is None:
            return search_again()
        if isinstance(found, Reply):
            return found
        await self._watchlist.add(
            found.movie, profile_id=person, auto_download=auto_download_for(request)
        )
        log.info("A device added a film to its person's watchlist")
        return await self._page(person)

    def asks(self) -> dict[tuple[str, str], AskRule]:
        return {("PATCH", "/v1/watchlist/{id}"): AskRule("download", self._ask_switch)}

    async def _ask_switch(self, request: Request) -> Ask | Reply | None:
        """Turning "Download when it's out" on is asked for, once."""
        person = self._person(request)
        if isinstance(person, Reply):
            return person
        movie_id = self._id(request.query.get("id"))
        on = request.body.get("auto_download")
        if movie_id is None or not isinstance(on, bool):
            return bad_request()
        if not on:
            return None
        entries = await self._watchlist.by_release_of(person)
        entry = next((one for one in entries if one.movie_id == movie_id), None)
        if entry is None:
            return error_reply(410, "no_longer_there", t(GONE_TEXT))
        if entry.auto_download:
            return None
        label = t("Download {title} when it's out", title=entry.movie.title)
        subject = Subject(media="movie", tmdb_id=movie_id)
        return Ask(f"switch:movie:{movie_id}", "auto_download", label, subject)

    async def _switch(self, request: Request) -> Reply:
        person = self._person(request)
        if isinstance(person, Reply):
            return person
        movie_id = self._id(request.query.get("id"))
        on = request.body.get("auto_download")
        if movie_id is None or not isinstance(on, bool):
            return bad_request()
        if on and request.allowed.download is not Allow.YES:
            return not_allowed()  # "Download when it's out" goes by the Download right
        await self._watchlist.set_auto_download(movie_id, on, profile_id=person)
        return await self._page(person)

    async def _remove(self, request: Request) -> Reply:
        person = self._person(request)
        if isinstance(person, Reply):
            return person
        movie_id = self._id(request.query.get("id"))
        if movie_id is None:
            return bad_request()
        await self._watchlist.remove(movie_id, profile_id=person)
        log.info("A device took a film off its person's watchlist")
        return await self._page(person)
