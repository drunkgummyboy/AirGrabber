"""The window's frame for the desktop app (contract docs/companion/2026-11-30-old-window-contract.md, part 3):

- `GET /v1/spotlight?side=series|movies` (hello's `"spotlight": true`): the band's titles for the device's person,
  best first, at most five (`SpotlightService.spotlight`), each with its backdrop (`backdrop_url`, at the band's
  size) and `airing` (the muted line's count).
- `GET /v1/status-line` (hello's `"status_line": true`): what the window's idle status bar says (LibraryStats for
  the device's person), its "⬆ Update to v…" / "⬆ Restart to update" badge (`update`, from UpdateService's last check
  and its staged version, as the window's) and whether the band shows 📱 (`phone_button`, the window's condition).
  Read it again on the notices `check_done`, `shows_changed`, `update_available` and `update_ready`.

Any paired device, with a library or without one (the band shows either way). The log gets counts only, never a
title.
"""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable
from datetime import datetime
from typing import Any, Protocol

from app.models import Show, SpotlightItem, SpotlightSide, UpdateInfo
from app.services.library import LibraryService
from app.services.phone.coming_up import person_gone, safe_poster
from app.services.phone.server import Handler, Reply, Request, bad_request
from app.services.profiles import ProfileService
from app.services.spotlight import SpotlightService

log = logging.getLogger(__name__)

# The band's backdrop: TMDB's widest size short of "original" (the window's band is the window's width).
BACKDROP_SIZE = "w1280"


class Updates(Protocol):
    @property
    def last_check(self) -> UpdateInfo | None: ...

    @property
    def ready_version(self) -> str | None: ...


def _when(moment: datetime | None) -> str | None:
    return moment.astimezone().isoformat(timespec="seconds") if moment is not None else None


class PhoneFrame:
    def __init__(
        self,
        spotlight: SpotlightService,
        library: LibraryService,
        profiles: ProfileService,
        updates: Updates,
        phone_button: Callable[[], bool],
        tmdb_id_of: Callable[[Show], Awaitable[int | None]],
    ) -> None:
        """`phone_button`: the band shows 📱 (the main window's `_show_phone_button` rule);
        `tmdb_id_of`: a followed (TVMaze) show's TMDB id (DiscoveryService.show_tmdb_id)."""
        self._spotlight = spotlight
        self._library = library
        self._profiles = profiles
        self._updates = updates
        self._phone_button = phone_button
        self._tmdb_id_of = tmdb_id_of

    def routes(self) -> dict[tuple[str, str], Handler]:
        return {
            ("GET", "/v1/spotlight"): self._band,
            ("GET", "/v1/status-line"): self._status_line,
        }

    async def _item(self, item: SpotlightItem) -> dict[str, Any]:
        episode, movie, found, show = item.episode, item.movie, item.discover_show, item.show
        if movie is not None:
            tmdb_id: int | None = movie.id
            year, votes, rating = movie.year, movie.vote_count, movie.vote_average
        elif found is not None:
            tmdb_id = found.id
            year, votes, rating = found.year, found.vote_count, found.vote_average
        else:
            tmdb_id = await self._tmdb_id_of(show) if show is not None else None
            year = show.year if show is not None else None
            votes, rating = (1, show.rating) if show is not None and show.rating else (0, 0.0)
        return {
            "reason": item.reason.value,
            "kind": "movie" if movie is not None else "series",
            "title": item.title,
            "code": episode.code if episode is not None else None,
            "episode_name": (episode.name or None) if episode is not None else None,
            "air_day": item.air_day.isoformat() if item.air_day is not None else None,
            "airs_at": _when(item.airs_at),
            "poster_url": safe_poster(item.poster_url),
            "backdrop_url": safe_poster(await self._spotlight.backdrop_url(item, BACKDROP_SIZE)),
            "tmdb_id": tmdb_id,
            "show_id": show.id if show is not None else None,  # TVMaze's: a followed show's window
            "year": year,
            "rating": round(rating, 1) if votes else None,
        }

    async def _band(self, request: Request) -> Reply:
        problem = person_gone(request.phone, self._profiles)
        if problem is not None:
            return problem
        assert request.phone is not None
        try:
            side = SpotlightSide(request.query.get("side") or SpotlightSide.SERIES)
        except ValueError:
            return bad_request()
        spotlight = await self._spotlight.spotlight(side, profile_id=request.phone.profile_id)
        items = [await self._item(item) for item in spotlight.items]
        log.info("Spotlight: %d titles", len(items))
        return Reply(200, {"airing": spotlight.airing, "items": items})

    def _update(self) -> dict[str, Any] | None:
        """The window's badge: "⬆ Restart to update" once a version is staged (`ready`), "⬆ Update
        to v…" for a newer one this copy can install; none otherwise."""
        ready = self._updates.ready_version
        if ready is not None:
            return {"version": ready, "ready": True}
        last = self._updates.last_check
        if last is not None and last.available and last.installable:
            return {"version": last.latest, "ready": False}
        return None

    async def _status_line(self, request: Request) -> Reply:
        problem = person_gone(request.phone, self._profiles)
        if problem is not None:
            return problem
        assert request.phone is not None
        stats = await self._library.stats(profile_id=request.phone.profile_id)
        return Reply(
            200,
            {
                "tracked_shows": stats.tracked_shows,
                "episodes": stats.episodes,
                "last_synced": _when(stats.last_synced),
                "update": self._update(),
                "phone_button": self._phone_button(),
            },
        )
