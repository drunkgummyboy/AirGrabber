"""What Plex says was watched of each title, kept in memory for the "For you" rows (app/services/phone/for_you.py).

Plex's marks belong to the Plex account AirGrabber is signed in with, not to one AirGrabber person (Continue
watching is the same: Plex's list for every device). They come with the section listing every Plex check
already reads (`PlexService.subscribe_watched`), so this costs no request; nothing is stored, and until the
first check after a start a title's state is unknown (never "unwatched"). Logs: nothing.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime

from app.models.plex import PlexTitle


@dataclass(frozen=True, slots=True)
class WatchCount:
    """A title's watched count: a show's episodes watched of its `total`, a film 1 of 1; when it was last watched."""

    viewed: int
    total: int
    last: datetime | None = None


@dataclass(frozen=True, slots=True)
class PlaceCount:
    """What one person's own places say of a folder library title: videos watched, videos left halfway
    (a place, not watched), and when the newest of them last changed."""

    viewed: int
    partial: int
    last: datetime | None = None


class WatchBook:
    def __init__(self) -> None:
        self._counts: dict[str, WatchCount] = {}

    def use_plex(self, counts: Mapping[str, tuple[int, int, int | None]]) -> None:
        """Every title's count by its key, as the last check read it (nothing: Plex was disconnected)."""
        self._counts = {
            key: WatchCount(viewed, total, datetime.fromtimestamp(last, UTC) if last else None)
            for key, (viewed, total, last) in counts.items()
        }

    @property
    def known(self) -> bool:
        """Plex has told its marks (a check since the start, Plex still connected)."""
        return bool(self._counts)

    def of(self, title: PlexTitle) -> WatchCount | None:
        """The title's count, or None when Plex hasn't said (yet)."""
        return self._counts.get(title.key)
