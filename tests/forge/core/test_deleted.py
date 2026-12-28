"""MediaForge's "Delete files" (app/forge/core/deleted.py): the move aside, the way back and, above
all, the end: the only code of MediaForge that removes a person's video for good. Every guard of the
end has its own test here; none touches anything outside the test's temporary folders."""

from __future__ import annotations

import asyncio
import errno
import logging
import os
import threading
import time
from pathlib import Path
from typing import Any
from unittest import mock

from app.forge.core import deleted as deleted_module
from app.forge.core import duplicates, fsops
from app.forge.core.deleted import (
    DeleteItem,
    DeletedFiles,
    DeleteRequest,
    TitleMark,
    Verdict,
    deleted_folder,
    deleted_target,
    is_aside_path,
)
from app.forge.core.executor import Executor
from app.forge.core.move_to import MoveBusy, PlaceNotAnswering
from app.forge.core.undo import UndoService
from app.forge.db.deleted import DeletedRepo
from app.forge.models.history import OpKind, RunSource, UndoState
from app.forge.models.media import MediaKind
from tests.forge.core.journal_base import FakePosters, HistoryTestCase
from tests.on_windows import WINDOWS_ONLY

FILM = "Dune (2021)"
EP = "VisionQuest (2025) - S01E01 - No Strings.mkv"
START = 1_800_000_000.0  # a "now" for the tests' clock


class DeleteCase(HistoryTestCase):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        self.media = self.tmp / "Media"
        self.movies = self.media / "movies"
        self.series = self.media / "series"
        self.movies.mkdir(parents=True)
        self.series.mkdir(parents=True)
        self.now = START
        self.lock = asyncio.Lock()
        self.executor = Executor(self.history, FakePosters(), None)
        self.undo = UndoService(self.history)
        self.repo = DeletedRepo(self.db)
        self.deleted = DeletedFiles(
            self.repo, self.history, self.executor, self.undo, self.lock, clock=lambda: self.now
        )
        self.put_back: list[tuple[TitleMark, ...]] = []
        self.deleted.on_put_back = self.put_back.append

    # --- the library --------------------------------------------------------------------------

    def film(self, name: str = FILM, data: bytes = b"video-bytes") -> Path:
        folder = self.movies / name
        folder.mkdir(parents=True, exist_ok=True)
        video = folder / f"{name}.mkv"
        video.write_bytes(data)
        (folder / f"{name}.en.srt").write_bytes(b"subs")
        (folder / f"{name}.nfo").write_bytes(b"<nfo/>")
        return video

    def episode(self, number: int = 1, show: str = "VisionQuest (2025)") -> Path:
        folder = self.series / show / f"{show} - Season 01"
        folder.mkdir(parents=True, exist_ok=True)
        video = folder / f"{show} - S01E{number:02d} - Name.mkv"
        video.write_bytes(b"episode-" + bytes([number]))
        return video

    def item(self, path: Path, library: Path | None = None, tmdb_id: int = 8) -> DeleteItem:
        movie = library is None or library == self.movies
        if movie and path.is_relative_to(self.series):
            movie = False
        return DeleteItem(
            path,
            library or (self.movies if movie else self.series),
            MediaKind.MOVIE if movie else MediaKind.EPISODE,
            tmdb_id,
            None if movie else 1,
            None if movie else 1,
        )

    def request(self, *items: DeleteItem, title: str = FILM, label: str = "") -> DeleteRequest:
        return DeleteRequest(tuple(items), title, label)

    async def delete_film(self, name: str = FILM) -> tuple[Path, Any]:
        video = self.film(name)
        result = await self.deleted.delete(self.request(self.item(video), title=name))
        return video, result

    def held(self, name: str = FILM) -> Path:
        return self.media / "Deleted" / "movies" / name / f"{name}.mkv"

    def area(self) -> Path:
        return self.media / "Deleted"

    async def end_of_keep(self) -> float:
        """The clock at which the first group is old enough for the daily look."""
        return self.now + (deleted_module.KEEP_DAYS * 86400) + 1


class PlacesTest(DeleteCase):
    async def test_the_deleted_folder_is_beside_the_library_and_mirrors_its_path(self) -> None:
        self.assertEqual(deleted_folder(self.movies), self.media / "Deleted")
        target = deleted_target(self.movies / "A (2000)" / "A (2000).mkv", self.movies)
        self.assertEqual(target, self.media / "Deleted" / "movies" / "A (2000)" / "A (2000).mkv")

    async def test_a_root_library_keeps_its_deleted_folder_at_its_top(self) -> None:
        with mock.patch.object(duplicates, "is_root", lambda folder: folder == self.movies):
            self.assertEqual(deleted_folder(self.movies), self.movies / "Deleted")
            target = deleted_target(self.movies / "A (2000)" / "A.mkv", self.movies)
            self.assertEqual(target, self.movies / "Deleted" / "A (2000)" / "A.mkv")

    async def test_a_path_outside_the_library_has_no_target(self) -> None:
        self.assertIsNone(deleted_target(self.series / "x.mkv", self.movies))
        self.assertIsNone(deleted_target(self.movies, self.movies))

    async def test_is_aside_path_knows_the_deleted_folders_of_the_libraries(self) -> None:
        libraries = [self.movies, self.series]
        self.assertTrue(is_aside_path(self.media / "Deleted" / "movies" / "x.mkv", libraries))
        self.assertFalse(is_aside_path(self.movies / "x.mkv", libraries))
        with mock.patch.object(duplicates, "is_root", lambda folder: folder == self.movies):
            self.assertTrue(is_aside_path(self.movies / "Deleted" / "x.mkv", [self.movies]))
            self.assertFalse(is_aside_path(self.movies / "Deleted (2019)" / "x.mkv", [self.movies]))

    @WINDOWS_ONLY  # case doesn't count there
    async def test_a_deleted_folder_written_in_small_letters_is_the_same_one(self) -> None:
        self.assertTrue(is_aside_path(self.media / "deleted" / "x.mkv", [self.movies, self.series]))


