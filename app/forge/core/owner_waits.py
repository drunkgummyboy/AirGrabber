"""The watched downloads that wait for the owner, and the owner's "Move now" without a window.

On the PC the queue's band shows them with a Forge this button: a download whose rule is Manual,
taken as Manual once (a fresh rule's or an un-pause's first look, `QueueItem.manual`), whose rule
was changed since it took the file, or whose match MediaForge isn't sure enough of to move it
alone (`decide`). Under `main.py --server` (and in the Docker image) there is no band: the app
lists them (`waiting_files`: `GET /v1/forge`'s `ready`) and moves them (`OwnerWaits.move_now`:
`POST /v1/forge/move`), through the Server's routes (app/services/phone/, managers only).

Only files that can go are listed: a rule takes them, its preset is there and its destination is
chosen (`rules.route_problem`); the rest wait on the PC with their reason, as before. A file is
known by its queue id and `file_key` together (the queue lives in memory: after a restart an id
can mean another file). The queue's Forge this / Forge (`forge_now`, `POST /v1/forge/queue/forge`) reaches
them too, by queue id. A move is the owner's own Rename (`RunSource.APP`), kept in History and
undone there; a taken name holds the file instead of making a numbered copy (no preview shows it).
Logs give counts only, never a file's name or path.
"""

from __future__ import annotations

import hashlib
import logging
import os
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Literal, Protocol

from pydantic import BaseModel

from app.forge.core.auto import decide
from app.forge.core.formatter import name_file
from app.forge.core.queue import ItemStatus, QueueItem
from app.forge.core.rules import Route, route_for_item
from app.forge.models.history import RunSource
from app.forge.models.media import MediaKind
from app.forge.models.preset import Preset, with_options
from app.forge.models.rules import Rule
from app.forge.models.settings import ForgeSettings
from app.i18n import N_, t, tn

log = logging.getLogger(__name__)

type Why = Literal["manual", "changed", "unsure"]

MOVED_ONE = N_("Moved {n} file.")
MOVED_MANY = N_("Moved {n} files.")
HELD_ONE = N_("{n} file waits: its name is taken there already. Sort it out on the PC.")
HELD_MANY = N_("{n} files wait: their names are taken there already. Sort them out on the PC.")
FAILED_ONE = N_("{n} file couldn't be moved. The log has the details.")
FAILED_MANY = N_("{n} files couldn't be moved. The log has the details.")
GONE = N_("Already sorted, or AirGrabber restarted.")
STILL_ONE = N_("{n} file still waits. The PC says why.")
STILL_MANY = N_("{n} files still wait. The PC says why.")


def file_key(path: Path) -> str:
    """Which file this is, the way Windows compares paths, without saying where it is (the
    phone's `path_key`: the same hash, so either can be sent back)."""
    key = os.path.normcase(os.path.abspath(path))
    return hashlib.sha256(os.fsencode(key)).hexdigest()[:32]


class WaitingFile(BaseModel, frozen=True):
    """One watched download that waits for the owner, as the app shows it: where it goes is told
    by folder names only (`folders`: the library folder's own name when it moves there, then the
    folders its name makes), never a full path."""

    id: int
    key: str  # `file_key`
    file_name: str
    title: str  # "Heat (1995)", "The Boys (2019)"
    kind: MediaKind
    why: Why
    rule_id: int | None
    rule_name: str  # the rule's own name; "" when it has none (the PC makes one from its choices)
    moves: bool  # False: sorted inside its watched folder (a Stays rule)
    folders: tuple[str, ...]
    new_name: str


class MoveOutcome(BaseModel, frozen=True):
    moved: int = 0
    held: int = 0  # its name taken where it goes: it waits on the PC
    failed: int = 0
    gone: int = 0  # not waiting any more (sorted meanwhile, or another file after a restart)
    message: str = ""  # translated


def _folder_name(folder: Path) -> str:
    """A folder as the PC's band names it: its own name, a share root's share, else as written."""
    if folder.name:
        return folder.name
    share = folder.drive.replace("\\", "/").rstrip("/")
    if share.startswith("//"):
        return share.rsplit("/", 1)[-1]
    return str(folder)


def _why(item: QueueItem, route: Route) -> Why | None:
    """Why it waits for the owner (the band's reasons); None: it goes by itself at the next look."""
    if item.rule_changed:
        return "changed"
    if item.manual or route.rule.mode == "manual":
        return "manual"
    if not decide(item).sure:
        return "unsure"
    return None


def waiting_file(
    item: QueueItem, rules: Sequence[Rule], settings: ForgeSettings, presets: Sequence[Preset]
) -> WaitingFile | None:
    """`item` as the app lists it; None when it isn't a watched download waiting for the owner
    that can go (not ready, no rule, its preset gone, its destination not chosen)."""
    if item.watched is None or item.status is not ItemStatus.READY:
        return None
    route = route_for_item(item, rules, settings, presets)
    if route is None or route.preset is None or route.root is None:
        return None
    why = _why(item, route)
    if why is None:
        return None
    name = name_file(with_options(route.preset.format, route.options), item.media, item.path.suffix)
    library = (_folder_name(route.root),) if route.moves else ()
    return WaitingFile(
        id=item.id,
        key=file_key(item.path),
        file_name=item.path.name,
        title=item.media.ny,
        kind=item.media.kind,
        why=why,
        rule_id=route.rule.id,
        rule_name=route.rule.name.strip(),
        moves=route.moves,
        folders=(*library, *name.parts[:-1]),
        new_name=name.parts[-1],
    )


