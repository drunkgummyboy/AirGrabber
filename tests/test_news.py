"""The news band's service (app/services/news.py): what is kept of the feeds, the changes it notices, what a
person's band says and in which order. Fakes stand in for the library, the watchlist, TMDB and the feeds."""

from __future__ import annotations

import asyncio
import json
import tempfile
import unittest
from collections.abc import Sequence
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import httpx

from app.config import AppPaths
from app.models import (
    CalendarEntry,
    DiscoverShow,
    Episode,
    LibraryEntry,
    Movie,
    Show,
    TVDetails,
    WatchlistEntry,
)
from app.services.news import KEEP_DAYS, NewsService
from app.services.news_feeds import FeedItem
from app.services.tmdb import TMDBError

NOW = datetime(2026, 12, 18, 15, 0, tzinfo=UTC)
TODAY = NOW.date()


def make_show(show_id: int, name: str, **more: object) -> Show:
    return Show(id=show_id, name=name, premiered=date(2022, 1, 1), **more)


def make_episode(
    show_id: int, number: int, *, season: int = 1, day: date | None = None, name: str = ""
) -> Episode:
    return Episode(
        id=show_id * 1000 + season * 100 + number,
        show_id=show_id,
        season=season,
        number=number,
        name=name,
        air_date=day,
        airstamp=datetime.combine(day, datetime.min.time(), tzinfo=UTC) + timedelta(hours=20) if day else None,
    )


def make_movie(movie_id: int, title: str, release: date | None = None) -> Movie:
    return Movie(id=movie_id, title=title, release_date=release)


def watch(
    movie: Movie,
    *,
    theatrical: date | None = None,
    digital: date | None = None,
    read: bool = True,
) -> WatchlistEntry:
    return WatchlistEntry(
        movie=movie,
        added_at=NOW,
        theatrical_release=theatrical,
        digital_release=digital,
        details_at=NOW if read else None,
    )


def item(title: str, link: str, *, summary: str = "", ago: timedelta = timedelta(hours=1)) -> FeedItem:
    return FeedItem("Deadline", title, summary, link, NOW - ago)


class FakeShows:
    def __init__(self) -> None:
        self.follows: dict[int, list[Show]] = {}
        self.calendar_entries: dict[int, list[CalendarEntry]] = {}
        self.season_episodes: dict[int, list[Episode]] = {}

    async def tracked(self, *, profile_id: int) -> list[LibraryEntry]:
        return [LibraryEntry(show=s, tracked_at=NOW) for s in self.follows.get(profile_id, [])]

    async def calendar(self, start: date, end: date, *, profile_id: int) -> list[CalendarEntry]:
        return [
            e
            for e in self.calendar_entries.get(profile_id, [])
            if e.episode.air_date is not None and start <= e.episode.air_date <= end
        ]

    async def episodes(self, show_id: int) -> list[Episode]:
        return self.season_episodes.get(show_id, [])


class FakeFilms:
    def __init__(self) -> None:
        self.lists: dict[int, list[WatchlistEntry]] = {}

    async def by_release_of(self, profile_id: int) -> tuple[WatchlistEntry, ...]:
        return tuple(self.lists.get(profile_id, []))


class FakeTmdb:
    def __init__(self) -> None:
        self.has_tmdb_key = False
        self.ids: dict[int, int] = {}
        self.details: dict[int, TVDetails] = {}
        self.broken = False

    async def show_tmdb_id(self, show: Show) -> int | None:
        return self.ids.get(show.id)

    async def tv_details(self, tv_id: int) -> TVDetails:
        if self.broken:
            raise TMDBError("down")
        return self.details[tv_id]

    async def show(self, tv_id: int) -> DiscoverShow:
        return DiscoverShow(id=tv_id, name="x")


def entry_for(show: Show, number: int, *, season: int = 1, day: date) -> CalendarEntry:
    return CalendarEntry(show=show, episode=make_episode(show.id, number, season=season, day=day), is_tracked=True)


