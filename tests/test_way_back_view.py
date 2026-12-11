"""The old window's side of the way back (docs/companion/2026-12-11-way-back-contract.md, "From the
old window"): Settings → Updates & backup's "Use the new app again", only on an install that has the
new app and chose the old window. Stand-ins throughout: nothing is written and nothing restarts."""

from __future__ import annotations

import unittest
from types import SimpleNamespace
from typing import Any
from unittest import mock

from app.i18n_nl import NL
from app.services.updates import INSTALL_DIR
from app.ui import main_window
from app.ui.main_window import NEW_APP_FAILED, MainWindow
from app.ui.settings_dialog import NEW_APP_BUTTON, NEW_APP_TEXT, NEW_APP_TITLE
from app.ui.settings_pages_registry import PAGE_UPDATES
from tests.test_settings_registry import RegistryCase, shown_texts


class SettingsLineTests(RegistryCase):
    async def test_the_button_shows_only_where_it_is_offered(self) -> None:  # the window needs a loop
        without, _ = self.window(section=PAGE_UPDATES)
        self.assertIsNone(without.new_app_button)
        self.assertNotIn(NEW_APP_TITLE, shown_texts(without.page(PAGE_UPDATES)))
        without.destroy()

        clicked = mock.Mock()
        dialog, _ = self.window(section=PAGE_UPDATES, on_use_new_app=clicked)
        texts = shown_texts(dialog.page(PAGE_UPDATES))
        self.assertIn(NEW_APP_TITLE, texts)
        self.assertIn(NEW_APP_TEXT, texts)
        button = dialog.new_app_button
        assert button is not None
        self.assertEqual(button.cget("text"), NEW_APP_BUTTON)
        button.invoke()
        clicked.assert_called_once_with()
        for text in (NEW_APP_TITLE, NEW_APP_TEXT, NEW_APP_BUTTON, NEW_APP_FAILED):
            self.assertIn(text, NL)


class SwitchTests(unittest.TestCase):
    def setUp(self) -> None:
        self.install = mock.patch.object(main_window, "desktop_install").start()
        self.addCleanup(mock.patch.stopall)
        self.done: list[str] = []

        def save(*_args: object) -> bool:
            self.done.append("saved")
            return True

        self.install.choose_window.side_effect = save
        window: Any = SimpleNamespace(
            _update_task=None,
            _close_settings=lambda: self.done.append("settings closed"),
            _forge=mock.Mock(may_close=mock.Mock(return_value=True)),
            set_status=mock.Mock(),
            restart=lambda: self.done.append("restart"),
        )
        window._use_new_app = lambda: MainWindow._use_new_app(window)
        self.window = window

    def test_offered_only_with_the_app_there_and_the_window_chosen(self) -> None:
        for present, chosen, offered in (
            (True, True, True),
            (True, False, False),
            (False, True, False),
        ):
            self.install.present.return_value = present
            self.install.window_chosen.return_value = chosen
            self.assertEqual(main_window.new_app_waiting(), offered)
        self.install.present.assert_called_with(INSTALL_DIR)

    def test_a_click_saves_the_choice_then_restarts(self) -> None:
        self.window._use_new_app()
        self.assertEqual(self.done, ["settings closed", "saved", "restart"])
        self.install.choose_window.assert_called_once_with(INSTALL_DIR, False)

    def test_a_choice_that_cant_be_saved_is_said_and_nothing_restarts(self) -> None:
        self.install.choose_window.side_effect = None
        self.install.choose_window.return_value = False
        self.window._use_new_app()
        self.assertNotIn("restart", self.done)
        self.window.set_status.assert_called_once()
        self.assertEqual(self.window.set_status.call_args.args[0], NEW_APP_FAILED)

    def test_nothing_is_saved_while_mediaforge_finishes_a_file(self) -> None:
        self.window._forge.may_close.return_value = False
        self.window._use_new_app()
        self.install.choose_window.assert_not_called()
        self.assertNotIn("restart", self.done)
        # MediaForge calls back when it may: then it goes on.
        [retry] = self.window._forge.may_close.call_args.args
        self.window._forge.may_close.return_value = True
        retry()
        self.assertEqual(self.done[-2:], ["saved", "restart"])

    def test_not_while_an_update_is_going_in(self) -> None:
        self.window._update_task = SimpleNamespace(done=lambda: False)
        self.window._use_new_app()
        self.assertEqual(self.done, [])
        self.install.choose_window.assert_not_called()


if __name__ == "__main__":
    unittest.main()
