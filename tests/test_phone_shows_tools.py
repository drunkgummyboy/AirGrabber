"""My shows' tools in the app (app/services/phone/shows_tools.py): check now, the gaps and their
download, importing (lines, a Sonarr's series, an airdates.tv export), over fakes."""

from __future__ import annotations

import asyncio
import unittest
from collections.abc import Callable, Sequence
from datetime import UTC, date, datetime
from typing import Any, cast

from app.models import (
    AirdatesPreview,
    CalendarEntry,
    Episode,
    ImportMatch,
    ImportResult,
    PairedPhone,
    Show,
)
from app.services.phone.server import Reply, Request
from app.services.phone.shows_tools import PhoneShowsTools
from app.services.profiles import ProfileService
from app.services.sonarr import SonarrError

NOW = datetime(2026, 11, 30, 9, 0, tzinfo=UTC)
ARK = Show(id=7, name="The Ark")
BLUEY = Show(id=8, name="Bluey")


def gap(show: Show, season: int, number: int, *, on_its_way: bool = False) -> CalendarEntry:
    episode = Episode(id=show.id * 100 + number, show_id=show.id, season=season, number=number,
                      air_date=date(2026, 1, number))
    return CalendarEntry(show=show, episode=episode, is_tracked=True, is_downloaded=on_its_way)


def phone(manager: bool = True) -> PairedPhone:
    return PairedPhone(id="dev1", name="Tablet", token_hash="h", profile_id=1, paired_at=NOW,
                       manager=manager)


class FakeLibrary:
    def __init__(self) -> None:
        self.has_library = True
        self.gap_list = [gap(ARK, 1, 3), gap(ARK, 1, 5, on_its_way=True), gap(BLUEY, 2, 1)]
        self.synced = 0
        self.gate = asyncio.Event()
        self.gate.set()
        self.imported: list[Any] = []

    async def gaps(self, *, profile_id: int) -> list[CalendarEntry]:
        return list(self.gap_list)

    async def sync(self) -> None:
        self.synced += 1

    async def import_shows(self, entries: Sequence[str],
                           progress: Callable[[int, int], None] | None = None, *,
                           profile_id: int,
                           auto_download: bool | None = None) -> ImportResult:
        self.imported.append((list(entries), profile_id))
        await self.gate.wait()
        if progress is not None:
            progress(len(entries), len(entries))
        return ImportResult(added=("The Ark",), not_found=("Nothing",))


class FakeQueue:
    def __init__(self) -> None:
        self.batches: list[list[Any]] = []

    def add_batch(self, items: Any) -> tuple[Any, ...]:
        batch = list(items)
        self.batches.append(batch)
        return tuple(item.key for item in batch)


class FakeAuto:
    def __init__(self) -> None:
        self.runs = 0

    async def run_once(self) -> None:
        self.runs += 1


class FakeSonarr:
    async def import_lines(self, address: str, api_key: str) -> list[str]:
        if api_key != "right":
            raise SonarrError("Sonarr refused that API key.")
        return ["tvdb:81189 Breaking Bad"]


class FakeAirdates:
    async def find(self, export_text: str, progress: Callable[[int, int], None] | None = None, *,
                   profile_id: int) -> AirdatesPreview:
        return AirdatesPreview(matches=(ImportMatch(source_name="Bluey", show_id=8),), failed=1)


class FakeProfiles:
    def get(self, person: int) -> object:
        return object()


