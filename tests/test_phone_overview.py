"""Settings → Overview for the desktop app (app/services/phone/overview.py): the window's own cards over fakes;
nothing reaches Plex, a torrent program or the Startup folder."""

from __future__ import annotations

import json
import unittest
from datetime import UTC, datetime
from typing import Any

from app.models import DownloadMode, PairedPhone, Settings
from app.models.plex import PlexStatus
from app.services.phone.overview import PhoneOverview
from app.services.phone.server import Reply, Request
from app.services.plex import PlexError
from app.services.settings import SettingsService
from app.services.settings_registry import PAGE_SORTING, PAGE_TORRENT, PAGE_WINDOWS

NOW = datetime(2026, 11, 30, 12, 0, tzinfo=UTC)


class Store:
    async def save(self, settings: Settings) -> None:
        pass


class FakePlex:
    async def status(self) -> PlexStatus:
        raise PlexError("not read")


class FakeForge:
    reason = ""
    services: Any = None


class FakeStartup:
    def is_enabled(self) -> bool:
        return False


def phone() -> PairedPhone:
    return PairedPhone(id="d1", name="PC", token_hash="0" * 64, profile_id=1, paired_at=NOW, manager=False)


class OverviewTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.settings = SettingsService(Store(), Settings(download_mode=DownloadMode.APP))  # type: ignore[arg-type]
        self.windows = True

        async def torrent() -> dict[str, Any]:
            return {"status": "ready", "program": "qBittorrent"}

        self.routes = PhoneOverview(
            self.settings,
            version=lambda: "3.30.0",
            torrent=torrent,
            plex=FakePlex(),
            folders=None,
            forge=FakeForge(),  # type: ignore[arg-type]
            startup=FakeStartup(),
            windows=lambda: self.windows,
        ).routes()

    async def cards(self) -> list[dict[str, Any]]:
        reply: Reply = await self.routes[("GET", "/v1/settings/overview")](
            Request("GET", "/v1/settings/overview", {}, {}, phone())
        )
        json.dumps(reply.body)
        cards: list[dict[str, Any]] = reply.body["cards"]
        return cards

    async def test_the_windows_ten_cards_in_its_order(self) -> None:
        cards = await self.cards()
        self.assertEqual(len(cards), 10)
        self.assertEqual((cards[0]["page"], cards[-1]["page"]), (PAGE_TORRENT, PAGE_WINDOWS))
        by_page = {card["page"]: card for card in cards}
        self.assertEqual((by_page[PAGE_TORRENT]["line"], by_page[PAGE_TORRENT]["tone"]),
                         ("qBittorrent on this PC, ready", "ok"))
        self.assertEqual(by_page["Automatic"]["line"], "Off for new shows and films")
        self.assertEqual(by_page["Plex & library"]["line"], "No library yet: connect Plex or count your folders")
        self.assertEqual(by_page["Updates & backup"]["line"], "Version 3.30.0 · updates by themselves")
        self.assertEqual(by_page[PAGE_WINDOWS]["line"], "In the tray · doesn't start with Windows")
        self.assertEqual(by_page[PAGE_SORTING]["line"], "Getting MediaForge ready…")  # not running yet
        self.assertEqual(by_page[PAGE_TORRENT]["title"], "Torrent program")

    async def test_away_from_windows_no_windows_card(self) -> None:
        self.windows = False
        pages = [card["page"] for card in await self.cards()]
        self.assertNotIn(PAGE_WINDOWS, pages)
        self.assertEqual(len(pages), 9)

    async def test_a_change_shows_at_once(self) -> None:
        await self.settings.update(auto_download_new_shows=True)
        by_page = {card["page"]: card for card in await self.cards()}
        self.assertTrue(by_page["Automatic"]["line"].startswith("On for new shows"))
