"""The Library page's "Check now" (app/services/phone/library_check.py; contract
docs/companion/2026-12-28-library-check-contract.md): `POST /v1/library/check`, `checking` on the page, the page event
when a check starts or ends, and a check when a file turns out to be gone. Fakes for Plex and the folder library; the
checks themselves are never run."""

from __future__ import annotations

import asyncio
import logging
import unittest
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any

from app.models import PairedPhone
from app.services.phone.library_check import QUIET_S, LibraryCheck
from app.services.phone.library_page import PhoneLibraryPage
from app.services.phone.server import Reply, Request
from tests.test_phone_library_page import FakeLibrary

NOW = datetime(2026, 12, 28, 12, 0, tzinfo=UTC)


class FakePlex:
    def __init__(self) -> None:
        self.connected = True
        self.checking = False
        self.checks = 0
        self.release = asyncio.Event()
        self.listeners: list[Any] = []
        self.fail = False

    def subscribe(self, listener: Any) -> Any:
        self.listeners.append(listener)
        return lambda: self.listeners.remove(listener)

    async def check(self, *, again: bool = False) -> None:
        self.checks += 1
        self.checking = True
        self.tell()
        try:
            await self.release.wait()
            if self.fail:
                raise RuntimeError("Plex at http://192.168.1.2:32400 down")
        finally:
            self.checking = False
            self.tell()

    def tell(self) -> None:
        for listener in list(self.listeners):
            listener()


class FakeFolders:
    def __init__(self) -> None:
        self.on = True
        self.checking = False
        self.soon: list[float] = []
        self.listeners: list[Any] = []

    @property
    def status(self) -> Any:
        return SimpleNamespace(on=self.on, checking=self.checking)

    def subscribe(self, listener: Any) -> Any:
        self.listeners.append(listener)
        return lambda: self.listeners.remove(listener)

    def check_soon(self, delay_s: float = 0) -> None:
        self.soon.append(delay_s)

    def start(self) -> None:
        self.checking = True
        self.tell()

    def end(self) -> None:
        self.checking = False
        self.tell()

    def tell(self) -> None:
        for listener in list(self.listeners):
            listener()


