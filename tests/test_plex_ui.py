"""Plex in the UI: Settings → Plex & library's Plex box (app/ui/plex_settings.py: not connected, connected with its
counts, libraries and buttons, a problem, several servers, Disconnect's question), the connect
window (app/ui/plex_connect.py: the code, plex.tv/link, the token arriving, an expired code,
Plex not answering, Cancel), the show window's and the film info window's quiet ✓ "In Plex"
(no options: there are no marks of your own), the film card's, and the show window following
Plex being connected or disconnected (3.1.0: without Plex no have / missing cues at all). On a
hidden Tk root with a stand-in PlexService; nothing reaches plex.tv."""

from __future__ import annotations

import asyncio
import gc
import tkinter as tk
import unittest
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any, cast
from unittest import mock

import customtkinter as ctk

from app.models import Episode, PlayIn, Settings, Show, ShowDetails
from app.models.plex import (
    PlexCounts,
    PlexFilms,
    PlexLibrary,
    PlexPin,
    PlexProblem,
    PlexServer,
    PlexStatus,
)
from app.services.plex import LINK_URL, PlexError
from app.ui.confirm_dialog import ConfirmDialog
from app.ui.missing_control import HAVE_MARK, PLEX_TIP
from app.ui.plex_connect import (
    EXPIRED_TEXT,
    NO_ANSWER_TEXT,
    WAITING_TEXT,
    PlexConnectWindow,
)
from app.ui.plex_settings import (
    CHECK_NOW_TEXT,
    CHECKING_TEXT,
    CONNECT_TEXT,
    DISCONNECT_TEXT,
    INTRO_TEXT,
    NOT_CHECKED_TEXT,
    OPEN_WITH_TEXT,
    PLAY_IN_TEXT,
    PLAYER_TEXT,
    VLC_TEXT,
    PlexBox,
    counts_text,
    problem_text,
    server_names,
    status_text,
)
from app.ui.settings_layout import SettingsPage
from app.ui.show_details import mark_text, row_mark
from tests.test_backup_dialog import FakeProwlarr, FakeRepository, FakeShortcut, buttons, texts
from tests.test_season_downloads import SeasonWindowTestCase

NOW = datetime(2026, 11, 3, 12, 0, tzinfo=UTC)
SERVER = PlexServer(machine_id="a1b2", name="Alex-NAS")
LAPTOP = PlexServer(machine_id="b2b2", name="Alex-Laptop")
LIBRARIES = (
    PlexLibrary(key="1", title="TV Shows", kind="show"),
    PlexLibrary(key="2", title="Movies", kind="movie"),
    PlexLibrary(key="3", title="Home videos", kind="movie", on=False),
)
COUNTS = PlexCounts(
    episodes=812, shows=24, films=146, unmatched_shows=3, checked_at=NOW - timedelta(minutes=3)
)
CONNECTED = PlexStatus(
    connected=True, server=SERVER, servers=(SERVER,), libraries=LIBRARIES, counts=COUNTS
)


class FakePlex:
    """PlexService's face for the UI: a status to show, and what the buttons asked."""

    def __init__(self, status: PlexStatus = PlexStatus()) -> None:
        self.value = status
        self.listeners: list[Any] = []
        self.calls: list[tuple[Any, ...]] = []
        self.pin = PlexPin(id=1, code="K7QX", expires_at=NOW + timedelta(minutes=15))
        self.pin_error: Exception | None = None
        self.answer: asyncio.Future[bool] | None = None
        self.waits = 0
        self.cancelled = False

    async def status(self) -> PlexStatus:
        return self.value

    def subscribe(self, listener: Any) -> Any:
        self.listeners.append(listener)
        return lambda: self.listeners.remove(listener) if listener in self.listeners else None

    def set(self, status: PlexStatus) -> None:
        self.value = status
        for listener in list(self.listeners):
            listener()

    async def check(self, *, again: bool = False) -> None:
        self.calls.append(("check",))

    async def choose_server(self, machine_id: str) -> None:
        self.calls.append(("choose", machine_id))

    async def set_library(self, key: str, on: bool) -> None:
        self.calls.append(("library", key, on))

    async def disconnect(self) -> None:
        self.calls.append(("disconnect",))

    async def new_pin(self) -> PlexPin:
        if self.pin_error is not None:
            raise self.pin_error
        return self.pin

    async def wait_for_pin(self, pin: PlexPin) -> bool:
        self.waits += 1
        self.answer = asyncio.get_running_loop().create_future()
        try:
            return await self.answer
        except asyncio.CancelledError:
            self.cancelled = True
            raise


