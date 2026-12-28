"""Taking a moved download out of qBittorrent (app/services/moved_cleanup.py; owner 2026-12-28 "Yes, take it out").

A real history (temp SQLite), a fake qBittorrent (tasks, their files, what was removed), fake move records and a
fake disk; the passes are run by hand (`check`)."""

from __future__ import annotations

import asyncio
import logging
import tempfile
import unittest
from collections.abc import Collection
from datetime import timedelta
from pathlib import Path
from typing import Any
from unittest import mock

from app.database import Database, SettingsRepository
from app.models import (
    DownloadMode,
    DownloadRecord,
    DownloadState,
    MediaType,
    RemoteKind,
    RemoteStatus,
    RemoteTask,
    Show,
)
from app.services.download_status import DownloadStatusService, ForgeMoves
from app.services.moved_cleanup import PASS_EVERY_S, MovedCleanup, TakenOut
from app.services.remote import FilesUnknown, RemoteError
from app.services.remote_downloads import RemoteDownloads
from app.services.settings import SettingsService
from tests.on_windows import WINDOWS_ONLY
from tests.test_download_status import (
    FINISHED,
    GLADIATOR_TMDB,
    HASH_A,
    HASH_B,
    MOVIES,
    NOW,
    SERIES,
    FakeMoveRecords,
    film,
    move,
    record,
    season_17,
    settings_of,
)

PACK = "Gold.Rush.S17.1080p"
WATCHED = r"E:\Watched"


def pack_file(episode: int) -> str:
    return f"{PACK}/Gold.Rush.S17E{episode:02d}.mkv"


def pack_move(episode: int, **values: Any) -> Any:
    return move(rf"{PACK}\Gold.Rush.S17E{episode:02d}.mkv", season_17(episode), **values)


class FakeQBittorrent:
    """What the clean-up asks of qBittorrent: its tasks, their files, and the removals."""

    def __init__(self) -> None:
        self.kind = RemoteKind.QBITTORRENT
        self.tasks: dict[str, RemoteTask] = {}
        self.files: dict[str, tuple[str, ...] | None] = {}
        self.removed: list[list[str]] = []
        self.removed_with_files: list[list[str]] = []
        self.down = False
        self.fail_remove = False
        self.files_unknown = False
        self.status_calls = 0

    def has(
        self,
        info_hash: str,
        *names: str,
        state: DownloadState = DownloadState.READY,
        progress: float = 1.0,
    ) -> None:
        self.tasks[info_hash] = RemoteTask(
            name="whatever", info_hash=info_hash, task_id=info_hash, state=state, progress=progress
        )
        self.files[info_hash] = names

    async def test(self) -> str:
        return "qBittorrent"

    async def add_magnet(self, magnet: str, *, movie: bool = False) -> None:
        raise AssertionError("the clean-up never adds a download")

    async def add_torrent(self, content: bytes, filename: str, *, movie: bool = False) -> None:
        raise AssertionError("the clean-up never adds a download")

    async def status(self, hashes: Collection[str] = ()) -> RemoteStatus:
        self.status_calls += 1
        if self.down:
            raise RemoteError("Couldn't reach 192.168.1.20:8080.")
        return RemoteStatus(program="qBittorrent", tasks=tuple(self.tasks.values()))

    async def free_space(self) -> None:
        return None

    async def pause(self, task_ids: Collection[str]) -> None:
        raise AssertionError("not asked")

    async def resume(self, task_ids: Collection[str]) -> None:
        raise AssertionError("not asked")

    async def remove(self, task_ids: Collection[str]) -> None:
        if self.fail_remove:
            raise RemoteError("qBittorrent at 192.168.1.20:8080 didn't answer in time.")
        self.removed.append(list(task_ids))
        for task_id in task_ids:
            self.tasks.pop(task_id, None)

    async def remove_with_files(self, task_ids: Collection[str]) -> bool:
        self.removed_with_files.append(list(task_ids))
        return True

    async def file_names(self, task: RemoteTask) -> tuple[str, ...] | None:
        raise AssertionError("the clean-up reads whole paths")

    async def file_paths(self, task: RemoteTask) -> tuple[str, ...] | None:
        if self.files_unknown:
            raise FilesUnknown("no")
        return self.files.get(task.info_hash or "")


