"""The seasons a season pack's release name says it holds ("Show S01-S03 1080p", "Seasons 1-4").

A pack is recorded under one season (the one it was grabbed for), but a release named for a range
holds every season in it. Stdlib only: `app/database.py` registers `covers` as an SQL function
and `DownloadRecord.seasons` reads `seasons_of`, so every reader of the download history decides
"covered by a pack" the same way (owner's Tulsa King, 2026-12-19). Only a range that includes
the recorded season counts (an "S01-S03" pack grabbed for season 5 is read as season 5 alone),
and a range is at most MAX_SEASONS wide.
"""

from __future__ import annotations

import re

MAX_SEASONS = 30

# "S01-S03", "S1-S4", "S01-03", "S01 - S03", "S01~S03" (not "S01E01-E05": no 'E' after the number).
_SHORT = re.compile(r"(?<![A-Za-z0-9])S(\d{1,2})\s*[-–~]\s*S?(\d{1,2})(?!\d|E\d)", re.IGNORECASE)
# "Seasons 1-4", "Season 1 to 3", "Seasons 1 - 3".
_LONG = re.compile(
    r"(?<![A-Za-z])Seasons?[\s._]*(\d{1,2})[\s._]*(?:-|–|~|to)[\s._]*(?:Seasons?[\s._]*)?(\d{1,2})(?!\d)",
    re.IGNORECASE,
)


def seasons_of(release_title: str, season: int) -> tuple[int, ...]:
    """The seasons a pack recorded under `season` holds: `season` alone unless the release name
    gives a range that includes it."""
    for pattern in (_SHORT, _LONG):
        for match in pattern.finditer(release_title):
            first, last = int(match.group(1)), int(match.group(2))
            if first <= season <= last and last - first < MAX_SEASONS:
                return tuple(range(first, last + 1))
    return (season,)


def covers(release_title: str | None, recorded: int | None, season: int | None) -> int:
    """SQL's twin of `seasons_of`: 1 when a pack recorded under `recorded` holds `season`."""
    if release_title is None or recorded is None or season is None:
        return 0
    return int(season in seasons_of(release_title, recorded))
