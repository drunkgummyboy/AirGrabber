"""What the first-start conversation can find on this PC (contract part 39, `GET /v1/setup/found`):
Plex Media Server on this PC and likely media folders, read-only.

Nothing here writes, moves or deletes; each drive is read in its own thread under a time limit, so a
network share that sleeps is `reachable: false` and never holds the request. Names only: no path,
folder name or count is ever logged (the answers carry them, for the manager who asked).
"""

from __future__ import annotations

import asyncio
import os
import re
import sys
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

FolderKind = Literal["series", "films", "downloads", "unknown"]
Location = Literal["local", "share", "mapped"]

ROOT_TIMEOUT_S = 4.0  # one drive's two levels; a share that is asleep is `reachable: false`
LEVEL_ONE_MAX = 400  # folders looked into at the first level, at most, per drive
LEVEL_TWO_MAX = 60  # first-level folders whose own folders are read, per drive
COUNT_CAP = 200  # `count_hint` stops here (200 means "200 or more")
FOUND_MAX = 40  # folders answered at most

_NAMES: dict[FolderKind, frozenset[str]] = {
    "series": frozenset(
        {"series", "serie", "tv", "tv shows", "tvshows", "tv series", "tv-series", "shows", "tv-shows"}
    ),
    "films": frozenset({"films", "film", "movies", "movie", "films en series"}),
    "downloads": frozenset({"downloads", "download", "torrents", "incoming", "complete"}),
    "unknown": frozenset({"media", "video", "videos", "videos en films", "plex"}),
}
# Never looked into: Windows' own folders and what the system keeps on a drive.
_SKIP = frozenset(
    {
        "windows",
        "program files",
        "program files (x86)",
        "programdata",
        "users",
        "$recycle.bin",
        "system volume information",
        "recovery",
        "appdata",
        "node_modules",
        "perflogs",
        "config.msi",
        "msocache",
        "boot",
        "intel",
        "amd",
        "nvidia",
        "drivers",
    }
)
_POSIX_ROOTS = ("/media", "/data", "/mnt", "/downloads", "/tv", "/series", "/movies", "/films", "/shows")


@dataclass(frozen=True)
class FoundFolder:
    path: str
    kind: FolderKind
    count_hint: int | None
    location: Location
    reachable: bool

    def body(self) -> dict[str, object]:
        return {
            "path": self.path,
            "kind": self.kind,
            "count_hint": self.count_hint,
            "location": self.location,
            "reachable": self.reachable,
        }


def kind_of(name: str) -> FolderKind | None:
    """What a folder's name says it holds (None: nothing)."""
    folded = name.strip().casefold()
    for kind, names in _NAMES.items():
        if folded in names:
            return kind
    return None


def _folders(path: str, limit: int) -> list[str]:
    """The folders directly in `path` (names, hidden and system ones left out); [] when unreadable."""
    try:
        with os.scandir(path) as entries:
            names = [
                entry.name
                for entry in entries
                if not entry.name.startswith((".", "$")) and entry.is_dir(follow_symlinks=True)
            ]
    except OSError:
        return []
    return sorted(names, key=str.casefold)[:limit]


def count_hint(path: str) -> int | None:
    """How many things are directly in a folder, up to COUNT_CAP; None when unreadable."""
    try:
        total = 0
        with os.scandir(path) as entries:
            for _ in entries:
                total += 1
                if total >= COUNT_CAP:
                    break
        return total
    except OSError:
        return None


def scan_root(root: str, location: Location) -> list[FoundFolder]:
    """Two levels under one drive (or one POSIX volume): the folders whose names say what they
    hold. Blocking: run it in a thread under a time limit."""
    found: list[FoundFolder] = []
    own = kind_of(Path(root).name) if Path(root).name else None
    if own is not None and own != "unknown":
        found.append(FoundFolder(root, own, count_hint(root), location, True))
    first = _folders(root, LEVEL_ONE_MAX)
    deeper = 0
    for name in first:
        path = str(Path(root) / name)
        kind = kind_of(name)
        if kind is not None:
            found.append(FoundFolder(path, kind, count_hint(path), location, True))
        if name.casefold() in _SKIP or deeper >= LEVEL_TWO_MAX:
            continue
        if kind is not None and kind != "unknown":
            continue  # a folder already taken: its own folders are the library's business
        deeper += 1
        for inner in _folders(path, LEVEL_ONE_MAX):
            inner_kind = kind_of(inner)
            if inner_kind is not None:
                inner_path = str(Path(path) / inner)
                found.append(FoundFolder(inner_path, inner_kind, count_hint(inner_path), location, True))
    return found


def windows_drives() -> list[tuple[str, Location]]:
    """The fixed and mapped network drives, as (root, location). Windows only."""
    import ctypes  # not at import time: stdlib, but only Windows has windll

    drive_type = ctypes.windll.kernel32.GetDriveTypeW  # type: ignore[attr-defined,unused-ignore]
    drives: list[tuple[str, Location]] = []
    for letter in "CDEFGHIJKLMNOPQRSTUVWXYZ":
        root = f"{letter}:\\"
        kind = drive_type(root)
        if kind == 3:  # DRIVE_FIXED
            drives.append((root, "local"))
        elif kind == 4:  # DRIVE_REMOTE: a mapped share
            drives.append((root, "mapped"))
    return drives


def default_roots() -> list[tuple[str, Location]]:
    """Where to look on this system: Windows' fixed and mapped drives and the Videos folder; in
    the image the volumes it mounts."""
    roots: list[tuple[str, Location]]
    if sys.platform == "win32":
        roots = windows_drives()
    else:
        roots = [(root, "local") for root in _POSIX_ROOTS if os.path.isdir(root)]
    videos = Path.home() / "Videos"
    if os.path.isdir(videos):
        roots.append((str(videos), "local"))
    return roots


