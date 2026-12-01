"""Settings in the app, page 3: the folders (`/v1/folders…`, app/services/phone/folder_setup.py),
with the real settings store, a fake folder library and fake folder checks; and browsing a real
temporary folder."""

from __future__ import annotations

import logging
import tempfile
import time
import unittest
from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from app.database import Database
from app.models import PairedPhone
from app.models.folder_library import FolderLibraryStatus
from app.services.phone import folder_setup
from app.services.phone.folder_setup import PhoneFolders, SwitchOutcome
from app.services.phone.server import Reply, Request
from app.services.settings import SettingsService

NOW = datetime(2026, 11, 29, 13, 0, tzinfo=UTC)
SERIES = "/volume1/video/Series"
FILMS = "/volume1/video/Films"
OTHER = "/volume1/video/More series"


def phone(manager: bool) -> PairedPhone:
    return PairedPhone(
        id="dev1", name="Tablet", token_hash="h", profile_id=1, paired_at=NOW, manager=manager
    )


class FakeFolders:
    def __init__(self, settings: SettingsService) -> None:
        self.settings = settings
        self.outcome: SwitchOutcome = "on"
        self.calls: list[Any] = []
        self.status = FolderLibraryStatus()

    async def switch_on(self, films: Sequence[str], series: Sequence[str]) -> SwitchOutcome:
        self.calls.append(("on", tuple(films), tuple(series)))
        if self.outcome == "on":  # the service saves the lists once read
            await self.settings.update(
                film_folders=tuple(films), series_folders=tuple(series), folder_library_on=True
            )
        return self.outcome

    async def switch_off(self) -> None:
        self.calls.append(("off",))
        await self.settings.update(folder_library_on=False)

    def check_soon(self, delay_s: float = 0) -> None:
        self.calls.append(("check", delay_s))


