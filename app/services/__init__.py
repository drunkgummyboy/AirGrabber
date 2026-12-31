"""Service layer: the only objects the UI is allowed to talk to."""

from __future__ import annotations

import asyncio
import contextlib
import functools
import logging
import sys
from collections.abc import Awaitable, Callable, Sequence
from datetime import datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal

import httpx

from app import APP_NAME, __version__, db_guard
from app.config import AppPaths
from app.database import BackupRepository, Database
from app.forge.runtime import ForgeRuntime
from app.indexers import default_indexers
from app.i18n import t
from app.models import LibraryViewChoice, MediaType, Movie, SearchRequest, Settings, Show
from app.models.domain import CastMember
from app.models.plex import PlexTitle
from app.services.airdates import AirdatesClient, AirdatesError, AirdatesImportService
from app.services.approvals import Approvals
from app.services.audio_flags import AUDIO_FLAGS_FILE, AudioFlags
from app.services.by_hand import BY_HAND_FILE, ByHand
from app.services.film_posters import FilmPosters
from app.services.old_copies import OldCopyLookup
from app.services.journey_dismissed import DISMISSED_FILE, JourneyDismissed
from app.services.english_swap import EnglishSwap
from app.services.original_language import OriginalLanguages
from app.services.phone.whos_who import WhosWho
from app.services.phone.tv_orders import TvOrders
from app.services.tv_link.service import TvLink
from app.services.auto_download import AutoDownloadService
from app.services.backup import BackupService
from app.services.desktop_app import DesktopAppService
from app.services.discover_hide import hidden_from
from app.services.discovery import DiscoveryService
from app.services.download_again import DownloadAgain
from app.services.download_queue import QUEUE_FILE, DownloadQueue
from app.services.download_status import DownloadStatusService, forge_moves
from app.services.given_up import GivenUpService
from app.services.downloads import DownloadService, GrabError
from app.services.folder_library.playing import FolderPlaying
from app.services.folder_library.service import FolderLibraryService
from app.services.grabbed_titles import GrabbedTitles
from app.services.images import LIBRARY_FOLDER, ImageCache
from app.services.library import LibraryService
from app.services.library_setup import LibrarySetup
from app.services.report_drop import ReportDrop
from app.services.builtin_flaresolverr import BuiltInFlareSolverr
from app.services.builtin_prowlarr import BuiltInProwlarr
from app.services.media_tools import FFMPEG, MediaTools, blocked, tools_folder
from app.services.news import NewsService
from app.services.notice_ids import NoticeIds
from app.services.move_files import FilesOf, Unit, What
from app.services.delete_files import DeleteService, DeletedLook
from app.services.delete_forge import forge_deleter
from app.services.deleted_marks import DeletedMarks
from app.services.busy import busy_with
from app.services.move_forge import forge_engine, forge_rules
from app.services.move_places import MovePlaces
from app.services.file_jobs import Job
from app.services.move_to import MoveToService
from app.services.notices import Notices, folder_notices, version_notices
from app.services.away.service import AwayService
from app.services.phone.accounts import PhoneAccounts
from app.services.phone.away import PhoneAway
from app.services.phone.setup import PhoneSetup, welcome_open
from app.services.phone.setup_shows import PhoneSetupShows
from app.services.phone.backup_page import PhoneBackup
from app.services.phone.cast_stream import CastStreams, Probed
from app.services.phone.add_magnet import PhoneAddMagnet
from app.services.phone.delete_files import PhoneDeleteFiles
from app.services.phone.move_to import PhoneMoveTo
from app.services.phone.now_playing import NowPlaying
from app.services.playing_now import PlayingNow
from app.services.phone.calendar_films import CalendarFilms
from app.services.phone.collection import FilmSeries
from app.services.library_source import folders_on, folders_only
from app.services.phone.backdrops import Backdrops
from app.services.phone.coming_up import ComingUp, GrabbedFilms
from app.services.phone.discover import PhoneDiscover
from app.services.phone.for_you import PhoneForYou
from app.services.phone.upgrade import upgradable
from app.services.phone.pc_settings import (
    PhonePhoneConnection,
    PhoneSubtitleQuota,
    PhoneTorrentApp,
    PhoneWindows,
    RealStartup,
    on_windows,
)
from app.services.phone.asking import Asking
from app.services.phone.copies import FOLDER as COPIES_FOLDER
from app.services.phone.copies import PhoneCopies, poster_finder
from app.services.phone.download_program import PhoneDownloadProgram
from app.services.phone.downloads_live import live_downloads
from app.services.phone.downloads_page import PhoneDownloadsPage, count_notices
from app.services.phone.flaresolverr import PhoneFlareSolverr, state_notices
from app.services.journey import Journey
from app.services.stuck_downloads import StuckWatch
from app.services.notice_store import NoticeStore
from app.services.phone.bell import PhoneBell
from app.services.phone.journey import PhoneJourney, forge_sorting
from app.services.phone.search_all import LibraryTitle, PhoneSearchAll
from app.services.ready_films import ReadyFilms
from app.services.ready_watch import ReadyWatch
from app.services.phone.downloads import PhoneDownloads
from app.services.phone.find import PhoneFind
from app.services.phone.firewall import check_network
from app.services.phone.forge import PhoneForge
from app.services.phone.forge_more import PhoneForgeMore
from app.services.phone.frame import PhoneFrame
from app.services.phone.looks import PhoneLooks, looks_notices
from app.services.phone.news import PhoneNews
from app.services.phone.overview import PhoneOverview
from app.services.phone.pc_library import PhoneLibrarySetup
from app.services.phone.report_send import PhoneReportSend
from app.services.phone.requests_api import PhoneRequests
from app.services.phone.play_keys import PlayKeys
from app.services.phone.library_check import LibraryCheck
from app.services.phone.library_page import PhoneLibraryPage
from app.services.phone.forge_activity import PhoneForgeActivity
from app.services.phone.forge_extras import PhoneForgeExtras
from app.services.phone.forge_rows import PhoneForgeRows
from app.services.phone.forge_sorting import PhoneForgeSorting
from app.services.phone.forge_run import NoticeThrottle, PhoneForgeRun
from app.services.phone.forge_pages import PhoneForgePages
from app.services.phone.genre_book import GENRES_FILE, GenreBook
from app.services.phone.library_facts import FACTS_FILE, FactBook
from app.services.phone.track_book import TRACKS_FILE, TrackBook
from app.services.magnet_paste import FILE as PASTED_FILE
from app.services.magnet_paste import MagnetPaste, PastedMagnets
from app.services.move_to import FILE as MOVE_TO_FILE
from app.services.delete_files import FILE as DELETE_FILES_FILE
from app.services.plex_scans import AFTER_SCAN_CHECK_S
from app.models.deleted import DeletedMark
from app.services.phone.library import TIMED_OUT, PhoneLibrary, find_copy, reachable_copy
from app.services.phone.pc_status import PhonePc
from app.services.phone.people import PhonePeople
from app.services.phone.phone_app import PhoneAppRoutes
from app.services.phone_app import PhoneApp
from app.services.phone.person import PhonePerson
from app.services.phone.folder_setup import PhoneFolders
from app.services.phone.play import PhonePlay
from app.services.phone.plex_setup import PhonePlex
from app.services.phone.report_page import PhoneReport
from app.services.phone.search_sites import BUILT_IN_SITES, PhoneSearchSites
from app.services.phone.title import PhoneTitle, on_list
from app.services.phone.watchlist import PhoneWatchlist
from app.services.phone.play_links import PlayLinks
from app.services.phone.send_to import PhoneSendTo
from app.services.phone.sends import PhoneSends
from app.services.phone.server import Route
from app.services.phone.server_control import ServerControl, start_command
from app.services.phone.service import PhoneService, this_pcs_addresses
from app.services.phone.settings import PhoneSettings
from app.services.phone.card_details import CardDetails
from app.services.phone.shortlist import Shortlist
from app.services.phone.shows import PhoneShows
from app.services.phone.shows_tools import PhoneShowsTools
from app.services.phone.suggestions import Suggestions
from app.services.phone.way_back import WayBack
from app.services.local_files import PLACES_FILE, LocalPlaces
from app.services import problem_report
from app.services.problem_report import ProblemReports
from app.services.server_move import ServerMoveService, clear_hidden_client_only
from app.services.moved_cleanup import FILE as MOVED_CLEANUP_FILE
from app.services.moved_cleanup import MovedCleanup, TakenOut
from app.services.program_guard import ProgramGuard
from app.services.playback import (
    PlaybackService,
    TMDBEpisodeNames,
    forge_folders,
    settings_folders,
)
from app.services.plex import PlexClient, PlexService
from app.services.plex_film_fixes import FilmFixes
from app.services.plex_library import PlexLibraryService, library_posters
from app.services.plex_scans import PlexScansAfterMoves
from app.services.sonarr import SonarrClient
from app.services.profiles import ProfileService
from app.services.prowlarr_setup import ProwlarrSetupService
from app.services.qbittorrent_local import QBittorrentStarter, restore_web_ui
from app.services.qbittorrent_setup import QBittorrentSetup
from app.services.qbittorrent_theme import ThemeFolder
from app.services.quick_download import QuickDownloadService
from app.services.reinstall import ReinstallService
from app.services.self_check import FILE as SELF_CHECK_FILE
from app.services.self_check import SelfCheck
from app.services.release_dates import RELEASE_DATES_FILE
from app.services.remote import RemoteError
from app.services.release_groups import block_group
from app.services.remote_downloads import RemoteDownloads
from app.services.db_safety import DatabaseSafety
from app.services.replace_download import DownloadReplacer
from app.services.search import TorrentSearchService, movie_request
from app.services.settings import SettingsService
from app.services.spotlight import SpotlightService
from app.services.synology import DownloadStationClient
from app.services.show_names import ShowNames
from app.services.tmdb import TMDBClient, TMDBError
from app.services.torrent_app import (
    QBittorrentLinker,
    TorrentAppService,
    qbittorrent_executable,
)
from app.services.tvmaze import TVMazeClient
from app.services.updates import INSTALL_DIR, UpdateError, UpdateService
from app.services.watch_book import WatchBook
from app.services.watchlist import WatchlistService

