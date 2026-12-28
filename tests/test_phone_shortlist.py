"""Tonight's shortlist on the PC: real settings in a real database, so that what two phones do at
once and what a restart keeps are the real thing."""

from __future__ import annotations

import asyncio
import json
from typing import Any
from unittest import mock

from app.database import Database
from app.i18n import t
from app.models import FAMILY, MANAGER, Rights, Settings, ShortItem
from app.services.backup import settings_for_backup
from app.services.phone.server import PhoneServer, Reply, Request
from app.services.phone.shortlist import MAX_ITEMS, Shortlist
from app.services.phone.suggestions import Suggestions
from app.services.settings import SettingsService
from tests.test_phone_coming_up import NOW, PhoneCase

DUNE = {
    "kind": "movie",
    "title": "Dune",
    "year": 2021,
    "poster_url": "https://image.tmdb.org/t/p/w342/dune.jpg",
    "plex_key": None,
    "suggestion_id": 438631,
}
SEVERANCE = {
    "kind": "series",
    "title": "Severance",
    "year": 2022,
    "poster_url": "/library/metadata/77/thumb/1700000000",
    "plex_key": "/library/metadata/77",
    "suggestion_id": None,
}


BAG = {  # starred on Find before it reached Plex (the owner's list, 2026-12-02)
    "kind": "movie",
    "title": "The Man with the Bag",
    "year": 2026,
    "poster_url": "https://image.tmdb.org/t/p/w342/bag.jpg",
    "plex_key": None,
    "suggestion_id": 1137888,
}
BAG_IN_PLEX = {  # then on the Library, once it was in Plex: Plex's ratingKey, no TMDB id sent
    "kind": "movie",
    "title": "The.Man.With.The.Bag.2026.2160p.AMZN.WEB-DL",
    "year": 2026,
    "poster_url": None,
    "plex_key": "77665",
    "suggestion_id": None,
}
PLEX_FILMS = {"77665": 1137888}  # what Plex's last check stored: ratingKey → TMDB id


async def plex_film(key: str) -> int | None:
    return PLEX_FILMS.get(key)


class ShortlistCase(PhoneCase):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        self.suggestions = mock.Mock(spec=Suggestions)
        self.suggestions.offered = mock.AsyncMock(return_value=True)
        self.service = self.new_service(self.settings)

    def new_service(self, settings: SettingsService) -> Shortlist:
        return Shortlist(settings, self.profiles, self.suggestions, plex_film=plex_film, now=lambda: NOW)

    async def ask(
        self, method: str, key: str | None = None, body: dict[str, Any] | None = None,
        *, rights: Rights | None = None,
    ) -> Reply:
        pattern = "/v1/shortlist" if key is None else "/v1/shortlist/{key}"
        query = {} if key is None else {"key": key}
        request = Request(method, "/v1/shortlist", query, body or {}, self.phone, rights=rights)
        reply = await self.service.routes()[(method, pattern)](request)
        json.dumps(reply.body)  # what the server sends
        return reply

    async def keys(self) -> list[str]:
        return [item["key"] for item in (await self.ask("GET")).body["items"]]


