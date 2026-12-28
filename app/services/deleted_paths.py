"""Where MediaForge puts what a person deleted, as plain text paths (owner 2026-12-28; `app/forge/core/deleted.py`
`deleted_folder` / `is_aside_path` is the rule, this is its stdlib twin for the places that read the library without
importing Forge: the folder library's files, Plex's lists, "had"). A `Deleted` folder lies beside a library folder
(`<parent>/Deleted`), or at the top of a drive or share root (`M:\\Deleted`, `\\\\NAS\\Movies\\Deleted`). Nothing in it is
the library: never listed, counted as had, moved to or compared. No disk is touched, except `os.path.ismount` for a
POSIX path (the Docker image's volumes, which are mount points). Nothing here is logged."""

from __future__ import annotations

import ntpath
import os
import posixpath
from collections.abc import Iterable
from pathlib import Path

from app.services.move_paths import inside, parts

DELETED = "Deleted"


def _windows(path: str) -> bool:
    return "\\" in path or (len(path) > 1 and path[1] == ":")


def _is_root(library: str) -> bool:
    text = library.strip()
    if _windows(text):
        rest = ntpath.splitdrive(text)[1]
        return rest in ("", "\\", "/")
    return text.rstrip("/") == "" or os.path.ismount(text)


def deleted_folder(library: str | Path) -> str:
    """The Deleted folder of a library folder, as text."""
    text = str(library).strip()
    windows = _windows(text)
    path = ntpath if windows else posixpath
    if _is_root(text):
        return str(path.join(text, DELETED))
    return str(path.join(path.dirname(text.rstrip("\\/")), DELETED))


def is_aside(path: str | Path, libraries: Iterable[str | Path]) -> bool:
    """Whether `path` lies in the Deleted folder of any of `libraries`."""
    return any(
        bool(parts(deleted_folder(library))) and inside(path, deleted_folder(library))
        for library in libraries
        if str(library).strip()
    )
