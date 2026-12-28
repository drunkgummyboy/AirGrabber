"""Tracked-library use cases.

Reads come straight from SQLite. Tracking, search, import, calendar suggestions and the
incremental background sync go through TVMaze and cache what they fetch.

Each person follows their own shows (app/services/profiles.py): every call about what someone
follows names them (`profile_id`), read by the caller when it started, so a call that finishes
after a switch still belongs to the person it was made for. The shows' cache, their episodes
and the downloads are shared; the sync refreshes every show anyone follows.

What you have and miss (owner's decision for 3.1.0): only while there is a library
(`has_library`, app/services/library_source.py: Plex connected, the folder library switched
on, or both) does anything count as had, and then only what is in it (Plex's `plex_*` tables and
the folders' `folder_*` ones, both counted; "in Plex" below means in the library); missing is what aired and is neither in Plex nor
grabbed by AirGrabber (app.services.missing). Without a library the calls about it answer
"nothing" (no missing, no new, nothing in Plex): the pages show no have / missing cues at all.
The download history is still read where it keeps an episode from being fetched twice; with a
library the calendar also says what was downloaded and hasn't reached it yet (`downloaded_between`, owner's decision for 3.7.0).
"""

from __future__ import annotations

import asyncio
import functools
import logging
import re
import time
import unicodedata
from collections import Counter
from collections.abc import Callable, Iterable, Iterator, Sequence
from datetime import UTC, date, datetime, timedelta
from typing import Any, NamedTuple, ParamSpec

from app import power
from app.health import RECORD
from app.database import HistoryRepository, LibraryRepository
from app.models import (
    CalendarEntry,
    Episode,
    ImportMatch,
    ImportResult,
    FollowRecord,
    LibraryEntry,
    LibraryStats,
    Show,
    ShowActivity,
    ShowDetails,
    ShowSearchResult,
    SyncProgress,
    SyncReport,
    Weekday,
)
from app.models.plex import PlexFilms, PlexShows
from app.services.missing import latest_season, missing_cutoffs, missing_episodes, new_episodes
from app.services.library_source import folders_only, has_library
from app.services.plex import plex_connected
from app.services.settings import SettingsService
from app.services.tvmaze import TVMazeClient, TVMazeError, TVMazeNotFound

log = logging.getLogger(__name__)

# An import line naming its show by an id another site gives it: "tvdb:81189 Breaking Bad",
# "imdb:tt0903747" (a Sonarr import, app/services/sonarr.py).
_ID_ENTRY = re.compile(r"(tvdb|imdb):(\d+|tt\d+)(?:\s+(.+))?", re.IGNORECASE)


def entry_name(entry: str) -> str:
    """What an import line is called in the summary: an id line's name, else the line."""
    by_id = _ID_ENTRY.fullmatch(entry)
    if by_id is not None and by_id.group(3):
        return by_id.group(3)
    return entry

P = ParamSpec("P")

LibraryListener = Callable[[], None]

SCHEDULE_COUNTRY = "US"
# Schedules from yesterday on can still change (new listings, reschedules); older days are final.
SCHEDULE_TTL = timedelta(hours=12)
# A day TVMaze didn't deliver (or delivered without its streaming schedule) is asked again only
# after this long: every calendar load would otherwise wait on it again.
FAILED_DAY_S = 1800.0
AIRING_AROUND = timedelta(days=3)  # `airing_now`: the week around today
# Shows synced longer ago than this may have changed before TVMaze's "month" updates feed starts.
UPDATES_WINDOW = timedelta(days=28)
SYNC_CONCURRENCY = 3
# After each sync, untracked shows' schedule episodes older than this are dropped.
SCHEDULE_RETENTION = timedelta(days=60)
# Untracked shows opened in the details window are fetched from TVMaze and never stored: they are
# kept in memory this long (at most DETAILS_CACHE_SIZE of them), so reopening one, or the window
# reloading after a library change, needs no new request.
DETAILS_TTL = timedelta(minutes=15)
JUST_GRABBED = timedelta(minutes=2)  # the Downloads page looks again within a minute of a grab
DETAILS_CACHE_SIZE = 20
# The calendar always shows this many days before today (on a Monday, the weekend's episodes).
RECENT_DAYS = 3
DOWNLOADED_MARK_DAYS = 14  # how long a grab Plex doesn't have counts as on its way there


def week_start(day: date, first_day: Weekday) -> date:
    """The first day of the week (starting on `first_day`) that contains `day`."""
    return day - timedelta(days=(day.weekday() - first_day.weekday) % 7)


def rolling_range(today: date, *, first_day: Weekday, offset: int = 0) -> tuple[date, date]:
    """First and last day of the rolling week: today in the middle (offset 0); from there, whole
    weeks from `first_day`, the first arrow forward starting on the first one to come."""
    if offset == 0:
        return today - timedelta(days=3), today + timedelta(days=3)
    start = week_start(today, first_day) + timedelta(weeks=offset)
    return start, start + timedelta(days=6)


def calendar_range(
    today: date, *, first_day: Weekday, weeks: int, offset: int = 0
) -> tuple[date, date]:
    """First and last day of the calendar grid: whole weeks.

    The grid shows `weeks` weeks from the week containing `today` moved by `offset` weeks
    (earlier weeks when negative). At the current position (offset 0) it starts a week earlier
    while today is fewer than RECENT_DAYS days into its week, so the last RECENT_DAYS days are
    always on it and the chosen number of weeks still lies ahead (`weeks` + 1 weeks).
    """
    this_week = week_start(today, first_day)
    start = this_week + timedelta(weeks=offset)
    end = start + timedelta(weeks=weeks, days=-1)
    if offset == 0 and (today - this_week).days < RECENT_DAYS:
        start -= timedelta(weeks=1)
    return start, end


