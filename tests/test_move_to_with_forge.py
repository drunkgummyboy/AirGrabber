"""AirGrabber's "Move to …" service and MediaForge's real `MoveTo` together, on temporary folders (owner 2026-12-28):
the service's files and checks, `ForgeMoveEngine`, and the executor, history and undo behind it. Fakes only for what
AirGrabber knows (the places, the files, TMDB); never a NAS, Plex or the owner's files."""

from __future__ import annotations

import asyncio
import dataclasses
from pathlib import Path
from typing import Any

from app.forge.core.executor import Executor
from app.forge.core.moves import ForgeMoveService
from app.forge.db.moves import MoveRepository
from app.forge.models.history import RunSource
from app.models import MovePlace
from app.services.move_files import Copy, Unit, What
from app.services.move_forge import ForgeMoveEngine
from app.services.move_to import NothingToMove, MoveToService, ThereAlready
from tests.forge.core.journal_base import FakePosters
from tests.forge.core.test_move_to import SEASON, SHOW, MoveCase
from tests.test_move_to import FakeFiles

SHOW_ID = 7  # VisionQuest, in MoveCase's fake TMDB
SEASON_ONE = What("season", SHOW_ID, season=1)
FILM_WHAT = What("movie", 8)  # Dune


class Places:
    def __init__(self, place: MovePlace) -> None:
        self.place = place

    def get(self, place_id: int) -> MovePlace | None:
        return self.place if place_id == self.place.id else None


class TogetherCase(MoveCase):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        self.notes = ForgeMoveService(MoveRepository(self.db), settings=lambda: self.settings.current)
        self.parts = dataclasses.replace(
            self.parts, executor=Executor(self.history, FakePosters(), None, moves=self.notes)
        )
        self.moves_to = self.mover()
        place = MovePlace(id=1, name="Library", shows_folder=str(self.folders.series), films_folder=str(self.folders.movies))
        self.files = FakeFiles()
        self.finished: list[tuple[str, int, str]] = []
        self.after = 0

        def after() -> None:
            self.after += 1

        self.service = MoveToService(
            Places(place),
            self.files,
            lambda: ForgeMoveEngine(self.moves_to),
            lambda unit: False,
            on_finished=lambda job, person: self.finished.append((job.state, job.moved, job.place)),
            after_move=after,
        )
        self.addAsyncCleanup(self.service.aclose)

    def unit_of(self, path: Path, number: int) -> Unit:
        return Unit("episode", SHOW_ID, 1, number, None, (Copy(str(path), "1080p", str(self.src_series)),), False,
                    frozenset({f"episode:{SHOW_ID}:1:{number}"}))

    async def ended(self, job_id: str) -> dict[str, Any]:
        async with asyncio.timeout(60):  # a busy PC: a move of half a second once took over 10
            while True:
                view = self.service.status(job_id)
                assert view is not None
                if view["state"] in ("done", "failed"):
                    return view
                await asyncio.sleep(0.02)