if TYPE_CHECKING:
    from app.forge.services import ForgeServices

USER_AGENT = f"{APP_NAME}/{__version__} (+https://github.com/drunkgummyboy/AirGrabber)"


log = logging.getLogger(__name__)


class Services:
    """Composition root, built once at startup inside the event loop and closed on exit.

    Views receive the individual services they need; none of them sees the database.
    """

    __slots__ = (
        "db_safety",
        "_forge_activity",
        "_phone_library",
        "_library_check",
        "_genre_book",
        "_fact_book",
        "_track_book",
        "_watch_book",
        "playback",
        "playing_now",
        "move_places",
        "move_to",
        "deleted_marks",
        "delete_files",
        "deleted_look",
        "self_check",
        "_delete_scans",
        "magnet_paste",
        "local_places",
        "problem_reports",
        "report_drop",
        "server_move",
        "plex_scans",
        "plex_library",
        "plex_posters",
        "sonarr",
        "_db",
        "_http",
        "airdates",
        "auto_download",
        "notices",
        "notice_ids",
        "notice_store",
        "ready_watch",
        "ready_films",
        "backup",
        "discovery",
        "folder_library",
        "library_setup",
        "folder_playing",
        "download_again",
        "download_queue",
        "download_status",
        "audio_flags",
        "original_languages",
        "_whos_who",
        "_tv_link",
        "_tv_orders",
        "journey_dismissed",
        "film_posters",
        "by_hand",
        "downloads",
        "forge",
        "given_up",
        "images",
        "library",
        "media_tools",
        "_stop_blocked_notice",
        "_tools_notices",
        "_stop_tools_notice",
        "phone",
        "phone_app",
        "phone_forge",
        "phone_plex",
        "phone_shows_tools",
        "approvals",
        "away",
        "builtin_prowlarr",
        "builtin_flaresolverr",
        "server_control",
        "_move_engine",
        "reinstall",
        "stuck_watch",
        "news",
        "desktop_app",
        "way_back",
        "phone_sends",
        "plex",
        "profiles",
        "moved_cleanup",
        "program_guard",
        "prowlarr_setup",
        "quick_download",
        "remote",
        "search",
        "settings",
        "spotlight",
        "torrent_app",
        "updates",
        "watchlist",
    )

    def __init__(
        self,
        db: Database,
        http: httpx.AsyncClient,
        settings: SettingsService,
        library: LibraryService,
        images: ImageCache,
        discovery: DiscoveryService,
        downloads: DownloadService,
        remote: RemoteDownloads,
        search: TorrentSearchService,
        updates: UpdateService,
        prowlarr_setup: ProwlarrSetupService,
        torrent_app: TorrentAppService,
        *,
        forge: ForgeRuntime,
        paths: AppPaths,
        tmdb: TMDBClient,
    ) -> None:
        self._db = db
        self._http = http
        self.settings = settings
        self.library = library
        self.images = images
        self.discovery = discovery
        # The header's spotlight band: tonight's episodes, trending shows, new films.
        self.spotlight = SpotlightService(library, discovery)
        self.downloads = downloads
        # Which titles the person picked a download for (an upgrade replaces its old copy only then).
        self.by_hand = ByHand(paths.root / BY_HAND_FILE)
        downloads.use_by_hand(self.by_hand)
        # The torrent program on a NAS or another computer; also Settings' "Test connection".
        self.remote = remote
        self.search = search
        # One-click Download: search, pick the best release, grab it.
        self.quick_download = QuickDownloadService(search, downloads, settings)
        # Every one-click download the user asks for, a couple at a time; as long as the app
        # runs (closing a window never cancels one). What waits at a quit is kept in the data
        # folder and queued again at the next start (`restore` from MainWindow._start).
        self.download_queue = DownloadQueue(
            self.quick_download,
            file=paths.root / QUEUE_FILE,
            film_request=functools.partial(_film_request, discovery),
        )
        # Downloading a grab again without a window (the server's stuck-download swaps and the
        # magnets caught holding a program; the window has its own way).
        self.download_again = DownloadAgain(
            self.download_queue, functools.partial(_film_request, discovery)
        )
        # The film watchlists (the selected person's in memory once `load`ed: profiles.load);
        # a film added starts with "Download when it's out" as `auto_download_new_films` says.
        self.watchlist = WatchlistService(db.watchlist, discovery, downloads, settings=settings)
        # The people sharing AirGrabber and who is selected (Services.create `load`s them):
        # each has their own followed series, watchlist and calendar.
        self.profiles = ProfileService(db.profiles, settings, self.watchlist)
        # The news band: the five sites' headlines about what the people here follow, and what changed
        # in it (hourly; app/services/news.py).
        self.news = NewsService(
            paths,
            http,
            library,
            self.watchlist,
            lambda: [person.id for person in self.profiles.people],
            discovery,
        )
        # The Downloads page's "Couldn't find automatically": what the automatic downloads
        # gave up on, and its Try again (the give-up cleared, a download queued now).
        self.given_up = GivenUpService(
            library,
            self.watchlist,
            self.download_queue,
            film_request=functools.partial(_film_request, discovery),
        )
        # Settings → Backup: people, shows, watchlists, download history and settings in one
        # file.
        # The address of this machine's own Prowlarr stays out of it (it is only good here).
        self.backup = BackupService(
            BackupRepository(db), settings, self.profiles, own_prowlarr=self._own_prowlarr_address
        )
        # Downloads new episodes of the shows whose switch is on, and the watchlist films whose
        # "Download when it's out" is on, on everyone's lists (`run_periodic` from the UI).
        self.auto_download = AutoDownloadService(
            db.library,
            self.quick_download,
            settings,
            watchlist=self.watchlist,
            tmdb_id_of=discovery.show_tmdb_id,  # the events' ids (notice_ids.py)
        )
        # What a window would have said (automatic downloads, MediaForge, updates), kept for
        # the phone connection's `GET /v1/events`; the window tells them its own way as well.
        self.notices = Notices()
        # The ids and poster the automatic and stuck notices carry, for the Windows app's pop-up cards.
        # A film's poster when the watchlist has none (the journey's cards and these notices).
        self.film_posters = FilmPosters(folder=db.folders.film_poster_path, fetch=discovery.movie)
        self.notice_ids = NoticeIds(
            self.notices, discovery.show_tmdb_id, db.watchlist.films, self.film_posters
        )
        # The databases' daily backup, and telling what a start repaired or a run found damaged
        # (app/db_guard.py); a damaged file met while running is noted from now on.
        self.db_safety = DatabaseSafety(paths.root, paths.databases, self.notices)
        db_guard.watch(paths.root, self.db_safety.found)
        # The bell: those worth reading later, kept 7 days with read marks (notice_store.py).
        self.notice_store = NoticeStore(
            db.notices, kept_one=lambda: self.notices.post("bell_changed")
        )
        self.notices.subscribe(self.notice_store.hear)
        self.auto_download.subscribe(self.notices.post_auto)
        # Followed, unfollowed, a show's switch flipped (a phone's or the PC's): `shows_changed`.
        library.on_follows_changed(self.notices.post_shows_changed)
        # The look and page choices changed (the window's or a device's): `looks_changed`.
        settings.subscribe(looks_notices(self.notices.post_looks_changed, settings.current))
        # Open pages read their ✓ marks again (`library_changed`).
        settings.subscribe(folder_notices(self.notices.post_library_changed, settings.current))
        # Previews the shows followed on airdates.tv (import goes through library.import_shows).
        self.airdates = AirdatesImportService(AirdatesClient(http), library)
        self.updates = updates
        self.prowlarr_setup = prowlarr_setup
        self.torrent_app = torrent_app  # which torrent program is set up; qBittorrent install
        # The Downloads page: recent grabs with the torrent program's progress, free space
        # (`run_periodic` from the UI); looks again soon after every grab.
        # Where Forge moved a finished download, once Forge runs (`forge_moves`).
        # In sync with the torrent program: its tasks added there are recognised by anyone's
        # followed shows and watchlist films (`known`).
        # Videos MediaForge read that start in another language (the download journey's flag).
        self.audio_flags = AudioFlags(paths.root / AUDIO_FLAGS_FILE)
        # A title's own language (TMDB, asked for once): a video that starts in it asks nothing, and Play
        # starts a film in it (original_language.py).
        self.original_languages = OriginalLanguages(tmdb)
        self.journey_dismissed = JourneyDismissed(paths.root / DISMISSED_FILE)
        self.audio_flags.subscribe(
            lambda: self.notices.post_downloads_changed((), changed=True)
        )
        forge.when_ready(lambda started: started.file_check.subscribe(self.audio_flags.heard))
        # "Choose another…" on such a video: the new copy takes its place by itself (english_swap.py).
        forge.when_ready(
            lambda started: started.auto.use_swap(
                EnglishSwap(self.audio_flags, started.file_check.sound)
            )
        )
        # An upgrade the person picked takes its old copy's place, also in another folder: where the
        # old copies are (Plex, the folder library) and whether the person chose it (old_copies.py).
        forge.when_ready(
            lambda started: started.auto.use_elsewhere(
                OldCopyLookup(
                    plex=self.plex,
                    where=self.playback,
                    folders=self.folder_playing,
                    by_hand=self.by_hand,
                    show=db.library.get_show,
                    show_tmdb_id=discovery.show_tmdb_id,
                )
            )
        )
        # A download MediaForge moved into the library is taken out of qBittorrent (files kept); the
        # Downloads page goes on showing it as finished (app/services/moved_cleanup.py).
        self.moved_cleanup = MovedCleanup(
            remote, settings, db.history, forge_moves(forge), TakenOut(paths.root / MOVED_CLEANUP_FILE)
        )
        self.download_status = DownloadStatusService(
            db.history,
            settings,
            remote,
            show=db.library.get_show,
            forge=forge_moves(forge),
            known=functools.partial(_known_titles, db),
            taken_out=self.moved_cleanup.took_out,
        )
        downloads.subscribe(self.download_status.after_grab)
        # A person's own click is stopped only by a grab still on that page (quick_download).
        self.quick_download.attach_page(self.download_status)
        # The window's ⬇ badge for the apps: a `downloads_count` notice when it changes.
        self.download_status.subscribe(count_notices(self.notices.post_downloads_count))
        # What moved in a check (progress, a new or finished download): `downloads_changed`.
        self.download_status.subscribe(live_downloads(self.notices.post_downloads_changed))
        # Tonight's picks and the film watchlist changed (a device's or the PC's): their notices.
        settings.subscribe(
            version_notices(
                self.notices.post_shortlist_changed, settings.current, "phone_shortlist_version"
            )
        )
        self.watchlist.subscribe(self.notices.post_watchlist_changed)
        # A film taken off the list of a person who isn't the one selected here is told too (ready_films.py).
        self.watchlist.subscribe_elsewhere(self.notices.post_watchlist_changed)
        self.news.subscribe(self.notices.post_news_changed)
        # The magnet guard: every magnet sent to the torrent program is watched until its files
        # are known; one holding a program is removed and refused (`run` from the UI, which
        # also tells the user and downloads it again: `subscribe`).
        self.program_guard = ProgramGuard(
            remote, settings, db.history, downloads, show=db.library.get_show
        )
        downloads.subscribe_magnets(self.program_guard.watch)
        # Paste a magnet link on the Downloads page (magnet_paste.py): the guard watches it like any magnet, and the
        # hashes of the last day are kept so that a restart doesn't end the watch.
        pasted = PastedMagnets(paths.root / PASTED_FILE)
        self.program_guard.use_pasted(pasted)
        self.magnet_paste = MagnetPaste(downloads, settings, remote, pasted)
        # MediaForge inside AirGrabber: off until something awaits `forge.start()` (the delayed
        # start after the main window shows, or MediaForge's page opened earlier).
        self.forge = forge
        # What is in the user's Plex libraries counts as had (Settings → Plex; `run_periodic`
        # from the UI). A check that changes it reloads the pages, as a library change does,
        # and tells the devices.
        def plex_changed() -> None:
            library.notify_changed()
            self.notices.post_library_changed("plex")

        self.plex = PlexService(
            PlexClient(http, client_id=lambda: settings.current.plex_client_id),
            db.plex,
            settings,
            on_change=plex_changed,
        )
        # The folder library's side of ▶ Play (beside Plex or without it): its titles (its own
        # tables, `db.folders`) and files, and where each person left a video (`watch_places`).
        self.folder_playing = FolderPlaying(
            settings, db.library_files, db.watch_places, db.folders
        )
        # The Library page: Plex's shows and films, their posters from the Plex server (or the
        # folder library's, their posters TMDB's through the regular image cache).
        self.plex_library = PlexLibraryService(
            self.plex,
            library,
            folders=self.folder_playing,
            person=lambda: self.profiles.current_id,
            fixes=FilmFixes(discovery),
            one_list=lambda: settings.current.library_view is LibraryViewChoice.ONE,
        )
        settings.subscribe(self.plex_library.settings_changed)
        self.plex_library.on_continue_change(self.notices.post_continue_changed)
        self.plex_library.on_page_change(self.notices.post_library_page)
        self.plex_posters = ImageCache(
            http, paths.posters / LIBRARY_FOLDER, fetch=library_posters(self.plex.poster, images.raw)
        )
        # ▶ Play in the info windows: Plex's file found as Plex names it (Plex on this PC), in
        # Settings → Folders' folders or through MediaForge's Series / Movies folders (read from
        # the Forge runtime when asked), or the folder library's own file, played in
        # AirGrabber's player (VLC as the fallback).
        self.playback = PlaybackService(
            self.plex,
            forge_folders(forge),
            folder_library=self.folder_playing,
            person=lambda: self.profiles.current_id,
            show_tmdb_id=discovery.show_tmdb_id,  # a show's folder marks when no title names it
            own_folders=settings_folders(lambda: settings.current),
            episode_names=TMDBEpisodeNames(tmdb.tv_season),  # folder copies' episode names
        )
        # Where videos opened from Explorer's "Open with" were left (app/services/local_files.py).
        self.local_places = LocalPlaces(paths.root / PLACES_FILE)
        # Settings → Updates' "Report a problem": the logs in one zip on the desktop.
        self.problem_reports = ProblemReports(paths.logs, paths.root, __version__)
        # Its "Send to the developer…": the report sealed to the developer's key and dropped on
        # ntfy.sh; on the developer's PC the loop that picks them up (app/services/report_drop.py).
        self.report_drop = ReportDrop(http, paths.logs, paths.root, __version__)
        self.report_drop.when_received(
            lambda count, _folder: self.notices.post("report_received", count=count)
        )
        # Settings → Updates' "Move to a server…": this PC's data in one file for the server.
        # MediaForge's folders only while it runs (a client-only PC doesn't start it).
        self.server_move = ServerMoveService(paths, settings, forge_folders(forge, start=False))
        # Import Shows → From Sonarr (a one-off read; nothing of it is stored).
        self.sonarr = SonarrClient(http)
        # What MediaForge moves into a library folder, Plex scans soon after (once Forge runs).
        self.plex_scans = PlexScansAfterMoves(self.plex)
        forge.when_ready(lambda started: self.plex_scans.attach(started.moves))
        # A subtitle request asked for by hand changed its rows: the devices read them again.
        forge.when_ready(self._forge_ready_for_subtitles)
        # MediaForge's run changed: a `forge_run` notice, at most one a second (forge_run.py).
        forge.when_ready(self._forge_ready_for_runs)
        # The user's own film and series folders, once switched on (Settings; `run` from the
        # UI), beside Plex or without it, in tables of their own (`db.folders`): read at the
        # start, every 6 hours and after MediaForge moves something into them (once Forge runs).
        self.folder_library = FolderLibraryService(
            settings, db.library_files, db.folders, tmdb, library, plex=self.plex
        )
        self.folder_library.on_had_changed = functools.partial(
            self.notices.post_library_changed, "folders"
        )
        forge.when_ready(self._forge_ready_for_folders)
        # Set up my library (app/services/library_setup.py): one folder with Downloads, Series and
        # Movies, and the folder lists, MediaForge's sorting and the torrent program's folder set.
        self.library_setup = LibrarySetup(
            settings, self.folder_library, forge, torrent_app, remote
        )
        # MediaForge's one-time carry added a destination to the folder lists: checked soon
        # (asked at once: a start that fails after the carry won't carry again).
        forge.when_folders_added(self.folder_library.check_soon)
        # The Companion app's way in, on the home network; off until turned on in Settings
        # (`run` from the UI). What it may ask besides pairing comes from `routes_factory`.
        grabbed_films = GrabbedFilms(self.download_status)
        suggestions = Suggestions(library, self.watchlist, discovery, self.profiles, settings)
        shortlist = Shortlist(settings, self.profiles, suggestions, plex_film=self._plex_film)
        # The phone's search: films and series by name, also what the library hasn't; what it
        # found (by TMDB id, this run only) is what PhoneDownloads may fetch and /v1/follow follow.
        find = PhoneFind(
            library,
            self.watchlist,
            discovery,
            downloads,
            self.profiles,
            suggestions,
            settings=settings,
            plex=self.plex,
            files=db.library_files,
            status=self.download_status,  # its `latest` only: a download's `progress`
            on_film=self.film_posters.learn,
        )
        # ▶ Play's and Send to phone's keys for the info windows, found as the window finds them.
        play_keys = PlayKeys(self.playback, self.plex.titles)

        async def library_titles() -> list[LibraryTitle]:
            """What Plex has, then what the folders have (the one search's library group)."""
            had = [LibraryTitle(title, "plex") for title in await self.plex.titles()]
            if folders_on(settings.current):
                had += [LibraryTitle(title, "folders") for title in await db.folders.titles()]
            return had

        search_all = PhoneSearchAll(find, discovery, settings, self.profiles, library_titles)
        find.episode_keys = play_keys
        # The video tools (ffmpeg, ffprobe, yt-dlp) come with AirGrabber: install.ps1 gets them,
        # and a copy without them fetches them in the background after its start (`run` from
        # the UI; app/services/media_tools.py). MediaForge's trailers fetch through it too.
        self.media_tools = MediaTools(tools_folder(paths), http)
        # AirGrabber's own Prowlarr (app/services/builtin_prowlarr.py): fetched and started in the
        # background while this PC has none of its own; once it answers, the automatic setup
        # connects AirGrabber to it and adds the curated sites.
        self.builtin_prowlarr = BuiltInProwlarr(
            paths,
            settings,
            http,
            ready=self._builtin_prowlarr_ready,
            # The automatic switch to its own (a day of a dead Prowlarr on this PC) says so once,
            # as a kept notice the released apps show as text (the generic title + text one).
            announce=lambda text: self.notices.post("forge", title="Prowlarr", text=text),
            # A Prowlarr that works and holds only AirGrabber's own sites is moved to ours (the address changes only
            # once ours answers and has its sites, and not while a search runs through the old one).
            mover=prowlarr_setup,
            busy=search.prowlarr_busy,
        )
        prowlarr_setup.attach_builtin(self.builtin_prowlarr)
        problem_report.set_live_facts(self.builtin_prowlarr.report_facts)  # how Prowlarr stands, in about.txt
        # AirGrabber's own FlareSolverr (app/services/builtin_flaresolverr.py, owner's OK 2026-12-18): nothing
        # is fetched until Settings' "More sites" is switched on; then it runs beside the Prowlarr above, which
        # gets a proxy to it and the sites that need it (prowlarr_setup.attach_flaresolverr). Off takes them out.
        self.builtin_flaresolverr = BuiltInFlareSolverr(
            paths,
            settings,
            http,
            ready=prowlarr_setup.attach_flaresolverr,
            removed=prowlarr_setup.detach_flaresolverr,
            own_prowlarr=self._own_prowlarr,
        )
        self.builtin_flaresolverr.subscribe(
            state_notices(self.builtin_flaresolverr, self.notices.post_flaresolverr_changed)
        )
        search.prowlarr_starting(self._builtin_prowlarr_starting)
        search.prowlarr_trusts(self.builtin_prowlarr.trusts)
        # Windows' Smart App Control refusing them: one `video_tools_blocked` notice (the window
        # says it in its status bar too); the features that need them say it themselves.
        self._stop_blocked_notice = self.media_tools.when_blocked(
            functools.partial(self.notices.post, "video_tools_blocked")
        )
        # A download of them started, moved or ended, whoever asked: `video_tools`, at most one a
        # second (forge_extras.py).
        self._tools_notices = NoticeThrottle(self.notices.post_video_tools)
        self._stop_tools_notice = self.media_tools.when_changed(self._tools_notices.changed)
        # Phone-sized copies of 4K films, made on this PC's graphics card (NVIDIA, Intel, AMD),
        # else its processor, with the video tools' ffmpeg (app/services/phone/copies.py); the
        # phone asks, or Send to phone does. A folder library film's (Downloaded's, beside Plex
        # too) is made from its own file that is there now (no fetch).
        copies = PhoneCopies(
            self.plex,
            paths.root / COPIES_FOLDER,
            self.media_tools.ffmpeg_bin,
            local_source=functools.partial(_own_file, self.folder_playing),
            missing_text=self.media_tools.missing_text,
            poster=poster_finder(discovery.movie, self._plex_film),
        )
        # Send to phone (the Library page) and each phone's menu of what it holds.
        self.phone_sends = PhoneSends(settings, copies=copies)
        copies.use_sends(self.phone_sends)  # the desktop app's list of copies, and its Cancel
        # Tools that came after the start: the encoders tried, the waiting copies made.
        self.media_tools.when_fetched(functools.partial(_tools_arrived, copies, self.phone_sends))
        # The folder library for a Companion that knows it, whenever the folders are on (without
        # Plex its library, beside Plex its Downloaded section): the films and shows, a title's
        # details and a show's episodes, with the phone's own person's places.
        # Cast sound streams for Cast TVs (app/services/phone/cast_stream.py): the picture copied,
        # the sound made AAC by the video tools' ffmpeg, from the file as ▶ Play finds it on this
        # PC (a folder video's as the copies' own file); served by the play link server under /c/.
        # What plays on a TV, for every app's remote (now_playing.py); a cast sound stream keeps its note alive.
        playing = NowPlaying(self.notices.post_now_playing_changed)
        # Which video a player says it plays (the window's, a phone's, Beam), for "Move to …" (playing_now.py).
        self.playing_now = PlayingNow()
        cast = CastStreams(
            self.plex,
            self.playback,
            self.media_tools.ffmpeg_bin,
            own_file=functools.partial(_own_cast_file, self.folder_playing),
            missing_text=self.media_tools.missing_text,
            addresses=this_pcs_addresses,
            streaming=playing.streaming,
        )
        # Play links (plain http) to a folder video for the phone's player and TVs: one set,
        # made by the library's route, served by the server the phone connection runs.
        play_links = PlayLinks(cast=cast)
        cast.use_links(play_links)  # the original file's links for a TV (`/v1/cast-link`)
        phone_library = PhoneLibrary(
            settings,
            self.folder_playing,
            db.library_files,
            db.watch_places,
            discovery,
            tmdb,
            play_links=play_links,
            probe=cast.quick_probe,  # a play link's codecs, by the video tools' ffprobe
            addresses=this_pcs_addresses,  # a caller on this PC gets the PC's home address
            pairs=self.plex_library.pairs,  # the one list's: which titles Plex has too
        )
        self._phone_library = phone_library  # closed in aclose()
        self.phone_forge = PhoneForge(forge, self.profiles)  # closed in aclose()
        # The hidden server's stop / restart for the desktop app on this PC (app/server_mode.py
        # attaches it on a Windows PC's server only).
        self.server_control = ServerControl(busy_with=self._busy_with)
        # The desktop app's way back to the old window (app/services/phone/way_back.py).
        self.way_back = WayBack(INSTALL_DIR, self.server_control)
        # "Install AirGrabber again" (Settings › Updates & backup, `POST /v1/windows/reinstall`): the installer's
        # own window, then AirGrabber ends (the hidden server's stop, or the window's quit it attaches).
        self.reinstall = ReinstallService(
            settings,
            self.updates,
            self.server_control.stop_soon,
            lambda: self.server_control.offered,
            data_dir=paths.root,
        )
        # The check after an update (`app/services/self_check.py`, contract docs/companion/2026-12-28-check-after-update-contract.md):
        # once per version, a minute after the first start, on Windows' installed copies only (the owner's test copy
        # looks only at VLC and qBittorrent: it shares its shortcuts and registry names with the real one).
        self.self_check = self._make_self_check(settings, forge, paths)
        # The desktop app (stage 5): fetched for the version this release names, put in place
        # while it is closed (app/services/desktop_app.py); an update fetches its own first.
        self.desktop_app = DesktopAppService(http, INSTALL_DIR, paths.root, server_start=start_command)
        self.updates.before_staging = self.desktop_app.fetch_for_update
        # The phone app this PC hands its phones: fetched as this release names it (the test
        # copy's folder is filled by hand).
        self.phone_app = PhoneApp(http, paths.phone_app, INSTALL_DIR)
        # Settings in the app, page 1: Plex's sign-in, server and libraries (closed in aclose()).
        self.phone_plex = PhonePlex(
            self.plex,
            changed=self.notices.post_plex_changed,
            known_folders=lambda: [*settings.current.series_folders, *settings.current.film_folders],
            welcoming=lambda: welcome_open(settings.current),
        )
        # My shows' tools: check now, the gaps, importing (closed in aclose()).
        self.phone_shows_tools = PhoneShowsTools(
            library,
            self.download_queue,
            self.auto_download,
            self.sonarr,
            self.airdates,
            self.profiles,
            self.notices.post,
        )
        # The tablet's My shows (shows.py), by TMDB id: the list, the switch and unfollowing
        # answer without a library too; "Download missing" needs one (`_needs_library`).
        # What the tracking pages hand out is remembered by find, so /v1/follow can follow it again.
        shows = PhoneShows(
            library,
            self.download_queue,
            self.profiles,
            find.remembering(discovery.show_tmdb_id),
            runs_changed=self.notices.post_missing_run,
        )
        # Downloads that stopped moving: the window or the server swaps them (stuck_downloads.py),
        # and the journey shows what the same watch knows.
        self.stuck_watch = StuckWatch()
        phone_downloads = PhoneDownloads(
            library,
            self.watchlist,
            search,
            downloads,
            self.quick_download,
            settings,
            self.profiles,
            grabbed_films,
            suggestions,
            find=find,
            # Library's Upgrade: a Plex film below 1080p, or a folder-only one (upgrade.py).
            upgrades=upgradable(self.plex.titles, self._folder_films),
            # The Downloads page's "Couldn't find automatically" Choose… (kind given_up).
            given_up=self.given_up.listing,
            # What the Downloads page lists now: a release's "You have this one" (had_release.py).
            page=lambda: self.download_status.latest.entries if self.download_status.latest else (),
            # "Choose another…" on a download still in the program: the old one goes once the new
            # is sent (replace_download.py), told as a swap (`stuck_swapped`, the bell).
            replacer=DownloadReplacer(
                self.download_status,
                self.stuck_watch,
                lambda entry: self.notice_ids.post_entry("stuck_swapped", entry),
                flagged=lambda entry: journey_titles.flagged(entry),
                swap=lambda entry: self.audio_flags.ask_swap(entry.moved_to.videos)
                if entry.moved_to is not None
                else None,
            ),
        )
        phone_watchlist = PhoneWatchlist(
            self.watchlist,
            find,
            self.profiles,
            # The window's card words: "Downloaded 17 Nov" only with a library, not under
            # the cover's library mark (watchlist_words.py).
            has_library=lambda: library.has_library,
            films=library.plex_films,
        )
        # The Library page's genre filter: TMDB's genres of the titles (closed in aclose()).
        self._genre_book = GenreBook(
            tmdb, lambda: discovery.has_tmdb_key, path=paths.root / GENRES_FILE
        )
        self.plex.subscribe_genres(self._genre_book.use_plex)  # Plex's own tags, as it is checked
        # The Library page's Length and Rating filters: Plex's film lengths, TMDB's runtimes and ratings by id.
        self._fact_book = FactBook(
            tmdb, lambda: discovery.has_tmdb_key, path=paths.root / FACTS_FILE
        )
        self.plex.subscribe_lengths(self._fact_book.use_plex)
        # What Plex says was watched of each title, for the "For you" rows (in memory only).
        self._watch_book = WatchBook()
        self.plex.subscribe_watched(self._watch_book.use_plex)
        # What look A shows on a card: story, scene picture, genres, rating, length (`details=1`).
        card_details = CardDetails(self._fact_book, self._genre_book)
        shortlist.use_details(card_details)
        # "Check now" on the Library page, and the folders read again when a folder video's file is gone.
        self._library_check = LibraryCheck(
            self.plex, self.folder_library, self.notices.post_library_page
        )
        phone_library.on_file_gone = self._library_check.file_gone
        phone_library_page = PhoneLibraryPage(
            self.plex_library,
            self.profiles,
            self._genre_book,
            facts=self._fact_book,
            watched=self._watch_book,
            marks=self.folder_playing,
            details=card_details,
            check=self._library_check,
        )
        # "Ask first" (approvals.py): what a person who may only ask would do waits on the PC
        # until a manager approves it, from a device or the window.
        self.approvals = Approvals(db.requests, self.profiles, self.notices.post)
        asking = Asking(self.approvals, self.profiles)
        asked_routes: dict[tuple[str, str], Route] = {
            **phone_downloads.routes(),
            **shows.routes(),
            **self.phone_shows_tools.routes(),
            **phone_watchlist.routes(),
            **phone_library_page.routes(),
            **find.routes(),
        }
        asking.guard(
            asked_routes,
            {
                **phone_downloads.asks(),
                **shows.asks(),
                **self.phone_shows_tools.asks(),
                **phone_watchlist.asks(),
                **phone_library_page.asks(),
                **find.asks(),
            },
        )
        # MediaForge's History › Activity for the desktop app; counts its lines once Forge runs.
        self._forge_activity = PhoneForgeActivity(forge)

        def offer_films(films: Sequence[Movie]) -> None:
            """The calendar's popular films, kept as found: for the watchlist's ★ and Download."""
            find.offer_films(films)
            suggestions.remember(films=films)

        async def needs_you_keys() -> frozenset[str]:
            """The journey's titles that need the person (Coming up's `needs_you`); `journey_titles`
            and `downloads_page` are made below, before the first ask."""
            overview = await downloads_page.overview()
            found = await journey_titles.titles(overview)
            return frozenset(one.key for one in found if one.group == "needs_you")

        # Browsing and downloading answer without a library too (2026-12-11), as the window's
        # calendar, search and title pages do; what is about what's had stays below.
        browse_routes: dict[tuple[str, str], Route] = {
            **ComingUp(
                library,
                self.watchlist,
                self.download_status,
                downloads,
                self.quick_download,
                self.download_queue,
                self.profiles,
                grabbed_films,
                tmdb_id_of=find.remembering(self.discovery.show_tmdb_id),
                folders_only=lambda: folders_only(settings.current),
                needs_you=needs_you_keys,
                backdrops=Backdrops(discovery),
                calendar=CalendarFilms(
                    self.watchlist,
                    discovery,
                    library,
                    settings,
                    offer=offer_films,
                ),
            ).routes(),
            **phone_downloads.routes(),
            # The actor page: a person's films and series, listed (and found) as find's results.
            **PhonePerson(find, discovery, self.profiles).routes(),
            # The title page: any TMDB film's or series' details, as find's result (and found).
            **PhoneTitle(
                find,
                discovery,
                tmdb,
                self.profiles,
                play_keys,
                # A film TMDB deleted that is on the person's list: its saved copy (title.py).
                stored_film=on_list(self.watchlist),
                settings=settings,  # `similar` leaves out what Settings hides
            ).routes(),
            **FilmSeries(discovery.film_series).routes(),
        }
        phone_routes: dict[tuple[str, str], Route] = {
            **suggestions.routes(),
            # The window's Library page and Continue watching (library_page.py), for the desktop app.
            **phone_library_page.routes(),
            **shortlist.routes(),
            **self.phone_sends.routes(),
            # Send to phone for another phone, and what's on it (a manager's device).
            **PhoneSendTo(settings, self.phone_sends, self.plex, self.folder_playing).routes(),
            **phone_library.routes(),
            **shows.missing_routes(),
        }
        phone_routes = {**phone_routes, **copies.routes(), **cast.routes(), **playing.routes()}
        # Move to …: a film, show, season or episode to another place of the person's (move_to.py): the places
        # (the first filled from MediaForge's rules), which files, and MediaForge's own move behind it.
        self.move_places = MovePlaces(settings, forge_rules(forge), self.playback)

        def held(unit: Unit) -> bool:
            """A player, a cast, a play link or a phone copy holds one of the unit's files."""
            paths = [copy.path for copy in unit.copies]
            return (
                self.playing_now.playing(unit.keys)
                or not playing.videos().isdisjoint(unit.keys)
                or play_links.in_use(paths)
                or cast.in_use(paths)
                or copies.working_on(unit.keys)
            )

        async def moved_title(what: What) -> str:
            if what.kind == "movie":
                found = await self.playback.film(what.tmdb_id)
                return found.title if found is not None else ""
            wanted = [one for one in await self.playback.plex_titles() if one.kind == "show" and one.tmdb_id == what.tmdb_id]
            return wanted[0].title if wanted else ""

        def moved_notice(job: Job, person: int) -> None:
            self.notices.post(
                "moved_to", for_person=person, state=job.state, moved=job.moved, title=job.title, place=job.place
            )

        def moved_something() -> None:
            self.folder_library.check_soon()
            self.notices.post_library_changed("folders")

        self._move_engine = forge_engine(forge)
        self.move_to = MoveToService(
            self.move_places,
            FilesOf(self.folder_playing, self.plex, self.playback),
            self._move_engine,
            held,
            title_of=moved_title,
            on_finished=moved_notice,
            after_move=moved_something,
            ledger=paths.root / MOVE_TO_FILE,
        )
        phone_routes.update(PhoneMoveTo(self.move_places, self.move_to).routes())
        # Delete files (delete_files.py): a title's files from the downloads, Plex or both, into MediaForge's Deleted
        # folder for 30 days (put back, or ended for good). The "deleted on purpose" marks keep every automatic
        # download from fetching it again (deleted_marks.py); a put-back, History's Undo too, takes them away.
        self.deleted_marks = DeletedMarks(db.library)
        self.downloads.use_picked(self.deleted_marks.picked)  # the person's own Download click ends a title's marks
        self._delete_scans: set[asyncio.Task[None]] = set()

        def deleted_notice(job: Job, person: int) -> None:
            if job.moved:
                self.notices.post(
                    "files_deleted", for_managers=True, title=job.title, count=job.moved, bytes=job.bytes
                )

        def deleted_something(left: tuple[str, ...]) -> None:
            self.notices.post("deleted_changed")
            self.folder_library.check_soon()
            self.notices.post_library_changed("folders")
            if left:
                task = asyncio.get_running_loop().create_task(self._plex_scan_after_delete(left))
                self._delete_scans.add(task)
                task.add_done_callback(self._delete_scans.discard)

        self.delete_files = DeleteService(
            FilesOf(self.folder_playing, self.plex, self.playback),
            forge_deleter(forge),
            held,
            self.deleted_marks,
            title_of=moved_title,
            on_finished=deleted_notice,
            after_change=deleted_something,
            ledger=paths.root / DELETE_FILES_FILE,
        )
        self.deleted_look = DeletedLook(self.delete_files)
        forge.when_ready(lambda started: setattr(started.deleted, "on_put_back", self._forge_put_back))
        phone_routes.update(PhoneDeleteFiles(self.delete_files).routes())
        # Stage 4: what a device's player plays (its file or a play link, where to start, the
        # show's episodes) and where it got to (Plex's timeline, the folders' places).
        self._track_book = TrackBook(cast.quick_streams, path=paths.root / TRACKS_FILE)
        play = PhonePlay(
            lambda: settings.current,
            self.plex,
            self.folder_playing,
            self.playback.locate,
            functools.partial(_own_cast_file, self.folder_playing),
            play_links,
            # MediaForge's subtitle finder for the player's "Find subtitles", once it runs.
            subtitles=lambda: forge.services.subtitles if forge.services is not None else None,
            # The standalone player's file mode: this run's secret from this-pc.json (this_pc.py).
            file_secret_ok=lambda secret: self.phone.file_secret_ok(secret),
            addresses=this_pcs_addresses,
            # A folder episode's length by ffprobe, to take its Plex twin's intro / credits times.
            length_of=functools.partial(_file_length_ms, cast.quick_probe),
            # A folder video's own sound and subtitle languages, read in the background for the title page.
            track_book=self._track_book,
            playing=self.playing_now,
            # A film made in another language keeps its own sound (start_audio.py; owner 2026-12-29).
            original_language=self._original_language_of,
        )
        play.on_file_gone = self._library_check.file_gone
        phone_routes.update(self._library_check.routes())
        phone_routes.update(play.routes())
        # Who's who when you pause (whos_who.py): the cast and what is said in the subtitles, read ahead while
        # the video plays, only for an app that asks for it.
        self._whos_who = WhosWho(
            play.who_context,
            self._cast_for_whos_who(tmdb),
            play.sidecars_beside,
            cast.quick_streams,
            self._ffmpeg_for_whos_who,
            lambda: ("en", *settings.current.subtitle_languages),
            apps=playing,
        )
        play.whos_who = self._whos_who
        phone_routes.update(self._whos_who.routes())
        # Send to the TV app (tv_orders.py): a phone sends a film to a TV that has the app, which plays it as that person;
        # a closed app is opened through the TV's own remote service once linked (tv_link). The link's key is this PC's own.
        self._tv_link = TvLink(paths.root)
        self._tv_orders = TvOrders(
            self.profiles, playing, play.can_play, self._tv_link, self.notices.post_tv_order
        )
        play.tv_orders = self._tv_orders
        self.notices.watching = self._tv_orders.watching
        # Settings in the app, page 2: the built-in sites, Prowlarr, words and groups to skip.
        # Quality & sources' sites, and its Prowlarr panel (status and Install).
        search_sites = PhoneSearchSites(settings, search, self.prowlarr_setup, resting=search.resting_minutes)
        # Page 3: the folders (the folder library's lists, counting, finished downloads).
        phone_folders = PhoneFolders(
            settings,
            self.folder_library,
            destinations=lambda: (
                forge.services.destinations if forge.services is not None else None
            ),
        )
        # Page 4: the download program (where a Download goes, the remote program's form).
        download_program = PhoneDownloadProgram(settings, remote)
        # The PC's Downloads page: the grabs and the program's tasks, the queue, the give-ups.
        # The torrent program's page (pc_settings.py); Settings' Overview reads its look too.
        torrent_app_routes = PhoneTorrentApp(self.torrent_app)
        downloads_page = PhoneDownloadsPage(
            self.download_status,
            self.download_queue,
            self.given_up,
            self.download_again,
            functools.partial(block_group, settings),
            # A row's show's TMDB id (what opens its window), remembered for find's routes.
            tmdb_id_of=find.remembering(self.discovery.show_tmdb_id),
        )
        # Settings › Sources' "More sites": AirGrabber's own FlareSolverr (flaresolverr.py).
        phone_flare = PhoneFlareSolverr(
            self.builtin_flaresolverr, lambda: settings.current.flaresolverr_on
        )
        # The download journey (journey.py): each title of the last days and where it is.
        titles = journey_titles = Journey(
            schedule=db.library,
            had=library,
            watchlist=db.watchlist,
            given_up=self.given_up.listing,
            queued=lambda: self.download_queue.running + self.download_queue.waiting,
            sorting=forge_sorting(forge),
            refused=functools.partial(self.notice_store.kept, "program_caught"),
            auto_paused=lambda: self.auto_download.paused(),
            wait=lambda: timedelta(hours=settings.current.auto_wait_hours),
            now=lambda: datetime.now().astimezone(),
            stuck=self.stuck_watch,
            swap_hours=lambda: settings.current.stuck_swap_hours,
            audio=self.audio_flags,
            originals=self.original_languages,
            dismissed=self.journey_dismissed,
            posters=self.film_posters.of,
        )
        journey = PhoneJourney(
            titles, downloads_page.overview, self.profiles, tmdb_ids=downloads_page.tmdb_ids
        )
        # "… is ready to watch" for the bell, after a check of the downloads or the library.
        ready = ReadyWatch(
            titles, lambda: self.download_status.latest, self.notice_store, self.notices.post
        )
        self.ready_watch = ready
        self.download_status.subscribe(ready.heard)
        self.notices.subscribe(
            lambda notice: ready.heard() if notice.kind == "library_changed" else None
        )
        # A film leaves its person's followed list once it is really ready (when they ask: Settings'
        # `remove_ready_films`), heard from the same news; the journey's own "ready" decides.
        self.ready_films = ReadyFilms(
            titles,
            lambda: self.download_status.latest,
            people=lambda: settings.current.remove_ready_films,
            lists=lambda person: db.watchlist.entries(profile_id=person),
            remove=lambda movie_id, person: self.watchlist.remove(movie_id, profile_id=person),
            exists=lambda person: self.profiles.get(person) is not None,
            has_library=lambda: library.has_library,
        )
        self.download_status.subscribe(self.ready_films.heard)
        self.notices.subscribe(
            lambda notice: self.ready_films.heard() if notice.kind == "library_changed" else None
        )
        settings.subscribe(self.ready_films.on_settings)
        bell = PhoneBell(
            self.notice_store,
            waiting=self.approvals.waiting,
            sorting=forge_sorting(forge),
            resting=search.resting,
            built_in=lambda: sum(name not in settings.current.disabled_indexers for name, _label in BUILT_IN_SITES),
            prowlarr=lambda: self.prowlarr_setup.status(),
            post=self.notices.post,
        )
        phone_away = PhoneAway(lambda: self.away)
        # The first-start conversation's place, what is found on this PC, sorting as one answer.
        phone_setup = PhoneSetup(
            settings,
            changed=self.notices.post_setup_changed,
            forge=forge,
            plex_signed_in=lambda: self.plex.connected,
            has_library=lambda: self.phone.has_library,
            phone_on=lambda: self.phone.on,
            torrent=torrent_app_routes.state,
        )
        # The first start's "First shows", from TVMaze alone (setup_shows.py).
        setup_shows = PhoneSetupShows(library, self.profiles)
        # MediaForge needs no library, as in the window: its pages answer without one too.
        forge_routes: dict[tuple[str, str], Route] = {
            **self.phone_forge.routes(),
            # MediaForge's pages: move what waits, add files, the rules, History and Undo.
            **PhoneForgePages(forge).routes(),
            # CC ▾, Leave it alone ▾ and the preset card (forge_more.py), for the desktop app.
            **PhoneForgeMore(forge).routes(),
            # MediaForge's progress dock on every page (forge_run.py), for the desktop app.
            **PhoneForgeRun(forge).routes(),
            # MediaForge's queue as the window's bands (forge_rows.py), for the desktop app.
            **PhoneForgeRows(forge).routes(),
            # MediaForge's History › Activity lines (forge_activity.py), for the desktop app.
            **self._forge_activity.routes(),
            # Settings › Sorting's Ignored and AirGrabber's downloads boxes (forge_sorting.py).
            **PhoneForgeSorting(forge).routes(),
            # Look for new downloads now, the rule editor's preview, the video tools' question.
            **PhoneForgeExtras(forge).routes(),
        }
        # `/v1/settings`, filled once the service is there (below): read at a start.
        settings_routes: dict[tuple[str, str], Route] = {}
        self.phone = PhoneService(
            settings,
            paths,
            self.profiles,
            plex_servers=lambda: self.plex.known_servers,
            routes_factory=lambda: asking.apply(phone_routes),
            # My shows and Settings' pages answer without a library too: the Plex page is how
            # a fresh server gets one. So do the first start's: Settings, following a show and
            # what AirGrabber says it did (`/v1/events`).
            library_free_routes=lambda: asking.apply({
                **shows.library_free_routes(),
                **find.routes(),
                **search_all.routes(),
                **browse_routes,
                **settings_routes,
                **self.notices.routes(),
                **self._tv_orders.routes(),
                **self.phone_plex.routes(),
                **search_sites.routes(),
                **phone_folders.routes(),
                **download_program.routes(),
                **downloads_page.routes(),
                # Paste a magnet link on the Downloads page (add_magnet.py): no library needed.
                **PhoneAddMagnet(self.magnet_paste).routes(),
                **journey.routes(),
                **bell.routes(),
                **self.server_control.routes(),
                **self.way_back.routes(),
                **phone_flare.routes(),
                **PhonePeople(self.profiles).routes(),
                **phone_watchlist.routes(),
                # The rest of the PC's Settings for the desktop app (pc_settings.py): the torrent
                # program, the phone connection's switch and code, Windows, the subtitle quota.
                **torrent_app_routes.routes(),
                **PhonePhoneConnection(lambda: self.phone).routes(),
                **PhoneWindows(
                    settings,
                    forge,
                    restart=self.server_control.restart_soon,
                    reinstall=self.reinstall,
                    check=self.self_check,
                ).routes(),
                **PhoneSubtitleQuota(forge).routes(),
                # The window's Discover and Movies shelves (discover.py), for the desktop app.
                **PhoneDiscover(
                    discovery, library, self.watchlist, self.profiles, suggestions, find, settings
                ).routes(),
                # The four "For you" rows that replace "Because you follow …" (for_you.py).
                **PhoneForYou(
                    self.plex_library,
                    self.folder_playing,
                    self._watch_book,
                    self._genre_book,
                    library,
                    lambda: self.news.store,
                    discovery,
                    find,
                    self.profiles,
                    tmdb_id_of=find.remembering(discovery.show_tmdb_id),
                    details=card_details,
                ).routes(),
                **PhonePc(
                    self.updates, settings, self.server_control, lambda: self.phone.run_mode
                ).routes(),
                **PhoneAccounts(settings, discovery, forge).routes(),
                **phone_away.routes(),
                **phone_setup.routes(),
                **setup_shows.routes(),
                **forge_routes,
                **PhoneBackup(self.backup).routes(),
                **self.phone_shows_tools.routes(),
                **PhoneReport(paths.logs, paths.root, __version__).routes(),
                # The standalone player's Find subtitles for a file from Explorer (no token: play.py).
                **play.file_routes(),
                # Set up my library… on this PC (pc_library.py), for the desktop app.
                **PhoneLibrarySetup(self.library_setup, self.notices.post_library_setup).routes(),
                # "Send to the developer…" and the reports folder (report_send.py), for the desktop app.
                **PhoneReportSend(self.report_drop).routes(),
                # Settings → Overview's cards, as the window makes them (overview.py).
                **PhoneOverview(
                    settings,
                    version=lambda: self.updates.current,
                    torrent=torrent_app_routes.state,
                    plex=self.plex,
                    folders=self.folder_library,
                    forge=forge,
                    startup=RealStartup(),
                    windows=on_windows,
                ).routes(),
                # The window's look and page choices, shared with the desktop app (looks.py).
                **PhoneLooks(settings).routes(),
                # The window's band and status bar (frame.py), for the desktop app.
                **PhoneFrame(
                    self.spotlight,
                    library,
                    self.profiles,
                    self.updates,
                    lambda: self.phone.available
                    and self.phone.has_library
                    and bool(self.phone.phones()),
                    discovery.show_tmdb_id,
                ).routes(),
                # The news band (news.py): what is new about what the device's person follows.
                **PhoneNews(self.news, self.spotlight, self.profiles, discovery.show_tmdb_id).routes(),
                **PhoneRequests(self.approvals).routes(),
                **PhoneAppRoutes(self.phone_app).routes(),
            }),
            sends=self.phone_sends,
            copies=copies,
            play_links=play_links,
            cast=cast,
            # A Public network or a firewall rule blocking "Python": the page's hint.
            network_check=check_network,
        )
        self.phone.phone_app = self.phone_app
        self._tv_orders.attach(self.phone)
        self.phone.on_asked = self._tv_orders.heard
        # The phone's Settings screen (/v1/settings): a few shared settings, through the store
        # the Settings window uses, and the phone's own name and person, as Settings changes
        # them (`change_phone`; added now the service is there: its routes are read at a start).
        self.phone.server_control = self.server_control
        self.phone.reinstall = self.reinstall
        self.phone.update_channel = lambda: self.updates.channel_offered
        self.phone.self_check = self.self_check
        self.phone.magnets = self.magnet_paste
        self.phone.delete_available = lambda: self.delete_files.available
        # `DesktopApp` set during this run (a first start): the phone server answers the desktop app
        # at once (127.0.0.1, this-pc.json), no restart needed.
        self.desktop_app.on_marked = self.phone.desktop_app_marked
        self.phone.desktop_update = self.desktop_app.hello
        self.phone.desktop_version = self.desktop_app.release_version
        self.phone.way_back = self.way_back.hello
        self.phone.flaresolverr = phone_flare.body
        phone_settings = PhoneSettings(settings, self.profiles, self.phone.change_phone)
        settings_routes.update(phone_settings.routes())
        # "Use it away from home" (app/services/away): the helper on the person's own Tailscale
        # network; it reaches the phone server through the server's ingress door.
        self.away = AwayService(
            settings,
            paths,
            http,
            ingress=self.phone.open_ingress,
            changed=self.notices.post_away_changed,
        )
        self.phone.away_hello = phone_away.hello
        self.phone.setup_hello = phone_setup.hello
        self.phone.away_hosts = self.away.hosts

    @classmethod
    async def create(cls, paths: AppPaths) -> Services:
        async with contextlib.AsyncExitStack() as cleanup:  # unwinds only if creation fails
            db = await Database.open(paths.database)
            cleanup.push_async_callback(db.close)
            http = httpx.AsyncClient(
                timeout=httpx.Timeout(10.0, connect=5.0),
                follow_redirects=True,
                headers={"User-Agent": USER_AGENT},
            )
            cleanup.push_async_callback(http.aclose)
            settings = await SettingsService.load(db.settings)
            await clear_hidden_client_only(settings)  # before anything reads it
            tvmaze = TVMazeClient(http)  # one client, so library and discovery share its limits
            library = LibraryService(db.library, db.history, tvmaze, settings=settings)
            # Read on every request, so a key changed in Settings applies at once.
            tmdb = TMDBClient(
                http, api_key=lambda: settings.current.tmdb_api_key.get_secret_value()
            )
            discovery = DiscoveryService(
                tmdb,
                tvmaze,
                library,
                release_dates=paths.root / RELEASE_DATES_FILE,
                hidden=lambda: hidden_from(settings.current),
            )
            _clear_discovery_on_key_change(settings, discovery)
            images = ImageCache(http, paths.posters)
            # Reads the program, its address and account from the settings on every call; starts
            # the qBittorrent on this PC that AirGrabber set up when it isn't running.
            remote = RemoteDownloads(
                settings,
                starter=QBittorrentStarter(
                    find_exe=qbittorrent_executable,
                    # Its Web UI set up again before a start when it isn't in qBittorrent's
                    # settings (carried over from the Store's Python, 2026-12-01).
                    prepare=functools.partial(restore_web_ui, settings),
                ),
            )
            downloads = DownloadService(http, db.history, settings, remote, paths.torrents)
            # The Prowlarr address and key are read from the settings on every call.
            search = TorrentSearchService(
                default_indexers(
                    http,
                    prowlarr_url=lambda: settings.current.prowlarr_url,
                    prowlarr_api_key=lambda: settings.current.prowlarr_api_key.get_secret_value(),
                ),
                settings,
                names=ShowNames(tvmaze, tmdb),  # a namesake is taken only when known to be the show
            )
            services = cls(
                db,
                http,
                settings,
                library,
                images,
                discovery,
                downloads,
                remote,
                search,
                UpdateService(http, databases=paths.databases, data_dir=paths.root),
                # Connects a Prowlarr on this PC and adds public sites to it (once).
                ProwlarrSetupService(http, settings),
                # qBittorrent's setup, with AirGrabber's copy of its qBittorrent theme; it may
                # point AirGrabber at qBittorrent's Web UI (the settings), and links an
                # installed qBittorrent for torrents when nothing else is set (the linker).
                TorrentAppService(
                    qbittorrent=QBittorrentSetup(theme=ThemeFolder.in_data_dir(paths.root)),
                    settings=settings,
                    linker=QBittorrentLinker(),
                ),
                # Forge shares the HTTP client, the TMDB client (its own names language) and
                # the poster cache; nothing of it is imported or opened until it starts.
                # What AirGrabber downloaded itself, MediaForge names without asking.
                forge=ForgeRuntime(
                    paths,
                    http,
                    tmdb,
                    images,
                    settings,
                    fetch_tools=True,
                    grabbed=GrabbedTitles(
                        db.history, db.library.get_show, discovery.show_tmdb_id
                    ).tmdb_id,
                ),
                paths=paths,
                tmdb=tmdb,
            )
            await services.profiles.load()  # also the selected person's watchlist
            await services.downloads.learn_groups()  # the groups whose grabs were kept
            await services.torrent_app.refresh_qbittorrent_theme()  # after an update: new files
            cleanup.pop_all()
        return services

    async def _folder_films(self) -> list[PlexTitle]:
        """The folder library's films of its last check; none while the folders are off (upgrade.py)."""
        if not self.folder_playing.on:
            return []
        return [one for one in await self.folder_playing.titles() if one.kind == "movie"]

    async def _plex_film(self, key: str) -> int | None:
        """A Plex film's TMDB id by its ratingKey, as Plex's last check stored it (the
        shortlist's one row per film)."""
        found = await self._db.plex.titles_by_key([("movie", key)])
        title = found.get(("movie", key))
        return title.tmdb_id if title is not None else None

    @property
    def station(self) -> RemoteDownloads:
        """The older name of `remote`; main_window.py still passes it to Settings."""
        return self.remote

    def _forge_ready_for_runs(self, started: ForgeServices) -> None:
        """Every change of MediaForge's run (its dock's state) becomes a `forge_run` notice, at most
        one a second, the last one always told (forge_run.py)."""
        throttle = NoticeThrottle(self.notices.post_forge_run)
        started.run_progress.subscribe(throttle.changed)
        # A band's library facts arrived: `forge_rows`, at most one a second (forge_rows.py).
        bands = NoticeThrottle(self.notices.post_forge_rows)
        started.queue_bands.subscribe(bands.changed)
        # Files added to the queue, taken off, renamed, answered: the same `forge_rows` notice.
        started.queue_events.subscribe(bands.changed)
        # Settings › Sorting's boxes changed: `forge_sorting`, at most one a second (forge_sorting.py).
        boxes = NoticeThrottle(self.notices.post_forge_sorting)
        started.sorting_boxes.subscribe(boxes.changed)
        # History › Activity got lines: `forge_activity`, at most one a second (forge_activity.py).
        activity = NoticeThrottle(self.notices.post_forge_activity)
        self._forge_activity.watch(started, activity.changed)

    def _forge_ready_for_subtitles(self, started: ForgeServices) -> None:
        """Every change of a CC ▾ request's rows becomes a `forge_subtitles` notice (forge_more.py)."""
        started.subtitle_requests.subscribe(self.notices.post_forge_subtitles)

    def _make_self_check(self, settings: SettingsService, forge: ForgeRuntime, paths: AppPaths) -> SelfCheck:
        """The check after an update, with its real Windows ports (`self_check_windows.py`, imported only here)."""
        from app import config, identity
        from app.services import updates
        from app.services.self_check_windows import WindowsPorts

        def applies() -> bool:
            """Windows, an installed copy (not the image, not a folder with `tests/`), and this PC does its own work."""
            return (
                sys.platform == "win32"
                and not config.in_image()
                and not updates.is_development_copy(INSTALL_DIR)
                and not settings.current.client_only
            )

        def told(items: list[str]) -> None:
            self.notices.post("self_check_missing", for_managers=True, items=",".join(items), count=len(items))

        def changed() -> None:
            self.notices.post("self_check_changed")

        return SelfCheck(
            paths.root / SELF_CHECK_FILE,
            __version__,
            WindowsPorts(lambda: settings.current, self.torrent_app, forge),
            applies,
            quiet=lambda: not identity.TEST_COPY,
            told=told,
            changed=changed,
        )

    def _forge_put_back(self, titles: Any) -> None:
        """MediaForge put files back by a road of its own (History's Undo): their "deleted on purpose" marks end."""
        marks = tuple(
            DeletedMark(
                kind="movie" if title.kind.value == "movie" else "episode", tmdb_id=title.tmdb_id,
                season=title.season, episode=title.episode, episode_end=title.episode_end,
            )
            for title in titles
        )
        self.delete_files.put_back_by_forge(marks)

    async def _plex_scan_after_delete(self, folders: tuple[str, ...]) -> None:
        """Plex is asked to scan the library folders a delete left files out of, then checked again (as after a move)."""
        try:
            asked = await self.plex.scan_folders(folders)
        except Exception as exc:  # the type only: a message could hold a path
            log.warning("Asking Plex to scan after a delete failed (%s)", type(exc).__name__)
            return
        if asked:
            self.plex.check_later(AFTER_SCAN_CHECK_S)

    def _forge_ready_for_folders(self, started: ForgeServices) -> None:
        """Forge started: the folder library hears its moves."""
        self.folder_library.attach(started.moves)

    def _ffmpeg_for_whos_who(self) -> Path | None:
        """The video tools' ffmpeg while it is there and Windows lets it run; else None."""
        ffmpeg = self.media_tools.ffmpeg_bin / FFMPEG
        return ffmpeg if not blocked() and ffmpeg.is_file() else None

    @staticmethod
    def _cast_for_whos_who(tmdb: TMDBClient) -> Callable[[str, int, int | None, int | None], Awaitable[Sequence[CastMember]]]:
        """TMDB's cast of a film, or of one episode (its regulars and guests)."""

        async def cast_of(kind: str, tmdb_id: int, season: int | None, episode: int | None) -> Sequence[CastMember]:
            if kind == "episode" and season is not None and episode is not None:
                return await tmdb.episode_cast(tmdb_id, season, episode)
            return await tmdb.cast(MediaType.MOVIE if kind == "movie" else MediaType.TV, tmdb_id)

        return cast_of

    async def _original_language_of(self, kind: MediaType, tmdb_id: int | None) -> str | None:
        """A title's own language for Play's `start_audio` (a video with no TMDB id: unknown)."""
        return await self.original_languages.get(kind, tmdb_id) if tmdb_id is not None else None

    async def aclose(self) -> None:
        self._stop_blocked_notice()
        self._stop_tools_notice()
        self._tools_notices.close()
        try:
            await self.move_to.aclose()  # a move under way is asked to stop (each file stays whole)
            await self.self_check.aclose()  # a check or a repair under way is stopped
            await self.delete_files.aclose()  # a delete under way is asked to stop (what went aside stays there)
            for scan in list(self._delete_scans):
                scan.cancel()
            await self.deleted_marks.aclose()
            # What still waits (or runs) is written down for the next start.
            await self.download_queue.aclose()
            await self.away.aclose()  # its helper stops before the door it comes in by
            await self.builtin_flaresolverr.aclose()  # its Chrome too
            await self.builtin_prowlarr.aclose()  # its Prowlarr ends with AirGrabber
            await self.phone.aclose()  # no phone is answered from here on
            await self.ready_watch.aclose()
            await self.ready_films.aclose()
            await self.notice_store.flush()  # what was posted is in the database before it closes
        finally:
            try:
                await self.phone_forge.aclose()  # its background reads stop waiting, whatever failed
            finally:
                try:
                    await self._phone_library.aclose()  # the one list's genre lookups
                    await self._library_check.aclose()  # a Plex check it started
                    await self._genre_book.aclose()  # the Library page's genre lookups
                    await self._fact_book.aclose()  # and its lengths' and ratings'
                    await self._track_book.aclose()  # a folder video's tracks being read
                    await self._whos_who.aclose()  # a subtitle track being read ahead
                    await self._tv_orders.aclose()  # an app being opened
                    await self._tv_link.aclose()  # a started link
                    await self.phone_plex.aclose()  # a code waited for, a check it started
                    await self.phone_shows_tools.aclose()  # a check now, an import
                finally:
                    await self._close_the_rest()

    def _busy_with(self) -> list[str]:
        """What a retiring server must not end in the middle of (server_control.py's `POST /v1/server/retire`)."""
        return busy_with(self.move_to, self.delete_files, self._move_engine)

    def _own_prowlarr_address(self) -> str | None:
        """Where this machine's own built-in Prowlarr answers (its config.xml's), None before its first start."""
        mine = self.builtin_prowlarr.local()
        return mine.base_url if mine is not None else None

    def _own_prowlarr(self) -> bool:
        """The Prowlarr AirGrabber uses is its own (a copy that brings its own, with no installed one and no
        address typed in): only then FlareSolverr has anything to help."""
        return self.settings.current.prowlarr_builtin and not self.builtin_prowlarr.foreign()

    def _builtin_prowlarr_starting(self) -> bool:
        """The connected Prowlarr is AirGrabber's own and isn't confirmed to be there (starting, stopped,
        or something else holds its port): searches leave it out meanwhile, so no search waits for it and
        the key goes nowhere (BuiltInProwlarr.trusts)."""
        url = self.settings.current.prowlarr_url
        return not self.builtin_prowlarr.trusts(url)

    async def _builtin_prowlarr_ready(self) -> bool:
        """AirGrabber's own Prowlarr answers: connect to it and add the sites (the start's setup
        found no config yet). False while that isn't finished (its site list isn't downloaded yet):
        the built-in asks again later."""
        result = await self.prowlarr_setup.run()
        self.notices.post_prowlarr_setup(result)
        return not result.unfinished

    async def _close_the_rest(self) -> None:
        try:
            # Before these: Forge uses the HTTP client, and forge.db's aiosqlite thread is no
            # daemon.
            await self.plex_scans.aclose()
            await self.folder_library.aclose()
            await self.forge.aclose()
        finally:
            try:
                await self._http.aclose()
            finally:
                await self._db.close()