class FolderFinder:
    """`found()`: the likely media folders. `roots` and `scan` are seams for tests."""

    def __init__(
        self,
        *,
        roots: Callable[[], list[tuple[str, Location]]] = default_roots,
        scan: Callable[[str, Location], list[FoundFolder]] = scan_root,
        timeout_s: float = ROOT_TIMEOUT_S,
    ) -> None:
        self._roots = roots
        self._scan = scan
        self._timeout_s = timeout_s

    async def _one(self, root: str, location: Location) -> list[FoundFolder]:
        try:
            return await asyncio.wait_for(asyncio.to_thread(self._scan, root, location), self._timeout_s)
        except TimeoutError:
            # A share that didn't answer: the drive itself, said plainly as not reachable.
            return [FoundFolder(root, "unknown", None, location, False)] if location != "local" else []
        except OSError:
            return []

    async def found(self) -> list[FoundFolder]:
        roots = await asyncio.to_thread(self._roots)
        results = await asyncio.gather(*(self._one(root, location) for root, location in roots))
        seen: set[str] = set()
        out: list[FoundFolder] = []
        for folders in results:
            for folder in folders:
                key = folder.path.casefold()
                if key not in seen:
                    seen.add(key)
                    out.append(folder)
        # Folders that say what they hold first, then the rest; each group in drive order.
        out.sort(key=lambda folder: (folder.kind == "unknown", folder.kind == "downloads"))
        return out[:FOUND_MAX]


# -- Plex Media Server on this PC ------------------------------------------------------------------


PLEX_PORT = 32400


def plex_registry_name() -> str | None:
    """The friendly name Plex Media Server keeps in the current user's registry; "" when its key
    is there without one; None when there is no key (or not Windows). Read-only."""
    if sys.platform != "win32":
        return None
    import winreg

    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Plex, Inc.\Plex Media Server") as key:
            try:
                value, _kind = winreg.QueryValueEx(key, "FriendlyName")
            except OSError:
                return ""
            return str(value)
    except OSError:
        return None


async def plex_answers(port: int = PLEX_PORT, timeout_s: float = 1.0) -> bool:
    """Something listens where Plex Media Server does on this PC (a connection only: nothing is
    sent, no token)."""
    try:
        _reader, writer = await asyncio.wait_for(asyncio.open_connection("127.0.0.1", port), timeout_s)
    except (OSError, TimeoutError):
        return False
    writer.close()
    return True


class PlexHere:
    """`look()`: `{"found": bool, "name": str | None}`, `plex_local` in the answers."""

    def __init__(
        self,
        *,
        registry: Callable[[], str | None] = plex_registry_name,
        answers: Callable[[], Awaitable[bool]] = plex_answers,
    ) -> None:
        self._registry = registry
        self._answers = answers

    async def look(self) -> dict[str, object]:
        name = await asyncio.to_thread(self._registry)
        found = name is not None
        if not found:
            found = await self._answers()
        return {"found": found, "name": name or None}


# -- Plex's library folders, as this PC sees them ----------------------------------------------------

PLACE_TIMEOUT_S = 4.0
# C:\… or a root with one separator; never a second one (a share), nor the NT / device prefixes
# (\??\UNC\host\share, \.\device), which Windows opens like a share too.
_LOCAL_SHAPE = re.compile(r"^(?:[A-Za-z]:\\|\\(?!\\|\?\?\\|\.\\))")


def _remote(path: str) -> bool:
    """A network share or device path (two backslashes or two slashes first): never probed when a server names it."""
    # Windows reads "/" as "\" too, so "\/host/share" and "/\host\share" are shares as well: look at the
    # path as Windows would, and take only a drive-letter path or a root with one separator.
    return _LOCAL_SHAPE.match(path.replace("/", "\\")) is None


async def places_of(
    locations: list[tuple[str, str]], folders: list[str], timeout_s: float = PLACE_TIMEOUT_S
) -> dict[str, list[dict[str, object]]]:
    """Each library's folders (Plex's own names for them) as `{"path", "pc_path", "reachable"}`:
    `pc_path` the folder as this PC sees it (the same path when it is there, else through the path
    pairs the known `folders` teach, else null), `reachable` whether it is there now (each look in
    its own thread under a time limit: a share asleep is not reachable)."""
    from app.services.playback import path_pairs  # not at import time

    pairs = path_pairs(folders, [path for _key, path in locations])

    async def one(path: str) -> dict[str, object]:
        mapped = [m for pair in pairs if (m := pair.mapped(path)) is not None]
        # The server's own path is probed only when it is a local one: a network (UNC) or device path
        # named by a server would make Windows open a connection to wherever it points (and send the
        # person's sign-in to it). What the person's own folders teach (`mapped`) is theirs.
        candidates = ([] if _remote(path) else [path]) + mapped
        for candidate in candidates:
            try:
                if await asyncio.wait_for(asyncio.to_thread(os.path.isdir, candidate), timeout_s):
                    return {"path": path, "pc_path": candidate, "reachable": True}
            except (TimeoutError, OSError):
                continue
        return {"path": path, "pc_path": mapped[0] if mapped else None, "reachable": False}

    answers = await asyncio.gather(*(one(path) for _key, path in locations))
    by_library: dict[str, list[dict[str, object]]] = {}
    for (key, _path), answer in zip(locations, answers, strict=True):
        by_library.setdefault(key, []).append(answer)
    return by_library
