"""The calendar's films: what `GET /v1/coming-up?films=1` adds as `films` (contract
docs/companion/2026-12-13-calendar-films-contract.md; hello's `"calendar_films": true`).

Each sits on the day it comes out digitally. Two kinds, by `source`:

- `watchlist`: the films on the asking phone's person's watchlist whose digital day is asked for,
  with the watchlist shelf's own fields and words (watchlist.py). A film without a known digital
  date isn't on the calendar; the shelf has it.
- `popular`: each week row's (seven days from `from`) most popular new digital releases, TMDB's
  order, at most POPULAR_A_WEEK: without what Settings hides (languages, genres), what is on the
  person's watchlist, and what there is a library that has it. None at all for a person who chose
  "Only my watchlist" (`Settings.calendar_only_watchlist`, set over `/v1/settings`). Offered films
  are kept as found, so the watchlist's ★ and `POST /v1/download` take them.

A week TMDB hasn't answered for within WAIT_S is left out and `films_pending` says so: asking
again a few seconds later has it. Without a TMDB key, or with TMDB out of reach, only the
watchlist's films come. Logs: a failure's kind, never a title or an id.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable, Sequence
from datetime import date, datetime, timedelta
from typing import Any

from app.models import Movie, WatchlistEntry
from app.models.domain import TMDB_IMAGE_BASE
from app.models.plex import PlexFilms
from app.services.discovery import DigitalFilm, DiscoveryService
from app.services.library import LibraryService
from app.services.phone.backdrops import SIZE as BACKDROP_SIZE
from app.services.phone.watchlist import POSTER_SIZE, card_words, entry_fields
from app.services.settings import SettingsService
from app.services.watchlist import WatchlistService, is_out

log = logging.getLogger(__name__)

POPULAR_A_WEEK = 5
MAX_WEEKS = 8  # week rows from `from` that get popular films (the calendar shows at most 5)
WAIT_S = 2.5  # as the shows' TMDB ids (coming_up.LOOKUP_WAIT_S)

# (TMDB id, IMDb id, out) -> {"state": …} and, while downloading, "progress" (coming_up.py's).
FilmState = Callable[[int, str | None, bool], dict[str, Any]]


def week_rows(start: date, end: date) -> list[tuple[date, date]]:
    """The calendar's week rows from `start` to `end` (the last one may be shorter)."""
    rows: list[tuple[date, date]] = []
    first = start
    while first <= end:
        rows.append((first, min(first + timedelta(days=6), end)))
        first += timedelta(weeks=1)
    return rows


