"""tools/quiet_run.py: a command's windows stay off the owner's desktop (a desktop of its own, no
console), its output and exit code pass straight through. The real desktop is made, with no window
on it: a probe that only reads its own desktop's name."""

from __future__ import annotations

import importlib
import os
import subprocess
import sys
import tempfile
import unittest
from typing import Any
from unittest import mock

# tools/ has no __init__.py: loaded by name, as tests/test_phone_release_tool.py does (mypy sees one module).
quiet_run: Any = importlib.import_module("tools.quiet_run")

PROBE = (
    "import ctypes, sys\n"
    "from ctypes import wintypes\n"
    "u = ctypes.WinDLL('user32'); k = ctypes.WinDLL('kernel32')\n"
    "u.GetThreadDesktop.restype = wintypes.HANDLE\n"
    "u.GetThreadDesktop.argtypes = [wintypes.DWORD]\n"
    "u.GetUserObjectInformationW.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p,"
    " wintypes.DWORD, ctypes.POINTER(wintypes.DWORD)]\n"
    "b = ctypes.create_unicode_buffer(256); n = wintypes.DWORD()\n"
    "u.GetUserObjectInformationW(u.GetThreadDesktop(k.GetCurrentThreadId()), 2, b, 512, ctypes.byref(n))\n"
    "print('desktop=' + b.value)\n"
    "print('console=%d' % k.GetConsoleWindow())\n"
    "sys.stderr.write('oops\\n')\n"
    "sys.exit(7)\n"
)


class ParseTests(unittest.TestCase):
    def test_the_command_follows_the_double_dash(self) -> None:
        self.assertEqual(quiet_run.parse(["--", "python", "-m", "unittest"]), (None, ["python", "-m", "unittest"]))

    def test_a_name_may_come_first(self) -> None:
        self.assertEqual(quiet_run.parse(["--name", "mine", "--", "gradlew.bat", "test"]), ("mine", ["gradlew.bat", "test"]))

    def test_without_the_double_dash_everything_is_the_command(self) -> None:
        self.assertEqual(quiet_run.parse(["python", "-c", "pass"]), (None, ["python", "-c", "pass"]))

    def test_the_command_may_carry_its_own_double_dash(self) -> None:
        self.assertEqual(quiet_run.parse(["--", "gradlew.bat", "--", "x"]), (None, ["gradlew.bat", "--", "x"]))

    def test_no_command_is_a_usage_error(self) -> None:
        for argv in ([], ["--"], ["--name", "x", "--"]):
            with self.subTest(argv=argv), self.assertRaises(quiet_run.UsageError):
                quiet_run.parse(argv)

    def test_the_command_line_quotes_what_needs_it(self) -> None:
        line = quiet_run.command_line([sys.executable, "-c", "print('a b')"])
        self.assertIn('"print(\'a b\')"', line)

    def test_a_program_in_the_current_folder_is_found(self) -> None:
        # With and without Windows being told not to search that folder by itself (GitHub's runners aren't).
        for told in ({"NoDefaultCurrentDirectoryInExePath": "1"}, {}):
            with self.subTest(told=bool(told)), mock.patch.dict(os.environ):
                os.environ.pop("NoDefaultCurrentDirectoryInExePath", None)
                os.environ.update(told)
                self.found_here()

    def found_here(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            wrapper = os.path.join(folder, "gradlew.bat")
            open(wrapper, "w").close()
            before = os.getcwd()
            os.chdir(folder)
            try:
                line = quiet_run.command_line(["gradlew.bat", "test"])
            finally:
                os.chdir(before)
        self.assertTrue(line.endswith("gradlew.bat test") or line.endswith('gradlew.bat" test'), line)
        self.assertIn(os.path.basename(folder), line)


@unittest.skipUnless(sys.platform == "win32", "desktops are Windows'")
class DesktopTests(unittest.TestCase):
    def run_probe(self) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [sys.executable, "-m", "tools.quiet_run", "--name", "AirGrabber-tests-selftest", "--", sys.executable, "-c", PROBE],
            capture_output=True,
            text=True,
            timeout=60,
        )

    def test_the_command_runs_on_its_own_desktop_without_a_console(self) -> None:
        done = self.run_probe()
        self.assertIn("desktop=AirGrabber-tests-selftest", done.stdout)
        self.assertIn("console=0", done.stdout)

    def test_output_and_the_exit_code_pass_through(self) -> None:
        done = self.run_probe()
        self.assertEqual(done.returncode, 7)
        self.assertEqual(done.stderr.strip(), "oops")

    def test_a_missing_program_says_so(self) -> None:
        done = subprocess.run(
            [sys.executable, "-m", "tools.quiet_run", "--", "no-such-program-here"],
            capture_output=True,
            text=True,
            timeout=60,
        )
        self.assertEqual(done.returncode, 127)
        self.assertIn("could not start", done.stderr)


if __name__ == "__main__":
    unittest.main()
