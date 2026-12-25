"""The window's Library page for the desktop app (app/services/phone/library_page.py): the window's own filters,
sort and card lines over a fake PlexLibraryService; nothing reaches Plex, TMDB or a folder."""

from __future__ import annotations

import asyncio
import json
import tempfile
import unittest
from pathlib import Path
from datetime import UTC, datetime
from typing import Any

from app.models import LibraryViewChoice, PairedPhone
from app.models.domain import TitleInfo
from app.models.plex import PlexContinue, PlexTitle, PlexVideo
from app.services.phone.genre_book import GenreBook
from app.services.phone.library_facts import FactBook
from app.services.phone.library_page import PhoneLibraryPage
from app.services.phone.server import Reply, Request
from app.services.plex import PlexError
from app.services.tmdb import TMDBError, TMDBNotFound
from app.services.plex_library import LibraryContents, LibraryShow
from app.services.watch_book import PlaceCount, WatchBook

NOW = datetime(2026, 11, 30, 12, 0, tzinfo=UTC)


def phone(person: int = 1) -> PairedPhone:
    return PairedPhone(id="d1", name="PC", token_hash="0" * 64, profile_id=person, paired_at=NOW)


def show(key: str, name: str, **fields: Any) -> PlexTitle:
    return PlexTitle(kind="show", key=key, title=name, **fields)


def film(key: str, name: str, **fields: Any) -> PlexTitle:
    return PlexTitle(kind="movie", key=key, title=name, **fields)


SEVERANCE = show("10", "Severance", year=2022, thumb="/library/metadata/10/thumb/1", seasons=2, episodes=19,
                 show_id=44933, tmdb_id=95396, imdb_id="tt11280740",
                 added_at=datetime(2026, 11, 1, tzinfo=UTC))
ANDOR = show("11", "Andor", year=2022, seasons=2, episodes=24, added_at=datetime(2026, 11, 20, tzinfo=UTC))
DUNE = film("20", "Dune", year=2021, resolution="720p", tmdb_id=438631)
HEAT = film("folder:movie:949", "Heat", year=1995, thumb="/heat.jpg", resolution="4K", tmdb_id=949)


class FakeLibrary:
    def __init__(self) -> None:
        self.merged = False
        self.can_merge = True
        self.shelves_asked: list[str | None] = []
        self.views: list[bool | None] = []  # the device's own choice, as passed on
        self.followed: list[str] = []
        self.persons: list[int | None] = []
        self.continue_error = False
        self.changed: list[tuple[str, str, int | None]] = []  # (watched / removed, video key, person)
        self.change_error = False
        self.matched: list[tuple[str, int]] = []
        self.match_answer: bool | Exception = True

    def shelves(self) -> tuple[str, ...]:
        return ("plex", "downloaded")

    def merged_for(self, one_list: bool | None) -> bool:
        return self.merged if one_list is None else one_list

    async def contents(
        self, *, profile_id: int, shelf: str | None = None, one_list: bool | None = None
    ) -> LibraryContents:
        self.persons.append(profile_id)
        self.shelves_asked.append(shelf)
        if shelf == "all" and self.merged_for(one_list):
            folder = film("folder:movie:438631", "Dune", tmdb_id=438631)
            return LibraryContents(films=(DUNE, HEAT), twins={DUNE.key: folder})
        return LibraryContents(
            shows=(
                LibraryShow(SEVERANCE, following=True, gaps=2),
                LibraryShow(ANDOR, following=False, ended=True),
            ),
            films=(DUNE, HEAT),
            checked_at=NOW,
        )

    async def continue_watching(
        self, shelf: str | None = None, *, profile_id: int | None = None, one_list: bool | None = None
    ) -> list[PlexContinue]:
        self.persons.append(profile_id)
        self.views.append(one_list)
        if self.continue_error:
            raise PlexError("down")
        video = PlexVideo(key="501", file="", season=2, episode=3, title="Who Is Alive?",
                          view_offset_ms=600_000, duration_ms=3_000_000, last_viewed_at=1_764_500_000)
        return [PlexContinue(title=SEVERANCE, video=video),
                PlexContinue(title=DUNE, video=PlexVideo(key="20", file="", view_offset_ms=0, duration_ms=0))]

    async def follow(
        self, title: PlexTitle, *, profile_id: int, auto_download: bool | None = None
    ) -> bool:
        self.followed.append(title.key)
        return True

    async def fix_match(self, title: PlexTitle, tmdb_id: int) -> bool:
        if isinstance(self.match_answer, Exception):
            raise self.match_answer
        self.matched.append((title.key, tmdb_id))
        return self.match_answer

    async def continue_watched(
        self, item: PlexContinue, *, profile_id: int | None = None, one_list: bool | None = None
    ) -> None:
        self.views.append(one_list)
        if self.change_error:
            raise PlexError("down")
        self.changed.append(("watched", item.video.key, profile_id))

    async def continue_removed(
        self, item: PlexContinue, *, profile_id: int | None = None, one_list: bool | None = None
    ) -> None:
        self.views.append(one_list)
        if self.change_error:
            raise PlexError("down")
        self.changed.append(("removed", item.video.key, profile_id))


class PageTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.library = FakeLibrary()
        profiles: Any = type("P", (), {"get": staticmethod(lambda id: object())})()
        self.routes = PhoneLibraryPage(self.library, profiles).routes()  # type: ignore[arg-type]

    async def ask(self, method: str, path: str, query: dict[str, str] | None = None,
                  body: dict[str, Any] | None = None) -> Reply:
        reply = await self.routes[(method, path)](Request(method, path, query or {}, body or {}, phone(7)))
        json.dumps(reply.body)
        return reply

    async def test_show_cards_as_the_window_draws_them(self) -> None:
        reply = await self.ask("GET", "/v1/library-page", {"sort": "name"})
        body = reply.body
        self.assertEqual((body["shelves"], body["shelf"], body["counts"]),
                         (["plex", "downloaded"], "plex", {"shows": 2, "films": 2}))
        andor, severance = body["items"]
        self.assertEqual(
            {key: severance[key] for key in ("title", "line", "gaps", "gaps_text", "following", "ended",
                                             "show_id", "thumb", "poster_url", "imdb_id")},
            {"title": "Severance", "line": "2 seasons · 19 episodes", "gaps": 2, "gaps_text": "2 gaps",
             "following": True, "ended": False, "show_id": 44933, "thumb": "/library/metadata/10/thumb/1",
             "poster_url": None, "imdb_id": "tt11280740"},
        )
        self.assertEqual((andor["gaps_text"], andor["ended"]), ("", True))
        self.assertEqual(self.library.persons, [7])  # the device's own person

    async def test_the_windows_filters_and_sorts(self) -> None:
        async def names(**query: str) -> list[str]:
            return [item["title"] for item in (await self.ask("GET", "/v1/library-page", query)).body["items"]]

        self.assertEqual(await names(), ["Andor", "Severance"])  # recently added first
        self.assertEqual(await names(filter="not_followed"), ["Andor"])
        self.assertEqual(await names(filter="gaps"), ["Severance"])
        self.assertEqual(await names(filter="ended"), ["Andor"])
        self.assertEqual(await names(q="sever"), ["Severance"])
        self.assertEqual(await names(kind="movie", filter="4k"), ["Heat"])
        for bad in ({"filter": "4k"}, {"kind": "film"}, {"sort": "size"}, {"shelf": "nas"}):
            self.assertEqual((await self.ask("GET", "/v1/library-page", bad)).status, 400, bad)

    async def test_a_folder_only_film_below_1080p_offers_upgrade_too(self) -> None:
        """2026-12-18: `/v1/releases`' upgrade now takes it (tests/test_phone_upgrade.py), so the
        card's `can_upgrade` is what the folder copy's own resolution says."""
        from app.services.phone.library_page import film_card

        card = film_card(film("folder:movie:7", "Old", resolution="720p", tmdb_id=7), {})
        self.assertEqual((card["resolution"], card["can_upgrade"], card["sources"]),
                         ("720p", True, ["downloaded"]))
        card = film_card(film("folder:movie:8", "New", resolution="1080p", tmdb_id=8), {})
        self.assertEqual(card["can_upgrade"], False)

    async def test_film_cards(self) -> None:
        items = (await self.ask("GET", "/v1/library-page", {"kind": "movie", "sort": "name"})).body["items"]
        dune, heat = items
        self.assertEqual((dune["line"], dune["resolution"], dune["can_upgrade"]), ("2021", "720p", True))
        self.assertEqual(heat["can_upgrade"], False)
        self.assertIsNone(heat["thumb"])  # a folder title: TMDB's poster, never a Plex path
        self.assertTrue(heat["poster_url"].startswith("https://image.tmdb.org/"))

    async def test_the_one_list(self) -> None:
        self.library.merged = True
        body = (await self.ask("GET", "/v1/library-page",
                               {"shelf": "all", "kind": "movie", "sort": "name"})).body
        self.assertEqual((body["shelf"], body["view"], body["shelves"]),
                         ("all", "one", ["plex", "downloaded"]))
        dune, heat = body["items"]
        self.assertEqual({key: dune[key] for key in ("sources", "plex_key", "folder_key", "play_key")},
                         {"sources": ["plex", "downloaded"], "plex_key": "20",
                          "folder_key": "folder:movie:438631", "play_key": "movie:438631"})
        self.assertEqual((heat["sources"], heat["plex_key"], heat["play_key"]),
                         (["downloaded"], None, "movie:949"))

    async def test_in_two_parts_an_ask_for_the_one_list_gets_the_main_part(self) -> None:
        body = (await self.ask("GET", "/v1/library-page", {"shelf": "all", "kind": "movie"})).body
        self.assertEqual((body["shelf"], body["view"]), ("plex", "two"))
        dune = next(item for item in body["items"] if item["key"] == "20")
        self.assertEqual((dune["sources"], dune["plex_key"], dune["play_key"]),
                         (["plex"], "20", "plex:20"))
        # A device that doesn't know the one list gets its parts as before, chosen or not.
        self.library.merged = True
        body = (await self.ask("GET", "/v1/library-page")).body
        self.assertEqual((body["shelf"], self.library.shelves_asked[-1]), ("plex", None))

    async def test_a_devices_own_view_wins_over_the_pcs(self) -> None:
        async def asked(own: str | None, path: str, query: dict[str, str]) -> Reply:
            device = phone(7).model_copy(update={"library_view": LibraryViewChoice(own) if own else None})
            return await self.routes[("GET", path)](Request("GET", path, query, {}, device))

        everything = {"shelf": "all", "kind": "movie"}
        for pc_merged, own, expected in (
            (False, "one", ("all", "one")), (True, "two", ("plex", "two")),
            (True, None, ("all", "one")), (False, None, ("plex", "two")),
        ):
            with self.subTest(pc_merged=pc_merged, own=own):
                self.library.merged = pc_merged
                body = (await asked(own, "/v1/library-page", everything)).body
                self.assertEqual((body["shelf"], body["view"]), expected)
        await asked("one", "/v1/library-page/continue", {"shelf": "all"})
        self.assertIs(self.library.views[-1], True)
        device = phone(7).model_copy(update={"library_view": LibraryViewChoice.TWO})
        for path in ("/v1/library-page/continue/watched", "/v1/library-page/continue/remove"):
            self.library.views.clear()
            request = Request("POST", path, {}, {"shelf": "plex", "key": "501"}, device)
            self.assertEqual((await self.routes[("POST", path)](request)).status, 204)
            self.assertEqual(self.library.views, [False, False])  # the read and the change

    async def test_continue_watching_with_where_to_go_on(self) -> None:
        severance, dune = (await self.ask("GET", "/v1/library-page/continue")).body["items"]
        self.assertEqual((severance["kind"], severance["line"], severance["progress"]),
                         ("show", "S02E03 · Who Is Alive?", 0.2))
        self.assertEqual(severance["video"]["view_offset_ms"], 600_000)
        self.assertEqual((severance["last_viewed_at"], dune["last_viewed_at"]), (1_764_500_000, None))
        self.assertEqual(severance["shelf"], "plex")  # the card's own part
        self.assertEqual((dune["kind"], dune["line"], dune["progress"]), ("movie", "2021", None))
        self.assertEqual(self.library.persons, [7])
        self.library.continue_error = True
        self.assertEqual((await self.ask("GET", "/v1/library-page/continue")).body, {"items": []})

    async def test_follow_from_a_card(self) -> None:
        reply = await self.ask("POST", "/v1/library-page/follow", body={"key": "11"})
        self.assertEqual((reply.status, reply.body), (200, {"following": True}))
        self.assertEqual(self.library.followed, ["11"])
        already = await self.ask("POST", "/v1/library-page/follow", body={"key": "10"})
        self.assertEqual(already.body, {"following": True})
        self.assertEqual(self.library.followed, ["11"])  # followed already: nothing asked
        gone = await self.ask("POST", "/v1/library-page/follow", body={"key": "99"})
        self.assertEqual((gone.status, gone.body["error"]), (404, "no_longer_there"))
        self.assertEqual((await self.ask("POST", "/v1/library-page/follow", body={})).status, 400)

    async def test_fix_match_for_a_plex_film(self) -> None:
        matched = await self.ask("POST", "/v1/library-page/fix-match", body={"key": "20", "tmdb_id": 438631})
        self.assertEqual((matched.status, matched.body), (200, {"matched": True}))
        self.assertEqual(self.library.matched, [("20", 438631)])
        gone = await self.ask("POST", "/v1/library-page/fix-match", body={"key": "99", "tmdb_id": 1})
        self.assertEqual((gone.status, gone.body["error"]), (404, "no_longer_there"))
        for body in ({}, {"key": "20"}, {"key": "20", "tmdb_id": "1"}, {"key": "20", "tmdb_id": True},
                     {"key": "20", "tmdb_id": 0}, {"key": 20, "tmdb_id": 1}):
            with self.subTest(body):
                bad = await self.ask("POST", "/v1/library-page/fix-match", body=body)
                self.assertEqual(bad.status, 400)
        answers: list[tuple[bool | Exception, int, str]] = [
            (False, 404, "no_results"),
            (TMDBNotFound("gone"), 404, "not_found"),
            (TMDBError("down"), 502, "failed"),
            (PlexError("down"), 502, "failed"),
        ]
        for answer, status, error in answers:
            with self.subTest(error=error, status=status):
                self.library.match_answer = answer
                reply = await self.ask("POST", "/v1/library-page/fix-match", body={"key": "20", "tmdb_id": 1})
                self.assertEqual((reply.status, reply.body["error"]), (status, error))
                self.assertTrue(reply.body["message"])

    async def test_fix_match_is_a_library_managers(self) -> None:
        request = Request("POST", "/v1/library-page/fix-match", {}, {"key": "20", "tmdb_id": 1},
                          phone(7).model_copy(update={"manager": False}))
        reply = await self.routes[("POST", "/v1/library-page/fix-match")](request)
        self.assertEqual((reply.status, reply.body["error"]), (403, "not_manager"))
        self.assertEqual(self.library.matched, [])

    async def test_a_film_card_says_whether_it_needs_a_fix(self) -> None:
        body = (await self.ask("GET", "/v1/library-page", {"kind": "movie"})).body
        self.assertEqual({item["key"]: item["needs_fix"] for item in body["items"]},
                         {"20": False, "folder:movie:949": False})
        self.assertEqual({item["guess_tmdb_id"] for item in body["items"]}, {None})

    async def test_mark_watched_and_remove_from_continue_watching(self) -> None:
        watched = await self.ask("POST", "/v1/library-page/continue/watched", body={"key": "501"})
        self.assertEqual(watched.status, 204)
        removed = await self.ask(
            "POST", "/v1/library-page/continue/remove", body={"shelf": "plex", "key": "20"}
        )
        self.assertEqual(removed.status, 204)
        self.assertEqual(self.library.changed, [("watched", "501", 7), ("removed", "20", 7)])
        gone = await self.ask("POST", "/v1/library-page/continue/remove", body={"key": "999"})
        self.assertEqual((gone.status, gone.body["error"]), (404, "no_longer_there"))
        for body in ({}, {"key": 501}, {"key": ""}, {"key": "501", "shelf": "elsewhere"}):
            with self.subTest(body):
                bad = await self.ask("POST", "/v1/library-page/continue/watched", body=body)
                self.assertEqual(bad.status, 400)
        self.library.change_error = True
        silent = await self.ask("POST", "/v1/library-page/continue/watched", body={"key": "501"})
        self.assertEqual((silent.status, silent.body["error"]), (502, "failed"))
        self.library.change_error, self.library.continue_error = False, True
        unread = await self.ask("POST", "/v1/library-page/continue/remove", body={"key": "501"})
        self.assertEqual(unread.status, 502)
        self.assertEqual(len(self.library.changed), 2)

    async def test_the_log_never_names_a_title(self) -> None:
        with self.assertLogs("app.services.phone.library_page", "INFO") as logs:
            await self.ask("GET", "/v1/library-page")
            await self.ask("POST", "/v1/library-page/follow", body={"key": "11"})
        self.assertNotIn("Andor", "\n".join(logs.output))
        self.assertNotIn("Severance", "\n".join(logs.output))


