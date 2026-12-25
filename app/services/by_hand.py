"""Which titles the person picked a download for themselves (owner 2026-12-25, "Replace if I chose it").

An upgraded film or episode takes its old copy's place by itself only when the person chose that
download (app/forge/core/upgrade.py; the lookup is app/services/old_copies.py). `DownloadService.grab`
tells here when a grab came from a person: a chosen release (the PC's picker, `POST /v1/grab`,
"Choose another…") or their own Download / Download again click. Automatic downloads never do.

What is written down is the *title* ("movie:<tmdb id>", "episode:<show id>:<season>:<episode>", the
journey's keys; a season pack is its season), not a grab: the history has no such column, and a
stuck download that is swapped for another release of the same title (app/services/download_again.py)
is the same title, so the choice carries over by itself. Kept KEPT_FOR in `<data>/by-hand.json`
(this PC's, no database, never in a backup), at most MOST titles: keys and times, no name or path.
An unknown title is not by hand. Stdlib only; logs nothing but a failure's type.
"""

from __future__ import annotations

import json
import logging
import os
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path

from app.models import GrabTarget, MediaType

log = logging.getLogger(__name__)

BY_HAND_FILE = "by-hand.json"  # in <data>
KEPT_FOR = timedelta(days=14)  # a download is sorted within hours; a chosen one is not remembered for ever
MOST = 500


def title_of(target: GrabTarget) -> str:
    """The key of what a grab was for: a film, an episode, or (no episode) a season."""
    if target.media_type is MediaType.MOVIE:
        return f"movie:{target.media_id}"
    if target.episode is None:
        return f"season:{target.media_id}:{target.season}"
    return f"episode:{target.media_id}:{target.season}:{target.episode}"


class ByHand:
    def __init__(
        self, path: Path | None, *, now: Callable[[], datetime] = lambda: datetime.now(UTC)
    ) -> None:
        """`path`: the file the titles are kept in (None: in memory only)."""
        self._path = path
        self._now = now
        self._at: dict[str, datetime] = self._load()

    def mark(self, target: GrabTarget) -> None:
        """The person picked a download for `target`."""
        self._at[title_of(target)] = self._now()
        self._save()

    def chosen(self, key: str) -> bool:
        """The person picked a download for this title (a key as `title_of` writes it) lately."""
        at = self._at.get(key)
        return at is not None and self._now() - at <= KEPT_FOR

    def keys(self) -> list[str]:
        """Every title picked lately."""
        return [key for key in self._at if self.chosen(key)]

    def _load(self) -> dict[str, datetime]:
        if self._path is None:
            return {}
        try:
            data = json.loads(self._path.read_text(encoding="utf-8"))
            return {str(k): datetime.fromisoformat(v).astimezone(UTC) for k, v in data.items()}
        except FileNotFoundError:
            return {}
        except (OSError, ValueError, TypeError, AttributeError) as exc:
            log.info("The list of titles picked by hand can't be read (%s)", type(exc).__name__)
            return {}

    def _save(self) -> None:
        since = self._now() - KEPT_FOR
        newest = sorted(
            (item for item in self._at.items() if item[1] >= since),
            key=lambda item: item[1],
            reverse=True,
        )[:MOST]
        self._at = dict(newest)
        if self._path is None:
            return
        try:
            self._path.parent.mkdir(parents=True, exist_ok=True)
            temporary = self._path.with_name(self._path.name + ".new")
            temporary.write_text(
                json.dumps({k: v.isoformat() for k, v in newest}), encoding="utf-8"
            )
            os.replace(temporary, self._path)
        except OSError as exc:
            log.info("The list of titles picked by hand wasn't kept (%s)", type(exc).__name__)
