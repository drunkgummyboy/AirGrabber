"""Pages that update by themselves (docs: 2026-12-18 live-updates contract): the faster checks while a
device says it is looking (`DownloadStatusService.watch`), the `downloads_changed` event, and the
events of the pages that had none (Tonight's picks, the film watchlist, MediaForge's queue)."""

from __future__ import annotations

import asyncio
import json
import unittest
from datetime import UTC, datetime
from unittest import mock

from app.models import (
    DownloadEntry,
    DownloadRecord,
    DownloadsOverview,
    DownloadState,
    FreeSpace,
    MediaType,
    RemoteKind,
    RemoteTask,
)
from app.models.downloads import MovedTo
from app.models.settings import Settings
from app.services import download_status as ds
from app.services.download_status import DownloadStatusService
from app.services.notices import Notices, version_notices
from app.services.phone.downloads_live import MAX_ROWS, live_downloads
from app.services.remote_downloads import RemoteDownloads
from tests.test_download_status import ServiceTestCase, record, task
from tests.test_phone_downloads_page import PageCase

NOW = datetime(2026, 12, 18, 12, 0, tzinfo=UTC)


class WatchingTests(ServiceTestCase):
    """While a device says it is looking, the program is asked every 2 s (a NAS: 5 s)."""

    async def busy(self) -> None:
        await self.add(record("A.S01E01"))
        self.station.tasks = (task("A.S01E01"),)
        await self.service.check()

    async def test_nobody_looking_leaves_today_s_intervals(self) -> None:
        self.assertEqual(self.service.interval(), ds.IDLE_INTERVAL_S)
        await self.busy()
        self.assertEqual(self.service.interval(), ds.BUSY_INTERVAL_S)

    async def test_a_device_looking_means_5_seconds_for_a_nas_program(self) -> None:
        await self.busy()
        self.service.watch("tablet")
        self.assertEqual(self.service.interval(), ds.LIVE_REMOTE_INTERVAL_S)
        self.assertEqual(ds.LIVE_REMOTE_INTERVAL_S, 5.0)

    async def test_a_program_on_this_pc_means_2_seconds(self) -> None:
        await self.busy()
        self.service.watch("tablet")
        with mock.patch.object(
            RemoteDownloads, "on_this_pc", new_callable=mock.PropertyMock, return_value=True
        ):
            self.assertEqual(self.service.interval(), ds.LIVE_INTERVAL_S)
        self.assertEqual(ds.LIVE_INTERVAL_S, 2.0)

    async def test_the_signal_lapses_without_renewal(self) -> None:
        await self.busy()
        self.service.watch("tablet")
        self.clock += ds.WATCH_TTL_S - 0.1
        self.assertTrue(self.service.watching)
        self.clock += 0.2
        self.assertFalse(self.service.watching)
        self.assertEqual(self.service.interval(), ds.BUSY_INTERVAL_S)

    async def test_renewing_keeps_it_going_and_each_device_lapses_by_itself(self) -> None:
        self.service.watch("tablet")
        self.clock += 10
        self.service.watch("tablet")
        self.service.watch("pc")
        self.clock += 10  # the tablet's first 15 s are gone, its renewal and the pc's are not
        self.assertTrue(self.service.watching)
        self.clock += 6  # the tablet's renewal and the pc's too
        self.assertFalse(self.service.watching)

    async def test_the_tk_page_alone_keeps_its_10_seconds(self) -> None:
        self.service.set_visible(True)
        self.assertEqual(self.service.interval(), ds.VISIBLE_INTERVAL_S)

    async def test_the_first_look_checks_at_once(self) -> None:
        loop_task = asyncio.create_task(self.service.run_periodic(start_delay_s=3600))
        self.addCleanup(loop_task.cancel)
        await asyncio.sleep(0)
        self.service.watch("tablet")
        async with asyncio.timeout(2):
            while not self.overviews:
                await asyncio.sleep(0.01)

    async def test_a_program_that_struggles_goes_back_to_the_10_second_pace(self) -> None:
        await self.busy()
        self.service.watch("tablet")
        slow = DownloadsOverview(program="Download Station", synced=True)
        self.service.pace_after(slow, took_s=ds.LIVE_REMOTE_INTERVAL_S + 0.5)
        self.assertEqual(self.service.interval(), ds.VISIBLE_INTERVAL_S)
        # Not yet quick enough to trust: half the live pace is needed.
        self.service.pace_after(slow, took_s=ds.LIVE_REMOTE_INTERVAL_S * 0.8)
        self.assertEqual(self.service.interval(), ds.VISIBLE_INTERVAL_S)
        self.service.pace_after(slow, took_s=0.2)
        self.assertEqual(self.service.interval(), ds.LIVE_REMOTE_INTERVAL_S)

    async def test_a_program_that_does_not_answer_backs_off_too(self) -> None:
        await self.busy()
        self.service.watch("tablet")
        silent = DownloadsOverview(program="Download Station", problem="It didn't answer.")
        self.service.pace_after(silent, took_s=0.1)
        self.assertEqual(self.service.interval(), ds.VISIBLE_INTERVAL_S)

    async def test_free_space_is_measured_at_the_page_pace_while_looked_at(self) -> None:
        self.assertFalse(self.service.watching)
        self.service.watch("tablet")
        self.assertTrue(self.service.looked_at)  # the same rule as the page showing
        self.assertEqual(ds.SPACE_VISIBLE_INTERVAL_S, 5 * 60.0)

    async def test_the_list_of_watchers_stays_small(self) -> None:
        for number in range(ds.MAX_WATCHERS * 3):
            self.service.watch(f"device-{number}")
        self.assertLessEqual(self.service.watcher_count, ds.MAX_WATCHERS)