class LibraryService:
    def __init__(
        self,
        library: LibraryRepository,
        history: HistoryRepository,
        tvmaze: TVMazeClient,
        *,
        settings: SettingsService | None = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        """`settings`: read for `auto_download_new_shows` whenever a show is newly followed
        (without it, new shows start with automatic downloads off), and for whether there is a
        library (`has_library`; without settings there never is). `clock`: seconds, for
        FAILED_DAY_S (tests)."""
        self._library = library
        self._history = history
        self._tvmaze = tvmaze
        self._settings = settings
        self._listeners: list[LibraryListener] = []
        self._follow_listeners: list[LibraryListener] = []  # `on_followed`
        self._follows_listeners: list[LibraryListener] = []  # `on_follows_changed`
        # Held while saving-then-tracking a show and while pruning (which deletes untracked
        # shows), so a show can't be pruned between being saved and being tracked.
        self._tracking = asyncio.Lock()
        self._schedule_fetches: dict[date, asyncio.Task[None]] = {}
        self._clock = clock
        self._failed_days: dict[date, float] = {}  # a day TVMaze failed -> when (`clock`)
        self._sync_run: asyncio.Task[SyncReport] | None = None
        self._waiters: Counter[asyncio.Task[Any]] = Counter()
        # Untracked shows fetched for `show_details`, oldest first.
        self._fetched: dict[int, _Fetched] = {}

    def subscribe(self, listener: LibraryListener) -> Callable[[], None]:
        """Call `listener` after every library change. Returns a function that unsubscribes it."""
        self._listeners.append(listener)
        subscribed = True

        def unsubscribe() -> None:
            nonlocal subscribed
            if subscribed:
                subscribed = False
                self._listeners.remove(listener)

        return unsubscribe

    def _notify(self) -> None:
        for listener in list(self._listeners):
            _invoke(listener)

    def notify_changed(self) -> None:
        """Tell the listeners the library changed from elsewhere (a Plex check that changed
        what counts as had, Plex connected or disconnected)."""
        self._notify()

    def on_followed(self, listener: LibraryListener) -> Callable[[], None]:
        """Call `listener` whenever a show is newly followed (`track`, `import_shows`, a removal
        undone), its episodes in the cache by then: the folder library reads its folders
        again, so the show's files count at once. Returns a function that unsubscribes it."""
        self._follow_listeners.append(listener)

        def unsubscribe() -> None:
            if listener in self._follow_listeners:
                self._follow_listeners.remove(listener)

        return unsubscribe

    def _followed(self) -> None:
        for listener in list(self._follow_listeners):
            _invoke(listener)
        self._follows_changed()

    def on_follows_changed(self, listener: LibraryListener) -> Callable[[], None]:
        """Call `listener` whenever someone's followed shows change: a show newly followed (as
        `on_followed`), unfollowed (`untrack`, `remove_ended`) or its automatic-download switch
        flipped (`set_auto_download`); not for a sync or a Plex check. The phone connection's
        `shows_changed` notice. Returns a function that unsubscribes it."""
        self._follows_listeners.append(listener)

        def unsubscribe() -> None:
            if listener in self._follows_listeners:
                self._follows_listeners.remove(listener)

        return unsubscribe

    def _follows_changed(self) -> None:
        for listener in list(self._follows_listeners):
            _invoke(listener)

    @property
    def has_library(self) -> bool:
        """There is a library, Plex or the folder library or both (`has_library`,
        app/services/library_source.py): only then do the pages show what you have and miss
        (see the module docstring)."""
        settings = self._settings
        return settings is not None and has_library(settings.current)

    @property
    def _beside_plex(self) -> bool:
        """Plex is connected: what only the folders have is told apart ("✓ Downloaded")."""
        settings = self._settings
        return settings is not None and plex_connected(settings.current)

    @property
    def _folders_only(self) -> bool:
        """The folders are the only source: theirs is the main source's ("In your library")."""
        settings = self._settings
        return settings is not None and folders_only(settings.current)

    # -- reads ---------------------------------------------------------------------------------

    async def tracked_ids(self, *, profile_id: int) -> frozenset[int]:
        """The ids of the shows a person follows."""
        return await self._library.tracked_ids(profile_id=profile_id)

    async def cached_shows(self, show_ids: Iterable[int]) -> dict[int, Show]:
        """The cached shows of these ids (the Library page's "Ended")."""
        found: dict[int, Show] = {}
        for show_id in dict.fromkeys(show_ids):
            show = await self._library.get_show(show_id)
            if show is not None:
                found[show_id] = show
        return found

    async def find_show(
        self,
        *,
        show_id: int | None = None,
        tvdb_id: int | None = None,
        imdb_id: str | None = None,
        name: str = "",
    ) -> Show | None:
        """A show by its TVMaze id (cached first), else TheTVDB's or IMDb's id, else its name
        (the best search hit); None when TVMaze knows none or can't be reached (logged)."""
        try:
            if show_id is not None:
                cached = await self._library.get_show(show_id)
                return cached if cached is not None else await self._tvmaze.get_show(show_id)
            found: Show | None = None
            if tvdb_id is not None:
                found = await self._tvmaze.lookup_show(thetvdb=tvdb_id)
            if found is None and imdb_id:
                found = await self._tvmaze.lookup_show(imdb=imdb_id)
            if found is None and name:
                found = await self._best_hit(name)
            return found
        except TVMazeError as exc:
            log.info("Finding a show failed (%s)", type(exc).__name__)
            return None

    async def tracked(self, *, profile_id: int) -> list[LibraryEntry]:
        """The shows a person follows, by name."""
        return await self._library.tracked(profile_id=profile_id)

    async def stats(self, *, profile_id: int) -> LibraryStats:
        return await self._library.stats(profile_id=profile_id)

    async def calendar(self, start: date, end: date, *, profile_id: int) -> list[CalendarEntry]:
        """The episodes of the shows a person follows airing between `start` and `end`."""
        return await self._library.calendar(start, end, profile_id=profile_id)

    async def coming_up(
        self, after: date, *, profile_id: int, limit: int
    ) -> list[CalendarEntry]:
        """The next episode after `after` of each show a person follows, soonest first."""
        return await self._library.coming_up(after, profile_id=profile_id, limit=limit)

    async def episodes(self, show_id: int) -> list[Episode]:
        """The stored episodes of a show, by season and number (specials have no number)."""
        return await self._library.episodes(show_id)

    async def deleted_films(self) -> frozenset[int]:
        """TMDB ids of the films the person had deleted on purpose (never fetched again by themselves, never asked for
        again by a try-again list)."""
        return await self._library.deleted_films()

    async def plex_films(self) -> PlexFilms:
        """The films had, in Plex or in the folders (Movies' "Hide what I already have", the
        cards' library mark, the phone); none without a library. Beside Plex its
        `only_in_folders` tells the folders' own apart; with one source it tells none."""
        if not self.has_library:
            return PlexFilms()
        films = await self._library.plex_films()
        return films if self._beside_plex else PlexFilms(tmdb=films.tmdb, imdb=films.imdb)

    async def plex_shows(self) -> PlexShows:
        """The series with an episode had, in Plex or in the folders (the cards' library mark,
        the phone's suggestions); none without a library. `only_in_folders` as `plex_films`'."""
        if not self.has_library:
            return PlexShows()
        shows = await self._library.plex_shows()
        return shows if self._beside_plex else PlexShows(tvdb=shows.tvdb, imdb=shows.imdb)

    async def _had_ids(self, show_id: int) -> tuple[frozenset[int], frozenset[int]]:
        """A show's episodes had, as ShowDetails holds them: the main source's (Plex's, or with
        the folders only theirs) and, beside Plex, the ones only the folders have."""
        in_plex = await self._library.plex_ids(show_id)
        in_folders = await self._library.folder_ids(show_id) - in_plex
        if self._beside_plex:
            return in_plex, in_folders
        return in_plex | in_folders, frozenset()

    async def had_split(
        self, show_id: int
    ) -> tuple[frozenset[int], frozenset[int], frozenset[int]]:
        """A show's episodes had, by where: (in Plex, in the user's folders now, left the folders
        less than GONE_GRACE_DAYS ago and are in neither: counted as had elsewhere for those days,
        but there is nothing to play). All empty without a library."""
        if not self.has_library:
            return frozenset(), frozenset(), frozenset()
        in_plex = await self._library.plex_ids(show_id)
        left = await self._library.gone_ids(show_id) - in_plex
        in_folders = await self._library.folder_ids(show_id) - in_plex - left
        return in_plex, in_folders, left

    async def had_episodes(self, show_id: int) -> frozenset[int]:
        """Ids of a show's episodes had, Plex's and the folders' together, whoever follows it or
        nobody (the phone's search); none without a library. ShowDetails holds them only for a
        followed show. What is had is matched to the shows cache's episodes, so a show it
        doesn't know has none."""
        if not self.has_library:
            return frozenset()
        in_plex, in_folders = await self._had_ids(show_id)
        return in_plex | in_folders

    async def activity(
        self, *, profile_id: int, now: datetime | None = None
    ) -> dict[int, ShowActivity]:
        """Per id of a show the person follows: its next episode (see ShowActivity). Shows
        without one are left out. `now`: an aware instant (tests); its time zone decides which
        day "today" is."""
        now = now if now is not None else datetime.now().astimezone()
        upcoming = await self._library.next_episodes(
            profile_id=profile_id, now=now, today=now.date()
        )
        following = {episode.show_id: episode for episode in upcoming}
        tracked = await self._library.tracked_ids(profile_id=profile_id)
        return {
            show_id: ShowActivity(show_id=show_id, next_episode=following[show_id])
            for show_id in sorted(following.keys() & tracked)
        }

    async def last_downloads(self) -> dict[int, datetime]:
        """Per show id: when its latest episode or season pack was downloaded, however long ago
        (My shows' "Recently downloaded" order). Shows never downloaded are left out."""
        grabs = await self._history.latest_tv_grabs(datetime(1970, 1, 1, tzinfo=UTC))
        return {record.media_id: record.downloaded_at for record in grabs}

    async def show_details(
        self, show_id: int, *, profile_id: int, now: datetime | None = None
    ) -> ShowDetails:
        """A TVMaze show with its episodes, whether the person follows it, downloads and next
        episode, and while there is a library what of it is had (in Plex, in the folders) and
        missing (see ShowDetails), for the show details window.

        A show the person follows comes from the library's cache. Any other show (or a followed
        one whose cache holds no episodes yet) is fetched from TVMaze and kept in memory for
        DETAILS_TTL; nothing is written to the database. TVMaze errors propagate. `now`: an
        aware instant (tests); its time zone decides which day "today" is.
        """
        now = now if now is not None else datetime.now().astimezone()
        entry = await self._library.tracked_entry(show_id, profile_id=profile_id)
        episodes = await self._library.episodes(show_id) if entry is not None else []
        if entry is not None and episodes:
            show = entry.show
        else:
            show, episodes = await self._fetch_show(show_id)
        grabs = await self._history.show_grabs(show.id)
        downloaded = downloaded_ids(episodes, grabs)
        just_grabbed = downloaded_ids(
            episodes, [grab for grab in grabs if now - grab[2] < JUST_GRABBED]
        )
        tracked = entry is not None
        library = self.has_library
        marked = tracked and library  # what you have and miss shows only with a library
        in_plex, in_folders = (
            await self._had_ids(show.id) if marked else (frozenset[int](), frozenset[int]())
        )
        # What was deleted on purpose is not missing and not new (it has no have cue either: `in_plex` / `in_folders`
        # below stay what is had).
        had = in_plex | in_folders | (await self._library.deleted_ids(show.id) if marked else frozenset[int]())
        missing = (
            missing_episodes(episodes, downloaded=downloaded, in_plex=had, now=now)
            if marked
            else []
        )
        new = (
            new_episodes(episodes, downloaded=downloaded, in_plex=had, now=now)
            if marked
            else []
        )
        return ShowDetails(
            show=show,
            episodes=tuple(episodes),
            tracked=tracked,
            auto_download=entry is not None and entry.auto_download,
            downloaded=downloaded,
            just_grabbed=just_grabbed,
            next_episode=next_episode(episodes, now),
            plex_connected=library,
            latest_season=latest_season(episodes, now) if marked else None,
            missing=frozenset(episode.id for episode in missing),
            new=frozenset(episode.id for episode in new),
            in_plex=in_plex,
            in_folders=in_folders,
        )

    async def missing_episodes(
        self, show_id: int, *, profile_id: int, now: datetime | None = None
    ) -> list[CalendarEntry]:
        """The missing episodes (app.services.missing) of a show the person follows, oldest
        first, from the library alone; [] for a show they don't follow, and without Plex.
        `now`: an aware instant (tests)."""
        if not self.has_library:
            return []
        now = now if now is not None else datetime.now().astimezone()
        entry = await self._library.tracked_entry(show_id, profile_id=profile_id)
        if entry is None:
            return []
        episodes = await self._library.episodes(show_id)
        downloaded = downloaded_ids(episodes, await self._history.show_grabs(show_id))
        in_plex, in_folders = await self._had_ids(show_id)
        deleted = await self._library.deleted_ids(show_id)  # deleted on purpose: not missing
        return [
            CalendarEntry(show=entry.show, episode=episode, is_tracked=True)
            for episode in missing_episodes(
                episodes, downloaded=downloaded, in_plex=in_plex | in_folders | deleted, now=now
            )
        ]

    async def gaps(
        self, *, profile_id: int, now: datetime | None = None
    ) -> list[CalendarEntry]:
        """The episodes the library (Plex and the folders together) doesn't have in the
        seasons it has some of, of every show the person follows (the gap finder); none without
        a library. `now`: an aware instant (tests)."""
        if not self.has_library:
            return []
        now = now if now is not None else datetime.now().astimezone()
        return await self._library.gaps(profile_id=profile_id, now=now, today=now.date())

    async def had_counts(self) -> dict[int, tuple[int, int]]:
        """Per TVMaze show id, the (seasons, episodes) Plex and the folders have together."""
        return await self._library.had_counts()

    async def missing_counts(
        self, *, profile_id: int, now: datetime | None = None
    ) -> dict[int, int]:
        """Per id of a show the person follows, how many of its latest season's episodes are
        missing (one query for every show); shows with none are left out, and every show
        without Plex. `now`: an aware instant (tests); its time zone decides which day "today"
        is."""
        if not self.has_library:
            return {}
        now = now if now is not None else datetime.now().astimezone()
        missing_by, missing_day = missing_cutoffs(now)
        return await self._library.missing_counts(
            profile_id=profile_id,
            now=now,
            today=now.date(),
            missing_by=missing_by,
            missing_day=missing_day,
        )

    async def missing_between(
        self, start: date, end: date, *, profile_id: int, now: datetime | None = None
    ) -> frozenset[int]:
        """Ids of the missing episodes (app.services.missing's rule) airing between `start`
        and `end`, inclusive: the calendar's amber "Not downloaded yet" marks; none without
        Plex. `now`: an aware instant (tests); its time zone decides which day "today" is."""
        if not self.has_library:
            return frozenset()
        now = now if now is not None else datetime.now().astimezone()
        missing_by, missing_day = missing_cutoffs(now)
        return await self._library.missing_between(
            start,
            end,
            profile_id=profile_id,
            now=now,
            today=now.date(),
            missing_by=missing_by,
            missing_day=missing_day,
        )

    async def new_between(
        self, start: date, end: date, *, profile_id: int, now: datetime | None = None
    ) -> frozenset[int]:
        """Ids of the new episodes (aired less than a day ago, neither in Plex nor downloaded;
        see app.services.missing) airing between `start` and `end`, inclusive: the calendar's
        blue "New" notes; none without Plex. `now`: an aware instant (tests)."""
        if not self.has_library:
            return frozenset()
        now = now if now is not None else datetime.now().astimezone()
        missing_by, missing_day = missing_cutoffs(now)
        return await self._library.new_between(
            start,
            end,
            profile_id=profile_id,
            now=now,
            today=now.date(),
            missing_by=missing_by,
            missing_day=missing_day,
        )

    async def plex_between(self, start: date, end: date) -> frozenset[int]:
        """Ids of the episodes airing between `start` and `end` (inclusive) the main source
        has: Plex's with a token (the calendar's "✓ In Plex"; what only the folders have is
        `downloaded_between`'s then), else, with the folders only, theirs ("✓ In your
        library"); none without a library."""
        if not self.has_library:
            return frozenset()
        in_plex = await self._library.plex_between(start, end)
        if self._folders_only:
            return in_plex | await self._library.folder_between(start, end)
        return in_plex

    async def grabbed_between(
        self, start: date, end: date, *, today: date | None = None
    ) -> frozenset[int]:
        """Ids of the episodes airing between `start` and `end` (inclusive) AirGrabber downloaded in
        the last DOWNLOADED_MARK_DAYS and that aren't had yet (an older grab Plex doesn't have was
        deleted there): "On its way" in the apps' calendar. None without a library. `today`: tests."""
        if not self.has_library:
            return frozenset()
        day = today if today is not None else date.today()
        since = datetime(day.year, day.month, day.day, tzinfo=UTC) - timedelta(
            days=DOWNLOADED_MARK_DAYS
        )
        return await self._library.downloaded_between(start, end, day, since)

    async def downloaded_between(
        self, start: date, end: date, *, today: date | None = None
    ) -> frozenset[int]:
        """Ids of the episodes airing between `start` and `end` (inclusive) downloaded in the
        last DOWNLOADED_MARK_DAYS and not had (an older grab Plex doesn't have was deleted
        there), and beside Plex those only the folders have: the calendar's "✓ Downloaded",
        on your PC and not in Plex yet. None without a library. `today`: tests."""
        if not self.has_library:
            return frozenset()
        day = today if today is not None else date.today()
        grabbed = await self.grabbed_between(start, end, today=day)
        if self._beside_plex:
            return grabbed | await self._library.folder_between(start, end)
        return grabbed

    async def _fetch_show(self, show_id: int) -> tuple[Show, list[Episode]]:
        """The show and its episodes from TVMaze, or from memory when fetched recently."""
        fetched = self._fetched.get(show_id)
        stored_at = datetime.now(UTC)
        if fetched is not None and timedelta(0) <= stored_at - fetched.stored_at < DETAILS_TTL:
            return fetched.show, list(fetched.episodes)
        show, episodes = await self._tvmaze.get_show_with_episodes(show_id)
        episodes.sort(key=_episode_order)  # as the library lists them
        self._fetched.pop(show_id, None)  # re-inserted last: the newest
        self._fetched[show_id] = _Fetched(show, tuple(episodes), stored_at)
        while len(self._fetched) > DETAILS_CACHE_SIZE:
            del self._fetched[next(iter(self._fetched))]
        return show, episodes

    async def search(
        self, query: str, *, profile_id: int, limit: int = 12
    ) -> list[ShowSearchResult]:
        """TVMaze shows matching `query`, best match first, flagged when the person follows
        them already."""
        shows = await self._tvmaze.search_shows(query, limit=limit)
        tracked = (
            await self._library.tracked_ids(profile_id=profile_id) if shows else frozenset[int]()
        )
        return [ShowSearchResult(show=show, is_tracked=show.id in tracked) for show in shows]

    # -- library changes -----------------------------------------------------------------------

    async def untrack(self, show_id: int, *, profile_id: int) -> FollowRecord | None:
        """Stop following a show (the person's own follow only: the show's cache, episodes and
        marks stay while anyone follows it). Returns the follow as it was, for `restore`."""
        record = await self._library.untrack(show_id, profile_id=profile_id)
        self._notify()
        self._follows_changed()
        return record

    async def restore(self, record: FollowRecord) -> bool:
        """Undo a removal: the follow back as it was, Auto switch and all."""
        restored = await self._library.restore_follow(record)
        if restored:
            log.info("Following TVMaze show %d again (undone)", record.show_id)
            self._notify()
            self._followed()
        return restored

    async def set_auto_download(self, show_id: int, on: bool, *, profile_id: int) -> None:
        """Switch a person's automatic downloads of new episodes of a show they follow on (from
        now) or off."""
        await self._library.set_auto_download(show_id, on, profile_id=profile_id)
        log.info(
            "Automatic downloads %s for TVMaze show %d (person %d)",
            "on" if on else "off", show_id, profile_id,
        )
        self._notify()
        self._follows_changed()

    async def given_up(self, limit: int) -> list[tuple[CalendarEntry, datetime]]:
        """The episodes the automatic downloads gave up on after trying (still followed with
        the switch on, not grabbed, not in Plex), with their last try, the latest first."""
        return await self._library.auto_given_up(limit=limit)

    async def try_again(self, episode_id: int) -> None:
        """Forget an episode's give-up and its tries: the next automatic run includes it."""
        await self._library.auto_try_again(episode_id)
        log.info("Automatic downloads: episode %d is open again", episode_id)

    async def remove_ended(self, *, profile_id: int) -> int:
        """Stop following every ended show the person follows (others keep theirs)."""
        removed = await self._library.untrack_ended(profile_id=profile_id)
        if removed:
            self._notify()
            self._follows_changed()
        return removed

    async def track(
        self, show_id: int, *, profile_id: int, auto_download: bool | None = None
    ) -> Show:
        """Fetch a show with all its episodes from TVMaze and add it to a person's library.

        A newly followed show starts with automatic downloads on when the
        `auto_download_new_shows` setting says so (`auto_download`: what it starts with
        instead, for a follow by someone who may not download). Tracking a show the person follows already
        refreshes it (and keeps their switch). TVMaze errors propagate.
        """
        show = await self._fetch_and_track(
            show_id, profile_id=profile_id, auto_download=auto_download
        )
        self._notify()
        self._followed()
        return show

    async def import_shows(
        self,
        entries: Sequence[str],
        progress: Callable[[int, int], None] | None = None,
        *,
        profile_id: int,
        auto_download: bool | None = None,
    ) -> ImportResult:
        """Add the shows listed in `entries` to a person's library: TVMaze ids, names (the
        best search hit wins), or "tvdb:<id> <name>" / "imdb:<id> <name>" (looked up by that id,
        the name when TVMaze doesn't know it: a Sonarr import).

        Entries are handled one by one to stay within TVMaze's rate limit; `progress(done, total)`
        follows each. Listeners are notified once, at the end, if anything was added.
        """
        pending = list(dict.fromkeys(entry.strip() for entry in entries if entry.strip()))
        tracked = set(await self._library.tracked_ids(profile_id=profile_id))
        added: list[str] = []
        already_tracked: list[str] = []
        not_found: list[str] = []
        failed: list[str] = []
        try:
            for done, entry in enumerate(pending, start=1):
                try:
                    outcome = await self._import_entry(
                        entry, tracked, profile_id=profile_id, auto_download=auto_download
                    )
                except TVMazeNotFound:
                    not_found.append(entry_name(entry))
                except TVMazeError as exc:
                    log.warning("Import of %r failed: %s", entry_name(entry), exc)
                    failed.append(entry_name(entry))
                else:
                    if outcome is None:
                        not_found.append(entry_name(entry))
                    else:
                        name, is_new = outcome
                        (added if is_new else already_tracked).append(name)
                if progress is not None:
                    _invoke(progress, done, len(pending))
        finally:
            if added:
                self._notify()
                self._followed()
        return ImportResult(
            added=tuple(added),
            already_tracked=tuple(already_tracked),
            not_found=tuple(not_found),
            failed=tuple(failed),
        )

    async def _import_entry(
        self,
        entry: str,
        tracked: set[int],
        *,
        profile_id: int,
        auto_download: bool | None = None,
    ) -> tuple[str, bool] | None:
        """Resolve and track one import line.

        Returns (display name, newly added), or None when nothing matched. Adds newly tracked
        ids to `tracked`, so later entries naming the same show count as already tracked.
        """
        by_id = _ID_ENTRY.fullmatch(entry)
        if by_id is not None:
            kind, ident, name = by_id.group(1).lower(), by_id.group(2), by_id.group(3) or ""
            if kind == "tvdb":
                hit = await self._tvmaze.lookup_show(thetvdb=int(ident))
            else:
                hit = await self._tvmaze.lookup_show(imdb=ident)
            if hit is None and name:
                hit = await self._best_hit(name)
            if hit is None:
                return None
            show_id = hit.id
            if show_id in tracked:
                return hit.name, False
        elif entry.isascii() and entry.isdigit():
            show_id = int(entry)
            if show_id in tracked:
                known = await self._library.get_show(show_id)
                return (known.name if known else entry), False
        else:
            hit = await self._best_hit(entry)
            if hit is None:
                return None
            show_id = hit.id
            if show_id in tracked:
                return hit.name, False
        show = await self._fetch_and_track(
            show_id, profile_id=profile_id, auto_download=auto_download
        )
        tracked.add(show.id)
        return show.name, True

    async def find_matches(
        self,
        names: Sequence[str],
        progress: Callable[[int, int], None] | None = None,
        *,
        profile_id: int,
    ) -> tuple[ImportMatch, ...]:
        """Match show names (from another app) to TVMaze shows without tracking anything
        (`already_tracked`: the person follows the show).

        Uses the same best-hit rule as `import_shows`. Blank and repeated names are dropped;
        the rest are looked up one by one (TVMaze's rate limit), `progress(done, total)` after
        each. A failed lookup gives a match with `failed` set instead of raising.
        """
        pending = list(dict.fromkeys(name.strip() for name in names if name.strip()))
        tracked = (
            await self._library.tracked_ids(profile_id=profile_id) if pending else frozenset[int]()
        )
        matches: list[ImportMatch] = []
        for done, name in enumerate(pending, start=1):
            try:
                show = await self._best_hit(name)
            except TVMazeNotFound:
                matches.append(ImportMatch(source_name=name))
            except TVMazeError as exc:
                log.warning("Matching a show name on TVMaze failed: %s", exc)
                matches.append(ImportMatch(source_name=name, failed=True))
            else:
                matches.append(_match(name, show, tracked))
            if progress is not None:
                _invoke(progress, done, len(pending))
        found = sum(match.found for match in matches)
        log.info(
            "Matched %d of %d show names on TVMaze (%d failed)",
            found, len(matches), sum(match.failed for match in matches),
        )
        return tuple(matches)

    async def _best_hit(self, name: str) -> Show | None:
        """The TVMaze show a name stands for: the best search hit, or None.

        The name is searched normalised (`search_name`: Unicode dashes, minus signs and curly
        quotes as their ASCII forms), then as `search_queries` says until one finds something:
        a trailing "(YYYY)" or "(US)" is searched without it first; a bare year or country at
        the end ("MacGyver 2016", "Shameless US") after the whole name; letters written apart
        ("S H I E L D") also as "S.H.I.E.L.D." and "SHIELD". With a year or country, the first
        hit premiering in that year / from that country wins (a hit named exactly like the
        whole name wins at once: the year is part of "Space: 1999"); without one, the first
        query's best hit does. A bracketed name stops at the first query with hits, as before.
        """
        name = search_name(name)
        hint = name_hint(name)
        fallback: Show | None = None
        for query in search_queries(name, hint):
            candidates = await self._tvmaze.search_shows_with_country(query)
            if not candidates:
                continue
            if hint is None:
                return candidates[0][0]
            for show, country in candidates:
                if same_name(show.name, name) or hint.fits(show, country):
                    return show
            if fallback is None:
                fallback = candidates[0][0]
            if hint.bracketed:
                break
        return fallback

    async def _fetch_and_track(
        self, show_id: int, *, profile_id: int, auto_download: bool | None = None
    ) -> Show:
        show, episodes = await self._tvmaze.get_show_with_episodes(show_id)
        settings = self._settings
        if auto_download is None:
            auto_download = settings is not None and settings.current.auto_download_new_shows
        async with self._tracking:
            await self._library.save_show(show, episodes)
            await self._library.track(show.id, profile_id=profile_id, auto_download=auto_download)
        await self._library.mark_synced(show.id)
        self._fetched.pop(show.id, None)  # the library's copy is the current one now
        return show

    # -- calendar suggestions ------------------------------------------------------------------

    async def suggestions(
        self, start: date, end: date, *, profile_id: int, per_day: int
    ) -> list[CalendarEntry]:
        """The most popular shows the person doesn't follow airing each day, from TVMaze's
        cached US and streaming schedules,
        best first: scripted and animated series, then (filling quiet days such as Saturdays,
        when the networks air hardly any new ones) popular reality, variety and documentary
        shows (`LibraryRepository.suggestions`)."""
        await self._ensure_schedule(start, end)
        return await self._library.suggestions(
            start, end, profile_id=profile_id, per_day=per_day
        )

    async def airing_now(self, *, limit: int) -> list[Show]:
        """Well-known shows with an episode this week, followed or not, series first and the
        best known first (the first start's picks: TVMaze alone, no TMDB key). TVMazeError
        when there are none because TVMaze couldn't be asked."""
        today = date.today()
        start, end = today - AIRING_AROUND, today + AIRING_AROUND
        # Profile 0 is nobody's, so no follow leaves a show out.
        entries = await self.suggestions(start, end, profile_id=0, per_day=limit)
        if not entries and any(day in self._failed_days for day in _days(start, end)):
            for day in _days(start, end):  # asked again at the next try, not in half an hour
                self._failed_days.pop(day, None)
            raise TVMazeError("TVMaze delivered no schedule")
        shows = {entry.show.id: entry.show for entry in entries}
        best = sorted(
            shows.values(),
            key=lambda show: (show.type not in ("Scripted", "Animation"), -show.weight, show.id),
        )
        return best[:limit]

    async def _ensure_schedule(self, start: date, end: date) -> None:
        """Fetch every day in [start, end] whose cached schedule is missing or may be outdated.

        Days never fetched are fetched. Days from yesterday on are fetched again once their copy
        is older than SCHEDULE_TTL; earlier days are final once fetched. A day TVMaze fails to
        deliver (wholly, or its streaming schedule) is logged and skipped, and not asked again
        for FAILED_DAY_S.
        """
        if end < start:
            return
        fetched = await self._library.schedule_fetches(start, end)
        now, today, clock = datetime.now(UTC), date.today(), self._clock()
        self._failed_days = {
            day: when for day, when in self._failed_days.items() if clock - when < FAILED_DAY_S
        }
        due = [
            day
            for day in _days(start, end)
            if day not in self._failed_days
            and (
                (last := fetched.get(day)) is None
                or (day >= today - timedelta(days=1) and now - last > SCHEDULE_TTL)
            )
        ]
        if due:
            await self._join(*(self._schedule_fetch(day) for day in due))

    def _schedule_fetch(self, day: date) -> asyncio.Task[None]:
        """The fetch of `day`'s schedule already in flight, or a newly started one."""
        task = self._schedule_fetches.get(day)
        if task is None or task.cancelling():
            task = asyncio.create_task(self._fetch_schedule_day(day), name=f"schedule-{day}")
            self._schedule_fetches[day] = task
            task.add_done_callback(functools.partial(self._forget_schedule_fetch, day))
        return task

    def _forget_schedule_fetch(self, day: date, task: asyncio.Task[None]) -> None:
        if self._schedule_fetches.get(day) is task:
            del self._schedule_fetches[day]

    async def _fetch_schedule_day(self, day: date) -> None:
        try:
            items = await self._tvmaze.schedule(day, country=SCHEDULE_COUNTRY)
        except TVMazeError as exc:
            log.warning("Skipping the TVMaze schedule of %s: %s", day, exc)
            self._failed_days[day] = self._clock()
            return
        whole = True
        try:  # Netflix and the like: without them the day still has its regular schedule
            items += await self._tvmaze.streaming_schedule(day, country=SCHEDULE_COUNTRY)
        except TVMazeError as exc:
            log.warning("No TVMaze streaming schedule for %s: %s", day, exc)
            whole = False
            self._failed_days[day] = self._clock()  # its regular schedule is kept meanwhile
        async with self._tracking:
            # Followed shows' rows (anyone's) are left to sync: storing their change stamp from
            # here would make sync believe their (unrefreshed) episode lists are current.
            tracked = await self._library.followed_ids()
            shows = {show.id: show for show, _ in items if show.id not in tracked}
            # A streaming episode can be on both lists.
            episodes = {episode.id: episode for _, episode in items}
            await self._library.save_schedule_day(
                day, shows.values(), episodes.values(), whole=whole
            )
        if whole:
            self._failed_days.pop(day, None)  # delivered: an earlier failure no longer counts

    # -- sync ----------------------------------------------------------------------------------

    async def sync(
        self, progress: Callable[[SyncProgress], None] | None = None, *, force: bool = False
    ) -> SyncReport:
        """Refresh the shows anyone follows from TVMaze, refetching only those that may have
        changed.

        A show is refetched when `force` is set, when it was never synced or not within
        UPDATES_WINDOW, or when TVMaze's updates feed stamps it newer than the stored copy
        (TVMaze bumps a show's stamp whenever one of its episodes is created, changed or
        deleted). Only one sync runs at a time: a call made during a run waits for that run
        and returns its report.
        """
        run = self._sync_run
        if run is None or run.done() or run.cancelling():
            run = asyncio.create_task(self._run_sync(progress, force=force), name="library-sync")
            self._sync_run = run
            run.add_done_callback(self._forget_sync_run)
        await self._join(run)
        return run.result()

    def _forget_sync_run(self, run: asyncio.Task[SyncReport]) -> None:
        if self._sync_run is run:
            self._sync_run = None

    async def _run_sync(
        self, progress: Callable[[SyncProgress], None] | None, *, force: bool
    ) -> SyncReport:
        started_at = datetime.now(UTC)
        entries = await self._library.followed()
        stale = await self._stale_shows(entries, force=force, now=started_at)
        await self._library.mark_synced_many(
            entry.show.id for entry in entries if entry.show.id not in stale
        )

        to_refresh = [entry.show for entry in entries if entry.show.id in stale]
        refreshed = failed = 0
        slots = asyncio.Semaphore(SYNC_CONCURRENCY)

        async def refresh(show: Show) -> None:
            nonlocal refreshed, failed
            async with slots:
                try:
                    latest, episodes = await self._tvmaze.get_show_with_episodes(show.id)
                except TVMazeError as exc:
                    log.warning(
                        "Sync could not refresh %s (TVMaze id %d): %s", show.name, show.id, exc
                    )
                    failed += 1
                else:
                    await self._library.save_show(latest, episodes)
                    await self._library.mark_synced(latest.id)
                    refreshed += 1
            if progress is not None:
                done = refreshed + failed
                _invoke(progress, SyncProgress(done=done, total=len(to_refresh), current=show.name))

        if to_refresh:
            await self._join(*(asyncio.create_task(refresh(show)) for show in to_refresh))

        async with self._tracking:
            pruned = await self._library.prune_schedule(date.today() - SCHEDULE_RETENTION)
        report = SyncReport(
            checked=len(entries),
            refreshed=refreshed,
            failed=failed,
            started_at=started_at,
            finished_at=datetime.now(UTC),
        )
        log.info(
            "Library sync: %d shows checked, %d refreshed, %d failed; %d old episodes pruned",
            report.checked, report.refreshed, report.failed, pruned,
        )
        self._notify()
        return report

    async def _stale_shows(
        self, entries: Sequence[LibraryEntry], *, force: bool, now: datetime
    ) -> set[int]:
        """Ids of the tracked shows that need refetching."""
        if force or not entries:
            return {entry.show.id for entry in entries}
        try:
            updates = await self._tvmaze.updated_shows("month")
        except TVMazeError as exc:
            log.warning("TVMaze updates feed unavailable, refreshing every show: %s", exc)
            return {entry.show.id for entry in entries}
        return {
            entry.show.id for entry in entries if _is_stale(entry, updates.get(entry.show.id), now)
        }

    async def run_periodic_sync(
        self,
        *,
        interval: timedelta = timedelta(hours=6),
        initial_delay: float = 5.0,
        progress: Callable[[SyncProgress], None] | None = None,
    ) -> None:
        """Sync after `initial_delay` seconds, then every `interval`, until cancelled.

        A failed run is logged and the loop carries on.
        """
        await asyncio.sleep(initial_delay)
        while True:
            try:
                with RECORD.loop_run("library-sync"):
                    await self.sync(progress)
            except Exception:
                log.exception("Library sync failed")
            await asyncio.sleep(power.pace(interval.total_seconds()))

    # -- shared tasks --------------------------------------------------------------------------

    async def _join(self, *tasks: asyncio.Task[Any]) -> None:
        """Wait for tasks that other calls may be awaiting too; re-raise the first failure.

        Returns once every task is done, or raises as soon as one fails. When this call stops
        waiting early (a failure, or its own cancellation), the tasks no other call is waiting
        for are cancelled and awaited; the others keep running.
        """
        self._waiters.update(tasks)
        try:
            done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_EXCEPTION)
            for task in tasks:
                if task in done and not task.cancelled() and (exc := task.exception()) is not None:
                    raise exc
        finally:
            orphans: list[asyncio.Task[Any]] = []
            for task in tasks:
                self._waiters[task] -= 1
                if self._waiters[task] <= 0:
                    del self._waiters[task]
                    if not task.done():
                        task.cancel()
                        orphans.append(task)
            if orphans:
                await asyncio.wait(orphans)
            for task in tasks:  # mark every failure as retrieved; the first one is raised above
                if task.done() and not task.cancelled():
                    task.exception()


