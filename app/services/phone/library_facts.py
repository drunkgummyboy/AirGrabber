"""The lengths and ratings of library titles, for the Library page's Length and Rating filters
(`GET /v1/library-page?length=&rating=`, library_page.py; contract docs/companion/2026-12-25-library-filters-contract.md).

- A film's **length**: Plex's own, from the section listing every Plex check already reads (`PlexService.subscribe_lengths`
  → `use_plex`; the file's minutes); a film Plex has no length for (a folder film, an unscanned one) gets TMDB's runtime
  by its TMDB id. A show has no single length.
- A title's **rating**: always TMDB's, by TMDB id, as the title's own page shows it (`vote_average` to one decimal, none
  without votes: app/services/phone/title.py). Never Plex's critic or audience score, so one list never mixes sources.
  A title with no TMDB id has none.

TMDB lookups run at most LOOKUPS at once, in English; a request that filters by length or rating waits up to `wait_s`
for what it needs, any other only starts them and says whether they are all known (`settle`). A title TMDB doesn't know
has nothing for good; a failed lookup is asked again at the next request; an entry older than STALE_DAYS is asked again in
the background while the old one stands. Without a TMDB key nothing is asked (complete).

Kept in `<data>/library-facts.json`: this PC's own cache (no database, no migration, never in a backup, never read by an
older version); lost or damaged it is read again. The log gets counts and exception types only: never a title, id or rating.
"""

from __future__ import annotations

import asyncio
import functools
import json
import logging
import os
import time
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path

from app.models.plex import LibraryKind, PlexTitle
from app.services.tmdb import TMDBClient, TMDBError, TMDBNotFound

log = logging.getLogger(__name__)

ENGLISH = "en-US"
LOOKUPS = 6  # at once
WAIT_S = 8.0  # a request with length or rating waits this long at most
STALE_DAYS = 30
FILE_VERSION = 1
FACTS_FILE = "library-facts.json"  # in the data folder

Title = tuple[LibraryKind, int]
Fact = tuple[int | None, float | None, int]  # (runtime minutes, rating, the day it was asked)


def _key(title: Title) -> str:
    return f"{title[0]}:{title[1]}"