def entry(
    grab_id: int,
    state: DownloadState = DownloadState.DOWNLOADING,
    progress: float = 0.42,
    *,
    speed: int | None = 4_200_000,
    eta: int | None = 720,
    moved: bool = False,
) -> DownloadEntry:
    release = f"Gold.Rush.S17E0{grab_id}.1080p.WEB.h264-EDITH"
    return DownloadEntry(
        record=DownloadRecord(
            id=grab_id, media_type=MediaType.TV, media_id=7, season=17, episode=grab_id,
            release_title=release, downloaded_at=NOW,
        ),
        title=f"Gold Rush S17E0{grab_id}",
        state=state,
        progress=progress,
        task=RemoteTask(
            name=release, progress=progress, state=state, task_id=f"t{grab_id}", size=1000,
            speed_bps=speed, eta_s=eta,
        ),
        moved_to=MovedTo(folder="D:/Series", shown=("Series",)) if moved else None,
    )


def overview(*entries: DownloadEntry, **fields: object) -> DownloadsOverview:
    base: dict[str, object] = {"program": "Download Station", "synced": True, "checked_at": NOW}
    base.update(fields)
    return DownloadsOverview(entries=entries, **base)


class DownloadsChangedTests(unittest.TestCase):
    def setUp(self) -> None:
        self.notices = Notices()
        self.heard = live_downloads(self.notices.post_downloads_changed)

    def told(self) -> list[dict[str, object]]:
        return [notice.as_json() for notice in self.notices.of_kind("downloads_changed")]

    def test_the_first_overview_is_only_remembered(self) -> None:
        self.heard(overview(entry(1)))
        self.assertEqual(self.told(), [])

    def test_the_same_overview_says_nothing(self) -> None:
        self.heard(overview(entry(1)))
        self.heard(overview(entry(1)))
        self.assertEqual(self.told(), [])

    def test_progress_alone_says_the_rows_new_numbers(self) -> None:
        self.heard(overview(entry(1), entry(2, progress=0.1)))
        self.heard(overview(entry(1, progress=0.5, speed=3_000_000, eta=400), entry(2, progress=0.1)))
        (told,) = self.told()
        self.assertEqual(told["changed"], 0)
        self.assertEqual(
            told["rows"],
            [
                {
                    "row": "grab:1",
                    "state": "downloading",
                    "progress": 0.5,
                    "speed_bps": 3_000_000,
                    "eta_s": 400,
                }
            ],
        )

    def test_a_state_change_says_changed_and_leaves_the_rows_to_the_journey(self) -> None:
        self.heard(overview(entry(1)))
        self.heard(overview(entry(1, DownloadState.READY, 1.0, speed=None, eta=None)))
        (told,) = self.told()
        self.assertEqual((told["changed"], told["rows"]), (1, []))

    def test_a_new_row_a_gone_row_and_a_sorted_row_say_changed(self) -> None:
        self.heard(overview(entry(1)))
        self.heard(overview(entry(1), entry(2)))
        self.heard(overview(entry(2)))
        self.heard(overview(entry(2, moved=True)))
        self.assertEqual([told["changed"] for told in self.told()], [1, 1, 1])

    def test_the_program_failing_or_coming_back_says_changed(self) -> None:
        self.heard(overview(entry(1)))
        self.heard(overview(entry(1), synced=False, problem="It didn't answer."))
        self.heard(overview(entry(1)))
        self.assertEqual([told["changed"] for told in self.told()], [1, 1])

    def test_low_free_space_arriving_says_changed(self) -> None:
        self.heard(overview(entry(1), space=FreeSpace(free_bytes=500 * 1024**3, total_bytes=10**13)))
        self.heard(overview(entry(1), space=FreeSpace(free_bytes=1024**3, total_bytes=10**13, low=True)))
        self.assertEqual([told["changed"] for told in self.told()], [1])

    def test_a_flood_of_moving_rows_just_says_changed(self) -> None:
        first = tuple(self.numbered(number, 0.1) for number in range(MAX_ROWS + 1))
        second = tuple(self.numbered(number, 0.2) for number in range(MAX_ROWS + 1))
        self.heard(overview(*first))
        self.heard(overview(*second))
        (told,) = self.told()
        self.assertEqual((told["changed"], told["rows"]), (1, []))

    @staticmethod
    def numbered(number: int, progress: float) -> DownloadEntry:
        base = entry(1, progress=progress)
        return base.model_copy(update={"record": base.record.model_copy(update={"id": 100 + number})})

    def test_nothing_in_it_names_a_title_a_link_or_a_path(self) -> None:
        self.heard(overview(entry(1, moved=True)))
        self.heard(overview(entry(1, progress=0.9, moved=True)))
        text = json.dumps(self.told())
        for word in ("Gold", "Rush", "EDITH", "http", "magnet", "D:/", "Series"):
            self.assertNotIn(word, text)

    def test_progress_notices_replace_each_other_but_a_change_is_never_dropped(self) -> None:
        self.heard(overview(entry(1)))
        for step in range(1, 5):
            self.heard(overview(entry(1, progress=0.42 + step / 100)))
        self.assertEqual(len(self.told()), 1)  # one progress notice, the latest
        self.assertEqual(self.told()[0]["rows"][0]["progress"], 0.46)  # type: ignore[index]
        self.heard(overview(entry(1, DownloadState.READY, 1.0, speed=None, eta=None)))
        self.heard(overview(entry(1, DownloadState.READY, 1.0, speed=None, eta=None, moved=True)))
        self.assertEqual([told["changed"] for told in self.told()], [0, 1, 1])


