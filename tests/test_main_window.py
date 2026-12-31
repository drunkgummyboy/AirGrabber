"""Main window helpers: which settings changes reload the pages, the Prowlarr setup message and
the notice after an update; MediaForge's wiring (app/ui/forge_link.py and the main window's
side of it) with fakes for the Forge host, the mailbox and the window."""

from __future__ import annotations

import asyncio
import tkinter as tk
import unittest
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest import mock

from app.models import (
    AutoDownloaded,
    AutoError,
    AutoGaveUp,
    AutoMovieGaveUp,
    DownloadEntry,
    DownloadRecord,
    LibraryStats,
    MediaType,
    MovePlace,
    PairedPhone,
    PhoneContents,
    PhoneOrder,
    ProwlarrSetupResult,
    Settings,
    ShortItem,
)
from app.single_instance import ForgeRequest
from app.ui.forge_link import QuitGate, RequestPump, quits_after_forge
from app.ui.settings_pages_registry import PAGE_LOOKS
from app.i18n import t
from app.update_guard import WentBack
from app.services.notices import Notice
from app.services.program_guard import CaughtProgram
from app.ui.main_window import (
    AutoNotice,
    MainWindow,
    Mode,
    AutoNoticeThrottle,
    auto_notice,
    prowlarr_setup_message,
    settings_affect_pages,
    typing_in,
    update_notice,
    went_back_notice,
    window_minimum,
    window_place,
)

# Settings no page shows: connections, how downloads are handed over, the first-run marker,
# updates, the tray and starting with Windows.
OFF_PAGE_CHANGES: dict[str, Any] = {
    "phone_shortlist": (
        ShortItem(
            key="a",
            kind="movie",
            title="Dune",
            added_by="Pixel",
            added_at=datetime(2026, 11, 7, tzinfo=UTC),
        ),
    ),
    "phone_shortlist_version": 1,
    "phone_orders": (
        PhoneOrder(
            id="o",
            phone_id="p",
            action="take",
            key="501",
            kind="movie",
            title="Dune",
            added_at=datetime(2026, 11, 8, tzinfo=UTC),
        ),
    ),
    # The Library page's own choice: PlexLibraryService.on_page_change reloads that page.
    "library_view": "one",
    "phone_contents": (
        PhoneContents(phone_id="p", items=(), reported_at=datetime(2026, 11, 8, tzinfo=UTC)),
    ),
    "client_only": True,
    "away_on": True,
    "away_signed_in": True,
    "away_connected": True,
    "away_firewall": "58760",
    "prowlarr_url": "http://127.0.0.1:9696",
    "prowlarr_api_key": "0123456789abcdef0123456789abcdef",
    "prowlarr_own_only": True,
    "prowlarr_auto_switched": True,
    "prowlarr_own_by_click": True,
    "prowlarr_previous_url": "http://localhost:9696",
    "prowlarr_previous_key": "fedcba9876543210fedcba9876543210",
    "prowlarr_seeded_url": "http://127.0.0.1:9696",
    "prowlarr_seeded_set": 2,
    "prowlarr_builtin": False,
    "flaresolverr_on": True,
    "flaresolverr_seeded_set": 1,
    "flaresolverr_added": ("eztv",),
    "flaresolverr_failed": ("1337x",),
    "remote_kind": "synology",  # new settings start at qBittorrent
    "remote_url": "https://nas.local:5001",
    "movie_remote_destination": "/downloads/movies",
    "remote_username": "alex",
    "remote_password": "secret",
    "remote_verify_tls": False,
    "remote_destination": "/downloads/tv",
    "download_mode": "app",
    "auto_download_new_shows": True,
    "auto_download_new_films": True,
    "setup_done": True,
    "setup_state": '{"step": "library"}',
    "get_started_shown": True,
    "auto_update": False,
    "last_run_version": "2.0.0",
    "store_python_told": True,
    "keep_in_tray": False,
    "tray_notice_shown": True,
    "start_with_windows": True,
    "subtitles_enabled": True,
    "subtitle_languages": ("en", "nl"),
    "subtitles_folder": r"\\NAS\video",
    "subtitles_mode": "ask",
    "subtitles_hearing_impaired": "prefer",
    "subtitles_for": "films",
    "opensubtitles_username": "beau",
    "opensubtitles_password": "pw",
    "opensubtitles_own_key": "OWNKEY",
    # My shows re-arranges its own cards.
    "tracked_sort": "next_episode",
    "tracked_filter": "missing",
    # Discover and Movies re-filter their own shelves.
    "hide_owned_discover": True,
    "hide_owned_movies": True,
    # Light / dark: every widget repaints itself.
    "theme_mode": "light",
    # The language takes effect at the next start.
    "language": "nl",
    # The info window's layout: a window reads it when it opens.
    "info_layout": "tabs",
    # The spotlight band turning by itself: the band follows it.
    "spotlight_motion": False,
    # The spotlight shown or only the band's top row: the band follows it.
    "spotlight_shown": False,
    # The accent colour applies at the next start.
    "accent": "ocean",
    # Who is selected: a switch reloads the pages itself (MainWindow._on_profiles_changed).
    "current_profile": 2,
    # Plex: a check that changes what counts as had reloads the pages itself.
    "plex_client_id": "00000000-0000-4000-8000-000000000001",
    "plex_token": "fake-plex-token",
    "plex_server_token": "fake-server-token",
    "plex_server_id": "a1b2",
    "plex_server_name": "Alex-NAS",
    "plex_server_uri": "http://192.168.1.20:32400",
    "plex_sections_off": ("3",),
    # The PC player's settings: read when something is played.
    "play_in": "vlc",
    "always_audio": "nl",
    "always_subtitles": "off",
    "open_with_player": False,
    "phone_connection_on": True,
    "phone_pc_id": "a1b2",
    "phone_fingerprint": "c3d4",
    "phone_port": 47760,
    "recent_searches": ("Reacher",),
    "blocked_groups": ("FAKE",),
    "learned_groups": ("NTb",),
    # Releases caught holding a program: read at the next grab, nothing on screen shows them.
    "refused_hashes": ("0" * 40,),
    "auto_wait_hours": 6,
    "stuck_swap_hours": 12,
    "text_size": "larger",
    "auto_paused_until": datetime(2026, 11, 8, 12, tzinfo=UTC),
    "folder_library_on": True,
    "film_folders": ("D:/Films",),
    "series_folders": ("D:/Series",),
    "phone_devices": (
        PairedPhone(
            id="a",
            name="Phone",
            token_hash="h",
            profile_id=1,
            paired_at=datetime(2026, 11, 6, tzinfo=UTC),
        ),
    ),
    "calendar_only_watchlist": (1,),
    # Who has films taken off their list once ready: the apps' own choice, no page shows it.
    "remove_ready_films": (1,),
    "move_places": (MovePlace(id=1, name="Library", shows_folder="D:\\Series"),),
    "move_places_filled": True,
}

