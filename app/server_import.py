"""The server's side of the one-time move to a server (docs/docker/2026-11-22-server-design.md, 5):
at a start of `main.py --server`, before the databases open (and before the image guard), a
bundle the user put in `<data>/import/` is taken in once.

- The newest `*.zip` there by name (not `done-…` / `refused-…`) is the bundle. With an
  `airgrabber.db` already in the data folder nothing is imported (a live database is never
  overwritten): the bundle becomes `refused-<name>`. So does a bundle that isn't one (no zip, a
  `format` other than 1, a name outside the known ones: `..`, absolute, a link), or one made by a
  newer version than this one.
- Its files are unpacked into a temporary folder under `import/`; the PC's paths in the
  databases are rewritten there through the bundle's pairs (`server_paths.to_server`), one
  transaction per database; then everything goes into place with `os.replace` (what was there
  set aside and put back if a step fails).
- What only worked on that PC is undone: its own torrent program (APP mode, or the qBittorrent on
  that PC AirGrabber set up) becomes an unconfigured remote one, Start with Windows goes off, the
  phone connection on (the server's only way in), `plex_*` rows go.
- Done: the bundle becomes `done-YYYY-MM-DD-<name>`. A failure once files are being placed puts
  everything back, leaves the bundle where it is and the server starts as a new one.

Stdlib only (sqlite3, zipfile, json). Logs give counts, kinds, database names and versions:
never a path, a file name, a title or a setting's value.
"""

from __future__ import annotations

import json
import logging
import ntpath
import os
import shutil
import sqlite3
import stat
import tempfile
import zipfile
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date
from enum import StrEnum
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from app import __version__
from app.bootstrap import version_tuple
from app.services.server_paths import PathPair, clean_pairs, to_server

log = logging.getLogger(__name__)

IMPORT_DIR = "import"  # in the data folder
DONE_PREFIX = "done-"
REFUSED_PREFIX = "refused-"
FORMAT = 1

MANIFEST = "manifest.json"
AIRGRABBER_DB = "databases/airgrabber.db"
FORGE_DB = "databases/forge.db"
CERTIFICATE = "phone/certificate.pem"
KEY = "phone/key.pem"
POSTERS = "posters/"
_KNOWN = frozenset({MANIFEST, AIRGRABBER_DB, FORGE_DB, CERTIFICATE, KEY})
_KNOWN_DIRS = frozenset({"databases/", "phone/"})

# What `app/services/qbittorrent_local.py` checks (`local_port`, `USERNAME`), in stdlib here.
_LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})
_OWN_QBITTORRENT_USER = "airgrabber"

# Settings rows holding one path of this PC's; `download_dir` can't be empty (its validator), so
# an unmapped one loses its row and takes the default.
_ONE_PATH = ("download_dir", "movie_download_dir", "subtitles_folder")
_PATH_LISTS = ("film_folders", "series_folders")
_REMOTE_FOLDERS = ("remote_destination", "movie_remote_destination")


class Outcome(StrEnum):
    IMPORTED = "imported"
    DATABASE_THERE = "database_there"  # refused: a database is already in the data folder
    NEWER = "newer"  # refused: made by a newer version
    NOT_A_BUNDLE = "not_a_bundle"  # refused: not a zip, an unknown format, unsafe names
    FAILED = "failed"  # put back; the bundle stays in place


@dataclass(frozen=True, slots=True)
class ImportResult:
    outcome: Outcome
    rewritten: int = 0  # paths rewritten through the pairs
    dropped: int = 0  # paths (rows, list entries, values) dropped or cleared: no pair holds them
    phone_identity: bool = False  # the phone connection's certificate and key came along
    bundle_version: str = ""


class _Refused(Exception):
    def __init__(self, outcome: Outcome) -> None:
        super().__init__(outcome.value)
        self.outcome = outcome


