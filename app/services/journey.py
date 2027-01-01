"""The download journey (4.1; docs/companion/2026-12-13-journey-bell-search-design.md): one title
per episode, season pack or film of the last days, with where it is and why it is stuck.

`step`: looking → found → downloading → sorting → adding → ready (a title no rule moves skips
sorting). `group` is what the chips count: needs_you (it won't go on without someone), busy
(on its way), done (ready) or other (looked for again later, or the program can't tell).

Built from what AirGrabber has anyway, nothing stored of its own: the Downloads page's overview
(grabs with the program's state and MediaForge's moves, and tasks added in the program), the
queue of one-click downloads, the automatic downloads' tries and give-ups, the watchlist,
the stuck watch (a download standing still, when it is swapped, a swap whose new release hasn't
shown yet), MediaForge's waiting files, the refusals the program guard reported and what the library has.
A later source never replaces what an earlier one said about the same title: grabs come first.

A downloaded title the library hasn't got is "adding" for ADDING_FOR, then "ready" without
`in_library`: a file no rule moves would otherwise wait for Plex for ever.

A title also carries the facts the Downloads page shows on its steps (`quality`, the sizes, the
speed, the times, where it was sorted to): only what the torrent program, MediaForge or the grab's
history really say, never a link, a hash or a path. A title made by a grab also says `release`, the
release's own name as it was grabbed (owner, 2026-12-24: to see a wrong download while it downloads;
this replaces 4.1's "never a release's name"; the name only, and it is never logged here).

What isn't grabbed yet is a title too: a one-click download waiting in AirGrabber's own queue (its
turn not come) is at `found`, one being searched at `looking`; what the automatic downloads gave up on
is "needs you" however long ago it was (it stays until somebody chooses; `given_up` is the key of
`/v1/releases`' `{"kind": "given_up"}`, "episode:<episode id>" / "movie:<TMDB id>").

A title whose episode, pack or film has more than one unfinished download in the torrent program
(`downloads`: a leftover of a swap, or one added twice) lists each one, newest first, so the apps
can show "2 downloads" and take the older one out; the card itself is the newest. One download, or
the others finished, leaves `downloads` empty.

Logs nothing.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from typing import Protocol

from app.i18n import t
from app.models import (
    CalendarEntry,
    DownloadEntry,
    DownloadsOverview,
    DownloadState,
    Episode,
    GivenUp,
    MediaType,
    QueuedItem,
    RemoteTask,
    Show,
    TaskEntry,
    WatchlistEntry,
)
from app.models.downloads import QueueState
from app.models.plex import PlexFilms
from app.models.settings import SUBTITLE_LANGUAGES
from app.services.audio_flags import AudioFlags
from app.services.original_language import OriginalLanguages
from app.services.auto_download import RUN_INTERVAL_S
from app.services.download_status import episode_title
from app.services.journey_dismissed import JourneyDismissed
from app.services.notices import Notice
from app.services.release_quality import quality_words
from app.services.replace_download import unfinished
from app.services.stuck_downloads import StuckWatch, Swapping
from app.services.subtitle_files import normalize
from app.services.watchlist import RETRY_AFTER, is_out

DAYS = 7
DAYS_MAX = 30
ADDING_FOR = timedelta(days=1)  # how long a finished title waits for the library to see it
UNKNOWN_BUSY_FOR = timedelta(days=1)  # a program that can't be asked: busy this long


@dataclass(frozen=True, slots=True)
class Stuck:
    code: str
    text: str
    action: str | None = None  # "choose" (releases), "resume", "match" (MediaForge)


@dataclass(frozen=True, slots=True)
class Sorting:
    """A downloaded video MediaForge holds: what it parsed, the file's and its folder's names
    (never shown or logged) and what it waits for."""

    title: str
    season: int | None
    episode: int | None
    names: tuple[str, ...]
    needs: str  # "match" (a choice), "pc" (something only the PC sorts out), "working"
    message: str
    item_id: int
    path_key: str


@dataclass(frozen=True, slots=True)
class Download:
    """One of a title's unfinished downloads in the torrent program."""

    row: str | None  # the Downloads page's row ("grab:5"): what removes it
    grab_id: int | None
    state: str  # DownloadState's value
    progress: float | None
    found_at: datetime  # when it was grabbed
    quality: str | None = None  # the release's quality words
    size_bytes: int | None = None
    release: str | None = None  # the release's name as it was grabbed


