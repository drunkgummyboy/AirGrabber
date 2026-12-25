"""Journey cards the person sent away ("Stop looking" on a refused release; 4.2.1).

A release that held a program is removed and its grab leaves the history, so the card the journey
shows for it (`Title.stuck` "refused") stands on the kept `program_caught` notice alone (7 days) and has
no row to remove. "Stop looking" writes down here, per title key, when it was tapped: the card stays
away until that title is refused again (a newer notice). Nothing else is touched: the follow, the
automatic downloads and the refused hash stay as they are. Kept KEPT_FOR in
`<data>/journey-dismissed.json` (this PC's, no database, never in a backup): title keys and times, no
name or path. Stdlib only; logs nothing but a failure's type.
"""

from __future__ import annotations

import json
import logging
import os
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path

log = logging.getLogger(__name__)

DISMISSED_FILE = "journey-dismissed.json"  # in <data>
KEPT_FOR = timedelta(days=7)  # as long as the notice a card stands on
MOST = 200


class JourneyDismissed:
    def __init__(
        self, path: Path | None, *, now: Callable[[], datetime] = lambda: datetime.now(UTC)
    ) -> None:
        """`path`: the file they are kept in (None: in memory only)."""
        self._path = path
        self._now = now
        self._at: dict[str, datetime] = self._load()

    def covers(self, key: str, at: datetime) -> bool:
        """The person sent away `key`'s card at or after `at` (the time of the notice it stands on)."""
        gone = self._at.get(key)
        return gone is not None and at <= gone

    def drop(self, key: str) -> None:
        self._at[key] = self._now()
        self._save()

    def _load(self) -> dict[str, datetime]:
        if self._path is None:
            return {}
        try:
            data = json.loads(self._path.read_text(encoding="utf-8"))
            return {str(k): datetime.fromisoformat(v).astimezone(UTC) for k, v in data.items()}
        except FileNotFoundError:
            return {}
        except (OSError, ValueError, TypeError, AttributeError) as exc:
            log.info("The list of sent-away cards can't be read (%s)", type(exc).__name__)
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
            log.info("The list of sent-away cards wasn't kept (%s)", type(exc).__name__)
