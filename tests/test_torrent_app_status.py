"""The torrent-program status line with qBittorrent: found and set up ("installed and ready"),
found but still with its pop-up (the "Set up qBittorrent for AirGrabber" button), setting up,
waiting for qBittorrent to close, failing; installing it from here sets it up too (a failed
install says why, with "Try again" where it helps; an installed qBittorrent that Windows won't
open torrents with points to Windows' Default apps instead of the website); and the
"AirGrabber look in qBittorrent" switch (shown once set up, not over a theme of the user's own;
switching waits for qBittorrent to close). A fake TorrentAppService; nothing is installed or
changed on this PC."""

from __future__ import annotations

import asyncio
import gc
import tkinter as tk
import unittest
from collections.abc import Callable
from unittest import mock

import customtkinter as ctk

from app.models import (
    QBittorrentInstallResult,
    QBittorrentSetupResult,
    QBittorrentState,
    TorrentApp,
)
from app.ui import theme
from app.ui import torrent_app_status as tas
from app.ui.torrent_app_status import (
    DEFAULT_APPS_URL,
    INSTEAD_BUTTON_TEXT,
    LOOK_SWITCH_TEXT,
    INSTALL_PROBLEM_TEXTS,
    LOOK_WAITING_TEXT,
    SETUP_BUTTON_TEXT,
    TorrentAppStatus,
    TorrentStatus,
    found_status,
    install_reason,
    look_line,
    setup_status,
    torrent_look,
)

QBIT = TorrentApp(name="qBittorrent")
QUIET = QBittorrentState(exists=True, quiet=True, save_path=r"C:\Users\Alex\Downloads")
NOISY = QBittorrentState(exists=True, quiet=False, save_path=r"C:\Users\Alex\Downloads")


