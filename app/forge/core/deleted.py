"""MediaForge's "Delete files" (owner 2026-12-28; docs/companion/2026-12-28-delete-files-contract.md,
section 1a): a video, with what belongs to it (its subtitles, NFO, pictures, trailer), is *renamed*
into a `Deleted` folder on the same drive, can be put back for 30 days, and after that, or on the
person's click, is removed for good.

Moving aside is one journaled run of the app (`RunSource.APP`, History's Undo puts it back), through
the executor, a rename only: a file that would need a copy between drives fails and stays. The
Deleted folder is `<library's parent>/Deleted/<library folder's name>/<path below the library>`
(like Duplicates); a library that is itself a drive or share root has its `Deleted` inside it,
at the top, the only place a rename is certain (`deleted_folder`, `deleted_target`). Every reader
of the library skips it (`is_aside_path`); `Deleted/.plexignore` (`*`) tells Plex to.

What was moved is written down in forge.db (`app/forge/db/deleted.py`): that record, not the
journal, is the memory the end trusts. THE END (`DeletedFiles._end_one`, only `os.remove` of a
person's file in MediaForge outside the copy between shares) removes a file only when ALL of this
holds, each check its own function and its own test:
  1. it has a row in the record (AirGrabber put it there itself) and the row's own `held` is used;
  2. the row's Deleted folder is the one its library gives, and that folder's `.airgrabber-record`
     file holds the revision the database has (`_record_state`): a database put back from a backup
     has a smaller one, so nothing from that folder is removed;
  3. the file lies inside that folder after resolving links, is a regular file and no folder
     between is a link (`_inside_area`);
  4. its size and modified time are what the row recorded (`_unchanged`);
  5. (the daily look only) 30 days since the deletion, the clock didn't go back or jump, a look
     really happened on at least 20 of those days, and the group was seen due on an earlier look
     a day before (`_clock_allows`, `_looked_enough`, `_due_twice`);
  6. the folder answers within the time limit (a share asleep is no file seen missing);
  7. the run lock was free.
A file is removed one at a time with `os.remove`, never a folder with content; the empty folders it
leaves inside the Deleted folder go with `os.rmdir` (which only takes an empty one). Anything else
there is left alone. Logs give counts and kinds only, never a name, path or title."""

from __future__ import annotations

import asyncio
import logging
import os
import threading
import time
from collections.abc import Callable, Iterable, Sequence
from enum import StrEnum
from pathlib import Path
from typing import NamedTuple

from app.forge.core import duplicates, fsops, upgrade
from app.forge.core.executor import Executor, ProgressEvent
from app.forge.core.library import inside
from app.forge.core.move_to import MoveBusy, MoveProgress, PlaceNotAnswering
from app.forge.core.planner import subtitle_of
from app.forge.core.undo import UndoService
from app.forge.db.deleted import LAST_LOOK, DeletedRepo, GroupRow, HeldFile
from app.forge.db.history import HistoryRepo
from app.forge.models.history import OpKind, OpState, RunSource, UndoState
from app.forge.models.media import MediaKind
from app.forge.models.plan import Plan, PlannedFile
from app.i18n import N_, t, tn

log = logging.getLogger(__name__)

DELETED = duplicates.DELETED  # the folder (beside the library folder, or at the top of a root library)
KEEP_DAYS = 30
RECORD_FILE = ".airgrabber-record"  # in each Deleted folder: "rev N", the record's revision
PLEXIGNORE = ".plexignore"  # in each Deleted folder: `*`, so Plex doesn't list what is in it
RUN_NAME = "Deleted files"  # the run's name in History
DUE_WAIT_S = 20 * 3600  # a group is seen due on one look, ended on a later one this much after
JUMP_S = 2 * 86400  # more than this between two daily looks: the clock may have jumped
LOOK_DAYS = 20  # of the 30 days, a look must really have happened on this many (a jump alone can't empty Deleted)
LOOKS_KEPT_DAYS = 60

GONE_FOR_GOOD = N_("deleted for good: it can't be put back")  # the delete run's note in History
RESTORE_TAKEN_ONE = N_(
    "{n} file couldn't be put back because something else has its name now. It is still in Deleted."
)
RESTORE_TAKEN_MORE = N_(
    "{n} files couldn't be put back because something else has their name now. "
    "They are still in Deleted."
)


# --- where it goes ------------------------------------------------------------------------------


def deleted_folder(library: Path) -> Path:
    """The Deleted folder of a library folder: beside it, or at the top of a drive or share root."""
    if duplicates.is_root(library):
        return library / DELETED
    return library.parent / DELETED


