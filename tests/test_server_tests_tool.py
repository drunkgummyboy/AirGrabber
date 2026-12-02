"""tools/server_tests.py, the suite as the Docker image's server runs it (the CI's Linux leg): which
modules it leaves out, and that its packages are the window's (tests/test_docker_files.py's list)."""

from __future__ import annotations

import importlib
import io
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest import mock

import tests
from tests.test_docker_files import WINDOW_ONLY

# tools/ is not a package; importing by name keeps mypy from seeing the module twice.
server_tests: Any = importlib.import_module("tools.server_tests")

# requirements.txt's names -> the modules they bring.
IMPORT_NAMES = {
    "customtkinter": "customtkinter",
    "async-tkinter-loop": "async_tkinter_loop",
    "pystray": "pystray",
    "pywebview": "webview",
    "python-vlc": "vlc",
}


class ServerTestsToolTests(unittest.TestCase):
    def test_its_packages_are_the_windows_and_tkinter(self) -> None:
        self.assertEqual(set(IMPORT_NAMES), WINDOW_ONLY)
        self.assertEqual(
            server_tests.WINDOW_PACKAGES,
            {*IMPORT_NAMES.values(), "tkinter", "_tkinter"},
        )

    def _suite(self, files: dict[str, str]) -> tuple[unittest.TestSuite, list[str]]:
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            (root / "faketests").mkdir()
            (root / "faketests" / "__init__.py").write_text("")
            for name, text in files.items():
                (root / "faketests" / name).write_text(text)
            sys.path.insert(0, folder)
            try:
                found: tuple[unittest.TestSuite, list[str]] = server_tests.server_suite(
                    str(root / "faketests"), folder
                )
                return found
            finally:
                sys.path.remove(folder)
                for name in [n for n in sys.modules if n.startswith("faketests")]:
                    del sys.modules[name]

    def test_a_module_missing_anything_else_is_kept_and_fails(self) -> None:
        ok = "import unittest\nclass T(unittest.TestCase):\n    def test_x(self): pass\n"
        suite, left_out = self._suite(
            {
                "test_other.py": "import customtkinter_not_here_either\n",
                "test_vlc.py": "import vlc_missing_for_real\n",
                "test_fine.py": ok,
            }
        )
        names = [test.id() for test in server_tests._tests(suite)]
        # A module that isn't a window package's still fails the run: it is kept.
        self.assertIn("unittest.loader._FailedTest.faketests.test_vlc", names)
        self.assertIn("unittest.loader._FailedTest.faketests.test_other", names)
        self.assertIn("faketests.test_fine.T.test_x", names)
        self.assertEqual(left_out, [])

    def test_the_window_packages_hidden(self) -> None:
        text = (
            "import unittest\nimport customtkinter\n"
            "class T(unittest.TestCase):\n    def test_x(self): pass\n"
        )
        finder = server_tests._HideWindowPackages()
        sys.meta_path.insert(0, finder)
        saved = {n: m for n, m in sys.modules.items() if n.split(".")[0] == "customtkinter"}
        for name in saved:
            del sys.modules[name]
        try:
            suite, left_out = self._suite({"test_window.py": text})
        finally:
            sys.meta_path.remove(finder)
            sys.modules.update(saved)
        self.assertEqual(left_out, ["faketests.test_window"])
        self.assertEqual(list(server_tests._tests(suite)), [])

    def test_each_test_runs_under_the_time_limit(self) -> None:
        """A hang ends the run with every thread's stack, not at the CI's timeout (2026-12-01)."""
        server_tests = importlib.import_module("tools.server_tests")
        calls: list[Any] = []
        fake = SimpleNamespace(
            dump_traceback_later=lambda seconds, exit: calls.append(("watch", seconds, exit)),
            cancel_dump_traceback_later=lambda: calls.append("cancel"),
        )

        class Quick(unittest.TestCase):
            def test_x(self) -> None:
                calls.append("ran")

        with mock.patch.object(server_tests, "faulthandler", fake):
            result = server_tests._ServerResult(io.StringIO(), True, 0)
            Quick("test_x").run(result)
        self.assertEqual(calls, [("watch", server_tests.TEST_LIMIT_S, True), "ran", "cancel"])
        self.assertTrue(result.wasSuccessful())

    def test_has_window_says_whether_its_packages_are_there(self) -> None:
        try:
            import customtkinter  # noqa: F401
        except ImportError:
            expected = False  # the image's packages (or hidden: --without-window-packages)
        else:
            expected = True
        self.assertIs(tests.HAS_WINDOW, expected)


if __name__ == "__main__":
    unittest.main()
