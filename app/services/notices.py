"""What AirGrabber did that a window would have said: the automatic downloads' results,
MediaForge's notifications, an update made ready (docs/docker/2026-11-22-server-design.md, 1).

The window keeps telling them its own way (tray notifications, the status bar); these are kept as
well, the last KEEP of this run, in memory only, for the phone connection's `GET /v1/events`
(long-poll: the app asks for what came after the last one it has, and waits up to WAIT_MAX_S for
something new). Without a window (`main.py --server`) they are the only way the user hears them.

A notice carries a `kind` and plain values, not a sentence: the app words it in its own language.
Most go to every device; "Ask first" (app/services/approvals.py) posts `request_created {request_id,
person, label, what}` to managers' devices, `request_approved` / `request_declined {request_id,
label, what}` to the asking person's, and `requests_changed` (no values) to all.
Titles and labels go to the paired devices only, as the phone connection's other answers do; they
are never logged.
"""

from __future__ import annotations

import asyncio
import secrets
from collections import deque
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

from app.models import (
    AutoDownloaded,
    AutoError,
    AutoEvent,
    AutoGaveUp,
    AutoMovieDownloaded,
    AutoMovieGaveUp,
    ProwlarrSetupResult,
    Settings,
)
from app.services.notice_ids import title_values
from app.services.phone.server import Handler, Reply, Request, bad_request
from app.update_guard import WentBack

if TYPE_CHECKING:
    from app.services.program_guard import CaughtProgram

KEEP = 200  # notices kept (this run only)
WAIT_MAX_S = 25.0  # the longest `GET /v1/events?wait=` waits for a new one

Row = dict[str, str | int | float | None]  # one download row's numbers (`downloads_changed`)
NoticeValue = str | int | float | None | list[Row]

# What each page of the apps reads again by itself, and the notice that says so (the contract
# 2026-12-18-live-updates-contract.md lists them with what each carries).
PAGE_EVENTS: dict[str, str] = {
    "downloads_changed": "Downloads, the journey, a title's live download: numbers or a change",
    "downloads_count": "the ⬇ badge",
    "shows_changed": "followed shows (Shows, Coming up)",
    "library_changed": "the ✓ marks (Plex or the folders changed)",
    "deleted_changed": "Deleted files (a delete, a put-back, or 30 days gone)",
    "self_check_changed": "Settings' check after an update (a check began or ended, a repair began or ended)",
    "shortlist_changed": "Tonight's picks",
    "watchlist_changed": "the film watchlist",
    "news_changed": "the news band (new headlines or a change in a followed title)",
    "requests_changed": "Ask first requests, waiting and answered",
    "flaresolverr_changed": "Settings › Sources' More sites: FlareSolverr's state (not its download's progress)",
    "forge_rows": "MediaForge's queue",
    "forge_run": "MediaForge's run",
}


def version_notices(
    post: Callable[[], object], initial: Settings, name: str
) -> Callable[[Settings], None]:
    """A SettingsService listener that `post`s when the settings field `name` (a counter that moves
    with each change, such as `phone_shortlist_version`) moved, from `initial` on."""
    last = [getattr(initial, name)]

    def heard(settings: Settings) -> None:
        now = getattr(settings, name)
        if now != last[0]:
            last[0] = now
            post()

    return heard


def folder_notices(post: Callable[[str], object], initial: Settings) -> Callable[[Settings], None]:
    """A SettingsService listener that `post`s "folders" when the library's folder lists or
    "Count what's in them" changed (from `initial` on), whoever changed them."""

    def listed(settings: Settings) -> tuple[bool, tuple[str, ...], tuple[str, ...]]:
        return settings.folder_library_on, settings.film_folders, settings.series_folders

    last = [listed(initial)]

    def heard(settings: Settings) -> None:
        now = listed(settings)
        if now != last[0]:
            last[0] = now
            post("folders")

    return heard


