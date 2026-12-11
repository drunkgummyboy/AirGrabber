"""The first update that brings the desktop app (3.35 → 4.0.0): going back gets the old window again, an
app that can't get going leaves that window, the Microsoft Store's Python keeps it. Nothing real starts and
the registry is never written."""

from __future__ import annotations

import json
import os
import sys
import tempfile
import time
import unittest
from collections.abc import Sequence
from pathlib import Path
from typing import Any
from unittest import mock

import main
from app import desktop_install as files
from app import update_guard
from app.config import DATA_DIR_ENV
from app.i18n import set_language
from app.services import desktop_app
from app.services.updates import UpdateService
from tests.test_desktop_install import put_app

STORE = r"C:\Program Files\WindowsApps\PythonSoftwareFoundation.Python.3.13_x64__qbz5n2kfra8p0"


def make_folder(case: unittest.TestCase) -> Path:
    folder = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
    case.addCleanup(folder.cleanup)
    return Path(folder.name)


def make_install(case: unittest.TestCase, *, version: str | None = "4.0.0", names_app: bool = True) -> Path:
    install = make_folder(case) / "AirGrabber"
    (install / "app").mkdir(parents=True)
    (install / "main.py").write_text("", encoding="utf-8")
    if names_app:
        (install / "app" / "desktop_release.json").write_text("{}", encoding="utf-8")
    if version is not None:
        put_app(install / files.DESKTOP_DIR, version)
    return install


def stage(install: Path, version: str) -> None:
    put_app(install / files.STAGING_DIR / files.NEW_DIR, version)
    (install / files.STAGING_DIR / files.READY_FILE).write_text(version, encoding="utf-8")


def starts(data: Path, version: str, count: int) -> None:
    (data / files.STARTS_FILE).write_text(json.dumps({"version": version, "count": count}), encoding="utf-8")


def keep_previous_at(install: Path, *, names_app: bool, starts_count: str | None = "0") -> None:
    """`.previous` as an update from 3.35.0 leaves it."""
    (install / "app" / "__init__.py").write_text('__version__ = "4.0.0"\n', encoding="utf-8")
    previous = install / update_guard.PREVIOUS_DIR
    (previous / "files" / "app").mkdir(parents=True)
    if names_app:
        (previous / "files" / "app" / "desktop_release.json").write_text("{}", encoding="utf-8")
    (previous / "was").write_text("3.35.0", encoding="utf-8")
    (previous / "now").write_text("4.0.0", encoding="utf-8")
    if starts_count is not None:
        (previous / "starts").write_text(starts_count, encoding="utf-8")


class SetAsideTests(unittest.TestCase):
    """What follows a go-back, on the files the old version left in place."""

    def setUp(self) -> None:
        self.forgotten: list[Path] = []

    def set_aside(self, install: Path) -> bool:
        return files.set_aside(install, forget=self.forgotten.append)

    def test_a_version_from_before_the_app_gets_its_window_back(self) -> None:
        install = make_install(self, names_app=False)
        stage(install, "4.0.1")  # 3.35's main.py would put it in place and open it
        with self.assertLogs(files.log, "INFO"):
            self.assertTrue(self.set_aside(install))
        self.assertFalse(files.exe(install).exists())  # all 3.35 looks for
        self.assertTrue((install / files.DESKTOP_DIR / files.ASIDE_NAME).is_file())
        self.assertIsNone(files.staged_version(install))
        self.assertEqual(self.forgotten, [install])

    def test_the_way_forward_again(self) -> None:
        install = make_install(self, names_app=False)
        with self.assertLogs(files.log, "INFO"):
            self.set_aside(install)
        stage(install, "4.0.1")
        with self.assertLogs(files.log, "INFO"):
            self.assertEqual(files.swap_in(install, running=False), "4.0.1")
        self.assertEqual(files.installed_version(install), "4.0.1")
        self.assertIsNone(files.previous_version(install))
        with self.assertLogs(files.log, "INFO"):
            self.assertTrue(self.set_aside(install))  # going back a second time works too

    def test_a_version_that_names_an_app_keeps_it(self) -> None:
        install = make_install(self)
        self.assertFalse(self.set_aside(install))
        self.assertTrue(files.exe(install).is_file())
        self.assertEqual(self.forgotten, [])

    def test_without_an_app_nothing_changes(self) -> None:
        self.assertFalse(self.set_aside(make_install(self, version=None, names_app=False)))

    def test_about_to_go_back(self) -> None:
        for count, asked, wanted in (("0", False, False), ("1", False, False), ("2", False, True),
                                     (None, False, False), (None, True, True)):
            with self.subTest(count=count, asked=asked):
                install = make_install(self)
                keep_previous_at(install, names_app=False, starts_count=count)
                if asked:
                    self.assertTrue(update_guard.ask_to_go_back(install))
                self.assertEqual(update_guard.about_to_go_back(install), wanted)
        self.assertFalse(update_guard.about_to_go_back(make_install(self)))


