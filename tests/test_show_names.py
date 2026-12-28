"""The other names a show or film goes by (TVMaze's akas, TMDB's original and alternative titles,
the countries a show is from) and the lookup that gathers them for the namesake check
(app/services/show_names.py). Served by httpx.MockTransport: never a live TVMaze or TMDB."""

from __future__ import annotations

import asyncio
import unittest
from collections.abc import Callable
from typing import Any

import httpx

from app.models import SearchKind, SearchRequest
from app.services.show_names import SHOW_NAMES_TTL_S, ShowNames
from app.services.tmdb import TMDBClient, TMDBNotConfigured
from app.services.tvmaze import TVMazeClient

TV = {
    "id": 2316,
    "name": "The Office",
    "original_name": "The Office",
    "origin_country": ["US"],
    "alternative_titles": {
        "results": [{"iso_3166_1": "GB", "title": "The Office (US)", "type": ""}, {"title": ""}]
    },
}
FILM = {
    "id": 671,
    "title": "Harry Potter and the Sorcerer's Stone",
    "original_title": "Harry Potter and the Philosopher's Stone",
    "alternative_titles": {
        "titles": [{"iso_3166_1": "GB", "title": "Harry Potter and the Philosopher's Stone"}]
    },
}
AKAS = [{"name": "Kontoret", "country": {"code": "SE"}}, {"name": "The Office US", "country": None}]


class Fakes:
    """TMDB and TVMaze behind one handler; records what was asked."""

    def __init__(self, **answers: Any) -> None:
        self.answers = answers
        self.asked: list[str] = []
        self.fail = False

    def handler(self, request: httpx.Request) -> httpx.Response:
        self.asked.append(request.url.path)
        if self.fail:
            return httpx.Response(404, json={})
        for path, answer in self.answers.items():
            if request.url.path.endswith(path):
                return httpx.Response(200, json=answer)
        return httpx.Response(404, json={})


class Clients(unittest.IsolatedAsyncioTestCase):
    def made(self, fakes: Fakes, key: str = "0123456789abcdef0123456789abcdef") -> ShowNames:
        http = httpx.AsyncClient(transport=httpx.MockTransport(fakes.handler))
        self.addAsyncCleanup(http.aclose)
        self.now = [0.0]
        return ShowNames(
            TVMazeClient(http, retry_delay=0),
            TMDBClient(http, lambda: key, retry_delay=0),
            clock=lambda: self.now[0],
        )

    async def test_the_clients_read_the_names(self) -> None:
        fakes = Fakes(**{"/tv/2316": TV, "/shows/5/akas": AKAS, "/movie/671": FILM})
        http = httpx.AsyncClient(transport=httpx.MockTransport(fakes.handler))
        self.addAsyncCleanup(http.aclose)
        tmdb = TMDBClient(http, lambda: "0123456789abcdef0123456789abcdef", retry_delay=0)
        show = await tmdb.known_names(tv=True, tmdb_id=2316)
        self.assertEqual(set(show.names), {"The Office", "The Office (US)"})
        self.assertEqual(show.countries, ("US",))
        film = await tmdb.known_names(tv=False, tmdb_id=671)
        self.assertEqual(
            set(film.names),
            {"Harry Potter and the Sorcerer's Stone", "Harry Potter and the Philosopher's Stone"},
        )
        self.assertEqual(film.countries, ())
        self.assertEqual(await TVMazeClient(http, retry_delay=0).akas(5), ("Kontoret", "The Office US"))

    async def test_a_show_with_its_names_and_countries(self) -> None:
        fakes = Fakes(**{"/tv/2316": TV, "/shows/5/akas": AKAS})
        names = self.made(fakes)
        request = SearchRequest(
            kind=SearchKind.EPISODE, title="The Office", season=1, episode=2, tvmaze_id=5, tmdb_id=2316
        )
        known = await names.known(request)
        self.assertIn("office us", known.names)
        self.assertIn("kontoret", known.names)
        self.assertEqual(known.countries, frozenset({"us", "usa"}))

    async def test_the_tmdb_id_comes_from_the_imdb_id(self) -> None:
        fakes = Fakes(
            **{"/find/tt0386676": {"tv_results": [{"id": 2316, "name": "The Office"}]}, "/tv/2316": TV, "/shows/5/akas": AKAS}
        )
        names = self.made(fakes)
        request = SearchRequest(
            kind=SearchKind.EPISODE,
            title="The Office",
            season=1,
            episode=2,
            tvmaze_id=5,
            imdb_id="tt0386676",
        )
        known = await names.known(request)
        self.assertIn("us", known.countries)

    async def test_a_film_asks_by_its_tmdb_id(self) -> None:
        names = self.made(Fakes(**{"/movie/671": FILM}))
        known = await names.known(
            SearchRequest(kind=SearchKind.MOVIE, title="Harry Potter", year=2001, tmdb_id=671)
        )
        self.assertIn("harry potter philosophers stone", known.names)

    async def test_an_answer_is_kept_and_not_asked_again(self) -> None:
        fakes = Fakes(**{"/tv/2316": TV, "/shows/5/akas": AKAS})
        names = self.made(fakes)
        request = SearchRequest(
            kind=SearchKind.EPISODE, title="The Office", season=1, episode=2, tvmaze_id=5, tmdb_id=2316
        )
        await names.known(request)
        asked = len(fakes.asked)
        self.now[0] = SHOW_NAMES_TTL_S - 1
        await names.known(request)
        self.assertEqual(len(fakes.asked), asked)
        self.now[0] = SHOW_NAMES_TTL_S + 1
        await names.known(request)
        self.assertGreater(len(fakes.asked), asked)

    async def test_a_failed_lookup_knows_nothing_and_is_tried_again_later(self) -> None:
        fakes = Fakes(**{"/tv/2316": TV})
        fakes.fail = True
        names = self.made(fakes)
        request = SearchRequest(
            kind=SearchKind.EPISODE, title="The Office", season=1, episode=2, tmdb_id=2316
        )
        self.assertEqual((await names.known(request)).names, frozenset())
        asked = len(fakes.asked)
        await names.known(request)
        self.assertEqual(len(fakes.asked), asked)  # not asked again at once
        fakes.fail = False
        self.now[0] = 700.0  # after the ten minutes
        self.assertIn("us", (await names.known(request)).countries)

    async def test_without_ids_nothing_is_asked(self) -> None:
        fakes = Fakes()
        names = self.made(fakes)
        known = await names.known(
            SearchRequest(kind=SearchKind.EPISODE, title="X", season=1, episode=1)
        )
        self.assertEqual(known.names, frozenset())
        self.assertEqual(fakes.asked, [])

    async def test_no_tmdb_key_is_a_failure_not_an_error(self) -> None:
        fakes = Fakes(**{"/shows/5/akas": AKAS})
        names = self.made(fakes, key="")
        request = SearchRequest(
            kind=SearchKind.EPISODE, title="X", season=1, episode=1, tvmaze_id=5, tmdb_id=9
        )
        known = await names.known(request)
        self.assertIn("kontoret", known.names)  # TVMaze's names still count
        with self.assertRaises(TMDBNotConfigured):
            await TMDBClient(
                httpx.AsyncClient(transport=httpx.MockTransport(fakes.handler)), lambda: ""
            ).known_names(tv=True, tmdb_id=9)


if __name__ == "__main__":
    unittest.main()
