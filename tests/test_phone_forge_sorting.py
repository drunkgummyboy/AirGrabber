"""Settings › Sorting's two boxes for the desktop app (app/services/phone/forge_sorting.py): MediaForge's own box
models over a fake SortingBoxes; nothing reaches a folder or forge.db."""

from __future__ import annotations

import json
import logging
import unittest
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any, cast

from app.forge.core.sorting_boxes import AirGrabberBox, AirGrabberFolderRow, BoxChanged, IgnoredBox, IgnoredRow
from app.models import PairedPhone
from app.services.phone.forge_sorting import PhoneForgeSorting
from app.services.phone.server import Reply, Request

NOW = datetime(2026, 11, 30, 12, 0, tzinfo=UTC)


def phone(manager: bool = True) -> PairedPhone:
    return PairedPhone(id="d1", name="PC", token_hash="0" * 64, profile_id=1, paired_at=NOW, manager=manager)


class FakeBoxes:
    def __init__(self) -> None:
        self.ignored = [IgnoredRow(id="k1", name="Sample.mkv", folder=False, text="Sample.mkv")]
        self.calls: list[tuple[str, str]] = []

    def ignored_box(self) -> IgnoredBox:
        return IgnoredBox(title="Ignored", hint="h", rows=tuple(self.ignored),
                          empty="" if self.ignored else "Nothing ignored.", stop_label="Stop ignoring")

    async def stop_ignoring(self, entry_id: str) -> BoxChanged:
        self.calls.append(("stop", entry_id))
        if entry_id != "k1":
            return BoxChanged(done=False, problem="That isn't ignored any more.")
        self.ignored = []
        return BoxChanged(done=True)

    async def ignore_again(self, entry_id: str) -> BoxChanged:
        self.calls.append(("again", entry_id))
        return BoxChanged(done=True)

    def airgrabber_box(self) -> AirGrabberBox:
        row = AirGrabberFolderRow(id="f1", path=r"D:\Downloads", text="Not watched yet", bright=False, can_add=True)
        return AirGrabberBox(title="AirGrabber's downloads", hint="h", rows=(row,), ask="",
                             add_label="Add a rule for this folder")

    async def add_rule_for(self, folder_id: str) -> BoxChanged:
        self.calls.append(("add", folder_id))
        return BoxChanged(done=True)


class SortingTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.boxes = FakeBoxes()
        self.runtime: Any = SimpleNamespace(services=SimpleNamespace(sorting_boxes=self.boxes))
        self.routes = PhoneForgeSorting(cast(Any, self.runtime)).routes()

    async def ask(self, method: str, path: str, entry: str | None = None, *, manager: bool = True) -> Reply:
        query = {"id": entry} if entry is not None else {}
        reply = await self.routes[(method, path)](Request(method, path, query, {}, phone(manager)))
        json.dumps(reply.body)
        return reply

    async def test_the_ignored_box_and_stop_ignoring(self) -> None:
        box = (await self.ask("GET", "/v1/forge/sorting/ignored")).body
        self.assertEqual([row["name"] for row in box["rows"]], ["Sample.mkv"])
        reply = await self.ask("POST", "/v1/forge/sorting/ignored/{id}/stop", "k1")
        self.assertEqual((reply.body["done"], reply.body["box"]["empty"]), (True, "Nothing ignored."))
        refused = await self.ask("POST", "/v1/forge/sorting/ignored/{id}/stop", "k9")
        self.assertEqual((refused.body["done"], refused.body["problem"]), (False, "That isn't ignored any more."))
        await self.ask("POST", "/v1/forge/sorting/ignored/{id}/again", "k1")
        self.assertEqual(self.boxes.calls, [("stop", "k1"), ("stop", "k9"), ("again", "k1")])

    async def test_airgrabbers_folders_and_add_a_rule(self) -> None:
        box = (await self.ask("GET", "/v1/forge/sorting/airgrabber")).body
        self.assertEqual((box["rows"][0]["can_add"], box["add_label"]), (True, "Add a rule for this folder"))
        reply = await self.ask("POST", "/v1/forge/sorting/airgrabber/{id}/add-rule", "f1")
        self.assertEqual(reply.body["done"], True)
        self.assertEqual(self.boxes.calls, [("add", "f1")])

    async def test_managers_only_before_forge_and_bad_ids(self) -> None:
        self.assertEqual((await self.ask("GET", "/v1/forge/sorting/ignored", manager=False)).status, 403)
        self.assertEqual((await self.ask("POST", "/v1/forge/sorting/ignored/{id}/stop", "")).status, 400)
        self.runtime.services = None
        reply = await self.ask("GET", "/v1/forge/sorting/airgrabber")
        self.assertEqual((reply.status, reply.body["error"]), (503, "forge_starting"))

    async def test_the_log_never_names_a_file(self) -> None:
        with self.assertLogs("app.services.phone.forge_sorting", logging.INFO) as logs:
            await self.ask("POST", "/v1/forge/sorting/ignored/{id}/stop", "k1")
        self.assertNotIn("Sample", "\n".join(logs.output))