class DeleteTest(DeleteCase):
    async def test_a_film_with_what_belongs_to_it_goes_aside_and_its_folder_goes(self) -> None:
        video, result = await self.delete_film()
        held = self.held()
        self.assertFalse(video.exists())
        self.assertEqual(held.read_bytes(), b"video-bytes")
        self.assertEqual((held.parent / f"{FILM}.en.srt").read_bytes(), b"subs")
        self.assertEqual((held.parent / f"{FILM}.nfo").read_bytes(), b"<nfo/>")
        self.assertFalse((self.movies / FILM).exists())  # emptied, so tidied
        self.assertTrue(self.movies.is_dir())  # but never the library itself
        self.assertEqual((result.deleted, result.cancelled, result.failed), (3, False, ()))
        self.assertEqual(result.bytes, len(b"video-bytes") + len(b"subs") + len(b"<nfo/>"))
        self.assertEqual(result.left, (self.movies,))

    async def test_it_is_one_journaled_run_of_the_app_and_nothing_is_deleted(self) -> None:
        _, result = await self.delete_film()
        runs = await self.history.list_runs()
        self.assertEqual([r.id for r in runs], [result.run_id])
        self.assertEqual(runs[0].source, RunSource.APP)
        ops = await self.history.operations(result.run_id or 0)
        self.assertNotIn(OpKind.DELETE_FILE, {op.kind for op in ops})
        self.assertEqual(sum(1 for op in ops if op.kind is OpKind.RENAME), 3)  # video, subtitle, nfo

    async def test_the_move_records_and_marks_come_back(self) -> None:
        _, result = await self.delete_film()
        self.assertEqual(result.titles, (TitleMark(MediaKind.MOVIE, 8),))
        self.assertIsNotNone(result.group_id)
        listing = await self.deleted.listing()
        self.assertEqual(len(listing.items), 1)
        group = listing.items[0]
        self.assertEqual((group.title, group.files, group.bytes), (FILM, 3, result.bytes))
        self.assertEqual(group.gone_on, group.deleted_at + 30 * 86400)
        self.assertEqual(group.titles, (TitleMark(MediaKind.MOVIE, 8),))
        self.assertEqual(listing.bytes, result.bytes)

    async def test_an_episode_keeps_its_folders_below_the_library(self) -> None:
        video = self.episode(1)
        self.episode(2)
        await self.deleted.delete(self.request(self.item(video), title="VisionQuest (2025)"))
        held = self.media / "Deleted" / "series" / "VisionQuest (2025)" / video.parent.name / video.name
        self.assertTrue(held.exists())
        self.assertTrue(self.episode(2).exists())  # the other episode and its folders stay

    async def test_another_video_in_the_folder_keeps_the_folders_pictures(self) -> None:
        a = self.film("A (2000)")
        b = self.movies / "A (2000)" / "A (2000) - Extended.mkv"
        b.write_bytes(b"other")
        (self.movies / "A (2000)" / "poster.jpg").write_bytes(b"pic")
        await self.deleted.delete(self.request(self.item(a), title="A"))
        self.assertTrue(b.exists())
        self.assertTrue((self.movies / "A (2000)" / "poster.jpg").exists())

    async def test_a_name_used_in_deleted_gets_a_number_and_nothing_is_overwritten(self) -> None:
        await self.delete_film()
        _, second = await self.delete_film()
        folder = self.held().parent
        self.assertEqual((folder / f"{FILM}.mkv").read_bytes(), b"video-bytes")
        self.assertTrue((folder / f"{FILM} (1).mkv").exists())
        self.assertEqual(second.deleted, 3)

    async def test_the_same_path_asked_twice_moves_it_once(self) -> None:
        video = self.film()
        item = self.item(video)
        result = await self.deleted.delete(self.request(item, item))
        self.assertEqual(result.deleted, 3)

    async def test_plex_is_told_to_ignore_the_folder_and_the_record_file_is_written(self) -> None:
        await self.delete_film()
        self.assertEqual((self.area() / ".plexignore").read_text(), "*\n")
        self.assertEqual((self.area() / ".airgrabber-record").read_text(), "rev 1\n")
        await self.delete_film("B (2001)")
        self.assertEqual((self.area() / ".airgrabber-record").read_text(), "rev 2\n")

    async def test_progress_counts_each_file_to_the_end(self) -> None:
        video = self.film()
        seen: list[Any] = []
        await self.deleted.delete(self.request(self.item(video)), on_progress=seen.append)
        # the video and its NFO are planned; the subtitle goes along with the video by itself
        self.assertEqual([p.done for p in seen if p.fraction == 1.0][-1:], [2])
        self.assertEqual(seen[-1].total, 2)

    async def test_cancel_between_files_keeps_what_moved_as_one_run(self) -> None:
        videos = [self.film(f"F{i} (2000)") for i in range(3)]
        cancel = asyncio.Event()

        def stop_after_first(progress: Any) -> None:
            if progress.done >= 2:
                cancel.set()

        result = await self.deleted.delete(
            self.request(*(self.item(v) for v in videos)), on_progress=stop_after_first, cancel=cancel
        )
        self.assertTrue(result.cancelled)
        self.assertEqual(sum(1 for v in videos if v.exists()), 2)
        self.assertEqual(len(await self.history.list_runs()), 1)
        self.assertEqual(len((await self.deleted.listing()).items), 1)


