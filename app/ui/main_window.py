"""The root window: the spotlight band (search, Downloads, settings, the name button, tonight's
episodes), the tabs row (the Series tabs on the left, the Series / Movies / MediaForge switch on
the right), page area and status bar.

MediaForge is a page here (`Mode.FORGE`; docs/forge/PAGE.md). It is built by its host
(app/forge/ui/host.py) at the first visit, into a frame of its own (`_forge_holder`) and the tabs
row's left part; while it shows the band has only its top row (`SpotlightBand.set_compact`). The
page isn't a BaseView: `_visible_view` is None on it and a change of AirGrabber's settings or
library leaves it alone. While MediaForge works, its page's dock shows on every other page too
(app/forge/ui/run_dock.py, built once Forge has started: `_show_run_dock`).

People (app/services/profiles.py): the band's name button opens the people menu
(app/ui/people_dialogs.py). When another person is selected, every info window and the search
results close (they were opened for the person before: none of their buttons may follow a show
or fill a watchlist for the wrong person; reloading each for the new person would take far more
than closing), the pages and the band reload, and the status bar says "Now showing …'s list"."""

from __future__ import annotations

import asyncio
import contextlib
import webbrowser
import dataclasses
from datetime import UTC, date, datetime
import logging
import os
import time
import tkinter as tk
from collections.abc import Awaitable, Callable, Sequence
from enum import StrEnum
from functools import partial
from types import TracebackType
from typing import TYPE_CHECKING, Any, NamedTuple

import customtkinter as ctk
from async_tkinter_loop.mixins import AsyncCTk

from app import APP_NAME, __version__, desktop_install
from app.i18n import N_, month_short, number, t, tn
from app.models import (
    DownloadsOverview,
    AutoDownloaded,
    AutoError,
    AutoEvent,
    AutoGaveUp,
    AutoMovieDownloaded,
    AutoMovieGaveUp,
    CalendarEntry,
    DownloadEntry,
    GivenUp,
    GrabTarget,
    MediaType,
    Movie,
    MovieDetails,
    PairedPhone,
    ProwlarrSetupResult,
    QueueEvent,
    SearchRequest,
    Settings,
    Show,
    SpotlightItem,
    SpotlightSide,
    SyncProgress,
    UpdateInfo,
)
from app.models.plex import PlexTitle
from app.services import Services, UpdateError, open_with, server_move
from app.services.approvals import asked_notice
from app.services.db_safety import DAMAGED_WORDS, DATABASE_TITLE, repaired_words
from app.services.notices import Notice
from app.services.stuck_downloads import say
from app.services.search import UPGRADE_KEY
from app.services.updates import INSTALL_DIR
from app.services.library_source import folders_on, library_source
from app.services.plex import plex_connected
from app.services.download_queue import QueuedDownload
from app.services.profiles import ProfileChange
from app.services.background import start_background
from app.services.program_guard import CaughtProgram, caught_notice
from app.services.media_tools import BLOCKED_TEXT
from app.services import store_python
from app.services.missing import MAX_PER_RUN, queued_run_report
from app.services.auto_download import GIVE_UP_AFTER
from app.services.watchlist import GIVE_UP_AFTER as MOVIE_GIVE_UP_AFTER
from app.services.tmdb import TMDBError
from app.ui import library_words, quit_watchdog, theme
from app.ui.branding import set_window_icon
from app.ui.card_scale import CardScale
from app.ui.download_control import (
    BatchKey,
    BatchState,
    DownloadActions,
    DownloadStates,
)
from app.ui.get_started import GetStartedDialog, get_started_due
from app.ui.missing_control import (
    OUTCOME_MS,
    MissingActions,
    MissingRuns,
    MissingRunState,
    outcome_status_text,
    popup_menu,
)
from app.ui.movie_details import MovieWindows, movie_title
from app.ui.people import person_initial, person_name, switched_text
from app.ui.people_dialogs import PeopleActions
from app.ui.queue_link import QueueLink
from app.ui.release_panel import PanelServices, TvTarget
from app.forge.ui.host import ForgeHost
from app.single_instance import ForgeRequest
from app.ui.forge_link import Mailbox, QuitGate, RequestPump, quits_after_forge
from app.ui.media_player import MediaPlayerHost, forge_subtitles
from app.ui.play_control import STATUS_MS as _PLAY_STATUS_MS
from app.ui.play_control import Play
from app.ui.search import SearchResultsWindow, SearchSuggestions, remember_search
from app.ui.settings_dialog import SettingsDialog
from app.ui.settings_pages_registry import PAGE_UPDATES
from app.ui.show_details import ShowWindows
from app.ui.phone_contents import PhoneContentsWindow
from app.ui.send_to_phone import (
    NO_PHONE_TEXT,
    InBoth,
    SendToPhoneDialog,
    episodes_reader,
    in_both,
)
from app.ui.spotlight import SwitchPart
from app.ui.spotlight_band import SpotlightBand
from app.ui.sync_loader import PLEX_SYNC_TEXT, SyncLoader
from app.ui.tasks import on_task_error, spawn
from app.ui.title_info import SendToPhone
from app.ui.tooltip import add_tooltip, work_area
from app.ui.torrent_app_status import QBITTORRENT
from app.ui.tray_menu import downloads_line, pause_until, resume_text, today_line
from app.ui.tray import TrayHost
from app.ui.views import BaseView, CalendarView, DiscoverView, MovieView, TrackedView
from app.ui.gaps_window import GapsWindow, group_gaps
from app.ui.views.library_view import LibraryView
from app.ui.views.downloads_view import DownloadsView, PageActions
from app.ui.welcome_dialog import FirstRun, WelcomeDialog, first_run_action, first_run_defaults
from app.ui.whats_new_dialog import WhatsNewDialog
from app.ui.widgets import Tabview, install_edit_menus, install_window_release
from app.update_guard import WentBack
from app.whats_new import WhatsNew, whats_new

if TYPE_CHECKING:
    from pathlib import Path

    from app.forge.core.run_progress import RunProgress
    from app.forge.old_install import Outcome
    from app.forge.services import ForgeServices
    from app.forge.ui.run_dock import RunDock

TRAY_TODAY_S = 900  # the tray menu's line of today's episodes is read again this often
log = logging.getLogger(__name__)

_UPDATE_CHECK_DELAY_S = 5  # let the pages load first
STUCK_SWAP_TEXT = N_("{title} stopped moving: AirGrabber is fetching another release")
STUCK_GAVE_UP_TEXT = N_("{title}: several releases were tried and none arrived. AirGrabber leaves the last one in your download program.")
IMDB_TITLE_URL = "https://www.imdb.com/title/{}/"
_CAUGHT_STATUS_MS = 60_000  # a download removed for holding a program: its line stays a minute
_STORE_PYTHON_STATUS_MS = 60_000  # the Microsoft Store's Python, said once: for a minute
_REPORT_STATUS_MS = 120_000  # reports from friends arrived: two minutes
REPORT_ARRIVED = N_("A report from a friend arrived")
REPORTS_ARRIVED = N_("{n} reports from friends arrived")
_BLOCKED_STATUS_MS = 60_000  # Windows blocking the video tools: said once, for a minute
_DOWNLOAD_STATUS_MS = 10_000  # how long a one-click download's result stays in the status bar
_DETAILS_WAIT_S = 5.0  # a one-click movie download waits this long for TMDB details (IMDb id)
_UPDATE_STATUS_MS = 10_000  # how long "… is ready" / "Updated to …" stay in the status bar
_FORGE_START_DELAY_S = 15  # MediaForge starts this long after the window: not on AirGrabber's start
# The update badges' hover tips.
UPDATE_TIP = N_("Open Settings to update")
RESTART_TIP = N_("Installs the downloaded update and restarts AirGrabber")
NEW_APP_FAILED = N_("⚠ Couldn't switch: the choice wasn't saved, so nothing changed.")
# Settings no page shows (connections, how downloads are handed over, the first-run marker,
# updates): changing only these (as the automatic Prowlarr setup, the welcome and every start
# do) leaves the pages as they are.
_OFF_PAGE_SETTINGS = frozenset(
    {
        "library_view",  # the Library page's own: PlexLibraryService.on_page_change reloads it
        "phone_shortlist",  # changed by the phones, shown only on them
        "phone_shortlist_version",
        "phone_orders",  # what was sent to a phone and what it holds: its own window shows them
        "phone_contents",
        "move_places",  # the Move to places: read when something is moved
        "move_places_filled",
        "client_only",  # read at the start only
        "away_on",  # "Use it away from home": its own box follows the service
        "away_signed_in",
        "away_connected",
        "away_firewall",
        "prowlarr_url",
        "prowlarr_api_key",
        "prowlarr_seeded_url",
        "prowlarr_seeded_set",
        "prowlarr_builtin",
        "prowlarr_own_only",
        "prowlarr_auto_switched",
        "prowlarr_previous_url",
        "prowlarr_previous_key",
        "prowlarr_own_by_click",
        "flaresolverr_on",
        "flaresolverr_seeded_set",
        "flaresolverr_added",
        "flaresolverr_failed",
        "remote_kind",
        "remote_url",
        "remote_username",
        "remote_password",
        "remote_verify_tls",
        "remote_destination",
        "movie_remote_destination",
        "download_mode",
        "auto_download_new_shows",
        "auto_download_new_films",
        "setup_done",
        "setup_state",
        "get_started_shown",
        "auto_update",
        "last_run_version",
        "store_python_told",  # the Microsoft Store's Python, said once
        "keep_in_tray",
        "tray_notice_shown",
        "start_with_windows",
        # MediaForge's subtitles (its Settings page stores them here), and the folder box.
        "subtitles_enabled",
        "subtitle_languages",
        "subtitles_folder",
        "subtitles_mode",
        "subtitles_hearing_impaired",
        "subtitles_for",
        "opensubtitles_username",
        "opensubtitles_password",
        "opensubtitles_own_key",
        # My shows' sort and filter: that page re-arranges its own cards.
        "tracked_sort",
        "tracked_filter",
        # Discover's and Movies' "Hide what I already have": the page re-filters itself.
        "hide_owned_discover",
        "hide_owned_movies",
        # Light / dark: every widget repaints itself (theme.apply_appearance).
        "theme_mode",
        # The language: it takes effect at the next start (Settings offers "Restart now").
        "language",
        # The info window's layout: a window reads it when it opens.
        "info_layout",
        # The spotlight band turning by itself: the band follows it (`set_motion`).
        "spotlight_motion",
        # The spotlight shown or only the band's top row: the band follows it (`set_shown`).
        "spotlight_shown",
        # The accent colour and the text size: applied at the next start (main.py), like the
        # language.
        "accent",
        "text_size",
        # Who is selected: a switch reloads the pages itself (_on_profiles_changed), once that
        # person's watchlist is read.
        "current_profile",
        # Plex's link: connecting, disconnecting and a check that changes what counts as had
        # reload the pages themselves (through the library's listeners, app/services/plex.py).
        "plex_client_id",
        "plex_token",
        "plex_server_token",
        "plex_server_id",
        "plex_server_name",
        "plex_server_uri",
        "plex_sections_off",
        # The folder library's switch and folders: like Plex's link, what they change reaches
        # the pages through the library's listeners (`LibraryService.notify_changed`) once its
        # folders are read or cleared, not before (docs/folder-library/).
        "folder_library_on",
        "film_folders",
        "series_folders",
        # The PC player's settings: read when something is played.
        "play_in",
        "always_audio",
        "always_subtitles",
        # Explorer's "Open with" AirGrabber player: Windows' registration, no page shows it.
        "open_with_player",
        # The automatic downloads' wait after airing, and their pause: read at their next run.
        "auto_wait_hours",
        "auto_paused_until",
        "stuck_swap_hours",
        # The search box's recent searches: only its dropdown shows them, read when it opens.
        "recent_searches",
        # Release groups: read by the next search and pick.
        "blocked_groups",
        "learned_groups",
        # Releases caught holding a program: read by the next grab (app/services/downloads.py).
        "refused_hashes",
        # The apps' calendar only ("Only my watchlist", calendar_films.py).
        "calendar_only_watchlist",
        # The apps' "Take films off my list once they are ready" (ready_films.py).
        "remove_ready_films",
        # The phone connection: no page shows it, only its own part of Settings.
        "phone_connection_on",
        "phone_devices",
        "phone_pc_id",
        "phone_fingerprint",
        "phone_port",
    }
)


def settings_affect_pages(previous: Settings, updated: Settings) -> bool:
    """Whether a settings change touches anything a page shows (see _OFF_PAGE_SETTINGS)."""
    return any(
        getattr(previous, name) != getattr(updated, name)
        for name in Settings.model_fields
        if name not in _OFF_PAGE_SETTINGS
    )


# The window's size (logical units): what Windows' Restore button gives, and the smallest it may
# be where its screen has room (the band's top row fits narrower too: it tightens, `band_layout`).
WINDOW_SIZE = (1650, 900)
MIN_WINDOW_SIZE = (1220, 640)
# Windows' frame around the window's content (logical): its borders, and the title bar on top.
FRAME_WIDTH, FRAME_HEIGHT = 16, 40
ScreenArea = tuple[int, int, int, int]  # left, top, right, bottom (physical pixels)