def deleted_target(path: Path, library: Path) -> Path | None:
    """Where `path` (a file below `library`) goes; None when it isn't below it (or is the folder)."""
    if not inside(path, library):
        return None
    try:
        inner = path.relative_to(library)
    except ValueError:
        return None
    if not inner.parts:
        return None
    if duplicates.is_root(library):
        return library / DELETED / inner
    return library.parent / DELETED / library.name / inner


def is_aside_path(path: Path, libraries: Iterable[Path]) -> bool:
    """Whether `path` lies in the Deleted folder of any of `libraries` (never to be scanned,
    counted as had, a place to move to or a copy to compare)."""
    return any(inside(path, deleted_folder(library)) for library in libraries)


# --- the seam -----------------------------------------------------------------------------------


class DeleteItem(NamedTuple):
    path: Path  # a video file of a title
    library: Path  # the library folder it lies in (a Settings folder or a Plex location)
    kind: MediaKind | None = None  # what it is, for the "deleted on purpose" mark
    tmdb_id: int | None = None
    season: int | None = None
    episode: int | None = None
    episode_end: int | None = None


class DeleteRequest(NamedTuple):
    items: tuple[DeleteItem, ...]
    title: str  # what the person sees in Deleted files; kept, never logged
    label: str = ""


class Verdict(StrEnum):
    """What `look` says of one item."""

    GO = "go"
    MISSING = "missing"
    OUTSIDE = "outside"
    OTHER_DRIVE = "other_drive"


class ItemLook(NamedTuple):
    item: DeleteItem
    verdict: Verdict
    files: int = 0  # the video and what goes with it
    bytes: int = 0


class DeleteLook(NamedTuple):
    items: tuple[ItemLook, ...]
    files: int = 0
    bytes: int = 0


class TitleMark(NamedTuple):
    kind: MediaKind
    tmdb_id: int
    season: int | None = None
    episode: int | None = None
    episode_end: int | None = None


class Failed(NamedTuple):
    item: DeleteItem
    reason: str  # one translated sentence, never a path


class DeleteResult(NamedTuple):
    deleted: int = 0
    bytes: int = 0
    group_id: int | None = None
    run_id: int | None = None
    skipped: tuple[ItemLook, ...] = ()
    failed: tuple[Failed, ...] = ()
    cancelled: bool = False
    titles: tuple[TitleMark, ...] = ()
    left: tuple[Path, ...] = ()


class DeletedGroup(NamedTuple):
    id: int
    title: str
    label: str
    files: int
    bytes: int
    deleted_at: float
    gone_on: float
    titles: tuple[TitleMark, ...] = ()


class DeletedList(NamedTuple):
    items: tuple[DeletedGroup, ...]
    bytes: int = 0


class RestoreResult(NamedTuple):
    restored: int = 0
    taken: int = 0
    missing: int = 0
    message: str | None = None
    titles: tuple[TitleMark, ...] = ()
    run_id: int | None = None


class EndResult(NamedTuple):
    ended: int = 0
    bytes: int = 0
    kept: int = 0
    why: str | None = None  # "clock" | "record" | "share" | "busy"


def _mark(file: HeldFile) -> TitleMark | None:
    if not file.video or file.kind is None or file.tmdb_id is None:
        return None
    return TitleMark(file.kind, file.tmdb_id, file.season, file.episode, file.episode_end)


def _marks(files: Iterable[HeldFile]) -> tuple[TitleMark, ...]:
    found = {m: None for f in files if (m := _mark(f)) is not None}  # in order, each once
    return tuple(found)


# --- reading the disk (threads) ------------------------------------------------------------------


class _Spec(NamedTuple):
    """One file a delete moves: where it is, where it goes, what it was."""

    src: Path
    target: Path
    size: int
    mtime_ns: int
    video: bool
    planned: bool = True  # False: a subtitle, which the executor moves along with its video itself


class _Entry:
    def __init__(self, item: DeleteItem) -> None:
        self.item = item
        self.verdict = Verdict.GO
        self.specs: list[_Spec] = []

    @property
    def bytes(self) -> int:
        return sum(s.size for s in self.specs)


class _Moved(NamedTuple):
    op_id: int
    entry: _Entry
    src: Path
    held: Path
    video: bool
    # What the file was before it moved (a rename keeps both): None for a subtitle the executor
    # took along that had no spec of its own, which is then left out of the record.
    stamp: tuple[int, int] | None = None


def _volume(path: Path) -> object:
    """What tells two places are one volume (the device of the nearest folder that exists)."""
    probe = path
    while True:
        try:
            return os.stat(fsops.long_path(probe)).st_dev
        except OSError:
            if probe.parent == probe:
                return None
            probe = probe.parent