@dataclass(frozen=True, slots=True)
class OtherAudio:
    """A download's videos that start in a language nobody asked for (audio_flags.py)."""

    language: str  # base code ("it", "cs")
    english: bool  # English is among the tracks too
    count: int  # how many of its videos


@dataclass(frozen=True, slots=True)
class Title:
    key: str  # "movie:603", "episode:7:17:8", "season:7:17", "task:<id>"
    kind: str  # "movie", "episode", "season", "task"
    title: str
    step: str
    group: str
    at: datetime
    show_id: int | None = None  # a series' TVMaze id
    show: Show | None = None  # the stored show, when it is known
    movie_id: int | None = None
    season: int | None = None
    episode: int | None = None
    poster_url: str | None = None  # a film's, as the source had it
    people: tuple[int, ...] = ()
    stuck: Stuck | None = None
    progress: float | None = None
    time_left_s: int | None = None
    next_try: datetime | None = None
    in_library: bool = False
    row: str | None = None  # the Downloads page's row ("grab:5", "task:…")
    given_up: str | None = None  # "episode:<episode id>" / "movie:<id>": the given-up routes' key
    stop_looking: str | None = None  # this title's `key`, when "Stop looking" may drop its card
    match: tuple[int, str] | None = None  # MediaForge's queue id and path key
    watched: bool = False  # a download the stuck watch speaks for: the next three are its
    still_since: datetime | None = None
    swap_at: datetime | None = None
    swap_never: str | None = None
    swaps_done: int = 0  # releases of this title given up on this run
    quality: str | None = None  # the release's quality words ("1080p WEB")
    release: str | None = None  # the release's name as it was grabbed (a grab's title only)
    size_bytes: int | None = None
    downloaded_bytes: int | None = None  # so far, while the program still has it unfinished
    speed_bps: int | None = None  # only while it downloads
    found_at: datetime | None = None  # when it was grabbed (or added in the program)
    downloaded_at: datetime | None = None  # when the program finished it
    sorted_at: datetime | None = None  # when MediaForge moved it
    sorted_to: tuple[str, ...] = ()  # where, as the Downloads page words it ("Series", "Gold Rush")
    downloads: tuple[Download, ...] = ()  # more than one unfinished one in the program: each, newest first
    other_audio: OtherAudio | None = None  # what was downloaded starts in another language
    # A grab's title only: the download is finished (the program's word, or MediaForge moved it) and
    # nothing is left to wait for: MediaForge has sorted it, or ADDING_FOR has passed since it finished
    # (no rule moves it). "Ready" alone isn't that: a film the library has from the start (an upgrade)
    # is "ready" at once. What takes a film off a list (ready_films.py) asks this.
    settled: bool = False


class Schedule(Protocol):
    async def auto_looking(
        self, *, aired_from: datetime, aired_until: datetime
    ) -> list[tuple[CalendarEntry, int, datetime | None]]: ...

    async def followers(self) -> Mapping[int, tuple[int, ...]]: ...

    async def get_show(self, show_id: int) -> Show | None: ...


class Had(Protocol):
    @property
    def has_library(self) -> bool: ...

    async def had_episodes(self, show_id: int) -> frozenset[int]: ...

    async def episodes(self, show_id: int) -> list[Episode]: ...

    async def plex_films(self) -> PlexFilms: ...


class Films(Protocol):
    async def films(self) -> list[WatchlistEntry]: ...

    async def owners(self) -> Mapping[int, tuple[int, ...]]: ...


def counts(titles: Sequence[Title], now: datetime) -> dict[str, int]:
    """The chips' numbers. `now`: its time zone decides what "today" is."""
    today = now.date()
    return {
        "all": len(titles),
        "busy": sum(title.group == "busy" for title in titles),
        "needs_you": sum(title.group == "needs_you" for title in titles),
        "done_today": sum(
            title.group == "done" and title.at.astimezone(now.tzinfo).date() == today
            for title in titles
        ),
    }