class _Fetched(NamedTuple):
    """An untracked show fetched for `show_details`."""

    show: Show
    episodes: tuple[Episode, ...]
    stored_at: datetime


_FAR_FUTURE = datetime.max.replace(tzinfo=UTC)


def _episode_order(episode: Episode) -> tuple[int, int]:
    """By season, then number; unnumbered episodes (specials) first, as SQLite sorts NULL."""
    return episode.season, -1 if episode.number is None else episode.number


def next_episode(episodes: Iterable[Episode], now: datetime) -> Episode | None:
    """The first numbered, non-special episode still to air: an airstamp after `now`, or
    (without one) an air date from `now`'s day on. The Tracked cards' rule
    (LibraryRepository.next_episodes); `now` is aware, its time zone decides the day."""
    today = now.date()
    upcoming = [
        episode
        for episode in episodes
        if episode.season > 0
        and episode.number is not None
        and (
            episode.airstamp > now
            if episode.airstamp is not None
            else episode.air_date is not None and episode.air_date >= today
        )
    ]
    return min(
        upcoming,
        key=lambda episode: (
            episode.air_date or date.max,
            episode.airstamp or _FAR_FUTURE,
            episode.season,
            episode.number or 0,
        ),
        default=None,
    )


def downloaded_ids(
    episodes: Iterable[Episode], grabs: Iterable[tuple[int, int | None, datetime]]
) -> frozenset[int]:
    """Ids of the episodes `grabs` ((season, episode, when); episode None = a season pack)
    cover: the episode itself, or its season's pack if it had aired by then (what came out later
    isn't in the pack; as the calendar flags them, _PACK_HOLDS in app/database.py)."""
    grabbed: set[tuple[int, int]] = set()
    packs: dict[int, datetime] = {}
    for season, number, when in grabs:
        if number is not None:
            grabbed.add((season, number))
        elif season not in packs or when > packs[season]:
            packs[season] = when

    def held(episode: Episode) -> bool:
        when = packs.get(episode.season)
        if when is None:
            return False
        if episode.airstamp is not None:
            return episode.airstamp <= when
        return episode.air_date is not None and episode.air_date <= when.astimezone(UTC).date()

    return frozenset(
        episode.id
        for episode in episodes
        if held(episode)
        or (episode.number is not None and (episode.season, episode.number) in grabbed)
    )