class FakeSettings:
    """SettingsService's face for the Plex box: the current settings and what was saved."""

    def __init__(self, current: Settings | None = None) -> None:
        self.current = current or Settings()
        self.changes: list[dict[str, Any]] = []
        self.listeners: list[Any] = []

    async def update(self, **changes: Any) -> Settings:
        self.changes.append(changes)
        self.current = self.current.model_copy(update=changes)
        for listener in list(self.listeners):
            listener(self.current)
        return self.current

    def subscribe(self, listener: Any) -> Any:
        self.listeners.append(listener)
        return lambda: self.listeners.remove(listener)


# -- texts (pure) -----------------------------------------------------------------------------------


class TextTests(unittest.TestCase):
    def test_counts(self) -> None:
        self.assertEqual(
            counts_text(COUNTS, NOW),
            "812 episodes of 24 of your series · 146 films · checked 3 min ago",
        )
        one = PlexCounts(episodes=1, shows=1, films=1, checked_at=NOW)
        self.assertEqual(counts_text(one, NOW), "1 episode of 1 of your series · 1 film · checked just now")
        self.assertEqual(counts_text(PlexCounts(), NOW), NOT_CHECKED_TEXT)

    def test_problems_in_plain_words(self) -> None:
        two_hours = PlexCounts(checked_at=NOW - timedelta(hours=2))
        self.assertEqual(
            problem_text(PlexProblem.UNREACHABLE, two_hours, NOW),
            "Plex didn't answer: the last list from 2 h ago is used",
        )
        self.assertEqual(problem_text(PlexProblem.UNREACHABLE, PlexCounts(), NOW), "Plex didn't answer")
        self.assertEqual(
            problem_text(PlexProblem.SIGNED_OUT, two_hours, NOW), "Plex asks to connect again"
        )
        self.assertEqual(
            problem_text(PlexProblem.FAILED, two_hours, NOW),
            "Plex's answer didn't read: the last list from 2 h ago is used",
        )

    def test_status_line(self) -> None:
        text, _colour = status_text(CONNECTED, NOW)
        self.assertEqual(text, "Connected to Alex-NAS")
        nameless = CONNECTED.model_copy(update={"server": None})
        self.assertEqual(status_text(nameless, NOW)[0], "Connected to your Plex server")

    def test_server_names(self) -> None:
        twin = PlexServer(machine_id="c3c3c3c3", name="Alex-NAS")
        self.assertEqual(
            server_names((SERVER, LAPTOP, twin)),
            {"Alex-NAS": "a1b2", "Alex-Laptop": "b2b2", "Alex-NAS (c3c3c3)": "c3c3c3c3"},
        )


# -- on a Tk root -------------------------------------------------------------------------------------