def title_key(media_type: MediaType, media_id: int, season: int | None, episode: int | None) -> str:
    if media_type is MediaType.MOVIE:
        return f"movie:{media_id}"
    if episode is None:
        return f"season:{media_id}:{season}"
    return f"episode:{media_id}:{season}:{episode}"


class Journey:
    """`now`: an aware instant in this PC's time zone."""

    def __init__(
        self,
        *,
        schedule: Schedule,
        had: Had,
        watchlist: Films,
        given_up: Callable[[], Awaitable[Sequence[GivenUp]]],
        queued: Callable[[], Sequence[QueuedItem]],
        sorting: Callable[[], Sequence[Sorting]],
        refused: Callable[[], Awaitable[Sequence[Notice]]],  # newest first
        auto_paused: Callable[[], bool],
        wait: Callable[[], timedelta],  # how long after airing the automatic downloads wait
        now: Callable[[], datetime],
        stuck: StuckWatch | None = None,  # the swappers' own
        swap_hours: Callable[[], int] = lambda: 0,
        audio: AudioFlags | None = None,
        originals: OriginalLanguages | None = None,  # a title's own language: a video that starts in it asks nothing
        dismissed: JourneyDismissed | None = None,  # refused cards sent away
        posters: Callable[[int], str | None] | None = None,  # a film's poster by TMDB id, at once
    ) -> None:
        self._posters = posters
        self._audio = audio
        self._originals = originals
        self._dismissed = dismissed
        self._stuck = stuck
        self._swap_hours = swap_hours
        self._schedule = schedule
        self._had = had
        self._watchlist = watchlist
        self._given_up = given_up
        self._queued = queued
        self._sorting = sorting
        self._refused = refused
        self._auto_paused = auto_paused
        self._wait = wait
        self._now = now

    async def titles(self, overview: DownloadsOverview, days: int = DAYS) -> list[Title]:
        """The titles of the last `days`, the latest news first."""
        now = self._now()
        since = now - timedelta(days=days)
        followers = await self._schedule.followers()
        owners = await self._watchlist.owners()
        films = {entry.movie_id: entry for entry in await self._watchlist.films()}
        found: dict[str, Title] = {}

        def add(title: Title) -> None:
            people = (
                owners.get(title.movie_id, ())
                if title.movie_id is not None
                else followers.get(title.show_id, ())
                if title.show_id is not None
                else ()
            )
            if self._stuck is not None and title.kind != "task":
                kind = MediaType.MOVIE if title.movie_id is not None else MediaType.TV
                media = title.movie_id if title.movie_id is not None else title.show_id
                if media is not None:
                    done = self._stuck.swaps_done(kind, media, title.season, title.episode)
                    title = replace(title, swaps_done=done)
            found.setdefault(title.key, replace(title, people=people))

        await self._grabs(overview, since, now, films, add)
        queued = {title.key for title in self._asked(now, films)}
        for notice in await self._refused():  # the latest refusal of a title counts
            refusal = self._refusal(notice, now, films, queued)
            if refusal is not None and notice.at >= since and not self._sent_away(refusal.key, notice):
                add(refusal)
        searching = {_key_of(swap.entry) for swap in self._unreplaced()}
        for title in self._asked(now, films):
            if title.key in searching:  # a replacement for a stalled download: still looking
                title = replace(title, step="looking", stuck=_stalled())
            add(title)
        for item in await self._given_up():  # whatever its age: it stays until somebody chooses
            add(self._gave_up(item))
        await self._looking(since, now, films, add)
        await self._swapped(since, films, add)
        for task in overview.tasks:
            add(_task(task, now))
        titles = [self._with_poster(await self._with_show(title)) for title in found.values()]
        return sorted(titles, key=lambda title: (title.at, title.key), reverse=True)

    def _with_poster(self, title: Title) -> Title:
        """A film the watchlist has no poster for gets what this PC knows of it
        (`FilmPosters.of`: never waits; a lookup under way answers the next time)."""
        if title.poster_url is not None or title.movie_id is None or self._posters is None:
            return title
        url = self._posters(title.movie_id)
        return replace(title, poster_url=url) if url else title

    async def _with_show(self, title: Title) -> Title:
        if title.show is not None or title.show_id is None:
            return title
        return replace(title, show=await self._schedule.get_show(title.show_id))

    # -- grabs -----------------------------------------------------------------------------

    async def _grabs(
        self,
        overview: DownloadsOverview,
        since: datetime,
        now: datetime,
        films: Mapping[int, WatchlistEntry],
        add: Callable[[Title], None],
    ) -> None:
        library = _Library(self._had)
        sorting = self._sorting()
        listed = [
            entry
            for entry in sorted(overview.entries, key=lambda e: e.listed_at, reverse=True)
            if entry.listed_at >= since or entry.state.in_progress or self.flagged(entry)
        ]
        await self._load_originals(listed)
        several = _several(listed)
        for entry in listed:
            title = await self._grab(entry, now, films, library, sorting)
            if (more := several.get(_key_of(entry))) is not None:
                title = replace(title, downloads=more)
            if self._stuck is not None and title.step == "downloading":
                seen = self._stuck.outlook(entry, self._swap_hours(), synced=overview.synced)
                title = replace(
                    title,
                    watched=True,
                    still_since=seen.still_since,
                    swap_at=seen.swap_at,
                    swap_never=seen.swap_never,
                )
                if seen.swap_never == "tried_enough" and seen.still_since is not None:
                    # Swapped enough and still standing still: nothing more happens without the person.
                    title = replace(
                        title,
                        group="needs_you",
                        stuck=Stuck(
                            "given_up",
                            t("Several releases were tried and none arrived."),
                            "choose",
                        ),
                    )
            add(title)

    async def _grab(
        self,
        entry: DownloadEntry,
        now: datetime,
        films: Mapping[int, WatchlistEntry],
        library: _Library,
        sorting: Sequence[Sorting],
    ) -> Title:
        record = entry.record
        movie = record.media_type is MediaType.MOVIE
        show = entry.show
        film = films.get(record.media_id) if movie else None
        title = Title(
            key=title_key(record.media_type, record.media_id, record.season, record.episode),
            kind="movie" if movie else "season" if record.episode is None else "episode",
            title=entry.title,
            step="downloading",
            group="busy",
            at=record.downloaded_at,
            show_id=None if movie else record.media_id,
            show=show,
            movie_id=record.media_id if movie else None,
            season=record.season,
            episode=record.episode,
            poster_url=film.movie.poster_url() if film is not None else None,
            row=f"grab:{record.id}" if record.id is not None else None,
            progress=entry.progress,
            quality=quality_words(record.release_title),
            release=record.release_title or None,
            found_at=record.downloaded_at,
            size_bytes=record.size_bytes,
        )
        title = _with_task_facts(title, entry.task)
        if entry.moved_to is not None:
            title = replace(
                title, sorted_to=entry.moved_to.shown, sorted_at=entry.moved_to.moved_at
            )
        state = entry.state
        task = entry.task
        if state is DownloadState.DOWNLOADING or state is DownloadState.WAITING:
            eta = task.eta_s if task is not None and state is DownloadState.DOWNLOADING else None
            return replace(title, time_left_s=eta)
        if state is DownloadState.PENDING and entry.moved_to is None:
            return replace(title, step="found")
        if state is DownloadState.PROBLEM:
            stuck = Stuck("program", t("The torrent program reports a problem."), "choose")
            return replace(title, group="needs_you", stuck=stuck)
        if state is DownloadState.STOPPED:
            stuck = Stuck("paused", t("The download is paused."), "resume")
            return replace(title, group="needs_you", stuck=stuck)

        waiting = _sorting_of(entry, sorting)
        if waiting is not None:
            return _sorted_out(replace(title, progress=None), waiting)
        had = await library.has(entry)
        finished = state is DownloadState.READY or entry.moved_to is not None
        other = self._other_audio(entry)
        if other is not None:
            return replace(
                title,
                progress=None,
                step="ready",
                group="needs_you",
                in_library=had,
                other_audio=other,
                stuck=Stuck("other_audio", _audio_words(other), "choose"),
            )
        if not finished and not had:
            if state is DownloadState.NOT_FOUND:
                stuck = Stuck(
                    "not_started", t("The torrent program never picked it up."), "choose"
                )
                return replace(title, group="needs_you", stuck=stuck)
            busy = now - record.downloaded_at < UNKNOWN_BUSY_FOR
            return replace(title, group="busy" if busy else "other", progress=None)
        settled = finished and (
            entry.moved_to is not None
            or now - (title.downloaded_at or record.downloaded_at) >= ADDING_FOR
        )
        title = replace(title, progress=None, settled=settled)
        if had or not self._had.has_library or now - record.downloaded_at >= ADDING_FOR:
            return replace(title, step="ready", group="done", in_library=had)
        return replace(title, step="adding")

    # -- another language --------------------------------------------------------------------

    async def _load_originals(self, entries: Sequence[DownloadEntry]) -> None:
        """The own language of the titles that have a flag worth a card, asked for before they are read."""
        if self._originals is None or self._audio is None:
            return
        flagged = [
            entry
            for entry in entries
            if entry.moved_to is not None and any(self._audio.card_of(key) for key in entry.moved_to.videos)
        ]
        await self._originals.load(flagged)

    def _other_audio(self, entry: DownloadEntry) -> OtherAudio | None:
        """What asks the person something (owner 2026-12-29): a video with no English sound that doesn't
        start in the title's own language. English in the file, or the original language, asks nothing."""
        if self._audio is None or entry.moved_to is None:
            return None
        own = self._originals.for_entry(entry) if self._originals is not None else None
        found = [
            flag
            for key in entry.moved_to.videos
            if (flag := self._audio.card_of(key)) and flag.language != own
        ]
        if not found:
            return None
        first = found[0]
        english = all(flag.english for flag in found)
        return OtherAudio(first.language, english, len(found))

    def flagged(self, entry: DownloadEntry) -> bool:
        """What `entry` downloaded starts in another language: "Choose another…" is offered."""
        return self._other_audio(entry) is not None

    def keep_audio(self, overview: DownloadsOverview, row: str) -> bool:
        """"Keep it" on such a card: the flag goes. False when `row` names no flagged download."""
        entry = next(
            (one for one in overview.entries if f"grab:{one.record.id}" == row), None
        )
        if entry is None or entry.moved_to is None or self._audio is None:
            return False
        return any([self._audio.forget(key) for key in entry.moved_to.videos])

    # -- swaps -------------------------------------------------------------------------------

    def _unreplaced(self) -> tuple[Swapping, ...]:
        return self._stuck.unreplaced() if self._stuck is not None else ()

    async def stop_looking(self, key: str) -> bool:
        """"Stop looking" on the card of a download given up on with no other release found
        (`Title.stop_looking`): the card goes. False when `key` names no such card (any more)."""
        if self._stuck is None:
            return False
        for swap in self._unreplaced():
            if swap.removed and _key_of(swap.entry) == key:
                return self._stuck.stop_looking(swap.entry)
        return await self._send_away(key)

    def _sent_away(self, key: str, notice: Notice) -> bool:
        return self._dismissed is not None and self._dismissed.covers(key, notice.at)

    async def _send_away(self, key: str) -> bool:
        """The card of a release that held a program and was removed, with nothing after it: it
        has no row, so what is written down is that its notice was seen (`JourneyDismissed`). The
        follow, the automatic downloads and the refused hash are left alone."""
        if self._dismissed is None:
            return False
        now = self._now()
        queued = {title.key for title in self._asked(now, {})}
        for notice in await self._refused():
            refusal = self._refusal(notice, now, {}, queued)
            if (
                refusal is not None
                and refusal.stop_looking == key
                and notice.at >= now - timedelta(days=7)
                and not self._sent_away(key, notice)
            ):
                self._dismissed.drop(key)
                return True
        return False

    async def _swapped(
        self,
        since: datetime,
        films: Mapping[int, WatchlistEntry],
        add: Callable[[Title], None],
    ) -> None:
        """Downloads given up on whose new release hasn't shown: being swapped, or nothing
        else was found. Added last, so anything else known of the title speaks instead."""
        library = _Library(self._had)
        for swap in self._unreplaced():
            entry = swap.entry
            record = entry.record
            if swap.at < since or await library.has(entry):
                continue
            movie = record.media_type is MediaType.MOVIE
            film = films.get(record.media_id) if movie else None
            add(Title(
                key=_key_of(entry),
                kind="movie" if movie else "season" if record.episode is None else "episode",
                title=entry.title,
                step="looking",
                group="needs_you" if swap.removed else "busy",
                at=swap.at,
                show_id=None if movie else record.media_id,
                show=entry.show,
                movie_id=record.media_id if movie else None,
                season=record.season,
                episode=record.episode,
                poster_url=film.movie.poster_url() if film is not None else None,
                stuck=(
                    Stuck("no_release", t("It stopped, and no other release was found."), "choose")
                    if swap.removed
                    else _stalled()
                ),
                stop_looking=_key_of(entry) if swap.removed else None,
            ))

    # -- what isn't grabbed ----------------------------------------------------------------

    def _asked(self, now: datetime, films: Mapping[int, WatchlistEntry]) -> Iterable[Title]:
        """The one-click downloads waiting (found: asked for, its turn not come) or being
        searched (looking)."""
        for item in self._queued():
            media_type, media_id, season, episode = item.key
            movie = media_type is MediaType.MOVIE
            film = films.get(media_id) if movie else None
            yield Title(
                key=title_key(media_type, media_id, season, episode),
                kind="movie" if movie else "season" if episode is None else "episode",
                title=item.label,
                step="found" if item.state is QueueState.WAITING else "looking",
                group="busy",
                at=now,
                show_id=None if movie else media_id,
                movie_id=media_id if movie else None,
                season=season,
                episode=episode,
                poster_url=film.movie.poster_url() if film is not None else None,
            )

    def _refusal(
        self,
        notice: Notice,
        now: datetime,
        films: Mapping[int, WatchlistEntry],
        queued: set[str],
    ) -> Title | None:
        values = notice.values
        media_type, media_id = values.get("media_type"), values.get("media_id")
        if not isinstance(media_type, str) or not isinstance(media_id, int):
            return None
        season, episode = values.get("season"), values.get("episode")
        season = season if isinstance(season, int) else None
        episode = episode if isinstance(episode, int) else None
        kind = MediaType(media_type)
        movie = kind is MediaType.MOVIE
        key = title_key(kind, media_id, season, episode)
        film = films.get(media_id) if movie else None
        name = str(values.get("title", ""))
        again = key in queued
        stuck = (
            Stuck("refused_again", t("It held a program · trying another."))
            if again
            else Stuck("refused", t("It held a program and was removed."), "choose")
        )
        return Title(
            key=key,
            kind="movie" if movie else "season" if episode is None else "episode",
            title=name,
            step="looking",
            group="busy" if again else "needs_you",
            at=notice.at,
            show_id=None if movie else media_id,
            movie_id=media_id if movie else None,
            season=season,
            episode=episode,
            poster_url=film.movie.poster_url() if film is not None else None,
            stuck=stuck,
            stop_looking=key if not again and self._dismissed is not None else None,
        )

    def _gave_up(self, item: GivenUp) -> Title:
        stuck = Stuck("gave_up", t("No good release was found."), "choose")
        at = item.tried_at if item.tried_at is not None else self._now()
        if item.episode is not None:
            show, episode = item.episode.show, item.episode.episode
            return Title(
                key=title_key(MediaType.TV, show.id, episode.season, episode.number),
                kind="episode",
                title=item.label,
                step="looking",
                group="needs_you",
                at=at,
                show_id=show.id,
                show=show,
                season=episode.season,
                episode=episode.number,
                stuck=stuck,
                given_up=f"episode:{episode.id}",
            )
        movie = item.movie
        assert movie is not None
        return Title(
            key=f"movie:{movie.id}",
            kind="movie",
            title=item.label,
            step="looking",
            group="needs_you",
            at=at,
            movie_id=movie.id,
            poster_url=movie.poster_url(),
            stuck=stuck,
            given_up=f"movie:{movie.id}",
        )

    async def _looking(
        self,
        since: datetime,
        now: datetime,
        films: Mapping[int, WatchlistEntry],
        add: Callable[[Title], None],
    ) -> None:
        """What the automatic downloads are looking for."""
        paused = self._auto_paused()
        episodes = await self._schedule.auto_looking(
            aired_from=since, aired_until=now - self._wait()
        )
        for entry, tries, last_try in episodes:
            show, episode = entry.show, entry.episode
            assert episode.number is not None  # specials aren't looked after
            stuck = None
            next_try = None
            if paused:
                stuck = Stuck("auto_paused", t("Automatic downloads are paused."))
            elif tries:
                stuck = Stuck("no_release", t("No good release yet."), "choose")
                if last_try is not None:
                    next_try = _after(last_try + timedelta(seconds=RUN_INTERVAL_S), now)
            add(Title(
                key=title_key(MediaType.TV, show.id, episode.season, episode.number),
                kind="episode",
                title=episode_title(show.name, episode.season, episode.number),
                step="looking",
                group="other",
                at=last_try or episode.airstamp or now,
                show_id=show.id,
                show=show,
                season=episode.season,
                episode=episode.number,
                stuck=stuck,
                next_try=next_try,
            ))
        today = now.date()
        for film in films.values():
            if not film.auto_download or film.gave_up or film.downloaded:
                continue
            if not is_out(film, today):
                continue
            last_try = film.last_try
            if last_try is not None and last_try < since:
                continue
            stuck = None
            next_try = None
            if paused:
                stuck = Stuck("auto_paused", t("Automatic downloads are paused."))
            elif film.tries:
                stuck = Stuck("no_release", t("No good release yet."), "choose")
                if last_try is not None:
                    next_try = _after(last_try + RETRY_AFTER, now)
            movie = film.movie
            add(Title(
                key=f"movie:{movie.id}",
                kind="movie",
                title=f"{movie.title} ({movie.year})" if movie.year else movie.title,
                step="looking",
                group="other",
                at=last_try or film.added_at,
                movie_id=movie.id,
                poster_url=movie.poster_url(),
                stuck=stuck,
                next_try=next_try,
            ))


