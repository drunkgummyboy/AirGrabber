"""MediaForge's History as the app shows it (the Server's routes, managers only:
`GET /v1/forge/history?q=&offset=&limit=` (`runs`), `GET /v1/forge/history/{run}` (`files`),
`POST /v1/forge/history/{run}/undo` (`undo`); under `main.py --server` there is no History
page): the kept runs newest first, a search by file name, each run's files, and Undo of a whole
run or of some of its files, as the PC's History does.

Files are told by their names only (the file's own name, what it was called, the folder it is
in), never a full path. The journal's notes are English on purpose and translated here, as the
PC shows them. One undo at a time (UndoService's lock); an operation of another run is refused.
A renamed video's row carries its CC ▾ (`HistoryFile.cc`, app/forge/core/subtitle_requests.py;
greyed when the video is no longer there). Logs give counts only.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Hashable, Sequence
from datetime import datetime
from pathlib import Path, PureWindowsPath
from typing import Literal, Protocol

from pydantic import BaseModel

from app.forge.core import fsops
from app.forge.core.subtitle_requests import CcState, has_video, op_key
from app.forge.core.undo import UndoResult
from app.forge.models.history import Operation, OpKind, OpState, RunSource, RunSummary, UndoState
from app.forge.models.media import MediaKind
from app.i18n import N_, t, tn

log = logging.getLogger(__name__)

PAGE_SIZE = 50  # runs per page, as the PC's "Show 50 more"
_HIDDEN = (OpKind.CREATE_DIR, OpKind.REMOVE_DIR)  # undone along with the files

CANT_RESTORE = N_("can't be restored")
DIDNT_HAPPEN = N_("didn't happen")
ALREADY_UNDONE = N_("already undone")
UNDID_ONE = N_("Put {n} file back.")
UNDID_MANY = N_("Put {n} files back.")
LEFT_ONE = N_("{n} file stayed where it is.")
LEFT_MANY = N_("{n} files stayed where they are.")
NOTHING_TO_UNDO = N_("Nothing left to undo here.")
NOT_THIS_RUN = N_("Those files aren't in this run.")


def _name(path: str | None) -> str:
    return PureWindowsPath(path).name if path else ""


def _folder(path: str | None) -> str:
    return PureWindowsPath(path).parent.name if path else ""


class HistoryFile(BaseModel, frozen=True):
    op_id: int
    kind: OpKind
    name: str  # the file's name now (a rename's new name, a removed one's old name)
    was: str  # a rename's old name; "" otherwise
    folder: str  # the folder it is in (its name only)
    can_undo: bool
    why_not: str  # translated; "" when it can be undone
    undone: bool
    video: bool = False  # a renamed video: CC ▾ can fetch its subtitles
    cc: CcState | None = None  # its CC ▾ now (None: none shows)


class HistoryRun(BaseModel, frozen=True):
    id: int
    started_at: datetime
    finished_at: datetime | None
    source: RunSource
    preset_name: str | None
    kinds: tuple[MediaKind, ...]
    files: int
    undoable: int
    undone: int
    status: Literal["active", "partly-undone", "undone"]
    found: tuple[int, ...] = ()  # with a search: the operations it found (their op ids)


class HistoryList(BaseModel, frozen=True):
    runs: tuple[HistoryRun, ...]
    more: bool  # older runs follow (ask again with `offset`)


class UndoOutcome(BaseModel, frozen=True):
    done: bool  # False: refused, nothing was tried
    undone: int = 0  # files put back (the folders the run made go along uncounted)
    skipped: tuple[tuple[str, str], ...] = ()  # (file name, why: translated)
    message: str = ""  # translated


class _History(Protocol):
    async def list_runs(self) -> list[RunSummary]: ...

    async def operations(self, run_id: int) -> list[Operation]: ...

    async def search(self, query: str) -> dict[int, set[int]]: ...


class _Cc(Protocol):
    def look(self, key: Hashable, *, gone: bool = False) -> CcState | None: ...


class _Undo(Protocol):
    async def undo_run(self, run_id: int) -> UndoResult: ...

    async def undo_operations(self, op_ids: Sequence[int]) -> UndoResult: ...


def _run(summary: RunSummary, found: set[int] | None = None) -> HistoryRun:
    return HistoryRun(
        id=summary.id,
        started_at=summary.started_at,
        finished_at=summary.finished_at,
        source=summary.source,
        preset_name=summary.preset_name,
        kinds=tuple(sorted(summary.kinds)),
        files=summary.file_count,
        undoable=summary.undoable_count,
        undone=summary.undone_count,
        status=summary.status,
        found=tuple(sorted(found or ())),
    )


def _why_not(op: Operation) -> str:
    """Why the PC's History can't undo `op` ("" when it can), translated."""
    subtitle_missing = (
        op.kind is OpKind.CREATE_FILE
        and op.state is OpState.FAILED
        and bool(op.error)
        and PureWindowsPath(op.dst or "").suffix.casefold() == ".srt"
    )
    if op.kind is OpKind.DELETE_FILE:
        return t(CANT_RESTORE)
    if subtitle_missing:
        return t(op.error or "")  # the journal's English note
    if op.state is not OpState.DONE:
        return t(DIDNT_HAPPEN)
    if op.undo_state is UndoState.DONE:
        return t(ALREADY_UNDONE)
    return ""


def history_file(op: Operation, cc: CcState | None = None) -> HistoryFile:
    where = op.dst if op.kind in (OpKind.RENAME, OpKind.CREATE_FILE) else op.src
    why = _why_not(op)
    return HistoryFile(
        video=has_video(op),
        cc=cc,
        op_id=op.id,
        kind=op.kind,
        name=_name(where),
        was=_name(op.src) if op.kind is OpKind.RENAME else "",
        folder=_folder(where),
        can_undo=not why,
        why_not=why,
        undone=op.undo_state is UndoState.DONE,
    )


class HistoryPage:
    def __init__(self, history: _History, undo: _Undo, cc: _Cc | None = None) -> None:
        self._history = history
        self._undo = undo
        self._cc = cc

    async def runs(
        self, query: str = "", *, offset: int = 0, limit: int = PAGE_SIZE
    ) -> HistoryList:
        """The kept runs, newest first, `limit` from `offset`; with `query` (every word in a file's
        old or new name, or its folder's) only the runs it found, with what it found."""
        runs = await self._history.list_runs()
        found: dict[int, set[int]] | None = None
        if query.strip():
            found = await self._history.search(query)
            runs = [run for run in runs if run.id in found]
        offset, limit = max(offset, 0), max(limit, 1)
        page = runs[offset : offset + limit]
        return HistoryList(
            runs=tuple(_run(run, found.get(run.id) if found else None) for run in page),
            more=len(runs) > offset + limit,
        )

    async def files(self, run_id: int) -> tuple[HistoryFile, ...]:
        """A run's files in the order they happened (its new folders aren't listed: they go
        along with the files)."""
        ops = [op for op in await self._history.operations(run_id) if op.kind not in _HIDDEN]
        cc = self._cc
        videos = [op for op in ops if has_video(op)]
        if cc is None or not videos or cc.look(op_key(videos[0].id)) is None:
            return tuple(history_file(op) for op in ops)
        gone = await asyncio.to_thread(_gone_videos, videos)
        return tuple(
            history_file(op, cc.look(op_key(op.id), gone=op.id in gone) if has_video(op) else None)
            for op in ops
        )

    async def undo(self, run_id: int, op_ids: Sequence[int] | None = None) -> UndoOutcome:
        """Undo the whole run, or only these of its files (`op_ids`)."""
        ops = await self._history.operations(run_id)
        if not ops:
            return UndoOutcome(done=False, message=t(NOTHING_TO_UNDO))
        if op_ids is None:
            result = await self._undo.undo_run(run_id)
        else:
            mine = {op.id for op in ops if op.kind not in _HIDDEN}
            wanted = list(dict.fromkeys(op_ids))
            if not wanted or any(op_id not in mine for op_id in wanted):
                return UndoOutcome(done=False, message=t(NOT_THIS_RUN))
            result = await self._undo.undo_operations(wanted)
        folders = {op.id for op in ops if op.kind in _HIDDEN}
        undone = sum(1 for op_id in result.undone_ids if op_id not in folders)  # files only
        skipped = tuple((_name(path), t(why)) for path, why in result.skipped)
        log.info("The app's undo put back %d file(s), %d skipped", undone, len(skipped))
        return UndoOutcome(
            done=True, undone=undone, skipped=skipped, message=_message(undone, len(skipped))
        )


def _gone_videos(videos: Sequence[Operation]) -> set[int]:
    """The renames whose video is no longer where they put it. Blocking: run it in a thread."""
    return {op.id for op in videos if not fsops.exists(Path(op.dst or ""))}


def _message(undone: int, skipped: int) -> str:
    parts = []
    if undone:
        parts.append(tn(UNDID_ONE, UNDID_MANY, undone))
    if skipped:
        parts.append(tn(LEFT_ONE, LEFT_MANY, skipped))
    return " ".join(parts) or t(NOTHING_TO_UNDO)
