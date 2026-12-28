"""Move to … on the phone connection (app/services/phone/move_to.py): the places and the move's routes, with the
rights each takes and the answers each refusal gets. Real places in a temporary settings database, fake files,
engine and folders: never a NAS, Plex or the owner's files."""

from __future__ import annotations

import asyncio
import json
import tempfile
import unittest
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from app.database import Database
from app.i18n import Language, set_language
from app.models import PairedPhone, Settings
from app.models.rights import Rights
from app.services.move_places import MovePlaces, RuleFolders
from app.services.move_to import MoveToService
from app.services.phone.asked import parse_what
from app.services.phone.move_to import PhoneMoveTo
from app.services.phone.server import Reply, Request
from app.services.plex import PlexUnreachable
from app.services.settings import SettingsService
from tests.test_move_places import FILMS, SHOWS, PlexRoots, Rules
from tests.test_move_to import DOWN, FakeEngine, FakeFiles, episode, film

NOW = datetime(2026, 12, 28, 12, tzinfo=UTC)
TMDB = 95396
WHAT = {"kind": "season", "tmdb_id": TMDB, "season": 1}


def phone(person: int = 1) -> PairedPhone:
    return PairedPhone(id="d1", name="Tablet", token_hash="0" * 64, profile_id=person, paired_at=NOW, manager=False)


