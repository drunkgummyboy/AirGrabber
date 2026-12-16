"""One search over everything (4.1; docs/companion/2026-12-13-search-contract.md; `/v1/hello` says
`"search_all": true`).

`GET /v1/search?q=<text>`: `library` (what Plex or the folders have: TMDB's hits that are had,
then the library's own titles that hold every word), `films` and `series` (TMDB's, find's items,
without what Settings hides by language or genre) and `people` (TMDB's, for the actor page).
Every film and series is "found" from here on, as `/v1/find`'s: it can be downloaded or followed.
The library group answers when TMDB can't be asked; `message` says why the rest is empty.

The log gets counts only: never the search text or a title.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from typing import Any

from app.models.plex import PlexTitle
from app.i18n import t
from app.models.person import PersonMatch
from app.services.discover_hide import hidden_from
from app.services.discovery import DiscoveryService
from app.services.phone.coming_up import person_gone, safe_poster
from app.services.phone.find import (
    FIND_LIMIT,
    LONGEST,
    SHORTEST,
    PhoneFind,
    key_refused_message,
    no_key_message,
    tmdb_trouble,
)
from app.services.phone.server import Handler, Reply, Request, bad_request
from app.services.profiles import ProfileService
from app.services.search import normalize_text
from app.services.settings import SettingsService

log = logging.getLogger(__name__)

MOST_HAD = 10
MOST_PEOPLE = 6
_KNOWN_FOR = 2


@dataclass(frozen=True, slots=True)
class LibraryTitle:
    """A title the library has, and where from: "plex" or "folders"."""

    title: PlexTitle
    source: str

    @property
    def kind(self) -> str:
        return "movie" if self.title.kind == "movie" else "series"


class PhoneSearchAll:
    def __init__(
        self,
        find: PhoneFind,
        discovery: DiscoveryService,
        settings: SettingsService,
        profiles: ProfileService,
        library_titles: Callable[[], Awaitable[Sequence[LibraryTitle]]],  # Plex's first
    ) -> None:
        self._find = find
        self._discovery = discovery
        self._settings = settings
        self._profiles = profiles
        self._library_titles = library_titles

    def routes(self) -> dict[tuple[str, str], Handler]:
        return {("GET", "/v1/search"): self._search}

    async def _search(self, request: Request) -> Reply:
        problem = person_gone(request.phone, self._profiles)
        if problem is not None:
            return problem
        assert request.phone is not None
        text = request.query.get("q", "").strip()
        if not SHORTEST <= len(text) <= LONGEST:
            return bad_request()
        films, series, people, message = await self._tmdb(text, request.phone.profile_id)
        had = list(await self._library_titles())
        library = [_with_source(one, had) for one in (*films, *series)
                   if one["state"] == "in_library"]
        library += _by_title(text, had, library)
        films = [one for one in films if one["state"] != "in_library"]
        series = [one for one in series if one["state"] != "in_library"]
        log.info(
            "Search: %d in the library, %d films, %d series, %d people",
            len(library[:MOST_HAD]), len(films), len(series), len(people),
        )
        body: dict[str, Any] = {
            "library": library[:MOST_HAD],
            "films": films,
            "series": series,
            "people": [_person(one) for one in people],
        }
        if message:
            body["message"] = message
        return Reply(200, body)

    async def _tmdb(
        self, text: str, person: int
    ) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[PersonMatch], str]:
        """TMDB's films and series as find lists them, and people; why not, when it can't."""
        if not self._discovery.has_tmdb_key:
            return [], [], [], no_key_message()
        films, shows, people = await asyncio.gather(
            self._discovery.search_movies(text, limit=FIND_LIMIT),
            self._discovery.search_shows(text, limit=FIND_LIMIT),
            self._discovery.search_people(text),
            return_exceptions=True,
        )
        if (
            isinstance(films, BaseException)
            or isinstance(shows, BaseException)
            or isinstance(people, BaseException)
        ):
            failures = [one for one in (films, shows, people) if isinstance(one, BaseException)]
            why = tmdb_trouble(failures, route="Search")
            if why == "no_key":
                return [], [], [], no_key_message()
            if why == "key_refused":
                return [], [], [], key_refused_message()
            message = t("TMDB can't be reached just now, so only your library is shown.")
            return [], [], [], message
        hidden = hidden_from(self._settings.current)
        films, shows = films[:FIND_LIMIT], shows[:FIND_LIMIT]
        film_items, series_items = await self._find.items_of(films, shows, person)
        left_out = {("movie", film.id) for film in films if hidden.film(film)}
        left_out |= {("series", show.id) for show in shows if hidden.show(show)}
        keep = [
            [
                one
                for one in items
                if one["state"] == "in_library" or (one["kind"], one["id"]) not in left_out
            ]
            for items in (film_items, series_items)
        ]
        return keep[0], keep[1], people[:MOST_PEOPLE], ""


def _with_source(found: dict[str, Any], had: Sequence[LibraryTitle]) -> dict[str, Any]:
    """A TMDB hit that is had, with where it is (Plex's copy first)."""
    for one in had:
        if one.kind == found["kind"] and one.title.tmdb_id == found["id"]:
            return {**found, "source": one.source, **_keys(one)}
    return {**found, "source": None, "plex_key": None, "folder_key": None}


def _by_title(
    text: str, had: Sequence[LibraryTitle], listed: Sequence[dict[str, Any]]
) -> list[dict[str, Any]]:
    """The library's titles that hold every word of `text` and aren't listed yet, by title."""
    wanted = normalize_text(text).split()
    seen: set[tuple[Any, ...]] = set()
    for one in listed:
        seen.add((one["kind"], one["id"]))
        seen.add((one["kind"], normalize_text(one["title"]), one["year"]))
    found = []
    for stored in had:
        title = stored.title
        name = normalize_text(title.title)
        words = name.split()
        if not wanted or not all(any(w.startswith(part) for w in words) for part in wanted):
            continue
        keys: list[tuple[Any, ...]] = [(stored.kind, name, title.year)]
        if title.tmdb_id is not None:
            keys.append((stored.kind, title.tmdb_id))
        if any(key in seen for key in keys):
            continue
        seen.update(keys)
        found.append({
            "kind": stored.kind,
            "id": title.tmdb_id,
            "title": title.title,
            "year": title.year,
            "poster_url": None,
            "overview": "",
            "state": "in_library",
            "out": True,
            "source": stored.source,
            **_keys(stored),
            "thumb": title.thumb if stored.source == "plex" else None,
        })
    return sorted(found, key=lambda one: (normalize_text(one["title"]), one["year"] or 0))


def _keys(one: LibraryTitle) -> dict[str, str | None]:
    """What opens it: Plex's ratingKey, or the folder title's key (`/v1/library/{key}`)."""
    plex = one.source == "plex"
    return {
        "plex_key": one.title.key if plex else None,
        "folder_key": None if plex else one.title.key,
    }


def _person(person: PersonMatch) -> dict[str, Any]:
    return {
        "id": person.id,
        "name": person.name,
        "department": person.department,
        "photo_url": safe_poster(person.photo_url()),
        "known_for": list(person.known_for[:_KNOWN_FOR]),
    }