def _several(entries: Sequence[DownloadEntry]) -> dict[str, tuple[Download, ...]]:
    """Each title that has more than one unfinished download in the program, as `entries`
    (newest first) have them."""
    live: dict[str, list[Download]] = {}
    for entry in entries:
        task = entry.task
        if task is None or task.task_id is None or not unfinished(entry):
            continue
        record = entry.record
        live.setdefault(_key_of(entry), []).append(Download(
            row=f"grab:{record.id}" if record.id is not None else None,
            grab_id=record.id,
            state=entry.state.value,
            progress=entry.progress,
            found_at=record.downloaded_at,
            quality=quality_words(record.release_title),
            size_bytes=task.size if task.size is not None else record.size_bytes,
            release=record.release_title or None,
        ))
    return {key: tuple(found) for key, found in live.items() if len(found) > 1}


def _key_of(entry: DownloadEntry) -> str:
    record = entry.record
    return title_key(record.media_type, record.media_id, record.season, record.episode)


def _audio_words(other: OtherAudio) -> str:
    language = next(
        (t(name) for code, name in SUBTITLE_LANGUAGES.items() if code.lower() == other.language),
        other.language,
    )
    if other.count > 1:
        if other.english:
            return t(
                "{n} episodes start in {language}. English is in the files too.",
                n=other.count,
                language=language,
            )
        return t(
            "{n} episodes are in {language}, with no English sound.",
            n=other.count,
            language=language,
        )
    if other.english:
        return t("It starts in {language}. English is in the file too.", language=language)
    return t("It's in {language}, with no English sound.", language=language)


