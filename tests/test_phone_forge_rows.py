"""MediaForge's queue as the window's bands for the desktop app (app/services/phone/forge_rows.py): the real
QueueBands and Row models over a fake runtime; Explorer and the file check are faked."""

from __future__ import annotations

import json
import unittest
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest import mock

from app.forge.core.list_row import Row
from app.forge.core.queue import ItemStatus
from app.forge.core.queue_bands import QueueBands
from app.forge.models.media import MediaKind
from app.forge.models.settings import ForgeSettings
from app.models import PairedPhone
from app.services.phone.forge_rows import PhoneForgeRows
from app.services.phone.server import Reply, Request

NOW = datetime(2026, 11, 30, 12, 0, tzinfo=UTC)
BAND = Row(key=-1, kind="band", title="Dune (2021)", state="needs", state_text="Not sure which film",
           ask="Is this Dune (2021)?", ask_bold=(8, 19), actions=(("choose", "No, pick the right film…"), ("accept", "Yes, forge it")))
LINE = Row(key=7, kind="item", title="Dune (2021).mkv", band=-1, new=True)


def phone(manager: bool = True) -> PairedPhone:
    return PairedPhone(id="d1", name="PC", token_hash="0" * 64, profile_id=1, paired_at=NOW, manager=manager)


class FakeBands:
    def __init__(self) -> None:
        self.shows: list[str] = []

    async def rows(self, show: str = "all") -> QueueBands:
        self.shows.append(show)
        return QueueBands(
            rows=(BAND, LINE), counts={"all": 1, "needs": 1, "ready": 0}, kinds={"series": 0, "movies": 1},
            bands={-1: (7,)}, keeps={}, guesses={-1: 438631}, keys={7: "k7"}, empty_title="", empty_hint="",
        )


def item(item_id: int, *, watched: bool, status: ItemStatus) -> Any:
    return SimpleNamespace(id=item_id, watched=Path("D:/dl") if watched else None, status=status,
                           path=Path(f"D:/dl/{item_id}.mkv"), media=SimpleNamespace(kind=MediaKind.MOVIE))


class RowsTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.bands = FakeBands()
        items = {7: item(7, watched=False, status=ItemStatus.READY),
                 8: item(8, watched=True, status=ItemStatus.NEEDS_CHOICE)}
        queue = SimpleNamespace(pending=lambda: list(items.values()), get=items.get)
        self.settings = SimpleNamespace(current=ForgeSettings(), changes=[])

        async def update(**changes: Any) -> ForgeSettings:
            self.settings.changes.append(changes)
            updated: ForgeSettings = self.settings.current.model_copy(update=changes)
            self.settings.current = updated
            return updated

        self.settings.update = update
        self.wanting: list[Any] = []

        async def files() -> list[Any]:
            return list(self.wanting)

        self.runtime = SimpleNamespace(
            services=SimpleNamespace(
                queue_bands=self.bands, queue=queue, settings=self.settings,
                hand_queue=SimpleNamespace(files=files),
            )
        )
        self.routes = PhoneForgeRows(self.runtime, windows=lambda: True).routes()  # type: ignore[arg-type]

    async def ask(self, method: str, path: str, query: dict[str, str] | None = None, *,
                  manager: bool = True, peer: str = "127.0.0.1") -> Reply:
        reply = await self.routes[(method, path)](Request(method, path, query or {}, {}, phone(manager), peer_address=peer))
        json.dumps(reply.body)
        return reply

    async def test_the_windows_bands(self) -> None:
        body = (await self.ask("GET", "/v1/forge/rows", {"show": "needs"})).body
        band, line = body["rows"]
        self.assertEqual((band["kind"], band["ask"], band["ask_bold"], band["files"], band["guess"]),
                         ("band", "Is this Dune (2021)?", [8, 19], [7], 438631))
        self.assertEqual(band["actions"], [["choose", "No, pick the right film…"], ["accept", "Yes, forge it"]])
        self.assertNotIn("files", line)
        self.assertEqual((band["media_kind"], band["watched"]), ("movie", False))  # 2026-12-01
        self.assertEqual(body["keys"], {"7": "k7"})
        self.assertFalse(band["wants_trailers"])
        self.wanting = [SimpleNamespace(id=7, wants_trailers=True)]
        again = (await self.ask("GET", "/v1/forge/rows", {"show": "needs"})).body
        self.assertTrue(again["rows"][0]["wants_trailers"])
        self.bands.shows.pop()
        # The Forge button: everything not done but downloads waiting for the owner.
        self.assertEqual(body["forge_label"], "⚒ Forge 1 file")
        self.assertEqual(self.bands.shows, ["needs"])
        self.assertEqual((await self.ask("GET", "/v1/forge/rows", {"show": "done"})).status, 400)

    async def test_the_pages_own_choices(self) -> None:
        body = (await self.ask("GET", "/v1/forge/page-choices")).body
        self.assertEqual(body, {"presets_manual": False, "scan_subfolders": True})
        handler = self.routes[("PATCH", "/v1/forge/page-choices")]
        changed = await handler(Request("PATCH", "/v1/forge/page-choices", {}, {"presets_manual": True}, phone()))
        self.assertEqual(changed.body["presets_manual"], True)
        for bad in ({}, {"presets_manual": 1}, {"theme": True}):
            reply = await handler(Request("PATCH", "/v1/forge/page-choices", {}, bad, phone()))
            self.assertEqual(reply.status, 400, bad)
        self.assertEqual(self.settings.changes, [{"presets_manual": True}])

    async def test_before_forge_runs_and_managers_only(self) -> None:
        self.assertEqual((await self.ask("GET", "/v1/forge/rows", manager=False)).status, 403)
        self.runtime.services = None
        reply = await self.ask("GET", "/v1/forge/rows")
        self.assertEqual((reply.status, reply.body["error"]), (503, "forge_starting"))

    async def test_show_file_on_this_pc_only(self) -> None:
        with mock.patch("app.forge.ui.file_browser.open_explorer") as opened, \
                mock.patch("app.forge.core.fsops.exists", return_value=True):
            reply = await self.ask("POST", "/v1/forge/rows/{id}/show-file", {"id": "-1"})
            self.assertEqual(reply.status, 204)
            opened.assert_called_once_with(Path("D:/dl/7.mkv"), select=True)
            far = await self.ask("POST", "/v1/forge/rows/{id}/show-file", {"id": "-1"}, peer="192.168.1.5")
            self.assertEqual((far.status, far.body["error"]), (403, "not_local"))
            gone = await self.ask("POST", "/v1/forge/rows/{id}/show-file", {"id": "-9"})
            self.assertEqual(gone.status, 404)
            self.assertEqual(opened.call_count, 1)