class FakeTMDB:
    """TMDB's English info of the titles: movie_info / tv_info over a table (id -> genres)."""

    def __init__(self) -> None:
        self.genres: dict[int, tuple[str, ...]] = {
            438631: ("Science Fiction", "Adventure"),  # Dune
            949: ("Crime", "Drama", "Action"),  # Heat
            95396: ("Drama", "Sci-Fi & Fantasy"),  # Severance
        }
        self.asked: list[tuple[str, int, str | None]] = []
        self.failing: set[int] = set()
        self.unknown: set[int] = set()
        self.gate: asyncio.Event | None = None  # while set up and closed, answers wait

    async def _info(self, kind: str, id: int, language: str | None) -> TitleInfo:
        self.asked.append((kind, id, language))
        if self.gate is not None:
            await self.gate.wait()
        if id in self.unknown:
            raise TMDBNotFound("TMDB: not found (HTTP 404)")
        if id in self.failing:
            raise TMDBError("SECRET")
        return TitleInfo(id=id, genres=self.genres.get(id, ()))

    async def movie_info(self, id: int, *, language: str | None = None) -> TitleInfo:
        return await self._info("movie", id, language)

    async def tv_info(self, id: int, *, language: str | None = None) -> TitleInfo:
        return await self._info("tv", id, language)


