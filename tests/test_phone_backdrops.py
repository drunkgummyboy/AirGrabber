"""The scene pictures of `GET /v1/coming-up` (`backdrop_url`, the calendar's new cards): the show's
TMDB backdrop for an episode, the film's for a film. Real database and discovery over a fake TMDB
(httpx.MockTransport); no live calls."""

from __future__ import annotations

import asyncio
from datetime import timedelta
from typing import Any, cast

import httpx

from app.models import Show
from app.services.download_status import DownloadStatusService
from app.services.phone.backdrops import RETRY_S, Backdrops
from app.services.phone.coming_up import ComingUp
from tests.test_phone_calendar_films import WEEK_1, CalendarCase, FakeTMDB
from tests.test_phone_coming_up import DUNE, NOW, SEVERANCE, TODAY, episode, film

SHOW_TMDB = 95396
POPULAR = 7001
SEVEN_EIGHTY = "https://image.tmdb.org/t/p/w780"


class PictureTMDB(FakeTMDB):
    """FakeTMDB with shows (`/3/tv/{id}`) and films' backdrops."""

    def __init__(self) -> None:
        super().__init__()
        self.shows: dict[int, str | None] = {SHOW_TMDB: "/severance.jpg"}
        self.films: dict[int, str | None] = {DUNE: "/dune.jpg"}
        self.pictures: asyncio.Event | None = None  # held back: only the pictures' requests
        self.broken = False  # the pictures' requests fail

    async def __call__(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        kind, _, last = path.removeprefix("/3/").partition("/")
        if kind not in ("tv", "movie") or not last.isdigit() or request.url.params.get(
            "append_to_response"
        ):
            return await super().__call__(request)
        self.requests.append(request)
        if self.pictures is not None:
            await self.pictures.wait()
        if self.broken:
            return httpx.Response(500)
        item = int(last)
        if kind == "tv":
            return httpx.Response(
                200, json={"id": item, "name": "Severance", "backdrop_path": self.shows.get(item)}
            )
        return httpx.Response(
            200, json={"id": item, "title": "Dune", "backdrop_path": self.films.get(item)}
        )


class BackdropCase(CalendarCase):
    def fake_tmdb(self) -> FakeTMDB:
        self.tmdb = PictureTMDB()
        return self.tmdb

    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        self.ids: dict[int, int | None] = {SEVERANCE: SHOW_TMDB}
        self.make(Backdrops(self.discovery, clock=lambda: self.seconds, wait_s=0.2))

    def make(self, backdrops: Backdrops) -> None:
        async def tmdb_id_of(one: Show) -> int | None:
            return self.ids.get(one.id)

        self.backdrops = backdrops
        self.service = ComingUp(
            self.library,
            self.watchlist,
            cast(DownloadStatusService, self.status),
            self.grabs,
            self.quick,
            self.queue,
            self.profiles,
            self.films,
            now=lambda: NOW,
            clock=lambda: self.seconds,
            tmdb_id_of=tmdb_id_of,
            calendar=self.films_part,
            backdrops=backdrops,
        )

    async def settle(self) -> None:
        await self.service.settle()
        await self.backdrops.settle()

    def of_kind(self, body: dict[str, Any], kind: str) -> list[dict[str, Any]]:
        return [item for item in body["items"] if item["kind"] == kind]

    def asked(self, path: str) -> int:
        return sum(one.url.path == path for one in self.tmdb.requests)


class BackdropTests(BackdropCase):
    async def test_an_episode_and_a_film_carry_their_backdrops(self) -> None:
        await self.follow(episode(1, TODAY + timedelta(days=1)))
        await self.want(film(), digital=TODAY + timedelta(days=2))
        body = await self.ask()
        (one,) = self.of_kind(body, "episode")
        self.assertEqual(one["backdrop_url"], f"{SEVEN_EIGHTY}/severance.jpg")
        (movie,) = self.of_kind(body, "movie")
        self.assertEqual(movie["backdrop_url"], f"{SEVEN_EIGHTY}/dune.jpg")
        self.assertIs(body["backdrops_pending"], False)
        await self.settle()

    async def test_the_calendars_films_carry_theirs(self) -> None:
        await self.want(film(), digital=TODAY + timedelta(days=2))
        self.tmdb.add(WEEK_1, POPULAR)
        self.tmdb.weeks[WEEK_1][0]["backdrop_path"] = "/popular.jpg"
        body = await self.ask(films="1", days="7")
        pictures = {one["id"]: one["backdrop_url"] for one in body["films"]}
        self.assertEqual(
            pictures,
            {DUNE: f"{SEVEN_EIGHTY}/dune.jpg", POPULAR: f"{SEVEN_EIGHTY}/popular.jpg"},
        )
        self.assertEqual(self.asked(f"/3/movie/{POPULAR}"), 1)  # its release dates; no picture ask
        await self.settle()

    async def test_no_picture_is_null_and_nothing_waits(self) -> None:
        self.tmdb.shows[SHOW_TMDB] = None
        await self.follow(episode(1, TODAY), episode(2, TODAY + timedelta(days=7), number=2))
        body = await self.ask()
        self.assertEqual([one["backdrop_url"] for one in body["items"]], [None, None])
        self.assertIs(body["backdrops_pending"], False)
        self.assertEqual(self.asked(f"/3/tv/{SHOW_TMDB}"), 1)  # one show, one lookup
        await self.settle()

    async def test_a_show_tmdb_does_not_know_is_null(self) -> None:
        self.ids = {SEVERANCE: None}
        await self.follow(episode(1, TODAY))
        body = await self.ask()
        self.assertEqual(body["items"][0]["backdrop_url"], None)
        self.assertIs(body["backdrops_pending"], False)
        await self.settle()

    async def test_a_slow_picture_comes_on_a_later_ask(self) -> None:
        self.tmdb.pictures = asyncio.Event()
        await self.follow(episode(1, TODAY))
        body = await self.ask()
        self.assertEqual(body["items"][0]["backdrop_url"], None)
        self.assertEqual(body["items"][0]["tmdb_id"], SHOW_TMDB)  # the rest is all there
        self.assertIs(body["backdrops_pending"], True)
        self.tmdb.pictures.set()
        await self.settle()
        body = await self.ask()
        self.assertEqual(body["items"][0]["backdrop_url"], f"{SEVEN_EIGHTY}/severance.jpg")
        self.assertIs(body["backdrops_pending"], False)
        self.assertEqual(self.asked(f"/3/tv/{SHOW_TMDB}"), 1)

    async def test_tmdb_failing_leaves_the_calendar_whole_and_is_asked_again_later(self) -> None:
        self.tmdb.broken = True
        await self.follow(episode(1, TODAY))
        body = await self.ask()
        self.assertEqual(body["items"][0]["backdrop_url"], None)
        self.assertIs(body["backdrops_pending"], False)
        await self.settle()
        asked = self.asked(f"/3/tv/{SHOW_TMDB}")
        self.tmdb.broken = False
        await self.ask()
        self.assertEqual(self.asked(f"/3/tv/{SHOW_TMDB}"), asked)  # not on every ask
        self.seconds += RETRY_S
        body = await self.ask()
        self.assertEqual(body["items"][0]["backdrop_url"], f"{SEVEN_EIGHTY}/severance.jpg")
        await self.settle()

    async def test_without_a_key_there_are_none(self) -> None:
        self.key = ""
        await self.follow(episode(1, TODAY))
        body = await self.ask()
        self.assertEqual(body["items"][0]["backdrop_url"], None)
        self.assertIs(body["backdrops_pending"], False)
        self.assertEqual(self.tmdb.requests, [])
        await self.settle()

    async def test_shows_further_ahead_are_fetched_in_the_background(self) -> None:
        await self.follow(episode(1, TODAY + timedelta(days=40)))
        self.assertEqual((await self.ask(days="7"))["items"], [])
        await self.settle()
        self.assertEqual(self.asked(f"/3/tv/{SHOW_TMDB}"), 1)

    async def test_suggestions_get_none(self) -> None:
        cards: list[dict[str, Any]] = [{"kind": "suggestion", "id": 1, "tmdb_id": SHOW_TMDB}]
        self.assertFalse(await self.backdrops.add(cards, 1.0))
        self.assertNotIn("backdrop_url", cards[0])
        self.assertEqual(self.tmdb.requests, [])
