""""Keep the one I have" (owner 2026-12-24): a download held as already in the library moves to
the Duplicates folder beside the library folder its rule sends it to (the folder "Use this one
instead" puts the library's copy in), as one journaled run, so Undo puts it back. The library's own
copy is never touched and nothing is deleted. A download with no place to go (a drive or share
root without a chosen place) is reported as staying, untouched; a move that fails leaves it where
it was, still held as already there.

On the renamer's real parts (tests/forge/core/test_replace.py's ReplaceCase): a temporary forge.db,
the real queue, executor and undo, temporary folders only."""

from __future__ import annotations

import logging
import os
import unittest
from pathlib import Path
from unittest import mock

from app.forge.core import duplicates as duplicates_module
from app.forge.core import fsops
from app.forge.core.auto import KeepResult, held_in_library, keep_plan
from app.forge.models.history import OpKind, RunSource
from app.forge.models.plan import Plan
from app.forge.models.preset import DEFAULT_PRESETS
from app.forge.core.queue import ItemStatus, QueueItem
from tests.forge.core.test_auto_decide import MOVIES, SERIES, SETTINGS, episode, movie
from tests.forge.core.test_auto_renamer import Clock
from tests.forge.core.test_replace import FILM, ReplaceCase
from tests.on_windows import WINDOWS_ONLY

RELEASE = "Dune.2021.2160p.WEB-DL.mkv"


class KeepCase(ReplaceCase):
    async def keep(self, *items: QueueItem, place: Path | None = None) -> KeepResult:
        auto = self.renamer(Clock())
        return await auto.keep_mine([i.id for i in items], source=RunSource.APP, place=place)


