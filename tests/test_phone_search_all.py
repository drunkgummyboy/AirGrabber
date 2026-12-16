"""`GET /v1/search?q=` (app/services/phone/search_all.py): the library, films, series and people
grouped, over fakes of TMDB, find's items and the library's titles."""

from __future__ import annotations

import logging
import unittest
from collections.abc import Sequence
from datetime import UTC, date, datetime
from typing import Any

from app.models import DiscoverShow, Movie, PairedPhone, Profile, ProfileColour, Settings
from app.models.person import PersonMatch
from app.models.plex import PlexTitle
from app.services.folder_library.match import title_key
from app.services.phone.search_all import LibraryTitle, PhoneSearchAll
from app.services.phone.server import Reply, Request
from app.services.tmdb import TMDBError

NOW = datetime(2026, 12, 13, 12, 0, tzinfo=UTC)

DUNE = Movie(id=1, title="Dune", release_date=date(2021, 9, 15), original_language="en")
PART_TWO = Movie(id=2, title="Dune: Part Two", release_date=date(2024, 3, 1),
                 original_language="en", genre_ids=(878,))
HINDI = Movie(id=3, title="Dune Hindi", original_language="hi")
PROPHECY = DiscoverShow(id=10, name="Dune: Prophecy", original_language="en")


def phone(profile_id: int = 1) -> PairedPhone:
    return PairedPhone(
        id="d", name="Tablet", token_hash="h", profile_id=profile_id, paired_at=NOW
    )


def item(kind: str, id: int, title: str, year: int | None, state: str) -> dict[str, Any]:
    return {"kind": kind, "id": id, "title": title, "year": year, "poster_url": None,
            "overview": "", "state": state, "out": True}


class FakeDiscovery:
    def __init__(self) -> None:
        self.has_tmdb_key = True
        self.films = [DUNE, PART_TWO, HINDI]
        self.shows = [PROPHECY]
        self.people = [
            PersonMatch(id=137427, name="Denis Villeneuve", department="Directing",
                        profile_path="/d.jpg", known_for=("Dune", "Arrival", "Sicario")),
        ]
        self.down = False
        self.asked: list[str] = []

    async def search_movies(self, query: str, *, limit: int = 12) -> list[Movie]:
        self.asked.append(query)
        if self.down:
            raise TMDBError("x")
        return self.films[:limit]

    async def search_shows(self, query: str, *, limit: int = 12) -> list[DiscoverShow]:
        if self.down:
            raise TMDBError("x")
        return self.shows[:limit]

    async def search_people(self, name: str) -> list[PersonMatch]:
        if self.down:
            raise TMDBError("x")
        return list(self.people)


class FakeFind:
    def __init__(self) -> None:
        self.had: set[tuple[str, int]] = set()
        self.offered: list[int] = []

    async def items_of(
        self, films: Sequence[Movie], shows: Sequence[DiscoverShow], person: int
    ) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
        self.offered += [film.id for film in films]

        def state(kind: str, id: int) -> str:
            return "in_library" if (kind, id) in self.had else "new"

        return (
            [item("movie", f.id, f.title, f.year, state("movie", f.id)) for f in films],
            [item("series", s.id, s.name, None, state("series", s.id)) for s in shows],
        )


class Profiles:
    def get(self, profile_id: int) -> Profile | None:
        if profile_id != 1:
            return None
        return Profile(id=1, colour=ProfileColour.BLUE, created_at=NOW)


