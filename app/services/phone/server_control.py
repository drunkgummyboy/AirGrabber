"""Stopping and restarting the hidden server from the desktop app on the same PC
(docs/companion/2026-11-30-server-control-contract.md; `/v1/hello` says `server_control`, an empty
object, where it is offered).

The owner's choice (2026-11-29): the server on a Windows PC has no tray icon of its own; the
desktop app is the one AirGrabber icon and shows the server: running, pause, stop. So:

- `POST /v1/server/stop`: the server ends (as Ctrl+C would), after answering 202 {};
- `POST /v1/server/restart`: the server ends and starts again (a ready update is installed then);
- `POST /v1/server/retire` (the one Windows app, docs/companion/2026-12-31-one-windows-app-contract.md §4): the server
  ends for good because AirGrabber now runs elsewhere. 202 `{"stopping": true}`, or 409 `busy` with `"busy": ["move" |
  "delete" | "sort", …]` while a Move to…, a Delete files or a MediaForge sorting run is under way (nothing changed: ask
  again later). The app has written `RunsOn` first, so no start brings the server back.

Only on a Windows PC's hidden server (`main.py --server`, never in the Docker image, where the
container's restart policy owns it, and never the window: `attach` is called by
app/server_mode.py only there), only for a library manager's device, and only from this PC itself
(a loopback peer, `Request.peer_address`, never a header): from anywhere else 403 `not_local`, so a
phone can never stop a NAS or a PC by accident. The answer leaves before the server goes
(`STOP_DELAY_S`). A restart for an update (`restart_soon`, /v1/pc's install and go back) waits
while a standalone player runs from this folder (someone watches a film: its files must not change
under it), looking again every PLAYER_POLL_S; `waits_for_player` says so.

How to start it again is never sent (a security review, 2026-11-30: a command line that arrives over
the network is never run): the desktop app takes it from the registry's `ServerStart` only
(app/services/desktop_app.py writes it from `start_command`), and only as exactly
`python(w).exe <install>\\main.py --server` from a local drive.
"""

from __future__ import annotations

import asyncio
import logging
import sys
from collections.abc import Callable
from pathlib import Path, PureWindowsPath
from typing import Any

from app import update_guard
from app.config import in_image
from app.i18n import N_, t
from app.services.phone.server import Handler, Reply, Request, error_reply, is_loopback, manager_only

log = logging.getLogger(__name__)

STOP_DELAY_S = 0.5  # the 202 leaves first
PLAYER_POLL_S = 60.0  # an update's restart while a player is open: looked at again this often
INSTALL_DIR = Path(__file__).resolve().parents[3]

NOT_LOCAL_TEXT = N_("Only the AirGrabber app on this PC can stop or restart its server.")
NOT_OFFERED_TEXT = N_("This AirGrabber can't be stopped or restarted from the app.")
BUSY_TEXT = N_("AirGrabber on this PC is still moving or sorting files. Try again in a minute.")


def start_command(install_dir: Path = INSTALL_DIR, python: Path | None = None) -> dict[str, Any]:
    """How the desktop app starts the hidden server again (the registry's `ServerStart`, written by
    app/services/desktop_app.py; never sent over the network): the Start-with-Windows shortcut's own
    (app/services/startup.py with `server=True`): pythonw.exe beside this Python (python.exe
    when there is none), `<install>\\main.py --server`, the install folder as working folder."""
    python = python if python is not None else Path(sys.executable)
    windowless = python.with_name("pythonw.exe")
    program = windowless if windowless.is_file() else python
    return {
        "program": str(program),
        "arguments": [str(PureWindowsPath(install_dir) / "main.py"), "--server"],
        "folder": str(install_dir),
    }


