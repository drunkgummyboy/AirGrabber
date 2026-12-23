"""`GET /v1/coming-up`: one list for the phone, nearest day first.

Series come from the calendar of the person the phone follows, films from that person's watchlist
(never the one selected on the PC). A film out before the window stays listed until it is fetched,
or it would never get its button; a film further off than the window waits, and one without a date
comes last. A special has no episode number to download by, and isn't listed.

A grabbed film stays on the lists (its switch off, `WatchlistEntry.downloaded`), but Coming up
lists it only while it is on its way or done there: while the PC's Downloads page has it, and for
a moment before the page has looked again; after that it has been fetched and leaves Coming up,
as before 2026-11-17, when a grab took it off every list. A film taken off the list after its grab
is listed from the Downloads page in the same way (`GrabbedFilms`). The history doesn't say whose
grab it was: what the lists looked like while the film was on them does, as far as this run has
seen them. A film not seen on any list shows on every phone.

`state` says what the PC says, from the same sources:

- `downloading`: a one-click run at work or waiting (`QuickDownloadService`, `DownloadQueue`), or
  the Downloads page (`DownloadStatusService.latest`) says it's on its way or paused, or it was
  grabbed a moment ago.
- `downloaded`: the Downloads page says it's finished, or it's in Plex or grabbed lately and on its
  way there (the calendar's marks, none without Plex). "Status unknown" on that page isn't finished:
  it also means the program can't be reached just now, whatever the grab's progress.
- `not_out`: not aired (`Episode.has_aired`), not out (`is_out`).
- `can_download`: the rest. A grab known only from the download history gets no mark here either
  (the owner's decision for 3.1.0): a tap says it was downloaded already.

An episode whose `note` is "downloaded" because AirGrabber grabbed it lately and the library
doesn't have it yet also carries `on_its_way: true` (2026-12-18: the apps say "On its way"; what only
the user's folders have stays "✓ Downloaded", `note` is the same for both for old Companions).

It answers without a library too (2026-12-11), as the window's calendar lists the episodes then:
nothing says what is had, so no `note`, and nothing is `downloaded`, not even a grab the Downloads
page finished.

Episodes and films carry `backdrop_url` for the calendar's cards (backdrops.py), and the answer
says `backdrops_pending` while some are still being looked up.

`films=1` (hello's `calendar_films`) asks for the calendar's films instead: `items` then holds no
films, and `films` has them on their digital day (calendar_films.py).

An episode whose download needs the person (the download journey's "needs you": the automatic
downloads gave up on it, its download is stuck, paused or reported as a problem by the torrent
program, a season pack counts for its episodes) also carries `needs_you: true` (2026-12-18, hello's
`needs_you_marks`; only when true): the same meaning as the Downloads page's "Needs you" chip. It is
read from the journey's titles (`needs_you`, kept NEEDS_YOU_FRESH_S) and a journey that can't be
built leaves the mark out; films keep their own `gave_up` on /v1/watchlist.

A `downloading` item also says how far it is (`progress`, app/services/phone/progress.py: 0 to
100, null when the Downloads page doesn't know); the others carry no `progress`.

It logs only the exception type when what needs the person can't be worked out. A `poster_url` that could hold a secret isn't sent.
"""

from __future__ import annotations

import asyncio
import functools
import logging
import re
import time
from collections.abc import Awaitable, Callable, Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from typing import TYPE_CHECKING, Any, Literal
from urllib.parse import urlsplit

from app.i18n import t
from app.models import (
    CalendarEntry,
    DownloadEntry,
    DownloadState,
    Episode,
    GrabTarget,
    MediaType,
    Movie,
    PairedPhone,
    Show,
    WatchlistEntry,
)
from app.models.plex import PlexFilms
from app.services.download_queue import DownloadQueue, target_key
from app.services.download_status import DownloadStatusService
from app.services.downloads import DownloadService
from app.services.library import LibraryService
from app.services.phone.progress import Progress, on_its_way, progress_now
from app.services.phone.server import Handler, Reply, Request, bad_request, error_reply
from app.services.profiles import ProfileService
from app.services.quick_download import QuickDownloadService
from app.services.watchlist import WatchlistService, available_on, is_out

if TYPE_CHECKING:  # calendar_films.py reads this module (through watchlist.py)
    from app.services.phone.backdrops import Backdrops
    from app.services.phone.calendar_films import CalendarFilms, FilmState