PAGE_CHANGES: dict[str, Any] = {
    "quality_tv": "720p",
    "quality_movie": "2160p",
    "size_tv_min_gb": 1.5,
    "size_tv_max_gb": 4,
    "size_movie_min_gb": 6,
    "size_movie_max_gb": 15,
    "download_dir": Path("Z:/watch"),
    "movie_download_dir": Path("Z:/films"),
    "first_day": "Sunday",
    "calendar_layout": "weeks",
    "weeks_to_show": 5,
    "show_suggestions": False,
    "discover_hide_languages": ("hi",),
    "discover_hide_film_genres": (27,),
    "discover_hide_show_genres": (10764,),
    "tmdb_api_key": "tmdb",
    "excluded_keywords": "cam",
    "preferred_groups": "ELiTE",
    "disabled_indexers": "yts",
    "card_size": "s",  # the cards on every page but the calendar
}


class SettingsAffectPagesTests(unittest.TestCase):
    def test_every_setting_is_classified(self) -> None:
        self.assertEqual(set(OFF_PAGE_CHANGES) | set(PAGE_CHANGES), set(Settings.model_fields))

    def test_off_page_settings_leave_the_pages_alone(self) -> None:
        before = Settings()
        for name, value in OFF_PAGE_CHANGES.items():
            with self.subTest(name):
                after = Settings(**{name: value})
                self.assertNotEqual(after, before)
                self.assertFalse(settings_affect_pages(before, after))
        everything = Settings(**OFF_PAGE_CHANGES)
        self.assertFalse(settings_affect_pages(before, everything))
        self.assertFalse(settings_affect_pages(everything, before))

    def test_other_settings_reload_the_pages(self) -> None:
        before = Settings()
        for name, value in PAGE_CHANGES.items():
            with self.subTest(name):
                after = Settings(**{name: value})
                self.assertTrue(settings_affect_pages(before, after))
                # Also when off-page settings change in the same save.
                mixed = Settings(**{name: value, **OFF_PAGE_CHANGES})
                self.assertTrue(settings_affect_pages(before, mixed))

    def test_no_change(self) -> None:
        self.assertFalse(settings_affect_pages(Settings(), Settings()))


class SpotlightSettingsTests(unittest.TestCase):
    def test_the_band_follows_the_spotlights_switches(self) -> None:
        calls: list[Any] = []
        window: Any = SimpleNamespace(
            _settings_seen=Settings(),
            _band=SimpleNamespace(
                set_motion=lambda on: calls.append(("motion", on)),
                set_shown=lambda on: calls.append(("shown", on)),
            ),
            _reload_pages=lambda: calls.append("reload"),
        )
        MainWindow._on_settings_changed(window, Settings(spotlight_shown=False))
        self.assertEqual(calls, [("shown", False)])
        MainWindow._on_settings_changed(window, Settings(spotlight_shown=False))  # the same
        self.assertEqual(calls, [("shown", False)])
        MainWindow._on_settings_changed(window, Settings(spotlight_motion=False))
        self.assertEqual(calls, [("shown", False), ("motion", False), ("shown", True)])


class ClickOutsideTests(unittest.TestCase):
    @staticmethod
    def panel(*, mapped: bool = True) -> Any:
        panel = SimpleNamespace(destroyed=False, winfo_ismapped=lambda: mapped, winfo_exists=lambda: True)

        def destroy() -> None:
            panel.destroyed = True

        panel.destroy = destroy
        return panel

    def test_only_panels_on_screen_close(self) -> None:
        from app.ui.movie_details import MovieWindows
        from app.ui.show_details import ShowWindows

        for windows in (ShowWindows, MovieWindows):
            shown, just_opened = self.panel(), self.panel(mapped=False)
            fake: Any = SimpleNamespace(_live=lambda s=shown, j=just_opened: {1: s, 2: j})
            windows.close_shown(fake)
            self.assertTrue(shown.destroyed)
            self.assertFalse(just_opened.destroyed)

    def test_a_click_on_the_main_window_closes_panels_and_the_results(self) -> None:
        closed: list[str] = []
        results = self.panel()
        window: Any = SimpleNamespace(
            _close_info_panels=lambda: closed.append("panels"), _results_window=results
        )
        MainWindow._clicked_in_main(window)
        self.assertEqual(closed, ["panels"])
        self.assertTrue(results.destroyed)
        self.assertIsNone(window._results_window)

    def test_a_click_with_no_results_open_only_closes_panels(self) -> None:
        closed: list[str] = []
        window: Any = SimpleNamespace(
            _close_info_panels=lambda: closed.append("panels"), _results_window=None
        )
        MainWindow._clicked_in_main(window)
        self.assertEqual(closed, ["panels"])


class WindowSizeTests(unittest.TestCase):
    """The window's smallest size by its screen's work area (physical px) and scaling."""

    SCREENS = {
        "1366x768 at 125 %": ((0, 0, 1366, 708), 1.25),
        "1920x1080 at 175 %": ((0, 0, 1920, 996), 1.75),
        "2256x1504 at 200 %": ((0, 0, 2256, 1408), 2.0),
    }

    def test_the_minimum_fits_small_screens(self) -> None:
        for name, (area, scaling) in self.SCREENS.items():
            with self.subTest(name):
                width, height = window_minimum(area, scaling)
                left, top, right, bottom = area
                # With Windows' frame around it, the window still fits the work area.
                self.assertLessEqual((width + 16) * scaling, right - left)
                self.assertLessEqual((height + 40) * scaling, bottom - top)
                self.assertGreater(width, 1000)  # narrower than 1220, not much narrower

    def test_large_screens_keep_the_old_minimum(self) -> None:
        self.assertEqual(window_minimum((0, 0, 2560, 1392), 1.5), (1220, 640))
        self.assertEqual(window_minimum((0, 0, 1920, 1032), 1.0), (1220, 640))

    def test_placed_on_the_work_area(self) -> None:
        # The usual size where there is room, centred on the work area (a taskbar on top).
        self.assertEqual(window_place((0, 60, 3840, 2160), 1.5, 1650, 900), (1650, 900, 682, 435))
        # Smaller on a small screen, still on it.
        width, height, x, y = window_place((0, 0, 1366, 708), 1.25, 1650, 900)
        self.assertEqual((width, height), (1052, 526))
        self.assertGreaterEqual(x, 0)
        self.assertLessEqual(x + width * 1.25, 1366)
        self.assertGreaterEqual(y, 0)