class RemovalRightTests(ShortlistCase):
    """Adding takes the `tonight_add` right; taking off goes by `tonight_remove`."""

    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        await self.ask("PUT", "movie-438631", DUNE)  # the manager's
        kim = await self.profiles.add("Kim", self.profiles.current.colour)
        self.phone = self.phone_of(kim.id)

    async def test_only_their_own(self) -> None:
        await self.ask("PUT", "show-77", SEVERANCE, rights=FAMILY)
        listed = (await self.ask("GET", rights=FAMILY)).body["items"]
        self.assertEqual([item["can_remove"] for item in listed], [False, True])
        refused = await self.ask("DELETE", "movie-438631", rights=FAMILY)
        self.assertEqual((refused.status, refused.body["error"]), (403, "not_allowed"))
        self.assertEqual(await self.keys(), ["movie-438631", "show-77"])
        await self.ask("DELETE", "show-77", rights=FAMILY)
        self.assertEqual(await self.keys(), ["movie-438631"])

    async def test_clearing_takes_only_their_own(self) -> None:
        await self.ask("PUT", "show-77", SEVERANCE, rights=FAMILY)
        await self.ask("DELETE", rights=FAMILY)
        self.assertEqual(await self.keys(), ["movie-438631"])

    async def test_nothing_may_be_taken_off_or_added(self) -> None:
        for method, key, body in (
            ("PUT", "show-77", SEVERANCE),
            ("DELETE", "movie-438631", None),
            ("DELETE", None, None),
        ):
            with self.subTest(method=method, key=key):
                reply = await self.ask(method, key, body, rights=Rights())
                self.assertEqual((reply.status, reply.body["error"]), (403, "not_allowed"))
        self.assertEqual(await self.keys(), ["movie-438631"])

    async def test_a_row_from_before_is_nobodys(self) -> None:
        old = self.settings.current.phone_shortlist[0].model_copy(update={"added_by_id": None})
        await self.settings.update(phone_shortlist=(old,))
        self.phone = self.phone_of(1)
        refused = await self.ask("DELETE", "movie-438631", rights=FAMILY)
        self.assertEqual(refused.status, 403)
        await self.ask("DELETE", "movie-438631", rights=MANAGER)
        self.assertEqual(await self.keys(), [])