class NameHint(NamedTuple):
    """The year or country a show name ends with, and the name without it."""

    query: str  # the name without its suffix
    year: int | None
    country: str | None  # ISO code as TVMaze gives it
    bracketed: bool = True  # "Ghosts (2021)"; False for a bare "MacGyver 2016"

    def fits(self, show: Show, country: str | None) -> bool:
        """`show` (from `country`) premiered in the year / comes from the country named."""
        return (self.year is None or show.year == self.year) and (
            self.country is None or country == self.country
        )


_SUFFIX = re.compile(r"^(?P<base>.*\S)\s*\((?P<tag>\d{4}|[A-Z]{2})\)$")
_BARE_SUFFIX = re.compile(r"^(?P<base>.*\S)\s+(?P<tag>\d{4}|[A-Z]{2})$")
# Countries a name may end with without brackets ("Shameless US"); other capitals at the end
# ("House MD") stay part of the name.
_BARE_COUNTRIES = frozenset({"US", "UK", "GB", "AU", "NZ", "CA", "IE", "ZA"})
# Names other sites use for a country, mapped to TVMaze's ISO 3166-1 code.
_COUNTRY_ALIASES = {"UK": "GB"}
# One letter ("S", "S.") and letters with dots ("S.H.I.E.L.D.", "A.P"): parts of an initialism.
_LETTER = re.compile(r"[A-Za-z]\.?")
_DOTTED = re.compile(r"(?:[A-Za-z]\.){2,}[A-Za-z]?\.?|(?:[A-Za-z]\.)+[A-Za-z]")


