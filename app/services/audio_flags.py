"""Videos that start in a language nobody asked for (owner, 2026-12-21: "English first").

MediaForge's file check reads each video it renames (app/forge/core/file_check.py) and says here how
its sound starts; the download journey flags the download it came from (DownloadStatusService sets
`MovedTo.other_audio`), and "keep it" forgets it. Kept KEPT_DAYS in `<data>/audio-flags.json` (this
PC's, no database, never in a backup), at most MOST of them, by a hash of the video's path: the
file holds no name or path. "Choose another…" on a flagged video also marks it (`ask_swap`, for
SWAP_HOURS, 14 days: a slow download must not bring the question back): app/services/english_swap.py reads
that mark. A flag with English in it shows no card and tells nobody (owner 2026-12-29: a file with English
in it plays in English). Stdlib only; logs nothing but a failure's type.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
from collections.abc import Callable, Iterable
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from pathlib import Path

log = logging.getLogger(__name__)

AUDIO_FLAGS_FILE = "audio-flags.json"  # in <data>
KEPT_DAYS = 30  # the Downloads page's own reach
MOST = 500
SWAP_HOURS = 14 * 24  # how long a "choose another" waits for its new copy to be sorted (like by_hand)


@dataclass(frozen=True, slots=True)
class AudioFlag:
    language: str  # the base code of the sound that plays first ("it", "cs")
    english: bool  # English is among its tracks too
    at: datetime
    swap_at: datetime | None = None  # "choose another…" was tapped on it (app/services/english_swap.py)


class AudioFlags:
    def __init__(
        self, path: Path | None, *, now: Callable[[], datetime] = lambda: datetime.now(UTC)
    ) -> None:
        """`path`: the file they are kept in (None: in memory only)."""
        self._path = path
        self._now = now
        self._listeners: list[Callable[[], object]] = []
        self._flags: dict[str, AudioFlag] = self._load()

    @staticmethod
    def key(video: Path) -> str:
        """What a video is known by: a hash of its path, the same for any casing on Windows."""
        text = os.path.normcase(os.path.normpath(str(video)))
        return hashlib.sha256(text.encode("utf-8", "surrogatepass")).hexdigest()[:32]

    def of(self, key: str) -> AudioFlag | None:
        flag = self._flags.get(key)
        if flag is None or self._now() - flag.at > timedelta(days=KEPT_DAYS):
            return None
        return flag

    def card_of(self, key: str) -> AudioFlag | None:
        """The flag that asks the person something: one with English in it asks nothing (the file
        plays in English; owner 2026-12-29), however old."""
        flag = self.of(key)
        return None if flag is None or flag.english else flag

    def heard(self, video: Path, language: str | None, english: bool) -> None:
        """`video` was read: its sound starts in `language` (None: nothing wrong)."""
        key = self.key(video)
        if language is None:
            self.forget(key)
            return
        old = self.of(key)
        asked = old is not None and old.swap_at is not None  # the person picked this one's replacement
        if asked and english:
            # The new video has English in it: the person has just answered that question.
            self.forget(key)
            return
        if old is not None and (old.language, old.english) == (language, english):
            if asked:  # read again after the pick: `replaced` must keep it
                self._flags[key] = replace(old, at=self._now())
                self._save()
            return
        swap_at = old.swap_at if old is not None else None  # `replaced` tells the new one by it
        self._flags[key] = AudioFlag(language, english, self._now(), swap_at)
        self._changed(visible=not english or (old is not None and not old.english))

    def ask_swap(self, keys: Iterable[str]) -> None:
        """The person chose another release for these flagged videos: the new copy may take the
        old one's place by itself (for SWAP_HOURS). Changes nothing a card shows, so nobody is told."""
        moved = False
        for key in keys:
            flag = self.of(key)
            if flag is not None:
                self._flags[key] = replace(flag, swap_at=self._now())
                moved = True
        if moved:
            self._save()

    def swap_asked(self, key: str) -> bool:
        flag = self.of(key)
        if flag is None or flag.swap_at is None:
            return False
        return self._now() - flag.swap_at <= timedelta(hours=SWAP_HOURS)

    def cancel_swap(self, key: str) -> None:
        flag = self.of(key)
        if flag is not None and flag.swap_at is not None:
            self._flags[key] = replace(flag, swap_at=None)
            self._save()

    def forget(self, key: str) -> bool:
        gone = self._flags.pop(key, None)
        if gone is None:
            return False
        self._changed(visible=not gone.english)
        return True

    def replaced(self, key: str) -> bool:
        """The video under `key` was moved aside for its replacement. A flag the replacement itself
        made (read after the pick: the new video mostly has the old one's path) stays, its mark used
        up; any other is forgotten. True when something was forgotten."""
        flag = self.of(key)
        if flag is not None and flag.swap_at is not None and flag.at > flag.swap_at:
            self._flags[key] = replace(flag, swap_at=None)
            self._save()
            return False
        return self.forget(key)

    def subscribe(self, listener: Callable[[], object]) -> None:
        """Call `listener` whenever what is known changes."""
        self._listeners.append(listener)

    def _changed(self, *, visible: bool = True) -> None:
        """`visible`: a card comes or goes (a flag with English in it shows none: nobody is told)."""
        self._save()
        if not visible:
            return
        for listener in list(self._listeners):
            listener()

    def _load(self) -> dict[str, AudioFlag]:
        if self._path is None:
            return {}
        flags: dict[str, AudioFlag] = {}
        try:
            data = json.loads(self._path.read_text(encoding="utf-8"))
            for key, (language, english, at, *swap) in data.items():
                flags[str(key)] = AudioFlag(
                    str(language),
                    bool(english),
                    datetime.fromisoformat(at).astimezone(UTC),
                    datetime.fromisoformat(swap[0]).astimezone(UTC) if swap and swap[0] else None,
                )
        except FileNotFoundError:
            pass
        except (OSError, ValueError, TypeError, AttributeError) as exc:
            log.info("The list of videos in another language can't be read (%s)", type(exc).__name__)
            return {}
        return flags

    def _save(self) -> None:
        since = self._now() - timedelta(days=KEPT_DAYS)
        newest = sorted(
            (item for item in self._flags.items() if item[1].at >= since),
            key=lambda item: item[1].at,
            reverse=True,
        )[:MOST]
        self._flags = dict(newest)
        if self._path is None:
            return
        data = {
            k: [f.language, f.english, f.at.isoformat(), f.swap_at.isoformat() if f.swap_at else None]
            for k, f in newest
        }
        try:
            self._path.parent.mkdir(parents=True, exist_ok=True)
            temporary = self._path.with_name(self._path.name + ".new")
            temporary.write_text(json.dumps(data), encoding="utf-8")
            os.replace(temporary, self._path)
        except OSError as exc:
            log.info("The list of videos in another language wasn't kept (%s)", type(exc).__name__)
