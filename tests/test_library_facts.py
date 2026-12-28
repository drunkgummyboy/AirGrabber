"""The lengths and ratings of library titles (app/services/phone/library_facts.py): Plex's own lengths from its
section listing, TMDB's by id for the rest, kept in `<data>/library-facts.json`; TMDB is a fake."""

from __future__ import annotations

import asyncio
import json
import tempfile
import unittest
from pathlib import Path

from app.models.domain import TitleInfo
from app.models.plex import PlexTitle
from app.services.phone.library_facts import STALE_DAYS, CardFacts, FactBook
from app.services.tmdb import TMDBError, TMDBNotFound


def film(key: str, tmdb_id: int | None = None) -> PlexTitle:
    return PlexTitle(kind="movie", key=key, title="Film " + key, tmdb_id=tmdb_id)


def show(key: str, tmdb_id: int | None = None) -> PlexTitle:
    return PlexTitle(kind="show", key=key, title="Show " + key, tmdb_id=tmdb_id)


class FakeTMDB:
    """movie_info / tv_info over tables: id -> (runtime, vote_average, vote_count)."""

    def __init__(self) -> None:
        self.films: dict[int, tuple[int | None, float, int]] = {
            1: (136, 8.24, 1000),  # The Matrix-like: rated
            2: (95, 6.96, 50),
            3: (0, 0.0, 0),  # no votes, no runtime
        }
        self.shows: dict[int, tuple[int | None, float, int]] = {10: (None, 8.46, 400)}
        # id -> (the story, the scene picture's path)
        self.stories: dict[int, tuple[str, str | None]] = {
            1: ("The story of film one.", "/b1.jpg"),
            10: ("The story of a show.", "/s10.jpg"),
        }
        self.asked: list[tuple[str, int, str | None]] = []
        self.failing: set[int] = set()
        self.unknown: set[int] = set()
        self.gate: asyncio.Event | None = None

    async def _info(self, kind: str, id: int, language: str | None) -> TitleInfo:
        self.asked.append((kind, id, language))
        if self.gate is not None:
            await self.gate.wait()
        if id in self.unknown:
            raise TMDBNotFound("TMDB: not found (HTTP 404)")
        if id in self.failing:
            raise TMDBError("SECRET")
        table = self.films if kind == "movie" else self.shows
        runtime, average, votes = table.get(id, (None, 0.0, 0))
        story, picture = self.stories.get(id, ("", None))
        return TitleInfo(
            id=id, runtime=runtime or None, vote_average=average, vote_count=votes,
            overview=story, backdrop_path=picture,
        )

    async def movie_info(self, id: int, *, language: str | None = None) -> TitleInfo:
        return await self._info("movie", id, language)

    async def tv_info(self, id: int, *, language: str | None = None) -> TitleInfo:
        return await self._info("tv", id, language)