_DASHES = re.compile("[‐-―−]")  # hyphens, dashes, the minus sign
_QUOTES = str.maketrans(
    {
        "‘": "'", "’": "'", "‚": "'", "‛": "'",
        "“": '"', "”": '"', "„": '"', "‟": '"',
    }
)


def search_name(name: str) -> str:
    """`name` as searched on TVMaze: NFKC, every Unicode dash or minus sign as "-", curly
    quotes as straight ones, whitespace collapsed. (airdates.tv writes "Re:Zero − Starting
    Life in Another World" with a minus sign; TVMaze knows it with "-".)"""
    text = _DASHES.sub("-", unicodedata.normalize("NFKC", name)).translate(_QUOTES)
    return " ".join(text.split())


def name_hint(name: str) -> NameHint | None:
    """The year or country a show name ends with: in brackets, "Ghosts (2021)" or "The Office
    (US)" (any two capitals); bare, "MacGyver 2016" or "Shameless US" (_BARE_COUNTRIES only).
    A year counts from 1900 to 2100."""
    text = name.strip()
    bracketed = True
    match = _SUFFIX.match(text)
    if match is None:
        bracketed = False
        match = _BARE_SUFFIX.match(text)
        if match is None or not (match["tag"].isdigit() or match["tag"] in _BARE_COUNTRIES):
            return None
    base, tag = match["base"], match["tag"]
    if tag.isdigit():
        year = int(tag)
        return NameHint(base, year, None, bracketed) if 1900 <= year <= 2100 else None
    return NameHint(base, None, _COUNTRY_ALIASES.get(tag, tag), bracketed)