class Case(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        set_language(Language.EN)
        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(tmp.cleanup)
        self.db = await Database.open(Path(tmp.name) / "settings.db")
        self.addAsyncCleanup(self.db.close)
        self.settings = SettingsService(self.db.settings, Settings())
        self.there = {SHOWS, FILMS, "D:\\Elsewhere"}
        self.rules = Rules(RuleFolders((), (SHOWS,), (FILMS,)))
        self.places = MovePlaces(
            self.settings, self.rules, PlexRoots(), is_folder=lambda folder: folder in self.there
        )
        self.files = FakeFiles()
        self.engine = FakeEngine()
        self.service = MoveToService(
            self.places, self.files, lambda: self.engine, lambda unit: False,
            ledger=Path(tmp.name) / "move-to.json",
        )
        self.addAsyncCleanup(self.service.aclose)
        self.routes = PhoneMoveTo(self.places, self.service).routes()

    async def call(
        self, method: str, path: str, body: dict[str, Any] | None = None, *, rights: Rights | None = None,
        manager: bool = True, **query: str,
    ) -> Reply:
        given = rights if rights is not None else Rights(forge=True, settings=manager)
        request = Request(method, path, query, body or {}, phone(), rights=given)
        reply = await self.routes[(method, path)](request)
        json.dumps(reply.body)
        return reply

    async def place(self) -> int:
        return (await self.places.places())[0].id


class RightsTests(Case):
    async def test_every_route_needs_the_mediaforge_right_and_putting_places_the_settings_right(self) -> None:
        nobody = Rights()
        for method, path in (
            ("GET", "/v1/move-places"), ("POST", "/v1/move-to/look"), ("POST", "/v1/move-to"),
            ("GET", "/v1/move-to/{id}"), ("POST", "/v1/move-to/{id}/cancel"),
        ):
            reply = await self.call(method, path, rights=nobody)
            self.assertEqual((reply.status, reply.body["error"]), (403, "not_allowed"), path)
        forge_only = Rights(forge=True)
        reply = await self.call("PUT", "/v1/move-places", {"places": []}, rights=forge_only)
        self.assertEqual((reply.status, reply.body["error"]), (403, "not_manager"))


class PlacesTests(Case):
    async def test_the_first_place_is_filled_and_folders_show_only_to_the_settings_right(self) -> None:
        reply = await self.call("GET", "/v1/move-places")
        self.assertEqual(
            reply.body,
            {"places": [{"id": 1, "name": "Library", "shows": True, "films": True,
                         "shows_folder": SHOWS, "films_folder": FILMS}]},
        )
        plain = await self.call("GET", "/v1/move-places", manager=False)
        self.assertEqual(plain.body, {"places": [{"id": 1, "name": "Library", "shows": True, "films": True}]})

    async def test_a_change_is_stored_and_answered_as_the_list(self) -> None:
        await self.call("GET", "/v1/move-places")
        reply = await self.call("PUT", "/v1/move-places", {"places": [
            {"id": 1, "name": "Library", "shows_folder": SHOWS, "films_folder": FILMS},
            {"name": "Other", "shows_folder": "D:\\Elsewhere", "films_folder": ""},
        ]})
        self.assertEqual(reply.status, 200)
        self.assertEqual(
            [(p["id"], p["name"], p["shows"], p["films"]) for p in reply.body["places"]],
            [(1, "Library", True, True), (2, "Other", True, False)],
        )

    async def test_a_refused_change_is_a_400_with_one_sentence_and_changes_nothing(self) -> None:
        await self.call("GET", "/v1/move-places")
        reply = await self.call("PUT", "/v1/move-places", {"places": [
            {"name": "Nowhere", "shows_folder": "D:\\Missing", "films_folder": ""}]})
        self.assertEqual((reply.status, reply.body["error"]), (400, "bad_request"))
        self.assertEqual(reply.body["message"], "AirGrabber can't find that folder, so choose another one.")
        self.assertEqual(len((await self.call("GET", "/v1/move-places")).body["places"]), 1)
        again = await self.call("PUT", "/v1/move-places", {"places": "no"})
        self.assertEqual(again.status, 400)

    async def test_a_share_that_does_not_answer_is_504_and_rules_not_up_is_503(self) -> None:
        await self.call("GET", "/v1/move-places")
        self.places._timeout_s = 0.05

        def slow(folder: str) -> bool:
            import time
            time.sleep(0.5)
            return True

        self.places._is_folder = slow
        reply = await self.call("PUT", "/v1/move-places", {"places": [
            {"name": "Slow", "shows_folder": "D:\\Elsewhere", "films_folder": ""}]})
        self.assertEqual((reply.status, reply.body["error"]), (504, "folder_timeout"))
        self.rules.answer = None
        reply = await self.call("PUT", "/v1/move-places", {"places": [
            {"name": "Slow", "shows_folder": "D:\\Elsewhere", "films_folder": ""}]})
        self.assertEqual((reply.status, reply.body["error"]), (503, "forge_starting"))


class WhatTests(unittest.TestCase):
    def test_what_as_the_apps_send_it(self) -> None:
        what = parse_what({"kind": "episode", "tmdb_id": 5, "season": 2, "episode": 3, "which": "watched"})
        assert what is not None
        self.assertEqual((what.kind, what.tmdb_id, what.season, what.episode, what.which),
                         ("episode", 5, 2, 3, "watched"))
        movie = parse_what({"kind": "movie", "tmdb_id": 603})
        assert movie is not None
        self.assertEqual((movie.season, movie.episode, movie.which), (None, None, "all"))
        show = parse_what({"kind": "show", "tmdb_id": 5, "season": 9})
        assert show is not None
        self.assertIsNone(show.season)  # a show is every season

    def test_what_that_is_no_what(self) -> None:
        bad_whats: tuple[Any, ...] = (None, "x", [], {}, {"kind": "tv", "tmdb_id": 1}, {"kind": "movie"},
                    {"kind": "movie", "tmdb_id": 0}, {"kind": "movie", "tmdb_id": True},
                    {"kind": "movie", "tmdb_id": "603"}, {"kind": "season", "tmdb_id": 1},
                    {"kind": "episode", "tmdb_id": 1, "season": 1}, {"kind": "movie", "tmdb_id": 1, "which": "some"},
                    {"kind": "season", "tmdb_id": 1, "season": -1})
        for bad in bad_whats:
            self.assertIsNone(parse_what(bad), bad)


class MoveTests(Case):
    async def test_look_answers_the_counts_and_what_is_there_already(self) -> None:
        one, two = episode(1, watched=True), episode(2)
        self.files.answer = [one, two]
        self.engine.verdicts[two.copies[0].path] = "there_already"
        self.engine.qualities[two.copies[0].path] = ("720p", "1080p")
        reply = await self.call("POST", "/v1/move-to/look", {"place": await self.place(), "what": WHAT})
        self.assertEqual(reply.status, 200)
        self.assertEqual(
            reply.body,
            {"files": 2, "watched": 1, "all": 2, "nothing": None, "playing": False,
             "there_already": [{"label": "S01E02", "have": "720p", "new": "1080p"}]},
        )

    async def test_a_move_from_asking_to_done_and_its_status(self) -> None:
        self.files.answer = [film()]
        self.engine.progress_steps = [(1, 1, 0.9)]
        place = await self.place()
        reply = await self.call("POST", "/v1/move-to", {"place": place, "what": {"kind": "movie", "tmdb_id": 603},
                                                         "taken": "skip"})
        self.assertEqual(reply.status, 202)
        job_id = reply.body["id"]
        async with asyncio.timeout(5):
            while (await self.call("GET", "/v1/move-to/{id}", id=job_id)).body["state"] != "done":
                await asyncio.sleep(0.01)
        status = await self.call("GET", "/v1/move-to/{id}", id=job_id)
        self.assertEqual(status.body, {"state": "done", "done": 1, "total": 1, "percent": 100,
                                       "problem": None, "history_id": 77})

    async def test_the_refusals_each_have_their_status_and_code(self) -> None:
        place = await self.place()
        self.files.answer = []
        nothing = await self.call("POST", "/v1/move-to", {"place": place, "what": WHAT})
        self.assertEqual((nothing.status, nothing.body["error"]), (409, "nothing_to_move"))
        self.assertEqual(nothing.body["message"], "AirGrabber has no files of this to move.")
        missing = await self.call("POST", "/v1/move-to", {"place": 99, "what": WHAT})
        self.assertEqual((missing.status, missing.body["error"]), (404, "no_such_place"))

        unit = episode(1)
        self.files.answer = [unit]
        self.engine.verdicts[unit.copies[0].path] = "there_already"
        self.engine.qualities[unit.copies[0].path] = ("1080p", "4K")
        taken = await self.call("POST", "/v1/move-to", {"place": place, "what": WHAT, "taken": "ask"})
        self.assertEqual((taken.status, taken.body["error"]), (409, "there_already"))
        self.assertEqual(taken.body["there_already"], [{"label": "S01E01", "have": "1080p", "new": "4K"}])
        self.assertTrue(taken.body["message"])

        self.engine.busy_now = True
        busy = await self.call("POST", "/v1/move-to", {"place": place, "what": WHAT})
        self.assertEqual((busy.status, busy.body["error"]), (409, "busy"))
        self.engine.busy_now = False

        self.engine.timeout = True
        timed_out = await self.call("POST", "/v1/move-to", {"place": place, "what": WHAT})
        self.assertEqual((timed_out.status, timed_out.body["error"]), (504, "folder_timeout"))

        self.service._engine = lambda: None  # MediaForge not up
        starting = await self.call("POST", "/v1/move-to", {"place": place, "what": WHAT})
        self.assertEqual((starting.status, starting.body["error"]), (503, "forge_starting"))

    async def test_playing_is_409_playing(self) -> None:
        unit = episode(1)
        self.files.answer = [unit]
        self.service._in_use = lambda one: True
        reply = await self.call("POST", "/v1/move-to", {"place": await self.place(), "what": WHAT})
        self.assertEqual((reply.status, reply.body["error"]), (409, "playing"))

    async def test_plex_not_answering_is_502(self) -> None:
        async def broken(what: Any, *, person: int) -> Any:
            raise PlexUnreachable("down")

        self.files.units = broken  # type: ignore[method-assign]
        reply = await self.call("POST", "/v1/move-to/look", {"place": await self.place(), "what": WHAT})
        self.assertEqual((reply.status, reply.body["error"]), (502, "plex_unreachable"))

    async def test_bad_bodies_are_400(self) -> None:
        place = await self.place()
        for path, body in (
            ("/v1/move-to/look", {}), ("/v1/move-to/look", {"place": place}), ("/v1/move-to/look", {"what": WHAT}),
            ("/v1/move-to/look", {"place": "1", "what": WHAT}), ("/v1/move-to", {"place": place, "what": WHAT, "taken": "x"}),
            ("/v1/move-to", {"place": place, "what": {"kind": "show"}}),
        ):
            self.assertEqual((await self.call("POST", path, body)).status, 400, (path, body))

    async def test_an_unknown_job_is_404_and_a_running_one_can_be_cancelled(self) -> None:
        unknown = await self.call("GET", "/v1/move-to/{id}", id="nope")
        self.assertEqual((unknown.status, unknown.body["error"]), (404, "no_longer_there"))
        self.assertEqual((await self.call("POST", "/v1/move-to/{id}/cancel", id="nope")).status, 404)
        self.files.answer = [episode(1)]
        self.engine.gate = asyncio.Event()
        reply = await self.call("POST", "/v1/move-to", {"place": await self.place(), "what": WHAT})
        await asyncio.wait_for(self.engine.started.wait(), 5)
        stopped = await self.call("POST", "/v1/move-to/{id}/cancel", id=reply.body["id"])
        self.assertEqual(stopped.status, 204)
        self.engine.gate.set()
        self.assertTrue(DOWN)  # (keeps the shared fixture import honest)


if __name__ == "__main__":
    unittest.main()
