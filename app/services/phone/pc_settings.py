"""The rest of the PC's Settings for the desktop app (contract docs/companion/2026-11-30-pc-settings-contract.md;
`/v1/hello` says `"pc_settings": true`): the boxes that act on this PC itself, which only the server
may do, now that the window is going.

- `/v1/torrent-app`: Torrent program's "The program on this PC" (app/ui/torrent_app_status.py's
  box): the program Windows opens torrents with, qBittorrent's state, and Install / Set up / the
  look / Reinstall (Repair or Clean start). Installing runs winget for minutes, so an action starts
  a job and answers 202 at once; `status` says what runs, `last` how the last job ended.
- `/v1/phone-connection`: Phone connection's switch, its problem and firewall lines, and a new
  pairing code (the QR's text, for the desktop app to draw).
- `/v1/windows`: Start with Windows (app/services/startup.py's shortcut) and Explorer's "Open with"
  AirGrabber player (app/services/open_with.py), and `store_python` (added 2026-12-07): the window's
  warning box `{title, text, how, line}` on the Microsoft Store's Python, else null
  (app/services/store_python.py); `/v1/windows/menu`: MediaForge's right-click
  menu (app/forge/context_menu.py) and its presets.
- `/v1/subtitles/quota`: OpenSubtitles' downloads left today, as last heard.

Reading is for library managers' devices. Anything that changes this PC (installs, the registry,
the shortcut, the phone connection, a pairing code) is for a manager's device on this PC only:
a loopback TCP peer (`Request.peer_address`, never a header), else 403 `not_local`, as
`/v1/server/stop` is (server_control.py). Only these modules' own writers touch the registry and
the Startup folder; the desktop app never does. The MediaForge parts answer 503 `forge_starting`
until Forge runs.

Logs: the action, the result's code and counts; never a path, a preset's name, a code or a
payload.
"""

from __future__ import annotations

import asyncio
import logging
import sys
from collections.abc import Awaitable, Callable, Coroutine
from typing import TYPE_CHECKING, Any, Literal, Protocol

from app.i18n import N_, t
from app.models import QBittorrentInstallResult, QBittorrentSetupResult
from app.services.phone.devices import CODE_LIFETIME
from app.services.phone.server import (
    Handler,
    Reply,
    Request,
    bad_request,
    error_reply,
    is_loopback,
    manager_only,
)
from app.services.phone.server_control import NOT_LOCAL_TEXT
from app.services.reinstall import BEGUN_WORDS, Begun
from app.services.settings import SettingsService
from app.services.startup import StartupError

if TYPE_CHECKING:
    from app.forge.context_menu import MenuRegistry
    from app.forge.runtime import ForgeRuntime
    from app.services.phone.service import PhoneService
    from app.services.reinstall import ReinstallService
    from app.services.self_check import SelfCheck
    from app.services.torrent_app import TorrentAppService

log = logging.getLogger(__name__)

QBITTORRENT = "qBittorrent"  # TorrentApp.name of qBittorrent (app/services/torrent_app.py)
SETUP_RETRY_S = 3.0  # while qBittorrent runs, the setup is tried again this often (the window's)
SETUP_RETRY_FOR_S = 20 * 60  # then it gives up (the window's)
SWITCH_DELAY_S = 0.5  # the phone connection switches after its answer is out

STARTING_TEXT = N_("The Forge is still starting, so try again in a moment.")
PICK_ONE_TEXT = N_("Tick at least one preset for the menu.")
MENU_FAILED_TEXT = N_("The right-click menu couldn't be changed, so try again.")
NO_MOVE_TEXT = N_("There is no failed move to the normal Python to try again.")
NOT_WINDOWS_TEXT = N_("Only AirGrabber on a Windows PC has this setting.")
NO_CHECK_TEXT = N_("This AirGrabber doesn't check itself after an update.")
CHECK_BUSY_TEXT = N_("AirGrabber is still checking or repairing, so try again in a moment.")
NOT_MISSING_TEXT = N_("That isn't missing any more.")

Busy = Literal["installing", "reinstalling", "setting_up", "setup_waiting"]


def _not_local() -> Reply:
    return error_reply(403, "not_local", t(NOT_LOCAL_TEXT))