class ChangeTests(ShortlistCase):
    async def test_empty_at_first(self) -> None:
        reply = await self.ask("GET")
        self.assertEqual(reply.status, 200)
        self.assertEqual(reply.body, {"version": 0, "items": []})

    async def test_an_item_has_every_field_the_app_reads(self) -> None:
        reply = await self.ask("PUT", "movie-438631", DUNE)
        self.assertEqual(reply.status, 200, reply.body)
        item = reply.body["items"][0]
        added_at = item.pop("added_at")
        self.assertEqual(
            item,
            {"key": "movie-438631", **DUNE, "added_by": "Pixel", "added_by_id": 1,
             "tmdb_id": 438631, "keys": ["movie-438631"], "can_remove": True},
        )
        self.assertTrue(added_at.startswith("2026-11-07T12:00:00"), added_at)

    async def test_who_added_it_is_the_persons_name_once_they_have_one(self) -> None:
        sam = await self.profiles.add("Sam", self.profiles.current.colour)
        self.phone = self.phone_of(sam.id)
        reply = await self.ask("PUT", "movie-438631", {**DUNE, "added_by": "someone else"})
        self.assertEqual(reply.body["items"][0]["added_by"], "Sam")

    async def test_same_item_added_twice_is_one_row(self) -> None:
        first = await self.ask("PUT", "movie-438631", DUNE)
        again = await self.ask("PUT", "movie-438631", {**DUNE, "title": "Dune, a tap later"})
        self.assertEqual(again.body, first.body)
        self.assertEqual(await self.keys(), ["movie-438631"])

    async def test_a_plex_address_stays_but_nothing_that_could_hold_a_token(self) -> None:
        reply = await self.ask("PUT", "show-77", SEVERANCE)
        self.assertEqual(reply.body["items"][0]["poster_url"], SEVERANCE["poster_url"])
        for poster in (
            "/library/metadata/77/thumb/1?X-Plex-Token=SECRET",
            "http://nas:32400/thumb?X-Plex-Token=SECRET",
            "https://user:SECRET@nas/thumb",
            "//nas/thumb",
            "file:///C:/thumb.jpg",
        ):
            with self.subTest(poster):
                film = {**DUNE, "suggestion_id": None, "poster_url": poster}  # no film to join to
                reply = await self.ask("PUT", poster, film)
                row = next(item for item in reply.body["items"] if item["key"] == poster)
                self.assertIsNone(row["poster_url"])

    async def test_taking_one_off_leaves_the_rest(self) -> None:
        await self.ask("PUT", "movie-438631", DUNE)
        await self.ask("PUT", "show-77", SEVERANCE)
        reply = await self.ask("DELETE", "movie-438631")
        self.assertEqual(reply.status, 200)
        self.assertEqual([item["key"] for item in reply.body["items"]], ["show-77"])

    async def test_taking_off_what_isnt_there_changes_nothing(self) -> None:
        await self.ask("PUT", "movie-438631", DUNE)
        before = await self.ask("GET")
        reply = await self.ask("DELETE", "gone")
        self.assertEqual(reply.status, 200)
        self.assertEqual(reply.body, before.body)

    async def test_clearing_empties_it(self) -> None:
        await self.ask("PUT", "movie-438631", DUNE)
        await self.ask("PUT", "show-77", SEVERANCE)
        reply = await self.ask("DELETE")
        self.assertEqual(reply.status, 200)
        self.assertEqual(reply.body["items"], [])

    async def test_the_version_moves_only_when_something_changed(self) -> None:
        seen = [(await self.ask("GET")).body["version"]]
        for method, key, body in (
            ("PUT", "movie-438631", DUNE),
            ("PUT", "movie-438631", DUNE),
            ("DELETE", "gone", None),
            ("PUT", "show-77", SEVERANCE),
            ("DELETE", "show-77", None),
            ("DELETE", None, None),
            ("DELETE", None, None),
        ):
            seen.append((await self.ask(method, key, body)).body["version"])
        self.assertEqual(seen, [0, 1, 1, 1, 2, 3, 4, 4])

    async def test_two_changes_at_once_lose_neither(self) -> None:
        await self.ask("PUT", "first", {**DUNE, "suggestion_id": 1})
        await asyncio.gather(
            self.ask("PUT", "movie-438631", DUNE),
            self.ask("PUT", "show-77", SEVERANCE),
            self.ask("DELETE", "first"),
            self.ask("PUT", "movie-438631", DUNE),
        )
        self.assertEqual(await self.keys(), ["movie-438631", "show-77"])
        self.assertEqual((await self.ask("GET")).body["version"], 4)

    async def test_it_has_an_end_and_says_what_to_do(self) -> None:
        for number in range(MAX_ITEMS):
            await self.ask("PUT", f"key-{number}", {**DUNE, "suggestion_id": number + 1})
        reply = await self.ask("PUT", "one-more", DUNE)
        self.assertEqual(reply.status, 400)
        self.assertEqual(reply.body["message"], t("The shortlist is full, so clear it first."))
        self.assertEqual(len(await self.keys()), MAX_ITEMS)
        self.assertEqual((await self.ask("PUT", "key-0", DUNE)).status, 200)
        # Another key for a film already there joins it: no new row, so not refused.
        self.assertEqual((await self.ask("PUT", "plex/1", {**DUNE, "suggestion_id": 1})).status, 200)
        self.assertEqual(len(await self.keys()), MAX_ITEMS)

    async def test_one_row_per_film_tmdb_first_then_plex(self) -> None:
        await self.ask("PUT", "pc/movie/1137888", BAG)
        await self.ask("PUT", "show-77", SEVERANCE)
        reply = await self.ask("PUT", "plex/77665", BAG_IN_PLEX)
        bag, severance = reply.body["items"]
        self.assertEqual(severance["key"], "show-77")
        # The Plex row (it plays), at the first one's place, TMDB's title and poster, both keys.
        self.assertEqual((bag["key"], bag["plex_key"], bag["keys"]),
                         ("plex/77665", "77665", ["plex/77665", "pc/movie/1137888"]))
        self.assertEqual((bag["title"], bag["poster_url"], bag["tmdb_id"]),
                         ("The Man with the Bag", BAG["poster_url"], 1137888))
        self.assertEqual(bag["suggestion_id"], 1137888)
        # A ☆ again on either card changes nothing; taking it off by either key takes it off.
        version = reply.body["version"]
        self.assertEqual((await self.ask("PUT", "pc/movie/1137888", BAG)).body["version"], version)
        self.assertEqual((await self.ask("PUT", "plex/77665", BAG_IN_PLEX)).body["version"], version)
        self.assertEqual(await self.keys(), ["plex/77665", "show-77"])
        self.assertEqual(
            [item["key"] for item in (await self.ask("DELETE", "pc/movie/1137888")).body["items"]],
            ["show-77"],
        )

    async def test_one_row_per_film_plex_first_then_tmdb(self) -> None:
        await self.ask("PUT", "plex/77665", BAG_IN_PLEX)
        reply = await self.ask("PUT", "pc/movie/1137888", BAG)
        [bag] = reply.body["items"]
        self.assertEqual((bag["key"], bag["keys"]), ("plex/77665", ["plex/77665", "pc/movie/1137888"]))
        self.assertEqual((bag["title"], bag["poster_url"]), ("The Man with the Bag", BAG["poster_url"]))
        self.assertEqual((await self.ask("DELETE", "plex/77665")).body["items"], [])

    async def test_a_film_stored_twice_before_is_joined_at_the_next_read(self) -> None:
        stored = await self.ask("PUT", "plex/76740", {**BAG_IN_PLEX, "title": "Spider-Man", "plex_key": "76740"})
        self.assertEqual(stored.status, 200)
        # As the owner's list was: the same film under both keys, saved before rows knew their film.
        rows = [
            *self.settings.current.phone_shortlist,
            ShortItem(key="pc/movie/1137888", kind="movie", title="The Man with the Bag", year=2026,
                      poster_url=BAG["poster_url"], suggestion_id=1137888, added_by="Pixel", added_at=NOW),
            ShortItem(key="plex/77665", kind="movie", title="The Man with the Bag", year=2026,
                      plex_key="77665", added_by="Sam", added_at=NOW),
        ]
        rows[0] = rows[0].model_copy(update={"tmdb_id": None})
        await self.settings.update(phone_shortlist=tuple(rows), phone_shortlist_version=7)
        reply = await self.ask("GET")
        self.assertEqual([item["keys"] for item in reply.body["items"]],
                         [["plex/76740"], ["plex/77665", "pc/movie/1137888"]])
        self.assertEqual(reply.body["items"][1]["added_by"], "Pixel")  # who picked it first
        self.assertEqual(reply.body["version"], 8)
        self.assertEqual((await self.ask("GET")).body["version"], 8)  # healed once

    async def test_a_series_or_a_film_of_unknown_id_is_never_joined(self) -> None:
        await self.ask("PUT", "a", {**DUNE, "suggestion_id": None})
        await self.ask("PUT", "b", {**DUNE, "suggestion_id": None})
        await self.ask("PUT", "show-77", SEVERANCE)
        await self.ask("PUT", "show-78", {**SEVERANCE, "suggestion_id": 5, "tmdb_id": 5})
        self.assertEqual(await self.keys(), ["a", "b", "show-77", "show-78"])

    async def test_what_cant_be_read_is_a_bad_request(self) -> None:
        for change in (
            {"kind": "song"},
            {"kind": None},
            {"title": ""},
            {"title": "   "},
            {"title": 12},
            {"title": "x" * 501},
            {"year": "2021"},
            {"year": True},
            {"year": 12},
            {"poster_url": 12},
            {"plex_key": 12},
            {"tmdb_id": "1137888"},
            {"tmdb_id": 0},
            {"tmdb_id": True},
            {"plex_key": "x" * 501},
            {"suggestion_id": "1"},
            {"suggestion_id": True},
        ):
            with self.subTest(change):
                reply = await self.ask("PUT", "key", {**DUNE, **change})
                self.assertEqual(reply.status, 400)
                self.assertEqual(reply.body["error"], "bad_request")
        reply = await self.ask("PUT", "x" * 501, DUNE)
        self.assertEqual(reply.status, 400)
        self.assertEqual(await self.keys(), [])

    async def test_a_deleted_person_gets_a_plain_answer_everywhere(self) -> None:
        self.phone = self.phone_of(12345)
        for method, key, body in (
            ("GET", None, None),
            ("PUT", "movie-438631", DUNE),
            ("DELETE", "movie-438631", None),
            ("DELETE", None, None),
        ):
            with self.subTest(method=method, key=key):
                reply = await self.ask(method, key, body)
                self.assertEqual(reply.status, 401)
                self.assertEqual(reply.body["error"], "not_paired")

    async def test_a_viewers_phone_may_use_it(self) -> None:
        self.phone = self.phone.model_copy(update={"manager": False})
        self.assertEqual((await self.ask("PUT", "movie-438631", DUNE)).status, 200)
        self.assertEqual((await self.ask("GET")).status, 200)
        self.assertEqual((await self.ask("DELETE")).status, 200)

    def test_the_server_tells_the_routes_apart(self) -> None:
        server = PhoneServer(self.service.routes(), mock.Mock(), mock.Mock(), mock.Mock())
        found = server._find_route("DELETE", "/v1/shortlist/movie%2F1%20x")
        assert found is not None
        self.assertEqual((found[0], found[2]), ("/v1/shortlist/{key}", {"key": "movie/1 x"}))
        found = server._find_route("DELETE", "/v1/shortlist")
        assert found is not None
        self.assertEqual(found[0], "/v1/shortlist")

    async def test_a_suggestion_id_stays_only_if_it_was_offered(self) -> None:
        self.suggestions.offered.return_value = False
        reply = await self.ask("PUT", "movie-438631", DUNE)
        self.assertEqual(reply.status, 200)
        self.assertIsNone(reply.body["items"][0]["suggestion_id"])
        self.assertEqual(reply.body["items"][0]["title"], "Dune")
        self.suggestions.offered.assert_awaited_once_with("movie", 438631, self.person)

    async def test_without_a_suggestion_id_nothing_is_asked(self) -> None:
        await self.ask("PUT", "show-77", SEVERANCE)
        self.suggestions.offered.assert_not_awaited()



