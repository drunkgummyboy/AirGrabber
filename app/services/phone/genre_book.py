"""The genres of library titles, for the Library page's genre filter (`GET /v1/library-page?genre=`,
library_page.py), as English names the way `/v1/suggestions` has them (`split_genres`).

A Plex title's come from Plex: the `Genre` tags of the section listing the Plex check already reads
(`PlexService.subscribe_genres` → `use_plex`; a library in another language has its tags in that language).
A folder-only title's (and a Plex title the last check didn't tag at all: not yet checked) come from TMDB,
by its TMDB id (`movie_info` / `tv_info`, English). TMDB lookups run at most LOOKUPS at once; a request that
needs them waits up to `wait_s`, a late one is kept for the next answer and a failed one asked again then.
A title TMDB doesn't know has no genres for good; without a TMDB key nothing is asked.

Both are kept in `<data>/genres.json`: this PC's own cache (no database, no migration, never in a backup, never
read by an older version); lost or damaged it is read again. The log gets kinds and counts only: never a
title, a TMDB id or a genre.
"""

from __future__ import annotations

import asyncio
import functools
import json
import logging
import os
from collections.abc import Callable, Iterable, Mapping, Sequence
from pathlib import Path

from app.models.plex import LibraryKind, PlexTitle
from app.services.phone.suggestions import split_genres
from app.services.tmdb import TMDBClient, TMDBError, TMDBNotFound

log = logging.getLogger(__name__)

ENGLISH = "en-US"  # the phone joins genres by their English names
LOOKUPS = 6  # at once
WAIT_S = 8.0  # a request with a genre waits this long at most
FILE_VERSION = 1
GENRES_FILE = "genres.json"  # in the data folder

Title = tuple[LibraryKind, int]


def _tmdb_key(title: Title) -> str:
    return f"{title[0]}:{title[1]}"


def _names(raw: object) -> tuple[str, ...]:
    """A stored list of names; anything else is none."""
    if not isinstance(raw, list):
        return ()
    return tuple(one for one in raw if isinstance(one, str) and one)


class GenreBook:
    def __init__(
        self,
        tmdb: TMDBClient,
        available: Callable[[], bool],
        *,
        path: Path | None = None,
        wait_s: float = WAIT_S,
    ) -> None:
        """`available`: whether TMDB can be asked (a key is set); False: nothing is looked up.
        `path`: the cache file (None: none kept)."""
        self._tmdb = tmdb
        self._available = available
        self._wait_s = wait_s
        self._path = path
        self._genres: dict[Title, tuple[str, ...]] = {}  # TMDB's
        self._plex: dict[str, tuple[str, ...]] = {}  # Plex's, by the title's key
        self._looking: dict[Title, asyncio.Task[None]] = {}
        self._slots = asyncio.Semaphore(LOOKUPS)
        self._load()

    async def aclose(self) -> None:
        """Stop the lookups still on their way."""
        running = list(self._looking.values())
        for task in running:
            task.cancel()
        await asyncio.gather(*running, return_exceptions=True)
        self._save()

    # -- what is known ---------------------------------------------------------------------------

    def use_plex(self, tags: Mapping[str, tuple[str, ...]]) -> None:
        """Plex's genre tags of every title it has, by key (what the last check read; nothing:
        Plex was disconnected)."""
        mapped = {key: tuple(split_genres(names)) for key, names in tags.items()}
        if mapped != self._plex:
            self._plex = mapped
            self._save()

    def of(self, title: PlexTitle) -> tuple[str, ...]:
        """The title's genres as far as they are known."""
        if title.key in self._plex:
            return self._plex[title.key]
        if title.tmdb_id is None:
            return ()
        return self._genres.get((title.kind, title.tmdb_id), ())

    def known(self, kind: LibraryKind, tmdb_id: int | None, plex_key: str | None = None) -> tuple[str, ...]:
        """The genres of a title known by its kind and TMDB id (and its Plex key, whose tags come first), as far as
        they are known; never asks anybody (a card's, card_details.py)."""
        if plex_key is not None and plex_key in self._plex:
            return self._plex[plex_key]
        return self._genres.get((kind, tmdb_id), ()) if tmdb_id is not None else ()

    def ask(self, titles: Iterable[tuple[LibraryKind, int, str | None]]) -> None:
        """Start the TMDB lookups these (kind, TMDB id, Plex key) still need; never waits. A title Plex has tags
        for needs none, and without a key nothing is asked."""
        if not self._available():
            return
        for kind, tmdb_id, plex_key in titles:
            title = (kind, tmdb_id)
            if (plex_key is not None and plex_key in self._plex) or title in self._genres:
                continue
            if title not in self._looking:
                task = asyncio.create_task(self._look_up_one(title))
                self._looking[title] = task
                task.add_done_callback(functools.partial(self._looked_up, title))

    def _asked_of_tmdb(self, title: PlexTitle) -> Title | None:
        """The TMDB lookup this title still needs, if any: one Plex has tags for needs none."""
        if title.key in self._plex or title.tmdb_id is None:
            return None
        return (title.kind, title.tmdb_id)

    async def settle(self, titles: Sequence[PlexTitle], *, wait: bool) -> bool:
        """Start the TMDB lookups these titles still need; with `wait`, give them up to `wait_s`.
        Whether every title's genres are known now (always, without TMDB to ask)."""
        wanted = list(dict.fromkeys(one for t in titles if (one := self._asked_of_tmdb(t))))
        if not self._available():
            return True
        for title in wanted:
            if title not in self._genres and title not in self._looking:
                task = asyncio.create_task(self._look_up_one(title))
                self._looking[title] = task
                task.add_done_callback(functools.partial(self._looked_up, title))
        waiting = [self._looking[title] for title in wanted if title in self._looking]
        if waiting and wait:
            await asyncio.wait(waiting, timeout=self._wait_s)
        return all(title in self._genres for title in wanted)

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
                self._genres[title] = ()
                return
            except TMDBError as exc:
                log.info("Genre book: no genres from TMDB: %s", type(exc).__name__)
                return
        self._genres[title] = tuple(split_genres(info.genres))

    # -- the cache file --------------------------------------------------------------------------

    def _load(self) -> None:
        if self._path is None:
            return
        try:
            raw = json.loads(self._path.read_bytes())
            if not isinstance(raw, dict) or raw.get("version") != FILE_VERSION:
                return
            tmdb, plex = raw.get("tmdb"), raw.get("plex")
            for key, names in (tmdb.items() if isinstance(tmdb, dict) else ()):
                kind, _, number = str(key).partition(":")
                if kind in ("movie", "show") and number.isdigit():
                    self._genres[(kind, int(number))] = _names(names)  # type: ignore[index]
            for key, names in (plex.items() if isinstance(plex, dict) else ()):
                self._plex[str(key)] = _names(names)
        except (OSError, ValueError):
            self._genres.clear()
            self._plex.clear()

    def _save(self) -> None:
        if self._path is None:
            return
        body = {
            "version": FILE_VERSION,
            "tmdb": {_tmdb_key(title): list(names) for title, names in self._genres.items()},
            "plex": {key: list(names) for key, names in self._plex.items()},
        }
        try:
            part = self._path.with_name(self._path.name + ".part")
            part.write_text(json.dumps(body), encoding="utf-8")
            os.replace(part, self._path)
        except OSError:
            log.info("Genre book: could not keep the genres file")


def distinct(names: Iterable[str]) -> list[str]:
    """These names A-Z, each once (without regard to case)."""
    found: dict[str, str] = {}
    for name in names:
        found.setdefault(name.casefold(), name)
    return sorted(found.values(), key=str.casefold)