class LookTest(DeleteCase):
    async def test_look_counts_and_changes_nothing(self) -> None:
        video = self.film()
        look = await self.deleted.look(self.request(self.item(video)))
        self.assertEqual((look.files, look.bytes), (3, len(b"video-bytes") + 4 + 6))
        self.assertEqual([entry.verdict for entry in look.items], [Verdict.GO])
        self.assertTrue(video.exists())
        self.assertFalse(self.area().exists())
        self.assertEqual(await self.history.list_runs(), [])

    async def test_a_missing_file_is_missing(self) -> None:
        look = await self.deleted.look(self.request(self.item(self.movies / "x" / "x.mkv")))
        self.assertEqual([e.verdict for e in look.items], [Verdict.MISSING])

    async def test_a_file_outside_its_library_is_outside_and_stays(self) -> None:
        stray = self.tmp / "elsewhere.mkv"
        stray.write_bytes(b"x")
        item = DeleteItem(stray, self.movies, MediaKind.MOVIE, 8)
        result = await self.deleted.delete(self.request(item))
        self.assertEqual(result.deleted, 0)
        self.assertEqual([e.verdict for e in result.skipped], [Verdict.OUTSIDE])
        self.assertTrue(stray.exists())

    async def test_the_library_folder_itself_and_dotdot_tricks_are_outside(self) -> None:
        sneaky = self.movies / ".." / "elsewhere.mkv"
        (self.media / "elsewhere.mkv").write_bytes(b"x")
        look = await self.deleted.look(
            self.request(
                DeleteItem(self.movies, self.movies, MediaKind.MOVIE, 8),
                DeleteItem(sneaky, self.movies, MediaKind.MOVIE, 8),
            )
        )
        self.assertEqual([e.verdict for e in look.items], [Verdict.OUTSIDE, Verdict.OUTSIDE])

    async def test_what_is_already_in_deleted_is_outside(self) -> None:
        await self.delete_film()
        look = await self.deleted.look(self.request(self.item(self.held(), self.movies)))
        self.assertEqual([e.verdict for e in look.items], [Verdict.OUTSIDE])

    async def test_in_a_root_library_what_is_in_its_deleted_folder_is_outside(self) -> None:
        waiting = self.movies / "Deleted" / FILM / f"{FILM}.mkv"
        waiting.parent.mkdir(parents=True)
        waiting.write_bytes(b"x")
        with mock.patch.object(duplicates, "is_root", lambda folder: folder == self.movies):
            result = await self.deleted.delete(self.request(self.item(waiting)))
        self.assertEqual((result.deleted, [e.verdict for e in result.skipped]), (0, [Verdict.OUTSIDE]))
        self.assertTrue(waiting.exists())

    async def test_a_library_that_is_not_a_folder_is_outside(self) -> None:
        look = await self.deleted.look(
            self.request(DeleteItem(self.tmp / "no" / "x.mkv", self.tmp / "no", MediaKind.MOVIE, 8))
        )
        self.assertEqual([e.verdict for e in look.items], [Verdict.OUTSIDE])

    async def test_a_link_is_never_followed(self) -> None:
        real = self.tmp / "real.mkv"
        real.write_bytes(b"x")
        link = self.movies / "link.mkv"
        try:
            os.symlink(real, link)
        except (OSError, NotImplementedError):  # no right to make one: the system says it is one
            link.write_bytes(b"x")
            was = os.path.islink
            self.enterContext(
                mock.patch("os.path.islink", lambda p: True if str(p).endswith("link.mkv") else was(p))
            )
        result = await self.deleted.delete(self.request(self.item(link)))
        self.assertEqual((result.deleted, [e.verdict for e in result.skipped]), (0, [Verdict.OUTSIDE]))
        self.assertTrue(real.exists())

    async def test_a_deleted_folder_on_another_drive_is_other_drive_and_nothing_moves(self) -> None:
        video = self.film()
        with mock.patch.object(deleted_module, "_same_volume", lambda *_a: False):
            result = await self.deleted.delete(self.request(self.item(video)))
        self.assertEqual([e.verdict for e in result.skipped], [Verdict.OTHER_DRIVE])
        self.assertTrue(video.exists())

    async def test_a_rename_between_drives_fails_the_file_and_never_copies(self) -> None:
        video = self.film()
        real = os.rename

        def other_drive(src: Any, dst: Any) -> None:
            if str(src).endswith("mkv"):
                raise OSError(errno.EXDEV, "cross-device")
            real(src, dst)

        copied: list[object] = []
        with (
            mock.patch("os.rename", other_drive),
            mock.patch.object(fsops, "_copy_then_delete", lambda *a, **k: copied.append(a)),
        ):
            result = await self.deleted.delete(self.request(self.item(video)))
        self.assertEqual(copied, [])
        self.assertTrue(video.exists())
        self.assertEqual(video.read_bytes(), b"video-bytes")
        self.assertEqual(len(result.failed), 1)
        self.assertNotIn(str(self.tmp), result.failed[0].reason)
        # the subtitles of a video that stayed went straight back as well
        self.assertTrue((video.parent / f"{FILM}.en.srt").exists())
        self.assertEqual(result.deleted, 0)


