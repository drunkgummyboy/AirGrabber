"""Which titles the person picked a download for (app/services/by_hand.py): the one fact an upgrade
needs to replace its old copy by itself (owner 2026-12-25, "Replace if I chose it")."""

from __future__ import annotations

import tempfile
import unittest
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest import mock

from app.models import GrabTarget, MediaType
from app.services.by_hand import KEPT_FOR, MOST, ByHand, title_of
from app.services.downloads import DownloadService
from app.services.quick_download import QuickDownloadService
from app.services.search import TorrentSearchService
from tests.test_quick_download import EPISODE, PACK, SEASON, TARGET, downloads
from tests.test_search import MIB, fake, release, settings_service

NOW = datetime(2026, 12, 25, 12, tzinfo=UTC)
FILM = GrabTarget(media_type=MediaType.MOVIE, media_id=8202)


class StoreTests(unittest.TestCase):
    def test_the_keys_are_the_journeys(self) -> None:
        self.assertEqual(title_of(FILM), "movie:8202")
        self.assertEqual(title_of(TARGET), "episode:44933:2:1")
        self.assertEqual(title_of(PACK), "season:44933:2")

    def test_a_marked_title_is_chosen_and_an_unknown_one_is_not(self) -> None:
        marks = ByHand(None, now=lambda: NOW)
        self.assertFalse(marks.chosen("movie:8202"))
        marks.mark(FILM)
        self.assertTrue(marks.chosen("movie:8202"))
        self.assertFalse(marks.chosen("movie:1"))
        self.assertEqual(marks.keys(), ["movie:8202"])

    def test_it_survives_a_restart_and_lapses(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "by-hand.json"
            ByHand(path, now=lambda: NOW).mark(FILM)
            self.assertTrue(ByHand(path, now=lambda: NOW + timedelta(days=1)).chosen("movie:8202"))
            late = ByHand(path, now=lambda: NOW + KEPT_FOR + timedelta(hours=1))
            self.assertFalse(late.chosen("movie:8202"))

    def test_the_file_holds_keys_and_times_only(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "by-hand.json"
            ByHand(path, now=lambda: NOW).mark(FILM)
            self.assertEqual(path.read_text(encoding="utf-8"), '{"movie:8202": "2026-12-25T12:00:00+00:00"}')

    def test_it_is_capped(self) -> None:
        marks = ByHand(None, now=lambda: NOW)
        for number in range(MOST + 20):
            marks.mark(GrabTarget(media_type=MediaType.MOVIE, media_id=number))
        self.assertEqual(len(marks.keys()), MOST)

    def test_a_damaged_file_is_an_empty_memory(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "by-hand.json"
            path.write_text("{oops", encoding="utf-8")
            self.assertFalse(ByHand(path, now=lambda: NOW).chosen("movie:8202"))


class PickedTests(unittest.TestCase):
    def test_a_download_service_tells_the_memory_and_works_without_one(self) -> None:
        service = DownloadService(mock.Mock(), mock.Mock(), mock.Mock(), mock.Mock(), Path("."))
        service.picked(FILM)  # nothing to tell: fine
        marks = ByHand(None, now=lambda: NOW)
        service.use_by_hand(marks)
        service.picked(FILM)
        self.assertTrue(marks.chosen("movie:8202"))


class QuickDownloadMarksTests(unittest.IsolatedAsyncioTestCase):
    def service(self, grabber: mock.Mock) -> QuickDownloadService:
        prefs = settings_service()
        found = release("Severance S02E01 1080p WEB-A", h=1, seeders=900, size=700 * MIB)
        search = TorrentSearchService([fake("a", result=[found])], prefs) 
        return QuickDownloadService(search, grabber, prefs, timeout=5.0)

    async def test_a_persons_own_click_is_picked(self) -> None:
        grabber = downloads()
        await self.service(grabber).download(EPISODE, TARGET, by_hand=True)
        grabber.picked.assert_called_once_with(TARGET)

    async def test_an_automatic_download_never_is(self) -> None:
        grabber = downloads()
        await self.service(grabber).download(EPISODE, TARGET)
        grabber.picked.assert_not_called()

    async def test_a_swap_is_not_a_pick_though_it_is_queued_as_a_click(self) -> None:
        grabber = downloads()
        await self.service(grabber).download(EPISODE, TARGET, by_hand=True, avoid=("old.release",))
        grabber.picked.assert_not_called()

    async def test_nothing_found_is_not_a_pick(self) -> None:
        grabber = downloads()
        prefs = settings_service()
        search = TorrentSearchService([fake("a", result=[])], prefs) 
        await QuickDownloadService(search, grabber, prefs, timeout=5.0).download(
            SEASON, PACK, by_hand=True
        )
        grabber.picked.assert_not_called()


if __name__ == "__main__":
    unittest.main()