class GenreFileTests(unittest.IsolatedAsyncioTestCase):
    """`<data>/genres.json`: what was looked up and what Plex said survive a restart."""

    async def asyncSetUp(self) -> None:
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.file = Path(self.folder.name) / "genres.json"
        self.tmdb = FakeTMDB()

    def new(self, *, key: bool = True) -> GenreBook:
        return GenreBook(self.tmdb, lambda: key, path=self.file, wait_s=0.2)  # type: ignore[arg-type]

    async def test_a_restart_does_not_ask_tmdb_again(self) -> None:
        first = self.new()
        self.assertTrue(await first.settle([HEAT, SEVERANCE], wait=True))
        await first.aclose()
        self.assertEqual(len(self.tmdb.asked), 2)
        second = self.new()
        self.assertTrue(await second.settle([HEAT, SEVERANCE], wait=True))
        self.assertEqual(second.of(HEAT), ("Crime", "Drama", "Action"))
        self.assertEqual(second.of(SEVERANCE), ("Drama", "Science Fiction", "Fantasy"))
        self.assertEqual(len(self.tmdb.asked), 2)  # nothing new
        await second.aclose()

    async def test_plexs_tags_are_kept_too_and_dropped_when_it_is_disconnected(self) -> None:
        book = self.new()
        book.use_plex({"20": ("Drama",)})
        self.assertEqual(self.new().of(DUNE), ("Drama",))
        book.use_plex({})
        self.assertEqual(self.new().of(DUNE), ())

    async def test_a_damaged_or_odd_file_is_just_read_again(self) -> None:
        for text in ("{not json", "[]", '{"version": 9}', '{"version": 1, "tmdb": 3, "plex": [1]}',
                     '{"version": 1, "tmdb": {"movie:x": ["A"], "tv:1": ["B"]}, "plex": {"1": 5}}'):
            with self.subTest(text):
                self.file.write_text(text, encoding="utf-8")
                book = self.new()
                self.assertEqual(book.of(HEAT), ())
                self.assertTrue(await book.settle([HEAT], wait=True))
                await book.aclose()
                self.assertEqual(book.of(HEAT), ("Crime", "Drama", "Action"))

    async def test_the_file_holds_names_and_numbers_only(self) -> None:
        book = self.new()
        await book.settle([HEAT], wait=True)
        await book.aclose()
        text = self.file.read_text(encoding="utf-8")
        for word in ("Heat", "folder:movie"):
            self.assertNotIn(word, text)
        self.assertEqual(json.loads(text)["tmdb"], {"movie:949": ["Crime", "Drama", "Action"]})
        self.assertFalse(self.file.with_name("genres.json.part").exists())

    async def test_an_unwritable_place_only_costs_the_file(self) -> None:
        book = GenreBook(
            self.tmdb, lambda: True, path=Path(self.folder.name) / "none" / "genres.json"  # type: ignore[arg-type]
        )
        self.assertTrue(await book.settle([HEAT], wait=True))
        self.assertEqual(book.of(HEAT), ("Crime", "Drama", "Action"))
        await book.aclose()


class GenreTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.tmdb = FakeTMDB()
        self.key = True
        self.book = GenreBook(self.tmdb, lambda: self.key, wait_s=0.2)  # type: ignore[arg-type]
        self.addAsyncCleanup(self.book.aclose)
        profiles: Any = type("P", (), {"get": staticmethod(lambda id: object())})()
        self.routes = PhoneLibraryPage(FakeLibrary(), profiles, self.book).routes()  # type: ignore[arg-type]

    async def page(self, **query: str) -> Reply:
        request = Request("GET", "/v1/library-page", query, {}, phone(7))
        reply = await self.routes[("GET", "/v1/library-page")](request)
        json.dumps(reply.body)
        return reply

    async def names(self, **query: str) -> list[str]:
        reply = await self.page(**query)
        self.assertEqual(reply.status, 200, reply.body)
        return [item["title"] for item in reply.body["items"]]

    async def test_a_genre_keeps_the_films_that_have_it_and_asks_tmdb_in_english(self) -> None:
        self.assertEqual(await self.names(kind="movie", genre="Crime"), ["Heat"])
        self.assertEqual(await self.names(kind="movie", genre="adventure"), ["Dune"])  # without case
        self.assertEqual(await self.names(kind="movie", genre="Western"), [])
        self.assertEqual({language for _, _, language in self.tmdb.asked}, {"en-US"})
        self.assertEqual(sorted(id for _, id, _ in self.tmdb.asked), [949, 438631])  # each once

    async def test_a_genre_goes_with_the_other_choices(self) -> None:
        self.assertEqual(await self.names(kind="movie", genre="Drama", filter="4k"), ["Heat"])
        self.assertEqual(await self.names(kind="movie", genre="Adventure", filter="4k"), [])
        self.assertEqual(await self.names(kind="movie", genre="Drama", q="du"), [])

    async def test_the_answer_lists_the_genres_of_the_kind_a_to_z_before_anything_narrows_it(self) -> None:
        body = (await self.page(kind="movie", genre="Crime", q="heat")).body
        self.assertEqual(
            body["genres"], ["Action", "Adventure", "Crime", "Drama", "Science Fiction"]
        )
        self.assertTrue(body["genres_complete"])
        await self.book.settle([SEVERANCE], wait=True)  # (a plain answer doesn't wait)
        shows = (await self.page(kind="show", filter="gaps")).body
        # TMDB's "Sci-Fi & Fantasy" is two genres, as /v1/suggestions has them; Andor has no TMDB id.
        self.assertEqual(shows["genres"], ["Drama", "Fantasy", "Science Fiction"])
        self.assertEqual([item["title"] for item in shows["items"]], ["Severance"])

    async def test_shows_by_genre_and_a_show_without_a_tmdb_id_never_matches(self) -> None:
        self.assertEqual(await self.names(kind="show", genre="Fantasy"), ["Severance"])
        self.assertEqual(await self.names(kind="show", genre="Drama"), ["Severance"])
        self.assertEqual(await self.names(kind="show", genre=""), ["Andor", "Severance"])  # none asked

    async def test_without_a_genre_the_answer_never_waits_and_says_what_is_missing(self) -> None:
        self.tmdb.gate = asyncio.Event()
        body = (await self.page(kind="movie")).body
        self.assertEqual((body["genres"], body["genres_complete"]), ([], False))
        self.assertEqual(len(body["items"]), 2)  # the cards come as ever
        self.tmdb.gate.set()
        await self.book.settle([HEAT, DUNE], wait=True)
        body = (await self.page(kind="movie")).body
        self.assertEqual((len(body["genres"]), body["genres_complete"]), (5, True))
        self.assertEqual(len(self.tmdb.asked), 2)  # what was on its way was not asked twice

    async def test_with_a_genre_the_answer_waits_a_while_then_gives_what_it_has(self) -> None:
        self.tmdb.gate = asyncio.Event()
        reply = await self.page(kind="movie", genre="Crime")
        self.assertEqual((reply.body["items"], reply.body["genres_complete"]), ([], False))
        self.tmdb.gate.set()  # the late answers are kept for the next one
        self.assertEqual(await self.names(kind="movie", genre="Crime"), ["Heat"])

    async def test_a_failed_lookup_is_asked_again_and_an_unknown_title_is_settled(self) -> None:
        self.tmdb.failing, self.tmdb.unknown = {949}, {438631}
        body = (await self.page(kind="movie", genre="Crime")).body
        self.assertEqual((body["items"], body["genres"], body["genres_complete"]), ([], [], False))
        self.tmdb.failing = set()
        self.assertEqual(await self.names(kind="movie", genre="Crime"), ["Heat"])
        body = (await self.page(kind="movie")).body
        self.assertTrue(body["genres_complete"])
        self.assertEqual(self.tmdb.asked.count(("movie", 438631, "en-US")), 1)  # settled for good

    async def test_without_a_tmdb_key_nothing_is_asked(self) -> None:
        self.key = False
        body = (await self.page(kind="movie", genre="Crime")).body
        self.assertEqual((body["items"], body["genres"], body["genres_complete"]), ([], [], True))
        self.assertEqual(self.tmdb.asked, [])

    async def test_a_plex_titles_genres_are_plexs_own_and_tmdb_is_not_asked(self) -> None:
        # Dune is Plex's (key "20"); Heat is a folder title (only TMDB knows its genres).
        self.book.use_plex({"20": ("Science Fiction", "Sci-Fi & Fantasy", "Thriller"), "10": ()})
        body = (await self.page(kind="movie", genre="thriller")).body
        self.assertEqual([item["title"] for item in body["items"]], ["Dune"])
        self.assertEqual(  # split as /v1/suggestions has them, TMDB's for the folder title, A-Z
            body["genres"],
            ["Action", "Crime", "Drama", "Fantasy", "Science Fiction", "Thriller"],
        )
        self.assertEqual([id for _, id, _ in self.tmdb.asked], [949])  # not Dune's

    async def test_a_plex_title_tagged_with_none_stays_without_and_is_not_asked_of_tmdb(self) -> None:
        self.book.use_plex({"20": ()})
        body = (await self.page(kind="movie", genre="Adventure")).body
        self.assertEqual((body["items"], body["genres_complete"]), ([], True))
        self.assertNotIn(438631, [id for _, id, _ in self.tmdb.asked])

    async def test_plex_forgotten_leaves_the_tmdb_ones(self) -> None:
        self.book.use_plex({"20": ("Western",)})
        self.assertEqual(await self.names(kind="movie", genre="Western"), ["Dune"])
        self.book.use_plex({})  # disconnected
        self.assertEqual(await self.names(kind="movie", genre="Western"), [])
        self.assertEqual(await self.names(kind="movie", genre="Adventure"), ["Dune"])  # TMDB's

    async def test_a_genre_name_is_short(self) -> None:
        self.assertEqual((await self.page(genre="x" * 41)).status, 400)
        self.assertEqual((await self.page(genre="x" * 40)).status, 200)

    async def test_the_one_list_has_them_too(self) -> None:
        library = FakeLibrary()
        library.merged = True
        profiles: Any = type("P", (), {"get": staticmethod(lambda id: object())})()
        routes = PhoneLibraryPage(library, profiles, self.book).routes()  # type: ignore[arg-type]
        request = Request(
            "GET", "/v1/library-page", {"shelf": "all", "kind": "movie", "genre": "Crime"}, {}, phone(7)
        )
        body = (await routes[("GET", "/v1/library-page")](request)).body
        self.assertEqual(([item["title"] for item in body["items"]], body["shelf"]), (["Heat"], "all"))

    async def test_the_log_never_names_a_title_or_a_genre(self) -> None:
        self.tmdb.failing = {949}
        with self.assertLogs("app", "INFO") as logs:
            await self.page(kind="movie", genre="Crime")
        text = "\n".join(logs.output)
        for word in ("Heat", "Dune", "Crime", "SECRET", "949"):
            self.assertNotIn(word, text)