log = logging.getLogger(__name__)

DEFAULT_DAYS = 21
MAX_DAYS = 366
JUST_GRABBED_S = 60.0  # by then the Downloads page has looked again (AFTER_GRAB_S, and its checks)
NEEDS_YOU_FRESH_S = 15.0  # what needs the person is worked out at most this often

ItemState = Literal["not_out", "can_download", "downloading", "downloaded"]
# An episode's pill (calendar_parity, 2026-11-29): the PC calendar card's note.
Note = Literal["missing", "new", "in_plex", "in_library", "downloaded"]
# The PC calendar's suggestions a day: at most this many (its first plus extras), picked from a
# pool twice that size (app/ui/views/calendar_view.py's SUGGESTION_CAP / SUGGESTION_POOL).
SUGGESTION_CAP = 12
SUGGESTION_POOL = 2 * SUGGESTION_CAP
# TMDB ids looked up at once: one at a time a fresh server took ~13 s for a month's suggestions
# (2026-11-30, 223 shows), so the desktop's first calendar came up empty; 8 at once took ~2 s.
LOOKUPS_AT_ONCE = 8
# An ask waits at most this long for the lookups it needs (2026-12-06: a cold start with 250 shows took
# ~9 s for a 60-day window, and longer on TMDB's slow days); a lookup that isn't back by then goes on in
# the background, the ask answers with `tmdb_id: null` for those shows and `tmdb_pending: true`, and the
# next ask finds them done. A show TMDB has no id for (or couldn't answer for) is asked again after
# NO_ID_S; one it answered for stays known for the run.
LOOKUP_WAIT_S = 2.5
NO_ID_S = 120.0
# The first ask of a person starts (WARM_EVERY_S apart at most) a background pass that looks up every
# show airing in the next WARM_DAYS, WARM_AT_ONCE at a time, so later asks find the ids already there.
WARM_DAYS = 70
WARM_AT_ONCE = 6
WARM_EVERY_S = 600.0
_TargetKey = tuple[MediaType, int, int | None, int | None]

_YEAR_AT_THE_END = re.compile(r"^(.+) \((\d{4})\)$")


def person_gone(phone: PairedPhone | None, profiles: ProfileService) -> Reply | None:
    """The answer for a phone whose person has been removed; None while they're still here. Such
    a phone is never given someone else's lists: connecting again makes it follow someone."""
    assert phone is not None  # the server lets only paired phones through
    if profiles.get(phone.profile_id) is not None:
        return None
    return error_reply(
        401,
        "not_paired",
        t(
            "The person this phone follows was removed from AirGrabber, "
            "so connect the phone again from AirGrabber's Settings."
        ),
    )


def safe_poster(url: str | None) -> str | None:
    """A plain web address, or nothing: a query, a sign-in or a fragment could hold a key."""
    if not url:
        return None
    parts = urlsplit(url)
    plain = not (parts.query or parts.fragment or "@" in parts.netloc)
    return url if plain and parts.scheme in {"http", "https"} else None


def airs_at(episode: Episode) -> str | None:
    """When it airs, in the PC's local time with its offset ("2026-11-30T21:00:00+01:00"), as
    the window's spotlight tag reads it ("TONIGHT · 21:00"); None when TVMaze has no time."""
    if episode.airstamp is None:
        return None
    return episode.airstamp.astimezone().isoformat(timespec="seconds")


def _page_states(entries: Iterable[DownloadEntry]) -> dict[_TargetKey, ItemState]:
    """What the Downloads page says per grabbed target; on its way beats finished. A problem, a
    grab the program never picked up or an unknown status says nothing: a tap then says it was
    downloaded already, and can be asked to do it again."""
    states: dict[_TargetKey, ItemState] = {}
    for entry in entries:
        grab = entry.record
        for season in grab.seasons or (None,):  # a pack of several seasons is each one's
            key = (grab.media_type, grab.media_id, season, grab.episode)
            if on_its_way(entry):
                states[key] = "downloading"
            elif entry.state is DownloadState.READY or entry.moved_to is not None:
                states.setdefault(key, "downloaded")
    return states


@dataclass(slots=True)
class _SeenFilm:
    entry: WatchlistEntry
    people: set[int] = field(default_factory=set)