class TypingInTests(unittest.TestCase):
    """F5 leaves text fields alone."""

    def test_text_fields(self) -> None:
        for name in ("Entry", "TEntry", "Text", "Spinbox", "TCombobox"):
            with self.subTest(name):
                self.assertTrue(typing_in(SimpleNamespace(winfo_class=lambda name=name: name)))

    def test_other_widgets(self) -> None:
        for name in ("Canvas", "Frame", "Button", "Tk", "Toplevel"):
            with self.subTest(name):
                self.assertFalse(typing_in(SimpleNamespace(winfo_class=lambda name=name: name)))
        self.assertFalse(typing_in(".!ctkframe.!entry"))  # a widget tkinter doesn't know


class ProwlarrSetupMessageTests(unittest.TestCase):
    def test_messages(self) -> None:
        cases = {
            ProwlarrSetupResult(): None,
            ProwlarrSetupResult(connected=True): "Connected to Prowlarr on this PC",
            ProwlarrSetupResult(added=("Knaben", "LimeTorrents")): (
                "Prowlarr: added Knaben, LimeTorrents to your sites"
            ),
            ProwlarrSetupResult(connected=True, added=("Knaben",)): (
                "Connected to Prowlarr on this PC · added Knaben to your sites"
            ),
        }
        for result, message in cases.items():
            with self.subTest(result=result):
                self.assertEqual(prowlarr_setup_message(result), message)


class UpdateNoticeTests(unittest.TestCase):
    def test_going_back_says_what_happened(self) -> None:
        asked = went_back_notice(WentBack("2.1.0", "2.0.0", asked=True))
        self.assertEqual(asked, "Back on v2.0.0. AirGrabber waits for a version newer than v2.1.0.")
        failed = went_back_notice(WentBack("2.1.0", "2.0.0", asked=False))
        self.assertIn("v2.1.0 didn't start", failed)

    def test_shown_once_the_version_changed(self) -> None:
        self.assertEqual(update_notice("2.0.0", "2.1.0"), "Updated to v2.1.0")

    def test_not_shown_on_a_first_start_or_the_same_version(self) -> None:
        self.assertIsNone(update_notice("", "2.0.0"))  # first start, or before this existed
        self.assertIsNone(update_notice("2.0.0", "2.0.0"))

    def test_settings_defaults(self) -> None:
        settings = Settings.model_validate({"quality": "1080p"})  # stored before these existed
        self.assertTrue(settings.auto_update)
        self.assertEqual(settings.last_run_version, "")


class AutoNoticeTests(unittest.TestCase):
    def test_downloaded(self) -> None:
        self.assertEqual(
            auto_notice(AutoDownloaded(label="Severance S02E04", quality="1080p")),
            AutoNotice(
                title="Severance S02E04 is downloading",
                body="1080p · picked automatically",
                status="Severance S02E04 · downloading (picked automatically)",
            ),
        )

    def test_downloaded_without_a_known_quality(self) -> None:
        notice = auto_notice(AutoDownloaded(label="Severance S02E04"))
        self.assertEqual(notice.body, "Picked automatically")

    def test_gave_up(self) -> None:
        notice = auto_notice(AutoGaveUp(label="Severance S02E04"))
        self.assertEqual(notice.title, "Couldn't find Severance S02E04")
        self.assertEqual(
            notice.body,
            "No good download turned up in 3 days. Choose one yourself from the calendar.",
        )
        self.assertEqual(notice.status, f"{notice.title}. {notice.body}")

    def test_error(self) -> None:
        notice = auto_notice(AutoError(message="No torrent program is set up."))
        self.assertEqual(notice.title, "Automatic download didn't work")
        self.assertEqual(notice.body, "No torrent program is set up.")
        self.assertEqual(
            notice.status, "Automatic download didn't work: No torrent program is set up."
        )


class AutoNoticeThrottleTests(unittest.TestCase):
    def setUp(self) -> None:
        self.now = 1000.0
        self.throttle = AutoNoticeThrottle(clock=lambda: self.now)

    def test_errors_at_most_once_per_hour(self) -> None:
        error = AutoError(message="x")
        self.assertTrue(self.throttle.allow(error))
        self.now += 3599
        self.assertFalse(self.throttle.allow(error))
        self.now += 1
        self.assertTrue(self.throttle.allow(error))
        self.assertFalse(self.throttle.allow(AutoError(message="another reason")))

    def test_other_events_are_never_held_back(self) -> None:
        self.assertTrue(self.throttle.allow(AutoError(message="x")))
        for _ in range(3):
            self.assertTrue(self.throttle.allow(AutoDownloaded(label="A S01E01")))
            self.assertTrue(self.throttle.allow(AutoGaveUp(label="A S01E02")))


