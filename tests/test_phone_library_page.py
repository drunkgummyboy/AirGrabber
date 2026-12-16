"""The window's Library page for the desktop app (app/services/phone/library_page.py): the window's own filters,
sort and card lines over a fake PlexLibraryService; nothing reaches Plex, TMDB or a folder."""

from __future__ import annotations

import json
import unittest
from datetime import UTC, datetime
from typing import Any

from app.models import LibraryViewChoice, PairedPhone
from app.models.plex import PlexContinue, PlexTitle, PlexVideo
from app.services.phone.library_page import PhoneLibraryPage
from app.services.phone.server import Reply, Request
from app.services.plex import PlexError
from app.services.tmdb import TMDBError, TMDBNotFound
from app.services.plex_library import LibraryContents, LibraryShow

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
