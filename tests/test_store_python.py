"""The Microsoft Store's Python (app/services/store_python.py): what it writes for other programs
only reaches its private copy, so qBittorrent's setup, look, save folder and reinstall, Set up my
library's qBittorrent step, "Open with", the Explorer menu and Start with Windows refuse up front
with one plain line instead of reporting success. Fakes only; nothing real is written."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest import mock

from app import store_move
from app.models import DownloadMode, QBittorrentInstallResult, QBittorrentSetupResult, Settings, TorrentApp
from app.services import store_python
from app.services.startup import StartupError
from app.services.store_python import STORE_PYTHON_TEXT
from app.store_move import State
from app.services.torrent_app import TorrentAppService


def stored(on: bool) -> Any:
    return mock.patch("app.config.store_python", return_value=on)


class ReasonTests(unittest.TestCase):
    def test_only_on_the_stores_python(self) -> None:
        with stored(True):
            self.assertTrue(store_python.blocked())
            self.assertEqual(store_python.reason(), STORE_PYTHON_TEXT)
        with stored(False):
            self.assertIsNone(store_python.reason())


class TellOnceTests(unittest.IsolatedAsyncioTestCase):
    """Said once after a start (status bar and tray), then remembered: never nagging."""

    async def test_once_then_never_again(self) -> None:
        from app.services.settings import SettingsService
        from app.ui.main_window import MainWindow
        from tests.test_qbittorrent_local import MemoryRepository

        settings = SettingsService(MemoryRepository(), Settings())  # type: ignore[arg-type]
        window = mock.Mock()
        window._services.settings = settings
        window.tray.running = True
        with stored(False):
            await MainWindow._tell_store_python(window)
        window.set_status.assert_not_called()
        with stored(True), self.assertLogs("app.ui.main_window", "INFO"):
            await MainWindow._tell_store_python(window)
        self.assertEqual(window.set_status.call_args.args[0], STORE_PYTHON_TEXT)
        window.tray.notify.assert_called_once()
        self.assertTrue(settings.current.store_python_told)
        with stored(True):
            await MainWindow._tell_store_python(window)  # told already
        self.assertEqual(window.set_status.call_count, 1)

    async def test_a_failed_move_is_said_once_per_try(self) -> None:
        """The move off the Store's Python failed (app/store_move.py): status bar and tray, once."""
        from app.services.settings import SettingsService
        from app.ui.main_window import MainWindow
        from tests.test_qbittorrent_local import MemoryRepository

        settings = SettingsService(MemoryRepository(), Settings(store_python_told=True))  # type: ignore[arg-type]
        window = mock.Mock()
        window._services.settings = settings
        window.tray.running = True
        report = store_move.Report(store_move.Failure.PACKAGES, "Moving failed", "The parts failed.", False)
        told: list[bool] = []
        with (
            stored(True),
            mock.patch.object(store_python, "move_report", lambda root=None: report),
            mock.patch.object(store_python, "mark_move_told", lambda root=None: told.append(True)),
        ):
            await MainWindow._tell_store_python(window)
        self.assertEqual(window.set_status.call_args.args[0], "The parts failed.")
        window.tray.notify.assert_called_once_with("Moving failed", "The parts failed.")
        self.assertEqual(told, [True])
        window.reset_mock()
        report = store_move.Report(store_move.Failure.PACKAGES, "Moving failed", "The parts failed.", True)
        with stored(True), mock.patch.object(store_python, "move_report", lambda root=None: report):
            await MainWindow._tell_store_python(window)
        window.set_status.assert_not_called()

    def test_this_pcs_own_never_in_a_backup(self) -> None:
        from app.services.backup import MACHINE_FIELDS

        self.assertIn("store_python_told", MACHINE_FIELDS)
        self.assertTrue(store_python.tell_once(False) is False or store_python.blocked())


class MoveWordsTests(unittest.TestCase):
    """The move off the Store's Python failed: Settings and the apps say why and offer another try."""

    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)

    def failed(self) -> None:
        store_move.write_state(self.root, State(tried="4.2.0", result="failed", failure="packages"))

    def test_only_on_the_stores_python(self) -> None:
        self.failed()
        with stored(False):
            self.assertIsNone(store_python.move_report(self.root))
            self.assertFalse(store_python.ask_to_move_again(self.root))
        with stored(True):
            report = store_python.move_report(self.root)
        assert report is not None
        self.assertEqual(report.failure, store_move.Failure.PACKAGES)

    def test_the_button_asks_for_another_try_at_the_next_start(self) -> None:
        self.failed()
        with stored(True):
            self.assertTrue(store_python.ask_to_move_again(self.root))
        self.assertTrue(store_move.retry_asked(self.root))

    def test_no_failure_no_report_and_nothing_to_ask(self) -> None:
        with stored(True):
            self.assertIsNone(store_python.move_report(self.root))
            self.assertFalse(store_python.ask_to_move_again(self.root))

    def test_saying_it_once_is_remembered(self) -> None:
        self.failed()
        with stored(True):
            store_python.mark_move_told(self.root)
            report = store_python.move_report(self.root)
        assert report is not None
        self.assertTrue(report.told)


