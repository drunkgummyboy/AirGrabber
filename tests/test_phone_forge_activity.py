"""MediaForge's History › Activity for the desktop app (app/services/phone/forge_activity.py): the real
ActivityFeed over a fake runtime."""

from __future__ import annotations

import logging
import unittest
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any, cast

from app.forge.core.activity import ActivityFeed
from app.models import PairedPhone
from app.services.phone.forge_activity import PhoneForgeActivity
from app.services.phone.server import Reply, Request

NOW = datetime(2026, 12, 1, 9, 0, tzinfo=UTC)


def phone(manager: bool = True) -> PairedPhone:
    return PairedPhone(id="d1", name="PC", token_hash="0" * 64, profile_id=1, paired_at=NOW, manager=manager)


class ActivityTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.feed = ActivityFeed(max_lines=3)
        self.feed.say("Before the start")
        self.services = SimpleNamespace(activity=self.feed)
        self.runtime = SimpleNamespace(services=self.services)
        self.route = PhoneForgeActivity(cast(Any, self.runtime))
        self.told: list[None] = []
        self.route.watch(cast(Any, self.services), lambda: self.told.append(None))
        self.routes = self.route.routes()

    async def ask(self, after: str | None = None, manager: bool = True) -> Reply:
        query = {"after": after} if after is not None else {}
        return await self.routes[("GET", "/v1/forge/activity")](
            Request("GET", "/v1/forge/activity", query, {}, phone(manager))
        )

    async def test_every_line_then_only_the_new_ones(self) -> None:
        self.feed.say("Preview (nothing has been changed):")
        self.feed.say("Couldn't rename it", level=logging.WARNING)
        body = (await self.ask()).body
        self.assertEqual(body["total"], 3)
        self.assertEqual([line["level"] for line in body["lines"]], ["info", "info", "warning"])
        self.feed.say("Renamed 2 files", success=True)
        newer = (await self.ask(str(body["total"]))).body
        self.assertEqual((newer["total"], newer["lines"]),
                         (4, [{"text": "Renamed 2 files", "level": "info", "success": True}]))
        self.assertEqual((await self.ask("4")).body["lines"], [])
        self.assertEqual(len(self.told), 3)

    async def test_more_than_the_feed_keeps_and_bad_asks(self) -> None:
        for n in range(5):
            self.feed.say(f"line {n}")
        body = (await self.ask("1")).body  # 5 new, the feed keeps 3
        self.assertEqual([line["text"] for line in body["lines"]], ["line 2", "line 3", "line 4"])
        self.assertEqual((await self.ask("x")).status, 400)
        self.assertEqual((await self.ask(manager=False)).status, 403)
        self.runtime.services = None
        self.assertEqual((await self.ask()).body, {"total": 0, "lines": []})