class NewsTestCase(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(folder.cleanup)
        self.paths = AppPaths(Path(folder.name))
        self.shows = FakeShows()
        self.films = FakeFilms()
        self.tmdb = FakeTmdb()
        self.feed: list[FeedItem] = []
        self.now = NOW
        self.people = [1, 2]
        self.http = httpx.AsyncClient()  # never used: `read` is the fake feeds
        self.addAsyncCleanup(self.http.aclose)
        self.service = self.make()
        self.moved = 0
        self.service.subscribe(self.bump)

    def bump(self) -> None:
        self.moved += 1

    def make(self) -> NewsService:
        async def read(now: datetime) -> Sequence[FeedItem]:
            return list(self.feed)

        return NewsService(
            self.paths,
            self.http,
            self.shows,
            self.films,
            lambda: list(self.people),
            self.tmdb,
            read=read,
            clock=lambda: self.now.astimezone(UTC),
        )


class KeptNewsTests(NewsTestCase):
    async def test_only_headlines_about_what_somebody_follows_are_kept(self) -> None:
        self.shows.follows = {1: [make_show(10, "Stranger Things")], 2: [make_show(20, "Slow Horses")]}
        self.feed = [
            item("Stranger Things Spinoff Gets A Date", "https://deadline.com/a/"),
            item("Slow Horses Season 6 Trailer", "https://deadline.com/b/"),
            item("Something About Nobody We Follow", "https://deadline.com/c/"),
        ]
        await self.service.refresh()
        kept = {a.url: {t.id for t in a.titles} for a in self.service.store.articles}
        self.assertEqual(kept, {"https://deadline.com/a/": {10}, "https://deadline.com/b/": {20}})
        self.assertEqual(self.moved, 1)

    async def test_the_same_article_is_kept_once_and_old_ones_go(self) -> None:
        self.shows.follows = {1: [make_show(10, "Stranger Things")]}
        self.feed = [
            item("Stranger Things Spinoff Gets A Date", "https://deadline.com/a/"),
            item("Stranger Things Old News", "https://deadline.com/old/", ago=timedelta(days=KEEP_DAYS + 1)),
        ]
        await self.service.refresh()
        await self.service.refresh()
        self.assertEqual([a.url for a in self.service.store.articles], ["https://deadline.com/a/"])
        self.assertEqual(self.moved, 1)  # the second read changed nothing

    async def test_an_article_stays_until_it_is_old_even_when_the_feed_dropped_it(self) -> None:
        self.shows.follows = {1: [make_show(10, "Stranger Things")]}
        self.feed = [item("Stranger Things Spinoff Gets A Date", "https://deadline.com/a/")]
        await self.service.refresh()
        self.feed = []
        self.now += timedelta(days=KEEP_DAYS - 1)
        await self.service.refresh()
        self.assertEqual(len(self.service.store.articles), 1)
        self.now += timedelta(days=2)
        await self.service.refresh()
        self.assertEqual(self.service.store.articles, ())

    async def test_what_nobody_follows_any_more_goes(self) -> None:
        self.shows.follows = {1: [make_show(10, "Stranger Things")]}
        self.feed = [item("Stranger Things Spinoff Gets A Date", "https://deadline.com/a/")]
        await self.service.refresh()
        self.shows.follows = {}
        await self.service.refresh()
        self.assertEqual(self.service.store.articles, ())

    async def test_it_is_kept_in_a_file_and_read_back(self) -> None:
        self.shows.follows = {1: [make_show(10, "Stranger Things")]}
        self.feed = [item("Stranger Things Spinoff Gets A Date", "https://deadline.com/a/")]
        await self.service.refresh()
        again = self.make()
        self.assertEqual(again.store, self.service.store)

    async def test_a_damaged_file_starts_over_without_a_word(self) -> None:
        (self.paths.root / "news.json").write_text("{ not json", encoding="utf-8")
        self.assertEqual(self.make().store.articles, ())
        (self.paths.root / "news.json").write_text(json.dumps({"articles": "nope"}), encoding="utf-8")
        self.assertEqual(self.make().store.articles, ())

    async def test_the_log_gives_counts_only(self) -> None:
        self.shows.follows = {1: [make_show(10, "Stranger Things")]}
        self.feed = [item("Stranger Things Spinoff Gets A Date", "https://deadline.com/a/")]
        with self.assertLogs("app.services.news", "INFO") as logs:
            await self.service.refresh()
        text = " ".join(logs.output)
        self.assertIn("1 headlines kept", text)
        for secret in ("Stranger", "deadline", "Spinoff"):
            self.assertNotIn(secret, text)

    async def test_the_loop_waits_reads_and_survives_a_failure(self) -> None:
        sleeps: list[float] = []
        calls = 0

        async def sleep(seconds: float) -> None:
            sleeps.append(seconds)
            if len(sleeps) == 3:
                raise asyncio.CancelledError

        async def read(now: datetime) -> Sequence[FeedItem]:
            nonlocal calls
            calls += 1
            if calls == 1:
                raise RuntimeError("boom")
            return []

        service = NewsService(
            self.paths, self.http, self.shows, self.films, lambda: [1], self.tmdb,
            read=read, sleep=sleep, clock=lambda: NOW,
        )
        with self.assertRaises(asyncio.CancelledError):
            with self.assertLogs("app.services.news", "ERROR"):
                await service.run()
        self.assertEqual(calls, 2)  # the failed read didn't end the loop
        self.assertEqual(sleeps[0], 90.0)


class ChangesTests(NewsTestCase):
    async def test_the_first_look_only_records(self) -> None:
        self.tmdb.has_tmdb_key = True
        show = make_show(10, "Severance")
        self.shows.follows = {1: [show]}
        self.tmdb.ids = {10: 100}
        self.tmdb.details = {100: TVDetails(id=100, status="Ended", number_of_seasons=2)}
        await self.service.refresh()
        self.assertEqual(self.service.store.events, ())
        self.assertEqual(self.service.store.shows[10].ended, True)

    async def test_ended_then_renewed_then_a_new_season(self) -> None:
        self.tmdb.has_tmdb_key = True
        self.shows.follows = {1: [make_show(10, "Severance")]}
        self.tmdb.ids = {10: 100}
        self.tmdb.details = {100: TVDetails(id=100, status="Returning Series", number_of_seasons=2)}
        await self.service.refresh()
        self.tmdb.details = {100: TVDetails(id=100, status="Canceled", number_of_seasons=2)}
        await self.service.refresh()
        self.tmdb.details = {100: TVDetails(id=100, status="Returning Series", number_of_seasons=2)}
        await self.service.refresh()
        self.tmdb.details = {100: TVDetails(id=100, status="Returning Series", number_of_seasons=3)}
        await self.service.refresh()
        codes = [(e.code, e.season) for e in self.service.store.events]
        self.assertEqual(codes, [("ended", None), ("renewed", 2), ("renewed", 3)])
        self.assertEqual(self.moved, 3)

    async def test_a_tmdb_failure_keeps_the_baseline_and_says_nothing(self) -> None:
        self.tmdb.has_tmdb_key = True
        self.shows.follows = {1: [make_show(10, "Severance")]}
        self.tmdb.ids = {10: 100}
        self.tmdb.details = {100: TVDetails(id=100, status="Returning Series", number_of_seasons=2)}
        await self.service.refresh()
        self.tmdb.broken = True
        await self.service.refresh()
        self.tmdb.broken = False
        await self.service.refresh()
        self.assertEqual(self.service.store.events, ())
        self.assertIn(10, self.service.store.shows)

    async def test_without_a_tmdb_key_no_status_news(self) -> None:
        self.shows.follows = {1: [make_show(10, "Severance")]}
        await self.service.refresh()
        self.assertEqual(self.service.store.shows, {})

    async def test_a_film_getting_a_date_or_moving(self) -> None:
        movie = make_movie(500, "Dune Messiah")
        self.films.lists = {1: [watch(movie)]}
        await self.service.refresh()  # baseline: no date yet
        self.films.lists = {1: [watch(movie, theatrical=date(2027, 3, 1))]}
        await self.service.refresh()
        self.films.lists = {1: [watch(movie, theatrical=date(2027, 4, 1))]}
        await self.service.refresh()
        self.assertEqual(
            [(e.code, e.day) for e in self.service.store.events],
            [("date_set", date(2027, 3, 1)), ("date_set", date(2027, 4, 1))],
        )

    async def test_a_film_whose_dates_were_never_read_is_not_baselined(self) -> None:
        movie = make_movie(500, "Dune Messiah")
        self.films.lists = {1: [watch(movie, read=False)]}
        await self.service.refresh()
        self.films.lists = {1: [watch(movie, theatrical=date(2027, 3, 1))]}
        await self.service.refresh()
        self.assertEqual(self.service.store.events, ())  # the first read of its dates is only recorded

    async def test_events_go_after_fourteen_days(self) -> None:
        self.tmdb.has_tmdb_key = True
        self.shows.follows = {1: [make_show(10, "Severance")]}
        self.tmdb.ids = {10: 100}
        self.tmdb.details = {100: TVDetails(id=100, status="Returning Series", number_of_seasons=2)}
        await self.service.refresh()
        self.tmdb.details = {100: TVDetails(id=100, status="Ended", number_of_seasons=2)}
        await self.service.refresh()
        self.assertEqual(len(self.service.store.events), 1)
        self.now += timedelta(days=KEEP_DAYS + 1)
        await self.service.refresh()
        self.assertEqual(self.service.store.events, ())


class BandTests(NewsTestCase):
    async def test_news_for_a_person_is_only_about_what_they_follow(self) -> None:
        self.shows.follows = {1: [make_show(10, "Stranger Things")], 2: [make_show(20, "Slow Horses")]}
        self.feed = [
            item("Stranger Things Spinoff Gets A Date", "https://deadline.com/a/"),
            item("Slow Horses Season 6 Trailer", "https://deadline.com/b/"),
        ]
        await self.service.refresh()
        one = await self.service.band(1)
        two = await self.service.band(2)
        self.assertEqual([i.title for i in one.items], ["Stranger Things"])
        self.assertEqual([i.title for i in two.items], ["Slow Horses"])
        self.assertFalse(one.fallback)
        self.assertEqual(one.items[0].kind, "news")
        self.assertEqual(one.items[0].url, "https://deadline.com/a/")

    async def test_the_order_finale_today_then_changes_then_news_newest_first(self) -> None:
        show = make_show(10, "Stranger Things")
        other = make_show(20, "Slow Horses")
        self.shows.follows = {1: [show, other]}
        self.shows.calendar_entries = {1: [entry_for(show, 8, day=TODAY)]}
        self.shows.season_episodes = {10: [make_episode(10, n, day=TODAY) for n in range(1, 9)]}
        self.feed = [
            item("Slow Horses Season 6 Trailer", "https://deadline.com/old/", ago=timedelta(hours=5)),
            item("Slow Horses Casting News", "https://deadline.com/new/", ago=timedelta(hours=1)),
        ]
        self.tmdb.has_tmdb_key = True
        self.tmdb.ids = {10: 100, 20: 200}
        self.tmdb.details = {
            100: TVDetails(id=100, status="Returning Series", number_of_seasons=1),
            200: TVDetails(id=200, status="Returning Series", number_of_seasons=5),
        }
        await self.service.refresh()
        self.tmdb.details[200] = TVDetails(id=200, status="Returning Series", number_of_seasons=6)
        await self.service.refresh()
        band = await self.service.band(1)
        self.assertEqual(
            [(i.kind, i.code, i.title) for i in band.items],
            [
                ("season", "finale", "Stranger Things"),
                ("season", "renewed", "Slow Horses"),
                ("news", "news", "Slow Horses"),  # a title at most twice: the older story is left out
            ],
        )
        finale = band.items[0]
        self.assertEqual(finale.episode_code, "S01E08")
        self.assertEqual(band.items[1].season, 6)
        self.assertEqual(band.items[2].url, "https://deadline.com/new/")

    async def test_a_title_shows_at_most_twice_and_the_band_at_most_eight(self) -> None:
        shows = [make_show(i, f"Alpha Series {chr(65 + i)}{chr(75 + i)}") for i in range(1, 7)]
        self.shows.follows = {1: shows}
        self.feed = [
            item(f"{show.name} Season 2 Trailer {n}", f"https://deadline.com/{show.id}-{n}/")
            for show in shows
            for n in range(3)
        ]
        await self.service.refresh()
        band = await self.service.band(1)
        self.assertEqual(len(band.items), 8)
        counts: dict[str, int] = {}
        for entry in band.items:
            counts[entry.title] = counts.get(entry.title, 0) + 1
        self.assertLessEqual(max(counts.values()), 2)

    async def test_a_finale_is_the_last_episode_of_a_season_with_more_than_one(self) -> None:
        show = make_show(10, "Stranger Things")
        self.shows.follows = {1: [show]}
        self.shows.calendar_entries = {1: [entry_for(show, 3, day=TODAY)]}
        self.shows.season_episodes = {10: [make_episode(10, n, day=TODAY) for n in range(1, 9)]}
        self.assertEqual([i.code for i in (await self.service.band(1)).items], ["today"])  # the fallback
        self.shows.calendar_entries = {1: [entry_for(show, 1, day=TODAY)]}
        self.shows.season_episodes = {10: [make_episode(10, 1, day=TODAY)]}  # a one-episode season
        items = (await self.service.band(1)).items
        self.assertNotIn("finale", [i.code for i in items])

    async def test_a_new_season_with_a_date(self) -> None:
        show = make_show(10, "Stranger Things")
        later = make_show(11, "Slow Horses")
        far = make_show(12, "Andor")
        self.shows.follows = {1: [show, later, far]}
        self.shows.calendar_entries = {
            1: [
                entry_for(show, 1, season=3, day=TODAY + timedelta(days=5)),
                entry_for(show, 2, season=3, day=TODAY + timedelta(days=12)),
                entry_for(later, 1, season=2, day=TODAY + timedelta(days=25)),
                entry_for(far, 1, season=2, day=TODAY + timedelta(days=60)),
            ]
        }
        items = (await self.service.band(1)).items
        self.assertEqual(
            [(i.title, i.code, i.season, i.day) for i in items],
            [
                ("Stranger Things", "premiere", 3, TODAY + timedelta(days=5)),
                ("Slow Horses", "premiere", 2, TODAY + timedelta(days=25)),
            ],
        )

    async def test_films_in_cinemas_or_streaming(self) -> None:
        a = make_movie(501, "Dune Messiah", TODAY - timedelta(days=1))
        b = make_movie(502, "Alien Earth")
        c = make_movie(503, "Old Film", TODAY - timedelta(days=30))
        d = make_movie(504, "Next Year", TODAY + timedelta(days=100))
        self.films.lists = {
            1: [
                watch(a, theatrical=TODAY - timedelta(days=1)),
                watch(b, digital=TODAY),
                watch(c, theatrical=TODAY - timedelta(days=30), digital=TODAY - timedelta(days=3)),
                watch(d, theatrical=TODAY + timedelta(days=100)),
            ]
        }
        items = (await self.service.band(1)).items
        self.assertEqual(
            sorted((i.title, i.code) for i in items),
            [("Alien Earth", "stream"), ("Dune Messiah", "cinema")],
        )
        self.assertTrue(all(i.kind == "film" and i.media == "movie" and i.movie is not None for i in items))

    async def test_nothing_new_shows_what_is_next(self) -> None:
        show = make_show(10, "Stranger Things")
        self.shows.follows = {1: [show]}
        self.shows.calendar_entries = {
            1: [entry_for(show, 4, day=TODAY), entry_for(show, 5, day=TODAY + timedelta(days=3))]
        }
        self.shows.season_episodes = {10: [make_episode(10, n, day=TODAY) for n in range(1, 9)]}
        band = await self.service.band(1)
        self.assertTrue(band.fallback)
        self.assertEqual([(i.kind, i.code, i.episode_code) for i in band.items], [("next", "today", "S01E04")])

    async def test_someone_who_follows_nothing_gets_an_empty_band(self) -> None:
        band = await self.service.band(1)
        self.assertEqual((band.items, band.fallback), ((), True))


if __name__ == "__main__":
    unittest.main()
