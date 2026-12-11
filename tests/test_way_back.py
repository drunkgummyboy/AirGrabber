"""The way back to the old window and forward again (docs/companion/2026-12-11-way-back-contract.md):
one file in the install folder says which; main.py, the desktop app's service and the route follow it.
No program is started and the registry is never touched."""

from __future__ import annotations

import asyncio
import base64
import os
import subprocess
import sys
import tempfile
import unittest
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from unittest import mock

import httpx

import main
from app import desktop_install as files
from app.config import DATA_DIR_ENV
from app.models import PairedPhone
from app.services import desktop_app, startup
from app.services.desktop_app import DesktopAppService
from app.services.phone import server_control, way_back
from app.services.phone.server import Reply, Request
from app.services.phone.server_control import ServerControl
from app.services.phone.way_back import WayBack
from tests.test_desktop_install import put_app

NOW = datetime(2026, 12, 11, 9, 0, tzinfo=UTC)
PATH = "/v1/desktop/way-back"


def phone(manager: bool = True) -> PairedPhone:
    return PairedPhone(
        id="dev1", name="This PC", token_hash="h", profile_id=1, paired_at=NOW, manager=manager
    )


def make_install(case: unittest.TestCase, *, with_app: bool = True) -> Path:
    folder = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
    case.addCleanup(folder.cleanup)
    install = Path(folder.name) / "AirGrabber"
    install.mkdir()
    (install / "main.py").write_text("", encoding="utf-8")
    if with_app:
        put_app(install / files.DESKTOP_DIR, "0.22.0")
    return install


class ChoiceTests(unittest.TestCase):
    def test_one_file_says_which(self) -> None:
        install = make_install(self)
        self.assertFalse(files.window_chosen(install))
        self.assertTrue(files.opens_app(install))
        self.assertTrue(files.choose_window(install, True))
        self.assertTrue((install / ".use-window").is_file())
        self.assertTrue(files.window_chosen(install))
        self.assertFalse(files.opens_app(install))
        self.assertTrue(files.present(install))  # nothing was taken away
        self.assertTrue(files.choose_window(install, False))
        self.assertTrue(files.choose_window(install, False))  # twice is fine
        self.assertTrue(files.opens_app(install))

    def test_a_choice_that_cant_be_saved(self) -> None:
        install = make_install(self)
        with mock.patch.object(Path, "write_text", side_effect=PermissionError), self.assertLogs(files.log) as logs:
            self.assertFalse(files.choose_window(install, True))
        self.assertNotIn(str(install), " ".join(logs.output))

    def test_only_this_installs_registry_mark_is_removed(self) -> None:
        install = make_install(self)
        other = r"C:\Elsewhere\AirGrabber\desktop\AirGrabber.exe"
        for value, removed in ((str(files.exe(install)).upper(), True), (other, False), (None, False)):
            with self.subTest(value=value):
                deleted: list[str] = []
                found = files.forget_app_mark(install, read=lambda _name: value, delete=deleted.append)
                if os.name == "nt":
                    self.assertEqual((found, deleted), (removed, ["DesktopApp"] if removed else []))


class RouteTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.install = make_install(self)
        self.control = ServerControl()
        with (
            mock.patch.object(sys, "platform", "win32"),
            mock.patch.object(server_control, "in_image", return_value=False),
        ):
            self.control.attach(lambda _restart: None)
        self.done: list[str] = []
        self.started: list[tuple[list[str], Path]] = []
        patcher = mock.patch.object(way_back, "STOP_DELAY_S", 0.01)
        patcher.start()
        self.addCleanup(patcher.stop)

    def make(self, install: Path | None = None, control: ServerControl | None = None) -> WayBack:
        async def tray() -> None:
            self.done.append("tray")

        return WayBack(
            install or self.install,
            control or self.control,
            keep_tray=tray,
            forget_mark=lambda _dir: self.done.append("mark"),
            start=lambda command, folder: self.started.append((command, folder)),
        )

    async def ask(self, back: WayBack, *, peer: str = "127.0.0.1", manager: bool = True) -> Reply:
        handler = back.routes()[("POST", PATH)]
        return await handler(Request("POST", PATH, {}, {}, phone(manager), peer_address=peer))

    async def test_chosen_marked_and_the_window_started_after_the_answer(self) -> None:
        back = self.make()
        self.assertEqual(back.hello(), {})
        with self.assertLogs(way_back.log) as logs:
            reply = await self.ask(back)
        self.assertEqual((reply.status, reply.body), (202, {}))
        self.assertTrue(files.window_chosen(self.install))
        self.assertEqual(self.done, ["mark", "tray"])
        self.assertEqual(self.started, [])  # the answer leaves first
        await asyncio.sleep(0.05)
        ((command, folder),) = self.started
        self.assertEqual(command[1:], [str(self.install / "main.py")])  # no --server: the window
        self.assertEqual(folder, self.install)
        self.assertNotIn(str(self.install), " ".join(logs.output))
        self.assertIsNone(back.hello())  # nothing left to go back from
        self.assertEqual((await self.ask(back)).status, 409)

    async def test_only_this_pc_and_managers(self) -> None:
        back = self.make()
        refused = await self.ask(back, peer="192.168.1.20")
        self.assertEqual((refused.status, refused.body["error"]), (403, "not_local"))
        refused = await self.ask(back, manager=False)
        self.assertEqual((refused.status, refused.body["error"]), (403, "not_manager"))
        self.assertFalse(files.window_chosen(self.install))

    async def test_not_offered_without_the_app_or_off_the_hidden_server(self) -> None:
        for back in (self.make(make_install(self, with_app=False)), self.make(control=ServerControl())):
            self.assertIsNone(back.hello())
            reply = await self.ask(back)
            self.assertEqual((reply.status, reply.body["error"]), (409, "failed"))
        self.assertEqual(self.done, [])

    async def test_nothing_changes_when_it_cant_be_saved(self) -> None:
        with mock.patch.object(files, "choose_window", return_value=False):
            reply = await self.ask(self.make())
        self.assertEqual((reply.status, reply.body["error"]), (500, "failed"))
        await asyncio.sleep(0.05)
        self.assertEqual((self.done, self.started), ([], []))

    async def test_a_startup_shortcut_that_fails_doesnt_stop_it(self) -> None:
        async def fails() -> None:
            raise OSError("C:\\secret")

        back = WayBack(
            self.install, self.control, keep_tray=fails, forget_mark=lambda _dir: None,
            start=lambda command, folder: self.started.append((command, folder)),
        )
        with self.assertLogs(way_back.log) as logs:
            self.assertEqual((await self.ask(back)).status, 202)
        await asyncio.sleep(0.05)
        self.assertEqual(len(self.started), 1)
        self.assertNotIn("secret", " ".join(logs.output))

    async def test_start_with_windows_goes_back_to_the_tray(self) -> None:
        for on in (True, False):
            with (
                self.subTest(on=on),
                mock.patch.object(startup, "is_enabled", return_value=on),
                mock.patch.object(startup, "set_enabled") as set_enabled,
            ):
                await way_back.keep_tray()
                if on:
                    set_enabled.assert_awaited_once_with(True)  # server=False: --tray
                else:
                    set_enabled.assert_not_called()


class DesktopServiceTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.install = make_install(self)
        self.data = self.install.parent / "data"
        self.data.mkdir()
        self.registry = {"DesktopApp": str(files.exe(self.install))}
        self.started: list[list[str]] = []
        self.marked: list[bool] = []
        http = httpx.AsyncClient(transport=httpx.MockTransport(lambda _r: httpx.Response(404)))
        self.addAsyncCleanup(http.aclose)
        self.service = DesktopAppService(
            http,
            self.install,
            self.data,
            server_start=lambda: {"program": "pythonw.exe", "arguments": ["main.py", "--server"], "folder": "."},
            running=lambda _dir: False,
            start=lambda command, _folder: self.started.append(command),
            write_registry=self.registry.__setitem__,
            read_registry=self.registry.get,
            delete_registry=self.delete_value,
            enabled=True,
            marks=True,
        )

        async def on_marked() -> None:
            self.marked.append(True)

        self.service.on_marked = on_marked
        files.choose_window(self.install, True)

    def delete_value(self, name: str) -> None:
        del self.registry[name]

    async def test_the_window_keeps_its_choice(self) -> None:
        staging = self.install / files.STAGING_DIR
        put_app(staging / files.NEW_DIR, "0.23.0")
        (staging / files.READY_FILE).write_text("0.23.0", encoding="utf-8")
        self.assertIsNone(self.service.hello())  # no app waits for a Restart
        (self.data / files.RESTART_FILE).write_text('{"window": true}', encoding="utf-8")
        self.assertFalse(await self.service.restart_if_asked())
        self.assertEqual(self.started, [])
        self.assertFalse((self.data / files.RESTART_FILE).exists())
        with self.assertLogs(desktop_app.log, "INFO"):
            await self.service.check()  # an update's app still goes in place, unopened
        self.assertEqual(self.marked, [])
        self.assertNotIn("DesktopApp", self.registry)
        self.assertIn("ServerStart", self.registry)  # the app's own icon needs it
        self.assertTrue(files.window_chosen(self.install))

    async def test_forward_again_marks_the_app(self) -> None:
        files.choose_window(self.install, False)
        del self.registry["DesktopApp"]
        with self.assertLogs(desktop_app.log, "INFO"):
            await self.service.mark_now()
        self.assertEqual(self.registry["DesktopApp"], str(files.exe(self.install)))
        self.assertEqual(self.marked, [True])


class MainSwitchTests(unittest.TestCase):
    def setUp(self) -> None:
        # No test here may reach the real app: the package check stops a start, and running it is
        # an error (a plain start with the window chosen goes all the way there).
        self.install = make_install(self)
        self.data = self.install.parent / "data"
        self.patch(mock.patch.dict(os.environ, {DATA_DIR_ENV: str(self.data)}))
        self.patch(mock.patch.object(main, "_install_dir", return_value=self.install))
        self.patch(mock.patch.object(main, "configure_logging"))
        self.patch(mock.patch.object(main, "set_process_app_id"))
        self.patch(mock.patch.object(main, "before_start", return_value=False))
        self.requirements = self.patch(mock.patch.object(main, "ensure_requirements", return_value=False))
        for name in ("_run", "_run_server"):
            self.patch(mock.patch.object(main, name, side_effect=AssertionError("no app")))
        self.patch(mock.patch.object(main, "SWITCH_WAIT_S", 0.0))
        self.started = self.patch(mock.patch.object(files, "start_detached"))
        self.forgot = self.patch(mock.patch.object(files, "forget_app_mark"))
        self.tray = self.patch(mock.patch.object(way_back, "keep_tray"))
        self.lock = mock.MagicMock()
        self.lock.acquire.return_value = True
        self.patch(mock.patch.object(main, "InstanceLock", return_value=self.lock))

    def patch(self, patcher: Any) -> Any:
        started = patcher.start()
        self.addCleanup(patcher.stop)
        return started

    def main(self, *argv: str) -> int:
        with mock.patch.object(sys, "argv", ["main.py", *argv]):
            return main.main()

    def plain_start(self) -> list[Any]:
        return [mock.call([sys.executable, str(self.install / "main.py")], self.install)]

    def test_to_the_window(self) -> None:
        self.assertEqual(self.main("--switch-to", "window"), 0)
        self.assertTrue(files.window_chosen(self.install))
        self.forgot.assert_called_once_with(self.install)
        self.tray.assert_awaited_once()
        self.assertEqual(self.started.call_args_list, self.plain_start())

    def test_to_the_app_once_the_window_has_closed(self) -> None:
        files.choose_window(self.install, True)
        self.assertEqual(self.main("--switch-to", "app"), 0)
        self.assertFalse(files.window_chosen(self.install))
        self.lock.acquire.assert_called()
        self.lock.release.assert_called()
        self.assertEqual(self.started.call_args_list, self.plain_start())

    def test_a_window_that_stays_open_is_not_waited_for_forever(self) -> None:
        self.lock.acquire.return_value = False
        self.assertEqual(self.main("--switch-to", "app"), 0)
        self.assertEqual(self.started.call_args_list, self.plain_start())

    def test_nothing_to_switch_to(self) -> None:
        self.assertEqual(self.main("--switch-to", "tablet"), 1)
        self.assertEqual(self.main("--switch-to"), 1)
        with mock.patch.object(files, "present", return_value=False):
            self.assertEqual(self.main("--switch-to", "window"), 1)
        self.assertFalse(files.window_chosen(self.install))
        self.started.assert_not_called()

    def test_with_the_window_chosen_the_commands_go_to_the_window(self) -> None:
        files.choose_window(self.install, True)
        film = str(self.install / "film.mkv")
        with mock.patch.object(main, "_with_desktop_app", side_effect=AssertionError("not the app")):
            for argv in (("--forge", film), ("--play", film)):  # handed to a running window
                with self.subTest(argv=argv), mock.patch.object(main, "hand_over", return_value=None) as handed:
                    self.assertEqual(self.main(*argv), 0)
                    handed.assert_called_once()
            plain: tuple[tuple[str, ...], ...] = ((), ("--tray",))
            for words in plain:  # on to the window (stopped at the package check)
                self.requirements.reset_mock()
                with self.subTest(argv=words):
                    self.assertEqual(self.main(*words), 1)
                    self.requirements.assert_called_once()
        self.started.assert_not_called()  # neither the app nor the server


