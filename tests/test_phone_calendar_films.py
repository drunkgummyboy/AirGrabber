"""The calendar's films (`GET /v1/coming-up?films=1`, design docs/companion/2026-12-13-calendar-menu-design.md):
the person's watchlist films on their digital day and the week's popular new releases. Real database,
watchlist and discovery over a fake TMDB (httpx.MockTransport); no live calls."""

from __future__ import annotations

import asyncio
import json
import unittest
from collections.abc import Sequence
from datetime import date, timedelta
from typing import Any, cast
from unittest import mock

import httpx

from app.models import Movie
from app.models.plex import PlexFilms, PlexScan
from app.services.discover_hide import Hidden
from app.services.discovery import DiscoveryService
from app.services.download_status import DownloadStatusService
from app.services.phone.calendar_films import MAX_WEEKS, POPULAR_A_WEEK, CalendarFilms
from app.services.phone.coming_up import ComingUp
from app.services.phone.server import Reply, Request
from app.services.phone.watchlist import card_words
from app.services.tmdb import TMDBClient
from app.services.tvmaze import TVMazeClient
from tests.test_phone_coming_up import DUNE, NOW, PhoneCase, film

WEEK_1 = date(2026, 11, 7)  # today
WEEK_2 = date(2026, 11, 14)


def released(movie_id: int, *, digital: date | None, cinema: date | None = None) -> dict[str, Any]:
    """TMDB's /movie/{id} with these US release dates."""
    dates = [
        {"certification": "", "release_date": f"{day.isoformat()}T00:00:00.000Z", "type": kind}
        for kind, day in ((4, digital), (3, cinema))
        if day is not None
    ]
    return {"id": movie_id, "release_dates": {"results": [{"iso_3166_1": "US", "release_dates": dates}]}}


def listed(movie_id: int, *, language: str = "en", genres: Sequence[int] = (28,)) -> dict[str, Any]:
    return {
        "id": movie_id,
        "title": f"Film {movie_id}",
        "original_language": language,
        "genre_ids": list(genres),
        "release_date": "2026-09-01",
        "poster_path": f"/{movie_id}.jpg",
    }


class FakeTMDB:
    """`weeks`: the films TMDB lists for the digital window starting on a day, most popular first;
    `details`: each film's release dates (without one: none known)."""

    def __init__(self) -> None:
        self.weeks: dict[date, list[dict[str, Any]]] = {}
        self.details: dict[int, dict[str, Any]] = {}
        self.requests: list[httpx.Request] = []
        self.status: int | None = None  # every request fails with it
        self.gate: asyncio.Event | None = None

    def add(self, week: date, movie_id: int, *, digital: date | None = None, **fields: Any) -> None:
        self.weeks.setdefault(week, []).append(listed(movie_id, **fields))
        self.details[movie_id] = released(movie_id, digital=digital or week, cinema=date(2026, 9, 4))

    def paths(self, start: str) -> list[str]:
        return [one.url.path for one in self.requests if one.url.path.startswith(start)]

    async def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        if self.gate is not None:
            await self.gate.wait()
        if self.status is not None:
            return httpx.Response(self.status)
        path = request.url.path
        if path == "/3/discover/movie":
            start = date.fromisoformat(request.url.params["release_date.gte"])
            number = int(request.url.params.get("page", "1"))
            results = self.weeks.get(start, []) if number == 1 else []
            return httpx.Response(
                200, json={"page": number, "results": results, "total_pages": 1, "total_results": 1}
            )
        movie_id = int(path.removeprefix("/3/movie/"))
        return httpx.Response(200, json=self.details.get(movie_id, {"id": movie_id}))


