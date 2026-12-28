"""The adapter between Delete files and MediaForge (app/services/delete_forge.py) over MediaForge's real seam
(`DeletedFiles`) in temporary folders: the types cross over, the refusals keep their meaning, and a group's end never turns
into "Empty now". Nothing outside the test's temporary folders is touched."""

from __future__ import annotations

import asyncio
import tempfile
import unittest
from pathlib import Path
from typing import Any

from app.database import Database
from app.i18n import Language, set_language
from app.models.deleted import DeletedMark
from app.services.delete_files import DeleteService, Ended, ItemToDelete
from app.services.delete_forge import ForgeDeleter, forge_deleter
from app.services.deleted_marks import DeletedMarks
from app.services.move_files import Copy, Unit, What
from app.services.move_to import EngineBusy, PlaceTimeout
from tests.forge.core.test_deleted import FILM, DeleteCase


class Adapter(DeleteCase):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        set_language(Language.EN)
        self.engine = ForgeDeleter(self.deleted, self.lock.locked)

    async def age(self) -> None:
        """A daily look on each of 29 days, one that sees the group due, then the one that may end it (MediaForge's own
        guards: 30 days, due twice, enough looks): the clock is the seam's."""
        for day in range(1, 30):
            self.now = 1_800_000_000.0 + day * 86400
            await self.engine.expire()
        self.now = 1_800_000_000.0 + 30 * 86400 + 60
        self.assertEqual((await self.engine.expire()).ended, 0)  # seen due
        self.now += 21 * 3600

    def to_delete(self, path: Path, *, movie: bool = True, season: int | None = 1, episode: int | None = 1) -> ItemToDelete:
        if movie:
            return ItemToDelete(str(path), str(self.movies), "movie", 8, None, None, None)
        return ItemToDelete(str(path), str(self.series), "episode", 8, season, episode, None)


class CrossingTests(Adapter):
    async def test_a_look_says_what_would_go_per_path(self) -> None:
        video = self.film()
        gone = self.movies / "Nothing (2000)" / "Nothing (2000).mkv"
        looks = await self.engine.look([self.to_delete(video), self.to_delete(gone)])
        self.assertEqual([(Path(one.item.path).name, one.verdict) for one in looks],
                         [(f"{FILM}.mkv", "go"), ("Nothing (2000).mkv", "missing")])
        self.assertEqual((looks[0].files, looks[0].bytes), (3, len(b"video-bytes") + len(b"subs") + len(b"<nfo/>")))
        self.assertTrue(video.exists())  # looking moves nothing

    async def test_a_delete_crosses_with_ids_marks_and_the_folders_that_lost_files(self) -> None:
        video = self.film()
        seen: list[tuple[int, int, float]] = []
        result = await self.engine.delete(
            [self.to_delete(video)], FILM, "", lambda done, total, fraction: seen.append((done, total, fraction)),
            asyncio.Event(),
        )
        self.assertFalse(video.exists())
        self.assertEqual((result.deleted, result.cancelled, result.failed), (3, False, ()))
        self.assertIsNotNone(result.group_id)
        self.assertIsNotNone(result.run_id)
        self.assertEqual(result.titles, (DeletedMark(kind="movie", tmdb_id=8),))
        self.assertEqual(result.left, (str(self.movies),))
        self.assertTrue(seen)

    async def test_an_episodes_mark_carries_its_numbers(self) -> None:
        video = self.episode(3)
        result = await self.engine.delete([self.to_delete(video, movie=False, episode=3)], "VisionQuest", "S01E03",
                                          lambda *_: None, asyncio.Event())
        self.assertEqual(result.titles, (DeletedMark(kind="episode", tmdb_id=8, season=1, episode=3),))

    async def test_the_list_put_back_and_end_cross_over_too(self) -> None:
        video = self.film()
        result = await self.engine.delete([self.to_delete(video)], FILM, "", lambda *_: None, asyncio.Event())
        listing = await self.engine.listing()
        [group] = listing.items
        self.assertEqual((group.id, group.title, group.files, group.titles), (result.group_id, FILM, 3,
                                                                               (DeletedMark(kind="movie", tmdb_id=8),)))
        self.assertEqual(listing.bytes, result.bytes)
        back = await self.engine.restore(group.id)
        self.assertEqual((back.restored, back.taken, back.missing), (3, 0, 0))
        self.assertEqual(back.titles, (DeletedMark(kind="movie", tmdb_id=8),))
        self.assertTrue(video.exists())
        self.assertEqual((await self.engine.listing()).items, ())

    async def test_ending_one_group_ends_that_group_only_and_none_ends_all(self) -> None:
        first = self.film("Dune (2021)")
        second = self.film("Arrival (2016)")
        a = await self.engine.delete([self.to_delete(first)], "Dune", "", lambda *_: None, asyncio.Event())
        await self.engine.delete([self.to_delete(second)], "Arrival", "", lambda *_: None, asyncio.Event())
        ended = await self.engine.end(a.group_id)
        self.assertEqual((ended.ended, ended.kept), (3, 0))
        left = (await self.engine.listing()).items
        self.assertEqual([g.title for g in left], ["Arrival"])  # the other group is still there
        everything = await self.engine.end(None)
        self.assertEqual(everything.ended, 3)
        self.assertEqual((await self.engine.listing()).items, ())

    async def test_expire_ends_only_what_is_old_enough(self) -> None:
        await self.engine.delete([self.to_delete(self.film())], FILM, "", lambda *_: None, asyncio.Event())
        self.assertEqual((await self.engine.expire()).ended, 0)
        await self.age()
        self.assertEqual((await self.engine.expire()).ended, 3)