@dataclass(frozen=True, slots=True)
class Notice:
    id: int  # 1, 2, … within this run (`Notices.run` tells runs apart)
    at: datetime
    kind: str
    values: Mapping[str, NoticeValue] = field(default_factory=dict)
    for_person: int | None = None  # only that person's devices hear it
    for_managers: bool = False  # only devices whose person has the Settings right
    for_device: str | None = None  # only that one device hears it (a TV's `tv_order`: never a title, key or person in it)

    def heard_by(self, request: Request) -> bool:
        if self.for_device is not None:
            return request.phone is not None and request.phone.id == self.for_device
        if self.for_person is not None:
            if request.phone is None or request.phone.profile_id != self.for_person:
                return False
        if self.kind == "forge" and not request.allowed.forge:
            return False  # MediaForge's words (file names, what needs you) go to its right only
        return not self.for_managers or request.allowed.settings

    def as_json(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "at": self.at.isoformat(timespec="seconds"),
            "kind": self.kind,
            **self.values,
        }


def _with_key(values: dict[str, NoticeValue], key: str | None) -> dict[str, NoticeValue]:
    return values if key is None else {**values, "given_key": key}


def _show_ids(event: AutoDownloaded | AutoGaveUp) -> dict[str, NoticeValue]:
    return dict(title_values(
        "tv", tmdb_id=event.tmdb_id, show_id=event.show_id, season=event.season,
        episode=event.episode, poster=event.poster,
    ))


def _film_ids(event: AutoMovieDownloaded | AutoMovieGaveUp) -> dict[str, NoticeValue]:
    return dict(title_values("movie", tmdb_id=event.tmdb_id, poster=event.poster))


def auto_values(event: AutoEvent) -> tuple[str, dict[str, NoticeValue]]:
    """An automatic download's event as a notice's kind and values. All but the error say which title
    it is (`media`, `tmdb_id`, `show_id`, `season`, `episode`, `poster`; app/services/notice_ids.py)."""
    if isinstance(event, AutoDownloaded):
        return "auto_downloaded", {"label": event.label, "quality": event.quality, **_show_ids(event)}
    if isinstance(event, AutoGaveUp):
        # `given_key`: what `/v1/releases` takes as `{"kind": "given_up", "key": …}` (the apps'
        # "Choose yourself…"); beside the label, omitted when the event has none.
        return "auto_gave_up", _with_key({"label": event.label, **_show_ids(event)}, event.key)
    if isinstance(event, AutoMovieDownloaded):
        return "auto_movie_downloaded", {
            "title": event.title, "quality": event.quality, **_film_ids(event)
        }
    if isinstance(event, AutoMovieGaveUp):
        return "auto_movie_gave_up", _with_key({"title": event.title, **_film_ids(event)}, event.key)
    assert isinstance(event, AutoError)
    return "auto_error", {"message": event.message}