def here_only(handler: Handler) -> Handler:
    """`handler` for a library manager's device on this PC only (a loopback peer)."""

    async def on_this_pc(request: Request) -> Reply:
        if not is_loopback(request.peer_address):
            log.info("A device asked to change this PC's settings from elsewhere: refused")
            return _not_local()
        return await handler(request)

    return manager_only(on_this_pc)


def on_windows() -> bool:
    return sys.platform == "win32"


def windows_only(handler: Handler, windows: Callable[[], bool]) -> Handler:
    """`handler` on Windows; elsewhere (the Docker image: no registry, no Startup folder, no
    winget) 409 `failed` with one plain sentence."""

    async def on_this_system(request: Request) -> Reply:
        if not windows():
            return error_reply(409, "failed", t(NOT_WINDOWS_TEXT))
        return await handler(request)

    return on_this_system


def _forge_starting() -> Reply:
    return error_reply(503, "forge_starting", t(STARTING_TEXT))


def _switch(body: dict[str, Any], name: str) -> bool | None:
    """`body[name]` when it is true or false; None when it isn't sent. Anything else: ValueError."""
    if name not in body:
        return None
    value = body[name]
    if not isinstance(value, bool):
        raise ValueError(name)
    return value


STEP_INSTALL_TEXT = N_("Installing qBittorrent")
STEP_SETUP_TEXT = N_("Setting qBittorrent up")
STEP_CLOSE_TEXT = N_("Waiting for you to close qBittorrent")

NOT_OFFERED_TEXT = N_(
    "AirGrabber can't use qBittorrent instead here, so change the torrent program in Settings."
)

def _step(step_id: str, state: str, text: str) -> dict[str, str]:
    return {"id": step_id, "state": state, "text": t(text)}


class _Jobs:
    """Background jobs a route starts and doesn't wait for: kept until they end, a failure logged
    by its type."""

    def __init__(self) -> None:
        self._tasks: set[asyncio.Task[None]] = set()

    def start(self, coro: Coroutine[Any, Any, None], name: str) -> None:
        task = asyncio.get_running_loop().create_task(coro, name=name)
        self._tasks.add(task)
        task.add_done_callback(self._done)

    def _done(self, task: asyncio.Task[None]) -> None:
        self._tasks.discard(task)
        if not task.cancelled() and (exc := task.exception()) is not None:
            log.error("%s failed (%s)", task.get_name(), type(exc).__name__)

    async def wait(self) -> None:
        """Until every job has ended (tests)."""
        while self._tasks:
            await asyncio.gather(*self._tasks, return_exceptions=True)
            await asyncio.sleep(0)  # one that just ended leaves the list now, not never


# -- the torrent program --------------------------------------------------------------------------


