"""The tablet's tracking pages: My shows (docs/companion/2026-11-23-tracking-contract.md, "New").

- `GET /v1/shows`: the shows the phone's own person follows (`PairedPhone.profile_id`, never the
  person selected on the PC), the next episode's date first, then the rest by name.
- `PATCH /v1/shows/{id}` `{"auto_download": bool}`: the show's automatic-download switch; the
  answer is its item, as in the list.
- `DELETE /v1/shows/{id}`: stop following it (204).
- `POST /v1/shows/{id}/undo` (added 2026-11-30, hello's `shows_undo`): the window's Undo after
  "Remove show": the follow back exactly as it was (`LibraryService.restore`: its Auto switch and
  since when, so nothing older is fetched automatically), for UNDO_S after this person's removal
  in this run; the answer is its item. Else 404 `nothing_to_undo`.
- `POST /v1/shows/{id}/missing`: what the PC's "Download missing" does, for this one show: its
  missing episodes (`LibraryService.missing_episodes`, oldest first), at most MAX_PER_RUN,
  queued as one batch in the app's download queue. `queued`: how many went into the queue now
  (one waiting or running already isn't counted again); `left`: how many are still missing
  after the cap (a second tap takes the next ones).
- Added 2026-12-07 (hello's `missing_runs`, missing_runs.py): `GET /v1/shows/missing-runs` →
  `{"runs": [{"id", "index", "total", "done", "downloaded", "not_found", "left", "error"}]}`, the
  device's person's (index 0 while the episodes are being found; `downloaded` counts those
  downloaded already; a finished run stays 30 s), with a `missing_run` notice on each change.
  `DELETE /v1/shows/{id}/missing` (204) is its Stop: what still waits is taken out of the queue.

Every `{id}` is a **TMDB id**, as `/v1/find/series/{id}`'s: the library keys its shows by
TVMaze's id, so each followed show is translated by `tmdb_id_of` (DiscoveryService.show_tmdb_id:
the id it was found by, else TMDB's show with its IMDb id, cached). A followed show without a TMDB
id (no TMDB key, no IMDb id, TMDB can't say now) isn't listed, and can't be named by a route.

Who may: any paired device, for its own person; changing what is followed (the switch,
unfollowing, Undo) a library manager's device only since 2026-12-09, as `/v1/follow` (a viewer's
gets 403 `not_manager`); the lists, `…/missing` and its Stop stay open to every device. The list,
the switch, unfollowing and the runs answer with a library or without one (then `missing` is null: without a library the
PC shows no have / missing cues, nor does the tablet); only `…/missing` needs one (409
`no_library`). That rule is the wiring's: app/services/__init__.py hands `library_free_routes`
to PhoneService beside the routes `_needs_library` guards, and `missing_routes` among those.

`next` / `last`: the next numbered episode to air (`next_episode`, the Tracked cards' rule) and
the last numbered one aired (`Episode.has_aired`); specials (no number, season 0) are skipped.

The log gets the route's action and counts only: never a title or an id. A `poster_url` that
could hold a secret isn't sent.
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Awaitable, Callable, Iterable, Sequence
from datetime import date, datetime
from typing import Any, Literal

from app.i18n import t
from app.models import (
    CalendarEntry,
    Episode,
    FollowRecord,
    GrabTarget,
    LibraryEntry,
    MediaType,
    Show,
)
from app.services.approvals import Ask, Subject
from app.services.download_queue import DownloadQueue, QueuedDownload
from app.services.library import LibraryService, next_episode
from app.services.missing import MAX_PER_RUN
from app.services.phone.asking import AskRule
from app.services.phone.coming_up import person_gone, safe_poster
from app.services.phone.missing_runs import DONE_S, MissingRuns
from app.models.rights import Allow
from app.services.phone.server import (
    Handler,
    Reply,
    Request,
    bad_request,
    download_only,
    error_reply,
    may_download,
    may_unfollow,
    not_allowed,
)
from app.services.phone.service import NO_LIBRARY_TEXT
from app.services.profiles import ProfileService
from app.services.search import episode_request

log = logging.getLogger(__name__)

ID_DIGITS = 10  # longer is no TMDB id (and int() refuses the longest texts)
UNDO_S = 10 * 60.0  # a removal can be undone this long (this run only, in memory)

ShowStatus = Literal["continuing", "ended", "unknown"]
TmdbIdOf = Callable[[Show], Awaitable[int | None]]

# TVMaze's words (Show.status) as the phone's; "To Be Determined", "In Development" and none
# are "unknown".
_STATUS: dict[str, ShowStatus] = {"Running": "continuing", "Ended": "ended"}


def show_status(show: Show) -> ShowStatus:
    """A show's status as the phone's words (`/v1/shows`, `/v1/find/series/{id}`)."""
    return _STATUS.get(show.status or "", "unknown")


def tmdb_id_in(raw: str) -> int | None:
    """A route's `{id}` as a whole TMDB number; None when it isn't one."""
    if not (raw.isascii() and raw.isdigit()) or len(raw) > ID_DIGITS:
        return None
    return int(raw)


def _not_following() -> Reply:
    return error_reply(
        404, "not_following", t("You don't follow that show, so follow it first.")
    )


def _day(episode: Episode) -> date | None:
    if episode.air_date is not None:
        return episode.air_date
    return episode.airstamp.date() if episode.airstamp is not None else None


def _last_aired(episodes: Iterable[Episode], now: datetime) -> Episode | None:
    """The last numbered episode of a real season that has aired."""
    aired = [
        episode
        for episode in episodes
        if episode.season > 0 and episode.number is not None and episode.has_aired(now)
    ]
    return max(
        aired,
        key=lambda episode: (_day(episode) or date.min, episode.season, episode.number or 0),
        default=None,
    )


def _episode(episode: Episode | None) -> dict[str, Any] | None:
    if episode is None:
        return None
    day = _day(episode)
    return {
        "season": episode.season,
        "number": episode.number,
        "date": day.isoformat() if day is not None else None,
    }


def show_item(
    tmdb_id: int,
    entry: LibraryEntry,
    episodes: Sequence[Episode],
    missing: int | None,
    now: datetime,
    last_downloaded: datetime | None = None,
) -> dict[str, Any]:
    """One show as `/v1/shows` lists it (and PATCH answers): the one place its keys are made.
    `last_downloaded` (added 2026-11-30): its latest grab, for "Recently downloaded"."""
    show = entry.show
    item: dict[str, Any] = {
        "id": tmdb_id,
        "name": show.name,
        "poster_url": safe_poster(show.poster_url),
        "status": show_status(show),
        "imdb_id": show.imdb_id or None,  # "Open on IMDb" (added 2026-11-30)
        "auto_download": entry.auto_download,
        "next": _episode(next_episode(episodes, now)),
        "last": _episode(_last_aired(episodes, now)),
        "missing": missing,
        "last_downloaded": (
            last_downloaded.astimezone().isoformat(timespec="seconds")
            if last_downloaded is not None
            else None
        ),
    }
    if item["poster_url"] is None:
        del item["poster_url"]  # left out, as the contract says
    return item


def _order(item: dict[str, Any]) -> tuple[str, str]:
    """The next episode's date first (soonest first), then the shows with none, by name."""
    upcoming = item["next"]
    day = upcoming["date"] if upcoming is not None and upcoming["date"] else None
    return day or date.max.isoformat(), item["name"].casefold()


