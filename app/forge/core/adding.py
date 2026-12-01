"""Files and folders added to MediaForge's queue without the window: the Server's
`POST /v1/forge/add` (the Explorer menu's hand-over and the desktop app's drops, stage 4).

`QueueAdder.add(paths, preset)` queues them as the queue page's + buttons and drops do (a folder
read with its subfolders when Settings say so), for a preset when one is named: kept for those
files in `presets` (the queue page keeps it in its bands; without a window this is where it
lives until they are renamed). A request doesn't rename: the app shows the queue. Paths are this
machine's (mapping a client PC's paths is the Server's), absolute; a relative one is refused.
A folder that doesn't answer within READ_TIMEOUT_S (a NAS asleep) adds nothing and says so.
Logs give counts only, never a path or a file's name.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Protocol

from pydantic import BaseModel

from app.forge.core.queue import QueueItem
from app.forge.models.preset import Preset
from app.forge.models.settings import ForgeSettings
from app.i18n import N_, t, tn

log = logging.getLogger(__name__)

READ_TIMEOUT_S = 30.0

ADDED_ONE = N_("Added {n} file to the queue")  # the queue page's words
ADDED_MANY = N_("Added {n} files to the queue")
NOTHING_NEW = N_("No new videos there: nothing was added.")
NO_SUCH_PRESET = N_("That preset isn't there any more. Choose another.")
NOT_A_PATH = N_("Only full folder or file paths can be added.")
TOO_SLOW = N_("Those folders didn't answer in time, so nothing was added. Try again.")


class AddOutcome(BaseModel, frozen=True):
    added: int = 0
    ids: tuple[int, ...] = ()  # the queue ids of the files that are new
    problem: bool = False  # refused or not read: nothing added
    message: str = ""  # translated


class _Queue(Protocol):
    @property
    def items(self) -> list[QueueItem]: ...

    async def add_paths(self, paths: Sequence[Path], recursive: bool) -> int: ...


class _Presets(Protocol):
    async def list(self) -> list[Preset]: ...


class QueueAdder:
    def __init__(
        self,
        queue: _Queue,
        presets: _Presets,
        settings: Callable[[], ForgeSettings],
        *,
        timeout_s: float = READ_TIMEOUT_S,
    ) -> None:
        self._queue = queue
        self._presets = presets
        self._settings = settings
        self._timeout_s = timeout_s
        # The preset an add named, per queue id (the files it added); forgotten as they leave.
        self.presets: dict[int, str] = {}

    def preset_for(self, item_id: int) -> str | None:
        return self.presets.get(item_id)

    async def add(
        self,
        paths: Sequence[str | Path],
        preset: str | None = None,
        *,
        recursive: bool | None = None,
    ) -> AddOutcome:
        """`recursive`: read the subfolders (None: as Settings' "Scan subfolders" says)."""
        wanted = [Path(path) for path in paths]
        if not wanted or any(not path.is_absolute() for path in wanted):
            return AddOutcome(problem=True, message=t(NOT_A_PATH))
        if preset is not None and preset not in {p.name for p in await self._presets.list()}:
            return AddOutcome(problem=True, message=t(NO_SUCH_PRESET))
        before = {item.id for item in self._queue.items}
        if recursive is None:
            recursive = self._settings().scan_subfolders
        try:
            await asyncio.wait_for(self._queue.add_paths(wanted, recursive), self._timeout_s)
        except TimeoutError:
            log.warning("Adding %d path(s) to the queue: no answer in time", len(wanted))
            return AddOutcome(problem=True, message=t(TOO_SLOW))
        present = {item.id for item in self._queue.items}
        for gone in [item_id for item_id in self.presets if item_id not in present]:
            del self.presets[gone]
        ids = tuple(item.id for item in self._queue.items if item.id not in before)
        if preset is not None:
            self.presets.update(dict.fromkeys(ids, preset))
        log.info("Added %d file(s) to the queue from %d path(s)", len(ids), len(wanted))
        if not ids:
            return AddOutcome(message=t(NOTHING_NEW))
        return AddOutcome(added=len(ids), ids=ids, message=tn(ADDED_ONE, ADDED_MANY, len(ids)))
