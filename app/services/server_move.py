"""Settings → Updates & backup → "Move to a server…" (docs/docker/2026-11-22-server-design.md, 4
and 5): this PC's data in one file for the server's first start to move in.

The file (`server-move-YYYY-MM-DD.zip` in the data folder, written as `.part` first, then put in
place; the server's import, app/server_import.py, reads exactly this):
- `manifest.json`: the format, this version, when it was made (UTC), the path pairs ("this PC's
  folder ↔ the server's", cleaned by `server_paths.clean_pairs`) and whether posters are in it;
- `databases/airgrabber.db` and `databases/forge.db`: consistent copies through SQLite (as the
  update guard makes them), either one left out when it isn't there. The airgrabber copy has no
  `plex_*` settings: the Plex token and the rest of the link are this PC's (the server signs in
  to Plex itself), and no `client_only` (this PC's switch). They are taken out of the copy only,
  with secure_delete (no token left in the file's free pages); the live database is only read;
- `phone/certificate.pem` and `phone/key.pem` when both are there: the paired phones keep
  trusting the server as this "PC";
- `posters/…` when asked.
Nothing else goes in.

`suggested_folders` is what the dialog fills in: every distinct folder this PC uses (where
downloads go, the finished downloads, Settings → Folders' lists, MediaForge's Series and Movies
folders), full Windows paths only, compared as `server_paths` does.

Logs give counts only: never a path, a pair or a folder.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import sqlite3
import tempfile
import zipfile
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from app import __version__
from app.config import AppPaths
from app.i18n import N_, t
from app.models import Settings
from app.services.playback import FolderLookup, LibraryFolders
from app.services.server_paths import PathPair, clean_pairs, folder_key
from app.services.settings import SettingsService

log = logging.getLogger(__name__)

# Settings → Updates & backup shows "Move to a server…" and "This PC's background work" only while
# this is True. Hidden for everyone until the Docker image is ready (the owner, 2026-11-22: "Yes
# hidden for everyone"); the server's import (app/server_import.py) works either way.
SERVER_MOVE_SHOWN = False

FORMAT = 1
MANIFEST = "manifest.json"
DATABASES = "databases"
PHONE = "phone"
POSTERS = "posters"
PHONE_FILES = ("certificate.pem", "key.pem")
FILE_PREFIX = "server-move-"
FILE_SUFFIX = ".zip"
PART_SUFFIX = ".part"
PLEX_PREFIX = "plex_"  # this PC's link to Plex: never in the file
CLIENT_ONLY = "client_only"  # this PC's switch, not the server's

NO_PAIR = N_(
    "Fill in where the server has at least one folder, like /media/series."
)
NOT_MADE = N_("The file couldn't be made. Is there enough free space?")


class ServerMoveError(Exception):
    """The file wasn't made; the message is for the user (through t())."""


@dataclass(frozen=True, slots=True)
class BundleCounts:
    databases: int
    pairs: int
    phone: bool
    posters: int


def _utc_now() -> datetime:
    return datetime.now(UTC)


def bundle_name(now: datetime) -> str:
    """`server-move-YYYY-MM-DD.zip`, the day as this PC's clock says it."""
    return f"{FILE_PREFIX}{now.astimezone():%Y-%m-%d}{FILE_SUFFIX}"


# -- the folders to fill in ---------------------------------------------------------------------


def suggested_folders(
    settings: Settings, forge_folders: LibraryFolders | None = None
) -> tuple[str, ...]:
    """The distinct full Windows folders this PC uses, in this order: where downloads go (films'
    own folder too), the finished downloads, Settings → Folders' film and series lists, then
    MediaForge's Series and Movies folders. The first spelling of a folder is kept."""
    candidates: list[str] = [str(settings.download_dir)]
    if settings.movie_download_dir is not None:
        candidates.append(str(settings.movie_download_dir))
    candidates.append(settings.subtitles_folder)
    candidates += settings.film_folders
    candidates += settings.series_folders
    if forge_folders is not None:
        candidates += (forge_folders.series, forge_folders.movies)
    seen: set[tuple[str, tuple[str, ...]]] = set()
    folders: list[str] = []
    for folder in candidates:
        key = folder_key(folder)
        if key is None or key in seen:
            continue
        seen.add(key)
        folders.append(folder.strip())
    return tuple(folders)


# -- the file -------------------------------------------------------------------------------------


async def make_bundle(
    paths: AppPaths,
    pairs: Iterable[PathPair],
    *,
    posters: bool,
    clock: Callable[[], datetime] = _utc_now,
) -> Path:
    """The move's file in the data folder (its path), made in a thread. ServerMoveError without
    a usable pair, or when it couldn't be made (nothing left behind then)."""
    cleaned = clean_pairs(pairs)
    if not cleaned:
        raise ServerMoveError(t(NO_PAIR))
    now = clock()
    target = paths.root / bundle_name(now)
    try:
        counts = await asyncio.to_thread(_write_bundle, paths, cleaned, posters, now, target)
    except (OSError, sqlite3.Error) as exc:
        log.warning("The server move's file couldn't be made (%s)", type(exc).__name__)
        raise ServerMoveError(t(NOT_MADE)) from None
    log.info(
        "The server move's file is made: %d databases, %d pairs, phone files %s, %d posters",
        counts.databases,
        counts.pairs,
        "in" if counts.phone else "out",
        counts.posters,
    )
    return target


