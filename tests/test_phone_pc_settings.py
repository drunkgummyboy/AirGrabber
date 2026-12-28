"""The rest of the PC's Settings for the desktop app (app/services/phone/pc_settings.py): the torrent
program, the phone connection's switch and code, Windows (Start with Windows, Open with, the
right-click menu) and the subtitle quota. Fakes for winget, qBittorrent, the Startup folder, the
registry and Forge: nothing here installs, writes the registry or touches this PC's Startup
folder. One test switches the real phone connection off through its own server."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any
from unittest import mock

from app.forge import context_menu
from app.forge.models.subtitles import SubtitleQuota
from app.i18n import t
from app.models import (
    PairedPhone,
    QBittorrentInstallResult,
    QBittorrentSetupResult,
    QBittorrentState,
    TorrentApp,
)
from app.services.phone.pc_settings import (
    PhonePhoneConnection,
    PhoneSubtitleQuota,
    PhoneTorrentApp,
    PhoneWindows,
)
from app.services.phone.server import Handler, Reply, Request
from app.services.phone.service import PairingUnavailable
from app.services import store_python
from app.services.startup import StartupError
from tests.forge.test_context_menu import FakeRegistry
from tests.test_phone_service import ServiceCase

NOW = datetime(2026, 11, 30, 12, 0, tzinfo=UTC)
HERE = "127.0.0.1"
ELSEWHERE = "192.168.1.20"
QB = TorrentApp(name="qBittorrent")


def phone(*, manager: bool = True) -> PairedPhone:
    return PairedPhone(
        id="d1", name="This PC", token_hash="0" * 64, profile_id=1, paired_at=NOW, manager=manager
    )


async def call(
    routes: dict[tuple[str, str], Handler],
    method: str,
    path: str,
    body: dict[str, Any] | None = None,
    *,
    peer: str = HERE,
    manager: bool = True,
) -> Reply:
    request = Request(method, path, {}, body or {}, phone(manager=manager), peer_address=peer)
    return await routes[(method, path)](request)


class FakeTorrentApp:
    def __init__(self) -> None:
        self.app: TorrentApp | None = QB
        self.quiet = False
        self.look: bool | None = True
        self.install_result = QBittorrentInstallResult.INSTALLED
        self.setups: list[QBittorrentSetupResult] = []
        self.installs: list[str] = []
        self.gate: asyncio.Event | None = None

    async def find(self) -> TorrentApp | None:
        return self.app

    async def qbittorrent_state(self) -> QBittorrentState | None:
        return QBittorrentState(exists=True, quiet=self.quiet, save_path="C:\\Downloads")

    async def qbittorrent_look(self) -> bool | None:
        return self.look

    async def install_qbittorrent(self) -> QBittorrentInstallResult:
        self.installs.append("install")
        if self.gate is not None:
            await self.gate.wait()
        return self.install_result

    async def reinstall_qbittorrent(self, *, clean: bool) -> QBittorrentInstallResult:
        self.installs.append(f"reinstall clean={clean}")
        return self.install_result

    async def set_up_qbittorrent(self) -> QBittorrentSetupResult:
        result = self.setups.pop(0) if self.setups else QBittorrentSetupResult.DONE
        if result in (QBittorrentSetupResult.DONE, QBittorrentSetupResult.ALREADY):
            self.quiet = True
        return result

    async def set_qbittorrent_look(self, on: bool) -> QBittorrentSetupResult:
        self.look = on
        return QBittorrentSetupResult.DONE

    # "Use qBittorrent instead" (3.31.0): Windows keeps `app`; `instead` once AirGrabber uses its own.
    instead = False
    may_switch = False
    again: int = 0

    def instead_of(self, app: TorrentApp | None) -> str | None:
        return app.name if self.instead and app is not None and app.name != "qBittorrent" else None

    def may_use_qbittorrent_instead(self, app: TorrentApp | None) -> bool:
        return self.may_switch and not self.instead

    async def install_for_airgrabber(self) -> QBittorrentInstallResult:
        self.installs.append("for airgrabber")
        if self.install_result is QBittorrentInstallResult.INSTALLED:
            self.instead = True
        return self.install_result

    async def use_windows_program_again(self) -> None:
        self.again += 1
        self.instead = False


class TorrentAppTests(ServiceCase):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        self.app = FakeTorrentApp()
        self.route = PhoneTorrentApp(self.app, retry_s=0, windows=lambda: True)  # type: ignore[arg-type]
        self.routes = self.route.routes()

    async def test_what_the_box_shows(self) -> None:
        reply = await call(self.routes, "GET", "/v1/torrent-app")
        self.assertEqual(reply.status, 200)
        self.assertEqual(reply.body["status"], "setup_needed")
        self.assertEqual(reply.body["program"], "qBittorrent")
        self.assertTrue(reply.body["reinstall_offered"])
        self.assertIsNone(reply.body["look"])  # only once set up
        self.app.quiet = True
        reply = await call(self.routes, "GET", "/v1/torrent-app")
        self.assertEqual((reply.body["status"], reply.body["look"]), ("ready", True))
        self.app.app = TorrentApp(name="Transmission")
        reply = await call(self.routes, "GET", "/v1/torrent-app")
        self.assertEqual(reply.body["status"], "found")
        self.assertFalse(reply.body["reinstall_offered"])
        self.app.app = None
        self.assertEqual((await call(self.routes, "GET", "/v1/torrent-app")).body["status"], "missing")

    async def test_use_qbittorrent_instead_and_back(self) -> None:
        """3.31.0's "Use qBittorrent instead" / "Use <program> again" (2026-12-01)."""
        self.app.app = TorrentApp(name="Deluge")
        refused = await call(self.routes, "POST", "/v1/torrent-app/use-instead")
        self.assertEqual((refused.status, refused.body["error"]), (409, "failed"))  # not offered here
        self.app.may_switch = True
        shown = (await call(self.routes, "GET", "/v1/torrent-app")).body
        self.assertEqual((shown["may_use_instead"], shown["instead_of"]), (True, None))
        started = await call(self.routes, "POST", "/v1/torrent-app/use-instead")
        self.assertEqual((started.status, started.body["status"]), (202, "installing"))
        await self.route.jobs.wait()
        self.assertEqual(self.app.installs, ["for airgrabber"])
        now = (await call(self.routes, "GET", "/v1/torrent-app")).body
        self.assertEqual((now["program"], now["instead_of"], now["status"]), ("qBittorrent", "Deluge", "ready"))
        self.assertEqual(now["last"]["action"], "use_instead")
        back = await call(self.routes, "POST", "/v1/torrent-app/use-again")
        self.assertEqual((back.status, back.body["instead_of"], back.body["program"]), (200, None, "Deluge"))
        far = await call(self.routes, "POST", "/v1/torrent-app/use-again", peer="192.168.1.9")
        self.assertEqual(far.status, 403)

    async def test_install_runs_in_the_background_then_sets_up(self) -> None:
        self.app.app = None
        self.app.gate = asyncio.Event()
        reply = await call(self.routes, "POST", "/v1/torrent-app/install")
        self.assertEqual((reply.status, reply.body["status"]), (202, "installing"))
        again = await call(self.routes, "POST", "/v1/torrent-app/install")  # one at a time
        self.assertEqual(again.body["status"], "installing")
        self.app.app = QB
        self.app.gate.set()
        await self.route.jobs.wait()
        self.assertEqual(self.app.installs, ["install"])
        reply = await call(self.routes, "GET", "/v1/torrent-app")
        self.assertEqual(reply.body["status"], "ready")
        self.assertEqual(
            reply.body["last"], {"action": "install", "result": "done", "installed": "installed"}
        )

    async def test_one_word_for_the_state_and_steps_for_a_job(self) -> None:
        """Contract part 39: `state`, `can_use_qbittorrent_instead`, `steps`."""
        shown = (await call(self.routes, "GET", "/v1/torrent-app")).body
        self.assertEqual((shown["state"], shown["steps"]), ("setup_needed", []))
        self.app.quiet = True
        self.assertEqual((await call(self.routes, "GET", "/v1/torrent-app")).body["state"], "ready")
        self.app.app = TorrentApp(name="Transmission")
        self.app.may_switch = True
        other = (await call(self.routes, "GET", "/v1/torrent-app")).body
        self.assertEqual((other["state"], other["can_use_qbittorrent_instead"]), ("other", True))
        self.app.app = None
        self.assertEqual((await call(self.routes, "GET", "/v1/torrent-app")).body["state"], "missing")
        self.app.gate = asyncio.Event()
        running = (await call(self.routes, "POST", "/v1/torrent-app/install")).body
        self.assertEqual(running["state"], "running")
        self.assertEqual(
            [(s["id"], s["state"]) for s in running["steps"]], [("install", "waiting"), ("setup", "pending")]
        )
        self.assertTrue(all(s["text"] for s in running["steps"]))
        self.app.app = QB
        self.app.gate.set()
        await self.route.jobs.wait()
        done = (await call(self.routes, "GET", "/v1/torrent-app")).body
        self.assertEqual(
            [(s["id"], s["state"]) for s in done["steps"]], [("install", "done"), ("setup", "done")]
        )

    async def test_steps_say_which_one_failed(self) -> None:
        self.app.install_result = QBittorrentInstallResult.DECLINED
        await call(self.routes, "POST", "/v1/torrent-app/install")
        await self.route.jobs.wait()
        steps = (await call(self.routes, "GET", "/v1/torrent-app")).body["steps"]
        self.assertEqual([(s["id"], s["state"]) for s in steps], [("install", "failed")])
        self.app.install_result = QBittorrentInstallResult.INSTALLED
        self.app.setups = [QBittorrentSetupResult.FAILED]
        await call(self.routes, "POST", "/v1/torrent-app/setup")  # a plain set-up: no install step
        await self.route.jobs.wait()
        steps = (await call(self.routes, "GET", "/v1/torrent-app")).body["steps"]
        self.assertEqual([(s["id"], s["state"]) for s in steps], [("setup", "failed")])

    async def test_a_failed_install_says_why(self) -> None:
        self.app.install_result = QBittorrentInstallResult.DECLINED
        await call(self.routes, "POST", "/v1/torrent-app/install")
        await self.route.jobs.wait()
        last = (await call(self.routes, "GET", "/v1/torrent-app")).body["last"]
        self.assertEqual(last, {"action": "install", "result": "declined"})

    async def test_reinstall_takes_repair_or_clean_start(self) -> None:
        self.assertEqual((await call(self.routes, "POST", "/v1/torrent-app/reinstall")).status, 400)
        await call(self.routes, "POST", "/v1/torrent-app/reinstall", {"clean": True})
        await self.route.jobs.wait()
        self.assertEqual(self.app.installs, ["reinstall clean=True"])

    async def test_setup_waits_while_qbittorrent_runs(self) -> None:
        self.app.setups = [QBittorrentSetupResult.RUNNING, QBittorrentSetupResult.DONE]
        await call(self.routes, "POST", "/v1/torrent-app/setup")
        await self.route.jobs.wait()
        last = (await call(self.routes, "GET", "/v1/torrent-app")).body["last"]
        self.assertEqual(last, {"action": "setup", "result": "done"})

    async def test_the_look(self) -> None:
        reply = await call(self.routes, "POST", "/v1/torrent-app/look", {"on": False})
        self.assertEqual(reply.status, 200)
        self.assertFalse(self.app.look)
        self.assertEqual((await call(self.routes, "POST", "/v1/torrent-app/look", {})).status, 400)

    async def test_only_a_manager_and_actions_only_from_this_pc(self) -> None:
        reply = await call(self.routes, "GET", "/v1/torrent-app", manager=False)
        self.assertEqual(reply.body["error"], "not_manager")
        reply = await call(self.routes, "POST", "/v1/torrent-app/install", peer=ELSEWHERE)
        self.assertEqual((reply.status, reply.body["error"]), (403, "not_local"))
        self.assertEqual(self.app.installs, [])
        reply = await call(self.routes, "GET", "/v1/torrent-app", peer=ELSEWHERE)
        self.assertEqual(reply.status, 200)  # reading is for any manager's device

    async def test_not_away_from_windows(self) -> None:
        routes = PhoneTorrentApp(self.app, windows=lambda: False).routes()  # type: ignore[arg-type]
        reply = await call(routes, "GET", "/v1/torrent-app")
        self.assertEqual((reply.status, reply.body["error"]), (409, "failed"))


