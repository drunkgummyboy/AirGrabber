"""The window's Library page for the desktop app (app/services/phone/library_page.py): the window's own filters,
sort and card lines over a fake PlexLibraryService; nothing reaches Plex, TMDB or a folder."""

from __future__ import annotations

import json
import unittest
from datetime import UTC, datetime
from typing import Any

from app.models import PairedPhone
from app.models.plex import PlexContinue, PlexTitle, PlexVideo
from app.services.phone.library_page import PhoneLibraryPage
from app.services.phone.server import Reply, Request
from app.services.plex import PlexError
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
        self.followed: list[str] = []
        self.persons: list[int | None] = []
        self.continue_error = False

    def shelves(self) -> tuple[str, ...]:
        return ("plex", "downloaded")

    async def contents(self, *, profile_id: int, shelf: str | None = None) -> LibraryContents:
        self.persons.append(profile_id)
        return LibraryContents(
            shows=(
                LibraryShow(SEVERANCE, following=True, gaps=2),
                LibraryShow(ANDOR, following=False, ended=True),
            ),
            films=(DUNE, HEAT),
            checked_at=NOW,
        )

    async def continue_watching(self, shelf: str | None = None, *, profile_id: int | None = None) -> list[PlexContinue]:
        self.persons.append(profile_id)
        if self.continue_error:
            raise PlexError("down")
        video = PlexVideo(key="501", file="", season=2, episode=3, title="Who Is Alive?",
                          view_offset_ms=600_000, duration_ms=3_000_000)
        return [PlexContinue(title=SEVERANCE, video=video),
                PlexContinue(title=DUNE, video=PlexVideo(key="20", file="", view_offset_ms=0, duration_ms=0))]

    async def follow(self, title: PlexTitle, *, profile_id: int) -> bool:
        self.followed.append(title.key)
        return True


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

    async def test_continue_watching_with_where_to_go_on(self) -> None:
        severance, dune = (await self.ask("GET", "/v1/library-page/continue")).body["items"]
        self.assertEqual((severance["kind"], severance["line"], severance["progress"]),
                         ("show", "S02E03 · Who Is Alive?", 0.2))
        self.assertEqual(severance["video"]["view_offset_ms"], 600_000)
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

    async def test_the_log_never_names_a_title(self) -> None:
        with self.assertLogs("app.services.phone.library_page", "INFO") as logs:
            await self.ask("GET", "/v1/library-page")
            await self.ask("POST", "/v1/library-page/follow", body={"key": "11"})
        self.assertNotIn("Andor", "\n".join(logs.output))
        self.assertNotIn("Severance", "\n".join(logs.output))