class TkTestCase(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        try:
            self.root = ctk.CTk()
        except tk.TclError as exc:  # no display
            self.skipTest(f"Tk unavailable: {exc}")
        self.root.withdraw()
        self.addCleanup(self._destroy_root)

    async def asyncSetUp(self) -> None:
        asyncio.get_running_loop().slow_callback_duration = 10.0

    def _destroy_root(self) -> None:
        for job in self.root.tk.splitlist(self.root.tk.call("after", "info")):
            self.root.after_cancel(job)
        self.root.destroy()
        gc.collect()

    async def settle(self) -> None:
        for _ in range(8):
            await asyncio.sleep(0.01)
            self.root.update()

    def keep(self, widget: Any) -> None:
        self.addCleanup(lambda: widget.destroy() if widget.winfo_exists() else None)


class BoxTests(TkTestCase):
    async def box(self, fake: FakePlex, settings: FakeSettings | None = None) -> PlexBox:
        frame = ctk.CTkFrame(self.root)
        self.keep(frame)
        page = SettingsPage(frame, "Plex", "A note")
        page.frame.pack()
        self.applied: list[bool] = []

        async def apply(on: bool) -> None:
            self.applied.append(on)

        box = PlexBox(
            page, fake, settings=settings, clock=lambda: NOW, apply_open_with=apply  # type: ignore[arg-type]
        )
        await box.loaded()
        return box

    async def test_open_with_with_or_without_plex(self) -> None:
        settings = FakeSettings()
        box = await self.box(FakePlex(), settings)  # not connected: still there
        check = box.open_with_box
        assert check is not None
        self.assertEqual(check.cget("text"), 'Offer Beam Player in Explorer\'s "Open with" for any video')
        self.assertEqual(check.get(), 1)  # on to start with
        check.toggle()  # the user's click: off
        await self.settle()
        self.assertEqual(settings.changes, [{"open_with_player": False}])
        self.assertEqual(self.applied, [False])
        check.toggle()
        await self.settle()
        self.assertEqual(self.applied, [False, True])

    async def test_play_in_and_open_with_store_with_undo(self) -> None:
        # Changes as the rest of Settings' (the Committer): Undo stores, and applies, them back.
        settings = FakeSettings()
        box = await self.box(FakePlex(CONNECTED), settings)
        check = box.open_with_box
        assert check is not None and box.play_in_control is not None
        self.assertIsInstance(check, ctk.CTkSwitch)  # an on/off: a switch
        check.toggle()
        await self.settle()
        self.assertTrue(box._committer.can_undo)
        self.assertTrue(await box._committer.run_undo())
        await self.settle()
        self.assertTrue(settings.current.open_with_player)
        self.assertEqual(self.applied, [False, True])
        self.assertEqual(check.get(), 1)
        box.play_in_control._buttons_dict[VLC_TEXT].invoke()
        await self.settle()
        self.assertIs(settings.current.play_in, PlayIn.VLC)
        self.assertTrue(await box._committer.run_undo())
        await self.settle()
        self.assertIs(settings.current.play_in, PlayIn.AIRGRABBER)
        self.assertEqual(box.play_in_control.get(), PLAYER_TEXT)  # the control follows

    async def test_open_with_shows_the_saved_choice(self) -> None:
        box = await self.box(FakePlex(CONNECTED), FakeSettings(Settings(open_with_player=False)))
        assert box.open_with_box is not None
        self.assertEqual(box.open_with_box.get(), 0)
        without = await self.box(FakePlex(CONNECTED))  # no settings given: no switch
        self.assertIsNone(without.open_with_box)

    async def test_play_in(self) -> None:
        settings = FakeSettings()
        box = await self.box(FakePlex(CONNECTED), settings)
        control = box.play_in_control
        assert control is not None and box.player_line is not None
        self.assertEqual(box.player_line.winfo_manager(), "grid")
        self.assertIn(PLAY_IN_TEXT, texts(box.player_line))
        self.assertEqual(control.cget("values"), [PLAYER_TEXT, VLC_TEXT])
        self.assertEqual(control.get(), PLAYER_TEXT)  # AirGrabber's player by default
        control._buttons_dict[VLC_TEXT].invoke()  # the user's click
        await self.settle()
        self.assertEqual(settings.changes, [{"play_in": PlayIn.VLC}])
        self.assertIs(settings.current.play_in, PlayIn.VLC)
        self.assertEqual(set(buttons(box.content)), {CHECK_NOW_TEXT, DISCONNECT_TEXT})

    async def test_play_in_shows_the_saved_choice(self) -> None:
        box = await self.box(FakePlex(CONNECTED), FakeSettings(Settings(play_in=PlayIn.VLC)))
        assert box.play_in_control is not None
        self.assertEqual(box.play_in_control.get(), VLC_TEXT)

    async def test_play_in_has_a_box_of_its_own(self) -> None:
        # Under the Plex and the folders boxes (mockups/folder-library.html): with Plex or
        # without, since ▶ Play also plays from your own folders.
        fake = FakePlex()
        box = await self.box(fake, FakeSettings())
        assert box.player_line is not None and box.play_box is not None
        assert box.open_with_box is not None and box.explorer_box is not None
        self.assertEqual(box.player_line.winfo_manager(), "grid")  # not connected: there too
        self.assertIs(box.player_line.master, box.play_box.body)
        # "Open with" in a box of its own, Explorer (both on Settings → Playing).
        self.assertIs(box.open_with_box.master, box.explorer_box.body)
        self.assertIsNot(box.play_box.frame, box.box.frame)
        self.assertIsNot(box.explorer_box.frame, box.play_box.frame)
        fake.set(CONNECTED)
        await box.loaded()
        self.assertEqual(box.player_line.winfo_manager(), "grid")
        without = await self.box(FakePlex(CONNECTED))  # no settings given: no box
        self.assertIsNone(without.play_box)
        self.assertIsNone(without.player_line)
        self.assertIsNone(without.play_in_control)

    async def test_its_first_line_with_your_own_folders(self) -> None:
        from app.models.folder_library import FolderLibraryStatus
        from app.ui.plex_settings import INTRO_FOLDERS_TEXT

        listeners: list[Any] = []

        def subscribe(listener: Any) -> Any:
            listeners.append(listener)
            return lambda: None

        folders = SimpleNamespace(status=FolderLibraryStatus(on=True), subscribe=subscribe)
        frame = ctk.CTkFrame(self.root)
        self.keep(frame)
        page = SettingsPage(frame, "Library", "A note")
        box = PlexBox(page, FakePlex(), folders=folders)  # type: ignore[arg-type]
        await box.loaded()
        self.assertEqual(INTRO_FOLDERS_TEXT, "Connect Plex and it becomes a shelf beside your folders.")
        self.assertIn(INTRO_FOLDERS_TEXT, texts(box.content))
        self.assertEqual(page.boxes[0][0], "Plex")  # Settings' search: "Plex · Library"
        folders.status = FolderLibraryStatus()  # switched off
        for listener in listeners:
            listener()
        await box.loaded()
        self.assertIn(INTRO_TEXT, texts(box.content))

    async def test_not_connected(self) -> None:
        box = await self.box(FakePlex())
        self.assertIn(INTRO_TEXT, texts(box.content))
        self.assertEqual(list(buttons(box.content)), [CONNECT_TEXT])
        self.assertIsNone(box.check_button)

    async def test_connected(self) -> None:
        fake = FakePlex(CONNECTED)
        box = await self.box(fake)
        assert box.status_label is not None and box.counts_label is not None
        self.assertEqual(box.status_label.cget("text"), "Connected to Alex-NAS")
        self.assertEqual(
            box.counts_label.cget("text"),
            "812 episodes of 24 of your series · 146 films · checked 3 min ago",
        )
        self.assertEqual(
            {key: box.library_boxes[key].get() for key in box.library_boxes},
            {"1": 1, "2": 1, "3": 0},
        )
        self.assertEqual(set(buttons(box.content)), {CHECK_NOW_TEXT, DISCONNECT_TEXT})
        self.assertIsNone(box.server_menu)  # one server: no menu

        box.library_boxes["2"].toggle()
        assert box.check_button is not None
        box.check_button.invoke()
        self.assertEqual(box.check_button.cget("text"), CHECKING_TEXT)
        await self.settle()
        self.assertEqual(fake.calls, [("library", "2", False), ("check",)])

    async def test_it_follows_the_service(self) -> None:
        fake = FakePlex()
        box = await self.box(fake)
        fake.set(CONNECTED.model_copy(update={"checking": True}))
        await box.loaded()
        assert box.check_button is not None
        self.assertEqual(box.check_button.cget("text"), CHECKING_TEXT)
        self.assertEqual(str(box.check_button.cget("state")), "disabled")
        box.content.destroy()
        self.assertEqual(fake.listeners, [])  # it stops listening when it goes

    async def test_a_problem_and_connecting_again(self) -> None:
        unreachable = CONNECTED.model_copy(
            update={
                "problem": PlexProblem.UNREACHABLE,
                "counts": COUNTS.model_copy(update={"checked_at": NOW - timedelta(hours=2)}),
            }
        )
        box = await self.box(FakePlex(unreachable))
        assert box.status_label is not None
        self.assertEqual(
            box.status_label.cget("text"), "Plex didn't answer: the last list from 2 h ago is used"
        )
        self.assertIsNone(box.connect_button)
        refused = CONNECTED.model_copy(update={"problem": PlexProblem.SIGNED_OUT})
        box = await self.box(FakePlex(refused))
        assert box.status_label is not None
        self.assertEqual(box.status_label.cget("text"), "Plex asks to connect again")
        self.assertIsNotNone(box.connect_button)

    async def test_several_servers(self) -> None:
        fake = FakePlex(
            CONNECTED.model_copy(
                update={
                    "server": None,
                    "servers": (SERVER, LAPTOP),
                    "problem": PlexProblem.CHOOSE_SERVER,
                    "libraries": (),
                    "counts": PlexCounts(),
                }
            )
        )
        box = await self.box(fake)
        assert box.server_menu is not None
        self.assertEqual(box.server_menu.cget("values"), ["Alex-NAS", "Alex-Laptop"])
        box.server_menu._command("Alex-Laptop")  # the menu's choice
        await self.settle()
        self.assertEqual(fake.calls, [("choose", "b2b2")])

    async def test_disconnect_asks_first(self) -> None:
        fake = FakePlex(CONNECTED)
        box = await self.box(fake)
        buttons(box.content)[DISCONNECT_TEXT].invoke()
        dialog = box.confirm
        assert isinstance(dialog, ConfirmDialog)
        self.keep(dialog)
        self.assertEqual(fake.calls, [])
        dialog.confirm()
        await self.settle()
        self.assertEqual(fake.calls, [("disconnect",)])
        self.assertFalse(dialog.winfo_exists())

    async def test_connect_opens_the_window(self) -> None:
        fake = FakePlex()
        box = await self.box(fake)
        buttons(box.content)[CONNECT_TEXT].invoke()
        window = box.connect_window
        assert isinstance(window, PlexConnectWindow)
        self.keep(window)
        await self.settle()
        assert fake.answer is not None
        fake.answer.set_result(True)
        await self.settle()
        self.assertFalse(window.winfo_exists())
        self.assertEqual(fake.calls, [("check",)])  # the first check runs


class ConnectWindowTests(TkTestCase):
    def window(self, fake: FakePlex, **extra: Any) -> PlexConnectWindow:
        window = PlexConnectWindow(self.root, plex=fake, **extra)  # type: ignore[arg-type]
        self.keep(window)
        return window

    async def test_the_code_and_the_link(self) -> None:
        opened: list[str] = []
        connected: list[bool] = []
        fake = FakePlex()
        window = self.window(fake, open_link=opened.append, on_connected=lambda: connected.append(True))
        await self.settle()
        self.assertEqual(window.code.cget("text"), "K7QX")
        self.assertEqual(window.step, "waiting")
        self.assertEqual(window.status.cget("text"), WAITING_TEXT)
        window.open_button.invoke()
        self.assertEqual(opened, [LINK_URL])
        assert fake.answer is not None
        fake.answer.set_result(True)
        await self.settle()
        self.assertFalse(window.winfo_exists())  # closes by itself
        self.assertEqual(connected, [True])

    async def test_an_expired_code_offers_a_new_one(self) -> None:
        fake = FakePlex()
        window = self.window(fake)
        await self.settle()
        assert fake.answer is not None
        fake.answer.set_result(False)
        await self.settle()
        self.assertEqual(window.step, "expired")
        self.assertEqual(window.status.cget("text"), EXPIRED_TEXT)
        self.assertEqual(window.new_code_button.winfo_manager(), "pack")
        fake.pin = PlexPin(id=2, code="Z9Y8", expires_at=NOW + timedelta(minutes=15))
        window.new_code_button.invoke()
        await self.settle()
        self.assertEqual(window.code.cget("text"), "Z9Y8")
        self.assertEqual(window.step, "waiting")
        self.assertEqual(fake.waits, 2)

    async def test_plex_not_answering(self) -> None:
        fake = FakePlex()
        fake.pin_error = PlexError("down")
        window = self.window(fake)
        await self.settle()
        self.assertEqual(window.step, "failed")
        self.assertEqual(window.status.cget("text"), NO_ANSWER_TEXT)
        self.assertEqual(window.new_code_button.winfo_manager(), "pack")

    async def test_cancel_stops_waiting(self) -> None:
        connected: list[bool] = []
        fake = FakePlex()
        window = self.window(fake, on_connected=lambda: connected.append(True))
        await self.settle()
        window.cancel_button.invoke()
        await self.settle()
        self.assertFalse(window.winfo_exists())
        self.assertTrue(fake.cancelled)
        self.assertEqual(connected, [])


class SettingsSectionTests(TkTestCase):
    async def test_the_plex_page(self) -> None:
        from app.services import SettingsService
        from app.ui.settings_dialog import SettingsDialog
        from app.ui.settings_pages_registry import PAGE_ACCOUNTS, PAGE_PLAYING, PAGE_PLEX

        dialog = SettingsDialog(
            self.root,
            SettingsService(FakeRepository(), Settings()),  # type: ignore[arg-type]
            search=mock.MagicMock(),
            station=mock.MagicMock(),
            updates=SimpleNamespace(current="3.1.0", previous_version=None),  # type: ignore[arg-type]
            torrent_app=mock.MagicMock(find=mock.AsyncMock(return_value=None)),
            discovery=mock.MagicMock(),
            prowlarr=FakeProwlarr(),  # type: ignore[arg-type]
            startup_shortcut=FakeShortcut(),
            plex=FakePlex(CONNECTED),  # type: ignore[arg-type]
        )
        self.keep(dialog)
        items = list(dialog._items)
        self.assertIn(PAGE_PLEX, items)  # "Plex" before the folder library
        self.assertEqual(items[items.index(PAGE_PLEX) + 1], PAGE_PLAYING)  # Watching's first
        self.assertNotIn("Subtitles", items)  # MediaForge's
        assert dialog.plex_box is not None
        await dialog.plex_box.loaded()
        self.assertIn("Connected to Alex-NAS", texts(dialog.page(PAGE_PLEX)))
        # Accounts & keys says so too, with the way to Plex & library.
        assert dialog.plex_account is not None
        await dialog.plex_account.loaded()
        shown = texts(dialog.page(PAGE_ACCOUNTS))
        self.assertIn("Connected to Alex-NAS", shown)
        self.assertIn("Plex & library →", shown)
        dialog.plex_account.open()  # the link
        self.assertEqual(dialog.section, PAGE_PLEX)

    def dialog_with(self, phone: Any) -> Any:
        from app.services import SettingsService
        from app.ui.settings_dialog import SettingsDialog

        dialog = SettingsDialog(
            self.root,
            SettingsService(FakeRepository(), Settings()),  # type: ignore[arg-type]
            search=mock.MagicMock(),
            station=mock.MagicMock(),
            updates=SimpleNamespace(current="3.1.0", previous_version=None),  # type: ignore[arg-type]
            torrent_app=mock.MagicMock(find=mock.AsyncMock(return_value=None)),
            discovery=mock.MagicMock(),
            prowlarr=FakeProwlarr(),  # type: ignore[arg-type]
            startup_shortcut=FakeShortcut(),
            plex=FakePlex(),  # type: ignore[arg-type]
            phone=phone,
        )
        self.keep(dialog)
        return dialog

    async def test_the_plex_page_compares_with_and_without_plex(self) -> None:
        from app.ui.plex_compare import PHONE_HEADING, PHONE_LINES, TITLE_TEXT
        from app.ui.settings_pages_registry import PAGE_PLEX

        dialog = self.dialog_with(None)
        assert dialog.plex_compare is not None
        self.assertFalse(dialog.plex_compare.fold.opened)  # folded at first (spec §2)
        dialog.plex_compare.fold.toggle()
        shown = texts(dialog.page(PAGE_PLEX))
        self.assertIn(TITLE_TEXT, shown)
        rows = dict((text, (left, right)) for text, left, right in dialog.plex_compare.rows)
        self.assertEqual(rows["Rename and sort files with MediaForge"], ("✓", "✓"))
        self.assertEqual(rows["The Library page with your posters"], ("—", "✓"))
        # Both sources count (the folder library): the columns and the last line say so.
        self.assertEqual(TITLE_TEXT, "What does a library add?")
        self.assertIn("Without a library", shown)
        self.assertIn("With Plex or your folders", shown)
        self.assertEqual(rows["New files count soon after MediaForge moves them"], ("—", "✓"))
        self.assertFalse(any("Plex" in text for text in rows))
        # No word of the phone app where the phone connection isn't offered.
        self.assertNotIn(PHONE_HEADING, shown)
        self.assertFalse(any(line.text in rows for line in PHONE_LINES))
        # Where the phone connection is offered: its lines too.
        from app.ui.plex_compare import PlexCompareBox

        frame = ctk.CTkFrame(self.root)
        self.keep(frame)
        page = SettingsPage(frame, "Plex", "A note")
        box = PlexCompareBox(page, phone=True)
        box.fold.set_open(True)
        self.assertIn(PHONE_HEADING, texts(page.frame))
        self.assertIn(("Play on your TVs", "—", "✓"), box.rows)


class CompareTests(unittest.TestCase):
    def test_only_what_needs_plex_is_a_dash_without_it(self) -> None:
        from app.ui.plex_compare import AIRGRABBER_LINES, PHONE_LINES, compare_lines

        self.assertEqual(compare_lines(phone=False), (("", AIRGRABBER_LINES),))
        self.assertEqual(compare_lines(phone=True)[1][1], PHONE_LINES)
        self.assertFalse(any(line.without for line in PHONE_LINES))  # no Plex, no phone app
        without = [line.text for line in AIRGRABBER_LINES if line.without]
        self.assertEqual(
            without,
            [
                "Search, download and follow shows and films",
                "Rename and sort files with MediaForge",
                "Never download the same release twice",
            ],
        )


# -- the marks --------------------------------------------------------------------------------------


class MarkTests(unittest.TestCase):
    def test_the_show_windows_plex_mark(self) -> None:
        aired = NOW - timedelta(days=3)
        episodes = tuple(
            Episode(id=n, show_id=1, season=1, number=n, airstamp=aired, air_date=aired.date())
            for n in (1, 2, 3)
        )
        details = ShowDetails(
            show=Show(id=1, name="The Ark"),
            episodes=episodes,
            tracked=True,
            plex_connected=True,
            latest_season=1,
            downloaded=frozenset({2, 3}),
            in_plex=frozenset({1, 3}),
        )
        # 2 was grabbed but isn't in Plex yet: no ✓ (only Plex counts as had), not missing.
        self.assertEqual([row_mark(details, e) for e in episodes], ["plex", None, "plex"])
        self.assertEqual(mark_text("plex", episodes[0], NOW), HAVE_MARK)


class ShowWindowTests(SeasonWindowTestCase):
    async def test_the_plex_mark_has_its_tip_and_no_options(self) -> None:
        from app.ui import show_details
        from tests.test_season_downloads import S2, details

        info = details(in_plex=frozenset({S2[0].id}))
        from app.ui.tooltip import add_tooltip

        with mock.patch.object(show_details, "add_tooltip", wraps=add_tooltip) as tips:
            window = self.open(mock.MagicMock(), info)
            await self.ready(window, 2)
        row = window._rows[S2[0].id]
        self.assertEqual(row.mark, "plex")
        assert row._mark_slot is not None
        [label] = row._mark_slot.winfo_children()
        self.assertEqual(label.cget("text"), HAVE_MARK)
        self.assertIn(mock.call(label, PLEX_TIP), tips.call_args_list)
        # No ⋯ and no option menus: there are no marks of your own.
        self.assertFalse(hasattr(row, "more") or hasattr(window, "_open_mark_menu"))

    async def test_connecting_and_disconnecting_plex_re_renders_the_window(self) -> None:
        from tests.test_season_downloads import S2, details

        listeners: list[Any] = []
        window = self.open(mock.MagicMock(), details())
        listeners.append(self.shows.reload_all)  # as ShowWindows subscribes to the library
        await self.ready(window, 2)
        row = window._rows[S2[1].id]
        self.assertEqual(row.mark, "missing")
        assert window._missing_label is not None
        # Disconnected: the library tells its listeners (PlexService's on_change).
        self.library.info = details(
            plex_connected=False, latest_season=None, missing=frozenset(), in_plex=frozenset()
        )
        for listener in listeners:
            listener()
        await self.ready(window)
        self.assertTrue(all(r.mark is None and r._mark_slot is None for r in window._rows.values()))
        self.assertIsNone(window._missing_label)
        control = window._season_actions  # no "All missing" without Plex
        assert control is not None
        self.assertEqual(control.auto.cget("text"), "⬇ Whole season")
        # Connected again: the cues come back.
        self.library.info = details()
        for listener in listeners:
            listener()
        await self.ready(window)
        self.assertEqual(window._rows[S2[1].id].mark, "missing")
        assert window._missing_label is not None
        self.assertEqual(window._missing_label.cget("text"), "1 missing")


class FilmCardTests(TkTestCase):
    """The library mark (books) on the watchlist shelf's, the search results' and Discover's cards."""

    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        import tempfile
        from pathlib import Path

        from app.database import Database
        from app.services.watchlist import WatchlistService
        from app.ui.download_control import DownloadActions, DownloadStates
        from tests.test_watchlist import FakeDiscovery, downloads_service

        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(tmp.cleanup)
        self.db = await Database.open(Path(tmp.name) / "library.db")
        self.addAsyncCleanup(self.db.close)
        downloads = downloads_service(self.db, [], Path(tmp.name) / "torrents")
        self.addAsyncCleanup(downloads._http.aclose)
        self.watchlist = WatchlistService(self.db.watchlist, FakeDiscovery(), downloads)
        self.actions: Any = DownloadActions(
            download=lambda _m: None, choose=lambda _m: None, states=DownloadStates()
        )
        self.films = PlexFilms(tmdb=frozenset({1}), imdb=frozenset({"tt0111161"}))

    async def plex(self) -> PlexFilms:
        return self.films

    async def test_the_watchlist_shelf(self) -> None:
        from app.models import Movie
        from app.ui.watchlist_cards import WatchlistShelf
        from tests.test_info_window import FakeImages

        for movie_id in (1, 2, 3):
            film = Movie.model_validate({"id": movie_id, "title": f"Film {movie_id}"})
            await self.watchlist.add(film, profile_id=1)
        # Film 2 is in Plex by its IMDb id only (TMDB's details gave the list its IMDb id).
        async with self.db.transaction() as conn:
            await conn.execute("UPDATE watchlist SET imdb_id = 'tt0111161' WHERE movie_id = 2")
        await self.watchlist.load(1)
        body = ctk.CTkFrame(self.root)
        body.pack()
        self.keep(body)
        shelf = WatchlistShelf(
            body,
            watchlist=self.watchlist,
            images=cast(Any, FakeImages()),
            actions=self.actions,
            plex=self.plex,
        )
        shelf.start()
        await self.settle()
        marks = {movie_id: card.plex_mark for movie_id, card in shelf.cards.items()}
        self.assertIsNotNone(marks[1])
        self.assertIsNotNone(marks[2])
        self.assertIsNone(marks[3])
        mark = marks[1]
        assert mark is not None
        self.assertEqual(mark.text, PLEX_TIP)
        self.assertEqual(mark.card.corner_tip, PLEX_TIP)  # the books on its cover, this tip
        self.films = PlexFilms()  # gone from Plex: the next load takes the mark away
        shelf.start()
        await self.settle()
        self.assertEqual([card.plex_mark for card in shelf.cards.values()], [None, None, None])

    async def test_the_search_results(self) -> None:
        from app.models import Movie
        from app.services.tmdb import TMDBError
        from app.ui.media_cards import MovieCard
        from app.ui.search import SearchResultsWindow
        from tests.test_info_window import FakeImages, FakeWatchlist

        films = [Movie.model_validate({"id": n, "title": f"Film {n}"}) for n in (1, 2)]
        outer = self

        class Discovery:
            async def search_movies(self, query: str, *, limit: int) -> list[Movie]:
                return films

            async def plex_films(self) -> PlexFilms:
                return outer.films

            async def movie_details(self, movie_id: int) -> Any:
                raise TMDBError("no details here")

        from app.models import Show, ShowSearchResult
        from app.models.plex import PlexShows
        from app.ui.cards import SearchShowCard

        shows = [
            ShowSearchResult(show=Show(id=n, name=f"Show {n}", tvdb_id=500 + n), is_tracked=False)
            for n in (1, 2)
        ]

        class Library:
            async def search(self, query: str, *, profile_id: int, limit: int) -> list[Any]:
                return shows

            async def plex_shows(self) -> PlexShows:
                return PlexShows(tvdb=frozenset({502}))

        window = SearchResultsWindow(
            self.root,
            library=cast(Any, Library()),
            images=cast(Any, FakeImages()),
            discovery=cast(Any, Discovery()),
            status=lambda text, clear_after_ms=0: None,
            query="film",
            movie_actions=self.actions,
            watchlist=cast(Any, FakeWatchlist()),
            on_open_settings=lambda: None,
            profile_id=1,
        )
        self.keep(window)
        await self.settle()
        await self.settle()
        cards = [w for w in _descendants(window) if isinstance(w, MovieCard)]
        self.assertEqual(len(cards), 2)
        self.assertEqual([card.plex_mark is not None for card in cards], [True, False])
        show_cards = [w for w in _descendants(window) if isinstance(w, SearchShowCard)]
        self.assertEqual([card.plex_mark is not None for card in show_cards], [False, True])


class DiscoverMarkTests(TkTestCase):
    async def test_a_discover_show_in_plex_gets_the_mark_once_its_details_name_it(self) -> None:
        from app.models import DiscoverShow, TVDetails
        from app.models.plex import PlexShows
        from app.ui.media_cards import DiscoverShowCard
        from tests.test_info_window import FakeImages

        async def details(tmdb_id: int) -> TVDetails:
            return TVDetails(id=tmdb_id, tvdb_id=700 + tmdb_id)

        plex = PlexShows(tvdb=frozenset({701}))
        cards = [
            DiscoverShowCard(
                self.root,
                DiscoverShow.model_validate({"id": n, "name": f"Show {n}"}),
                images=cast(Any, FakeImages()),
                details=details,
                is_tracked=False,
                on_track=lambda show: None,
                plex_shows=plex,
            )
            for n in (1, 2)
        ]
        for card in cards:
            self.keep(card)
        await self.settle()
        self.assertEqual([card.plex_mark is not None for card in cards], [True, False])


def _descendants(widget: Any) -> list[Any]:
    found: list[Any] = []
    for child in widget.winfo_children():
        found.append(child)
        found += _descendants(child)
    return found


class WidgetMarkTests(TkTestCase):
    async def test_the_books_are_just_an_icon(self) -> None:
        # No box behind them: see-through around white books on a soft shadow.
        from app.ui.library_mark import mark_image

        image = mark_image(39)
        self.assertEqual((image.size, image.mode), ((39, 39), "RGBA"))
        pixels = [cast(tuple[int, int, int, int], image.getpixel((x, y))) for y in range(39) for x in range(39)]
        self.assertEqual(pixels[0][3], 0)  # its corner shows the cover
        self.assertEqual(pixels[38][3], 0)
        colours = {p[:3] for p in pixels if p[3] == 255}
        self.assertIn((255, 255, 255), colours)  # white books


if __name__ == "__main__":
    unittest.main()