class PhoneTorrentApp:
    """`/v1/torrent-app`: what TorrentAppStatus shows and does in Settings."""

    def __init__(
        self,
        torrent_app: TorrentAppService,
        *,
        retry_s: float = SETUP_RETRY_S,
        retry_for_s: float = SETUP_RETRY_FOR_S,
        windows: Callable[[], bool] = on_windows,
    ) -> None:
        self._app = torrent_app
        self._windows = windows
        self._retry_s = retry_s
        self._retry_for_s = retry_for_s
        self._busy: Busy | None = None
        self._last: dict[str, str] | None = None
        self._installs = False  # the job in flight (or the last one) installed first
        self.jobs = _Jobs()

    def routes(self) -> dict[tuple[str, str], Handler]:
        routes: dict[tuple[str, str], Handler] = {
            ("GET", "/v1/torrent-app"): manager_only(self._read),
            ("POST", "/v1/torrent-app/install"): here_only(self._install),
            ("POST", "/v1/torrent-app/reinstall"): here_only(self._reinstall),
            ("POST", "/v1/torrent-app/setup"): here_only(self._setup),
            ("POST", "/v1/torrent-app/look"): here_only(self._look),
            # "Use qBittorrent instead" / "Use <program> again" (added 2026-12-01, 3.31.0's).
            ("POST", "/v1/torrent-app/use-instead"): here_only(self._use_instead),
            ("POST", "/v1/torrent-app/use-again"): here_only(self._use_again),
        }
        return {key: windows_only(handler, self._windows) for key, handler in routes.items()}

    async def _state(self) -> dict[str, Any]:
        """The window's status line as it would show now, and the last job's end."""
        app = await self._app.find()
        # Windows' program when AirGrabber uses its own qBittorrent instead of it (3.31.0): then
        # qBittorrent is the program shown, its state and look; else None.
        instead = self._app.instead_of(app)
        qbittorrent = app is not None and (app.name == QBITTORRENT or instead is not None)
        state = await self._app.qbittorrent_state() if qbittorrent else None
        if app is None:
            found = "missing"
        elif not qbittorrent:
            found = "found"
        elif state is not None and state.quiet:
            found = "ready"
        else:
            found = "setup_needed"
        look = await self._app.qbittorrent_look() if found == "ready" else None
        return {
            # One word for the first-start conversation (contract part 39): running (a job is going),
            # missing, other (another program opens torrents), setup_needed, ready.
            "state": "running" if self._busy else {"found": "other"}.get(found, found),
            "can_use_qbittorrent_instead": instead is None and self._app.may_use_qbittorrent_instead(app),
            "steps": self._steps(),
            "status": self._busy or found,
            "program": QBITTORRENT if instead is not None else (app.name if app is not None else None),
            # Windows still opens links with this one ("Use <program> again"); null: none.
            "instead_of": instead,
            # "Use qBittorrent instead" is offered (another program, and AirGrabber may be pointed
            # at qBittorrent: never over a NAS / folder the user chose).
            "may_use_instead": instead is None and self._app.may_use_qbittorrent_instead(app),
            "torrent_files": app.torrent_files if app is not None else None,
            "set_up": found == "ready",
            "look": look,  # null: nothing to switch (a theme of the user's own in use)
            "reinstall_offered": qbittorrent and self._busy is None,
            "last": self._last,
        }

    def _steps(self) -> list[dict[str, str]]:
        """The job in flight (or the last one) as steps: install (when it installs), then set up.
        Each `{"id", "state": pending | waiting | done | failed, "text"}`; none without a job."""
        busy, last = self._busy, self._last
        if busy is None and last is None:
            return []
        steps: list[dict[str, str]] = []
        if busy is not None:
            install = busy in ("installing", "reinstalling")
            if self._installs:
                steps.append(_step("install", "waiting" if install else "done", STEP_INSTALL_TEXT))
            if busy == "setup_waiting":
                steps.append(_step("setup", "waiting", STEP_CLOSE_TEXT))
            else:
                steps.append(_step("setup", "pending" if install else "waiting", STEP_SETUP_TEXT))
            return steps
        assert last is not None
        installed = "installed" in last
        if self._installs:
            steps.append(_step("install", "done" if installed else "failed", STEP_INSTALL_TEXT))
        if not self._installs or installed:
            good = last.get("result") in (
                QBittorrentSetupResult.DONE.value,
                QBittorrentSetupResult.ALREADY.value,
            )
            steps.append(_step("setup", "done" if good else "failed", STEP_SETUP_TEXT))
        return steps

    async def _read(self, request: Request) -> Reply:
        return Reply(200, await self._state())

    async def state(self) -> dict[str, Any]:
        """The status line as `/v1/torrent-app` gives it (Settings' Overview card reads it too)."""
        return await self._state()

    async def _start(self, busy: Busy, job: Coroutine[Any, Any, None]) -> Reply:
        if self._busy is not None:
            job.close()  # one at a time: the running one goes on
            return Reply(202, await self._state())
        self._busy = busy
        self._last = None
        self._installs = busy in ("installing", "reinstalling")
        self.jobs.start(self._ending(job), f"torrent-app {busy}")
        log.info("Torrent program: %s started from a device", busy)
        return Reply(202, await self._state())

    async def _ending(self, job: Coroutine[Any, Any, None]) -> None:
        try:
            await job
        finally:
            self._busy = None

    async def _install(self, request: Request) -> Reply:
        return await self._start("installing", self._run_install(reinstall=None))

    async def _reinstall(self, request: Request) -> Reply:
        clean = request.body.get("clean")
        if not isinstance(clean, bool):
            return bad_request()
        return await self._start("reinstalling", self._run_install(reinstall=clean))

    async def _setup(self, request: Request) -> Reply:
        return await self._start("setting_up", self._run_setup())

    async def _look(self, request: Request) -> Reply:
        on = request.body.get("on")
        if not isinstance(on, bool):
            return bad_request()
        if self._busy is not None:
            return Reply(202, await self._state())
        result = await self._app.set_qbittorrent_look(on)
        self._last = {"action": "look", "result": result.value}
        log.info("Torrent program: look %s from a device: %s", "on" if on else "off", result.value)
        return Reply(200, await self._state())

    async def _use_instead(self, request: Request) -> Reply:
        """"Use qBittorrent instead": installed when it isn't (winget, Windows asks once), then
        set up as after an install, which points AirGrabber at it; Windows' choice stays."""
        app = await self._app.find()
        if self._busy is None and not self._app.may_use_qbittorrent_instead(app):
            return error_reply(409, "failed", t(NOT_OFFERED_TEXT))
        return await self._start("installing", self._run_instead())

    async def _run_instead(self) -> None:
        result = await self._app.install_for_airgrabber()
        log.info("Torrent program: qBittorrent instead: install ended: %s", result.value)
        if result is not QBittorrentInstallResult.INSTALLED:
            self._last = {"action": "use_instead", "result": result.value}
            return
        self._busy = "setting_up"
        await self._run_setup(after="use_instead")

    async def _use_again(self, request: Request) -> Reply:
        """"Use <program> again": each download opens in Windows' torrent program again."""
        if self._busy is not None:
            return Reply(202, await self._state())
        await self._app.use_windows_program_again()
        self._last = {"action": "use_again", "result": "done"}
        log.info("Torrent program: Windows' program again, from a device")
        return Reply(200, await self._state())

    async def _run_install(self, *, reinstall: bool | None) -> None:
        """Install (or reinstall, `reinstall` = clean) qBittorrent, then set it up, as the window
        does after either."""
        if reinstall is None:
            result = await self._app.install_qbittorrent()
            action = "install"
        else:
            result = await self._app.reinstall_qbittorrent(clean=reinstall)
            action = "reinstall"
        log.info("Torrent program: %s ended: %s", action, result.value)
        if result is not QBittorrentInstallResult.INSTALLED:
            self._last = {"action": action, "result": result.value}
            return
        self._busy = "setting_up"
        await self._run_setup(after=action)

    async def _run_setup(self, after: str = "") -> None:
        """Set qBittorrent up; while it runs, try again every few seconds for a while (the
        window's rule), status `setup_waiting` meanwhile."""
        loop = asyncio.get_running_loop()
        give_up_at = loop.time() + self._retry_for_s
        while True:
            result = await self._app.set_up_qbittorrent()
            if result is not QBittorrentSetupResult.RUNNING or loop.time() >= give_up_at:
                break
            self._busy = "setup_waiting"
            await asyncio.sleep(self._retry_s)
        log.info("Torrent program: setup ended: %s", result.value)
        self._last = {"action": after or "setup", "result": result.value}
        if after:
            self._last["installed"] = QBittorrentInstallResult.INSTALLED.value