@dataclass(slots=True)
class _Counts:
    rewritten: int = 0
    dropped: int = 0

    def mapped(self, path: str, pairs: Sequence[PathPair], *, kept: bool = False) -> str | None:
        """`path` as the server sees it, counted; None when no pair holds it (counted as dropped,
        unless the caller keeps it as it is: `kept`)."""
        new = to_server(path, pairs)
        if new is not None:
            self.rewritten += 1
        elif not kept:
            self.dropped += 1
        return new


@dataclass(frozen=True, slots=True)
class _Manifest:
    app_version: str
    pairs: tuple[PathPair, ...]


@dataclass(slots=True)
class _Placed:
    """What went into place, and what was there before (set aside), to put back on a failure."""

    aside: Path
    done: list[tuple[Path, Path | None]] = field(default_factory=list)

    def place(self, source: Path, target: Path) -> None:
        target.parent.mkdir(parents=True, exist_ok=True)
        before: Path | None = None
        if target.exists():
            before = self.aside / str(len(self.done))
            os.replace(target, before)
        try:
            os.replace(source, target)
        except BaseException:
            if before is not None:
                os.replace(before, target)
            raise
        self.done.append((target, before))

    def put_back(self) -> None:
        for target, before in reversed(self.done):
            try:
                target.unlink(missing_ok=True)
                if before is not None:
                    os.replace(before, target)
            except OSError as exc:
                log.error("Putting a file back after the import failed (%s)", type(exc).__name__)
        self.done.clear()


def import_bundle(data_dir: Path) -> ImportResult | None:
    """Take in the move's bundle in `<data_dir>/import/`, if there is one (None when not).
    Raises nothing: a failure is logged (its type only) and returned."""
    try:
        bundle = _find(data_dir / IMPORT_DIR)
    except OSError as exc:
        log.warning("The import folder can't be read (%s)", type(exc).__name__)
        return None
    if bundle is None:
        return None
    try:
        return _import(data_dir, bundle)
    except _Refused as refused:
        _rename(bundle, REFUSED_PREFIX + bundle.name)
        return ImportResult(refused.outcome)
    except Exception as exc:
        log.error(
            "The move to this server failed (%s): the bundle stays in the import folder; "
            "this server starts as a new one",
            type(exc).__name__,
        )
        return ImportResult(Outcome.FAILED)


def _find(folder: Path) -> Path | None:
    if not folder.is_dir():
        return None
    found = [
        path
        for path in folder.iterdir()
        if path.suffix.casefold() == ".zip"
        and not path.name.startswith((DONE_PREFIX, REFUSED_PREFIX))
        and path.is_file()
    ]
    return max(found, key=lambda path: path.name) if found else None


def _rename(bundle: Path, name: str) -> None:
    try:
        os.replace(bundle, bundle.with_name(name))
    except OSError as exc:
        log.error("The bundle couldn't be renamed (%s)", type(exc).__name__)


def _import(data_dir: Path, bundle: Path) -> ImportResult:
    airgrabber_db = data_dir / "airgrabber.db"
    forge_db = data_dir / "forge" / "forge.db"
    if airgrabber_db.exists():
        log.warning(
            "Not importing the move's bundle: a database (airgrabber.db) is already there: "
            "delete it to import"
        )
        raise _Refused(Outcome.DATABASE_THERE)
    with _open_zip(bundle) as archive:  # closed before the bundle is renamed (Windows)
        manifest = _manifest(archive)
        names = _check_names(archive)
        if FORGE_DB in names and forge_db.exists():
            log.warning(
                "Not importing the move's bundle: a database (forge.db) is already there: "
                "delete it to import"
            )
            raise _Refused(Outcome.DATABASE_THERE)
        work = Path(tempfile.mkdtemp(prefix=".unpack-", dir=bundle.parent))
        try:
            _extract(archive, names, work / "files")
        except BaseException:
            shutil.rmtree(work, ignore_errors=True)
            raise
    try:
        return _take_in(data_dir, bundle, manifest, work)
    finally:
        shutil.rmtree(work, ignore_errors=True)