class ServerControl:
    def __init__(
        self,
        *,
        player_open: Callable[[], bool] | None = None,
        player_poll_s: float = PLAYER_POLL_S,
        busy_with: Callable[[], list[str]] | None = None,
    ) -> None:
        """`busy_with`: what is under way that a retiring server must not end in the middle of ("move", "delete",
        "sort"; set by the wiring)."""
        self._busy_with = busy_with
        self._stop: Callable[[bool], None] | None = None
        self._player_open = player_open or (lambda: update_guard.player_open(INSTALL_DIR))
        self._player_poll_s = player_poll_s
        self._waiting: asyncio.Task[None] | None = None

    def attach(self, stop: Callable[[bool], None]) -> None:
        """The server's way to end (`restart`: start again), on a Windows PC's hidden server
        only; elsewhere nothing is offered."""
        if sys.platform == "win32" and not in_image():
            self._stop = stop

    def detach(self) -> None:
        self._stop = None
        if self._waiting is not None:
            self._waiting.cancel()
            self._waiting = None

    @property
    def waits_for_player(self) -> bool:
        """An update's restart waits for a player to close."""
        return self._waiting is not None and not self._waiting.done()

    @property
    def offered(self) -> bool:
        return self._stop is not None

    def restart_soon(self) -> bool:
        """Restart the hidden server once the answer has left (an update made ready, a way back
        noted); False where that isn't offered (it happens at the next close or start)."""
        stop = self._stop
        if stop is None:
            return False
        if self._player_open():
            if not self.waits_for_player:
                log.info("A player is open: the server restarts once it has closed")
                self._waiting = asyncio.get_running_loop().create_task(
                    self._after_the_player(stop), name="restart-after-player"
                )
            return True
        asyncio.get_running_loop().call_later(STOP_DELAY_S, stop, True)
        return True

    def stop_soon(self) -> bool:
        """End the hidden server once the answer has left (Install AirGrabber again: its installer's window is
        open and waits for this); False where that isn't offered."""
        stop = self._stop
        if stop is None:
            return False
        asyncio.get_running_loop().call_later(STOP_DELAY_S, stop, False)
        return True

    async def _after_the_player(self, stop: Callable[[bool], None]) -> None:
        while self._player_open():
            await asyncio.sleep(self._player_poll_s)
        log.info("The player has closed: the server restarts")
        stop(True)

    def busy(self) -> list[str]:
        """What is in the middle of its work now (a move, a delete, a sorting run); empty when nothing is."""
        return list(self._busy_with()) if self._busy_with is not None else []

    def retire_hello(self) -> dict[str, Any] | None:
        """Hello's `retire`: {} where `POST /v1/server/retire` is offered (as `server_control`)."""
        return self.hello()

    def hello(self) -> dict[str, Any] | None:
        """Hello's `server_control`: {} where stop and restart are offered (no start command: see the
        module's docstring), None where they aren't."""
        return {} if self.offered else None

    def routes(self) -> dict[tuple[str, str], Handler]:
        return {
            ("POST", "/v1/server/stop"): manager_only(self._stop_server),
            ("POST", "/v1/server/restart"): manager_only(self._restart_server),
            ("POST", "/v1/server/retire"): manager_only(self._retire_server),
        }

    async def _stop_server(self, request: Request) -> Reply:
        return self._end(request, restart=False)

    async def _restart_server(self, request: Request) -> Reply:
        return self._end(request, restart=True)

    async def _retire_server(self, request: Request) -> Reply:
        stop = self._stop
        if stop is None:
            return error_reply(409, "failed", t(NOT_OFFERED_TEXT))
        if not is_loopback(request.peer_address):
            log.info("A device asked to retire the server from elsewhere: refused")
            return error_reply(403, "not_local", t(NOT_LOCAL_TEXT))
        busy = self.busy()
        if busy:
            log.info("The server is not retired now: it is busy (%d kinds of work)", len(busy))
            reply = error_reply(409, "busy", t(BUSY_TEXT))
            return Reply(reply.status, {**reply.body, "busy": busy})
        log.info("The server is retired: AirGrabber runs elsewhere now")
        asyncio.get_running_loop().call_later(STOP_DELAY_S, stop, False)
        return Reply(202, {"stopping": True})

    def _end(self, request: Request, *, restart: bool) -> Reply:
        stop = self._stop
        if stop is None:
            return error_reply(409, "failed", t(NOT_OFFERED_TEXT))
        if not is_loopback(request.peer_address):
            log.info("A device asked to %s the server from elsewhere: refused", _what(restart))
            return error_reply(403, "not_local", t(NOT_LOCAL_TEXT))
        device = request.phone.id if request.phone is not None else "?"
        log.info("Device %s asked to %s the server", device, _what(restart))
        asyncio.get_running_loop().call_later(STOP_DELAY_S, stop, restart)
        return Reply(202, {})


def _what(restart: bool) -> str:
    return "restart" if restart else "stop"
