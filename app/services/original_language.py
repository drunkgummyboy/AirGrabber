"""A film's or show's original language (TMDB's `original_language`; owner 2026-12-29 "Yes, play English":
a film made in another language keeps its own sound). Asked for at most once, remembered in memory for the
run, and never worth a wait: `get` gives up after `limit_s` and says unknown (a failure is not asked again
for FAILED_FOR_S). "cn" (TMDB's Cantonese) is "zh". A show's TVMaze record goes through its IMDb id
(`find_tv`). Logs give the failure's type only, never an id or a title.
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Callable, Iterable
from typing import Protocol

from app.language_codes import base_language
from app.models import MediaType
from app.models.domain import Show, TitleInfo
from app.models.downloads import DownloadEntry

log = logging.getLogger(__name__)

LIMIT_S = 1.5  # what Play may wait for it
FAILED_FOR_S = 10 * 60  # a title TMDB didn't answer for is left alone this long
_ALIASES = {"cn": "zh"}


class TmdbLike(Protocol):
    async def movie_info(self, movie_id: int, *, language: str | None = None) -> TitleInfo: ...

    async def tv_info(self, tv_id: int, *, language: str | None = None) -> TitleInfo: ...

    async def find_tv(self, imdb_id: str) -> int | None: ...


class OriginalLanguages:
    def __init__(
        self,
        tmdb: TmdbLike,
        *,
        clock: Callable[[], float] = time.monotonic,
        limit_s: float = LIMIT_S,
    ) -> None:
        self._tmdb = tmdb
        self._clock = clock
        self._limit_s = limit_s
        self._known: dict[tuple[MediaType, int], str | None] = {}
        self._failed: dict[tuple[MediaType, int], float] = {}
        self._tv_ids: dict[str, int | None] = {}

    def known(self, kind: MediaType, tmdb_id: int) -> str | None:
        """What is known already ("ko"), without asking; None: unknown."""
        return self._known.get((kind, tmdb_id)) or None

    async def get(self, kind: MediaType, tmdb_id: int) -> str | None:
        """`known`, else TMDB's answer within the limit; None when it doesn't say in time."""
        key = (kind, tmdb_id)
        if key in self._known:
            return self._known[key] or None
        failed = self._failed.get(key)
        if failed is not None and self._clock() - failed < FAILED_FOR_S:
            return None
        try:
            ask = self._tmdb.movie_info(tmdb_id) if kind is MediaType.MOVIE else self._tmdb.tv_info(tmdb_id)
            info = await asyncio.wait_for(ask, self._limit_s)
        except Exception as exc:  # noqa: BLE001 - never Play's problem
            self._failed[key] = self._clock()
            log.info("A title's original language wasn't read (%s)", type(exc).__name__)
            return None
        language = base_language(info.original_language)
        language = _ALIASES.get(language, language)
        self._known[key] = language
        return language or None

    def known_show(self, show: Show) -> str | None:
        tmdb_id = self._tv_ids.get(show.imdb_id or "")
        return None if tmdb_id is None else self.known(MediaType.TV, tmdb_id)

    def for_entry(self, entry: DownloadEntry) -> str | None:
        """The original language of what a download is for, as far as it is known now."""
        record = entry.record
        if record.media_type is MediaType.MOVIE:
            return self.known(MediaType.MOVIE, record.media_id)
        return self.known_show(entry.show) if entry.show is not None else None

    async def load(self, entries: Iterable[DownloadEntry]) -> None:
        """Ask for the entries' titles (each at most once, each within the limit; never raises)."""
        for entry in entries:
            record = entry.record
            if record.media_type is MediaType.MOVIE:
                await self.get(MediaType.MOVIE, record.media_id)
            elif entry.show is not None:
                await self.of_show(entry.show)

    async def of_show(self, show: Show) -> str | None:
        """A TVMaze show's original language; None without an IMDb id or an answer."""
        imdb = show.imdb_id or ""
        if not imdb:
            return None
        if imdb not in self._tv_ids:
            try:
                self._tv_ids[imdb] = await asyncio.wait_for(self._tmdb.find_tv(imdb), self._limit_s)
            except Exception as exc:  # noqa: BLE001
                log.info("A show's TMDB id wasn't read (%s)", type(exc).__name__)
                return None
        tmdb_id = self._tv_ids[imdb]
        return None if tmdb_id is None else await self.get(MediaType.TV, tmdb_id)
