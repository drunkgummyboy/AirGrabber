"""CC ▾ without the window: subtitles asked for by hand from the app, on History's rows and on the
queue's done files (the Server's routes, managers only; under `main.py --server` there is no
queue page or History).

The same as the window's CC ▾ (app/forge/core/subtitle_desk.py): `offer()` is its menu ("Get
English subtitles" per language chosen in Settings › Subtitles, "Get all my languages" with two
or more; not shown without a key in this version or a language; greyed with the reason when
today's allowance is used up). `fetch_history` (History's video rows) and `fetch_queue` (files
added by hand that were renamed) start one request and answer at once: one try per video
(`ForgeSubtitles.fetch`), one video at a time, today's allowance used up or a problem ending it;
a saved subtitle is journaled in its video's run, so Undo takes it along. Each row's state is
`look(key)`, which the lists carry (`HistoryFile.cc`, `HandFile.cc`): "Looking for subtitles…"
while it runs, then what happened in plain words for OUTCOME_MS. A row whose request runs takes
no other. `subscribe` hears every change (the Server's notice, so the app reads its list again).

Keys: `op_key(op_id)` for a History row, `file_key_of(item_id)` for a queue file. Logs give
counts only, never a path, a file's name or a title.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable, Hashable, Sequence
from pathlib import Path
from typing import Protocol

from pydantic import BaseModel

from app.forge.core.parser import is_video
from app.forge.core.planner import identity_of
from app.forge.core.queue import ItemStatus, QueueItem
from app.forge.core.subtitle_desk import (
    GET_ALL_TEXT,
    GET_ONE_TEXT,
    LOOKING_TEXT,
    NO_VIDEO_TEXT,
    OUTCOME_MS,
    WORKING,
    RunPhase,
    SubtitleRuns,
    SubtitleSource,
    VideoTarget,
    fetch_run,
    language_name,
)
from app.forge.core.subtitles import combine_fetches, file_identity, quota_text
from app.forge.models.history import Operation, OpKind, OpState
from app.forge.models.moves import MoveRecord
from app.forge.models.subtitles import SubtitleFetch, SubtitleFetchOutcome
from app.i18n import N_, t

log = logging.getLogger(__name__)

NOT_OFFERED = N_("Subtitles can't be fetched in this version.")
NO_SUCH_LANGUAGE = N_("Choose one of your subtitle languages.")
NOTHING_TO_FETCH = N_("No renamed video here to get subtitles for.")

type RowKey = tuple[str, int]


def op_key(op_id: int) -> RowKey:
    """A History row's key."""
    return ("op", op_id)


def file_key_of(item_id: int) -> RowKey:
    """A queue file's key."""
    return ("file", item_id)


class CcState(BaseModel, frozen=True):
    """How a row's CC ▾ shows now: greyed with why (`tip`, "" while its request runs) or not,
    and what its request says (`note`, "" for nothing). Translated."""

    greyed: bool = False
    tip: str = ""
    note: str = ""


class CcChoice(BaseModel, frozen=True):
    label: str  # "Get English subtitles" (translated)
    languages: tuple[str, ...]  # what it asks for


class SubtitleOffer(BaseModel, frozen=True):
    shown: bool  # False: no CC ▾ at all (no key in this version, no language chosen)
    greyed: bool = False  # today's allowance is used up (`tip` says until when)
    tip: str = ""
    choices: tuple[CcChoice, ...] = ()


class CcStarted(BaseModel, frozen=True):
    started: bool
    message: str = ""  # translated, when not started


def has_video(op: Operation) -> bool:
    """A rename of a video that happened: its History row has CC ▾ (as the PC's)."""
    return (
        op.kind is OpKind.RENAME
        and op.state is OpState.DONE
        and bool(op.dst)
        and is_video(Path(op.dst or ""))
    )


class _History(Protocol):
    async def operations(self, run_id: int) -> list[Operation]: ...


class _Moves(Protocol):
    async def of_operation(self, op_id: int) -> MoveRecord | None: ...


class _Queue(Protocol):
    def get(self, item_id: int) -> QueueItem | None: ...


Listener = Callable[[], None]


