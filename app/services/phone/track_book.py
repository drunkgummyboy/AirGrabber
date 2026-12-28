"""The sound and subtitle languages inside a folder video, read in the background (docs/companion/
2026-12-27-tv-people-and-cards-contract.md, section 5; `GET /v1/play/{key}/tracks`).

Only for a file somebody asked about (`ask`, from the tracks route: no sweep of the library), one ffprobe at a time
(the existing QUICK_PROBE_S cap, `CastStreams.quick_streams`), never waited for: the route answers with what is
known and `ask`s for the rest, a later answer has it. A share asleep, no video tools or a failed read is simply
unknown, and the file isn't tried again for RETRY_AFTER_S. Kept by the file's size and time in
`<data>/play-tracks.json`: this PC's own cache (no database, no migration, never in a backup), under a hash of the
path, so no path or name is in it. At most MOST_FILES; the oldest go first. Logs give counts only.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import os
import time
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

from app.models.plex import PlexTrack, PlexTracks
from app.services.phone.play_tracks import tracks_from_probe

log = logging.getLogger(__name__)

TRACKS_FILE = "play-tracks.json"  # in the data folder
FILE_VERSION = 1
MOST_FILES = 1000
RETRY_AFTER_S = 600.0

Probe = Callable[[Path], Awaitable[dict[str, Any] | None]]


def _key(path: Path) -> str:
    return hashlib.sha256(str(path).encode("utf-8", "surrogatepass")).hexdigest()[:32]


class TrackBook:
    def __init__(
        self, probe: Probe, *, path: Path | None = None, clock: Callable[[], float] = time.monotonic
    ) -> None:
        """`probe`: ffprobe's JSON of a file, None when it couldn't say (CastStreams.quick_streams). `path`: the
        cache file (None: in memory only). `clock`: for tests."""
        self._probe = probe
        self._path = path
        self._clock = clock
        # key -> (size, mtime_ns, tracks); oldest first
        self._known: dict[str, tuple[int, int, PlexTracks]] = {}
        self._tried: dict[str, float] = {}
        self._reading: dict[str, asyncio.Task[None]] = {}
        self._one_at_a_time = asyncio.Lock()
        self._load()

    async def aclose(self) -> None:
        """Stop the reads still on their way and keep what is known."""
        running = list(self._reading.values())
        for task in running:
            task.cancel()
        await asyncio.gather(*running, return_exceptions=True)
        self._save()

    async def settle(self) -> None:
        """Wait until every read asked for is over (tests)."""
        while self._reading:
            await asyncio.gather(*list(self._reading.values()), return_exceptions=True)

    def known(self, path: Path, size: int, mtime_ns: int) -> PlexTracks | None:
        """The file's tracks when they were read for this very size and time; the file's size is in them."""
        found = self._known.get(_key(path))
        if found is None or found[0] != size or found[1] != mtime_ns:
            return None
        return found[2].model_copy(update={"size": size})

    def reading(self, path: Path) -> bool:
        """A read of this file is on its way."""
        return _key(path) in self._reading

    def ask(self, path: Path, size: int, mtime_ns: int) -> None:
        """Start reading the file's tracks unless they are known, a read of it is on its way, or it failed lately.
        Returns at once."""
        key = _key(path)
        if self.known(path, size, mtime_ns) is not None or key in self._reading:
            return
        failed = self._tried.get(key)
        if failed is not None and self._clock() - failed < RETRY_AFTER_S:
            return
        try:
            task = asyncio.get_running_loop().create_task(self._read(key, path, size, mtime_ns))
        except RuntimeError:
            return
        self._reading[key] = task
        task.add_done_callback(lambda _task: self._reading.pop(key, None))

    async def _read(self, key: str, path: Path, size: int, mtime_ns: int) -> None:
        async with self._one_at_a_time:
            try:
                data = await self._probe(path)
            except (OSError, TimeoutError, ValueError) as exc:
                log.info("Tracks: a file's tracks weren't read (%s)", type(exc).__name__)
                data = None
        found = tracks_from_probe(data)
        if found is None:
            self._tried[key] = self._clock()
            return
        self._known.pop(key, None)
        self._known[key] = (size, mtime_ns, found.model_copy(update={"size": None}))
        while len(self._known) > MOST_FILES:
            del self._known[next(iter(self._known))]
        log.info("Tracks: read a file's tracks (%d sound, %d subtitles)", len(found.audio), len(found.subtitles))
        self._save()

    # -- the cache file --------------------------------------------------------------------------

    def _load(self) -> None:
        if self._path is None:
            return
        try:
            raw = json.loads(self._path.read_bytes())
            files = raw.get("files") if isinstance(raw, dict) and raw.get("version") == FILE_VERSION else None
            for key, row in (files.items() if isinstance(files, dict) else ()):
                self._known[str(key)] = _row(row)
        except (OSError, ValueError, TypeError):
            self._known.clear()

    def _save(self) -> None:
        if self._path is None:
            return
        body = {
            "version": FILE_VERSION,
            "files": {
                key: [
                    size,
                    mtime,
                    [[one.language, one.default] for one in tracks.audio],
                    [[one.language, one.forced, one.default] for one in tracks.subtitles],
                ]
                for key, (size, mtime, tracks) in self._known.items()
            },
        }
        try:
            part = self._path.with_name(self._path.name + ".part")
            part.write_text(json.dumps(body), encoding="utf-8")
            os.replace(part, self._path)
        except OSError:
            log.info("Tracks: could not keep the tracks file")


def _row(row: Any) -> tuple[int, int, PlexTracks]:
    size, mtime, audio, subtitles = row  # a bad row raises: the whole file is then ignored
    if isinstance(size, bool) or isinstance(mtime, bool) or not isinstance(size, int) or not isinstance(mtime, int):
        raise ValueError("size")
    return (
        size,
        mtime,
        PlexTracks(
            audio=tuple(PlexTrack(language=str(lang), default=bool(mark)) for lang, mark in audio),
            subtitles=tuple(
                PlexTrack(language=str(lang), forced=bool(forced), default=bool(default))
                for lang, forced, default in subtitles
            ),
        ),
    )
