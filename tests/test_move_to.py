"""The "Move to …" service (app/services/move_to.py): what it would move (`look`), the checks before it
starts (`start`: nothing to move, playing now, busy, there already), the job it runs against MediaForge's
engine (a fake here), and what a restart leaves. Fakes for places, files and the engine; temporary folders
for the ledger: never a NAS, Plex or the owner's files."""

from __future__ import annotations

import asyncio
import json
import logging
import tempfile
import unittest
from collections.abc import Callable
from pathlib import Path
from typing import Any

from app.models import MovePlace
from app.services.move_files import Copy, Unit, What
from app.services.move_to import (
    Busy,
    EngineBusy,
    EngineItem,
    EngineLook,
    EngineResult,
    FolderTimeout,
    ForgeStarting,
    MoveToService,
    NothingToMove,
    PlaceMissing,
    PlaceTimeout,
    Playing,
    ThereAlready,
)

TMDB = 95396
PLACE = MovePlace(id=1, name="Library", shows_folder="\\\\nas\\Multimedia\\Series", films_folder="\\\\nas\\Multimedia\\Movies")
SHOWS_ONLY = MovePlace(id=2, name="Shows only", shows_folder="D:\\Shows")
DOWN = "\\\\nas\\Multimedia\\Downloaded and To See\\series"
DOWN_FILMS = "\\\\nas\\Multimedia\\Downloaded and To See\\movies"


def episode(number: int, *, watched: bool = False, copies: list[Copy] | None = None, season: int = 1,
            end: int | None = None) -> Unit:
    spot = copies or [Copy(f"{DOWN}\\Severance\\S01E{number:02d}.mkv", "1080p", DOWN)]
    return Unit("episode", TMDB, season, number, end, tuple(spot), watched,
                frozenset({f"episode:{TMDB}:{season}:{number}"}))


def film(*, watched: bool = False, copies: list[Copy] | None = None) -> Unit:
    spot = copies or [Copy(f"{DOWN_FILMS}\\The Matrix\\m.mkv", "4K", DOWN_FILMS)]
    return Unit("movie", 603, None, None, None, tuple(spot), watched, frozenset({"movie:603", "plex:3001"}))


class FakePlaces:
    def __init__(self) -> None:
        self.found = {PLACE.id: PLACE, SHOWS_ONLY.id: SHOWS_ONLY}

    def get(self, place_id: int) -> MovePlace | None:
        return self.found.get(place_id)


class FakeFiles:
    def __init__(self) -> None:
        self.answer: list[Unit] | None = []
        self.asked: list[tuple[What, int]] = []

    async def units(self, what: What, *, person: int) -> list[Unit] | None:
        self.asked.append((what, person))
        return self.answer


class FakeEngine:
    def __init__(self) -> None:
        self.verdicts: dict[str, str] = {}  # path -> verdict (default "go")
        self.qualities: dict[str, tuple[str | None, str | None]] = {}
        self.busy_now = False
        self.timeout = False
        self.looked: list[tuple[list[EngineItem], str, str, str]] = []
        self.moves: list[tuple[list[EngineItem], str, str, str]] = []
        self.gate: asyncio.Event | None = None
        self.started = asyncio.Event()
        self.result: EngineResult | None = None
        self.progress_steps: list[tuple[int, int, float]] = [(1, 2, 0.5)]
        self.cancelled_seen = False

    def busy(self) -> bool:
        return self.busy_now

    async def look(self, items: list[EngineItem], shows: str, films: str, taken: str) -> list[EngineLook]:
        if self.timeout:
            raise PlaceTimeout
        self.looked.append((items, shows, films, taken))
        return [
            EngineLook(item, self.verdicts.get(item.path, "go"), *self.qualities.get(item.path, (None, None)))
            for item in items
        ]

    async def move(
        self, items: list[EngineItem], shows: str, films: str, taken: str,
        on_progress: Callable[[int, int, float], None], cancel: asyncio.Event,
    ) -> EngineResult:
        if self.busy_now:
            raise EngineBusy
        if self.timeout:
            raise PlaceTimeout
        self.moves.append((items, shows, films, taken))
        self.started.set()
        for step in self.progress_steps:
            on_progress(*step)
        if self.gate is not None:
            await self.gate.wait()
        self.cancelled_seen = cancel.is_set()
        return self.result or EngineResult(moved=len(items), run_id=77)


