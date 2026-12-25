"""The Library page's combinable filters (`GET /v1/library-page`'s `quality`, `watched`, `years`, `length`, `rating`,
`status`, `added`, `count_only`; contract docs/companion/2026-12-25-library-filters-contract.md, owner 2026-12-25).

Within a group several choices mean "one of these", between groups all must hold. The old single `filter` stays as
it is (plex_library.py) and works together with these. An unknown fact never passes: a title without a known
quality, year, length or rating is in none of that group's choices, and a title whose watched marks aren't known
is in none of Watched's (never "Not watched" for lack of knowledge). Pure: no Plex, no TMDB, no log.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Protocol

from app.models.plex import PlexTitle
from app.services.plex_library import RECENT_DAYS, LibraryShow
from app.services.watch_book import PlaceCount, WatchCount

QUALITY_NAMES = {"4k": "4K", "1080p": "1080p", "720p": "720p", "sd": "SD"}
BELOW_1080P = frozenset({"720p", "SD"})  # "Could be better": everything below 1080p
WATCHED_NAMES = ("no", "started", "yes")
LENGTH_NAMES = ("short", "medium", "long")
STATUS_NAMES = ("not_followed", "gaps", "ended")
RATINGS = {"7": 7.0, "8": 8.0}
SHORT_BELOW = 90  # minutes: short is under 90, long is over 120, medium in between
LONG_ABOVE = 120
_DECADE = re.compile(r"[2-9]\d\d0s")  # 2000s and every decade after


class TitleFacts(Protocol):
    """What the lengths and ratings of titles are, as far as they are known."""

    def length_of(self, title: PlexTitle) -> int | None: ...

    def rating_of(self, title: PlexTitle) -> float | None: ...


@dataclass(frozen=True, slots=True)
class FilterAsk:
    """The filters one request asked for; every empty group is "no filter"."""

    quality: frozenset[str] = frozenset()  # "4K", "1080p", "720p", "SD"
    watched: frozenset[str] = frozenset()  # "no", "started", "yes"
    years: frozenset[str] = frozenset()  # "2020s" … or "older" (before 1990)
    length: frozenset[str] = frozenset()  # "short", "medium", "long"
    rating: float | None = None  # at least
    status: frozenset[str] = frozenset()  # shows: "not_followed", "gaps", "ended"
    added: bool = False  # films: added lately
    count_only: bool = False

    @property
    def wants_length(self) -> bool:
        return bool(self.length)

    @property
    def wants_rating(self) -> bool:
        return self.rating is not None

    @property
    def wants_watched(self) -> bool:
        return bool(self.watched)


def _names(raw: str | None) -> list[str]:
    return [one.strip() for one in (raw or "").split(",") if one.strip()]


def _one_of(raw: str | None, allowed: tuple[str, ...]) -> frozenset[str] | None:
    """The names in `raw` (comma separated), each one of `allowed`; None when one isn't."""
    names = _names(raw)
    return frozenset(names) if all(one in allowed for one in names) else None


def parse_filters(query: Mapping[str, str], *, films: bool) -> FilterAsk | None:
    """The filters of a request for films (`films`) or shows; None when a name is unknown (400). What belongs
    to the other kind is ignored, nonsense included."""
    watched = _one_of(query.get("watched"), WATCHED_NAMES)
    years = _years(query.get("years"))
    readable, rating = _rating(query.get("rating"))
    if watched is None or years is None or not readable:
        return None
    count_only = query.get("count_only", "").strip() == "1"
    if films:
        qualities = _qualities(query.get("quality"))
        length = _one_of(query.get("length"), LENGTH_NAMES)
        added = _one_of(query.get("added"), ("recent",))
        if qualities is None or length is None or added is None:
            return None
        return FilterAsk(qualities, watched, years, length, rating, frozenset(), bool(added), count_only)
    status = _one_of(query.get("status"), STATUS_NAMES)
    if status is None:
        return None
    return FilterAsk(frozenset(), watched, years, frozenset(), rating, status, False, count_only)


def _qualities(raw: str | None) -> frozenset[str] | None:
    chosen: set[str] = set()
    for name in _names(raw):
        if name == "below_1080p":
            chosen |= BELOW_1080P
        elif name in QUALITY_NAMES:
            chosen.add(QUALITY_NAMES[name])
        else:
            return None
    return frozenset(chosen)


def _years(raw: str | None) -> frozenset[str] | None:
    names = _names(raw)
    ok = all(one in ("1990s", "older") or _DECADE.fullmatch(one) for one in names)
    return frozenset(names) if ok else None


def _rating(raw: str | None) -> tuple[bool, float | None]:
    """(readable, the least rating asked; None: none). One value, `7` or `8`."""
    names = _names(raw)
    if not names:
        return True, None
    if len(names) == 1 and names[0] in RATINGS:
        return True, RATINGS[names[0]]
    return False, None


def _decade(year: int) -> str:
    if year < 1990:
        return "older"
    return f"{year // 10 * 10}s"


def _length_bucket(minutes: int) -> str:
    if minutes < SHORT_BELOW:
        return "short"
    return "medium" if minutes <= LONG_ABOVE else "long"


def _common(
    title: PlexTitle, ask: FilterAsk, facts: TitleFacts, state: str | None
) -> bool:
    """The groups both kinds have: years, rating, watched."""
    if ask.years and (title.year is None or _decade(title.year) not in ask.years):
        return False
    if ask.rating is not None:
        rating = facts.rating_of(title)
        if rating is None or rating < ask.rating:
            return False
    return not ask.watched or (state is not None and state in ask.watched)


def passes_film(
    film: PlexTitle, ask: FilterAsk, facts: TitleFacts, state: str | None, *, now: datetime | None = None
) -> bool:
    """Whether a film card passes every group asked. `state`: its watched state (`watch_state`; None = not known)."""
    if ask.quality and film.resolution not in ask.quality:
        return False
    if ask.length:
        minutes = facts.length_of(film)
        if minutes is None or _length_bucket(minutes) not in ask.length:
            return False
    if ask.added:
        since = (now or datetime.now(UTC)) - timedelta(days=RECENT_DAYS)
        if film.added_at is None or film.added_at < since:
            return False
    return _common(film, ask, facts, state)


def passes_show(card: LibraryShow, ask: FilterAsk, facts: TitleFacts, state: str | None) -> bool:
    """Whether a show card passes every group asked."""
    if ask.status and not (
        ("not_followed" in ask.status and not card.following)
        or ("gaps" in ask.status and card.gaps > 0)
        or ("ended" in ask.status and card.ended)
    ):
        return False
    return _common(card.title, ask, facts, state)


def watch_state(
    title: PlexTitle, plex: WatchCount | None, folder: PlaceCount | None, *, from_folders: bool
) -> str | None:
    """"yes", "started" or "no" for a title; None when the marks aren't known. A film is watched when a
    copy was; a show when every episode it has was (`total`: the most any source counts). Plex's marks are
    the Plex account's, a folder title's the device's person's; a title in both is watched when either
    says so. Plex not asked yet (a start) and no folder mark: not known, never "no"."""
    known = plex is not None or from_folders or folder is not None
    if not known:
        return None
    viewed = max(plex.viewed if plex else 0, folder.viewed if folder else 0)
    partial = folder.partial if folder else 0
    if title.kind == "movie":
        total = 1
    else:
        total = max(plex.total if plex else 0, title.episodes or 0)
    if viewed > 0 and viewed >= total > 0:
        return "yes"
    if viewed > 0 or partial > 0:
        return "started"
    return "no"