class GrabbedFilms:
    """What's known of the films on the lists, kept for when one is taken off after its grab."""

    def __init__(self, status: DownloadStatusService) -> None:
        self._status = status
        self._seen: dict[int, _SeenFilm] = {}

    def remember(self, lists: Mapping[int, Sequence[WatchlistEntry]]) -> None:
        """Everyone's lists as they are now (person -> films). Films on none stay as last seen."""
        people: dict[int, set[int]] = {}
        for person, entries in lists.items():
            for entry in entries:
                people.setdefault(entry.movie_id, set()).add(person)
                self._seen[entry.movie_id] = _SeenFilm(entry)
        for movie_id, holders in people.items():
            self._seen[movie_id].people = holders

    def note(self, entry: WatchlistEntry, person: int) -> None:
        """A phone asked about this film on its person's list."""
        self._seen.setdefault(entry.movie_id, _SeenFilm(entry)).people.add(person)

    def rows(self) -> dict[int, DownloadEntry]:
        """The films on the Downloads page now, by TMDB id."""
        overview = self._status.latest
        if overview is None:
            return {}
        return {
            entry.record.media_id: entry
            for entry in overview.entries
            if entry.record.media_type is MediaType.MOVIE
        }

    def concerns(self, movie_id: int, person: int) -> bool:
        """False only when it's known to have been on other people's lists and not on theirs."""
        seen = self._seen.get(movie_id)
        return seen is None or person in seen.people

    def seen(self, movie_id: int) -> WatchlistEntry | None:
        seen = self._seen.get(movie_id)
        return seen.entry if seen is not None else None

    def movie(self, movie_id: int) -> Movie | None:
        """The film as seen on a list, else as far as its Downloads page row tells."""
        seen = self.seen(movie_id)
        if seen is not None:
            return seen.movie
        row = self.rows().get(movie_id)
        if row is None:
            return None
        found = _YEAR_AT_THE_END.match(row.title)
        if found is None:
            return Movie(id=movie_id, title=row.title)
        return Movie(
            id=movie_id, title=found.group(1), release_date=date(int(found.group(2)), 1, 1)
        )


class _NewestFirst:
    """LOOKUPS_AT_ONCE places for the TMDB lookups, given to the newest waiter first: the ask the
    phone is waiting on now goes before the tail of an older, bigger one (a 60-day row asked a
    moment ago must not hold up one day). The oldest ones are covered by `LOOKUP_WAIT_S`. A waiter
    asked for again (`bump`: a newer ask wants the show an older one queued) moves to the front,
    and the background pass's waiters (`urgent` False) only get a place when no ask's is waiting."""

    def __init__(self, size: int) -> None:
        self._free = size
        self._waiting: list[_Waiter] = []

    def bump(self, key: int) -> None:
        """The waiter for `key`, if one, is an ask's now and goes first."""
        for place, waiter in enumerate(self._waiting):
            if waiter.key == key:
                waiter.urgent = True
                self._waiting.append(self._waiting.pop(place))
                return

    async def enter(self, key: int, *, urgent: bool = True) -> None:
        if self._free > 0 and not self._waiting:
            self._free -= 1
            return
        waiter = _Waiter(key, urgent, asyncio.get_running_loop().create_future())
        self._waiting.append(waiter)
        try:
            await waiter.turn
        except BaseException:
            if waiter in self._waiting:
                self._waiting.remove(waiter)
            elif not waiter.turn.cancelled():  # had its place, but was cancelled before using it
                self.leave()
            raise

    def leave(self) -> None:
        while self._waiting:
            first = next(
                (place for place in range(len(self._waiting) - 1, -1, -1) if self._waiting[place].urgent),
                len(self._waiting) - 1,
            )
            waiter = self._waiting.pop(first)
            if not waiter.turn.done():
                waiter.turn.set_result(None)
                return
        self._free += 1


@dataclass(eq=False, slots=True)
class _Waiter:
    key: int
    urgent: bool
    turn: asyncio.Future[None]


