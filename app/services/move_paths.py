"""Where one folder lies in another, as Windows compares paths (case-insensitive, `\\\\server\\share`
included) or, for a POSIX path (the Docker image's), as Linux does: by whole folder names, so `Series2`
is not inside `Series`. Stdlib only; no disk is touched. The one comparison "Move to …" uses
(places, which files, what is already there); never logged."""

from __future__ import annotations

import ntpath
import posixpath
import re
from collections.abc import Iterable
from pathlib import Path

_WINDOWS = re.compile(r"^(?:[A-Za-z]:|\\\\)")


def _windows(path: str) -> bool:
    return bool(_WINDOWS.match(path)) or "\\" in path


def parts(path: str | Path) -> tuple[str, ...]:
    """The names of `path`, normalised for comparing (case folded on Windows paths)."""
    text = str(path).strip()
    if _windows(text):
        flat = ntpath.normcase(ntpath.normpath(text))
        return tuple(name for name in re.split(r"[\\/]+", flat) if name)
    flat = posixpath.normpath(text)
    return tuple(name for name in flat.split("/") if name)


def same(first: str | Path, second: str | Path) -> bool:
    """The same folder or file, written differently."""
    mine = parts(first)
    return bool(mine) and mine == parts(second)


def inside(path: str | Path, folder: str | Path) -> bool:
    """`path` is `folder` itself or anything below it. Nothing is inside no folder at all."""
    theirs = parts(folder)
    mine = parts(path)
    return bool(theirs) and len(mine) >= len(theirs) and mine[: len(theirs)] == theirs


def inside_any(path: str | Path, folders: Iterable[str | Path]) -> bool:
    return any(inside(path, folder) for folder in folders if str(folder).strip())


def root_of(path: str | Path, folders: Iterable[str | Path]) -> str | None:
    """The folder of `folders` that holds `path`, the deepest one (as it was written); None when none does."""
    best: str | None = None
    for folder in folders:
        text = str(folder).strip()
        if text and inside(path, text) and (best is None or len(parts(text)) > len(parts(best))):
            best = text
    return best
