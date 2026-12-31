"""Install AirGrabber again (app/services/reinstall.py, `POST /v1/windows/reinstall`, Settings' button): what
the installer's window runs, who may ask, and that nothing here ever starts PowerShell or install.ps1 (the window
start is a fake: tests/__init__.py refuses the real one)."""

from __future__ import annotations

import asyncio
import re
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest import mock

from app import identity
from app.models import DownloadMode, Settings
from app.services import reinstall
from app.services.phone import server_control
from app.services.phone.pc_settings import PhoneWindows
from app.services.phone.server_control import ServerControl
from app.services.reinstall import Begun, ReinstallService, script, switches
from app.services.updates import BRANCH, GITHUB_REPO
from tests.test_phone_pc_settings import call
from tests.test_phone_pc_settings import forge_runtime


def settings_of(**changes: Any) -> Any:
    return SimpleNamespace(current=Settings(**changes))


class ScriptTests(unittest.TestCase):
    def test_it_runs_the_installer_of_the_branch_the_updater_reads(self) -> None:
        text = script(())
        self.assertIn(f"https://raw.githubusercontent.com/{GITHUB_REPO}/{BRANCH}/install.ps1", text)
        self.assertIn("[scriptblock]::Create((irm ", text)

    def test_it_waits_for_what_runs_from_the_install_folder_with_a_time_limit(self) -> None:
        text = script(())
        self.assertIn("Win32_Process", text)
        self.assertIn(r"'Programs\AirGrabber'", text)
        self.assertIn("$_.ProcessId -ne $PID", text)  # not itself
        self.assertIn(f"AddSeconds({reinstall.WAIT_LIMIT_S})", text)
        # The installer is run only after the wait, and a copy still open stops it with a line to read.
        self.assertLess(text.index("Win32_Process"), text.index("[scriptblock]::Create"))
        self.assertIn("still open", text)

    def test_the_switches_come_after_the_installer(self) -> None:
        text = script(("-NoQBittorrent", "-NoProwlarr"))
        self.assertTrue(text.rstrip().endswith("-NoQBittorrent -NoProwlarr }"))

    def test_a_beta_copy_asks_the_beta_installer_first_and_the_releases_when_that_is_not_there(self) -> None:
        text = script(("-NoProwlarr", "-Beta"))
        beta = f"https://raw.githubusercontent.com/{GITHUB_REPO}/beta/install.ps1"
        main = f"https://raw.githubusercontent.com/{GITHUB_REPO}/{BRANCH}/install.ps1"
        self.assertIn(f"try {{ irm '{beta}' }} catch {{ irm '{main}' }}", text)
        self.assertTrue(text.rstrip().endswith("-NoProwlarr -Beta }"))
        self.assertNotIn('"', text)
        self.assertNotIn("\n", text)
        text.encode("ascii")
        self.assertIsNone(re.search(r"(?<![\w$-])exit\b", text))

    def test_without_beta_nothing_of_it_is_in_the_command(self) -> None:
        text = script(("-NoProwlarr",))
        self.assertNotIn("/beta/", text)
        self.assertNotIn("-Beta", text)
        self.assertNotIn("catch { irm", text)

    def test_it_is_windows_powershell_5_1_text_with_no_user_data(self) -> None:
        text = script(("-NoProwlarr",))
        text.encode("ascii")
        self.assertNotIn("&&", text)
        self.assertNotIn("||", text)
        self.assertNotIn("??", text)
        self.assertIsNone(re.search(r"(?<![\w$-])exit\b", text))
        self.assertNotIn('"', text)  # single quotes only: it travels as one argument
        self.assertNotIn("\n", text)

    def test_a_folder_that_only_starts_the_same_way_is_not_waited_for(self) -> None:
        # 'Programs\AirGrabber Nightwatch' must not count: the prefix ends with a backslash.
        self.assertIn("+ '\\'", script(()))