def _stalled() -> Stuck:
    return Stuck("stalled_again", t("It stopped · trying another."))


def _after(moment: datetime, now: datetime) -> datetime | None:
    """`moment` when it is still to come."""
    return moment if moment > now else None


def _task(item: TaskEntry, now: datetime) -> Title:
    """A task added in the torrent program itself."""
    recognised = item.recognised
    state = item.state
    title = Title(
        key=f"task:{item.task.task_id or item.task.name}",
        kind="task",
        title=item.title,
        step="downloading",
        group="busy",
        at=item.task.added_at or now,
        show_id=(
            recognised.show.id if recognised is not None and recognised.show is not None else None
        ),
        show=recognised.show if recognised is not None else None,
        movie_id=recognised.movie_id if recognised is not None else None,
        poster_url=recognised.poster_url if recognised is not None else None,
        progress=item.progress,
        row=f"task:{item.task.task_id}" if item.task.task_id is not None else None,
        quality=quality_words(item.task.name),
        found_at=item.task.added_at,
    )
    title = _with_task_facts(title, item.task)
    if state is DownloadState.READY:
        return replace(title, step="ready", group="done", progress=None)
    if state is DownloadState.PROBLEM:
        stuck = Stuck("program", t("The torrent program reports a problem."))
        return replace(title, group="needs_you", stuck=stuck)
    if state is DownloadState.STOPPED:
        stuck = Stuck("paused", t("The download is paused."), "resume")
        return replace(title, group="needs_you", stuck=stuck)
    eta = item.task.eta_s if state is DownloadState.DOWNLOADING else None
    return replace(title, time_left_s=eta)


