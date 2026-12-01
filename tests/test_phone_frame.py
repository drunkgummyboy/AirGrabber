"""The window's band and status bar for the desktop app (app/services/phone/frame.py): fakes for the spotlight,
the library's stats and the updates; nothing reaches TMDB, TVMaze or GitHub."""

from __future__ import annotations

import json
import unittest
from datetime import UTC, date, datetime
from typing import Any

from app.models import (
    DiscoverShow,
    Episode,
    LibraryStats,
    Movie,
    PairedPhone,
    Show,
    Spotlight,
    SpotlightItem,
    SpotlightReason,
    SpotlightSide,
    UpdateInfo,
)
from app.services.phone.frame import BACKDROP_SIZE, PhoneFrame
from app.services.phone.server import Reply, Request

NOW = datetime(2026, 11, 30, 12, 0, tzinfo=UTC)
SEVERANCE = Show(id=44933, name="Severance", premiered=date(2022, 2, 18), rating=8.6)
AIRS = datetime(2026, 11, 30, 20, 0, tzinfo=UTC)


def phone(person: int = 3) -> PairedPhone:
    return PairedPhone(id="d1", name="PC", token_hash="0" * 64, profile_id=person, paired_at=NOW)


class FakeSpotlight:
    def __init__(self) -> None:
        self.asked: list[tuple[SpotlightSide, int]] = []
        self.sizes: list[str] = []

    async def spotlight(self, side: SpotlightSide, *, profile_id: int) -> Spotlight:
        self.asked.append((side, profile_id))
        if side is SpotlightSide.MOVIES:
            dune = Movie(id=438631, title="Dune", release_date=date(2021, 9, 15), vote_average=7.8, vote_count=900)
            return Spotlight(side=side, items=(SpotlightItem(reason=SpotlightReason.NEW_TO_STREAM, title="Dune", movie=dune),))
        episode = Episode(id=9, show_id=SEVERANCE.id, season=2, number=10, name="Cold Harbor", airstamp=AIRS)
        return Spotlight(
            side=side,
            airing=3,
            items=(
                SpotlightItem(reason=SpotlightReason.TODAY, title="Severance", show=SEVERANCE, episode=episode,
                              airs_at=AIRS, air_day=date(2026, 11, 30), poster_url="https://static.tvmaze.com/s.jpg"),
                SpotlightItem(reason=SpotlightReason.TRENDING, title="Andor",
                              discover_show=DiscoverShow(id=83867, name="Andor", first_air_date=date(2022, 9, 21))),
            ),
        )

    async def backdrop_url(self, item: SpotlightItem, size: str) -> str | None:
        self.sizes.append(size)
        return f"https://image.tmdb.org/t/p/{size}/b.jpg" if item.movie is not None else None


class FakeLibrary:
    async def stats(self, *, profile_id: int) -> LibraryStats:
        return LibraryStats(tracked_shows=12, episodes=1834, last_synced=NOW)


class FakeUpdates:
    last_check: UpdateInfo | None = None
    ready_version: str | None = None


class FrameTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.spotlight = FakeSpotlight()
        self.updates = FakeUpdates()
        self.button = False
        profiles: Any = type("P", (), {"get": staticmethod(lambda id: object())})()

        async def tmdb_id_of(show: Show) -> int | None:
            return 95396

        self.routes = PhoneFrame(
            self.spotlight,  # type: ignore[arg-type]
            FakeLibrary(),  # type: ignore[arg-type]
            profiles,
            self.updates,
            lambda: self.button,
            tmdb_id_of,
        ).routes()

    async def ask(self, path: str, query: dict[str, str] | None = None) -> Reply:
        reply = await self.routes[("GET", path)](Request("GET", path, query or {}, {}, phone()))
        json.dumps(reply.body)
        return reply

    async def test_the_series_band(self) -> None:
        body = (await self.ask("/v1/spotlight")).body
        self.assertEqual(body["airing"], 3)
        today, trending = body["items"]
        self.assertEqual(
            {key: today[key] for key in ("reason", "kind", "title", "code", "episode_name", "air_day", "tmdb_id",
                                         "show_id", "year", "rating", "backdrop_url")},
            {"reason": "today", "kind": "series", "title": "Severance", "code": "S02E10",
             "episode_name": "Cold Harbor", "air_day": "2026-11-30", "tmdb_id": 95396, "show_id": 44933,
             "year": 2022, "rating": 8.6, "backdrop_url": None},
        )
        self.assertEqual(datetime.fromisoformat(today["airs_at"]), AIRS)
        self.assertEqual((trending["reason"], trending["tmdb_id"], trending["rating"]), ("trending", 83867, None))
        self.assertEqual(self.spotlight.asked, [(SpotlightSide.SERIES, 3)])  # the device's own person

    async def test_the_movies_band_with_its_backdrop(self) -> None:
        (dune,) = (await self.ask("/v1/spotlight", {"side": "movies"})).body["items"]
        self.assertEqual((dune["kind"], dune["year"], dune["rating"]), ("movie", 2021, 7.8))
        self.assertEqual(dune["backdrop_url"], f"https://image.tmdb.org/t/p/{BACKDROP_SIZE}/b.jpg")
        self.assertEqual((await self.ask("/v1/spotlight", {"side": "music"})).status, 400)

    async def test_the_status_line(self) -> None:
        body = (await self.ask("/v1/status-line")).body
        self.assertEqual((body["tracked_shows"], body["episodes"], body["update"], body["phone_button"]),
                         (12, 1834, None, False))
        self.assertEqual(datetime.fromisoformat(body["last_synced"]), NOW)

    async def test_the_update_badge_as_the_windows(self) -> None:
        info = UpdateInfo(current="3.30.0", latest="3.31.0", available=True, installable=True)
        self.updates.last_check = info
        self.button = True
        body = (await self.ask("/v1/status-line")).body
        self.assertEqual((body["update"], body["phone_button"]), ({"version": "3.31.0", "ready": False}, True))
        self.updates.ready_version = "3.31.0"
        self.assertEqual((await self.ask("/v1/status-line")).body["update"], {"version": "3.31.0", "ready": True})
        self.updates.ready_version = None
        self.updates.last_check = info.model_copy(update={"installable": False})  # a development copy
        self.assertIsNone((await self.ask("/v1/status-line")).body["update"])

    async def test_the_log_never_names_a_title(self) -> None:
        with self.assertLogs("app.services.phone.frame", "INFO") as logs:
            await self.ask("/v1/spotlight")
        self.assertNotIn("Severance", "\n".join(logs.output))
