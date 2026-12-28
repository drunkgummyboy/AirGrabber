"""Taking a download out of qBittorrent once MediaForge has moved it into the library (owner 2026-12-28, "Yes,
take it out").

A finished download that MediaForge moved out of its folder is left in qBittorrent as a task with missing files
("missingFiles"): clutter, and a task that never seeds. So the task is taken out, with its files untouched
(`RemoteDownloads.remove`, qBittorrent's `deleteFiles=false`; nothing here ever deletes a file), and only when all
of this holds:

- the program in use is qBittorrent (Transmission and Download Station stay as they are);
- the download is one of AirGrabber's own grabs, found by the info hash stored with it in the download history:
  never by a name, so a link pasted by hand or a torrent added in qBittorrent itself is never touched;
- qBittorrent has it complete, and every video in it (a "sample" or an extra is no video: nfo, subtitles,
  pictures) was moved by MediaForge: a move record whose source ends with that file's path inside the torrent, made
  after the grab, of its kind, into a library folder (never into a folder a rule watches: a Stays rule's sorted file
  is still the torrent's), and the source no longer there (a copy that stayed means the torrent still seeds it). A
  move that Undo took back has no record, a file that is held or failed has none: the torrent stays. A season pack
  moved in several runs goes only after the last video. "No longer there" is believed only while the watched folder
  the file was moved out of answers that it is there itself: a share that is off says "not there" for the file as for
  everything in it, and that is no proof of a move.

qBittorrent out of reach, or a disk that doesn't answer in time, means "not yet": the next pass tries again (every
PASS_EVERY_S, a move in MediaForge, and each start), quietly. What was taken out is kept in
`<data>/moved-cleanup.json` (`TakenOut`: hashes and times, this PC's, never in a backup), so the same hash that comes
back is left to its owner, and the Downloads page goes on showing the grab as finished (`took_out`,
DownloadStatusService's `taken_out`: its missing task isn't "gone", not a problem). Undo in MediaForge puts the files
back and nothing else: the torrent isn't added again and nothing is fetched again (the history still says grabbed).
Old entries are not cleaned up: only grabs of the last KEEP_DAYS days are looked at.

Logs: counts only, never a hash, name, title or path.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import os
import re
from collections.abc import Awaitable, Callable, Iterable, Sequence
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from app.database import HistoryRepository
from app.forge.models.moves import MoveRecord
from app.health import RECORD
from app.models import DownloadMode, DownloadRecord, DownloadState, MediaType, RemoteKind, RemoteTask
from app.services.download_status import MOVE_SLACK, ForgeLookup, ForgeMoves, _aware, move_folders
from app.services.remote import FilesUnknown, RemoteError
from app.services.remote_downloads import RemoteDownloads
from app.services.settings import SettingsService
from app.services.subtitle_files import VIDEO_EXTENSIONS

log = logging.getLogger(__name__)

FILE = "moved-cleanup.json"
PASS_EVERY_S = 900.0  # a pass at least this often (a move in MediaForge makes one sooner)
SETTLE_S = 20.0  # after a move in MediaForge: its run may still be moving the rest
KEEP_DAYS = 120  # only grabs of the last days are looked at
LOOK_AT = 300  # the newest grabs of the history looked at
DISK_TIMEOUT_S = 10.0  # a source's existence is asked of the disk for this long
TAKEN_KEPT = timedelta(days=400)
TAKEN_MAX = 5000

_SAMPLE = re.compile(r"(?<![a-z0-9])samples?(?![a-z0-9])", re.IGNORECASE)

StillThere = Callable[[Path], Awaitable[bool | None]]  # None: the disk didn't answer (tests: fakes)
Sleep = Callable[[float], Awaitable[None]]


class TakenOut:
    """The info hashes taken out of qBittorrent (newest kept, at most TAKEN_MAX, for TAKEN_KEPT), in a file of their
    own: hashes and times only."""

    def __init__(self, path: Path, *, now: Callable[[], datetime] = lambda: datetime.now(UTC)) -> None:
        self._path = path
        self._now = now
        self._items: dict[str, datetime] = self._load()

    def has(self, info_hash: str | None) -> bool:
        return info_hash is not None and info_hash.casefold() in self._items

    def add(self, hashes: Iterable[str]) -> None:
        now = self._now()
        for key in hashes:
            self._items[key.casefold()] = now
        newest = sorted(self._items.items(), key=lambda item: item[1], reverse=True)[:TAKEN_MAX]
        self._items = dict(newest)
        self._save()

    def _load(self) -> dict[str, datetime]:
        try:
            data: Any = json.loads(self._path.read_text(encoding="utf-8"))
            rows = data["taken"]
        except (OSError, ValueError, KeyError, TypeError):
            return {}
        found: dict[str, datetime] = {}
        now = self._now()
        for row in rows if isinstance(rows, list) else ():
            try:
                key, at = row["hash"], datetime.fromisoformat(row["at"])
            except (KeyError, TypeError, ValueError):
                continue
            if isinstance(key, str) and key and at.tzinfo is not None and now - at < TAKEN_KEPT:
                found[key.casefold()] = at
        return found

    def _save(self) -> None:
        body = {"taken": [{"hash": key, "at": at.isoformat()} for key, at in self._items.items()]}
        temporary = self._path.with_name(self._path.name + ".tmp")
        try:
            temporary.write_text(json.dumps(body), encoding="utf-8")
            os.replace(temporary, self._path)
        except OSError:
            log.info("Moved clean-up: the list couldn't be saved")


def _parts(path: str | Path) -> tuple[str, ...]:
    """A path folder by folder as Windows compares it (case, either slash)."""
    text = str(path).replace("\\", "/")
    return tuple(os.path.normcase(part) for part in text.split("/") if part)


def _inside(path: Path, folders: Iterable[str]) -> bool:
    mine = _parts(path)
    for folder in folders:
        theirs = _parts(folder)
        if theirs and len(mine) > len(theirs) and mine[: len(theirs)] == theirs:
            return True
    return False


def is_video(path: str) -> bool:
    """A file of a torrent that is a video to be moved: a video suffix, no "sample" in any part of its path."""
    name = path.replace("\\", "/").rsplit("/", 1)[-1]
    suffix = os.path.splitext(name)[1].casefold()
    return suffix in VIDEO_EXTENSIONS and not _SAMPLE.search(path.replace("\\", "/"))


async def _exists(path: Path) -> bool | None:
    try:
        return await asyncio.wait_for(asyncio.to_thread(path.exists), DISK_TIMEOUT_S)
    except (TimeoutError, OSError):
        return None


class MovedCleanup:
    """`services.moved_cleanup`: `run` (the loop, background.py's "moved-cleanup"), `check` (one pass), `took_out`."""

    def __init__(
        self,
        remote: RemoteDownloads,
        settings: SettingsService,
        history: HistoryRepository,
        forge: ForgeLookup,
        taken: TakenOut,
        *,
        now: Callable[[], datetime] = lambda: datetime.now(UTC),
        still_there: StillThere | None = None,
        sleep: Sleep | None = None,
    ) -> None:
        self._remote = remote
        self._settings = settings
        self._history = history
        self._forge = forge
        self._taken = taken
        self._now = now
        self._still_there: StillThere = still_there if still_there is not None else _exists
        self._sleep: Sleep = sleep if sleep is not None else self._wait
        self._wake = asyncio.Event()
        self._watched: object | None = None  # the move records listened to
        self._unwatch: Callable[[], None] | None = None

    def took_out(self, info_hash: str | None) -> bool:
        """This download was taken out of qBittorrent by a pass (the Downloads page shows it as finished)."""
        return self._taken.has(info_hash)

    async def run(self) -> None:
        while True:
            self._wake.clear()
            try:
                with RECORD.loop_run("moved-cleanup"):
                    await self.check()
            except Exception:
                log.exception("Moved clean-up: a pass failed")
            await self._sleep(PASS_EVERY_S)

    async def _wait(self, seconds: float) -> None:
        with contextlib.suppress(TimeoutError):
            async with asyncio.timeout(seconds):
                await self._wake.wait()
            await asyncio.sleep(SETTLE_S)

    def _listen(self, forge: ForgeMoves) -> None:
        if forge.records is self._watched:
            return
        if self._unwatch is not None:
            self._unwatch()
        self._watched = forge.records
        self._unwatch = forge.records.subscribe(self._wake.set)

    # -- one pass -------------------------------------------------------------------------------

    async def check(self) -> int:
        """One pass: the downloads taken out of qBittorrent now (how many). Never raises for qBittorrent being
        out of reach."""
        settings = self._settings.current
        if (
            settings.remote_kind is not RemoteKind.QBITTORRENT
            or settings.download_mode is DownloadMode.APP
            or not settings.remote_configured
        ):
            return 0
        forge = self._forge()
        if forge is None:
            return 0
        self._listen(forge)
        grabs = await self._grabs(settings.remote_kind.program)
        if not grabs:
            return 0
        folders = move_folders(settings.subtitles_folder, forge.watch_folders)
        moves: list[MoveRecord] = []
        for folder in folders:
            moves.extend(await forge.records.moves_from(folder))
        if not moves:
            return 0
        try:
            status = await self._remote.status(list(grabs))
        except RemoteError:
            log.info("Moved clean-up: qBittorrent can't be reached, tried again later")
            return 0
        removable: list[RemoteTask] = []
        for task in status.tasks:
            record = grabs.get(task.info_hash or "")
            if record is None or task.state is not DownloadState.READY or task.progress < 1.0:
                continue
            try:
                paths = await self._remote.file_paths(task)
            except FilesUnknown:
                continue
            except RemoteError:
                log.info("Moved clean-up: qBittorrent can't be reached, tried again later")
                return 0
            if paths and await self._all_moved(record, paths, moves, forge, folders):
                removable.append(task)
        if not removable:
            return 0
        try:
            await self._remote.remove([task.task_id or task.info_hash or "" for task in removable])
        except RemoteError:
            log.info("Moved clean-up: qBittorrent couldn't take them out, tried again later")
            return 0
        self._taken.add(task.info_hash or "" for task in removable)
        log.info("Moved clean-up: %d moved download(s) taken out of qBittorrent", len(removable))
        return len(removable)

    async def _grabs(self, program: str) -> dict[str, DownloadRecord]:
        """AirGrabber's own grabs of the last KEEP_DAYS days sent to `program` with a stored hash, not taken out
        already, by hash (the earliest grab of a hash)."""
        since = self._now() - timedelta(days=KEEP_DAYS)
        found: dict[str, DownloadRecord] = {}
        for record in await self._history.recent(LOOK_AT):
            key = record.info_hash
            if (
                not key
                or record.saved_path != program
                or record.downloaded_at < since
                or self._taken.has(key)
            ):
                continue
            known = found.get(key)
            if known is None or record.downloaded_at < known.downloaded_at:
                found[key] = record
        return found

    async def _all_moved(
        self,
        record: DownloadRecord,
        paths: Sequence[str],
        moves: Sequence[MoveRecord],
        forge: ForgeMoves,
        folders: Sequence[Path],
    ) -> bool:
        """Every video among `paths` has a move of MediaForge's that left nothing behind (and there is a video)."""
        videos = [path for path in paths if is_video(path)]
        if not videos:
            return False
        kind = "movie" if record.media_type is MediaType.MOVIE else "episode"
        fitting = [
            move
            for move in moves
            if move.kind == kind
            and _aware(move.moved_at) >= record.downloaded_at - MOVE_SLACK
            and (record.media_type is not MediaType.MOVIE or move.tmdb_id in (None, record.media_id))
            and _inside(move.target, forge.library_folders)
            and not _inside(move.target, forge.watch_folders)
        ]
        for video in videos:
            tail = _parts(video)
            found = next((move for move in fitting if _parts(move.source)[-len(tail) :] == tail), None)
            if found is None:
                return False
            if not await self._gone(found.source, folders):
                return False  # a copy that stayed, or a disk that didn't answer
        return True

    async def _gone(self, source: Path, folders: Sequence[Path]) -> bool:
        """The source file is no longer there, and its watched folder answers that it is: only then is it gone.
        Anything else (the file there, no answer, the folder not answering or not found) is "not yet"."""
        if await self._still_there(source) is not False:
            return False
        home = next((folder for folder in folders if _inside(source, [str(folder)])), None)
        return home is not None and await self._still_there(home) is True
