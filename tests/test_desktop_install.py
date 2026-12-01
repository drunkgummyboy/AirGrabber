"""The desktop app's folder in an install (app/desktop_install.py, stage 5): what is in place, what waits, the
version before, the app's own files; swapped only while it is closed, never in a development copy."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from app import desktop_install as files
from app.player_host import running


def put_app(folder: Path, version: str) -> None:
    folder.mkdir(parents=True, exist_ok=True)
    (folder / files.EXE_NAME).write_bytes(b"MZ" + version.encode())
    (folder / files.VERSION_FILE).write_text(version, encoding="utf-8")


class InstallCase(unittest.TestCase):
    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(folder.cleanup)
        self.dir = Path(folder.name) / "AirGrabber"
        self.dir.mkdir()
        (self.dir / "main.py").write_text("", encoding="utf-8")
        self.data = Path(folder.name) / "data"
        self.data.mkdir()

    def stage(self, version: str) -> None:
        staging = self.dir / files.STAGING_DIR
        put_app(staging / files.NEW_DIR, version)
        (staging / files.READY_FILE).write_text(version, encoding="utf-8")

    def exe_text(self, folder: Path) -> bytes:
        return (folder / files.EXE_NAME).read_bytes()


class NamesTests(InstallCase):
    def test_the_same_id_as_the_players_mutex(self) -> None:
        self.assertEqual(
            files.mutex_name(self.dir).removeprefix(files.MUTEX_PREFIX),
            running.mutex_name(self.dir).removeprefix(running.PREFIX),
        )
        self.assertTrue(files.mutex_name(self.dir).startswith("Local\\AirGrabberDesktop-"))
        self.assertEqual(len(files.folder_id(self.dir)), 16)

    def test_the_example_the_desktop_app_checks_against(self) -> None:
        folder = r"C:\Users\Example\AppData\Local\Programs\AirGrabber"
        for spelling in (folder, folder + "\\", folder.upper()):
            self.assertEqual(files.mutex_name(Path(spelling)), r"Local\AirGrabberDesktop-0e0b93f211b04d00")

    def test_case_and_a_trailing_slash_dont_matter(self) -> None:
        self.assertEqual(files.folder_id(Path(str(self.dir).upper())), files.folder_id(self.dir))


class WhatIsThereTests(InstallCase):
    def test_nothing(self) -> None:
        self.assertFalse(files.present(self.dir))
        for read in (files.installed_version, files.previous_version, files.staged_version):
            self.assertIsNone(read(self.dir))

    def test_in_place(self) -> None:
        put_app(self.dir / files.DESKTOP_DIR, "0.21.0")
        self.assertTrue(files.present(self.dir))
        self.assertEqual(files.installed_version(self.dir), "0.21.0")

    def test_a_development_copy_has_none(self) -> None:
        put_app(self.dir / files.DESKTOP_DIR, "0.21.0")
        (self.dir / "tests").mkdir()
        self.assertFalse(files.present(self.dir))
        self.stage("0.22.0")
        self.assertIsNone(files.swap_in(self.dir, running=False))

    def test_a_staged_version_counts_only_when_complete(self) -> None:
        self.stage("0.22.0")
        self.assertEqual(files.staged_version(self.dir), "0.22.0")
        (self.dir / files.STAGING_DIR / files.READY_FILE).write_text("0.23.0", encoding="utf-8")
        self.assertIsNone(files.staged_version(self.dir))  # the marker and the files disagree
        (self.dir / files.STAGING_DIR / files.READY_FILE).unlink()
        self.assertIsNone(files.staged_version(self.dir))  # cut short: no marker


class SwapTests(InstallCase):
    def test_swap_in_keeps_the_version_before(self) -> None:
        put_app(self.dir / files.DESKTOP_DIR, "0.21.0")
        self.stage("0.22.0")
        with self.assertLogs(files.log, "INFO"):
            self.assertEqual(files.swap_in(self.dir, running=False), "0.22.0")
        self.assertEqual(files.installed_version(self.dir), "0.22.0")
        self.assertEqual(files.previous_version(self.dir), "0.21.0")
        self.assertFalse((self.dir / files.STAGING_DIR).exists())

    def test_the_first_one(self) -> None:
        self.stage("0.21.0")
        with self.assertLogs(files.log, "INFO"):
            self.assertEqual(files.swap_in(self.dir, running=False), "0.21.0")
        self.assertIsNone(files.previous_version(self.dir))

    def test_never_while_it_runs(self) -> None:
        put_app(self.dir / files.DESKTOP_DIR, "0.21.0")
        self.stage("0.22.0")
        self.assertIsNone(files.swap_in(self.dir, running=True))
        self.assertEqual(files.installed_version(self.dir), "0.21.0")
        self.assertEqual(files.staged_version(self.dir), "0.22.0")  # still waiting

    def test_change_back_and_forth_without_a_download(self) -> None:
        put_app(self.dir / files.DESKTOP_DIR, "0.21.0")
        self.stage("0.22.0")
        with self.assertLogs(files.log, "INFO"):
            files.swap_in(self.dir, running=False)
            self.assertEqual(files.change_back(self.dir, running=False), "0.21.0")
        self.assertEqual(files.installed_version(self.dir), "0.21.0")
        self.assertEqual(files.previous_version(self.dir), "0.22.0")
        with self.assertLogs(files.log, "INFO"):
            self.assertEqual(files.change_back(self.dir, running=False), "0.22.0")
        self.assertEqual(files.installed_version(self.dir), "0.22.0")

    def test_nothing_to_change_back_to(self) -> None:
        put_app(self.dir / files.DESKTOP_DIR, "0.21.0")
        self.assertIsNone(files.change_back(self.dir, running=False))
        self.assertEqual(files.installed_version(self.dir), "0.21.0")


class AppFilesTests(InstallCase):
    def test_restart(self) -> None:
        self.assertIsNone(files.restart_asked(self.data))
        (self.data / files.RESTART_FILE).write_text('{"window": true}', encoding="utf-8")
        self.assertIs(files.restart_asked(self.data), True)
        (self.data / files.RESTART_FILE).write_text('{"window": "yes", "exe": "x"}', encoding="utf-8")
        self.assertIs(files.restart_asked(self.data), False)  # only a real true opens the window
        (self.data / files.RESTART_FILE).write_text("not json", encoding="utf-8")
        self.assertIs(files.restart_asked(self.data), False)
        files.restart_done(self.data)
        self.assertIsNone(files.restart_asked(self.data))

    def test_failed_starts_of_that_version_only(self) -> None:
        self.assertEqual(files.failed_starts(self.data, "0.22.0"), 0)
        (self.data / files.STARTS_FILE).write_text(
            json.dumps({"version": "0.22.0", "count": 2}), encoding="utf-8"
        )
        self.assertEqual(files.failed_starts(self.data, "0.22.0"), 2)
        self.assertEqual(files.failed_starts(self.data, "0.21.0"), 0)
        for odd in ('{"version": "0.22.0", "count": true}', "[]", "{"):
            (self.data / files.STARTS_FILE).write_text(odd, encoding="utf-8")
            self.assertEqual(files.failed_starts(self.data, "0.22.0"), 0)
        files.forget_starts(self.data)
        self.assertFalse((self.data / files.STARTS_FILE).exists())


if __name__ == "__main__":
    unittest.main()
