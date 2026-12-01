"""Stage 5 with Windows' real named mutexes (Windows only): while the desktop app's (`Local\\AirGrabberDesktop-<id>`) or
the standalone player's (`Local\\AirGrabberPlayer-<id>`) is held for an install folder, nothing there is swapped; once
it is let go, it is. The other tests pass fakes for "is it running"; these take the mutexes themselves, for a
temporary install folder of their own (never this PC's install), and let go of them at the end."""

from __future__ import annotations

import sys
import unittest

from app import desktop_install as files
from app import update_guard
from app.player_host import running
from app.services import updates
from app.services.updates import READY_FILE, STAGING_DIR, apply_staged, install_archive, stage_archive
from tests.test_desktop_install import InstallCase, put_app
from tests.test_updates import InstallDirTestCase, archive, release


def _hold(name: str) -> int:
    import ctypes

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CreateMutexW.restype = ctypes.c_void_p
    handle = kernel32.CreateMutexW(None, False, name)
    if not handle:
        raise OSError(ctypes.get_last_error(), "CreateMutexW")
    return int(handle)


def _let_go(handle: int) -> None:
    import ctypes

    ctypes.WinDLL("kernel32").CloseHandle(ctypes.c_void_p(handle))


@unittest.skipUnless(sys.platform == "win32", "Windows' named mutexes")
class DesktopMutexTests(InstallCase):
    def test_not_swapped_while_the_app_holds_its_mutex(self) -> None:
        put_app(self.dir / files.DESKTOP_DIR, "0.21.0")
        self.stage("0.22.0")
        self.assertFalse(files.is_running(self.dir))
        handle = _hold(files.mutex_name(self.dir))
        try:
            self.assertTrue(files.is_running(self.dir))
            self.assertIsNone(files.swap_in(self.dir))  # the real check
            self.assertEqual(files.installed_version(self.dir), "0.21.0")
            self.assertEqual(files.staged_version(self.dir), "0.22.0")
            self.assertIsNone(files.change_back(self.dir))
        finally:
            _let_go(handle)
        self.assertFalse(files.is_running(self.dir))
        with self.assertLogs(files.log, "INFO"):
            self.assertEqual(files.swap_in(self.dir), "0.22.0")

    def test_another_folders_mutex_doesnt_count(self) -> None:
        handle = _hold(files.mutex_name(self.dir.parent / "Another AirGrabber"))
        try:
            self.assertFalse(files.is_running(self.dir))
        finally:
            _let_go(handle)

    def test_the_players_mutex_is_another_one(self) -> None:
        handle = running.hold(self.dir)
        try:
            self.assertTrue(running.is_running(self.dir))
            self.assertFalse(files.is_running(self.dir))  # the player's isn't the app's
        finally:
            running.release(handle)


@unittest.skipUnless(sys.platform == "win32", "Windows' named mutexes")
class PlayerMutexTests(InstallDirTestCase):
    def test_a_staged_update_waits_for_the_player(self) -> None:
        stage_archive(archive(release()), self.dir, newer_than="2.0.0")
        handle = running.hold(self.dir)
        self.assertIsNotNone(handle)
        try:
            self.assertTrue(update_guard.player_open(self.dir))
            with self.assertLogs(updates.log, "INFO"):
                self.assertIsNone(apply_staged(self.dir))
            self.assert_untouched()
            self.assertTrue((self.dir / STAGING_DIR / READY_FILE).exists())
            with self.assertRaises(updates.UpdateError):
                install_archive(archive(release()), self.dir)
        finally:
            running.release(handle)
        self.assertFalse(update_guard.player_open(self.dir))
        with self.assertLogs(updates.log, "INFO"):
            self.assertEqual(apply_staged(self.dir), "2.1.0")

    def test_going_back_waits_for_the_player(self) -> None:
        previous = self.dir / update_guard.PREVIOUS_DIR
        previous.mkdir()
        (previous / "now").write_text("2.1.0", encoding="utf-8")
        (previous / "was").write_text("2.0.0", encoding="utf-8")
        handle = running.hold(self.dir)
        try:
            with self.assertLogs(update_guard.log, "INFO"):
                self.assertFalse(update_guard._go_back(self.dir, (), asked=True))
        finally:
            running.release(handle)
        self.assertTrue((previous / "now").exists())  # nothing touched while it played
        self.assert_untouched()


if __name__ == "__main__":
    unittest.main()
