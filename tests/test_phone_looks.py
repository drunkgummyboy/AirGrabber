"""The window's look and page choices shared with the desktop app (app/services/phone/looks.py): a real
SettingsService over a fake store; nothing else."""

from __future__ import annotations

import json
import unittest
from datetime import UTC, datetime
from typing import Any

from app.models import PairedPhone, Settings
from app.services.notices import Notices
from app.services.phone.looks import LOOK_FIELDS, PhoneLooks, looks_notices
from app.services.phone.server import Reply, Request
from app.services.settings import SettingsService

NOW = datetime(2026, 11, 30, 12, 0, tzinfo=UTC)


class Store:
    def __init__(self) -> None:
        self.saved: list[Settings] = []

    async def load(self) -> Settings:
        return Settings()

    async def save(self, settings: Settings) -> None:
        self.saved.append(settings)


def phone(manager: bool = True) -> PairedPhone:
    return PairedPhone(id="d1", name="PC", token_hash="0" * 64, profile_id=1, paired_at=NOW, manager=manager)


class LooksTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.store = Store()
        self.settings = SettingsService(self.store, Settings())  # type: ignore[arg-type]
        self.notices = Notices()
        self.settings.subscribe(looks_notices(self.notices.post_looks_changed, self.settings.current))
        self.routes = PhoneLooks(self.settings).routes()

    async def ask(self, method: str, body: dict[str, Any] | None = None, manager: bool = True) -> Reply:
        reply = await self.routes[(method, "/v1/looks")](Request(method, "/v1/looks", {}, body or {}, phone(manager)))
        json.dumps(reply.body)
        return reply

    async def test_read_every_look_as_stored_with_its_choices(self) -> None:
        body = (await self.ask("GET", manager=False)).body
        self.assertEqual(set(body["looks"]), set(LOOK_FIELDS))
        self.assertEqual((body["looks"]["calendar_layout"], body["looks"]["weeks_to_show"]), ("rolling", 3))
        self.assertIn("rolling", body["choices"]["calendar_layout"])

    async def test_a_change_is_stored_and_told(self) -> None:
        reply = await self.ask("PATCH", {"looks": {"calendar_layout": "rolling", "weeks_to_show": 2,
                                                   "spotlight_motion": False}})
        self.assertEqual(reply.status, 200, reply.body)
        current = self.settings.current
        self.assertEqual((current.calendar_layout.value, current.weeks_to_show, current.spotlight_motion),
                         ("rolling", 2, False))
        self.assertEqual([notice.kind for notice in self.notices.after(0)], ["looks_changed"])
        await self.settings.update(auto_download_new_films=True)  # not a look: no notice
        self.assertEqual(len(self.notices.after(0)), 1)

    async def test_all_or_nothing_and_never_a_quiet_default(self) -> None:
        for bad in ({"weeks_to_show": 6}, {"weeks_to_show": True}, {"show_suggestions": "yes"},
                    {"info_layout": "sideways"}, {"theme": "dark"}):
            reply = await self.ask("PATCH", {"looks": {"card_size": "L", **bad}})
            self.assertEqual((reply.status, reply.body["error"]), (400, "bad_request"), bad)
        self.assertEqual(self.store.saved, [])  # the good card size wasn't stored either
        self.assertEqual((await self.ask("PATCH", {"looks": "dark"})).status, 400)

    async def test_managers_only_change_them(self) -> None:
        reply = await self.ask("PATCH", {"looks": {"card_size": "L"}}, manager=False)
        self.assertEqual(reply.status, 403)
        self.assertEqual(self.store.saved, [])