def initialism_variants(name: str) -> list[str]:
    """Other spellings of an initialism in `name`: letters written apart ("Agents of S H I E L
    D", "S. H. I. E. L. D.") or with dots ("S.H.I.E.L.D.") as "Agents of S.H.I.E.L.D." and
    "Agents of SHIELD" (TVMaze finds the show by either, not by spaced letters). Empty when
    `name` has none: one letter alone ("I Love Lucy", "Malcolm X") is no initialism."""
    tokens = name.split()
    dotted: list[str] = []
    joined: list[str] = []
    found = False
    index = 0
    while index < len(tokens):
        token = tokens[index]
        end = index
        while end < len(tokens) and _LETTER.fullmatch(tokens[end]):
            end += 1
        if end - index >= 2:
            letters = "".join(part.rstrip(".") for part in tokens[index:end])
        elif _DOTTED.fullmatch(token):
            letters, end = token.replace(".", ""), index + 1
        else:
            dotted.append(token)
            joined.append(token)
            index += 1
            continue
        dotted.append(".".join(letters) + ".")
        joined.append(letters)
        found = True
        index = end
    if not found:
        return []
    variants = (" ".join(dotted), " ".join(joined))
    return [variant for variant in dict.fromkeys(variants) if variant != name]


def search_queries(name: str, hint: NameHint | None) -> list[str]:
    """What LibraryService searches for a (normalised) name, in order, each once (ignoring
    case): the name, or with a year / country `hint` the name without it first when that was in
    brackets and second when it was bare; then the initialism variants (`initialism_variants`)
    of the name without the hint and of the whole name."""
    if hint is None:
        bases = [name]
    elif hint.bracketed:
        bases = [hint.query, name]
    else:
        bases = [name, hint.query]
    sources = [hint.query, name] if hint is not None else [name]
    variants = [variant for source in sources for variant in initialism_variants(source)]
    queries: dict[str, str] = {}
    for query in (*bases, *variants):
        queries.setdefault(query.casefold(), query)
    return list(queries.values())


