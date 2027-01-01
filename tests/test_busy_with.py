"""What a server that retires must not end in the middle of (app/services/busy.py; contract 2026-12-31 §4)."""

from __future__ import annotations

import unittest
from dataclasses import dataclass

from app.services.busy import busy_with


@dataclass
class _Work:
    working: bool = False


class _Engine:
    def __init__(self, busy: bool) -> None:
        self._busy = busy

    def busy(self) -> bool:
        return self._busy


class BusyWithTests(unittest.TestCase):
    def test_nothing_under_way(self) -> None:
        self.assertEqual(busy_with(_Work(), _Work(), lambda: _Engine(False)), [])

    def test_each_kind_of_work_is_a_word(self) -> None:
        self.assertEqual(busy_with(_Work(True), _Work(), lambda: _Engine(False)), ["move"])
        self.assertEqual(busy_with(_Work(), _Work(True), lambda: _Engine(False)), ["delete"])
        self.assertEqual(busy_with(_Work(), _Work(), lambda: _Engine(True)), ["sort"])
        self.assertEqual(busy_with(_Work(True), _Work(True), lambda: _Engine(True)), ["move", "delete", "sort"])

    def test_mediaforge_not_running_is_not_busy(self) -> None:
        self.assertEqual(busy_with(_Work(), _Work(), lambda: None), [])

    def test_an_engine_that_cannot_say_is_never_a_reason_to_stay(self) -> None:
        def broken() -> _Engine:
            raise RuntimeError("x")

        self.assertEqual(busy_with(_Work(), _Work(), broken), [])
