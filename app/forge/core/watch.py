"""Watched download folders: which videos are there, and which have really finished downloading.

A file counts as finished only when it looked the same (size and time) at two looks in a row,
nothing has written to it for QUIET_S, and it can be opened with nobody else holding it. Change
notifications are not used: over SMB (the NAS) Windows misses them, so a look every few minutes is
the base; right after a start the second look comes soon (SECOND_LOOK_S), so what finished while
AirGrabber was closed doesn't wait a whole interval. Temporary download names, samples and the NAS's own folders are never candidates, nor
what the owner ignored (`candidates(root, ignored)`: app/forge/core/ignored.py's IgnoreList).
A file that looked the same as at the last look (it stopped growing) but hasn't been quiet for
QUIET_S yet is settling (`Watcher.settling`: how many, and when the first is quiet). A file still
changing isn't (qBittorrent writes under the final name: a 4-hour download would read "ready in
about 10 min" for hours), nor one that is quiet but held open or not filled in: nobody knows
when it lets go.
"""

from __future__ import annotations

import ctypes
import errno
import os
import re
import sys
import time
from collections.abc import Callable, Iterable, Sequence
from pathlib import Path
from typing import NamedTuple, Protocol

from app.forge.core import fsops
from app.forge.core.parser import is_video

LOOK_INTERVAL_S = 300  # a look every 5 minutes
SECOND_LOOK_S = 30  # after the first look of a start: nothing is remembered from before it
QUIET_S = 600  # untouched for 10 minutes
# µTorrent's .!ut, qBittorrent's .!qb, the rest browsers' and other downloaders'.
TEMP_SUFFIXES = (
    ".part", ".!qb", ".!ut", ".crdownload", ".tmp", ".partial", ".download", ".aria2"
)
SKIP_FOLDERS = frozenset({"@eadir", "#recycle", "#snapshot", "$recycle.bin", "deleted"})  # "Deleted": app/forge/core/deleted.py
# "sample" as a word of its own: "-sample", ".Sample.", "_sample" (not "Samples.Of.Life").
_SAMPLE = re.compile(r"(?<![a-z0-9])sample(?![a-z0-9])", re.IGNORECASE)
# Extras that come with a release: never the movie or the episode itself.
_SEP = r"[\s._-]+"
_EXTRA_PHRASE = re.compile(
    rf"(?<![a-z0-9])(featurettes?|behind{_SEP}the{_SEP}scenes|deleted{_SEP}scenes|making{_SEP}of)"
    r"(?![a-z0-9])",
    re.IGNORECASE,
)
_TRAILER = re.compile(r"(?<![a-z0-9])trailers?(?![a-z0-9])", re.IGNORECASE)
EXTRA_FOLDERS = frozenset(
    {"extras", "featurettes", "behind the scenes", "deleted scenes", "trailers", "interviews"}
)
SAMPLE_BYTES = 64 * 1024  # each spot read to tell a written file from a pre-allocated one

_GENERIC_READ = 0x80000000
_OPEN_EXISTING = 3
_INVALID_HANDLE = ctypes.c_void_p(-1).value


def is_sample(path: Path) -> bool:
    return _SAMPLE.search(path.stem) is not None


def is_extra(path: Path) -> bool:
    """A trailer, featurette or deleted scene; "Trailer.Park.Boys" (a title) is not."""
    stem = path.stem
    if _EXTRA_PHRASE.search(stem):
        return True
    trailer = _TRAILER.search(stem)
    return trailer is not None and trailer.start() > 0


def _skip_folder(name: str) -> bool:
    low = name.lower()
    return low in SKIP_FOLDERS or low in EXTRA_FOLDERS or name.startswith(".")


def _in_progress(name: str) -> bool:
    return name.lower().endswith(TEMP_SUFFIXES)


class Ignored(Protocol):
    """What the owner ignored (app/forge/core/ignored.py's IgnoreList)."""

    def ignored(self, path: Path | str) -> bool: ...

    def folder_ignored(self, folder: Path | str) -> bool: ...


def candidates(
    root: Path, ignored: Ignored | None = None, prune: Iterable[Path] = ()
) -> list[Path]:
    """The videos under `root` that may be downloads (blocking: run it in a thread), without
    the files and folders in `ignored`, and without walking into the folders `prune` (where
    files are moved to: never taken, so a sorted collection costs a look nothing).

    Raises OSError when `root` itself can't be read (not there, the NAS is off).
    """
    with os.scandir(fsops.long_path(root)):
        pass
    pruned = {os.path.normcase(str(folder)).rstrip("\\/") for folder in prune}
    found: list[Path] = []
    for folder, dirs, names in os.walk(fsops.long_path(root)):
        dirs[:] = [d for d in dirs if not _skip_folder(d)]
        if ignored or pruned:
            here = fsops.short_path(folder)
            if pruned:
                dirs[:] = [d for d in dirs if os.path.normcase(str(here / d)) not in pruned]
            if ignored:
                dirs[:] = [d for d in dirs if not ignored.folder_ignored(here / d)]
        if any(_in_progress(n) for n in names):
            continue  # part of this release is still coming in: none of it is finished yet
        lower = {n.lower() for n in names}
        for name in names:
            path = Path(name)
            if name.startswith(("~", ".")) or not is_video(path) or is_sample(path):
                continue
            if is_extra(path):
                continue
            if any(f"{name}{suffix}".lower() in lower for suffix in TEMP_SUFFIXES):
                continue  # the downloader keeps a marker beside a file it is still writing
            file = fsops.short_path(os.path.join(folder, name))
            if ignored and ignored.ignored(file):
                continue
            found.append(file)
    return sorted(found, key=lambda p: str(p).casefold())


