"""QuickDownloadService: search to completion (30 s cap), pick, grab; nothing found; failures."""

from __future__ import annotations

import asyncio
import unittest
from collections.abc import Callable
from unittest import mock

from app.models import (
    DownloadEntry,
    DownloadRecord,
    DownloadsOverview,
    DownloadState,
    GrabOutcome,
    GrabResult,
    GrabTarget,
    MediaType,
    QuickDownloadResult,
    SearchKind,
    SearchRequest,
    TorrentRelease,
)
from app.i18n import t
from app.services.downloads import (
    NO_LINK,
    NO_REMOTE_FALLBACK,
    DownloadService,
    GrabError,
    ProgramInTorrent,
    ReleaseError,
)
from app.indexers import IndexerUnavailable
from app.services.remote import ReleaseRefused
from app.services.quick_download import (
    SOURCES_RESTING,
    QuickDownloadService,
    SourcesResting,
    request_label,
)
from app.services.search import TorrentSearchService
from tests.test_search import MIB, fake, release, running_searches, settings_service

LOGGER = "app.services.quick_download"
EPISODE = SearchRequest(
    kind=SearchKind.EPISODE,
    title="Severance",
    year=2022,
    season=2,
    episode=1,
    queries=("Severance S02E01",),
)
TARGET = GrabTarget(media_type=MediaType.TV, media_id=44933, season=2, episode=1)
SEASON = SearchRequest(
    kind=SearchKind.SEASON, title="Severance", year=2022, season=2, queries=("Severance S02",)
)
PACK = GrabTarget(media_type=MediaType.TV, media_id=44933, season=2)
SAVED = GrabResult(outcome=GrabOutcome.SAVED, path="C:/watch/x.torrent", message="Saved x.torrent")
LINK = "https://prowlarr.example/download?apikey=SECRET"


class PageStatus:
    """What QuickDownloadService reads of DownloadStatusService: its latest overview."""

    def __init__(self, latest: DownloadsOverview | None) -> None:
        self.latest = latest


def page_entry(
    media_type: MediaType,
    media_id: int,
    season: int | None,
    episode: int | None,
    state: DownloadState,
    *,
    title: str = "Severance",
) -> DownloadEntry:
    """A grab on the Downloads page in `state` (its record: the history's)."""
    return DownloadEntry(
        record=DownloadRecord(
            id=1,
            media_type=media_type,
            media_id=media_id,
            season=season,
            episode=episode,
            release_title=title,
        ),
        title=title,
        state=state,
    )


def downloads(result: GrabResult = SAVED) -> mock.Mock:
    """A DownloadService whose history starts empty and records what `grab` grabbed."""
    service = mock.Mock(spec=DownloadService)
    grabbed: set[GrabTarget] = set()

    async def grab(release: TorrentRelease, target: GrabTarget) -> GrabResult:
        grabbed.add(target)
        return result

    async def has_grabbed(target: GrabTarget) -> bool:
        return target in grabbed

    service.grab = mock.AsyncMock(side_effect=grab)
    service.has_grabbed = mock.AsyncMock(side_effect=has_grabbed)
    return service


