"""The news band for the apps (hello's `news`; the news band contract in the Server team's notes).

`GET /v1/news`, any paired device, with a library or without one: what is new about the shows and films the
device's person follows (app/services/news.py picks it). Answer:
`{"fallback": bool, "updated": ISO|null, "items": [...]}`; each item has `id`, `kind` (news / season / film /
next), `tag` {code, season, date[, airs_at]}, `title`, `media`, `tmdb_id`, `show_id`, `headline` / `source` /
`url` / `published` (news only), `code` / `episode_name` / `air_day` / `airs_at` (an episode: next and a
finale) and `backdrop_url` (the title's own TMDB picture: the phone contacts no news site). The notice
`news_changed` says the kept news moved. A link only ever leaves here when it is https on one of the five sites.

Logs give counts only: never a headline, title, link or feed address.
"""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable
from datetime import datetime
from typing import Any

from app.models import Show
from app.models.news import NewsBandItem
from app.services.news import Band, NewsService
from app.services.news_feeds import safe_link
from app.services.phone.coming_up import person_gone, safe_poster
from app.services.phone.server import Handler, Reply, Request
from app.services.profiles import ProfileService
from app.services.spotlight import SpotlightService

log = logging.getLogger(__name__)

BACKDROP_SIZE = "w1280"


def _when(moment: datetime | None) -> str | None:
    return moment.astimezone().isoformat(timespec="seconds") if moment is not None else None


class PhoneNews:
    def __init__(
        self,
        news: NewsService,
        spotlight: SpotlightService,
        profiles: ProfileService,
        tmdb_id_of: Callable[[Show], Awaitable[int | None]],
    ) -> None:
        """`tmdb_id_of`: a followed (TVMaze) show's TMDB id (DiscoveryService.show_tmdb_id)."""
        self._news = news
        self._spotlight = spotlight
        self._profiles = profiles
        self._tmdb_id_of = tmdb_id_of

    def routes(self) -> dict[tuple[str, str], Handler]:
        return {("GET", "/v1/news"): self._band}

    async def _item(self, item: NewsBandItem) -> dict[str, Any]:
        tmdb_id = item.movie.id if item.movie is not None else None
        if item.show is not None:
            tmdb_id = await self._tmdb_id_of(item.show)
        tag: dict[str, Any] = {
            "code": item.code,
            "season": item.season,
            "date": item.day.isoformat() if item.day is not None else None,
        }
        if item.airs_at is not None:
            tag["airs_at"] = _when(item.airs_at)
        backdrop = await self._spotlight.title_backdrop(
            show=item.show, movie=item.movie, size=BACKDROP_SIZE
        )
        return {
            "id": item.id,
            "kind": item.kind,
            "tag": tag,
            "title": item.title,
            "media": item.media,
            "tmdb_id": tmdb_id,
            "show_id": item.show.id if item.show is not None else None,
            "headline": item.headline,
            "source": item.source,
            "url": safe_link(item.url),  # never anything but https on the five sites
            "published": _when(item.published),
            "code": item.episode_code,
            "episode_name": item.episode_name,
            "air_day": item.day.isoformat() if item.day is not None and item.episode_code else None,
            "airs_at": _when(item.airs_at) if item.episode_code else None,
            "backdrop_url": safe_poster(backdrop),
        }

    async def body(self, band: Band) -> dict[str, Any]:
        return {
            "fallback": band.fallback,
            "updated": _when(band.updated),
            "items": [await self._item(item) for item in band.items],
        }

    async def _band(self, request: Request) -> Reply:
        problem = person_gone(request.phone, self._profiles)
        if problem is not None:
            return problem
        assert request.phone is not None
        band = await self._news.band(request.phone.profile_id)
        body = await self.body(band)
        kinds = sorted({item.kind for item in band.items})
        log.info("News band: %d items (%s)%s", len(band.items), ", ".join(kinds), " fallback" if band.fallback else "")
        return Reply(200, body)