class FakePhone:
    def __init__(self) -> None:
        self.on = True
        self.running = True
        self.port = 58760
        self.problem: str | None = None
        self.network_hint: str | None = "The network is Public."
        self.notice: str | None = None
        self.ever_started = True
        self.has_library = True
        self.switched: list[bool] = []
        self.checks = 0
        self.unavailable: str | None = None
        self.people = (SimpleNamespace(id=1), SimpleNamespace(id=2))
        self.made_for: list[int | None] = []

    async def set_on(self, on: bool) -> None:
        self.switched.append(on)
        self.on = on

    async def check_network(self) -> None:
        self.checks += 1

    def new_pairing_payload(self, profile_id: int | None = None) -> str:
        if self.unavailable is not None:
            raise PairingUnavailable(self.unavailable)
        self.made_for.append(profile_id)
        return '{"v":1,"code":"secret"}'


class PhoneConnectionTests(ServiceCase):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        self.phone = FakePhone()
        self.route = PhonePhoneConnection(lambda: self.phone, delay_s=0)  # type: ignore[arg-type,return-value]
        self.routes = self.route.routes()

    async def test_what_the_page_shows(self) -> None:
        reply = await call(self.routes, "GET", "/v1/phone-connection")
        self.assertEqual(
            reply.body,
            {
                "on": True,
                "running": True,
                "port": 58760,
                "problem": None,
                "network_hint": "The network is Public.",
                "notice": None,
                "first_time": False,
                "has_library": True,
            },
        )

    async def test_the_switch_answers_first_then_switches(self) -> None:
        reply = await call(self.routes, "PATCH", "/v1/phone-connection", {"on": False})
        self.assertEqual((reply.status, reply.body["on"]), (202, False))
        self.assertEqual(self.phone.switched, [])  # not yet: the answer goes out first
        await asyncio.sleep(0.01)
        await self.route.jobs.wait()
        self.assertEqual(self.phone.switched, [False])
        await call(self.routes, "PATCH", "/v1/phone-connection", {"on": True})
        await asyncio.sleep(0.01)
        await self.route.jobs.wait()
        self.assertEqual((self.phone.switched, self.phone.checks), ([False, True], 1))

    async def test_what_makes_no_sense(self) -> None:
        for body in ({}, {"on": "yes"}, {"on": True, "port": 1}):
            reply = await call(self.routes, "PATCH", "/v1/phone-connection", body)
            self.assertEqual(reply.status, 400, body)

    async def test_a_pairing_code_only_on_this_pc(self) -> None:
        reply = await call(self.routes, "POST", "/v1/phone-connection/code")
        self.assertEqual(reply.body, {"payload": '{"v":1,"code":"secret"}', "seconds": 300})
        reply = await call(self.routes, "POST", "/v1/phone-connection/code", peer=ELSEWHERE)
        self.assertEqual(reply.status, 403)
        self.phone.unavailable = "Turn the phone connection on first."
        reply = await call(self.routes, "POST", "/v1/phone-connection/code")
        self.assertEqual((reply.status, reply.body["message"]), (409, "Turn the phone connection on first."))

    async def test_a_code_for_a_person(self) -> None:
        reply = await call(self.routes, "POST", "/v1/phone-connection/code", {"profile_id": 2})
        self.assertEqual((reply.status, self.phone.made_for), (200, [2]))
        reply = await call(self.routes, "POST", "/v1/phone-connection/code", {"profile_id": 9})
        self.assertEqual((reply.status, self.phone.made_for), (400, [2]))

    async def test_the_log_never_gets_the_code(self) -> None:
        with self.assertLogs("app.services.phone.pc_settings", "INFO") as logs:
            await call(self.routes, "POST", "/v1/phone-connection/code")
        self.assertNotIn("secret", "\n".join(logs.output))

    async def test_checking_the_network_again(self) -> None:
        await call(self.routes, "POST", "/v1/phone-connection/check")
        self.assertEqual(self.phone.checks, 1)