class ComingUp:
    def __init__(
        self,
        library: LibraryService,
        watchlist: WatchlistService,
        status: DownloadStatusService,
        downloads: DownloadService,
        quick: QuickDownloadService,
        queue: DownloadQueue,
        profiles: ProfileService,
        films: GrabbedFilms,
        *,
        now: Callable[[], datetime] = lambda: datetime.now().astimezone(),
        clock: Callable[[], float] = time.monotonic,
        tmdb_id_of: Callable[[Show], Awaitable[int | None]] | None = None,
        folders_only: Callable[[], bool] = lambda: False,
        calendar: CalendarFilms | None = None,
        backdrops: Backdrops | None = None,
        needs_you: Callable[[], Awaitable[frozenset[str]]] | None = None,
    ) -> None:
        """`now`: an aware instant, whose time zone decides which day "today" is; `clock`:
        seconds. Both for tests. `tmdb_id_of`: a (TVMaze) show's TMDB id
        (DiscoveryService.show_tmdb_id): an episode's `tmdb_id`, which the tablet opens the show's
        page by (the tracking contract, 2026-11-23); without it, or without one, null.
        `folders_only`: the folder library is the only source (a note's "in_library" words).
        `calendar`: the calendar's films (`films=1`). `backdrops`: the cards' scene pictures.
        `needs_you`: the journey's keys ("episode:<show>:<season>:<episode>", "season:<show>:<season>")
        of the titles that need the person."""
        self._needs_you = needs_you
        self._needy: tuple[float, frozenset[str]] | None = None
        self._calendar = calendar
        self._backdrops = backdrops
        self._tmdb_id_of = tmdb_id_of
        self._folders_only = folders_only
        self._library = library
        self._watchlist = watchlist
        self._status = status
        self._quick = quick
        self._queue = queue
        self._profiles = profiles
        self._grabbed_films = films
        self._now = now
        self._clock = clock
        self._grabbed_at: dict[_TargetKey, float] = {}
        # A (TVMaze) show's TMDB id as last answered, and when; lookups in flight (shared by every ask).
        self._ids: dict[int, tuple[int | None, float]] = {}
        self._lookups: dict[int, asyncio.Task[int | None]] = {}
        self._slots = _NewestFirst(LOOKUPS_AT_ONCE)
        self._warmed: dict[int, float] = {}
        self._background: set[asyncio.Task[Any]] = set()
        downloads.subscribe_grabs(self._on_grab)

    def routes(self) -> dict[tuple[str, str], Handler]:
        return {("GET", "/v1/coming-up"): self._coming_up}

    def _on_grab(self, target: GrabTarget) -> None:
        self._grabbed_at[target_key(target)] = self._clock()

    async def _coming_up(self, request: Request) -> Reply:
        problem = person_gone(request.phone, self._profiles)
        if problem is not None:
            return problem
        assert request.phone is not None
        now = self._now()
        today = now.date()
        window = _window(request.query, today)
        if window is None:
            return bad_request()
        start, end = window
        loop = asyncio.get_running_loop()
        until = loop.time() + LOOKUP_WAIT_S  # the pictures wait within the ids' own time
        # Beside the episodes' own lookups, so their waits don't add up.
        calendar = None
        if request.query.get("films") == "1" and self._calendar is not None:
            calendar = asyncio.create_task(
                self._calendar_films(self._calendar, request.phone.profile_id, start, end)
            )
        items, pending = await self._episodes(request.phone.profile_id, start, end, now)
        unnamed = pending  # an episode without its id has no picture yet either
        self._warm(request.phone.profile_id)  # after this ask's own lookups are queued: they go first
        if calendar is None:
            items += await self._films(request.phone.profile_id, start, end, today)
        if request.query.get("suggestions") == "1":
            more, late = await self._suggestions(request.phone.profile_id, start, end, today)
            items += more
            pending = pending or late
        # By day, then what's on that day in a steady order; no date comes last.
        items.sort(
            key=lambda item: (
                item["date"] or date.max.isoformat(),
                item["title"].casefold(),
                item["season"] or 0,
                item["episode"] or 0,
            )
        )
        # `tmdb_pending` (added 2026-12-06): some `tmdb_id`s are null only because their lookup is still
        # running; asking again a few seconds later has them.
        body: dict[str, Any] = {"items": items, "tmdb_pending": pending}
        films: list[dict[str, Any]] = []
        if calendar is not None:
            assert self._calendar is not None
            films, body["films_pending"] = await calendar
            body["films"] = films
            body["only_watchlist"] = self._calendar.only_watchlist(request.phone.profile_id)
        if self._backdrops is not None:
            wait = max(0.0, min(self._backdrops.wait_s, until - loop.time()))
            late = await self._backdrops.add([*items, *films], wait)
            body["backdrops_pending"] = late or unnamed
        return Reply(200, body)

    async def _calendar_films(
        self, calendar: CalendarFilms, person: int, start: date, end: date
    ) -> tuple[list[dict[str, Any]], bool]:
        plex = await self._library.plex_films()
        return await calendar.films(person, start, end, plex=plex, state=self._film_state(plex))

    def _film_state(self, plex: PlexFilms) -> FilmState:
        page = self._page()
        progress = progress_now(self._status)

        def film_state(movie_id: int, imdb_id: str | None, out: bool) -> dict[str, Any]:
            found = self._state(
                (GrabTarget(media_type=MediaType.MOVIE, media_id=movie_id),),
                out=out,
                have=plex.has(movie_id, imdb_id),
                page=page,
            )
            if found != "downloading":
                return {"state": found}
            return {"state": found, "progress": progress.film(movie_id)}

        return film_state

    async def _episodes(
        self, person: int, start: date, end: date, now: datetime
    ) -> tuple[list[dict[str, Any]], bool]:
        entries = await self._library.calendar(start, end, profile_id=person)
        # Had: the main source's (Plex's, or the folders' alone), and on the PC, not in Plex yet
        # (a recent grab, or beside Plex what only the user's own folders have).
        in_plex = await self._library.plex_between(start, end)
        on_its_way = await self._library.downloaded_between(start, end, today=now.date())
        # Of those, what AirGrabber grabbed lately: the apps say "On its way" for them, not
        # "✓ Downloaded" (what only the user's folders have; `note` stays "downloaded" for both).
        grabbed = await self._library.grabbed_between(start, end, today=now.date())
        page = self._page()
        progress = progress_now(self._status)
        # The PC card's pill (calendar_parity): missing, new, or what is had, by the PC's rules;
        # none without a library (the owner's 3.1.0 rule).
        notes = await self._notes(person, start, end, now, in_plex, on_its_way)
        needy = await self._needy_keys() if entries else frozenset[str]()
        items = []
        tmdb_ids, pending = await self._tmdb_ids(entry.show for entry in entries)
        # `order`: the PC calendar's own order (airing time, then name; `library.calendar`), which
        # a day's cards keep there; the reply itself is sorted by title within a day.
        for order, entry in enumerate(entries):
            episode = entry.episode
            if episode.number is None:
                continue
            target = GrabTarget(
                media_type=MediaType.TV,
                media_id=entry.show.id,
                season=episode.season,
                episode=episode.number,
            )
            pack = GrabTarget(
                media_type=MediaType.TV, media_id=entry.show.id, season=episode.season
            )
            state = self._state(
                (target, pack),
                out=episode.has_aired(now),
                have=episode.id in in_plex or episode.id in on_its_way,
                page=page,
            )
            item: dict[str, Any] = {
                "kind": "episode",
                "id": entry.show.id,
                "season": episode.season,
                "episode": episode.number,
                "title": entry.show.name,
                "tmdb_id": tmdb_ids[entry.show.id],  # the show's (added 2026-11-23)
                "episode_name": episode.name or None,  # added 2026-11-23
                "code": episode.code,
                "date": episode.air_date.isoformat() if episode.air_date else None,
                "airs_at": airs_at(episode),  # added 2026-11-30 (the spotlight's time)
                "poster_url": safe_poster(entry.show.poster_url),
                "state": state,
                "note": notes(episode.id),  # added 2026-11-29 (calendar_parity)
                # Where it airs, as the PC card's "S01E07 · Disney+" (`with_source`); added 2026-11-30
                "network": entry.show.network or None,
                "order": order,  # added 2026-11-30
            }
            if item["note"] == "downloaded" and episode.id in grabbed:
                item["on_its_way"] = True  # added 2026-12-18; only when true
            if needy and (
                f"episode:{entry.show.id}:{episode.season}:{episode.number}" in needy
                or f"season:{entry.show.id}:{episode.season}" in needy
            ):
                item["needs_you"] = True  # added 2026-12-18; only when true
            if state == "downloading":
                item["progress"] = progress.episode(entry.show.id, episode.season, episode.number)
            items.append(item)
        return items, pending

    async def _tmdb_ids(self, shows: Iterable[Show]) -> tuple[dict[int, int | None], bool]:
        """Each (TVMaze) show's TMDB id, and whether some are still being looked up. Known ids
        come at once (`_ids`); the rest are looked up LOOKUPS_AT_ONCE at a time, across every ask
        (`_lookup`: one lookup per show, however many asks want it), and an ask waits for them at
        most LOOKUP_WAIT_S: a lookup not back by then goes on in the background and its show is
        None here, with the second value True. All None without a lookup."""
        distinct = {show.id: show for show in shows}
        if self._tmdb_id_of is None:
            return dict.fromkeys(distinct), False
        ids: dict[int, int | None] = {}
        waiting: dict[int, asyncio.Task[int | None]] = {}
        for show_id, show in distinct.items():
            known = self._known(show_id)
            if known is None:
                waiting[show_id] = self._lookup(show)
            else:
                ids[show_id] = known[0]
        pending = False
        if waiting:
            done, _ = await asyncio.wait(waiting.values(), timeout=LOOKUP_WAIT_S)
            for show_id, task in waiting.items():
                if task in done:
                    ids[show_id] = task.result()
                else:
                    ids[show_id] = None
                    pending = True
        return ids, pending

    def _known(self, show_id: int) -> tuple[int | None] | None:
        """(its TMDB id,) when the answer is there and still good, else None."""
        found = self._ids.get(show_id)
        if found is None:
            return None
        tmdb_id, when = found
        if tmdb_id is None and self._clock() - when >= NO_ID_S:
            return None
        return (tmdb_id,)

    def _lookup(self, show: Show, *, urgent: bool = True) -> asyncio.Task[int | None]:
        """The lookup of this show's TMDB id in flight, or a new one. `urgent`: an ask wants it (the
        background pass doesn't, and never moves one up)."""
        task = self._lookups.get(show.id)
        if task is not None:
            if urgent:
                self._slots.bump(show.id)  # asked for again: this ask is the newest to want it
        else:
            task = asyncio.create_task(self._look_up(show, urgent), name="coming-up-tmdb-id")
            self._lookups[show.id] = task
            task.add_done_callback(functools.partial(self._lookup_done, show.id))
        return task

    def _lookup_done(self, show_id: int, task: asyncio.Task[int | None]) -> None:
        if self._lookups.get(show_id) is task:
            del self._lookups[show_id]

    async def _look_up(self, show: Show, urgent: bool) -> int | None:
        lookup = self._tmdb_id_of
        assert lookup is not None
        await self._slots.enter(show.id, urgent=urgent)
        try:
            known = self._known(show.id)
            if known is not None:  # answered while this one waited for its turn
                return known[0]
            try:
                tmdb_id = await lookup(show)
            except Exception:  # the lookup says its own failures as None; nothing else may stop a list
                tmdb_id = None
            self._ids[show.id] = (tmdb_id, self._clock())
            return tmdb_id
        finally:
            self._slots.leave()

    def _warm(self, person: int) -> None:
        """Start the background pass that looks up the ids of the person's coming shows (at most
        once in WARM_EVERY_S), so the next asks find them."""
        if self._tmdb_id_of is None:
            return
        now = self._clock()
        last = self._warmed.get(person)
        if last is not None and now - last < WARM_EVERY_S:
            return
        self._warmed[person] = now
        task = asyncio.create_task(self._warm_up(person), name="coming-up-warm")
        self._background.add(task)
        task.add_done_callback(self._background.discard)

    async def _warm_up(self, person: int) -> None:
        try:
            today = self._now().date()
            entries = await self._library.calendar(
                today, today + timedelta(days=WARM_DAYS), profile_id=person
            )
        except Exception:  # a pass that can't read the calendar just doesn't warm anything
            return
        queue = [
            show
            for show in {entry.show.id: entry.show for entry in entries}.values()
            if self._known(show.id) is None or self._backdrops is not None
        ]

        async def worker() -> None:
            while queue:
                show = queue.pop()
                tmdb_id = (
                    await self._lookup(show, urgent=False)
                    if self._known(show.id) is None
                    else self._ids[show.id][0]
                )
                if tmdb_id is not None and self._backdrops is not None:
                    await self._backdrops.warm(tmdb_id)

        await asyncio.gather(*(worker() for _ in range(WARM_AT_ONCE)), return_exceptions=True)

    async def settle(self) -> None:
        """Wait for the background lookups (tests)."""
        while True:
            tasks = [one for one in (*self._background, *self._lookups.values()) if not one.done()]
            if not tasks:
                return
            await asyncio.gather(*tasks, return_exceptions=True)

    async def _needy_keys(self) -> frozenset[str]:
        """The journey's keys that need the person, as of NEEDS_YOU_FRESH_S ago at most."""
        if self._needs_you is None:
            return frozenset()
        now = self._clock()
        if self._needy is not None and now - self._needy[0] < NEEDS_YOU_FRESH_S:
            return self._needy[1]
        try:
            keys = await self._needs_you()
        except Exception as exc:  # noqa: BLE001 - the calendar goes on without the mark
            log.warning("Coming up: what needs you could not be worked out: %s", type(exc).__name__)
            keys = frozenset()
        self._needy = (now, keys)
        return keys

    async def _notes(
        self,
        person: int,
        start: date,
        end: date,
        now: datetime,
        in_plex: frozenset[int],
        downloaded: frozenset[int],
    ) -> Callable[[int], Note | None]:
        """Each episode's pill as the PC's calendar card has it (`card_note`): missing wins,
        then new, then in the main source ("in_plex", or "in_library" with the folders alone),
        then on this PC and not in it yet ("downloaded"); none without a library."""
        if not self._library.has_library:
            return lambda _episode: None
        missing = await self._library.missing_between(start, end, profile_id=person, now=now)
        new = await self._library.new_between(start, end, profile_id=person, now=now)
        had: Note = "in_library" if self._folders_only() else "in_plex"

        def note(episode: int) -> Note | None:
            if episode in missing:
                return "missing"
            if episode in new:
                return "new"
            if episode in in_plex:
                return had
            if episode in downloaded:
                return "downloaded"
            return None

        return note

    async def _suggestions(
        self, person: int, start: date, end: date, today: date
    ) -> tuple[list[dict[str, Any]], bool]:
        """The PC calendar's per-day suggestions (shows the person doesn't follow), best first
        within a day (`rank` 0, 1, …), at most SUGGESTION_CAP a day and no show twice on a day;
        none for the week rows (7 days from `start`) that have passed (`suggestion_start`). The
        app picks from them as the PC does: each day's first, more to fill quiet days up to the
        row's busiest, no show twice in a week row."""
        first = suggestion_start(start, end, today=today)
        if first is None:
            return [], False
        entries = await self._library.suggestions(
            first, end, profile_id=person, per_day=SUGGESTION_POOL
        )
        ranked: dict[date, list[CalendarEntry]] = {}
        for entry in entries:
            day = entry.episode.air_date
            if day is None:
                continue
            picks = ranked.setdefault(day, [])
            if len(picks) < SUGGESTION_CAP and all(one.show.id != entry.show.id for one in picks):
                picks.append(entry)
        tmdb_ids, pending = await self._tmdb_ids(
            entry.show for picks in ranked.values() for entry in picks
        )
        items: list[dict[str, Any]] = []
        for day, picks in ranked.items():
            for rank, entry in enumerate(picks):
                tmdb_id = tmdb_ids[entry.show.id]
                items.append(
                    {
                        "kind": "suggestion",
                        "id": entry.show.id,
                        "title": entry.show.name,
                        "tmdb_id": tmdb_id,  # what `POST /v1/follow` takes (find.py)
                        "code": entry.episode.code,
                        "season": entry.episode.season,
                        "episode": entry.episode.number,
                        "date": day.isoformat(),
                        "airs_at": airs_at(entry.episode),  # added 2026-11-30
                        "poster_url": safe_poster(entry.show.poster_url),
                        "rank": rank,
                        "network": entry.show.network or None,  # the PC tip's source (2026-11-30)
                    }
                )
        return items, pending

    async def _films(
        self, person: int, start: date, end: date, today: date
    ) -> list[dict[str, Any]]:
        lists = {
            one.id: await self._watchlist.by_release_of(one.id) for one in self._profiles.people
        }
        self._grabbed_films.remember(lists)
        plex = await self._library.plex_films()
        page = self._page()
        progress = progress_now(self._status)
        rows = self._grabbed_films.rows()
        items = []
        for entry in lists.get(person, ()):
            day = available_on(entry)
            if day is not None and day > end:
                continue
            state = self._state(
                (GrabTarget(media_type=MediaType.MOVIE, media_id=entry.movie.id),),
                out=is_out(entry, today),
                have=plex.has(entry.movie.id, entry.imdb_id or entry.movie.imdb_id),
                page=page,
            )
            fetched_long_ago = day is not None and day < start and state == "downloaded"
            # Downloaded (it stays on the list): only while the Downloads page has it or it's on
            # its way, as a grab off the list is shown; else it was fetched and has left.
            fetched = entry.downloaded and state != "downloading"
            if not (fetched_long_ago or fetched) or entry.movie.id in rows:
                items.append(_film_item(entry.movie, day, state, progress))
        on_the_list = {entry.movie.id for entry in lists.get(person, ())}
        for movie_id in self._films_grabbed_lately(rows):
            if movie_id not in on_the_list and self._grabbed_films.concerns(movie_id, person):
                items.append(
                    self._grabbed_item(movie_id, rows.get(movie_id), plex, page, progress)
                )
        return items

    def _films_grabbed_lately(self, rows: Mapping[int, DownloadEntry]) -> list[int]:
        """On the Downloads page, or just grabbed and known well enough to name."""
        just_grabbed = [
            key[1]
            for key in list(self._grabbed_at)
            if key[0] is MediaType.MOVIE
            and self._just_grabbed(key)
            and self._grabbed_films.seen(key[1]) is not None
        ]
        return list(dict.fromkeys([*rows, *just_grabbed]))

    def _grabbed_item(
        self,
        movie_id: int,
        row: DownloadEntry | None,
        plex: PlexFilms,
        page: dict[_TargetKey, ItemState],
        progress: Progress,
    ) -> dict[str, Any]:
        seen = self._grabbed_films.seen(movie_id)
        movie = self._grabbed_films.movie(movie_id)
        assert movie is not None  # seen on a list, or on the Downloads page
        day = available_on(seen) if seen is not None else None
        if day is None and row is not None:
            day = row.record.downloaded_at.date()
        state = self._state(
            (GrabTarget(media_type=MediaType.MOVIE, media_id=movie_id),),
            out=True,
            have=plex.has(movie_id, (seen.imdb_id if seen is not None else None) or movie.imdb_id),
            page=page,
        )
        return _film_item(movie, day, state, progress)

    def _page(self) -> dict[_TargetKey, ItemState]:
        overview = self._status.latest
        return _page_states(overview.entries) if overview is not None else {}

    def _state(
        self,
        targets: Collection[GrabTarget],
        *,
        out: bool,
        have: bool,
        page: dict[_TargetKey, ItemState],
    ) -> ItemState:
        """`targets`: what it is, and for an episode also its season's pack."""
        keys = [target_key(target) for target in targets]
        said = [page[key] for key in keys if key in page]
        if (
            "downloading" in said
            or any(self._quick.is_running(target) for target in targets)
            or any(self._queue.is_active(key) for key in keys)
        ):
            return "downloading"
        if said:  # finished there; without a library not even that is marked (3.1.0)
            if self._library.has_library:
                return "downloaded"
            return "can_download" if out else "not_out"
        if any(self._just_grabbed(key) for key in keys):
            return "downloading"
        if have:
            return "downloaded"
        return "can_download" if out else "not_out"

    def _just_grabbed(self, key: _TargetKey) -> bool:
        grabbed_at = self._grabbed_at.get(key)
        if grabbed_at is None:
            return False
        if self._clock() - grabbed_at > JUST_GRABBED_S:
            del self._grabbed_at[key]
            return False
        return True


