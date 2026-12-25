"""MediaForge's "Library ▾" without the window (app/forge/core/library_tools.py): Fix my library
and Find duplicates, on a real ForgeServices (temporary data folder and files, no network)."""

from __future__ import annotations

import asyncio
import logging
import sys
from collections.abc import Sequence
from pathlib import Path
from unittest import mock

from app.forge.core.duplicates import Duplicate
from app.forge.services import ForgeServices
from app.forge.core.library_tools import (
    NO_FOLDERS,
    NONE_FOUND,
    PLACE_NEEDED,
    SCAN_GONE,
    TOO_SLOW,
    LibraryTools,
)
from app.i18n import t
from app.models import Settings
from tests.forge.base import ForgeAsyncTestCase
from tests.forge.core.test_duplicates import video
from tests.forge.test_services import _Parts


class LibraryToolsCase(ForgeAsyncTestCase):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        self.parts = _Parts(self.data_dir)
        self.addAsyncCleanup(self.parts.http.aclose)
        self.services = await self.parts.create()
        self.addAsyncCleanup(self.services.aclose)
        self.library = self.data_dir / "Library"
        self.movies = self.library / "Movies"
        self.series = self.library / "Series"
        self.movies.mkdir(parents=True)
        self.series.mkdir()
        await self.services.settings.update(
            series_folder=str(self.series), movies_folder=str(self.movies)
        )
        self.tools = self.services.library_tools

    def two_dunes(self) -> tuple[Path, Path]:
        keep = video(self.movies / "Dune (2021)" / "Dune (2021).mkv", 900)
        extra = video(self.movies / "Old" / "Dune (2021) 720p.mkv", 300)
        return keep, extra


class FixMyLibraryTest(LibraryToolsCase):
    async def test_the_library_folders_go_into_the_queue_with_every_subfolder(self) -> None:
        await self.services.settings.update(scan_subfolders=False)
        video(self.movies / "Dune (2021)" / "Dune (2021).mkv", 10)
        video(self.series / "Show" / "Season 1" / "Show.S01E02.mkv", 10)
        outcome = await self.tools.fix_library()
        self.assertEqual(outcome.added, 2)
        self.assertEqual(len(self.services.queue.items), 2)

    async def test_without_library_folders(self) -> None:
        await self.services.settings.update(series_folder="", movies_folder="")
        outcome = await self.tools.fix_library()
        self.assertEqual((outcome.problem, outcome.message), (True, t(NO_FOLDERS)))


class DuplicatesTest(LibraryToolsCase):
    async def test_found_by_names_only_then_moved_aside_and_undoable(self) -> None:
        keep, extra = self.two_dunes()
        found = await self.tools.find_duplicates()
        self.assertTrue(found.found)
        self.assertFalse(found.needs_place)
        [dune] = found.duplicates
        self.assertEqual(dune.label, "Dune (2021)")
        self.assertEqual((dune.keep.name, dune.keep.folder, dune.keep.size), (keep.name, "Dune (2021)", 900))
        self.assertEqual([c.name for c in dune.extra], [extra.name])
        self.assertNotIn(str(self.data_dir), found.model_dump_json())
        moved = await self.tools.move_aside(found.scan, [dune.id])
        self.assertEqual((moved.moved, moved.message), (1, "✓ Moved 1 copy to Duplicates"))
        self.assertFalse(extra.exists())
        self.assertTrue(keep.exists())
        self.assertTrue(any((self.library / "Duplicates").rglob(extra.name)))
        [run] = await self.services.history.list_runs()  # History can undo it
        await self.services.undo.undo_run(run.id)
        self.assertTrue(extra.exists())

    async def test_none_found(self) -> None:
        found = await self.tools.find_duplicates()
        self.assertEqual((found.found, found.duplicates, found.message), (True, (), t(NONE_FOUND)))

    async def test_a_move_needs_the_scan_it_came_from(self) -> None:
        self.two_dunes()
        found = await self.tools.find_duplicates()
        stale = await self.tools.move_aside("0" * 16)
        self.assertEqual((stale.problem, stale.message), (True, t(SCAN_GONE)))
        self.assertEqual((await self.tools.move_aside(found.scan, [99])).message, t(SCAN_GONE))
        await self.tools.move_aside(found.scan)
        again = await self.tools.move_aside(found.scan)  # the library changed: look again
        self.assertEqual(again.message, t(SCAN_GONE))

    async def test_a_root_library_folder_needs_a_place_outside_the_library(self) -> None:
        self.two_dunes()
        with mock.patch.object(self.services, "duplicates_need_a_place", return_value=True):
            found = await self.tools.find_duplicates()
            self.assertTrue(found.needs_place)
            missing = await self.tools.move_aside(found.scan)
            self.assertEqual((missing.problem, missing.message), (True, t(PLACE_NEEDED)))
            inside = await self.tools.move_aside(found.scan, place=str(self.movies / "Aside"))
            self.assertTrue(inside.problem)
            self.assertIn("outside", inside.message)

    async def test_the_log_gives_counts_only(self) -> None:
        self.two_dunes()
        found = await self.tools.find_duplicates()
        with self.assertLogs("app.forge.core.library_tools", logging.INFO) as logs:
            await self.tools.move_aside(found.scan)
        text = "\n".join(logs.output)
        self.assertNotIn("Dune", text)
        self.assertNotIn(str(self.data_dir), text)