class SubtitleRequests:
    def __init__(
        self,
        source: SubtitleSource,
        *,
        history: _History,
        moves: _Moves,
        queue: _Queue,
        warm_up: Callable[[], None] = lambda: None,
        outcome_s: float = OUTCOME_MS / 1000,
    ) -> None:
        """`warm_up`: the name reader's first parse (a History row's identity is read from its
        name)."""
        self._source = source
        self._history = history
        self._moves = moves
        self._queue = queue
        self._warm_up = warm_up
        self._outcome_s = outcome_s
        self._listeners: list[Listener] = []
        self.runs = SubtitleRuns(self._changed)
        self._tasks: set[asyncio.Task[None]] = set()

    # --- what the app shows ------------------------------------------------------------------

    def offer(self) -> SubtitleOffer:
        """CC ▾'s menu, as the PC's."""
        source = self._source
        if not source.available or not source.languages:
            return SubtitleOffer(shown=False)
        languages = tuple(source.languages)
        choices = [
            CcChoice(label=t(GET_ONE_TEXT, language=language_name(code)), languages=(code,))
            for code in languages
        ]
        if len(languages) > 1:
            choices.append(CcChoice(label=t(GET_ALL_TEXT), languages=languages))
        if source.used_up:
            return SubtitleOffer(
                shown=True,
                greyed=True,
                tip=quota_text(source.quota.reset_at),
                choices=tuple(choices),
            )
        return SubtitleOffer(shown=True, choices=tuple(choices))

    def look(self, key: Hashable, *, gone: bool = False) -> CcState | None:
        """How `key`'s CC ▾ shows; None when it doesn't. `gone`: its video is no longer there."""
        source = self._source
        if not source.available or not source.languages:
            return None
        run = self.runs.get(key)
        if run is not None and run.phase is RunPhase.WORKING:
            return CcState(greyed=True, note=t(LOOKING_TEXT))
        note = run.text if run is not None else ""
        if gone:
            return CcState(greyed=True, tip=t(NO_VIDEO_TEXT), note=note)
        if source.used_up:
            return CcState(greyed=True, tip=quota_text(source.quota.reset_at), note=note)
        return CcState(note=note)

    def subscribe(self, listener: Listener) -> Callable[[], None]:
        """Call `listener` whenever a row's state changes. Returns how to stop."""
        self._listeners.append(listener)

        def unsubscribe() -> None:
            if listener in self._listeners:
                self._listeners.remove(listener)

        return unsubscribe

    def _changed(self) -> None:
        for listener in list(self._listeners):
            try:
                listener()
            except Exception:
                log.exception("A subtitle listener failed")

    # --- requests ----------------------------------------------------------------------------

    async def fetch_history(
        self, run_id: int, op_ids: Sequence[int], languages: Sequence[str]
    ) -> CcStarted:
        """Subtitles for these video rows of a run (the PC's CC ▾ is one row's)."""
        wanted = set(op_ids)
        ops = [
            op
            for op in await self._history.operations(run_id)
            if op.id in wanted and has_video(op)
        ]
        refused = self._refusal(languages, ops)
        if refused is not None:
            return refused
        keys = [op_key(op.id) for op in ops]
        if any(self.runs.is_working(key) for key in keys):
            return CcStarted(started=False, message=t(LOOKING_TEXT))
        moves, warm_up = self._moves, self._warm_up

        async def targets() -> list[VideoTarget]:
            found = []
            for op in ops:
                record = await moves.of_operation(op.id)
                warm_up()
                path = Path(op.dst or "")
                original = Path(op.src).name if op.src else ""
                found.append(
                    VideoTarget(path, file_identity(path.name, record, original), op.run_id)
                )
            return found

        self._start(keys, targets, languages)
        return CcStarted(started=True)

    async def fetch_queue(self, ids: Sequence[int], languages: Sequence[str]) -> CcStarted:
        """Subtitles for these files of the queue that were renamed (a done band's CC ▾)."""
        items = [
            item
            for item in (self._queue.get(item_id) for item_id in dict.fromkeys(ids))
            if item is not None and item.status is ItemStatus.DONE
        ]
        refused = self._refusal(languages, items)
        if refused is not None:
            return refused
        keys = [file_key_of(item.id) for item in items]
        if any(self.runs.is_working(key) for key in keys):
            return CcStarted(started=False, message=t(LOOKING_TEXT))
        queue = self._queue

        async def targets() -> list[VideoTarget]:
            return [
                VideoTarget(item.path, identity_of(item.media), item.run_id)
                for item in items
                if queue.get(item.id) is item
            ]

        self._start(keys, targets, languages)
        return CcStarted(started=True)

    def _refusal(self, languages: Sequence[str], rows: Sequence[object]) -> CcStarted | None:
        source = self._source
        if not source.available or not source.languages:
            return CcStarted(started=False, message=t(NOT_OFFERED))
        if not languages or any(code not in source.languages for code in languages):
            return CcStarted(started=False, message=t(NO_SUCH_LANGUAGE))
        if not rows:
            return CcStarted(started=False, message=t(NOTHING_TO_FETCH))
        if source.used_up:
            return CcStarted(started=False, message=quota_text(source.quota.reset_at))
        return None

    def _start(
        self,
        keys: Sequence[RowKey],
        targets: Callable[[], Awaitable[Sequence[VideoTarget]]],
        languages: Sequence[str],
    ) -> None:
        for key in keys:
            self.runs.set(key, WORKING)
        task = asyncio.get_running_loop().create_task(
            self._run(keys, targets, tuple(dict.fromkeys(languages)))
        )
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    async def _run(
        self,
        keys: Sequence[RowKey],
        targets: Callable[[], Awaitable[Sequence[VideoTarget]]],
        languages: tuple[str, ...],
    ) -> None:
        results: list[SubtitleFetch] = []
        try:
            for target in await targets():
                found = await self._source.fetch(
                    target.video, target.identity, languages, run_id=target.run_id
                )
                results.append(found)
                if found.outcome in (SubtitleFetchOutcome.QUOTA, SubtitleFetchOutcome.PROBLEM):
                    break
        except asyncio.CancelledError:
            for key in keys:
                self.runs.set(key, None)
            raise
        except Exception:
            log.exception("Subtitles from the app failed")
            results.append(SubtitleFetch(outcome=SubtitleFetchOutcome.PROBLEM))
        result = (
            combine_fetches(results)
            if results
            else SubtitleFetch(outcome=SubtitleFetchOutcome.NO_VIDEO)
        )
        state = fetch_run(result)
        log.info("Subtitles from the app: %d video(s) tried", len(results))
        runs = self.runs
        for key in keys:
            runs.set(key, state)
        loop = asyncio.get_running_loop()
        for key in keys:
            loop.call_later(self._outcome_s, runs.expire, key, state)

    async def aclose(self) -> None:
        """Stop the requests still running (the server is stopping)."""
        tasks = list(self._tasks)
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
