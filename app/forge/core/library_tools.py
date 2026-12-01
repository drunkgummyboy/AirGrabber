"""MediaForge's "Library ▾" without the window: Fix my library and Find duplicates, for the app
(the Server's routes; under `main.py --server` there is no queue page).

- `fix_library()`: the Series and Movies folders into the queue, every subfolder read, as the
  queue page's "🧰 Fix my library" (the app's queue then names them: app/forge/core/hand_queue.py).
- `find_duplicates()`: the episodes and films found twice in the library folders, read in a thread
  under FIND_TIMEOUT_S (a NAS asleep says so instead of holding the request). Each is listed by
  its label and its copies' file names, folders (names only) and sizes, never a full path; the
  copy kept is the biggest. The result is kept (`scan`) so a move names duplicates by their
  number in it, never by a path.
- `move_aside(scan, ids, place)`: the extra copies of those duplicates moved to the Duplicates
  folder beside their library folder (`ForgeServices.move_duplicates`: one run, History can undo
  it). When a library folder is a drive or share root (`needs_place`) the owner gives the folder
  they go to (this machine's path), never inside the library.
Logs give counts only.

The Server's routes (managers only): `POST /v1/forge/library/fix`, `GET
/v1/forge/library/duplicates` (409 `failed` with the message when not `found`) and
`POST /v1/forge/library/duplicates/move`.
"""

from __future__ import annotations

import asyncio
import logging
import secrets
from collections.abc import Sequence
from pathlib import Path
from typing import Protocol

from pydantic import BaseModel

from app.forge.core.adding import AddOutcome
from app.forge.core.duplicates import Copy, Duplicate
from app.i18n import N_, t, tn

log = logging.getLogger(__name__)

FIND_TIMEOUT_S = 120.0

NO_FOLDERS = N_("Choose your Series and Movies folders first.")
NONE_FOUND = N_("No duplicates: every episode and film is in your library once.")  # the PC's
TOO_SLOW = N_("Your library folders didn't answer in time. Try again.")
SCAN_GONE = N_("Look for duplicates again: the list has changed.")
PLACE_NEEDED = N_("Choose the folder the extra copies go to.")
MOVED_ONE = N_("✓ Moved {n} copy to Duplicates")  # the PC's words
MOVED_MORE = N_("✓ Moved {n} copies to Duplicates")
NOTHING_MOVED = N_("Nothing was moved.")


class CopyView(BaseModel, frozen=True):
    name: str  # the file's name
    folder: str  # the folder it is in (its name only)
    size: int  # bytes


class DuplicateView(BaseModel, frozen=True):
    id: int  # its number in this scan
    label: str  # "Show S01E02", "Dune (2021)"
    keep: CopyView
    extra: tuple[CopyView, ...]


class DuplicatesFound(BaseModel, frozen=True):
    found: bool  # False: the folders aren't chosen or didn't answer (`message` says)
    scan: str = ""  # names this list in `move_aside`
    needs_place: bool = False  # a library folder is a root: `move_aside` needs a `place`
    duplicates: tuple[DuplicateView, ...] = ()
    message: str = ""  # translated


class MovedAside(BaseModel, frozen=True):
    moved: int = 0
    problem: bool = False  # refused: nothing moved
    message: str = ""  # translated


class _Library(Protocol):
    """What it needs of ForgeServices."""

    def library_folders(self) -> list[Path]: ...

    async def find_duplicates(self) -> list[Duplicate]: ...

    def duplicates_need_a_place(self) -> bool: ...

    def duplicates_place_problem(self, place: Path) -> str | None: ...

    async def move_duplicates(
        self, duplicates: Sequence[Duplicate], place: Path | None = None
    ) -> int: ...


class _Adder(Protocol):
    async def add(
        self,
        paths: Sequence[str | Path],
        preset: str | None = None,
        *,
        recursive: bool | None = None,
    ) -> AddOutcome: ...


def _copy(copy: Copy) -> CopyView:
    return CopyView(name=copy.path.name, folder=copy.path.parent.name, size=copy.size)


class LibraryTools:
    def __init__(
        self, library: _Library, adder: _Adder, *, timeout_s: float = FIND_TIMEOUT_S
    ) -> None:
        self._library = library
        self._adder = adder
        self._timeout_s = timeout_s
        self._scan: tuple[str, list[Duplicate]] | None = None  # the last list found
        self._lock = asyncio.Lock()  # one scan or move at a time

    async def fix_library(self) -> AddOutcome:
        folders = self._library.library_folders()
        if not folders:
            return AddOutcome(problem=True, message=t(NO_FOLDERS))
        return await self._adder.add(folders, recursive=True)

    async def find_duplicates(self) -> DuplicatesFound:
        if not self._library.library_folders():
            return DuplicatesFound(found=False, message=t(NO_FOLDERS))
        async with self._lock:
            try:
                found = await asyncio.wait_for(self._library.find_duplicates(), self._timeout_s)
            except TimeoutError:
                log.warning("Looking for duplicates: the library folders didn't answer in time")
                return DuplicatesFound(found=False, message=t(TOO_SLOW))
            scan = secrets.token_hex(8)
            self._scan = (scan, found)
        return DuplicatesFound(
            found=True,
            scan=scan,
            needs_place=self._library.duplicates_need_a_place(),
            duplicates=tuple(
                DuplicateView(
                    id=number, label=d.label, keep=_copy(d.keep), extra=tuple(map(_copy, d.extra))
                )
                for number, d in enumerate(found)
            ),
            message="" if found else t(NONE_FOUND),
        )

    async def move_aside(
        self, scan: str, ids: Sequence[int] | None = None, place: str | None = None
    ) -> MovedAside:
        """The extra copies of these duplicates (None: all of the scan's) moved aside."""
        async with self._lock:
            if self._scan is None or self._scan[0] != scan:
                return MovedAside(problem=True, message=t(SCAN_GONE))
            found = self._scan[1]
            wanted = range(len(found)) if ids is None else sorted(set(ids))
            if any(not 0 <= number < len(found) for number in wanted):
                return MovedAside(problem=True, message=t(SCAN_GONE))
            chosen = [found[number] for number in wanted]
            where: Path | None = None
            if self._library.duplicates_need_a_place():
                if not place or not Path(place).is_absolute():
                    return MovedAside(problem=True, message=t(PLACE_NEEDED))
                where = Path(place)
                problem = self._library.duplicates_place_problem(where)
                if problem is not None:
                    return MovedAside(problem=True, message=t(problem))
            moved = await self._library.move_duplicates(chosen, where) if chosen else 0
            self._scan = None  # the library changed: look again before another move
        log.info("The app moved %d extra copies aside", moved)
        if not moved:
            return MovedAside(message=t(NOTHING_MOVED))
        return MovedAside(moved=moved, message=tn(MOVED_ONE, MOVED_MORE, moved))
