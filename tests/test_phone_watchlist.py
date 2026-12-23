"""The film watchlist in the app (`/v1/watchlist…`, app/services/phone/watchlist.py), over a fake
WatchlistService and a fake find, with real models."""

from __future__ import annotations

import unittest
from datetime import UTC, date, datetime
from typing import Any, cast

from app.models import FAMILY, MANAGER, Movie, PairedPhone, Rights, WatchlistEntry
from app.models.plex import PlexFilms
from app.services.phone.find import FoundFilm, PhoneFind, couldnt_search
from app.services.phone.server import Reply, Request
from app.services.phone.watchlist import PhoneWatchlist
from app.services.profiles import ProfileService
from app.services.watchlist import WatchlistService

NOW = datetime(2026, 11, 30, 9, 0, tzinfo=UTC)
DUNE = Movie(id=438631, title="Dune", release_date=date(2021, 9, 15), poster_path="/d.jpg")
HEAT = Movie(id=949, title="Heat", release_date=date(1995, 12, 15))
TMDB_DOWN = 502


def phone(person: int = 1) -> PairedPhone:
    return PairedPhone(id="dev1", name="Tablet", token_hash="h", profile_id=person, paired_at=NOW)


class FakeWatchlist:
    def __init__(self) -> None:
        self.lists: dict[int, list[WatchlistEntry]] = {
            1: [WatchlistEntry(movie=DUNE, added_at=NOW, digital_release=date(2021, 10, 22))]
        }
        self.calls: list[Any] = []
        self.switches: list[bool | None] = []  # what each added film's switch starts as

    async def by_release_of(self, person: int) -> tuple[WatchlistEntry, ...]:
        return tuple(self.lists.get(person, []))

    async def add(
        self, movie: Movie, *, profile_id: int, auto_download: bool | None = None
    ) -> None:
        self.calls.append(("add", movie.id, profile_id))
        self.switches.append(auto_download)
        self.lists.setdefault(profile_id, []).append(WatchlistEntry(movie=movie, added_at=NOW))

    async def set_auto_download(self, movie_id: int, on: bool, *, profile_id: int) -> None:
        self.calls.append(("switch", movie_id, on, profile_id))

    async def remove(self, movie_id: int, *, profile_id: int) -> None:
        self.calls.append(("remove", movie_id, profile_id))
        self.lists[profile_id] = [one for one in self.lists[profile_id] if one.movie.id != movie_id]


class FakeFind:
    async def film(self, movie_id: int) -> FoundFilm | Reply | None:
        if movie_id == TMDB_DOWN:
            return couldnt_search()  # TMDB can't be asked just now
        return FoundFilm(movie=HEAT, imdb_id=None, out=True) if movie_id == HEAT.id else None


class FakeProfiles:
    def __init__(self) -> None:
        self.people: tuple[int, ...] = (1, 2)

    def get(self, person: int) -> object | None:
        return object() if person in self.people else None