class SafetyTest(DeleteCase):
    async def test_a_run_already_busy_is_refused_at_once(self) -> None:
        video = self.film()
        await self.lock.acquire()
        for call in (
            self.deleted.delete(self.request(self.item(video))),
            self.deleted.restore(1),
            self.deleted.end(),
        ):
            with self.assertRaises(MoveBusy):
                await call
        self.lock.release()
        self.assertTrue(video.exists())

    async def test_a_share_that_does_not_answer_touches_nothing(self) -> None:
        video = self.film()
        self.deleted.STEP_TIMEOUT_S = 0.1
        real = fsops.is_dir

        def asleep(path: Path) -> bool:
            if path == self.movies:
                time.sleep(0.5)
            return real(path)

        with mock.patch.object(fsops, "is_dir", asleep):
            with self.assertRaises(PlaceNotAnswering):
                await self.deleted.delete(self.request(self.item(video)))
            with self.assertRaises(PlaceNotAnswering):
                await self.deleted.look(self.request(self.item(video)))
        self.assertTrue(video.exists())
        self.assertEqual(await self.history.list_runs(), [])

    async def test_logs_hold_no_names_or_paths(self) -> None:
        with self.assertLogs("app.forge.core.deleted", logging.INFO) as logs:
            await self.delete_film()
            await self.deleted.restore((await self.deleted.listing()).items[0].id)
        text = "\n".join(logs.output)
        self.assertNotIn("Dune", text)
        self.assertNotIn(str(self.tmp), text)


class RestoreTest(DeleteCase):
    async def test_put_back_returns_every_file_and_forgets_the_group(self) -> None:
        video, _ = await self.delete_film()
        group = (await self.deleted.listing()).items[0]
        result = await self.deleted.restore(group.id)
        self.assertEqual((result.restored, result.taken, result.missing, result.message), (3, 0, 0, None))
        self.assertEqual(video.read_bytes(), b"video-bytes")
        self.assertTrue((video.parent / f"{FILM}.en.srt").exists())
        self.assertEqual((await self.deleted.listing()).items, ())
        self.assertEqual(result.titles, (TitleMark(MediaKind.MOVIE, 8),))
        self.assertEqual(self.put_back, [(TitleMark(MediaKind.MOVIE, 8),)])

    async def test_a_name_taken_meanwhile_is_not_overwritten_and_one_sentence_says_so(self) -> None:
        video, _ = await self.delete_film()
        video.parent.mkdir(parents=True)
        video.write_bytes(b"something else")
        group = (await self.deleted.listing()).items[0]
        result = await self.deleted.restore(group.id)
        self.assertEqual(video.read_bytes(), b"something else")
        self.assertEqual((result.restored, result.taken), (2, 1))
        self.assertIn("1 file couldn't be put back", result.message or "")
        self.assertTrue(self.held().exists())
        left = (await self.deleted.listing()).items
        self.assertEqual((len(left), left[0].files), (1, 1))
        self.assertEqual(self.put_back, [])  # the video stayed: no mark ends yet

    async def test_a_file_that_is_gone_is_missing_and_its_row_goes(self) -> None:
        _, _ = await self.delete_film()
        (self.held().parent / f"{FILM}.nfo").unlink()
        group = (await self.deleted.listing()).items[0]
        result = await self.deleted.restore(group.id)
        self.assertEqual((result.restored, result.missing), (2, 1))
        self.assertEqual((await self.deleted.listing()).items, ())

    async def test_an_unknown_group_does_nothing(self) -> None:
        self.assertEqual(await self.deleted.restore(99), deleted_module.RestoreResult())

    async def test_history_undo_of_the_delete_run_forgets_the_files_and_tells_the_server(self) -> None:
        video, result = await self.delete_film()
        undone = await self.undo.undo_run(result.run_id or 0)
        self.assertGreaterEqual(undone.undone, 3)
        self.assertTrue(video.exists())
        self.assertEqual((await self.deleted.listing()).items, ())
        self.assertEqual(self.put_back, [(TitleMark(MediaKind.MOVIE, 8),)])

    async def test_restore_goes_through_history_so_the_run_shows_as_undone(self) -> None:
        _, result = await self.delete_film()
        await self.deleted.restore((await self.deleted.listing()).items[0].id)
        ops = await self.history.operations(result.run_id or 0)
        renames = [op for op in ops if op.kind is OpKind.RENAME]
        self.assertTrue(all(op.undo_state is UndoState.DONE for op in renames))
        self.assertEqual(len(self.put_back), 1)  # told once, not twice

    async def test_restore_works_when_the_run_has_left_history(self) -> None:
        video, result = await self.delete_film()
        async with self.db.transaction() as conn:
            await conn.execute("DELETE FROM operations")
            await conn.execute("DELETE FROM runs")
        group = (await self.deleted.listing()).items[0]
        back = await self.deleted.restore(group.id)
        self.assertEqual(back.restored, 3)
        self.assertTrue(video.exists())
        self.assertIsNotNone(back.run_id)

    async def test_a_failing_callback_never_undoes_the_put_back(self) -> None:
        def broken(_titles: tuple[TitleMark, ...]) -> None:
            raise RuntimeError("the server's")

        self.deleted.on_put_back = broken
        video, _ = await self.delete_film()
        result = await self.deleted.restore((await self.deleted.listing()).items[0].id)
        self.assertEqual(result.restored, 3)
        self.assertTrue(video.exists())