class FactBookCase(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.file = Path(self.folder.name) / "library-facts.json"
        self.tmdb = FakeTMDB()
        self.key = True
        self.today = 20_000.0  # days since the epoch, as the book counts
        self.book = self.new()

    def new(self) -> FactBook:
        book = FactBook(
            self.tmdb, lambda: self.key, path=self.file, wait_s=0.2,  # type: ignore[arg-type]
            today=lambda: int(self.today),
        )
        self.addAsyncCleanup(book.aclose)
        return book


class LookupTests(FactBookCase):
    async def test_a_ratings_are_what_the_title_page_shows_one_decimal_only_with_votes(self) -> None:
        titles = [film("a", 1), film("b", 2), film("c", 3), show("s", 10)]
        self.assertTrue(await self.book.settle(titles, length=False, rating=True, wait=True))
        self.assertEqual(self.book.rating_of(titles[0]), 8.2)
        self.assertEqual(self.book.rating_of(titles[1]), 7.0)  # 6.96 shows as 7.0
        self.assertIsNone(self.book.rating_of(titles[2]))  # no votes: the page shows none
        self.assertEqual(self.book.rating_of(titles[3]), 8.5)

    async def test_a_length_is_plexs_first_then_tmdbs_for_films_only(self) -> None:
        self.book.use_plex({"a": 140})
        titles = [film("a", 1), film("b", 2), film("c"), show("s", 10)]
        await self.book.settle(titles, length=True, rating=False, wait=True)
        self.assertEqual(self.book.length_of(titles[0]), 140)  # Plex's, not TMDB's 136
        self.assertEqual(self.book.length_of(titles[1]), 95)
        self.assertIsNone(self.book.length_of(titles[2]))  # no TMDB id, no Plex length
        self.assertIsNone(self.book.length_of(titles[3]))  # a show has no single length

    async def test_tmdb_is_asked_in_english_by_id_and_only_once_per_title(self) -> None:
        await self.book.settle([film("a", 1)], length=True, rating=True, wait=True)
        await self.book.settle([film("a", 1), film("a2", 1)], length=True, rating=True, wait=True)
        self.assertEqual(self.tmdb.asked, [("movie", 1, "en-US")])

    async def test_a_title_tmdb_does_not_know_is_known_to_have_nothing(self) -> None:
        self.tmdb.unknown = {1}
        title = film("a", 1)
        self.assertTrue(await self.book.settle([title], length=True, rating=True, wait=True))
        self.assertEqual((self.book.length_of(title), self.book.rating_of(title)), (None, None))

    async def test_a_failed_lookup_is_incomplete_and_asked_again(self) -> None:
        self.tmdb.failing = {1}
        title = film("a", 1)
        with self.assertLogs("app.services.phone.library_facts", "INFO") as logs:
            self.assertFalse(await self.book.settle([title], length=True, rating=True, wait=True))
        self.assertNotIn("SECRET", "\n".join(logs.output))
        self.tmdb.failing = set()
        self.assertTrue(await self.book.settle([title], length=True, rating=True, wait=True))
        self.assertEqual(self.book.rating_of(title), 8.2)

    async def test_without_a_tmdb_key_nothing_is_asked_and_it_is_complete(self) -> None:
        self.key = False
        self.assertTrue(await self.book.settle([film("a", 1)], length=True, rating=True, wait=True))
        self.assertEqual(self.tmdb.asked, [])
        self.assertIsNone(self.book.rating_of(film("a", 1)))

    async def test_without_wait_it_starts_them_and_says_incomplete(self) -> None:
        self.tmdb.gate = asyncio.Event()
        titles = [film("a", 1), film("b", 2)]
        self.assertFalse(await self.book.settle(titles, length=False, rating=False, wait=False))
        self.assertIsNone(self.book.rating_of(titles[0]))
        self.tmdb.gate.set()
        await asyncio.sleep(0.05)
        self.assertTrue(await self.book.settle(titles, length=False, rating=False, wait=False))
        self.assertEqual(self.book.rating_of(titles[1]), 7.0)

    async def test_it_waits_only_for_what_the_request_needs(self) -> None:
        self.tmdb.gate = asyncio.Event()  # TMDB never answers in this test
        self.book.use_plex({"a": 100})
        started = asyncio.get_running_loop().time()
        # Only the length is asked for, and Plex has it: nothing to wait for (still incomplete: ratings).
        self.assertFalse(await self.book.settle([film("a", 1)], length=True, rating=False, wait=True))
        self.assertLess(asyncio.get_running_loop().time() - started, 0.15)
        # A rating is asked for: it waits (up to wait_s) and gives up.
        started = asyncio.get_running_loop().time()
        self.assertFalse(await self.book.settle([film("a", 1)], length=False, rating=True, wait=True))
        self.assertGreaterEqual(asyncio.get_running_loop().time() - started, 0.18)
        self.tmdb.gate.set()


class CardFactsTests(FactBookCase):
    """What a card shows of a title, read from what is known: never a request of its own."""

    async def test_the_story_and_the_scene_picture_come_with_the_same_lookup(self) -> None:
        await self.book.settle([film("a", 1)], length=True, rating=True, wait=True)
        self.assertEqual(
            self.book.card_facts("movie", 1),
            CardFacts(length=136, rating=8.2, overview="The story of film one.", backdrop_path="/b1.jpg"),
        )
        self.assertEqual(self.tmdb.asked, [("movie", 1, "en-US")])  # nothing more than the rating's ask

    async def test_a_title_with_no_story_or_picture_has_none(self) -> None:
        await self.book.settle([film("b", 2)], length=True, rating=True, wait=True)
        self.assertEqual(
            self.book.card_facts("movie", 2),
            CardFacts(length=95, rating=7.0, overview=None, backdrop_path=None),
        )

    async def test_what_is_not_known_is_nothing_and_asks_nobody(self) -> None:
        self.assertIsNone(self.book.card_facts("movie", 1))
        self.assertIsNone(self.book.card_facts("show", 1))
        self.assertEqual(self.tmdb.asked, [])

    async def test_plexs_length_counts_for_a_film_before_tmdb_was_asked(self) -> None:
        self.book.use_plex({"a": 140})
        self.assertEqual(
            self.book.card_facts("movie", 1, plex_key="a"),
            CardFacts(length=140, rating=None, overview=None, backdrop_path=None),
        )
        self.assertIsNone(self.book.card_facts("movie", 1, plex_key="other"))

    async def test_a_show_has_no_length(self) -> None:
        await self.book.settle([show("s", 10)], length=True, rating=True, wait=True)
        facts = self.book.card_facts("show", 10)
        assert facts is not None
        self.assertEqual((facts.length, facts.rating, facts.overview), (None, 8.5, "The story of a show."))

    async def test_a_long_story_is_cut_at_a_word_with_an_ellipsis(self) -> None:
        self.tmdb.stories[1] = ("word " * 400, "/b1.jpg")
        await self.book.settle([film("a", 1)], length=True, rating=True, wait=True)
        facts = self.book.card_facts("movie", 1)
        assert facts is not None and facts.overview is not None
        self.assertLessEqual(len(facts.overview), 600)
        self.assertTrue(facts.overview.endswith("word…"), facts.overview[-12:])

    async def test_a_story_is_one_line(self) -> None:
        self.tmdb.stories[1] = ("First  line.\r\n\r\nSecond\tline. ", "/b1.jpg")
        await self.book.settle([film("a", 1)], length=True, rating=True, wait=True)
        facts = self.book.card_facts("movie", 1)
        assert facts is not None
        self.assertEqual(facts.overview, "First line. Second line.")

    async def test_ask_starts_the_lookups_and_never_waits(self) -> None:
        self.tmdb.gate = asyncio.Event()
        self.book.ask([("movie", 1), ("show", 10), ("movie", 1)])
        self.assertIsNone(self.book.card_facts("movie", 1))
        self.tmdb.gate.set()
        await asyncio.sleep(0.05)
        self.assertEqual(len(self.tmdb.asked), 2)  # each title once
        facts = self.book.card_facts("show", 10)
        assert facts is not None
        self.assertEqual(facts.backdrop_path, "/s10.jpg")

    async def test_ask_does_nothing_without_a_key_or_for_what_is_known(self) -> None:
        self.key = False
        self.book.ask([("movie", 1)])
        self.key = True
        await self.book.settle([film("a", 1)], length=True, rating=True, wait=True)
        before = len(self.tmdb.asked)
        self.book.ask([("movie", 1)])
        await asyncio.sleep(0.02)
        self.assertEqual(len(self.tmdb.asked), before)


class FileTests(FactBookCase):
    async def test_a_restart_does_not_ask_again_and_old_entries_are_asked_in_the_background(self) -> None:
        await self.book.settle([film("a", 1)], length=True, rating=True, wait=True)
        self.book.use_plex({"b": 90})
        await self.book.aclose()
        again = self.new()
        title = film("a", 1)
        self.assertTrue(await again.settle([title], length=True, rating=True, wait=True))
        self.assertEqual((again.length_of(title), again.rating_of(title)), (136, 8.2))
        self.assertEqual(again.length_of(film("b")), 90)  # Plex's length survives too
        self.assertEqual(len(self.tmdb.asked), 1)
        self.today += STALE_DAYS + 1  # a rating this old is asked again, meanwhile the old one stands
        self.tmdb.films[1] = (136, 9.04, 1200)
        self.tmdb.gate = asyncio.Event()
        later = self.new()
        self.assertTrue(await later.settle([title], length=False, rating=False, wait=False))
        self.assertEqual(later.rating_of(title), 8.2)
        self.tmdb.gate.set()
        await asyncio.sleep(0.05)
        self.assertEqual(later.rating_of(title), 9.0)

    async def test_the_story_is_kept_across_a_restart_without_asking_again(self) -> None:
        await self.book.settle([film("a", 1)], length=True, rating=True, wait=True)
        await self.book.aclose()
        again = self.new()
        facts = again.card_facts("movie", 1)
        assert facts is not None
        self.assertEqual((facts.overview, facts.backdrop_path), ("The story of film one.", "/b1.jpg"))
        await again.settle([film("a", 1)], length=True, rating=True, wait=True)
        self.assertEqual(len(self.tmdb.asked), 1)

    async def test_an_entry_from_before_the_story_is_asked_again_once(self) -> None:
        old = {"version": 1, "tmdb": {"movie:1": [136, 8.2, int(self.today)]}, "plex": {}}
        self.file.write_text(json.dumps(old), encoding="utf-8")
        book = self.new()
        facts = book.card_facts("movie", 1)
        assert facts is not None
        self.assertEqual((facts.length, facts.rating, facts.overview), (136, 8.2, None))  # still there
        await book.settle([film("a", 1)], length=False, rating=False, wait=False)
        await asyncio.sleep(0.05)
        self.assertEqual(len(self.tmdb.asked), 1)  # fresh, but without a story: once more
        again = book.card_facts("movie", 1)
        assert again is not None
        self.assertEqual(again.overview, "The story of film one.")
        await book.settle([film("a", 1)], length=False, rating=False, wait=False)
        await asyncio.sleep(0.05)
        self.assertEqual(len(self.tmdb.asked), 1)

    async def test_a_story_with_no_picture_path_of_a_known_shape_is_dropped(self) -> None:
        bad = {"version": 1, "tmdb": {"movie:1": [136, 8.2, int(self.today), "A story", "http://x/y?k=1"]}}
        self.file.write_text(json.dumps(bad), encoding="utf-8")
        facts = self.new().card_facts("movie", 1)
        assert facts is not None
        self.assertEqual((facts.overview, facts.backdrop_path), ("A story", None))

    async def test_the_file_holds_numbers_only_and_plexs_lengths_go_when_it_is_disconnected(self) -> None:
        self.book.use_plex({"a": 140})
        await self.book.settle([film("a", 1), show("s", 10)], length=True, rating=True, wait=True)
        await self.book.aclose()
        text = self.file.read_text(encoding="utf-8")
        self.assertNotIn("Film", text)
        data = json.loads(text)
        self.assertEqual(data["plex"], {"a": 140})
        self.assertEqual(set(data["tmdb"]), {"movie:1", "show:10"})
        self.assertFalse(self.file.with_name("library-facts.json.part").exists())
        self.book.use_plex({})
        self.assertIsNone(self.new().length_of(film("a")))

    async def test_a_damaged_file_is_just_read_again(self) -> None:
        for text in ("{nope", "[]", '{"version": 9}', '{"version": 1, "tmdb": 3, "plex": [1]}',
                     '{"version": 1, "tmdb": {"movie:x": [1, 2, 3], "movie:1": "a"}, "plex": {"1": "x"}}'):
            with self.subTest(text):
                self.file.write_text(text, encoding="utf-8")
                book = self.new()
                self.assertIsNone(book.rating_of(film("a", 1)))
                self.assertTrue(await book.settle([film("a", 1)], length=True, rating=True, wait=True))
                self.assertEqual(book.rating_of(film("a", 1)), 8.2)

    async def test_an_unwritable_place_only_costs_the_file(self) -> None:
        book = FactBook(self.tmdb, lambda: True, path=Path(self.folder.name) / "none" / "f.json")  # type: ignore[arg-type]
        self.assertTrue(await book.settle([film("a", 1)], length=True, rating=True, wait=True))
        self.assertEqual(book.rating_of(film("a", 1)), 8.2)
        await book.aclose()


if __name__ == "__main__":
    unittest.main()