class FactsTMDB:
    """movie_info / tv_info with runtimes and votes: id -> (runtime, vote_average, vote_count)."""

    def __init__(self) -> None:
        self.table: dict[tuple[str, int], tuple[int | None, float, int]] = {
            ("movie", 438631): (155, 6.54, 900),  # Dune: shows as 6.5
            ("movie", 949): (170, 8.25, 5000),  # Heat: a long film, 8.3 (a folder film: no Plex length)
            ("tv", 95396): (None, 8.43, 3000),  # Severance: 8.4
        }
        self.gate: asyncio.Event | None = None
        self.asked: list[tuple[str, int]] = []

    async def _info(self, kind: str, id: int) -> TitleInfo:
        self.asked.append((kind, id))
        if self.gate is not None:
            await self.gate.wait()
        runtime, average, votes = self.table.get((kind, id), (None, 0.0, 0))
        return TitleInfo(id=id, runtime=runtime, vote_average=average, vote_count=votes)

    async def movie_info(self, id: int, *, language: str | None = None) -> TitleInfo:
        return await self._info("movie", id)

    async def tv_info(self, id: int, *, language: str | None = None) -> TitleInfo:
        return await self._info("tv", id)


class FolderMarks:
    """The folder library's marks of the device's person: ("movie" / "show", TMDB id) -> PlaceCount."""

    def __init__(self) -> None:
        self.counts: dict[tuple[str, int], PlaceCount] = {}
        self.asked_for: list[int] = []

    async def watch_counts(self, *, profile_id: int) -> dict[tuple[str, int], PlaceCount]:
        self.asked_for.append(profile_id)
        return dict(self.counts)