def _open_zip(bundle: Path) -> zipfile.ZipFile:
    try:
        return zipfile.ZipFile(bundle)
    except (zipfile.BadZipFile, OSError, ValueError) as exc:
        log.warning("Not importing the move's bundle: not a zip file (%s)", type(exc).__name__)
        raise _Refused(Outcome.NOT_A_BUNDLE) from None


def _manifest(archive: zipfile.ZipFile) -> _Manifest:
    try:
        document = json.loads(archive.read(MANIFEST))
    except (KeyError, ValueError, zipfile.BadZipFile, OSError) as exc:
        log.warning("Not importing the move's bundle: no manifest (%s)", type(exc).__name__)
        raise _Refused(Outcome.NOT_A_BUNDLE) from None
    if not isinstance(document, dict):
        log.warning("Not importing the move's bundle: its manifest isn't an object")
        raise _Refused(Outcome.NOT_A_BUNDLE)
    kind = document.get("format")
    if type(kind) is not int or kind != FORMAT:
        log.warning("Not importing the move's bundle: its format isn't %d", FORMAT)
        raise _Refused(Outcome.NOT_A_BUNDLE)
    version = document.get("app_version")
    theirs = version_tuple(version) if isinstance(version, str) else None
    ours = version_tuple(__version__)
    if not isinstance(version, str) or theirs is None or ours is None:
        log.warning("Not importing the move's bundle: its version can't be read")
        raise _Refused(Outcome.NOT_A_BUNDLE)
    if theirs > ours:
        log.warning(
            "Not importing the move's bundle: made by AirGrabber %s, newer than this %s: "
            "update the server first",
            version,
            __version__,
        )
        raise _Refused(Outcome.NEWER)
    pairs: list[PathPair] = []
    raw = document.get("pairs", [])
    if not isinstance(raw, list):
        log.warning("Not importing the move's bundle: its pairs aren't a list")
        raise _Refused(Outcome.NOT_A_BUNDLE)
    for item in raw:
        if not isinstance(item, dict):
            continue
        windows, server = item.get("windows"), item.get("server")
        if isinstance(windows, str) and isinstance(server, str):
            pairs.append(PathPair(windows, server))
    return _Manifest(version, clean_pairs(pairs))


def _safe(name: str) -> bool:
    """A member name made of plain names only: no `..` / `.`, no root or drive, no backslash."""
    if not name or "\\" in name or name.startswith("/") or ":" in name:
        return False
    parts = name.removesuffix("/").split("/")
    return all(part not in ("", ".", "..") for part in parts)


def _check_names(archive: zipfile.ZipFile) -> list[str]:
    """The files to unpack (known names, or under posters/); refuses the bundle over any other."""
    names: list[str] = []
    seen: set[str] = set()
    for info in archive.infolist():
        name = info.filename
        link = stat.S_ISLNK(info.external_attr >> 16)
        known = name in _KNOWN or name in _KNOWN_DIRS or name.startswith(POSTERS)
        if not _safe(name) or link or not known or name in seen:
            log.warning("Not importing the move's bundle: it holds a name it shouldn't")
            raise _Refused(Outcome.NOT_A_BUNDLE)
        seen.add(name)
        if not info.is_dir():
            names.append(name)
    if MANIFEST in names:
        names.remove(MANIFEST)
    return names


def _extract(archive: zipfile.ZipFile, names: Sequence[str], folder: Path) -> None:
    for name in names:
        target = folder.joinpath(*name.split("/"))
        target.parent.mkdir(parents=True, exist_ok=True)
        with archive.open(name) as source, target.open("xb") as copy:
            shutil.copyfileobj(source, copy)


