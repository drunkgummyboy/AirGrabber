"""What AirGrabber did that a window would have said: the automatic downloads' results,
MediaForge's notifications, an update made ready (docs/docker/2026-11-22-server-design.md, 1).

The window keeps telling them its own way (tray notifications, the status bar); these are kept as
well, the last KEEP of this run, in memory only, for the phone connection's `GET /v1/events`
(long-poll: the app asks for what came after the last one it has, and waits up to WAIT_MAX_S for
something new). Without a window (`main.py --server`) they are the only way the user hears them.

A notice carries a `kind` and plain values, not a sentence: the app words it in its own language.
Titles and labels go to the paired devices only, as the phone connection's other answers do; they
are never logged.
"""

from __future__ import annotations

import asyncio
import secrets
from collections import deque
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

from app.models import (
    AutoDownloaded,
    AutoError,
    AutoEvent,
    AutoGaveUp,
    AutoMovieDownloaded,
    AutoMovieGaveUp,
)
from app.services.phone.server import Handler, Reply, Request, bad_request

KEEP = 200  # notices kept (this run only)
WAIT_MAX_S = 25.0  # the longest `GET /v1/events?wait=` waits for a new one

NoticeValue = str | int | None


@dataclass(frozen=True, slots=True)
class Notice:
    id: int  # 1, 2, … within this run (`Notices.run` tells runs apart)
    at: datetime
    kind: str
    values: Mapping[str, NoticeValue] = field(default_factory=dict)

    def as_json(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "at": self.at.isoformat(timespec="seconds"),
            "kind": self.kind,
            **self.values,
        }


def auto_values(event: AutoEvent) -> tuple[str, dict[str, NoticeValue]]:
    """An automatic download's event as a notice's kind and values."""
    if isinstance(event, AutoDownloaded):
        return "auto_downloaded", {"label": event.label, "quality": event.quality}
    if isinstance(event, AutoGaveUp):
        return "auto_gave_up", {"label": event.label}
    if isinstance(event, AutoMovieDownloaded):
        return "auto_movie_downloaded", {"title": event.title, "quality": event.quality}
    if isinstance(event, AutoMovieGaveUp):
        return "auto_movie_gave_up", {"title": event.title}
    assert isinstance(event, AutoError)
    return "auto_error", {"message": event.message}


class Notices:
    """The notices of this run, newest last. `clock`: tests' own."""

    def __init__(
        self, keep: int = KEEP, *, clock: Callable[[], datetime] = lambda: datetime.now(UTC)
    ) -> None:
        self._kept: deque[Notice] = deque(maxlen=keep)
        self._clock = clock
        self._last_id = 0
        self._changed = asyncio.Event()
        # Tells this run's ids from the last run's: a phone holding another run's id gets all.
        self.run = secrets.token_hex(4)

    @property
    def last_id(self) -> int:
        return self._last_id

    def post(self, kind: str, **values: NoticeValue) -> Notice:
        self._last_id += 1
        notice = Notice(self._last_id, self._clock(), kind, dict(values))
        self._kept.append(notice)
        # Wakes every waiting request, then a fresh event for the next ones.
        self._changed.set()
        self._changed = asyncio.Event()
        return notice

    def post_auto(self, event: AutoEvent) -> None:
        """An automatic download's event (`AutoDownloadService.subscribe`)."""
        kind, values = auto_values(event)
        self.post(kind, **values)

    def post_shows_changed(self) -> None:
        """Someone's followed shows changed: followed, unfollowed, the switch flipped
        (`LibraryService.on_follows_changed`). No values: never a title or an id; each device
        asks `/v1/shows` again for its own person's."""
        self.post("shows_changed")

    def after(self, after_id: int) -> list[Notice]:
        """The kept notices after `after_id` (all of them for an id this run never gave)."""
        if after_id > self._last_id:
            after_id = 0
        return [notice for notice in self._kept if notice.id > after_id]

    async def wait(self, after_id: int, wait_s: float) -> list[Notice]:
        """`after`, waiting up to `wait_s` for one when there is none yet."""
        found = self.after(after_id)
        if found or wait_s <= 0:
            return found
        changed = self._changed
        try:
            async with asyncio.timeout(wait_s):
                await changed.wait()
        except TimeoutError:
            return []
        return self.after(after_id)

    def routes(self) -> dict[tuple[str, str], Handler]:
        return {("GET", "/v1/events"): self._events}

    async def _events(self, request: Request) -> Reply:
        """`?after=<id>&run=<run>&wait=<s>`: the notices after `after` in run `run` (all of this
        run's when `run` is another), waiting up to `wait` seconds (at most WAIT_MAX_S)."""
        try:
            after_id = int(request.query.get("after", "0") or 0)
            wait_s = float(request.query.get("wait", "0") or 0)
        except ValueError:
            return bad_request()
        if after_id < 0 or wait_s != wait_s:  # a NaN isn't a wait
            return bad_request()
        if request.query.get("run", self.run) != self.run:
            after_id = 0
        found = await self.wait(after_id, min(max(wait_s, 0.0), WAIT_MAX_S))
        return Reply(
            200,
            {
                "run": self.run,
                "last": self._last_id,
                "events": [notice.as_json() for notice in found],
            },
        )
