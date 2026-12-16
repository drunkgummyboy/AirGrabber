"""The bell's "… is ready to watch" (`title_ready`): after a check of the downloads or of the
library, every title of the last days that is now in Plex or the folders and wasn't said yet. What
was said is read from the kept notices, so a restart doesn't say it again: a title is only said
within KEEP_FOR of its grab, and its notice is kept at least that long. Logs counts only.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Protocol

from app.models import DownloadsOverview
from app.services.journey import Title
from app.services.notice_store import KEEP_FOR, NoticeStore

log = logging.getLogger(__name__)


class Titles(Protocol):
    async def titles(self, overview: DownloadsOverview, days: int) -> list[Title]: ...


class ReadyWatch:
    def __init__(
        self,
        journey: Titles,
        overview: Callable[[], DownloadsOverview | None],
        store: NoticeStore,
        post: Callable[..., object],
        *,
        now: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self._journey = journey
        self._overview = overview
        self._store = store
        self._post = post
        self._now = now
        self._task: asyncio.Task[None] | None = None
        self._again = False

    def heard(self, *_: object) -> None:
        """Something that can make a title ready happened: check, one check at a time."""
        if self._task is not None and not self._task.done():
            self._again = True
            return
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return
        self._task = loop.create_task(self._run(), name="ready-watch")

    async def settle(self) -> None:
        if self._task is not None:
            await self._task

    async def aclose(self) -> None:
        if self._task is not None and not self._task.done():
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass

    async def _run(self) -> None:
        self._again = True
        while self._again:
            self._again = False
            try:
                await self.check()
            except Exception as exc:  # noqa: BLE001 - the next check tries again; the type only
                log.warning("Looking for what is ready failed (%s)", type(exc).__name__)

    async def check(self) -> None:
        overview = self._overview()
        if overview is None:
            return
        since = self._now() - KEEP_FOR
        titles = await self._journey.titles(overview, KEEP_FOR.days)
        said = {notice.values.get("key") for notice in await self._store.kept("title_ready")}
        new = [
            title
            for title in titles
            if title.step == "ready"
            and title.in_library
            and title.kind != "task"
            and title.at >= since
            and title.key not in said
        ]
        for title in new:
            self._post(
                "title_ready",
                title=title.title,
                key=title.key,
                movie_id=title.movie_id,
                show_id=title.show_id,
                season=title.season,
                episode=title.episode,
            )
        if new:
            await self._store.flush()
            log.info("%d titles are ready to watch", len(new))