class CalendarFilms:
    def __init__(
        self,
        watchlist: WatchlistService,
        discovery: DiscoveryService,
        library: LibraryService,
        settings: SettingsService,
        *,
        offer: Callable[[Sequence[Movie]], None],
        now: Callable[[], datetime] = lambda: datetime.now().astimezone(),
    ) -> None:
        """`offer`: keeps the popular films handed out as found (find.py, suggestions.py).
        `now`: an aware instant whose time zone decides which day "today" is; for tests."""
        self._watchlist = watchlist
        self._discovery = discovery
        self._library = library
        self._settings = settings
        self._offer = offer
        self._now = now
        # A week being read from TMDB, shared by the asks that want it meanwhile.
        self._reading: dict[tuple[int, date, date], asyncio.Task[list[DigitalFilm]]] = {}

    def only_watchlist(self, person: int) -> bool:
        return person in self._settings.current.calendar_only_watchlist

    async def films(
        self, person: int, start: date, end: date, *, plex: PlexFilms, state: FilmState
    ) -> tuple[list[dict[str, Any]], bool]:
        """The person's films from `start` to `end`, by day (the watchlist's first), and whether
        some popular ones are still being read."""
        now = self._now()
        today = now.date()
        entries = await self._watchlist.by_release_of(person)
        library = self._library.has_library
        items = [
            self._listed(entry, day, today, now, library=library, plex=plex, state=state)
            for entry in entries
            if (day := entry.digital_release) is not None and start <= day <= end
        ]
        pending = False
        if not self.only_watchlist(person):
            listed = frozenset(entry.movie_id for entry in entries)

            def leave_out(movie: Movie) -> bool:
                return movie.id in listed or (library and plex.has(movie.id, movie.imdb_id))

            found, pending = await self._popular(person, start, end, leave_out)
            # Asked again here: the list or the library may have changed while a week was read.
            found = [one for one in found if not leave_out(one.movie)]
            self._offer([one.movie for one in found])
            items += [self._new(one, today, state) for one in found]
        items.sort(key=lambda item: item["date"])  # stable: the watchlist's, then TMDB's order
        return items, pending

    def _listed(
        self,
        entry: WatchlistEntry,
        day: date,
        today: date,
        now: datetime,
        *,
        library: bool,
        plex: PlexFilms,
        state: FilmState,
    ) -> dict[str, Any]:
        return {
            "kind": "movie",
            "source": "watchlist",
            **entry_fields(entry, today),
            **card_words(entry, today, now, library=library, films=plex),
            "date": day.isoformat(),
            **state(entry.movie.id, entry.imdb_id or entry.movie.imdb_id, is_out(entry, today)),
        }

    def _new(self, film: DigitalFilm, today: date, state: FilmState) -> dict[str, Any]:
        movie = film.movie
        out = film.digital <= today
        backdrop = movie.backdrop_url(BACKDROP_SIZE)  # TMDB's list has it: nothing to look up
        return {
            "kind": "movie",
            "source": "popular",
            "id": movie.id,
            "title": movie.title,
            "year": movie.release_date.year if movie.release_date is not None else None,
            "poster_url": (
                f"{TMDB_IMAGE_BASE}{POSTER_SIZE}{movie.poster_path}" if movie.poster_path else None
            ),
            "date": film.digital.isoformat(),
            "digital_release": film.digital.isoformat(),
            "theatrical_release": film.cinema.isoformat() if film.cinema else None,
            "out": out,
            **({"backdrop_url": backdrop} if backdrop else {}),
            **state(movie.id, movie.imdb_id, out),
        }

    async def _popular(
        self, person: int, start: date, end: date, leave_out: Callable[[Movie], bool]
    ) -> tuple[list[DigitalFilm], bool]:
        tasks = [
            self._week(person, first, last, leave_out)
            for first, last in week_rows(start, end)[:MAX_WEEKS]
        ]
        if not tasks:
            return [], False
        done, _ = await asyncio.wait(tasks, timeout=WAIT_S)
        found = [film for task in tasks if task in done for film in task.result()]
        return found, len(done) < len(tasks)

    def _week(
        self, person: int, first: date, last: date, leave_out: Callable[[Movie], bool]
    ) -> asyncio.Task[list[DigitalFilm]]:
        key = (person, first, last)
        task = self._reading.get(key)
        if task is None:
            task = asyncio.create_task(self._read(first, last, leave_out), name="calendar-films")
            self._reading[key] = task
            task.add_done_callback(lambda _done: self._reading.pop(key, None))
        return task

    async def _read(
        self, first: date, last: date, leave_out: Callable[[Movie], bool]
    ) -> list[DigitalFilm]:
        try:
            return await self._discovery.popular_digital(
                first, last, count=POPULAR_A_WEEK, leave_out=leave_out
            )
        except Exception as exc:  # no key, TMDB out of reach: the calendar answers without them
            log.info("The calendar's popular films couldn't be read: %s", type(exc).__name__)
            return []

    async def settle(self) -> None:
        """Wait for the weeks being read (tests)."""
        while self._reading:
            await asyncio.gather(*self._reading.values(), return_exceptions=True)
            await asyncio.sleep(0)  # one that just ended leaves the list now, not never