def new_app_waiting() -> bool:
    """This install has the new desktop app and the old window was chosen over it."""
    return desktop_install.present(INSTALL_DIR) and desktop_install.window_chosen(INSTALL_DIR)


def window_minimum(area: ScreenArea, scaling: float) -> tuple[int, int]:
    """The window's smallest size (logical): MIN_WINDOW_SIZE, less where the work area `area`
    of its screen (physical) is smaller at Windows' `scaling`, so that it fits there with its
    frame (1366×768 at 125 %, 1920×1080 at 175 %, …)."""
    left, top, right, bottom = area
    width = int((right - left) / scaling) - FRAME_WIDTH
    height = int((bottom - top) / scaling) - FRAME_HEIGHT
    return max(1, min(MIN_WINDOW_SIZE[0], width)), max(1, min(MIN_WINDOW_SIZE[1], height))


def window_place(
    area: ScreenArea, scaling: float, width: int, height: int
) -> tuple[int, int, int, int]:
    """A `width` × `height` (logical) window, made smaller where the work area `area` (physical)
    hasn't the room, centred on it: (width, height) logical, (x, y) physical (CTk scales a
    geometry's size, not its place)."""
    left, top, right, bottom = area
    width = max(1, min(width, int((right - left) / scaling) - 40))
    height = max(1, min(height, int((bottom - top) / scaling) - 40))
    x = left + (right - left - round(width * scaling)) // 2
    y = top + (bottom - top - round(height * scaling)) // 2
    return width, height, max(left, x), max(top, y)


# Widget classes the user types in: F5 leaves them alone (Ctrl+F still goes to the search box).
_TEXT_INPUT_CLASSES = frozenset({"Entry", "TEntry", "Text", "Spinbox", "TSpinbox", "TCombobox"})


def typing_in(widget: Any) -> bool:
    """Whether `widget` (a key event's) is a text field the user may be typing in."""
    try:
        return str(widget.winfo_class()) in _TEXT_INPUT_CLASSES
    except (AttributeError, tk.TclError):
        return False  # no widget tkinter knows


def prowlarr_setup_message(result: ProwlarrSetupResult) -> str | None:
    """The status-bar text for what the automatic Prowlarr setup did; None when it did nothing."""
    added = ", ".join(result.added)
    if result.connected and added:
        return t("Connected to Prowlarr on this PC · added {sites} to your sites", sites=added)
    if result.connected:
        return t("Connected to Prowlarr on this PC")
    if added:
        return t("Prowlarr: added {sites} to your sites", sites=added)
    return None


def went_back_notice(went_back: WentBack) -> str:
    """The status-bar text after going back to an older version (app/update_guard.py)."""
    if went_back.asked:
        return t(
            "Back on v{back}. AirGrabber waits for a version newer than v{left}.",
            back=went_back.back,
            left=went_back.left,
        )
    return t(
        "v{left} didn't start, so AirGrabber went back to v{back}. It waits for a newer version.",
        left=went_back.left,
        back=went_back.back,
    )


def update_notice(last_run_version: str, running: str) -> str | None:
    """The status-bar text after an update: the version that ran last differs from this one."""
    if last_run_version and last_run_version != running:
        return t("Updated to v{version}", version=running)
    return None


_SWITCHED_STATUS_MS = 6_000  # "Now showing …'s list" after a switch
_AUTO_STATUS_MS = 10_000  # how long an automatic download's line stays in the status bar
_GIVEN_UP_STATUS_MS = 60_000  # a give-up's line, with its "Show"
_OLD_FORGE_STATUS_MS = 15_000  # the old MediaForge's notice and its removal's outcome
_FORGE_STATUS_MS = 10_000  # what MediaForge's queue says (a run's summary, "Put back 1 file")
_CLIENT_ONLY_STATUS_MS = 20_000  # "This PC's background work is off" at the start
CLIENT_ONLY_TEXT = N_(
    "This PC's background work is off: the server does it (Settings → Updates & backup)."
)
AUTO_ERROR_INTERVAL_S = 3600.0  # at most one "Automatic download didn't work" per hour


class AutoNotice(NamedTuple):
    """How an automatic-download event is told: a tray notification (title, body) and the
    status-bar line (`status`), for 10 s. Without a tray icon, only the status bar."""

    title: str
    body: str
    status: str


def auto_notice(event: AutoEvent) -> AutoNotice:
    if isinstance(event, AutoDownloaded):
        body = (
            t("{quality} · picked automatically", quality=event.quality)
            if event.quality
            else t("Picked automatically")
        )
        return AutoNotice(
            title=t("{label} is downloading", label=event.label),
            body=body,
            status=t("{label} · downloading (picked automatically)", label=event.label),
        )
    if isinstance(event, AutoGaveUp):
        title = t("Couldn't find {label}", label=event.label)
        body = t(
            "No good download turned up in {days} days. Choose one yourself from the calendar.",
            days=GIVE_UP_AFTER.days,
        )
        return AutoNotice(title=title, body=body, status=f"{title}. {body}")
    if isinstance(event, AutoMovieDownloaded):
        how = t("picked automatically from your watchlist")
        return AutoNotice(
            title=t("Downloaded {title}", title=event.title),
            body=f"{event.quality} · {how}" if event.quality else how.capitalize(),
            status=t("Downloaded {title} ({how})", title=event.title, how=how),
        )
    if isinstance(event, AutoMovieGaveUp):
        title = t("Couldn't find {label}", label=event.title)
        body = t(
            "No good download turned up in {days} days. "
            "Choose one yourself from your watchlist on the Movies page.",
            days=MOVIE_GIVE_UP_AFTER.days,
        )
        return AutoNotice(title=title, body=body, status=f"{title}. {body}")
    title = t("Automatic download didn't work")
    return AutoNotice(title=title, body=event.message, status=f"{title}: {event.message}")