class CalendarCase(PhoneCase):
    def fake_tmdb(self) -> FakeTMDB:
        return FakeTMDB()

    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        self.tmdb_server = self.fake_tmdb()
        http = httpx.AsyncClient(transport=httpx.MockTransport(self.tmdb_server))
        self.addAsyncCleanup(http.aclose)
        self.key = "0123456789abcdef0123456789abcdef"
        self.hidden = Hidden()
        self.discovery = DiscoveryService(
            TMDBClient(http, lambda: self.key, retry_delay=0),
            TVMazeClient(http),
            self.library,
            clock=lambda: NOW,
            hidden=lambda: self.hidden,
        )
        self.offered: list[int] = []
        self.films_part = CalendarFilms(
            self.watchlist,
            self.discovery,
            self.library,
            self.settings,
            offer=lambda films: self.offered.extend(one.id for one in films),
            now=lambda: NOW,
        )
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
            calendar=self.films_part,
        )

    async def ask(self, **query: str) -> dict[str, Any]:
        request = Request("GET", "/v1/coming-up", query, {}, self.phone)
        reply: Reply = await self.service.routes()[("GET", "/v1/coming-up")](request)
        self.assertEqual(reply.status, 200, reply.body)
        json.dumps(reply.body)
        return reply.body

    async def calendar(self, days: int = 14) -> dict[str, Any]:
        return await self.ask(**{"from": WEEK_1.isoformat(), "days": str(days), "films": "1"})

    async def on_the_list(
        self, movie: Movie, *, digital: date | None, cinema: date | None = None
    ) -> None:
        await self.db.watchlist.add(movie, profile_id=self.person, auto_download=True, when=NOW)
        await self.db.watchlist.set_release_dates(
            movie.id, imdb_id=None, digital=digital, theatrical=cinema, when=NOW
        )

    @staticmethod
    def popular(reply: dict[str, Any]) -> list[int]:
        return [one["id"] for one in reply["films"] if one["source"] == "popular"]


class WatchlistFilmTests(CalendarCase):
    async def test_without_asking_the_reply_is_as_before(self) -> None:
        await self.on_the_list(film(), digital=date(2026, 11, 10))
        reply = await self.ask(**{"from": WEEK_1.isoformat()})
        self.assertEqual(set(reply), {"items", "tmdb_pending"})
        self.assertEqual([one["kind"] for one in reply["items"]], ["movie"])
        self.assertEqual(self.tmdb_server.requests, [])

    async def test_a_film_sits_on_its_digital_day_with_the_shelfs_words(self) -> None:
        await self.on_the_list(film(), digital=date(2026, 11, 10), cinema=date(2026, 9, 1))
        reply = await self.calendar()
        (one,) = reply["films"]
        self.assertEqual(
            {key: one[key] for key in (
                "kind", "source", "id", "title", "date", "digital_release", "theatrical_release",
                "auto_download", "out", "downloaded", "gave_up", "state",
            )},
            {
                "kind": "movie", "source": "watchlist", "id": DUNE, "title": "Dune",
                "date": "2026-11-10", "digital_release": "2026-11-10",
                "theatrical_release": "2026-09-01", "auto_download": True, "out": False,
                "downloaded": False, "gave_up": False, "state": "not_out",
            },
        )
        # The shelf's words: exactly what /v1/watchlist sends for the same film.
        (entry,) = await self.watchlist.by_release_of(self.person)
        shelf = card_words(entry, NOW.date(), NOW, library=False, films=PlexFilms())
        self.assertEqual({key: one[key] for key in shelf}, shelf)
        self.assertEqual((one["tone"], one["bottom"]), ("soon", "later"))
        self.assertEqual(one["poster_url"], f"https://image.tmdb.org/t/p/w342/{DUNE}.jpg")
        self.assertEqual([item for item in reply["items"] if item["kind"] == "movie"], [])

    async def test_only_films_with_a_digital_date_in_the_window(self) -> None:
        await self.on_the_list(film(1, "Before"), digital=date(2026, 11, 6))
        await self.on_the_list(film(2, "After"), digital=date(2026, 11, 21))
        # Out by the cinema date plus 60 days, but TMDB knows no digital date: not on the calendar.
        await self.on_the_list(film(3, "Undated"), digital=None, cinema=date(2026, 9, 9))
        await self.on_the_list(film(4, "First day"), digital=WEEK_1)
        await self.on_the_list(film(5, "Last day"), digital=date(2026, 11, 20))
        reply = await self.calendar()
        self.assertEqual([one["id"] for one in reply["films"]], [4, 5])


