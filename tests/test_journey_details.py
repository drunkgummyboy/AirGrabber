"""The journey's facts for the Downloads page (4.2): what each title says of its steps (the
release's quality words, the sizes, the speed, the times and the place it was sorted to), only what
the torrent program, MediaForge or the history really say."""

from __future__ import annotations

import unittest
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from typing import Any

from app.models import DownloadEntry, DownloadState, MediaType, QueuedItem, RemoteTask, TaskEntry
from app.models.downloads import MovedTo, QueueState
from app.services import qbittorrent, synology, transmission
from app.services.download_status import moved_to
from app.services.journey import Download
from app.services.release_quality import quality_words
from tests.on_windows import WINDOWS_ONLY
from tests.test_download_status import move
from tests.test_journey import NOW, JourneyCase, grab
from tests.test_phone_journey import TITLE, RouteTests, StalledRouteTests

GB = 1_000_000_000
STARTED = NOW - timedelta(hours=2)
DONE = STARTED + timedelta(minutes=14)


def with_task(entry: DownloadEntry, **fields: Any) -> DownloadEntry:
    assert entry.task is not None
    return entry.model_copy(update={"task": entry.task.model_copy(update=fields)})


class QualityWordsTests(unittest.TestCase):
    def test_the_picture_and_where_it_comes_from(self) -> None:
        for name, words in (
            ("Bad.Monkey.S02E03.1080p.WEB.H264-CAKES", "1080p WEB"),
            ("Glass.Harbour.2026.2160p.WEB-DL.DDP5.1.Atmos.H.265-GRP", "2160p WEB"),
            ("Show S01E01 720p HDTV x264", "720p HDTV"),
            ("Movie.2020.1080p.BluRay.x264", "1080p BluRay"),
            ("Movie.2020.2160p.UHD.BluRay.REMUX.HDR", "2160p Remux"),
            ("Movie.2020.4K.WEBRip", "2160p WEB"),
            ("Old.Film.1970.DVDRip.XviD", "DVD"),
            ("Show.S01E01.WEB-DL", "WEB"),
            ("Show.S01E01.480p", "480p"),
        ):
            with self.subTest(name=name):
                self.assertEqual(quality_words(name), words)

    def test_a_name_that_says_none_has_none(self) -> None:
        for name in ("Linux.iso", "", "Show.S01E01.PROPER-GRP"):
            with self.subTest(name=name):
                self.assertIsNone(quality_words(name))

    def test_never_more_than_the_words_of_the_list(self) -> None:
        # The group and the rest of the name stay on the PC.
        words = quality_words("Secret.Show.S01E01.1080p.WEB.H264-CAKES") or ""
        self.assertNotIn("CAKES", words)
        self.assertNotIn("Secret", words)
        # Words inside other words are not the picture: "1080pm", "WEBster".
        self.assertIsNone(quality_words("Webster.S01E01.1080pm.Special"))


class ProgramGivesCompletionTests(unittest.TestCase):
    def test_each_program_says_when_a_task_finished(self) -> None:
        finished = 1_765_000_000
        wanted = datetime.fromtimestamp(finished, UTC)
        qbt = qbittorrent._remote_task(
            {"name": "A", "hash": "a" * 40, "progress": 1, "state": "uploading",
             "completion_on": finished}
        )
        dsm = synology._remote_task(
            {"id": "dbid_1", "title": "A", "status": "seeding", "size": 5,
             "additional": {"detail": {"completed_time": finished}, "transfer": {}}}
        )
        tr = transmission._remote_task(
            {"hashString": "b" * 40, "name": "A", "percentDone": 1, "status": 6, "error": 0,
             "doneDate": finished}
        )
        for task in (qbt, dsm, tr):
            assert task is not None
            self.assertEqual(task.completed_at, wanted)

    def test_a_task_still_going_says_none(self) -> None:
        qbt = qbittorrent._remote_task(
            {"name": "A", "hash": "a" * 40, "progress": 0.5, "state": "downloading",
             "completion_on": -1}
        )
        dsm = synology._remote_task(
            {"id": "dbid_1", "title": "A", "status": "downloading", "size": 5,
             "additional": {"detail": {"completed_time": 0}, "transfer": {}}}
        )
        tr = transmission._remote_task(
            {"hashString": "b" * 40, "name": "A", "percentDone": 0.5, "status": 4, "error": 0,
             "doneDate": 0}
        )
        for task in (qbt, dsm, tr):
            assert task is not None
            self.assertIsNone(task.completed_at)

    def test_transmission_is_asked_for_it(self) -> None:
        self.assertIn("doneDate", transmission._FIELDS)