def _take_in(data_dir: Path, bundle: Path, manifest: _Manifest, work: Path) -> ImportResult:
    files = work / "files"
    counts = _Counts()
    airgrabber = files / "databases" / "airgrabber.db"
    forge = files / "databases" / "forge.db"
    # Rewritten where they were unpacked: a failure here has placed nothing yet.
    if airgrabber.is_file():
        _rewrite(airgrabber, lambda db: _rewrite_airgrabber(db, manifest.pairs, counts))
    if forge.is_file():
        _rewrite(forge, lambda db: _rewrite_forge(db, manifest.pairs, counts))
    certificate, key = files / "phone" / "certificate.pem", files / "phone" / "key.pem"
    phone = certificate.is_file() and key.is_file()
    if certificate.is_file() != key.is_file():
        log.warning("The move's bundle holds half the phone connection's identity: left out")
    aside = work / "aside"
    aside.mkdir()
    placed = _Placed(aside)
    try:
        if airgrabber.is_file():
            placed.place(airgrabber, data_dir / "airgrabber.db")
        if forge.is_file():
            placed.place(forge, data_dir / "forge" / "forge.db")
        if phone:
            placed.place(certificate, data_dir / "phone" / "certificate.pem")
            placed.place(key, data_dir / "phone" / "key.pem")
            if os.name == "posix":
                os.chmod(data_dir / "phone" / "key.pem", 0o600)
        posters = 0
        poster_dir = files / "posters"
        if poster_dir.is_dir():
            for source in sorted(path for path in poster_dir.rglob("*") if path.is_file()):
                placed.place(source, data_dir / "posters" / source.relative_to(poster_dir))
                posters += 1
    except BaseException:
        placed.put_back()
        raise
    _rename(bundle, f"{DONE_PREFIX}{date.today().isoformat()}-{bundle.name}")
    log.info(
        "Moved to this server (from AirGrabber %s): %d paths rewritten, %d dropped (no pair holds "
        "them), %d posters, phone identity %s",
        manifest.app_version,
        counts.rewritten,
        counts.dropped,
        posters,
        "carried over" if phone else "not in the bundle",
    )
    return ImportResult(
        Outcome.IMPORTED,
        rewritten=counts.rewritten,
        dropped=counts.dropped,
        phone_identity=phone,
        bundle_version=manifest.app_version,
    )


def _rewrite(database: Path, change: Callable[[sqlite3.Connection], None]) -> None:
    """`change` in one transaction; the WAL folded back into the file before it is placed."""
    connection = sqlite3.connect(database, isolation_level=None)
    try:
        connection.execute("BEGIN IMMEDIATE")
        try:
            change(connection)
        except BaseException:
            connection.execute("ROLLBACK")
            raise
        connection.execute("COMMIT")
        connection.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    finally:
        connection.close()
    for suffix in ("-wal", "-shm"):  # gone with the last connection; a leftover would be stale
        database.with_name(database.name + suffix).unlink(missing_ok=True)


def _mapped_list(items: list[Any], pairs: Sequence[PathPair], counts: _Counts) -> list[str]:
    """Each path of the list as the server sees it; the ones no pair holds left out."""
    kept: list[str] = []
    for item in items:
        new = counts.mapped(item, pairs) if isinstance(item, str) else None
        if new is not None:
            kept.append(new)
        elif not isinstance(item, str):
            counts.dropped += 1
    return kept


def _columns(connection: sqlite3.Connection, table: str) -> list[str]:
    """The table's columns in order; none when it doesn't exist."""
    return [str(row[1]) for row in connection.execute(f"PRAGMA table_info({table})")]


# airgrabber.db -----------------------------------------------------------------------------


def _local_port(url: object) -> int | None:
    """The port of an http address on that PC (127.0.0.1, localhost, ::1); else None."""
    if not isinstance(url, str):
        return None
    try:
        parts = urlsplit(url.strip())
        host, port = parts.hostname, parts.port
    except ValueError:
        return None
    if parts.scheme.lower() != "http" or host is None or host.casefold() not in _LOOPBACK_HOSTS:
        return None
    return port or 80


def _full_windows_path(value: object) -> bool:
    if not isinstance(value, str):
        return False
    drive, rest = ntpath.splitdrive(value.strip())
    if not drive:
        return False
    return drive.startswith(("\\\\", "//")) or rest[:1] in ("\\", "/")