class CleanupCase(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name)
        self.db = await Database.open(self.folder / "airgrabber.db")
        self.addAsyncCleanup(self.db.close)
        self.settings = SettingsService(
            mock.Mock(spec=SettingsRepository),
            settings_of(
                remote_kind=RemoteKind.QBITTORRENT,
                remote_url="http://127.0.0.1:8080",
                subtitles_folder=FINISHED,
            ),
        )
        self.program = FakeQBittorrent()
        self.others = {kind: FakeQBittorrent() for kind in RemoteKind}
        self.others[RemoteKind.QBITTORRENT] = self.program
        self.remote = RemoteDownloads(self.settings, clients=self.others)
        self.library = FakeMoveRecords()
        self.forge: ForgeMoves | None = ForgeMoves(self.library, (WATCHED,), (SERIES, MOVIES))
        self.on_disk: set[str] = {FINISHED, WATCHED}  # the watched folders answer that they are there
        self.cannot_tell = False
        self.taken = TakenOut(self.folder / "moved-cleanup.json", now=lambda: NOW)
        self.cleanup = self.make()

    def make(self) -> MovedCleanup:
        return MovedCleanup(
            self.remote,
            self.settings,
            self.db.history,
            lambda: self.forge,
            self.taken,
            now=lambda: NOW,
            still_there=self.still_there,
        )

    async def still_there(self, path: Path) -> bool | None:
        if self.cannot_tell:
            return None
        return str(path) in self.on_disk

    async def grab(self, title: str, info_hash: str | None, **values: Any) -> DownloadRecord:
        options: dict[str, Any] = {"saved_path": "qBittorrent", "when": NOW - timedelta(hours=2)}
        options.update(values)
        await self.db.history.add(record(title, info_hash=info_hash, **options))
        return next(item for item in await self.db.history.recent(50) if item.release_title == title)

    def moved(self, *moves: Any) -> None:
        self.library.moves = list(moves)

    async def pass_removes(self) -> list[list[str]]:
        await self.cleanup.check()
        return self.program.removed


