"""The phone connection's Settings page (app/ui/phone_settings.py), on a hidden Tk root, over a
real PhoneService (tests/test_phone_service.py's ServiceCase)."""

from __future__ import annotations

import asyncio
import gc
import json
import socket
import sys
import tkinter as tk
import unittest
from types import SimpleNamespace
from typing import Any, cast
from unittest import mock

import customtkinter as ctk

from app.i18n import t
from app.models import Settings
from app.services import SettingsService
from app.services.phone.companion_app import PHONE_APP_URL
from app.services.phone.firewall import NetworkFacts
from app.services.phone.service import (
    CERTIFICATE_REMADE_TEXT,
    ENABLED_MARKER,
    FIREWALL_BLOCKS_TEXT,
    NEEDS_LIBRARY_TEXT,
    PACKAGES_MISSING_TEXT,
    PORT_BUSY_TEXT,
    PUBLIC_NETWORK_TEXT,
    PairingUnavailable,
    PhoneService,
)
from app.ui.phone_settings import (
    CODE_EXPIRED_TEXT,
    CONNECT_TEXT,
    DISCONNECT_TEXT,
    FIREWALL_TEXT,
    NO_PHONES_TEXT,
    SCAN_TEXT,
    SWITCH_TEXT,
    PhoneBox,
    code_picture,
)
from app.ui.settings_layout import SettingsPage
from tests.test_backup_dialog import FakeProwlarr, FakeRepository, FakeShortcut, buttons, texts
from tests.test_phone_service import PLEX_TOKEN, ServiceCase


class PageCase(ServiceCase):
    def setUp(self) -> None:
        try:
            self.window = ctk.CTk()
        except tk.TclError as exc:  # no display
            self.skipTest(f"Tk unavailable: {exc}")
        self.window.withdraw()
        self.addCleanup(self._destroy_window)

    def _destroy_window(self) -> None:
        for job in self.window.tk.splitlist(self.window.tk.call("after", "info")):
            self.window.after_cancel(job)
        self.window.destroy()
        gc.collect()

    async def settle(self) -> None:
        for _ in range(8):
            await asyncio.sleep(0.01)
            self.window.update()

    def box(self, **kwargs: Any) -> tuple[PhoneBox, SettingsPage]:
        page = SettingsPage(self.window, "Phone connection", "note")
        page.frame.pack()
        return PhoneBox(page, self.service, **kwargs), page

    def shown(self, page: SettingsPage) -> list[str]:
        """The texts on the page right now (what grid_remove hid doesn't count)."""
        self.window.update_idletasks()
        found: list[str] = []

        def walk(widget: Any) -> None:
            for child in widget.winfo_children():
                if child.winfo_manager() == "":
                    continue
                if isinstance(child, ctk.CTkLabel):
                    found.append(str(child.cget("text")))
                walk(child)

        walk(page.frame)
        return found

    def shown_buttons(self, page: SettingsPage) -> dict[str, ctk.CTkButton]:
        return {
            name: button
            for name, button in buttons(page.frame).items()
            if button.winfo_manager() != ""
        }