class MovedAtTests(unittest.TestCase):
    @WINDOWS_ONLY
    def test_a_moved_grab_says_when(self) -> None:
        moved = moved_to(
            move("a.mkv", r"E:\Series\Gold Rush\Season 17\a.mkv", when=NOW), (r"E:\Series",)
        )
        self.assertEqual(moved.moved_at, NOW)
        self.assertEqual(moved.shown, ("Series", "Gold Rush", "Season 17"))


class GrabFactsTests(JourneyCase):
    async def test_a_download_in_the_program_has_its_sizes_speed_and_quality(self) -> None:
        entry = with_task(grab(when=STARTED), size=2 * GB, progress=0.25, speed_bps=2_500_000)
        title = await self.one(entry)
        self.assertEqual(title.quality, "1080p WEB")
        self.assertEqual((title.size_bytes, title.downloaded_bytes), (2 * GB, GB // 2))
        self.assertEqual(title.speed_bps, 2_500_000)
        self.assertEqual(title.found_at, STARTED)
        self.assertIsNone(title.downloaded_at)
        self.assertEqual(title.sorted_to, ())

    async def test_a_grab_says_the_name_of_the_release_it_was(self) -> None:
        entry = grab(when=STARTED)
        title = await self.one(entry)
        self.assertEqual(title.release, entry.record.release_title)
        self.assertEqual(title.release, "Gold.Rush.S17E08.1080p.WEB.h264-EDITH")

    async def test_every_download_of_a_title_with_several_says_its_own_release(self) -> None:
        old = grab(1, DownloadState.DOWNLOADING, when=STARTED, release="Gold.Rush.S17E08.WRONG")
        new = grab(2, DownloadState.DOWNLOADING, when=STARTED + timedelta(hours=1))
        title = await self.one(old, new)
        self.assertEqual(
            [one.release for one in title.downloads],
            ["Gold.Rush.S17E08.1080p.WEB.h264-EDITH", "Gold.Rush.S17E08.WRONG"],
        )

    async def test_what_the_program_does_not_say_stays_out(self) -> None:
        title = await self.one(grab(when=STARTED))  # a task with no size or speed
        self.assertEqual(
            (title.size_bytes, title.downloaded_bytes, title.speed_bps), (None, None, None)
        )

    async def test_the_speed_is_only_while_it_downloads(self) -> None:
        entry = with_task(
            grab(state=DownloadState.STOPPED), size=GB, progress=0.5, speed_bps=0
        )
        title = await self.one(entry)
        self.assertIsNone(title.speed_bps)
        self.assertEqual(title.downloaded_bytes, GB // 2)

    async def test_a_finished_download_has_its_size_and_when_it_was_done(self) -> None:
        entry = with_task(
            grab(state=DownloadState.READY, when=STARTED, progress=1.0, moved=True),
            size=2 * GB, progress=1.0, completed_at=DONE,
        )
        title = await self.one(entry)
        self.assertEqual((title.size_bytes, title.downloaded_bytes), (2 * GB, None))
        self.assertEqual(title.downloaded_at, DONE)
        self.assertEqual(title.sorted_to, ("Series", "Gold Rush"))
        self.assertIsNone(title.sorted_at)  # the move's time is not known here

    async def test_where_and_when_it_was_sorted(self) -> None:
        entry = grab(state=DownloadState.READY, when=STARTED, progress=1.0).model_copy(
            update={"moved_to": MovedTo(folder="x", shown=("Movies",), moved_at=DONE)}
        )
        title = await self.one(entry)
        self.assertEqual((title.sorted_to, title.sorted_at), (("Movies",), DONE))

    async def test_the_listed_size_stands_in_when_the_program_forgot_the_task(self) -> None:
        entry = grab(state=DownloadState.READY, when=STARTED, progress=1.0, task=False)
        entry = entry.model_copy(
            update={"record": entry.record.model_copy(update={"size_bytes": 3 * GB})}
        )
        title = await self.one(entry)
        self.assertEqual(title.size_bytes, 3 * GB)

    async def test_a_task_added_in_the_program_has_the_same_facts(self) -> None:
        task = TaskEntry(
            task=RemoteTask(
                name="Gold.Rush.S17E09.720p.HDTV-X", state=DownloadState.DOWNLOADING,
                progress=0.5, task_id="zz", size=GB, speed_bps=1000, added_at=STARTED,
            ),
            title="Gold Rush S17E09",
        )
        title = await self.one(tasks=(task,))
        self.assertEqual(title.quality, "720p HDTV")
        self.assertEqual((title.size_bytes, title.downloaded_bytes, title.speed_bps),
                         (GB, GB // 2, 1000))
        self.assertEqual(title.found_at, STARTED)

    async def test_a_title_no_grab_made_has_none(self) -> None:
        self.queued = [QueuedItem(key=(MediaType.MOVIE, 900, None, None),
                                  label="Glass Harbour (2026)", state=QueueState.RUNNING)]
        title = await self.one()
        for field in ("quality", "size_bytes", "downloaded_bytes", "speed_bps", "found_at",
                      "downloaded_at", "sorted_at", "release"):
            self.assertIsNone(getattr(title, field), field)


class RouteFactsTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        await RouteTests.asyncSetUp(self)  # type: ignore[arg-type]

    async def get(self) -> dict[str, Any]:
        return await StalledRouteTests.get(self)  # type: ignore[arg-type]

    journey: Any
    route: Any

    async def test_the_facts_are_given_when_known(self) -> None:
        self.journey.title = replace(
            TITLE, step="downloading", group="busy", stuck=None, quality="1080p WEB",
            size_bytes=2 * GB, downloaded_bytes=GB, speed_bps=2000, found_at=STARTED,
            downloaded_at=DONE, sorted_at=DONE, sorted_to=("Series", "Gold Rush"),
        )
        [title] = (await self.get())["titles"]

        def local(moment: datetime) -> str:
            return moment.astimezone().isoformat(timespec="seconds")

        self.assertEqual(
            {key: title[key] for key in (
                "quality", "size_bytes", "downloaded_bytes", "speed_bps", "found_at",
                "downloaded_at", "sorted_at", "sorted_to")},
            {
                "quality": "1080p WEB", "size_bytes": 2 * GB, "downloaded_bytes": GB,
                "speed_bps": 2000, "found_at": local(STARTED), "downloaded_at": local(DONE),
                "sorted_at": local(DONE), "sorted_to": ["Series", "Gold Rush"],
            },
        )

    async def test_what_is_not_known_has_no_key(self) -> None:
        [title] = (await self.get())["titles"]
        for key in ("quality", "size_bytes", "downloaded_bytes", "speed_bps", "found_at",
                    "downloaded_at", "sorted_at", "sorted_to"):
            self.assertNotIn(key, title)

    async def test_a_release_is_named_as_it_was_grabbed_and_nothing_more(self) -> None:
        name = "12.Monkeys.S01E08.1080p.WEB.H264-GRP"
        self.journey.title = replace(
            TITLE, quality="1080p WEB", release=name,
            downloads=(
                Download(row="grab:1", grab_id=1, state="downloading", progress=0.1,
                         found_at=STARTED, release=name),
                Download(row="grab:2", grab_id=2, state="downloading", progress=0.2,
                         found_at=STARTED),
            ),
        )
        [title] = (await self.get())["titles"]
        self.assertEqual(title["release"], name)
        self.assertEqual(title["downloads"][0]["release"], name)
        self.assertNotIn("release", title["downloads"][1])  # not said: no key
        for link in ("http", "magnet", "btih", "\\", "/"):
            self.assertNotIn(link, title["release"])

    async def test_a_title_with_no_release_has_no_key(self) -> None:
        self.journey.title = replace(TITLE, quality="1080p WEB")
        [title] = (await self.get())["titles"]
        self.assertNotIn("release", title)

