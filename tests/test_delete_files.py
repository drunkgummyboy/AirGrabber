"""Delete files (app/services/delete_files.py): what a look says per shelf, the refusals before anything moves, the marks
"deleted on purpose" written before MediaForge is asked and trimmed after, the job, and Deleted files (put back, for good,
"Empty now", the daily look). Fakes for the files and MediaForge's seam, a temporary database for the marks: never a NAS,
Plex or the owner's files."""

from __future__ import annotations

import asyncio
import json
import logging
import tempfile
import unittest
from datetime import UTC, datetime, timedelta
from pathlib import Path

from app.database import Database
from app.i18n import Language, set_language
from app.models import Episode, Show
from app.models.deleted import DeletedMark
from app.services.deleted_marks import PENDING_FOR, DeletedMarks
from app.services.delete_files import (
    CannotDelete,
    DeleteService,
    Deletion,
    Ended,
    Group,
    ItemLooked,
    ItemToDelete,
    Listing,
    NameTaken,
    NoLongerThere,
    NothingToDelete,
    PutBack,
)
from app.services.file_jobs import Job
from app.services.move_to import Busy, EngineBusy, FolderTimeout, ForgeStarting, PlaceTimeout, Playing
from app.services.move_files import Copy, Unit, What

NOW = datetime(2026, 12, 28, 12, tzinfo=UTC)
TMDB = 95396
SHOW = 77
DOWN = "\\\\nas\\Multimedia\\Downloaded and To See\\series"
LIB = "\\\\nas\\Multimedia\\Series"
DOWN_FILMS = "\\\\nas\\Multimedia\\Downloaded and To See\\movies"
GIB = 1024**3


def episode(number: int, *, watched: bool = False, plex: bool = False, down: bool = True, season: int = 1,
            end: int | None = None) -> Unit:
    copies = []
    if down:
        copies.append(Copy(f"{DOWN}\\Severance\\S{season:02d}E{number:02d}.mkv", "1080p", DOWN,
                           frozenset({"downloaded", "plex"} if plex else {"downloaded"})))
    elif plex:
        copies.append(Copy(f"{LIB}\\Severance\\S{season:02d}E{number:02d}.mkv", "1080p", LIB, frozenset({"plex"})))
    return Unit("episode", TMDB, season, number, end, tuple(copies), watched, frozenset({f"episode:{TMDB}:{season}:{number}"}))


def film(*, watched: bool = False, shelves: str = "downloaded", copies: int = 1) -> Unit:
    made = []
    for n in range(copies):
        made.append(Copy(f"{DOWN_FILMS}\\The Matrix\\m{n}.mkv", "4K", DOWN_FILMS, frozenset(shelves.split("+"))))
    return Unit("movie", 603, None, None, None, tuple(made), watched, frozenset({"movie:603"}))


class FakeFiles:
    def __init__(self) -> None:
        self.units: list[Unit] | None = []
        self.unreached = 0
        self.asked: list[tuple[What, int]] = []

    async def units_and_unreached(self, what: What, *, person: int) -> tuple[list[Unit], int] | None:
        self.asked.append((what, person))
        return None if self.units is None else (list(self.units), self.unreached)