class RequestNoticeTests(unittest.TestCase):
    """What the window and the tray say when someone asks (Ask first): the same notice the bell keeps."""

    def window(self, *, tray_running: bool) -> Any:
        notes: list[tuple[str, str]] = []
        status: list[tuple[str, int]] = []
        tray = SimpleNamespace(
            running=tray_running, notify=lambda title, body: notes.append((title, body))
        )
        return SimpleNamespace(
            tray=tray, _report=lambda text, ms: status.append((text, ms)), notes=notes, status=status
        )

    @staticmethod
    def notice(kind: str, **values: Any) -> Notice:
        return Notice(1, datetime(2026, 12, 16, tzinfo=UTC), kind, values, None, True)

    def test_a_download_ask_goes_to_the_tray_and_the_status_bar(self) -> None:
        window = self.window(tray_running=True)
        MainWindow._on_notice(
            window,
            self.notice("request_created", person="Kim", label="Heat (1995)", what="download"),
        )
        self.assertEqual(
            window.notes,
            [("Kim asks to download Heat (1995)", "Answer it on a manager's device.")],
        )
        self.assertEqual(window.status, [("Kim asks to download Heat (1995)", 10_000)])

    def test_without_a_tray_only_the_status_bar(self) -> None:
        window = self.window(tray_running=False)
        MainWindow._on_notice(
            window, self.notice("request_created", person="Kim", label="Severance", what="follow")
        )
        self.assertEqual(window.notes, [])
        self.assertEqual(window.status, [("Kim asks to follow Severance", 10_000)])

    def test_another_kind_of_ask_and_a_person_without_a_name(self) -> None:
        window = self.window(tray_running=False)
        MainWindow._on_notice(
            window, self.notice("request_created", person=None, label="Swap Dune", what="swap")
        )
        self.assertEqual(window.status, [("Someone has a request: Swap Dune", 10_000)])

    def test_other_notices_are_not_this_ones_to_say(self) -> None:
        window = self.window(tray_running=True)
        MainWindow._on_notice(window, self.notice("request_approved", label="Heat (1995)"))
        MainWindow._on_notice(window, self.notice("requests_changed"))
        self.assertEqual((window.notes, window.status), ([], []))


class AutoEventRoutingTests(unittest.TestCase):
    """MainWindow._on_auto_event on a stand-in window: tray notification and/or status bar."""

    def window(self, *, tray_running: bool) -> Any:
        notes: list[tuple[str, str]] = []
        status: list[tuple[str, int]] = []
        given_up: list[str] = []  # status lines with "Show" (the Downloads page's section)
        tray = SimpleNamespace(
            running=tray_running, notify=lambda title, body: notes.append((title, body))
        )
        return SimpleNamespace(
            _auto_throttle=AutoNoticeThrottle(clock=lambda: 0.0),
            tray=tray,
            _report=lambda text, ms: status.append((text, ms)),
            _report_given_up=given_up.append,
            notes=notes,
            status=status,
            given_up=given_up,
        )

    def test_with_the_tray(self) -> None:
        window = self.window(tray_running=True)
        MainWindow._on_auto_event(window, AutoDownloaded(label="Dune S01E01", quality="720p"))
        MainWindow._on_auto_event(window, AutoGaveUp(label="Dune S01E02"))
        MainWindow._on_auto_event(window, AutoError(message="Broken"))
        MainWindow._on_auto_event(window, AutoError(message="Broken"))  # within the hour
        self.assertEqual(
            window.notes,
            [
                ("Dune S01E01 is downloading", "720p · picked automatically"),
                (
                    "Couldn't find Dune S01E02",
                    "No good download turned up in 3 days. Choose one yourself from the calendar.",
                ),
                ("Automatic download didn't work", "Broken"),
            ],
        )
        self.assertEqual(
            window.status, [("Dune S01E01 · downloading (picked automatically)", 10_000)]
        )
        # A give-up also in the status bar, with "Show" (a notification can't have a button).
        self.assertEqual(
            window.given_up,
            [
                "Couldn't find Dune S01E02. No good download turned up in 3 days. Choose one "
                "yourself from the calendar."
            ],
        )

    def test_without_the_tray_only_the_status_bar(self) -> None:
        window = self.window(tray_running=False)
        MainWindow._on_auto_event(window, AutoDownloaded(label="Dune S01E01", quality="720p"))
        MainWindow._on_auto_event(window, AutoError(message="Broken"))
        MainWindow._on_auto_event(window, AutoMovieGaveUp(title="Dune (2021)"))
        self.assertEqual(window.notes, [])
        self.assertEqual(len(window.given_up), 1)
        self.assertTrue(window.given_up[0].startswith("Couldn't find Dune (2021). "))
        self.assertEqual(
            [text for text, _ms in window.status],
            [
                "Dune S01E01 · downloading (picked automatically)",
                "Automatic download didn't work: Broken",
            ],
        )


# -- MediaForge ----------------------------------------------------------------------------------

FILE_A = "C:\\Media\\Alex.S01E01.mkv"
FILE_B = "C:\\Media\\Alex.S01E02.mkv"


async def _until(condition: Callable[[], bool], timeout_s: float = 2.0) -> None:
    async with asyncio.timeout(timeout_s):
        while not condition():
            await asyncio.sleep(0.005)


class FakeMailbox:
    """InstanceLock's mailbox: the event (`signal`) and the folder (`waiting`)."""

    def __init__(self, *waiting: ForgeRequest) -> None:
        self.waiting = list(waiting)
        self.signalled = False
        self.takes = 0

    def signal(self, *requests: ForgeRequest) -> None:
        self.waiting += requests
        self.signalled = True

    def forge_requested(self) -> bool:
        signalled, self.signalled = self.signalled, False
        return signalled

    def take_requests(self) -> list[ForgeRequest]:
        self.takes += 1
        taken, self.waiting = self.waiting, []
        return taken


class ProgramCaughtRoutingTests(unittest.TestCase):
    """MainWindow._on_program_caught on a stand-in window (app/services/program_guard.py): told
    in the tray and the status bar, and fetched again with the caught release left out."""

    def window(self, *, tray_running: bool) -> Any:
        notes: list[tuple[str, str]] = []
        status: list[tuple[str, int]] = []
        again: list[tuple[Any, bool, tuple[str, ...]]] = []
        tray = SimpleNamespace(
            running=tray_running, notify=lambda title, body: notes.append((title, body))
        )
        return SimpleNamespace(
            tray=tray,
            _report=lambda text, ms: status.append((text, ms)),
            _download_entry_again=lambda entry, auto, avoid=(): again.append((entry, auto, avoid)),
            notes=notes,
            status=status,
            again=again,
        )

    def caught(self, *, entry: bool, remains: bool) -> CaughtProgram:
        record = DownloadRecord(
            media_type=MediaType.TV,
            media_id=1,
            season=17,
            episode=8,
            release_title="Gold.Rush.S17E08",
            source="prowlarr",
        )
        found = DownloadEntry(record=record, title="Gold Rush S17E08") if entry else None
        return CaughtProgram(
            title="Gold Rush S17E08",
            file_name="Gold Rush S17E08.exe",
            file_may_remain=remains,
            entry=found,
            avoid=("gold.rush.s17e08",),
        )

    def test_told_and_fetched_again(self) -> None:
        window = self.window(tray_running=True)
        caught = self.caught(entry=True, remains=False)
        MainWindow._on_program_caught(window, caught)
        body = "It was a program, not a video. AirGrabber is fetching another release."
        self.assertEqual(window.notes, [("Removed Gold Rush S17E08", body)])
        self.assertEqual(window.status, [(f"Removed Gold Rush S17E08. {body}", 60_000)])
        self.assertEqual(window.again, [(caught.entry, True, ("gold.rush.s17e08",))])

    def test_a_file_that_may_stay_is_named_and_nothing_to_fetch(self) -> None:
        window = self.window(tray_running=False)
        MainWindow._on_program_caught(window, self.caught(entry=False, remains=True))
        self.assertEqual(window.notes, [])
        [(text, _ms)] = window.status
        self.assertIn("The file Gold Rush S17E08.exe may still be in your downloads folder", text)
        self.assertNotIn("fetching", text)
        self.assertEqual(window.again, [])


class RequestPumpTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.handled: list[ForgeRequest] = []
        self.now = 0.0

    def pump(self, mailbox: FakeMailbox | None, start: ForgeRequest | None = None) -> RequestPump:
        pump = RequestPump(
            mailbox,
            self.handled.append,
            start_request=start,
            poll_s=0.01,
            folder_poll_s=3.0,
            clock=lambda: self.now,
        )
        task = asyncio.create_task(pump.run())

        async def stop() -> None:
            pump.stop()
            await asyncio.wait_for(task, 2.0)

        self.addAsyncCleanup(stop)
        return pump

    async def test_the_start_request_first_then_what_waited(self) -> None:
        start = ForgeRequest((FILE_A,), "Plex", True)
        waiting = ForgeRequest((FILE_B,), "Plex", True)
        mailbox = FakeMailbox(waiting)
        self.pump(mailbox, start)
        await _until(lambda: len(self.handled) == 2)
        self.assertEqual(self.handled, [start, waiting])

    async def test_a_copy_of_the_start_request_in_the_folder_is_dropped_once(self) -> None:
        # Its sender couldn't delete its own file and started AirGrabber anyway.
        start = ForgeRequest((FILE_A,), "Plex", True)
        other = ForgeRequest((FILE_B,), "Plex", True)
        mailbox = FakeMailbox(start, other, start)
        self.pump(mailbox, start)
        await _until(lambda: mailbox.takes >= 1)
        self.assertEqual(self.handled, [start, other, start])  # a second copy is a new request
        # Later, the same request again (a second right-click) counts.
        mailbox.signal(start)
        await _until(lambda: len(self.handled) == 4)
        self.assertEqual(self.handled[-1], start)

    async def test_the_event_wakes_it(self) -> None:
        mailbox = FakeMailbox()
        self.pump(mailbox)
        await _until(lambda: mailbox.takes == 1)  # the look at once when it starts
        await asyncio.sleep(0.05)
        self.assertEqual(mailbox.takes, 1)  # no event, folder time not up: nothing read
        request = ForgeRequest((FILE_A,), None, True)
        mailbox.signal(request)
        await _until(lambda: self.handled == [request])

    async def test_the_folder_is_read_every_few_seconds_without_the_event(self) -> None:
        mailbox = FakeMailbox()
        self.pump(mailbox)
        await _until(lambda: mailbox.takes == 1)
        request = ForgeRequest((FILE_A,))
        mailbox.waiting.append(request)  # an elevated sender couldn't set the event
        await asyncio.sleep(0.05)
        self.assertEqual(self.handled, [])
        self.now += 3.0
        await _until(lambda: self.handled == [request])

    async def test_nothing_is_taken_once_stopped(self) -> None:
        mailbox = FakeMailbox()
        pump = self.pump(mailbox)
        await _until(lambda: mailbox.takes == 1)
        pump.stop()
        mailbox.signal(ForgeRequest((FILE_A,)))
        await asyncio.sleep(0.05)
        self.assertEqual(self.handled, [])
        self.assertEqual(len(mailbox.waiting), 1)  # still in the folder for the next start
        self.assertTrue(pump.stopped)

    async def test_a_stop_while_handing_on_leaves_the_rest(self) -> None:
        first, second = ForgeRequest((FILE_A,)), ForgeRequest((FILE_B,))
        mailbox = FakeMailbox(first, second)
        pump: RequestPump | None = None

        def handle(request: ForgeRequest) -> None:
            self.handled.append(request)
            assert pump is not None
            pump.stop()  # e.g. the request led to quitting

        pump = RequestPump(mailbox, handle, poll_s=0.01)
        await asyncio.wait_for(pump.run(), 2.0)
        self.assertEqual(self.handled, [first])

    async def test_without_a_mailbox_only_the_start_request(self) -> None:
        start = ForgeRequest()
        await asyncio.wait_for(RequestPump(None, self.handled.append, start_request=start).run(), 2.0)
        self.assertEqual(self.handled, [start])

    async def test_a_failing_handler_is_logged_and_the_pump_goes_on(self) -> None:
        mailbox = FakeMailbox(ForgeRequest((FILE_A,)))
        calls: list[ForgeRequest] = []

        def handle(request: ForgeRequest) -> None:
            calls.append(request)
            if len(calls) == 1:
                raise ValueError("boom")

        pump = RequestPump(mailbox, handle, poll_s=0.01)
        task = asyncio.create_task(pump.run())
        with self.assertLogs("app.ui.forge_link", "ERROR"):
            await _until(lambda: len(calls) == 1)
        mailbox.signal(ForgeRequest((FILE_B,)))
        await _until(lambda: len(calls) == 2)
        pump.stop()
        await asyncio.wait_for(task, 2.0)


class FakeHost:
    """ForgeHost's side the gate uses: `may_close` says no while a run is going."""

    def __init__(self, *, busy: bool = False, shutdown_s: float = 0.0) -> None:
        self.busy = busy
        self.shutdown_s = shutdown_s
        self.retry: Callable[[], None] | None = None
        self.asked = 0
        self.events: list[str] = []

    def may_close(self, retry: Callable[[], None]) -> bool:
        self.asked += 1
        if self.busy:
            self.retry = retry
            return False
        return True

    async def shutdown(self) -> None:
        self.events.append("windows")
        await asyncio.sleep(self.shutdown_s)

    def run_ended(self) -> None:
        self.busy = False
        assert self.retry is not None
        self.retry()