def _same_volume(source: Path, target: Path) -> bool:
    if os.path.normcase(source.anchor) != os.path.normcase(target.anchor):
        return False
    return _volume(source) == _volume(target.parent)


def _stat_file(path: Path) -> tuple[int, int] | None:
    """Size and modified time of a regular file that isn't a link; None otherwise."""
    try:
        if os.path.islink(fsops.long_path(path)) or not os.path.isfile(fsops.long_path(path)):
            return None
        return fsops.stamp(path)
    except OSError:
        return None


def _real(path: Path) -> Path:
    return Path(os.path.realpath(fsops.long_path(path)).removeprefix("\\\\?\\"))


def _inspect(
    items: Sequence[DeleteItem], libraries: Sequence[Path], taken: set[str]
) -> list[_Entry]:
    """Every item's verdict and the files it moves (a thread's work)."""
    entries: list[_Entry] = []
    for item in items:
        entry = _Entry(item)
        entries.append(entry)
        path, library = item.path, item.library
        if (
            not os.path.isdir(fsops.long_path(library))
            or is_aside_path(path, libraries)
            or not inside(path, library)
            or os.path.normcase(str(path)) == os.path.normcase(str(library))
            or os.path.islink(fsops.long_path(path))
            or not inside(_real(path), _real(library))
        ):
            entry.verdict = Verdict.OUTSIDE
            continue
        stamp = _stat_file(path)
        if stamp is None:
            entry.verdict = Verdict.MISSING if not fsops.exists(path) else Verdict.OUTSIDE
            continue
        target = deleted_target(path, library)
        if target is None:
            entry.verdict = Verdict.OUTSIDE
            continue
        if not _same_volume(path, target):
            entry.verdict = Verdict.OTHER_DRIVE
            continue
        entry.specs.append(_Spec(path, upgrade_free(target, taken), *stamp, True))
        try:
            names = fsops.list_names(path.parent)
        except OSError:
            names = []
        beside = [n for n in upgrade.companions(path, names)] + [
            n for n in names if n != path.name and subtitle_of(path, path.parent / n)
        ]
        for name in dict.fromkeys(beside):
            other = path.parent / name
            found = _stat_file(other)
            if found is None:
                continue
            target = deleted_target(other, library)
            if target is not None:
                is_subtitle = subtitle_of(path, other)
                entry.specs.append(
                    _Spec(
                        other,
                        target if is_subtitle else upgrade_free(target, taken),
                        *found,
                        False,
                        planned=not is_subtitle,
                    )
                )
    return entries


def upgrade_free(target: Path, taken: set[str]) -> Path:
    """`target`, or "name (1).ext" when that name is used (never over something already moved aside)."""
    return duplicates.free_aside(target, fsops.exists, taken)


# --- the service --------------------------------------------------------------------------------