class FakeEngine:
    def __init__(self) -> None:
        self.verdicts: dict[str, str] = {}  # path -> verdict (default "go")
        self.size = GIB
        self.busy_now = False
        self.timeout = False
        self.looked: list[list[ItemToDelete]] = []
        self.deleted: list[tuple[list[ItemToDelete], str, str]] = []
        self.gate: asyncio.Event | None = None
        self.started = asyncio.Event()
        self.result: Deletion | None = None
        self.raises: BaseException | None = None
        self.groups: list[Group] = []
        self.after_expire: list[Group] | None = None
        self.expired = Ended()
        self.ended_with: list[int | None] = []
        self.end_answer = Ended(ended=2, bytes=3 * GIB)
        self.restored: list[int] = []
        self.restore_answer = PutBack(restored=3)
        self.progress_steps: list[tuple[int, int, float]] = [(1, 2, 0.5)]
        self.cancelled_seen = False
        self.seen_marks: list[list[tuple[str, int, int | None, int | None, int]]] = []
        self.watch_marks: Database | None = None

    def busy(self) -> bool:
        return self.busy_now

    async def look(self, items: list[ItemToDelete]) -> list[ItemLooked]:
        if self.timeout:
            raise PlaceTimeout
        self.looked.append(list(items))
        return [ItemLooked(one, self.verdicts.get(one.path, "go"), 2, self.size) for one in items]

    async def delete(self, items, title, label, on_progress, cancel) -> Deletion:  # type: ignore[no-untyped-def]
        self.deleted.append((list(items), title, label))
        if self.watch_marks is not None:
            rows = await self.watch_marks.fetch_all(
                "SELECT kind, tmdb_id, season, episode, pending FROM deleted_marks WHERE ended_at IS NULL ORDER BY kind, season, episode"
            )
            self.seen_marks.append([(r["kind"], r["tmdb_id"], r["season"], r["episode"], r["pending"]) for r in rows])
        for step in self.progress_steps:
            on_progress(*step)
        self.started.set()
        if self.gate is not None:
            await self.gate.wait()
        self.cancelled_seen = cancel.is_set()
        if self.raises is not None:
            raise self.raises
        if self.result is not None:
            return self.result
        marks = tuple(
            DeletedMark(kind=i.kind, tmdb_id=i.tmdb_id, season=i.season, episode=i.episode, episode_end=i.episode_end)
            for i in items
        )
        return Deletion(deleted=2 * len(items), bytes=len(items) * self.size, group_id=42, run_id=9, titles=marks,
                        left=(LIB,))

    async def listing(self) -> Listing:
        groups = self.after_expire if self.after_expire is not None and self.expired_now else self.groups
        return Listing(tuple(groups), sum(g.bytes for g in groups))

    expired_now = False

    async def restore(self, group_id: int) -> PutBack:
        self.restored.append(group_id)
        return self.restore_answer

    async def end(self, group_id: int | None) -> Ended:
        self.ended_with.append(group_id)
        return self.end_answer

    async def expire(self) -> Ended:
        self.expired_now = True
        return self.expired


def group(group_id: int, *titles: DeletedMark, size: int = 5 * GIB) -> Group:
    return Group(group_id, "Severance (2022)", "Season 1", 14, size, NOW.timestamp(), (NOW + timedelta(days=30)).timestamp(),
                 tuple(titles))


