"""Downloading a grab again without a window: the stuck-download swaps and the magnets caught holding
a program, on the server (`main.py --server`, app/server_mode.py; the window does both its own
way, MainWindow's `_swap` and `_on_program_caught`).

`DownloadAgain.entry` queues what a grab was for once more, as the window's "Download again… ⬇
Auto" does: an episode (or its season's pack) by its show, season and number, a film by its TMDB id
(its request made at its turn, as a film kept across a restart is), `again` (also when it was
grabbed before) and with the releases fetched for it so far left out (`avoid`).

`StuckSwaps` hears every Downloads overview (DownloadStatusService) and swaps what `StuckWatch`
says has stopped moving (Settings › Automatic's `stuck_swap_hours`): the task out of the torrent
program, then `DownloadAgain.entry`; a notice (`stuck_swapped`, the title) says so. A title already
fetched GIVE_UP_AFTER times this week (`Avoided.tried_enough`) is not swapped again: its task stays in the
program and a notice (`stuck_given_up`, the title) tells the person. Logs give the grab's id only,
never a release or a title.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
from collections.abc import Awaitable, Callable
from typing import Protocol

from app.models import (
    DownloadEntry,
    DownloadRecord,
    DownloadsOverview,
    GrabTarget,
    MediaType,
    SearchRequest,
)
from app.services.download_queue import QueuedDownload, RequestSource
from app.services.search import episode_request, season_request
from app.services.stuck_downloads import StuckWatch, say

log = logging.getLogger(__name__)

FilmRequest = Callable[[int, str], Awaitable[SearchRequest]]


class Queue(Protocol):
    def add(self, item: QueuedDownload) -> bool: ...


class DownloadAgain:
    def __init__(self, queue: Queue, film_request: FilmRequest) -> None:
        """`film_request`: a film's request by its TMDB id and label (TMDB asked at its turn)."""
        self._queue = queue
        self._film_request = film_request

    def entry(self, entry: DownloadEntry, *, avoid: tuple[str, ...] = ()) -> bool:
        """Queue `entry`'s episode, season pack or film again; False when it can't be (an
        episode whose show isn't known) or is queued already."""
        record = entry.record
        request: RequestSource
        if record.media_type is MediaType.TV:
            show = entry.show
            if show is None or record.season is None:
                return False
            if record.episode is None:
                request = season_request(show, record.season)
                label = f"{show.name} S{record.season:02d}"
            else:
                request = episode_request(show, record.season, record.episode)
                label = f"{show.name} S{record.season:02d}E{record.episode:02d}"
            target = GrabTarget(
                media_type=MediaType.TV,
                media_id=show.id,
                season=record.season,
                episode=record.episode,
            )
        else:
            make, movie_id, label = self._film_request, record.media_id, entry.title

            async def film() -> SearchRequest:
                return await make(movie_id, label)

            request = film
            target = GrabTarget(media_type=MediaType.MOVIE, media_id=movie_id)
        return self._queue.add(
            QueuedDownload(label=label, target=target, request=request, again=True, avoid=avoid)
        )


class Overviews(Protocol):
    """DownloadStatusService as the swaps use it."""

    def subscribe(self, listener: Callable[[DownloadsOverview], None]) -> Callable[[], None]: ...

    async def remove(self, item: DownloadEntry) -> str | None: ...


class Avoided(Protocol):
    """DownloadService's `avoided`."""

    async def avoided(self, record: DownloadRecord) -> tuple[str, ...]: ...

    async def tried_enough(self, record: DownloadRecord) -> bool: ...


class StuckSwaps:
    def __init__(
        self,
        overviews: Overviews,
        downloads: Avoided,
        again: DownloadAgain,
        hours: Callable[[], int],
        *,
        told: Callable[[DownloadEntry], object] = lambda _entry: None,
        gave_up: Callable[[DownloadEntry], object] = lambda _entry: None,
        watch: StuckWatch | None = None,
    ) -> None:
        """`hours`: Settings' `stuck_swap_hours` (0: never). `told`: the swapped download, for the
        notices; `gave_up`: a download that is left alone because it was swapped enough (each may
        be async: it is awaited, and a failing one is only logged: app/services/notice_ids.py)."""
        self._overviews = overviews
        self._downloads = downloads
        self._again = again
        self._hours = hours
        self._told = told
        self._gave_up = gave_up
        self._watch = watch if watch is not None else StuckWatch()
        self._swaps: set[asyncio.Task[None]] = set()
        self._unsubscribe: Callable[[], None] | None = None

    def start(self) -> None:
        if self._unsubscribe is None:
            self._unsubscribe = self._overviews.subscribe(self._heard)

    async def aclose(self) -> None:
        if self._unsubscribe is not None:
            self._unsubscribe()
            self._unsubscribe = None
        for task in list(self._swaps):
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await task

    def _heard(self, overview: DownloadsOverview) -> None:
        for entry in self._watch.stuck(overview, self._hours()):
            task = asyncio.get_running_loop().create_task(self._swap(entry), name="swap-stuck")
            self._swaps.add(task)
            task.add_done_callback(self._swaps.discard)

    async def _swap(self, entry: DownloadEntry) -> None:
        removed = False
        try:
            if await self._downloads.tried_enough(entry.record):
                self._watch.gave_up(entry)
                log.info("A stuck download (grab %s) isn't swapped again: tried enough", entry.record.id)
                await say(self._gave_up, entry, log)
                return
            avoid = await self._downloads.avoided(entry.record)
            problem = await self._overviews.remove(entry)
            if problem:
                self._watch.kept(entry)
                log.info("A stuck download (grab %s) couldn't be removed", entry.record.id)
                return
            removed = True
            self._watch.removed(entry)
            log.info("Swapping a stuck download (grab %s)", entry.record.id)
            await say(self._told, entry, log)
            self._again.entry(entry, avoid=avoid)
        except Exception:
            if not removed:
                self._watch.kept(entry)
            log.exception("Swapping a stuck download (grab %s) failed", entry.record.id)
