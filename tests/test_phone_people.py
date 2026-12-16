"""The people sharing AirGrabber in the app (`/v1/people…`, app/services/phone/people.py), with the
real ProfileService on a real database."""

from __future__ import annotations

import logging
import tempfile
import unittest
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from unittest import mock

from app.database import Database
from app.models import FAMILY, MANAGER, PairedPhone
from app.services.phone.people import PhonePeople
from app.services.phone.server import Reply, Request
from app.services.profiles import ProfileService
from app.services.settings import SettingsService

NOW = datetime(2026, 11, 30, 9, 0, tzinfo=UTC)


def phone(manager: bool = True) -> PairedPhone:
    return PairedPhone(
        id="dev1", name="Tablet", token_hash="h", profile_id=1, paired_at=NOW, manager=manager
    )


class PeopleCase(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        folder = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(folder.cleanup)
        self.db = await Database.open(Path(folder.name) / "library.db")
        self.addAsyncCleanup(self.db.close)
        self.settings = await SettingsService.load(self.db.settings)
        self.profiles = ProfileService(self.db.profiles, self.settings, mock.AsyncMock())
        await self.profiles.load()
        self.me = self.profiles.current_id
        self.routes = PhonePeople(self.profiles).routes()

    async def ask(
        self, method: str, path: str, body: dict[str, Any] | None = None, *,
        query: dict[str, str] | None = None, manager: bool = True,
    ) -> Reply:
        handler = self.routes[(method, path)]
        return await handler(Request(method, path, query or {}, body or {}, phone(manager)))


class PeopleTests(PeopleCase):
    async def test_the_list(self) -> None:
        body = (await self.ask("GET", "/v1/people", manager=False)).body
        me = {"id": self.me, "name": "Me", "named": False, "colour": "blue"}
        self.assertEqual(body["people"], [me | {"rights": MANAGER.model_dump(mode="json")}])
        self.assertEqual(
            body["presets"],
            {
                "manager": MANAGER.model_dump(mode="json"),
                "family": FAMILY.model_dump(mode="json"),
            },
        )
        self.assertEqual(body["colours"], ["blue", "pink", "green", "copper", "purple"])
        self.assertEqual(body["selected_on_pc"], self.me)

    async def test_what_a_person_can_do(self) -> None:
        body = (await self.ask("POST", "/v1/people", {"name": "Kim"})).body
        kim = next(one for one in body["people"] if one["name"] == "Kim")
        self.assertEqual(kim["rights"], FAMILY.model_dump(mode="json"))  # a new person's
        query = {"id": str(kim["id"])}
        for wrong in ({"download": "maybe"}, {"fly": True}, {}, "yes"):
            with self.subTest(wrong=wrong):
                reply = await self.ask("PATCH", "/v1/people/{id}", {"rights": wrong}, query=query)
                self.assertEqual(reply.status, 400)
        wanted = {"rights": {"download": "yes", "tonight_remove": "none"}}
        body = (await self.ask("PATCH", "/v1/people/{id}", wanted, query=query)).body
        rights = next(one for one in body["people"] if one["id"] == kim["id"])["rights"]
        # What isn't named stays.
        self.assertEqual(
            rights, FAMILY.model_dump(mode="json") | {"download": "yes", "tonight_remove": "none"}
        )
        reply = await self.ask(
            "PATCH", "/v1/people/{id}", {"rights": {"settings": False}}, query={"id": str(self.me)}
        )
        self.assertEqual((reply.status, reply.body["error"]), (409, "last_manager"))

    async def test_add_rename_recolour_remove(self) -> None:
        body = (await self.ask("POST", "/v1/people", {"name": "  Kim  ", "colour": "green"})).body
        kim = next(one for one in body["people"] if one["name"] == "Kim")
        self.assertEqual(kim["colour"], "green")
        query = {"id": str(kim["id"])}
        body = (await self.ask("PATCH", "/v1/people/{id}", {"colour": "pink"}, query=query)).body
        self.assertEqual(next(one for one in body["people"] if one["id"] == kim["id"])["colour"], "pink")
        body = (await self.ask("PATCH", "/v1/people/{id}", {"name": "Kimberly"}, query=query)).body
        self.assertIn("Kimberly", [one["name"] for one in body["people"]])
        body = (await self.ask("DELETE", "/v1/people/{id}", query=query)).body
        self.assertEqual([one["id"] for one in body["people"]], [self.me])

    async def test_the_pcs_refusals(self) -> None:
        await self.ask("POST", "/v1/people", {"name": "Kim"})
        reply = await self.ask("POST", "/v1/people", {"name": "kim"})
        self.assertEqual(reply.status, 400)
        self.assertTrue(reply.body["message"])
        reply = await self.ask("DELETE", "/v1/people/{id}", query={"id": str(self.me)})
        self.assertEqual((reply.status, reply.body["error"]), (409, "last_manager"))  # Kim can't
        kim = next(one for one in self.profiles.people if one.name == "Kim")
        rights = {"rights": MANAGER.model_dump(mode="json")}
        await self.ask("PATCH", "/v1/people/{id}", rights, query={"id": str(kim.id)})
        reply = await self.ask("DELETE", "/v1/people/{id}", query={"id": str(self.me)})
        self.assertEqual(reply.status, 200)  # Kim is left
        only = (await self.ask("GET", "/v1/people")).body["people"][0]["id"]
        reply = await self.ask("DELETE", "/v1/people/{id}", query={"id": str(only)})
        self.assertEqual(reply.status, 400)  # the last person stays
        reply = await self.ask("PATCH", "/v1/people/{id}", {"name": "x"}, query={"id": "999"})
        self.assertEqual(reply.status, 400)

    async def test_bad_bodies(self) -> None:
        for body in ({}, {"name": 3}, {"name": "Kim", "colour": "red"}):
            with self.subTest(body=body):
                self.assertEqual((await self.ask("POST", "/v1/people", body)).status, 400)
        reply = await self.ask("PATCH", "/v1/people/{id}", {"age": 3}, query={"id": str(self.me)})
        self.assertEqual(reply.status, 400)

    async def test_changes_are_for_a_manager(self) -> None:
        for method, path in (("POST", "/v1/people"), ("PATCH", "/v1/people/{id}"),
                             ("DELETE", "/v1/people/{id}")):
            with self.subTest(path=path):
                reply = await self.ask(method, path, {"name": "Kim"}, query={"id": str(self.me)},
                                       manager=False)
                self.assertEqual(reply.status, 403)
        self.assertEqual(len(self.profiles.people), 1)

    async def test_logs_never_name_a_person(self) -> None:
        with self.assertLogs("app.services.phone.people", logging.INFO) as logs:
            await self.ask("POST", "/v1/people", {"name": "Kimberly"})
        self.assertNotIn("Kimberly", "\n".join(logs.output))


if __name__ == "__main__":
    unittest.main()