class SwitchTests(unittest.TestCase):
    def test_nothing_is_left_out_by_default(self) -> None:
        self.assertEqual(switches(settings_of()), ())

    def test_downloads_on_another_computer_mean_no_qbittorrent_here(self) -> None:
        self.assertEqual(switches(settings_of(download_mode=DownloadMode.REMOTE)), ("-NoQBittorrent",))

    def test_no_prowlarr_of_its_own_stays_off(self) -> None:
        self.assertEqual(switches(settings_of(prowlarr_builtin=False)), ("-NoProwlarr",))

    def test_a_copy_that_chose_beta_stays_beta(self) -> None:
        self.assertEqual(switches(settings_of(), beta=True), ("-Beta",))
        self.assertEqual(
            switches(settings_of(prowlarr_builtin=False), beta=True), ("-NoProwlarr", "-Beta")
        )  # always last
        self.assertEqual(switches(settings_of(), beta=False), ())

    def test_both_and_never_vlc(self) -> None:
        chosen = switches(settings_of(download_mode=DownloadMode.REMOTE, prowlarr_builtin=False))
        self.assertEqual(chosen, ("-NoQBittorrent", "-NoProwlarr"))
        self.assertNotIn("-NoVLC", chosen)


class InstallCase(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.install = Path(self.folder.name) / "Programs" / "AirGrabber"
        self.install.mkdir(parents=True)
        self.data = Path(self.folder.name) / "data"
        self.data.mkdir()
        self.started: list[tuple[list[str], str]] = []
        self.stopped = 0
        self.stop_works = True
        self.player = False
        self.windows = True
        self.installable = True
        self.start_error: OSError | None = None
        for patcher in (
            mock.patch.object(reinstall, "start_window", self.start_window),
            mock.patch.object(reinstall, "default_install_dir", lambda environ=None: self.install),
            mock.patch.object(reinstall, "in_image", lambda: False),
            mock.patch.object(identity, "TEST_COPY", False),
            mock.patch.object(reinstall, "QUIT_DELAY_S", 0.01),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)
        self.service = self.make(settings_of())

    def start_window(self, argv: list[str], folder: str) -> None:
        if self.start_error is not None:
            raise self.start_error
        self.started.append((argv, folder))

    def stop(self) -> bool:
        self.stopped += 1
        return True

    def make(self, settings: Any) -> ReinstallService:
        return ReinstallService(
            settings,
            SimpleNamespace(installable=self.installable),  # type: ignore[arg-type]
            self.stop,
            lambda: self.stop_works,
            install_dir=self.install,
            windows=lambda: self.windows,
            player_open=lambda: self.player,
            data_dir=self.data,
        )


class AvailabilityTests(InstallCase):
    async def test_it_is_offered_on_an_installed_copy_that_can_end_itself(self) -> None:
        self.assertTrue(self.service.available)

    async def test_not_away_from_windows(self) -> None:
        self.windows = False
        self.assertFalse(self.service.available)

    async def test_not_in_the_image(self) -> None:
        with mock.patch.object(reinstall, "in_image", lambda: True):
            self.assertFalse(self.service.available)

    async def test_not_in_the_owners_test_copy(self) -> None:
        with mock.patch.object(identity, "TEST_COPY", True):
            self.assertFalse(self.service.available)

    async def test_not_where_updates_cannot_be_installed(self) -> None:
        # A folder with tests/, a test copy and the image are all "not installable".
        self.service = ReinstallService(
            settings_of(),
            SimpleNamespace(installable=False),  # type: ignore[arg-type]
            self.stop,
            lambda: True,
            install_dir=self.install,
            windows=lambda: True,
        )
        self.assertFalse(self.service.available)

    async def test_not_a_copy_somewhere_else_than_the_installers_folder(self) -> None:
        elsewhere = Path(self.folder.name) / "my copy"
        elsewhere.mkdir()
        service = ReinstallService(
            settings_of(),
            SimpleNamespace(installable=True),  # type: ignore[arg-type]
            self.stop,
            lambda: True,
            install_dir=elsewhere,
            windows=lambda: True,
        )
        self.assertFalse(service.available)

    async def test_not_without_a_way_to_end_itself(self) -> None:
        self.stop_works = False
        self.assertFalse(self.service.available)
        self.service.attach_window(lambda: None)  # a window can quit
        self.assertTrue(self.service.available)
        self.service.attach_window(None)
        self.assertFalse(self.service.available)


class BeginTests(InstallCase):
    async def test_the_window_opens_and_the_server_stops(self) -> None:
        with self.assertLogs(reinstall.log, "INFO") as logs:
            begun = await self.service.begin()
        self.assertIs(begun, Begun.STARTED)
        self.assertEqual(self.stopped, 1)
        [(argv, folder)] = self.started
        self.assertTrue(argv[0].lower().endswith(r"system32\windowspowershell\v1.0\powershell.exe"))
        self.assertEqual(argv[1:3], ["-NoProfile", "-Command"])
        self.assertEqual(len(argv), 4)
        self.assertEqual(argv[3], script(()))
        self.assertTrue(Path(folder).is_absolute())
        self.assertNotIn("tests", Path(folder).parts)
        # States only: no address, folder or command line in the log.
        said = "\n".join(logs.output)
        self.assertNotIn("raw.githubusercontent", said)
        self.assertNotIn(self.folder.name, said)
        self.assertNotIn("powershell", said.lower())

    async def test_the_persons_choices_go_with_it(self) -> None:
        service = self.make(settings_of(download_mode=DownloadMode.REMOTE, prowlarr_builtin=False))
        await service.begin()
        self.assertTrue(self.started[0][0][3].rstrip().endswith("-NoQBittorrent -NoProwlarr }"))

    async def test_a_copy_that_chose_beta_installs_the_beta_again(self) -> None:
        from app import update_channel

        update_channel.write(self.data, "beta")
        await self.service.begin()
        self.assertTrue(self.started[0][0][3].rstrip().endswith("-Beta }"))
        update_channel.write(self.data, "release")
        self.started.clear()
        await self.service.begin()
        self.assertNotIn("-Beta", self.started[0][0][3])

    async def test_a_window_quits_itself_after_the_answer(self) -> None:
        self.stop_works = False
        quit_app = mock.Mock()
        self.service.attach_window(quit_app)
        self.assertIs(await self.service.begin(), Begun.STARTED)
        quit_app.assert_not_called()  # the answer leaves first
        await asyncio.sleep(0.05)
        quit_app.assert_called_once_with()
        self.assertEqual(self.stopped, 0)

    async def test_a_copy_that_cannot_is_refused_and_nothing_starts(self) -> None:
        self.windows = False
        self.assertIs(await self.service.begin(), Begun.NOT_OFFERED)
        self.assertEqual((self.started, self.stopped), ([], 0))

    async def test_a_player_that_is_open_holds_it_back(self) -> None:
        self.player = True
        self.assertIs(await self.service.begin(), Begun.PLAYER_OPEN)
        self.assertEqual((self.started, self.stopped), ([], 0))

    async def test_a_window_that_cannot_open_leaves_everything_as_it_was(self) -> None:
        self.start_error = FileNotFoundError("no powershell")
        with self.assertLogs(reinstall.log, "WARNING") as logs:
            self.assertIs(await self.service.begin(), Begun.FAILED)
        self.assertEqual(self.stopped, 0)
        self.assertNotIn("no powershell", "\n".join(logs.output))  # the type only

    async def test_every_refusal_has_words(self) -> None:
        for begun in (Begun.NOT_OFFERED, Begun.PLAYER_OPEN, Begun.FAILED):
            self.assertTrue(reinstall.BEGUN_WORDS[begun])


class FakeReinstall:
    def __init__(self, begun: Begun) -> None:
        self.begun = begun
        self.asked = 0

    async def begin(self) -> Begun:
        self.asked += 1
        return self.begun


class RouteTests(InstallCase):
    def routes(self, service: Any) -> Any:
        from tests.test_phone_pc_settings import FakeStartup

        return PhoneWindows(
            SimpleNamespace(current=Settings()),  # type: ignore[arg-type]
            forge_runtime([], []),
            startup=FakeStartup(),
            windows=lambda: True,
            reinstall=service,
        ).routes()

    async def test_it_answers_202_and_the_server_stops(self) -> None:
        routes = self.routes(self.service)
        reply = await call(routes, "POST", "/v1/windows/reinstall")
        self.assertEqual((reply.status, reply.body), (202, {"started": True}))
        self.assertEqual(self.stopped, 1)

    async def test_only_from_this_pc(self) -> None:
        fake = FakeReinstall(Begun.STARTED)
        routes = self.routes(fake)
        reply = await call(routes, "POST", "/v1/windows/reinstall", peer="192.168.1.20")
        self.assertEqual((reply.status, reply.body["error"]), (403, "not_local"))
        # a remote or an away phone arrives with its own address, never loopback
        reply = await call(routes, "POST", "/v1/windows/reinstall", peer="100.100.1.2")
        self.assertEqual(reply.status, 403)
        self.assertEqual(fake.asked, 0)

    async def test_only_for_a_manager(self) -> None:
        fake = FakeReinstall(Begun.STARTED)
        reply = await call(self.routes(fake), "POST", "/v1/windows/reinstall", manager=False)
        self.assertEqual((reply.status, reply.body["error"]), (403, "not_manager"))
        self.assertEqual(fake.asked, 0)

    async def test_a_refusal_is_a_409_with_its_words(self) -> None:
        for begun in (Begun.NOT_OFFERED, Begun.PLAYER_OPEN, Begun.FAILED):
            reply = await call(self.routes(FakeReinstall(begun)), "POST", "/v1/windows/reinstall")
            self.assertEqual((reply.status, reply.body["error"]), (409, "failed"))
            self.assertTrue(reply.body["message"])

    async def test_a_copy_without_the_service_is_not_offered(self) -> None:
        reply = await call(self.routes(None), "POST", "/v1/windows/reinstall")
        self.assertEqual((reply.status, reply.body["error"]), (409, "failed"))

    async def test_away_from_windows_it_is_refused_like_the_other_windows_routes(self) -> None:
        from tests.test_phone_pc_settings import FakeStartup

        routes = PhoneWindows(
            SimpleNamespace(current=Settings()),  # type: ignore[arg-type]
            forge_runtime([], []),
            startup=FakeStartup(),
            windows=lambda: False,
            reinstall=FakeReinstall(Begun.STARTED),  # type: ignore[arg-type]
        ).routes()
        reply = await call(routes, "POST", "/v1/windows/reinstall")
        self.assertEqual((reply.status, reply.body["error"]), (409, "failed"))


class StopSoonTests(unittest.IsolatedAsyncioTestCase):
    async def test_the_server_ends_after_the_answer_and_does_not_restart(self) -> None:
        ended: list[bool] = []
        control = ServerControl()
        with (
            mock.patch.object(server_control, "STOP_DELAY_S", 0.01),
            mock.patch.object(sys, "platform", "win32"),
            mock.patch.object(server_control, "in_image", return_value=False),
        ):
            control.attach(ended.append)
            self.assertTrue(control.stop_soon())
            self.assertEqual(ended, [])
            await asyncio.sleep(0.05)
        self.assertEqual(ended, [False])

    async def test_where_it_is_not_offered_nothing_happens(self) -> None:
        self.assertFalse(ServerControl().stop_soon())


class NoRealStartTests(unittest.TestCase):
    def test_a_test_that_forgets_to_fake_the_window_is_stopped(self) -> None:
        with self.assertRaises(AssertionError):
            reinstall.start_window(["powershell.exe"], "C:\\")


if __name__ == "__main__":
    unittest.main()