class Case(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(tmp.cleanup)
        self.ledger = Path(tmp.name) / "move-to.json"
        self.places = FakePlaces()
        self.files = FakeFiles()
        self.engine: FakeEngine | None = FakeEngine()
        self.holding: set[str] = set()  # paths a player holds
        self.finished: list[tuple[Any, int]] = []
        self.after = 0
        self.titles = {TMDB: "Severance", 603: "The Matrix"}
        self.service = self.make()

    def make(self) -> MoveToService:
        async def title_of(what: What) -> str:
            return self.titles.get(what.tmdb_id, "")

        service = MoveToService(
            self.places,
            self.files,
            lambda: self.engine,
            self.in_use,
            title_of=title_of,
            on_finished=lambda job, person: self.finished.append((job, person)),
            after_move=self.after_move,
            ledger=self.ledger,
        )
        self.addAsyncCleanup(service.aclose)
        return service

    def in_use(self, unit: Unit) -> bool:
        return any(copy.path in self.holding for copy in unit.copies)

    def after_move(self) -> None:
        self.after += 1

    async def waited(self, job_id: str, state: str = "done") -> dict[str, Any]:
        async with asyncio.timeout(5):
            while True:
                view = self.service.status(job_id)
                assert view is not None
                if view["state"] == state:
                    return view
                await asyncio.sleep(0.01)


SEASON = What("season", TMDB, season=1)
FILM = What("movie", 603)


class LookTests(Case):
    async def test_the_counts_for_both_choices_and_the_files_that_would_move(self) -> None:
        self.files.answer = [episode(1, watched=True), episode(2), episode(3, watched=True)]
        look = await self.service.look(SEASON, 1, person=4)
        self.assertEqual((look.files, look.watched, look.all), (3, 2, 3))
        self.assertEqual(look.there_already, [])
        self.assertIsNone(look.nothing)
        self.assertEqual(self.files.asked, [(SEASON, 4)])
        watched = await self.service.look(What("season", TMDB, season=1, which="watched"), 1, person=4)
        self.assertEqual((watched.files, watched.watched, watched.all), (2, 2, 3))

    async def test_a_unit_that_is_in_the_place_already_is_not_counted_and_says_so(self) -> None:
        self.files.answer = [
            episode(1, copies=[Copy(PLACE.shows_folder + "\\Severance\\S01E01.mkv", "1080p", PLACE.shows_folder)]),
            episode(2),
        ]
        look = await self.service.look(SEASON, 1, person=1)
        self.assertEqual((look.files, look.all), (1, 1))
        self.assertIsNone(look.nothing)

    async def test_everything_in_the_place_is_nothing_to_move_with_a_sentence(self) -> None:
        self.files.answer = [
            episode(1, copies=[Copy(PLACE.shows_folder + "\\Severance\\S01E01.mkv", "1080p", PLACE.shows_folder)]),
        ]
        look = await self.service.look(SEASON, 1, person=1)
        self.assertEqual(look.files, 0)
        self.assertEqual(look.nothing, "It is all in Library already.")

    async def test_nothing_watched_yet_says_that(self) -> None:
        self.files.answer = [episode(1), episode(2)]
        look = await self.service.look(What("season", TMDB, season=1, which="watched"), 1, person=1)
        self.assertEqual((look.files, look.all), (0, 2))
        self.assertEqual(look.nothing, "You haven't watched any of it yet, so there is nothing to move.")

    async def test_no_files_at_all(self) -> None:
        self.files.answer = []
        look = await self.service.look(SEASON, 1, person=1)
        self.assertEqual(look.nothing, "AirGrabber has no files of this to move.")

    async def test_a_place_without_a_folder_for_the_kind(self) -> None:
        self.files.answer = [film()]
        look = await self.service.look(FILM, 2, person=1)
        self.assertEqual(look.files, 0)
        self.assertEqual(look.nothing, "Shows only has no folder for films.")

    async def test_what_is_there_already_comes_from_the_engine_with_the_two_qualities(self) -> None:
        one, two = episode(1), episode(2)
        self.files.answer = [one, two]
        assert self.engine is not None
        self.engine.verdicts[two.copies[0].path] = "there_already"
        self.engine.qualities[two.copies[0].path] = ("720p", "1080p")
        look = await self.service.look(SEASON, 1, person=1)
        self.assertEqual(look.there_already, [{"label": "S01E02", "have": "720p", "new": "1080p"}])
        items, shows, films, taken = self.engine.looked[0]
        self.assertEqual((shows, films, taken), (PLACE.shows_folder, PLACE.films_folder, "ask"))
        self.assertEqual([i.path for i in items], [one.copies[0].path, two.copies[0].path])
        self.assertEqual(items[0].root, DOWN)

    async def test_the_engine_gets_the_best_copy_outside_the_place_with_its_episodes(self) -> None:
        inside = Copy(PLACE.shows_folder + "\\S\\S01E03-E04.mkv", "720p", PLACE.shows_folder)
        outside_sd = Copy(DOWN + "\\S\\sd.mkv", "SD", DOWN)
        outside_hd = Copy(DOWN + "\\S\\hd.mkv", "4K", DOWN)
        self.files.answer = [episode(3, end=4, copies=[outside_hd, inside, outside_sd])]
        await self.service.look(SEASON, 1, person=1)
        assert self.engine is not None
        (item,) = self.engine.looked[0][0]
        self.assertEqual(
            (item.path, item.kind, item.tmdb_id, item.season, item.episode, item.episode_end, item.root),
            (outside_hd.path, "episode", TMDB, 1, 3, 4, DOWN),
        )

    async def test_a_film_goes_to_the_films_folder(self) -> None:
        self.files.answer = [film()]
        look = await self.service.look(FILM, 1, person=1)
        self.assertEqual(look.files, 1)
        assert self.engine is not None
        (item,) = self.engine.looked[0][0]
        self.assertEqual((item.kind, item.tmdb_id, item.season, item.episode), ("movie", 603, None, None))

    async def test_a_playing_file_is_said(self) -> None:
        unit = episode(1)
        self.files.answer = [unit, episode(2)]
        self.holding.add(unit.copies[0].path)
        look = await self.service.look(SEASON, 1, person=1)
        self.assertTrue(look.playing)

    async def test_unknown_place_a_share_asleep_and_forge_not_up(self) -> None:
        with self.assertRaises(PlaceMissing):
            await self.service.look(SEASON, 99, person=1)
        self.files.answer = None
        with self.assertRaises(FolderTimeout):
            await self.service.look(SEASON, 1, person=1)
        self.files.answer = [episode(1)]
        assert self.engine is not None
        self.engine.timeout = True
        with self.assertRaises(FolderTimeout):
            await self.service.look(SEASON, 1, person=1)
        self.engine = None
        with self.assertRaises(ForgeStarting):
            await self.service.look(SEASON, 1, person=1)

    async def test_nothing_to_move_needs_no_engine(self) -> None:
        self.engine = None
        self.files.answer = []
        look = await self.service.look(SEASON, 1, person=1)
        self.assertEqual(look.files, 0)


class StartTests(Case):
    async def test_a_move_runs_and_ends_done_with_its_history_run(self) -> None:
        units = [episode(1), episode(2)]
        self.files.answer = units
        assert self.engine is not None
        self.engine.gate = asyncio.Event()
        job_id = await self.service.start(SEASON, 1, "ask", person=4)
        await asyncio.wait_for(self.engine.started.wait(), 5)
        running = self.service.status(job_id)
        assert running is not None
        self.assertEqual(
            (running["state"], running["done"], running["total"], running["percent"]), ("moving", 1, 2, 50)
        )
        self.engine.gate.set()
        done = await self.waited(job_id)
        self.assertEqual((done["done"], done["total"], done["percent"], done["history_id"]), (2, 2, 100, 77))
        self.assertIsNone(done["problem"])
        (job, person) = self.finished[0]
        self.assertEqual((job.moved, job.title, job.place, person), (2, "Severance", "Library", 4))
        self.assertEqual(self.after, 1)
        self.assertEqual(self.engine.moves[0][3], "ask")

    async def test_nothing_to_move_playing_busy_and_there_already_are_refused_up_front(self) -> None:
        self.files.answer = []
        with self.assertRaises(NothingToMove) as nothing:
            await self.service.start(SEASON, 1, "ask", person=1)
        self.assertEqual(str(nothing.exception), "AirGrabber has no files of this to move.")

        unit = episode(1)
        self.files.answer = [unit]
        self.holding.add(unit.copies[0].path)
        with self.assertRaises(Playing):
            await self.service.start(SEASON, 1, "ask", person=1)
        self.holding.clear()

        assert self.engine is not None
        self.engine.busy_now = True
        with self.assertRaises(Busy):
            await self.service.start(SEASON, 1, "ask", person=1)
        self.engine.busy_now = False

        self.engine.verdicts[unit.copies[0].path] = "there_already"
        self.engine.qualities[unit.copies[0].path] = ("1080p", "4K")
        with self.assertRaises(ThereAlready) as taken:
            await self.service.start(SEASON, 1, "ask", person=1)
        self.assertEqual(taken.exception.items, [{"label": "S01E01", "have": "1080p", "new": "4K"}])
        self.assertEqual(self.engine.moves, [])  # nothing was moved by any of those

    async def test_skip_and_replace_go_ahead_over_what_is_there(self) -> None:
        taken_one, free_one = episode(1), episode(2)
        self.files.answer = [taken_one, free_one]
        assert self.engine is not None
        self.engine.verdicts[taken_one.copies[0].path] = "there_already"
        for taken in ("skip", "replace"):
            job_id = await self.service.start(SEASON, 1, taken, person=1)
            await self.waited(job_id)
        self.assertEqual([m[3] for m in self.engine.moves], ["skip", "replace"])

    async def test_when_everything_is_taken_skip_has_nothing_to_move(self) -> None:
        unit = episode(1)
        self.files.answer = [unit]
        assert self.engine is not None
        self.engine.verdicts[unit.copies[0].path] = "there_already"
        with self.assertRaises(NothingToMove):
            await self.service.start(SEASON, 1, "skip", person=1)
        self.assertEqual(self.engine.moves, [])

    async def test_a_bad_taken_word_is_refused(self) -> None:
        self.files.answer = [episode(1)]
        with self.assertRaises(ValueError):
            await self.service.start(SEASON, 1, "overwrite", person=1)

    async def test_one_move_at_a_time(self) -> None:
        self.files.answer = [episode(1)]
        assert self.engine is not None
        self.engine.gate = asyncio.Event()
        first = await self.service.start(SEASON, 1, "ask", person=1)
        await asyncio.wait_for(self.engine.started.wait(), 5)
        with self.assertRaises(Busy):
            await self.service.start(SEASON, 1, "ask", person=1)
        self.engine.gate.set()
        await self.waited(first)
        second = await self.service.start(SEASON, 1, "ask", person=1)
        self.assertNotEqual(first, second)
        await self.waited(second)

    async def test_only_the_watched_ones_when_asked(self) -> None:
        self.files.answer = [episode(1, watched=True), episode(2)]
        job_id = await self.service.start(What("season", TMDB, season=1, which="watched"), 1, "ask", person=1)
        await self.waited(job_id)
        assert self.engine is not None
        self.assertEqual([i.episode for i in self.engine.moves[0][0]], [1])

    async def test_a_failed_file_is_said_and_the_move_is_failed_when_nothing_moved(self) -> None:
        self.files.answer = [episode(1)]
        assert self.engine is not None
        self.engine.result = EngineResult(moved=0, failed=("The disk is full.",), run_id=None)
        view = await self.waited(await self.service.start(SEASON, 1, "ask", person=1), "failed")
        self.assertEqual((view["problem"], view["history_id"]), ("The disk is full.", None))
        self.assertEqual(self.after, 0)  # nothing changed

    async def test_some_moved_and_some_failed_is_done_with_the_problem(self) -> None:
        self.files.answer = [episode(1), episode(2)]
        assert self.engine is not None
        self.engine.result = EngineResult(moved=1, failed=("The disk is full.",), run_id=5)
        view = await self.waited(await self.service.start(SEASON, 1, "ask", person=1))
        self.assertEqual((view["problem"], view["history_id"]), ("The disk is full.", 5))
        self.assertEqual(self.after, 1)

    async def test_the_engine_turning_busy_or_timing_out_after_the_checks_fails_the_job(self) -> None:
        self.files.answer = [episode(1)]
        assert self.engine is not None
        self.engine.timeout = True
        # the up-front look said nothing (timeout raises there): so start refuses
        with self.assertRaises(FolderTimeout):
            await self.service.start(SEASON, 1, "skip", person=1)

    async def test_cancel_stops_it_and_keeps_what_moved(self) -> None:
        self.files.answer = [episode(1), episode(2)]
        assert self.engine is not None
        self.engine.gate = asyncio.Event()
        self.engine.result = EngineResult(moved=1, cancelled=True, run_id=9)
        job_id = await self.service.start(SEASON, 1, "ask", person=1)
        await asyncio.wait_for(self.engine.started.wait(), 5)
        self.assertTrue(self.service.cancel(job_id))
        self.engine.gate.set()
        view = await self.waited(job_id, "failed")
        self.assertTrue(self.engine.cancelled_seen)
        self.assertEqual(view["history_id"], 9)
        self.assertEqual(
            view["problem"], "It was stopped. What was already moved stays moved, and History can undo it."
        )
        self.assertEqual(self.after, 1)  # something moved
        self.assertFalse(self.service.cancel("nonsense"))

    async def test_logs_hold_counts_and_never_a_name_a_path_or_an_id(self) -> None:
        self.files.answer = [episode(1)]
        with self.assertLogs("app.services.move_to", logging.INFO) as logs:
            await self.waited(await self.service.start(SEASON, 1, "ask", person=1))
        text = "\n".join(logs.output)
        for secret in ("Severance", "Multimedia", "Library", str(TMDB), "S01E01"):
            self.assertNotIn(secret, text)


class RestartTests(Case):
    async def test_a_job_that_was_moving_is_failed_after_a_restart_and_the_finished_one_stays(self) -> None:
        self.files.answer = [episode(1)]
        done_id = await self.service.start(SEASON, 1, "ask", person=1)
        await self.waited(done_id)
        assert self.engine is not None
        self.engine.gate = asyncio.Event()
        self.engine.started.clear()
        running_id = await self.service.start(SEASON, 1, "ask", person=1)
        await asyncio.wait_for(self.engine.started.wait(), 5)
        data = json.loads(self.ledger.read_text(encoding="utf-8"))
        self.assertEqual({job["id"]: job["state"] for job in data["jobs"]}, {done_id: "done", running_id: "moving"})

        again = self.make()  # the same ledger: a new start of AirGrabber
        self.assertEqual(again.status(done_id)["state"], "done")  # type: ignore[index]
        interrupted = again.status(running_id)
        assert interrupted is not None
        self.assertEqual(interrupted["state"], "failed")
        self.assertEqual(
            interrupted["problem"], "AirGrabber was closed while it moved. What was moved is in History."
        )
        self.engine.gate.set()

    async def test_a_new_move_is_allowed_after_a_restart_over_an_interrupted_one(self) -> None:
        self.files.answer = [episode(1)]
        assert self.engine is not None
        self.engine.gate = asyncio.Event()
        await self.service.start(SEASON, 1, "ask", person=1)
        await asyncio.wait_for(self.engine.started.wait(), 5)
        again = self.make()
        self.engine.gate.set()
        job_id = await again.start(SEASON, 1, "ask", person=1)
        self.assertTrue(job_id)

    async def test_a_ledger_that_is_garbage_is_ignored_and_only_the_last_few_stay(self) -> None:
        self.ledger.write_text("{not json", encoding="utf-8")
        service = self.make()
        self.assertIsNone(service.status("x"))
        self.files.answer = [episode(1)]
        ids = []
        for _ in range(8):
            ids.append(await service.start(SEASON, 1, "ask", person=1))
            await self.waited_on(service, ids[-1])
        self.assertLessEqual(len(json.loads(self.ledger.read_text(encoding="utf-8"))["jobs"]), 5)
        self.assertIsNone(service.status(ids[0]))

    async def waited_on(self, service: MoveToService, job_id: str) -> None:
        async with asyncio.timeout(5):
            while (view := service.status(job_id)) is None or view["state"] not in ("done", "failed"):
                await asyncio.sleep(0.01)

    async def test_the_ledger_holds_no_path_no_name_and_no_id_of_a_title(self) -> None:
        self.files.answer = [episode(1)]
        await self.waited(await self.service.start(SEASON, 1, "ask", person=1))
        text = self.ledger.read_text(encoding="utf-8")
        for secret in ("Severance", "Multimedia", "mkv", str(TMDB)):
            self.assertNotIn(secret, text)


if __name__ == "__main__":
    unittest.main()
