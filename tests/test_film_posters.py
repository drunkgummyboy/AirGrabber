"""A film's poster when it is not on the watchlist (owner's screenshot, 2026-12-25: cards without one).

`FilmPosters` knows a film's TMDB poster from what this PC already has (the folder library's titles,
what a search found this run), else asks TMDB by id once in the background. The journey's answer
never waits: the poster comes with the next one.
"""

from __future__ import annotations

import asyncio
import logging
import unittest
from datetime import UTC, datetime, timedelta

from app.models import Movie
from app.services.film_posters import FilmPosters

NOW = datetime(2026, 12, 25, 12, 0, tzinfo=UTC)
BASE = "https://image.tmdb.org/t/p/w342"


class PostersCase(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.now = NOW
        self.in_folders: dict[int, str | None] = {}
        self.at_tmdb: dict[int, Movie] = {}
        self.asked: list[int] = []
        self.gate: asyncio.Event | None = None
        self.posters = FilmPosters(folder=self.folder, fetch=self.fetch, now=lambda: self.now)

    async def folder(self, tmdb_id: int) -> str | None:
        return self.in_folders.get(tmdb_id)

    async def fetch(self, tmdb_id: int) -> Movie:
        self.asked.append(tmdb_id)
        if self.gate is not None:
            await self.gate.wait()
        if tmdb_id not in self.at_tmdb:
            raise RuntimeError("Aeon secret")
        return self.at_tmdb[tmdb_id]

    async def settle(self) -> None:
        await self.posters.idle()


class AskingTests(PostersCase):
    async def test_the_first_answer_has_none_and_the_next_has_it(self) -> None:
        self.in_folders[8202] = "/aeon.jpg"
        self.assertIsNone(self.posters.of(8202))  # never waits
        await self.settle()
        self.assertEqual(self.posters.of(8202), f"{BASE}/aeon.jpg")
        self.assertEqual(self.asked, [])  # this PC already had it: TMDB is not asked

    async def test_else_tmdb_is_asked_once_by_id(self) -> None:
        self.at_tmdb[8202] = Movie(id=8202, title="Aeon Flux", poster_path="/tm.jpg")
        self.posters.of(8202)
        self.posters.of(8202)
        await self.settle()
        self.assertEqual(self.posters.of(8202), f"{BASE}/tm.jpg")
        self.assertEqual(self.asked, [8202])

    async def test_a_film_search_found_is_known_at_once(self) -> None:
        self.posters.learn(Movie(id=8202, title="Aeon Flux", poster_path="/found.jpg"))
        self.assertEqual(self.posters.of(8202), f"{BASE}/found.jpg")
        await self.settle()
        self.assertEqual(self.asked, [])

    async def test_nothing_found_is_asked_again_only_after_a_while(self) -> None:
        self.assertIsNone(self.posters.of(1))
        await self.settle()
        self.assertEqual(self.asked, [1])
        self.assertIsNone(self.posters.of(1))
        await self.settle()
        self.assertEqual(self.asked, [1])  # not again at once
        self.now += timedelta(hours=2)
        self.at_tmdb[1] = Movie(id=1, title="X", poster_path="/x.jpg")
        self.posters.of(1)
        await self.settle()
        self.assertEqual(self.posters.of(1), f"{BASE}/x.jpg")

    async def test_a_film_without_a_poster_stays_without(self) -> None:
        self.at_tmdb[2] = Movie(id=2, title="Plain")
        self.posters.of(2)
        await self.settle()
        self.assertIsNone(self.posters.of(2))

    async def test_a_path_that_is_not_tmdbs_is_never_used(self) -> None:
        self.in_folders[3] = "/library/metadata/3/thumb?X-Plex-Token=secret"
        self.in_folders[4] = "http://nas/x.jpg"
        for tmdb_id in (3, 4):
            self.posters.of(tmdb_id)
        await self.settle()
        self.assertIsNone(self.posters.of(3))
        self.assertIsNone(self.posters.of(4))

    async def test_a_failure_is_a_quiet_none_that_logs_only_its_type(self) -> None:
        with self.assertLogs("app.services.film_posters", logging.INFO) as logged:
            self.posters.of(5)
            await self.settle()
        self.assertIsNone(self.posters.of(5))
        text = "\n".join(logged.output)
        for word in ("Aeon", "secret", "5"):
            self.assertNotIn(word, text.replace("RuntimeError", ""))


class WaitingTests(PostersCase):
    async def test_a_notice_may_wait_a_little_but_not_forever(self) -> None:
        self.gate = asyncio.Event()
        self.at_tmdb[8202] = Movie(id=8202, title="Aeon Flux", poster_path="/tm.jpg")
        self.assertIsNone(await self.posters.wait_for(8202, 0.05))  # TMDB is slow: no poster, no hold-up
        self.gate.set()
        await self.settle()
        self.assertEqual(await self.posters.wait_for(8202, 0.05), f"{BASE}/tm.jpg")

    async def test_it_waits_for_a_quick_one(self) -> None:
        self.at_tmdb[8202] = Movie(id=8202, title="Aeon Flux", poster_path="/tm.jpg")
        self.assertEqual(await self.posters.wait_for(8202, 5), f"{BASE}/tm.jpg")


if __name__ == "__main__":
    unittest.main()