class RealSwitchTests(ServiceCase):
    async def test_switching_off_through_its_own_server_still_answers(self) -> None:
        routes: dict[tuple[str, str], Handler] = {}
        self.service = self.make_service(routes)
        switch = PhonePhoneConnection(lambda: self.service, delay_s=0.05)
        routes.update(switch.routes())
        await self.service.set_on(True)
        _, manager = await self.pair("Sam's phone")
        status, body = await self.ask(
            "PATCH", "/v1/phone-connection", {"on": False}, token=manager["token"]
        )
        self.assertEqual((status, body["on"]), (202, False))
        await asyncio.sleep(0.1)
        await switch.jobs.wait()
        self.assertFalse(self.settings.current.phone_connection_on)
        self.assertFalse(self.service.running)


class FakeStartup:
    def __init__(self) -> None:
        self.enabled = False
        self.fails = False

    def is_enabled(self) -> bool:
        return self.enabled

    async def set_enabled(self, on: bool) -> None:
        if self.fails:
            raise StartupError("AirGrabber could not be added to Windows startup.")
        self.enabled = on


def forge_runtime(names: list[str], chosen: list[str]) -> Any:
    """A running Forge with these presets and the menu's chosen ones."""
    stored = SimpleNamespace(context_menu_presets=list(chosen))
    settings = SimpleNamespace(current=stored)

    async def update(**changes: Any) -> None:
        for key, value in changes.items():
            setattr(stored, key, value)

    settings.update = update
    presets = SimpleNamespace(list=mock.AsyncMock(return_value=[SimpleNamespace(name=n) for n in names]))
    quota = SubtitleQuota(remaining=18, allowed=20, reset_at=NOW)
    services = SimpleNamespace(presets=presets, settings=settings, subtitles=SimpleNamespace(quota=quota))
    return SimpleNamespace(services=services)