async def _tools_arrived(copies: PhoneCopies, sends: PhoneSends) -> None:
    """The video tools came after the start: phone-sized copies tried again (only while the
    phone connection runs), and the ones Send to phone still waits for made."""
    if await copies.tools_arrived():
        sends.resume_copies()


FILM_LOOKUP_S = 15.0  # a kept film's TMDB description, at its turn after a restart


async def _film_request(discovery: DiscoveryService, movie_id: int, label: str) -> SearchRequest:
    """The request of a film the download queue kept across a restart, made at its turn as the
    film's ⬇ makes it (TMDB's description, then its details for the IMDb id)."""
    try:
        async with asyncio.timeout(FILM_LOOKUP_S):
            movie = await discovery.movie(movie_id)
    except (TMDBError, TimeoutError) as exc:
        raise GrabError(t("Couldn't look up {title} on TMDB", title=label)) from exc
    try:
        async with asyncio.timeout(FILM_LOOKUP_S):
            details = await discovery.movie_details(movie_id)
    except (TMDBError, TimeoutError):
        details = None  # searched by its title and year
    return movie_request(movie, details)


async def _own_file(playing: FolderPlaying, key: str) -> Path | None:
    """The folder library's best file of this video (a video key) that is there now, each copy
    stat'ed in a worker thread under the folder library's time limit; None when there is none,
    and while the folders are off (`playing.on` is `folders_on`, with or without Plex: an old
    list of files isn't read)."""
    if not playing.on:
        return None
    found = await reachable_copy(await playing.copies_of(key))
    return found[0] if found is not None else None