class KeptTests(ShortlistCase):
    async def test_shortlist_survives_a_restart(self) -> None:
        await self.ask("PUT", "movie-438631", DUNE)
        await self.ask("PUT", "show-77", SEVERANCE)
        before = await self.ask("GET")
        reopened = await Database.open(self.database_file)
        self.addAsyncCleanup(reopened.close)
        self.service = self.new_service(await SettingsService.load(reopened.settings))
        self.assertEqual((await self.ask("GET")).body, before.body)
        self.assertEqual(before.body["version"], 2)

    async def test_it_stays_out_of_a_backup_even_with_the_keys_and_passwords(self) -> None:
        await self.ask("PUT", "movie-438631", DUNE)
        for include in (False, True):
            kept = settings_for_backup(self.settings.current, include_secrets=include)
            self.assertFalse({"phone_shortlist", "phone_shortlist_version"} & set(kept))

    async def test_settings_from_before_the_shortlist_read_as_empty(self) -> None:
        self.assertEqual(Settings().phone_shortlist, ())
        self.assertEqual(Settings().phone_shortlist_version, 0)


class DetailsTests(ShortlistCase):
    """`details=1`: each row's story, scene picture, genres, rating and length, from what the PC has."""

    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        from app.services.phone.card_details import CardDetails
        from app.services.phone.genre_book import GenreBook
        from app.services.phone.library_facts import FactBook
        from tests.test_library_facts import FakeTMDB

        self.tmdb = FakeTMDB()
        self.tmdb.films[438631] = (155, 8.0, 100)
        self.tmdb.stories[438631] = ("A story", "/dune.jpg")
        facts = FactBook(self.tmdb, lambda: True)  # type: ignore[arg-type]
        genres = GenreBook(self.tmdb, lambda: True)  # type: ignore[arg-type]
        self.addAsyncCleanup(facts.aclose)
        self.addAsyncCleanup(genres.aclose)
        self.service.use_details(CardDetails(facts, genres))

    async def listed(self, query: dict[str, str]) -> list[dict[str, Any]]:
        request = Request("GET", "/v1/shortlist", query, {}, self.phone)
        reply = await self.service.routes()[("GET", "/v1/shortlist")](request)
        json.dumps(reply.body)
        items: list[dict[str, Any]] = reply.body["items"]
        return items

    async def test_a_row_has_details_only_when_asked_and_after_the_lookup(self) -> None:
        await self.ask("PUT", "movie-438631", DUNE)
        [plain] = await self.listed({})
        self.assertFalse({"overview", "backdrop_url", "genres", "length_min"} & plain.keys())
        [first] = await self.listed({"details": "1"})  # asked in the background, never waited for
        self.assertIsNone(first["overview"])
        await asyncio.sleep(0.05)
        [second] = await self.listed({"details": "1"})
        self.assertEqual(
            (second["overview"], second["length_min"], second["rating"], second["can_remove"]),
            ("A story", 155, 8.0, True),
        )
        self.assertTrue(second["backdrop_url"].endswith("/w1280/dune.jpg"))
        self.assertEqual(second["keys"], ["movie-438631"])  # what a row always had stays