def same_name(a: str, b: str) -> bool:
    """The same name beyond case, spaces and punctuation ("Space: 1999" / "space 1999")."""
    return _plain_name(a) == _plain_name(b)


def _plain_name(name: str) -> str:
    return "".join(char for char in name.casefold() if char.isalnum())


def _match(name: str, show: Show | None, tracked: frozenset[int]) -> ImportMatch:
    if show is None:
        return ImportMatch(source_name=name)
    return ImportMatch(
        source_name=name,
        show_id=show.id,
        show_name=show.name,
        year=show.year,
        network=show.network,
        already_tracked=show.id in tracked,
    )


def _is_stale(entry: LibraryEntry, changed_at: int | None, now: datetime) -> bool:
    """`changed_at`: the show's stamp in TVMaze's updates feed, None if it isn't listed."""
    if entry.synced_at is None or now - entry.synced_at > UPDATES_WINDOW:
        return True
    stored = entry.show.updated
    return changed_at is not None and (stored is None or changed_at > stored)


def _days(start: date, end: date) -> Iterator[date]:
    for offset in range((end - start).days + 1):
        yield start + timedelta(days=offset)


def _invoke(callback: Callable[P, None], *args: P.args, **kwargs: P.kwargs) -> None:
    """Run a listener or progress callback: its failure is logged, never propagated."""
    try:
        callback(*args, **kwargs)
    except Exception:
        log.exception("Callback %r failed", callback)
