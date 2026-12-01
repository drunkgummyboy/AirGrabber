""""Leave it alone ▾" (and "Keep the one I have ▾") without the window: Sorting leaves files, or
the download's whole folder, alone from then on, for the app (the Server's routes, managers only;
under `main.py --server` there is no queue page).

As the PC's band menu (app/forge/ui/queue_view.py's `ignore_choices`): "Leave this file alone"
(or "Leave these {n} files alone") and, when they all sit in one folder right under a watched
folder (their own watched folder, else one the rules watch), "Leave this whole folder alone"
(`folder_for`). Files are named by their queue id and `file_key` together, any file of the queue
not finished: a watched download waiting (app/forge/core/owner_waits.py) or a file added by hand
(app/forge/core/hand_queue.py). They are put in the ignore list (`IgnoreService`, listed in
Settings › Sorting) and their rows leave the queue; with the folder, every row under it. Nothing
while a run renames files (`run_lock`). Logs give counts only.

The Server's routes: `POST /v1/forge/queue/leave-alone/choices`, `POST
/v1/forge/queue/leave-alone` (`{files: [[id, key]], folder: bool}`).
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Protocol

from pydantic import BaseModel

from app.forge.core.ignored import IgnoreList, top_folder
from app.forge.core.library import inside
from app.forge.core.owner_waits import file_key
from app.forge.core.queue import ItemStatus, QueueItem
from app.forge.models.ignored import IgnoredPath
from app.i18n import N_, t, tn

log = logging.getLogger(__name__)

LEAVE_FILE = N_("Leave this file alone")
LEAVE_FILES = N_("Leave these {n} files alone")
IGNORE_FOLDER = N_("Leave this whole folder alone")
LEFT_ONE = N_("MediaForge leaves {n} file alone from now on.")
LEFT_MANY = N_("MediaForge leaves {n} files alone from now on.")
LEFT_FOLDER = N_("MediaForge leaves the folder {name} alone from now on.")
NOT_THERE = N_("Already sorted, or AirGrabber restarted.")
NO_FOLDER = N_("These files aren't in one folder of a watched folder.")
RUNNING = N_("Wait until the renaming is done.")

_FINISHED = (ItemStatus.DONE, ItemStatus.SKIPPED)

type FilePair = tuple[int, str]  # a queue id and its `file_key`


class LeaveChoices(BaseModel, frozen=True):
    found: bool  # False: none of the files is there any more (`message` says), or a run goes
    files_label: str = ""  # "Leave this file alone" / "Leave these 3 files alone"
    folder: str = ""  # the folder's name, when the whole folder can be left alone
    folder_label: str = ""  # "Leave this whole folder alone", when it can
    message: str = ""  # translated, when not found


class LeftAlone(BaseModel, frozen=True):
    left: int = 0  # rows that left the queue
    problem: bool = False  # refused: nothing changed
    message: str = ""  # translated


def _same(a: Path, b: Path) -> bool:
    return str(a).casefold() == str(b).casefold()


def folder_for(items: Sequence[QueueItem], roots: Sequence[Path]) -> Path | None:
    """The one folder right under a watched folder that holds all of `items`, or None (a file
    directly in the watched folder, a file from elsewhere, files from two folders). A file
    without its own watched folder is placed by the folders the rules watch (`roots`)."""
    found: Path | None = None
    for item in items:
        root = item.watched or next((r for r in roots if inside(item.path, r)), None)
        folder = top_folder(item.path, root) if root is not None else None
        if folder is None or (found is not None and not _same(found, folder)):
            return None
        found = found or folder
    return found


class _Queue(Protocol):
    @property
    def items(self) -> list[QueueItem]: ...

    def get(self, item_id: int) -> QueueItem | None: ...

    def remove_many(self, item_ids: Sequence[int]) -> int: ...


class _Ignored(Protocol):
    async def ignore(self, path: Path, *, folder: bool) -> IgnoredPath: ...

    def snapshot(self) -> IgnoreList: ...


class LeaveAlone:
    def __init__(
        self,
        queue: _Queue,
        ignored: _Ignored,
        *,
        watched: Callable[[], Sequence[str]],
        run_lock: asyncio.Lock,
    ) -> None:
        """`watched`: the folders the rules watch now (`RuleService.watched_folders`)."""
        self._queue = queue
        self._ignored = ignored
        self._watched = watched
        self._run_lock = run_lock

    def _items(self, files: Sequence[FilePair]) -> list[QueueItem]:
        """The files still queued and not finished, each where its key says."""
        found: list[QueueItem] = []
        for item_id, key in dict.fromkeys((int(i), str(k)) for i, k in files):
            item = self._queue.get(item_id)
            if item is not None and item.status not in _FINISHED and file_key(item.path) == key:
                found.append(item)
        return found

    def _folder(self, items: Sequence[QueueItem]) -> Path | None:
        return folder_for(items, [Path(folder) for folder in self._watched()])

    def choices(self, files: Sequence[FilePair]) -> LeaveChoices:
        """The menu for these files: them, and their folder when it can go as a whole."""
        if self._run_lock.locked():
            return LeaveChoices(found=False, message=t(RUNNING))
        items = self._items(files)
        if not items:
            return LeaveChoices(found=False, message=t(NOT_THERE))
        folder = self._folder(items)
        return LeaveChoices(
            found=True,
            files_label=tn(LEAVE_FILE, LEAVE_FILES, len(items)),
            folder=folder.name if folder is not None else "",
            folder_label=t(IGNORE_FOLDER) if folder is not None else "",
        )

    async def leave_files(self, files: Sequence[FilePair]) -> LeftAlone:
        """Sorting leaves these files alone; their rows leave the queue."""
        if self._run_lock.locked():
            return LeftAlone(problem=True, message=t(RUNNING))
        items = self._items(files)
        if not items:
            return LeftAlone(problem=True, message=t(NOT_THERE))
        for item in items:
            await self._ignored.ignore(item.path, folder=False)
        left = self._queue.remove_many([item.id for item in items])
        log.info("The app left %d file(s) alone", len(items))
        return LeftAlone(left=left, message=tn(LEFT_ONE, LEFT_MANY, len(items)))

    async def leave_folder(self, files: Sequence[FilePair]) -> LeftAlone:
        """Sorting leaves these files' folder (right under a watched folder) and all under it
        alone; every row under it leaves the queue."""
        if self._run_lock.locked():
            return LeftAlone(problem=True, message=t(RUNNING))
        items = self._items(files)
        if not items:
            return LeftAlone(problem=True, message=t(NOT_THERE))
        folder = self._folder(items)
        if folder is None:
            return LeftAlone(problem=True, message=t(NO_FOLDER))
        await self._ignored.ignore(folder, folder=True)
        snapshot = self._ignored.snapshot()
        queue = self._queue
        left = queue.remove_many(
            [i.id for i in queue.items if i.status not in _FINISHED and snapshot.ignored(i.path)]
        )
        log.info("The app left a folder alone (%d row(s) left the queue)", left)
        return LeftAlone(left=left, message=t(LEFT_FOLDER, name=folder.name))