def _with_task_facts(title: Title, task: RemoteTask | None) -> Title:
    """What the program says of the download: its size (else what was already known), how much
    came in while it is unfinished, the speed while it downloads, when it finished."""
    if task is None:
        return title
    state = task.state
    size = task.size if task.size is not None else title.size_bytes
    so_far = None
    if task.size is not None and state is not DownloadState.READY and task.progress < 1.0:
        so_far = round(task.size * task.progress)
    return replace(
        title,
        size_bytes=size,
        downloaded_bytes=so_far,
        speed_bps=task.speed_bps if state is DownloadState.DOWNLOADING else None,
        downloaded_at=task.completed_at if state is DownloadState.READY else None,
    )


def _sorting_of(entry: DownloadEntry, sorting: Sequence[Sorting]) -> Sorting | None:
    """MediaForge's waiting file of this grab: by the release's name, else by what the file's
    name says it is."""
    record = entry.record
    release = normalize(record.release_title)
    for item in sorting:
        if release and release in (normalize(name) for name in item.names):
            return item
    if record.media_type is MediaType.MOVIE:
        name, season = entry.title.rsplit(" (", 1)[0], None
    else:
        name, season = (entry.show.name if entry.show is not None else ""), record.season
    wanted = normalize(name)
    for item in sorting:
        if not wanted or normalize(item.title) != wanted or item.season != season:
            continue
        if record.episode is None or item.episode == record.episode:
            return item
    return None