class SearchCase(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.discovery = FakeDiscovery()
        self.find = FakeFind()
        self.settings = Settings()
        self.titles: list[LibraryTitle] = []
        test = self

        class Stored:
            @property
            def current(self) -> Settings:
                return test.settings

        async def titles() -> list[LibraryTitle]:
            return list(self.titles)

        self.route = PhoneSearchAll(
            self.find,  # type: ignore[arg-type]
            self.discovery,  # type: ignore[arg-type]
            Stored(),  # type: ignore[arg-type]
            Profiles(),  # type: ignore[arg-type]
            titles,
        ).routes()[("GET", "/v1/search")]

    async def get(self, q: str = "dune", profile_id: int = 1) -> Reply:
        reply = await self.route(Request("GET", "/v1/search", {"q": q}, {}, phone(profile_id)))
        assert isinstance(reply, Reply)
        return reply

    async def body(self, q: str = "dune") -> dict[str, Any]:
        reply = await self.get(q)
        self.assertEqual(reply.status, 200, reply.body)
        return reply.body


def title(kind: str, name: str, *, tmdb: int | None, year: int | None = None,
          source: str = "plex", key: str = "55") -> LibraryTitle:
    return LibraryTitle(
        PlexTitle(kind=kind, key=key, title=name, year=year, tmdb_id=tmdb, thumb="/t"),
        source,
    )


class GroupTests(SearchCase):
    async def test_four_groups(self) -> None:
        self.find.had = {("movie", 1)}
        self.titles = [title("movie", "Dune", tmdb=1, year=2021)]
        body = await self.body()
        self.assertEqual(
            body["library"],
            [{**item("movie", 1, "Dune", 2021, "in_library"), "source": "plex",
              "plex_key": "55", "folder_key": None}],
        )
        self.assertEqual([one["id"] for one in body["films"]], [2, 3])
        self.assertEqual([one["id"] for one in body["series"]], [10])
        self.assertEqual(
            body["people"],
            [{"id": 137427, "name": "Denis Villeneuve", "department": "Directing",
              "photo_url": "https://image.tmdb.org/t/p/w185/d.jpg",
              "known_for": ["Dune", "Arrival"]}],
        )
        self.assertNotIn("message", body)

    async def test_hidden_languages_and_genres_stay_hidden(self) -> None:
        self.settings = Settings(
            discover_hide_languages=("hi",), discover_hide_film_genres=(878,)
        )
        self.assertEqual([one["id"] for one in (await self.body())["films"]], [1])

    async def test_what_you_have_is_shown_even_when_its_language_is_hidden(self) -> None:
        self.settings = Settings(discover_hide_languages=("hi",))
        self.find.had = {("movie", 3)}
        body = await self.body()
        self.assertEqual([one["id"] for one in body["library"]], [3])

    async def test_the_library_by_its_own_titles_too(self) -> None:
        self.discovery.films, self.discovery.shows = [], []
        self.titles = [
            title("movie", "Duné: Extended", tmdb=9, year=1984, source="folders",
                  key=title_key("movie", 9)),
            title("show", "Dunes of Fire", tmdb=77, key="12"),
            title("movie", "Heat", tmdb=949, key="13"),
        ]
        body = await self.body("dune")
        self.assertEqual(
            [(one["kind"], one["title"], one["id"], one["source"], one["plex_key"],
              one["folder_key"]) for one in body["library"]],
            [("movie", "Duné: Extended", 9, "folders", None, "folder:movie:9"),
             ("series", "Dunes of Fire", 77, "plex", "12", None)],
        )
        self.assertEqual(body["library"][0]["thumb"], None)
        self.assertEqual(body["library"][1]["thumb"], "/t")

    async def test_a_hit_in_your_folders_only_carries_the_key_to_open_it(self) -> None:
        self.find.had = {("movie", 1)}  # TMDB's own hit, had from the folders
        self.titles = [title("movie", "Dune", tmdb=1, year=2021, source="folders",
                             key=title_key("movie", 1))]
        (one,) = (await self.body())["library"]
        self.assertEqual(
            (one["source"], one["plex_key"], one["folder_key"]), ("folders", None, "folder:movie:1")
        )

    async def test_a_title_in_plex_and_the_folders_is_one_row(self) -> None:
        self.discovery.films, self.discovery.shows = [], []
        self.titles = [
            title("movie", "Dune", tmdb=1, year=2021),
            title("movie", "Dune", tmdb=1, year=2021, source="folders", key="folder:1"),
        ]
        self.assertEqual([one["source"] for one in (await self.body())["library"]], ["plex"])

    async def test_every_word_has_to_be_there(self) -> None:
        self.discovery.films, self.discovery.shows = [], []
        self.titles = [title("movie", "Dune: Part Two", tmdb=2)]
        self.assertEqual(len((await self.body("part du"))["library"]), 1)
        self.assertEqual((await self.body("dune three"))["library"], [])


class TroubleTests(SearchCase):
    async def test_without_tmdb_the_library_still_answers(self) -> None:
        self.titles = [title("movie", "Dune", tmdb=1)]
        self.discovery.down = True
        body = await self.body()
        self.assertEqual([one["id"] for one in body["library"]], [1])
        self.assertEqual((body["films"], body["series"], body["people"]), ([], [], []))
        self.assertTrue(body["message"])

    async def test_without_a_key(self) -> None:
        self.titles = [title("movie", "Dune", tmdb=1)]
        self.discovery.has_tmdb_key = False
        body = await self.body()
        self.assertEqual(len(body["library"]), 1)
        self.assertEqual(self.discovery.asked, [])
        self.assertIn("TMDB", body["message"])

    async def test_text_too_short_or_too_long(self) -> None:
        for q in ("d", " ", "x" * 101):
            self.assertEqual((await self.get(q)).status, 400)

    async def test_a_removed_persons_device(self) -> None:
        self.assertEqual((await self.get(profile_id=9)).status, 401)

    async def test_neither_the_text_nor_a_title_reaches_the_log(self) -> None:
        self.titles = [title("movie", "Dune", tmdb=1)]
        with self.assertLogs("app", logging.DEBUG) as logs:
            await self.body("villeneuve")
        said = " ".join(logs.output).casefold()
        self.assertNotIn("villeneuve", said)
        self.assertNotIn("dune", said)


if __name__ == "__main__":
    unittest.main()
