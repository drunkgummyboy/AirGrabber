"""MediaForge's naming page and library tools in the app (app/services/phone/forge_pages.py), over
fake services answering with the Forge side's own models (naming_page.py, library_tools.py)."""

from __future__ import annotations

import unittest
from collections.abc import Sequence
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any, cast

from app.forge.core.adding import AddOutcome
from app.forge.core.library_tools import CopyView, DuplicatesFound, DuplicateView, MovedAside
from app.forge.core.naming_page import NamingPage, NamingSaved, PresetView, Sample
from app.forge.models.media import TypeHint
from app.forge.models.preset import Preset, PresetOptions
from app.models import PairedPhone
from app.services.phone.forge_pages import PhoneForgePages
from app.services.phone.server import Reply, Request

NOW = datetime(2026, 11, 30, 9, 0, tzinfo=UTC)
PLEX = Preset(name="Plex", type=TypeHint.TV, format="{n} - {s00e00} - {t}")


def phone(manager: bool = True) -> PairedPhone:
    return PairedPhone(
        id="dev1", name="Tablet", token_hash="h", profile_id=1, paired_at=NOW, manager=manager
    )


def naming_page() -> NamingPage:
    view = PresetView(
        name=PLEX.name, type=PLEX.type, format=PLEX.format, options=PresetOptions(),
        sample=Sample(lines=("Show\\Season 01\\Show - S01E02 - Title.mkv",), unknown=()),
    )
    return NamingPage(presets=(view,), tmdb_language="en-US", languages=("en-US", "nl-NL"),
                      matches=())


class FakeNaming:
    def __init__(self) -> None:
        self.calls: list[Any] = []
        self.refuse = ""

    def _answer(self) -> NamingSaved:
        if self.refuse:
            return NamingSaved(saved=False, problem=self.refuse)
        return NamingSaved(saved=True, page=naming_page())

    async def page(self) -> NamingPage:
        return naming_page()

    async def save_preset(self, preset: Preset, old_name: str | None = None) -> NamingSaved:
        self.calls.append(("save", preset, old_name))
        return self._answer()

    async def delete_preset(self, name: str) -> NamingSaved:
        self.calls.append(("delete", name))
        return self._answer()

    async def set_language(self, code: str) -> NamingSaved:
        self.calls.append(("language", code))
        return self._answer()

    async def forget_match(self, key: str) -> NamingSaved:
        self.calls.append(("forget", key))
        return self._answer()

    async def forget_all_matches(self) -> NamingSaved:
        self.calls.append(("forget all",))
        return self._answer()


class FakeTools:
    def __init__(self) -> None:
        self.calls: list[Any] = []
        self.fix = AddOutcome(added=5, ids=(1, 2, 3, 4, 5), message="5 files added")
        self.found = DuplicatesFound(
            found=True, scan="s1",
            duplicates=(DuplicateView(id=1, label="Dune (2021)",
                                      keep=CopyView(name="Dune.mkv", folder="Dune (2021)", size=9),
                                      extra=(CopyView(name="Dune.1.mkv", folder="Old", size=4),)),),
        )
        self.moved = MovedAside(moved=1, message="1 copy moved aside")

    async def fix_library(self) -> AddOutcome:
        self.calls.append(("fix",))
        return self.fix

    async def find_duplicates(self) -> DuplicatesFound:
        return self.found

    async def move_aside(
        self, scan: str, ids: Sequence[int] | None = None, place: str | None = None
    ) -> MovedAside:
        self.calls.append(("move", scan, ids, place))
        return self.moved


