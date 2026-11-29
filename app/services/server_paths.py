"""The path map of the move to a server (docs/docker/2026-11-22-server-design.md, 4 and 5): pairs
"a folder as this Windows PC sees it ↔ the same folder as the server sees it", e.g.
`\\\\nas\\video\\series ↔ /media/series`, and the one rewrite they make: a path below a pair's
Windows folder becomes the same path below its server folder.

Windows paths are compared as Windows does (case, either slash, a trailing separator, whole
names only: `\\\\nas\\video\\series` holds `\\\\nas\\video\\series\\Show` but not
`\\\\nas\\video\\series2`); the longest pair that holds a path wins. Stdlib only; pure.
"""

from __future__ import annotations

import ntpath
import posixpath
from collections.abc import Iterable, Sequence
from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class PathPair:
    windows: str  # as this PC sees the folder: "D:\\Media\\Films", "\\\\nas\\video\\series"
    server: str  # as the server sees it: "/media/films"


def _windows_names(path: str) -> tuple[str, list[str]] | None:
    """A full Windows path's root (drive or \\\\server\\share, folded) and its names; None for one
    that isn't full."""
    text = path.strip()
    if not text:
        return None
    drive, rest = ntpath.splitdrive(ntpath.normpath(text))  # normpath: "/" becomes "\\"
    if not drive:
        return None
    if drive.startswith("\\\\"):  # a share: a server and a share name
        if len([part for part in drive[2:].split("\\") if part]) < 2:
            return None
    elif rest and not rest.startswith("\\"):  # "D:Films": relative to that drive's folder
        return None
    names = [name for name in rest.split("\\") if name]
    return drive.casefold(), names


def folder_key(path: str) -> tuple[str, tuple[str, ...]] | None:
    """How two spellings of one full Windows folder compare (case, either slash, a trailing
    separator): equal keys are the same folder. None for a path that isn't a full Windows one."""
    found = _windows_names(path)
    if found is None:
        return None
    root, names = found
    return root, tuple(name.casefold() for name in names)


def clean_pairs(pairs: Iterable[PathPair]) -> tuple[PathPair, ...]:
    """The pairs that can be used (a full Windows path and an absolute POSIX one), each server
    folder normalised without its trailing slash; the first of two for the same Windows folder."""
    kept: dict[tuple[str, tuple[str, ...]], PathPair] = {}
    for pair in pairs:
        key = folder_key(pair.windows)
        server = pair.server.strip()
        if key is None or not server.startswith("/"):
            continue
        if key not in kept:
            kept[key] = PathPair(pair.windows.strip(), posixpath.normpath(server).rstrip("/") or "/")
    return tuple(kept.values())


def to_server(path: str, pairs: Sequence[PathPair]) -> str | None:
    """`path` (this PC's) as the server sees it, through the longest pair whose Windows folder
    holds it; None when none does (or `path` isn't a full Windows path)."""
    found = _windows_names(path)
    if found is None:
        return None
    root, names = found
    folded = [name.casefold() for name in names]
    best: tuple[int, PathPair] | None = None
    for pair in pairs:
        theirs = _windows_names(pair.windows)
        if theirs is None or theirs[0] != root:
            continue
        prefix = [name.casefold() for name in theirs[1]]
        if folded[: len(prefix)] == prefix and (best is None or len(prefix) > best[0]):
            best = (len(prefix), pair)
    if best is None:
        return None
    size, pair = best
    rest = names[size:]
    if any(name in (".", "..") or "/" in name for name in rest):
        return None
    return posixpath.join(pair.server, *rest) if rest else pair.server