class TogetherTests(TogetherCase):
    async def test_a_season_moves_as_one_journaled_run_the_apps_can_undo(self) -> None:
        files = [self.episode(n) for n in (1, 2, 3)]
        self.files.answer = [self.unit_of(f, n) for n, f in enumerate(files, 1)]
        job_id = await self.service.start(SEASON_ONE, 1, "ask", person=1)
        view = await self.ended(job_id)
        self.assertEqual((view["state"], view["done"], view["total"], view["percent"]), ("done", 3, 3, 100))
        season = self.folders.series / SHOW / SEASON
        self.assertEqual(sorted(p.name for p in season.iterdir()),
                         [f"{SHOW} - S01E0{n} - {name}.mkv" for n, name in ((1, "No Strings"), (2, "Theseus"), (3, "Third Thing"))])
        self.assertFalse(any(f.exists() for f in files))
        self.assertEqual(self.finished, [("done", 3, "Library")])
        self.assertEqual(self.after, 1)
        runs = await self.history.list_runs()
        self.assertEqual([(r.id, r.source) for r in runs], [(view["history_id"], RunSource.APP)])
        await self.undo.undo_run(view["history_id"])  # the History's own Undo puts it all back
        self.assertTrue(all(f.exists() for f in files))
        self.assertEqual(list(season.parent.glob("**/*.mkv")), [])

    async def test_a_move_leaves_the_move_records_the_downloads_page_reads(self) -> None:
        file = self.film()
        movie = Unit("movie", 8, None, None, None, (Copy(str(file), "4K", str(self.src_movies)),), False, frozenset({"movie:8"}))
        self.files.answer = [movie]
        view = await self.ended(await self.service.start(FILM_WHAT, 1, "ask", person=1))
        self.assertEqual(view["state"], "done")
        found = await self.notes.moves_from(self.src_movies)
        self.assertEqual([(m.source, m.target) for m in found], [(file, self.dune)])

    async def test_a_title_that_is_there_already_is_asked_about_and_nothing_moves(self) -> None:
        files = [self.episode(n) for n in (1, 2)]
        await self.moves_to.move(self.request(self.episode_item(files[0], 1)))  # E01 is in the place now
        again = self.episode(1)
        self.files.answer = [self.unit_of(again, 1), self.unit_of(files[1], 2)]
        with self.assertRaises(ThereAlready) as taken:
            await self.service.start(SEASON_ONE, 1, "ask", person=1)
        self.assertEqual([item["label"] for item in taken.exception.items], ["S01E01"])
        self.assertTrue(again.exists() and files[1].exists())
        view = await self.ended(await self.service.start(SEASON_ONE, 1, "skip", person=1))
        self.assertEqual((view["state"], self.after), ("done", 1))
        self.assertTrue(again.exists())  # skipped: stays where it was
        self.assertFalse(files[1].exists())

    async def test_replace_sends_the_old_copy_aside_and_nothing_is_deleted(self) -> None:
        first = self.episode(1)
        await self.moves_to.move(self.request(self.episode_item(first, 1)))
        newer = self.episode(1)
        newer.write_bytes(b"better")
        self.files.answer = [self.unit_of(newer, 1)]
        view = await self.ended(await self.service.start(SEASON_ONE, 1, "replace", person=1))
        self.assertEqual(view["state"], "done")
        placed = [p for p in (self.folders.series / SHOW / SEASON).iterdir() if p.suffix == ".mkv"]
        self.assertEqual([p.read_bytes() for p in placed], [b"better"])
        aside = [p for p in self.tmp.rglob("*.mkv") if p not in placed and "Duplicates" in str(p)]
        self.assertEqual(len(aside), 1)  # the old copy is kept in Duplicates

    async def test_a_file_that_is_in_the_place_already_is_never_a_candidate(self) -> None:
        in_place = self.folders.series / SHOW / SEASON / f"{SHOW} - S01E01 - No Strings.mkv"
        in_place.parent.mkdir(parents=True)
        in_place.write_bytes(b"x")
        self.files.answer = [Unit("episode", SHOW_ID, 1, 1, None, (Copy(str(in_place), "1080p", str(self.folders.series)),), False, frozenset())]
        with self.assertRaises(NothingToMove) as nothing:
            await self.service.start(SEASON_ONE, 1, "ask", person=1)
        self.assertEqual(str(nothing.exception), "It is all in Library already.")
        self.assertTrue(in_place.exists())

    async def test_a_second_move_while_one_runs_is_busy_and_the_engines_own_lock_too(self) -> None:
        file = self.episode(1)
        self.files.answer = [self.unit_of(file, 1)]
        await self.parts.run_lock.acquire()  # another MediaForge run holds the lock
        from app.services.move_to import Busy
        with self.assertRaises(Busy):
            await self.service.start(SEASON_ONE, 1, "ask", person=1)
        self.parts.run_lock.release()
        self.assertTrue(file.exists())


if __name__ == "__main__":
    import unittest

    unittest.main()
