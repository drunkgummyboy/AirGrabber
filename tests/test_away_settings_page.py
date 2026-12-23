"""Settings → Phone connection → "Use it away from home" (app/ui/away_settings.py), on a hidden Tk
root over a fake service face."""

from __future__ import annotations

import asyncio
import gc
import tkinter as tk
import unittest
from collections.abc import Callable
from typing import Any, cast
from unittest import mock

import customtkinter as ctk

from app.i18n import t
from app.services.away.service import AwayService, AwayStatus, Fallback
from app.ui.away_settings import (
    ACCOUNT_TEXT,
    FALLBACK_TEXT,
    FIREWALL_BUTTON,
    FIREWALL_DONE_TEXT,
    INSTALL_APP_BUTTON,
    INSTALLING_APP_TEXT,
    RUNNING_APP_TEXT,
    SIGN_IN_APP_TEXT,
    EXPIRED_TEXT,
    GETTING_TEXT,
    SIGN_IN_AGAIN_BUTTON,
    SIGN_IN_BUTTON,
    SIGN_OUT_BUTTON,
    STEP_HELPER,
    STEP_PHONE,
    AwayBox,
)
from app.ui.settings_layout import SettingsPage
from tests.test_backup_dialog import buttons

URL = "https://login.example.test/a/xyz"


class FakeAway:
    def __init__(self) -> None:
        self.current = AwayStatus("off")
        self.calls: list[str] = []
        self.listeners: list[Callable[[], None]] = []

    def status(self) -> AwayStatus:
        return self.current

    def subscribe(self, listener: Callable[[], None]) -> Callable[[], None]:
        self.listeners.append(listener)
        return lambda: self.listeners.remove(listener)

    def move(self, status: AwayStatus) -> None:
        self.current = status
        for listener in list(self.listeners):
            listener()

    async def switch(self, on: bool) -> None:
        self.calls.append(f"switch {on}")
        self.move(AwayStatus("starting" if on else "off"))

    async def sign_in(self) -> None:
        self.calls.append("sign_in")

    async def sign_out(self) -> None:
        self.calls.append("sign_out")
        self.move(AwayStatus("off"))

    async def install_app(self) -> None:
        self.calls.append("install_app")

    async def allow_firewall(self) -> None:
        self.calls.append("allow_firewall")


class PageTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        try:
            self.window = ctk.CTk()
        except tk.TclError as exc:  # no display
            self.skipTest(f"Tk unavailable: {exc}")
        self.window.withdraw()
        self.addCleanup(self._destroy_window)
        self.away = FakeAway()
        page = SettingsPage(self.window, "Phone connection", "note")
        page.frame.pack()
        self.page = page
        self.box = AwayBox(page, cast(AwayService, self.away))

    def _destroy_window(self) -> None:
        for job in self.window.tk.splitlist(self.window.tk.call("after", "info")):
            self.window.after_cancel(job)
        self.window.destroy()
        gc.collect()

    def shown(self) -> list[str]:
        self.window.update_idletasks()
        found: list[str] = []

        def walk(widget: Any) -> None:
            for child in widget.winfo_children():
                if child.winfo_manager() == "":
                    continue
                if isinstance(child, ctk.CTkLabel):
                    found.append(str(child.cget("text")))
                walk(child)

        walk(self.page.frame)
        return found

    def shown_buttons(self) -> dict[str, ctk.CTkButton]:
        return {n: b for n, b in buttons(self.page.frame).items() if b.winfo_manager() != ""}

    async def test_off_it_shows_only_the_switch(self) -> None:
        self.assertEqual(self.box.switch.get(), 0)
        self.assertNotIn(STEP_PHONE, " ".join(self.shown()))
        self.assertEqual(self.shown_buttons(), {})

    async def test_the_switch_turns_it_on_and_the_steps_show(self) -> None:
        self.box.switch.toggle()  # a click: the command runs
        await self.box.settled()
        self.window.update()
        self.assertEqual(self.away.calls, ["switch True"])
        steps = [text for text in self.shown() if text[:1] in "○✓"]
        self.assertEqual(len(steps), 4)
        self.assertEqual([text[0] for text in steps], ["✓", "○", "○", "○"])  # the helper started

    async def test_the_steps_get_their_tick_as_they_come_true(self) -> None:
        self.away.move(AwayStatus("getting_helper", progress=0.4))
        self.assertIn("○  1. " + t(GETTING_TEXT, percent=40), self.shown())
        self.away.move(AwayStatus("needs_login", login_url=URL))
        self.assertTrue(any(s.startswith("✓  1.") for s in self.shown()))
        self.assertTrue(any(s.startswith("○  2.") for s in self.shown()))
        self.away.move(AwayStatus("running", signed_in=True, hosts=("100.64.0.1",), account="Sam"))
        steps = [s for s in self.shown() if s[:1] in "○✓"]
        self.assertEqual([s[0] for s in steps], ["✓", "✓", "○", "○"])
        self.assertIn(t(ACCOUNT_TEXT, name="Sam"), self.shown())
        self.away.move(
            AwayStatus("running", signed_in=True, connected=True, hosts=("100.64.0.1",))
        )
        # A phone came through: it signed in, so step 3 is ticked with step 4.
        self.assertEqual([s[0] for s in self.shown() if s[:1] in "○✓"], ["✓", "✓", "✓", "✓"])

    async def test_the_link_is_opened_in_the_browser_and_signing_out_is_offered(self) -> None:
        self.away.move(AwayStatus("needs_login", login_url=URL))
        self.assertIn(t(SIGN_IN_BUTTON), self.shown_buttons())
        self.assertNotIn(t(SIGN_OUT_BUTTON), self.shown_buttons())
        with mock.patch("app.ui.away_settings.webbrowser.open") as opened:
            self.shown_buttons()[t(SIGN_IN_BUTTON)].invoke()
        opened.assert_called_once_with(URL)

    async def test_an_expired_sign_in_says_so_and_offers_signing_in_again(self) -> None:
        self.away.move(AwayStatus("expired", signed_in=True, login_url=URL))
        self.assertIn(t(EXPIRED_TEXT), self.shown())
        self.assertIn(t(SIGN_IN_AGAIN_BUTTON), self.shown_buttons())
        self.assertIn(t(SIGN_OUT_BUTTON), self.shown_buttons())

    async def test_without_a_link_the_button_asks_for_a_new_one(self) -> None:
        self.away.move(AwayStatus("needs_login", login_url=URL))
        self.box._login_url = ""
        self.box._sign_in()
        await self.box.settled()
        self.assertEqual(self.away.calls, ["sign_in"])

    async def test_signing_out_goes_through_the_service(self) -> None:
        self.away.move(AwayStatus("running", signed_in=True))
        self.shown_buttons()[t(SIGN_OUT_BUTTON)].invoke()
        await self.box.settled()
        self.assertEqual(self.away.calls, ["sign_out"])
        self.assertEqual(self.box.switch.get(), 0)

    async def test_what_is_wrong_is_one_plain_line(self) -> None:
        self.away.move(AwayStatus("blocked", problem="Smart App Control, plainly."))
        self.assertIn("Smart App Control, plainly.", self.shown())

    async def test_the_helper_step_names_its_size(self) -> None:
        self.away.move(AwayStatus("starting"))
        self.assertTrue(any(t(STEP_HELPER, size=22) in s for s in self.shown()))

    async def test_a_blocked_helper_offers_tailscales_app_on_a_click(self) -> None:
        self.away.move(AwayStatus("blocked", problem="Smart App Control, plainly."))
        self.assertNotIn(t(FALLBACK_TEXT), self.shown())  # no fallback offered yet
        self.away.move(
            AwayStatus("blocked", problem="Smart App Control, plainly.", fallback=Fallback("offer"))
        )
        self.assertIn(t(FALLBACK_TEXT), self.shown())
        self.assertIn("Smart App Control, plainly.", self.shown())
        self.assertEqual([s for s in self.shown() if s[:1] in "○✓"], [])  # the four steps wait
        self.shown_buttons()[t(INSTALL_APP_BUTTON)].invoke()
        await self.box.settled()
        self.assertEqual(self.away.calls, ["install_app"])  # only the click installs

    async def test_the_fallback_steps_follow_the_service(self) -> None:
        self.away.move(AwayStatus("blocked", fallback=Fallback("installing")))
        self.assertIn(t(INSTALLING_APP_TEXT), self.shown())
        self.assertNotIn(t(INSTALL_APP_BUTTON), self.shown_buttons())
        self.away.move(AwayStatus("blocked", fallback=Fallback("needs_signin", "offer")))
        self.assertIn(t(SIGN_IN_APP_TEXT), self.shown())
        self.shown_buttons()[t(FIREWALL_BUTTON)].invoke()
        await self.box.settled()
        self.assertEqual(self.away.calls, ["allow_firewall"])
        self.away.move(AwayStatus("running", hosts=("100.64.0.1",), fallback=Fallback("running", "done")))
        self.assertIn(t(RUNNING_APP_TEXT), self.shown())
        self.assertIn(t(FIREWALL_DONE_TEXT), self.shown())
        self.assertNotIn(t(FIREWALL_BUTTON), self.shown_buttons())

    async def test_it_stops_following_when_the_page_goes(self) -> None:
        self.assertEqual(len(self.away.listeners), 1)
        self.page.frame.destroy()
        self.window.update()
        self.assertEqual(self.away.listeners, [])
        await asyncio.sleep(0)


if __name__ == "__main__":
    unittest.main()
