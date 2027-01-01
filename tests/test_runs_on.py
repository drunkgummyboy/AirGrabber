"""Where AirGrabber runs (app/runs_on.py; docs/companion/2026-12-31-one-windows-app-contract.md §1): the registry's
`RunsOn` value, read by main.py at every start. Nothing here reads this PC's registry."""

from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from app import desktop_install, runs_on


class SaysElsewhereTests(unittest.TestCase):
    def test_only_the_word_elsewhere_counts(self) -> None:
        for value in ("elsewhere", "Elsewhere", "  ELSEWHERE ", "elsewhere\n"):
            with self.subTest(value=value):
                self.assertTrue(runs_on.says_elsewhere(value))
        for other in (None, "", "here", "nas", "elsewhere!", "else where", "0", "1"):
            with self.subTest(value=other):
                self.assertFalse(runs_on.says_elsewhere(other))


class ElsewhereTests(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.install = Path(tmp.name)
        self.value: str | None = "elsewhere"
        self.app = mock.patch.object(desktop_install, "opens_app", return_value=True)
        self.app.start()
        self.addCleanup(self.app.stop)

    def elsewhere(self) -> bool:
        return runs_on.elsewhere(self.install, read=lambda name: self.value if name == "RunsOn" else None)

    def test_the_value_decides(self) -> None:
        self.assertTrue(self.elsewhere())
        self.value = None
        self.assertFalse(self.elsewhere())
        self.value = "here"
        self.assertFalse(self.elsewhere())

    def test_an_unreadable_value_is_here(self) -> None:
        def broken(_name: str) -> str | None:
            raise OSError("no")

        self.assertFalse(runs_on.elsewhere(self.install, read=broken))

    def test_it_reads_the_one_value_under_the_editions_own_key(self) -> None:
        asked: list[str] = []

        def read(name: str) -> str | None:
            asked.append(name)
            return "elsewhere"

        runs_on.elsewhere(self.install, read=read)
        self.assertEqual(asked, ["RunsOn"])
        self.assertEqual(runs_on.VALUE, "RunsOn")

    def test_without_an_app_that_can_open_it_is_ignored(self) -> None:
        # The Store's Python, a development copy, `.use-window`, no app in the install: a stale value
        # never leaves a PC with nothing to start.
        self.app.stop()
        with mock.patch.object(desktop_install, "opens_app", return_value=False):
            self.assertFalse(self.elsewhere())
        self.app.start()

    def test_never_in_the_docker_image(self) -> None:
        with mock.patch.object(runs_on, "in_image", return_value=True):
            self.assertFalse(self.elsewhere())

    def test_the_real_registry_is_not_read_in_tests(self) -> None:
        self.assertFalse(runs_on.elsewhere(self.install))  # tests/__init__.py fakes desktop_install's reader


class MenuNoteTests(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.data = Path(tmp.name)

    def test_the_note(self) -> None:
        self.assertFalse(runs_on.menu_is_away(self.data))
        runs_on.note_menu_away(self.data)
        self.assertTrue(runs_on.menu_is_away(self.data))
        runs_on.forget_menu_away(self.data)
        self.assertFalse(runs_on.menu_is_away(self.data))
        runs_on.forget_menu_away(self.data)  # nothing there: no error

    def test_a_note_that_cannot_be_written_is_said_not_raised(self) -> None:
        self.assertFalse(runs_on.note_menu_away(self.data / "missing" / "folder"))
        self.assertTrue(runs_on.note_menu_away(self.data))


class TellTests(unittest.TestCase):
    def test_it_never_raises_off_windows_or_without_a_box(self) -> None:
        with mock.patch.object(sys, "platform", "linux"):
            runs_on.tell("x")  # nothing to show, nothing raised
