"""The ids on the automatic downloads' and the stuck downloads' notices (app/services/notice_ids.py),
for the Windows app's pop-up cards: which title a notice is about, and its poster."""

from __future__ import annotations

import asyncio
import logging
import unittest
from unittest import mock
from datetime import UTC, datetime

from app.models import (
    AutoDownloaded,
    AutoGaveUp,
    AutoMovieDownloaded,
    AutoMovieGaveUp,
    DownloadEntry,
    DownloadRecord,
    MediaType,
    Movie,
    Show,
    WatchlistEntry,
)
from app.services.film_posters import FilmPosters
from app.services.notice_ids import NoticeIds
from app.services.notices import Notices, auto_values

POSTER = "https://static.tvmaze.com/uploads/images/medium_portrait/1/2.jpg"
FILM_POSTER = "https://image.tmdb.org/t/p/w342/dune.jpg"
NOW = datetime(2026, 12, 23, 12, tzinfo=UTC)
SHOW = Show(id=44933, name="Severance", poster_url=POSTER)
SECRET = "https://static.example.com/p.jpg?api_key=SECRET"


def episode_entry(show: Show | None = SHOW, *, episode: int | None = 4) -> DownloadEntry:
    return DownloadEntry(
        record=DownloadRecord(
            id=5, media_type=MediaType.TV, media_id=44933, season=2, episode=episode,
            release_title="Severance.S02E04.1080p-GRP", downloaded_at=NOW,
        ),
        title="Severance S02E04",
        show=show,
    )


def film_entry() -> DownloadEntry:
    return DownloadEntry(
        record=DownloadRecord(
            id=6, media_type=MediaType.MOVIE, media_id=438631,
            release_title="Dune.Part.Three.2026.1080p-GRP", downloaded_at=NOW,
        ),
        title="Dune: Part Three (2026)",
    )


def listed(movie_id: int = 438631, poster_path: str | None = "/dune.jpg") -> WatchlistEntry:
    return WatchlistEntry(
        movie=Movie(id=movie_id, title="Dune: Part Three", poster_path=poster_path), added_at=NOW
    )


class AutoValuesTests(unittest.TestCase):
    """What `GET /v1/events` and the bell give for the automatic downloads."""

    def test_an_episode_that_was_downloaded(self) -> None:
        event = AutoDownloaded(
            label="Severance S02E04", quality="1080p", show_id=44933, tmdb_id=95396,
            season=2, episode=4, poster=POSTER,
        )
        self.assertEqual(
            auto_values(event),
            (
                "auto_downloaded",
                {
                    "label": "Severance S02E04", "quality": "1080p", "media": "tv",
                    "tmdb_id": 95396, "show_id": 44933, "season": 2, "episode": 4,
                    "poster": POSTER,
                },
            ),
        )

    def test_a_season_pack_names_no_episode(self) -> None:
        _, values = auto_values(AutoDownloaded(label="Lost S02", show_id=1, season=2))
        self.assertEqual((values["season"], values["episode"]), (2, None))

    def test_a_give_up_with_its_key_keeps_it_beside_the_ids(self) -> None:
        event = AutoGaveUp(
            label="Severance S02E04", key="episode:11", show_id=44933, tmdb_id=95396,
            season=2, episode=4, poster=POSTER,
        )
        kind, values = auto_values(event)
        self.assertEqual(kind, "auto_gave_up")
        self.assertEqual(values["given_key"], "episode:11")
        self.assertEqual(
            (values["media"], values["show_id"], values["tmdb_id"], values["poster"]),
            ("tv", 44933, 95396, POSTER),
        )

    def test_a_give_up_without_a_key_still_has_the_ids(self) -> None:
        kind, values = auto_values(AutoGaveUp(label="X S01E02", show_id=7))
        self.assertNotIn("given_key", values)
        self.assertEqual((values["media"], values["show_id"]), ("tv", 7))

    def test_a_film(self) -> None:
        kind, values = auto_values(
            AutoMovieDownloaded(title="Dune", quality="2160p", tmdb_id=438631, poster=FILM_POSTER)
        )
        self.assertEqual(kind, "auto_movie_downloaded")
        self.assertEqual(
            values,
            {
                "title": "Dune", "quality": "2160p", "media": "movie", "tmdb_id": 438631,
                "show_id": None, "season": None, "episode": None, "poster": FILM_POSTER,
            },
        )

    def test_a_film_that_was_given_up_on(self) -> None:
        kind, values = auto_values(
            AutoMovieGaveUp(title="Dune", key="movie:438631", tmdb_id=438631)
        )
        self.assertEqual(kind, "auto_movie_gave_up")
        self.assertEqual(values["given_key"], "movie:438631")
        self.assertEqual((values["media"], values["tmdb_id"], values["poster"]), ("movie", 438631, None))

    def test_what_is_not_known_is_null_and_the_keys_stay(self) -> None:
        _, values = auto_values(AutoDownloaded(label="X S01E01"))
        for key in ("tmdb_id", "show_id", "season", "episode", "poster"):
            self.assertIn(key, values)
            self.assertIsNone(values[key])
        self.assertEqual(values["media"], "tv")

    def test_a_poster_that_could_hold_a_key_is_not_sent(self) -> None:
        _, values = auto_values(AutoDownloaded(label="X S01E01", poster=SECRET))
        self.assertIsNone(values["poster"])

    def test_the_bell_keeps_them_in_the_notice_itself(self) -> None:
        notices = Notices()
        notices.post_auto(AutoMovieDownloaded(title="Dune", tmdb_id=438631, poster=FILM_POSTER))
        (notice,) = notices.after(0)
        self.assertEqual(notice.as_json()["tmdb_id"], 438631)
        self.assertEqual(notice.as_json()["poster"], FILM_POSTER)


class ForEntryTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.notices = Notices()
        self.asked: list[int] = []
        self.tmdb: dict[int, int | None] = {44933: 95396}
        self.films: list[WatchlistEntry] = [listed()]

        async def tmdb_id_of(show: Show) -> int | None:
            self.asked.append(show.id)
            return self.tmdb.get(show.id)

        async def films() -> list[WatchlistEntry]:
            return self.films

        self.ids = NoticeIds(self.notices, tmdb_id_of, films)

    async def test_an_episode(self) -> None:
        self.assertEqual(
            await self.ids.for_entry(episode_entry()),
            {
                "media": "tv", "tmdb_id": 95396, "show_id": 44933, "season": 2, "episode": 4,
                "poster": POSTER,
            },
        )

    async def test_a_season_pack_has_no_episode(self) -> None:
        values = await self.ids.for_entry(episode_entry(episode=None))
        self.assertEqual((values["season"], values["episode"]), (2, None))

    async def test_a_show_without_a_tmdb_id_is_null_there_only(self) -> None:
        self.tmdb.clear()
        values = await self.ids.for_entry(episode_entry())
        self.assertEqual((values["tmdb_id"], values["show_id"], values["poster"]), (None, 44933, POSTER))

    async def test_an_entry_without_its_show_still_names_it(self) -> None:
        values = await self.ids.for_entry(episode_entry(show=None))
        self.assertEqual(
            (values["media"], values["show_id"], values["tmdb_id"], values["poster"]),
            ("tv", 44933, None, None),
        )
        self.assertEqual(self.asked, [])

    async def test_a_film_takes_its_poster_from_the_watchlist(self) -> None:
        self.assertEqual(
            await self.ids.for_entry(film_entry()),
            {
                "media": "movie", "tmdb_id": 438631, "show_id": None, "season": None,
                "episode": None, "poster": FILM_POSTER,
            },
        )

    async def test_a_film_the_watchlist_lacks_has_no_poster(self) -> None:
        self.films.clear()
        values = await self.ids.for_entry(film_entry())
        self.assertEqual((values["tmdb_id"], values["poster"]), (438631, None))

    async def test_a_film_off_the_watchlist_gets_the_poster_this_pc_can_find(self) -> None:
        self.films.clear()

        async def fetch(tmdb_id: int) -> Movie:
            return Movie(id=tmdb_id, title="Dune: Part Three", poster_path="/tmdb.jpg")

        ids = NoticeIds(self.notices, None, self._no_films, FilmPosters(fetch=fetch))
        values = await ids.for_entry(film_entry())
        self.assertEqual(values["poster"], "https://image.tmdb.org/t/p/w342/tmdb.jpg")

    async def test_the_watchlist_poster_comes_first_and_a_slow_tmdb_holds_nothing_up(self) -> None:
        gate = asyncio.Event()

        async def slow(tmdb_id: int) -> Movie:
            await gate.wait()
            return Movie(id=tmdb_id, title="x", poster_path="/slow.jpg")

        posters = FilmPosters(fetch=slow)
        ids = NoticeIds(self.notices, None, self._no_films, posters)
        with mock.patch("app.services.notice_ids.TMDB_WAIT_S", 0.05):
            values = await asyncio.wait_for(ids.for_entry(film_entry()), 5)
        self.assertIsNone(values["poster"])  # the notice goes out without it
        gate.set()
        await posters.idle()

    async def test_a_posters_trouble_is_no_poster(self) -> None:
        async def failing(tmdb_id: int) -> Movie:
            raise RuntimeError("secret title")

        ids = NoticeIds(self.notices, None, self._no_films, FilmPosters(fetch=failing))
        self.assertIsNone((await ids.for_entry(film_entry()))["poster"])

    async def _no_films(self) -> list[WatchlistEntry]:
        return []

    async def test_a_watchlist_that_fails_is_no_poster(self) -> None:
        async def broken() -> list[WatchlistEntry]:
            raise RuntimeError("secret title")

        ids = NoticeIds(self.notices, None, broken)
        values = await ids.for_entry(film_entry())
        self.assertEqual((values["tmdb_id"], values["poster"]), (438631, None))

    async def test_a_tmdb_that_fails_is_null_and_logs_the_type_only(self) -> None:
        async def failing(show: Show) -> int | None:
            raise RuntimeError("Severance secret")

        ids = NoticeIds(self.notices, failing, None)
        with self.assertLogs("app.services.notice_ids", logging.INFO) as logged:
            values = await ids.for_entry(episode_entry())
        self.assertIsNone(values["tmdb_id"])
        self.assertEqual(values["show_id"], 44933)
        text = "\n".join(logged.output)
        for word in ("Severance", "secret", "44933"):
            self.assertNotIn(word, text)

    async def test_a_tmdb_that_never_answers_is_waited_for_a_little_only(self) -> None:
        async def hangs(show: Show) -> int | None:
            await asyncio.Event().wait()
            return 1

        ids = NoticeIds(self.notices, hangs, None)
        with (
            mock.patch("app.services.notice_ids.TMDB_WAIT_S", 0.05),
            self.assertLogs("app.services.notice_ids", logging.INFO),
        ):
            values = await asyncio.wait_for(ids.for_entry(episode_entry()), 5)
        self.assertIsNone(values["tmdb_id"])

    async def test_no_lookups_at_all(self) -> None:
        ids = NoticeIds(self.notices, None, None)
        values = await ids.for_entry(episode_entry())
        self.assertEqual((values["tmdb_id"], values["poster"]), (None, POSTER))

    async def test_a_poster_that_could_hold_a_key_is_not_sent(self) -> None:
        values = await self.ids.for_entry(episode_entry(Show(id=44933, name="X", poster_url=SECRET)))
        self.assertIsNone(values["poster"])

    async def test_post_entry_posts_the_title_and_the_ids(self) -> None:
        await self.ids.post_entry("stuck_swapped", episode_entry())
        (notice,) = self.notices.after(0)
        self.assertEqual(notice.kind, "stuck_swapped")
        self.assertEqual(
            notice.as_json()
            | {"id": 0, "at": ""},
            {
                "id": 0, "at": "", "kind": "stuck_swapped", "title": "Severance S02E04",
                "media": "tv", "tmdb_id": 95396, "show_id": 44933, "season": 2, "episode": 4,
                "poster": POSTER,
            },
        )

    async def test_post_entry_says_it_even_when_everything_fails(self) -> None:
        async def failing(show: Show) -> int | None:
            raise RuntimeError("x")

        async def no_films() -> list[WatchlistEntry]:
            raise RuntimeError("x")

        ids = NoticeIds(self.notices, failing, no_films)
        with self.assertLogs("app.services.notice_ids", logging.INFO):
            await ids.post_entry("stuck_given_up", film_entry())
        (notice,) = self.notices.after(0)
        self.assertEqual((notice.kind, notice.values["title"]), ("stuck_given_up", "Dune: Part Three (2026)"))
        self.assertEqual(notice.values["tmdb_id"], 438631)


if __name__ == "__main__":
    unittest.main()