@WINDOWS_ONLY
class WhatGetsTakenOutTests(CleanupCase):
    async def test_a_moved_episode_leaves_qbittorrent_once_and_its_files_stay(self) -> None:
        await self.grab("Gold.Rush.S17E01.1080p", HASH_A, season=17, episode=1)
        self.program.has(HASH_A, "Gold.Rush.S17E01.mkv")
        self.moved(move("Gold.Rush.S17E01.mkv", season_17(1)))
        self.assertEqual(await self.pass_removes(), [[HASH_A]])
        self.assertEqual(self.program.removed_with_files, [])  # never the files
        self.assertTrue(self.cleanup.took_out(HASH_A))
        # Gone from qBittorrent now, and never asked again.
        self.program.has(HASH_A, "Gold.Rush.S17E01.mkv")  # (the same hash, added again by its owner)
        await self.cleanup.check()
        self.assertEqual(self.program.removed, [[HASH_A]])

    async def test_a_moved_film_leaves_qbittorrent(self) -> None:
        await self.grab(
            "Gladiator.II.2024.1080p", HASH_B, media_type=MediaType.MOVIE, media_id=GLADIATOR_TMDB
        )
        self.program.has(HASH_B, "Gladiator.II.2024.1080p/Gladiator.II.2024.1080p.mkv")
        self.moved(
            film(
                r"Gladiator.II.2024.1080p\Gladiator.II.2024.1080p.mkv",
                rf"{MOVIES}\Gladiator II (2024)\Gladiator II (2024).mkv",
            )
        )
        self.assertEqual(await self.pass_removes(), [[HASH_B]])

    async def test_a_pack_moved_in_two_runs_goes_only_after_the_last_video(self) -> None:
        await self.grab(PACK, HASH_A, season=17, episode=None)
        self.program.has(HASH_A, *(pack_file(n) for n in (1, 2, 3)))
        self.moved(pack_move(1), pack_move(2))
        self.assertEqual(await self.pass_removes(), [])
        self.assertFalse(self.cleanup.took_out(HASH_A))
        self.moved(pack_move(1), pack_move(2), pack_move(3))
        self.assertEqual(await self.pass_removes(), [[HASH_A]])

    async def test_samples_and_extras_are_not_videos_that_have_to_move(self) -> None:
        await self.grab(PACK, HASH_A, season=17, episode=None)
        self.program.has(
            HASH_A,
            pack_file(1),
            f"{PACK}/Sample/gold.rush.s17e01.sample.mkv",
            f"{PACK}/Gold.Rush.S17E01-sample.mp4",
            f"{PACK}/Gold.Rush.nfo",
            f"{PACK}/Subs/English.srt",
            f"{PACK}/poster.jpg",
        )
        self.moved(pack_move(1))
        self.assertEqual(await self.pass_removes(), [[HASH_A]])

    async def test_a_torrent_with_no_video_is_left_alone(self) -> None:
        await self.grab("Some.Pack", HASH_A, season=1, episode=None)
        self.program.has(HASH_A, "Some.Pack/readme.nfo")
        self.moved(pack_move(1))
        self.assertEqual(await self.pass_removes(), [])

    async def test_a_video_of_another_name_moved_does_not_count(self) -> None:
        await self.grab("Gold.Rush.S17E01.1080p", HASH_A, season=17, episode=1)
        self.program.has(HASH_A, "Gold.Rush.S17E01.mkv")
        self.moved(move("Other.Show.S01E01.mkv", season_17(1)))
        self.assertEqual(await self.pass_removes(), [])

    async def test_the_same_file_name_from_another_folder_does_not_count(self) -> None:
        await self.grab(PACK, HASH_A, season=17, episode=None)
        self.program.has(HASH_A, pack_file(1))
        self.moved(move(r"Another.Release\Gold.Rush.S17E01.mkv", season_17(1)))
        self.assertEqual(await self.pass_removes(), [])

    async def test_a_move_of_another_kind_does_not_count(self) -> None:
        await self.grab("Gold.Rush.S17E01.1080p", HASH_A, season=17, episode=1)
        self.program.has(HASH_A, "Gold.Rush.S17E01.mkv")
        self.moved(film("Gold.Rush.S17E01.mkv", rf"{MOVIES}\Gold Rush\Gold Rush.mkv"))
        self.assertEqual(await self.pass_removes(), [])

    async def test_a_film_moved_as_another_film_does_not_count(self) -> None:
        await self.grab(
            "Gladiator.II.2024.1080p", HASH_B, media_type=MediaType.MOVIE, media_id=GLADIATOR_TMDB
        )
        self.program.has(HASH_B, "Gladiator.II.2024.1080p.mkv")
        self.moved(film("Gladiator.II.2024.1080p.mkv", rf"{MOVIES}\Other (2020)\Other.mkv", tmdb_id=12))
        self.assertEqual(await self.pass_removes(), [])

    async def test_a_move_from_before_the_grab_does_not_count(self) -> None:
        await self.grab("Gold.Rush.S17E01.1080p", HASH_A, season=17, episode=1)
        self.program.has(HASH_A, "Gold.Rush.S17E01.mkv")
        self.moved(move("Gold.Rush.S17E01.mkv", season_17(1), when=NOW - timedelta(days=3)))
        self.assertEqual(await self.pass_removes(), [])


