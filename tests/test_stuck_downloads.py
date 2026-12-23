"""Downloads that stopped moving: found by StuckWatch, swapped while leaving out what was fetched."""

from __future__ import annotations

import asyncio
import tempfile
import unittest
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import cast

from app.config import AppPaths
from app.models import (
    DownloadEntry,
    DownloadRecord,
    DownloadsOverview,
    DownloadState,
    MediaType,
    RemoteTask,
    Settings,
)
from app.services import Services
from app.services.journey import Journey
from app.services.stuck_downloads import (
    GIVE_UP_AFTER,
    GIVE_UP_DAYS,
    MAX_SWAPS,
    STILL_AFTER,
    Outlook,
    StuckWatch,
    avoided,
    tried_enough,
)

START = datetime(2026, 11, 8, 12, tzinfo=UTC)


def record(grab_id: int, episode: int = 1, title: str = "Show.S01E01.1080p-GRP") -> DownloadRecord:
    return DownloadRecord(
        id=grab_id,
        media_type=MediaType.TV,
        media_id=7,
        season=1,
        episode=episode,
        release_title=title,
        info_hash=f"{grab_id:040x}",
        downloaded_at=START,
    )


def entry(
    grab_id: int,
    progress: float,
    *,
    state: DownloadState = DownloadState.DOWNLOADING,
    added: datetime | None = None,
    task_id: str | None = "abc",
    episode: int = 1,
) -> DownloadEntry:
    task = RemoteTask(
        name="Show", progress=progress, state=state, task_id=task_id, added_at=added
    )
    return DownloadEntry(
        record=record(grab_id, episode),
        title="Show S01E01",
        state=state,
        progress=progress,
        task=task,
    )


def overview(*entries: DownloadEntry, synced: bool = True) -> DownloadsOverview:
    return DownloadsOverview(entries=entries, synced=synced)


class StuckWatchTests(unittest.TestCase):
    def setUp(self) -> None:
        self.now = START
        self.watch = StuckWatch(now=lambda: self.now)

    def later(self, hours: float) -> None:
        self.now += timedelta(hours=hours)

    def test_a_download_standing_still_is_swapped_once(self) -> None:
        self.assertEqual(self.watch.stuck(overview(entry(1, 0.40)), 6), [])
        self.later(5)
        self.assertEqual(self.watch.stuck(overview(entry(1, 0.4005)), 6), [])  # not moving
        self.later(1)
        [due] = self.watch.stuck(overview(entry(1, 0.4005)), 6)
        self.assertEqual(due.record.id, 1)
        self.later(1)
        self.assertEqual(self.watch.stuck(overview(entry(1, 0.4005)), 6), [])  # once

    def test_moving_starts_the_clock_again(self) -> None:
        self.watch.stuck(overview(entry(1, 0.10)), 6)
        self.later(5)
        self.watch.stuck(overview(entry(1, 0.20)), 6)
        self.later(5)
        self.assertEqual(self.watch.stuck(overview(entry(1, 0.20)), 6), [])
        self.later(1)
        self.assertEqual(len(self.watch.stuck(overview(entry(1, 0.20)), 6)), 1)

    def test_a_task_still_at_nothing_counts_from_when_the_program_got_it(self) -> None:
        added = START - timedelta(hours=7)
        self.assertEqual(len(self.watch.stuck(overview(entry(1, 0.0, added=added)), 6)), 1)

    def test_never_swapped(self) -> None:
        added = START - timedelta(hours=30)
        self.assertEqual(self.watch.stuck(overview(entry(1, 0.0, added=added)), 0), [])
        paused = entry(2, 0.0, added=added, state=DownloadState.STOPPED)
        queued = entry(3, 0.0, added=added, state=DownloadState.WAITING)
        no_task = entry(4, 0.0, added=added, task_id=None)
        self.assertEqual(self.watch.stuck(overview(paused, queued, no_task), 6), [])
        unread = overview(entry(5, 0.0, added=added), synced=False)
        self.assertEqual(self.watch.stuck(unread, 6), [])

    def test_a_title_is_swapped_at_most_max_swaps_times(self) -> None:
        added = START - timedelta(hours=7)
        swapped = 0
        for grab_id in range(1, MAX_SWAPS + 3):
            swapped += len(self.watch.stuck(overview(entry(grab_id, 0.0, added=added)), 6))
        self.assertEqual(swapped, MAX_SWAPS)
        other = entry(99, 0.0, added=added, episode=2)
        self.assertEqual(len(self.watch.stuck(overview(other), 6)), 1)