async def _file_length_ms(
    probe: Callable[[Path], Awaitable[Probed | None]], path: Path
) -> int | None:
    """A video file's length in milliseconds by a quick ffprobe; None when it can't say."""
    probed = await probe(path)
    if probed is None or not probed.duration_s or probed.duration_s <= 0:
        return None
    return round(probed.duration_s * 1000)


async def _own_cast_file(playing: FolderPlaying, key: str) -> Path | Literal["timed_out"] | None:
    """As `_own_file`, but TIMED_OUT when a copy's share didn't answer in time (the cast stream
    then answers 504 `folder_timeout`, not 404)."""
    if not playing.on:
        return None
    found = await find_copy(await playing.copies_of(key))
    if isinstance(found, tuple):
        return found[0]
    return "timed_out" if found == TIMED_OUT else None


async def _known_titles(db: Database) -> tuple[list[Show], list[Movie]]:
    """The shows anyone follows and the films on anyone's watchlist (the Downloads page
    recognises the tasks added in the torrent program by them)."""
    followed = await db.library.followed()
    films = await db.watchlist.films()
    return [entry.show for entry in followed], [entry.movie for entry in films]


def _clear_discovery_on_key_change(
    settings: SettingsService, discovery: DiscoveryService
) -> None:
    """Drop discovery's cached TMDB data whenever the TMDB key changes, so a fixed key doesn't
    keep showing an old failure or old data."""
    last_key = settings.current.tmdb_api_key

    def on_change(updated: Settings) -> None:
        nonlocal last_key
        if updated.tmdb_api_key != last_key:  # SecretStr compares the secret values
            last_key = updated.tmdb_api_key
            discovery.clear_cache()

    settings.subscribe(on_change)


__all__ = [
    "AirdatesClient",
    "AirdatesError",
    "AirdatesImportService",
    "AutoDownloadService",
    "BackupService",
    "DiscoveryService",
    "DownloadService",
    "DownloadStatusService",
    "DownloadStationClient",
    "ImageCache",
    "LibraryService",
    "PhoneService",
    "PlexService",
    "ProfileService",
    "ProwlarrSetupService",
    "QuickDownloadService",
    "RemoteDownloads",
    "RemoteError",
    "Services",
    "SettingsService",
    "SpotlightService",
    "TorrentAppService",
    "TorrentSearchService",
    "UpdateError",
    "UpdateService",
    "WatchlistService",
]
