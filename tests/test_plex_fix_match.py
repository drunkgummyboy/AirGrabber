"""Plex's Fix match (PlexService.fix_match, owner's findings 2026-12-02): Plex's own search by "tmdb-<id>", else by
name and year, and a match only to a result that is that TMDB film. A fake Plex Media Server answers through
httpx.MockTransport from tests/fixtures/plex/ (matches_*.json); nothing reaches the network, the token only ever in
its header, no redirect followed."""

from __future__ import annotations

from typing import Any
from unittest import mock

import httpx

from app.services.plex import PlexError
from tests.plex_link import TOKEN
from tests.test_plex_playing import FakeServer, PlayingTestCase, fixture

NARNIA = 10140  # The Voyage of the Dawn Treader
NAME = "The Chronicles of Narnia: The Voyage of the Dawn Treader"


class MatchServer(FakeServer):
    """FakeServer plus /library/metadata/77384/matches (`answers`, one per search, in turn;
    the last one repeats) and its PUT …/match."""

    def __init__(self) -> None:
        super().__init__()
        self.answers: list[Any] = [fixture("matches_movie.json")]

    def __call__(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if request.headers.get("X-Plex-Token") == TOKEN and self.status == 200:
            if path == "/library/metadata/77384/matches":
                self.requests.append(request)
                answer = self.answers.pop(0) if len(self.answers) > 1 else self.answers[0]
                return httpx.Response(200, json=answer)
            if path == "/library/metadata/77384/match" and request.method == "PUT":
                self.requests.append(request)
                return httpx.Response(200)
        return super().__call__(request)


class FixMatchTests(PlayingTestCase):
    async def asyncSetUp(self) -> None:
        with mock.patch("tests.test_plex_playing.FakeServer", MatchServer):
            await super().asyncSetUp()
        assert isinstance(self.server, MatchServer)
        self.server: MatchServer

    async def test_the_new_agent_by_tmdb_id(self) -> None:
        self.assertTrue(await self.plex.fix_match("77384", NARNIA, name=NAME, year=2010))
        search, match = self.server.requests
        self.assertEqual(search.url.params["title"], f"tmdb-{NARNIA}")
        self.assertEqual(search.url.params["manual"], "1")
        self.assertEqual(match.method, "PUT")
        self.assertEqual(match.url.params["guid"], "plex://movie/5d7768284de0ee001fcc8b9b")
        self.assertEqual(match.url.params["name"], NAME)
        self.assertEqual(match.url.params["year"], "2010")
        for request in (search, match):
            self.assert_token_in_header_only(request)

    async def test_the_old_agent_by_the_guid_that_names_the_id(self) -> None:
        self.server.answers = [fixture("matches_old_agent.json")]
        self.assertTrue(await self.plex.fix_match("77384", NARNIA, name=NAME, year=2010))
        match = self.last()
        self.assertEqual(match.url.params["guid"], f"com.plexapp.agents.themoviedb://{NARNIA}?lang=en")

    async def test_by_name_when_the_id_search_finds_nothing_that_fits(self) -> None:
        wrong_year = fixture("matches_movie.json")
        for result in wrong_year["MediaContainer"]["SearchResult"]:
            result["year"] = 1990
        self.server.answers = [wrong_year, fixture("matches_movie.json")]
        self.assertTrue(await self.plex.fix_match("77384", NARNIA, name=NAME, year=2010))
        first, second, match = self.server.requests
        self.assertEqual((second.url.params["title"], second.url.params["year"]), (NAME, "2010"))
        self.assertEqual(match.url.params["guid"], "plex://movie/5d7768284de0ee001fcc8b9b")

    async def test_nothing_that_is_that_film_matches_nothing(self) -> None:
        self.server.answers = [{"MediaContainer": {"size": 0}}]
        self.assertFalse(await self.plex.fix_match("77384", NARNIA, name=NAME, year=2010))
        self.assertFalse(any(request.method == "PUT" for request in self.server.requests))
        # A Plex film by another name is never taken from the search by name.
        self.server.answers = [{"MediaContainer": {"size": 0}}, fixture("matches_movie.json")]
        self.assertFalse(await self.plex.fix_match("77384", NARNIA, name="Something Else", year=2010))
        self.assertFalse(any(request.method == "PUT" for request in self.server.requests))

    async def test_a_bad_key_is_never_asked_and_a_redirect_never_followed(self) -> None:
        with self.assertRaises(PlexError):
            await self.plex.fix_match("../1", NARNIA, name=NAME, year=2010)
        self.assertEqual(self.server.requests, [])
        self.server.status = 302
        with self.assertRaises(PlexError):
            await self.plex.fix_match("77384", NARNIA, name=NAME, year=2010)
        self.assertEqual(len(self.server.requests), 1)

    async def test_the_log_never_holds_the_name_key_or_guid(self) -> None:
        with self.assertLogs("app.services.plex", "DEBUG") as logs:
            await self.plex.fix_match("77384", NARNIA, name=NAME, year=2010)
        text = "\n".join(logs.output)
        for secret in (NAME, "77384", "5d7768284de0ee001fcc8b9b", str(NARNIA), TOKEN):
            self.assertNotIn(secret, text)
