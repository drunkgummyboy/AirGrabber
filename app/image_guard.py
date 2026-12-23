"""The Docker image's way back (docs/docker/2026-11-22-server-design.md, 10): an image never
updates itself, so `app/update_guard.py`'s `.previous` folder is never made there. Instead, at
each start of the server in the image, before the databases are opened:

- a database whose schema (`PRAGMA user_version`) is older than this version's is copied first
  (through SQLite) to `<data>/.previous/<name>.v<schema>`: what it was before this version
  migrates it;
- a database whose schema is newer than this version's (an older tag was started after a newer
  one) is put aside as `<name>.v<schema>.newer` (kept, never deleted) and the newest copy this
  version can read is put back. Without one it starts with a new database, as update_guard does,
  and says so in the log.

The CLAUDE.md migration rule stands as it is; this only adds the way back that self-updating
copies already have. KEEP copies per database, the oldest dropped. Stdlib only; logs give names
and schema numbers, never a path.
"""

from __future__ import annotations

import logging
import re
import shutil
import sqlite3
from collections.abc import Mapping
from pathlib import Path

from app import db_guard

log = logging.getLogger(__name__)

PREVIOUS_DIR = ".previous"  # in the data folder
NEWER_SUFFIX = ".newer"
KEEP = 3  # copies kept per database


def schema(database: Path) -> int:
    """The database's `user_version` (read only)."""
    connection = sqlite3.connect(f"{database.as_uri()}?mode=ro", uri=True)
    try:
        row = connection.execute("PRAGMA user_version").fetchone()
    finally:
        connection.close()
    return int(row[0]) if row else 0


def _copy(source: Path, target: Path) -> None:
    """Through SQLite (its WAL included), to a `.part` then into place; a copy that isn't sound is
    not kept (`sqlite3.DatabaseError`: the migration then runs on what the start's repair made)."""
    db_guard.copy_database(source, target)
    if not db_guard.is_sound(target):
        target.unlink(missing_ok=True)
        raise sqlite3.DatabaseError("the database is damaged")


def _copies(folder: Path, name: str) -> dict[int, Path]:
    """The kept copies of database `name`, by schema."""
    pattern = re.compile(re.escape(name) + r"\.v(\d+)")
    found: dict[int, Path] = {}
    if folder.is_dir():
        for path in folder.iterdir():
            match = pattern.fullmatch(path.name)
            if match:
                found[int(match.group(1))] = path
    return found


def guard(data_dir: Path, wanted: Mapping[Path, int]) -> None:
    """Before the databases open: `wanted` is each database's schema this version migrates it
    to. Raises nothing it can help: a failure is logged and the start goes on (the migration
    itself then decides)."""
    folder = data_dir / PREVIOUS_DIR
    for database, target in wanted.items():
        try:
            _guard_one(folder, database, target)
        except (OSError, sqlite3.Error) as exc:
            log.warning("Image guard: %s left as it is (%s)", database.name, type(exc).__name__)


def _guard_one(folder: Path, database: Path, target: int) -> None:
    if not database.exists():
        return
    current = schema(database)
    if current < target:
        folder.mkdir(parents=True, exist_ok=True)
        copy = folder / f"{database.name}.v{current}"
        if not copy.exists():
            _copy(database, copy)
            log.info("Image guard: %s v%d kept before it becomes v%d", database.name, current, target)
        _prune(folder, database.name)
    elif current > target:
        _go_back(folder, database, current, target)


def _go_back(folder: Path, database: Path, current: int, target: int) -> None:
    """An older image than the database: the newer one aside, the newest readable copy back."""
    aside = database.with_name(f"{database.name}.v{current}{NEWER_SUFFIX}")
    tries = 1
    while aside.exists():  # an earlier go-back's: keep both
        tries += 1
        aside = database.with_name(f"{database.name}.v{current}{NEWER_SUFFIX}.{tries}")
    database.replace(aside)
    for extra in ("-wal", "-shm"):
        database.with_name(database.name + extra).unlink(missing_ok=True)
    readable = {
        version: path
        for version, path in _copies(folder, database.name).items()
        if version <= target and db_guard.is_sound(path)
    }
    if not readable:
        log.warning(
            "Image guard: %s v%d is newer than this version (v%d) and no copy of before is kept: "
            "it starts anew (the newer one is kept beside it)",
            database.name, current, target,
        )
        return
    version = max(readable)
    shutil.copyfile(readable[version], database)
    log.info(
        "Image guard: %s v%d is newer than this version: v%d put back (the newer one is kept)",
        database.name, current, version,
    )


def _prune(folder: Path, name: str) -> None:
    copies = _copies(folder, name)
    for version in sorted(copies)[:-KEEP]:
        copies[version].unlink(missing_ok=True)