class EndTest(DeleteCase):
    """THE END: each guard has a test that fails when that guard is gone."""

    async def due(self) -> float:
        """Delete a film now, and look daily until the group may be ended: the time of that look."""
        await self.delete_film()
        return await self.look_twice()

    async def look_twice(self) -> float:
        """A daily look on each of the 29 days, then the one that sees the group due."""
        start = self.now + 30 * 86400 + 60
        for day in range(1, 30):
            await self.deleted.expire(START + day * 86400)
        first = await self.deleted.expire(start)  # seen due
        self.assertEqual(first.ended, 0)
        return start + 21 * 3600

    async def test_after_30_days_and_two_looks_the_files_are_gone_and_history_says_so(self) -> None:
        _, run = await self.delete_film()
        when = await self.look_twice()
        end = await self.deleted.expire(when)
        self.assertEqual((end.ended, end.kept, end.why), (3, 0, None))
        self.assertEqual(end.bytes, len(b"video-bytes") + 4 + 6)
        self.assertFalse(self.held().exists())
        self.assertFalse(self.held().parent.exists())  # its emptied folders go
        self.assertTrue(self.area().is_dir())  # the Deleted folder itself stays
        self.assertTrue((self.area() / ".plexignore").exists())
        self.assertEqual((await self.deleted.listing()).items, ())
        ops = await self.history.operations(run.run_id or 0)
        notes = {op.undo_note for op in ops if op.kind is OpKind.RENAME}
        self.assertEqual(notes, {deleted_module.GONE_FOR_GOOD})
        self.assertTrue(all(op.undo_state is UndoState.SKIPPED for op in ops if op.kind is OpKind.RENAME))

    async def test_nothing_ends_before_the_30_days(self) -> None:
        await self.delete_film()
        for day in (1, 15, 29):
            self.assertEqual((await self.deleted.expire(START + day * 86400)).ended, 0)
        self.assertTrue(self.held().exists())

    async def test_age_alone_stops_a_group_even_if_it_was_marked_seen_long_ago(self) -> None:
        await self.delete_film()
        group = (await self.deleted.listing()).items[0]
        await self.repo.set_due_seen(group.id, START - 5 * 86400)  # a stale mark
        await self.deleted.expire(START + 28 * 86400)  # the baseline look
        result = await self.deleted.expire(START + 29 * 86400)
        self.assertEqual(result.ended, 0)
        self.assertTrue(self.held().exists())

    async def test_a_clock_wrong_for_days_in_a_row_cannot_empty_deleted(self) -> None:
        await self.delete_film()
        wrong = START + 60 * 86400  # two months ahead, and it stays so for days
        await self.deleted.expire(START + 86400)  # a real look
        for day in range(0, 6):
            result = await self.deleted.expire(wrong + day * 86400)
            self.assertEqual(result.ended, 0, day)
        self.assertTrue(self.held().exists())

    async def test_a_look_that_really_happened_on_20_of_the_30_days_is_needed(self) -> None:
        await self.delete_film()
        start = START + 30 * 86400 + 60
        for day in (1, 2, 3, 4, 5):  # the PC was off most of the month
            await self.deleted.expire(START + day * 86400)
        # the days in between never had a look; the clock is still not "jumped": steps of 2 days
        for day in range(7, 31, 2):
            await self.deleted.expire(START + day * 86400)
        await self.deleted.expire(start)
        result = await self.deleted.expire(start + 21 * 3600)
        self.assertEqual(result.ended, 0)
        self.assertTrue(self.held().exists())

    async def test_one_look_never_ends_a_group_it_only_sees_due(self) -> None:
        await self.delete_film()
        start = START + 30 * 86400 + 60
        await self.deleted.expire(start - 3600)
        self.assertEqual((await self.deleted.expire(start)).ended, 0)
        self.assertEqual((await self.deleted.expire(start + 3600)).ended, 0)  # an hour later: still no
        self.assertTrue(self.held().exists())

    async def test_a_clock_that_was_wrong_for_one_start_ends_nothing(self) -> None:
        await self.delete_film()
        start = START + 30 * 86400 + 60
        await self.deleted.expire(start - 3600)
        await self.deleted.expire(start)  # a wrong day: seen due
        for real_day in (5, 6):  # the clock is right again: it is behind what was seen, so no
            result = await self.deleted.expire(START + 86400 * real_day)
            self.assertEqual((result.ended, result.why), (0, "clock"))
        self.assertTrue(self.held().exists())

    async def test_a_clock_that_went_back_ends_nothing(self) -> None:
        await self.delete_film()
        when = await self.look_twice()
        result = await self.deleted.expire(when - 40 * 86400)
        self.assertEqual((result.ended, result.why), (0, "clock"))
        self.assertTrue(self.held().exists())

    async def test_a_clock_that_jumped_forward_ends_nothing_that_day(self) -> None:
        await self.delete_film()
        when = await self.look_twice()
        jumped = when + 5 * 86400
        result = await self.deleted.expire(jumped)
        self.assertEqual((result.ended, result.why), (0, "clock"))
        self.assertTrue(self.held().exists())

    async def test_the_very_first_look_only_records_the_time(self) -> None:
        await self.delete_film()
        async with self.db.transaction() as conn:
            await conn.execute("DELETE FROM deleted_meta")
        result = await self.deleted.expire(START + 100 * 86400)
        self.assertEqual((result.ended, result.why), (0, "clock"))
        self.assertTrue(self.held().exists())

    async def test_the_clicks_end_skips_the_age_only(self) -> None:
        await self.delete_film()
        result = await self.deleted.end()
        self.assertEqual((result.ended, result.kept), (3, 0))
        self.assertFalse(self.held().exists())

    async def test_a_file_without_a_row_is_never_touched(self) -> None:
        await self.delete_film()
        stranger = self.held().parent / "dropped by the person.mkv"
        stranger.write_bytes(b"mine")
        loose = self.area() / "loose.mkv"
        loose.write_bytes(b"mine too")
        when = await self.look_twice()
        await self.deleted.expire(when)
        await self.deleted.end()
        self.assertEqual(stranger.read_bytes(), b"mine")
        self.assertEqual(loose.read_bytes(), b"mine too")
        self.assertTrue(stranger.parent.exists())  # a folder with something left in it stays

    async def test_a_changed_size_keeps_the_file(self) -> None:
        await self.delete_film()
        self.held().write_bytes(b"longer than it was recorded as")
        when = await self.look_twice()
        result = await self.deleted.expire(when)
        self.assertEqual((result.ended, result.kept), (2, 1))
        self.assertEqual(self.held().read_bytes(), b"longer than it was recorded as")

    async def test_a_changed_modified_time_keeps_the_file(self) -> None:
        await self.delete_film()
        stat = self.held().stat()
        os.utime(self.held(), ns=(stat.st_atime_ns, stat.st_mtime_ns + 5_000_000_000))
        when = await self.look_twice()
        result = await self.deleted.expire(when)
        self.assertEqual((result.ended, result.kept), (2, 1))
        self.assertTrue(self.held().exists())

    async def test_a_row_that_points_outside_the_deleted_folder_deletes_nothing(self) -> None:
        await self.delete_film()
        outside = self.tmp / "precious.mkv"
        outside.write_bytes(b"video-bytes")  # even the same size and time
        os.utime(outside, ns=(1, self.held().stat().st_mtime_ns))
        async with self.db.transaction() as conn:
            await conn.execute(
                "UPDATE deleted_files SET held = ?, held_key = ?, mtime_ns = ? WHERE video = 1",
                (str(outside), str(outside).lower(), self.held().stat().st_mtime_ns),
            )
        result = await self.deleted.end()
        self.assertEqual(result.kept, 1)
        self.assertEqual(outside.read_bytes(), b"video-bytes")

    async def test_a_row_whose_folder_is_not_its_librarys_deleted_folder_is_kept(self) -> None:
        await self.delete_film()
        async with self.db.transaction() as conn:
            await conn.execute("UPDATE deleted_files SET library = ?", (str(self.tmp / "Other" / "movies"),))
        result = await self.deleted.end()
        self.assertEqual((result.ended, result.kept), (0, 3))
        self.assertTrue(self.held().exists())

    async def test_a_folder_on_the_way_that_is_a_link_stops_it(self) -> None:
        await self.delete_film()
        elsewhere = self.tmp / "elsewhere"
        moved = self.area() / "movies"
        moved.rename(elsewhere)
        try:
            os.symlink(elsewhere, moved, target_is_directory=True)
        except (OSError, NotImplementedError):
            import subprocess  # a junction needs no special right

            made = subprocess.run(
                ["cmd", "/c", "mklink", "/J", str(moved), str(elsewhere)], capture_output=True
            )
            if made.returncode != 0:
                self.skipTest("this system can't make a link")
        result = await self.deleted.end()
        self.assertEqual(result.ended, 0)
        self.assertTrue((elsewhere / FILM / f"{FILM}.mkv").exists())

    async def test_a_file_that_became_a_link_is_never_removed(self) -> None:
        await self.delete_film()
        precious = self.tmp / "precious.mkv"
        precious.write_bytes(b"video-bytes")
        held = self.held()
        stat = held.stat()
        os.utime(precious, ns=(stat.st_atime_ns, stat.st_mtime_ns))
        held.unlink()
        try:
            os.symlink(precious, held)
        except (OSError, NotImplementedError):  # no right to make one: the system says it is one
            held.write_bytes(b"video-bytes")
            os.utime(held, ns=(stat.st_atime_ns, stat.st_mtime_ns))
            was = os.path.islink
            self.enterContext(
                mock.patch("os.path.islink", lambda p: True if str(p).endswith(held.name) else was(p))
            )
        result = await self.deleted.end()
        self.assertEqual(result.ended, 2)  # the other two files, not this one
        self.assertTrue(held.exists() or held.is_symlink())
        self.assertEqual(precious.read_bytes(), b"video-bytes")

    async def test_a_directory_in_place_of_the_file_is_never_removed(self) -> None:
        await self.delete_film()
        video = self.held()
        video.unlink()
        video.mkdir()
        (video / "inner.mkv").write_bytes(b"x")
        result = await self.deleted.end()
        self.assertEqual(result.ended, 2)
        self.assertTrue((video / "inner.mkv").exists())

    async def test_a_database_put_back_from_a_backup_ends_nothing(self) -> None:
        await self.delete_film()
        async with self.db.transaction() as conn:
            await conn.execute("UPDATE deleted_areas SET rev = rev - 1")  # an older database
        result = await self.deleted.end()
        self.assertEqual((result.ended, result.why), (0, "record"))
        self.assertTrue(self.held().exists())

    async def test_a_record_file_that_is_missing_ends_nothing(self) -> None:
        await self.delete_film()
        (self.area() / ".airgrabber-record").unlink()
        result = await self.deleted.end()
        self.assertEqual((result.ended, result.why), (0, "record"))

    async def test_a_record_file_that_lags_the_database_is_healed(self) -> None:
        await self.delete_film()
        (self.area() / ".airgrabber-record").write_text("rev 0\n")  # a crash between the two writes
        result = await self.deleted.end()
        self.assertEqual(result.ended, 3)
        self.assertEqual((self.area() / ".airgrabber-record").read_text(), "rev 2\n")

    async def test_a_deleted_folder_that_is_gone_ends_nothing(self) -> None:
        await self.delete_film()
        folder = self.area()
        folder.rename(self.tmp / "moved away")
        result = await self.deleted.end()
        self.assertEqual((result.ended, result.why), (0, "record"))
        self.assertTrue((self.tmp / "moved away" / "movies" / FILM / f"{FILM}.mkv").exists())

    async def test_a_share_that_does_not_answer_ends_nothing_and_forgets_nothing(self) -> None:
        await self.delete_film()
        when = await self.look_twice()
        self.deleted.STEP_TIMEOUT_S = 0.1
        real = fsops.is_dir

        def asleep(path: Path) -> bool:
            if path == self.area():
                time.sleep(0.5)
            return real(path)

        with mock.patch.object(fsops, "is_dir", asleep):
            result = await self.deleted.expire(when)
        self.assertEqual((result.ended, result.why), (0, "share"))
        self.assertTrue(self.held().exists())
        self.assertEqual(len((await self.deleted.listing()).items), 1)

    async def test_a_share_that_stops_answering_after_the_first_batch_keeps_the_rest(self) -> None:
        await self.delete_film()  # three files
        self.deleted.STEP_TIMEOUT_S = 0.1
        self.deleted.BATCH = 2
        real = deleted_module._end_one
        calls: list[int] = []

        def asleep(f: Any) -> str:
            calls.append(1)
            if len(calls) > 2:  # the second batch: the share has stopped answering
                time.sleep(0.5)
                return "kept"
            return real(f)

        with mock.patch.object(deleted_module, "_end_one", asleep):
            result = await self.deleted.end()
        self.assertEqual((result.ended, result.kept, result.why), (2, 1, "share"))
        left = await self.repo.files()
        self.assertEqual(len(left), 1)  # the first batch is ended and forgotten, the rest is kept
        self.assertTrue(left[0].held.exists())
        self.assertEqual(len([p for p in self.area().rglob("*") if p.is_file() and p.name not in (".plexignore", ".airgrabber-record")]), 1)
        self.assertEqual(self.lock.locked(), False)

    async def test_a_share_that_never_answers_to_the_click_raises_and_changes_nothing(self) -> None:
        await self.delete_film()
        self.deleted.STEP_TIMEOUT_S = 0.1
        real = fsops.is_dir

        def asleep(path: Path) -> bool:
            if path == self.area():
                time.sleep(0.5)
            return real(path)

        with mock.patch.object(fsops, "is_dir", asleep):
            with self.assertRaises(PlaceNotAnswering):
                await self.deleted.end()
        self.assertTrue(self.held().exists())
        self.assertEqual(len(await self.repo.files()), 3)

    async def test_a_batch_that_timed_out_is_told_to_stop_after_its_file(self) -> None:
        stop = threading.Event()
        stop.set()
        row = (await self.delete_film() and (await self.repo.files())[0])
        self.assertEqual(deleted_module._end_batch([row, row], stop), ["kept", "kept"])
        self.assertTrue(row.held.exists())

    async def test_a_busy_run_means_no_ending_today(self) -> None:
        await self.delete_film()
        when = await self.look_twice()
        await self.lock.acquire()
        result = await self.deleted.expire(when)
        self.lock.release()
        self.assertEqual((result.ended, result.why), (0, "busy"))
        self.assertTrue(self.held().exists())

    async def test_a_file_already_gone_just_drops_its_row(self) -> None:
        await self.delete_film()
        self.held().unlink()
        result = await self.deleted.end()
        self.assertEqual(result.ended, 2)
        self.assertEqual((await self.deleted.listing()).items, ())

    async def test_removal_is_file_by_file_never_a_tree(self) -> None:
        await self.delete_film()
        with (
            mock.patch("shutil.rmtree", side_effect=AssertionError("rmtree")),
            mock.patch("os.rmdir", wraps=os.rmdir) as rmdir,
            mock.patch("os.remove", wraps=os.remove) as remove,
        ):
            await self.deleted.end()
        removed = {Path(str(c.args[0]).removeprefix("\\\\?\\")).name for c in remove.call_args_list}
        self.assertEqual(removed, {f"{FILM}.mkv", f"{FILM}.en.srt", f"{FILM}.nfo"})
        self.assertTrue(rmdir.called)

    async def test_the_log_gives_counts_and_kinds_only(self) -> None:
        await self.delete_film()
        with self.assertLogs("app.forge.core.deleted", logging.INFO) as logs:
            await self.deleted.end()
        text = "\n".join(logs.output)
        self.assertNotIn("Dune", text)
        self.assertNotIn(str(self.tmp), text)
        self.assertIn("3 ended", text)