class FailedAppTests(unittest.TestCase):
    """The app that can't get going on the first update: there is no earlier one to put back."""

    def setUp(self) -> None:
        self.install = make_install(self)
        self.data = make_folder(self)
        self.patch = mock.patch.object(files, "forget_app_mark", return_value=True)
        self.forget = self.patch.start()
        self.addCleanup(self.patch.stop)

    def failed(self) -> str | None:
        return files.failed_before(self.install, self.data, running=False)

    def test_two_starts_that_never_got_going(self) -> None:
        starts(self.data, "4.0.0", 1)
        self.assertIsNone(self.failed())
        starts(self.data, "4.0.0", 2)
        self.assertEqual(self.failed(), "4.0.0")
        self.assertIsNone(files.failed_before(self.install, self.data, running=True))
        put_app(self.install / files.PREVIOUS_DIR / files.DESKTOP_DIR, "3.9.0")
        self.assertIsNone(self.failed())  # an earlier app is put back instead

    def test_the_window_from_then_on_until_a_newer_app(self) -> None:
        starts(self.data, "4.0.0", 2)
        with self.assertLogs(files.log, "INFO"):
            self.assertTrue(files.fall_back_to_window(self.install, self.data, "4.0.0"))
        self.assertTrue(files.window_chosen(self.install))
        self.assertFalse((self.data / files.STARTS_FILE).exists())  # "Use the new app again": a fresh try
        self.forget.assert_called_once_with(self.install)
        stage(self.install, "4.0.1")
        with self.assertLogs(files.log, "INFO"):
            files.swap_in(self.install, running=False)
        self.assertFalse(files.window_chosen(self.install))

    def test_the_users_own_choice_stays(self) -> None:
        with self.assertLogs(files.log, "INFO"):
            files.choose_window(self.install, True)
        stage(self.install, "4.0.1")
        with self.assertLogs(files.log, "INFO"):
            files.swap_in(self.install, running=False)
        self.assertTrue(files.window_chosen(self.install))

    def gives_up(self, codes: Sequence[int | None], *, running: bool = False, reached: bool = False) -> bool:
        answers = list(codes)
        now = [0.0]

        class Process:
            def poll(process) -> int | None:
                return answers.pop(0) if len(answers) > 1 else answers[0]

        def sleep(seconds: float) -> None:
            now[0] += seconds
            if reached:
                starts(self.data, "4.0.0", 0)

        return files.gives_up(
            Process(), self.install, self.data, "4.0.0",
            sleep=sleep, clock=lambda: now[0], running=lambda _install: running,
        )

    def test_watching_the_app_that_was_started(self) -> None:
        self.assertTrue(self.gives_up([None, 1]))
        self.assertFalse(self.gives_up([None, 0]))  # it left on purpose (another copy, the old window)
        self.assertFalse(self.gives_up([None]))  # still there
        self.assertFalse(self.gives_up([None, 1], running=True))
        self.assertFalse(self.gives_up([None, 1], reached=True))  # it had reached AirGrabber
        self.assertFalse(files.gives_up(None, self.install, self.data, "4.0.0"))
        self.assertFalse(files.gives_up(mock.MagicMock(), self.install, self.data, "4.0.0"))

    def test_an_earlier_success_does_not_hide_a_crash(self) -> None:
        starts(self.data, "4.0.0", 0)
        os.utime(self.data / files.STARTS_FILE, (time.time() - 3600,) * 2)
        self.assertTrue(self.gives_up([None, 1]))