class DeletedFiles:
    """`ForgeServices.deleted`."""

    STEP_TIMEOUT_S = 8.0  # one batch of disk work may take this long (a share asleep)
    BATCH = 25

    def __init__(
        self,
        repo: DeletedRepo,
        history: HistoryRepo,
        executor: Executor,
        undo: UndoService,
        run_lock: asyncio.Lock,
        *,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self._repo = repo
        self._history = history
        self._executor = executor
        self._undo = undo
        self._lock = run_lock
        self._clock = clock
        self._restoring = False  # our own put-back is going: History's callback stays quiet
        # Told with the marks of the files really put back, by every road (the Server's).
        self.on_put_back: Callable[[tuple[TitleMark, ...]], None] | None = None
        undo.on_undone = self.on_undone

    # --- helpers ---------------------------------------------------------------------------

    async def _step[T](self, work: Callable[..., T], *args: object) -> T:
        try:
            return await asyncio.wait_for(asyncio.to_thread(work, *args), self.STEP_TIMEOUT_S)
        except TimeoutError:
            log.warning("Deleted files: a folder didn't answer in time")
            raise PlaceNotAnswering from None

    async def _take_lock(self) -> None:
        if self._lock.locked():
            raise MoveBusy
        await self._lock.acquire()  # free: no wait, nothing runs between the check and this

    def _put_back_told(self, files: Iterable[HeldFile]) -> None:
        titles = _marks(files)
        if titles and self.on_put_back is not None:
            try:
                self.on_put_back(titles)
            except Exception as exc:  # noqa: BLE001 - the files are back whatever the callback does
                log.warning("Deleted files: the put-back callback failed (%s)", type(exc).__name__)

    async def _write_records(self, revs: dict[str, int], areas: Iterable[Path]) -> None:
        """Each touched Deleted folder's record file and `.plexignore` (best effort, a kind in the log)."""
        for area in {os.path.normcase(str(a)): a for a in areas}.values():
            rev = revs.get(os.path.normcase(str(area)))
            try:
                await self._step(_write_marks, area, rev)
            except PlaceNotAnswering:
                log.warning("Deleted files: couldn't write a record file (share)")
            except OSError as exc:
                log.warning("Deleted files: couldn't write a record file (%s)", exc.strerror or "os")

    # --- looking and deleting ----------------------------------------------------------------

    async def _scan(self, request: DeleteRequest) -> list[_Entry]:
        seen: set[str] = set()
        items: list[DeleteItem] = []
        for item in request.items:
            key = os.path.normcase(str(item.path))
            if key not in seen:
                seen.add(key)
                items.append(item)
        libraries = list({os.path.normcase(str(i.library)): i.library for i in items}.values())
        for library in libraries:
            await self._step(fsops.is_dir, library)  # a share asleep is PlaceNotAnswering here
        taken: set[str] = set()
        entries: list[_Entry] = []
        for start in range(0, len(items), self.BATCH):
            chunk = items[start : start + self.BATCH]
            entries.extend(await self._step(_inspect, chunk, libraries, taken))
        for entry in entries:  # a library that isn't a folder holds nothing of ours
            if entry.verdict == Verdict.GO and not await self._step(fsops.is_dir, entry.item.library):
                entry.verdict = Verdict.OUTSIDE
                entry.specs.clear()
        return entries

    @staticmethod
    def _looks(entries: Sequence[_Entry]) -> list[ItemLook]:
        return [
            ItemLook(e.item, e.verdict, len(e.specs), e.bytes if e.verdict == Verdict.GO else 0)
            for e in entries
        ]

    async def look(self, request: DeleteRequest) -> DeleteLook:
        entries = await self._scan(request)
        looks = self._looks(entries)
        go = [look for look in looks if look.verdict == Verdict.GO]
        log.info("Delete files: looked at %d file(s), %d can go", len(looks), len(go))
        return DeleteLook(tuple(looks), sum(look.files for look in go), sum(look.bytes for look in go))

    async def delete(
        self,
        request: DeleteRequest,
        on_progress: Callable[[MoveProgress], None] | None = None,
        cancel: asyncio.Event | None = None,
    ) -> DeleteResult:
        await self._take_lock()
        try:
            return await self._delete_locked(request, on_progress, cancel or asyncio.Event())
        finally:
            self._lock.release()

    async def _delete_locked(
        self,
        request: DeleteRequest,
        on_progress: Callable[[MoveProgress], None] | None,
        cancel: asyncio.Event,
    ) -> DeleteResult:
        entries = await self._scan(request)
        looks = self._looks(entries)
        skipped = tuple(look for look in looks if look.verdict != Verdict.GO)
        going = [e for e in entries if e.verdict == Verdict.GO]
        specs: list[tuple[_Entry, _Spec]] = [
            (e, s) for e in going for s in e.specs if s.planned
        ]
        if not specs:
            log.info("Delete files: nothing to move aside (%d skipped)", len(skipped))
            return DeleteResult(skipped=skipped)
        await self._repo.set_meta(LAST_LOOK, self._clock())  # the daily look's baseline

        plan_files = [
            PlannedFile(item_id=i, source=s.src, target=s.target) for i, (_, s) in enumerate(specs, 1)
        ]
        prune: dict[str, Path] = {}
        for e in going:
            for folder in upgrade.tidy_dirs(e.item.path, e.item.library):
                prune.setdefault(os.path.normcase(str(folder)), folder)
        plan = Plan(
            files=tuple(plan_files),
            prune_dirs=tuple(sorted(prune.values(), key=lambda p: len(p.parts), reverse=True)),
        )
        total = len(plan.files)
        failed: list[Failed] = []
        done = 0

        def tell(event: ProgressEvent) -> None:
            nonlocal done
            if event.item_id is None or not 1 <= event.item_id <= total:
                return
            if event.status in ("done", "skipped", "error"):
                done += 1
            if event.status == "error":
                failed.append(Failed(specs[event.item_id - 1][0].item, event.message))
            if on_progress is not None:
                on_progress(MoveProgress(done, total, min(done / total, 1.0)))

        result = await self._executor.run(
            plan,
            source=RunSource.APP,
            preset_name=RUN_NAME,
            on_progress=tell,
            cancel=cancel,
            check_files=False,
            same_volume=True,
        )
        moved = await self._moved(result.run_id, going)
        moved = await self._whole_items_only(moved)
        rows = await self._rows(moved)
        group_id: int | None = None
        if rows:
            group_id, revs = await self._repo.add_group(
                request.title, request.label, result.run_id, self._clock(), rows
            )
            await self._write_records(revs, [r.area for r in rows])
        titles = _marks(rows)
        bytes_ = sum(r.size for r in rows)
        left = tuple({os.path.normcase(str(r.library)): r.library for r in rows}.values())
        log.info(
            "Delete files: %d file(s) moved aside, %d failed, %d skipped%s",
            len(rows), len(failed), len(skipped), ", cancelled" if result.cancelled else "",
        )
        return DeleteResult(
            deleted=len(rows),
            bytes=bytes_,
            group_id=group_id,
            run_id=result.run_id,
            skipped=skipped,
            failed=tuple(failed),
            cancelled=result.cancelled,
            titles=titles,
            left=left,
        )

    async def _moved(self, run_id: int | None, going: Sequence[_Entry]) -> list[_Moved]:
        """What the journal says moved: every done rename of the run, matched to its item (a
        subtitle the executor took along belongs to the video it was beside)."""
        if run_id is None:
            return []
        videos = {
            os.path.normcase(str(s.src)): e for e in going for s in e.specs if s.video
        }
        own = {os.path.normcase(str(s.src)): (e, s) for e in going for s in e.specs}
        found: list[_Moved] = []
        for op in await self._history.operations(run_id):
            if op.kind is not OpKind.RENAME or op.state is not OpState.DONE or not op.src or not op.dst:
                continue
            key = os.path.normcase(op.src)
            if key in own:
                entry, spec = own[key]
                found.append(
                    _Moved(op.id, entry, Path(op.src), Path(op.dst), spec.video, (spec.size, spec.mtime_ns))
                )
                continue
            for video_key, entry in videos.items():
                if subtitle_of(Path(video_key), Path(key)):
                    found.append(_Moved(op.id, entry, Path(op.src), Path(op.dst), False))
                    break
        return found

    async def _whole_items_only(self, moved: list[_Moved]) -> list[_Moved]:
        """A video that couldn't move (it is playing, say) takes nobody's files along: what moved
        without it goes straight back (History's own undo of those lines)."""
        with_video = {id(m.entry) for m in moved if m.video}
        strays = [m for m in moved if id(m.entry) not in with_video]
        if not strays:
            return moved
        self._restoring = True
        try:
            await self._undo.undo_operations([m.op_id for m in strays])
        finally:
            self._restoring = False
        return [m for m in moved if id(m.entry) in with_video]

    async def _rows(self, moved: list[_Moved]) -> list[HeldFile]:
        """The record's rows, from each file's own stamp from before the move (a rename keeps size and
        time; the end checks the file against it). The disk is only asked, in batches, whether a file
        is still where we put it; a folder that stops answering doesn't lose the group: the files are
        in Deleted, so the rest is recorded as it is (and the end checks every one of them again)."""
        known = [m for m in moved if m.stamp is not None]
        left_out = len(moved) - len(known)  # a subtitle taken along with no spec of its own
        missing: set[int] = set()
        unchecked = 0
        for start in range(0, len(known), self.BATCH):
            batch = known[start : start + self.BATCH]
            try:
                found = await self._step(lambda b=batch: [_stat_file(m.held) for m in b])
            except PlaceNotAnswering:
                unchecked = len(known) - start
                break
            missing.update(m.op_id for m, stamp in zip(batch, found, strict=True) if stamp is None)
        if left_out or unchecked or missing:
            log.info(
                "Delete files: %d not recorded (no stamp), %d not checked (share), %d not where put",
                left_out, unchecked, len(missing),
            )
        rows: list[HeldFile] = []
        for m in known:
            stamp = m.stamp
            if stamp is None or m.op_id in missing:
                continue  # not where we put it (moved again): never recorded, never ended
            item = m.entry.item
            rows.append(
                HeldFile(
                    src=m.src,
                    held=m.held,
                    area=deleted_folder(item.library),
                    library=item.library,
                    size=stamp[0],
                    mtime_ns=stamp[1],
                    video=m.video,
                    op_id=m.op_id,
                    kind=item.kind if m.video else None,
                    tmdb_id=item.tmdb_id if m.video else None,
                    season=item.season if m.video else None,
                    episode=item.episode if m.video else None,
                    episode_end=item.episode_end if m.video else None,
                )
            )
        return rows

    # --- the list and the way back -------------------------------------------------------------

    async def listing(self) -> DeletedList:
        groups = await self._repo.groups()
        files = await self._repo.files()
        by_group: dict[int, list[HeldFile]] = {}
        for f in files:
            by_group.setdefault(f.group_id, []).append(f)
        items = [
            DeletedGroup(
                g.id,
                g.title,
                g.label,
                len(by_group.get(g.id, ())),
                sum(f.size for f in by_group.get(g.id, ())),
                g.deleted_at,
                g.deleted_at + KEEP_DAYS * 86400,
                _marks(by_group.get(g.id, ())),
            )
            for g in groups
            if g.id in by_group
        ]
        return DeletedList(tuple(items), sum(i.bytes for i in items))

    async def restore(self, group_id: int) -> RestoreResult:
        await self._take_lock()
        try:
            return await self._restore_locked(group_id)
        finally:
            self._lock.release()

    async def _restore_locked(self, group_id: int) -> RestoreResult:
        files = await self._repo.files(group_id)
        if not files:
            return RestoreResult()
        states = await self._step(lambda: [_put_back_state(f) for f in files])
        missing = [f for f, s in zip(files, states, strict=True) if s == "missing"]
        taken = [f for f, s in zip(files, states, strict=True) if s == "taken"]
        ready = [f for f, s in zip(files, states, strict=True) if s == "ready"]
        run_id: int | None = None
        if ready:
            self._restoring = True
            try:
                run_id = await self._put_back(ready)
            finally:
                self._restoring = False
        outcomes = await self._step(lambda: [_is_back(f) for f in ready]) if ready else []
        back = [f for f, ok in zip(ready, outcomes, strict=True) if ok]
        left_in_deleted = [f for f, ok in zip(ready, outcomes, strict=True) if not ok]
        taken = [*taken, *left_in_deleted]
        await self._forget([*back, *missing])
        self._put_back_told(back)
        message = (
            tn(RESTORE_TAKEN_ONE, RESTORE_TAKEN_MORE, len(taken)) if taken else None
        )
        log.info(
            "Delete files: %d put back, %d name(s) taken, %d missing", len(back), len(taken), len(missing)
        )
        return RestoreResult(len(back), len(taken), len(missing), message, _marks(back), run_id)

    async def _put_back(self, ready: Sequence[HeldFile]) -> int | None:
        """The ready files back: History's own undo where the run is still there, else a journaled
        run of its own."""
        op_ids = [f.op_id for f in ready if f.op_id is not None]
        known = {op.id for op in await self._history.get_operations(op_ids)} if op_ids else set()
        by_history = [f for f in ready if f.op_id in known]
        by_run = [f for f in ready if f.op_id not in known]
        if by_history:
            await self._undo.undo_operations([f.op_id for f in by_history if f.op_id is not None])
        if not by_run:
            return None
        plan = Plan(
            files=tuple(
                PlannedFile(item_id=i, source=f.held, target=f.src) for i, f in enumerate(by_run, 1)
            )
        )
        result = await self._executor.run(
            plan,
            source=RunSource.APP,
            preset_name=RUN_NAME,
            on_progress=lambda _event: None,
            cancel=asyncio.Event(),
            check_files=False,
            same_volume=True,
        )
        return result.run_id

    async def _forget(self, files: Sequence[HeldFile]) -> None:
        if not files:
            return
        revs = await self._repo.drop_files([f.id for f in files])
        await self._write_records(revs, [f.area for f in files])

    async def on_undone(self, op_ids: Sequence[int]) -> None:
        """History's Undo put these operations back: the record forgets the files that really are."""
        if self._restoring:
            return
        files = await self._repo.files_of_ops(op_ids)
        if not files:
            return
        outcomes = await self._step(lambda: [_is_back(f) for f in files])
        back = [f for f, ok in zip(files, outcomes, strict=True) if ok]
        await self._forget(back)
        self._put_back_told(back)

    # --- the end -------------------------------------------------------------------------------

    async def end(self, group_id: int | None = None) -> EndResult:
        """The person's click: one group, or all ("Empty now"); the 30 days are skipped, the rest isn't.
        A folder that stops answering part-way gives what was done and `why="share"`; one that never
        answered raises `PlaceNotAnswering`, with nothing done."""
        await self._take_lock()
        try:
            files = await self._repo.files(group_id)
            result = await self._end(files)
            if result.why == "share" and result.kept == len(files):  # nothing was done at all
                raise PlaceNotAnswering
            return result
        finally:
            self._lock.release()

    async def expire(self, now: float | None = None) -> EndResult:
        """The daily look: ends what has been in Deleted for 30 days. Never raises; any doubt
        ends nothing and says why."""
        when = self._clock() if now is None else now
        if self._lock.locked():
            return EndResult(why="busy")
        await self._lock.acquire()
        try:
            return await self._expire(when)
        except PlaceNotAnswering:
            return EndResult(why="share")
        except Exception as exc:  # noqa: BLE001 - never raises: tomorrow it looks again
            log.warning("Deleted files: the daily look failed (%s)", type(exc).__name__)
            return EndResult(why="record")
        finally:
            self._lock.release()

    async def _expire(self, now: float) -> EndResult:
        last = await self._repo.meta(LAST_LOOK)
        allowed = _clock_allows(now, last)
        if last is None or now > last:
            await self._repo.set_meta(LAST_LOOK, now)  # the clock going back never lowers it
        today = _day(now)
        if allowed or last is None:  # a look on a jumped or backward clock is no day that counted
            await self._repo.note_look(today, now, today - LOOKS_KEPT_DAYS)
        days = await self._repo.look_days()
        if not allowed:
            log.info("Deleted files: the clock isn't trusted today, nothing ended")
            return EndResult(why="clock")
        due: list[GroupRow] = []
        for group in await self._repo.groups():
            if not _is_due(group, now):
                if group.due_seen_at is not None:
                    await self._repo.set_due_seen(group.id, None)
                continue
            if not _due_twice(group, now) or not _looked_enough(group, days, now):
                if group.due_seen_at is None or group.due_seen_at > now:
                    await self._repo.set_due_seen(group.id, now)
                continue
            due.append(group)
        if not due:
            return EndResult()
        ids = {g.id for g in due}
        files = [f for f in await self._repo.files() if f.group_id in ids]
        return await self._end(files)

    async def _end(self, files: Sequence[HeldFile]) -> EndResult:
        ended = bytes_ = kept = 0
        why: str | None = None
        by_area: dict[str, list[HeldFile]] = {}
        for f in files:
            by_area.setdefault(os.path.normcase(str(f.area)), []).append(f)
        for rows in by_area.values():
            area = rows[0].area
            try:
                if not await self._step(fsops.is_dir, area):
                    kept += len(rows)
                    why = why or "record"
                    continue
                if not await self._record_ok(area):
                    kept += len(rows)
                    why = why or "record"
                    continue
            except PlaceNotAnswering:
                kept += len(rows)
                why = why or "share"
                continue
            # Small batches, each its own step: a share that stops answering costs at most one batch
            # (its thread is told to stop after the file it is on), and the record is right after
            # every batch, so nothing removes anything outside the run lock for longer than that.
            for start in range(0, len(rows), self.BATCH):
                batch = rows[start : start + self.BATCH]
                stop = threading.Event()
                try:
                    outcomes = await self._step(_end_batch, batch, stop)
                except PlaceNotAnswering:
                    stop.set()
                    kept += len(rows) - start
                    why = why or "share"
                    break
                gone: list[HeldFile] = []
                for f, outcome in zip(batch, outcomes, strict=True):
                    if outcome == "ended":
                        ended += 1
                        bytes_ += f.size
                        gone.append(f)
                        if f.op_id is not None:  # History says plainly that put back isn't possible now
                            await self._history.mark_undo(f.op_id, UndoState.SKIPPED, GONE_FOR_GOOD)
                    elif outcome == "gone":
                        gone.append(f)
                    else:
                        kept += 1
                await self._forget(gone)
        log.info("Delete files: %d ended for good, %d kept%s", ended, kept, f" ({why})" if why else "")
        return EndResult(ended, bytes_, kept, why)

    async def _record_ok(self, area: Path) -> bool:
        """The area's record file and the database agree (check 2): equal, or the file one that
        lags behind (healed); a file ahead of the database is a database put back: no."""
        db_rev = await self._repo.rev(area)
        file_rev = await self._step(_read_rev, area)
        state = _record_state(db_rev, file_rev)
        if state == "heal" and db_rev is not None:
            await self._write_records({os.path.normcase(str(area)): db_rev}, [area])
        return state != "bad"


# --- the checks of the end (each one its own function, each with its own test) --------------------


def _record_state(db_rev: int | None, file_rev: int | None) -> str:
    """"ok", "heal" (the file lags the database: ours, a crash between the two writes) or "bad"."""
    if db_rev is None or file_rev is None:
        return "bad"
    if file_rev == db_rev:
        return "ok"
    return "heal" if file_rev < db_rev else "bad"


def _area_agrees(f: HeldFile) -> bool:
    """Check 2: the row's Deleted folder is the one its library gives, and the file is below it."""
    return (
        os.path.normcase(str(f.area)) == os.path.normcase(str(deleted_folder(f.library)))
        and inside(f.held, f.area)
        and os.path.normcase(str(f.held)) != os.path.normcase(str(f.area))
    )


def _inside_area(f: HeldFile) -> bool:
    """Check 3: after resolving links the file lies in the Deleted folder, is a regular file, and
    no folder on the way is a link."""
    try:
        if os.path.islink(fsops.long_path(f.held)) or not os.path.isfile(fsops.long_path(f.held)):
            return False
        relative = f.held.relative_to(f.area)
        expected = _real(f.area) / relative
        real = _real(f.held)
    except (OSError, ValueError):
        return False
    return os.path.normcase(str(real)) == os.path.normcase(str(expected)) and inside(real, _real(f.area))


def _unchanged(f: HeldFile) -> bool:
    """Check 4: size and modified time are what the row recorded."""
    try:
        return fsops.stamp(f.held) == (f.size, f.mtime_ns)
    except OSError:
        return False


def _clock_allows(now: float, last: float | None) -> bool:
    """Check 5, the clock: not the first look, not gone back, not jumped forward."""
    if last is None:
        return False
    return last <= now <= last + JUMP_S


def _is_due(group: GroupRow, now: float) -> bool:
    """Check 5, the age: 30 days since the deletion (and the deletion not in the future)."""
    return group.deleted_at <= now and now - group.deleted_at >= KEEP_DAYS * 86400


def _day(when: float) -> int:
    return int(when // 86400)


def _looked_enough(group: GroupRow, days: set[int], now: float) -> bool:
    """Check 5, the looks: since the deletion a daily look really happened on LOOK_DAYS of the days
    (a clock that jumped forward gives the days, never the looks)."""
    return sum(1 for d in days if _day(group.deleted_at) <= d <= _day(now)) >= LOOK_DAYS


def _due_twice(group: GroupRow, now: float) -> bool:
    """Check 5, once more: seen due on an earlier look, at least DUE_WAIT_S ago (not in the future)."""
    seen = group.due_seen_at
    return seen is not None and seen <= now and now - seen >= DUE_WAIT_S


def _end_batch(batch: Sequence[HeldFile], stop: threading.Event) -> list[str]:
    """`_end_one` for each file of a batch (a thread's work); once `stop` is set (the step timed out
    and nobody is waiting any more) the rest is left alone."""
    return ["kept" if stop.is_set() else _end_one(f) for f in batch]


def _end_one(f: HeldFile) -> str:
    """Remove one recorded file if every check of it holds: "ended", "gone" (it isn't there: the
    row goes) or "kept" (any doubt: nothing is touched). A thread's work."""
    if not _area_agrees(f):
        return "kept"
    if not os.path.lexists(fsops.long_path(f.held)):
        return "gone"
    if not _inside_area(f):
        return "kept"
    if not _unchanged(f):
        return "kept"
    try:
        os.remove(fsops.long_path(f.held))  # a file, one at a time: never a folder, never rmtree
    except OSError:
        return "kept"
    _tidy(f.held.parent, f.area)
    return "ended"


def _tidy(folder: Path, area: Path) -> None:
    """The empty folders the file left inside the Deleted folder (`rmdir` takes only an empty one)."""
    while inside(folder, area) and os.path.normcase(str(folder)) != os.path.normcase(str(area)):
        try:
            os.rmdir(fsops.long_path(folder))
        except OSError:
            return
        folder = folder.parent


# --- the record files and the put-back checks -----------------------------------------------------


def _write_marks(area: Path, rev: int | None) -> None:
    """`Deleted/.airgrabber-record` ("rev N") and, once, `Deleted/.plexignore` (a thread's work)."""
    if not os.path.isdir(fsops.long_path(area)):
        return
    if rev is not None:
        with open(fsops.long_path(area / RECORD_FILE), "w", encoding="ascii") as f:
            f.write(f"rev {rev}\n")
    ignore = area / PLEXIGNORE
    if not os.path.lexists(fsops.long_path(ignore)):
        with open(fsops.long_path(ignore), "w", encoding="ascii") as f:
            f.write("*\n")


def _read_rev(area: Path) -> int | None:
    try:
        with open(fsops.long_path(area / RECORD_FILE), encoding="ascii") as f:
            text = f.read().strip()
    except (OSError, UnicodeDecodeError):
        return None
    word, _, number = text.partition(" ")
    return int(number) if word == "rev" and number.isdecimal() else None


def _put_back_state(f: HeldFile) -> str:
    """"ready" (held is there, its old name is free), "taken" or "missing"."""
    if _stat_file(f.held) is None:
        return "missing"
    if fsops.exists(f.src):
        return "taken"
    return "ready"


def _is_back(f: HeldFile) -> bool:
    return fsops.exists(f.src) and not fsops.exists(f.held)
