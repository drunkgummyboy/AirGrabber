"""Send to phone for another phone, from the app (`/v1/phones/{id}/…`, app/services/phone/send_to.py),
through the real PhoneSends and settings store, with fake title lists."""

from __future__ import annotations

import tempfile
import unittest
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from app.database import Database
from app.models import PairedPhone, PhoneContents, PhoneItem
from app.models.plex import PlexTitle
from app.services.phone.send_to import PhoneSendTo
from app.services.phone.sends import PhoneSends
from app.services.phone.server import Reply, Request
from app.services.settings import SettingsService

NOW = datetime(2026, 11, 30, 9, 0, tzinfo=UTC)
TARGET = PairedPhone(id="kids", name="Kids' tablet", token_hash="h2", profile_id=2, paired_at=NOW,
                     manager=False)
FILM = PlexTitle(kind="movie", key="501", title="Dune", year=2021, resolution="4K")
SHOW = PlexTitle(kind="show", key="900", title="Bluey")


def device(manager: bool = True) -> PairedPhone:
    return PairedPhone(id="dev1", name="Tablet", token_hash="h", profile_id=1, paired_at=NOW,
                       manager=manager)


class FakeTitles:
    def __init__(self, titles: list[PlexTitle]) -> None:
        self.list = titles

    async def titles(self) -> list[PlexTitle]:
        return list(self.list)


class SendCase(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        folder = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(folder.cleanup)
        self.db = await Database.open(Path(folder.name) / "library.db")
        self.addAsyncCleanup(self.db.close)
        self.settings = await SettingsService.load(self.db.settings)
        await self.settings.update(phone_devices=(device(), TARGET))
        self.sends = PhoneSends(self.settings)
        self.routes = PhoneSendTo(
            self.settings, self.sends, FakeTitles([FILM, SHOW]), FakeTitles([])
        ).routes()

    async def ask(self, method: str, path: str, body: dict[str, Any] | None = None, *,
                  query: dict[str, str] | None = None, manager: bool = True) -> Reply:
        handler = self.routes[(method, path)]
        return await handler(Request(method, path, {"id": "kids", **(query or {})}, body or {},
                                     device(manager)))


class SendTests(SendCase):
    async def test_a_film_and_episodes(self) -> None:
        reply = await self.ask("POST", "/v1/phones/{id}/send", {"title": "501"})
        self.assertEqual((reply.status, reply.body["added"]), (200, 1))
        reply = await self.ask("POST", "/v1/phones/{id}/send", {
            "title": "900",
            "episodes": [{"key": "901", "season": 1, "episode": 1, "title": "Magic Xylophone"},
                         {"key": "902", "season": 1, "episode": 2, "title": "Hospital"}],
        })
        self.assertEqual(reply.body["added"], 2)
        orders = reply.body["orders"]
        self.assertEqual([order["key"] for order in orders], ["501", "901", "902"])
        self.assertTrue(all(order["id"] for order in orders))
        again = await self.ask("POST", "/v1/phones/{id}/send", {"title": "501"})
        self.assertEqual(again.body["added"], 0)  # on its way already

    async def test_phone_sized_only_where_it_can_be(self) -> None:
        reply = await self.ask("POST", "/v1/phones/{id}/send", {"title": "501", "phone_sized": True})
        self.assertEqual(reply.status, 400)  # this PC makes no copies here

    async def test_cancel_and_remove(self) -> None:
        body = (await self.ask("POST", "/v1/phones/{id}/send", {"title": "501"})).body
        order = body["orders"][0]["id"]
        body = (await self.ask("DELETE", "/v1/phones/{id}/orders/{order}",
                               query={"order": order})).body
        self.assertEqual(body["orders"], [])
        await self.settings.update(phone_contents=(PhoneContents(
            phone_id="kids", reported_at=NOW,
            items=(PhoneItem(key="777", kind="movie", title="Up", state="ready"),),
        ),))
        body = (await self.ask("POST", "/v1/phones/{id}/remove", {"key": "777"})).body
        self.assertEqual([(o["action"], o["key"]) for o in body["orders"]], [("remove", "777")])

    async def test_whats_on_it(self) -> None:
        await self.settings.update(phone_contents=(PhoneContents(
            phone_id="kids", reported_at=NOW,
            items=(PhoneItem(key="777", kind="movie", title="Up", state="copying", progress=40),),
        ),))
        body = (await self.ask("GET", "/v1/phones/{id}/contents")).body
        self.assertEqual(body["phone"], {"id": "kids", "name": "Kids' tablet"})
        self.assertEqual(body["items"][0]["progress"], 40)
        self.assertEqual(datetime.fromisoformat(body["reported_at"]), NOW)

    async def test_refusals(self) -> None:
        reply = await self.ask("GET", "/v1/phones/{id}/contents", query={"id": "gone"})
        self.assertEqual(reply.status, 404)
        reply = await self.ask("POST", "/v1/phones/{id}/send", {"title": "nope"})
        self.assertEqual(reply.status, 404)
        for body in ({}, {"title": "900"}, {"title": "900", "episodes": [{"key": "a b"}]},
                     {"title": "501", "episodes": []}):
            with self.subTest(body=body):
                self.assertEqual((await self.ask("POST", "/v1/phones/{id}/send", body)).status, 400)
        for method, path in self.routes:
            with self.subTest(path=path):
                reply = await self.ask(method, path, {"title": "501"}, query={"order": "x"},
                                       manager=False)
                self.assertEqual(reply.status, 403)


if __name__ == "__main__":
    unittest.main()