class LookTests(unittest.TestCase):
    def test_what_a_look_finds(self) -> None:
        self.assertIs(found_status(None, None), TorrentStatus.MISSING)
        self.assertIs(found_status(TorrentApp(name="Deluge"), None), TorrentStatus.FOUND)
        self.assertIs(found_status(QBIT, QUIET), TorrentStatus.READY)
        self.assertIs(found_status(QBIT, NOISY), TorrentStatus.SETUP_NEEDED)
        self.assertIs(found_status(QBIT, None), TorrentStatus.SETUP_NEEDED)  # unreadable: offer it
        # AirGrabber uses its qBittorrent instead of the program Windows has: qBittorrent's state.
        deluge = TorrentApp(name="Deluge")
        self.assertIs(found_status(deluge, QUIET, instead=True), TorrentStatus.READY)
        self.assertIs(found_status(deluge, NOISY, instead=True), TorrentStatus.SETUP_NEEDED)

    def test_another_program_and_qbittorrent_instead(self) -> None:
        found = torrent_look(TorrentStatus.FOUND, "Deluge", may_switch=True)
        self.assertEqual(found.text, "✓ Deluge found")
        self.assertTrue(found.instead_button)
        self.assertFalse(torrent_look(TorrentStatus.FOUND, "Deluge").instead_button)
        ready = torrent_look(TorrentStatus.READY, instead="Deluge")
        self.assertEqual(ready.text, "✓ qBittorrent is installed and ready")
        self.assertEqual(
            ready.reason,
            "AirGrabber now sends downloads to qBittorrent. Links you click in your browser still "
            "open in Deluge.",
        )
        self.assertTrue(ready.back_button)
        self.assertFalse(ready.retry_button)
        self.assertFalse(torrent_look(TorrentStatus.READY).back_button)
        self.assertEqual(INSTEAD_BUTTON_TEXT, "Use qBittorrent instead")

    def test_after_a_setup_try(self) -> None:
        self.assertIs(setup_status(QBittorrentSetupResult.DONE), TorrentStatus.READY)
        self.assertIs(setup_status(QBittorrentSetupResult.ALREADY), TorrentStatus.READY)
        self.assertIs(setup_status(QBittorrentSetupResult.RUNNING), TorrentStatus.SETUP_WAITING)
        self.assertIs(setup_status(QBittorrentSetupResult.FAILED), TorrentStatus.SETUP_FAILED)

    def test_the_lines(self) -> None:
        ready = torrent_look(TorrentStatus.READY)
        self.assertEqual((ready.text, ready.color), ("✓ qBittorrent is installed and ready", theme.SUCCESS))
        self.assertFalse(ready.setup_button or ready.install_button)

        needed = torrent_look(TorrentStatus.SETUP_NEEDED)
        self.assertEqual((needed.text, needed.color), ("✓ qBittorrent found", theme.SUCCESS))
        self.assertTrue(needed.setup_button)

        waiting = torrent_look(TorrentStatus.SETUP_WAITING)
        self.assertEqual(
            (waiting.text, waiting.color),
            ("Close qBittorrent to finish: AirGrabber sets it up as soon as it's closed.", theme.WARNING),
        )
        self.assertFalse(waiting.setup_button)

        failed = torrent_look(TorrentStatus.SETUP_FAILED)
        self.assertEqual((failed.text, failed.color), ("Couldn't change qBittorrent's settings.", theme.DANGER))
        self.assertTrue(failed.setup_button)  # try again

        self.assertEqual(torrent_look(TorrentStatus.SETTING_UP).text, "Setting up qBittorrent…")
        self.assertFalse(torrent_look(TorrentStatus.FOUND, "Deluge").setup_button)
        self.assertEqual(SETUP_BUTTON_TEXT, "Set up qBittorrent for AirGrabber (no pop-up for each download)")

    def test_why_an_install_failed(self) -> None:
        failed = torrent_look(TorrentStatus.FAILED, problem=QBittorrentInstallResult.DECLINED)
        self.assertEqual((failed.text, failed.color), ("Couldn't install it automatically.", theme.DANGER))
        self.assertTrue(failed.download_link and failed.retry_button)
        self.assertEqual(
            failed.reason, "Windows asked for permission and didn't get it. Try again and choose Yes."
        )
        # Every problem has its words; only winget missing and a blocking policy get no retry.
        problems = set(QBittorrentInstallResult) - {QBittorrentInstallResult.INSTALLED}
        self.assertEqual(set(INSTALL_PROBLEM_TEXTS), problems)
        no_retry = {p for p in problems if not install_reason(p)[1]}
        self.assertEqual(
            no_retry, {QBittorrentInstallResult.NO_WINGET, QBittorrentInstallResult.BLOCKED}
        )
        self.assertEqual(install_reason(None), ("", False))
        self.assertEqual(install_reason(QBittorrentInstallResult.INSTALLED), ("", False))
        plain = torrent_look(TorrentStatus.FAILED)  # no reason known: the line alone
        self.assertEqual((plain.reason, plain.retry_button), ("", False))

    def test_installed_but_not_linked_points_to_default_apps(self) -> None:
        look = torrent_look(TorrentStatus.FAILED, problem=QBittorrentInstallResult.NOT_LINKED)
        self.assertEqual(
            (look.text, look.color),
            ("Windows doesn't open torrents with qBittorrent yet.", theme.DANGER),
        )
        self.assertTrue(look.default_apps_link and look.retry_button)
        self.assertFalse(look.download_link)  # it is installed: no website
        self.assertEqual(
            look.reason,
            "In Default apps, choose qBittorrent for .torrent and MAGNET, then click Try again.",
        )
        self.assertNotIn("Yes", look.reason)  # qBittorrent 5 never asks
        self.assertEqual(DEFAULT_APPS_URL, "ms-settings:defaultapps?registeredAppMachine=qBittorrent")
        other = torrent_look(TorrentStatus.FAILED, problem=QBittorrentInstallResult.OFFLINE)
        self.assertFalse(other.default_apps_link)