@WINDOWS_ONLY
class WhatStaysTests(CleanupCase):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        await self.grab("Gold.Rush.S17E01.1080p", HASH_A, season=17, episode=1)
        self.program.has(HASH_A, "Gold.Rush.S17E01.mkv")
        self.moved(move("Gold.Rush.S17E01.mkv", season_17(1)))

    async def forget_grabs(self) -> None:
        for item in await self.db.history.recent(10):
            assert item.id is not None
            await self.db.history.forget(item.id)

    async def test_the_setup_is_one_that_would_be_taken_out(self) -> None:
        self.assertEqual(await self.pass_removes(), [[HASH_A]])

    async def test_a_download_the_history_doesnt_know_stays(self) -> None:
        self.program.has(HASH_B, "Gold.Rush.S17E01.mkv")  # added in qBittorrent itself
        await self.forget_grabs()
        self.assertEqual(await self.pass_removes(), [])

    async def test_a_grab_without_a_stored_hash_stays(self) -> None:
        await self.forget_grabs()
        await self.grab("Gold.Rush.S17E01.1080p", None, season=17, episode=1)  # same name, no hash
        self.assertEqual(await self.pass_removes(), [])

    async def test_a_grab_sent_to_another_program_stays(self) -> None:
        await self.forget_grabs()
        await self.grab("Gold.Rush.S17E01.1080p", HASH_A, season=17, episode=1, saved_path="Transmission")
        self.assertEqual(await self.pass_removes(), [])

    async def test_a_download_still_on_its_way_stays(self) -> None:
        self.program.has(HASH_A, "Gold.Rush.S17E01.mkv", state=DownloadState.DOWNLOADING, progress=0.99)
        self.assertEqual(await self.pass_removes(), [])

    async def test_a_download_that_is_checking_or_queued_stays(self) -> None:
        self.program.has(HASH_A, "Gold.Rush.S17E01.mkv", state=DownloadState.WAITING, progress=1.0)
        self.assertEqual(await self.pass_removes(), [])

    async def test_a_download_that_isnt_complete_but_looks_ready_stays(self) -> None:
        self.program.has(HASH_A, "Gold.Rush.S17E01.mkv", state=DownloadState.READY, progress=0.97)
        self.assertEqual(await self.pass_removes(), [])

    async def test_a_held_or_failed_file_has_no_move_and_stays(self) -> None:
        self.moved()
        self.assertEqual(await self.pass_removes(), [])

    async def test_a_move_that_was_undone_is_no_move(self) -> None:
        self.moved()  # Undo deletes the record
        self.assertEqual(await self.pass_removes(), [])

    async def test_a_copy_that_stayed_where_it_was_stays(self) -> None:
        self.on_disk.add(str(Path(FINISHED) / "Gold.Rush.S17E01.mkv"))
        self.assertEqual(await self.pass_removes(), [])
        self.on_disk.discard(str(Path(FINISHED) / "Gold.Rush.S17E01.mkv"))
        self.assertEqual(await self.pass_removes(), [[HASH_A]])

    async def test_a_share_that_is_off_is_no_proof_the_file_was_moved(self) -> None:
        """`path.exists()` answers False for everything on a share that is off: the watched folder itself must answer."""
        self.on_disk.discard(FINISHED)  # the folder the file lay in doesn't answer: nothing there is "gone"
        self.assertEqual(await self.pass_removes(), [])
        self.assertFalse(self.cleanup.took_out(HASH_A))
        self.on_disk.add(FINISHED)  # the share is back, and the file is not in it
        self.assertEqual(await self.pass_removes(), [[HASH_A]])

    async def test_a_disk_that_doesnt_answer_means_not_yet(self) -> None:
        self.cannot_tell = True
        self.assertEqual(await self.pass_removes(), [])
        self.cannot_tell = False
        self.assertEqual(await self.pass_removes(), [[HASH_A]])

    async def test_a_file_sorted_inside_its_watched_folder_stays(self) -> None:
        # A Stays rule: the renamer's memory, the file is still in the watched folder (a library folder too).
        self.forge = ForgeMoves(self.library, (WATCHED,), (SERIES, MOVIES, WATCHED))
        self.moved(move("Gold.Rush.S17E01.mkv", rf"{WATCHED}\Gold Rush\Gold Rush - S17E01.mkv"))
        self.assertEqual(await self.pass_removes(), [])

    async def test_a_target_outside_every_library_folder_stays(self) -> None:
        self.moved(move("Gold.Rush.S17E01.mkv", r"C:\Somewhere\else.mkv"))
        self.assertEqual(await self.pass_removes(), [])

    async def test_files_qbittorrent_cannot_list_yet_mean_not_yet(self) -> None:
        self.program.files[HASH_A] = None
        self.assertEqual(await self.pass_removes(), [])
        self.program.files_unknown = True
        with self.assertNoLogs("app.services.moved_cleanup", logging.INFO):  # not "out of reach" either
            self.assertEqual(await self.pass_removes(), [])

    async def test_without_mediaforge_nothing_happens(self) -> None:
        self.forge = None
        self.assertEqual(await self.pass_removes(), [])
        self.assertEqual(self.program.status_calls, 0)

    async def test_in_the_apps_own_mode_nothing_happens(self) -> None:
        await self.settings.update(download_mode=DownloadMode.APP)
        self.assertEqual(await self.pass_removes(), [])
        self.assertEqual(self.program.status_calls, 0)

    async def test_another_program_is_never_asked(self) -> None:
        await self.forget_grabs()
        await self.grab("Gold.Rush.S17E01.1080p", HASH_A, season=17, episode=1, saved_path="Download Station")
        station = self.others[RemoteKind.SYNOLOGY]
        station.has(HASH_A, "Gold.Rush.S17E01.mkv")
        await self.settings.update(remote_kind=RemoteKind.SYNOLOGY)
        self.assertEqual(await self.pass_removes(), [])
        self.assertEqual(self.program.status_calls, 0)
        for kind in (RemoteKind.SYNOLOGY, RemoteKind.TRANSMISSION):
            self.assertEqual(self.others[kind].removed, [])

    async def test_a_download_that_came_back_is_left_to_its_owner(self) -> None:
        await self.cleanup.check()
        self.assertTrue(self.cleanup.took_out(HASH_A))
        self.program.has(HASH_A, "Gold.Rush.S17E01.mkv")
        self.moved(move("Gold.Rush.S17E01.mkv", season_17(1)))
        await self.cleanup.check()
        self.assertEqual(self.program.removed, [[HASH_A]])  # once


