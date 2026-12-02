"""The suite as the Docker image's server can run it: on Linux, with docker/requirements-server.txt.

    python -m tools.server_tests [--without-window-packages]

Every test module is loaded as `unittest discover -s tests -t .` would. A module that can't load
because it needs one of the window's packages (customtkinter, async-tkinter-loop, pystray,
pywebview, python-vlc, or tkinter itself: the server never imports them, tests/test_server_mode.py
checks it) is left out and counted; one that can't load for any other reason fails the run, as
does any test that fails. A test that loads but reaches for one of those packages itself (an
import inside the test, a `mock.patch` of a window module) is counted as skipped, as are the
tests that skip themselves away from Windows.

`--without-window-packages` hides those packages first, so this PC can run what the image would
(the CI's Linux leg installs only requirements-server.txt and needs no flag).

Each test gets at most TEST_LIMIT_S (`--test-limit`; 0: none): one that runs longer has every thread's
stack written out (faulthandler, the test's own frame among them) and the run ends there with exit code 1,
so a hang fails in minutes instead of at the CI job's timeout (the Linux leg's first runs, 2026-12-01).
"""

from __future__ import annotations

import argparse
import faulthandler
import re
import importlib.abc
import importlib.machinery
import sys
import unittest
from collections.abc import Iterator, Sequence
from types import ModuleType
from typing import Any, cast

# What only the window needs (requirements.txt minus docker/requirements-server.txt, plus tkinter).
WINDOW_PACKAGES = frozenset(
    {"customtkinter", "async_tkinter_loop", "pystray", "webview", "vlc", "tkinter", "_tkinter"}
)


TEST_LIMIT_S = 300.0  # one test, at most (a hang ends the run with every thread's stack)

_WINDOW_MODULE = re.compile(r"module '(app\.ui|app\.forge\.ui)(\.[\w.]+)?' has no attribute")
_MISSING = re.compile(r"ModuleNotFoundError: No module named '([^']+)'")


class _HideWindowPackages(importlib.abc.MetaPathFinder):
    """Makes the window's packages unimportable, as in the image."""

    def find_spec(
        self,
        fullname: str,
        path: Sequence[str] | None,
        target: ModuleType | None = None,
    ) -> importlib.machinery.ModuleSpec | None:
        if fullname.split(".")[0] in WINDOW_PACKAGES:
            raise ModuleNotFoundError(f"No module named {fullname!r}", name=fullname)
        return None


def hide_window_packages() -> None:
    for name in list(sys.modules):
        if name.split(".")[0] in WINDOW_PACKAGES:
            del sys.modules[name]
    sys.meta_path.insert(0, _HideWindowPackages())


def _tests(suite: unittest.TestSuite) -> Iterator[unittest.TestCase]:
    for test in suite:
        if isinstance(test, unittest.TestSuite):
            yield from _tests(test)
        else:
            yield test


def window_only(test: unittest.TestCase) -> bool:
    """A module that couldn't load because it needs a window's package (the loader keeps only
    the traceback's text: its last line names the module that wasn't found)."""
    if type(test).__name__ != "_FailedTest":
        return False
    lines = str(getattr(test, "_exception", "")).strip().splitlines()
    found = _MISSING.match(lines[-1]) if lines else None
    return found is not None and found.group(1).split(".")[0] in WINDOW_PACKAGES


def needs_window(error: BaseException | None) -> bool:
    """`error` (or what it came from) is a window package that couldn't be imported."""
    seen: set[int] = set()
    while error is not None and id(error) not in seen:
        seen.add(id(error))
        if isinstance(error, ModuleNotFoundError):
            name = error.name or ""
            if name.split(".")[0] in WINDOW_PACKAGES:
                return True
        # `mock.patch("app.ui.x.y")`: a window module whose import failed is an AttributeError.
        if isinstance(error, AttributeError) and _WINDOW_MODULE.match(str(error)):
            return True
        error = error.__cause__ or error.__context__
    return False


class _ServerResult(unittest.TextTestResult):
    """A test that needed the window's packages is a skip, not an error. Each test runs under
    `limit_s` (faulthandler's watchdog: past it, every thread's stack and exit code 1)."""

    limit_s = TEST_LIMIT_S

    def startTest(self, test: unittest.TestCase) -> None:  # noqa: N802
        if self.limit_s > 0:
            faulthandler.dump_traceback_later(self.limit_s, exit=True)
        super().startTest(test)

    def stopTest(self, test: unittest.TestCase) -> None:  # noqa: N802
        faulthandler.cancel_dump_traceback_later()
        super().stopTest(test)

    def addError(self, test: unittest.TestCase, err: Any) -> None:  # noqa: N802
        if needs_window(err[1]):
            self.addSkip(test, "needs the window's packages")
            return
        super().addError(test, err)


def server_suite(start: str = "tests", top: str = ".") -> tuple[unittest.TestSuite, list[str]]:
    """The suite without the modules that need the window; the left-out modules' names."""
    loader = unittest.TestLoader()
    whole = loader.discover(start, top_level_dir=top)
    kept = unittest.TestSuite()
    left_out: list[str] = []
    for test in _tests(whole):
        if window_only(test):
            left_out.append(test.id().removeprefix("unittest.loader._FailedTest."))
        else:
            kept.addTest(test)
    return kept, sorted(left_out)


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--without-window-packages", action="store_true")
    parser.add_argument("--list-left-out", action="store_true", help="name the modules left out")
    parser.add_argument(
        "--test-limit", type=float, default=TEST_LIMIT_S, help="seconds one test may take (0: none)"
    )
    args = parser.parse_args(argv)
    _ServerResult.limit_s = args.test_limit
    if args.without_window_packages:
        hide_window_packages()
    suite, left_out = server_suite()
    print(f"{len(left_out)} test module(s) need the window and are left out", flush=True)
    if args.list_left_out:
        for name in left_out:
            print(f"  {name}")
    runner = unittest.TextTestRunner(verbosity=1, resultclass=cast(Any, _ServerResult))
    result = runner.run(suite)
    return 0 if result.wasSuccessful() else 1


if __name__ == "__main__":
    sys.exit(main())
