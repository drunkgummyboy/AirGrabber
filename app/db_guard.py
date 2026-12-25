"""Keeping the databases whole, and mending them when they aren't. Standard library only: main.py
runs it before the package check, the updater and the image guard use its checks.

What is guarded: `airgrabber.db` and Forge's `forge.db` (`AppPaths.databases`).

- **One set of files.** A database is its file plus its own `-wal` / `-shm`. When they sit in two
  places (the Microsoft Store's Python keeps AppData in a private copy, so the file can be in one
  and its `-wal` in the other) `reconcile` keeps the db with the files beside it and sets the strays
  aside (`<name>.stray-<date>`, never deleted).
- **A check at every start**, before anything opens a database (`at_start`): `PRAGMA quick_check`. A
  database that is damaged, or that a running copy found damaged (`mark_for_repair`), is set aside
  as `<name>.damaged-<date>` with its `-wal` / `-shm` and rebuilt: every readable row is copied
  (`salvage`, by rowid ranges with a per-row fallback), a table that came out emptier than in the
  newest good backup is filled from it, and the followed shows are marked to sync from TVMaze again
  (their episode lists are a cache). If the salvage fails the newest good backup is put back; with
  none the database starts anew. The user is told once (`take_report`).
- **Who may do what is never put back from a backup** (`ACCESS_TABLES`, `DEVICES_KEY`; owner 2026-12-23, "pair
  again"): a backup is up to a day old, so a device removed or a person demoted since would be let in again. The
  top-up skips `person_rights`, `approval_requests` and the `phone_devices` setting; a whole backup put back has
  them taken out (`profiles` stay: their lists hang on them), and cleaned *before* it takes the live name. A person
  left without rights (one a repair brought back, or whose row wasn't put back) gets a new person's (`LEAST_RIGHTS`:
  asks first, no manager). `Repair.forgot_access` says it, and the notice too.
- **A daily backup** (`backup_now`) of each database through SQLite's backup API into
  `<data>/backups/`: kept only when `integrity_check` passes the copy, the last KEEP_BACKUPS per
  database. They hold keys and passwords: this PC only, in no export or server-move bundle.
- **Copies of a live database** are made through the backup API (`copy_database`), never by copying
  the file, and a copy that doesn't pass is never kept as a good one.

Nothing here raises for a damaged file, and logs give names of databases, counts and outcomes only:
never a path, a title or a row.
"""

from __future__ import annotations

import contextlib
import json
import logging
import os
import re
import sqlite3
from collections.abc import Callable, Iterator, Sequence
from dataclasses import dataclass
from datetime import date
from pathlib import Path

from app.config import store_python

log = logging.getLogger(__name__)

BACKUPS_DIR = "backups"
KEEP_BACKUPS = 7  # per database
REQUEST_FILE = "repair-requested"  # in the data folder: the databases a running copy found damaged
REPORT_FILE = "database-repair.json"  # in the data folder: what the last start did, until told
DAMAGED = ".damaged-"
STRAY = ".stray-"
EXTRAS = ("-wal", "-shm")
# Who may do what is never put back from a backup (owner 2026-12-23, after the 4.2.0 security review: a repair brings back
# state up to a day old or more, so a device removed or a person demoted since would be let in again): the tables below, and
# the one settings value that lists the paired devices. People (`profiles`) stay: their lists hang on them.
ACCESS_TABLES = ("person_rights", "approval_requests")
DEVICES_KEY = "phone_devices"
# What a person a repair leaves without stored rights gets, written down at once (the migration of people from before there
# were rights would give a viewer's, which downloads without asking): a new person's (`rights.FAMILY`, a test compares).
# Nobody is made a manager here: the PC's first person is, as always, when nobody else can manage.
LEAST_RIGHTS = (
    '{"download":"ask","follow":"ask","tonight_add":true,"tonight_remove":"own",'
    '"downloads":false,"forge":false,"settings":false}'
)
STEP = 200  # rows read at once while salvaging; a range that fails is read row by row
_MAX_ROWID = 2_000_000  # the most a table is probed to when its rowids can't be asked
_BACKUP_NAME = re.compile(r"(?P<stem>.+)-(?P<day>\d{4}-\d{2}-\d{2})\.db")


