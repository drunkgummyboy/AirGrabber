"""MediaForge's progress dock for the desktop app (contract docs/companion/2026-11-30-forge-run-contract.md;
hello's `"forge_run": true`): what the PC's dock on every page shows (app/forge/ui/run_dock.py), from the same
`RunProgress` (app/forge/core/run_progress.py): the page's run, the renamer's (automatic, or a device's tap) and
a right-click confirm window's, the newest report winning.

- `GET /v1/forge/run`: `{"active", "text", "fraction", "can_cancel"}`.
- `POST /v1/forge/run/cancel`: what the dock's Cancel does (only a run that has one: the page's), then the same
  body with `"cancelled"`.
- The notice `forge_run` (no values) on a change, at most one a second (`NoticeThrottle`), the last change always
  told, so the app reads it again instead of polling.

Managers only (403 `not_manager`); before Forge runs nothing runs: `active` false. The text may name a file or a
title: it goes to the device, never to the log.
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Callable
from typing import TYPE_CHECKING, Any

from app.services.phone.server import (
    Handler,
    Reply,
    Request,
    forge_only,
)

if TYPE_CHECKING:
    from app.forge.core.run_progress import RunState
    from app.forge.runtime import ForgeRuntime

log = logging.getLogger(__name__)

NOTICE_EVERY_S = 1.0


def run_body(state: RunState | None) -> dict[str, Any]:
    if state is None or not state.running:
        return {"active": False, "text": "", "fraction": None, "can_cancel": False}
    return {
        "active": True,
        "text": state.text,
        "fraction": round(min(max(state.fraction, 0.0), 1.0), 3),
        "can_cancel": state.cancel is not None,
    }


class NoticeThrottle:
    """`post` at most once every `every_s`: a change inside that time is told at its end (once,
    however many came), so the last state is always told. On the loop only."""

    def __init__(
        self,
        post: Callable[[], object],
        every_s: float = NOTICE_EVERY_S,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._post = post
        self._every_s = every_s
        self._clock = clock
        self._last = float("-inf")
        self._waiting: asyncio.TimerHandle | None = None

    def changed(self, *_args: object) -> None:
        if self._waiting is not None:
            return  # told at the end of this second
        wait = self._last + self._every_s - self._clock()
        if wait <= 0:
            self._fire()
            return
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            self._fire()  # no loop (a test, a closing app): tell now
            return
        self._waiting = loop.call_later(wait, self._fire)

    def _fire(self) -> None:
        self._waiting = None
        self._last = self._clock()
        self._post()

    def close(self) -> None:
        if self._waiting is not None:
            self._waiting.cancel()
            self._waiting = None


class PhoneForgeRun:
    def __init__(self, runtime: ForgeRuntime) -> None:
        self._runtime = runtime

    def routes(self) -> dict[tuple[str, str], Handler]:
        return {
            ("GET", "/v1/forge/run"): forge_only(self._read),
            ("POST", "/v1/forge/run/cancel"): forge_only(self._cancel),
        }

    def _state(self) -> RunState | None:
        services = self._runtime.services
        return services.run_progress.state if services is not None else None

    async def _read(self, request: Request) -> Reply:
        return Reply(200, run_body(self._state()))

    async def _cancel(self, request: Request) -> Reply:
        state = self._state()
        cancelled = False
        if state is not None and state.running and state.cancel is not None:
            state.cancel()
            cancelled = True
            device = request.phone.id if request.phone is not None else "?"
            log.info("Device %s cancelled MediaForge's run", device)
        return Reply(200, {**run_body(self._state()), "cancelled": cancelled})