class KeepMineTest(KeepCase):
    async def test_the_download_moves_aside_and_the_library_copy_stays(self) -> None:
        old = self.library_copy()
        item = await self.held(RELEASE)
        download = item.path
        result = await self.keep(item)
        self.assertEqual((result.moved, result.failed, result.stays), (1, 0, ()))
        self.assertEqual((self.aside / RELEASE).read_bytes(), b"video")
        self.assertFalse(download.exists())
        self.assertEqual(old.read_bytes(), b"old copy")  # the library's own, untouched
        self.assertEqual((old.parent / f"{FILM}.en.srt").read_bytes(), b"old subtitle")
        self.assertIsNone(self.queue.get(item.id))  # off the list, as "Keep the one I have" did

    async def test_a_subtitle_beside_the_download_goes_along(self) -> None:
        self.library_copy()
        item = await self.held(RELEASE)
        sub = item.path.with_name("Dune.2021.2160p.WEB-DL.en.srt")
        sub.write_bytes(b"new subtitle")
        await self.keep(item)
        self.assertEqual((self.aside / sub.name).read_bytes(), b"new subtitle")
        self.assertFalse(sub.exists())

    async def test_it_is_one_journaled_run_that_undo_puts_back(self) -> None:
        old = self.library_copy()
        item = await self.held(RELEASE)
        download = item.path
        result = await self.keep(item)
        assert result.run_id is not None
        renames = [o for o in await self.history.operations(result.run_id) if o.kind is OpKind.RENAME]
        self.assertEqual(
            [(Path(o.src or ""), Path(o.dst or "")) for o in renames],
            [(download, self.aside / RELEASE)],
        )
        [run] = [r for r in await self.history.list_runs() if r.id == result.run_id]
        self.assertIs(run.source, RunSource.APP)  # undo on the PC
        undone = await self.undo.undo_run(result.run_id)
        self.assertEqual(undone.skipped, [])
        self.assertEqual(download.read_bytes(), b"video")
        self.assertEqual(old.read_bytes(), b"old copy")
        self.assertFalse((self.folders.movies.parent / "Duplicates").exists())

    async def test_nothing_is_ever_deleted(self) -> None:
        self.library_copy()
        item = await self.held(RELEASE)
        with (
            mock.patch.object(fsops, "remove_file", side_effect=AssertionError("deleted")),
            mock.patch.object(os, "remove", side_effect=AssertionError("deleted")),
            mock.patch.object(os, "unlink", side_effect=AssertionError("deleted")),
        ):
            result = await self.keep(item)
        self.assertEqual(result.moved, 1)

    async def test_an_earlier_copy_aside_is_never_overwritten(self) -> None:
        self.library_copy()
        self.aside.mkdir(parents=True)
        (self.aside / RELEASE).write_bytes(b"kept before")
        item = await self.held(RELEASE)
        result = await self.keep(item)
        self.assertEqual(result.moved, 1)
        self.assertEqual((self.aside / RELEASE).read_bytes(), b"kept before")
        self.assertEqual((self.aside / "Dune.2021.2160p.WEB-DL (1).mkv").read_bytes(), b"video")

    async def test_only_downloads_held_as_in_the_library_move(self) -> None:
        await self.use(automatic="off")
        file = self.folders.download(RELEASE)
        [item_id] = await self.queue.add_watched([(file, self.folders.downloads)])
        await self.queue.wait_idle()
        auto = self.renamer(Clock())
        result = await auto.keep_mine([item_id, 999], source=RunSource.APP)
        self.assertEqual((result.moved, result.failed, result.stays), (0, 0, ()))
        self.assertTrue(file.exists())

    async def test_a_band_of_downloads_all_move(self) -> None:
        self.library_copy()
        await self.use()
        for release in ("Dune.2021.2160p.WEB-DL.mkv", "Dune.2021.1080p.BluRay.mkv"):
            self.folders.download(release)
        clock = Clock()
        await self.two_looks(self.renamer(clock), clock)
        items = sorted(self.queue.items, key=lambda i: i.path.name)
        for item in items:
            self.queue.hold(item.id, "Already there.", in_library=True)
        paths = [i.path for i in items]
        result = await self.keep(*items)
        self.assertEqual((result.moved, result.failed), (2, 0))
        for path in paths:
            self.assertEqual((self.aside / path.name).read_bytes(), b"video")
        self.assertEqual(self.queue.items, [])

    async def test_a_move_that_fails_leaves_it_held_as_in_the_library(self) -> None:
        old = self.library_copy()
        item = await self.held(RELEASE)
        download = item.path
        real_move = fsops.move_file

        def move(src: Path, dst: Path, **kwargs: object) -> None:
            if src == download:
                raise PermissionError(13, "Access is denied")
            real_move(src, dst, **kwargs)  # type: ignore[arg-type]

        with mock.patch.object(fsops, "move_file", move):
            result = await self.keep(item)
        self.assertEqual((result.moved, result.failed), (0, 1))
        self.assertEqual(download.read_bytes(), b"video")
        self.assertEqual(old.read_bytes(), b"old copy")
        self.assertIsNotNone(self.queue.get(item.id))  # not ignored, not lost: still on the list
        self.assertIs(item.status, ItemStatus.HELD)
        self.assertTrue(held_in_library(item))  # Keep and Replace are still offered
        self.assertIn("Couldn't move it to Duplicates", item.message)
        duplicates = self.folders.movies.parent / "Duplicates"
        self.assertEqual([p for p in duplicates.rglob("*") if p.is_file()], [])  # nothing moved

    async def test_a_share_root_library_without_a_place_stays_untouched(self) -> None:
        old = self.library_copy()
        item = await self.held(RELEASE)
        movies = self.folders.movies
        with mock.patch.object(duplicates_module, "is_root", lambda folder: folder == movies):
            result = await self.keep(item)
        self.assertEqual((result.moved, result.failed, result.stays), (0, 0, (item.id,)))
        self.assertEqual(item.path.read_bytes(), b"video")
        self.assertIsNotNone(self.queue.get(item.id))  # the caller decides what to do next
        self.assertEqual(old.read_bytes(), b"old copy")

    async def test_a_chosen_place_takes_it_under_the_library_folders_name(self) -> None:
        self.library_copy()
        item = await self.held(RELEASE)
        movies = self.folders.movies
        place = self.tmp / "Aside"
        with mock.patch.object(duplicates_module, "is_root", lambda folder: folder == movies):
            result = await self.keep(item, place=place)
        self.assertEqual(result.moved, 1)
        self.assertEqual((place / "Movies" / FILM / RELEASE).read_bytes(), b"video")

    async def test_a_place_inside_the_library_is_refused(self) -> None:
        self.library_copy()
        item = await self.held(RELEASE)
        movies = self.folders.movies
        with mock.patch.object(duplicates_module, "is_root", lambda folder: folder == movies):
            result = await self.keep(item, place=movies / "Old")
        self.assertEqual((result.moved, result.stays), (0, (item.id,)))
        self.assertTrue(item.path.exists())
        self.assertFalse((movies / "Old").exists())

    async def test_the_log_gives_counts_only(self) -> None:
        self.library_copy()
        item = await self.held(RELEASE)
        with self.assertLogs("app.forge", logging.INFO) as logs:
            await self.keep(item)
            logging.getLogger("app.forge").info("end")  # assertLogs needs one line at least
        # The executor's own "Renamed: …" line is every run's; the Keep step adds counts only.
        written = "\n".join(r.getMessage() for r in logs.records if r.name.endswith(".auto"))
        self.assertIn("Keep: 1 download(s) moved to Duplicates", written)
        for secret in ("Dune", RELEASE, self.tmp.name):
            self.assertNotIn(secret, written)


