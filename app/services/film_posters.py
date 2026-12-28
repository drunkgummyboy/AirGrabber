"""A film's poster when it isn't on the watchlist (owner, 2026-12-25).

The download journey and the notices take a film's poster from the watchlist; a film chosen from a
search or a page has none there, so its card had no picture. `FilmPosters` knows a TMDB poster by the
film's TMDB id from what this PC already has: what a search found this run (`learn`), the folder
library's titles (`folder`: TMDB's own poster path, never Plex's), else it asks TMDB by id (`fetch`)
once in the background. `of` never waits: it answers from memory and starts the lookup, so the
poster comes with the next answer; `wait_for` is for a notice, which may wait a few seconds.

Kept in memory only (MOST films; a film nothing was found for is asked again after RETRY_AFTER).
Only a plain TMDB image address is ever given (`safe_poster`). Logs give the error's type only:
never a title, an id or an address. Stdlib and the models only.
"""

from __future__ import annotations

import asyncio
import logging
import re
from collections import OrderedDict
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta

from app.models import Movie
from app.models.domain import TMDB_IMAGE_BASE
from app.services.phone.coming_up import safe_poster

log = logging.getLogger(__name__)

MOST = 500
RETRY_AFTER = timedelta(hours=1)  # nothing found: asked again after this
SIZE = "w342"  # as `Movie.poster_url` and the watchlist's films
_TMDB_PATH = re.compile(r"/[A-Za-z0-9_-]{1,80}\.(?:jpg|jpeg|png|webp)")

Folder = Callable[[int], Awaitable[str | None]]  # the folder library's poster path of a film
Fetch = Callable[[int], Awaitable[Movie]]  # TMDB by id (DiscoveryService.movie)


def _url(path: str | None) -> str | None:
    """TMDB's image address of a poster path; None for anything that isn't one."""
    if not path or _TMDB_PATH.fullmatch(path) is None:
        return None
    return safe_poster(f"{TMDB_IMAGE_BASE}{SIZE}{path}")


class FilmPosters:
    def __init__(
        self,
        *,
        folder: Folder | None = None,
        fetch: Fetch | None = None,
        now: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self._folder = folder
        self._fetch = fetch
        self._now = now
        self._known: OrderedDict[int, str] = OrderedDict()
        self._missed: dict[int, datetime] = {}
        self._running: dict[int, asyncio.Task[None]] = {}

    def learn(self, movie: Movie) -> None:
        """A search or page found this film: its poster is known."""
        url = safe_poster(movie.poster_url(SIZE))
        if url is not None:
            self._keep(movie.id, url)

    def of(self, tmdb_id: int) -> str | None:
        """What is known now, at once. A film not known yet is looked for in the background."""
        url = self._known.get(tmdb_id)
        if url is not None:
            return url
        self._look(tmdb_id)
        return None

    async def wait_for(self, tmdb_id: int, seconds: float) -> str | None:
        """`of`, waiting up to `seconds` for a lookup that is under way (it goes on after)."""
        url = self.of(tmdb_id)
        running = self._running.get(tmdb_id)
        if url is not None or running is None:
            return url
        try:
            async with asyncio.timeout(seconds):
                await asyncio.shield(running)
        except TimeoutError:
            return None
        except Exception as exc:  # the lookup's own trouble is logged there
            log.debug("A film's poster lookup ended badly (%s)", type(exc).__name__)
        return self._known.get(tmdb_id)

    async def idle(self) -> None:
        """Wait until no lookup is running (for tests and quitting)."""
        while self._running:
            await asyncio.gather(*self._running.values(), return_exceptions=True)
            await asyncio.sleep(0)  # one that just ended leaves the list now, not never

    def _keep(self, tmdb_id: int, url: str) -> None:
        self._known.pop(tmdb_id, None)
        self._known[tmdb_id] = url
        self._missed.pop(tmdb_id, None)
        while len(self._known) > MOST:
            self._known.popitem(last=False)

    def _look(self, tmdb_id: int) -> None:
        if tmdb_id in self._running or (self._folder is None and self._fetch is None):
            return
        missed = self._missed.get(tmdb_id)
        if missed is not None and self._now() - missed < RETRY_AFTER:
            return
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:  # asked outside the loop: the next ask will do
            return
        task = loop.create_task(self._find(tmdb_id), name="film-poster")
        self._running[tmdb_id] = task
        task.add_done_callback(lambda _: self._running.pop(tmdb_id, None))

    async def _find(self, tmdb_id: int) -> None:
        url = None
        if self._folder is not None:
            try:
                url = _url(await self._folder(tmdb_id))
            except Exception as exc:
                log.info("A film's poster isn't in the folders (%s)", type(exc).__name__)
        if url is None and self._fetch is not None:
            try:
                url = safe_poster((await self._fetch(tmdb_id)).poster_url(SIZE))
            except Exception as exc:
                log.info("A film's poster couldn't be asked of TMDB (%s)", type(exc).__name__)
        if url is not None:
            self._keep(tmdb_id, url)
        else:
            self._missed[tmdb_id] = self._now()
            while len(self._missed) > MOST:
                del self._missed[next(iter(self._missed))]