class SalvageError(Exception):
    """The damaged file can't even say what its tables are."""


@dataclass(frozen=True, slots=True)
class Salvaged:
    kept: int  # rows copied
    lost: int  # rows that couldn't be read or written
    schema: int  # `user_version`


@dataclass(frozen=True, slots=True)
class Repair:
    name: str  # the database's file name
    how: str  # "salvage", "backup" (the newest good one put back) or "new" (nothing could be saved)
    lost: int  # rows the salvage couldn't read
    refilled: int  # rows put back from a backup
    resync: bool  # the followed shows are fetched from TVMaze again
    forgot_access: bool = False  # paired devices / rights a backup held are not put back: pair again


@dataclass(frozen=True, slots=True)
class Backups:
    made: int = 0
    kept: int = 0  # today's was there already
    failed: int = 0  # the copy didn't pass `integrity_check`
    damaged: tuple[str, ...] = ()  # the live databases that couldn't be copied: they are marked


# -- checking ------------------------------------------------------------------------------------


def is_malformed(exc: BaseException) -> bool:
    """A running copy hit a damaged file (not "locked", not "no such table")."""
    if not isinstance(exc, sqlite3.DatabaseError):
        return False
    text = str(exc).lower()
    return "malformed" in text or "not a database" in text or "corrupt" in text


def _connect_read_only(path: Path, query: str) -> sqlite3.Connection:
    connection = sqlite3.connect(f"{path.as_uri()}?{query}", uri=True, timeout=2.0)
    try:
        connection.execute("SELECT count(*) FROM sqlite_master").fetchone()
    except BaseException:
        connection.close()  # a file that can't be read is not kept open (Windows can't move it)
        raise
    return connection


def _open_read_only(path: Path) -> sqlite3.Connection:
    """Read only, its `-wal` included; where that can't be (a `-shm` that can't be made) the file
    alone. Raises `sqlite3.DatabaseError` for a file that can't be read."""
    try:
        return _connect_read_only(path, "mode=ro")
    except sqlite3.OperationalError:
        return _connect_read_only(path, "mode=ro&immutable=1")


def _is_sound_with(path: Path, pragma: str) -> bool:
    if not path.exists():
        return True  # nothing there: nothing to mend
    try:
        connection = _open_read_only(path)
    except sqlite3.DatabaseError as exc:
        return not _damage(exc)
    try:
        rows = connection.execute(f"PRAGMA {pragma}").fetchall()
    except sqlite3.DatabaseError as exc:
        return not _damage(exc)
    finally:
        connection.close()
    return len(rows) == 1 and rows[0][0] == "ok"


def _damage(exc: sqlite3.DatabaseError) -> bool:
    """An error that says the file is damaged; a lock or a permission is not."""
    return is_malformed(exc) or type(exc) is sqlite3.DatabaseError


def is_sound(path: Path) -> bool:
    """`PRAGMA quick_check` says "ok" (a file that isn't there is sound; one that is locked or can't
    be opened isn't called damaged)."""
    return _is_sound_with(path, "quick_check")


def is_intact(path: Path) -> bool:
    """The thorough `PRAGMA integrity_check` (a backup is kept only when it passes)."""
    return _is_sound_with(path, "integrity_check")


def journal_mode() -> str:
    """WAL, except on the Microsoft Store's Python: its AppData is a private copy, and a WAL file can
    land beside the database in the other place (the split of 2026-12). With a rollback journal
    nothing but the database file is left between two writes."""
    return "DELETE" if store_python() else "WAL"


# -- one set of files -----------------------------------------------------------------------------


def _physical_parent(path: Path) -> str | None:
    """The folder the file really is in (the Store's Python shows a private copy under the usual
    name; `realpath` says where it is). None when there is no such file."""
    if not path.exists():
        return None
    return os.path.normcase(os.path.dirname(os.path.realpath(path)))


