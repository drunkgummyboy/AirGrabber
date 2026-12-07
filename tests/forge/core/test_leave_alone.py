""""Leave it alone ▾" without the window (app/forge/core/leave_alone.py): files, or a download's
whole folder, into the ignore list and out of the queue; the real queue and ignore list on a
temporary forge.db and temporary files."""

from __future__ import annotations

import logging
from pathlib import Path

from app.forge.core.ignored import IgnoreService
from app.forge.core.leave_alone import (
    NO_FOLDER,
    NOT_THERE,
    RUNNING,
    LeaveAlone,
    folder_for,
)
from app.forge.core.owner_waits import file_key
from app.forge.db.ignored import IgnoredRepo
from app.i18n import Language, set_language, t
from tests.forge.core.test_hand_queue import EPISODE, FILM, HandQueueCase
from tests.on_windows import WINDOWS_ONLY

SECOND = EPISODE.replace("S01E02.Theseus", "S01E01.No.Strings")


class LeaveCase(HandQueueCase):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        self.ignored = IgnoreService(IgnoredRepo(self.db))
        await self.ignored.load()
        self.leave = LeaveAlone(
            self.queue,
            self.ignored,
            watched=lambda: [str(self.folders.downloads)],
            run_lock=self.run_lock,
        )

    async def watched(self, *files: Path) -> list[int]:
        await self.queue.add_watched([(file, self.folders.downloads) for file in files])
        await self.queue.wait_idle()
        return [item.id for item in self.queue.items if item.path in files]

    def pair(self, item_id: int) -> tuple[int, str]:
        item = self.queue.get(item_id)
        assert item is not None
        return (item_id, file_key(item.path))


class ChoicesTest(LeaveCase):
    async def test_a_file_added_by_hand(self) -> None:
        item_id = await self.add(FILM)
        choices = self.leave.choices([self.pair(item_id)])
        self.assertTrue(choices.found)
        self.assertEqual((choices.files_label, choices.folder), ("Leave this file alone", ""))
        self.assertEqual(choices.folder_label, "")

    @WINDOWS_ONLY
    async def test_downloads_in_one_folder_of_a_watched_folder(self) -> None:
        pack = self.folders.downloads / "VisionQuest.S01"
        pack.mkdir()
        files = [pack / EPISODE, pack / SECOND]
        for file in files:
            file.write_bytes(b"video")
        ids = await self.watched(*files)
        choices = self.leave.choices([self.pair(i) for i in ids])
        self.assertEqual(choices.files_label, "Leave these 2 files alone")
        self.assertEqual(
            (choices.folder, choices.folder_label),
            ("VisionQuest.S01", "Leave this whole folder alone"),
        )
        self.assertNotIn(str(self.tmp), choices.model_dump_json())

    async def test_a_wrong_key_or_a_file_gone(self) -> None:
        item_id = await self.add(FILM)
        choices = self.leave.choices([(item_id, "0" * 32), (999, "0" * 32)])
        self.assertEqual((choices.found, choices.message), (False, t(NOT_THERE)))

    async def test_nothing_while_a_run_goes(self) -> None:
        item_id = await self.add(FILM)
        async with self.run_lock:
            choices = self.leave.choices([self.pair(item_id)])
            refused = await self.leave.leave_files([self.pair(item_id)])
        self.assertEqual((choices.found, choices.message), (False, t(RUNNING)))
        self.assertEqual((refused.problem, refused.message), (True, t(RUNNING)))
        self.assertIsNotNone(self.queue.get(item_id))

    async def test_dutch(self) -> None:
        item_id = await self.add(FILM)
        set_language(Language.NL)
        self.addCleanup(set_language, Language.EN)
        choices = self.leave.choices([self.pair(item_id)])
        self.assertEqual(choices.files_label, t("Leave this file alone"))
        self.assertNotEqual(choices.files_label, "Leave this file alone")


class LeaveTest(LeaveCase):
    async def test_files_are_ignored_and_leave_the_queue(self) -> None:
        item_id = await self.add(FILM)
        path = self.dropped / FILM
        left = await self.leave.leave_files([self.pair(item_id)])
        self.assertEqual((left.left, left.problem), (1, False))
        self.assertEqual(left.message, "MediaForge leaves 1 file alone from now on.")
        self.assertIsNone(self.queue.get(item_id))
        self.assertTrue(self.ignored.snapshot().ignored(path))
        self.assertTrue(path.exists())  # nothing on disk changes

    @WINDOWS_ONLY
    async def test_the_whole_folder(self) -> None:
        pack = self.folders.downloads / "VisionQuest.S01"
        pack.mkdir()
        files = [pack / EPISODE, pack / SECOND]
        for file in files:
            file.write_bytes(b"video")
        ids = await self.watched(*files)
        other = await self.add(FILM)
        left = await self.leave.leave_folder([self.pair(ids[0])])  # one file names its folder
        self.assertEqual(left.left, 2)
        self.assertEqual(left.message, "MediaForge leaves the folder VisionQuest.S01 alone from now on.")
        self.assertEqual([item.id for item in self.queue.items], [other])
        self.assertTrue(self.ignored.snapshot().folder_ignored(pack))

    async def test_no_folder_to_leave(self) -> None:
        item_id = await self.add(FILM)
        left = await self.leave.leave_folder([self.pair(item_id)])
        self.assertEqual((left.problem, left.message), (True, t(NO_FOLDER)))
        self.assertIsNotNone(self.queue.get(item_id))

    @WINDOWS_ONLY
    async def test_the_log_gives_counts_only(self) -> None:
        file = self.folders.download(EPISODE)
        [item_id] = await self.watched(file)
        with self.assertLogs("app.forge", logging.INFO) as logs:
            await self.leave.leave_folder([self.pair(item_id)])
        text = "\n".join(logs.output)
        for secret in ("VisionQuest", str(self.tmp)):
            self.assertNotIn(secret, text)


class FolderForTest(LeaveCase):
    @WINDOWS_ONLY
    async def test_a_file_right_in_the_watched_folder_or_two_folders(self) -> None:
        loose = self.folders.downloads / EPISODE
        loose.write_bytes(b"video")
        first = self.folders.download(FILM)
        second = self.folders.download(SECOND)
        ids = await self.watched(loose, first, second)
        items = {item.id: item for item in self.queue.items}
        roots = [self.folders.downloads]
        by_path = {items[i].path: items[i] for i in ids}
        self.assertIsNone(folder_for([by_path[loose]], roots))
        self.assertIsNone(folder_for([by_path[first], by_path[second]], roots))
        self.assertEqual(folder_for([by_path[first]], roots), first.parent)