class RefusalTests(Adapter):
    async def test_busy_is_said_by_the_lock_and_a_delete_meeting_it_is_an_engine_busy(self) -> None:
        video = self.film()
        self.assertFalse(self.engine.busy())
        await self.lock.acquire()
        try:
            self.assertTrue(self.engine.busy())
            with self.assertRaises(EngineBusy):
                await self.engine.delete([self.to_delete(video)], FILM, "", lambda *_: None, asyncio.Event())
            with self.assertRaises(EngineBusy):
                await self.engine.end(None)
            with self.assertRaises(EngineBusy):
                await self.engine.restore(1)
            self.assertEqual((await self.engine.expire()).why, "busy")  # the daily look never raises
        finally:
            self.lock.release()
        self.assertTrue(video.exists())

    async def test_a_share_that_does_not_answer_is_a_place_timeout(self) -> None:
        async def never(*_args: Any) -> Any:
            raise deleted_module_timeout()

        from app.forge.core.move_to import PlaceNotAnswering

        def deleted_module_timeout() -> Exception:
            return PlaceNotAnswering()

        self.deleted.look = never  # type: ignore[method-assign, assignment]
        self.deleted.delete = never  # type: ignore[method-assign, assignment]
        self.deleted.restore = never  # type: ignore[method-assign, assignment]
        self.deleted.end = never  # type: ignore[method-assign, assignment]
        with self.assertRaises(PlaceTimeout):
            await self.engine.look([self.to_delete(self.film())])
        with self.assertRaises(PlaceTimeout):
            await self.engine.delete([self.to_delete(self.film())], FILM, "", lambda *_: None, asyncio.Event())
        with self.assertRaises(PlaceTimeout):
            await self.engine.restore(1)
        with self.assertRaises(PlaceTimeout):
            await self.engine.end(1)


class OnlyNoneIsEverythingTests(Adapter):
    async def test_the_adapter_hands_on_exactly_what_it_was_given(self) -> None:
        asked: list[int | None] = []

        async def spy(group_id: int | None = None) -> Any:
            asked.append(group_id)
            from app.forge.core.deleted import EndResult

            return EndResult()

        self.deleted.end = spy  # type: ignore[method-assign]
        await self.engine.end(5)
        await self.engine.end(None)
        self.assertEqual(asked, [5, None])


class WithTheServiceTests(Adapter):
    """The service over the real seam, with the real marks: a film goes aside, its marks settle, a put-back takes them off."""

    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(tmp.cleanup)
        self.air = await Database.open(Path(tmp.name) / "a.db")
        self.addAsyncCleanup(self.air.close)
        self.marks = DeletedMarks(self.air.library)
        self.video = self.film()

        class Files:
            def __init__(self, case: WithTheServiceTests) -> None:
                self.case = case

            async def units_and_unreached(self, what: What, *, person: int) -> tuple[list[Unit], int] | None:
                copy = Copy(str(self.case.video), "1080p", str(self.case.movies), frozenset({"downloaded"}))
                return [Unit("movie", 8, None, None, None, (copy,), False, frozenset({"movie:8"}))], 0

        self.service = DeleteService(
            Files(self), lambda: self.engine, lambda unit: False, self.marks,
            ledger=Path(tmp.name) / "delete-files.json",
        )
        self.addAsyncCleanup(self.service.aclose)

    async def stored(self) -> list[tuple[str, int, int]]:
        rows = await self.air.fetch_all("SELECT kind, tmdb_id, pending FROM deleted_marks WHERE ended_at IS NULL")
        return [(r["kind"], r["tmdb_id"], r["pending"]) for r in rows]

    async def test_a_film_goes_aside_is_marked_and_comes_back_unmarked(self) -> None:
        job = await self.service.start(What("movie", 8), "downloaded", person=1)
        for _ in range(400):
            status = self.service.status(job) or {}
            if status.get("state") in ("done", "failed"):
                break
            await asyncio.sleep(0.01)
        self.assertEqual(status["state"], "done")
        self.assertFalse(self.video.exists())
        self.assertEqual(await self.stored(), [("movie", 8, 0)])
        [group] = (await self.service.listing())["items"]
        self.assertEqual((group["title"], group["files"]), ("A title from your library", 3))
        back = await self.service.restore(int(group["id"]))
        self.assertEqual(back["restored"], 3)
        self.assertTrue(self.video.exists())
        self.assertEqual(await self.stored(), [])

    async def test_the_daily_look_ends_what_is_thirty_days_old_and_keeps_the_marks(self) -> None:
        job = await self.service.start(What("movie", 8), "downloaded", person=1)
        for _ in range(400):
            if (self.service.status(job) or {}).get("state") == "done":
                break
            await asyncio.sleep(0.01)
        await self.age()
        self.assertTrue(await self.service.daily())
        self.assertEqual((await self.service.listing())["items"], [])
        self.assertEqual(await self.stored(), [("movie", 8, 0)])  # gone for good: still deleted on purpose


class NoForgeTests(unittest.TestCase):
    def test_no_engine_before_mediaforge_runs(self) -> None:
        class Runtime:
            services = None

        self.assertIsNone(forge_deleter(Runtime())())  # type: ignore[arg-type]


if __name__ == "__main__":
    unittest.main()