@WINDOWS_ONLY
class WhenQBittorrentIsOutOfReachTests(CleanupCase):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        await self.grab("Gold.Rush.S17E01.1080p", HASH_A, season=17, episode=1)
        self.program.has(HASH_A, "Gold.Rush.S17E01.mkv")
        self.moved(move("Gold.Rush.S17E01.mkv", season_17(1)))

    async def test_out_of_reach_is_tried_again_later_without_a_fuss(self) -> None:
        self.program.down = True
        with self.assertNoLogs("app.services.moved_cleanup", logging.WARNING):
            self.assertEqual(await self.pass_removes(), [])
        self.program.down = False
        self.assertEqual(await self.pass_removes(), [[HASH_A]])

    async def test_a_failed_removal_is_not_written_down(self) -> None:
        self.program.fail_remove = True
        with self.assertNoLogs("app.services.moved_cleanup", logging.WARNING):
            await self.cleanup.check()
        self.assertFalse(self.cleanup.took_out(HASH_A))
        self.program.fail_remove = False
        self.assertEqual(await self.pass_removes(), [[HASH_A]])

    async def test_after_a_restart_a_removal_that_didnt_happen_is_still_to_do(self) -> None:
        self.program.down = True
        await self.cleanup.check()
        self.cleanup = self.make()  # AirGrabber started again
        self.taken = TakenOut(self.folder / "moved-cleanup.json", now=lambda: NOW)
        self.program.down = False
        self.assertEqual(await self.pass_removes(), [[HASH_A]])

    async def test_a_removal_that_happened_is_remembered_after_a_restart(self) -> None:
        await self.cleanup.check()
        again = TakenOut(self.folder / "moved-cleanup.json", now=lambda: NOW)
        self.assertTrue(again.has(HASH_A))
        self.assertFalse(again.has(HASH_B))

    async def test_a_removal_is_still_remembered_when_its_move_is_undone(self) -> None:
        await self.cleanup.check()
        self.moved()  # Undo: the files go back, the move record is deleted
        await self.cleanup.check()
        self.assertEqual(self.program.removed, [[HASH_A]])  # nothing added, nothing removed again
        self.assertTrue(self.cleanup.took_out(HASH_A))


