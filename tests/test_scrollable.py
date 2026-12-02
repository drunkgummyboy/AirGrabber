"""app/ui/scrollable.py's guard for customtkinter's scrollbar: a drag that reaches it without its
click (CTk sets `_motion_center_offset` only there) moves it instead of raising AttributeError
(the owner's log, 2026-12-01)."""

from __future__ import annotations

import tkinter as tk
import unittest
from types import SimpleNamespace

import customtkinter as ctk

import app.ui.scrollable  # noqa: F401  (the guard)


class ScrollbarGuardTests(unittest.TestCase):
    def setUp(self) -> None:
        try:
            self.root = ctk.CTk()
        except tk.TclError as exc:  # no display
            self.skipTest(f"Tk unavailable: {exc}")
        self.root.withdraw()
        self.addCleanup(self.root.destroy)

    def test_a_drag_without_its_click_moves_the_bar(self) -> None:
        moved: list[tuple[object, ...]] = []
        bar = ctk.CTkScrollbar(self.root, command=lambda *args: moved.append(args))
        bar.pack()
        bar.set(0.0, 0.25)
        self.root.update()
        self.assertNotIn("_motion_center_offset", vars(bar))  # no click came first
        bar._on_motion(SimpleNamespace(x=5, y=60))  # raised AttributeError before the guard
        self.assertTrue(moved)
        self.assertGreater(bar.get()[0], 0.0)


if __name__ == "__main__":
    unittest.main()