class SlowShareDeleteTest(DeleteCase):
    """A folder that stops answering right after the move still leaves the group in the list."""

    async def test_the_group_is_recorded_from_the_stamps_when_the_check_times_out(self) -> None:
        video = self.film()
        self.deleted.STEP_TIMEOUT_S = 0.1
        real = deleted_module._stat_file

        def asleep(path: Path) -> Any:
            if "Deleted" in path.parts:  # after the move: the files are on the Deleted side
                time.sleep(0.5)
            return real(path)

        with mock.patch.object(deleted_module, "_stat_file", asleep):
            with self.assertLogs("app.forge.core.deleted", logging.INFO) as logs:
                result = await self.deleted.delete(self.request(self.item(video), title=FILM))
        self.assertEqual(result.deleted, 3)  # the video, its nfo and its subtitle, every one
        listing = await self.deleted.listing()
        self.assertEqual([g.files for g in listing.items], [3])
        self.assertTrue(self.held().exists())
        text = "\n".join(logs.output)
        self.assertIn("not checked (share)", text)
        self.assertNotIn(FILM, text)
        # and the end still has every guard: the stamps are the ones from before the move
        rows = await self.repo.files()
        self.assertEqual(sorted(r.size for r in rows), sorted([len(b"video-bytes"), len(b"subs"), len(b"<nfo/>")]))

    async def test_batches_of_the_check_are_asked_one_after_the_other(self) -> None:
        video = self.film()
        self.deleted.BATCH = 2
        seen: list[int] = []
        real = deleted_module._stat_file

        def counting(path: Path) -> Any:
            if "Deleted" in path.parts:
                seen.append(1)
            return real(path)

        with mock.patch.object(deleted_module, "_stat_file", counting):
            result = await self.deleted.delete(self.request(self.item(video), title=FILM))
        self.assertEqual((result.deleted, len(seen)), (3, 3))