class Case(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        set_language(Language.EN)
        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(tmp.cleanup)
        self.db = await Database.open(Path(tmp.name) / "a.db")
        self.addAsyncCleanup(self.db.close)
        await self.db.library.save_show(
            Show(id=SHOW, name="Severance", premiered="2022-02-18"),
            [Episode(id=700 + n, show_id=SHOW, season=1, number=n, airstamp=NOW - timedelta(days=9)) for n in range(1, 6)],
        )
        async with self.db.transaction() as conn:
            await conn.execute(
                "INSERT INTO folder_titles (kind, rating_key, title, show_id, tmdb_id) VALUES ('show', 'folder:show:1', 'x', ?, ?)",
                (SHOW, TMDB),
            )
        self.now = NOW
        self.marks = DeletedMarks(self.db.library, now=lambda: self.now)
        self.files = FakeFiles()
        self.engine = FakeEngine()
        self.engine.watch_marks = self.db
        self.playing = False
        self.engine_there = True
        self.finished: list[tuple[Job, int]] = []
        self.changed: list[tuple[str, ...]] = []
        self.ledger = Path(tmp.name) / "delete-files.json"
        self.service = self.make()
        self.addAsyncCleanup(self.service.aclose)

    def make(self) -> DeleteService:
        async def title_of(what: What) -> str:
            return "Severance (2022)" if what.kind != "movie" else "The Matrix (1999)"

        return DeleteService(
            self.files, lambda: self.engine if self.engine_there else None, lambda unit: self.playing, self.marks,
            title_of=title_of, on_finished=lambda job, person: self.finished.append((job, person)),
            after_change=self.changed.append, ledger=self.ledger,
        )

    async def finish(self, job_id: str) -> dict:  # type: ignore[type-arg]
        for _ in range(500):
            status = self.service.status(job_id)
            assert status is not None
            if status["state"] in ("done", "failed"):
                return status
            await asyncio.sleep(0.005)
        raise AssertionError("the job never ended")

    async def stored(self) -> list[tuple[str, int, int | None, int | None, int]]:
        rows = await self.db.fetch_all(
            "SELECT kind, tmdb_id, season, episode, pending FROM deleted_marks WHERE ended_at IS NULL ORDER BY kind, season, episode"
        )
        return [(r["kind"], r["tmdb_id"], r["season"], r["episode"], r["pending"]) for r in rows]


def _boom(*_args: object) -> None:
    raise ZeroDivisionError


SEASON = What("season", TMDB, season=1)


class LookTests(Case):
    async def test_files_and_bytes_per_shelf_for_the_watched_ones_and_for_all(self) -> None:
        self.files.units = [episode(1, watched=True), episode(2, watched=True, plex=True), episode(3, plex=True, down=False)]
        reply = await self.service.look(SEASON, person=1)
        every = {"files": 3, "watched": 2, "all": 3, "bytes": 3 * GIB, "bytes_watched": 2 * GIB, "bytes_all": 3 * GIB}
        self.assertEqual(reply["both"], every)
        self.assertEqual(reply["downloaded"], {**every, "files": 2, "all": 2, "bytes": 2 * GIB, "bytes_all": 2 * GIB})
        self.assertEqual(reply["plex"], {**every, "files": 2, "watched": 1, "all": 2, "bytes": 2 * GIB,
                                         "bytes_watched": GIB, "bytes_all": 2 * GIB})
        self.assertEqual((reply["not_reached"], reply["playing"], reply["nothing"]), (0, False, None))

    async def test_an_episode_look_says_which_one_it_is_a_double_episode_both(self) -> None:
        one = What("episode", TMDB, season=1, episode=4)
        self.files.units = [episode(3, end=4)]
        self.assertEqual((await self.service.look(one, person=1))["label"], "S01E03-E04")
        self.files.units = [episode(4)]
        self.assertEqual((await self.service.look(one, person=1))["label"], "S01E04")
        self.files.units = []
        self.assertEqual((await self.service.look(one, person=1))["label"], "")

    async def test_the_look_of_anything_but_an_episode_has_no_label(self) -> None:
        self.files.units = [episode(1), episode(2)]
        self.assertEqual((await self.service.look(SEASON, person=1))["label"], "")
        self.assertEqual((await self.service.look(What("show", TMDB), person=1))["label"], "")
        self.files.units = [film()]
        self.assertEqual((await self.service.look(What("movie", 603), person=1))["label"], "")

    async def test_watched_is_what_files_and_bytes_say_when_that_is_asked(self) -> None:
        self.files.units = [episode(1, watched=True), episode(2)]
        reply = await self.service.look(What("season", TMDB, season=1, which="watched"), person=1)
        self.assertEqual(
            reply["downloaded"], {"files": 1, "watched": 1, "all": 2, "bytes": GIB, "bytes_watched": GIB, "bytes_all": 2 * GIB}
        )

    async def test_a_shelf_with_no_file_of_the_title_is_absent_and_both_needs_two(self) -> None:
        self.files.units = [episode(1)]
        reply = await self.service.look(SEASON, person=1)
        self.assertEqual(sorted(k for k in reply if k in ("downloaded", "plex", "both")), ["downloaded"])
        self.files.units = [episode(1, plex=True, down=False), episode(2)]
        reply = await self.service.look(SEASON, person=1)
        self.assertEqual(sorted(k for k in reply if k in ("downloaded", "plex", "both")), ["both", "downloaded", "plex"])

    async def test_every_copy_goes_a_film_with_two_qualities_is_two_files(self) -> None:
        self.files.units = [film(copies=2)]
        reply = await self.service.look(What("movie", 603), person=1)
        self.assertEqual((reply["downloaded"]["files"], reply["downloaded"]["bytes"]), (2, 2 * GIB))

    async def test_a_file_that_is_gone_or_outside_or_on_another_drive_is_not_counted(self) -> None:
        self.files.units = [episode(1), episode(2), episode(3), episode(4)]
        self.engine.verdicts = {
            episode(2).copies[0].path: "missing", episode(3).copies[0].path: "outside",
            episode(4).copies[0].path: "other_drive",
        }
        reply = await self.service.look(SEASON, person=1)
        self.assertEqual(reply["downloaded"]["files"], 1)

    async def test_what_plex_has_that_this_pc_cannot_reach_is_counted_and_playing_is_said(self) -> None:
        self.files.units = [episode(1)]
        self.files.unreached = 3
        self.playing = True
        reply = await self.service.look(SEASON, person=1)
        self.assertEqual((reply["not_reached"], reply["playing"]), (3, True))

    async def test_one_sentence_says_why_when_nothing_would_go(self) -> None:
        self.files.units = []
        self.assertEqual((await self.service.look(SEASON, person=1))["nothing"], "AirGrabber has no files of this to delete.")
        self.files.unreached = 2
        self.assertIn("None of its files can be reached", (await self.service.look(SEASON, person=1))["nothing"])
        self.files.unreached = 0
        self.files.units = [episode(1), episode(2)]
        said = await self.service.look(What("season", TMDB, season=1, which="watched"), person=1)
        self.assertIn("haven't watched any of it", said["nothing"])
        self.engine.verdicts = {episode(n).copies[0].path: "other_drive" for n in (1, 2)}
        self.assertIn("same drive", (await self.service.look(SEASON, person=1))["nothing"])

    async def test_a_share_that_does_not_answer_is_a_timeout_and_mediaforge_not_there_a_refusal(self) -> None:
        self.files.units = None
        with self.assertRaises(FolderTimeout):
            await self.service.look(SEASON, person=1)
        self.files.units = [episode(1)]
        self.engine.timeout = True
        with self.assertRaises(FolderTimeout):
            await self.service.look(SEASON, person=1)
        self.engine.timeout = False
        self.engine_there = False
        with self.assertRaises(ForgeStarting):
            await self.service.look(SEASON, person=1)

    async def test_a_title_with_no_file_needs_no_mediaforge_and_the_person_asked_is_passed_on(self) -> None:
        self.engine_there = False
        self.files.units = []
        reply = await self.service.look(SEASON, person=7)
        self.assertEqual(self.files.asked, [(SEASON, 7)])
        self.assertIsNotNone(reply["nothing"])


class StartRefusalTests(Case):
    async def refused(self, what: What = SEASON, shelf: str = "downloaded") -> type[BaseException]:
        try:
            await self.service.start(what, shelf, person=1)
        except (NothingToDelete, CannotDelete, Playing, Busy, FolderTimeout, ForgeStarting) as refusal:
            return type(refusal)
        raise AssertionError("it was not refused")

    async def test_each_refusal_comes_before_anything_is_marked_or_moved(self) -> None:
        self.files.units = []
        self.assertIs(await self.refused(), NothingToDelete)
        self.files.units = [episode(1)]
        self.assertIs(await self.refused(shelf="plex"), NothingToDelete)  # none on that shelf
        self.assertIs(await self.refused(What("season", TMDB, season=1, which="watched")), NothingToDelete)
        self.playing = True
        self.assertIs(await self.refused(), Playing)
        self.playing = False
        self.engine.busy_now = True
        self.assertIs(await self.refused(), Busy)
        self.engine.busy_now = False
        self.engine_there = False
        self.assertIs(await self.refused(), ForgeStarting)
        self.engine_there = True
        self.engine.timeout = True
        self.assertIs(await self.refused(), FolderTimeout)
        self.engine.timeout = False
        self.files.units = None
        self.assertIs(await self.refused(), FolderTimeout)
        self.files.units = [episode(1)]
        self.engine.verdicts = {episode(1).copies[0].path: "other_drive"}
        self.assertIs(await self.refused(), CannotDelete)
        self.engine.verdicts = {episode(1).copies[0].path: "missing"}
        self.assertIs(await self.refused(), NothingToDelete)
        self.assertEqual(await self.stored(), [])
        self.assertEqual(self.engine.deleted, [])
        self.assertEqual(self.finished, [])

    async def test_a_second_delete_while_one_runs_is_busy(self) -> None:
        self.files.units = [episode(1), episode(2)]
        self.engine.gate = asyncio.Event()
        job = await self.service.start(SEASON, "downloaded", person=1)
        await self.engine.started.wait()
        self.assertIs(await self.refused(), Busy)
        self.engine.gate.set()
        await self.finish(job)

    async def test_an_unknown_shelf_is_a_mistake_not_a_refusal(self) -> None:
        with self.assertRaises(ValueError):
            await self.service.start(SEASON, "elsewhere", person=1)


class TheJobTests(Case):
    async def test_a_delete_marks_first_then_moves_every_copy_on_the_shelf_and_ends_done(self) -> None:
        self.files.units = [episode(1, watched=True), episode(2, plex=True), episode(3, plex=True, down=False)]
        job = await self.service.start(SEASON, "downloaded", person=4)
        status = await self.finish(job)
        [(items, title, label)] = self.engine.deleted
        self.assertEqual([i.path for i in items], [episode(1).copies[0].path, episode(2).copies[0].path])
        self.assertEqual((title, label), ("Severance (2022)", "Season 1"))
        self.assertEqual(self.engine.seen_marks, [[("episode", TMDB, 1, 1, 1), ("episode", TMDB, 1, 2, 1)]])  # pending, before
        self.assertEqual(await self.stored(), [("episode", TMDB, 1, 1, 0), ("episode", TMDB, 1, 2, 0)])  # settled after
        self.assertEqual(
            status,
            {"state": "done", "done": 2, "total": 2, "percent": 100, "problem": None, "history_id": 9, "deleted_id": "42"},
        )
        self.assertEqual([(j.title, j.moved, j.bytes, p) for j, p in self.finished], [("Severance (2022)", 4, 2 * GIB, 4)])
        self.assertEqual(self.changed, [(LIB,)])

    async def test_the_shelf_decides_which_copies_go_and_a_shared_file_goes_from_either(self) -> None:
        self.files.units = [episode(1, plex=True), episode(2, plex=True, down=False)]
        await self.finish(await self.service.start(SEASON, "plex", person=1))
        [(items, _t, _l)] = self.engine.deleted
        self.assertEqual(len(items), 2)  # E01 is on both shelves: asking for Plex takes the downloaded copy too
        self.engine.deleted.clear()
        await self.finish(await self.service.start(SEASON, "downloaded", person=1))
        self.assertEqual(len(self.engine.deleted[0][0]), 1)

    async def test_only_the_watched_ones_when_that_is_asked_and_the_label_says_how_many(self) -> None:
        self.files.units = [episode(1, watched=True), episode(2), episode(3, watched=True)]
        await self.finish(await self.service.start(What("show", TMDB, which="watched"), "downloaded", person=1))
        [(items, _t, label)] = self.engine.deleted
        self.assertEqual(len(items), 2)
        self.assertEqual(label, "2 episodes")
        self.assertEqual([m[3] for m in await self.stored()], [1, 3])

    async def test_the_label_of_one_episode_a_whole_show_and_a_film(self) -> None:
        self.files.units = [episode(3)]
        await self.finish(await self.service.start(What("episode", TMDB, season=1, episode=3), "downloaded", person=1))
        self.assertEqual(self.engine.deleted[-1][2], "S01E03")
        await self.finish(await self.service.start(What("show", TMDB), "downloaded", person=1))
        self.assertEqual(self.engine.deleted[-1][2], "")
        self.files.units = [film()]
        await self.finish(await self.service.start(What("movie", 603), "downloaded", person=1))
        self.assertEqual((self.engine.deleted[-1][1], self.engine.deleted[-1][2]), ("The Matrix (1999)", ""))

    async def test_two_copies_of_a_film_are_one_mark(self) -> None:
        self.files.units = [film(copies=2)]
        await self.finish(await self.service.start(What("movie", 603), "downloaded", person=1))
        self.assertEqual(await self.stored(), [("movie", 603, None, None, 0)])

    async def test_a_file_mediaforge_would_not_take_is_not_marked_and_not_sent(self) -> None:
        self.files.units = [episode(1), episode(2)]
        self.engine.verdicts = {episode(2).copies[0].path: "outside"}
        await self.finish(await self.service.start(SEASON, "downloaded", person=1))
        self.assertEqual([i.path for i in self.engine.deleted[0][0]], [episode(1).copies[0].path])
        self.assertEqual([m[3] for m in await self.stored()], [1])

    async def test_marks_are_trimmed_to_what_really_went_aside(self) -> None:
        self.files.units = [episode(1), episode(2)]
        self.engine.result = Deletion(
            deleted=2, bytes=GIB, group_id=5, run_id=1, failed=("One file couldn't go.",),
            titles=(DeletedMark(kind="episode", tmdb_id=TMDB, season=1, episode=1),),
        )
        status = await self.finish(await self.service.start(SEASON, "downloaded", person=1))
        self.assertEqual(await self.stored(), [("episode", TMDB, 1, 1, 0)])
        self.assertEqual((status["state"], status["problem"]), ("done", "One file couldn't go."))

    async def test_nothing_moved_takes_every_mark_away_and_says_so(self) -> None:
        self.files.units = [episode(1)]
        self.engine.result = Deletion(deleted=0, failed=("It isn't on the same drive.",))
        status = await self.finish(await self.service.start(SEASON, "downloaded", person=1))
        self.assertEqual(await self.stored(), [])
        self.assertEqual((status["state"], status["problem"], status["deleted_id"]), ("failed", "It isn't on the same drive.", None))
        self.assertEqual(self.changed, [])  # nothing changed

    async def test_a_busy_or_sleeping_engine_takes_the_marks_away(self) -> None:
        self.files.units = [episode(1)]
        for raised, word in ((EngineBusy(), "busy"), (PlaceTimeout(), "answer")):
            self.engine.raises = raised
            status = await self.finish(await self.service.start(SEASON, "downloaded", person=1))
            self.assertEqual(status["state"], "failed")
            self.assertIn(word, status["problem"])
            self.assertEqual(await self.stored(), [], word)

    async def test_a_crash_keeps_the_marks_pending_and_the_log_says_only_its_kind(self) -> None:
        self.files.units = [episode(1)]
        self.engine.raises = RuntimeError("C:\\secret\\path.mkv")
        with self.assertLogs("app.services.delete_files", logging.INFO) as logs:
            status = await self.finish(await self.service.start(SEASON, "downloaded", person=1))
        self.assertEqual(status["state"], "failed")
        self.assertEqual([m[4] for m in await self.stored()], [1])  # pending: the daily look settles it
        self.assertNotIn("secret", "\n".join(logs.output))

    async def test_a_stop_keeps_what_went_aside_and_lets_the_person_put_it_back(self) -> None:
        self.files.units = [episode(1), episode(2)]
        self.engine.gate = asyncio.Event()
        job = await self.service.start(SEASON, "downloaded", person=1)
        await self.engine.started.wait()
        self.assertTrue(self.service.cancel(job))
        self.engine.result = Deletion(
            deleted=2, bytes=GIB, group_id=8, cancelled=True,
            titles=(DeletedMark(kind="episode", tmdb_id=TMDB, season=1, episode=1),),
        )
        self.engine.gate.set()
        status = await self.finish(job)
        self.assertTrue(self.engine.cancelled_seen)
        self.assertEqual((status["state"], status["deleted_id"]), ("failed", "8"))
        self.assertIn("put it back", status["problem"])
        self.assertEqual([m[3] for m in await self.stored()], [1])
        self.assertFalse(self.service.cancel(job))  # not running any more
        self.assertFalse(self.service.cancel("nonsense"))

    async def test_progress_is_read_while_it_runs_and_an_unknown_job_is_none(self) -> None:
        self.files.units = [episode(1), episode(2)]
        self.engine.gate = asyncio.Event()
        job = await self.service.start(SEASON, "downloaded", person=1)
        await self.engine.started.wait()
        status = self.service.status(job)
        assert status is not None
        self.assertEqual((status["state"], status["done"], status["total"], status["percent"]), ("moving", 1, 2, 50))
        self.engine.gate.set()
        await self.finish(job)
        self.assertIsNone(self.service.status("nonsense"))

    async def test_a_notice_that_fails_never_undoes_the_delete(self) -> None:
        self.files.units = [episode(1)]
        service = DeleteService(
            self.files, lambda: self.engine, lambda unit: False, self.marks,
            on_finished=_boom, after_change=_boom,
        )
        self.addAsyncCleanup(service.aclose)
        job = await service.start(SEASON, "downloaded", person=1)
        for _ in range(300):
            status = service.status(job) or {}
            if status.get("state") == "done":
                break
            await asyncio.sleep(0.005)
        self.assertEqual(status["state"], "done")

    async def test_a_restart_turns_a_job_that_was_cut_short_into_failed_with_nothing_but_numbers_kept(self) -> None:
        self.files.units = [episode(1)]
        self.engine.gate = asyncio.Event()
        await self.service.start(SEASON, "downloaded", person=1)
        await self.engine.started.wait()
        text = self.ledger.read_text(encoding="utf-8")
        self.assertNotIn("Severance", text)
        self.assertNotIn("nas", text)
        again = self.make()
        self.addAsyncCleanup(again.aclose)
        [row] = json.loads(text)["jobs"]
        status = again.status(row["id"])
        assert status is not None
        self.assertEqual(status["state"], "failed")
        self.assertIn("closed while it deleted", status["problem"])
        self.engine.gate.set()


class GroupsTests(Case):
    async def test_the_list_says_each_delete_with_its_times_in_utc(self) -> None:
        self.engine.groups = [group(42), group(41, size=GIB)]
        reply = await self.service.listing()
        self.assertEqual(reply["keep_days"], 30)
        self.assertEqual(reply["bytes"], 6 * GIB)
        self.assertEqual(
            reply["items"][0],
            {"id": "42", "title": "Severance (2022)", "label": "Season 1", "files": 14, "bytes": 5 * GIB,
             "deleted_at": "2026-12-28T12:00:00Z", "gone_on": "2027-01-27T12:00:00Z"},
        )

    async def test_for_good_asks_mediaforge_for_that_group_only_and_says_what_it_did(self) -> None:
        self.engine.groups = [group(42), group(7)]
        self.engine.end_answer = Ended(ended=12, bytes=GIB, kept=2)
        self.assertEqual(await self.service.end_group(7), {"files": 12, "bytes": GIB, "left": 2})
        self.assertEqual(self.engine.ended_with, [7])

    async def test_a_group_id_that_is_not_a_whole_number_of_a_group_never_reaches_mediaforge(self) -> None:
        """`end(None)` is "Empty now": nothing a group's route says may become it."""
        self.engine.groups = [group(42)]
        for bad in (None, 0, -1, 43, True, "42", "", 4.2):
            with self.assertRaises(NoLongerThere, msg=repr(bad)):
                await self.service.end_group(bad)  # type: ignore[arg-type]
        self.assertEqual(self.engine.ended_with, [])  # not once

    async def test_true_is_not_the_group_one(self) -> None:
        self.engine.groups = [group(1)]
        with self.assertRaises(NoLongerThere):
            await self.service.end_group(True)
        with self.assertRaises(NoLongerThere):
            await self.service.restore(True)
        self.assertEqual((self.engine.ended_with, self.engine.restored), ([], []))

    async def test_empty_now_is_the_only_road_to_everything_and_takes_no_argument(self) -> None:
        self.engine.groups = []
        await self.service.empty_now()
        self.assertEqual(self.engine.ended_with, [None])

    async def test_nothing_ended_and_nothing_kept_is_no_longer_there_but_a_doubt_is_an_answer(self) -> None:
        self.engine.groups = [group(42)]
        self.engine.end_answer = Ended()
        with self.assertRaises(NoLongerThere):
            await self.service.end_group(42)
        self.engine.end_answer = Ended(why="share")  # the folder stopped answering: a normal answer, nothing deleted
        self.assertEqual(await self.service.end_group(42), {"files": 0, "bytes": 0, "left": 0})
        self.engine.end_answer = Ended(ended=3, kept=9, why="share")  # part ended, the rest kept
        self.assertEqual(await self.service.empty_now(), {"files": 3, "bytes": 0, "left": 9})

    async def test_a_busy_or_sleeping_mediaforge_is_said_and_not_there_is_forge_starting(self) -> None:
        self.engine.groups = [group(42)]
        engine = self.engine

        async def busy(group_id: int | None) -> Ended:
            raise EngineBusy

        async def asleep(group_id: int | None) -> Ended:
            raise PlaceTimeout

        engine.end = busy  # type: ignore[method-assign]
        with self.assertRaises(Busy):
            await self.service.end_group(42)
        engine.end = asleep  # type: ignore[method-assign]
        with self.assertRaises(FolderTimeout):
            await self.service.empty_now()
        self.engine_there = False
        for call in (self.service.listing, self.service.empty_now):
            with self.assertRaises(ForgeStarting):
                await call()

    async def test_a_put_back_ends_the_marks_of_what_came_back_and_only_those(self) -> None:
        self.files.units = [episode(1), episode(2)]
        await self.finish(await self.service.start(SEASON, "downloaded", person=1))
        self.engine.groups = [group(42)]
        self.engine.restore_answer = PutBack(
            restored=3, taken=1, message="1 file couldn't be put back.",
            titles=(DeletedMark(kind="episode", tmdb_id=TMDB, season=1, episode=1),),
        )
        self.changed.clear()
        self.assertEqual(
            await self.service.restore(42), {"restored": 3, "taken": 1, "missing": 0, "problem": "1 file couldn't be put back."}
        )
        self.assertEqual([m[3] for m in await self.stored()], [2])
        self.assertEqual(self.changed, [()])

    async def test_a_put_back_of_a_group_that_is_unknown_never_reaches_mediaforge(self) -> None:
        self.engine.groups = [group(42)]
        for bad in (0, -3, 7, True):
            with self.assertRaises(NoLongerThere):
                await self.service.restore(bad)
        self.assertEqual(self.engine.restored, [])

    async def test_nothing_put_back_because_every_name_is_taken_keeps_the_marks(self) -> None:
        self.files.units = [episode(1)]
        await self.finish(await self.service.start(SEASON, "downloaded", person=1))
        self.engine.groups = [group(42)]
        self.engine.restore_answer = PutBack(taken=2, message="2 files couldn't be put back.")
        with self.assertRaises(NameTaken) as caught:
            await self.service.restore(42)
        self.assertEqual(caught.exception.taken, 2)
        self.assertEqual(len(await self.stored()), 1)
        self.engine.restore_answer = PutBack()
        with self.assertRaises(NoLongerThere):
            await self.service.restore(42)

    async def test_a_put_back_by_a_road_of_mediaforges_own_ends_the_marks_too(self) -> None:
        self.files.units = [episode(1), episode(2)]
        await self.finish(await self.service.start(SEASON, "downloaded", person=1))
        self.changed.clear()
        self.service.put_back_by_forge((DeletedMark(kind="episode", tmdb_id=TMDB, season=1, episode=2),))
        await self.service.aclose()
        self.assertEqual([m[3] for m in await self.stored()], [1])
        self.assertEqual(self.changed, [()])


class TheDailyLookTests(Case):
    async def test_it_asks_mediaforge_to_end_what_is_due_then_writes_the_marks_of_what_is_left(self) -> None:
        held = (DeletedMark(kind="episode", tmdb_id=TMDB, season=1, episode=4), DeletedMark(kind="movie", tmdb_id=603))
        self.engine.groups = [group(41), group(42, *held)]
        self.engine.after_expire = [group(42, *held)]
        self.engine.expired = Ended(ended=5, bytes=GIB)
        self.assertTrue(await self.service.daily())
        self.assertEqual(self.changed, [()])
        self.assertEqual(
            await self.stored(), [("episode", TMDB, 1, 4, 0), ("movie", 603, None, None, 0)]
        )

    async def test_nothing_changed_tells_nobody_and_a_stale_pending_mark_is_settled(self) -> None:
        self.files.units = [episode(1)]
        self.engine.raises = RuntimeError("x")
        await self.finish(await self.service.start(SEASON, "downloaded", person=1))
        self.engine.raises = None
        self.assertEqual([m[4] for m in await self.stored()], [1])
        self.now = NOW + PENDING_FOR + timedelta(minutes=5)
        self.engine.groups = []  # nothing went aside: the crashed job's mark goes
        self.assertFalse(await self.service.daily())
        self.assertEqual(await self.stored(), [])
        self.assertEqual(self.changed, [])

    async def test_without_mediaforge_it_does_nothing(self) -> None:
        self.engine_there = False
        self.assertFalse(await self.service.daily())


if __name__ == "__main__":
    unittest.main()
