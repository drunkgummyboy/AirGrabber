"""The bell's kept notices (app/services/notice_store.py) on a real temporary database, and the
"ready to watch" watch (app/services/ready_watch.py)."""

from __future__ import annotations

import sqlite3
import tempfile
import unittest
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from app.database import MIGRATIONS, Database
from app.models import DownloadsOverview, DownloadState, ProfileColour
from app.services.journey import Title
from app.services.notice_store import NoticeStore
from app.services.notices import Notices
from app.services.ready_watch import ReadyWatch

NOW = datetime(2026, 12, 13, 12, 0, tzinfo=UTC)


class Clock:
    def __init__(self) -> None:
        self.now = NOW

    def __call__(self) -> datetime:
        return self.now


class StoreCase(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        folder = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "airgrabber.db"
        self.db = await Database.open(self.path)
        self.addAsyncCleanup(self.db.close)
        self.clock = Clock()
        self.notices = Notices(clock=self.clock)
        self.store = NoticeStore(self.db.notices, now=self.clock)
        self.notices.subscribe(self.store.hear)


class KeepTests(StoreCase):
    async def test_the_bells_kinds_are_kept_and_the_pages_signals_are_not(self) -> None:
        self.notices.post("went_back", left="4.1.0", back="4.0.0", asked=1)
        self.notices.post("shows_changed")
        self.notices.post("downloads_count", on_its_way=2)
        found = await self.store.kept()
        self.assertEqual([one.kind for one in found], ["went_back"])
        self.assertEqual(found[0].values, {"left": "4.1.0", "back": "4.0.0", "asked": 1})
        self.assertEqual(found[0].at, NOW)

    async def test_a_request_for_the_managers_is_kept_for_them_only(self) -> None:
        self.notices.post(
            "request_created", for_managers=True, request_id=7, person="Kim",
            label="Heat (1995)", what="download",
        )
        found = await self.store.kept()
        self.assertEqual([one.kind for one in found], ["request_created"])
        self.assertTrue(found[0].for_managers)
        self.assertEqual(
            found[0].values,
            {"request_id": 7, "person": "Kim", "label": "Heat (1995)", "what": "download"},
        )

    async def test_newest_first_and_still_there_after_a_restart(self) -> None:
        self.notices.post("auto_downloaded", label="A", quality=None)
        self.clock.now += timedelta(minutes=1)
        self.notices.post("auto_gave_up", label="B")
        await self.store.flush()
        again = NoticeStore(self.db.notices, now=self.clock)
        self.assertEqual(
            [one.kind for one in await again.kept()], ["auto_gave_up", "auto_downloaded"]
        )

    async def test_kept_seven_days(self) -> None:
        self.notices.post("auto_gave_up", label="old")
        await self.store.flush()
        self.clock.now += timedelta(days=7, minutes=1)
        self.assertEqual(await self.store.kept(), [])
        self.notices.post("auto_gave_up", label="new")
        await self.store.flush()
        rows = await self.db.fetch_all("SELECT COUNT(*) AS n FROM kept_notices")
        self.assertEqual(rows[0]["n"], 1)  # the old one is gone from the table too

    async def test_who_it_is_for_is_kept(self) -> None:
        sarah = (await self.db.profiles.add("Sarah", ProfileColour.BLUE, NOW)).id
        self.notices.post("request_approved", for_person=sarah, request_id=1)
        self.notices.post("report_received", for_managers=True, count=1)
        found = await self.store.kept()
        self.assertEqual(
            [(one.kind, one.for_person, one.for_managers) for one in found],
            [("report_received", None, True), ("request_approved", sarah, False)],
        )
        # A removed person's notices go with them (ids can be given out again).
        await self.db.profiles.remove(sarah)
        self.assertEqual([one.kind for one in await self.store.kept()], ["report_received"])

    async def test_read_marks_are_each_devices_own(self) -> None:
        self.notices.post("auto_gave_up", label="A")
        self.notices.post("auto_gave_up", label="B")
        first, second = [one.id for one in await self.store.kept()]
        await self.store.mark_read("tablet", [first, 9999])
        self.assertEqual(await self.store.read_by("tablet"), {first})
        self.assertEqual(await self.store.read_by("phone"), set())
        await self.store.mark_read("tablet", [first, second])  # again: no error
        self.assertEqual(await self.store.read_by("tablet"), {first, second})

    async def test_an_older_version_can_still_read_the_database(self) -> None:
        """The migration only adds tables: nothing an older version writes into changed."""
        before = sqlite3.connect(":memory:")
        for script in MIGRATIONS[:-1]:
            before.executescript(script)
        after = sqlite3.connect(":memory:")
        for script in MIGRATIONS:
            after.executescript(script)
        def schema(db: sqlite3.Connection) -> dict[str, str]:
            return dict(db.execute("SELECT name, sql FROM sqlite_master WHERE sql IS NOT NULL"))
        old, new = schema(before), schema(after)
        self.assertEqual({name: new.get(name) for name in old}, old)
        before.close()
        after.close()


def title(key: str = "movie:900", *, step: str = "ready", in_library: bool = True,
          at: datetime = NOW, kind: str = "movie") -> Title:
    return Title(
        key=key, kind=kind, title="Glass Harbour (2026)", step=step, group="done", at=at,
        movie_id=900, in_library=in_library,
    )


class FakeJourney:
    def __init__(self) -> None:
        self.found: list[Title] = []

    async def titles(self, overview: DownloadsOverview, days: int) -> list[Title]:
        return list(self.found)


class ReadyTests(StoreCase):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        self.journey = FakeJourney()
        self.overview: DownloadsOverview | None = DownloadsOverview()
        self.watch = ReadyWatch(
            self.journey,
            lambda: self.overview,
            self.store,
            self.notices.post,
            now=self.clock,
        )

    async def said(self) -> list[Any]:
        await self.watch.check()
        return [one.values for one in await self.store.kept("title_ready")]

    async def test_a_title_that_is_in_the_library_is_said_once(self) -> None:
        self.journey.found = [title()]
        self.assertEqual(
            await self.said(),
            [{"title": "Glass Harbour (2026)", "key": "movie:900", "movie_id": 900,
              "show_id": None, "season": None, "episode": None}],
        )
        self.assertEqual(len(await self.said()), 1)

    async def test_what_is_not_ready_to_play_is_not_said(self) -> None:
        self.journey.found = [
            title("a", step="adding", in_library=False),
            title("b", in_library=False),
            title("task:x", kind="task"),
            title("c", at=NOW - timedelta(days=8)),
        ]
        self.assertEqual(await self.said(), [])

    async def test_nothing_before_the_first_check_of_the_downloads(self) -> None:
        self.overview = None
        self.journey.found = [title()]
        self.assertEqual(await self.said(), [])

    async def test_heard_runs_one_check(self) -> None:
        self.journey.found = [title()]
        self.watch.heard(DownloadsOverview())
        self.watch.heard(DownloadsOverview())
        await self.watch.settle()
        self.assertEqual(len(await self.store.kept("title_ready")), 1)


if __name__ == "__main__":
    unittest.main()
