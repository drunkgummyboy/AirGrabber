"""The check after an update on the wire (`/v1/windows/check…`, `GET /v1/windows`' `check`, hello's `self_check`,
app/services/phone/pc_settings.py) over a real SelfCheck with fake ports."""

from __future__ import annotations

import asyncio
import tempfile
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from app.services import self_check
from app.services.phone.pc_settings import PhoneWindows
from app.services.phone.server import Handler, Reply, Request
from app.services.self_check import QBITTORRENT, VLC, SelfCheck
from tests.forge.test_context_menu import FakeRegistry
from tests.test_phone_pc_settings import ELSEWHERE, HERE, phone
from tests.test_phone_service import ServiceCase
from tests.test_self_check import FakePorts


async def ask(
    routes: dict[tuple[str, str], Handler], method: str, path: str, item: str | None = None, *, peer: str = HERE,
    manager: bool = True,
) -> Reply:
    query = {} if item is None else {"id": item}
    return await routes[(method, path)](Request(method, path, query, {}, phone(manager=manager), peer_address=peer))


def forge() -> Any:
    presets = SimpleNamespace(list=lambda: asyncio.sleep(0, result=[]))
    return SimpleNamespace(services=SimpleNamespace(presets=presets, settings=SimpleNamespace(current=SimpleNamespace(context_menu_presets=[]))))


class CheckRoutes(ServiceCase):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.ports = FakePorts()
        self.on = True
        self.check = SelfCheck(Path(folder.name) / self_check.FILE, "4.3.0", self.ports, lambda: self.on, sleep=self._sleep)
        self.routes = PhoneWindows(
            self.settings, forge(), registry=FakeRegistry(), windows=lambda: True, check=self.check
        ).routes()
        self.bare = PhoneWindows(self.settings, forge(), registry=FakeRegistry(), windows=lambda: True).routes()

    @staticmethod
    async def _sleep(seconds: float) -> None:
        return None

    async def settle(self) -> None:
        await asyncio.gather(*self.check._tasks)

    async def test_the_windows_box_carries_the_check(self) -> None:
        self.ports.vlc = False
        await self.check.check()
        reply = await ask(self.routes, "GET", "/v1/windows")
        body = reply.body["check"]
        self.assertEqual(set(body), {"checked_at", "version", "running", "items", "repaired"})
        self.assertEqual(body["version"], "4.3.0")
        self.assertEqual(body["items"], [{"id": "vlc", "state": "missing", "asked_no": False}])

    async def test_without_the_check_or_where_it_does_not_apply_the_key_is_null(self) -> None:
        self.assertIsNone((await ask(self.bare, "GET", "/v1/windows")).body["check"])
        self.on = False
        self.assertIsNone((await ask(self.routes, "GET", "/v1/windows")).body["check"])

    async def test_check_now_starts_one(self) -> None:
        reply = await ask(self.routes, "POST", "/v1/windows/check")
        self.assertEqual((reply.status, reply.body), (202, {"started": True}))
        await self.settle()
        self.assertEqual(self.check.view()["version"], "4.3.0")  # type: ignore[index]

    async def test_check_now_while_one_goes_is_busy(self) -> None:
        self.check._running = True
        reply = await ask(self.routes, "POST", "/v1/windows/check")
        self.assertEqual((reply.status, reply.body["error"]), (409, "busy"))

    async def test_a_copy_that_does_not_check_says_so_in_one_sentence(self) -> None:
        self.on = False
        for method, path, item in (
            ("POST", "/v1/windows/check", None),
            ("POST", "/v1/windows/check/{id}/repair", VLC),
            ("DELETE", "/v1/windows/check/{id}", VLC),
        ):
            reply = await ask(self.routes, method, path, item)
            self.assertEqual((reply.status, reply.body["error"]), (409, "failed"), path)
            reply = await ask(self.bare, method, path, item)
            self.assertEqual((reply.status, reply.body["error"]), (409, "failed"), path)

    async def test_repair_starts_and_the_box_says_so(self) -> None:
        self.ports.vlc = False
        await self.check.check()
        reply = await ask(self.routes, "POST", "/v1/windows/check/{id}/repair", VLC)
        self.assertEqual((reply.status, reply.body), (202, {"started": True}))
        box = (await ask(self.routes, "GET", "/v1/windows")).body["check"]
        self.assertEqual(box["items"][0]["state"], "repairing")
        await self.settle()
        self.assertEqual(self.check.view()["items"][0]["state"], "ok")  # type: ignore[index]

    async def test_repair_of_what_is_not_missing_or_not_known_is_gone(self) -> None:
        await self.check.check()
        for item in (VLC, QBITTORRENT, "winget", ""):
            reply = await ask(self.routes, "POST", "/v1/windows/check/{id}/repair", item)
            self.assertEqual((reply.status, reply.body["error"]), (404, "no_longer_there"), item)

    async def test_repair_while_another_goes_is_busy(self) -> None:
        self.ports.vlc = False
        self.ports.gate = asyncio.Event()
        await self.check.check()
        await ask(self.routes, "POST", "/v1/windows/check/{id}/repair", VLC)
        reply = await ask(self.routes, "POST", "/v1/windows/check/{id}/repair", VLC)
        self.assertEqual((reply.status, reply.body["error"]), (409, "busy"))
        self.ports.gate.set()
        await self.settle()

    async def test_dont_ask_again_is_a_no(self) -> None:
        self.ports.vlc = False
        await self.check.check()
        reply = await ask(self.routes, "DELETE", "/v1/windows/check/{id}", VLC)
        self.assertEqual(reply.status, 204)
        self.assertTrue(self.check.view()["items"][0]["asked_no"])  # type: ignore[index]

    async def test_dont_ask_for_what_is_not_missing_is_gone(self) -> None:
        await self.check.check()
        reply = await ask(self.routes, "DELETE", "/v1/windows/check/{id}", VLC)
        self.assertEqual((reply.status, reply.body["error"]), (404, "no_longer_there"))

    async def test_only_this_pc_and_only_a_manager(self) -> None:
        self.ports.vlc = False
        await self.check.check()
        for method, path, item in (
            ("POST", "/v1/windows/check", None),
            ("POST", "/v1/windows/check/{id}/repair", VLC),
            ("DELETE", "/v1/windows/check/{id}", VLC),
        ):
            far = await ask(self.routes, method, path, item, peer=ELSEWHERE)
            self.assertEqual((far.status, far.body["error"]), (403, "not_local"), path)
            viewer = await ask(self.routes, method, path, item, manager=False)
            self.assertEqual((viewer.status, viewer.body["error"]), (403, "not_manager"), path)
        self.assertEqual(self.ports.calls.count("install_vlc"), 0)  # nothing was started by a refused call
        self.assertFalse(self.check.view()["items"][0]["asked_no"])  # type: ignore[index]

    async def test_not_away_from_windows(self) -> None:
        routes = PhoneWindows(
            self.settings, forge(), registry=FakeRegistry(), windows=lambda: False, check=self.check
        ).routes()
        reply = await ask(routes, "POST", "/v1/windows/check")
        self.assertEqual((reply.status, reply.body["error"]), (409, "failed"))