class Notices:
    """The notices of this run, newest last. `clock`: tests' own."""

    def __init__(
        self, keep: int = KEEP, *, clock: Callable[[], datetime] = lambda: datetime.now(UTC)
    ) -> None:
        self._kept: deque[Notice] = deque(maxlen=keep)
        self._clock = clock
        self._last_id = 0
        self._changed = asyncio.Event()
        self._listeners: list[Callable[[Notice], None]] = []
        # Told when a request starts waiting for a notice and when it stops (a TV app waiting here is an open TV app:
        # app/services/phone/tv_orders.py).
        self.watching: Callable[[Request, bool], None] | None = None
        # Tells this run's ids from the last run's: a phone holding another run's id gets all.
        self.run = secrets.token_hex(4)

    @property
    def last_id(self) -> int:
        return self._last_id

    def subscribe(self, listener: Callable[[Notice], None]) -> None:
        """`listener` hears each new notice (the bell's store)."""
        self._listeners.append(listener)

    def post(
        self,
        kind: str,
        *,
        for_person: int | None = None,
        for_managers: bool = False,
        for_device: str | None = None,
        **values: NoticeValue,
    ) -> Notice:
        return self._add(kind, values, for_person, for_managers, for_device)

    def post_values(self, kind: str, values: Mapping[str, NoticeValue]) -> Notice:
        """`post` for values already gathered in one mapping (notice_ids.py)."""
        return self._add(kind, values)

    def _add(
        self,
        kind: str,
        values: Mapping[str, NoticeValue],
        for_person: int | None = None,
        for_managers: bool = False,
        for_device: str | None = None,
    ) -> Notice:
        self._last_id += 1
        notice = Notice(
            self._last_id, self._clock(), kind, dict(values), for_person, for_managers, for_device
        )
        self._kept.append(notice)
        for listener in self._listeners:
            listener(notice)
        # Wakes every waiting request, then a fresh event for the next ones.
        self._changed.set()
        self._changed = asyncio.Event()
        return notice

    def of_kind(self, kind: str) -> tuple[Notice, ...]:
        """The kept notices of one kind, oldest first."""
        return tuple(notice for notice in self._kept if notice.kind == kind)

    def post_auto(self, event: AutoEvent) -> None:
        """An automatic download's event (`AutoDownloadService.subscribe`)."""
        self._add(*auto_values(event))

    def post_program_caught(self, caught: CaughtProgram) -> None:
        """A magnet's download held a program and was removed (app/services/program_guard.py).
        `file_name`: only while the file may still be there ("don't open it, delete it");
        `again`: 1 when another release is fetched for it. With a grab also its title's
        `media_type` / `media_id` / `season` / `episode` (the download journey's "Refused")."""
        record = caught.entry.record if caught.entry is not None else None
        media: dict[str, NoticeValue] = (
            {}
            if record is None
            else {
                "media_type": record.media_type.value,
                "media_id": record.media_id,
                "season": record.season,
                "episode": record.episode,
            }
        )
        self._add(
            "program_caught",
            {
                "title": caught.title,
                "file_may_remain": caught.file_may_remain,
                "file_name": caught.file_name if caught.file_may_remain else None,
                "again": int(caught.entry is not None),
                **media,
            },
        )

    def post_went_back(self, went: WentBack) -> None:
        """The last start went back to an older version (app/update_guard.py): `asked` 1 when the
        user asked for it, 0 when the newer one didn't start."""
        self.post("went_back", left=went.left, back=went.back, asked=int(went.asked))

    def post_prowlarr_setup(self, result: ProwlarrSetupResult) -> None:
        """What the automatic Prowlarr setup at a start did; nothing when it did nothing."""
        if result.connected or result.added:
            self.post(
                "prowlarr_setup",
                connected=int(result.connected),
                added=", ".join(result.added),
            )

    def post_downloads_changed(self, rows: Sequence[Row], *, changed: bool) -> Notice:
        """What a check of the torrent program found moved (app/services/phone/downloads_live.py).
        `changed` 0: only numbers, `rows` = those rows' `row`, `state`, `progress`, `speed_bps`,
        `eta_s`, and the notice replaces the last such one (the newest numbers are all that
        matter). `changed` 1: a new, finished, sorted, stuck or gone download, or the program's own
        state: `rows` is empty and each device reads the page or the journey again; never replaced.
        Never a title, a link or a path."""
        values: dict[str, NoticeValue] = {"changed": int(changed), "rows": [dict(row) for row in rows]}
        if not changed:
            self._kept = deque(
                (
                    notice
                    for notice in self._kept
                    if not (notice.kind == "downloads_changed" and notice.values.get("changed") == 0)
                ),
                maxlen=self._kept.maxlen,
            )
        return self._add("downloads_changed", values)

    def post_flaresolverr_changed(self, state: str) -> None:
        """AirGrabber's own FlareSolverr went to another state (`off`, `downloading`, `starting`, `running`,
        `failed`, `not_available`; app/services/phone/flaresolverr.py). Each device reads
        `GET /v1/search-sites/flaresolverr` for the rest."""
        self.post("flaresolverr_changed", for_managers=True, state=state)

    def post_shortlist_changed(self) -> None:
        """Tonight's picks changed (`Settings.phone_shortlist_version` moved: a device starred or
        un-starred, the list was cleared). No values: each device reads `/v1/shortlist` again."""
        self.post("shortlist_changed")

    def post_watchlist_changed(self) -> None:
        """A film was put on or taken off someone's watchlist, or its switch flipped
        (`WatchlistService.subscribe`). No values: each device reads `/v1/watchlist` again."""
        self.post("watchlist_changed")

    def post_news_changed(self) -> None:
        """The news band's kept news moved (a new headline, a show renewed or ended, a film's date). No
        values: each device reads `/v1/news` again."""
        self.post("news_changed")

    def post_shows_changed(self) -> None:
        """Someone's followed shows changed: followed, unfollowed, the switch flipped
        (`LibraryService.on_follows_changed`). No values: never a title or an id; each device
        asks `/v1/shows` again for its own person's."""
        self.post("shows_changed")

    def post_missing_run(self) -> None:
        """A device's Download missing run started, got an episode further, ended or went
        (app/services/phone/missing_runs.py). No values: each device reads
        `/v1/shows/missing-runs` again for its own person's."""
        self.post("missing_run")

    def post_setup_changed(self) -> None:
        """The first-start conversation's place moved (app/services/phone/setup.py). No values:
        a manager's device asks `/v1/setup` again."""
        self.post("setup_changed")

    def post_away_changed(self) -> None:
        """"Use it away from home" moved: switched, fetching, signed in, running, expired
        (app/services/away). No values: a manager's device asks `/v1/away` again."""
        self.post("away_changed")

    def post_plex_changed(self) -> None:
        """What a device started on the Plex page is done: signed in, a code expired, a server
        chosen, a library ticked, a check finished, disconnected (plex_setup.py). No values:
        each device asks `/v1/plex` again."""
        self.post("plex_changed")

    def post_forge_subtitles(self) -> None:
        """A subtitle request asked for by hand changed its rows (MediaForge's CC ▾,
        `SubtitleRequests.subscribe`): looking, its outcome, the outcome gone again. No values:
        each device reads its History run or the queue again (forge_more.py)."""
        self.post("forge_subtitles")

    def post_forge_run(self) -> None:
        """MediaForge's run changed: started, a step, ended (`RunProgress`, throttled in
        app/services/phone/forge_run.py). No values: each device reads `/v1/forge/run` again."""
        self.post("forge_run")

    def post_downloads_count(self, count: int) -> None:
        """The window's ⬇ badge changed: how many downloads are on their way
        (app/services/phone/downloads_page.py's `count_notices`)."""
        self.post("downloads_count", on_its_way=count)

    def post_now_playing_changed(self, count: int) -> None:
        """A TV started, stopped or changed what it plays (app/services/phone/now_playing.py): `count`
        TVs play now. Never a title or a TV's name: each device reads `/v1/now-playing` again."""
        self.post("now_playing_changed", count=count)

    def post_tv_order(self, device_id: str) -> None:
        """An order waits for the TV app of device `device_id` (app/services/phone/tv_orders.py): only that device
        hears it, and there is nothing in it (no title, key or person); the app asks `POST /v1/tv/order/take`."""
        self.post("tv_order", for_device=device_id)

    def post_looks_changed(self) -> None:
        """The window's look or page choices changed (app/services/phone/looks.py), from the
        window or a device. No values: each device reads `/v1/looks` again."""
        self.post("looks_changed")

    # `video_tools_blocked` (no values): Windows' Smart App Control refuses the video tools this
    # run (app/services/media_tools.py's `when_blocked`); the app words it itself.
    # `report_received` (`count`): reports sent to the developer arrived, on the developer's PC
    # (app/services/report_drop.py); in its data folder's reports folder.

    def post_forge_rows(self) -> None:
        """MediaForge's queue bands changed by themselves (a band's library facts arrived;
        app/services/phone/forge_rows.py). No values: each device reads `/v1/forge/rows` again."""
        self.post("forge_rows")

    def post_forge_sorting(self) -> None:
        """Settings › Sorting's Ignored or AirGrabber's downloads box changed (an ignore change,
        MediaForge's settings; app/services/phone/forge_sorting.py). No values: each device reads the
        boxes again."""
        self.post("forge_sorting")

    def post_forge_activity(self) -> None:
        """MediaForge's History › Activity got lines (app/services/phone/forge_activity.py). No
        values: each device reads `/v1/forge/activity?after=` again."""
        self.post("forge_activity")

    def post_video_tools(self) -> None:
        """A download of the video tools started, moved or ended (app/services/media_tools.py's
        `when_changed`, throttled). No values: each device reads `/v1/video-tools` again."""
        self.post("video_tools")

    def post_library_setup(self) -> None:
        """Set up my library's steps changed (app/services/phone/pc_library.py). No values: the
        desktop app reads `/v1/library-setup` again."""
        self.post("library_setup")

    def post_library_changed(self, source: str) -> None:
        """What `source` ("plex" or "folders") has changed, or the folder lists or counting did:
        each device reads what shows ✓ marks again. Only the source, never a path or title."""
        self.post("library_changed", source=source)

    def post_library_page(self) -> None:
        """The Library page's Plex cards changed by themselves: films Plex got wrong got TMDB's
        title and poster late, or Plex was checked again after a Fix match
        (`PlexLibraryService.on_page_change`). No values: each device reads `/v1/library-page`
        again."""
        self.post("library_page")

    def post_continue_changed(self) -> None:
        """A Continue watching card was marked watched or taken off, from the window or a device
        (`PlexLibraryService.on_continue_change`). No values: each device reads
        `/v1/library-page/continue` again."""
        self.post("continue_changed")

    def after(self, after_id: int) -> list[Notice]:
        """The kept notices after `after_id` (all of them for an id this run never gave)."""
        if after_id > self._last_id:
            after_id = 0
        return [notice for notice in self._kept if notice.id > after_id]

    async def wait(self, after_id: int, wait_s: float) -> list[Notice]:
        """`after`, waiting up to `wait_s` for one when there is none yet."""
        found = self.after(after_id)
        if found or wait_s <= 0:
            return found
        changed = self._changed
        try:
            async with asyncio.timeout(wait_s):
                await changed.wait()
        except TimeoutError:
            return []
        return self.after(after_id)

    def routes(self) -> dict[tuple[str, str], Handler]:
        return {("GET", "/v1/events"): self._events}

    async def _events(self, request: Request) -> Reply:
        """`?after=<id>&run=<run>&wait=<s>`: the notices after `after` in run `run` (all of this
        run's when `run` is another), waiting up to `wait` seconds (at most WAIT_MAX_S)."""
        try:
            after_id = int(request.query.get("after", "0") or 0)
            wait_s = float(request.query.get("wait", "0") or 0)
        except ValueError:
            return bad_request()
        if after_id < 0 or wait_s != wait_s:  # a NaN isn't a wait
            return bad_request()
        if request.query.get("run", self.run) != self.run:
            after_id = 0
        waits = min(max(wait_s, 0.0), WAIT_MAX_S)
        if self.watching is not None and waits > 0:
            self.watching(request, True)
        try:
            found = await self.wait(after_id, waits)
        finally:
            if self.watching is not None and waits > 0:
                self.watching(request, False)
        return Reply(
            200,
            {
                "run": self.run,
                "last": self._last_id,
                "events": [notice.as_json() for notice in found if notice.heard_by(request)],
            },
        )
