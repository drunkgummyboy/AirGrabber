"""The PC's Downloads page in the app (docs/companion/2026-11-30-downloads-page-contract.md;
`/v1/hello` says `"downloads_page": true`).

`GET /v1/downloads`: what the PC's Downloads page lists (app/ui/views/downloads_view.py), from
DownloadStatusService's last overview (asked again when it's older than FRESH_S): the grabs of the
last 30 days and the tasks added in the torrent program itself, newest first, each with its state,
progress, speed and time left, where MediaForge moved it (folder names from the library's own
on, never the whole path) and what can be done with it; the program's name, its problem line and
the disk-almost-full banner; the one-click downloads still waiting in the queue; and what the
automatic downloads couldn't find.

A row is known by `row`: "grab:<history id>" or "task:<the program's id>" (a task the program
gives no id has none: nothing can be done with it here). Actions are for library managers only
(403 `not_manager`), as the PC's ⋯ menu:
- `DELETE /v1/downloads/{row}` (2026-12-18, hello's `replace_download`): one download of a title that has
  several (the journey's `downloads`) out of the torrent program and the list, as `remove` does, answered
  `{"removed": true, "row"}` instead of the whole page; the title's other downloads stay;
- `POST /v1/downloads/{row}/pause` / `resume` / `remove` (a task out of the program, never its
  finished files; a grab without a task: off the list, as "Remove from list");
- `POST /v1/downloads/clear-finished` (every finished one, as "✓ Clear finished");
- `POST /v1/downloads/{row}/again` (a grab's title downloaded again: the one-click download);
- `POST /v1/downloads/{row}/block` ("Wrong or fake? Block <group>": never shown or picked again);
- `DELETE /v1/downloads/waiting/{key}` (out of the queue);
- `POST /v1/downloads/given-up/{key}/again` ("Try again").

`GET /v1/downloads/count` (added 2026-11-30, hello's `downloads_count`): the window's ⬇ badge,
`{"on_its_way": n}` (grabs and program tasks downloading, waiting or pending: the overview's
`in_progress`), from the last overview without asking the program (null before the first). The
notice `downloads_count` `{"on_its_way": n}` comes when it changes (`count_notices`).

`POST /v1/downloads/watching` (hello's `live`; any paired device): "I am showing live downloads". It lapses after
the `ttl_s` it answers (15), so a device renews it about every 10 s while it looks; while someone looks the PC asks
its torrent program every 2 s (5 s for a NAS or another computer). The notice `downloads_changed` is
app/services/phone/downloads_live.py's.

Added 2026-11-30 (hello's `downloads_more`): each row's `meta`, the window's line under its title ("Today 14:32
· Sent to Download Station · Renamed → Series › Gold Rush"; a task's "Recognised as … · 2.1 GB"), and each
`given_up` item's `tried_text` ("Last searched Today 14:32"), `season` and `episode`, in the window's own words
(app/services/downloads_words.py). Its Choose… is `/v1/releases` with `{"kind": "given_up", "key"}` (downloads.py).
"Open the folder", which the desktop app on this PC asks the PC to do: `GET /v1/downloads/{row}/folder`
(`{"can_open", "tip"}`: the tip says why it can't) and `POST /v1/downloads/{row}/open-folder` (204; Explorer
opens it on this PC), for a manager's device on this PC only (403 `not_local`) and on Windows only. The folder
itself never reaches the device or the log.

Each row's and each given-up episode's `tmdb_id` (added 2026-11-30): its show's TMDB id beside TVMaze's
`show_id` (what opens the show's window; `tmdb_id_of`, DiscoveryService.show_tmdb_id, LOOKUPS_AT_ONCE at a time),
null when it isn't known; a film's `movie_id` is TMDB's already.

A row that isn't there any more is 404 `no_longer_there`; the program refusing or not answering is
409 `failed` with its one plain line (the page's own). Logs: counts and the device's id, never a
title, a release, a task's name or id.
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Awaitable, Callable, Iterable, Sequence
from datetime import datetime
from typing import Any, Protocol

from app.i18n import N_, t
from app.models import (
    DownloadEntry,
    DownloadsOverview,
    DownloadState,
    GivenUp,
    ListedDownload,
    MediaType,
    QueuedItem,
    QueueKey,
    Show,
    TaskEntry,
)
from app.services.download_status import Located
from app.services.downloads_words import folder_tip, meta_text, task_meta_text, tried_text
from app.services.phone.coming_up import LOOKUPS_AT_ONCE, safe_poster
from app.services.phone.downloads import given_key
from app.services.phone.pc_settings import here_only, on_windows, windows_only
from app.services.phone.server import (
    Handler,
    Reply,
    Request,
    bad_request,
    downloads_only,
    error_reply,
)
from app.services.search import release_group

log = logging.getLogger(__name__)

# What "✓ Clear finished" takes off the list without a program to read (the PC page's own):
# the ready grabs, and those the program never had.
_CLEARABLE = frozenset({DownloadState.READY, DownloadState.NOT_FOUND})
FRESH_S = 10.0  # an overview older than this is asked again (the PC's page asks every 10 s)
GONE_TEXT = N_("That download isn't on the list any more, so look again.")
NO_GROUP_TEXT = N_("AirGrabber can't tell that download's release group.")
NOT_OPENED_TEXT = N_("Windows couldn't open that folder, so try again.")


class Status(Protocol):
    """DownloadStatusService as this page uses it."""

    @property
    def latest(self) -> DownloadsOverview | None: ...

    def watch(self, who: str) -> int: ...

    async def check(self) -> DownloadsOverview: ...

    async def pause(self, item: ListedDownload) -> str | None: ...

    async def resume(self, item: ListedDownload) -> str | None: ...

    async def remove(self, item: ListedDownload) -> str | None: ...

    async def clear(self, history_ids: Sequence[int]) -> int: ...

    async def clear_finished(self) -> str | None: ...

    async def locate(self, entry: ListedDownload) -> Located: ...

    def open_folder(self, folder: str) -> bool: ...


class Queue(Protocol):
    """DownloadQueue as this page uses it."""

    @property
    def waiting(self) -> tuple[QueuedItem, ...]: ...

    def remove(self, key: QueueKey) -> bool: ...


class GivenUps(Protocol):
    async def listing(self) -> tuple[GivenUp, ...]: ...

    async def try_again(self, item: GivenUp) -> bool: ...


class Again(Protocol):
    def entry(self, entry: DownloadEntry, *, avoid: tuple[str, ...] = ()) -> bool: ...


def count_notices(post: Callable[[int], object]) -> Callable[[DownloadsOverview], None]:
    """A DownloadStatusService listener that `post`s the ⬇ badge's count when it changes (the
    first overview's too, when something is on its way)."""
    last = 0

    def heard(overview: DownloadsOverview) -> None:
        nonlocal last
        count = overview.in_progress
        if count != last:
            last = count
            post(count)

    return heard


