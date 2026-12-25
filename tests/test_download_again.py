"""Downloading a grab again without a window (app/services/download_again.py): what is queued, and
the server's stuck-download swaps."""

from __future__ import annotations

import asyncio
import unittest
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any

from app.models import (
    DownloadEntry,
    DownloadRecord,
    DownloadsOverview,
    MediaType,
    SearchKind,
    SearchRequest,
    Show,
)
from app.services.download_again import DownloadAgain, StuckSwaps
from app.services.download_queue import QueuedDownload
from app.services.stuck_downloads import StuckWatch
from tests.test_stuck_downloads import START, entry, overview

SHOW = Show(id=7, name="Severance")


class FakeQueue:
    def __init__(self) -> None:
        self.items: list[QueuedDownload] = []

    def add(self, item: QueuedDownload) -> bool:
        self.items.append(item)
        return True


def film_entry() -> DownloadEntry:
    return DownloadEntry(
        record=DownloadRecord(
            id=9,
            media_type=MediaType.MOVIE,
            media_id=558449,
            release_title="Gladiator.II.2024.1080p-GRP",
            downloaded_at=START,
        ),
        title="Gladiator II (2024)",
    )


class DownloadAgainTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.queue = FakeQueue()
        self.films: list[tuple[int, str]] = []

        async def film_request(movie_id: int, label: str) -> SearchRequest:
            self.films.append((movie_id, label))
            return SearchRequest(kind=SearchKind.MOVIE, title="Gladiator II", year=2024)

        self.again = DownloadAgain(self.queue, film_request)

    async def test_an_episode(self) -> None:
        one = entry(1, 0.4).model_copy(update={"show": SHOW})
        self.assertTrue(self.again.entry(one, avoid=("old.release",)))
        (item,) = self.queue.items
        self.assertEqual(item.label, "Severance S01E01")
        self.assertEqual((item.target.media_id, item.target.season, item.target.episode), (7, 1, 1))
        self.assertIs(item.again, True)
        self.assertEqual(item.avoid, ("old.release",))
        assert isinstance(item.request, SearchRequest)
        self.assertIs(item.request.kind, SearchKind.EPISODE)

    async def test_a_season_pack(self) -> None:
        one = entry(1, 0.4).model_copy(update={"show": SHOW})
        pack = one.model_copy(update={"record": one.record.model_copy(update={"episode": None})})
        self.again.entry(pack)
        (item,) = self.queue.items
        self.assertEqual(item.label, "Severance S01")
        assert isinstance(item.request, SearchRequest)
        self.assertIs(item.request.kind, SearchKind.SEASON)

    async def test_an_episode_without_its_show_is_left(self) -> None:
        self.assertFalse(self.again.entry(entry(1, 0.4)))
        self.assertEqual(self.queue.items, [])

    async def test_a_film_asks_tmdb_at_its_turn(self) -> None:
        self.again.entry(film_entry(), avoid=("x",))
        (item,) = self.queue.items
        self.assertEqual(self.films, [])  # not yet
        self.assertEqual(item.target.media_id, 558449)
        assert callable(item.request)
        request = await item.request()
        self.assertEqual(self.films, [(558449, "Gladiator II (2024)")])
        self.assertIs(request.kind, SearchKind.MOVIE)


class FakeOverviews:
    def __init__(self) -> None:
        self.listeners: list[Callable[[DownloadsOverview], None]] = []
        self.removed: list[int | None] = []
        self.problem: str | None = None

    def subscribe(self, listener: Callable[[DownloadsOverview], None]) -> Callable[[], None]:
        self.listeners.append(listener)
        return lambda: self.listeners.remove(listener)

    async def remove(self, item: DownloadEntry) -> str | None:
        self.removed.append(item.record.id)
        return self.problem


class FakeDownloads:
    def __init__(self) -> None:
        self.tried_enough_already = False

    async def avoided(self, record: Any) -> tuple[str, ...]:
        return ("show.s01e01.1080p-grp",)

    async def tried_enough(self, record: Any) -> bool:
        return self.tried_enough_already


class StuckSwapsTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.now = START
        self.overviews = FakeOverviews()
        self.queue = FakeQueue()

        async def no_film(movie_id: int, label: str) -> SearchRequest:
            raise AssertionError("no film here")

        self.told: list[str] = []
        self.gave_up: list[str] = []
        self.hours = 6
        self.downloads = FakeDownloads()
        self.swaps = StuckSwaps(
            self.overviews,
            self.downloads,
            DownloadAgain(self.queue, no_film),
            hours=lambda: self.hours,
            told=lambda one: self.told.append(one.title),
            gave_up=lambda one: self.gave_up.append(one.title),
            watch=StuckWatch(now=lambda: self.now),
        )
        self.swaps.start()
        self.addAsyncCleanup(self.swaps.aclose)

    async def hear(self, *entries: DownloadEntry) -> None:
        for listener in list(self.overviews.listeners):
            listener(overview(*entries))
        for _ in range(5):
            await asyncio.sleep(0)

    def stuck_one(self) -> DownloadEntry:
        return entry(1, 0.4).model_copy(update={"show": SHOW})

    async def test_a_stuck_download_is_removed_then_queued_again(self) -> None:
        await self.hear(self.stuck_one())
        self.now += timedelta(hours=6)
        await self.hear(self.stuck_one())
        self.assertEqual(self.overviews.removed, [1])
        self.assertEqual(self.told, ["Show S01E01"])
        (item,) = self.queue.items
        self.assertEqual(item.avoid, ("show.s01e01.1080p-grp",))

    async def test_a_title_swapped_enough_is_left_alone_and_the_person_is_told(self) -> None:
        self.downloads.tried_enough_already = True
        await self.hear(self.stuck_one())
        self.now += timedelta(hours=6)
        await self.hear(self.stuck_one())
        self.assertEqual(self.overviews.removed, [])  # the task stays where it is
        self.assertEqual(self.queue.items, [])
        self.assertEqual(self.told, [])
        self.assertEqual(self.gave_up, ["Show S01E01"])
        outlook = self.swaps._watch.outlook(self.stuck_one(), 6, synced=True)
        self.assertEqual(outlook.swap_never, "tried_enough")
        await self.hear(self.stuck_one())
        self.assertEqual(self.gave_up, ["Show S01E01"])  # once

    async def test_the_callbacks_get_the_entry_and_may_be_async(self) -> None:
        heard: list[tuple[str, int | None]] = []

        async def told(one: DownloadEntry) -> None:
            await asyncio.sleep(0)
            heard.append(("swapped", one.record.id))

        async def gave_up(one: DownloadEntry) -> None:
            heard.append(("gave_up", one.record.id))

        await self.swaps.aclose()  # this test's own, the setUp's is out of it
        swaps = StuckSwaps(
            self.overviews, self.downloads, DownloadAgain(self.queue, film_request_never),
            hours=lambda: self.hours, told=told, gave_up=gave_up,
            watch=StuckWatch(now=lambda: self.now),
        )
        swaps.start()
        self.addAsyncCleanup(swaps.aclose)
        self.downloads.tried_enough_already = True
        await self.hear(self.stuck_one())
        self.now += timedelta(hours=6)
        await self.hear(self.stuck_one())
        self.downloads.tried_enough_already = False
        self.assertEqual(heard, [("gave_up", 1)])

    async def test_a_callback_that_fails_never_stops_the_swap(self) -> None:
        def told(one: DownloadEntry) -> None:
            raise RuntimeError("the notice failed")

        await self.swaps.aclose()  # this test's own, the setUp's is out of it
        queue = FakeQueue()
        swaps = StuckSwaps(
            self.overviews, self.downloads, DownloadAgain(queue, film_request_never),
            hours=lambda: self.hours, told=told, watch=StuckWatch(now=lambda: self.now),
        )
        swaps.start()
        self.addAsyncCleanup(swaps.aclose)
        await self.hear(self.stuck_one())
        self.now += timedelta(hours=6)
        with self.assertLogs("app.services.download_again", "WARNING") as logged:
            await self.hear(self.stuck_one())
        self.assertEqual(len(queue.items), 1)  # still queued again
        self.assertNotIn("the notice failed", "\n".join(logged.output))

    async def test_one_that_cant_be_removed_isnt_queued(self) -> None:
        self.overviews.problem = "Download Station didn't answer"
        await self.hear(self.stuck_one())
        self.now += timedelta(hours=6)
        await self.hear(self.stuck_one())
        self.assertEqual(self.overviews.removed, [1])
        self.assertEqual(self.queue.items, [])
        self.assertEqual(self.told, [])

    async def test_never_while_switched_off(self) -> None:
        self.hours = 0
        await self.hear(self.stuck_one())
        self.now += timedelta(hours=60)
        await self.hear(self.stuck_one())
        self.assertEqual(self.overviews.removed, [])

    async def test_aclose_lets_go(self) -> None:
        await self.swaps.aclose()
        self.assertEqual(self.overviews.listeners, [])


class StuckSwapsMemoryTests(unittest.IsolatedAsyncioTestCase):
    """The download journey reads the same watch: it hears how each swap went."""

    async def swap(self, problem: str | None) -> StuckWatch:
        watch = StuckWatch(now=lambda: START)
        overviews = FakeOverviews()
        overviews.problem = problem
        swaps = StuckSwaps(
            overviews, FakeDownloads(), DownloadAgain(FakeQueue(), film_request_never),
            hours=lambda: 6, watch=watch,
        )
        swaps.start()
        for listener in list(overviews.listeners):
            listener(overview(entry(1, 0.0, added=START - timedelta(hours=7))))
        for _ in range(5):
            await asyncio.sleep(0)
        await swaps.aclose()
        return watch

    async def test_removed(self) -> None:
        watch = await self.swap(None)
        self.assertEqual([one.removed for one in watch.unreplaced()], [True])

    async def test_not_removed(self) -> None:
        watch = await self.swap("The program says no.")
        self.assertEqual(watch.unreplaced(), ())


async def film_request_never(movie_id: int, label: str) -> SearchRequest:
    raise AssertionError("an episode never asks for a film")


class ServerWiringTests(unittest.TestCase):
    def test_the_server_starts_the_swaps(self) -> None:
        import inspect

        from app import server_mode

        source = inspect.getsource(server_mode.ServerMode.run)
        self.assertIn("StuckSwaps(", source)
        self.assertIn("swaps.start()", source)
        self.assertIn("watch=services.stuck_watch", source)
        self.assertIn("await swaps.aclose()", source)


if __name__ == "__main__":
    unittest.main()