def _write_bundle(
    paths: AppPaths, pairs: Sequence[PathPair], posters: bool, now: datetime, target: Path
) -> BundleCounts:
    part = target.with_name(target.name + PART_SUFFIX)
    try:
        with tempfile.TemporaryDirectory(prefix="airgrabber-move-") as scratch:
            with zipfile.ZipFile(part, "w", compression=zipfile.ZIP_DEFLATED) as bundle:
                manifest = {
                    "format": FORMAT,
                    "app_version": __version__,
                    "made_at": now.astimezone(UTC).isoformat(),
                    "pairs": [{"windows": p.windows, "server": p.server} for p in pairs],
                    "posters": posters,
                }
                bundle.writestr(MANIFEST, json.dumps(manifest, indent=2))
                databases = 0
                for source, without_plex in (
                    (paths.database, True),
                    (paths.forge / "forge.db", False),
                ):
                    if not source.is_file():
                        continue
                    copy = Path(scratch) / source.name
                    _copy_database(source, copy, without_plex=without_plex)
                    bundle.write(copy, f"{DATABASES}/{source.name}")
                    databases += 1
                phone_folder = paths.root / PHONE
                phone = all((phone_folder / name).is_file() for name in PHONE_FILES)
                if phone:
                    for name in PHONE_FILES:
                        bundle.write(phone_folder / name, f"{PHONE}/{name}")
                count = _write_posters(bundle, paths.posters) if posters else 0
        os.replace(part, target)
    except BaseException:
        part.unlink(missing_ok=True)
        raise
    return BundleCounts(databases=databases, pairs=len(pairs), phone=phone, posters=count)


def _copy_database(source: Path, target: Path, *, without_plex: bool) -> None:
    """A consistent copy through SQLite (right while the app has it open), one file (no WAL
    beside it); `without_plex`: its `plex_*` settings and `client_only` deleted, their bytes
    overwritten."""
    origin = sqlite3.connect(f"{source.as_uri()}?mode=ro", uri=True)
    try:
        copy = sqlite3.connect(target)
        try:
            origin.backup(copy)
            copy.execute("PRAGMA journal_mode = DELETE")
            if without_plex:
                copy.execute("PRAGMA secure_delete = ON")
                with copy:
                    copy.execute(
                        "DELETE FROM settings WHERE substr(key, 1, ?) = ? OR key = ?",
                        (len(PLEX_PREFIX), PLEX_PREFIX, CLIENT_ONLY),
                    )
        finally:
            copy.close()
    finally:
        origin.close()


def _write_posters(bundle: zipfile.ZipFile, folder: Path) -> int:
    if not folder.is_dir():
        return 0
    count = 0
    for file in sorted(folder.rglob("*")):
        if file.is_file():
            bundle.write(file, f"{POSTERS}/{file.relative_to(folder).as_posix()}")
            count += 1
    return count


# -- the service ----------------------------------------------------------------------------------


def shown(service: ServerMoveService) -> ServerMoveService | None:
    """What Settings gets: the service while SERVER_MOVE_SHOWN, else None (neither "Move to a
    server…" nor "This PC's background work" shows)."""
    return service if SERVER_MOVE_SHOWN else None


async def clear_hidden_client_only(settings: SettingsService) -> None:
    """At the start: `client_only` stored while its switch is hidden can't be meant, and nobody can switch
    it off (a friend's PC, 2026-12-28: AirGrabber's own Prowlarr never started). This PC does its own work."""
    if SERVER_MOVE_SHOWN or not settings.current.client_only:
        return
    await settings.update(client_only=False)
    log.info("This PC's background work was off while its switch is hidden: switched on again")


class ServerMoveService:
    """`services.server_move`: what the dialog fills in and the file it makes."""

    def __init__(
        self,
        paths: AppPaths,
        settings: SettingsService,
        forge_folders: FolderLookup | None = None,
        *,
        clock: Callable[[], datetime] = _utc_now,
    ) -> None:
        """`forge_folders`: MediaForge's Series and Movies folders (Forge started when asked);
        without it only AirGrabber's folders are suggested."""
        self._paths = paths
        self._settings = settings
        self._forge_folders = forge_folders
        self._clock = clock

    @property
    def data_folder(self) -> Path:
        return self._paths.root

    async def suggested(self) -> tuple[str, ...]:
        forge: LibraryFolders | None = None
        if self._forge_folders is not None:
            try:
                forge = await self._forge_folders()
            except Exception as exc:  # MediaForge's folders are a help, not a must
                log.warning("MediaForge's folders weren't read (%s)", type(exc).__name__)
        return suggested_folders(self._settings.current, forge)

    async def make(self, pairs: Iterable[PathPair], *, posters: bool) -> Path:
        return await make_bundle(self._paths, pairs, posters=posters, clock=self._clock)