class FilterTests(unittest.IsolatedAsyncioTestCase):
    """The combinable filters (library_filters.py) through the route, over Dune (Plex, 720p, 2021), Heat (a folder
    film, 4K, 1995), Severance (Plex, 2022, followed, 2 gaps) and Andor (Plex, 2022, ended, no TMDB id)."""

    async def asyncSetUp(self) -> None:
        self.tmdb = FactsTMDB()
        self.facts = FactBook(self.tmdb, lambda: True, wait_s=0.2)  # type: ignore[arg-type]
        self.addAsyncCleanup(self.facts.aclose)
        self.watched = WatchBook()
        self.marks = FolderMarks()
        self.library = FakeLibrary()
        self.build()

    def build(self) -> None:
        profiles: Any = type("P", (), {"get": staticmethod(lambda id: object())})()
        self.routes = PhoneLibraryPage(
            self.library, profiles, facts=self.facts, watched=self.watched, marks=self.marks  # type: ignore[arg-type]
        ).routes()

    async def page(self, **query: str) -> Reply:
        request = Request("GET", "/v1/library-page", query, {}, phone(7))
        reply = await self.routes[("GET", "/v1/library-page")](request)
        json.dumps(reply.body)
        return reply

    async def names(self, **query: str) -> list[str]:
        reply = await self.page(**query)
        self.assertEqual(reply.status, 200, reply.body)
        return [item["title"] for item in reply.body["items"]]

    async def test_quality_and_years_are_groups_that_combine(self) -> None:
        self.assertEqual(await self.names(kind="movie", quality="4k"), ["Heat"])
        self.assertEqual(await self.names(kind="movie", quality="below_1080p"), ["Dune"])
        self.assertEqual(await self.names(kind="movie", quality="4k,720p", sort="name"), ["Dune", "Heat"])
        self.assertEqual(await self.names(kind="movie", quality="4k,720p", years="1990s"), ["Heat"])
        self.assertEqual(await self.names(kind="movie", years="2020s"), ["Dune"])
        self.assertEqual(await self.names(kind="movie", quality="1080p"), [])

    async def test_the_old_filter_q_and_genre_work_together_with_them(self) -> None:
        self.assertEqual(await self.names(kind="movie", filter="4k", years="2020s"), [])
        self.assertEqual(await self.names(kind="movie", filter="4k", years="1990s"), ["Heat"])
        self.assertEqual(await self.names(kind="movie", q="du", years="2020s"), ["Dune"])
        self.assertEqual(await self.names(kind="movie", q="du", years="1990s"), [])

    async def test_the_answer_counts_what_passes_and_count_only_leaves_the_items_out(self) -> None:
        body = (await self.page(kind="movie", years="2020s", count_only="1")).body
        self.assertEqual((body["count"], body["items"]), (1, []))
        body = (await self.page(kind="movie", years="2020s")).body
        self.assertEqual((body["count"], len(body["items"])), (1, 1))
        body = (await self.page(kind="movie", q="du", genre="")).body  # q counts too
        self.assertEqual(body["count"], 1)
        self.assertEqual((await self.page(kind="movie")).body["count"], 2)
        self.assertEqual((await self.page(kind="movie", count_only="0")).body["count"], 2)

    async def test_an_unknown_name_is_refused_and_one_for_the_other_kind_is_ignored(self) -> None:
        for query in ({"quality": "8k"}, {"watched": "maybe"}, {"years": "1980s"}, {"rating": "9"}):
            with self.subTest(query=query):
                self.assertEqual((await self.page(kind="movie", **query)).status, 400)
        self.assertEqual((await self.page(kind="show", status="banana")).status, 400)
        self.assertEqual(await self.names(kind="show", quality="banana", length="short", sort="name"),
                         ["Andor", "Severance"])
        self.assertEqual(await self.names(kind="movie", status="banana", sort="name"), ["Dune", "Heat"])
        self.assertEqual(await self.names(kind="movie", quality=""), ["Dune", "Heat"])  # empty: not given

    async def test_a_shows_status_is_one_of_and_works_with_years_and_watched(self) -> None:
        self.assertEqual(await self.names(kind="show", status="not_followed"), ["Andor"])
        self.assertEqual(await self.names(kind="show", status="gaps,ended", sort="name"), ["Andor", "Severance"])
        self.assertEqual(await self.names(kind="show", status="gaps", years="2010s"), [])
        self.assertEqual(await self.names(kind="show", years="2020s", sort="name"), ["Andor", "Severance"])

    async def test_length_waits_for_what_it_needs_and_a_film_keeps_plexs_own(self) -> None:
        self.facts.use_plex({"20": 120})  # Plex: Dune is 120 minutes (TMDB's 155 isn't used)
        self.assertEqual(await self.names(kind="movie", length="medium"), ["Dune"])
        self.assertEqual(await self.names(kind="movie", length="long"), ["Heat"])  # TMDB's 170
        self.assertEqual(await self.names(kind="movie", length="short"), [])
        self.assertEqual(await self.names(kind="movie", length="medium,long", sort="name"), ["Dune", "Heat"])

    async def test_rating_is_the_title_pages_number_at_least_and_unrated_never_passes(self) -> None:
        self.assertEqual(await self.names(kind="movie", rating="7"), ["Heat"])
        self.assertEqual(await self.names(kind="movie", rating="8"), ["Heat"])
        self.assertEqual(await self.names(kind="show", rating="8"), ["Severance"])  # Andor: no TMDB id
        self.assertEqual(await self.names(kind="show", rating="8", status="ended"), [])

    async def test_without_a_filter_for_them_the_answer_never_waits_and_says_what_is_missing(self) -> None:
        self.tmdb.gate = asyncio.Event()
        body = (await self.page(kind="movie")).body
        self.assertEqual((len(body["items"]), body["facts_complete"]), (2, False))
        self.tmdb.gate.set()
        await asyncio.sleep(0.05)
        self.assertTrue((await self.page(kind="movie")).body["facts_complete"])

    async def test_with_length_or_rating_it_waits_a_while_then_gives_what_it_has(self) -> None:
        self.tmdb.gate = asyncio.Event()  # TMDB never answers
        body = (await self.page(kind="movie", rating="7")).body
        self.assertEqual((body["items"], body["count"], body["facts_complete"]), ([], 0, False))
        self.tmdb.gate.set()

    async def test_without_a_book_the_length_and_rating_filters_keep_nothing_and_it_is_complete(self) -> None:
        profiles: Any = type("P", (), {"get": staticmethod(lambda id: object())})()
        routes = PhoneLibraryPage(self.library, profiles).routes()  # type: ignore[arg-type]
        request = Request("GET", "/v1/library-page", {"kind": "movie", "rating": "7"}, {}, phone(7))
        body = (await routes[("GET", "/v1/library-page")](request)).body
        self.assertEqual((body["items"], body["facts_complete"]), ([], True))

    async def test_watched_is_plexs_for_plex_titles_and_the_persons_own_for_folder_titles(self) -> None:
        self.watched.use_plex({"20": (1, 1, None), "10": (0, 19, None)})  # Dune seen; Severance not; Andor unknown
        self.marks.counts = {("movie", 949): PlexCountFor(0, 1)}  # Heat: left halfway
        self.assertEqual(await self.names(kind="movie", watched="yes"), ["Dune"])
        self.assertEqual(await self.names(kind="movie", watched="started"), ["Heat"])
        self.assertEqual(await self.names(kind="movie", watched="no"), [])
        self.assertEqual(await self.names(kind="movie", watched="yes,started", sort="name"), ["Dune", "Heat"])
        self.assertEqual(await self.names(kind="show", watched="no"), ["Severance"])  # Andor: not known
        self.assertEqual(await self.names(kind="show", watched="yes,started,no", sort="name"), ["Severance"])
        self.assertEqual(self.marks.asked_for, [7] * 6)  # the device's own person's

    async def test_marks_not_known_yet_are_in_none_of_the_choices_and_say_so(self) -> None:
        body = (await self.page(kind="movie", watched="no")).body  # Plex hasn't said anything yet
        self.assertEqual(([item["title"] for item in body["items"]], body["watched_known"]), (["Heat"], False))
        self.watched.use_plex({"20": (0, 1, None)})
        body = (await self.page(kind="movie", watched="no", sort="name")).body
        self.assertEqual(([item["title"] for item in body["items"]], body["watched_known"]), (["Dune", "Heat"], True))

    async def test_the_marks_of_folder_titles_alone_are_always_known(self) -> None:
        class OnlyFolders(FakeLibrary):
            async def contents(self, *, profile_id: int, shelf: str | None = None,
                               one_list: bool | None = None) -> LibraryContents:
                return LibraryContents(films=(HEAT,), checked_at=NOW)

        self.library = OnlyFolders()
        self.build()
        self.assertTrue((await self.page(kind="movie")).body["watched_known"])

    async def test_a_title_in_both_places_is_watched_when_either_says_so(self) -> None:
        self.library.merged = True
        self.watched.use_plex({"20": (0, 1, None)})  # Plex: Dune not seen
        self.marks.counts = {("movie", 438631): PlexCountFor(1, 0)}  # the person saw its folder copy
        request = Request("GET", "/v1/library-page",
                          {"shelf": "all", "kind": "movie", "watched": "yes"}, {}, phone(7))
        body = (await self.routes[("GET", "/v1/library-page")](request)).body
        self.assertEqual([item["title"] for item in body["items"]], ["Dune"])

    async def test_the_log_gives_counts_only(self) -> None:
        self.watched.use_plex({"20": (1, 1, None)})
        with self.assertLogs("app", "INFO") as logs:
            await self.page(kind="movie", quality="4k", rating="7", watched="yes", years="1990s")
        text = "\n".join(logs.output)
        for word in ("Heat", "Dune", "4k", "4K", "1990", "949", "438631", "rating"):
            self.assertNotIn(word, text)
        self.assertIn("4 filter group(s)", text)


def PlexCountFor(viewed: int, partial: int) -> PlaceCount:
    return PlaceCount(viewed, partial, None)