def _today() -> int:
    return int(time.time() // 86_400)


class FactBook:
    def __init__(
        self,
        tmdb: TMDBClient,
        available: Callable[[], bool],
        *,
        path: Path | None = None,
        wait_s: float = WAIT_S,
        today: Callable[[], int] = _today,
    ) -> None:
        """`available`: whether TMDB can be asked (a key is set). `path`: the cache file (None: none kept).
        `today`: the day number (since 1970) an entry is dated with."""
        self._tmdb = tmdb
        self._available = available
        self._wait_s = wait_s
        self._path = path
        self._today = today
        self._facts: dict[Title, Fact] = {}  # TMDB's
        self._plex: dict[str, int] = {}  # Plex's film lengths in minutes, by the title's key
        self._looking: dict[Title, asyncio.Task[None]] = {}
        self._slots = asyncio.Semaphore(LOOKUPS)
        self._load()

    async def aclose(self) -> None:
        """Stop the lookups still on their way and keep what is known."""
        running = list(self._looking.values())
        for task in running:
            task.cancel()
        await asyncio.gather(*running, return_exceptions=True)
        self._save()

    # -- what is known ---------------------------------------------------------------------------

    def use_plex(self, lengths: Mapping[str, int]) -> None:
        """Every Plex film's length in minutes by its key, as the last check read it (nothing: Plex was disconnected)."""
        if dict(lengths) != self._plex:
            self._plex = dict(lengths)
            self._save()

    def length_of(self, title: PlexTitle) -> int | None:
        """A film's length in minutes as far as it is known: Plex's, else TMDB's runtime."""
        if title.kind != "movie":
            return None
        if title.key in self._plex:
            return self._plex[title.key]
        known = self._facts.get(("movie", title.tmdb_id)) if title.tmdb_id is not None else None
        return known[0] if known is not None else None

    def rating_of(self, title: PlexTitle) -> float | None:
        """TMDB's rating of the title as its page shows it (one decimal); None when not known or not rated."""
        known = self._facts.get((title.kind, title.tmdb_id)) if title.tmdb_id is not None else None
        return known[1] if known is not None else None

    def _lacks(self, title: PlexTitle, *, length: bool, rating: bool) -> bool:
        """Whether a fact the request needs of this title is still to be looked up."""
        if title.tmdb_id is None or (title.kind, title.tmdb_id) in self._facts:
            return False
        if rating:
            return True
        return length and title.kind == "movie" and title.key not in self._plex

    async def settle(
        self, titles: Sequence[PlexTitle], *, length: bool, rating: bool, wait: bool
    ) -> bool:
        """Start the TMDB lookups these titles still need (and a refresh of the old ones); with `wait`, give those
        the request needs (`length`, `rating`) up to `wait_s`. Whether every title's facts are known now (always,
        without TMDB to ask)."""
        if not self._available():
            return True
        wanted = list(dict.fromkeys((one.kind, one.tmdb_id) for one in titles if one.tmdb_id is not None))
        today = self._today()
        for title in wanted:
            known = self._facts.get(title)
            stale = known is not None and today - known[2] > STALE_DAYS
            if (known is None or stale) and title not in self._looking:
                task = asyncio.create_task(self._look_up_one(title))
                self._looking[title] = task
                task.add_done_callback(functools.partial(self._looked_up, title))
        if wait:
            needed = [
                self._looking[(one.kind, one.tmdb_id)]
                for one in titles
                if one.tmdb_id is not None
                and self._lacks(one, length=length, rating=rating)
                and (one.kind, one.tmdb_id) in self._looking
            ]
            if needed:
                await asyncio.wait(needed, timeout=self._wait_s)
        return all(title in self._facts for title in wanted)

    def _looked_up(self, title: Title, _task: asyncio.Task[None]) -> None:
        self._looking.pop(title, None)
        if not self._looking:  # a batch is over: what it found is kept
            self._save()

    async def _look_up_one(self, title: Title) -> None:
        kind, tmdb_id = title
        ask = self._tmdb.movie_info if kind == "movie" else self._tmdb.tv_info
        async with self._slots:
            try:
                info = await ask(tmdb_id, language=ENGLISH)
            except TMDBNotFound:
                self._facts[title] = (None, None, self._today())
                return
            except TMDBError as exc:
                log.info("Library facts: nothing from TMDB: %s", type(exc).__name__)
                return
        # What the title's own page shows: its rating only with votes, to one decimal.
        rating = round(info.vote_average, 1) if info.vote_count else None
        runtime = info.runtime if kind == "movie" and info.runtime else None
        self._facts[title] = (runtime, rating, self._today())

    # -- the cache file --------------------------------------------------------------------------

    def _load(self) -> None:
        if self._path is None:
            return
        try:
            raw = json.loads(self._path.read_bytes())
            if not isinstance(raw, dict) or raw.get("version") != FILE_VERSION:
                return
            tmdb, plex = raw.get("tmdb"), raw.get("plex")
            facts: dict[Title, Fact] = {}
            for key, value in (tmdb.items() if isinstance(tmdb, dict) else ()):
                kind, _, number = str(key).partition(":")
                fact = _fact(value)
                if kind in ("movie", "show") and number.isdigit() and fact is not None:
                    facts[(kind, int(number))] = fact  # type: ignore[index]
            lengths = {
                str(key): minutes
                for key, minutes in (plex.items() if isinstance(plex, dict) else ())
                if isinstance(minutes, int) and not isinstance(minutes, bool) and minutes > 0
            }
            self._facts, self._plex = facts, lengths
        except (OSError, ValueError):
            self._facts.clear()
            self._plex.clear()

    def _save(self) -> None:
        if self._path is None:
            return
        body = {
            "version": FILE_VERSION,
            "tmdb": {_key(title): list(fact) for title, fact in self._facts.items()},
            "plex": dict(self._plex),
        }
        try:
            part = self._path.with_name(self._path.name + ".part")
            part.write_text(json.dumps(body), encoding="utf-8")
            os.replace(part, self._path)
        except OSError:
            log.info("Library facts: could not keep the facts file")


def _fact(value: object) -> Fact | None:
    """A stored fact: [runtime or null, rating or null, day]; anything else is nothing."""
    if not isinstance(value, list) or len(value) != 3:
        return None
    runtime, rating, day = value
    if isinstance(day, bool) or not isinstance(day, int):
        return None
    if runtime is not None and (isinstance(runtime, bool) or not isinstance(runtime, int)):
        return None
    if rating is not None and (isinstance(rating, bool) or not isinstance(rating, (int, float))):
        return None
    return (runtime, float(rating) if rating is not None else None, day)