def reconcile(databases: Sequence[Path], today: date | None = None) -> int:
    """Each database with its own `-wal` / `-shm` only: one that sits in another folder than its
    file (the Store's Python split) is set aside as `<name>.stray-<date>`. Returns how many."""
    aside = 0
    for database in databases:
        home = _physical_parent(database)
        if home is None or os.path.islink(database):  # a link on purpose: its files are beside it
            continue
        for extra in EXTRAS:
            side = database.with_name(database.name + extra)
            where = _physical_parent(side)
            if where is not None and where != home:
                try:
                    _move_aside(side, STRAY, today)
                    aside += 1
                except OSError as exc:
                    log.warning("A stray file of %s stays: %s", database.name, type(exc).__name__)
    if aside:
        log.warning("Set aside %d file(s) that didn't belong to their database", aside)
    return aside


def _stamp(today: date | None) -> str:
    return (today or date.today()).strftime("%Y%m%d")


def _move_aside(path: Path, mark: str, today: date | None) -> Path:
    """`path` renamed to `<path><mark><date>` (a number added when that exists); returns it."""
    base = path.name + mark + _stamp(today)
    target = path.with_name(base)
    number = 1
    while target.exists():
        number += 1
        target = path.with_name(f"{base}-{number}")
    os.replace(path, target)
    return target


def _set_aside_database(database: Path, today: date | None) -> Path:
    """The database and its `-wal` / `-shm` set aside together (`<name>.damaged-<date>…`)."""
    target = _move_aside(database, DAMAGED, today)
    for extra in EXTRAS:
        side = database.with_name(database.name + extra)
        if side.exists():
            os.replace(side, target.with_name(target.name + extra))
    return target


# -- copies -------------------------------------------------------------------------------------


def copy_database(source: Path, target: Path) -> None:
    """Through SQLite's backup API (its `-wal` included, right while it is open elsewhere), to a
    `.part`, then into place."""
    part = target.with_name(target.name + ".part")
    part.unlink(missing_ok=True)
    origin = sqlite3.connect(f"{source.as_uri()}?mode=ro", uri=True, timeout=30.0)
    try:
        copy = sqlite3.connect(part)
        try:
            origin.backup(copy)
            # The copy is one file (the live one's WAL mode is in the pages that were copied).
            copy.execute("PRAGMA journal_mode = DELETE")
        finally:
            copy.close()
    except BaseException:
        origin.close()
        part.unlink(missing_ok=True)
        raise
    origin.close()
    os.replace(part, target)


# -- the daily backup ----------------------------------------------------------------------------


def backups_folder(root: Path) -> Path:
    return root / BACKUPS_DIR


def _backups_of(root: Path, database: Path) -> list[tuple[str, Path]]:
    """The kept backups of `database`, newest first, as (day, file)."""
    found: list[tuple[str, Path]] = []
    folder = backups_folder(root)
    if folder.is_dir():
        for path in folder.iterdir():
            match = _BACKUP_NAME.fullmatch(path.name)
            if match and match["stem"] == database.stem:
                found.append((match["day"], path))
    found.sort(reverse=True)
    return found