class OutlookTests(unittest.TestCase):
    """What the download journey shows of a download that stopped moving."""

    def setUp(self) -> None:
        self.now = START
        self.watch = StuckWatch(now=lambda: self.now)

    def seen(self, one: DownloadEntry, *, after: timedelta = timedelta(), hours: int = 6,
             synced: bool = True) -> Outlook:
        self.now += after
        self.watch.stuck(overview(one, synced=synced), hours)
        return self.watch.outlook(one, hours, synced=synced)

    def test_a_download_that_moves_says_nothing(self) -> None:
        self.assertEqual(self.seen(entry(1, 0.10)), Outlook())
        self.assertEqual(self.seen(entry(1, 0.20), after=timedelta(hours=1)), Outlook())

    def test_still_for_a_while_says_since_when_and_when_it_is_swapped(self) -> None:
        self.seen(entry(1, 0.40))
        # One slow minute isn't standing still yet.
        self.assertEqual(self.seen(entry(1, 0.4005), after=timedelta(minutes=1)), Outlook())
        self.assertEqual(
            self.seen(entry(1, 0.4005), after=STILL_AFTER),
            Outlook(still_since=START, swap_at=START + timedelta(hours=6)),
        )

    def test_nothing_yet_counts_from_when_the_program_got_it(self) -> None:
        added = START - timedelta(hours=2)
        self.assertEqual(
            self.seen(entry(1, 0.0, added=added)),
            Outlook(still_since=added, swap_at=added + timedelta(hours=6)),
        )

    def test_why_it_will_never_be_swapped(self) -> None:
        added = START - timedelta(hours=2)
        still = entry(1, 0.0, added=added)
        self.assertEqual(
            self.seen(still, hours=0), Outlook(still_since=added, swap_never="swaps_off")
        )
        self.assertEqual(
            self.seen(still, synced=False), Outlook(still_since=added, swap_never="program_unread")
        )
        paused = entry(2, 0.0, added=added, state=DownloadState.STOPPED)
        self.assertEqual(self.seen(paused), Outlook(swap_never="paused"))
        queued = entry(3, 0.0, added=added, state=DownloadState.WAITING)
        self.assertEqual(self.seen(queued), Outlook())

    def test_tried_often_enough(self) -> None:
        added = START - timedelta(hours=7)
        for grab_id in range(1, MAX_SWAPS + 1):
            self.seen(entry(grab_id, 0.0, added=added))
        self.assertEqual(
            self.seen(entry(50, 0.0, added=added)),
            Outlook(still_since=added, swap_never="tried_enough"),
        )

    def test_a_swap_is_remembered_until_its_new_release_shows(self) -> None:
        old = entry(1, 0.0, added=START - timedelta(hours=7))
        self.assertEqual(self.watch.swaps_done(MediaType.TV, 7, 1, 1), 0)
        [due] = self.watch.stuck(overview(old), 6)
        [waiting] = self.watch.unreplaced()
        self.assertEqual((waiting.entry, waiting.at, waiting.removed), (old, START, False))
        self.watch.removed(due)
        self.assertTrue(self.watch.unreplaced()[0].removed)
        self.assertEqual(self.watch.swaps_done(MediaType.TV, 7, 1, 1), 1)
        self.watch.stuck(overview(old), 6)  # still listed for a moment: not the new release
        self.assertEqual(len(self.watch.unreplaced()), 1)
        self.watch.stuck(overview(entry(2, 0.1)), 6)
        self.assertEqual(self.watch.unreplaced(), ())
        self.assertEqual(self.watch.swaps_done(MediaType.TV, 7, 1, 1), 1)

    def test_stopping_the_look_for_a_new_release_drops_only_the_memory(self) -> None:
        [due] = self.watch.stuck(overview(entry(1, 0.0, added=START - timedelta(hours=7))), 6)
        self.assertFalse(self.watch.stop_looking(due))  # still in the program: nothing to stop
        self.assertEqual(len(self.watch.unreplaced()), 1)
        self.watch.removed(due)
        self.assertTrue(self.watch.stop_looking(due))
        self.assertEqual(self.watch.unreplaced(), ())
        self.assertFalse(self.watch.stop_looking(due))
        self.assertEqual(self.watch.swaps_done(MediaType.TV, 7, 1, 1), 1)  # what was tried stays

    def test_a_swap_that_did_not_happen_is_not_counted(self) -> None:
        [due] = self.watch.stuck(overview(entry(1, 0.0, added=START - timedelta(hours=7))), 6)
        self.watch.kept(due)
        self.assertEqual(self.watch.unreplaced(), ())
        self.assertEqual(self.watch.swaps_done(MediaType.TV, 7, 1, 1), 0)