def _film_item(
    movie: Movie, day: date | None, state: ItemState, progress: Progress
) -> dict[str, Any]:
    item: dict[str, Any] = {
        "kind": "movie",
        "id": movie.id,
        "season": None,
        "episode": None,
        "title": movie.title,
        "code": None,
        "date": day.isoformat() if day else None,
        "poster_url": safe_poster(movie.poster_url()),
        "state": state,
    }
    if state == "downloading":
        item["progress"] = progress.film(movie.id)
    return item


def suggestion_start(start: date, end: date, *, today: date) -> date | None:
    """The first day that gets suggestions on week rows from `start` to `end`: the first day of
    the first row whose last day is `today` or later; None when every row has passed (the PC's
    calendar view's own rule)."""
    first = start
    while first <= end:
        if first + timedelta(days=6) >= today:
            return first
        first += timedelta(weeks=1)
    return None


def _window(query: dict[str, str], today: date) -> tuple[date, date] | None:
    """The first and last day asked for; None when they can't be read."""
    try:
        start = date.fromisoformat(query["from"]) if "from" in query else today
        days = int(query.get("days", DEFAULT_DAYS))
        if not 1 <= days <= MAX_DAYS:
            return None
        return start, start + timedelta(days=days - 1)
    except (ValueError, OverflowError):
        return None
