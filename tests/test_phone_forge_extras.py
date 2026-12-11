"""Look for new downloads now, the rule editor's preview and the video tools' question for the
desktop app (app/services/phone/forge_extras.py): real Forge services on a temporary data folder
and temporary download folders; nothing is downloaded."""

from __future__ import annotations

import asyncio
import json
import logging
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast
from unittest import mock

from app.forge.clients.trailers import ToolInstallError
from app.forge.core.auto import LookResult
from app.forge.core.watch import Settling
from app.models import PairedPhone
from app.services.phone.forge_extras import PhoneForgeExtras
from app.services.phone.forge_pages import rules_page_json
from app.services.phone.server import Reply, Request
from tests.forge.base import ForgeAsyncTestCase
from tests.forge.test_services import _Parts

NOW = datetime(2026, 12, 7, 12, 0, tzinfo=UTC)


def phone(manager: bool = True) -> PairedPhone:
    return PairedPhone(id="d1", name="PC", token_hash="0" * 64, profile_id=1, paired_at=NOW, manager=manager)


class ExtrasTests(ForgeAsyncTestCase):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        parts = _Parts(self.data_dir)
        self.addAsyncCleanup(parts.http.aclose)
        self.services = await parts.create()
        self.addAsyncCleanup(self.services.aclose)
        self.runtime: Any = SimpleNamespace(services=self.services)
        self.routes = PhoneForgeExtras(cast(Any, self.runtime)).routes()
        self.watched = self.data_dir / "Downloads"
        self.watched.mkdir()

    async def ask(
        self, method: str, path: str, body: dict[str, Any] | None = None, *,
        manager: bool = True, peer: str = "127.0.0.1",
    ) -> Reply:
        request = Request(method, path, {}, body or {}, phone(manager), peer_address=peer)
        reply = await self.routes[(method, path)](request)
        json.dumps(reply.body)
        return reply

    def rule(self, **changes: Any) -> dict[str, Any]:
        return {"id": 0, "folder": str(self.watched), "take": "films", **changes}

    async def preview(self, **changes: Any) -> Reply:
        return await self.ask("POST", "/v1/forge/rules/preview", {"rule": self.rule(**changes)})

    # -- look for new downloads now -------------------------------------------------------------

    async def test_a_scan_says_what_the_window_says(self) -> None:
        for result, said in (
            (None, ""),
            (LookResult(2, 0, 0, []), "Found 2 new files"),
            (LookResult(0, 0, 0, [Path("Downloads")], Settling(0, None)), "Can't reach Downloads"),
            (LookResult(0, 0, 0, [], Settling(0, None)), "No new files found"),
        ):
            with mock.patch.object(self.services.auto, "scan_now", new=mock.AsyncMock(return_value=result)):
                reply = await self.ask("POST", "/v1/forge/scan")
            self.assertEqual((reply.status, reply.body), (200, {"message": said}))

    # -- the rule preview -----------------------------------------------------------------------

    async def test_the_preview_says_what_the_editor_says_without_a_files_name(self) -> None:
        for name in ("Dune.Part.Two.2024.1080p.mkv", "Severance.S02E01.1080p.mkv"):
            (self.watched / name).write_bytes(b"x")
        reply = await self.preview()
        self.assertEqual(reply.status, 200)
        (folder,) = reply.body["folders"]
        self.assertEqual((folder["heading"], folder["state"]), ("Right now in Downloads", "ok"))
        self.assertEqual(folder["lines"][0], {"text": "1 film fits this rule.", "fits": True})
        self.assertFalse(folder["lines"][1]["fits"])
        self.assertTrue(reply.body["examples"]["films"].startswith("This preset names them like: "))
        self.assertIsNone(reply.body["examples"]["shows"])  # the rule takes films only
        self.assertEqual(reply.body["name_placeholder"], "Films from Downloads")
        self.assertNotIn("Dune.Part.Two", json.dumps(reply.body))
        self.assertEqual(self.services.rules.current, tuple(self.services.rules.current))  # nothing new
        self.assertFalse(any(r.folder == str(self.watched) for r in self.services.rules.current))

    async def test_empty_unreachable_no_folder_and_a_preset_gone(self) -> None:
        empty = (await self.preview()).body["folders"][0]
        self.assertEqual((empty["state"], empty["lines"][0]["text"]), ("empty", "No downloads in this folder right now."))
        away = (await self.preview(folder=str(self.data_dir / "Gone"))).body["folders"][0]
        self.assertEqual(away["state"], "unreachable")
        relative = (await self.preview(folder="Downloads")).body["folders"][0]
        self.assertEqual(relative["state"], "unreachable")
        self.assertEqual((await self.preview(folder="")).body["folders"], [])
        gone = (await self.preview(films={"preset": "Not there"})).body
        self.assertIsNotNone(gone["preset_gone"]["films"])
        self.assertIsNone(gone["examples"]["films"])

    async def test_bad_bodies_and_airgrabbers_rule(self) -> None:
        for body in ({}, {"rule": 3}, {"rule": self.rule(), "x": 1}, {"rule": self.rule(take="all")},
                     {"rule": self.rule(airgrabber=True)}):
            reply = await self.ask("POST", "/v1/forge/rules/preview", body)
            self.assertEqual(reply.status, 400, body)
        theirs = next(r for r in self.services.rules.current if r.airgrabber)
        reply = await self.ask("POST", "/v1/forge/rules/preview", {"rule": theirs.model_dump(mode="json")})
        self.assertEqual((reply.status, reply.body["folders"]), (200, []))  # no download folder known

    async def test_the_rules_page_has_what_the_editor_needs(self) -> None:
        body = rules_page_json(await self.services.rules_page.page(), self.services)
        series = next(p for p in body["presets"] if p["name"] == "Series (Folder)")
        self.assertEqual(series["fits"], ["shows"])
        self.assertIn("trailer", series["extras"])
        keys = [choice["key"] for choice in body["extra_choices"]["films"]]
        self.assertEqual(keys[0], "subtitles")
        self.assertTrue(set(keys) <= set(series["extras"]))
        self.assertEqual(body["download_folders"], [])
        self.assertTrue(body["ticks_note"])

    # -- the video tools ------------------------------------------------------------------------

    async def test_the_tools_status_and_the_download(self) -> None:
        trailers = self.services.trailers
        with mock.patch.object(trailers, "tools_present", return_value=False):
            body = (await self.ask("GET", "/v1/video-tools")).body
            self.assertEqual(
                (body["present"], body["installing"], body["blocked"], body["fraction"], body["problem"]),
                (False, False, False, None, None),
            )
            self.assertEqual(body["ask"]["title"], "Download trailer tools?")
            self.assertEqual(body["without_text"], "No trailer: the trailer tools aren't downloaded yet.")
        with mock.patch.object(trailers, "install_tools", new=mock.AsyncMock()) as install:
            reply = await self.ask("POST", "/v1/video-tools/install")
            self.assertEqual(reply.status, 202)
            assert self.services._install_task is not None
            await self.services._install_task
        install.assert_awaited_once()

    async def test_a_failed_download_is_said(self) -> None:
        with mock.patch.object(self.services.trailers, "install_tools",
                               new=mock.AsyncMock(side_effect=ToolInstallError("Download failed"))), \
                self.assertLogs("app.forge.services", logging.WARNING):
            await self.ask("POST", "/v1/video-tools/install")
            assert self.services._install_task is not None
            await self.services._install_task
        self.assertIn("Download failed", self.services.activity.lines()[-1].text)

    async def test_only_this_pc_installs_and_managers_only(self) -> None:
        far = await self.ask("POST", "/v1/video-tools/install", peer="192.168.1.5")
        self.assertEqual((far.status, far.body["error"]), (403, "not_local"))
        for method, path in self.routes:
            self.assertEqual((await self.ask(method, path, manager=False)).status, 403, path)
        self.runtime.services = None
        for method, path in self.routes:
            reply = await self.ask(method, path)
            self.assertEqual((reply.status, reply.body["error"]), (503, "forge_starting"), path)
        await asyncio.sleep(0)
