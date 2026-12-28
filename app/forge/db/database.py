"""Forge's own database file, `forge.db`: settings, presets, remembered matches, the TMDB cache,
the undo history, (from v3) the move records, (from v4) the ignored files and folders and (from
v5) the rules for watched folders.

MediaForge's schema v1 and v2 are kept exactly, so an old `mediaforge.db` copied in opens and
is migrated on; new migrations continue from v3. The connection follows AirGrabber's pattern
(`app/database.py`): one aiosqlite connection in autocommit mode with an asyncio lock around
every statement, and `transaction()` for writes, so the automatic renamer and the window can
never commit each other's half-done writes.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import sqlite3
from collections.abc import AsyncIterator, Mapping, Sequence
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import aiosqlite

from app import db_guard
from app.config import AppPaths

log = logging.getLogger(__name__)

DB_NAME = "forge.db"

# MediaForge's schema v1, word for word (an old file must open unchanged).
_SCHEMA_V1 = """
CREATE TABLE IF NOT EXISTS settings (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS presets (
    name     TEXT PRIMARY KEY,
    position INTEGER NOT NULL,
    type     TEXT NOT NULL,
    format   TEXT NOT NULL,
    options  TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS remembered_matches (
    kind       TEXT NOT NULL,
    norm_title TEXT NOT NULL,
    year       INTEGER NOT NULL DEFAULT 0,
    tmdb_id    INTEGER,
    label      TEXT NOT NULL,
    created_at REAL NOT NULL,
    PRIMARY KEY (kind, norm_title, year)
);
CREATE TABLE IF NOT EXISTS tmdb_cache (
    key        TEXT PRIMARY KEY,
    payload    TEXT NOT NULL,
    fetched_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS runs (
    id          INTEGER PRIMARY KEY,
    started_at  REAL NOT NULL,
    finished_at REAL,
    source      TEXT NOT NULL,
    preset_name TEXT
);
CREATE TABLE IF NOT EXISTS operations (
    id         INTEGER PRIMARY KEY,
    run_id     INTEGER NOT NULL REFERENCES runs(id) ON DELETE CASCADE,
    seq        INTEGER NOT NULL,
    kind       TEXT NOT NULL,
    src        TEXT,
    dst        TEXT,
    size       INTEGER,
    mtime_ns   INTEGER,
    state      TEXT NOT NULL,
    error      TEXT,
    undo_state TEXT,
    undo_note  TEXT,
    undone_at  REAL
);
CREATE INDEX IF NOT EXISTS operations_run ON operations(run_id, seq);
"""

# v3 (AirGrabber 3.0.0): the move records (app/forge/db/moves.py). `src_key` holds
# os.path.normcase(src), so Windows paths compare as Windows does. `op_id` points at the journal
# row (operations.id) without a foreign key: move records outlive the 50 runs of undo history.
_SCHEMA_V3 = """
CREATE TABLE moves (
    id          INTEGER PRIMARY KEY,
    op_id       INTEGER,
    run_id      INTEGER,
    src         TEXT NOT NULL,
    src_key     TEXT NOT NULL,
    dst         TEXT NOT NULL,
    moved_at    REAL NOT NULL,
    kind        TEXT NOT NULL,
    tmdb_id     INTEGER
);
CREATE INDEX moves_src ON moves(src_key);
CREATE INDEX moves_op ON moves(op_id);
CREATE INDEX moves_moved_at ON moves(moved_at);
"""

# v4 (AirGrabber 3.0.1): what Watch folders leaves alone (app/forge/db/ignored.py). `path_key` is
# the path's `ignored.ignore_key` (os.path.normcase, no trailing slash); `folder` 1 = everything
# under the folder; `added_at` a Unix time.
_SCHEMA_V4 = """
CREATE TABLE ignored (
    path_key    TEXT PRIMARY KEY,
    path        TEXT NOT NULL,
    folder      INTEGER NOT NULL,
    added_at    REAL NOT NULL
);
"""

# v5 (AirGrabber 3.20.0): the watched-folder rules (app/forge/db/rules.py). `position` is the rule
# order; `enabled` the rule's on / off (AirGrabber's rule follows `use_airgrabber_downloads`
# instead); `*_extras` JSON (only the ticks a rule changed). Filters added later are new columns
# with a default (a later appended migration).
_SCHEMA_V5 = """
CREATE TABLE rules (
    id            INTEGER PRIMARY KEY,
    position      INTEGER NOT NULL,
    enabled       INTEGER NOT NULL DEFAULT 1,
    name          TEXT NOT NULL DEFAULT '',
    folder        TEXT NOT NULL DEFAULT '',
    airgrabber    INTEGER NOT NULL DEFAULT 0,
    subfolders    INTEGER NOT NULL DEFAULT 1,
    take          TEXT NOT NULL DEFAULT 'anything',
    quality       TEXT NOT NULL DEFAULT 'any',
    stays         INTEGER NOT NULL DEFAULT 0,
    shows_preset  TEXT NOT NULL,
    shows_extras  TEXT NOT NULL DEFAULT '{}',
    shows_to      TEXT NOT NULL DEFAULT 'library',
    shows_folder  TEXT NOT NULL DEFAULT '',
    films_preset  TEXT NOT NULL,
    films_extras  TEXT NOT NULL DEFAULT '{}',
    films_to      TEXT NOT NULL DEFAULT 'library',
    films_folder  TEXT NOT NULL DEFAULT '',
    mode          TEXT NOT NULL DEFAULT 'manual',
    fresh         INTEGER NOT NULL DEFAULT 0
);
CREATE UNIQUE INDEX rules_airgrabber ON rules(airgrabber) WHERE airgrabber = 1;
"""

# v6 (AirGrabber 4.2.x, "Deleted"): the record of files MediaForge moved into a Deleted folder
# (app/forge/db/deleted.py; History's runs are cut to the newest 500, so the journal can't be it).
# `held_key` is os.path.normcase(held); `rev` of an area is also written in the area's own
# `.airgrabber-record` file (a database put back from a backup has a smaller one). Added only.
_SCHEMA_V6 = """
CREATE TABLE deleted_groups (
    id           INTEGER PRIMARY KEY,
    run_id       INTEGER,
    title        TEXT NOT NULL,
    label        TEXT NOT NULL,
    deleted_at   REAL NOT NULL,
    due_seen_at  REAL
);
CREATE TABLE deleted_files (
    id         INTEGER PRIMARY KEY,
    group_id   INTEGER NOT NULL,
    op_id      INTEGER,
    src        TEXT NOT NULL,
    held       TEXT NOT NULL,
    held_key   TEXT NOT NULL,
    area       TEXT NOT NULL,
    library    TEXT NOT NULL,
    size       INTEGER NOT NULL,
    mtime_ns   INTEGER NOT NULL,
    video      INTEGER NOT NULL,
    kind       TEXT,
    tmdb_id    INTEGER,
    season     INTEGER,
    episode    INTEGER,
    episode_end INTEGER
);
CREATE INDEX deleted_files_group ON deleted_files(group_id);
CREATE INDEX deleted_files_op ON deleted_files(op_id);
CREATE TABLE deleted_areas (
    area_key  TEXT PRIMARY KEY,
    area      TEXT NOT NULL,
    rev       INTEGER NOT NULL
);
CREATE TABLE deleted_meta (
    key    TEXT PRIMARY KEY,
    value  REAL NOT NULL
);
"""

# Entry i upgrades the schema from version i to i + 1. Append only — never edit a shipped entry.
MIGRATIONS: tuple[str, ...] = (
    _SCHEMA_V1,
    # v2 (MediaForge 1.3): which kinds a run renamed, for History's Series | Movies switch.
    "ALTER TABLE runs ADD COLUMN kinds TEXT NOT NULL DEFAULT '';",
    # v3 (AirGrabber 3.0.0): the move records.
    _SCHEMA_V3,
    # v4 (AirGrabber 3.0.1): the ignored files and folders.
    _SCHEMA_V4,
    # v5 (AirGrabber 3.20.0): the watched-folder rules.
    _SCHEMA_V5,
    # v6: the record of files moved into a Deleted folder.
    _SCHEMA_V6,
)
SCHEMA_VERSION = len(MIGRATIONS)


def db_path(paths: AppPaths) -> Path:
    """Where Forge keeps its database: `AppPaths.forge / "forge.db"`."""
    return paths.forge / DB_NAME


class Database:
    """One aiosqlite connection for all of Forge.

    Every statement goes through an asyncio lock, so a coroutine can never observe (or write
    into) another coroutine's half-finished transaction on the shared connection. Read with
    `fetch_all` / `fetch_one`; write inside `transaction()`.
    """

    def __init__(self, conn: aiosqlite.Connection) -> None:
        self._conn = conn
        self._lock = asyncio.Lock()
        self._name = ""  # the file's name: a damaged file is noted under it (app/db_guard.py)

    @classmethod
    async def open(cls, path: Path) -> Database:
        """Open (and create or upgrade) the database file; its folder is made when missing."""
        path.parent.mkdir(parents=True, exist_ok=True)
        # Autocommit mode: transactions are opened explicitly by `transaction()`.
        conn = await aiosqlite.connect(path, isolation_level=None)
        try:
            conn.row_factory = aiosqlite.Row
            for pragma in (
                f"journal_mode = {db_guard.journal_mode()}",
                "foreign_keys = ON",
                "synchronous = NORMAL",
            ):
                await conn.execute(f"PRAGMA {pragma}")
            db = cls(conn)
            db._name = path.name
            await db._migrate()
        except BaseException:
            await conn.close()
            raise
        return db

    async def close(self) -> None:
        async with self._lock:
            await self._conn.close()

    async def fetch_all(
        self, sql: str, params: Sequence[Any] | Mapping[str, Any] = ()
    ) -> list[sqlite3.Row]:
        async with self._lock:
            try:
                return list(await self._conn.execute_fetchall(sql, params))
            except sqlite3.DatabaseError as exc:
                db_guard.found(self._name, exc)  # a damaged file: repaired at the next start
                raise

    async def fetch_one(
        self, sql: str, params: Sequence[Any] | Mapping[str, Any] = ()
    ) -> sqlite3.Row | None:
        rows = await self.fetch_all(sql, params)
        return rows[0] if rows else None

    @asynccontextmanager
    async def transaction(self) -> AsyncIterator[aiosqlite.Connection]:
        """Atomic unit of work. Use the yielded connection — not `fetch_*` — inside the block."""
        async with self._lock:
            try:
                # Inside the try: a task cancelled here leaves BEGIN on its way to the worker
                # thread, and the ROLLBACK behind it closes what it opens.
                await self._conn.execute("BEGIN IMMEDIATE")
                yield self._conn
            except BaseException as exc:
                if isinstance(exc, sqlite3.DatabaseError):
                    db_guard.found(self._name, exc)  # a damaged file: repaired at the next start
                with contextlib.suppress(sqlite3.OperationalError):  # BEGIN itself failed
                    await self._conn.execute("ROLLBACK")
                raise
            else:
                await self._conn.execute("COMMIT")

    async def _migrate(self) -> None:
        row = await self.fetch_one("PRAGMA user_version")
        current = int(row[0]) if row else 0
        if current > len(MIGRATIONS):
            raise RuntimeError(
                f"Forge database schema v{current} is newer than this build supports "
                f"(v{len(MIGRATIONS)})"
            )
        for version, script in enumerate(MIGRATIONS[current:], start=current + 1):
            log.info("Migrating the Forge database schema to v%d", version)
            async with self._lock:
                try:
                    await self._conn.executescript(
                        f"BEGIN IMMEDIATE;\n{script}\nPRAGMA user_version = {version};\nCOMMIT;"
                    )
                except BaseException:
                    with contextlib.suppress(sqlite3.OperationalError):
                        await self._conn.execute("ROLLBACK")
                    raise