class NoticeValuesTests(unittest.TestCase):
    def test_a_progress_notice_replaces_the_one_before_it_wherever_that_is(self) -> None:
        notices = Notices()
        first = notices.post_downloads_changed([{"row": "grab:1", "progress": 0.1}], changed=False)
        notices.post("shows_changed")
        second = notices.post_downloads_changed([{"row": "grab:1", "progress": 0.2}], changed=False)
        kinds = [notice.kind for notice in notices.after(0)]
        self.assertEqual(kinds, ["shows_changed", "downloads_changed"])
        self.assertGreater(second.id, first.id)
        # A device that had everything up to the first one still hears the newer one.
        self.assertEqual([n.kind for n in notices.after(first.id)], ["shows_changed", "downloads_changed"])


class WatchingRouteTests(PageCase):
    async def test_a_device_saying_it_looks_is_remembered_for_15_seconds(self) -> None:
        reply = await self.ask("POST", "/v1/downloads/watching")
        self.assertEqual((reply.status, reply.body), (200, {"ttl_s": 15}))
        self.assertEqual(self.status.watchers, ["dev1"])

    async def test_any_paired_device_may_say_it(self) -> None:
        reply = await self.ask("POST", "/v1/downloads/watching", manager=False)
        self.assertEqual(reply.status, 200)


class OtherPagesEventsTests(unittest.TestCase):
    def test_tonights_picks_changing_posts_shortlist_changed_once_per_change(self) -> None:
        notices = Notices()
        first = Settings()
        heard = version_notices(notices.post_shortlist_changed, first, "phone_shortlist_version")
        heard(first)  # nothing moved
        heard(first.model_copy(update={"phone_shortlist_version": 1}))
        heard(first.model_copy(update={"phone_shortlist_version": 1}))
        heard(first.model_copy(update={"phone_shortlist_version": 2}))
        self.assertEqual([n.kind for n in notices.after(0)], ["shortlist_changed"] * 2)

    def test_the_film_watchlist_changing_posts_watchlist_changed(self) -> None:
        notices = Notices()
        notices.post_watchlist_changed()
        (notice,) = notices.after(0)
        self.assertEqual((notice.kind, dict(notice.values)), ("watchlist_changed", {}))

    def test_the_new_kinds_are_page_signals_not_bell_entries(self) -> None:
        from app.services.notice_store import KEPT_KINDS

        for kind in ("downloads_changed", "shortlist_changed", "watchlist_changed"):
            self.assertNotIn(kind, KEPT_KINDS)

    def test_the_kinds_of_every_page_are_all_known(self) -> None:
        # Documented in the contract: a page's event, so an app refreshes it by itself.
        from app.services.notices import PAGE_EVENTS

        for kind in (
            "downloads_changed", "downloads_count", "shows_changed", "library_changed",
            "shortlist_changed", "watchlist_changed", "requests_changed", "forge_rows", "forge_run",
        ):
            self.assertIn(kind, PAGE_EVENTS)


if __name__ == "__main__":
    unittest.main()