class FoldersCase(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.tmp = Path(folder.name)
        self.db = await Database.open(self.tmp / "library.db")
        self.addAsyncCleanup(self.db.close)
        self.settings = await SettingsService.load(self.db.settings)
        self.folders = FakeFolders(self.settings)
        self.there = {SERIES, FILMS, OTHER}
        self.asked: list[str] = []
        self.routes = PhoneFolders(
            self.settings, self.folders, is_folder=self.is_folder
        ).routes()

    def is_folder(self, path: str) -> bool:
        self.asked.append(path)
        return path in self.there

    async def ask(
        self,
        method: str,
        path: str,
        body: dict[str, Any] | None = None,
        *,
        manager: bool = True,
        query: dict[str, str] | None = None,
    ) -> Reply:
        handler = self.routes[(method, path)]
        return await handler(Request(method, path, query or {}, body or {}, phone(manager)))

    async def set_list(self, kind: str, folders: list[Any]) -> Reply:
        return await self.ask(
            "PUT", "/v1/folders/{kind}", {"folders": folders}, query={"kind": kind}
        )


class ReadTests(FoldersCase):
    async def test_the_page(self) -> None:
        await self.settings.update(
            series_folders=(SERIES,), film_folders=(FILMS,), subtitles_folder="/downloads"
        )
        self.folders.status = FolderLibraryStatus(
            on=True, films=412, shows=38, episodes=1906, unrecognised=("a", "b"),
            unreachable=(FILMS,), checked_at=NOW,
        )
        reply = await self.ask("GET", "/v1/folders", manager=False)
        self.assertEqual(reply.status, 200)
        body = reply.body
        self.assertEqual(body["series"], [SERIES])
        self.assertEqual(body["films"], [FILMS])
        self.assertIs(body["counting"], False)
        self.assertEqual(body["finished"], "/downloads")
        status = body["status"]
        self.assertEqual((status["films"], status["shows"], status["episodes"]), (412, 38, 1906))
        self.assertEqual(status["unrecognised"], 2)  # a count: the paths stay on the server
        self.assertEqual(status["unreachable"], [FILMS])
        self.assertEqual(datetime.fromisoformat(status["checked_at"]), NOW)


class ListTests(FoldersCase):
    async def test_not_counting_the_list_is_stored_as_it_is(self) -> None:
        reply = await self.set_list("series", [SERIES, f" {OTHER} ", SERIES])
        self.assertEqual(reply.status, 200)
        self.assertEqual(self.settings.current.series_folders, (SERIES, OTHER))
        self.assertEqual(reply.body["series"], [SERIES, OTHER])
        self.assertEqual(self.folders.calls, [])

    async def test_only_new_folders_are_asked_about(self) -> None:
        await self.settings.update(series_folders=(SERIES,))
        self.there.discard(SERIES)  # a share asleep: it was there when it was added
        reply = await self.set_list("series", [SERIES, OTHER])
        self.assertEqual(reply.status, 200)
        self.assertEqual(self.asked, [OTHER])

    async def test_a_folder_that_isnt_there(self) -> None:
        reply = await self.set_list("films", ["/nowhere"])
        self.assertEqual(reply.status, 400)
        self.assertIn("can't find that folder", reply.body["message"])
        self.assertEqual(self.settings.current.film_folders, ())

    async def test_a_folder_that_doesnt_answer_in_time(self) -> None:
        self.patch_timeout(0.05)
        def slowly(_path: str) -> bool:
            time.sleep(1)
            return True

        slow = PhoneFolders(self.settings, self.folders, is_folder=slowly)
        handler = slow.routes()[("PUT", "/v1/folders/{kind}")]
        reply = await handler(
            Request(
                "PUT", "/v1/folders/{kind}", {"kind": "films"}, {"folders": [FILMS]}, phone(True)
            )
        )
        self.assertEqual(reply.status, 504)
        self.assertEqual(reply.body["error"], "folder_timeout")

    def patch_timeout(self, seconds: float) -> None:
        old = folder_setup.ADD_TIMEOUT_S
        folder_setup.ADD_TIMEOUT_S = seconds
        self.addCleanup(setattr, folder_setup, "ADD_TIMEOUT_S", old)

    async def test_counting_the_lists_are_read_first(self) -> None:
        await self.settings.update(
            series_folders=(SERIES,), film_folders=(FILMS,), folder_library_on=True
        )
        reply = await self.set_list("series", [SERIES, OTHER])
        self.assertEqual(reply.status, 200)
        self.assertEqual(self.folders.calls, [("on", (FILMS,), (SERIES, OTHER))])
        self.assertEqual(self.settings.current.series_folders, (SERIES, OTHER))

    async def test_counting_none_read_stores_nothing(self) -> None:
        await self.settings.update(
            series_folders=(SERIES,), film_folders=(FILMS,), folder_library_on=True
        )
        outcomes: tuple[SwitchOutcome, ...] = ("unreachable", "slow")
        for outcome in outcomes:
            with self.subTest(outcome=outcome):
                self.folders.outcome = outcome
                reply = await self.set_list("series", [OTHER])
                self.assertEqual(reply.status, 409)
                self.assertEqual(reply.body["error"], "folders_unreachable")
                self.assertEqual(self.settings.current.series_folders, (SERIES,))

    async def test_counting_the_last_folder_stays(self) -> None:
        await self.settings.update(series_folders=(SERIES,), folder_library_on=True)
        reply = await self.set_list("series", [])
        self.assertEqual(reply.status, 400)
        self.assertIn("switch counting off", reply.body["message"])
        self.assertEqual(self.settings.current.series_folders, (SERIES,))

    async def test_bad_bodies(self) -> None:
        for body in ({}, {"folders": "x"}, {"folders": [3]}, {"folders": [" "]}):
            with self.subTest(body=body):
                reply = await self.ask(
                    "PUT", "/v1/folders/{kind}", body, query={"kind": "series"}
                )
                self.assertEqual(reply.status, 400)
        reply = await self.set_list("music", [SERIES])
        self.assertEqual(reply.status, 404)


class CountingTests(FoldersCase):
    async def test_on_reads_the_lists(self) -> None:
        await self.settings.update(series_folders=(SERIES,))
        reply = await self.ask("PUT", "/v1/folders/counting", {"on": True})
        self.assertEqual(reply.status, 200)
        self.assertIs(reply.body["counting"], True)
        self.assertEqual(self.folders.calls, [("on", (), (SERIES,))])

    async def test_on_without_folders(self) -> None:
        reply = await self.ask("PUT", "/v1/folders/counting", {"on": True})
        self.assertEqual(reply.status, 400)
        self.assertEqual(self.folders.calls, [])

    async def test_on_none_reached(self) -> None:
        await self.settings.update(series_folders=(SERIES,))
        self.folders.outcome = "unreachable"
        reply = await self.ask("PUT", "/v1/folders/counting", {"on": True})
        self.assertEqual(reply.status, 409)
        self.assertIn("nothing was switched on", reply.body["message"])

    async def test_off(self) -> None:
        await self.settings.update(series_folders=(SERIES,), folder_library_on=True)
        reply = await self.ask("PUT", "/v1/folders/counting", {"on": False})
        self.assertIs(reply.body["counting"], False)
        self.assertEqual(self.folders.calls, [("off",)])
        self.assertEqual(self.settings.current.series_folders, (SERIES,))  # the folders stay

    async def test_check_now(self) -> None:
        reply = await self.ask("POST", "/v1/folders/check")
        self.assertEqual(reply.status, 409)
        await self.settings.update(series_folders=(SERIES,), folder_library_on=True)
        reply = await self.ask("POST", "/v1/folders/check")
        self.assertEqual(reply.status, 200)
        self.assertEqual(self.folders.calls, [("check", 0)])


class FinishedTests(FoldersCase):
    async def test_set_and_clear(self) -> None:
        reply = await self.ask("PUT", "/v1/folders/finished", {"folder": SERIES})
        self.assertEqual(reply.body["finished"], SERIES)
        reply = await self.ask("PUT", "/v1/folders/finished", {"folder": ""})
        self.assertEqual(self.settings.current.subtitles_folder, "")

    async def test_one_that_isnt_there(self) -> None:
        reply = await self.ask("PUT", "/v1/folders/finished", {"folder": "/nowhere"})
        self.assertEqual(reply.status, 400)


class ManagerTests(FoldersCase):
    async def test_changes_and_browsing_are_for_a_manager(self) -> None:
        for method, path in (
            ("PUT", "/v1/folders/{kind}"),
            ("PUT", "/v1/folders/counting"),
            ("PUT", "/v1/folders/finished"),
            ("POST", "/v1/folders/check"),
            ("GET", "/v1/folders/browse"),
        ):
            with self.subTest(path=path):
                reply = await self.ask(
                    method, path, {"folders": [SERIES], "on": True, "folder": SERIES},
                    manager=False, query={"kind": "series"},
                )
                self.assertEqual(reply.status, 403)
        self.assertEqual(self.settings.current.series_folders, ())
        self.assertEqual(self.folders.calls, [])

    async def test_logs_never_name_a_folder(self) -> None:
        with self.assertLogs("app.services.phone.folder_setup", logging.INFO) as logs:
            await self.set_list("series", [SERIES])
            await self.ask("GET", "/v1/folders/browse", query={"path": str(self.tmp)})
        text = "\n".join(logs.output)
        self.assertNotIn("volume1", text)
        self.assertNotIn(str(self.tmp), text)


class FakeDestinations:
    def __init__(self) -> None:
        self.folders = {"series": SERIES, "film": ""}
        self.refuse = ""

    def folder(self, kind: str) -> str:
        return self.folders[kind]

    async def store(self, folders: dict[str, str]) -> bool:
        from app.forge.destinations import DestinationRefused

        if self.refuse:
            raise DestinationRefused(self.refuse)
        self.folders.update(folders)
        return True


class SortedTests(FoldersCase):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        self.destinations: FakeDestinations | None = FakeDestinations()
        self.routes = PhoneFolders(
            self.settings, self.folders, is_folder=self.is_folder,
            destinations=lambda: self.destinations,  # type: ignore[arg-type,return-value]
        ).routes()
        await self.settings.update(series_folders=(SERIES, OTHER), film_folders=(FILMS,))

    async def test_the_marks(self) -> None:
        body = (await self.ask("GET", "/v1/folders")).body
        self.assertEqual(body["sorted"], {"series": SERIES, "films": ""})
        self.destinations = None  # MediaForge still starting
        self.assertIsNone((await self.ask("GET", "/v1/folders")).body["sorted"])

    async def test_sort_into_one_of_the_list(self) -> None:
        reply = await self.ask("PUT", "/v1/folders/sorted", {"kind": "series", "folder": OTHER})
        self.assertEqual(reply.body["sorted"]["series"], OTHER)
        reply = await self.ask("PUT", "/v1/folders/sorted", {"kind": "films", "folder": ""})
        self.assertEqual(reply.status, 200)

    async def test_refusals(self) -> None:
        reply = await self.ask("PUT", "/v1/folders/sorted", {"kind": "series", "folder": "/x"})
        self.assertEqual(reply.status, 400)  # not in the list
        assert self.destinations is not None
        self.destinations.refuse = "A rule would watch its own destination."
        reply = await self.ask("PUT", "/v1/folders/sorted", {"kind": "series", "folder": OTHER})
        self.assertEqual((reply.status, reply.body["error"]), (409, "rule_refused"))
        self.assertEqual(reply.body["message"], "A rule would watch its own destination.")
        self.destinations = None
        reply = await self.ask("PUT", "/v1/folders/sorted", {"kind": "series", "folder": OTHER})
        self.assertEqual(reply.status, 503)
        reply = await self.ask("PUT", "/v1/folders/sorted", {"kind": "music", "folder": OTHER})
        self.assertEqual(reply.status, 400)


class BrowseTests(FoldersCase):
    async def test_roots(self) -> None:
        reply = await self.ask("GET", "/v1/folders/browse")
        self.assertEqual(reply.status, 200)
        self.assertTrue(reply.body["roots"])
        self.assertEqual(reply.body["folders"], [])

    async def test_folders_only_sorted_hidden_left_out(self) -> None:
        for name in ("b Series", "A Films", ".hidden"):
            (self.tmp / name).mkdir()
        (self.tmp / "a file.mkv").write_bytes(b"")
        reply = await self.ask("GET", "/v1/folders/browse", query={"path": str(self.tmp)})
        self.assertEqual(reply.status, 200)
        self.assertEqual([one["name"] for one in reply.body["folders"]], ["A Films", "b Series"])
        self.assertEqual(reply.body["folders"][0]["path"], str(self.tmp / "A Films"))
        self.assertEqual(reply.body["parent"], str(self.tmp.parent))

    async def test_a_folder_that_isnt_there(self) -> None:
        reply = await self.ask("GET", "/v1/folders/browse", query={"path": str(self.tmp / "x")})
        self.assertEqual(reply.status, 404)


if __name__ == "__main__":
    unittest.main()
