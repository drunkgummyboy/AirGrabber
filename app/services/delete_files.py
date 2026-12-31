"""Delete files from the Library page (owner 2026-12-28; contract docs/companion/2026-12-28-delete-files-contract.md §2):
a film, show, season or episode, from the downloads, Plex or both. The files are *not* removed here: MediaForge renames them
into a `Deleted` folder on the same drive, keeps them 30 days and can put them back (`app/forge/core/deleted.py`, behind
`Engine`: the adapter is `app/services/delete_forge.py`). This service decides *what*, never *whether a video is removed
for good* (that is MediaForge's `end()` / `expire()` alone, with its own guards).

- A client names a title (`What`) and the shelf it asks for (`downloaded`, `plex`, `both`), never a path. The files come from
  `move_files.FilesOf` (the folder library's and Plex's, inside known library folders only, never one in a `Deleted`
  folder); every copy on the shelf goes, a file both shelves list is one file (deleting it from either shelf takes it from
  the other).
- `look` changes nothing: files and bytes per shelf (for the watched ones and for all), Plex files this PC can't reach (they
  stay), whether one is playing, one sentence when nothing would go.
- `start` refuses up front: `NothingToDelete`, `CannotDelete` (every file is on another drive than its Deleted folder),
  `Playing`, `Busy`, `FolderTimeout`, `ForgeStarting`; else it answers a job id and works in the background (`file_jobs`).
  The title's units are marked "deleted on purpose" *before* MediaForge moves anything (`deleted_marks.py`: the first Plex check
  after the move must already find them), trimmed to what went aside, taken away when nothing did.
- **`Empty now` can never be reached by a group's route**: `end_group` takes a whole number and checks it against what Deleted
  holds before the seam is called; only `empty_now` passes "everything", and it has no argument.
- A put-back, by `restore` or by MediaForge's own road (History's Undo, `on_put_back`), ends the marks of the titles it brought back.

Logs: counts and kinds only, never a name, path, title or id.
"""

from __future__ import annotations

import asyncio
import logging
import secrets
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal, Protocol

from app import power
from app.health import RECORD
from app.i18n import N_, t, tn
from app.models.deleted import DeletedMark
from app.services.deleted_marks import DeletedMarks
from app.services.file_jobs import Job, JobBook
from app.services.move_files import Copy, Unit, What
from app.services.move_to import (
    Busy,
    EngineBusy,
    FolderTimeout,
    ForgeStarting,
    PlaceTimeout,
    Playing,
)

log = logging.getLogger(__name__)

FILE = "delete-files.json"  # in the data folder: this PC's ledger of the last deletes (never in a backup)
KEEP_DAYS = 30
FROM = ("downloaded", "plex", "both")

NO_FILES_TEXT = N_("AirGrabber has no files of this to delete.")
NOT_REACHED_TEXT = N_("None of its files can be reached from this PC, so there is nothing to delete.")
NOT_WATCHED_TEXT = N_("You haven't watched any of it yet, so there is nothing to delete.")
NOTHING_COULD_GO_TEXT = N_("There was nothing AirGrabber could delete.")
OTHER_DRIVE_TEXT = N_("These files aren't on the same drive as their Deleted folder, so AirGrabber can't delete them safely.")
STOPPED_TEXT = N_("It was stopped. What was already deleted stays in Deleted, and you can put it back.")
CLOSED_TEXT = N_("AirGrabber was closed while it deleted. What was deleted is in Deleted files.")
BUSY_TEXT = N_("MediaForge is busy with something else, so try again in a moment.")
TIMEOUT_TEXT = N_("A folder didn't answer in time, so nothing was deleted. Try again in a moment.")
FAILED_TEXT = N_("Something went wrong while deleting, so check Deleted files for what was deleted.")
NOTHING_DELETED_TEXT = N_("Nothing was deleted.")
SEASON_TEXT = N_("Season {number}")
NO_TITLE_TEXT = N_("A title from your library")


class DeleteRefused(Exception):
    """Base of the refusals a route turns into an answer."""


class NothingToDelete(DeleteRefused):
    """`str()` is the sentence saying why."""