class QBittorrentTests(unittest.IsolatedAsyncioTestCase):
    def service(self, store: bool) -> tuple[TorrentAppService, mock.Mock, mock.Mock]:
        setup = mock.Mock(running=mock.Mock(return_value=False))
        linker = mock.Mock()
        service = TorrentAppService(
            lambda: None, qbittorrent=setup, linker=linker, store=lambda: store
        )
        return service, setup, linker

    async def test_nothing_is_written_and_it_says_why(self) -> None:
        service, setup, linker = self.service(True)
        self.assertEqual(service.blocked_reason(), STORE_PYTHON_TEXT)
        with self.assertLogs("app.services.torrent_app", "INFO"):
            self.assertIs(await service.set_up_qbittorrent(), QBittorrentSetupResult.FAILED)
            self.assertIs(await service.set_qbittorrent_look(True), QBittorrentSetupResult.FAILED)
            self.assertIs(
                await service.set_qbittorrent_save_path(r"D:\Media\Downloads"),
                QBittorrentSetupResult.FAILED,
            )
            self.assertIs(
                await service.reinstall_qbittorrent(clean=True), QBittorrentInstallResult.FAILED
            )
            self.assertIs(await service.install_for_airgrabber(), QBittorrentInstallResult.FAILED)
        self.assertIsNone(await service.find())
        self.assertEqual(setup.method_calls, [])  # not even read: nothing written
        linker.link_if_unlinked.assert_not_called()
        linker.installed_executable.assert_not_called()

    async def test_any_other_python_goes_on(self) -> None:
        service, setup, _linker = self.service(False)
        self.assertIsNone(service.blocked_reason())
        setup.set_look.return_value = QBittorrentSetupResult.DONE
        self.assertIs(await service.set_qbittorrent_look(True), QBittorrentSetupResult.DONE)


class LibraryStepTests(unittest.IsolatedAsyncioTestCase):
    async def test_the_qbittorrent_step_says_why(self) -> None:
        from app.services.library_setup import LibrarySetup, Step, StepState, plan_for
        from app.services.settings import SettingsService
        from tests.test_library_setup import FakeClient, FakeRemote, FakeTorrentApp
        from tests.test_qbittorrent_local import MemoryRepository

        torrent_app = FakeTorrentApp(TorrentApp(name="qBittorrent"))
        torrent_app.blocked = STORE_PYTHON_TEXT
        setup = LibrarySetup(
            SettingsService(MemoryRepository(), Settings(download_mode=DownloadMode.APP)),  # type: ignore[arg-type]
            mock.Mock(),
            None,
            torrent_app,
            FakeRemote(FakeClient()),
        )
        step = await setup.program_step(plan_for(Path(r"D:\Media")))
        self.assertEqual((step.step, step.state, step.text), (Step.PROGRAM, StepState.FAILED, STORE_PYTHON_TEXT))
        self.assertEqual(torrent_app.save_paths, [])


class WindowsTests(unittest.IsolatedAsyncioTestCase):
    async def test_start_with_windows_refuses(self) -> None:
        from app.services import startup

        with stored(True), mock.patch.object(startup, "default_startup_dir", return_value=Path("X:/none")):
            with self.assertRaises(StartupError) as refused, self.assertLogs("app.services.startup", "INFO"):
                await startup.set_enabled(True)
        self.assertEqual(str(refused.exception), STORE_PYTHON_TEXT)
        with tempfile.TemporaryDirectory() as folder, stored(True):  # a folder of its own: tests
            await startup.set_enabled(False, startup_dir=Path(folder))

    def test_open_with_is_left_alone(self) -> None:
        import inspect

        from app.services import open_with

        with stored(True), self.assertLogs("app.services.open_with", "INFO"):
            self.assertFalse(open_with.can_write())
        with stored(False):
            self.assertTrue(open_with.can_write())
        # `apply` asks it first (tests/__init__.py swaps `apply` itself for a stand-in).
        source = Path(inspect.getsourcefile(open_with.refresh) or "").read_text(encoding="utf-8")
        self.assertIn("if not available() or not can_write():", source)

    async def test_the_explorer_menu_is_left_alone(self) -> None:
        from app.forge import context_menu

        services = SimpleNamespace(presets=mock.Mock(list=mock.AsyncMock(return_value=[])))
        with mock.patch("app.config.store_python", return_value=True):
            with self.assertLogs("app.forge.context_menu", "INFO"):
                self.assertFalse(await context_menu.refresh_from(services))
        services.presets.list.assert_not_awaited()


if __name__ == "__main__":
    unittest.main()