class ToolsCase(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.library = FakeLibrary()
        self.queue = FakeQueue()
        self.auto = FakeAuto()
        self.notices: list[tuple[str, dict[str, Any]]] = []
        self.tools = PhoneShowsTools(
            self.library, self.queue, self.auto, FakeSonarr(), FakeAirdates(),
            cast(ProfileService, FakeProfiles()),
            lambda kind, **values: self.notices.append((kind, values)),
            resolve=self.resolve,
        )
        self.addAsyncCleanup(self.tools.aclose)
        self.routes = self.tools.routes()

    async def resolve(self, host: str) -> list[str]:
        return {"nas.local": ["192.168.1.10"], "evil.example": ["203.0.113.9"],
                "both.example": ["192.168.1.10", "203.0.113.9"]}.get(host, [])

    async def ask(self, method: str, path: str, body: dict[str, Any] | None = None, *,
                  manager: bool = True) -> Reply:
        handler = self.routes[(method, path)]
        return await handler(Request(method, path, {}, body or {}, phone(manager)))

    async def settle(self) -> None:
        for _ in range(10):
            await asyncio.sleep(0)


class CheckNowTests(ToolsCase):
    async def test_sync_then_the_automatic_downloads(self) -> None:
        reply = await self.ask("POST", "/v1/check-now")
        self.assertEqual((reply.status, reply.body), (202, {"started": True}))
        await self.settle()
        self.assertEqual((self.library.synced, self.auto.runs), (1, 1))
        self.assertEqual(self.notices, [("check_done", {})])

    async def test_a_manager_only(self) -> None:
        self.assertEqual((await self.ask("POST", "/v1/check-now", manager=False)).status, 403)


class GapsTests(ToolsCase):
    async def test_per_show(self) -> None:
        body = (await self.ask("GET", "/v1/shows/gaps")).body
        self.assertEqual([one["name"] for one in body["shows"]], ["Bluey", "The Ark"])
        ark = body["shows"][1]
        self.assertEqual([(e["code"], e["on_its_way"]) for e in ark["episodes"]],
                         [("S01E03", False), ("S01E05", True)])
        self.assertEqual((ark["to_download"], body["to_download"]), (1, 2))

    async def test_download_never_grabbed_ones(self) -> None:
        reply = await self.ask("POST", "/v1/shows/gaps/download", {"show_id": 7})
        self.assertEqual(reply.body, {"queued": 1})
        (batch,) = self.queue.batches
        self.assertEqual([item.label for item in batch], ["The Ark S01E03"])
        reply = await self.ask("POST", "/v1/shows/gaps/download")
        self.assertEqual(reply.body["queued"], 2)  # every show, each its own batch
        self.assertEqual((await self.ask("POST", "/v1/shows/gaps/download", {"show_id": "7"})).status, 400)

    async def test_without_a_library(self) -> None:
        self.library.has_library = False
        self.assertEqual((await self.ask("GET", "/v1/shows/gaps")).status, 409)


class ImportTests(ToolsCase):
    async def test_lines_in_the_background(self) -> None:
        self.library.gate.clear()
        reply = await self.ask("POST", "/v1/shows/import", {"lines": ["The Ark", "Nothing"]})
        self.assertEqual((reply.status, reply.body["job"]["running"]), (202, True))
        busy = await self.ask("POST", "/v1/shows/import", {"lines": ["x"]})
        self.assertEqual(busy.status, 409)
        self.library.gate.set()
        await self.settle()
        job = (await self.ask("GET", "/v1/shows/import")).body["job"]
        self.assertEqual((job["running"], job["done"], job["total"]), (False, 2, 2))
        self.assertEqual(job["result"]["added"], ["The Ark"])
        self.assertEqual(self.notices, [("import_done", {"added": 1})])

    async def test_sonarr_lines(self) -> None:
        reply = await self.ask("POST", "/v1/shows/import/sonarr",
                               {"address": "http://192.168.1.10:8989", "api_key": "right"})
        self.assertEqual(reply.body, {"lines": ["tvdb:81189 Breaking Bad"]})
        reply = await self.ask("POST", "/v1/shows/import/sonarr",
                               {"address": "http://192.168.1.10:8989", "api_key": "wrong"})
        self.assertEqual((reply.status, reply.body["message"]), (409, "Sonarr refused that API key."))
        reply = await self.ask("POST", "/v1/shows/import/sonarr",
                               {"address": "http://10.0.0.1", "api_key": "right"}, manager=False)
        self.assertEqual(reply.status, 403)  # the server would ask that address

    async def test_sonarr_only_at_home(self) -> None:
        for address in ("http://nas.local:8989", "192.168.1.10:8989", "http://[fd00::5]:8989",
                        "127.0.0.1:8989"):
            with self.subTest(address=address):
                reply = await self.ask("POST", "/v1/shows/import/sonarr",
                                       {"address": address, "api_key": "right"})
                self.assertEqual(reply.status, 200)
        for address in ("http://evil.example", "8.8.8.8:8989", "http://both.example",
                        "http://unknown.example", "http://"):
            with self.subTest(address=address):
                reply = await self.ask("POST", "/v1/shows/import/sonarr",
                                       {"address": address, "api_key": "right"})
                self.assertEqual(reply.status, 400)

    async def test_airdates_matching(self) -> None:
        reply = await self.ask("POST", "/v1/shows/import/airdates", {"text": "1234,5678"})
        self.assertEqual(reply.status, 202)
        await self.settle()
        job = (await self.ask("GET", "/v1/shows/import")).body["job"]
        self.assertEqual((job["kind"], job["result"]["failed"]), ("airdates", 1))
        self.assertEqual(job["result"]["matches"][0]["show_id"], 8)

    async def test_bad_bodies(self) -> None:
        for path, body in (("/v1/shows/import", {}), ("/v1/shows/import", {"lines": []}),
                           ("/v1/shows/import", {"lines": [3]}),
                           ("/v1/shows/import/sonarr", {"address": ""}),
                           ("/v1/shows/import/airdates", {"text": " "})):
            with self.subTest(path=path, body=body):
                self.assertEqual((await self.ask("POST", path, body)).status, 400)


if __name__ == "__main__":
    unittest.main()