class PopularFilmTests(CalendarCase):
    async def test_five_a_week_in_tmdbs_order_with_both_dates(self) -> None:
        for movie_id in range(1, 9):
            self.tmdb_server.add(WEEK_1, movie_id)
        for movie_id in range(11, 13):
            self.tmdb_server.add(WEEK_2, movie_id)
        reply = await self.calendar()
        self.assertEqual(POPULAR_A_WEEK, 5)
        self.assertEqual(self.popular(reply), [1, 2, 3, 4, 5, 11, 12])
        first = reply["films"][0]
        self.assertEqual(
            {key: first[key] for key in (
                "kind", "title", "year", "date", "digital_release", "theatrical_release", "out",
                "state",
            )},
            {
                "kind": "movie", "title": "Film 1", "year": 2026, "date": "2026-11-07",
                "digital_release": "2026-11-07", "theatrical_release": "2026-09-04", "out": True,
                "state": "can_download",
            },
        )
        self.assertNotIn("status_text", first)
        self.assertTrue(first["poster_url"].endswith("/w342/1.jpg"))
        self.assertFalse(reply["films_pending"])
        self.assertFalse(reply["only_watchlist"])
        self.assertEqual(self.offered, [1, 2, 3, 4, 5, 11, 12])

    async def test_left_out_hidden_had_listed_rereleases_and_undated(self) -> None:
        self.tmdb_server.add(WEEK_1, 1, language="hi")
        self.tmdb_server.add(WEEK_1, 2, genres=(27,))
        self.tmdb_server.add(WEEK_1, 3)  # on the watchlist
        self.tmdb_server.add(WEEK_1, 4)  # in Plex
        self.tmdb_server.add(WEEK_1, 5, digital=date(2025, 1, 1))  # a re-release
        self.tmdb_server.add(WEEK_1, 6)
        del self.tmdb_server.details[6]  # no date known
        self.tmdb_server.add(WEEK_1, 7)
        self.hidden = Hidden(languages=frozenset({"hi"}), film_genres=frozenset({27}))
        await self.on_the_list(film(3, "Mine"), digital=WEEK_1)
        await self.db.plex.replace(PlexScan(films=frozenset({(4, None)})), NOW)
        await self.settings.update(plex_token="made-up-plex-token")
        reply = await self.calendar(days=7)
        self.assertEqual(self.popular(reply), [7])
        self.assertEqual([one["source"] for one in reply["films"]], ["watchlist", "popular"])

    async def test_details_are_read_only_until_five_are_found(self) -> None:
        for movie_id in range(1, 41):
            self.tmdb_server.add(WEEK_1, movie_id)
        await self.calendar(days=7)
        self.assertLessEqual(len(self.tmdb_server.paths("/3/movie/")), 16)

    async def test_a_second_ask_comes_from_memory(self) -> None:
        self.tmdb_server.add(WEEK_1, 1)
        await self.calendar(days=7)
        asked = len(self.tmdb_server.requests)
        self.assertEqual(self.popular(await self.calendar(days=7)), [1])
        self.assertEqual(len(self.tmdb_server.requests), asked)

    async def test_at_most_eight_week_rows(self) -> None:
        await self.calendar(days=366)
        starts = {
            one.url.params["release_date.gte"]
            for one in self.tmdb_server.requests
            if one.url.path == "/3/discover/movie"
        }
        self.assertEqual(MAX_WEEKS, 8)
        self.assertEqual(len(starts), 8)

    async def test_only_my_watchlist_asks_tmdb_nothing(self) -> None:
        self.tmdb_server.add(WEEK_1, 1)
        await self.settings.update(calendar_only_watchlist=(self.person,))
        reply = await self.calendar()
        self.assertTrue(reply["only_watchlist"])
        self.assertEqual(reply["films"], [])
        self.assertEqual(self.tmdb_server.requests, [])

    async def test_a_slow_tmdb_is_not_waited_for(self) -> None:
        self.tmdb_server.add(WEEK_1, 1)
        self.tmdb_server.gate = asyncio.Event()
        await self.on_the_list(film(), digital=date(2026, 11, 10))
        with mock.patch("app.services.phone.calendar_films.WAIT_S", 0.05):
            reply = await self.calendar(days=7)
        self.assertTrue(reply["films_pending"])
        self.assertEqual([one["id"] for one in reply["films"]], [DUNE])
        self.tmdb_server.gate.set()
        await self.films_part.settle()
        reply = await self.calendar(days=7)
        self.assertFalse(reply["films_pending"])
        self.assertEqual(self.popular(reply), [1])

    async def test_without_tmdb_the_watchlist_still_shows_and_the_log_names_nothing(self) -> None:
        await self.on_the_list(film(), digital=date(2026, 11, 10))
        for case in ("no key", "refused", "down"):
            with self.subTest(case):
                self.discovery.clear_cache()
                self.key = "" if case == "no key" else "0123456789abcdef0123456789abcdef"
                self.tmdb_server.status = {"no key": None, "refused": 401, "down": 500}[case]
                with self.assertNoLogs("app.services.phone.calendar_films", "ERROR"):
                    reply = await self.calendar()
                self.assertEqual([one["id"] for one in reply["films"]], [DUNE])
                self.assertFalse(reply["films_pending"])


if __name__ == "__main__":
    unittest.main()
