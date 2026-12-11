"""Set up my library for the desktop app (contract docs/companion/2026-11-30-old-window-contract.md, §21; hello's
`"library_setup": true`), through the window's own service (`Services.library_setup`,
app/services/library_setup.py): it makes folders on THIS PC and changes its settings, so every route is for a
library manager's device on this PC only (a loopback peer; 403 `not_local`) and on Windows only (409 `failed`
elsewhere). The desktop app, on this PC, has its own folder picker ("Choose…"): it sends the chosen base.

- `GET /v1/library-setup`: the suggestion (`base`: a "Media" folder on the local drive with the most free space,
  null when none is known), its free space, the three folders it makes (named in the PC's language), and the last
  run's steps.
- `GET /v1/library-setup/free?base=<path>`: the free space where `base` would be (null: unknown or slow).
- `POST /v1/library-setup/run {"base"}`: every step, in the background (202). The steps are `{"step", "state",
  "text"}` in the window's words (state done / waiting / failed / note). A qBittorrent step that waits (qBittorrent
  is open) is tried again every RETRY_S for RETRY_FOR_S, as the window's dialog does.
- The notice `library_setup` (no values) when the steps change: read `GET /v1/library-setup` then. While
  `running`, `steps` holds those done so far, in the order they run (folders, finished, library, forge,
  program; since 2026-12-10).

Logs: steps and counts only (the service's), never a path.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable
from pathlib import Path
from app.services.library_setup import (
    LibrarySetup,
    StepResult,
    StepState,
    plan_for,
)
from app.services.phone.pc_settings import _Jobs, here_only, on_windows, windows_only
from app.services.phone.server import Handler, Reply, Request, bad_request

log = logging.getLogger(__name__)

RETRY_S = 3.0  # the window's dialog (app/ui/library_setup_dialog.py's RETRY_SECONDS)
RETRY_FOR_S = 20 * 60.0  # its RETRY_FOR_SECONDS
PATH_LONGEST = 400


def _step(result: StepResult) -> dict[str, str]:
    return {"step": result.step.value, "state": result.state.value, "text": result.text}


def _folders(base: Path) -> dict[str, str]:
    """The three folders Set up my library makes under `base`, named in the PC's language."""
    plan = plan_for(base)
    return {"downloads": str(plan.downloads), "series": str(plan.series), "movies": str(plan.movies)}


def _base_of(raw: object) -> Path | None:
    """The chosen base folder: an absolute path, as the desktop's picker gives it."""
    if not isinstance(raw, str) or not raw.strip() or len(raw) > PATH_LONGEST or "\x00" in raw:
        return None
    path = Path(raw.strip())
    return path if path.is_absolute() else None


class PhoneLibrarySetup:
    def __init__(
        self,
        setup: LibrarySetup,
        changed: Callable[[], object] = lambda: None,
        *,
        windows: Callable[[], bool] = on_windows,
        retry_s: float = RETRY_S,
        retry_for_s: float = RETRY_FOR_S,
    ) -> None:
        """`changed`: told when the steps change (the `library_setup` notice)."""
        self._setup = setup
        self._changed = changed
        self._windows = windows
        self._retry_s = retry_s
        self._retry_for_s = retry_for_s
        self._running = False
        self._steps: list[StepResult] = []
        self.jobs = _Jobs()

    def routes(self) -> dict[tuple[str, str], Handler]:
        def local(handler: Handler) -> Handler:
            return here_only(windows_only(handler, self._windows))

        return {
            ("GET", "/v1/library-setup"): local(self._read),
            ("GET", "/v1/library-setup/free"): local(self._free),
            ("POST", "/v1/library-setup/run"): local(self._run),
        }

    def _steps_json(self) -> list[dict[str, str]]:
        return [_step(result) for result in self._steps]

    async def _read(self, request: Request) -> Reply:
        found = await self._setup.suggestion()
        folders = _folders(found.base) if found is not None else None
        return Reply(
            200,
            {
                "base": str(found.base) if found is not None else None,
                "free_bytes": found.free if found is not None else None,
                "folders": folders,
                "running": self._running,
                "steps": self._steps_json(),
            },
        )

    async def _free(self, request: Request) -> Reply:
        base = _base_of(request.query.get("base"))
        if base is None:
            return bad_request()
        return Reply(
            200, {"free_bytes": await self._setup.free_space(base), "folders": _folders(base)}
        )

    async def _run(self, request: Request) -> Reply:
        base = _base_of(request.body.get("base"))
        if base is None:
            return bad_request()
        if not self._running:
            self._running = True
            self._steps = []
            self.jobs.start(self._go(base), "library-setup")
            log.info("Set up my library: started from a device")
        # The PC's own names for what it makes (added 2026-12-01, Apps' try 21).
        return Reply(
            202,
            {"running": True, "base": str(base), "folders": _folders(base), "steps": self._steps_json()},
        )

    def _step_done(self, result: StepResult) -> None:
        """The list grows while the run goes on: the first start shows it (2026-12-10)."""
        self._steps.append(result)
        self._changed()

    async def _go(self, base: Path) -> None:
        try:
            self._steps = list(await self._setup.run(base, self._step_done))
            waiting = [
                index
                for index, result in enumerate(self._steps)
                if result.state is StepState.WAITING
            ]
            if waiting:
                await self._retry(base, waiting[0])
        finally:
            self._running = False
            self._changed()

    async def _retry(self, base: Path, index: int) -> None:
        """qBittorrent is open: its step again every few seconds until it is closed (a while)."""
        loop = asyncio.get_running_loop()
        give_up_at = loop.time() + self._retry_for_s
        while loop.time() < give_up_at:
            await asyncio.sleep(self._retry_s)
            result = await self._setup.program_step(plan_for(base))
            self._steps[index] = result
            self._changed()
            if result.state is not StepState.WAITING:
                return