class PhoneShows:
    def __init__(
        self,
        library: LibraryService,
        queue: DownloadQueue,
        profiles: ProfileService,
        tmdb_id_of: TmdbIdOf,
        *,
        now: Callable[[], datetime] = lambda: datetime.now().astimezone(),
        clock: Callable[[], float] = time.monotonic,
        runs_changed: Callable[[], None] = lambda: None,
        run_done_s: float = DONE_S,
    ) -> None:
        """`tmdb_id_of`: a followed (TVMaze) show's TMDB id (DiscoveryService.show_tmdb_id).
        `now`: an aware instant, whose time zone decides which day "today" is; `clock`:
        seconds; both for tests. `runs_changed`: told when a Download missing run changes
        (the `missing_run` notice); `run_done_s`: how long a finished one stays (tests)."""
        self._library = library
        self._queue = queue
        self._runs = MissingRuns(queue, runs_changed, done_s=run_done_s)
        self._profiles = profiles
        self._tmdb_id_of = tmdb_id_of
        self._now = now
        self._clock = clock
        # (person, TMDB id) → the follow as it was before its removal, and when (for Undo).
        self._removed: dict[tuple[int, int], tuple[FollowRecord, float]] = {}

    def library_free_routes(self) -> dict[tuple[str, str], Handler]:
        """The routes that answer with a library or without one."""
        return {
            ("GET", "/v1/shows"): self._list,
            ("PATCH", "/v1/shows/{id}"): self._switch,
            ("DELETE", "/v1/shows/{id}"): may_unfollow(self._unfollow),
            ("POST", "/v1/shows/{id}/undo"): may_unfollow(self._undo),
            ("GET", "/v1/shows/missing-runs"): self._missing_run_list,
            ("DELETE", "/v1/shows/{id}/missing"): may_download(self._stop_missing),
        }

    def missing_routes(self) -> dict[tuple[str, str], Handler]:
        """The route that needs a library (`_needs_library` guards it in the app)."""
        return {("POST", "/v1/shows/{id}/missing"): download_only(self._download_missing)}

    def routes(self) -> dict[tuple[str, str], Handler]:
        return {**self.library_free_routes(), **self.missing_routes()}

    # -- the shows followed, by TMDB id ----------------------------------------------------------

    async def _followed(self, person: int) -> list[tuple[int, LibraryEntry]]:
        """The person's shows with their TMDB ids, by name; a show without one is left out."""
        entries = await self._library.tracked(profile_id=person)
        ids = await asyncio.gather(*(self._tmdb_id_of(entry.show) for entry in entries))
        return [(tmdb_id, entry) for tmdb_id, entry in zip(ids, entries) if tmdb_id is not None]

    async def _one(self, request: Request) -> tuple[int, int, LibraryEntry | None] | Reply:
        """(person, TMDB id, the person's follow of it or None) of a `{id}` route."""
        problem = person_gone(request.phone, self._profiles)
        if problem is not None:
            return problem
        assert request.phone is not None
        tmdb_id = tmdb_id_in(request.query.get("id", ""))
        if tmdb_id is None:
            return bad_request()
        person = request.phone.profile_id
        followed = await self._followed(person)
        entry = next((one for id, one in followed if id == tmdb_id), None)
        return person, tmdb_id, entry

    async def _missing(self, person: int, now: datetime) -> dict[int, int] | None:
        """Per (TVMaze) show, its missing count as My shows says it; None without a library."""
        if not self._library.has_library:
            return None
        return await self._library.missing_counts(profile_id=person, now=now)

    async def _item(
        self,
        tmdb_id: int,
        entry: LibraryEntry,
        counts: dict[int, int] | None,
        now: datetime,
        last: dict[int, datetime] | None = None,
    ) -> dict[str, Any]:
        """`last`: every show's latest grab (`LibraryService.last_downloads`; None: read now)."""
        episodes = await self._library.episodes(entry.show.id)
        missing = None if counts is None else counts.get(entry.show.id, 0)
        if last is None:
            last = await self._library.last_downloads()
        return show_item(tmdb_id, entry, episodes, missing, now, last.get(entry.show.id))

    # -- the routes ------------------------------------------------------------------------------

    async def _list(self, request: Request) -> Reply:
        problem = person_gone(request.phone, self._profiles)
        if problem is not None:
            return problem
        assert request.phone is not None
        person = request.phone.profile_id
        now = self._now()
        followed = await self._followed(person)
        counts = await self._missing(person, now)
        last = await self._library.last_downloads()
        items = [
            await self._item(tmdb_id, entry, counts, now, last) for tmdb_id, entry in followed
        ]
        items.sort(key=_order)
        log.info("Phone shows: %d shows listed", len(items))
        return Reply(200, {"shows": items})

    # -- ask first (asking.py) ------------------------------------------------------------------

    def asks(self) -> dict[tuple[str, str], AskRule]:
        return {
            ("PATCH", "/v1/shows/{id}"): AskRule("download", self._ask_switch),
            ("POST", "/v1/shows/{id}/missing"): AskRule("download", self._ask_missing),
        }

    async def _ask_switch(self, request: Request) -> Ask | Reply | None:
        """Turning a followed show's automatic downloads on is asked for, once."""
        found = await self._one(request)
        if isinstance(found, Reply):
            return found
        _, tmdb_id, entry = found
        on = request.body.get("auto_download")
        if set(request.body) != {"auto_download"} or not isinstance(on, bool):
            return bad_request()
        if request.allowed.follow is Allow.NO:
            return not_allowed()
        if entry is None:
            return _not_following()
        if not on or entry.auto_download:
            return None
        label = t("Download new episodes of {title} by themselves", title=entry.show.name)
        subject = Subject(media="tv", tmdb_id=tmdb_id, show_id=entry.show.id)
        return Ask(f"switch:tv:{tmdb_id}", "auto_download", label, subject)

    async def _ask_missing(self, request: Request) -> Ask | Reply:
        found = await self._one(request)
        if isinstance(found, Reply):
            return found
        _, tmdb_id, entry = found
        if not self._library.has_library:
            return error_reply(409, "no_library", t(NO_LIBRARY_TEXT))
        if entry is None:
            return _not_following()
        label = t("Missing episodes of {title}", title=entry.show.name)
        subject = Subject(media="tv", tmdb_id=tmdb_id, show_id=entry.show.id)
        return Ask(f"missing:{tmdb_id}", "missing", label, subject)

    async def _switch(self, request: Request) -> Reply:
        found = await self._one(request)
        if isinstance(found, Reply):
            return found
        person, tmdb_id, entry = found
        on = request.body.get("auto_download")
        if set(request.body) != {"auto_download"} or not isinstance(on, bool):
            return bad_request()
        # A followed show's switch: someone who can't follow has none of these, and turning
        # it on goes by the Download right.
        rights = request.allowed
        if rights.follow is Allow.NO or (on and rights.download is not Allow.YES):
            return not_allowed()
        if entry is None:
            return _not_following()
        await self._library.set_auto_download(entry.show.id, on, profile_id=person)
        log.info("Phone shows: automatic downloads switched %s", "on" if on else "off")
        now = self._now()
        changed = entry.model_copy(update={"auto_download": on})
        item = await self._item(tmdb_id, changed, await self._missing(person, now), now)
        return Reply(200, item)

    async def _unfollow(self, request: Request) -> Reply:
        found = await self._one(request)
        if isinstance(found, Reply):
            return found
        person, tmdb_id, entry = found
        if entry is None:
            return _not_following()
        record = await self._library.untrack(entry.show.id, profile_id=person)
        self._forget_old()
        if record is not None:
            self._removed[(person, tmdb_id)] = (record, self._clock())
        log.info("Phone shows: a show unfollowed")
        return Reply(204, {})

    def _forget_old(self) -> None:
        now = self._clock()
        self._removed = {
            key: kept for key, kept in self._removed.items() if now - kept[1] <= UNDO_S
        }

    async def _undo(self, request: Request) -> Reply:
        found = await self._one(request)
        if isinstance(found, Reply):
            return found
        person, tmdb_id, _ = found
        self._forget_old()
        kept = self._removed.pop((person, tmdb_id), None)
        restored = kept is not None and await self._library.restore(kept[0])
        # Not restored: none kept, or followed again meanwhile (then it's listed as it is), or
        # the show left the cache (then it can't be).
        followed = dict(await self._followed(person)) if kept is not None else {}
        entry = followed.get(tmdb_id)
        if entry is None:
            if restored:  # TMDB can't name it just now: it is followed again all the same
                return Reply(204, {})
            return error_reply(
                404, "nothing_to_undo", t("There's nothing to undo for that show any more.")
            )
        log.info("Phone shows: a removal undone")
        now = self._now()
        return Reply(200, await self._item(tmdb_id, entry, await self._missing(person, now), now))

    async def _download_missing(self, request: Request) -> Reply:
        found = await self._one(request)
        if isinstance(found, Reply):
            return found
        person, tmdb_id, entry = found
        if not self._library.has_library:  # nothing counts as missing without one
            return error_reply(409, "no_library", t(NO_LIBRARY_TEXT))
        if entry is None:
            return _not_following()
        run = self._runs.finding(person, tmdb_id, entry.show.id)
        try:
            missing = await self._library.missing_episodes(
                entry.show.id, profile_id=person, now=self._now()
            )
        except BaseException:
            self._runs.abandon(person, tmdb_id, run)
            raise
        if not self._runs.is_current(person, tmdb_id, run):  # stopped while it looked
            return Reply(200, {"queued": 0, "left": len(missing)})
        todo = missing[:MAX_PER_RUN]
        items = [item for one in todo if (item := _queued(one)) is not None]
        queued = self._queue.add_batch(items)
        left = len(missing) - len(todo)
        keys = [item.key for item in items if self._queue.is_active(item.key)]
        self._runs.queued(person, tmdb_id, run, keys, left)
        log.info("Phone shows: %d missing episodes queued, %d left", len(queued), left)
        return Reply(200, {"queued": len(queued), "left": left})

    async def _missing_run_list(self, request: Request) -> Reply:
        problem = person_gone(request.phone, self._profiles)
        if problem is not None:
            return problem
        assert request.phone is not None
        return Reply(200, {"runs": self._runs.of(request.phone.profile_id)})

    async def _stop_missing(self, request: Request) -> Reply:
        problem = person_gone(request.phone, self._profiles)
        if problem is not None:
            return problem
        assert request.phone is not None
        tmdb_id = tmdb_id_in(request.query.get("id", ""))
        if tmdb_id is None:
            return bad_request()
        self._runs.stop(request.phone.profile_id, tmdb_id)
        return Reply(204, {})


def _queued(entry: CalendarEntry) -> QueuedDownload | None:
    """An episode's one-click download, as the PC's "Download missing" queues it (None for a
    special, which has no number to download by)."""
    show, episode = entry.show, entry.episode
    if episode.number is None:
        return None
    return QueuedDownload(
        label=f"{show.name} S{episode.season:02d}E{episode.number:02d}",
        target=GrabTarget(
            media_type=MediaType.TV, media_id=show.id, season=episode.season, episode=episode.number
        ),
        request=episode_request(show, episode.season, episode.number),
    )