class QuitGateTests(unittest.IsolatedAsyncioTestCase):
    def gate(
        self,
        host: FakeHost,
        *,
        close_s: float = 0.0,
        timeout_s: float = 5.0,
        close_player: Callable[[], Awaitable[None]] | None = None,
    ) -> QuitGate:
        self.host = host
        self.finished = asyncio.Event()

        async def close_forge() -> None:
            host.events.append("forge")
            await asyncio.sleep(close_s)
            host.events.append("forge closed")

        def finish() -> None:
            host.events.append("finish")
            self.finished.set()

        return QuitGate(
            host,
            close_forge=close_forge,
            finish=finish,
            on_asked=lambda: host.events.append("asked"),
            on_leaving=lambda: host.events.append("leaving"),
            timeout_s=timeout_s,
            close_player=close_player,
        )

    async def test_quits_at_once_when_forge_may_close(self) -> None:
        gate = self.gate(FakeHost())
        gate.request()
        self.assertTrue(gate.asked and gate.leaving)
        await asyncio.wait_for(self.finished.wait(), 2.0)
        self.assertEqual(
            self.host.events, ["asked", "leaving", "windows", "forge", "forge closed", "finish"]
        )
        gate.request()  # twice: nothing more
        await asyncio.sleep(0.01)
        self.assertEqual(self.host.events.count("finish"), 1)

    async def test_waits_for_a_forge_run_to_finish_its_file(self) -> None:
        host = FakeHost(busy=True)
        gate = self.gate(host)
        gate.request()
        gate.request()  # Quit clicked again meanwhile
        await asyncio.sleep(0.02)
        self.assertTrue(gate.asked)
        self.assertFalse(gate.leaving)
        self.assertEqual(host.events, ["asked"])  # the pump stopped; nothing closed yet
        host.run_ended()  # the run stopped after its current file: it calls retry
        await asyncio.wait_for(self.finished.wait(), 2.0)
        self.assertEqual(host.events[-1], "finish")
        self.assertEqual(host.events.count("asked"), 1)

    async def test_a_slow_forge_cannot_hold_quitting_up(self) -> None:
        gate = self.gate(FakeHost(shutdown_s=10.0), close_s=10.0, timeout_s=0.05)
        with self.assertLogs("app.ui.forge_link", "WARNING") as logs:
            gate.request()
            await asyncio.wait_for(self.finished.wait(), 2.0)
        self.assertEqual(self.host.events, ["asked", "leaving", "windows", "forge", "finish"])
        self.assertEqual(len(logs.records), 2)

    async def test_quit_closes_the_player_after_reporting(self) -> None:
        """AirGrabber's player first (Plex hears "stopped", then its window closes), before
        MediaForge and before the window goes (main.py cancels every task after that)."""
        host = FakeHost()

        async def close_player() -> None:
            host.events.append("player")
            await asyncio.sleep(0.01)  # the report to Plex
            host.events.append("player closed")

        gate = self.gate(host, close_player=close_player)
        gate.request()
        await asyncio.wait_for(self.finished.wait(), 2.0)
        self.assertEqual(
            self.host.events,
            ["asked", "leaving", "player", "player closed", "windows", "forge", "forge closed",
             "finish"],
        )

    async def test_a_player_that_hangs_cannot_hold_quitting_up(self) -> None:
        async def hangs() -> None:
            await asyncio.sleep(10)

        gate = self.gate(FakeHost(), close_player=hangs)
        with (
            mock.patch("app.ui.forge_link.PLAYER_CLOSE_S", 0.05),
            self.assertLogs("app.ui.forge_link", "WARNING"),
        ):
            gate.request()
            await asyncio.wait_for(self.finished.wait(), 2.0)
        self.assertEqual(self.host.events[-1], "finish")

    async def test_a_failing_shutdown_still_quits(self) -> None:
        host = FakeHost()

        async def broken() -> None:
            raise RuntimeError("boom")

        host.shutdown = broken  # type: ignore[method-assign]
        gate = self.gate(host)
        with self.assertLogs("app.ui.forge_link", "ERROR"):
            gate.request()
            await asyncio.wait_for(self.finished.wait(), 2.0)
        self.assertIn("forge closed", host.events)


class QuitsAfterForgeTests(unittest.TestCase):
    """D5: a start for Forge leaves when its last confirm window closes, unless it stays in the
    tray."""

    def quits(self, **changes: bool) -> bool:
        state = {
            "started_for_forge": True,
            "forge_windows_open": False,
            "main_hidden": True,
            "keep_in_tray": False,
            "tray_running": True,
        }
        state.update(changes)
        return quits_after_forge(**state)

    def test_keep_in_tray_decides(self) -> None:
        self.assertTrue(self.quits(keep_in_tray=False))
        self.assertFalse(self.quits(keep_in_tray=True))
        self.assertTrue(self.quits(keep_in_tray=True, tray_running=False))  # nothing to stay in

    def test_only_a_start_for_forge_with_nothing_else_showing(self) -> None:
        for name, value in (
            ("started_for_forge", False),  # a plain start (or --tray)
            ("forge_windows_open", True),  # another confirm window, or "Open in MediaForge"
            ("main_hidden", False),  # the owner opened AirGrabber meanwhile
        ):
            with self.subTest(name):
                self.assertFalse(self.quits(**{name: value}))


