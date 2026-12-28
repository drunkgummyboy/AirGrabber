"""The scene pictures of the calendar's cards: `backdrop_url` on `GET /v1/coming-up`'s episodes (the
show's TMDB backdrop) and films (the film's), and `backdrops_pending`.

One TMDB request per title, kept for the run (and by Discovery for a day). An ask waits at most
`wait_s` for the ones it hasn't got; a lookup not back by then goes on in the background and the
next ask has it. None (no picture, no key, TMDB out of reach) is asked again after RETRY_S. Nothing
here logs.
"""

from __future__ import annotations

import asyncio
import functools
import time
from collections.abc import Awaitable, Callable, Sequence
from typing import Any, Literal

from app.models.domain import TMDB_IMAGE_BASE
from app.services.discovery import DiscoveryService

SIZE = "w780"
WAIT_S = 1.0
RETRY_S = 120.0
AT_ONCE = 8

_Key = tuple[Literal["movie", "show"], int]


def _key_of(item: dict[str, Any]) -> _Key | None:
    """What an item's picture is of; None for a suggestion, or a show TMDB has no id for."""
    if item["kind"] == "movie":
        return "movie", item["id"]
    if item["kind"] == "episode" and item["tmdb_id"] is not None:
        return "show", item["tmdb_id"]
    return None


class Backdrops:
    def __init__(
        self,
        discovery: DiscoveryService,
        *,
        clock: Callable[[], float] = time.monotonic,
        wait_s: float = WAIT_S,
    ) -> None:
        self._discovery = discovery
        self._clock = clock
        self.wait_s = wait_s
        self._found: dict[_Key, tuple[str | None, float]] = {}
        self._lookups: dict[_Key, asyncio.Task[str | None]] = {}
        self._slots = asyncio.Semaphore(AT_ONCE)

    async def add(self, items: Sequence[dict[str, Any]], wait_s: float) -> bool:
        """Give every episode and film item its `backdrop_url` (one it has already stays), waiting
        at most `wait_s`; True when some are null only because they're still being looked up."""
        wanted: list[tuple[dict[str, Any], _Key]] = []
        for item in items:
            if item["kind"] not in ("episode", "movie") or item.get("backdrop_url"):
                continue
            item["backdrop_url"] = None
            key = _key_of(item)
            if key is not None:
                wanted.append((item, key))
        missing = {key: self._lookup(key) for _, key in wanted if self._known(key) is None}
        if missing:
            await asyncio.wait(missing.values(), timeout=wait_s)
        pending = False
        for item, key in wanted:
            known = self._known(key)
            if known is None:
                pending = True
            else:
                item["backdrop_url"] = known[0]
        return pending

    async def warm(self, tv_id: int) -> None:
        """Look a show's picture up ahead of the asks."""
        key: _Key = ("show", tv_id)
        if self._known(key) is None:
            await asyncio.wait([self._lookup(key)])

    async def settle(self) -> None:
        """Wait for the lookups in flight (tests)."""
        while self._lookups:
            await asyncio.gather(*self._lookups.values(), return_exceptions=True)
            await asyncio.sleep(0)  # one that just ended leaves the list now, not never

    def _known(self, key: _Key) -> tuple[str | None] | None:
        """(its address,) when the answer is there and still good, else None."""
        found = self._found.get(key)
        if found is None:
            return None
        url, when = found
        if url is None and self._clock() - when >= RETRY_S:
            return None
        return (url,)

    def _lookup(self, key: _Key) -> asyncio.Task[str | None]:
        task = self._lookups.get(key)
        if task is None:
            task = asyncio.create_task(self._look_up(key), name="coming-up-backdrop")
            self._lookups[key] = task
            task.add_done_callback(functools.partial(self._done, key))
        return task

    def _done(self, key: _Key, task: asyncio.Task[str | None]) -> None:
        if self._lookups.get(key) is task:
            del self._lookups[key]

    async def _look_up(self, key: _Key) -> str | None:
        kind, tmdb_id = key
        async with self._slots:
            look: Callable[[int], Awaitable[str | None]] = (
                self._movie if kind == "movie" else self._show
            )
            try:
                url = await look(tmdb_id)
            except Exception:  # no key, TMDB out of reach: the card goes without
                url = None
        self._found[key] = (url, self._clock())
        return url

    async def _movie(self, movie_id: int) -> str | None:
        return (await self._discovery.movie(movie_id)).backdrop_url(SIZE)

    async def _show(self, tv_id: int) -> str | None:
        path = await self._discovery.tv_backdrop(tv_id)
        return f"{TMDB_IMAGE_BASE}{SIZE}{path}" if path else None
