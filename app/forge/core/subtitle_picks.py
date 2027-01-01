"""Which OpenSubtitles files AirGrabber fetched for a video, so "find other subtitles" never takes the
same one twice (docs/companion/2026-12-29-other-subtitles-contract.md, part 2).

Kept in `<data>/subtitle-picks.json` (this PC's: no database, never in a backup): a hash of the video's
path (never the path or its name), the file ids and the time of the last pick; at most MOST_VIDEOS
videos, the longest unused forgotten first. A file that can't be read is an empty one; a folder that
can't be written keeps the picks in memory for this run. Blocking (a few bytes); callers use a thread.
Stdlib only; logs nothing but a failure's type.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import threading
import time
from collections.abc import Callable
from pathlib import Path

log = logging.getLogger(__name__)

PICKS_FILE = "subtitle-picks.json"  # in <data>
MOST_VIDEOS = 500
MOST_IDS = 50  # per video: five slots, so this is far more than ever asked for


def video_key(video: Path) -> str:
    """A hash of the video's place: what is written down instead of its path."""
    place = os.path.normcase(os.path.abspath(video))
    return hashlib.sha256(place.encode("utf-8", "surrogatepass")).hexdigest()[:20]


class SubtitlePicks:
    def __init__(self, path: Path | None, *, clock: Callable[[], float] = time.time) -> None:
        """`path`: the file the picks are kept in (None: in memory only)."""
        self._path = path
        self._clock = clock
        self._lock = threading.Lock()
        self._videos: dict[str, dict[str, object]] = self._load()

    def used(self, video: Path) -> frozenset[int]:
        """The file ids fetched for `video` before."""
        with self._lock:
            entry = self._videos.get(video_key(video))
            return frozenset(self._ids(entry)) if entry is not None else frozenset()

    def add(self, video: Path, file_id: int) -> None:
        """`file_id` was fetched for `video` (now)."""
        with self._lock:
            key = video_key(video)
            ids = self._ids(self._videos.get(key))
            if file_id not in ids:
                ids.append(file_id)
            self._videos[key] = {"ids": ids[-MOST_IDS:], "at": self._clock()}
            if len(self._videos) > MOST_VIDEOS:
                oldest = sorted(self._videos, key=lambda k: self._at(self._videos[k]))
                for stale in oldest[: len(self._videos) - MOST_VIDEOS]:
                    del self._videos[stale]
            self._save()

    @staticmethod
    def _ids(entry: dict[str, object] | None) -> list[int]:
        raw = entry.get("ids") if entry is not None else None
        if not isinstance(raw, list):
            return []
        return [one for one in raw if isinstance(one, int) and not isinstance(one, bool)]

    @staticmethod
    def _at(entry: dict[str, object]) -> float:
        at = entry.get("at")
        return float(at) if isinstance(at, (int, float)) and not isinstance(at, bool) else 0.0

    def _load(self) -> dict[str, dict[str, object]]:
        if self._path is None:
            return {}
        try:
            data = json.loads(self._path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}
        videos = data.get("videos") if isinstance(data, dict) else None
        if not isinstance(videos, dict):
            return {}
        return {k: v for k, v in videos.items() if isinstance(k, str) and isinstance(v, dict)}

    def _save(self) -> None:
        if self._path is None:
            return
        temporary = self._path.with_name(f"{self._path.name}.{os.getpid()}.tmp")
        try:
            temporary.write_text(json.dumps({"videos": self._videos}), encoding="utf-8")
            os.replace(temporary, self._path)
        except OSError as exc:
            log.warning("Subtitle picks couldn't be saved (%s)", type(exc).__name__)
            try:
                temporary.unlink(missing_ok=True)
            except OSError:
                pass