class PageTests(PageCase):
    async def test_without_a_library_the_page_is_one_line_and_follows_it(self) -> None:
        await self.service.set_on(True)
        await self.settings.update(plex_token="")
        box, page = self.box()
        heading = self.shown(page)[:2]  # the page's own title and note
        self.assertEqual(self.shown(page)[2:], [NEEDS_LIBRARY_TEXT])
        self.assertEqual(self.shown_buttons(page), {})
        await self.settings.update(plex_token=PLEX_TOKEN)
        self.assertNotIn(NEEDS_LIBRARY_TEXT, self.shown(page))
        self.assertIn(CONNECT_TEXT, self.shown_buttons(page))
        box.show_code()
        await self.settings.update(plex_token="")  # disconnected with a code on screen
        self.assertEqual(self.shown(page), [*heading, NEEDS_LIBRARY_TEXT])  # the code too is gone
        await self.settings.update(folder_library_on=True, film_folders=(str(self.root),))
        self.assertNotIn(NEEDS_LIBRARY_TEXT, self.shown(page))  # the folders are a library too
        self.assertIn(CONNECT_TEXT, self.shown_buttons(page))

    async def test_off_shows_the_switch_and_the_firewall_line(self) -> None:
        box, page = self.box()
        self.assertEqual(str(box.switch.cget("text")), SWITCH_TEXT)
        self.assertEqual(box.switch.get(), 0)
        self.assertIn(FIREWALL_TEXT, self.shown(page))
        self.assertNotIn(CONNECT_TEXT, self.shown_buttons(page))

    async def test_the_firewall_line_is_only_for_the_first_time(self) -> None:
        await self.service.set_on(True)
        await self.service.set_on(False)
        _, page = self.box()
        self.assertNotIn(FIREWALL_TEXT, self.shown(page))

    async def test_the_switch_turns_it_on_and_off(self) -> None:
        box, page = self.box()
        box.switch.toggle()
        await box.settled()
        self.assertTrue(self.settings.current.phone_connection_on)
        self.assertTrue(self.service.running)
        self.assertIn(CONNECT_TEXT, self.shown_buttons(page))
        box.switch.toggle()
        await box.settled()
        self.assertFalse(self.service.running)
        self.assertNotIn(CONNECT_TEXT, self.shown_buttons(page))

    async def test_connect_a_phone_shows_the_code_until_the_phone_pairs(self) -> None:
        await self.service.set_on(True)
        box, page = self.box()
        self.assertNotIn(SCAN_TEXT, self.shown(page))
        self.assertIn(NO_PHONES_TEXT, self.shown(page))
        self.shown_buttons(page)[CONNECT_TEXT].invoke()
        self.assertIn(SCAN_TEXT, self.shown(page))
        self.assertIsNotNone(box.code_image)

        payload = self.service.new_pairing_payload()
        await self.ask(
            "POST", "/v1/pair", {"code": json.loads(payload)["code"], "name": "Sam's phone"}
        )
        await self.settle()
        self.assertNotIn(SCAN_TEXT, self.shown(page))
        self.assertIn("Sam's phone", self.shown(page))
        self.assertNotIn(NO_PHONES_TEXT, self.shown(page))

    async def test_a_code_goes_away_when_it_expires(self) -> None:
        await self.service.set_on(True)
        _, page = self.box(code_seconds=0.01)
        self.shown_buttons(page)[CONNECT_TEXT].invoke()
        self.assertIn(SCAN_TEXT, self.shown(page))
        await asyncio.sleep(0.05)
        self.assertNotIn(SCAN_TEXT, self.shown(page))
        self.assertIn(CODE_EXPIRED_TEXT, self.shown(page))

    async def test_disconnect_takes_a_phone_off_the_list(self) -> None:
        await self.service.set_on(True)
        await self.pair("Sam's phone")
        box, page = self.box()
        self.assertIn("Sam's phone", self.shown(page))
        self.shown_buttons(page)[DISCONNECT_TEXT].invoke()
        await box.settled()
        await self.settle()
        self.assertEqual(self.service.phones(), ())
        self.assertNotIn("Sam's phone", self.shown(page))

    async def test_a_problem_shows_plainly(self) -> None:
        with socket.socket() as taken:
            taken.bind(("0.0.0.0", self.port))
            taken.listen()
            await self.service.set_on(True)
            _, page = self.box()
            self.assertIn(PORT_BUSY_TEXT, self.shown(page))
            self.assertNotIn(CONNECT_TEXT, self.shown_buttons(page))

    async def test_the_network_hint_shows_while_it_is_on(self) -> None:
        self.network = NetworkFacts(public=True, blocked=False)
        _, page = self.box()
        await self.settle()
        self.assertEqual(self.network_checks, 0)  # off: Windows isn't asked
        self.assertNotIn(PUBLIC_NETWORK_TEXT, self.shown(page))
        await self.service.set_on(True)
        box, page = self.box()  # the page opened again: Windows is asked again
        await box.settled()
        self.assertEqual(self.network_checks, 1)
        self.assertIn(PUBLIC_NETWORK_TEXT, self.shown(page))
        self.network = NetworkFacts(public=False, blocked=True)  # now Private, but blocked
        await self.service.check_network()
        self.assertNotIn(PUBLIC_NETWORK_TEXT, self.shown(page))
        self.assertIn(FIREWALL_BLOCKS_TEXT, self.shown(page))
        await self.service.set_on(False)
        self.assertNotIn(FIREWALL_BLOCKS_TEXT, self.shown(page))

    async def test_turning_it_on_asks_windows(self) -> None:
        self.network = NetworkFacts(public=False, blocked=True)
        box, page = self.box()
        box.switch.toggle()
        await box.settled()
        self.assertEqual(self.network_checks, 1)
        self.assertIn(FIREWALL_BLOCKS_TEXT, self.shown(page))

    async def test_a_remade_certificate_shows_plainly(self) -> None:
        await self.service.set_on(True)
        await self.pair()
        await self.service.set_on(False)
        for name in ("certificate.pem", "key.pem"):
            (self.root / "phone" / name).unlink()
        await self.service.set_on(True)
        _, page = self.box()
        self.assertIn(CERTIFICATE_REMADE_TEXT, self.shown(page))

    async def test_a_code_that_cant_be_made_says_why(self) -> None:
        await self.service.set_on(True)
        _, page = self.box()
        with mock.patch.object(
            self.service, "new_pairing_payload", side_effect=PairingUnavailable("Why not.")
        ):
            self.shown_buttons(page)[CONNECT_TEXT].invoke()
        self.assertIn("Why not.", self.shown(page))
        self.assertNotIn(SCAN_TEXT, self.shown(page))

    async def test_the_page_says_so_when_cryptography_is_missing(self) -> None:
        with mock.patch.dict(sys.modules, {"cryptography": None}):
            await self.service.set_on(True)
        _, page = self.box()
        self.assertIn(PACKAGES_MISSING_TEXT, self.shown(page))
        self.assertNotIn(CONNECT_TEXT, self.shown_buttons(page))

    async def test_the_page_says_so_when_segno_is_missing(self) -> None:
        await self.service.set_on(True)
        _, page = self.box()
        with mock.patch.dict(sys.modules, {"segno": None}):
            self.shown_buttons(page)[CONNECT_TEXT].invoke()
        self.assertIn(PACKAGES_MISSING_TEXT, self.shown(page))
        self.assertNotIn(SCAN_TEXT, self.shown(page))

    async def test_the_box_stops_listening_when_it_goes(self) -> None:
        box, page = self.box()
        self.assertTrue(box.listening)
        page.frame.destroy()
        await self.settle()
        self.assertFalse(box.listening)
        await self.service.set_on(True)  # would touch a dead widget

    def settings_window(self, phone: PhoneService) -> Any:
        from app.ui.settings_dialog import SettingsDialog

        dialog = SettingsDialog(
            self.window,
            SettingsService(FakeRepository(), Settings()),  # type: ignore[arg-type]
            search=mock.MagicMock(),
            station=mock.MagicMock(),
            updates=cast(Any, SimpleNamespace(current="3.1.0", previous_version=None)),
            torrent_app=mock.MagicMock(find=mock.AsyncMock(return_value=None)),
            discovery=mock.MagicMock(),
            prowlarr=cast(Any, FakeProwlarr()),
            startup_shortcut=FakeShortcut(),
            phone=phone,
        )
        self.addCleanup(lambda: dialog.destroy() if dialog.winfo_exists() else None)
        return dialog

    async def test_the_settings_window_has_the_page(self) -> None:
        from app.ui.settings_pages_registry import PAGE_PHONE

        dialog = self.settings_window(self.service)
        self.assertIn(PAGE_PHONE, dialog.sections)
        self.assertIn(FIREWALL_TEXT, texts(dialog.page(PAGE_PHONE)))

    async def test_open_to_everyone_without_the_marker_the_page_is_there(self) -> None:
        from app.services.phone import service as phone_service
        from app.ui.settings_pages_registry import PAGE_PHONE

        self.assertTrue(phone_service.OPEN_TO_EVERYONE)  # since 3.23.0
        (self.root / ENABLED_MARKER).unlink()
        service = self.make_service()
        self.assertFalse(service.can_switch)  # the hidden switch has nothing to switch
        dialog = self.settings_window(service)
        self.assertIn(PAGE_PHONE, dialog.sections)

    @mock.patch("app.services.phone.service.OPEN_TO_EVERYONE", False)
    async def test_without_the_marker_the_settings_window_has_no_page(self) -> None:
        from app.ui.settings_pages_registry import PAGE_PHONE

        (self.root / ENABLED_MARKER).unlink()
        dialog = self.settings_window(self.make_service())
        self.assertNotIn(PAGE_PHONE, dialog.sections)
        self.assertNotIn(PAGE_PHONE, dialog._items)
        self.assertNotIn(PAGE_PHONE, texts(dialog._sidebar))
        self.assertIsNone(dialog.phone_box)

    async def test_seven_quick_clicks_on_the_version_switch_the_phone_features(self) -> None:
        from app.ui.settings_dialog import PHONE_OFF_TITLE, PHONE_ON_TITLE
        from app.ui.settings_pages_registry import PAGE_UPDATES

        marker = self.root / ENABLED_MARKER
        dialog = self.settings_window(self.service)
        dialog.page(PAGE_UPDATES)
        for n in range(6):
            dialog.version_clicked(now=100.0 + n)
        await self.settle()
        self.assertTrue(marker.is_file())  # six: nothing
        dialog.version_clicked(now=110.0)  # too slow: counting starts again
        for n in range(6):
            dialog.version_clicked(now=111.0 + n)
        await self.settle()
        self.assertFalse(marker.exists())
        self.assertTrue(self.service.available)  # this start keeps what it had
        off = dialog.phone_switch_dialog
        assert off is not None
        self.assertEqual(off.title(), t(PHONE_OFF_TITLE))
        self.assertIsNone(off.code_image)  # off: no download code
        self.assertIsNone(off.restart_button)  # no restart to offer here
        off.close()
        for n in range(7):
            dialog.version_clicked(now=200.0 + n)
        await self.settle()
        self.assertTrue(marker.is_file())
        on = dialog.phone_switch_dialog
        assert on is not None
        self.assertEqual(on.title(), t(PHONE_ON_TITLE))
        self.assertIsNotNone(on.code_image)  # the phone app's download code
        on.close()

    async def test_the_page_offers_the_phone_app(self) -> None:
        from app.ui.phone_app import GET_APP_TITLE, PHONE_APP_URL

        self.assertTrue(PHONE_APP_URL.startswith("https://github.com/drunkgummyboy/AirGrabber/"))
        box, _ = self.box()
        box.app_button.invoke()
        first = box.app_dialog
        assert first is not None
        self.addCleanup(first.close)
        self.assertEqual(first.title(), t(GET_APP_TITLE))
        self.assertIsNotNone(first.code_image)
        box.app_button.invoke()
        self.assertIs(box.app_dialog, first)  # one at a time

    async def test_the_restart_button(self) -> None:
        from app.ui.phone_app import PhoneAppDialog

        restarted = mock.Mock()
        dialog = PhoneAppDialog(self.window, title="x", show_code=False, on_restart=restarted)
        assert dialog.restart_button is not None
        dialog.restart_button.invoke()
        restarted.assert_called_once_with()
        self.assertFalse(dialog.winfo_exists())


class CodePictureTests(unittest.TestCase):
    def test_the_picture_is_square_black_on_white_with_a_quiet_edge(self) -> None:
        picture = code_picture('{"v":1,"code":"abc"}', 300)
        width, height = picture.size
        self.assertEqual(width, height)
        self.assertLessEqual(width, 300)
        self.assertGreater(width, 150)
        self.assertEqual(picture.getpixel((0, 0)), 255)  # white: the edge a scanner needs
        self.assertEqual(set(picture.tobytes()), {0, 255})  # black too, nothing between


if __name__ == "__main__":
    unittest.main()