class AutoNoticeThrottle:
    """Lets every event through except AutoError, which passes at most once per `interval_s`
    (a broken setup fails every run). `clock`: monotonic seconds (tests move it)."""

    def __init__(
        self,
        interval_s: float = AUTO_ERROR_INTERVAL_S,
        *,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._interval_s = interval_s
        self._clock = clock
        self._last_error: float | None = None

    def allow(self, event: AutoEvent) -> bool:
        if not isinstance(event, AutoError):
            return True
        now = self._clock()
        if self._last_error is not None and now - self._last_error < self._interval_s:
            return False
        self._last_error = now
        return True


class Mode(StrEnum):
    SERIES = "Series"
    MOVIES = "Movies"
    DOWNLOADS = "Downloads"  # the band's ⬇ button; the switch leads back
    FORGE = "MediaForge"  # the switch's last part: MediaForge's page
    LIBRARY = "Library"  # what is in your library (the switch shows it only while there is one)


# The switch's parts and their modes (the Downloads page lights none), and whose titles the band
# shows.
_PART_MODES = {
    SwitchPart.SERIES: Mode.SERIES,
    SwitchPart.MOVIES: Mode.MOVIES,
    SwitchPart.LIBRARY: Mode.LIBRARY,
    SwitchPart.FORGE: Mode.FORGE,
}
_MODE_SIDES = {
    Mode.SERIES: SpotlightSide.SERIES,
    Mode.MOVIES: SpotlightSide.MOVIES,
    Mode.LIBRARY: SpotlightSide.SERIES,
}
# The Series tabs' texts. CTkTabview names a tab by its text, so they key the views translated.
_CALENDAR, _DISCOVER, _TRACKED = N_("Calendar"), N_("Discover"), N_("Tracked")
TABS_ROW_PADDING = (6, 8)  # above and under the row under the band


def build_tabs_row(master: Any) -> ctk.CTkFrame:
    """The row under the band (its owner grids it, on the pages with something to put there): the
    Series tabs on the left (`show_tabs`) or MediaForge's buttons and status there, a page's
    controls in the middle and on the right."""
    row = ctk.CTkFrame(master, fg_color="transparent", corner_radius=0)
    row.grid_columnconfigure(1, weight=1)
    return row


def show_tabs(tabs: ctk.CTkFrame, shown: bool) -> None:
    """The Series tabs on the row's left (level with the band's poster), or hidden."""
    if shown:
        tabs.grid(row=0, column=0, sticky="w", padx=(15, 0))
    else:
        tabs.grid_remove()


class MainWindow(AsyncCTk, ctk.CTk):
    """Owns layout and navigation only; every page fetches its own data through services."""

    def __init__(
        self,
        services: Services,
        *,
        start_hidden: bool = False,
        show_requests: Callable[[], bool] | None = None,
        answer_show: Callable[[], None] = lambda: None,
        forge_mailbox: Mailbox | None = None,
        forge_request: ForgeRequest | None = None,
    ) -> None:
        """`show_requests` / `answer_show`: a second start's "show the window" and the answer
        to it (main.py's InstanceLock). `forge_mailbox`: where later starts hand MediaForge requests over (main.py's
        InstanceLock). `forge_request`: the one this start carries (the right-click menu, the
        "MediaForge" shortcut): the window starts hidden; a plain request shows it on MediaForge's
        page, a confirm request only its confirm window (D5: AirGrabber quits or stays in the
        tray when that closes, unless the window was shown meanwhile)."""
        theme.apply_appearance(services.settings.current.theme_mode)
        super().__init__(fg_color=theme.BG)
        self._services = services
        # The name button's menu and its dialogs (add, rename or recolour, remove a person).
        self._people = PeopleActions(self, services.profiles)
        self._mode: Mode | None = None
        # MediaForge's dock on every page, once Forge has started (`_on_forge_ready`).
        self._run_dock: RunDock | None = None
        self._run_progress: RunProgress | None = None
        self._unsubscribe_run: Callable[[], None] = lambda: None
        self._library_checked_text = ""  # the Library page's "From Plex · checked …" (the footer)
        self._idle_status = ""
        self._status_job: str | None = None
        self._settings_dialog: SettingsDialog | None = None
        self._get_started: GetStartedDialog | None = None  # "Let's get started"
        self._results_window: SearchResultsWindow | None = None
        self._update_info: UpdateInfo | None = None
        self._update_task: asyncio.Task[None] | None = None
        self.restart_requested = False  # read by main.py once the window has closed
        # One-click downloads: their state per title, shared by every card that shows it.
        # The Download buttons' hover tip says what a download looks for (Settings → Quality).
        self._download_states = DownloadStates(settings=lambda: services.settings.current)
        # They run in the app's download queue (no window owns them); the link shows its
        # states on the buttons ("Queued", working, the outcome) and reports the outcomes.
        self._queue_link = QueueLink(
            services.download_queue,
            self._download_states,
            report=lambda text: self._report(text, _DOWNLOAD_STATUS_MS),
        )
        self._download_tasks: set[asyncio.Task[None]] = set()
        self._episode_actions: DownloadActions[CalendarEntry] = DownloadActions(
            download=self._download_episode,
            choose=self._search_episode,
            states=self._download_states,
            download_all=self._download_episodes,  # calendar stacks, the show window's seasons
            download_season=self._download_season,  # the show window's "⬇ Whole season"
        )
        self._movie_actions: DownloadActions[Movie] = DownloadActions(
            download=self._download_movie,
            choose=self._grab_movie,
            states=self._download_states,
        )
        # "Download missing" (with Plex): its run state per show, shared by every button that
        # shows it.
        self._missing_runs = MissingRuns()
        self._missing_actions = MissingActions(
            download=self._download_missing, runs=self._missing_runs
        )
        # What the info windows' releases panels work with ("☰ Choose…" shows them there).
        releases = PanelServices(
            search=services.search,
            downloads=services.downloads,
            library=services.library,
            discovery=services.discovery,
            settings=services.settings,
            status=self.set_status,
        )
        # ▶ Play's player (one for the app): AirGrabber's own window, Plex kept in sync; it
        # says on the status bar how a play went. Closed on quitting (`_quit_gate`).
        self.player = MediaPlayerHost(
            services.playback,
            services.plex,
            services.settings,
            forge_subtitles(services.forge),
            places=services.local_places,
            folders=services.folder_playing,  # the folder library's places, per person
            person=lambda: services.profiles.current_id,
            playing=services.playing_now,  # "Move to …" leaves a playing file be
        )
        self.player.on_status = lambda text: self._report(text, _PLAY_STATUS_MS)
        self.player.on_idle = self._on_player_idle
        # The show details windows (one per show), opened from the show cards and from every
        # episode's "☰ Choose…" (on its releases).
        self._show_windows = ShowWindows(
            self,
            library=services.library,
            discovery=services.discovery,
            images=services.images,
            status=self.set_status,
            episode_actions=self._episode_actions,
            downloads_changed=services.downloads.subscribe,
            profile=lambda: services.profiles.current_id,  # a window is for the person then
            releases=releases,
            playback=services.playback,  # ▶ Play while the show is in Plex
            player=self.player,
        )
        # The film info windows (one per film), opened from the film cards and from every
        # film's "☰ Choose…" (on its releases).
        self._movie_windows = MovieWindows(
            self,
            images=services.images,
            discovery=services.discovery,
            watchlist=services.watchlist,
            actions=self._movie_actions,
            releases=releases,
            in_plex=self._film_in_plex,
            plex_changed=services.library.subscribe,  # a Plex check that changed something
            playback=services.playback,  # ▶ Play while the film is in Plex
            player=self.player,
            status=self.set_status,
        )

        self.title(t("{app} — Track your shows. Grab your movies.", app=APP_NAME))
        set_window_icon(self)
        self._place(*WINDOW_SIZE)  # and its smallest size, by its screen
        self.grid_columnconfigure(0, weight=1)
        self.grid_rowconfigure(2, weight=1)  # the page

        self._build_header()
        self._build_pages()
        self._build_status_bar()
        self._bind_shortcuts()
        install_edit_menus(self)  # right-click Cut / Copy / Paste in every text field
        install_window_release(self)  # a closed window doesn't stay in customtkinter's tables
        self._whats_new_binding: str | None = None  # waiting for the window to open (tray start)

        on_task_error(self._report_task_error)
        self._settings_seen = services.settings.current
        self._unsubscribe_settings = services.settings.subscribe(self._on_settings_changed)
        # The marks of what you have say Plex or "your library" by the library's source.
        library_words.follow(services.settings)
        self._unsubscribe_library = services.library.subscribe(self._on_library_changed)
        # A grab changes what is still missing (with a library).
        self._unsubscribe_downloads = services.downloads.subscribe_grabs(self._on_grab)
        # The footer's loader while Plex is being read.
        self._unsubscribe_plex = services.plex.subscribe(self._show_plex_sync)
        # The folder library switched on or off, or a check done: the Library part and the
        # page's "Couldn't recognise" follow it.
        self._unsubscribe_folder_library = services.folder_library.subscribe(
            self._on_folder_library_changed
        )
        # The tray menu's line of downloads in progress.
        self._unsubscribe_tray = services.download_status.subscribe(self._tray_downloads_changed)
        self._gaps_window: GapsWindow | None = None  # My shows ⋯ → Find gaps in Plex…
        # Downloads that stopped moving: swapped for the next best release.
        self._stuck = services.stuck_watch  # the download journey reads it too
        self._unsubscribe_stuck = services.download_status.subscribe(self._swap_stuck)
        # A magnet's download that held a program, removed by the magnet guard: told, and
        # downloaded again without that release.
        self._unsubscribe_caught = services.program_guard.subscribe(self._on_program_caught)
        # Windows' Smart App Control refusing the video tools (app/services/media_tools.py):
        # the status bar says so once; nothing starts them again this run.
        self._unsubscribe_blocked = services.media_tools.when_blocked(
            lambda: self._report(t(BLOCKED_TEXT), _BLOCKED_STATUS_MS)
        )
        # Reports sent to the developer arrived (the developer's PC only): said, with the folder.
        services.report_drop.when_received(self._on_reports_received)
        # The automatic downloads: a tray notification (or the status bar) per event.
        self._auto_throttle = AutoNoticeThrottle()
        self._unsubscribe_auto = services.auto_download.subscribe(self._on_auto_event)
        # Someone asks to download or follow ("Ask first"): the tray and the status bar say so.
        services.notices.subscribe(self._on_notice)
        # A loaded backup changed the library and the watchlist: reload the pages.
        self._unsubscribe_backup = services.backup.subscribe(self._on_library_changed)
        # People added, renamed or removed (the name button), or another person selected.
        self._unsubscribe_profiles = services.profiles.subscribe(self._on_profiles_changed)

        # MediaForge (Forge inside AirGrabber): its page, its confirm windows and the requests
        # later starts hand over (app/forge/ui/host.py, app/ui/forge_link.py). Forge itself
        # starts _FORGE_START_DELAY_S after the window, or when something needs it first.
        self._forge = ForgeHost(
            self,
            services.forge,
            page_master=self._forge_holder,
            tabs_row=self._tabs_row,
            show_page=self._show_forge_page,
            show_settings=self._open_settings,
            restart=self.restart,
        )
        self._forge.on_needs = self._on_forge_needs
        self._forge.notify = self._on_forge_notice
        self._forge.on_closed = self._on_forge_closed
        self._forge.on_view = self._on_forge_view
        self._forge.on_message = lambda text: self._report(text, _FORGE_STATUS_MS)
        # The old MediaForge (F-27): the import result's "Remove the old MediaForge"; what a
        # removal came to (from there or from Settings) shows in the status bar.
        from app.forge.old_install import remover_for

        self._old_remover = remover_for(services.forge)
        self._forge.on_remove_old = self._remove_old_mediaforge
        self._unsubscribe_old_remover = self._old_remover.subscribe(self._on_old_removal)
        self._started_for_forge = forge_request is not None and not forge_request.play
        # A file from Explorer's "Open with" (main.py --play): the window stays hidden, the
        # player shows; AirGrabber leaves again when it closes (`_on_player_idle`).
        self._started_for_play = forge_request is not None and forge_request.play
        self._forge_pump = RequestPump(forge_mailbox, self._take_request, start_request=forge_request)
        # The right-click menu is rewritten at every Forge start (presets, language, this copy).
        services.forge.when_ready(self._on_forge_ready)
        # Quit and restart first wait for a Forge run to finish its file, then close the player
        # (its last report to Plex, before main.py cancels the tasks) and Forge.
        self._quit_gate = QuitGate(
            self._forge,
            close_player=self.player.aclose,
            close_forge=services.forge.aclose,
            finish=self._destroy_for_good,
            on_asked=self._forge_pump.stop,  # what arrives from now on waits in the folder
            on_leaving=self._leaving,
        )

        # "Install AirGrabber again" (Settings › Updates & backup) quits through the window.
        services.reinstall.attach_window(self.quit_app)
        # Closing the window keeps AirGrabber running in the tray; main.py stops the icon at exit.
        self.tray = TrayHost(
            self,
            settings=services.settings,
            on_check_now=self._check_now,
            show_requests=show_requests,  # a second start of AirGrabber asks for the window
            answer_show=answer_show,
            closing=lambda: self._quit_gate.asked,
            on_open_forge=self.open_forge,
            on_quit=self.quit_app,
            on_reopen=self._go_home,  # back from the tray: Series › Calendar
            on_pause=self._pause_auto,
            on_resume=self._resume_auto,
        )
        self._tray_today = ""
        self._tray_downloads = ""
        self.protocol("WM_DELETE_WINDOW", self._close_window)
        self._full_size_at_start = not (
            start_hidden or self._started_for_forge or self._started_for_play
        )
        if not self._full_size_at_start:
            # main.py --tray: only the tray icon shows; a start for Forge: what its request shows;
            # a start for a file to play: only the player.
            self.withdraw()
        else:
            # Always full-size (the owner's wish, 2026-11-15); `_place`'s size is what Windows'
            # Restore button gives. CTk's first showing drops this; `_start` asks again.
            self.state("zoomed")

    def _full_size_once_shown(self) -> None:
        """CTk's first showing (the deiconify in async_mainloop) drops the zoom asked for in
        __init__, so the window came up at `_place`'s size: full-size again, now that it shows."""
        if self._full_size_at_start and self.state() == "normal":
            self.state("zoomed")

    def async_mainloop(self, event_loop: asyncio.AbstractEventLoop | None = None) -> None:
        loop = event_loop or asyncio.new_event_loop()
        # Not after_idle(): CTk pumps Tk events (update()) before the asyncio loop is running,
        # and nothing may spawn coroutines until it is.
        loop.call_soon(self._start)
        super().async_mainloop(event_loop=loop)

    def destroy(self) -> None:
        self._services.reinstall.attach_window(None)
        self._suggestions.destroy()
        self._show_windows.close()
        self._movie_windows.close()
        if self._results_window is not None and self._results_window.winfo_exists():
            self._results_window.destroy()
        self._results_window = None
        for task in list(self._download_tasks):
            task.cancel()
        self._queue_link.close()
        self._unsubscribe_settings()
        library_words.follow(None)
        self._unsubscribe_library()
        self._unsubscribe_downloads()
        self._unsubscribe_plex()
        self._unsubscribe_folder_library()
        self._unsubscribe_tray()
        self._unsubscribe_stuck()
        self._unsubscribe_caught()
        self._unsubscribe_blocked()
        self._unsubscribe_auto()
        self._unsubscribe_backup()
        self._unsubscribe_profiles()
        self._unsubscribe_old_remover()
        self._unsubscribe_run()
        self._unsubscribe_phone()
        # async-tkinter-loop keeps draining Tk events after destroy(); cancel CTk's pending timers
        # (DPI checks, redraws) so they don't fire into a dead interpreter.
        for job in self.tk.splitlist(self.tk.call("after", "info")):
            self.after_cancel(job)
        super().destroy()

    # -- layout ------------------------------------------------------------------------------

    def _place(self, width: int, height: int) -> None:
        """Centre a `width`×`height` (unscaled) window on the primary screen's work area, and
        keep its smallest size within that area (`window_minimum`).

        CTk multiplies width/height (and a minsize) by the DPI factor but not x/y, and on
        Windows winfo_screenwidth() reports unscaled units — so measure the work area (physical
        px), else wm_maxsize() (physical px too).
        """
        scaling = float(ctk.ScalingTracker.get_window_scaling(self))
        area = self._screen_area()
        width, height, x, y = window_place(area, scaling, width, height)
        self.geometry(f"{width}x{height}+{x}+{y}")
        self.minsize(*window_minimum(area, scaling))

    def _screen_area(self) -> ScreenArea:
        """The work area of the primary screen (whose top-left is 0, 0), where the window
        opens; off Windows its size from wm_maxsize()."""
        area = work_area(0, 0)
        if area is None:
            screen_w, screen_h = self.wm_maxsize()
            area = (0, 0, int(screen_w), int(screen_h))
        return area

    def _build_header(self) -> None:
        """The spotlight band across the top, edge to edge (app/ui/spotlight_band.py)."""
        services = self._services
        self._band = SpotlightBand(
            self,
            spotlight=services.spotlight,
            downloads=services.download_status,
            images=services.images,
            motion=services.settings.current.spotlight_motion,
            shown=services.settings.current.spotlight_shown,
            on_downloads=lambda: self._select_mode(Mode.DOWNLOADS),
            on_history=self._toggle_forge_history,  # 🕘, on MediaForge's page
            on_settings=self._open_settings,
            on_search=self._on_search,
            on_open=self._open_spotlight,
            report=self._report,
            profile=lambda: services.profiles.current_id,  # the Series side's episodes
            on_person=self._open_people_menu,  # the name button
            on_phone=self._open_phone,  # 📱 beside it: what's on your phone
            on_home=self._go_home,  # the logo and "AirGrabber": Series › Calendar
            on_part=self._part_clicked,  # the main menu: Series, Movies, MediaForge
        )
        self._band.grid(row=0, column=0, sticky="ew")
        self._show_person()
        self._phone_window: PhoneContentsWindow | None = None
        self._show_phone_button()
        self._unsubscribe_phone = services.phone.subscribe(self._show_phone_button)
        self._tabs_row = build_tabs_row(self)
        self._tabs_row.grid(row=1, column=0, sticky="ew", pady=TABS_ROW_PADDING)
        self._search = self._band.entry
        self._suggestions = SearchSuggestions(
            self._search,
            root=self,
            library=services.library,
            discovery=services.discovery,
            on_open=self._open_search_results,
            profile=lambda: services.profiles.current_id,
            recent=lambda: services.settings.current.recent_searches,
            on_clear_recent=lambda: spawn(
                services.settings.update(recent_searches=()), name="clear-recent-searches"
            ),
        )

    def _build_pages(self) -> None:
        library, settings = self._services.library, self._services.settings
        images, discovery = self._services.images, self._services.discovery
        # Quiet tabs on the row under the band (left-aligned, the chosen one underlined; level with
        # the band's poster).
        self._series_tabs = Tabview(
            self, look="underline", row_master=self._tabs_row, command=self._on_tab_changed
        )
        tabs = self._series_tabs
        self._series_views: dict[str, BaseView] = {
            t(_CALENDAR): CalendarView(
                tabs.add(t(_CALENDAR)),
                library=library,
                settings=settings,
                images=images,
                status=self.set_status,
                episode_actions=self._episode_actions,
                card_scale=self._card_scale,
                on_open_show=self._show_windows.open_show,
                on_pick_shows=self.open_get_started,  # the empty calendar's box
                controls_master=self._tabs_row,  # its dates and buttons, beside the tabs
            ),
            t(_DISCOVER): DiscoverView(
                tabs.add(t(_DISCOVER)),
                discovery=discovery,
                images=images,
                status=self.set_status,
                settings=settings,
                on_open_settings=self._open_settings,
                on_open_show=self._show_windows.open_discover,
                card_scale=self._card_scale,
            ),
            t(_TRACKED): TrackedView(
                tabs.add(t(_TRACKED)),
                library=library,
                settings=settings,
                airdates=self._services.airdates,
                images=images,
                status=self.set_status,
                on_open_show=self._show_windows.open_show,
                missing_actions=self._missing_actions,
                on_find_gaps=self._find_gaps,
                sonarr=self._services.sonarr.import_lines,
                card_scale=self._card_scale,
                on_pick_shows=self.open_get_started,  # "+ Pick shows…"
            ),
        }
        for view in self._series_views.values():
            view.pack(fill="both", expand=True)

        self._movie_view = MovieView(
            self,
            discovery=discovery,
            images=images,
            status=self.set_status,
            settings=settings,
            on_open_settings=self._open_settings,
            movie_actions=self._movie_actions,
            watchlist=self._services.watchlist,
            card_scale=self._card_scale,
            on_open_movie=self._movie_windows.open_movie,
        )
        self._downloads_view = DownloadsView(
            self,
            downloads=self._services.download_status,
            settings=settings,
            images=images,
            discovery=discovery,
            on_open_show=self._show_windows.open_show,
            on_open_film=self._movie_windows.open_movie_id,
            actions=PageActions(again=self._download_entry_again, choose=self._choose_given_up),
            queue=self._services.download_queue,  # its waiting downloads at the top
            given_up=self._services.given_up,  # "Couldn't find automatically" at the bottom
        )
        # What is in your library: Plex, or your own folders (the switch's Library part, only
        # while there is one).
        self._library_view = LibraryView(
            self,
            service=self._services.plex_library,
            posters=self._services.plex_posters,
            settings=settings,
            status=self.set_status,
            on_open_show=self._open_plex_show,
            on_open_film=self._open_plex_film,
            on_upgrade_film=self._upgrade_plex_film,
            card_scale=self._card_scale,
            on_checked=self._show_library_checked,
            # Continue watching above the tabs, and ▶ Play on its cards and on hover.
            continue_watching=self._services.plex_library.continue_watching,
            continue_actions=self._services.plex_library,  # its cards' ⋯ menu
            # A film Plex got wrong: "Fix match", picked from TMDB's film search.
            fix_match=self._services.plex_library.fix_match,
            search_films=lambda words: self._services.discovery.search_movies(words, limit=8),
            play=Play(self._services.playback, self.player, self.set_status),
            # The folder library's files it couldn't recognise, and "Tidy up in MediaForge".
            unrecognised=self._unrecognised_files,
            on_tidy=self._tidy_up,
            # The folders it couldn't read, in the Settings box's words.
            reach=self._folder_reach_lines,
            # The header's round ↻ ("Check now"): Plex and / or the folders read again now.
            resync=self._resync_library,
            # The Downloaded shelf opened: the folders read again soon.
            read_downloaded=self._read_downloaded,
        )
        # A video stopped (or was marked watched) in the player: Plex's row changes.
        self.player.on_stopped = self._on_player_stopped
        # A Continue watching card marked watched or taken off, here or from a device: the same.
        self._services.plex_library.on_continue_change(self._on_player_stopped)
        # Plex's cards changed on their own (late film looks, Plex checked after a Fix match).
        self._services.plex_library.on_page_change(self._on_library_page_changed)
        # MediaForge's page goes in here at its first visit (ForgeHost.open).
        self._forge_holder = ctk.CTkFrame(self, fg_color="transparent", corner_radius=0)

    async def _resync_library(self) -> None:
        """The Library page's "↻ Check now": the library's sources read again now, Plex's and
        the folders' together when both are on. A failure is the button's once both ended."""
        settings = self._services.settings.current
        checks: list[Awaitable[object]] = []
        if plex_connected(settings):
            checks.append(self._services.plex.check(again=True))
        if folders_on(settings):
            checks.append(self._services.folder_library.check())
        for outcome in await asyncio.gather(*checks, return_exceptions=True):
            if isinstance(outcome, BaseException):
                raise outcome

    def _read_downloaded(self) -> None:
        """The Library page's Downloaded shelf was opened: the folders read again soon (cheap:
        unchanged files aren't read again), so a file moved by hand leaves it quickly."""
        self._services.folder_library.check_soon()

    def _card_scale(self) -> CardScale:
        """The cards' size as Settings has it now; the pages read it at every load."""
        return CardScale.of(self._services.settings.current.card_size)

    def _build_status_bar(self) -> None:
        bar = ctk.CTkFrame(self, fg_color="transparent")
        # Row 3, between the page and this bar, is MediaForge's dock while it runs (`_show_run_dock`).
        bar.grid(row=4, column=0, sticky="ew", padx=15, pady=(0, 6))
        bar.grid_columnconfigure(0, weight=1)
        line = ctk.CTkFrame(bar, fg_color="transparent")  # the message and its action
        line.grid(row=0, column=0)
        self._status = ctk.CTkLabel(line, text="", font=theme.font(12), text_color=theme.TEXT_MUTED)
        self._status.pack(side="left")
        # A message's action ("Show", `set_status(action=)`), while that message shows.
        self._status_action = ctk.CTkButton(
            line,
            text="",
            width=0,
            height=22,
            corner_radius=6,
            font=theme.font(12, bold=True),
            fg_color="transparent",
            hover_color=theme.HOVER,
            text_color=theme.BUTTON_TEXT,
            border_width=1,
            border_color=theme.EDGE,
        )
        self._version_label = ctk.CTkLabel(
            bar, text=f"v{__version__}", font=theme.font(11), text_color=theme.EDGE
        )
        self._version_label.grid(row=0, column=3, sticky="e")
        # The Library page's "From Plex · checked 08:53", here while that page shows.
        self._library_checked = ctk.CTkLabel(
            bar, text=self._library_checked_text, font=theme.font(12), text_color=theme.TEXT_MUTED
        )
        self._library_checked.grid(row=0, column=1, sticky="e", padx=(0, 14))
        self._library_checked.grid_remove()
        self._plex_loader = SyncLoader(bar, t(PLEX_SYNC_TEXT))
        self._plex_loader.grid(row=0, column=2, sticky="e", padx=(0, 12))
        self._plex_loader.grid_remove()
        self._version_tip = add_tooltip(self._version_label, "")  # the update badge's

    def _on_library_page_changed(self) -> None:
        """Plex's film cards changed (PlexLibraryService.on_page_change): the Library page is
        read again, quietly, while it shows; else at its next showing."""
        self._library_view.invalidate()
        if self._mode is Mode.LIBRARY:
            self._library_view.refresh_quietly()

    def _on_player_stopped(self) -> None:
        """Plex took a stopped video: the Library page's Continue watching read again while it
        is on screen (else it is read when the page shows)."""
        if self._mode is Mode.LIBRARY:
            self._library_view.refresh_continue()

    def _show_library_checked(self, text: str | None = None) -> None:
        """The footer's "From Plex · checked …": its words (`text`, from the Library page's
        loads), shown only while that page is on screen."""
        if text is not None:
            self._library_checked_text = text
        label = getattr(self, "_library_checked", None)
        if label is None:  # the status bar isn't built yet: it starts with the words
            return
        label.configure(text=self._library_checked_text)
        if self._mode is Mode.LIBRARY and self._library_checked_text:
            label.grid()
        else:
            label.grid_remove()

    def _pause_auto(self, hours: int | None) -> None:
        """The tray menu: no automatic download starts for `hours` (None: until tomorrow)."""
        until = pause_until(datetime.now(UTC), hours)
        spawn(self._services.settings.update(auto_paused_until=until), name="pause-auto")

    def _resume_auto(self) -> None:
        spawn(self._services.settings.update(auto_paused_until=None), name="resume-auto")

    def _show_tray_lines(self) -> None:
        until = self._services.settings.current.auto_paused_until
        resume = resume_text(until) if until is not None and until > datetime.now(UTC) else ""
        lines = tuple(line for line in (self._tray_today, self._tray_downloads) if line)
        self.tray.set_lines(lines, resume)

    def _swap_stuck(self, overview: DownloadsOverview) -> None:
        hours = self._services.settings.current.stuck_swap_hours
        for entry in self._stuck.stuck(overview, hours):
            spawn(self._swap(entry), name="swap-stuck")

    async def _swap(self, entry: DownloadEntry) -> None:
        """A download that stopped moving: out of the torrent program, then the next best
        release (the ones fetched for it before left out)."""
        if await self._services.downloads.tried_enough(entry.record):
            self._stuck.gave_up(entry)
            log.info("A stuck download (grab %s) isn't swapped again: tried enough", entry.record.id)
            await say(
                lambda one: self._services.notice_ids.post_entry("stuck_given_up", one), entry, log
            )
            self._report(t(STUCK_GAVE_UP_TEXT, title=entry.title), _DOWNLOAD_STATUS_MS)
            return
        avoid = await self._services.downloads.avoided(entry.record)
        problem = await self._services.download_status.remove(entry)
        if problem:
            self._stuck.kept(entry)
            log.info("A stuck download (grab %s) couldn't be removed", entry.record.id)
            return
        self._stuck.removed(entry)
        log.info("Swapping a stuck download (grab %s)", entry.record.id)
        self._report(t(STUCK_SWAP_TEXT, title=entry.title), _DOWNLOAD_STATUS_MS)
        self._download_entry_again(entry, True, avoid=avoid)

    def _on_reports_received(self, count: int, folder: Path) -> None:
        """Reports from friends arrived (app/services/report_drop.py): the status bar with "Open
        the folder", and a tray notification."""
        text = tn(REPORT_ARRIVED, REPORTS_ARRIVED, count)
        try:
            self.set_status(
                text,
                clear_after_ms=_REPORT_STATUS_MS,
                action=(t("Open the folder"), lambda: _open_folder(folder)),
            )
        except tk.TclError:
            return  # the window is going
        if self.tray.running:
            self.tray.notify(APP_NAME, text)

    def _on_program_caught(self, caught: CaughtProgram) -> None:
        """A magnet's download held a program and was removed from the torrent program (app/
        services/program_guard.py): a tray notification and the status bar say so, and it is
        downloaded again, the releases fetched for it before left out (as `_swap`)."""
        notice = caught_notice(caught)
        if self.tray.running:
            self.tray.notify(notice.title, notice.body)
        self._report(notice.status, _CAUGHT_STATUS_MS)
        if caught.entry is not None:
            self._download_entry_again(caught.entry, True, avoid=caught.avoid)

    def _tray_downloads_changed(self, overview: DownloadsOverview) -> None:
        self._tray_downloads = downloads_line(overview)
        self._show_tray_lines()

    async def _keep_tray_today(self) -> None:
        """Today's episodes in the tray menu: at the start, after a library change and every
        TRAY_TODAY_S (the date turns)."""
        while True:
            today = date.today()
            try:
                entries = await self._services.library.calendar(
                    today, today, profile_id=self._services.profiles.current_id
                )
            except Exception:
                log.debug("Today's episodes for the tray menu failed", exc_info=True)
            else:
                self._tray_today = today_line(entries)
                self._show_tray_lines()
            await asyncio.sleep(TRAY_TODAY_S)

    def _show_plex_sync(self) -> None:
        self._plex_loader.set_busy(self._services.plex.checking)
        self._show_library_part()

    def _show_library_part(self) -> None:
        """The switch's Library part only while there is a library (Plex, or your own folders
        switched on); leaving its page when it goes."""
        shown = self._services.plex_library.available
        self._band.set_library_shown(shown)
        if not shown and self._mode is Mode.LIBRARY:
            self._go_home()

    def _on_folder_library_changed(self) -> None:
        """The folder library's status changed (switched on or off, a check done, Plex
        connected or disconnected): the Library part, and the page's "Couldn't recognise"."""
        self._show_library_part()
        self._library_view.refresh_unrecognised()

    def _unrecognised_files(self) -> tuple[str, ...]:
        """The files the folder library couldn't recognise (none while it isn't the library)."""
        status = self._services.folder_library.status
        return status.unrecognised if status.on else ()

    def _folder_reach_lines(self) -> list[str]:
        """The folder library's lines on folders its last check couldn't read ("Can't reach …",
        "Reading … takes a while"; none while it isn't the library)."""
        status = self._services.folder_library.status
        return library_words.reach_lines(status) if status.on else []

    def _tidy_up(self, paths: Sequence[str]) -> None:
        """The Library page's "Tidy up in MediaForge": the files go to MediaForge's queue and its
        page shows, as an Explorer drop does (nothing is moved or renamed here)."""
        self._forge.handle(ForgeRequest(paths=tuple(paths)))

    async def _open_plex_show(self, title: PlexTitle) -> bool:
        """A Library show card: its window (looked up on TVmaze when AirGrabber didn't know it),
        with "Send to phone" while there is a phone to send to."""
        show = await self._services.plex_library.show(title)
        if show is None or not self.winfo_exists():
            return False
        self._show_windows.open_show(show, send=self._phone_send(title))
        return True

    def _phone_send(self, title: PlexTitle) -> SendToPhone | None:
        """A Library title's window's "Send to phone", opening over that window (None: no phone
        to send to now)."""
        if not self._can_send_to_phone():
            return None
        return lambda window: self._send_to_phone(title, over=window)

    def _show_phone_button(self) -> None:
        """📱 beside the name button while there is a phone to look at (connected, with a
        library: Plex or the folders)."""
        phone = self._services.phone
        self._band.set_phone(phone.available and phone.has_library and bool(phone.phones()))

    def _open_phone(self) -> None:
        """📱: the phone's list of what's on it; with several phones a menu first, the selected
        person's phones on top."""
        phone = self._services.phone
        current = self._services.profiles.current_id
        phones = sorted(phone.phones(), key=lambda one: one.profile_id != current)
        if len(phones) == 1:
            self._open_phone_contents(phones[0])
            return
        names = {person.id: person_name(person) for person in phone.people}
        entries = [
            (
                f"{one.name} ({names[one.profile_id]})" if one.profile_id in names else one.name,
                partial(self._open_phone_contents, one),
            )
            for one in phones
        ]
        box = self._band.phone_box()
        if entries and box is not None:
            popup_menu(self._band, entries, under=box)

    def _open_phone_contents(self, phone: PairedPhone) -> None:
        """One phone's list at a time."""
        window, self._phone_window = self._phone_window, None
        if window is not None and window.winfo_exists():
            window.close()
        self._phone_window = PhoneContentsWindow(
            self, phone=phone, sends=self._services.phone_sends
        )

    def _can_send_to_phone(self) -> bool:
        """A Library title's window gets "Send to phone" while the phone connection has a phone
        to send to, with either library (Plex, or your folders: the phone copies those from
        this PC)."""
        phone = self._services.phone
        if library_source(self._services.settings.current) is None:
            return False
        return phone.available and bool(phone.phones())

    def _send_to_phone(self, title: PlexTitle, *, over: tk.Misc | None = None) -> None:
        """A Library title's window's "Send to phone": the Send to phone window
        (app/ui/send_to_phone.py) over `over` (that window; None: this one). The phone gone
        meanwhile (disconnected, switched off): the status bar says so. In the one list a
        title in both is looked up in both first."""
        phone = self._services.phone
        if not phone.available or not phone.phones():
            self.set_status(t(NO_PHONE_TEXT), clear_after_ms=6000)
            return
        if self._services.plex_library.merged:
            spawn(self._send_from_both(title, over), name="send-to-phone-both")
            return
        self._open_send_dialog(title, None, over)

    async def _send_from_both(self, title: PlexTitle, over: tk.Misc | None) -> None:
        both = in_both(
            title,
            await self._services.plex_library.pairs(),
            await self._services.plex.titles(),
            await self._services.folder_playing.titles(),
        )
        if self.winfo_exists() and (over is None or over.winfo_exists()):
            self._open_send_dialog(title, both, over)

    def _open_send_dialog(
        self, title: PlexTitle, both: InBoth | None, over: tk.Misc | None
    ) -> None:
        phone = self._services.phone
        if not phone.available or not phone.phones():  # gone while both were looked up
            self.set_status(t(NO_PHONE_TEXT), clear_after_ms=6000)
            return
        SendToPhoneDialog(
            over.winfo_toplevel() if over is not None else self,
            title=title,
            phones=phone.phones(),
            people=phone.people,
            current_person=self._services.profiles.current_id,
            sends=self._services.phone_sends,
            episodes=episodes_reader(
                self._services.plex.episodes,
                self._services.folder_playing.show_videos,
                lambda: self._services.profiles.current_id,
            ),
            on_sent=lambda text: self.set_status(text, clear_after_ms=6000),
            both=both,
        )

    def _upgrade_plex_film(self, title: PlexTitle) -> None:
        """A Library film's "⬆ Upgrade": its info window on its 1080p and 4K releases (with
        "Send to phone" too, as from its cover)."""
        if title.tmdb_id is not None:
            spawn(
                self._movie_windows.open_movie_id(
                    title.tmdb_id, releases=True, quality=UPGRADE_KEY,
                    send=self._phone_send(title),
                ),
                name="library-upgrade",
            )

    def _open_plex_film(self, title: PlexTitle) -> None:
        """A Library film card: its info window (TMDB; "Send to phone" in it while there is a
        phone to send to; for a film Plex got wrong, TMDB's best guess, `guess_tmdb_id`), else
        its IMDb page, else for a film Plex got wrong "Fix match in Plex…"."""
        film_id = title.tmdb_id if title.tmdb_id is not None else title.guess_tmdb_id
        if film_id is not None:
            spawn(
                self._movie_windows.open_movie_id(film_id, send=self._phone_send(title)),
                name="library-film",
            )
        elif title.imdb_id is not None:
            webbrowser.open(IMDB_TITLE_URL.format(title.imdb_id))
        elif title.needs_fix:
            self._library_view.fix_match(title)

    # -- navigation --------------------------------------------------------------------------

    def _start(self) -> None:
        self._full_size_once_shown()
        tk.Misc.bind(self, "<ButtonPress-1>", self._clicked_in_main, "+")
        self._show_library_part()
        self._go_home()
        spawn(self._show_library_summary(), name="library-summary")
        # The work every start runs, with a window or without (`main.py --server`): the
        # calendar's sync, the queue's restore, the automatic downloads (their events arrive in
        # _on_auto_event), Plex, the folders, the phone, the downloads' status, the magnet guard
        # (_on_program_caught), the posters, the video tools (app/services/background.py).
        # Not on a PC whose work moved to a server (Settings → Updates & backup): its window
        # stays for the player and Explorer's extras, the server does the rest.
        client_only = self._services.settings.current.client_only
        if not client_only:
            start_background(self._services, spawn, sync_progress=self._on_sync_progress)
        else:
            self._report(t(CLIENT_ONLY_TEXT), _CLIENT_ONLY_STATUS_MS)
        spawn(self._keep_tray_today(), name="tray-today")
        self._band.start()  # its titles, its pictures and their turning
        spawn(self._note_version(), name="version-notice")
        spawn(self._services.updates.register_install(), name="installed-apps-entry")
        # Explorer's "Open with" AirGrabber player, as Settings says (its name in this language).
        spawn(
            open_with.apply(self._services.settings.current.open_with_player), name="open-with"
        )
        spawn(self._check_for_update(), name="update-check")
        spawn(self._set_up_prowlarr(), name="prowlarr-setup")
        spawn(self._first_run(), name="first-run")
        self.tray.start()
        if not client_only:
            spawn(self._start_forge_later(), name="forge-start")
        self._attach_drops()
        spawn(self._forge_pump.run(), name="forge-requests")  # this start's own request first

    # -- MediaForge -----------------------------------------------------------------------------

    async def _start_forge_later(self) -> None:
        """Forge starts a while after the window (INTEGRATION.md 3.6), unless something
        needed it earlier (`start` is shared and idempotent)."""
        await asyncio.sleep(_FORGE_START_DELAY_S)
        await self._services.forge.start()

    def open_forge(self) -> None:
        """The tray's Open MediaForge: a plain request, this window shown on MediaForge's page."""
        self._forge.handle(ForgeRequest())

    def _attach_drops(self) -> None:
        """Explorer drops anywhere on this window (a light ctypes module; the loop runs)."""
        from app.forge.ui.file_drops import attach_file_drops

        attach_file_drops(self, self._on_drop)

    def _on_drop(self, paths: Sequence[Path]) -> None:
        """A drop from Explorer goes to MediaForge's queue and shows its page, as a plain request
        with those files does (with Forge not started yet they wait for the page)."""
        self._forge.handle(ForgeRequest(paths=tuple(str(path) for path in paths)))

    def _part_clicked(self, part: SwitchPart) -> None:
        """A click on the switch; MediaForge's part also goes back to the queue."""
        mode = _PART_MODES[part]
        self._select_mode(mode)
        if mode is Mode.FORGE:
            self._forge.show_queue()

    def _show_forge_page(self) -> None:
        """A plain request: this window shown, un-minimised and raised, on MediaForge's queue."""
        self.tray.show_window()
        self._part_clicked(SwitchPart.FORGE)

    def _toggle_forge_history(self) -> None:
        """🕘: History or the queue, on MediaForge's page."""
        self._forge.toggle_history()

    def _on_forge_view(self, history: bool) -> None:
        """MediaForge's page shows History or the queue: 🕘 lit or not."""
        if self._mode is Mode.FORGE:
            self._band.set_history_lit(history)

    def _on_forge_ready(self, forge: ForgeServices) -> None:
        """Forge has started: rewrite the Explorer right-click menu if it is on and starts this
        copy (app/forge/context_menu.py never takes another copy's menu over)."""
        from app.forge import context_menu

        spawn(context_menu.refresh_from(forge), name="forge-menu-refresh")
        spawn(self._old_mediaforge_notice(forge), name="forge-old-notice")
        self._follow_runs(forge.run_progress)

    def _follow_runs(self, progress: RunProgress) -> None:
        """MediaForge's dock on every page from now on (`_show_run_dock`)."""
        from app.forge.ui.run_dock import RunDock

        if self._run_dock is not None or not self.winfo_exists():
            return
        self._run_dock = RunDock(self, on_open=partial(self._part_clicked, SwitchPart.FORGE))
        self._run_progress = progress
        self._unsubscribe_run = progress.subscribe(lambda _state: self._show_run_dock())
        self._show_run_dock()

    def _show_run_dock(self) -> None:
        """While MediaForge runs: its dock, centred in a row of its own under the page on screen
        (the page that much shorter meanwhile), as under MediaForge's queue; on MediaForge's page
        only the page's own while that is its run."""
        dock, progress = self._run_dock, self._run_progress
        if dock is None or progress is None or not dock.winfo_exists():
            return
        from app.forge.core.run_progress import PAGE  # loaded with the dock already
        from app.forge.ui.run_dock import DOCK_PAD

        state = progress.state
        own_bar = self._mode is Mode.FORGE and progress.busy(PAGE)
        if not state.running or own_bar or self._mode is None:
            dock.grid_remove()
            return
        dock.set_state(state)
        dock.grid(row=3, column=0, pady=DOCK_PAD)

    async def _old_mediaforge_notice(self, forge: ForgeServices) -> None:
        """Once: an old MediaForge's data waits to be brought over (app/forge/old_install.py)."""
        from app.forge.old_install import startup_notice

        text = await startup_notice(forge)
        if text is not None:
            self._report(text, _OLD_FORGE_STATUS_MS)

    def _remove_old_mediaforge(self) -> None:
        """The import result's "Remove the old MediaForge": its own uninstaller asks the owner."""
        spawn(self._old_remover.remove(), name="forge-remove-old")

    def _on_old_removal(self, outcome: Outcome | None) -> None:
        """What removing the old MediaForge came to, in the status bar (None: it started)."""
        from app.forge.old_install import WAITING_TEXT, outcome_text

        if outcome is None:
            self._report(t(WAITING_TEXT), _OLD_FORGE_STATUS_MS)
        else:
            self._report(outcome_text(outcome), _OLD_FORGE_STATUS_MS)

    def _on_forge_needs(self, count: int) -> None:
        """How many files wait in the queue (ForgeHost's count): the badge on MediaForge's word
        in the switch and the tray's."""
        self._band.set_forge_count(count)
        self.tray.set_forge_count(count)

    def _on_forge_notice(self, title: str, text: str) -> None:
        """The renamer's notification, from the tray icon."""
        self.tray.notify(title, text)

    def _on_forge_closed(self) -> None:
        """A confirm window closed. D5: a start for Forge whose main window never showed leaves
        when the last one closes, unless it stays in the tray (`quits_after_forge`)."""
        if self._quit_gate.asked:
            return
        current = self._services.settings.current
        try:
            hidden = self.state() == "withdrawn"
        except tk.TclError:
            return  # the window is gone already
        if quits_after_forge(
            started_for_forge=self._started_for_forge,
            forge_windows_open=self._forge.windows_open,
            main_hidden=hidden,
            keep_in_tray=current.keep_in_tray,
            tray_running=self.tray.running,
        ):
            log.info("The MediaForge confirm window this start was for closed: quitting")
            self.quit_app()

    def _take_request(self, request: ForgeRequest) -> None:
        """A request a start handed over: a file to play to the player, the rest to Forge."""
        if request.play:
            if request.paths:
                self.player.play_file(request.paths[0])
            return
        self._forge.handle(request)

    def _on_player_idle(self) -> None:
        """No player window open any more. A start for a file to play whose main window never
        showed leaves now, unless it stays in the tray (D5's rule, as for MediaForge's confirm
        window)."""
        if self._quit_gate.asked:
            return
        current = self._services.settings.current
        try:
            hidden = self.state() == "withdrawn"
        except tk.TclError:
            return  # the window is gone already
        if quits_after_forge(
            started_for_forge=self._started_for_play,
            forge_windows_open=self._forge.windows_open,
            main_hidden=hidden,
            keep_in_tray=current.keep_in_tray,
            tray_running=self.tray.running,
        ):
            log.info("The player this start was for closed: quitting")
            self.quit_app()

    def _close_window(self) -> None:
        """The window's ✕: Settings open over it closes first (as its ✕), or it would hide with it
        and keep the grab, leaving MediaForge's confirm windows dead; then into the tray or quit.
        On every page alike: a run on MediaForge's page goes on in the tray, and quitting waits
        for it (`quit_app`)."""
        dialog, self._settings_dialog = self._settings_dialog, None
        if dialog is not None:
            dialog.close_now()
        self.tray.close_window()

    def quit_app(self) -> None:
        """Quit for good (the tray's Quit, closing the window without the tray): a Forge run
        first finishes its current file, then Forge closes (bounded), then the window goes and
        main.py shuts the rest down."""
        self._quit_gate.request()

    def _leaving(self) -> None:
        """Quitting starts now (MediaForge finished its file): the window goes, and AirGrabber
        ends within a minute whatever gets stuck on the way (`quit_watchdog`)."""
        quit_watchdog.arm()
        self.withdraw()

    def _destroy_for_good(self) -> None:
        """The last step of quitting. A window that fails to go is taken down at Tk's level, so
        the loop ends and main.py's shutdown runs (before, a half-destroyed window stayed:
        empty, and deaf to Quit)."""
        try:
            if not self.winfo_exists():
                return
        except tk.TclError:
            return  # gone already
        try:
            self.destroy()
        except Exception as exc:  # TclError ("can't delete Tcl command"), or a page's own error
            log.warning("The window didn't close cleanly (%s): ending it", type(exc).__name__)
            with contextlib.suppress(tk.TclError):
                self.tk.call("destroy", ".")

    def _check_now(self) -> None:
        """The tray's "Check for new episodes now": refresh the library, then auto-download."""

        async def check() -> None:
            await self._services.library.sync(progress=self._on_sync_progress)
            await self._services.auto_download.run_once()

        spawn(check(), name="check-now")

    def _on_notice(self, notice: Notice) -> None:
        """A notice the apps keep in the bell that the window says too: someone asks (the
        manager's devices get it as `request_created`), and a database found damaged while
        running (`database_damaged`: it is repaired at the next start)."""
        if notice.kind == "database_damaged":
            text = t(DAMAGED_WORDS)
            if self.tray.running:
                self.tray.notify(t(DATABASE_TITLE), text)
            self._report(text, _STORE_PYTHON_STATUS_MS)
            return
        if notice.kind != "request_created":
            return
        values = notice.values
        person, label, what = values.get("person"), values.get("label"), values.get("what")
        asked = asked_notice(
            person if isinstance(person, str) else None,
            label if isinstance(label, str) else "",
            what if isinstance(what, str) else "",
        )
        if self.tray.running:
            self.tray.notify(asked.title, asked.body)
        self._report(asked.status, _AUTO_STATUS_MS)

    def _on_auto_event(self, event: AutoEvent) -> None:
        """Tell the user what the automatic downloads did: a tray notification, plus the status
        bar for a download (an episode or a watchlist film) and for a give-up (with "Show": the
        Downloads page's "Couldn't find automatically"); only the status bar when there is no
        tray icon."""
        if not self._auto_throttle.allow(event):
            log.info("Automatic-download error not shown again within the hour")
            return
        notice = auto_notice(event)
        tray_running = self.tray.running
        if tray_running:
            self.tray.notify(notice.title, notice.body)
        if isinstance(event, (AutoGaveUp, AutoMovieGaveUp)):
            self._report_given_up(notice.status)
        elif not tray_running or isinstance(event, (AutoDownloaded, AutoMovieDownloaded)):
            self._report(notice.status, _AUTO_STATUS_MS)

    def _report_given_up(self, text: str) -> None:
        """A give-up's line in the status bar, with "Show"."""
        try:
            self.set_status(
                text, clear_after_ms=_GIVEN_UP_STATUS_MS, action=(t("Show"), self._show_given_up)
            )
        except tk.TclError:
            pass  # window already destroyed

    def _show_given_up(self) -> None:
        """The Downloads page at "Couldn't find automatically"."""
        self._select_mode(Mode.DOWNLOADS)
        self._downloads_view.show_given_up()

    def _choose_given_up(self, item: GivenUp) -> None:
        """"Couldn't find automatically"'s Choose…: the episode's or film's releases."""
        if item.episode is not None:
            self._search_episode(item.episode)
        elif item.movie is not None:
            self._grab_movie(item.movie)

    async def _film_in_plex(
        self, movie_id: int, imdb_id: str | None
    ) -> library_words.HaveSource | None:
        """Where a film is had, in Plex or in the folders, None when it isn't (its window's
        quiet ✓ and its tip)."""
        films = await self._services.library.plex_films()
        if not films.has(movie_id, imdb_id):
            return None
        return library_words.have_source(from_folders=films.only_in_folders(movie_id, imdb_id))

    def _select_mode(self, mode: Mode) -> None:
        if mode is self._mode:
            return
        leaving_forge = self._mode is Mode.FORGE
        self._mode = mode
        forge = mode is Mode.FORGE
        self._band.set_compact(forge)  # only the top row on MediaForge's page
        if not forge:
            self._band.select(_MODE_SIDES.get(mode))  # None: the Downloads page (⬇ lit)
        parts = {part_mode: part for part, part_mode in _PART_MODES.items()}
        self._band.select_part(parts.get(mode))  # None: no part lit
        tabs = self._series_tabs.tab_row
        if tabs is not None:
            show_tabs(tabs, mode is Mode.SERIES)
        if mode in (Mode.SERIES, Mode.FORGE):  # the others have nothing to put on it
            self._tabs_row.grid()
        else:
            self._tabs_row.grid_remove()
        self._show_calendar_controls()
        pages: dict[Mode, ctk.CTkFrame] = {
            Mode.SERIES: self._series_tabs,
            Mode.MOVIES: self._movie_view,
            Mode.DOWNLOADS: self._downloads_view,
            Mode.LIBRARY: self._library_view,
            Mode.FORGE: self._forge_holder,
        }
        for page_mode, page in pages.items():
            if page_mode is not mode:
                page.grid_remove()
        pages[mode].grid(row=2, column=0, sticky="nsew", padx=15, pady=(0, 5))
        self._show_library_checked()
        self._show_run_dock()  # on the page now on screen (or not, on MediaForge's)
        if leaving_forge:
            self._forge.close()
        if forge:
            self._forge.show()  # the first visit builds it
        view = self._visible_view()
        if view is not None:
            view.refresh_if_stale()

    def _go_home(self) -> None:
        """The start page, Series › Calendar: at start and when a plain Open brings the window
        back from the tray (TrayHost.open_window), and a click on the band's logo. A window
        shown for a purpose (Settings, an update, a notification) keeps its page."""
        self._select_mode(Mode.SERIES)
        calendar = t(_CALENDAR)
        if self._series_tabs.get() != calendar:
            self._series_tabs.set(calendar)  # CTk's set() doesn't run the tab command
            self._on_tab_changed()

    def _show_calendar_controls(self) -> None:
        """The calendar's dates and buttons, on the row under the band while it shows."""
        shown = self._mode is Mode.SERIES and self._series_tabs.get() == t(_CALENDAR)
        calendar = self._series_views[t(_CALENDAR)]
        assert isinstance(calendar, CalendarView)
        calendar.show_controls(shown)

    def _on_tab_changed(self) -> None:
        self._show_calendar_controls()
        view = self._visible_view()
        if view is not None:
            view.refresh_if_stale()

    # -- people --------------------------------------------------------------------------------

    def _show_person(self) -> None:
        """The selected person on the band's name button."""
        person = self._services.profiles.current
        self._band.set_person(
            person_name(person), person_initial(person), theme.person_colour(person.colour)
        )

    def _open_people_menu(self) -> None:
        """The name button: the people menu under it."""
        box = self._band.person_box()
        if box is not None:
            self._people.open_menu(self._band, box)

    def _on_profiles_changed(self, change: ProfileChange) -> None:
        """Someone was added, renamed or removed: the name button. Another person selected:
        the info windows and the search results close (see the module docstring), the pages
        and the band reload, and the status bar says whose list shows now."""
        try:
            self._show_person()
        except tk.TclError:
            return  # closing
        if change is not ProfileChange.SWITCHED:
            return
        self._show_windows.close_windows()
        self._movie_windows.close_windows()
        if self._results_window is not None and self._results_window.winfo_exists():
            self._results_window.destroy()
        self._results_window = None
        self._suggestions.hide()
        self._reload_pages()
        spawn(self._show_library_summary(), name="library-summary")
        self._report(switched_text(self._services.profiles.current), _SWITCHED_STATUS_MS)

    def _open_spotlight(self, item: SpotlightItem) -> None:
        """A click on the band's title: its info window (a followed show's, a TMDB show's
        through its TVMaze counterpart, a film's)."""
        if item.show is not None:
            self._show_windows.open_show(item.show)
        elif item.discover_show is not None:
            self._show_windows.open_discover(item.discover_show)
        elif item.movie is not None:
            self._movie_windows.open_movie(item.movie)

    def _visible_view(self) -> BaseView | None:
        """AirGrabber's page on screen; None on MediaForge's, which looks after itself."""
        if self._mode is Mode.FORGE:
            return None
        if self._mode is Mode.MOVIES:
            return self._movie_view
        if self._mode is Mode.DOWNLOADS:
            return self._downloads_view
        if self._mode is Mode.LIBRARY:
            return self._library_view
        return self._series_views[self._series_tabs.get()]

    # -- keyboard shortcuts --------------------------------------------------------------------

    def _bind_shortcuts(self) -> None:
        """In the main window: Ctrl+F = the search box, F5 = refresh the page on screen. Esc is
        each secondary window's own (show window, search results, dialogs)."""
        for sequence in ("<Control-f>", "<Control-F>"):
            self.bind(sequence, self._focus_search)
        self.bind("<F5>", self._refresh_page)

    def _focus_search(self, _event: tk.Event[Any]) -> str:
        self._search.focus_set()
        if self._search.get():  # "" while the placeholder shows
            self._search.select_range(0, "end")
            self._search.icursor("end")
        return "break"

    def _refresh_page(self, event: tk.Event[Any]) -> str | None:
        if typing_in(event.widget):
            return None
        view = self._visible_view()
        if view is None:
            self._forge.refresh_page()
        else:
            view.reload()
        return "break"

    def _on_settings_changed(self, updated: Settings) -> None:
        previous, self._settings_seen = self._settings_seen, updated
        if updated.theme_mode != previous.theme_mode:
            theme.apply_appearance(updated.theme_mode)
        if updated.spotlight_motion != previous.spotlight_motion:
            self._band.set_motion(updated.spotlight_motion)
        if updated.spotlight_shown != previous.spotlight_shown:
            self._band.set_shown(updated.spotlight_shown)
        if settings_affect_pages(previous, updated):
            self._reload_pages()

    def _reload_pages(self, *, quiet: bool = False) -> None:
        """Settings or library changed: every page is outdated; reload the one on screen now
        (`quiet`, a library change: without a visible rebuild, BaseView.refresh_quietly)."""
        for page in (*self._series_views.values(), self._movie_view, self._library_view):
            page.invalidate()
        view = self._visible_view()
        if view is not None:  # MediaForge's page has nothing of these
            if quiet:
                view.refresh_quietly()
            else:
                view.refresh()
        self._band.reload()  # tonight's episodes, a new TMDB key's pictures

    def _on_grab(self, target: GrabTarget) -> None:
        """A grab changes what is still missing (with Plex): the page on screen updates just
        what it shows of it where it knows how (the calendar: that episode's card,
        `BaseView.take_grab`), else reloads; the other pages reload when next shown."""
        view = self._visible_view()
        for page in (*self._series_views.values(), self._movie_view, self._library_view):
            if page is not view:
                page.invalidate()
        if view is not None and not view.take_grab(target):
            view.refresh()
        self._band.reload()  # tonight's episodes

    def _close_info_panels(self, _event: object = None) -> None:
        """A click outside an info panel (a film's or show's, with its torrents) closes it."""
        self._show_windows.close_shown()
        self._movie_windows.close_shown()

    def _clicked_in_main(self, _event: object = None) -> None:
        """A click on the main window closes what floats over it. Clicks in other programs don't:
        you may be looking something up."""
        self._close_info_panels()
        results = self._results_window
        if results is not None and results.winfo_exists() and results.winfo_ismapped():
            results.destroy()
            self._results_window = None

    def _on_search(self) -> None:
        self._suggestions.hide()
        query = self._search.get().strip()
        self._search.delete(0, "end")
        if query:
            self._open_search_results(query)

    def _open_search_results(self, query: str) -> None:
        """One results window at a time: a new search replaces the previous window. The search
        goes first in the recent ones."""
        self._suggestions.hide()
        settings = self._services.settings
        recent = remember_search(settings.current.recent_searches, query)
        if recent != settings.current.recent_searches:
            spawn(settings.update(recent_searches=recent), name="remember-search")
        if self._results_window is not None and self._results_window.winfo_exists():
            self._results_window.destroy()
        self._results_window = SearchResultsWindow(
            self,
            library=self._services.library,
            images=self._services.images,
            discovery=self._services.discovery,
            status=self.set_status,
            query=query,
            movie_actions=self._movie_actions,
            watchlist=self._services.watchlist,
            on_open_settings=self._open_settings,
            profile_id=self._services.profiles.current_id,  # closes at a switch
            on_open_show=self._show_windows.open_show,
            card_scale=self._card_scale(),
            on_open_movie=self._movie_windows.open_movie,
        )
        # The results stay; an info panel opened from them closes at a click on them.
        tk.Misc.bind(self._results_window, "<ButtonPress-1>", self._close_info_panels, "+")

    def _search_episode(self, entry: CalendarEntry) -> None:
        """An episode's "☰ Choose…": its show's info window on the episode's releases (a
        special, without a number, on its season's pack)."""
        episode = entry.episode
        target = TvTarget(entry.show, episode.season, episode.number)
        self._show_windows.open_show(entry.show, target=target)

    def _grab_movie(self, movie: Movie) -> None:
        """A film's "☰ Choose…": its info window on its releases."""
        self._movie_windows.open_movie(movie, releases=True)

    # -- one-click downloads -------------------------------------------------------------------

    # Every one-click download goes into the app's download queue (QueueLink), which no
    # window owns: closing a window never cancels one, and they run a couple at a time.
    # A click by hand on one title (⬇ / ⬇ Auto, ⬇ Whole season's pack) downloads it also when
    # it was grabbed before (`again`: the user asked for it; 3.1.0 never shows a grab); the
    # batches that fetch what is missing ("All missing", "Download missing", a stack's
    # "Download all", a season's fallback) skip what the download history has.

    def _download_episode(self, entry: CalendarEntry) -> None:
        item = self._episode_item(entry, again=True)
        if item is None:  # a special: nothing to download by (its card says Search)
            self._search_episode(entry)
            return
        self._queue_link.download(item)

    def _episode_item(self, entry: CalendarEntry, *, again: bool = False) -> QueuedDownload | None:
        """An episode's one-click download (None for a special, which has no number to
        download by). `again`: also when it was grabbed before (a click by hand)."""
        show, episode = entry.show, entry.episode
        if episode.number is None:
            return None
        return self._tv_item(show, episode.season, episode.number, again=again)

    def _tv_item(
        self,
        show: Show,
        season: int,
        number: int | None,
        *,
        again: bool = False,
        aired: int | None = None,
    ) -> QueuedDownload:
        """The one-click download of an episode (`number` None: its season's pack, `aired` its
        episodes out so far when known)."""
        search = self._services.search
        if number is None:
            request = search.season_request(show, season, episodes=aired)
            label = f"{show.name} S{season:02d}"
        else:
            request = search.episode_request(show, season, number)
            label = f"{show.name} S{season:02d}E{number:02d}"
        target = GrabTarget(
            media_type=MediaType.TV, media_id=show.id, season=season, episode=number
        )
        return QueuedDownload(label=label, target=target, request=request, again=again)

    def _download_season(
        self, show: Show, season: int, needed: Sequence[CalendarEntry], aired: int | None = None
    ) -> None:
        """The show window's "⬇ Whole season": the season's pack (a click by hand: also when
        grabbed before); when none is good enough, the episodes still `needed` (not grabbed
        yet) instead (the queue does that, and says so)."""
        fallback = tuple(
            item for entry in needed if (item := self._episode_item(entry)) is not None
        )
        pack = self._tv_item(show, season, None, aired=aired)
        self._queue_link.download(
            QueuedDownload(
                label=pack.label,
                target=pack.target,
                request=pack.request,
                again=True,
                fallback=fallback,
            )
        )

    def _download_entry_again(
        self, entry: DownloadEntry, auto: bool, *, avoid: tuple[str, ...] = ()
    ) -> None:
        """The Downloads page's "Download again…": ⬇ Auto (`auto`) or ☰ Choose…. `avoid`:
        releases never picked (a stuck download's swap)."""
        record = entry.record
        if record.media_type is MediaType.TV:
            show = entry.show
            if show is None or record.season is None:
                return
            if auto:
                item = self._tv_item(show, record.season, record.episode, again=True)
                self._queue_link.download(dataclasses.replace(item, avoid=avoid))
            else:
                target = TvTarget(show, record.season, record.episode)
                self._show_windows.open_show(show, target=target)
            return
        spawn(
            self._film_again(record.media_id, entry.title, auto, avoid), name="download-again"
        )

    async def _film_again(
        self, movie_id: int, title: str, auto: bool, avoid: tuple[str, ...] = ()
    ) -> None:
        """A film known by its TMDB id downloaded again, or its info window on its releases,
        once TMDB has described it."""
        if not auto:
            if not await self._movie_windows.open_movie_id(movie_id, releases=True):
                self._report(
                    t("Couldn't look up {title} on TMDB", title=title), _DOWNLOAD_STATUS_MS
                )
            return
        try:
            async with asyncio.timeout(_DETAILS_WAIT_S):
                movie = await self._services.discovery.movie(movie_id)
        except (TMDBError, TimeoutError) as exc:
            log.info("Film %d: no TMDB description to download it again: %s", movie_id, exc)
            self._report(t("Couldn't look up {title} on TMDB", title=title), _DOWNLOAD_STATUS_MS)
            return
        self._download_movie(movie, avoid=avoid)

    def _download_episodes(self, batch: BatchKey, entries: Sequence[CalendarEntry]) -> None:
        """A calendar stack's "⬇ Download all" (and the show window's "⬇ All missing"): its
        episodes queued as one batch (each with its own state; a failed grab ends the batch),
        unless that batch is queued already."""
        items = [item for entry in entries if (item := self._episode_item(entry)) is not None]
        self._queue_link.download_batch(batch, items)

    def _download_movie(self, movie: Movie, *, avoid: tuple[str, ...] = ()) -> None:
        """A film's ⬇ / ⬇ Auto (a click by hand: also when it was grabbed before). `avoid`:
        releases never picked (a stuck download's swap)."""

        async def request() -> SearchRequest:  # when its turn comes
            details = await self._movie_details(movie)
            return self._services.search.movie_request(movie, details)

        target = GrabTarget(media_type=MediaType.MOVIE, media_id=movie.id)
        self._queue_link.download(
            QueuedDownload(
                label=movie_title(movie), target=target, request=request, again=True, avoid=avoid
            )
        )

    async def _movie_details(self, movie: Movie) -> MovieDetails | None:
        """The film's TMDB details (for its IMDb id), as the releases panel waits for them."""
        try:
            async with asyncio.timeout(_DETAILS_WAIT_S):
                return await self._services.discovery.movie_details(movie.id)
        except TMDBError as exc:
            log.info("No TMDB details for %s (TMDB id %d): %s", movie.title, movie.id, exc)
        except TimeoutError:
            log.info("No TMDB details for %s (TMDB id %d) in time", movie.title, movie.id)
        return None

    # -- missing episodes ----------------------------------------------------------------------

    def _download_missing(self, show: Show) -> None:
        """Start "Download missing" for a tracked show (offered only with Plex), unless its run
        is going already: its missing episodes (at most MAX_PER_RUN, oldest first) queued as
        one batch in the download queue."""
        runs = self._missing_runs
        if runs.is_working(show.id):
            return
        runs.set(show.id, MissingRunState())  # "Finding missing episodes…" at once
        # The selected person's: the cards and windows offering it show their shows.
        person = self._services.profiles.current_id
        task = spawn(self._queue_missing(show, person), name="download-missing")
        self._download_tasks.add(task)
        task.add_done_callback(self._download_tasks.discard)

    async def _queue_missing(self, show: Show, profile_id: int) -> None:
        # The cards may be gone or rebuilt by now: MissingRuns repaints whichever exist.
        runs = self._missing_runs
        try:
            missing = await self._services.library.missing_episodes(
                show.id, profile_id=profile_id
            )
        except BaseException:
            runs.set(show.id, None)
            raise  # cancelled, or logged and reported by the task runner
        todo = missing[:MAX_PER_RUN]
        items = [item for entry in todo if (item := self._episode_item(entry)) is not None]

        def progress(state: BatchState) -> None:
            runs.set(
                show.id,
                MissingRunState(index=state.index, total=state.total, queued=state.queued),
            )

        def done(events: tuple[QueueEvent, ...]) -> None:
            report = queued_run_report(show.id, len(items), events, len(missing) - len(todo))
            finished = MissingRunState(index=report.total, total=report.total, report=report)
            runs.set(show.id, finished)
            self._report(outcome_status_text(show.name, report), _DOWNLOAD_STATUS_MS)
            self.after(OUTCOME_MS, lambda: runs.expire(show.id, finished))

        batch = tuple(item.key for item in items)
        if not self._queue_link.download_batch(batch, items, on_progress=progress, on_done=done):
            runs.set(show.id, None)  # the same episodes are queued already as a batch

    def _find_gaps(self) -> None:
        """My shows ⋯ → "🧩 Find gaps in Plex…": the gaps of the selected person's shows, in a
        window whose buttons queue them."""
        task = spawn(self._open_gaps(), name="find-gaps")
        self._download_tasks.add(task)
        task.add_done_callback(self._download_tasks.discard)

    async def _open_gaps(self) -> None:
        entries = await self._services.library.gaps(
            profile_id=self._services.profiles.current_id
        )
        if not self.winfo_exists():
            return
        window = self._gaps_window
        if window is not None and window.winfo_exists():
            window.close()
        self._gaps_window = GapsWindow(self, group_gaps(entries), on_download=self._download_gaps)

    def _download_gaps(self, entries: Sequence[CalendarEntry]) -> None:
        """One show's gaps, queued as one batch (what was grabbed before is skipped)."""
        items = [item for entry in entries if (item := self._episode_item(entry)) is not None]
        if items:
            self._queue_link.download_batch(tuple(item.key for item in items), items)

    def _report(self, text: str, clear_after_ms: int) -> None:
        try:
            self.set_status(text, clear_after_ms=clear_after_ms)
        except tk.TclError:
            pass  # window already destroyed

    def _on_library_changed(self) -> None:
        self._reload_pages(quiet=True)
        # Also replaces a lingering "Syncing library…" message (unless a timed one is showing).
        spawn(self._show_library_summary(), name="library-summary")

    def _open_settings(self, section: str | None = None, spot: str | None = None) -> None:
        """The one Settings, over this window (at `section`'s page when given, a page key of
        app/ui/settings_pages_registry.py, scrolled to `spot` on it; on Overview when not); a
        dialog that is open already is raised, and shows that page."""
        if self._settings_dialog is not None and self._settings_dialog.winfo_exists():
            if section is not None:
                self._settings_dialog.show_section(section)
                if spot is not None:
                    self._settings_dialog.go_to_spot(section, spot)
            self._settings_dialog.lift()
            self._settings_dialog.focus_force()
            return
        self._settings_dialog = SettingsDialog(
            self,
            self._services.settings,
            search=self._services.search,
            station=self._services.station,
            updates=self._services.updates,
            torrent_app=self._services.torrent_app,
            discovery=self._services.discovery,
            prowlarr=self._services.prowlarr_setup,
            update_info=self._update_info,
            on_update=self._start_update,
            on_go_back=self._start_going_back,
            on_use_new_app=self._use_new_app if new_app_waiting() else None,
            on_restart=self.restart,
            reinstall=self._services.reinstall,
            images=self._services.images,
            library=self._services.library,
            backup=self._services.backup,
            plex=self._services.plex,
            phone=self._services.phone,
            away=self._services.away,
            forge=self._services.forge,
            folder_library=self._services.folder_library,
            problem_reports=self._services.problem_reports,
            report_drop=self._services.report_drop,
            server_move=server_move.shown(self._services.server_move),  # None: hidden
            library_setup=self._services.library_setup,
            section=section,
        )
        if section is not None and spot is not None:
            self._settings_dialog.go_to_spot(section, spot)

    async def _set_up_prowlarr(self) -> None:
        message = prowlarr_setup_message(await self._services.prowlarr_setup.run())
        if message and self.winfo_exists():
            self.set_status(message, clear_after_ms=10_000)

    async def _first_run(self) -> None:
        """The welcome for a new library; a library from before it just records it as done.
        A new library with qBittorrent as the torrent program (install.ps1 installs it when there
        is none) first gets "Open in my torrent program" and qBittorrent's save folder
        (`first_run_defaults`)."""
        settings = self._services.settings
        if settings.current.setup_done:
            return
        stats = await self._services.library.stats(profile_id=self._services.profiles.current_id)
        action = first_run_action(settings.current.setup_done, stats.tracked_shows)
        if action is FirstRun.MARK_DONE:
            await settings.update(setup_done=True)
        elif action is FirstRun.WELCOME and self.winfo_exists():
            torrent_app = self._services.torrent_app
            app = await torrent_app.find()
            qbittorrent = app is not None and app.name == QBITTORRENT
            state = await torrent_app.qbittorrent_state() if qbittorrent else None
            if changes := first_run_defaults(settings.current, app, state):
                await settings.update(**changes)
            if not self.winfo_exists():
                return
            # A key saved there reloads the TMDB pages through _on_settings_changed.
            welcome = WelcomeDialog(
                self,
                settings=settings,
                torrent_app=self._services.torrent_app,
                discovery=self._services.discovery,
                airdates=self._services.airdates,
                library=self._services.library,
                remote=self._services.remote,
                on_restart=self.restart,
                backup=self._services.backup,  # "Moving from another PC? Load a backup"
                profiles=self._services.profiles,  # "Who uses AirGrabber?"
                library_setup=self._services.library_setup,  # "Set up my library…"
            )
            self._watch_welcome(welcome)

    def _watch_welcome(self, welcome: tk.Misc) -> None:
        """When the welcome closes (Finish, its ✕ or a loaded backup; not a restart),
        "Let's get started" may open (`_get_started_after_welcome`)."""

        def closed(event: tk.Event[Any]) -> None:
            if event.widget is not welcome:  # a Toplevel also hears its children go
                return
            if self.restart_requested or not self.winfo_exists():
                return
            spawn(self._get_started_after_welcome(), name="get-started-after-welcome")

        welcome.bind("<Destroy>", closed, add="+")

    async def _get_started_after_welcome(self) -> None:
        """Open "Let's get started" once, right after the welcome, when the selected person
        still follows no shows (they skipped the airdates.tv import, or it found nothing);
        `get_started_shown` keeps it from ever opening by itself again. A library from before
        never gets here: its welcome doesn't show (`_first_run`)."""
        settings = self._services.settings
        if settings.current.get_started_shown:
            return
        stats = await self._services.library.stats(profile_id=self._services.profiles.current_id)
        if not get_started_due(settings.current.get_started_shown, stats.tracked_shows):
            return
        await settings.update(get_started_shown=True)
        if self.winfo_exists():
            self.open_get_started()

    def open_get_started(self) -> None:
        """The "Let's get started" window for the selected person (brought forward when it
        is open already)."""
        dialog = self._get_started
        if dialog is not None and dialog.winfo_exists():
            dialog.lift()
            dialog.focus_force()
            return
        self._get_started = GetStartedDialog(
            self,
            library=self._services.library,
            discovery=self._services.discovery,
            images=self._services.images,
            profile_id=self._services.profiles.current_id,
        )

    # -- updates -----------------------------------------------------------------------------

    async def _check_for_update(self) -> None:
        await asyncio.sleep(_UPDATE_CHECK_DELAY_S)
        try:
            info = await self._services.updates.check()
        except UpdateError as exc:
            log.info("Update check: %s", exc)
            return
        self._update_info = info
        if not info.available or not self.winfo_exists():
            return
        if not info.installable:
            self._version_label.configure(
                text=t("v{current} · v{latest} on GitHub", current=__version__, latest=info.latest)
            )
        elif self._services.settings.current.auto_update:
            await self._stage_update(info)
        else:
            self._show_update_badge(
                t("⬆ Update to v{version}", version=info.latest), t(UPDATE_TIP), self._open_updates
            )

    async def _stage_update(self, info: UpdateInfo) -> None:
        """Download the update in the background; main.py installs it when AirGrabber closes."""
        try:
            version = await self._services.updates.stage()
        except UpdateError as exc:
            log.warning("Downloading the update failed: %s", exc)
            if self.winfo_exists():  # Settings can still install it
                self._show_update_badge(
                    t("⬆ Update to v{version}", version=info.latest),
                    t(UPDATE_TIP),
                    self._open_updates,
                )
            return
        if not self.winfo_exists() or self._update_task is not None:
            return  # closing, or Settings' "Update to …" is installing it right now
        self._show_update_badge(t("⬆ Restart to update"), t(RESTART_TIP), self.restart)
        self.set_status(
            t("AirGrabber {version} is ready. It installs when you close AirGrabber.", version=version),
            clear_after_ms=_UPDATE_STATUS_MS,
        )

    def _open_updates(self) -> None:
        """The "⬆ Update to v…" badge: Settings on Updates & backup, where "Update to …" is."""
        self._open_settings(PAGE_UPDATES)

    def _show_update_badge(self, text: str, tip: str, on_click: Callable[[], None]) -> None:
        self._version_label.configure(
            text=text,
            text_color=theme.SECTION_NEW,
            font=theme.font(11, underline=True),
            cursor="hand2",
        )
        self._version_label.bind("<Button-1>", lambda _event: on_click())
        self._version_tip.set_text(tip)

    async def _note_version(self) -> None:
        """Show "Updated to v…" on the first start after an update, and once "What's new" when
        the version went up (not on a first run: the welcome shows then); then remember this
        version."""
        settings = self._services.settings
        last_run, first_run = settings.current.last_run_version, not settings.current.setup_done
        went_back = self._services.updates.take_went_back()
        notice = went_back_notice(went_back) if went_back else update_notice(last_run, __version__)
        if notice is not None:
            self.set_status(notice, clear_after_ms=_UPDATE_STATUS_MS)
        notes = None if first_run or went_back else whats_new(last_run, __version__)
        await settings.update(last_run_version=__version__)
        self._tell_database_repair()
        await self._tell_store_python()
        if notes is not None and self.winfo_exists():
            self._show_whats_new(notes)

    def _tell_database_repair(self) -> None:
        """What this start repaired in a damaged database (app/db_guard.py), said once: the status
        bar and the tray, and kept in the bell."""
        safety = self._services.db_safety
        repairs = safety.take_repair()
        if not repairs:
            return
        safety.post_repaired(repairs)
        text = repaired_words(repairs)
        self.set_status(text, clear_after_ms=_STORE_PYTHON_STATUS_MS)
        if self.tray.running:
            self.tray.notify(t(DATABASE_TITLE), text)

    async def _tell_store_python(self) -> None:
        """The Microsoft Store's Python, said once (status bar and tray): what it can't do for
        other programs, and how to install AirGrabber again (Settings › Updates & backup keeps
        saying it while it is true)."""
        settings = self._services.settings
        failed = store_python.move_report()  # AirGrabber's move to the normal Python (store_move.py)
        if failed is not None and not failed.told:
            self.set_status(failed.text, clear_after_ms=_STORE_PYTHON_STATUS_MS)
            if self.tray.running:
                self.tray.notify(failed.title, failed.text)
            store_python.mark_move_told()
            log.info("The move to the normal Python failed: said once")
        if not store_python.tell_once(settings.current.store_python_told):
            return
        text = t(store_python.STORE_PYTHON_TEXT)
        self.set_status(text, clear_after_ms=_STORE_PYTHON_STATUS_MS)
        if self.tray.running:
            self.tray.notify(t(store_python.STORE_PYTHON_TITLE), text)
        await settings.update(store_python_told=True)
        log.info("The Microsoft Store's Python: said once")

    def _show_whats_new(self, notes: WhatsNew) -> None:
        """The "What's new" dialog; when started hidden in the tray, once the window opens."""
        if self.state() in ("normal", "zoomed"):
            WhatsNewDialog(
                self, version=notes.version, lines=notes.lines, features=notes.features
            )
            return

        def on_map(event: tk.Event[Any]) -> None:
            binding = self._whats_new_binding
            if event.widget is not self or binding is None:
                return  # the root's tag also sees its children's <Map>
            self._whats_new_binding = None
            tk.Misc.unbind(self, "<Map>", binding)
            WhatsNewDialog(
                self, version=notes.version, lines=notes.lines, features=notes.features
            )

        self._whats_new_binding = tk.Misc.bind(self, "<Map>", on_map, add="+")

    def _close_settings(self) -> None:
        """Close an open Settings as its ✕ does (what a text field holds unstored is stored
        first), but at once, before an update or going back restarts AirGrabber: a refused
        text doesn't keep it open."""
        dialog, self._settings_dialog = self._settings_dialog, None
        if dialog is not None and dialog.winfo_exists():
            dialog.close_now()

    def _start_update(self) -> None:
        if self._update_task is not None and not self._update_task.done():
            return
        self._close_settings()
        self._update_task = spawn(self._run_update(), name="update")

    async def _run_update(self) -> None:
        try:
            version = await self._services.updates.install(progress=self.set_status)
        except UpdateError as exc:
            log.warning("Update failed: %s", exc)
            self.set_status(t("⚠ Update failed: {error}", error=exc), clear_after_ms=15_000)
            return
        self.set_status(t("Updated to v{version}. Restarting…", version=version))
        self.after(1200, self.restart)

    def _start_going_back(self) -> None:
        """Settings' "Go back to version …", confirmed."""
        if self._update_task is not None and not self._update_task.done():
            return
        self._close_settings()
        self._update_task = spawn(self._run_going_back(), name="go-back")

    async def _run_going_back(self) -> None:
        if not await self._services.updates.go_back():
            self.set_status(t("⚠ Could not go back to the older version."), clear_after_ms=15_000)
            return
        self.set_status(t("Going back to the older version. Restarting…"))
        self.after(1200, self.restart)

    def _use_new_app(self) -> None:
        """Settings' "Use the new app again" (docs/companion/2026-12-11-way-back-contract.md):
        once nothing keeps AirGrabber from quitting, the choice is saved and the window
        restarts; that plain start opens the new app."""
        if self._update_task is not None and not self._update_task.done():
            return
        self._close_settings()
        if not self._forge.may_close(self._use_new_app):
            return  # MediaForge finishes its file first, then asks again
        if not desktop_install.choose_window(INSTALL_DIR, False):
            self.set_status(t(NEW_APP_FAILED), clear_after_ms=15_000)
            return
        self.restart()

    def restart(self) -> None:
        """Close, and have main.py start a fresh copy once everything is shut down (after a
        Forge run has finished its current file: `quit_app`)."""
        self.restart_requested = True
        self._quit_gate.request()

    # -- status bar --------------------------------------------------------------------------

    async def _show_library_summary(self) -> None:
        stats = await self._services.library.stats(profile_id=self._services.profiles.current_id)
        if stats.last_synced:
            when = stats.last_synced.astimezone()
            synced = t("last synced {date}", date=f"{when:%d} {month_short(when)} {when:%H:%M}")
        else:
            synced = t("not synced yet")
        self._idle_status = t(
            "{shows} tracked shows · {episodes} episodes cached · {synced}",
            shows=stats.tracked_shows,
            episodes=number(stats.episodes, ","),
            synced=synced,
        )
        if self._status_job is None:
            self._status.configure(text=self._idle_status)

    def set_status(
        self,
        text: str,
        *,
        clear_after_ms: int | None = None,
        action: tuple[str, Callable[[], None]] | None = None,
    ) -> None:
        """Show a message; with `clear_after_ms`, fall back to the library summary afterwards.
        `action`: a button beside it (its text, what it does), until the next message."""
        if self._status_job is not None:
            self.after_cancel(self._status_job)
            self._status_job = None
        self._status.configure(text=text)
        self._show_status_action(action)
        if clear_after_ms is not None:
            self._status_job = self.after(clear_after_ms, self._restore_status)

    def _show_status_action(self, action: tuple[str, Callable[[], None]] | None) -> None:
        button = self._status_action
        if action is None:
            button.pack_forget()
            return
        text, command = action

        def clicked() -> None:
            if self._status_job is not None:
                self.after_cancel(self._status_job)
            self._restore_status()  # the message has done its job
            command()

        button.configure(text=text, command=clicked)
        button.pack(side="left", padx=(10, 0))

    def _on_sync_progress(self, p: SyncProgress) -> None:
        try:
            self.set_status(
                t("Syncing library… {done}/{total}", done=p.done, total=p.total)
                + (f" · {p.current}" if p.current else "")
            )
        except tk.TclError:
            pass  # window already destroyed

    def _restore_status(self) -> None:
        self._status_job = None
        self._status.configure(text=self._idle_status)
        self._status_action.pack_forget()

    # -- error reporting ---------------------------------------------------------------------

    def _report_task_error(self, error: BaseException) -> None:
        try:
            self.set_status(f"⚠ {type(error).__name__}: {error}", clear_after_ms=10_000)
        except tk.TclError:
            pass  # window already destroyed

    def report_callback_exception(
        self,
        exc: type[BaseException],
        val: BaseException,
        tb: TracebackType | None,
    ) -> None:
        """Errors raised inside synchronous Tk callbacks (Tk would otherwise print them)."""
        log.error("Unhandled error in UI callback", exc_info=(exc, val, tb))
        self._report_task_error(val)


def _open_folder(folder: Path) -> None:
    """Explorer at `folder` (the reports from friends)."""
    from app.forge.ui.file_browser import open_explorer  # light; not at AirGrabber's start

    open_explorer(Path(os.path.realpath(folder)), select=False)