class MainRoutingTests(unittest.TestCase):
    """main.py's side: the install is a temporary folder."""

    def patch(self, patcher: Any) -> Any:
        started = patcher.start()
        self.addCleanup(patcher.stop)
        return started

    def setUp(self) -> None:
        self.install = make_install(self)
        self.data = make_folder(self)
        self.patch(mock.patch.dict(os.environ, {DATA_DIR_ENV: str(self.data)}))
        self.patch(mock.patch.object(main, "_install_dir", return_value=self.install))
        self.patch(mock.patch.object(main, "configure_logging"))
        self.patch(mock.patch.object(main, "set_process_app_id"))
        self.requirements = self.patch(mock.patch.object(main, "ensure_requirements", return_value=True))
        self.run_app = self.patch(mock.patch.object(main, "_run", return_value=0))
        self.server = self.patch(mock.patch.object(main, "_run_server", return_value=0))
        self.before = self.patch(mock.patch.object(main, "before_start", return_value=False))
        self.relaunch = self.patch(mock.patch.object(main, "_relaunch"))
        self.error = self.patch(mock.patch.object(main, "_show_fatal_error"))
        self.forget = self.patch(mock.patch.object(files, "forget_app_mark", return_value=True))
        self.started = self.patch(mock.patch.object(files, "start_detached", return_value=None))
        self.patch(mock.patch.object(files, "is_running", return_value=False))
        self.lock = mock.MagicMock()
        self.lock.acquire.return_value = False  # a server runs
        self.patch(mock.patch.object(main, "InstanceLock", return_value=self.lock))
        self.addCleanup(set_language, "en")
        self.exe = str(files.exe(self.install))
        self.window = [sys.executable, str(self.install / "main.py")]

    def main(self, *argv: str) -> int:
        with mock.patch.object(sys, "argv", ["main.py", *argv]):
            return main.main()

    def commands(self) -> list[list[str]]:
        return [list(call.args[0]) for call in self.started.call_args_list]

    def test_after_going_back_to_the_window_a_plain_start(self) -> None:
        (self.install / "app" / "desktop_release.json").unlink()  # 3.35's files are back
        self.before.return_value = True
        self.lock.acquire.return_value = True
        self.assertEqual(self.main("--server"), 0)
        self.relaunch.assert_called_once_with([])
        self.assertFalse(files.exe(self.install).exists())
        self.server.assert_not_called()

    def test_going_back_between_versions_with_the_app_changes_nothing(self) -> None:
        self.before.return_value = True
        self.lock.acquire.return_value = True
        self.assertEqual(self.main("--server"), 0)
        self.relaunch.assert_called_once_with(["--server"])
        self.assertTrue(files.exe(self.install).is_file())

    def test_a_start_that_will_go_back_does_not_open_the_app(self) -> None:
        keep_previous_at(self.install, names_app=False, starts_count="2")
        self.lock.acquire.return_value = True
        self.assertEqual(self.main(), 0)
        self.before.assert_called_once()
        self.assertEqual(self.commands(), [])

    def test_an_app_that_cannot_be_launched(self) -> None:
        self.started.side_effect = [OSError("not a valid application"), None]
        with self.assertLogs(main.log, "WARNING"):
            self.assertEqual(self.main(), 0)
        self.assertEqual(self.commands(), [[self.exe], self.window])
        self.assertTrue(files.window_chosen(self.install))
        self.error.assert_not_called()

    def test_an_app_that_ends_at_once(self) -> None:
        with mock.patch.object(files, "gives_up", return_value=True), self.assertLogs(main.log, "WARNING"):
            self.assertEqual(self.main(), 0)
        self.assertEqual(self.commands(), [[self.exe], self.window])
        self.assertTrue(files.window_chosen(self.install))

    def test_an_app_that_failed_before_is_not_started_again(self) -> None:
        starts(self.data, "4.0.0", 2)
        with self.assertLogs(main.log, "WARNING"):
            self.assertEqual(self.main(), 0)
        self.assertEqual(self.commands(), [self.window])
        self.lock.acquire.return_value = True
        self.assertEqual(self.main(), 0)  # the window from now on
        self.run_app.assert_called_once()

    def test_when_the_window_cannot_be_chosen_it_says_so(self) -> None:
        starts(self.data, "4.0.0", 2)
        with mock.patch.object(files, "fall_back_to_window", return_value=False), self.assertLogs(main.log, "WARNING"):
            self.assertEqual(self.main(), 1)
        self.error.assert_called_once()
        self.assertEqual(self.commands(), [])


class StorePythonTests(unittest.TestCase):
    def test_the_old_window_stays(self) -> None:
        install = make_install(self)
        with mock.patch.object(sys, "prefix", STORE), mock.patch.object(sys, "platform", "win32"):
            self.assertFalse(files.opens_app(install))
            self.assertFalse(files.present(install))
            self.assertFalse(desktop_app.supported(install))  # and nothing is fetched
        self.assertTrue(files.opens_app(install))


class ReturnsToWindowTests(unittest.TestCase):
    def test_only_with_the_app_here_and_none_named_before(self) -> None:
        for names_app, version, wanted in ((False, "4.0.0", True), (True, "4.0.0", False), (False, None, False)):
            with self.subTest(names_app=names_app, version=version):
                install = make_install(self, version=version)
                keep_previous_at(install, names_app=names_app)
                updates = UpdateService(mock.MagicMock(), install_dir=install)
                self.assertEqual(updates.returns_to_window, wanted)


if __name__ == "__main__":
    unittest.main()