def _rewrite_airgrabber(
    connection: sqlite3.Connection, pairs: Sequence[PathPair], counts: _Counts
) -> None:
    if _columns(connection, "settings"):
        _rewrite_settings(connection, pairs, counts)
    columns = _columns(connection, "library_files")
    if "path" in columns:
        _rewrite_keyed(connection, "library_files", columns, "path", pairs, counts, keys={})
    if {"id", "saved_path"} <= set(_columns(connection, "download_history")):
        _rewrite_columns(connection, "download_history", "id", ("saved_path",), pairs, counts)


def _rewrite_settings(
    connection: sqlite3.Connection, pairs: Sequence[PathPair], counts: _Counts
) -> None:
    stored: dict[str, Any] = {}
    for key, value in connection.execute("SELECT key, value FROM settings"):
        try:
            stored[str(key)] = json.loads(value)
        except (TypeError, ValueError):
            continue  # a row the app ignores too; left as it is

    def put(key: str, value: Any) -> None:
        connection.execute(
            "INSERT INTO settings (key, value) VALUES (?, ?) "
            "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            (key, json.dumps(value)),
        )

    for key in _ONE_PATH:
        value = stored.get(key)
        if not isinstance(value, str) or not value.strip():
            continue  # absent, null (movie_download_dir: none) or empty: nothing to rewrite
        new = counts.mapped(value, pairs)
        if new is not None:
            put(key, new)
        elif key == "download_dir":
            connection.execute("DELETE FROM settings WHERE key = ?", (key,))
        else:
            put(key, "")
    for key in _PATH_LISTS:
        value = stored.get(key)
        if isinstance(value, list):
            put(key, _mapped_list(value, pairs, counts))
    remote_url = stored.get("remote_url", "")
    if _local_port(remote_url) is not None:  # the torrent program was on that PC
        for key in _REMOTE_FOLDERS:
            value = stored.get(key)
            if _full_windows_path(value):
                assert isinstance(value, str)
                put(key, counts.mapped(value, pairs) or "")
    mode = stored.get("download_mode", "folder")
    # A missing `remote_kind` was Synology's Download Station (`stored_settings`).
    own_qbittorrent = (
        mode == "remote"
        and stored.get("remote_kind", "synology") == "qbittorrent"
        and stored.get("remote_username", "") == _OWN_QBITTORRENT_USER
        and _local_port(remote_url) is not None
    )
    if mode == "app" or own_qbittorrent:
        put("download_mode", "remote")
        put("remote_url", "")
        put("remote_password", "")
    put("phone_connection_on", True)  # the server's only way in
    put("start_with_windows", False)
    if "client_only" in stored:
        put("client_only", False)
    connection.execute("DELETE FROM settings WHERE key LIKE 'plex!_%' ESCAPE '!'")


def _rewrite_keyed(
    connection: sqlite3.Connection,
    table: str,
    columns: Sequence[str],
    column: str,
    pairs: Sequence[PathPair],
    counts: _Counts,
    *,
    keys: Mapping[str, Callable[[str], str]],
) -> None:
    """A table whose rows are known by a path (`column`): each row put back under its server
    path (`keys`: other columns recomputed from it); the ones no pair holds go. Read whole,
    emptied and filled again, so two rows' new keys never clash on the way."""
    listed = ", ".join(columns)
    rows = connection.execute(f"SELECT {listed} FROM {table}").fetchall()
    connection.execute(f"DELETE FROM {table}")
    at = columns.index(column)
    marks = ", ".join("?" for _ in columns)
    for row in rows:
        path = row[at]
        new = counts.mapped(path, pairs) if isinstance(path, str) else None
        if new is None:
            continue
        values = list(row)
        values[at] = new
        for other, make in keys.items():
            values[columns.index(other)] = make(new)
        connection.execute(f"INSERT OR REPLACE INTO {table} ({listed}) VALUES ({marks})", values)