class WatchlistCase(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.watchlist = FakeWatchlist()
        self.profiles = FakeProfiles()
        self.routes = PhoneWatchlist(
            cast(WatchlistService, self.watchlist),
            cast(PhoneFind, FakeFind()),
            cast(ProfileService, self.profiles),
            today=lambda: date(2026, 11, 30),
        ).routes()

    async def ask(
        self, method: str, path: str, body: dict[str, Any] | None = None, *,
        query: dict[str, str] | None = None, person: int = 1, rights: Rights | None = None,
    ) -> Reply:
        handler = self.routes[(method, path)]
        request = Request(method, path, query or {}, body or {}, phone(person), rights=rights)
        return await handler(request)


class WatchlistTests(WatchlistCase):
    async def test_the_persons_list(self) -> None:
        (film,) = (await self.ask("GET", "/v1/watchlist")).body["films"]
        self.assertEqual((film["id"], film["title"], film["year"]), (438631, "Dune", 2021))
        self.assertTrue(film["poster_url"].endswith("/w342/d.jpg"))
        self.assertEqual((film["available_on"], film["out"]), ("2021-10-22", True))
        self.assertEqual((await self.ask("GET", "/v1/watchlist", person=2)).body["films"], [])

    async def test_add_a_found_film_switch_and_remove(self) -> None:
        body = (await self.ask("POST", "/v1/watchlist", {"id": 949})).body
        self.assertIn(949, [film["id"] for film in body["films"]])
        await self.ask("PATCH", "/v1/watchlist/{id}", {"auto_download": False}, query={"id": "949"})
        await self.ask("DELETE", "/v1/watchlist/{id}", query={"id": "949"})
        self.assertEqual(
            self.watchlist.calls,
            [("add", 949, 1), ("switch", 949, False, 1), ("remove", 949, 1)],
        )

    async def test_a_film_not_found_this_run(self) -> None:
        reply = await self.ask("POST", "/v1/watchlist", {"id": 603})
        self.assertEqual((reply.status, reply.body["error"]), (410, "no_longer_there"))

    async def test_a_film_tmdb_cant_be_asked_about_is_not_added_and_not_search_again(self) -> None:
        reply = await self.ask("POST", "/v1/watchlist", {"id": TMDB_DOWN})
        self.assertEqual((reply.status, reply.body["error"]), (502, "failed"))
        self.assertEqual(self.watchlist.calls, [])

    async def test_bad_bodies(self) -> None:
        self.assertEqual((await self.ask("POST", "/v1/watchlist", {"id": "x"})).status, 400)
        self.assertEqual((await self.ask("POST", "/v1/watchlist", {"id": True})).status, 400)
        reply = await self.ask("PATCH", "/v1/watchlist/{id}", {"auto_download": 1}, query={"id": "949"})
        self.assertEqual(reply.status, 400)
        self.assertEqual(self.watchlist.calls, [])

    async def test_a_removed_person(self) -> None:
        self.profiles.people = (2,)
        reply = await self.ask("GET", "/v1/watchlist")
        self.assertNotEqual(reply.status, 200)


if __name__ == "__main__":
    unittest.main()


class DownloadRightTests(WatchlistCase):
    async def test_download_when_its_out_goes_by_the_download_right(self) -> None:
        reply = await self.ask(
            "PATCH", "/v1/watchlist/{id}", {"auto_download": True}, query={"id": "949"},
            rights=FAMILY,
        )
        self.assertEqual((reply.status, reply.body["error"]), (403, "not_allowed"))
        await self.ask(
            "PATCH", "/v1/watchlist/{id}", {"auto_download": False}, query={"id": "949"},
            rights=FAMILY,
        )
        await self.ask("POST", "/v1/watchlist", {"id": 949}, rights=FAMILY)
        self.assertEqual(self.watchlist.calls, [("switch", 949, False, 1), ("add", 949, 1)])
        self.assertIs(self.watchlist.switches[-1], False)

    async def test_who_may_download_gets_settings_own_start(self) -> None:
        await self.ask("POST", "/v1/watchlist", {"id": 949}, rights=MANAGER)
        self.assertIsNone(self.watchlist.switches[-1])


class CardWordsTests(unittest.IsolatedAsyncioTestCase):
    """The window's own card words (2026-11-30, hello's `watchlist_words`)."""

    async def words(self, entry: WatchlistEntry, *, library: bool = False, in_library: bool = False) -> dict[str, Any]:
        watchlist = FakeWatchlist()
        watchlist.lists[1] = [entry]

        async def films() -> PlexFilms:
            return PlexFilms(tmdb=frozenset({entry.movie.id}) if in_library else frozenset())

        routes = PhoneWatchlist(
            cast(WatchlistService, watchlist),
            cast(PhoneFind, FakeFind()),
            cast(ProfileService, FakeProfiles()),
            today=lambda: date(2026, 11, 30),
            now=lambda: NOW,
            has_library=lambda: library,
            films=films,
        ).routes()
        reply = await routes[("GET", "/v1/watchlist")](Request("GET", "/v1/watchlist", {}, {}, phone()))
        film: dict[str, Any] = reply.body["films"][0]
        return film

    async def test_waiting_with_its_last_search(self) -> None:
        entry = WatchlistEntry(movie=DUNE, added_at=NOW, digital_release=date(2021, 10, 22),
                               auto_download=True, last_try=datetime(2026, 11, 30, 7, 0, tzinfo=UTC))
        film = await self.words(entry)
        self.assertEqual((film["status_text"], film["status_short"], film["tone"], film["bottom"]),
                         ("Waiting for a good release (searched 2 h ago)", ["Waiting for a good release"],
                          "waiting", "download"))
        self.assertIsNone(film["date_icon"])
        self.assertEqual(film["digital_release"], "2021-10-22")

    async def test_in_cinemas_still_ahead(self) -> None:
        later = Movie(id=1, title="Later", release_date=date(2026, 12, 19))
        film = await self.words(WatchlistEntry(movie=later, added_at=NOW, theatrical_release=date(2026, 12, 19)))
        self.assertEqual((film["tone"], film["bottom"], film["date_icon"], film["date_text"]),
                         ("soon", "later", "cinema", ["19 Dec"]))
        self.assertEqual(film["date_tip"], "In cinemas from 19 Dec; not out to download yet")

    async def test_downloaded_says_so_only_with_a_library_and_without_the_mark(self) -> None:
        entry = WatchlistEntry(movie=DUNE, added_at=NOW, downloaded=True,
                               downloaded_at=datetime(2026, 11, 28, 12, 0, tzinfo=UTC))
        film = await self.words(entry, library=True)
        self.assertEqual((film["status_text"], film["bottom"], film["downloaded_line"]),
                         ("Downloaded 28 Nov", "again", True))
        self.assertFalse((await self.words(entry, library=True, in_library=True))["downloaded_line"])
        self.assertFalse((await self.words(entry))["downloaded_line"])
