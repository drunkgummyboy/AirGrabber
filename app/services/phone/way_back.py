"""The way back from the desktop app to the old window, for the first weeks (owner, 2026-12-02;
docs/companion/2026-12-11-way-back-contract.md). `/v1/hello` says `way_back`, an empty object, where it
is offered: a Windows PC's hidden server with the app installed.

`POST /v1/desktop/way-back` (this PC, library managers only): the choice is saved
(app/desktop_install.py's `.use-window`), the registry's `DesktopApp` removed, Start with Windows set to
the tray again, and after the 202 a plain start of AirGrabber: it takes over from the server as any
start that asks for the window does (app/server_mode.py). Nothing is deleted; the old window's own
"Use the new app again" removes the choice.

Logs say what was chosen, never a path or an exception's text.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

from app import desktop_install
from app.i18n import N_, t
from app.services import startup
from app.services.phone.server import Handler, Reply, Request, error_reply, is_loopback, manager_only
from app.services.phone.server_control import STOP_DELAY_S, ServerControl, start_command

log = logging.getLogger(__name__)

NOT_LOCAL_TEXT = N_("Only the AirGrabber app on this PC can go back to the old window.")
NOT_OFFERED_TEXT = N_("This AirGrabber can't go back to the old window.")
NOT_SAVED_TEXT = N_("The choice couldn't be saved, so nothing changed.")


async def keep_tray() -> None:
    """Start with Windows, when on, opens in the tray (`--tray`): right for the window, and the app's
    side turns it into the server. Raises StartupError."""
    if startup.is_enabled():
        await startup.set_enabled(True)


class WayBack:
    def __init__(
        self,
        install_dir: Path,
        server: ServerControl,
        *,
        keep_tray: Callable[[], Awaitable[None]] = keep_tray,
        forget_mark: Callable[[Path], object] | None = None,
        start: Callable[[list[str], Path], None] | None = None,
    ) -> None:
        self._dir = install_dir
        self._server = server
        self._keep_tray = keep_tray
        self._forget_mark = forget_mark
        self._start = start

    @property
    def offered(self) -> bool:
        return self._server.offered and desktop_install.opens_app(self._dir)

    def hello(self) -> dict[str, Any] | None:
        return {} if self.offered else None

    def routes(self) -> dict[tuple[str, str], Handler]:
        return {("POST", "/v1/desktop/way-back"): manager_only(self._go_back)}

    async def _go_back(self, request: Request) -> Reply:
        if not self.offered:
            return error_reply(409, "failed", t(NOT_OFFERED_TEXT))
        if not is_loopback(request.peer_address):
            log.info("A device asked for the old window from elsewhere: refused")
            return error_reply(403, "not_local", t(NOT_LOCAL_TEXT))
        if not desktop_install.choose_window(self._dir, True):
            return error_reply(500, "failed", t(NOT_SAVED_TEXT))
        device = request.phone.id if request.phone is not None else "?"
        log.info("Device %s asked to go back to the old window", device)
        await asyncio.to_thread(self._forget_mark or desktop_install.forget_app_mark, self._dir)
        try:
            await self._keep_tray()
        except Exception as exc:  # the window still opens; only the shortcut stays as it was
            log.warning("Start with Windows couldn't be set to the tray (%s)", type(exc).__name__)
        asyncio.get_running_loop().call_later(STOP_DELAY_S, self._open_window)
        return Reply(202, {})

    def _open_window(self) -> None:
        """A plain start: with the choice saved it is the window, and it takes over from this server."""
        command = [start_command(self._dir)["program"], str(self._dir / "main.py")]
        try:
            (self._start or desktop_install.start_detached)(command, self._dir)
        except OSError as exc:
            log.warning("The old window couldn't be started (%s)", type(exc).__name__)