class Case(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.naming = FakeNaming()
        self.tools = FakeTools()
        self.runtime = SimpleNamespace(
            services=SimpleNamespace(naming_page=self.naming, library_tools=self.tools), reason=""
        )
        self.routes = PhoneForgePages(cast(Any, self.runtime)).routes()

    async def ask(
        self, method: str, path: str, body: dict[str, Any] | None = None, *,
        query: dict[str, str] | None = None, manager: bool = True,
    ) -> Reply:
        handler = self.routes[(method, path)]
        return await handler(Request(method, path, query or {}, body or {}, phone(manager)))


class NamingTests(Case):
    async def test_the_page(self) -> None:
        body = (await self.ask("GET", "/v1/forge/naming")).body
        self.assertEqual(body["presets"][0]["name"], "Plex")
        self.assertEqual(body["languages"], ["en-US", "nl-NL"])

    async def test_add_change_delete(self) -> None:
        preset = {**PLEX.model_dump(mode="json"), "sample": {"lines": [], "unknown": []}}
        self.assertEqual((await self.ask("POST", "/v1/forge/presets", {"preset": preset})).status, 200)
        await self.ask("PUT", "/v1/forge/presets/{name}", {"preset": preset}, query={"name": "Old"})
        await self.ask("DELETE", "/v1/forge/presets/{name}", query={"name": "Plex"})
        self.assertEqual(
            [(call[0], call[-1]) for call in self.naming.calls],
            [("save", None), ("save", "Old"), ("delete", "Plex")],
        )
        self.assertEqual(self.naming.calls[0][1], PLEX)  # the sample sent back is dropped

    async def test_a_refusal_is_409_with_the_page(self) -> None:
        self.naming.refuse = "Two presets can't have the same name."
        reply = await self.ask("POST", "/v1/forge/presets", {"preset": PLEX.model_dump(mode="json")})
        self.assertEqual((reply.status, reply.body["error"]), (409, "naming_refused"))
        self.assertEqual(reply.body["message"], "Two presets can't have the same name.")
        self.assertEqual(reply.body["page"]["presets"][0]["name"], "Plex")

    async def test_bad_presets(self) -> None:
        for body in ({}, {"preset": "Plex"}, {"preset": {"name": "x"}},
                     {"preset": {**PLEX.model_dump(mode="json"), "type": "radio"}},
                     {"preset": {**PLEX.model_dump(mode="json"), "format": "x" * 501}}):
            with self.subTest(body=body):
                self.assertEqual((await self.ask("POST", "/v1/forge/presets", body)).status, 400)
        self.assertEqual(self.naming.calls, [])

    async def test_sample_language_and_matches(self) -> None:
        reply = await self.ask("GET", "/v1/forge/presets/sample",
                               query={"format": "{n} ({y})", "type": "movie"})
        self.assertEqual(reply.status, 200)
        self.assertTrue(reply.body["lines"])
        self.assertEqual(
            (await self.ask("GET", "/v1/forge/presets/sample", query={"format": "", "type": "tv"})).status,
            400,
        )
        await self.ask("PUT", "/v1/forge/naming/language", {"code": "nl-NL"})
        await self.ask("DELETE", "/v1/forge/matches/{key}", query={"key": "movie:dune"})
        await self.ask("DELETE", "/v1/forge/matches")
        self.assertEqual(
            self.naming.calls, [("language", "nl-NL"), ("forget", "movie:dune"), ("forget all",)]
        )


class LibraryToolsTests(Case):
    async def test_fix(self) -> None:
        reply = await self.ask("POST", "/v1/forge/library/fix")
        self.assertEqual(reply.body["ids"], [1, 2, 3, 4, 5])
        self.tools.fix = AddOutcome(problem=True, message="Choose a Series or Movies folder first.")
        reply = await self.ask("POST", "/v1/forge/library/fix")
        self.assertEqual((reply.status, reply.body["error"]), (409, "failed"))

    async def test_duplicates_and_moving_them(self) -> None:
        body = (await self.ask("GET", "/v1/forge/library/duplicates")).body
        self.assertEqual((body["scan"], body["duplicates"][0]["extra"][0]["name"]), ("s1", "Dune.1.mkv"))
        reply = await self.ask("POST", "/v1/forge/library/duplicates/move",
                               {"scan": "s1", "ids": [1], "place": " D:\\Duplicates "})
        self.assertEqual(reply.body["moved"], 1)
        self.assertEqual(self.tools.calls, [("move", "s1", [1], "D:\\Duplicates")])
        self.tools.moved = MovedAside(problem=True, message="Look for duplicates again.")
        reply = await self.ask("POST", "/v1/forge/library/duplicates/move", {"scan": "s1"})
        self.assertEqual(reply.status, 409)
        for body in ({}, {"scan": ""}, {"scan": "s1", "ids": []}, {"scan": "s1", "place": " "}):
            with self.subTest(body=body):
                reply = await self.ask("POST", "/v1/forge/library/duplicates/move", body)
                self.assertEqual(reply.status, 400)

    async def test_no_folders_answer(self) -> None:
        self.tools.found = DuplicatesFound(found=False, message="Your library folders didn't answer.")
        reply = await self.ask("GET", "/v1/forge/library/duplicates")
        self.assertEqual((reply.status, reply.body["message"]), (409, "Your library folders didn't answer."))


class GateTests(Case):
    async def test_managers_only_and_starting(self) -> None:
        mine = [key for key in self.routes if "naming" in key[1] or "presets" in key[1]
                or "matches" in key[1] or "library" in key[1]]
        self.assertEqual(len(mine), 11)
        for method, path in mine:
            with self.subTest(path=path):
                reply = await self.ask(method, path, {}, query={"name": "x", "key": "x"}, manager=False)
                self.assertEqual(reply.status, 403)
        self.runtime.services = None
        for method, path in mine:
            if path == "/v1/forge/presets/sample":
                continue  # pure: the sample needs no MediaForge running
            with self.subTest(path=path):
                reply = await self.ask(method, path, {"code": "x", "scan": "s"},
                                       query={"name": "x", "key": "x", "format": "x", "type": "tv"})
                self.assertEqual(reply.status, 503)


if __name__ == "__main__":
    unittest.main()