def _rewrite_columns(
    connection: sqlite3.Connection,
    table: str,
    row_id: str,
    names: Sequence[str],
    pairs: Sequence[PathPair],
    counts: _Counts,
    *,
    unmapped: str | None = None,
    keys: Mapping[str, tuple[str, Callable[[str], str]]] | None = None,
) -> None:
    """Each path column in `names` rewritten in place; an unmapped one left as it is (history),
    or set to `unmapped`. `keys`: a column recomputed from a rewritten one (key: (from, how))."""
    listed = ", ".join((row_id, *names))
    for row in connection.execute(f"SELECT {listed} FROM {table}").fetchall():
        changes: dict[str, str] = {}
        for name, value in zip(names, row[1:], strict=True):
            if not isinstance(value, str) or not value:
                continue
            new = counts.mapped(value, pairs, kept=unmapped is None)
            if new is not None:
                changes[name] = new
            elif unmapped is not None:
                changes[name] = unmapped
        for key, (source, make) in (keys or {}).items():
            if source in changes:
                changes[key] = make(changes[source])
        if changes:
            assignments = ", ".join(f"{name} = ?" for name in changes)
            connection.execute(
                f"UPDATE {table} SET {assignments} WHERE {row_id} = ?", (*changes.values(), row[0])
            )


# forge.db -----------------------------------------------------------------------------------


def _path_key(path: str) -> str:
    """`app/forge/db/moves.py`'s `path_key`."""
    return os.path.normcase(path)


def _ignore_key(path: str) -> str:
    """`app/forge/db/ignored.py`'s `ignore_key`: normcase, without a trailing slash."""
    key = os.path.normcase(path)
    stripped = key.rstrip("\\/")
    return stripped if stripped and not stripped.endswith(":") else key


def _rewrite_forge(
    connection: sqlite3.Connection, pairs: Sequence[PathPair], counts: _Counts
) -> None:
    if {"key", "value"} <= set(_columns(connection, "settings")):
        _rewrite_forge_settings(connection, pairs, counts)
    wanted = ("folder", "shows_folder", "films_folder")
    columns = _columns(connection, "rules")
    present = tuple(name for name in wanted if name in columns)
    if "id" in columns and present:
        _rewrite_columns(connection, "rules", "id", present, pairs, counts, unmapped="")
    columns = _columns(connection, "operations")
    present = tuple(name for name in ("src", "dst") if name in columns)
    if "id" in columns and present:
        _rewrite_columns(connection, "operations", "id", present, pairs, counts)
    columns = _columns(connection, "moves")
    if {"id", "src", "dst", "src_key"} <= set(columns):
        keys = {"src_key": ("src", _path_key)}
        _rewrite_columns(connection, "moves", "id", ("src", "dst"), pairs, counts, keys=keys)
    columns = _columns(connection, "ignored")
    if {"path", "path_key"} <= set(columns):
        recompute = {"path_key": _ignore_key}
        _rewrite_keyed(connection, "ignored", columns, "path", pairs, counts, keys=recompute)


def _rewrite_forge_settings(
    connection: sqlite3.Connection, pairs: Sequence[PathPair], counts: _Counts
) -> None:
    row = connection.execute("SELECT value FROM settings WHERE key = 'app'").fetchone()
    if row is None:
        return
    try:
        document = json.loads(row[0])
    except (TypeError, ValueError):
        return
    if not isinstance(document, dict):
        return
    for key in ("series_folder", "movies_folder"):
        value = document.get(key)
        if isinstance(value, str) and value.strip():
            document[key] = counts.mapped(value, pairs) or ""
    folders = document.get("watch_folders")
    if isinstance(folders, list):
        document["watch_folders"] = _mapped_list(folders, pairs, counts)
    for key in ("kept_back", "manual_once"):  # path keys: the original case is lost
        if key in document:
            document[key] = []
    if "airgrabber" in document:  # derived again from AirGrabber's settings
        document["airgrabber"] = {}
    connection.execute("UPDATE settings SET value = ? WHERE key = 'app'", (json.dumps(document),))