class FakeTorrentApp:
    """TorrentAppService: `app` found, qBittorrent's `state`, setup answers in turn; AirGrabber's
    `look` and the answers to switching it (a DONE / ALREADY one changes `look`)."""

    def __init__(
        self,
        app: TorrentApp | None,
        state: QBittorrentState | None = None,
        answers: list[QBittorrentSetupResult] | None = None,
        installed: bool | QBittorrentInstallResult = True,
        look: bool | None = None,
        look_answers: list[QBittorrentSetupResult] | None = None,
    ) -> None:
        self.app = app
        self.state = state
        self.answers = list(answers or [QBittorrentSetupResult.DONE])
        # One answer, or a list answered in turn (the last one repeats).
        self.installs: list[QBittorrentInstallResult] = (
            [QBittorrentInstallResult.INSTALLED if installed else QBittorrentInstallResult.FAILED]
            if isinstance(installed, bool)
            else [installed]
        )
        self.install_calls = 0
        self.reinstalls: list[bool] = []
        self.setups = 0
        self.look = look
        self.look_answers = list(look_answers or [QBittorrentSetupResult.DONE])
        self.look_calls: list[bool] = []
        # "Use qBittorrent instead": offered (`may_switch`); whether a setup points AirGrabber at
        # it (`points`); the program it is used instead of once it does (`instead`).
        self.may_switch = False
        self.points = True
        self.instead: str | None = None
        self.instead_installs = 0
        self.back = 0
        self.own = False  # AirGrabber's own qBittorrent (its Web UI), whatever Windows has
        self.blocked: str | None = None  # the Microsoft Store's Python's line (none: may change)
        self.web_ui_missing = False  # its own qBittorrent's Web UI isn't in its settings file

    async def qbittorrent_look(self) -> bool | None:
        return self.look

    async def set_qbittorrent_look(self, on: bool) -> QBittorrentSetupResult:
        self.look_calls.append(on)
        answer = self.look_answers.pop(0) if len(self.look_answers) > 1 else self.look_answers[0]
        if answer in (QBittorrentSetupResult.DONE, QBittorrentSetupResult.ALREADY):
            self.look = on
        return answer

    async def find(self) -> TorrentApp | None:
        return self.app

    async def qbittorrent_state(self) -> QBittorrentState | None:
        return self.state

    async def install_qbittorrent(self) -> QBittorrentInstallResult:
        self.install_calls += 1
        answer = self.installs.pop(0) if len(self.installs) > 1 else self.installs[0]
        if answer.installed:
            self.app = QBIT
        return answer

    async def reinstall_qbittorrent(self, *, clean: bool) -> QBittorrentInstallResult:
        self.reinstalls.append(clean)
        answer = self.installs.pop(0) if len(self.installs) > 1 else self.installs[0]
        return answer

    async def set_up_qbittorrent(self) -> QBittorrentSetupResult:
        self.setups += 1
        answer = self.answers.pop(0) if len(self.answers) > 1 else self.answers[0]
        done = answer in (QBittorrentSetupResult.DONE, QBittorrentSetupResult.ALREADY)
        if done and self.points and self.app is not None and self.app.name != "qBittorrent":
            self.instead = self.app.name
            self.state = QUIET
        return answer

    def instead_of(self, app: TorrentApp | None) -> str | None:
        return self.instead

    def uses_own_qbittorrent(self) -> bool:
        return self.own or self.instead is not None

    def blocked_reason(self) -> str | None:
        return self.blocked

    async def own_web_ui_missing(self) -> bool:
        return self.web_ui_missing

    def may_use_qbittorrent_instead(self, app: TorrentApp | None) -> bool:
        return self.may_switch and self.instead is None

    async def install_for_airgrabber(self) -> QBittorrentInstallResult:
        self.instead_installs += 1
        return self.installs.pop(0) if len(self.installs) > 1 else self.installs[0]

    async def use_windows_program_again(self) -> None:
        self.back += 1
        self.instead = None


class WidgetTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        try:
            self.root = ctk.CTk()
        except tk.TclError as exc:  # no display
            self.skipTest(f"Tk unavailable: {exc}")
        self.root.withdraw()
        self.addCleanup(self._destroy_root)

    def _destroy_root(self) -> None:
        for job in self.root.tk.splitlist(self.root.tk.call("after", "info")):
            self.root.after_cancel(job)
        self.root.destroy()
        gc.collect()

    def status(self, service: FakeTorrentApp) -> TorrentAppStatus:
        widget = TorrentAppStatus(self.root, torrent_app=service, wraplength=400)  # type: ignore[arg-type]
        widget.pack()
        return widget

    async def until(self, check: Callable[[], bool]) -> None:
        for _ in range(200):
            if check():
                return
            await asyncio.sleep(0.01)
        self.fail("never happened")

    def button_shows(self, widget: TorrentAppStatus) -> bool:
        return bool(widget._setup_button.winfo_manager())

    def reinstall_shows(self, widget: TorrentAppStatus) -> bool:
        return bool(widget.reinstall_button.winfo_manager())

    async def test_settings_offers_a_reinstall_of_qbittorrent_only(self) -> None:
        widget = TorrentAppStatus(
            self.root, torrent_app=FakeTorrentApp(QBIT, QUIET), wraplength=400, reinstall=True  # type: ignore[arg-type]
        )
        widget.refresh()
        await self.until(lambda: widget.status is TorrentStatus.READY)
        self.assertTrue(self.reinstall_shows(widget))
        other = TorrentAppStatus(
            self.root, torrent_app=FakeTorrentApp(TorrentApp(name="Deluge")), wraplength=400, reinstall=True  # type: ignore[arg-type]
        )
        other.refresh()
        await self.until(lambda: other.status is TorrentStatus.FOUND)
        self.assertFalse(self.reinstall_shows(other))
        welcome = self.status(FakeTorrentApp(QBIT, QUIET))  # the welcome: no reinstall
        welcome.refresh()
        await self.until(lambda: welcome.status is TorrentStatus.READY)
        self.assertFalse(self.reinstall_shows(welcome))

    async def test_the_dialog_asks_repair_or_clean_start(self) -> None:
        from app.ui.reinstall_dialog import ReinstallDialog

        chosen: list[bool] = []
        dialog = ReinstallDialog(self.root, on_choice=chosen.append)
        self.assertEqual(dialog.repair_button.cget("text"), "Repair")
        dialog.clean_button.invoke()
        self.assertEqual(chosen, [True])
        self.assertFalse(dialog.winfo_exists())
        dialog = ReinstallDialog(self.root, on_choice=chosen.append)
        dialog.cancel_button.invoke()
        self.assertEqual(chosen, [True])

    async def test_a_reinstall_sets_it_up_again(self) -> None:
        service = FakeTorrentApp(QBIT, QUIET)
        widget = TorrentAppStatus(self.root, torrent_app=service, wraplength=400, reinstall=True)  # type: ignore[arg-type]
        widget.pack()
        widget.reinstall(clean=True)
        self.assertEqual(widget._label.cget("text"), "Reinstalling… Windows may ask for permission")
        await self.until(lambda: widget.status is TorrentStatus.READY)
        self.assertEqual((service.reinstalls, service.setups), ([True], 1))

    async def test_while_qbittorrent_is_open_it_says_close_it_and_tries_again(self) -> None:
        service = FakeTorrentApp(QBIT, QUIET, installed=QBittorrentInstallResult.RUNNING)
        widget = TorrentAppStatus(self.root, torrent_app=service, wraplength=400, reinstall=True)  # type: ignore[arg-type]
        widget.pack()
        widget.reinstall(clean=False)
        await self.until(lambda: widget.status is TorrentStatus.REINSTALL_FAILED)
        self.assertEqual(widget._label.cget("text"), "Couldn't reinstall qBittorrent.")
        self.assertEqual(
            widget._reason.cget("text"),
            "qBittorrent is open. Close it (also from the tray), then try again.",
        )
        self.assertTrue(self.reinstall_shows(widget))
        service.installs = [QBittorrentInstallResult.INSTALLED]
        widget._retry_button.invoke()
        await self.until(lambda: widget.status is TorrentStatus.READY)
        self.assertEqual(service.reinstalls, [False, False])  # the same choice again
        self.assertEqual(service.install_calls, 0)

    async def test_use_qbittorrent_instead_and_back(self) -> None:
        deluge = TorrentApp(name="Deluge")
        service = FakeTorrentApp(deluge)
        service.may_switch = True
        widget = TorrentAppStatus(self.root, torrent_app=service, wraplength=400, reinstall=True)  # type: ignore[arg-type]
        widget.pack()
        widget.refresh()
        await self.until(lambda: widget.status is TorrentStatus.FOUND)
        self.assertTrue(widget._instead_button.winfo_manager())
        self.assertFalse(self.reinstall_shows(widget))
        widget._instead_button.invoke()
        await self.until(lambda: widget.status is TorrentStatus.READY)
        self.assertEqual((service.instead_installs, service.setups, service.install_calls), (1, 1, 0))
        self.assertEqual(service.app, deluge)  # Windows' own choice stays
        self.assertEqual(
            widget._reason.cget("text"),
            "AirGrabber now sends downloads to qBittorrent. Links you click in your browser still "
            "open in Deluge.",
        )
        self.assertEqual(widget._back_button.cget("text"), "Use Deluge again")
        self.assertTrue(widget._back_button.winfo_manager())
        self.assertTrue(self.reinstall_shows(widget))  # an AirGrabber qBittorrent
        self.assertFalse(widget._instead_button.winfo_manager())
        widget._back_button.invoke()
        await self.until(lambda: widget.status is TorrentStatus.FOUND)
        self.assertEqual(service.back, 1)
        self.assertTrue(widget._instead_button.winfo_manager())
        self.assertFalse(widget._back_button.winfo_manager())

    async def test_use_qbittorrent_instead_says_why_not(self) -> None:
        service = FakeTorrentApp(
            TorrentApp(name="Deluge"), installed=QBittorrentInstallResult.OFFLINE
        )
        service.may_switch = True
        widget = self.status(service)
        widget.refresh()
        await self.until(lambda: widget.status is TorrentStatus.FOUND)
        widget.use_instead()
        await self.until(lambda: widget.status is TorrentStatus.FAILED)
        self.assertEqual(
            widget._reason.cget("text"),
            "Windows couldn't download it. Check your internet connection, then try again.",
        )
        service.installs = [QBittorrentInstallResult.INSTALLED]
        service.points = False  # its setup couldn't point AirGrabber at it
        widget._retry_button.invoke()  # "Use qBittorrent instead" again, not the plain install
        await self.until(lambda: service.setups == 1 and widget.status is TorrentStatus.FOUND)
        self.assertEqual((service.instead_installs, service.install_calls), (2, 0))
        self.assertEqual(
            widget._reason.cget("text"),
            "qBittorrent is set up, but AirGrabber couldn't send its downloads to it, so Deluge "
            "stays in use.",
        )
        self.assertTrue(widget._instead_button.winfo_manager())

    async def test_its_own_qbittorrent_whatever_windows_has(self) -> None:
        # Stored as its own qBittorrent: the first choice's line is qBittorrent's, ready, with
        # "Reinstall qBittorrent…", also when Windows has no torrent program set.
        service = FakeTorrentApp(None, QUIET)
        service.own = True
        widget = TorrentAppStatus(self.root, torrent_app=service, wraplength=400, reinstall=True)  # type: ignore[arg-type]
        widget.pack()
        widget.refresh()
        await self.until(lambda: widget.status is TorrentStatus.READY)
        self.assertEqual(widget._label.cget("text"), "✓ qBittorrent is installed and ready")
        self.assertTrue(self.reinstall_shows(widget))
        self.assertFalse(widget._back_button.winfo_manager())  # nothing to go back to
        widget.reinstall(clean=False)
        await self.until(lambda: service.setups == 1 and widget.status is TorrentStatus.READY)
        self.assertTrue(service.own)  # its choice stays

    async def test_its_own_qbittorrent_without_its_web_ui_offers_the_setup(self) -> None:
        # Carried over from the Microsoft Store's Python: the settings say "its own", the real
        # qBittorrent has no Web UI for it. "Set up qBittorrent for AirGrabber" does it again.
        service = FakeTorrentApp(TorrentApp(name="Deluge"), QUIET)
        service.own = True
        service.web_ui_missing = True
        widget = self.status(service)
        widget.refresh()
        await self.until(lambda: widget.status is TorrentStatus.SETUP_NEEDED)
        self.assertTrue(self.button_shows(widget))
        service.web_ui_missing = False
        widget._setup_button.invoke()
        await self.until(lambda: widget.status is TorrentStatus.READY)
        self.assertEqual(service.setups, 1)

    async def test_the_stores_python_refuses_up_front(self) -> None:
        from app.services.store_python import STORE_PYTHON_TEXT

        service = FakeTorrentApp(QBIT, NOISY)
        service.blocked = STORE_PYTHON_TEXT
        widget = TorrentAppStatus(self.root, torrent_app=service, wraplength=400, reinstall=True)  # type: ignore[arg-type]
        widget.pack()
        widget.refresh()
        await self.until(lambda: widget.status is TorrentStatus.SETUP_NEEDED)
        widget._setup_button.invoke()
        self.assertEqual(widget._label.cget("text"), STORE_PYTHON_TEXT)
        widget.reinstall(clean=True)
        widget.use_instead()
        await asyncio.sleep(0.05)
        self.assertEqual((service.setups, service.reinstalls, service.instead_installs), (0, [], 0))
        self.assertEqual(widget._label.cget("text"), STORE_PYTHON_TEXT)

    async def test_a_set_up_qbittorrent_is_ready(self) -> None:
        widget = self.status(FakeTorrentApp(QBIT, QUIET))
        widget.refresh()
        await self.until(lambda: widget.status is TorrentStatus.READY)
        self.assertEqual(widget._label.cget("text"), "✓ qBittorrent is installed and ready")
        self.assertFalse(self.button_shows(widget))

    async def test_the_button_sets_it_up(self) -> None:
        service = FakeTorrentApp(QBIT, NOISY)
        widget = self.status(service)
        widget.refresh()
        await self.until(lambda: widget.status is TorrentStatus.SETUP_NEEDED)
        self.assertTrue(self.button_shows(widget))
        widget._setup_button.invoke()
        await self.until(lambda: widget.status is TorrentStatus.READY)
        self.assertEqual(service.setups, 1)
        self.assertFalse(self.button_shows(widget))

    async def test_waits_for_qbittorrent_to_close(self) -> None:
        service = FakeTorrentApp(
            QBIT,
            NOISY,
            [QBittorrentSetupResult.RUNNING, QBittorrentSetupResult.RUNNING, QBittorrentSetupResult.DONE],
        )
        widget = self.status(service)
        with mock.patch.object(tas, "RETRY_SECONDS", 0.01):
            widget._set_up()
            await self.until(lambda: widget.status is TorrentStatus.SETUP_WAITING)
            widget.refresh()  # no look while waiting
            await self.until(lambda: widget.status is TorrentStatus.READY)
        self.assertEqual(service.setups, 3)

    async def test_stops_waiting_after_a_while(self) -> None:
        service = FakeTorrentApp(QBIT, NOISY, [QBittorrentSetupResult.RUNNING])
        widget = self.status(service)
        with mock.patch.object(tas, "RETRY_SECONDS", 0.01), mock.patch.object(tas, "RETRY_FOR_SECONDS", 0.05):
            widget._set_up()
            await self.until(lambda: widget.status is TorrentStatus.SETUP_NEEDED)
        self.assertTrue(self.button_shows(widget))  # for next time

    async def test_installing_sets_it_up_too(self) -> None:
        service = FakeTorrentApp(None)
        widget = self.status(service)
        widget.refresh()
        await self.until(lambda: widget.status is TorrentStatus.MISSING)
        widget._install_button.invoke()
        await self.until(lambda: widget.status is TorrentStatus.READY)
        self.assertEqual(service.setups, 1)

    async def test_a_failed_install_says_why_and_tries_again(self) -> None:
        service = FakeTorrentApp(None, installed=QBittorrentInstallResult.OFFLINE)
        widget = self.status(service)
        widget.refresh()
        await self.until(lambda: widget.status is TorrentStatus.MISSING)
        self.assertFalse(widget._reason_row.winfo_manager())
        widget._install_button.invoke()
        await self.until(lambda: widget.status is TorrentStatus.FAILED)
        self.assertIs(widget.install_problem, QBittorrentInstallResult.OFFLINE)
        self.assertEqual(widget._label.cget("text"), "Couldn't install it automatically.")
        self.assertTrue(widget._get_link.winfo_manager())  # "Get qBittorrent" stays
        self.assertTrue(widget._reason_row.winfo_manager())
        self.assertEqual(
            widget._reason.cget("text"),
            "Windows couldn't download it. Check your internet connection, then try again.",
        )
        self.assertTrue(widget._retry_button.winfo_manager())
        service.installs = [QBittorrentInstallResult.INSTALLED]
        widget._retry_button.invoke()
        await self.until(lambda: widget.status is TorrentStatus.READY)
        self.assertEqual(service.install_calls, 2)
        self.assertFalse(widget._reason_row.winfo_manager())
        self.assertIsNone(widget.install_problem)

    async def test_not_linked_offers_default_apps_and_try_again(self) -> None:
        service = FakeTorrentApp(None, installed=QBittorrentInstallResult.NOT_LINKED)
        widget = self.status(service)
        widget.refresh()
        await self.until(lambda: widget.status is TorrentStatus.MISSING)
        widget._install_button.invoke()
        await self.until(lambda: widget.status is TorrentStatus.FAILED)
        self.assertEqual(
            widget._label.cget("text"), "Windows doesn't open torrents with qBittorrent yet."
        )
        self.assertTrue(widget._apps_link.winfo_manager())
        self.assertFalse(widget._get_link.winfo_manager())
        self.assertTrue(widget._retry_button.winfo_manager())
        service.installs = [QBittorrentInstallResult.INSTALLED]
        widget._retry_button.invoke()
        await self.until(lambda: widget.status is TorrentStatus.READY)
        self.assertFalse(widget._apps_link.winfo_manager())

    async def test_without_winget_only_the_website_helps(self) -> None:
        service = FakeTorrentApp(None, installed=QBittorrentInstallResult.NO_WINGET)
        widget = self.status(service)
        widget.refresh()
        await self.until(lambda: widget.status is TorrentStatus.MISSING)
        widget._install_button.invoke()
        await self.until(lambda: widget.status is TorrentStatus.FAILED)
        self.assertIn("winget", widget._reason.cget("text"))
        self.assertFalse(widget._retry_button.winfo_manager())
        self.assertTrue(widget._get_link.winfo_manager())

    async def test_another_program_has_no_button(self) -> None:
        widget = self.status(FakeTorrentApp(TorrentApp(name="Deluge")))
        widget.refresh()
        await self.until(lambda: widget.status is TorrentStatus.FOUND)
        self.assertEqual(widget._label.cget("text"), "✓ Deluge found")
        self.assertFalse(self.button_shows(widget))
        self.assertFalse(self.switch_shows(widget))

    # -- AirGrabber's look ---------------------------------------------------------------------

    def switch_shows(self, widget: TorrentAppStatus) -> bool:
        return bool(widget._look_switch.winfo_manager())

    async def test_ready_shows_the_look_switch(self) -> None:
        widget = self.status(FakeTorrentApp(QBIT, QUIET, look=True))
        widget.refresh()
        await self.until(lambda: widget.status is TorrentStatus.READY)
        self.assertTrue(self.switch_shows(widget))
        self.assertTrue(widget._look_var.get())
        self.assertEqual(widget._look_switch.cget("text"), LOOK_SWITCH_TEXT)

    async def test_no_switch_over_the_users_own_theme_or_before_the_setup(self) -> None:
        own = self.status(FakeTorrentApp(QBIT, QUIET, look=None))
        own.refresh()
        await self.until(lambda: own.status is TorrentStatus.READY)
        self.assertFalse(self.switch_shows(own))
        needed = self.status(FakeTorrentApp(QBIT, NOISY, look=False))
        needed.refresh()
        await self.until(lambda: needed.status is TorrentStatus.SETUP_NEEDED)
        self.assertFalse(self.switch_shows(needed))  # the setup button only

    async def test_the_setup_shows_the_look_it_gave(self) -> None:
        service = FakeTorrentApp(QBIT, NOISY, look=False)
        widget = self.status(service)
        widget.refresh()
        await self.until(lambda: widget.status is TorrentStatus.SETUP_NEEDED)
        service.look = True  # what the setup does to a qBittorrent without a theme
        widget._setup_button.invoke()
        await self.until(lambda: widget.status is TorrentStatus.READY)
        self.assertTrue(self.switch_shows(widget))
        self.assertTrue(widget._look_var.get())

    async def test_switching_it_off(self) -> None:
        service = FakeTorrentApp(QBIT, QUIET, look=True)
        widget = self.status(service)
        widget.refresh()
        await self.until(lambda: self.switch_shows(widget))
        widget._look_switch.toggle()
        await self.until(lambda: service.look is False and not widget._busy())
        self.assertEqual(service.look_calls, [False])
        self.assertFalse(widget._look_var.get())
        self.assertEqual(widget._label.cget("text"), "✓ qBittorrent is installed and ready")

    async def test_switching_waits_for_qbittorrent_to_close(self) -> None:
        service = FakeTorrentApp(
            QBIT, QUIET, look=True,
            look_answers=[QBittorrentSetupResult.RUNNING, QBittorrentSetupResult.RUNNING,
                          QBittorrentSetupResult.DONE],
        )  # fmt: skip
        widget = self.status(service)
        widget.refresh()
        await self.until(lambda: self.switch_shows(widget))
        with mock.patch.object(tas, "RETRY_SECONDS", 0.05):
            widget._look_switch.toggle()
            await self.until(lambda: widget._label.cget("text") == LOOK_WAITING_TEXT)  # English
            self.assertFalse(widget._look_var.get())  # the wish stays while it waits
            widget.refresh()  # no look for the program meanwhile
            await self.until(lambda: not widget._busy())
        self.assertEqual(service.look_calls, [False, False, False])
        self.assertIs(service.look, False)
        self.assertEqual(widget._label.cget("text"), "✓ qBittorrent is installed and ready")

    async def test_switched_back_while_waiting(self) -> None:
        service = FakeTorrentApp(
            QBIT, QUIET, look=True,
            look_answers=[QBittorrentSetupResult.RUNNING, QBittorrentSetupResult.ALREADY],
        )  # fmt: skip
        widget = self.status(service)
        widget.refresh()
        await self.until(lambda: self.switch_shows(widget))
        with mock.patch.object(tas, "RETRY_SECONDS", 0.05):
            widget._look_switch.toggle()  # off: qBittorrent runs
            await self.until(lambda: service.look_calls == [False])
            widget._look_switch.toggle()  # on again
            await self.until(lambda: not widget._busy())
        self.assertEqual(service.look_calls, [False, True])
        self.assertTrue(widget._look_var.get())

    async def test_a_failed_switch_shows_what_qbittorrent_has(self) -> None:
        service = FakeTorrentApp(QBIT, QUIET, look=True, look_answers=[QBittorrentSetupResult.FAILED])
        widget = self.status(service)
        widget.refresh()
        await self.until(lambda: self.switch_shows(widget))
        widget._look_switch.toggle()
        await self.until(lambda: not widget._busy())
        self.assertTrue(widget._look_var.get())  # still on in qBittorrent's settings
        self.assertEqual(widget._label.cget("text"), "Couldn't change qBittorrent's settings.")

    async def test_stops_waiting_for_the_switch_after_a_while(self) -> None:
        service = FakeTorrentApp(QBIT, QUIET, look=True, look_answers=[QBittorrentSetupResult.RUNNING])
        widget = self.status(service)
        widget.refresh()
        await self.until(lambda: self.switch_shows(widget))
        with mock.patch.object(tas, "RETRY_SECONDS", 0.01), mock.patch.object(tas, "RETRY_FOR_SECONDS", 0.05):
            widget._look_switch.toggle()
            await self.until(lambda: not widget._busy())
        self.assertTrue(widget._look_var.get())  # back to what qBittorrent has
        self.assertEqual(widget._label.cget("text"), "✓ qBittorrent is installed and ready")


class LookLineTests(unittest.TestCase):
    def test_the_lines_after_switching(self) -> None:
        waiting = look_line(QBittorrentSetupResult.RUNNING)
        assert waiting is not None
        self.assertEqual(
            (waiting.text, waiting.color),
            ("Close qBittorrent to finish: AirGrabber changes its look as soon as it's closed.", theme.WARNING),
        )
        failed = look_line(QBittorrentSetupResult.FAILED)
        assert failed is not None
        self.assertEqual((failed.text, failed.color), ("Couldn't change qBittorrent's settings.", theme.DANGER))
        self.assertIsNone(look_line(QBittorrentSetupResult.DONE))
        self.assertIsNone(look_line(QBittorrentSetupResult.ALREADY))


if __name__ == "__main__":
    unittest.main()