# -- the phone connection -------------------------------------------------------------------------


class PhonePhoneConnection:
    """`/v1/phone-connection`: the Settings page's switch, its lines and a pairing code."""

    def __init__(self, phone: Callable[[], PhoneService], *, delay_s: float = SWITCH_DELAY_S) -> None:
        """`phone`: PhoneService (made after these routes, so asked for when used)."""
        self._phone = phone
        self._delay_s = delay_s
        self.jobs = _Jobs()

    def routes(self) -> dict[tuple[str, str], Handler]:
        return {
            ("GET", "/v1/phone-connection"): manager_only(self._read),
            ("PATCH", "/v1/phone-connection"): here_only(self._switch),
            ("POST", "/v1/phone-connection/check"): here_only(self._check),
            ("POST", "/v1/phone-connection/code"): here_only(self._code),
        }

    def _state(self) -> dict[str, Any]:
        phone = self._phone()
        return {
            "on": phone.on,
            "running": phone.running,
            "port": phone.port,
            "problem": phone.problem,
            "network_hint": phone.network_hint,  # a Public network, a firewall rule; null: none known
            "notice": phone.notice,  # phones paired before trust another certificate
            "first_time": not phone.ever_started,  # Windows will ask about the network ("Python")
            "has_library": phone.has_library,
        }

    async def _read(self, request: Request) -> Reply:
        return Reply(200, self._state())

    async def _switch(self, request: Request) -> Reply:
        try:
            on = _switch(request.body, "on")
        except ValueError:
            return bad_request()
        if on is None or request.body.keys() - {"on"}:
            return bad_request()
        if on == self._phone().on:
            return Reply(200, self._state())
        # The answer goes out over the server being switched: the switch comes after it.
        log.info("Phone connection switched %s from a device", "on" if on else "off")
        loop = asyncio.get_running_loop()
        loop.call_later(
            self._delay_s, lambda: self.jobs.start(self._set_on(on), "phone-connection switch")
        )
        return Reply(202, {**self._state(), "on": on})

    async def _set_on(self, on: bool) -> None:
        phone = self._phone()
        await phone.set_on(on)
        if on:
            await phone.check_network()

    async def _check(self, request: Request) -> Reply:
        """Ask Windows again about the network and the firewall (up to 20 s)."""
        await self._phone().check_network()
        return Reply(200, self._state())

    async def _code(self, request: Request) -> Reply:
        from app.services.phone.service import PairingUnavailable

        person = request.body.get("profile_id")
        if person is not None and person not in [one.id for one in self._phone().people]:
            return bad_request()
        try:
            payload = self._phone().new_pairing_payload(person)
        except PairingUnavailable as exc:
            return error_reply(409, "failed", str(exc))
        log.info("A device asked for a new pairing code")
        return Reply(200, {"payload": payload, "seconds": int(CODE_LIFETIME.total_seconds())})