@WINDOWS_ONLY
class TheLoopTests(CleanupCase):
    async def test_a_move_in_mediaforge_wakes_the_loop_and_it_listens_once(self) -> None:
        await self.grab("Gold.Rush.S17E01.1080p", HASH_A, season=17, episode=1)
        await self.cleanup.check()
        await self.cleanup.check()
        self.assertEqual(len(self.library.listeners), 1)

    async def test_the_loop_passes_again_after_each_wait(self) -> None:
        waits: list[float | None] = []

        async def sleep(seconds: float | None) -> None:
            waits.append(seconds)
            if len(waits) == 3:
                raise asyncio.CancelledError

        self.cleanup = MovedCleanup(
            self.remote, self.settings, self.db.history, lambda: self.forge, self.taken,
            now=lambda: NOW, still_there=self.still_there, sleep=sleep,
        )
        await self.grab("Gold.Rush.S17E01.1080p", HASH_A, season=17, episode=1)
        self.program.has(HASH_A, "Gold.Rush.S17E01.mkv")
        with self.assertRaises(asyncio.CancelledError):
            await self.cleanup.run()
        self.assertEqual(waits, [PASS_EVERY_S] * 3)
        self.assertEqual(self.program.status_calls, 0)  # nothing was moved: nobody is asked

    async def test_logs_give_counts_only(self) -> None:
        await self.grab("Gold.Rush.S17E01.1080p", HASH_A, season=17, episode=1)
        self.program.has(HASH_A, "Gold.Rush.S17E01.mkv")
        self.moved(move("Gold.Rush.S17E01.mkv", season_17(1)))
        with self.assertLogs("app.services.moved_cleanup", logging.INFO) as logged:
            await self.cleanup.check()
        text = "\n".join(logged.output)
        for secret in (HASH_A, "Gold", "Rush", "mkv", "Series"):
            self.assertNotIn(secret, text)
        self.assertIn("1", text)


@WINDOWS_ONLY
class TheDownloadsPageTests(CleanupCase):
    """A grab taken out of qBittorrent still shows as finished, and nothing treats it as gone or a problem."""

    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        self.clock = 1000.0
        self.page = DownloadStatusService(
            self.db.history,
            self.settings,
            self.remote,
            show=self.db.library.get_show,
            forge=lambda: self.forge,
            taken_out=self.cleanup.took_out,
            now=lambda: NOW,
            clock=lambda: self.clock,
            network_path=lambda path: False,
            disk_usage=mock.Mock(side_effect=OSError),
        )
        await self.db.library.save_show(Show(id=101, name="Gold Rush"))
        self.grabbed = await self.grab("Gold.Rush.S17E01.1080p", HASH_A, season=17, episode=1)
        self.program.has(HASH_A, "Gold.Rush.S17E01.mkv")
        self.moved(move("Gold.Rush.S17E01.mkv", season_17(1)))

    async def looks(self, times: int = 4) -> Any:
        for _ in range(times):  # past the page's second look before it clears a gone grab
            self.clock += 60.0
            overview = await self.page.check()
        return overview

    async def test_a_taken_out_grab_stays_on_the_page_as_finished(self) -> None:
        await self.page.check()  # qBittorrent has it: seen
        await self.cleanup.check()
        self.assertEqual(self.program.tasks, {})
        (entry,) = (await self.looks()).entries
        self.assertEqual(entry.state, DownloadState.READY)
        self.assertEqual(entry.progress, 1.0)
        self.assertIsNotNone(entry.moved_to)
        self.assertEqual(self.page._gone.waiting, {})
        self.assertEqual(len((await self.db.history.listed(10))), 1)  # not taken off the page's list

    async def test_after_undo_it_is_still_finished_not_a_problem(self) -> None:
        await self.page.check()
        await self.cleanup.check()
        self.moved()  # Undo: the files go back, the record goes, qBittorrent isn't asked again
        self.page._moves = None
        (entry,) = (await self.looks()).entries
        self.assertEqual(entry.state, DownloadState.READY)
        self.assertIsNone(entry.moved_to)
        self.assertEqual(self.program.removed, [[HASH_A]])

    async def test_a_grab_the_owner_removed_in_qbittorrent_still_leaves_the_page(self) -> None:
        await self.page.check()  # seen
        self.program.tasks.clear()  # removed in qBittorrent itself, not by the clean-up
        self.moved()
        self.assertEqual((await self.looks()).entries, ())