def backup_now(root: Path, databases: Sequence[Path], today: date | None = None) -> Backups:
    """One backup a day of each existing database into `<root>/backups`; the last KEEP_BACKUPS
    are kept. A copy that fails `integrity_check` is thrown away (and the failure counted): a live
    database that can't be copied at all is damaged, so it is marked for repair at the next start."""
    day = (today or date.today()).isoformat()
    made = kept = failed = 0
    damaged: list[str] = []
    folder = backups_folder(root)
    for database in databases:
        if not database.exists():
            continue
        target = folder / f"{database.stem}-{day}.db"
        if target.exists() and is_intact(target):
            kept += 1
            continue
        try:
            folder.mkdir(parents=True, exist_ok=True)
            copy_database(database, target)
        except sqlite3.DatabaseError as exc:
            if _damage(exc):
                damaged.append(database.name)
                mark_for_repair(root, database.name)
                log.warning("Backup: %s can't be copied, it is damaged", database.name)
            else:
                failed += 1
                log.warning("Backup of %s failed: %s", database.name, type(exc).__name__)
            continue
        except OSError as exc:
            failed += 1
            log.warning("Backup of %s failed: %s", database.name, type(exc).__name__)
            continue
        if not is_intact(target):
            target.unlink(missing_ok=True)
            if is_sound(database):
                failed += 1
                log.warning("Backup of %s didn't pass the check and was thrown away", database.name)
            else:  # the copy is as damaged as the file it came from
                damaged.append(database.name)
                mark_for_repair(root, database.name)
                log.warning("Backup: %s is damaged", database.name)
            continue
        made += 1
        for _, old in _backups_of(root, database)[KEEP_BACKUPS:]:
            old.unlink(missing_ok=True)
    if made or failed or damaged:
        log.info("Backup: %d made, %d already there, %d failed", made, kept, failed)
    return Backups(made=made, kept=kept, failed=failed, damaged=tuple(damaged))


def newest_good_backup(root: Path, database: Path) -> Path | None:
    """The newest backup of `database` that passes `quick_check`."""
    for _, path in _backups_of(root, database):
        if is_sound(path):
            return path
    return None


# -- damage found while running ------------------------------------------------------------------

_root: Path | None = None
_told: Callable[[str], object] | None = None
_seen: set[str] = set()


def watch(root: Path, told: Callable[[str], object] | None = None) -> None:
    """From now on a damaged database met while running is marked for repair at the next start
    (`found`); `told(name)` hears it, once per database and run. Set by `Services.create`."""
    global _root, _told
    _root, _told = root, told
    _seen.clear()


def found(name: str, exc: BaseException) -> None:
    """The databases' classes call this for every error of SQLite. A damaged file (not a lock, not
    a missing table) is noted once per run, so a database that keeps failing doesn't loop: the next
    start repairs it. Never raises."""
    if _root is None or name in _seen or not is_malformed(exc):
        return
    _seen.add(name)
    log.warning("%s is damaged: it is repaired at the next start", name)
    mark_for_repair(_root, name)
    if _told is not None:
        try:
            _told(name)
        except Exception as more:  # a notice that can't be posted
            log.warning("Telling about a damaged database failed: %s", type(more).__name__)


# -- asking for a repair ---------------------------------------------------------------------------


def mark_for_repair(root: Path, name: str) -> None:
    """A running copy found `name` damaged: the next start repairs it. Never raises."""
    try:
        marked = requested(root)
        if name in marked:
            return
        (root / REQUEST_FILE).write_text("\n".join(sorted({*marked, name})), encoding="utf-8")
    except OSError as exc:
        log.warning("Could not note a damaged database: %s", type(exc).__name__)


def requested(root: Path) -> frozenset[str]:
    try:
        text = (root / REQUEST_FILE).read_text(encoding="utf-8")
    except OSError:
        return frozenset()
    return frozenset(line.strip() for line in text.splitlines() if line.strip())


# -- salvage -------------------------------------------------------------------------------------