class KeepPlanTest(unittest.TestCase):
    @WINDOWS_ONLY
    def test_a_film_goes_beside_the_movies_folder(self) -> None:
        item = movie()
        plan, stays = keep_plan([item], SETTINGS, DEFAULT_PRESETS, lambda p: False)
        self.assertEqual(stays, [])
        [file] = plan.files
        self.assertEqual((file.source, file.item_id), (item.path, item.id))
        self.assertEqual(
            file.target, MOVIES.parent / "Duplicates" / "Movies" / "Dune (2021)" / item.path.name
        )

    @WINDOWS_ONLY
    def test_an_episode_goes_beside_the_series_folder_under_its_show_and_season(self) -> None:
        item = episode()
        plan, stays = keep_plan([item], SETTINGS, DEFAULT_PRESETS, lambda p: False)
        self.assertEqual(stays, [])
        [file] = plan.files
        self.assertEqual(
            file.target,
            SERIES.parent
            / "Duplicates"
            / "Series"
            / "VisionQuest (2025)"
            / "VisionQuest (2025) - Season 01"
            / item.path.name,
        )

    @WINDOWS_ONLY
    def test_two_downloads_never_get_one_name_aside(self) -> None:
        one, two = movie(item_id=1), movie(item_id=2)
        plan, _ = keep_plan([one, two], SETTINGS, DEFAULT_PRESETS, lambda p: False)
        self.assertEqual(len({str(f.target).casefold() for f in plan.files}), 2)

    @WINDOWS_ONLY
    def test_a_download_without_a_rule_or_folder_stays(self) -> None:
        item = movie()
        settings = SETTINGS.model_copy(update={"movies_folder": ""})
        plan, stays = keep_plan([item], settings, DEFAULT_PRESETS, lambda p: False)
        self.assertEqual((plan, stays), (Plan(files=()), [item.id]))

    @WINDOWS_ONLY
    def test_a_share_root_needs_the_place(self) -> None:
        root = Path("//NAS/Movies/")
        settings = SETTINGS.model_copy(update={"movies_folder": str(root)})
        item = movie()
        plan, stays = keep_plan([item], settings, DEFAULT_PRESETS, lambda p: False)
        self.assertEqual((plan.files, stays), ((), [item.id]))
        place = Path(r"D:\Old copies")
        plan, stays = keep_plan([item], settings, DEFAULT_PRESETS, lambda p: False, place=place)
        self.assertEqual(stays, [])
        self.assertEqual(plan.files[0].target, place / "Movies" / "Dune (2021)" / item.path.name)
        plan, stays = keep_plan([item], settings, DEFAULT_PRESETS, lambda p: False, place=root / "Old")
        self.assertEqual((plan.files, stays), ((), [item.id]))