class ReadersTest(DeleteCase):
    """Deleted is kept out of everything that reads a library (the contract's list)."""

    def in_root_deleted(self) -> Path:
        waiting = self.movies / "Deleted" / FILM / f"{FILM}.mkv"
        waiting.parent.mkdir(parents=True)
        waiting.write_bytes(b"video-bytes")
        return waiting

    async def test_find_duplicates_never_counts_the_deleted_folder(self) -> None:
        self.film()
        self.in_root_deleted()
        found = await asyncio.to_thread(duplicates.find_duplicates, None, [self.movies])
        self.assertEqual(found, [])

    async def test_old_copies_never_include_a_deleted_file(self) -> None:
        from app.forge.core import upgrade

        waiting = self.in_root_deleted()
        copy = upgrade.OldCopy(waiting, self.movies)
        kept = upgrade.usable([copy], download=self.tmp / "new.mkv", watched=(), exists=fsops.exists)
        self.assertEqual(kept, ())

    async def test_the_watcher_never_takes_a_download_from_a_deleted_folder(self) -> None:
        from app.forge.core import watch

        waiting = self.in_root_deleted()
        found = await asyncio.to_thread(watch.candidates, self.movies)
        self.assertNotIn(waiting, found)

    async def test_fix_my_library_never_queues_the_deleted_folder(self) -> None:
        from app.forge.core import queue

        keep = self.film()
        self.in_root_deleted()
        scan = await asyncio.to_thread(queue.scan_paths, [self.movies], True)
        self.assertEqual([f for f, _ in scan.files], [keep])