# The uninstaller's desktop-app step with the registry and the processes stubbed.
_UNINSTALL = """
$ErrorActionPreference = 'Stop'
$tokens = $null; $errors = $null
$ast = [System.Management.Automation.Language.Parser]::ParseFile($env:AG_UNINSTALLER, [ref]$tokens, [ref]$errors)
$isFunction = { param($node) $node -is [System.Management.Automation.Language.FunctionDefinitionAst] }
foreach ($function in $ast.FindAll($isFunction, $false)) {
    if (@('Normalize-Path', 'Remove-DesktopApp') -contains $function.Name) {
        . ([scriptblock]::Create($function.Extent.Text))
    }
}
function Get-Process { }
function Stop-Process { throw 'never' }
$global:removed = @()
function Get-ItemProperty { return [pscustomobject]@{ DesktopApp = $null; ServerStart = $env:AG_START } }
function Remove-ItemProperty { param($LiteralPath, $Name) $global:removed += $Name }
Remove-DesktopApp $env:AG_INSTALL
'R:' + ($global:removed -join ',')
"""


@unittest.skipUnless(sys.platform == "win32", "Windows PowerShell is Windows-only")
class UninstallerTests(unittest.TestCase):
    def removed(self, start: str) -> str:
        env = os.environ | {
            "AG_UNINSTALLER": str(Path(__file__).resolve().parent.parent / "app" / "uninstall.ps1"),
            "AG_INSTALL": r"C:\Programs\AirGrabber",
            "AG_START": start,
        }
        encoded = base64.b64encode(_UNINSTALL.encode("utf-16-le")).decode()
        done = subprocess.run(
            ["powershell", "-NoProfile", "-NonInteractive", "-EncodedCommand", encoded],
            env=env, capture_output=True, text=True, timeout=60, check=True,
        )
        (line,) = [line for line in done.stdout.splitlines() if line.startswith("R:")]
        return line[2:]

    def test_the_start_command_left_by_the_window_choice_goes_too(self) -> None:
        mine = r'"C:\Python313\pythonw.exe" "C:\Programs\AirGrabber\main.py" --server'
        other = r'"C:\Python313\pythonw.exe" "C:\Programs\AirGrabber Nightwatch\main.py" --server'
        self.assertEqual(self.removed(mine), "ServerStart")
        self.assertEqual(self.removed(other), "")


if __name__ == "__main__":
    unittest.main()