class PlayWiringTests(unittest.TestCase):
    """A file from Explorer's "Open with" (main.py --play): to the player; a start for it leaves
    once the player has closed, unless it stays in the tray (D5's rule)."""

    def window(
        self, *, started_for_play: bool = True, hidden: bool = True, keep_in_tray: bool = False
    ) -> Any:
        calls: list[Any] = []
        settings = SimpleNamespace(current=Settings(keep_in_tray=keep_in_tray))
        window: Any = SimpleNamespace(
            calls=calls,
            _started_for_play=started_for_play,
            _services=SimpleNamespace(settings=settings),
            _forge=SimpleNamespace(
                windows_open=False, handle=lambda request: calls.append(("forge", request))
            ),
            _quit_gate=SimpleNamespace(asked=False, request=lambda: calls.append("quit")),
            player=SimpleNamespace(play_file=lambda path: calls.append(("play", path))),
            tray=SimpleNamespace(running=True),
            state=lambda: "withdrawn" if hidden else "normal",
        )
        window.quit_app = lambda: MainWindow.quit_app(window)
        return window

    def test_requests_go_where_they_belong(self) -> None:
        window = self.window()
        play = ForgeRequest(paths=("C:\\Videos\\Holiday 2025.mp4",), forge=False, play=True)
        forge = ForgeRequest(paths=("C:\\Videos\\a.mkv",), confirm=True)
        MainWindow._take_request(window, play)
        MainWindow._take_request(window, forge)
        MainWindow._take_request(window, ForgeRequest(forge=False, play=True))  # no file
        self.assertEqual(
            window.calls, [("play", "C:\\Videos\\Holiday 2025.mp4"), ("forge", forge)]
        )

    def test_a_start_for_a_play_leaves_when_the_player_closes(self) -> None:
        window = self.window()
        MainWindow._on_player_idle(window)
        self.assertEqual(window.calls, ["quit"])

    def test_it_stays_otherwise(self) -> None:
        for changes in ({"started_for_play": False}, {"hidden": False}, {"keep_in_tray": True}):
            with self.subTest(**changes):
                window = self.window(**changes)
                MainWindow._on_player_idle(window)
                self.assertEqual(window.calls, [])


class ForgeWiringTests(unittest.TestCase):
    """The main window's side, on a stand-in window."""

    def window(
        self,
        *,
        started_for_forge: bool = True,
        hidden: bool = True,
        keep_in_tray: bool = False,
        windows_open: bool = False,
        asked: bool = False,
    ) -> Any:
        calls: list[Any] = []
        settings = SimpleNamespace(current=Settings(keep_in_tray=keep_in_tray))
        window: Any = SimpleNamespace(
            calls=calls,
            _started_for_forge=started_for_forge,
            _services=SimpleNamespace(settings=settings),
            _forge=SimpleNamespace(windows_open=windows_open),
            _quit_gate=SimpleNamespace(asked=asked, request=lambda: calls.append("quit")),
            _band=SimpleNamespace(set_forge_count=lambda count: calls.append(("badge", count))),
            tray=SimpleNamespace(
                running=True,
                show_window=lambda: calls.append("show"),
                set_forge_count=lambda count: calls.append(("count", count)),
                notify=lambda title, text: calls.append(("notify", title, text)),
            ),
            state=lambda: "withdrawn" if hidden else "normal",
            _open_settings=lambda section=None: calls.append(("settings", section)),
            restart_requested=False,
        )
        window.quit_app = lambda: MainWindow.quit_app(window)
        return window

    def test_the_last_confirm_window_closing_quits_a_start_for_forge(self) -> None:
        window = self.window()
        MainWindow._on_forge_closed(window)
        self.assertEqual(window.calls, ["quit"])

    def test_it_stays_in_the_tray_with_keep_in_tray(self) -> None:
        window = self.window(keep_in_tray=True)
        MainWindow._on_forge_closed(window)
        self.assertEqual(window.calls, [])

    def test_other_starts_and_open_windows_stay(self) -> None:
        for changes in (
            {"started_for_forge": False},
            {"hidden": False},
            {"windows_open": True},
            {"asked": True},  # quitting already
        ):
            with self.subTest(**changes):
                window = self.window(**changes)
                MainWindow._on_forge_closed(window)
                self.assertEqual(window.calls, [])

    def test_restart_waits_for_forge_too(self) -> None:
        window = self.window()
        MainWindow.restart(window)
        self.assertTrue(window.restart_requested)
        self.assertEqual(window.calls, ["quit"])  # through the gate, not destroy()

    def test_the_renamer_reaches_the_tray(self) -> None:
        window = self.window()
        MainWindow._on_forge_needs(window, 3)
        MainWindow._on_forge_notice(window, "MediaForge", "2 files need you")
        self.assertEqual(
            window.calls,
            [("badge", 3), ("count", 3), ("notify", "MediaForge", "2 files need you")],
        )

    def test_an_open_settings_dialog_goes_to_the_section(self) -> None:
        shown: list[Any] = []
        dialog = SimpleNamespace(
            winfo_exists=lambda: True,
            show_section=lambda section: shown.append(section),
            lift=lambda: shown.append("lift"),
            focus_force=lambda: shown.append("focus"),
        )
        window: Any = SimpleNamespace(_settings_dialog=dialog)
        MainWindow._open_settings(window, PAGE_LOOKS)
        self.assertEqual(shown, [PAGE_LOOKS, "lift", "focus"])
        shown.clear()
        MainWindow._open_settings(window)  # the band's ⚙: the page it is on
        self.assertEqual(shown, ["lift", "focus"])


class GoHomeTests(unittest.TestCase):
    """The start page, Series › Calendar (at start and back from the tray), on a stand-in."""

    def window(self, mode: Mode, tab: str) -> Any:
        calls: list[Any] = []
        tabs = SimpleNamespace(current=tab)
        tabs.get = lambda: tabs.current

        def set_tab(name: str) -> None:
            calls.append(("tab", name))
            tabs.current = name

        tabs.set = set_tab
        window: Any = SimpleNamespace(
            calls=calls,
            mode=mode,
            _series_tabs=tabs,
            _select_mode=lambda m: calls.append(("mode", m)),
            _on_tab_changed=lambda: calls.append("refresh"),
        )
        return window

    def test_from_another_page_and_tab(self) -> None:
        window = self.window(Mode.MOVIES, t("Tracked"))
        MainWindow._go_home(window)
        self.assertEqual(
            window.calls, [("mode", Mode.SERIES), ("tab", t("Calendar")), "refresh"]
        )

    def test_already_on_the_calendar(self) -> None:
        window = self.window(Mode.DOWNLOADS, t("Calendar"))
        MainWindow._go_home(window)
        self.assertEqual(window.calls, [("mode", Mode.SERIES)])