def _sorted_out(title: Title, waiting: Sorting) -> Title:
    title = replace(title, step="sorting")
    if waiting.needs == "working":
        return title
    if waiting.needs == "match":
        stuck = Stuck("choose_match", t("MediaForge isn't sure what this is."), "match")
    else:
        stuck = Stuck("sort_on_pc", waiting.message or t("Sort it out in MediaForge."))
    return replace(
        title, group="needs_you", stuck=stuck, match=(waiting.item_id, waiting.path_key)
    )


class _Library:
    """What the library has, asked once per show and once for the films."""

    def __init__(self, had: Had) -> None:
        self._had = had
        self._shows: dict[int, tuple[frozenset[int], list[Episode]]] = {}
        self._films: PlexFilms | None = None

    async def has(self, entry: DownloadEntry) -> bool:
        if not self._had.has_library:
            return False
        record = entry.record
        if record.media_type is MediaType.MOVIE:
            if self._films is None:
                self._films = await self._had.plex_films()
            return self._films.has(record.media_id)
        if record.media_id not in self._shows:
            self._shows[record.media_id] = (
                await self._had.had_episodes(record.media_id),
                await self._had.episodes(record.media_id),
            )
        had, episodes = self._shows[record.media_id]
        aired = record.downloaded_at.date()
        wanted = [
            episode.id
            for episode in episodes
            if episode.season == record.season
            and (
                episode.number == record.episode
                if record.episode is not None
                # A season pack held what had aired when it was grabbed.
                else episode.number is not None
                and (episode.air_date is None or episode.air_date <= aired)
            )
        ]
        return bool(wanted) and all(episode_id in had for episode_id in wanted)
