"""What look A shows on a card: scene picture, story, genres, rating and length (docs/companion/
2026-12-27-tv-people-and-cards-contract.md, S3), from what the PC already has; asked for with `details=1`
on `/v1/library-page`, its continue row, `/v1/shortlist` and `/v1/for-you`. Never a TMDB call in the
request, never a wait; nothing changes without `details=1`."""

from __future__ import annotations

import asyncio
import json
import tempfile
import unittest
from pathlib import Path
from typing import Any

from app.models.domain import TMDB_IMAGE_BASE
from app.services.phone.card_details import CardDetails
from app.services.phone.genre_book import GenreBook
from app.services.phone.library_facts import FactBook
from app.services.phone.library_page import PhoneLibraryPage
from app.services.phone.server import Reply, Request
from tests.test_library_facts import FakeTMDB
from tests.test_phone_library_page import DUNE, FakeLibrary, SEVERANCE, phone

NEW_KEYS = {"genres", "length_min", "overview", "backdrop_url"}  # `rating` is a gem's own too


class BooksCase(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.tmdb = FakeTMDB()
        self.key = True
        self.facts = FactBook(
            self.tmdb, lambda: self.key, path=Path(self.folder.name) / "facts.json"  # type: ignore[arg-type]
        )
        self.genres = GenreBook(
            self.tmdb, lambda: self.key, path=Path(self.folder.name) / "genres.json"  # type: ignore[arg-type]
        )
        self.addAsyncCleanup(self.facts.aclose)
        self.addAsyncCleanup(self.genres.aclose)
        self.details = CardDetails(self.facts, self.genres)

    async def known(self) -> None:
        """What a library lookup has found by the time a card is asked for: film 1 and show 10."""
        await self.facts.settle(
            [DUNE.model_copy(update={"tmdb_id": 1}), SEVERANCE.model_copy(update={"tmdb_id": 10})],
            length=True, rating=True, wait=True,
        )


class AddTests(BooksCase):
    async def test_a_library_film_card_gets_everything_known(self) -> None:
        await self.known()
        self.genres.use_plex({"20": ("Science Fiction", "Adventure")})
        self.facts.use_plex({"20": 155})
        item: dict[str, Any] = {"key": "20", "plex_key": "20", "tmdb_id": 1, "title": "Dune"}
        self.details.add([item], default_kind="movie")
        self.assertEqual(item["length_min"], 155)  # Plex's, not TMDB's 136
        self.assertEqual(item["rating"], 8.2)
        self.assertEqual(item["overview"], "The story of film one.")
        self.assertEqual(item["backdrop_url"], f"{TMDB_IMAGE_BASE}w1280/b1.jpg")
        self.assertEqual(item["genres"], ["Science Fiction", "Adventure"])

    async def test_a_continue_card_finds_plexs_length_by_its_key(self) -> None:
        self.facts.use_plex({"20": 155})
        item: dict[str, Any] = {"kind": "movie", "shelf": "plex", "key": "20", "tmdb_id": 1}
        folder: dict[str, Any] = {"kind": "movie", "shelf": "downloaded", "key": "20", "tmdb_id": 1}
        self.details.add([item, folder])
        self.assertEqual((item["length_min"], folder["length_min"]), (155, None))

    async def test_a_show_card_has_no_length(self) -> None:
        await self.known()
        item: dict[str, Any] = {"key": "10", "tmdb_id": 10}
        self.details.add([item], default_kind="show")
        self.assertEqual((item["length_min"], item["rating"], item["overview"]), (None, 8.5, "The story of a show."))

    async def test_what_is_not_known_is_nothing_never_a_wait_and_the_lookup_starts(self) -> None:
        self.tmdb.gate = asyncio.Event()
        item: dict[str, Any] = {"kind": "movie", "tmdb_id": 1}
        self.details.add([item])
        self.assertEqual(
            {name: item[name] for name in NEW_KEYS | {"rating"}},
            {"genres": [], "length_min": None, "overview": None, "backdrop_url": None, "rating": None},
        )
        self.tmdb.gate.set()
        await asyncio.sleep(0.05)
        again: dict[str, Any] = {"kind": "movie", "tmdb_id": 1}
        self.details.add([again])
        self.assertEqual(again["overview"], "The story of film one.")  # the next answer has it
        self.assertEqual(len(self.tmdb.asked), 2)  # the facts' and the genres' own, once each

    async def test_each_row_kind_finds_its_title(self) -> None:
        await self.known()
        continuing: dict[str, Any] = {"kind": "movie", "tmdb_id": 1, "key": "20"}
        pick_film: dict[str, Any] = {"kind": "movie", "tmdb_id": 1, "suggestion_id": 5, "plex_key": None}
        pick_series: dict[str, Any] = {"kind": "series", "tmdb_id": None, "suggestion_id": 10}
        coming: dict[str, Any] = {"kind": "series", "tmdb_id": 10, "show_id": 7}
        gem: dict[str, Any] = {"kind": "series", "id": 10, "rating": 7.7}
        for one in (continuing, pick_film, pick_series, coming, gem):
            self.details.add([one])
        self.assertEqual(continuing["overview"], "The story of film one.")
        self.assertEqual(pick_film["overview"], "The story of film one.")
        self.assertEqual(pick_series["overview"], "The story of a show.")
        self.assertEqual(coming["backdrop_url"], f"{TMDB_IMAGE_BASE}w1280/s10.jpg")
        self.assertEqual((gem["overview"], gem["rating"]), ("The story of a show.", 7.7))  # its own rating stays

    async def test_a_card_that_says_something_keeps_it(self) -> None:
        await self.known()
        item: dict[str, Any] = {"kind": "movie", "tmdb_id": 1, "overview": "Its own", "genres": ["Drama"]}
        self.details.add([item])
        self.assertEqual((item["overview"], item["genres"]), ("Its own", ["Drama"]))

    async def test_a_card_with_no_title_id_gets_the_empty_keys(self) -> None:
        item: dict[str, Any] = {"kind": "movie", "tmdb_id": None, "title": "A file"}
        self.details.add([item])
        self.assertEqual(item["genres"], [])
        self.assertEqual((item["overview"], item["backdrop_url"], item["length_min"]), (None, None, None))
        for bad in (True, "7", 0, -3, 1.5, [1]):
            odd: dict[str, Any] = {"kind": "movie", "tmdb_id": bad}
            self.details.add([odd])
            self.assertIsNone(odd["overview"], bad)
        self.assertEqual(self.tmdb.asked, [])

    async def test_without_a_tmdb_key_nothing_is_asked(self) -> None:
        self.key = False
        self.details.add([{"kind": "movie", "tmdb_id": 1}, {"kind": "series", "tmdb_id": 10}])
        await asyncio.sleep(0.02)
        self.assertEqual(self.tmdb.asked, [])

    async def test_without_the_books_the_keys_are_still_there_and_empty(self) -> None:
        item: dict[str, Any] = {"kind": "movie", "tmdb_id": 1}
        CardDetails(None, None).add([item])
        self.assertEqual((item["genres"], item["overview"], item["rating"]), ([], None, None))


class LibraryPageRoutes(BooksCase):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        self.library = FakeLibrary()
        # the titles the fake library holds, as TMDB knows them
        self.tmdb.films[438631] = (155, 8.0, 100)
        self.tmdb.shows[95396] = (None, 8.5, 400)
        self.tmdb.stories[438631] = ("The story of film one.", "/b1.jpg")
        self.tmdb.stories[95396] = ("The story of a show.", "/s10.jpg")
        profiles: Any = type("P", (), {"get": staticmethod(lambda id: object())})()
        self.routes = PhoneLibraryPage(
            self.library, profiles, self.genres, facts=self.facts, details=self.details  # type: ignore[arg-type]
        ).routes()

    async def ask(self, path: str, query: dict[str, str] | None = None) -> Reply:
        reply = await self.routes[("GET", path)](Request("GET", path, query or {}, {}, phone(7)))
        json.dumps(reply.body)
        return reply

    async def known(self) -> None:
        await self.facts.settle([DUNE, SEVERANCE], length=True, rating=True, wait=True)

    async def test_the_page_adds_nothing_without_details(self) -> None:
        await self.known()
        for path, query in (("/v1/library-page", {"kind": "movie"}), ("/v1/library-page/continue", {})):
            reply = await self.ask(path, query)
            for card in reply.body["items"]:
                self.assertFalse(NEW_KEYS & card.keys(), (path, card.keys()))

    async def test_the_page_cards_say_what_the_pc_knows_with_details(self) -> None:
        await self.known()
        self.facts.use_plex({"20": 156})
        reply = await self.ask("/v1/library-page", {"kind": "movie", "details": "1"})
        self.assertEqual(reply.status, 200, reply.body)
        dune = next(card for card in reply.body["items"] if card["key"] == "20")
        self.assertEqual(
            (dune["overview"], dune["length_min"], dune["rating"]),
            ("The story of film one.", 156, 8.0),
        )
        self.assertEqual(dune["backdrop_url"], f"{TMDB_IMAGE_BASE}w1280/b1.jpg")
        for card in reply.body["items"]:
            self.assertLessEqual(NEW_KEYS, card.keys())

    async def test_a_shows_page_and_the_continue_row_too(self) -> None:
        await self.known()
        reply = await self.ask("/v1/library-page", {"kind": "show", "details": "1"})
        severance = next(card for card in reply.body["items"] if card["key"] == "10")
        self.assertEqual(severance["overview"], "The story of a show.")
        reply = await self.ask("/v1/library-page/continue", {"details": "1"})
        by_title = {card["title"]: card for card in reply.body["items"]}
        self.assertEqual(by_title["Severance"]["backdrop_url"], f"{TMDB_IMAGE_BASE}w1280/s10.jpg")
        self.assertLessEqual(NEW_KEYS, by_title["Dune"].keys())

    async def test_only_the_value_1_asks_for_details(self) -> None:
        await self.known()
        for value in ("", "0", "true", "yes", "2"):
            reply = await self.ask("/v1/library-page", {"kind": "show", "details": value})
            self.assertFalse(NEW_KEYS & reply.body["items"][0].keys(), value)


if __name__ == "__main__":
    unittest.main()