class UpgradeFilmTests(unittest.IsolatedAsyncioTestCase):
    async def test_upgrade_opens_the_films_1080p_and_4k_releases(self) -> None:
        from app.models.plex import PlexTitle

        asked: list[tuple[int, bool, str | None, object]] = []

        async def open_movie_id(
            movie_id: int, *, releases: bool = False, quality: str | None = None, send: object = None
        ) -> bool:
            asked.append((movie_id, releases, quality, send))
            return True

        window: Any = SimpleNamespace(
            _movie_windows=SimpleNamespace(open_movie_id=open_movie_id),
            _phone_send=lambda title: None,  # no phone to send to
        )
        film = PlexTitle(kind="movie", key="h", title="Heat", resolution="720p", tmdb_id=949)
        MainWindow._upgrade_plex_film(window, film)
        await asyncio.sleep(0)
        self.assertEqual(asked, [(949, True, "1080p+", None)])


class LibraryCheckedTests(unittest.TestCase):
    """The Library page's "From Plex · checked …" in the footer, only while that page shows."""

    def test_its_words_show_only_on_the_library_page(self) -> None:
        label = SimpleNamespace(text="", shown=False)

        def configure(text: str) -> None:
            label.text = text

        def grid() -> None:
            label.shown = True

        def grid_remove() -> None:
            label.shown = False

        label.configure, label.grid, label.grid_remove = configure, grid, grid_remove
        window: Any = SimpleNamespace(
            _mode=Mode.SERIES, _library_checked_text="", _library_checked=label
        )
        MainWindow._show_library_checked(window, "From Plex · checked 08:06")
        self.assertEqual((label.text, label.shown), ("From Plex · checked 08:06", False))
        window._mode = Mode.LIBRARY
        MainWindow._show_library_checked(window)
        self.assertTrue(label.shown)
        window._mode = Mode.MOVIES
        MainWindow._show_library_checked(window)
        self.assertFalse(label.shown)

    def test_words_before_the_footer_is_built_wait_for_it(self) -> None:
        window: Any = SimpleNamespace(_mode=Mode.LIBRARY, _library_checked_text="")
        MainWindow._show_library_checked(window, "From Plex · checked 08:06")
        self.assertEqual(window._library_checked_text, "From Plex · checked 08:06")


class _Settings:
    def __init__(self, settings: Settings) -> None:
        self.current = settings
        self.updates: list[dict[str, Any]] = []

    async def update(self, **changes: Any) -> Settings:
        self.updates.append(changes)
        self.current = self.current.model_copy(update=changes)
        return self.current


class GetStartedAfterWelcomeTests(unittest.IsolatedAsyncioTestCase):
    """"Let's get started" opens by itself once, right after the welcome, only when the
    selected person follows no shows; never for a library from before (on a stand-in)."""

    async def asyncSetUp(self) -> None:
        asyncio.get_running_loop().slow_callback_duration = 1.0  # making a Tk root

    def window(self, *, follows: dict[int, int], **settings: Any) -> Any:
        opened: list[int] = []
        asked: list[int] = []

        async def stats(*, profile_id: int) -> LibraryStats:
            asked.append(profile_id)
            return LibraryStats(tracked_shows=follows.get(profile_id, 0), episodes=0)

        services = SimpleNamespace(
            settings=_Settings(Settings(**settings)),
            library=SimpleNamespace(stats=stats),
            profiles=SimpleNamespace(current_id=2),
        )
        window: Any = SimpleNamespace(
            _services=services,
            opened=opened,
            asked=asked,
            winfo_exists=lambda: True,
            open_get_started=lambda: opened.append(services.profiles.current_id),
        )
        return window

    async def test_opens_once_when_no_show_is_followed(self) -> None:
        window = self.window(follows={1: 4, 2: 0}, setup_done=True)
        await MainWindow._get_started_after_welcome(window)
        self.assertEqual(window.opened, [2])  # for the selected person
        self.assertEqual(window.asked, [2])
        self.assertTrue(window._services.settings.current.get_started_shown)
        await MainWindow._get_started_after_welcome(window)  # never again
        self.assertEqual(window.opened, [2])

    async def test_not_when_the_import_brought_shows(self) -> None:
        window = self.window(follows={2: 5}, setup_done=True)
        await MainWindow._get_started_after_welcome(window)
        self.assertEqual(window.opened, [])
        self.assertFalse(window._services.settings.current.get_started_shown)

    async def test_never_automatically_for_an_existing_library(self) -> None:
        # Set up before: the welcome doesn't show, so neither does the window.
        window = self.window(follows={2: 0}, setup_done=True)
        await MainWindow._first_run(window)
        self.assertEqual(window.opened, [])
        self.assertEqual(window._services.settings.updates, [])
        # A library from before the welcome existed (shows, setup not done): only marked done.
        window = self.window(follows={2: 3}, setup_done=False)
        await MainWindow._first_run(window)
        self.assertEqual(window._services.settings.updates, [{"setup_done": True}])
        self.assertEqual(window.opened, [])

    async def test_the_welcome_closing_starts_the_check(self) -> None:
        try:
            root = tk.Tk()
        except tk.TclError as exc:  # no display
            self.skipTest(f"Tk unavailable: {exc}")
        root.withdraw()
        self.addCleanup(root.destroy)
        checks: list[str] = []

        async def check() -> None:
            checks.append("check")

        window: Any = SimpleNamespace(
            restart_requested=False,
            winfo_exists=lambda: True,
            _get_started_after_welcome=check,
        )
        welcome = tk.Toplevel(root)
        tk.Frame(welcome).pack()  # a child going doesn't count
        MainWindow._watch_welcome(window, welcome)
        welcome.destroy()
        await asyncio.sleep(0)
        self.assertEqual(checks, ["check"])
        # Closed by a restart: no check.
        window.restart_requested = True
        welcome = tk.Toplevel(root)
        MainWindow._watch_welcome(window, welcome)
        welcome.destroy()
        await asyncio.sleep(0)
        self.assertEqual(checks, ["check"])

    def test_an_open_window_comes_forward(self) -> None:
        calls: list[str] = []
        dialog = SimpleNamespace(
            winfo_exists=lambda: True,
            lift=lambda: calls.append("lift"),
            focus_force=lambda: calls.append("focus"),
        )
        window: Any = SimpleNamespace(_get_started=dialog)
        MainWindow.open_get_started(window)
        self.assertEqual(calls, ["lift", "focus"])


if __name__ == "__main__":
    unittest.main()