class CannotDelete(DeleteRefused):
    """MediaForge could not move any of it aside (another drive); `str()` is the sentence."""


class NoLongerThere(DeleteRefused):
    """An unknown or already finished group (or job)."""


class NameTaken(DeleteRefused):
    """Nothing was put back: every name is in use now (`taken` files stay in Deleted)."""

    def __init__(self, taken: int) -> None:
        super().__init__("name taken")
        self.taken = taken


# -- MediaForge's side, as this module needs it (the adapter in delete_forge.py makes these) --------------------


@dataclass(frozen=True, slots=True)
class ItemToDelete:
    path: str
    library: str  # the library folder it lies in
    kind: Literal["movie", "episode"]
    tmdb_id: int
    season: int | None
    episode: int | None
    episode_end: int | None


@dataclass(frozen=True, slots=True)
class ItemLooked:
    item: ItemToDelete
    verdict: str  # "go" | "missing" | "outside" | "other_drive"
    files: int = 0  # the video and what goes with it
    bytes: int = 0


@dataclass(frozen=True, slots=True)
class Deletion:
    deleted: int = 0
    bytes: int = 0
    group_id: int | None = None
    run_id: int | None = None
    failed: tuple[str, ...] = ()  # one sentence each
    cancelled: bool = False
    titles: tuple[DeletedMark, ...] = ()  # what really went aside
    left: tuple[str, ...] = ()  # library folders files left (Plex scans them)


@dataclass(frozen=True, slots=True)
class Group:
    id: int
    title: str
    label: str
    files: int
    bytes: int
    deleted_at: float
    gone_on: float
    titles: tuple[DeletedMark, ...] = ()


@dataclass(frozen=True, slots=True)
class Listing:
    items: tuple[Group, ...] = ()
    bytes: int = 0


@dataclass(frozen=True, slots=True)
class PutBack:
    restored: int = 0
    taken: int = 0
    missing: int = 0
    message: str | None = None
    titles: tuple[DeletedMark, ...] = ()
    run_id: int | None = None


@dataclass(frozen=True, slots=True)
class Ended:
    ended: int = 0
    bytes: int = 0
    kept: int = 0
    why: str | None = None  # "clock" | "record" | "share" | "busy"


Progress = Callable[[int, int, float], None]  # done, total, fraction


class Engine(Protocol):
    def busy(self) -> bool: ...

    async def look(self, items: list[ItemToDelete]) -> list[ItemLooked]: ...

    async def delete(
        self, items: list[ItemToDelete], title: str, label: str, on_progress: Progress, cancel: asyncio.Event
    ) -> Deletion: ...

    async def listing(self) -> Listing: ...

    async def restore(self, group_id: int) -> PutBack: ...

    async def end(self, group_id: int | None) -> Ended: ...

    async def expire(self) -> Ended: ...


class Files(Protocol):
    async def units_and_unreached(self, what: What, *, person: int) -> tuple[list[Unit], int] | None: ...


# -- what is asked of it, and the answers ---------------------------------------------------------------------


def _copies(unit: Unit, shelf: str) -> tuple[Copy, ...]:
    return unit.copies if shelf == "both" else tuple(copy for copy in unit.copies if shelf in copy.sources)


def _item(unit: Unit, copy: Copy) -> ItemToDelete:
    return ItemToDelete(
        copy.path, copy.root, unit.kind, unit.tmdb_id, unit.season, unit.episode, unit.episode_end
    )


def _marks_of(items: Sequence[ItemToDelete]) -> list[DeletedMark]:
    """One mark per film or episode (a title with two copies is one mark), in the order they came."""
    found: dict[tuple[str, int, int | None, int | None], DeletedMark] = {}
    for item in items:
        key = (item.kind, item.tmdb_id, item.season, item.episode)
        if key not in found:
            found[key] = DeletedMark(
                kind=item.kind, tmdb_id=item.tmdb_id, season=item.season, episode=item.episode,
                episode_end=item.episode_end,
            )
    return list(found.values())


def _block(files: int, watched: int, everything: int, size: int, size_watched: int, size_all: int) -> dict[str, int]:
    return {
        "files": files, "watched": watched, "all": everything,
        "bytes": size, "bytes_watched": size_watched, "bytes_all": size_all,
    }