class CheckCase(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.plex = FakePlex()
        self.folders = FakeFolders()
        self.now = 1000.0
        self.posted = 0
        self.check = LibraryCheck(
            self.plex,
            self.folders,
            lambda: self.post(),
            clock=lambda: self.now,
        )
        self.addAsyncCleanup(self.check.aclose)

    def post(self) -> None:
        self.posted += 1

    async def ask(self, shelf: object = "all") -> Reply:
        body = {} if shelf is None else {"shelf": shelf}
        request = Request(
            "POST", "/v1/library/check", {}, body,
            PairedPhone(id="d1", name="PC", token_hash="0" * 64, profile_id=1, paired_at=NOW),
        )
        return await self.check.routes()[("POST", "/v1/library/check")](request)

    async def settle(self) -> None:
        for _ in range(5):
            await asyncio.sleep(0)


class AskingTests(CheckCase):
    async def test_downloaded_asks_the_folders_to_check_at_once_and_not_plex(self) -> None:
        reply = await self.ask("downloaded")
        self.assertEqual((reply.status, reply.body), (202, {"started": True}))
        self.assertEqual(self.folders.soon, [0])
        await self.settle()
        self.assertEqual(self.plex.checks, 0)

    async def test_plex_asks_plex_and_not_the_folders(self) -> None:
        reply = await self.ask("plex")
        self.assertEqual((reply.status, reply.body), (202, {"started": True}))
        await self.settle()
        self.assertEqual((self.plex.checks, self.folders.soon), (1, []))
        self.plex.release.set()

    async def test_all_asks_both(self) -> None:
        reply = await self.ask("all")
        self.assertEqual(reply.body, {"started": True})
        await self.settle()
        self.assertEqual((self.plex.checks, self.folders.soon), (1, [0]))
        self.plex.release.set()

    async def test_no_shelf_means_all(self) -> None:
        await self.ask(None)
        await self.settle()
        self.assertEqual((self.plex.checks, self.folders.soon), (1, [0]))
        self.plex.release.set()

    async def test_a_shelf_that_isnt_one_is_a_bad_request(self) -> None:
        for shelf in ("music", 3, ["plex"]):
            self.assertEqual((await self.ask(shelf)).status, 400)
        self.assertEqual((self.plex.checks, self.folders.soon), (0, []))

    async def test_a_source_that_isnt_there_has_nothing_to_check(self) -> None:
        self.folders.on = False
        reply = await self.ask("downloaded")
        self.assertEqual((reply.status, reply.body["error"]), (409, "no_library"))
        self.plex.connected = False
        reply = await self.ask("all")
        self.assertEqual((reply.status, reply.body["error"]), (409, "no_library"))
        self.assertEqual((self.plex.checks, self.folders.soon), (0, []))

    async def test_all_with_only_one_source_checks_that_one(self) -> None:
        self.plex.connected = False
        reply = await self.ask("all")
        self.assertEqual((reply.status, reply.body), (202, {"started": True}))
        self.assertEqual(self.folders.soon, [0])

    async def test_a_check_that_is_running_is_not_started_again(self) -> None:
        self.folders.checking = True
        self.plex.checking = True
        reply = await self.ask("all")
        self.assertEqual((reply.status, reply.body), (202, {"started": False}))
        await self.settle()
        self.assertEqual((self.plex.checks, self.folders.soon), (0, []))

    async def test_a_check_that_ended_a_moment_ago_is_not_started_again(self) -> None:
        self.folders.start()
        self.folders.end()
        reply = await self.ask("downloaded")
        self.assertEqual(reply.body, {"started": False})
        self.now += QUIET_S - 0.1
        self.assertEqual((await self.ask("downloaded")).body, {"started": False})
        self.now += 0.2
        self.assertEqual((await self.ask("downloaded")).body, {"started": True})
        self.assertEqual(self.folders.soon, [0])

    async def test_one_source_running_still_starts_the_other(self) -> None:
        self.folders.checking = True
        reply = await self.ask("all")
        self.assertEqual(reply.body, {"started": True})
        await self.settle()
        self.assertEqual((self.plex.checks, self.folders.soon), (1, []))
        self.plex.release.set()

    async def test_a_plex_check_that_fails_is_not_an_error_of_the_request(self) -> None:
        self.plex.fail = True
        reply = await self.ask("plex")
        self.assertEqual(reply.status, 202)
        await self.settle()
        with self.assertLogs("app.services.phone.library_check", logging.INFO) as logged:
            self.plex.release.set()
            await self.settle()
        text = "\n".join(logged.output)
        self.assertNotIn("192.168", text)
        self.assertNotIn("down", text)


class CheckingTests(CheckCase):
    async def test_checking_follows_the_shelf_asked(self) -> None:
        self.assertEqual([self.check.checking(s) for s in ("plex", "downloaded", "all")], [False] * 3)
        self.folders.checking = True
        self.assertEqual([self.check.checking(s) for s in ("plex", "downloaded", "all")], [False, True, True])
        self.folders.checking = False
        self.plex.checking = True
        self.assertEqual([self.check.checking(s) for s in ("plex", "downloaded", "all")], [True, False, True])

    async def test_a_source_that_is_off_never_counts_as_checking(self) -> None:
        self.folders.on = False
        self.folders.checking = True
        self.assertFalse(self.check.checking("all"))
        self.assertFalse(self.check.checking(None))

    async def test_the_page_hears_when_a_check_starts_and_ends(self) -> None:
        self.folders.start()
        self.assertEqual(self.posted, 1)
        self.folders.tell()  # nothing changed
        self.assertEqual(self.posted, 1)
        self.folders.end()
        self.assertEqual(self.posted, 2)
        self.plex.checking = True
        self.plex.tell()
        self.plex.checking = False
        self.plex.tell()
        self.assertEqual(self.posted, 4)

    async def test_the_page_answers_checking_for_its_shelf(self) -> None:
        library = FakeLibrary()
        profiles: Any = type("P", (), {"get": staticmethod(lambda id: object())})()
        page = PhoneLibraryPage(library, profiles, check=self.check)  # type: ignore[arg-type]
        self.folders.checking = True
        body = await _page(page, "downloaded")
        self.assertTrue(body["checking"])
        self.assertFalse((await _page(page, "plex"))["checking"])
        self.assertFalse((await _page(page, None))["checking"])  # the main shelf is Plex's
        self.folders.checking = False
        self.assertFalse((await _page(page, "downloaded"))["checking"])


async def _page(page: PhoneLibraryPage, shelf: str | None) -> dict[str, Any]:
    query = {} if shelf is None else {"shelf": shelf}
    phone = PairedPhone(id="d1", name="PC", token_hash="0" * 64, profile_id=1, paired_at=NOW)
    reply = await page.routes()[("GET", "/v1/library-page")](Request("GET", "/v1/library-page", query, {}, phone))
    assert isinstance(reply, Reply) and reply.status == 200, reply
    return reply.body


class AFileThatIsGoneTests(CheckCase):
    async def test_a_gone_file_makes_the_folders_check(self) -> None:
        self.check.file_gone()
        self.assertEqual(self.folders.soon, [0])
        self.assertEqual(self.plex.checks, 0)

    async def test_it_is_asked_once_in_a_while(self) -> None:
        self.check.file_gone()
        self.check.file_gone()
        self.assertEqual(self.folders.soon, [0])  # the second came at once: one request
        self.folders.start()
        self.folders.end()
        self.check.file_gone()
        self.assertEqual(self.folders.soon, [0])  # just ended
        self.now += QUIET_S + 1
        self.check.file_gone()
        self.assertEqual(self.folders.soon, [0, 0])

    async def test_with_the_folders_off_nothing_happens(self) -> None:
        self.folders.on = False
        self.check.file_gone()
        self.assertEqual(self.folders.soon, [])