def exclusive_open(path: Path) -> bool:
    """Whether `path` can be opened with nobody else reading or writing it."""
    if sys.platform == "win32":
        return _windows_exclusive_open(path)
    import fcntl  # Linux (the Docker image)

    return posix_exclusive_open(path, fcntl)


class _Fcntl(Protocol):
    """What posix_exclusive_open uses of `fcntl` (Linux only; tests pass a fake)."""

    F_SETLEASE: int
    F_WRLCK: int
    F_UNLCK: int

    def fcntl(self, fd: int, cmd: int, arg: int, /) -> int: ...


def posix_exclusive_open(path: Path, fcntl: _Fcntl) -> bool:
    """Linux has no share modes: a write lease is refused (EAGAIN) while anybody else has the
    file open. Where no lease can be had (not the file's owner, or a folder from the network
    that has none) the watcher's other signs decide: the same size and time twice, quiet for
    QUIET_S."""
    try:
        fd = os.open(path, os.O_RDONLY)
    except OSError:
        return False
    try:
        try:
            fcntl.fcntl(fd, fcntl.F_SETLEASE, fcntl.F_WRLCK)
        except OSError as exc:
            return exc.errno not in (errno.EAGAIN, errno.EBUSY)
        fcntl.fcntl(fd, fcntl.F_SETLEASE, fcntl.F_UNLCK)
        return True
    finally:
        os.close(fd)


def _windows_exclusive_open(path: Path) -> bool:
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    create = kernel32.CreateFileW
    create.restype = ctypes.c_void_p
    handle = create(fsops.long_path(path), _GENERIC_READ, 0, None, _OPEN_EXISTING, 0, None)
    if handle is None or handle == _INVALID_HANDLE:
        return False
    kernel32.CloseHandle(ctypes.c_void_p(handle))
    return True


def looks_filled(path: Path) -> bool:
    """False when a spot of the file is still all zeros: a downloader reserved the space but the
    data hasn't arrived (a stalled torrent can sit full size and untouched for hours)."""
    try:
        with open(fsops.long_path(path), "rb") as f:
            size = os.fstat(f.fileno()).st_size
            spots = {0, size // 4, size // 2, 3 * size // 4, max(0, size - SAMPLE_BYTES)}
            for spot in sorted(spots):
                f.seek(spot)
                chunk = f.read(SAMPLE_BYTES)
                if chunk and not chunk.strip(b"\0"):
                    return False
    except OSError:
        return False
    return True


class Settling(NamedTuple):
    """Downloads seen but not quiet yet: how many, and when (`time.time()`) the first of them
    should be ready (None with none)."""

    files: int = 0
    ready_at: float | None = None


def all_settling(parts: Iterable[Settling]) -> Settling:
    """Several folders' settling files as one: how many together, the earliest time."""
    files, times = 0, []
    for part in parts:
        files += part.files
        if part.ready_at is not None:
            times.append(part.ready_at)
    return Settling(files, min(times) if times else None)


class Watcher:
    """Remembers what each file looked like at the last look.

    `finished` stats, opens and reads files (over SMB: slow), so the renamer runs it in a worker
    thread (app/forge/core/auto.py), one Watcher per watched folder. Nothing here is locked: its
    state must be touched by one thread at a time. That holds because looks never overlap, and a
    folder whose check outran the time limit is skipped until that thread has ended."""

    def __init__(
        self,
        *,
        now: Callable[[], float] = time.time,
        stat: Callable[[Path], tuple[int, int]] = fsops.stamp,
        can_open: Callable[[Path], bool] = exclusive_open,
        filled: Callable[[Path], bool] = looks_filled,
    ) -> None:
        self._now = now
        self._stat = stat
        self._can_open = can_open
        self._filled = filled
        self._seen: dict[str, tuple[int, int]] = {}
        self._filled_at: dict[str, tuple[int, int]] = {}  # read once per version of a file
        self.settling = Settling()  # what the last `finished` left settling

    def finished(self, files: Sequence[Path]) -> list[Path]:
        """The files among this look's `files` that have finished downloading (and `settling`
        set to those that are on their way)."""
        now = self._now()
        seen: dict[str, tuple[int, int]] = {}
        done: list[Path] = []
        ready: list[float] = []  # when each settling file should be ready
        for file in files:
            key = os.path.normcase(str(file))
            try:
                stamp = self._stat(file)
            except OSError:
                continue  # gone between listing and now: forgotten
            seen[key] = stamp
            if self._seen.get(key) != stamp:
                continue  # new, or still changing: not settling yet
            quiet_at = stamp[1] / 1_000_000_000 + QUIET_S
            if now < quiet_at:
                ready.append(quiet_at)  # stopped growing: quiet from then on
            elif self._can_open(file) and self._is_filled(key, file, stamp):
                done.append(file)
        self._seen = seen
        self._filled_at = {k: v for k, v in self._filled_at.items() if k in seen}
        self.settling = Settling(len(ready), min(ready) if ready else None)
        return done

    def _is_filled(self, key: str, file: Path, stamp: tuple[int, int]) -> bool:
        if self._filled_at.get(key) == stamp:
            return True
        if not self._filled(file):
            return False
        self._filled_at[key] = stamp
        return True