class ListedFoldersTest(ForgeAsyncTestCase):
    """Library ▾ reads the folders marked on Settings › Folders (AirGrabber's lists), not only
    MediaForge's old destination fields: the owner's Series and Movies folders are listed, while
    `series_folder` / `movies_folder` stay empty (2026-12-25, Nightwatch)."""

    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        self.library = self.data_dir / "Library"
        self.movies = self.library / "Movies"
        self.series = self.library / "Series"
        self.more_movies = self.library / "Films 2"
        for folder in (self.movies, self.series, self.more_movies):
            folder.mkdir(parents=True)

    async def services_with(
        self,
        series: tuple[Path, ...] = (),
        films: tuple[Path, ...] = (),
        destinations: tuple[str, str] = ("", ""),
    ) -> ForgeServices:
        parts = _Parts(self.data_dir)
        self.addAsyncCleanup(parts.http.aclose)
        parts.settings.current = Settings(  # type: ignore[misc]
            series_folders=tuple(map(str, series)), film_folders=tuple(map(str, films))
        )
        services = await parts.create()
        self.addAsyncCleanup(services.aclose)
        await services.settings.update(series_folder=destinations[0], movies_folder=destinations[1])
        return services

    async def test_listed_folders_are_the_library_when_no_destination_is_marked(self) -> None:
        services = await self.services_with((self.series,), (self.movies,))
        self.assertEqual(services.library_folders(), [self.series, self.movies])
        video(self.movies / "Dune (2021)" / "Dune (2021).mkv", 10)
        outcome = await services.library_tools.fix_library()
        self.assertEqual((outcome.problem, outcome.added), (False, 1))

    async def test_duplicates_are_found_in_the_listed_folders(self) -> None:
        services = await self.services_with((self.series,), (self.movies,))
        video(self.movies / "Dune (2021)" / "Dune (2021).mkv", 900)
        video(self.movies / "Old" / "Dune (2021) 720p.mkv", 300)
        found = await services.library_tools.find_duplicates()
        self.assertTrue(found.found)
        [dune] = found.duplicates
        self.assertEqual(dune.label, "Dune (2021)")

    async def test_a_destination_and_the_same_folder_listed_count_once(self) -> None:
        # Written another way: Windows doesn't look at the case, Linux does (a slash at the end is no difference there).
        again = str(self.series).upper() if sys.platform == "win32" else f"{self.series}/"
        services = await self.services_with((self.series,), (self.movies,), (again, str(self.movies)))
        self.assertEqual(len(services.library_folders()), 2)

    async def test_the_destination_comes_first_and_the_other_listed_folders_follow(self) -> None:
        services = await self.services_with(
            (self.series,), (self.more_movies, self.movies), ("", str(self.movies))
        )
        self.assertEqual(services.library_folders(), [self.series, self.movies, self.more_movies])

    async def test_a_film_twice_in_two_listed_folders_is_a_duplicate(self) -> None:
        services = await self.services_with((), (self.movies, self.more_movies))
        keep = video(self.movies / "Dune (2021)" / "Dune (2021).mkv", 900)
        extra = video(self.more_movies / "Dune (2021)" / "Dune (2021) 720p.mkv", 300)
        found = await services.library_tools.find_duplicates()
        [dune] = found.duplicates
        self.assertEqual([c.name for c in dune.extra], [extra.name])
        moved = await services.library_tools.move_aside(found.scan)
        self.assertEqual(moved.moved, 1)
        self.assertTrue(keep.exists())
        self.assertTrue(any((self.library / "Duplicates").rglob(extra.name)))  # beside its own

    async def test_nothing_marked_anywhere_asks_for_a_folder(self) -> None:
        services = await self.services_with()
        outcome = await services.library_tools.fix_library()
        self.assertEqual((outcome.problem, outcome.message), (True, t(NO_FOLDERS)))
        found = await services.library_tools.find_duplicates()
        self.assertEqual((found.found, found.message), (False, t(NO_FOLDERS)))

    async def test_only_one_kind_marked_is_enough(self) -> None:
        services = await self.services_with((), (self.movies,))
        outcome = await services.library_tools.fix_library()
        self.assertFalse(outcome.problem)


class AsleepLibrary:
    """Library folders on a NAS that doesn't answer."""

    def library_folders(self) -> list[Path]:
        return [Path("//NAS/Movies")]

    async def find_duplicates(self) -> list[Duplicate]:
        await asyncio.sleep(3600)
        return []

    def duplicates_need_a_place(self) -> bool:
        return False

    def duplicates_place_problem(self, place: Path) -> str | None:
        return None

    async def move_duplicates(
        self, duplicates: Sequence[Duplicate], place: Path | None = None
    ) -> int:
        return 0


class AsleepTest(LibraryToolsCase):
    async def test_a_library_that_doesnt_answer_says_so(self) -> None:
        tools = LibraryTools(AsleepLibrary(), self.services.adding, timeout_s=0.05)
        found = await tools.find_duplicates()
        self.assertEqual((found.found, found.message), (False, t(TOO_SLOW)))