# -- Windows --------------------------------------------------------------------------------------


class StartupShortcut(Protocol):
    """Start with Windows (app/services/startup.py); tests give a fake."""

    def is_enabled(self) -> bool: ...

    async def set_enabled(self, on: bool) -> None: ...


class RealStartup:
    """The Startup folder's shortcut (what the window's Settings changes)."""

    def is_enabled(self) -> bool:
        from app.services import startup

        return startup.is_enabled()

    async def set_enabled(self, on: bool) -> None:
        from app.services import startup

        await startup.set_enabled(on)


def _store_python_box() -> dict[str, Any] | None:
    """The window's box on the Microsoft Store's Python, in the PC's words; None on any other."""
    from app.services import store_python

    if not store_python.blocked():
        return None
    failed = store_python.move_report()  # AirGrabber tried to move itself to the normal Python
    return {
        "title": t(store_python.STORE_PYTHON_TITLE),
        "text": t(store_python.STORE_PYTHON_TEXT),
        "how": t(store_python.INSTALL_HOW),
        "line": store_python.INSTALL_LINE,
        # Why that failed, in words (null: it didn't), and whether "Try moving again" is offered
        # (`POST /v1/windows/store-python/move`; hello's `store_python_move`).
        "failed": failed.text if failed is not None else None,
        "can_move": failed is not None,
    }