def waiting_files(
    items: Sequence[QueueItem],
    rules: Sequence[Rule],
    settings: ForgeSettings,
    presets: Sequence[Preset],
) -> list[WaitingFile]:
    """The watched downloads waiting for the owner, in the queue's order."""
    found = (waiting_file(item, rules, settings, presets) for item in items)
    return [entry for entry in found if entry is not None]


# What a band's Forge this takes besides a ready download: one held, or one that failed.
_FORGEABLE = frozenset({ItemStatus.READY, ItemStatus.HELD, ItemStatus.ERROR})


class _Queue(Protocol):
    @property
    def items(self) -> list[QueueItem]: ...

    def get(self, item_id: int) -> QueueItem | None: ...


class _Renamer(Protocol):
    async def rename(
        self, ids: Sequence[int], *, source: RunSource, hold_taken: bool = False
    ) -> _RunResult: ...


class _RunResult(Protocol):
    @property
    def renamed(self) -> int: ...

    @property
    def failed(self) -> int: ...


class _Presets(Protocol):
    async def list(self) -> list[Preset]: ...


class OwnerWaits:
    """`waiting` and `move_now` on Forge's own queue, renamer, rules and presets."""

    def __init__(
        self,
        queue: _Queue,
        renamer: _Renamer,
        presets: _Presets,
        rules: Callable[[], Sequence[Rule]],
        settings: Callable[[], ForgeSettings],
    ) -> None:
        self._queue = queue
        self._renamer = renamer
        self._presets = presets
        self._rules = rules
        self._settings = settings

    async def waiting(self) -> list[WaitingFile]:
        """The watched downloads waiting for the owner now."""
        presets = await self._presets.list()
        return waiting_files(self._queue.items, self._rules(), self._settings(), presets)

    async def move_now(self, wanted: Sequence[tuple[int, str]]) -> MoveOutcome:
        """Move these (queue id, `file_key`) where their rules send them, as the PC's Forge this:
        the owner's Rename, a taken name held. One not waiting any more is counted as `gone`."""
        now = {entry.id: entry for entry in await self.waiting()}
        ids = list(dict.fromkeys(i for i, key in wanted if i in now and now[i].key == key))
        gone = len(set(wanted)) - len(ids)
        if not ids:
            return MoveOutcome(gone=gone, message=t(GONE) if gone else "")
        return await self._move(ids, gone=gone)

    async def forge_now(self, ids: Sequence[int] | None) -> MoveOutcome:
        """The queue's Forge this (`ids`: a band's files) and Forge (None: every download that
        waits for the owner) on watched downloads, for `POST /v1/forge/queue/forge`: as the PC's
        window does, the owner's Rename where each one's rule sends it, a taken name held. Named
        ones may also be held ones (tried again) or failed ones; a match still to choose goes by
        its own routes, a file added by hand by the hand queue's: both are left out here."""
        if ids is None:
            wanted = [entry.id for entry in await self.waiting()]
        else:
            wanted = []
            for item_id in dict.fromkeys(ids):
                item = self._queue.get(item_id)
                if item is not None and item.watched is not None and item.status in _FORGEABLE:
                    wanted.append(item_id)
        if not wanted:
            return MoveOutcome()
        return await self._move(wanted, gone=0, still=True)

    async def _move(self, ids: Sequence[int], *, gone: int, still: bool = False) -> MoveOutcome:
        result = await self._renamer.rename(ids, source=RunSource.APP, hold_taken=True)
        held = 0
        for item_id in ids:
            item = self._queue.get(item_id)
            if item is not None and item.status is ItemStatus.HELD:
                held += 1
        log.info(
            "Moved %d of %d waiting file(s) for the app (%d held, %d failed, %d gone)",
            result.renamed,
            len(ids),
            held,
            result.failed,
            gone,
        )
        return MoveOutcome(
            moved=result.renamed,
            held=held,
            failed=result.failed,
            gone=gone,
            message=_message(result.renamed, held, result.failed, still=still),
        )


def _message(moved: int, held: int, failed: int, *, still: bool = False) -> str:
    parts = []
    if moved:
        parts.append(tn(MOVED_ONE, MOVED_MANY, moved))
    if held:  # `still`: a file held for its route, not only for a taken name
        parts.append(tn(STILL_ONE, STILL_MANY, held) if still else tn(HELD_ONE, HELD_MANY, held))
    if failed:
        parts.append(tn(FAILED_ONE, FAILED_MANY, failed))
    return " ".join(parts) or t(GONE)