class WindowsTests(ServiceCase):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        self.startup = FakeStartup()
        self.applied: list[bool] = []

        async def apply(on: bool) -> None:
            self.applied.append(on)

        self.registry = FakeRegistry()
        self.forge = forge_runtime(["TV Show", "Movie", "Anime"], [])
        self.restarts = 0
        self.restart_result = True

        def restart() -> bool:
            self.restarts += 1
            return self.restart_result

        self.restart = restart
        self.routes = PhoneWindows(
            self.settings,
            self.forge,
            startup=self.startup,
            apply_open_with=apply,
            open_with_available=lambda: True,
            registry=self.registry,
            windows=lambda: True,
            restart=self.restart,
        ).routes()

    async def test_start_with_windows_and_open_with(self) -> None:
        reply = await call(self.routes, "GET", "/v1/windows")
        self.assertEqual(
            reply.body,
            {
                "start_with_windows": False,
                "open_with": {"on": True, "available": True},  # on by default
                "store_python": None,
                "check": None,  # the check after an update: not given to this fixture (test_phone_self_check.py)
            },
        )
        reply = await call(
            self.routes, "PATCH", "/v1/windows", {"start_with_windows": True, "open_with": False}
        )
        self.assertEqual(reply.status, 200)
        self.assertTrue(self.startup.enabled)
        self.assertTrue(self.settings.current.start_with_windows)
        self.assertEqual(self.applied, [False])
        self.assertFalse(self.settings.current.open_with_player)
        await call(self.routes, "PATCH", "/v1/windows", {"open_with": False})  # as it is
        self.assertEqual(self.applied, [False])

    async def test_the_stores_python_gets_the_windows_warning_box(self) -> None:
        """2026-12-07: Settings' box "Install AirGrabber again" with the line to run."""
        with mock.patch.object(store_python, "blocked", lambda: True):
            reply = await call(self.routes, "GET", "/v1/windows")
        self.assertEqual(
            reply.body["store_python"],
            {
                "title": t(store_python.STORE_PYTHON_TITLE),
                "text": t(store_python.STORE_PYTHON_TEXT),
                "how": t(store_python.INSTALL_HOW),
                "line": store_python.INSTALL_LINE,
                "failed": None,
                "can_move": False,
            },
        )

    async def test_a_failed_move_says_why_and_offers_another_try(self) -> None:
        """2026-12-22: the move off the Store's Python failed (app/store_move.py)."""
        from app.store_move import Failure, Report

        report = Report(Failure.PACKAGES, "title", "The parts couldn't be installed.", False)
        with (
            mock.patch.object(store_python, "blocked", lambda: True),
            mock.patch.object(store_python, "move_report", lambda root=None: report),
        ):
            reply = await call(self.routes, "GET", "/v1/windows")
        box = reply.body["store_python"]
        self.assertEqual((box["failed"], box["can_move"]), ("The parts couldn't be installed.", True))

    async def test_the_move_is_asked_for_again_and_the_server_restarts(self) -> None:
        asked: list[str] = []

        def ask(root: object = None) -> bool:
            asked.append("asked")
            return True

        with mock.patch.object(store_python, "ask_to_move_again", ask):
            reply = await call(self.routes, "POST", "/v1/windows/store-python/move")
        self.assertEqual((reply.status, reply.body), (202, {"asked": True, "restarts": True}))
        self.assertEqual((asked, self.restarts), (["asked"], 1))

    async def test_nothing_to_move_again_is_a_plain_sentence(self) -> None:
        with mock.patch.object(store_python, "ask_to_move_again", lambda root=None: False):
            reply = await call(self.routes, "POST", "/v1/windows/store-python/move")
        self.assertEqual((reply.status, reply.body["error"]), (409, "failed"))
        self.assertEqual(self.restarts, 0)

    async def test_without_a_hidden_server_the_next_start_does_it(self) -> None:
        self.restart_result = False
        with mock.patch.object(store_python, "ask_to_move_again", lambda root=None: True):
            reply = await call(self.routes, "POST", "/v1/windows/store-python/move")
        self.assertEqual(reply.body, {"asked": True, "restarts": False})

    async def test_a_shortcut_that_cant_be_changed(self) -> None:
        self.startup.fails = True
        reply = await call(self.routes, "PATCH", "/v1/windows", {"start_with_windows": True})
        self.assertEqual((reply.status, reply.body["error"]), (409, "failed"))
        self.assertIn("Windows startup", reply.body["message"])
        self.assertFalse(self.settings.current.start_with_windows)

    async def test_changes_only_from_this_pc(self) -> None:
        reply = await call(self.routes, "PATCH", "/v1/windows", {"open_with": False}, peer=ELSEWHERE)
        self.assertEqual(reply.status, 403)
        self.assertEqual(self.applied, [])
        for body in ({"open_with": 1}, {"start": True}):
            self.assertEqual((await call(self.routes, "PATCH", "/v1/windows", body)).status, 400)

    async def test_the_right_click_menu(self) -> None:
        reply = await call(self.routes, "GET", "/v1/windows/menu")
        self.assertEqual(reply.body["state"], "off")
        self.assertFalse(reply.body["on"])
        self.assertEqual([p["ticked"] for p in reply.body["presets"]], [True, True, True])
        reply = await call(
            self.routes, "PATCH", "/v1/windows/menu", {"on": True, "presets": ["Movie"]}
        )
        self.assertEqual(reply.status, 200, reply.body)
        self.assertTrue(reply.body["on"])
        self.assertEqual([p["ticked"] for p in reply.body["presets"]], [False, True, False])
        self.assertEqual(self.forge.services.settings.current.context_menu_presets, ["Movie"])
        self.assertTrue(context_menu.menu_state(self.registry).ours)
        reply = await call(self.routes, "PATCH", "/v1/windows/menu", {"on": False})
        self.assertEqual(reply.body["state"], "off")

    async def test_every_preset_ticked_is_stored_as_none(self) -> None:
        await call(
            self.routes, "PATCH", "/v1/windows/menu", {"on": True, "presets": ["Anime", "Movie", "TV Show"]}
        )
        self.assertEqual(self.forge.services.settings.current.context_menu_presets, [])

    async def test_on_with_no_preset_is_refused(self) -> None:
        reply = await call(self.routes, "PATCH", "/v1/windows/menu", {"on": True, "presets": []})
        self.assertEqual(reply.status, 400)
        self.assertEqual(self.registry.writes, 0)

    async def test_another_programs_menu_is_left_alone_unless_asked(self) -> None:
        self.registry.put(
            context_menu.build_entries(["X"], ["C:\\Old\\mediaforge.exe"], "icon")
        )
        await call(self.routes, "PATCH", "/v1/windows/menu", {"presets": ["Movie"]})
        self.assertEqual(self.registry.writes, 0)

    async def test_a_registry_that_refuses(self) -> None:
        self.registry.fail_writes = True
        reply = await call(self.routes, "PATCH", "/v1/windows/menu", {"on": True})
        self.assertEqual((reply.status, reply.body["error"]), (409, "failed"))

    async def test_the_menu_waits_for_forge(self) -> None:
        self.forge.services = None
        reply = await call(self.routes, "GET", "/v1/windows/menu")
        self.assertEqual((reply.status, reply.body["error"]), (503, "forge_starting"))


class QuotaTests(ServiceCase):
    async def test_downloads_left_today(self) -> None:
        forge = forge_runtime([], [])
        routes = PhoneSubtitleQuota(forge).routes()
        reply = await call(routes, "GET", "/v1/subtitles/quota")
        self.assertEqual(
            reply.body, {"remaining": 18, "allowed": 20, "reset_at": "2026-11-30T12:00:00+00:00"}
        )
        forge.services = None
        self.assertEqual((await call(routes, "GET", "/v1/subtitles/quota")).status, 503)