def _stamp(unix: float) -> str:
    return datetime.fromtimestamp(unix, UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


class DeleteService:
    def __init__(
        self,
        files: Files,
        engine: Callable[[], Engine | None],
        in_use: Callable[[Unit], bool],
        marks: DeletedMarks,
        *,
        title_of: Callable[[What], Awaitable[str]] | None = None,
        on_finished: Callable[[Job, int], None] | None = None,
        after_change: Callable[[tuple[str, ...]], None] | None = None,
        ledger: Path | None = None,
    ) -> None:
        """`engine`: MediaForge's (None while it isn't running). `in_use`: a player, cast, play link or phone copy holds
        one of the unit's files. `title_of`: "Dune (2021)", for Deleted files and the notice. `on_finished` hears each
        ended job (and the person who asked); `after_change` that the list or the library changed (with the library
        folders files left)."""
        self._files = files
        self._engine = engine
        self._in_use = in_use
        self._marks = marks
        self._title_of = title_of
        self._on_finished = on_finished or (lambda _job, _person: None)
        self._after_change = after_change or (lambda _left: None)
        self._book = JobBook(ledger, name="Delete files", closed_text=lambda: t(CLOSED_TEXT))
        self._starting = False
        self._tasks: set[asyncio.Task[None]] = set()

    @property
    def working(self) -> bool:
        """A delete is starting or under way."""
        return self._starting or self._book.running() is not None

    @property
    def available(self) -> bool:
        """MediaForge runs: the apps may offer Delete…."""
        return self._engine() is not None

    # -- looking -----------------------------------------------------------------------------------------------

    async def look(self, what: What, *, person: int) -> dict[str, Any]:
        found = await self._files.units_and_unreached(what, person=person)
        if found is None:
            raise FolderTimeout
        units, unreached = found
        playing = any(self._in_use(unit) for unit in units)
        shelves: dict[str, dict[str, int]] = {}
        everything = {path for unit in units for path in (copy.path for copy in unit.copies)}
        looked: dict[str, ItemLooked] = {}
        if everything:
            engine = self._engine()
            if engine is None:
                raise ForgeStarting
            items = [_item(unit, copy) for unit in units for copy in unit.copies]
            try:
                looked = {one.item.path: one for one in await engine.look(items)}
            except PlaceTimeout:
                raise FolderTimeout from None
        has = {shelf: any(_copies(unit, shelf) for unit in units) for shelf in ("downloaded", "plex")}
        for shelf in FROM:
            if shelf == "both" and not (has["downloaded"] and has["plex"]):
                continue
            if shelf != "both" and not has[shelf]:
                continue
            shelves[shelf] = self._count(units, shelf, looked, what.which)
        nothing = self._nothing(units, unreached, looked, what.which)
        log.info("Delete files: looked (%d unit(s), %d not reached)", len(units), unreached)
        # What the question is about, for an episode: "S01E03" or, when the file holds two, "S01E03-E04" (Plex lists such a
        # file once per episode, and asking for one of them names the file); "" for anything else.
        label = units[0].label if what.kind == "episode" and units else ""
        return {**shelves, "not_reached": unreached, "playing": playing, "nothing": nothing, "label": label}

    @staticmethod
    def _count(units: Sequence[Unit], shelf: str, looked: dict[str, ItemLooked], which: str) -> dict[str, int]:
        everything = watched = size_all = size_watched = 0
        for unit in units:
            for copy in _copies(unit, shelf):
                one = looked.get(copy.path)
                if one is None or one.verdict != "go":
                    continue
                everything += 1
                size_all += one.bytes
                if unit.watched:
                    watched += 1
                    size_watched += one.bytes
        if which == "watched":
            return _block(watched, watched, everything, size_watched, size_watched, size_all)
        return _block(everything, watched, everything, size_all, size_watched, size_all)

    @staticmethod
    def _nothing(units: Sequence[Unit], unreached: int, looked: dict[str, ItemLooked], which: str) -> str | None:
        goes = [
            (unit, looked[copy.path]) for unit in units for copy in unit.copies
            if copy.path in looked and looked[copy.path].verdict == "go"
        ]
        chosen = [pair for pair in goes if pair[0].watched] if which == "watched" else goes
        if chosen:
            return None
        if not units:
            return t(NOT_REACHED_TEXT) if unreached else t(NO_FILES_TEXT)
        if goes:
            return t(NOT_WATCHED_TEXT)
        if any(one.verdict == "other_drive" for one in looked.values()):
            return t(OTHER_DRIVE_TEXT)
        return t(NOTHING_COULD_GO_TEXT)

    # -- starting ----------------------------------------------------------------------------------------------

    async def start(self, what: What, shelf: str, *, person: int) -> str:
        if shelf not in FROM:
            raise ValueError("shelf")
        if self._starting or self._book.running() is not None:
            raise Busy
        self._starting = True
        try:
            return await self._start(what, shelf, person)
        finally:
            self._starting = False

    async def _start(self, what: What, shelf: str, person: int) -> str:
        found = await self._files.units_and_unreached(what, person=person)
        if found is None:
            raise FolderTimeout
        units, unreached = found
        chosen = [unit for unit in units if unit.watched] if what.which == "watched" else list(units)
        items = [_item(unit, copy) for unit in chosen for copy in _copies(unit, shelf)]
        if not items:
            raise NothingToDelete(self._why_none(units, chosen, unreached))
        if any(self._in_use(unit) for unit in chosen):
            raise Playing
        engine = self._engine()
        if engine is None:
            raise ForgeStarting
        if engine.busy():
            raise Busy
        try:
            looks = await engine.look(items)
        except PlaceTimeout:
            raise FolderTimeout from None
        going = [one.item for one in looks if one.verdict == "go"]
        if not going:
            if any(one.verdict == "other_drive" for one in looks):
                raise CannotDelete(t(OTHER_DRIVE_TEXT))
            raise NothingToDelete(t(NOTHING_COULD_GO_TEXT))
        title = await self._title(what)
        label = self._label(what, chosen)
        written = await self._marks.write(_marks_of(going))
        try:
            job = Job(secrets.token_hex(6), "waiting", total=len(going))
            job.title = title
            self._book.add(job)
            job.task = asyncio.create_task(
                self._run(job, engine, going, title, label, written, person), name="delete-files"
            )
        except BaseException:
            await self._marks.take_away(written)
            raise
        log.info("Delete files: started (%d file(s), shelf %s)", len(going), shelf)
        return job.id

    @staticmethod
    def _why_none(units: Sequence[Unit], chosen: Sequence[Unit], unreached: int) -> str:
        if not units:
            return t(NOT_REACHED_TEXT) if unreached else t(NO_FILES_TEXT)
        return t(NOT_WATCHED_TEXT) if not chosen else t(NO_FILES_TEXT)

    async def _title(self, what: What) -> str:
        found = ""
        if self._title_of is not None:
            try:
                found = await self._title_of(what)
            except Exception as exc:  # a title is only for the list and the notice
                log.info("Delete files: a title wasn't found (%s)", type(exc).__name__)
        return found or t(NO_TITLE_TEXT)

    @staticmethod
    def _label(what: What, chosen: Sequence[Unit]) -> str:
        if what.kind == "episode":
            return chosen[0].label if chosen else ""
        if what.kind == "movie":
            return ""
        if what.which == "watched":
            return tn("{n} episode", "{n} episodes", len(chosen))
        if what.kind == "season" and what.season is not None:
            return t(SEASON_TEXT, number=what.season)
        return ""

    # -- the job -----------------------------------------------------------------------------------------------

    async def _run(
        self, job: Job, engine: Engine, going: list[ItemToDelete], title: str, label: str,
        written: list[DeletedMark], person: int,
    ) -> None:
        job.state = "moving"
        self._book.save()

        def progress(done: int, total: int, fraction: float) -> None:
            job.done, job.total = done, total
            job.percent = max(0, min(99, round(fraction * 100)))

        try:
            result = await engine.delete(going, title, label, progress, job.cancel)
        except EngineBusy:
            await self._refused(job, written, t(BUSY_TEXT))
        except PlaceTimeout:
            await self._refused(job, written, t(TIMEOUT_TEXT))
        except asyncio.CancelledError:
            self._fail(job, t(STOPPED_TEXT))  # what was done is unknown here: the marks wait to be settled
            self._finished(job, person)
            raise
        except Exception as exc:  # by its type only: a message could hold a path
            log.warning("Delete files: the engine failed (%s)", type(exc).__name__)
            self._fail(job, t(FAILED_TEXT))  # its marks stay pending: the daily look settles them
        else:
            await self._end(job, result, written)
        self._finished(job, person)

    async def _refused(self, job: Job, written: list[DeletedMark], problem: str) -> None:
        self._fail(job, problem)
        await self._marks.take_away(written)  # nothing moved: nothing is deleted on purpose

    async def _end(self, job: Job, result: Deletion, written: list[DeletedMark]) -> None:
        job.moved = result.deleted
        job.bytes = result.bytes
        job.history_id = result.run_id
        job.deleted_id = None if result.group_id is None else str(result.group_id)
        first_failure = result.failed[0] if result.failed else None
        try:
            await self._marks.trim(written, result.titles)
        except Exception as exc:  # the marks are the person's safety net: a failure must be visible in the log
            log.warning("Delete files: the marks weren't settled (%s)", type(exc).__name__)
        if result.cancelled:
            job.state, job.problem = "failed", t(STOPPED_TEXT)
        elif result.deleted == 0:
            job.state, job.problem = "failed", first_failure or t(NOTHING_DELETED_TEXT)
        else:
            job.state, job.problem = "done", first_failure
            job.done, job.percent = job.total, 100
        log.info(
            "Delete files: ended %s (%d deleted, %d failed%s)",
            job.state, result.deleted, len(result.failed), ", stopped" if result.cancelled else "",
        )
        self._book.save()
        if result.deleted:
            self._changed(result.left)

    def _fail(self, job: Job, problem: str) -> None:
        job.state, job.problem = "failed", problem
        self._book.save()

    def _finished(self, job: Job, person: int) -> None:
        try:
            self._on_finished(job, person)
        except Exception as exc:  # telling the devices must never undo a delete
            log.warning("Delete files: the notice failed (%s)", type(exc).__name__)

    def _changed(self, left: tuple[str, ...] = ()) -> None:
        try:
            self._after_change(left)
        except Exception as exc:  # telling the devices must never undo a delete
            log.warning("Delete files: the change wasn't told (%s)", type(exc).__name__)

    # -- reading and stopping ----------------------------------------------------------------------------------

    def status(self, job_id: str) -> dict[str, Any] | None:
        job = self._book.get(job_id)
        return None if job is None else {**job.view(), "deleted_id": job.deleted_id}

    def cancel(self, job_id: str) -> bool:
        return self._book.cancel(job_id)

    # -- Deleted files -----------------------------------------------------------------------------------------

    def _ready(self) -> Engine:
        engine = self._engine()
        if engine is None:
            raise ForgeStarting
        return engine

    async def listing(self) -> dict[str, Any]:
        found = await self._ready().listing()
        return {
            "items": [
                {
                    "id": str(group.id), "title": group.title, "label": group.label, "files": group.files,
                    "bytes": group.bytes, "deleted_at": _stamp(group.deleted_at), "gone_on": _stamp(group.gone_on),
                }
                for group in found.items
            ],
            "bytes": found.bytes,
            "keep_days": KEEP_DAYS,
        }

    async def _known(self, engine: Engine, group_id: int) -> None:
        """A group id is a whole number of a group Deleted holds, checked before anything is asked of MediaForge."""
        if isinstance(group_id, bool) or not isinstance(group_id, int) or group_id < 1:
            raise NoLongerThere
        if all(group.id != group_id for group in (await engine.listing()).items):
            raise NoLongerThere

    async def restore(self, group_id: int) -> dict[str, Any]:
        engine = self._ready()
        await self._known(engine, group_id)
        try:
            back = await engine.restore(group_id)
        except EngineBusy:
            raise Busy from None
        except PlaceTimeout:
            raise FolderTimeout from None
        if back.restored == 0 and back.taken == 0 and back.missing == 0:
            raise NoLongerThere
        if back.titles:
            await self._marks.take_away(back.titles)
        if back.restored == 0 and back.taken > 0:
            raise NameTaken(back.taken)
        log.info("Delete files: put back (%d put back, %d taken, %d missing)", back.restored, back.taken, back.missing)
        self._changed()
        return {"restored": back.restored, "taken": back.taken, "missing": back.missing, "problem": back.message}

    async def end_group(self, group_id: int) -> dict[str, int]:
        """For good, one group of Deleted files (the person's click). Never reaches "everything": the id must be a whole
        number of a group Deleted holds."""
        engine = self._ready()
        await self._known(engine, group_id)
        return await self._ended(engine, group_id)

    async def empty_now(self) -> dict[str, int]:
        """For good, everything in Deleted files ("Empty now"). The only road to MediaForge's `end(None)`."""
        return await self._ended(self._ready(), None)

    async def _ended(self, engine: Engine, group_id: int | None) -> dict[str, int]:
        try:
            ended = await engine.end(group_id)
        except EngineBusy:
            raise Busy from None
        except PlaceTimeout:
            raise FolderTimeout from None
        if ended.ended == 0 and ended.kept == 0 and ended.why is None:
            raise NoLongerThere
        log.info(
            "Delete files: ended for good (%d file(s), %d kept%s)",
            ended.ended, ended.kept, f", {ended.why}" if ended.why else "",
        )
        if ended.ended:
            self._changed()
        return {"files": ended.ended, "bytes": ended.bytes, "left": ended.kept}

    # -- the daily look, and a put-back MediaForge heard of itself -----------------------------------------------

    async def daily(self) -> bool:
        """MediaForge's `expire()` (it never raises; the only code that ends a video's 30 days), then the marks of what
        Deleted still holds are written again and the ones a restart left pending settled. True when the list changed."""
        engine = self._engine()
        if engine is None:
            return False
        before = await engine.listing()
        ended = await engine.expire()
        after = await engine.listing()
        held = [mark for group in after.items for mark in group.titles]
        await self._marks.reconcile(held)
        changed = ended.ended > 0 or [g.id for g in before.items] != [g.id for g in after.items]
        log.info("Delete files: the daily look (%d ended, %d kept%s)", ended.ended, ended.kept, f", {ended.why}" if ended.why else "")
        if changed:
            self._changed()
        return changed

    def put_back_by_forge(self, titles: tuple[DeletedMark, ...]) -> None:
        """MediaForge's `on_put_back`: files came back by a road of its own (History's Undo): their marks end."""
        try:
            task = asyncio.get_running_loop().create_task(self._ended_marks(titles), name="delete-files-put-back")
        except RuntimeError:
            return
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    async def _ended_marks(self, titles: tuple[DeletedMark, ...]) -> None:
        try:
            await self._marks.take_away(titles)
            self._changed()
        except Exception as exc:
            log.warning("Delete files: a put-back's marks weren't ended (%s)", type(exc).__name__)

    async def aclose(self) -> None:
        await self._book.aclose()
        tasks = list(self._tasks)
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)


START_DELAY_S = 600.0  # the first look, 10 minutes after the start
DAILY_S = 24 * 3600.0


class DeletedLook:
    """The `deleted-look` loop (background.py): `DeleteService.daily` after `START_DELAY_S`, then every day (slower on a
    battery). Nothing happens while MediaForge doesn't run (`daily` says so). A pass that fails is logged by its kind."""

    def __init__(self, service: DeleteService, sleep: Callable[[float], Awaitable[object]] = asyncio.sleep) -> None:
        self._service = service
        self._sleep = sleep

    async def run(self) -> None:
        await self._sleep(START_DELAY_S)
        while True:
            try:
                with RECORD.loop_run("deleted-look"):
                    await self._service.daily()
            except Exception as exc:  # by its type only
                log.warning("Delete files: the daily look failed (%s)", type(exc).__name__)
            await self._sleep(power.pace(DAILY_S))