def _quote(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


def _rows(source: sqlite3.Connection, table: str) -> Iterator[tuple[object, ...] | None]:
    """Each row of `table` with its rowid first, in rowid ranges; a range that fails is read row by
    row. None stands for a row that couldn't be read."""
    quoted = _quote(table)
    try:
        low, high = source.execute(f"SELECT min(rowid), max(rowid) FROM {quoted}").fetchone()
    except sqlite3.DatabaseError:
        low = high = None
    if low is None:
        try:  # empty, or the bounds couldn't be read: a plain scan, else probe
            yield from source.execute(f"SELECT rowid, * FROM {quoted}")
            return
        except sqlite3.DatabaseError:
            low, high = 1, _MAX_ROWID
    start = int(low)
    while start <= high:
        end = start + STEP - 1
        try:
            yield from source.execute(
                f"SELECT rowid, * FROM {quoted} WHERE rowid BETWEEN ? AND ?", (start, end)
            ).fetchall()
        except sqlite3.DatabaseError:
            for rowid in range(start, end + 1):
                try:
                    row = source.execute(
                        f"SELECT rowid, * FROM {quoted} WHERE rowid = ?", (rowid,)
                    ).fetchone()
                except sqlite3.DatabaseError:
                    yield None
                    continue
                if row is not None:
                    yield row
        start = end + 1


def salvage(source: Path, target: Path) -> Salvaged:
    """Copy what can still be read of the damaged `source` (never written to) into a new database
    `target`: tables, rows (rowids kept), indexes, triggers, views and `user_version`. Raises
    `SalvageError` when the file can't even list its tables."""
    try:
        origin = _open_read_only(source)
    except sqlite3.DatabaseError as exc:
        raise SalvageError(type(exc).__name__) from exc
    target.unlink(missing_ok=True)
    out = sqlite3.connect(target)
    kept = lost = 0
    try:
        try:
            objects = origin.execute(
                "SELECT type, name, tbl_name, sql FROM sqlite_master "
                "WHERE sql IS NOT NULL ORDER BY rowid"
            ).fetchall()
        except sqlite3.DatabaseError as exc:
            raise SalvageError(type(exc).__name__) from exc
        try:
            schema = int(origin.execute("PRAGMA user_version").fetchone()[0])
        except sqlite3.DatabaseError:
            schema = 0
        tables = [
            (name, sql)
            for kind, name, _, sql in objects
            if kind == "table" and not name.startswith("sqlite_")
        ]
        for name, sql in tables:
            if sql.upper().startswith("CREATE VIRTUAL"):
                continue
            out.execute(sql)
        for name, sql in tables:
            if sql.upper().startswith("CREATE VIRTUAL"):
                continue
            more_kept, more_lost = _copy_table(origin, out, name, sql)
            kept += more_kept
            lost += more_lost
        with contextlib.suppress(sqlite3.DatabaseError):
            sequences = origin.execute("SELECT name, seq FROM sqlite_sequence").fetchall()
            out.execute("DELETE FROM sqlite_sequence")
            out.executemany("INSERT INTO sqlite_sequence (name, seq) VALUES (?, ?)", sequences)
        for kind, name, _, sql in objects:
            if kind in ("index", "trigger", "view") and not name.startswith("sqlite_"):
                try:
                    out.execute(sql)
                except sqlite3.DatabaseError:
                    log.warning("Salvage: an %s wasn't rebuilt", kind)
        out.execute(f"PRAGMA user_version = {schema}")
        out.commit()
    finally:
        out.close()
        origin.close()
    return Salvaged(kept=kept, lost=lost, schema=schema)


def _copy_table(
    origin: sqlite3.Connection, out: sqlite3.Connection, table: str, sql: str
) -> tuple[int, int]:
    quoted = _quote(table)
    columns = [row[1] for row in origin.execute(f"PRAGMA table_info({quoted})")]
    kept = lost = 0
    if "WITHOUT ROWID" in sql.upper():
        try:
            rows = origin.execute(f"SELECT * FROM {quoted}").fetchall()
        except sqlite3.DatabaseError:
            return 0, 1
        marks = ",".join("?" * len(columns))
        for row in rows:
            try:
                out.execute(f"INSERT INTO {quoted} VALUES ({marks})", tuple(row))
                kept += 1
            except sqlite3.DatabaseError:
                lost += 1
        return kept, lost
    names = ",".join(["rowid", *(_quote(column) for column in columns)])
    marks = ",".join("?" * (len(columns) + 1))
    for row in _rows(origin, table):
        if row is None:
            lost += 1
            continue
        try:
            out.execute(f"INSERT INTO {quoted} ({names}) VALUES ({marks})", tuple(row))
            kept += 1
        except sqlite3.DatabaseError:
            lost += 1
    return kept, lost


def fill_from(target: Path, backup: Path) -> int:
    """Rows a table of `target` lacks compared with `backup` are put back (`INSERT OR IGNORE`: what
    was salvaged stays as it is), for each table that came out emptier. Returns the rows added. Who
    may do what is never put back (`ACCESS_TABLES`, the `DEVICES_KEY` setting)."""
    return _fill(target, backup)[0]


def _has_devices(value: object) -> bool:
    """Whether a `phone_devices` value lists a device (one that can't be read counts: be careful)."""
    try:
        listed = json.loads(str(value))
    except ValueError:
        return True
    return bool(listed) if isinstance(listed, list) else True


def _fill(target: Path, backup: Path) -> tuple[int, bool]:
    """`fill_from`, and whether the backup held access that was left out (paired devices that the
    salvage lost, rights or requests that came out fewer)."""
    connection = sqlite3.connect(target)
    added = 0
    held_back = False
    try:
        connection.execute("ATTACH DATABASE ? AS old", (str(backup),))
        people_before = _people(connection)
        tables = [
            row[0]
            for row in connection.execute(
                "SELECT name FROM main.sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%'"
            )
        ]
        for table in tables:
            quoted = _quote(table)
            try:
                have = connection.execute(f"SELECT count(*) FROM main.{quoted}").fetchone()[0]
                had = connection.execute(f"SELECT count(*) FROM old.{quoted}").fetchone()[0]
            except sqlite3.DatabaseError:
                continue  # the backup has no such table
            if table in ACCESS_TABLES:
                held_back = held_back or had > have
                continue  # never put back
            if have >= had:
                continue
            where = ""
            if table == "settings":
                lost = connection.execute(
                    'SELECT value FROM old.settings WHERE "key" = ? AND "key" NOT IN (SELECT "key" FROM main.settings)',
                    (DEVICES_KEY,),
                ).fetchone()
                held_back = held_back or (lost is not None and _has_devices(lost[0]))
                where = f' WHERE "key" <> {_sql_text(DEVICES_KEY)}'
            mine = [row[1] for row in connection.execute(f"PRAGMA main.table_info({quoted})")]
            theirs = {row[1] for row in connection.execute(f"PRAGMA old.table_info({quoted})")}
            common = ",".join(_quote(column) for column in mine if column in theirs)
            if not common:
                continue
            try:
                before = connection.total_changes
                connection.execute(
                    f"INSERT OR IGNORE INTO main.{quoted} ({common}) "
                    f"SELECT {common} FROM old.{quoted}{where}"
                )
                added += connection.total_changes - before
            except sqlite3.DatabaseError:
                log.warning("Filling a table from the backup failed")
        _least_rights_for_the_rest(connection)
        held_back = _unpair_returned(connection, _people(connection) - people_before) or held_back
        connection.commit()
        connection.execute("DETACH DATABASE old")
    finally:
        connection.close()
    return added, held_back


def _people(connection: sqlite3.Connection) -> set[int]:
    try:
        return {int(row[0]) for row in connection.execute("SELECT id FROM main.profiles")}
    except sqlite3.DatabaseError:
        return set()


def _unpair_returned(connection: sqlite3.Connection, returned: set[int]) -> bool:
    """A person a repair brought back may have been removed on purpose, and a device that survived the salvage
    still points at them: those devices are taken out of the list (a list that can't be read goes whole), so they
    pair again. Returns whether any went."""
    if not returned:
        return False
    row = connection.execute('SELECT value FROM main.settings WHERE "key" = ?', (DEVICES_KEY,)).fetchone()
    if row is None:
        return False
    try:
        listed = json.loads(str(row[0]))
        kept = [one for one in listed if not (isinstance(one, dict) and one.get("profile_id") in returned)]
        if len(kept) == len(listed):
            return False
        connection.execute(
            'UPDATE main.settings SET value = ? WHERE "key" = ?', (json.dumps(kept), DEVICES_KEY)
        )
    except (ValueError, TypeError):
        connection.execute('DELETE FROM main.settings WHERE "key" = ?', (DEVICES_KEY,))
    return True


def _least_rights_for_the_rest(connection: sqlite3.Connection) -> None:
    """Every person without stored rights gets `LEAST_RIGHTS` (a person a repair brought back, one whose rights
    were not put back). Raises sqlite3.Error: a repair that can't do this fails rather than leave them open."""
    tables = {
        row[0] for row in connection.execute("SELECT name FROM main.sqlite_master WHERE type = 'table'")
    }
    if "profiles" in tables and "person_rights" in tables:
        connection.execute(
            "INSERT OR IGNORE INTO main.person_rights (profile_id, rights) "
            "SELECT id, ? FROM main.profiles WHERE id NOT IN (SELECT profile_id FROM main.person_rights)",
            (LEAST_RIGHTS,),
        )


def _sql_text(text: str) -> str:
    return "'" + text.replace("'", "''") + "'"


def _forget_access(database: Path) -> bool:
    """A whole backup that was put back: take out who may do what (the devices' setting, each person's rights, the
    waiting requests); `profiles` stay. Returns whether anything was there. Raises sqlite3.Error."""
    connection = sqlite3.connect(database)
    forgot = False
    try:
        tables = {
            row[0]
            for row in connection.execute("SELECT name FROM sqlite_master WHERE type = 'table'")
        }
        if "settings" in tables:
            row = connection.execute('SELECT value FROM settings WHERE "key" = ?', (DEVICES_KEY,)).fetchone()
            if row is not None:
                forgot = _has_devices(row[0])
                connection.execute('DELETE FROM settings WHERE "key" = ?', (DEVICES_KEY,))
        for table in ACCESS_TABLES:
            if table in tables:
                forgot = connection.execute(f"DELETE FROM {_quote(table)}").rowcount > 0 or forgot
        _least_rights_for_the_rest(connection)
        connection.commit()
    finally:
        connection.close()
    return forgot


def _followed_shows_again(target: Path) -> bool:
    """Every followed show syncs from TVMaze again (its episodes are a cache), and one whose
    show row was lost gets a bare one that the sync fills in. False: no such table."""
    connection = sqlite3.connect(target)
    try:
        try:
            connection.execute(
                "INSERT OR IGNORE INTO shows (id, name) "
                "SELECT DISTINCT show_id, 'Show ' || show_id FROM tracked_shows "
                "WHERE show_id NOT IN (SELECT id FROM shows)"
            )
            connection.execute("UPDATE tracked_shows SET synced_at = NULL")
            connection.execute(
                "DELETE FROM episodes WHERE show_id NOT IN (SELECT id FROM shows)"
            )
        except sqlite3.DatabaseError:
            return False
        connection.commit()
        return True
    finally:
        connection.close()


# -- the repair --------------------------------------------------------------------------------


def repair(root: Path, database: Path, today: date | None = None) -> Repair:
    """Set `database` aside as damaged and rebuild it (see the module's text). Never raises for the
    file's state: with nothing to save the database is simply gone and starts anew."""
    name = database.name
    damaged = _set_aside_database(database, today)
    backup = newest_good_backup(root, database)
    rebuilt = database.with_name(name + ".rebuilding")
    rebuilt.unlink(missing_ok=True)
    how, lost, refilled, resync, forgot = "new", 0, 0, False, False
    try:
        saved = salvage(damaged, rebuilt)
        if not is_intact(rebuilt):
            raise SalvageError("integrity")
        lost = saved.lost
        if backup is not None and _newer_or_same_schema(rebuilt, backup):
            refilled, forgot = _fill(rebuilt, backup)
        resync = _followed_shows_again(rebuilt)
        os.replace(rebuilt, database)
        how = "salvage"
    except (SalvageError, sqlite3.Error, OSError) as exc:
        log.warning("Salvaging %s failed: %s", name, type(exc).__name__)
        rebuilt.unlink(missing_ok=True)
        forgot = resync = False
        if backup is not None:
            # Cleaned before it takes the live name: an unclean copy is never there, whatever fails.
            try:
                copy_database(backup, rebuilt)
                forgot = _forget_access(rebuilt)
                resync = _followed_shows_again(rebuilt)
                os.replace(rebuilt, database)
                how = "backup"
            except (sqlite3.Error, OSError) as more:
                log.warning("Putting the backup of %s back failed: %s", name, type(more).__name__)
                forgot = resync = False
                rebuilt.unlink(missing_ok=True)
                database.unlink(missing_ok=True)
    log.warning(
        "Repaired %s: %s, %d row(s) lost, %d filled from a backup", name, how, lost, refilled
    )
    return Repair(name=name, how=how, lost=lost, refilled=refilled, resync=resync, forgot_access=forgot)


def _newer_or_same_schema(rebuilt: Path, backup: Path) -> bool:
    """A backup is only read into a database of the same layout."""
    try:
        return _user_version(rebuilt) == _user_version(backup)
    except sqlite3.DatabaseError:
        return False


def _user_version(path: Path) -> int:
    connection = _open_read_only(path)
    try:
        return int(connection.execute("PRAGMA user_version").fetchone()[0])
    finally:
        connection.close()


def at_start(root: Path, databases: Sequence[Path], today: date | None = None) -> tuple[Repair, ...]:
    """Before anything opens a database: one set of files each, then `quick_check`; the damaged ones
    (and those a running copy marked) are repaired. The result is kept for `take_report`. Never
    raises."""
    try:
        return _at_start(root, databases, today)
    except Exception as exc:
        log.warning("Checking the databases failed: %s", type(exc).__name__)
        return ()


def _at_start(root: Path, databases: Sequence[Path], today: date | None) -> tuple[Repair, ...]:
    reconcile(databases, today)
    marked = requested(root)
    done: list[Repair] = []
    for database in databases:
        if not database.exists():
            continue
        if database.name not in marked and is_sound(database):
            continue
        log.warning("%s is damaged: repairing it", database.name)
        done.append(repair(root, database, today))
    (root / REQUEST_FILE).unlink(missing_ok=True)
    if done:
        _write_report(root, done)
    return tuple(done)


def _write_report(root: Path, done: Sequence[Repair]) -> None:
    data = {
        "databases": [
            {
                "name": one.name,
                "how": one.how,
                "lost": one.lost,
                "refilled": one.refilled,
                "resync": one.resync,
                "forgot_access": one.forgot_access,
            }
            for one in done
        ]
    }
    with contextlib.suppress(OSError):
        (root / REPORT_FILE).write_text(json.dumps(data), encoding="utf-8")


def take_report(root: Path) -> tuple[Repair, ...]:
    """What the last start repaired, once (the file is deleted)."""
    path = root / REPORT_FILE
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        found = tuple(
            Repair(
                name=str(one["name"]),
                how=str(one["how"]),
                lost=int(one["lost"]),
                refilled=int(one["refilled"]),
                resync=bool(one["resync"]),
                forgot_access=bool(one.get("forgot_access", False)),
            )
            for one in data["databases"]
        )
    except (OSError, ValueError, KeyError, TypeError):
        found = ()
    with contextlib.suppress(OSError):
        path.unlink(missing_ok=True)
    return found


def lost_nothing(repairs: Sequence[Repair]) -> bool:
    """Nothing the user made was lost: only a cache that is fetched again (or nothing at all)."""
    return all(one.how == "salvage" and one.lost == 0 and not one.forgot_access for one in repairs)


__all__ = [
    "BACKUPS_DIR", "Backups", "KEEP_BACKUPS", "Repair", "Salvaged", "SalvageError", "at_start",
    "backup_now", "copy_database", "fill_from", "is_intact", "is_malformed", "is_sound",
    "found", "lost_nothing", "mark_for_repair", "newest_good_backup", "reconcile", "repair", "requested",
    "salvage", "take_report", "watch",
]