class SharedWatchTests(unittest.IsolatedAsyncioTestCase):
    async def test_the_journey_reads_the_watch_the_swappers_feed(self) -> None:
        asyncio.get_running_loop().slow_callback_duration = 1.0  # httpx loads its CA bundle
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as folder:
            services = await Services.create(AppPaths(Path(folder)))
            try:
                journey = cast(Journey, services.ready_watch._journey)
                self.assertIs(journey._stuck, services.stuck_watch)
            finally:
                await services.aclose()


class AvoidedTests(unittest.TestCase):
    def test_every_release_of_the_same_episode(self) -> None:
        stuck = record(3, title="Show.S01E01.1080p-NEW")
        history = [
            record(1, title="Show.S01E01.720p-OLD"),
            record(2, episode=2, title="Show.S01E02.1080p-GRP"),
            stuck,
        ]
        keys = avoided(history, stuck)
        self.assertIn("show.s01e01.1080p-new", keys)
        self.assertIn("show.s01e01.720p-old", keys)
        self.assertIn(f"{3:040x}", keys)
        self.assertNotIn("show.s01e02.1080p-grp", keys)


class TriedEnoughTests(unittest.TestCase):
    """A title whose grabs keep dying is given up on, also across restarts (the history remembers)."""

    def grabs(self, count: int, *, episode: int = 1, days_ago: float = 0.0) -> list[DownloadRecord]:
        return [
            record(100 + number, episode, f"Show.S01E{episode:02d}.release{number}").model_copy(
                update={"downloaded_at": START - timedelta(days=days_ago, hours=number)}
            )
            for number in range(count)
        ]

    def test_the_limit_is_a_handful_of_grabs_within_a_week(self) -> None:
        self.assertEqual((GIVE_UP_AFTER, GIVE_UP_DAYS), (4, 7))

    def test_enough_grabs_of_the_same_episode_in_the_week(self) -> None:
        history = self.grabs(GIVE_UP_AFTER)
        self.assertTrue(tried_enough(history, history[0], START))

    def test_one_less_is_still_tried(self) -> None:
        history = self.grabs(GIVE_UP_AFTER - 1)
        self.assertFalse(tried_enough(history, history[0], START))

    def test_old_grabs_dont_count(self) -> None:
        history = self.grabs(GIVE_UP_AFTER, days_ago=GIVE_UP_DAYS + 1)
        self.assertFalse(tried_enough(history, history[0], START))

    def test_other_episodes_dont_count(self) -> None:
        history = [*self.grabs(GIVE_UP_AFTER - 1), *self.grabs(5, episode=2)]
        self.assertFalse(tried_enough(history, history[0], START))

    def test_a_season_pack_counts_for_itself_only(self) -> None:
        pack = record(900, title="Show.S01.1080p").model_copy(update={"episode": None})
        self.assertFalse(tried_enough([*self.grabs(5), pack], pack, START))

    def test_the_record_counts_even_when_the_history_doesnt_hold_it_yet(self) -> None:
        history = self.grabs(GIVE_UP_AFTER - 1)
        stuck = record(999, title="Show.S01E01.new")
        self.assertTrue(tried_enough(history, stuck, START))


class GivenUpWatchTests(unittest.TestCase):
    def test_a_given_up_download_shows_it_was_tried_enough_and_is_not_due_again(self) -> None:
        now = START
        watch = StuckWatch(now=lambda: now)
        one = entry(1, 0.4)
        watch.stuck(overview(one), 6)
        now += timedelta(hours=7)
        [due] = watch.stuck(overview(one), 6)
        watch.gave_up(due)
        self.assertEqual(watch.outlook(one, 6, synced=True).swap_never, "tried_enough")
        self.assertEqual(watch.swaps_done(MediaType.TV, 7, 1, 1), 0)  # nothing was swapped away
        self.assertEqual(watch.unreplaced(), ())  # and none waits for a new release


class SettingTests(unittest.TestCase):
    def test_the_nearest_choice(self) -> None:
        self.assertEqual(Settings().stuck_swap_hours, 6)
        self.assertEqual(Settings(stuck_swap_hours=0).stuck_swap_hours, 0)
        self.assertEqual(Settings(stuck_swap_hours=5).stuck_swap_hours, 6)
        self.assertEqual(Settings(stuck_swap_hours=100).stuck_swap_hours, 24)
        self.assertEqual(Settings(stuck_swap_hours="x").stuck_swap_hours, 6)


if __name__ == "__main__":
    unittest.main()
