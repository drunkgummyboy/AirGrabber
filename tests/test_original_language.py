"""A title's original language (app/services/original_language.py; owner 2026-12-29: a Korean film keeps
its own sound). TMDB is a fake: nothing is asked for real."""

from __future__ import annotations

import asyncio
import unittest

from app.models import MediaType
from app.models.domain import Show, TitleInfo
from app.services.original_language import OriginalLanguages


class FakeTmdb:
    def __init__(self) -> None:
        self.languages: dict[tuple[str, int], str | None] = {}
        self.asked: list[tuple[str, int]] = []
        self.finds: list[str] = []
        self.tv_ids: dict[str, int | None] = {}
        self.fail = False
        self.hang = False

    async def _info(self, kind: str, item_id: int) -> TitleInfo:
        self.asked.append((kind, item_id))
        if self.hang:
            await asyncio.sleep(60)
        if self.fail:
            raise RuntimeError("secret-key-123")
        return TitleInfo(id=item_id, original_language=self.languages.get((kind, item_id)))

    async def movie_info(self, movie_id: int, *, language: str | None = None) -> TitleInfo:
        return await self._info("movie", movie_id)

    async def tv_info(self, tv_id: int, *, language: str | None = None) -> TitleInfo:
        return await self._info("tv", tv_id)

    async def find_tv(self, imdb_id: str) -> int | None:
        self.finds.append(imdb_id)
        return self.tv_ids.get(imdb_id)


class OriginalLanguageTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self.tmdb = FakeTmdb()
        self.now = 0.0
        self.found = OriginalLanguages(self.tmdb, clock=lambda: self.now, limit_s=0.2)

    async def test_a_film_is_asked_for_once_and_remembered(self) -> None:
        self.tmdb.languages[("movie", 5)] = "ko"
        self.assertIsNone(self.found.known(MediaType.MOVIE, 5))
        self.assertEqual(await self.found.get(MediaType.MOVIE, 5), "ko")
        self.assertEqual(await self.found.get(MediaType.MOVIE, 5), "ko")
        self.assertEqual(self.found.known(MediaType.MOVIE, 5), "ko")
        self.assertEqual(self.tmdb.asked, [("movie", 5)])

    async def test_a_show_is_asked_by_its_tmdb_id(self) -> None:
        self.tmdb.languages[("tv", 8)] = "ja"
        self.assertEqual(await self.found.get(MediaType.TV, 8), "ja")

    async def test_cantonese_is_chinese_and_the_case_is_folded(self) -> None:
        self.tmdb.languages[("movie", 1)] = "CN"
        self.tmdb.languages[("movie", 2)] = "En"
        self.assertEqual(await self.found.get(MediaType.MOVIE, 1), "zh")
        self.assertEqual(await self.found.get(MediaType.MOVIE, 2), "en")

    async def test_a_title_with_no_language_is_unknown(self) -> None:
        self.tmdb.languages[("movie", 3)] = None
        self.assertIsNone(await self.found.get(MediaType.MOVIE, 3))

    async def test_tmdb_not_answering_is_unknown_and_not_asked_again_at_once(self) -> None:
        self.tmdb.fail = True
        self.assertIsNone(await self.found.get(MediaType.MOVIE, 5))
        self.assertIsNone(await self.found.get(MediaType.MOVIE, 5))
        self.assertEqual(len(self.tmdb.asked), 1)
        self.now = 11 * 60
        self.tmdb.fail = False
        self.tmdb.languages[("movie", 5)] = "ko"
        self.assertEqual(await self.found.get(MediaType.MOVIE, 5), "ko")

    async def test_a_slow_tmdb_never_holds_it_past_the_limit(self) -> None:
        self.tmdb.hang = True
        loop = asyncio.get_running_loop()
        started = loop.time()
        self.assertIsNone(await self.found.get(MediaType.MOVIE, 5))
        self.assertLess(loop.time() - started, 2)

    async def test_a_show_by_its_tvmaze_record_goes_through_its_imdb_id(self) -> None:
        self.tmdb.tv_ids["tt1"] = 77
        self.tmdb.languages[("tv", 77)] = "ko"
        show = Show(id=3, name="Squid", imdb_id="tt1")
        self.assertIsNone(self.found.known_show(show))
        self.assertEqual(await self.found.of_show(show), "ko")
        self.assertEqual(await self.found.of_show(show), "ko")
        self.assertEqual(self.found.known_show(show), "ko")
        self.assertEqual(self.tmdb.finds, ["tt1"])

    async def test_a_show_without_an_imdb_id_is_unknown(self) -> None:
        self.assertIsNone(await self.found.of_show(Show(id=3, name="X")))
        self.assertEqual(self.tmdb.finds, [])

    async def test_a_failure_logs_its_kind_only(self) -> None:
        self.tmdb.fail = True
        with self.assertLogs("app.services.original_language", "INFO") as logged:
            await self.found.get(MediaType.MOVIE, 5)
        text = " ".join(logged.output)
        self.assertIn("RuntimeError", text)
        self.assertNotIn("secret", text)
        self.assertNotIn("5", text.replace("RuntimeError", ""))


if __name__ == "__main__":
    unittest.main()
