"""The first start's "First shows" (app/services/phone/setup_shows.py): picks from TVMaze alone, so a PC
without a TMDB key has them. A real database and library; TVMaze is an httpx.MockTransport."""

from __future__ import annotations

import asyncio
import logging
import tempfile
import unittest
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any
from unittest import mock

import httpx

from app.database import Database
from app.models import PairedPhone
from app.services.downloads import DownloadService
from app.services.library import LibraryService
from app.services.phone.server import Reply, Request
from app.services.phone.setup_shows import PhoneSetupShows
from app.services.profiles import ProfileService
from app.services.settings import SettingsService
from app.services.tvmaze import TVMazeClient
from app.services.watchlist import WatchlistService

NOW = datetime(2026, 12, 11, 12, 0, tzinfo=UTC)


def wire(show_id: int, name: str, **fields: Any) -> dict[str, Any]:
    """A show as TVMaze sends it."""
    return {
        "id": show_id,
        "name": name,
        "type": "Scripted",
        "language": "English",
        "weight": 90,
        "premiered": "2022-02-18",
        "image": {"medium": f"https://static.tvmaze.com/{show_id}.jpg", "original": None},
        **fields,
    }


SEVERANCE = wire(10, "Severance", weight=99)
SILO = wire(11, "Silo", weight=60, premiered=None, image=None)
FOREIGN = wire(12, "Dark", language="German", weight=100)
REALITY = wire(13, "Survivor", type="Reality", weight=100)
AIRING = (SILO, REALITY, FOREIGN, SEVERANCE)
BEAR = wire(20, "The Bear")


class FakeTVMaze:
    def __init__(self) -> None:
        self.down = False

    def __call__(self, request: httpx.Request) -> httpx.Response:
        if self.down:
            raise httpx.ConnectError("no network", request=request)
        path = request.url.path
        if path == "/schedule":
            day = request.url.params["date"]
            offset = date.fromisoformat(day).toordinal() % 1000
            return httpx.Response(
                200,
                json=[
                    {
                        "id": show["id"] * 1000 + offset,
                        "season": 1,
                        "number": 1,
                        "airdate": day,
                        "show": show,
                    }
                    for show in AIRING
                ],
            )
        if path == "/schedule/web":
            return httpx.Response(200, json=[])
        if path == "/search/shows":
            return httpx.Response(200, json=[{"score": 1.0, "show": BEAR}])
        show_id = int(path.rsplit("/", 1)[1])
        show = next(one for one in (*AIRING, BEAR) if one["id"] == show_id)
        today = date.today()  # its own episode list holds this week's one, as TVMaze's does
        episode = {
            "id": show_id * 1000 + today.toordinal() % 1000,
            "season": 1,
            "number": 1,
            "airdate": today.isoformat(),
        }
        return httpx.Response(200, json={**show, "_embedded": {"episodes": [episode]}})


class SetupShowsTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        asyncio.get_running_loop().slow_callback_duration = 1.0  # httpx loads its CA bundle
        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(tmp.cleanup)
        db = await Database.open(Path(tmp.name) / "library.db")
        self.addAsyncCleanup(db.close)
        settings = await SettingsService.load(db.settings)
        self.tvmaze = FakeTVMaze()
        http = httpx.AsyncClient(transport=httpx.MockTransport(self.tvmaze))
        self.addAsyncCleanup(http.aclose)
        self.library = LibraryService(
            db.library, db.history, TVMazeClient(http, retry_delay=0), settings=settings
        )
        watchlist = WatchlistService(db.watchlist, mock.Mock(), mock.Mock(spec=DownloadService))
        self.profiles = ProfileService(db.profiles, settings, watchlist)
        await self.profiles.load()
        self.person = self.profiles.current_id
        self.routes = PhoneSetupShows(self.library, self.profiles).routes()

    async def ask(
        self,
        method: str,
        path: str,
        *,
        q: str | None = None,
        body: dict[str, Any] | None = None,
        manager: bool = True,
    ) -> Reply:
        phone = PairedPhone(
            id="d1", name="This PC", token_hash="h", profile_id=self.person,
            paired_at=NOW, manager=manager,
        )
        query = {} if q is None else {"q": q}
        reply = await self.routes[(method, path)](Request(method, path, query, body or {}, phone))
        assert isinstance(reply, Reply)
        return reply

    async def test_well_known_shows_airing_this_week(self) -> None:
        with self.assertLogs("app.services.phone.setup_shows", logging.INFO) as logs:
            reply = await self.ask("GET", "/v1/setup/shows")
        self.assertEqual(reply.status, 200)
        shows = reply.body["shows"]
        # Series before reality, the best known first; other languages aren't offered.
        self.assertEqual([one["id"] for one in shows], [10, 11, 13])
        self.assertEqual(
            shows[0],
            {
                "id": 10,
                "title": "Severance",
                "year": 2022,
                "poster_url": "https://static.tvmaze.com/10.jpg",
                "following": False,
            },
        )
        self.assertEqual((shows[1]["year"], shows[1]["poster_url"]), (None, None))
        self.assertNotIn("Severance", "\n".join(logs.output))  # counts only

    async def test_only_a_plain_picture_address_is_passed_on(self) -> None:
        keyed = {"medium": "https://static.tvmaze.com/20.jpg?key=secret", "original": None}
        with mock.patch(f"{__name__}.BEAR", wire(20, "The Bear", image=keyed)):
            found = await self.ask("GET", "/v1/setup/shows", q="bear")
        self.assertIsNone(found.body["shows"][0]["poster_url"])  # safe_poster, as other pages

    async def test_search_and_follow(self) -> None:
        found = await self.ask("GET", "/v1/setup/shows", q=" bear ")
        self.assertEqual([one["title"] for one in found.body["shows"]], ["The Bear"])
        await self.ask("GET", "/v1/setup/shows")
        done = await self.ask("POST", "/v1/setup/follow", body={"ids": [20, 10, 10]})
        self.assertEqual((done.status, done.body), (200, {"followed": 2}))
        self.assertEqual(await self.library.tracked_ids(profile_id=self.person), {10, 20})
        # A followed show stays on the list, marked; asking to follow it again changes nothing.
        shows = (await self.ask("GET", "/v1/setup/shows")).body["shows"]
        self.assertEqual({one["id"]: one["following"] for one in shows}, {10: True, 11: False, 13: False, 20: True})  # 20 airs this week too
        again = await self.ask("POST", "/v1/setup/follow", body={"ids": [10]})
        self.assertEqual(again.body, {"followed": 1})
        self.assertEqual((await self.ask("GET", "/v1/setup/shows", q="x" * 101)).status, 400)

    async def test_only_what_was_handed_out_is_followed(self) -> None:
        await self.ask("GET", "/v1/setup/shows")
        refused = await self.ask("POST", "/v1/setup/follow", body={"ids": [10, 999]})
        self.assertEqual((refused.status, refused.body["error"]), (410, "no_longer_there"))
        self.assertEqual(await self.library.tracked_ids(profile_id=self.person), frozenset())
        for ids in (None, [], "10", [True], ["10"], [10] * 51):
            with self.subTest(ids=ids):
                bad = await self.ask("POST", "/v1/setup/follow", body={"ids": ids})
                self.assertEqual(bad.status, 400)

    async def test_tvmaze_out_of_reach_says_so_and_can_be_tried_again(self) -> None:
        self.tvmaze.down = True
        with self.assertLogs("app.services", logging.INFO):
            reply = await self.ask("GET", "/v1/setup/shows")
            searched = await self.ask("GET", "/v1/setup/shows", q="bear")
        self.assertEqual((reply.status, reply.body["error"]), (502, "failed"))
        self.assertTrue(reply.body["message"])
        self.assertEqual(searched.status, 502)
        self.tvmaze.down = False
        again = await self.ask("GET", "/v1/setup/shows")  # at once, not in half an hour
        self.assertEqual(len(again.body["shows"]), 3)
        self.tvmaze.down = True
        with self.assertLogs("app.services", logging.INFO):
            followed = await self.ask("POST", "/v1/setup/follow", body={"ids": [10]})
        self.assertEqual((followed.status, followed.body["error"]), (502, "failed"))

    async def test_managers_only(self) -> None:
        for method, path in self.routes:
            with self.subTest(path=path):
                reply = await self.ask(method, path, manager=False)
                self.assertEqual((reply.status, reply.body["error"]), (403, "not_manager"))


if __name__ == "__main__":
    unittest.main()