def row_of(item: ListedDownload) -> str | None:
    """A row's id across checks (the PC page's `row_key`); None for a task without the
    program's id."""
    if isinstance(item, DownloadEntry):
        return f"grab:{item.record.id}" if item.record.id is not None else None
    return f"task:{item.task.task_id}" if item.task.task_id else None


def _key_text(key: QueueKey) -> str:
    """A queue key as one path segment: "tv:<show>:<season>:<episode>" / "movie:<tmdb>"."""
    kind, media_id, season, episode = key
    if kind is MediaType.MOVIE:
        return f"movie:{media_id}"
    parts = [str(media_id), "" if season is None else str(season)]
    parts.append("" if episode is None else str(episode))
    return "tv:" + ":".join(parts)


def _local(moment: datetime | None) -> str | None:
    return None if moment is None else moment.astimezone().isoformat(timespec="seconds")


class PhoneDownloadsPage:
    def __init__(
        self,
        status: Status,
        queue: Queue,
        given_up: GivenUps,
        again: Again,
        block: Callable[[str], Any],
        *,
        clock: Callable[[], float] = time.monotonic,
        now: Callable[[], datetime] = lambda: datetime.now().astimezone(),
        windows: Callable[[], bool] = on_windows,
        tmdb_id_of: Callable[[Show], Awaitable[int | None]] | None = None,
    ) -> None:
        """`block`: release_groups.block_group over the settings (a group's name). `clock`:
        seconds; `now`: the rows' "Today 14:32"; `windows`: Open the folder works here; for tests."""
        self._now = now
        self._windows = windows
        self._tmdb_id_of = tmdb_id_of
        self._status = status
        self._queue = queue
        self._given_up = given_up
        self._again = again
        self._block = block
        self._clock = clock
        self._asked_at: float | None = None

    def routes(self) -> dict[tuple[str, str], Handler]:
        return {
            ("GET", "/v1/downloads"): self._page,
            ("GET", "/v1/downloads/count"): self._count,
            ("POST", "/v1/downloads/watching"): self._watching,
            ("GET", "/v1/downloads/{row}/folder"): here_only(
                windows_only(self._folder, self._windows)
            ),
            ("POST", "/v1/downloads/{row}/open-folder"): here_only(
                windows_only(self._open_folder, self._windows)
            ),
            ("POST", "/v1/downloads/clear-finished"): downloads_only(self._clear_finished),
            ("POST", "/v1/downloads/{row}/pause"): downloads_only(self._pause),
            ("POST", "/v1/downloads/{row}/resume"): downloads_only(self._resume),
            ("POST", "/v1/downloads/{row}/remove"): downloads_only(self._remove),
            ("POST", "/v1/downloads/{row}/again"): downloads_only(self._download_again),
            ("POST", "/v1/downloads/{row}/block"): downloads_only(self._block_group),
            ("DELETE", "/v1/downloads/waiting/{key}"): downloads_only(self._drop_waiting),
            ("DELETE", "/v1/downloads/{row}"): downloads_only(self._remove_one),
            ("POST", "/v1/downloads/given-up/{key}/again"): downloads_only(self._try_again),
        }

    # -- the page --------------------------------------------------------------------------------

    async def overview(self) -> DownloadsOverview:
        """The last overview, asked again when it is older than FRESH_S."""
        latest = self._status.latest
        now = self._clock()
        if latest is None or self._asked_at is None or now - self._asked_at > FRESH_S:
            self._asked_at = now
            latest = await self._status.check()
        return latest

    async def _watching(self, request: Request) -> Reply:
        """"I am showing live downloads": the PC checks its torrent program every few seconds for
        `ttl_s` seconds (renewed by the device; a lapse is today's slower pace). Any paired device;
        nothing is logged."""
        assert request.phone is not None  # the server lets only paired devices through
        return Reply(200, {"ttl_s": self._status.watch(request.phone.id)})

    async def _count(self, request: Request) -> Reply:
        """The ⬇ badge's count, as the window's header shows it; never asks the program."""
        latest = self._status.latest
        return Reply(200, {"on_its_way": latest.in_progress if latest is not None else None})

    async def tmdb_ids(self, shows: Iterable[Show | None]) -> dict[int, int | None]:
        """Each show's TMDB id (one lookup per show, LOOKUPS_AT_ONCE at a time); none without a
        lookup."""
        distinct = {show.id: show for show in shows if show is not None}
        lookup = self._tmdb_id_of
        if lookup is None:
            return {}
        slots = asyncio.Semaphore(LOOKUPS_AT_ONCE)

        async def one(show: Show) -> int | None:
            async with slots:
                return await lookup(show)

        ids = await asyncio.gather(*(one(show) for show in distinct.values()))
        return dict(zip(distinct, ids, strict=True))

    async def _page(self, request: Request) -> Reply:
        overview = await self.overview()
        given = await self._given_up.listing()
        space = overview.space
        now = self._now()
        tmdb = await self.tmdb_ids(
            [
                *(_row_show(item) for item in overview.rows),
                *(item.episode.show for item in given if item.episode is not None),
            ]
        )
        return Reply(
            200,
            {
                "program": overview.program,
                "synced": overview.synced,
                "checking": overview.checking,
                "problem": overview.problem,
                "removes_partial": overview.removes_partial,
                "on_this_pc": overview.on_this_pc,
                "space": (
                    {
                        "free_bytes": space.free_bytes,
                        "total_bytes": space.total_bytes,
                        "on_nas": space.on_nas,
                        "low": space.low,
                    }
                    if space is not None
                    else None
                ),
                "checked_at": _local(overview.checked_at),
                "waiting": [
                    {"key": _key_text(item.key), "label": item.label, "state": item.state.value}
                    for item in self._queue.waiting
                ],
                "rows": [self._row(item, overview, now, tmdb) for item in overview.rows],
                "given_up": [
                    {
                        "key": given_key(item),
                        "label": item.label,
                        "tried_at": _local(item.tried_at),
                        "tried_text": tried_text(item.tried_at, now),  # "Last searched Today 14:32"
                        "show_id": item.episode.show.id if item.episode is not None else None,
                        "tmdb_id": (
                            tmdb.get(item.episode.show.id) if item.episode is not None else None
                        ),
                        "movie_id": item.movie.id if item.movie is not None else None,
                        "season": item.episode.episode.season if item.episode is not None else None,
                        "episode": item.episode.episode.number if item.episode is not None else None,
                    }
                    for item in given
                ],
            },
        )

    def _row(
        self,
        item: ListedDownload,
        overview: DownloadsOverview,
        now: datetime,
        tmdb: dict[int, int | None],
    ) -> dict[str, Any]:
        task = item.task
        state = item.state
        in_program = task is not None and task.task_id is not None and overview.synced
        moving = state is DownloadState.DOWNLOADING
        body: dict[str, Any] = {
            "row": row_of(item),
            "title": item.title,
            "state": state.value,
            "progress": item.progress,
            "size": task.size if task is not None else None,
            "speed_bps": task.speed_bps if task is not None and moving else None,
            "eta_s": task.eta_s if task is not None and moving else None,
            "listed_at": _local(item.listed_at) if item.listed_at.year > 1 else None,
            "can_pause": in_program and (moving or state is DownloadState.WAITING),
            "can_resume": in_program and state is DownloadState.STOPPED,
            "in_program": in_program,
        }
        if isinstance(item, DownloadEntry):
            record = item.record
            body.update(
                kind="grab",
                media_type=record.media_type.value,
                show_id=item.show.id if item.show is not None else None,
                movie_id=record.media_id if record.media_type is MediaType.MOVIE else None,
                season=record.season,
                episode=record.episode,
                poster_url=safe_poster(item.show.poster_url) if item.show is not None else None,
                outcome=item.outcome.value if item.outcome is not None else None,
                moved_to=list(item.moved_to.shown) if item.moved_to is not None else None,
                group=release_group(record.release_title),
                meta=meta_text(item, now, synced=overview.synced),  # the window's line
            )
        else:
            recognised = item.recognised
            body.update(
                kind="task",
                media_type=None,
                show_id=(
                    recognised.show.id
                    if recognised is not None and recognised.show is not None
                    else None
                ),
                movie_id=recognised.movie_id if recognised is not None else None,
                season=None,
                episode=None,
                poster_url=_task_poster(item),
                outcome=None,
                moved_to=None,
                group=None,
                meta=task_meta_text(item),  # "Recognised as Severance · 2.1 GB"
            )
        show = _row_show(item)
        body["tmdb_id"] = tmdb.get(show.id) if show is not None else None  # the show's
        return body

    # -- actions ---------------------------------------------------------------------------------

    def _find(self, request: Request) -> ListedDownload | None:
        wanted = request.query.get("row", "")
        latest = self._status.latest
        if latest is None or not wanted:
            return None
        return next((item for item in latest.rows if row_of(item) == wanted), None)

    async def _located(self, request: Request) -> Located | Reply:
        item = self._find(request)
        if item is None:
            return _gone()
        return await self._status.locate(item)

    async def _folder(self, request: Request) -> Reply:
        """Whether "Open the folder" can open the row's video's folder, and the tip if not."""
        located = await self._located(request)
        if isinstance(located, Reply):
            return located
        return Reply(200, {"can_open": located.folder is not None, "tip": folder_tip(located)})

    async def _open_folder(self, request: Request) -> Reply:
        """Explorer opens the row's video's folder on this PC (the window's "Open the folder")."""
        located = await self._located(request)
        if isinstance(located, Reply):
            return located
        if located.folder is None:
            return error_reply(409, "failed", folder_tip(located))
        if not self._status.open_folder(located.folder):
            return error_reply(409, "failed", t(NOT_OPENED_TEXT))
        log.info("Device %s: a download's folder opened", _device(request))
        return Reply(204, {})

    async def _done(self, request: Request, problem: str | None, what: str) -> Reply:
        if problem:
            log.info("A device's %s of a download was refused by the program", what)
            return error_reply(409, "failed", problem)
        log.info("Device %s: %s of a download", _device(request), what)
        return await self._page(request)

    async def _pause(self, request: Request) -> Reply:
        item = self._find(request)
        if item is None:
            return _gone()
        return await self._done(request, await self._status.pause(item), "pause")

    async def _resume(self, request: Request) -> Reply:
        item = self._find(request)
        if item is None:
            return _gone()
        return await self._done(request, await self._status.resume(item), "resume")

    def _in_program(self, item: ListedDownload) -> bool:
        latest = self._status.latest
        synced = latest is not None and latest.synced
        return item.task is not None and item.task.task_id is not None and synced

    async def _remove(self, request: Request) -> Reply:
        item = self._find(request)
        if item is None:
            return _gone()
        if not self._in_program(item) and isinstance(item, DownloadEntry) and item.record.id is not None:
            await self._status.clear([item.record.id])  # "Remove from list": history and files stay
            return await self._done(request, None, "removal from the list")
        return await self._done(request, await self._status.remove(item), "removal")

    async def _remove_one(self, request: Request) -> Reply:
        """One of a title's several downloads out (the journey's `downloads`): as `_remove`."""
        item = self._find(request)
        if item is None:
            return _gone()
        problem = None
        if not self._in_program(item) and isinstance(item, DownloadEntry) and item.record.id is not None:
            await self._status.clear([item.record.id])
        else:
            problem = await self._status.remove(item)
        if problem:
            log.info("A device's removal of one download was refused by the program")
            return error_reply(409, "failed", problem)
        log.info("Device %s: removal of one download", _device(request))
        return Reply(200, {"removed": True, "row": row_of(item)})

    async def _clear_finished(self, request: Request) -> Reply:
        overview = await self.overview()
        if not overview.synced:  # no program read: the finished grabs off the list only
            ids = [
                entry.record.id
                for entry in overview.entries
                if entry.state in _CLEARABLE and entry.record.id is not None
            ]
            if ids:
                await self._status.clear(ids)
            return await self._done(request, None, "clearing the list")
        return await self._done(request, await self._status.clear_finished(), "clearing")

    async def _download_again(self, request: Request) -> Reply:
        item = self._find(request)
        if not isinstance(item, DownloadEntry):
            return _gone()
        queued = self._again.entry(item)
        log.info(
            "Device %s: a download again %s", _device(request), "queued" if queued else "not queued"
        )
        return await self._page(request)

    async def _block_group(self, request: Request) -> Reply:
        item = self._find(request)
        if not isinstance(item, DownloadEntry):
            return _gone()
        group = release_group(item.record.release_title)
        if not group:
            return error_reply(400, "bad_request", t(NO_GROUP_TEXT))
        await self._block(group)
        log.info("Device %s blocked a release group", _device(request))
        return await self._page(request)

    async def _drop_waiting(self, request: Request) -> Reply:
        wanted = request.query.get("key", "")
        item = next((one for one in self._queue.waiting if _key_text(one.key) == wanted), None)
        if item is None:
            return _gone()
        self._queue.remove(item.key)
        log.info("Device %s took a download out of the queue", _device(request))
        return await self._page(request)

    async def _try_again(self, request: Request) -> Reply:
        wanted = request.query.get("key", "")
        given = next(
            (one for one in await self._given_up.listing() if given_key(one) == wanted), None
        )
        if given is None:
            return _gone()
        await self._given_up.try_again(given)
        log.info("Device %s tried a given-up download again", _device(request))
        return await self._page(request)


def _task_poster(item: TaskEntry) -> str | None:
    recognised = item.recognised
    if recognised is None:
        return None
    if recognised.poster_url:
        return safe_poster(recognised.poster_url)
    return safe_poster(recognised.show.poster_url) if recognised.show is not None else None


def _row_show(item: ListedDownload) -> Show | None:
    """The (TVMaze) show a row is of: a grab's, or the one a task added in the program was recognised as."""
    if isinstance(item, DownloadEntry):
        return item.show
    recognised = item.recognised
    return recognised.show if recognised is not None else None


def _gone() -> Reply:
    return error_reply(404, "no_longer_there", t(GONE_TEXT))


def _device(request: Request) -> str:
    return request.phone.id if request.phone is not None else "?"