class QuickDownloadTests(unittest.IsolatedAsyncioTestCase):
    def service(
        self,
        indexers: list[object],
        grabber: mock.Mock,
        *,
        timeout: float = 30.0,
        **settings: object,
    ) -> QuickDownloadService:
        prefs = settings_service(**settings)
        search = TorrentSearchService(indexers, prefs)  # type: ignore[arg-type]
        return QuickDownloadService(search, grabber, prefs, timeout=timeout)

    async def test_picks_the_best_release_and_grabs_it(self) -> None:
        small = release("Severance S02E01 1080p WEB-A", h=1, seeders=900, size=10 * MIB)
        hd = release("Severance S02E01 720p WEB-B", h=2, seeders=500, size=600 * MIB)
        full_hd = release(
            "Severance S02E01 1080p WEB-C", h=3, seeders=40, size=1200 * MIB, download_url=LINK
        )
        grabber = downloads()
        service = self.service(
            [fake("a", result=[small, hd]), fake("b", result=[full_hd], delay=0.05)], grabber
        )
        with self.assertLogs(LOGGER, "INFO") as logs:
            result = await service.download(EPISODE, TARGET)
        self.assertEqual(
            result,
            QuickDownloadResult(
                found=True,
                release_title=full_hd.title,
                quality="1080p",
                seeders=40,
                size_bytes=1200 * MIB,  # the Download button's "Picked 1080p · 1.2 GB" tip
                grab=SAVED,
            ),
        )
        grabber.grab.assert_awaited_once()
        picked, target = grabber.grab.await_args.args
        self.assertEqual(picked.title, full_hd.title)
        self.assertEqual(target, TARGET)
        text = "\n".join(logs.output)
        self.assertIn("Severance S02E01", text)
        self.assertNotIn("SECRET", text)
        self.assertNotIn(full_hd.title, text)  # no release objects or titles in the log
        self.assertNotIn("http", text)

    async def test_a_swap_leaves_out_what_was_fetched_before(self) -> None:
        stuck = release("Severance S02E01 1080p WEB-C", h=3, seeders=900, size=1200 * MIB)
        older = release("Severance S02E01 1080p WEB-D", h=4, seeders=800, size=1200 * MIB)
        other = release("Severance S02E01 1080p WEB-E", h=5, seeders=40, size=1200 * MIB)
        grabber = downloads()
        service = self.service([fake("a", result=[stuck, older, other])], grabber)
        avoid = (stuck.title.casefold(), (older.info_hash or "").casefold())
        result = await service.download(EPISODE, TARGET, again=True, avoid=avoid)
        self.assertEqual(result.release_title, other.title)

    async def test_nothing_found_grabs_nothing(self) -> None:
        fake_release = release("Severance S02E01 1080p WEB.exe", h=1)
        wrong = release("Severance S02E02 1080p WEB", h=2)
        grabber = downloads()
        service = self.service([fake("a", result=[fake_release, wrong])], grabber)
        result = await service.download(EPISODE, TARGET)
        self.assertEqual(result, QuickDownloadResult(found=False))
        grabber.grab.assert_not_awaited()

    async def test_no_sources_at_all(self) -> None:
        grabber = downloads()
        service = self.service([fake("a", kinds=[SearchKind.MOVIE])], grabber)
        self.assertFalse((await service.download(EPISODE, TARGET)).found)
        grabber.grab.assert_not_awaited()

    async def test_stops_waiting_after_the_timeout_and_picks_from_what_arrived(self) -> None:
        arrived = release("Severance S02E01 720p WEB-A", h=1, size=600 * MIB)
        slow = fake("slow", gate=asyncio.Event())  # never answers
        grabber = downloads()
        service = self.service([fake("fast", result=[arrived]), slow], grabber, timeout=0.2)
        with self.assertLogs(LOGGER, "INFO") as logs:
            result = await service.download(EPISODE, TARGET)
        self.assertEqual(result.release_title, arrived.title)
        self.assertTrue(slow.cancelled)
        self.assertEqual(running_searches(), [])
        self.assertTrue(any("stopped waiting" in line for line in logs.output))

    async def test_once_a_pick_is_in_the_slow_sources_get_only_the_grace(self) -> None:
        arrived = release("Severance S02E01 1080p WEB-A", h=1, size=1200 * MIB)
        slow = fake("slow", gate=asyncio.Event())  # never answers
        grabber = downloads()
        prefs = settings_service()
        search = TorrentSearchService([fake("fast", result=[arrived]), slow], prefs)
        service = QuickDownloadService(search, grabber, prefs, timeout=30.0, grace=0.1)
        result = await asyncio.wait_for(service.download(EPISODE, TARGET), timeout=5)
        self.assertEqual(result.release_title, arrived.title)
        self.assertTrue(slow.cancelled)
        self.assertEqual(running_searches(), [])

    async def test_nothing_pickable_yet_waits_for_the_timeout_not_the_grace(self) -> None:
        unwanted = release("Severance S02E01 CAM", h=1, size=1)  # nothing a pick would take
        later = release("Severance S02E01 1080p WEB-B", h=2, size=1200 * MIB)
        gate = asyncio.Event()
        slow = fake("slow", result=[later], gate=gate)
        grabber = downloads()
        prefs = settings_service()
        search = TorrentSearchService([fake("fast", result=[unwanted]), slow], prefs)
        service = QuickDownloadService(search, grabber, prefs, timeout=5.0, grace=0.01)
        loop = asyncio.get_running_loop()
        loop.call_later(0.2, gate.set)  # after the grace would have run out
        result = await service.download(EPISODE, TARGET)
        self.assertEqual(result.release_title, later.title)

    async def test_timeout_with_nothing_arrived(self) -> None:
        grabber = downloads()
        service = self.service([fake("slow", gate=asyncio.Event())], grabber, timeout=0.05)
        self.assertEqual(await service.download(EPISODE, TARGET), QuickDownloadResult(found=False))
        grabber.grab.assert_not_awaited()

    async def test_grab_errors_propagate(self) -> None:
        grabber = downloads()
        grabber.grab.side_effect = GrabError("No torrent program is set up on this PC.")
        hit = release("Severance S02E01 1080p WEB-A", h=1)
        service = self.service([fake("a", result=[hit])], grabber)
        with self.assertRaisesRegex(GrabError, "No torrent program"):
            await service.download(EPISODE, TARGET)

    async def test_uses_the_settings_for_the_pick(self) -> None:
        hd = release("Severance S02E01 720p WEB-A", h=1, size=600 * MIB, seeders=5)
        full_hd = release("Severance S02E01 1080p WEB-B", h=2, size=1200 * MIB, seeders=50)
        grabber = downloads()
        service = self.service([fake("a", result=[full_hd, hd])], grabber, quality="720p")
        result = await service.download(EPISODE, TARGET)
        self.assertEqual(result.release_title, hd.title)
        self.assertEqual(result.quality, "720p")

    async def test_progress(self) -> None:
        hit = release("Severance S02E01 1080p WEB-A", h=1)
        grabber = downloads(GrabResult(outcome=GrabOutcome.OPENED, message="Opened in qBittorrent"))
        service = self.service([fake("a", result=[hit]), fake("b", delay=0.05)], grabber)
        messages: list[str] = []
        result = await service.download(EPISODE, TARGET, progress=messages.append)
        self.assertEqual(result.grab and result.grab.outcome, GrabOutcome.OPENED)
        self.assertEqual(messages[0], "Searching… 0 found, 2 sources still searching")
        self.assertIn("Searching… 1 found, 1 source still searching", messages)
        self.assertEqual(messages[-2:], ["Searching… 1 found", "Grabbing the best one…"])

    async def test_quality_is_none_without_a_resolution(self) -> None:
        hit = TorrentRelease(
            title="Severance S02E01 WEB-A", source="a", seeders=3, size_bytes=0, info_hash="a" * 40
        )
        service = self.service([fake("a", result=[hit])], downloads())
        result = await service.download(EPISODE, TARGET)
        self.assertTrue(result.found)
        self.assertIsNone(result.quality)

    # One download per target at a time.

    async def test_concurrent_downloads_of_one_target_grab_once(self) -> None:
        hit = release("Severance S02E01 1080p WEB-A", h=1)
        indexer = fake("a", result=[hit], delay=0.05)
        grabber = downloads()
        service = self.service([indexer], grabber)
        with self.assertLogs(LOGGER, "INFO") as logs:
            first, second = await asyncio.gather(
                service.download(EPISODE, TARGET), service.download(EPISODE, TARGET)
            )
        self.assertTrue(first.found)
        self.assertEqual(second, QuickDownloadResult(found=False, already_downloaded=True))
        grabber.grab.assert_awaited_once()
        self.assertEqual(len(indexer.requests), 1)  # the second call never searched
        self.assertTrue(any("already downloaded" in line for line in logs.output))
        self.assertEqual(service._target_locks, {})  # dropped once free

    async def test_already_downloaded_target_never_searches(self) -> None:
        indexer = fake("a", result=[release("Severance S02E01 1080p WEB-A", h=1)])
        grabber = downloads()
        grabber.has_grabbed.side_effect = None
        grabber.has_grabbed.return_value = True
        service = self.service([indexer], grabber)
        result = await service.download(EPISODE, TARGET)
        self.assertEqual(result, QuickDownloadResult(found=False, already_downloaded=True))
        self.assertEqual(indexer.requests, [])
        grabber.grab.assert_not_awaited()
        grabber.has_grabbed.assert_awaited_once_with(TARGET)

    async def test_downloading_again_searches_and_grabs_anyway(self) -> None:
        indexer = fake("a", result=[release("Severance S02E01 1080p WEB-A", h=1)])
        grabber = downloads()
        grabber.has_grabbed.side_effect = None
        grabber.has_grabbed.return_value = True
        service = self.service([indexer], grabber)
        result = await service.download(EPISODE, TARGET, again=True)  # ↻ Again → Auto
        self.assertTrue(result.found)
        self.assertFalse(result.already_downloaded)
        self.assertEqual(len(indexer.requests), 1)
        grabber.grab.assert_awaited_once()
        grabber.has_grabbed.assert_not_awaited()

    # -- a person's own click (2026-12-19, Tulsa King S01) ----------------------------------------

    def hand_service(
        self, page: DownloadsOverview | None, *, recent: bool = False
    ) -> tuple[QuickDownloadService, mock.Mock, object]:
        """A service whose history holds every target; the page shows `page`; `recent`: the grab
        was made in the last two minutes."""
        indexer = fake("a", result=[release("Severance S02 1080p WEB-A", h=1)])
        grabber = downloads()
        grabber.has_grabbed.side_effect = None
        grabber.has_grabbed.return_value = True
        grabber.grabbed_since = mock.AsyncMock(return_value=recent)
        service = self.service([indexer], grabber)
        service.attach_page(PageStatus(page))
        return service, grabber, indexer

    async def test_a_click_goes_ahead_when_the_old_grab_left_the_page(self) -> None:
        service, grabber, indexer = self.hand_service(DownloadsOverview())
        result = await service.download(SEASON, PACK, by_hand=True)
        self.assertTrue(result.found)
        self.assertFalse(result.already_downloaded)
        grabber.grab.assert_awaited_once()
        self.assertEqual(len(indexer.requests), 1)  # type: ignore[attr-defined]

    async def test_the_automatic_downloads_still_skip_the_history(self) -> None:
        service, grabber, indexer = self.hand_service(DownloadsOverview())
        result = await service.download(SEASON, PACK)
        self.assertEqual(result, QuickDownloadResult(found=False, already_downloaded=True))
        grabber.grab.assert_not_awaited()
        self.assertEqual(indexer.requests, [])  # type: ignore[attr-defined]

    async def test_a_click_is_refused_while_the_grab_is_on_the_page(self) -> None:
        for target in (PACK, TARGET):
            with self.subTest(target=target):
                on_page = DownloadsOverview(
                    entries=(
                        page_entry(
                            MediaType.TV, 44933, 2, target.episode, DownloadState.DOWNLOADING
                        ),
                    )
                )
                service, grabber, indexer = self.hand_service(on_page)
                result = await service.download(SEASON, target, by_hand=True)
                self.assertEqual(
                    result,
                    QuickDownloadResult(found=False, already_downloaded=True, on_the_page=True),
                )
                grabber.grab.assert_not_awaited()
                self.assertEqual(indexer.requests, [])  # type: ignore[attr-defined]

    async def test_a_finished_grab_on_the_page_also_stops_a_click(self) -> None:
        film = GrabTarget(media_type=MediaType.MOVIE, media_id=557)
        page = DownloadsOverview(
            entries=(page_entry(MediaType.MOVIE, 557, None, None, DownloadState.READY),)
        )
        service, grabber, _ = self.hand_service(page)
        result = await service.download(SEASON, film, by_hand=True)
        self.assertTrue(result.on_the_page)
        grabber.grab.assert_not_awaited()

    async def test_a_grab_the_program_never_had_is_not_on_its_way(self) -> None:
        page = DownloadsOverview(
            entries=(page_entry(MediaType.TV, 44933, 2, None, DownloadState.NOT_FOUND),)
        )
        service, grabber, _ = self.hand_service(page)
        result = await service.download(SEASON, PACK, by_hand=True)
        self.assertTrue(result.found)
        grabber.grab.assert_awaited_once()

    async def test_a_grab_of_the_last_two_minutes_stops_a_click(self) -> None:
        service, grabber, _ = self.hand_service(DownloadsOverview(), recent=True)
        result = await service.download(SEASON, PACK, by_hand=True)
        self.assertEqual(
            result, QuickDownloadResult(found=False, already_downloaded=True, on_the_page=True)
        )
        grabber.grab.assert_not_awaited()

    async def test_without_a_look_at_the_page_every_grab_counts(self) -> None:
        service, grabber, _ = self.hand_service(None)  # no check of the page done yet
        result = await service.download(SEASON, PACK, by_hand=True)
        self.assertEqual(result, QuickDownloadResult(found=False, already_downloaded=True))
        grabber.grab.assert_not_awaited()

    async def test_a_pack_of_several_seasons_on_the_page_counts_for_each_season(self) -> None:
        page = DownloadsOverview(
            entries=(
                page_entry(
                    MediaType.TV, 44933, 1, None, DownloadState.DOWNLOADING,
                    title="Severance S01-S03 1080p",
                ),
            )
        )
        service, grabber, _ = self.hand_service(page)
        result = await service.download(SEASON, PACK, by_hand=True)  # season 2
        self.assertTrue(result.on_the_page)
        grabber.grab.assert_not_awaited()

    async def test_different_targets_download_side_by_side(self) -> None:
        gate = asyncio.Event()
        indexer = fake("a", gate=gate)
        service = self.service([indexer], downloads())
        other = TARGET.model_copy(update={"episode": 2})
        both = asyncio.gather(service.download(EPISODE, TARGET), service.download(EPISODE, other))
        await asyncio.wait_for(_until(lambda: len(indexer.requests) == 2), timeout=5)
        gate.set()
        results = await both
        self.assertEqual([r.found for r in results], [False, False])

    async def test_a_cancelled_waiter_releases_its_lock_entry(self) -> None:
        gate = asyncio.Event()
        service = self.service([fake("a", gate=gate)], downloads())
        first = asyncio.create_task(service.download(EPISODE, TARGET))
        second = asyncio.create_task(service.download(EPISODE, TARGET))
        await asyncio.sleep(0.01)
        second.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await second
        gate.set()
        await first
        self.assertEqual(service._target_locks, {})

    async def test_a_pick_holding_a_program_gives_way_to_the_next_best(self) -> None:
        bad = release("Severance S02E01 1080p WEB-A", h=1, seeders=900, size=1200 * MIB)
        good = release("Severance S02E01 1080p WEB-B", h=2, seeders=40, size=1200 * MIB)
        grabber = downloads()
        real_grab = grabber.grab.side_effect
        tried: list[str] = []

        async def grab(chosen: TorrentRelease, target: GrabTarget) -> GrabResult:
            tried.append(chosen.title)
            if chosen.title == bad.title:
                raise ProgramInTorrent("holds a program")
            result: GrabResult = await real_grab(chosen, target)
            return result

        grabber.grab.side_effect = grab
        result = await self.service([fake("a", result=[bad, good])], grabber).download(EPISODE, TARGET)
        self.assertEqual(tried, [bad.title, good.title])
        self.assertTrue(result.found)
        self.assertEqual(result.release_title, good.title)

    async def test_a_release_without_a_link_falls_through_to_the_next_pick(self) -> None:
        linkless = release("Severance S02E01 1080p WEB-A", h=1, seeders=900, size=1200 * MIB)
        no_torrent = release("Severance S02E01 1080p WEB-B", h=2, seeders=500, size=1200 * MIB)
        good = release("Severance S02E01 1080p WEB-C", h=3, seeders=40, size=1200 * MIB)
        grabber = downloads()
        real_grab = grabber.grab.side_effect
        tried: list[str] = []

        async def grab(chosen: TorrentRelease, target: GrabTarget) -> GrabResult:
            tried.append(chosen.title)
            if chosen.title == linkless.title:
                raise ReleaseError(t(NO_LINK))
            if chosen.title == no_torrent.title:
                raise ReleaseError(t(NO_REMOTE_FALLBACK))
            result: GrabResult = await real_grab(chosen, target)
            return result

        grabber.grab.side_effect = grab
        service = self.service([fake("a", result=[linkless, no_torrent, good])], grabber)
        result = await service.download(EPISODE, TARGET)
        self.assertEqual(tried, [linkless.title, no_torrent.title, good.title])
        self.assertEqual(result.release_title, good.title)

    async def test_when_no_pick_can_be_grabbed_the_last_reason_is_raised(self) -> None:
        picks = [
            release(f"Severance S02E01 1080p WEB-{n}", h=n, seeders=100 - n, size=1200 * MIB)
            for n in range(1, 4)
        ]
        grabber = downloads()
        grabber.grab.side_effect = ReleaseError(t(NO_LINK))
        with self.assertRaisesRegex(ReleaseError, "No .torrent file or magnet link"):
            await self.service([fake("a", result=picks)], grabber).download(EPISODE, TARGET)
        self.assertEqual(grabber.grab.await_count, 3)

    async def test_a_release_the_program_turns_down_falls_through_to_the_next_pick(self) -> None:
        picks = [release(f"Severance S02E01 1080p WEB-{n}", h=n, size=1200 * MIB) for n in (1, 2)]
        grabber = downloads()
        real_grab = grabber.grab.side_effect

        async def grab(chosen: TorrentRelease, target: GrabTarget) -> GrabResult:
            if chosen.title == picks[0].title:
                raise ReleaseRefused("qBittorrent didn't add the torrent. It may have it already.")
            result: GrabResult = await real_grab(chosen, target)
            return result

        grabber.grab.side_effect = grab
        result = await self.service([fake("a", result=picks)], grabber).download(EPISODE, TARGET)
        self.assertEqual(result.release_title, picks[1].title)

    async def test_a_season_pack_none_can_be_grabbed_is_not_found(self) -> None:
        # found=False, not an error: the queue then fetches the season's episodes one by one.
        packs = [
            release(f"Severance S02 1080p WEB-{n}", h=n, size=12000 * MIB, seeders=90 - n)
            for n in (1, 2)
        ]
        grabber = downloads()
        grabber.grab.side_effect = ReleaseError(t(NO_LINK))
        result = await self.service([fake("a", result=packs)], grabber).download(SEASON, PACK)
        self.assertEqual(result, QuickDownloadResult(found=False))
        self.assertEqual(grabber.grab.await_count, 2)

    async def test_a_program_or_folder_failure_ends_the_download_at_once(self) -> None:
        picks = [release(f"Severance S02E01 1080p WEB-{n}", h=n, size=1200 * MIB) for n in (1, 2)]
        grabber = downloads()
        grabber.grab.side_effect = GrabError("Can't write to the download folder \\\\NAS\\Media")
        with self.assertRaises(GrabError):
            await self.service([fake("a", result=picks)], grabber).download(EPISODE, TARGET)
        grabber.grab.assert_awaited_once()

    async def test_every_source_resting_says_so_instead_of_waiting(self) -> None:
        gave_up = IndexerUnavailable("DOWN: /api answered HTTP 520; gave up after 3 attempts")
        down = fake("down", error=gave_up)
        movies = fake("movies", kinds=[SearchKind.MOVIE])  # sits episode searches out anyway
        prefs = settings_service()
        search = TorrentSearchService([down, movies], prefs, clock=lambda: 0.0)
        grabber = downloads()
        service = QuickDownloadService(search, grabber, prefs, timeout=30.0)
        with self.assertLogs("app.services.search", "WARNING"):
            for _ in range(2):  # two failures in a row: it rests
                self.assertFalse((await service.download(EPISODE, TARGET)).found)
        with self.assertRaises(SourcesResting) as caught:
            await asyncio.wait_for(service.download(EPISODE, TARGET), timeout=1)
        self.assertEqual(str(caught.exception), t(SOURCES_RESTING))
        self.assertIn("resting after repeated failures", str(caught.exception))
        self.assertIsInstance(caught.exception, GrabError)  # the automatic run stops, no try
        self.assertEqual(len(down.requests), 2)
        grabber.grab.assert_not_awaited()

    async def test_when_all_hold_one_nothing_is_grabbed(self) -> None:
        bad = release("Severance S02E01 1080p WEB-A", h=1, seeders=900, size=1200 * MIB)
        grabber = downloads()
        grabber.grab.side_effect = ProgramInTorrent("holds a program")
        result = await self.service([fake("a", result=[bad])], grabber).download(EPISODE, TARGET)
        self.assertFalse(result.found)


async def _until(condition: Callable[[], bool]) -> None:
    while not condition():
        await asyncio.sleep(0.001)


class RequestLabelTests(unittest.TestCase):
    def test_labels(self) -> None:
        self.assertEqual(request_label(EPISODE), "Severance S02E01")
        season = SearchRequest(kind=SearchKind.SEASON, title="Severance", season=2)
        self.assertEqual(request_label(season), "Severance S02")
        movie = SearchRequest(kind=SearchKind.MOVIE, title="Dune", year=2021)
        self.assertEqual(request_label(movie), "Dune (2021)")
        self.assertEqual(request_label(movie.model_copy(update={"year": None})), "Dune")


if __name__ == "__main__":
    unittest.main()