class PhoneWindows:
    """`/v1/windows`: Start with Windows and "Open with"; `/v1/windows/menu`: MediaForge's
    right-click menu."""

    def __init__(
        self,
        settings: SettingsService,
        forge: ForgeRuntime,
        *,
        startup: StartupShortcut | None = None,
        apply_open_with: Callable[[bool], Awaitable[None]] | None = None,
        open_with_available: Callable[[], bool] | None = None,
        registry: MenuRegistry | None = None,
        windows: Callable[[], bool] = on_windows,
        restart: Callable[[], bool] | None = None,
        reinstall: ReinstallService | None = None,
        check: SelfCheck | None = None,
    ) -> None:
        """`registry`: the right-click menu's (None: the real one; tests pass a fake), as
        `apply_open_with` and `startup` stand in for the real writers. `restart`: restarts the
        hidden server (False where that isn't offered: the next start does the move).
        `reinstall`: "Install AirGrabber again" (`POST /v1/windows/reinstall`; None: not offered).
        `check`: the check after an update (`POST /v1/windows/check…`, `GET /v1/windows`' `check`; None: not offered)."""
        from app.services import open_with

        self._settings = settings
        self._forge = forge
        self._startup = startup if startup is not None else RealStartup()
        self._apply_open_with = apply_open_with or open_with.apply
        self._open_with_available = open_with_available or open_with.available
        self._registry = registry
        self._windows = windows
        self._restart = restart or (lambda: False)
        self._reinstall = reinstall
        self._check = check
        self._changing = asyncio.Lock()

    def routes(self) -> dict[tuple[str, str], Handler]:
        routes: dict[tuple[str, str], Handler] = {
            ("POST", "/v1/windows/store-python/move"): here_only(self._move_again),
            ("POST", "/v1/windows/reinstall"): here_only(self._install_again),
            ("POST", "/v1/windows/check"): here_only(self._check_now),
            ("POST", "/v1/windows/check/{id}/repair"): here_only(self._repair),
            ("DELETE", "/v1/windows/check/{id}"): here_only(self._dont_ask),
            ("GET", "/v1/windows"): manager_only(self._read),
            ("PATCH", "/v1/windows"): here_only(self._change),
            ("GET", "/v1/windows/menu"): manager_only(self._read_menu),
            ("PATCH", "/v1/windows/menu"): here_only(self._change_menu),
        }
        return {key: windows_only(handler, self._windows) for key, handler in routes.items()}

    def _state(self) -> dict[str, Any]:
        return {
            "start_with_windows": self._startup.is_enabled(),
            "open_with": {
                "on": self._settings.current.open_with_player,
                "available": self._open_with_available(),
            },
            "store_python": _store_python_box(),
            # The check after an update (app/services/self_check.py); null where this copy doesn't do it
            "check": self._check.view() if self._check is not None else None,
        }

    async def _read(self, request: Request) -> Reply:
        return Reply(200, self._state())

    async def _move_again(self, request: Request) -> Reply:
        """"Try moving again": the move to the normal Python is tried at the next start, which
        the PC's hidden server makes happen now where it can (`restarts`)."""
        from app.services import store_python

        if not store_python.ask_to_move_again():
            return error_reply(409, "failed", t(NO_MOVE_TEXT))
        restarts = self._restart()
        log.info("Moving to the normal Python asked for again from a device")
        return Reply(202, {"asked": True, "restarts": restarts})

    async def _install_again(self, request: Request) -> Reply:
        """"Install AirGrabber again": the installer's own PowerShell window opens and AirGrabber closes
        once this answer has left (app/services/reinstall.py)."""
        reinstall = self._reinstall
        begun = await reinstall.begin() if reinstall is not None else Begun.NOT_OFFERED
        if begun is Begun.STARTED:
            return Reply(202, {"started": True})
        return error_reply(409, "failed", t(BEGUN_WORDS[begun]))

    def _checker(self) -> SelfCheck | None:
        check = self._check
        return check if check is not None and check.available else None

    async def _check_now(self, request: Request) -> Reply:
        """"Check now": 202 `{"started": true}`; 409 `busy` while one goes; 409 `failed` where this copy doesn't check."""
        from app.services.self_check import NotOffered

        check = self._checker()
        if check is None:
            return error_reply(409, "failed", t(NO_CHECK_TEXT))
        try:
            started = check.check_now()
        except NotOffered:
            return error_reply(409, "failed", t(NO_CHECK_TEXT))
        if not started:
            return error_reply(409, "busy", t(CHECK_BUSY_TEXT))
        return Reply(202, {"started": True})

    async def _repair(self, request: Request) -> Reply:
        """"Repair": 202 `{"started": true}` (watch `GET /v1/windows`' `check`); 404 `no_longer_there` for an item that is
        not missing (or not known); 409 `busy` while a check or another repair goes."""
        from app.services.self_check import Busy, NoSuchItem

        check = self._checker()
        if check is None:
            return error_reply(409, "failed", t(NO_CHECK_TEXT))
        try:
            check.repair(request.query.get("id", ""))
        except NoSuchItem:
            return error_reply(404, "no_longer_there", t(NOT_MISSING_TEXT))
        except Busy:
            return error_reply(409, "busy", t(CHECK_BUSY_TEXT))
        return Reply(202, {"started": True})

    async def _dont_ask(self, request: Request) -> Reply:
        """"Don't ask again": 204; 404 `no_longer_there` for an item that is not missing (or not known)."""
        from app.services.self_check import NoSuchItem

        check = self._checker()
        if check is None:
            return error_reply(409, "failed", t(NO_CHECK_TEXT))
        try:
            check.dont_ask(request.query.get("id", ""))
        except NoSuchItem:
            return error_reply(404, "no_longer_there", t(NOT_MISSING_TEXT))
        return Reply(204, {})

    async def _change(self, request: Request) -> Reply:
        body = request.body
        try:
            start = _switch(body, "start_with_windows")
            open_with = _switch(body, "open_with")
        except ValueError:
            return bad_request()
        if body.keys() - {"start_with_windows", "open_with"}:
            return bad_request()
        async with self._changing:
            if open_with is not None and open_with != self._settings.current.open_with_player:
                await self._settings.update(open_with_player=open_with)
                await self._apply_open_with(open_with)
                log.info("Open with switched %s from a device", "on" if open_with else "off")
            if start is not None:
                problem = await self._set_start(start)
                if problem is not None:
                    return error_reply(409, "failed", problem)
        return Reply(200, self._state())

    async def _set_start(self, on: bool) -> str | None:
        """The shortcut first, then the setting stores its real state (the window's rule); a
        shortcut that couldn't be changed: the PC's sentence."""
        problem = None
        if on != self._startup.is_enabled():
            try:
                await self._startup.set_enabled(on)
            except StartupError as exc:
                problem = str(exc)
        real = self._startup.is_enabled()
        if self._settings.current.start_with_windows != real:
            await self._settings.update(start_with_windows=real)
        log.info("Start with Windows %s from a device", "on" if real else "off")
        return problem

    # -- the right-click menu --------------------------------------------------------------------

    async def _menu_state(self, names: list[str], chosen: list[str]) -> dict[str, Any]:
        from app.forge import context_menu

        state = await asyncio.to_thread(context_menu.menu_state, self._registry)
        shown = context_menu.menu_presets(names, chosen)
        return {
            "state": state.value,  # off, on, stale, other_copy, old_mediaforge
            "on": state.ours,
            "presets": [{"name": name, "ticked": name in shown} for name in names],
        }

    async def _read_menu(self, request: Request) -> Reply:
        services = self._forge.services
        if services is None:
            return _forge_starting()
        names = [preset.name for preset in await services.presets.list()]
        chosen = list(services.settings.current.context_menu_presets)
        return Reply(200, await self._menu_state(names, chosen))

    async def _change_menu(self, request: Request) -> Reply:
        """As the window's box: the presets ticked ([] stored when every one is), the menu
        written while on (also over another program's: the owner's own choice), removed while
        off when it starts this copy. On with no preset ticked is refused."""
        from app.forge import context_menu

        services = self._forge.services
        if services is None:
            return _forge_starting()
        body = request.body
        try:
            on = _switch(body, "on")
        except ValueError:
            return bad_request()
        ticked = body.get("presets")
        if body.keys() - {"on", "presets"} or (
            ticked is not None
            and (not isinstance(ticked, list) or not all(isinstance(n, str) for n in ticked))
        ):
            return bad_request()
        async with self._changing:
            names = [preset.name for preset in await services.presets.list()]
            stored = list(services.settings.current.context_menu_presets)
            if ticked is None:
                ticked = context_menu.menu_presets(names, stored)
            kept = [name for name in names if name in ticked]
            chosen = [] if len(kept) == len(names) else kept
            state = await asyncio.to_thread(context_menu.menu_state, self._registry)
            wanted_on = state.ours if on is None else on
            if wanted_on and names and not kept:
                return error_reply(400, "bad_request", t(PICK_ONE_TEXT))
            try:
                if chosen != stored:
                    await services.settings.update(context_menu_presets=chosen)
                if wanted_on and (on is not None or state.ours):
                    await asyncio.to_thread(
                        context_menu.write_menu, names, chosen, self._registry
                    )
                elif not wanted_on and state.ours:
                    await asyncio.to_thread(context_menu.remove_own, self._registry)
            except OSError as exc:
                log.error("The right-click menu couldn't be changed (%s)", type(exc).__name__)
                return error_reply(409, "failed", t(MENU_FAILED_TEXT))
            log.info("Right-click menu changed from a device: %d of %d presets", len(kept), len(names))
            return Reply(200, await self._menu_state(names, chosen))


# -- OpenSubtitles' allowance ---------------------------------------------------------------------


class PhoneSubtitleQuota:
    """`/v1/subtitles/quota`: Settings › Subtitles' "18 subtitle downloads left today"."""

    def __init__(self, forge: ForgeRuntime) -> None:
        self._forge = forge

    def routes(self) -> dict[tuple[str, str], Handler]:
        return {("GET", "/v1/subtitles/quota"): self._read}

    async def _read(self, request: Request) -> Reply:
        services = self._forge.services
        if services is None:
            return _forge_starting()
        quota = services.subtitles.quota
        return Reply(
            200,
            {
                "remaining": quota.remaining,  # null: OpenSubtitles hasn't said yet
                "allowed": quota.allowed,  # per day, when signed in
                "reset_at": quota.reset_at.isoformat() if quota.reset_at is not None else None,
            },
        )
