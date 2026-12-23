"""The phone's Coming up: series from the calendar, films from its person's watchlist, in one
list, each with the state the PC shows. Real database, fake torrent program and no searches."""

from __future__ import annotations

import asyncio
import json
import tempfile
import unittest
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast
from unittest import mock

from app.database import Database
from app.models import (
    CalendarEntry,
    DownloadEntry,
    DownloadRecord,
    DownloadsOverview,
    DownloadState,
    Episode,
    GivenUp,
    GrabTarget,
    MediaType,
    Movie,
    PairedPhone,
    ProfileColour,
    RemoteTask,
    Show,
)
from app.models.plex import PlexFilms, PlexScan
from app.services.download_queue import DownloadQueue
from app.services.download_status import DownloadStatusService
from app.services.downloads import DownloadService
from app.services.library import LibraryService
from app.services.phone.coming_up import (
    JUST_GRABBED_S,
    LOOKUPS_AT_ONCE,
    NO_ID_S,
    ComingUp,
    GrabbedFilms,
    _NewestFirst,
)
from app.services.journey import Journey
from app.services.phone.server import Reply, Request
from app.services.profiles import ProfileService
from app.services.quick_download import QuickDownloadService
from app.services.search import TorrentSearchService
from app.services.settings import SettingsService
from app.services.watchlist import WatchlistService

NOW = datetime(2026, 11, 7, 12, 0, tzinfo=UTC)
TODAY = NOW.date()
SEVERANCE = 44933
DUNE = 438631


def show(id: int = SEVERANCE, name: str = "Severance", **fields: Any) -> Show:
    return Show(id=id, name=name, poster_url=f"https://static.tvmaze.com/{id}.jpg", **fields)


def episode(id: int, day: date, *, show_id: int = SEVERANCE, number: int | None = 1) -> Episode:
    return Episode(id=id, show_id=show_id, season=2, number=number, air_date=day)


def film(id: int = DUNE, title: str = "Dune", **fields: Any) -> Movie:
    return Movie(id=id, title=title, poster_path=f"/{id}.jpg", **fields)


def record(
    media_type: MediaType, media_id: int, season: int | None, number: int | None
) -> DownloadRecord:
    return DownloadRecord(
        media_type=media_type,
        media_id=media_id,
        season=season,
        episode=number,
        release_title="Some.Release.1080p",
    )


class PhoneCase(unittest.IsolatedAsyncioTestCase):
    """A real database and the real services a phone's request goes through; `self.status`'s
    `latest` is what the PC's Downloads page holds."""

    async def asyncSetUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(self.tmp.cleanup)
        self.database_file = Path(self.tmp.name) / "library.db"
        self.db = await Database.open(self.database_file)
        self.addAsyncCleanup(self.db.close)
        self.settings = await SettingsService.load(self.db.settings)
        self.library = LibraryService(
            self.db.library, self.db.history, mock.Mock(), settings=self.settings
        )
        self.grabs = mock.Mock(spec=DownloadService)
        self.grabs.has_grabbed = mock.AsyncMock(return_value=False)
        self.watchlist = WatchlistService(self.db.watchlist, mock.Mock(), self.grabs)
        self.profiles = ProfileService(self.db.profiles, self.settings, self.watchlist)
        await self.profiles.load()
        self.person = self.profiles.current_id
        self.status = SimpleNamespace(latest=None)
        self.films = GrabbedFilms(cast(DownloadStatusService, self.status))
        self.search: Any = mock.Mock(spec=TorrentSearchService)
        self.quick = QuickDownloadService(self.search, self.grabs, self.settings)
        self.queue = DownloadQueue(self.quick)
        self.addCleanup(self.queue.close)
        self.seconds = 1000.0
        self.phone = self.phone_of(self.person)

    def phone_of(self, person: int) -> PairedPhone:
        return PairedPhone(
            id="phone-1",
            name="Pixel",
            token_hash="0" * 64,
            profile_id=person,
            paired_at=NOW,
        )

    async def follow(self, *episodes: Episode, person: int | None = None) -> None:
        await self.db.library.save_show(show(), episodes)
        await self.db.library.track(SEVERANCE, profile_id=person or self.person)

    async def want(
        self, movie: Movie, *, person: int | None = None, digital: date | None = None
    ) -> None:
        await self.db.watchlist.add(
            movie, profile_id=person or self.person, auto_download=True, when=NOW
        )
        if digital is not None:
            await self.db.watchlist.set_release_dates(
                movie.id, imdb_id=None, digital=digital, theatrical=None, when=NOW
            )

    def downloads_page(
        self, *grabs: tuple[DownloadRecord, DownloadState], title: str = "A title"
    ) -> None:
        self.status.latest = DownloadsOverview(
            entries=tuple(
                DownloadEntry(record=grab, title=title, state=state) for grab, state in grabs
            )
        )


class ComingUpTests(PhoneCase):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        self.service = ComingUp(
            self.library,
            self.watchlist,
            cast(DownloadStatusService, self.status),
            self.grabs,
            self.quick,
            self.queue,
            self.profiles,
            self.films,
            now=lambda: NOW,
            clock=lambda: self.seconds,
        )

    async def test_an_episode_says_its_shows_tmdb_id_and_its_name(self) -> None:
        """The tablet opens the show's page by its TMDB id (tracking contract, 2026-11-23); one
        lookup per show."""
        asked: list[int] = []

        async def tmdb_id_of(one: Show) -> int | None:
            asked.append(one.id)
            return 95396 if one.id == SEVERANCE else None

        self.service._tmdb_id_of = tmdb_id_of
        named = Episode(
            id=901, show_id=SEVERANCE, season=2, number=4, air_date=date(2026, 11, 20),
            name="Woe's Hollow",
        )
        unnamed = episode(902, date(2026, 11, 21), number=5)
        await self.follow(named, unnamed)
        window = {"from": "2026-11-07", "days": "21"}
        items = [item for item in await self.items(**window) if item["kind"] == "episode"]
        self.assertEqual([item["tmdb_id"] for item in items], [95396, 95396])
        self.assertEqual([item["episode_name"] for item in items], ["Woe's Hollow", None])
        self.assertEqual(asked, [SEVERANCE])

    async def test_an_episode_says_where_it_airs_and_the_pc_calendars_order(self) -> None:
        """The PC card's "S01E07 · Disney+" (`with_source`) and its day's order (airing time,
        then name), which the reply's own sort by title loses (2026-11-30)."""
        day = date(2026, 11, 20)
        early = datetime(2026, 11, 20, 1, 0, tzinfo=UTC)
        late = datetime(2026, 11, 20, 21, 0, tzinfo=UTC)
        await self.db.library.save_show(
            show(id=1, name="Zeta", network="Disney+"),
            [Episode(id=11, show_id=1, season=1, number=7, air_date=day, airstamp=early)],
        )
        await self.db.library.save_show(
            show(id=2, name="Alpha"),
            [Episode(id=21, show_id=2, season=1, number=1, air_date=day, airstamp=late)],
        )
        for one in (1, 2):
            await self.db.library.track(one, profile_id=self.person)
        items = await self.items(**{"from": "2026-11-07", "days": "21"})
        self.assertEqual(
            [(item["title"], item["network"], item["order"]) for item in items],
            [("Alpha", None, 1), ("Zeta", "Disney+", 0)],
        )

    async def test_an_episode_says_when_it_airs_in_local_time(self) -> None:
        """The spotlight's "TONIGHT · 21:00" (2026-11-30): the airstamp in the PC's own zone."""
        stamp = datetime(2026, 11, 20, 2, 0, tzinfo=UTC)
        timed = Episode(
            id=903, show_id=SEVERANCE, season=2, number=6, air_date=date(2026, 11, 19), airstamp=stamp
        )
        await self.follow(timed)
        (item,) = await self.items(**{"from": "2026-11-07", "days": "21"})
        self.assertEqual(datetime.fromisoformat(item["airs_at"]), stamp)
        self.assertEqual(item["airs_at"], stamp.astimezone().isoformat(timespec="seconds"))

    async def test_the_tmdb_lookups_run_several_at_once(self) -> None:
        """A fresh server's first calendar: one lookup per show, at most LOOKUPS_AT_ONCE at a
        time, not one after another (2026-11-30)."""
        running, most = 0, 0

        async def tmdb_id_of(one: Show) -> int | None:
            nonlocal running, most
            running += 1
            most = max(most, running)
            await asyncio.sleep(0.01)
            running -= 1
            return 9000 + one.id

        self.service._tmdb_id_of = tmdb_id_of
        day = date(2026, 11, 20)
        for one in range(1, 13):
            await self.db.library.save_show(
                show(id=one, name=f"Show {one}"),
                [Episode(id=one * 10, show_id=one, season=1, number=1, air_date=day),
                 Episode(id=one * 10 + 1, show_id=one, season=1, number=2, air_date=day)],
            )
            await self.db.library.track(one, profile_id=self.person)
        items = await self.items(**{"from": "2026-11-07", "days": "21"})
        self.assertEqual(len(items), 24)
        self.assertTrue(all(item["tmdb_id"] == 9000 + item["id"] for item in items))
        self.assertEqual(most, LOOKUPS_AT_ONCE)

    async def items(self, **query: str) -> list[dict[str, Any]]:
        reply = await self.ask(**query)
        self.assertEqual(reply.status, 200, reply.body)
        return cast(list[dict[str, Any]], reply.body["items"])

    async def with_plex(self) -> None:
        await self.settings.update(plex_token="token")

    async def test_without_a_library_nothing_is_marked_had(self) -> None:
        """The calendar answers without a library (2026-12-11), saying nothing of what is had: no
        note, and not even a finished grab is "downloaded" (the owner's 3.1.0 rule). What is on
        its way is still said."""
        await self.follow(episode(1, date(2026, 11, 1), number=1))
        grab = await self.grab_film()
        aired = record(MediaType.TV, SEVERANCE, 2, 1)
        await self.db.history.add(aired)
        for state, wanted in (
            (DownloadState.READY, "can_download"), (DownloadState.DOWNLOADING, "downloading")
        ):
            with self.subTest(state):
                self.downloads_page((aired, state), (grab, state))
                items = await self.items(**{"from": "2026-11-01"})
                self.assertEqual(
                    [(one["kind"], one["state"], one.get("note")) for one in items],
                    [("episode", wanted, None), ("movie", wanted, None)],
                )

    async def ask(self, phone: PairedPhone | None = None, /, **query: str) -> Reply:
        request = Request("GET", "/v1/coming-up", query, {}, phone or self.phone)
        reply = await self.service.routes()[("GET", "/v1/coming-up")](request)
        json.dumps(reply.body)  # what the server sends
        return reply

    async def test_episodes_and_movies_merged_nearest_day_first(self) -> None:
        await self.follow(
            episode(1, date(2026, 11, 20), number=3),
            episode(2, date(2026, 11, 8), number=1),
        )
        await self.want(film(), digital=date(2026, 11, 10))
        items = await self.items(**{"from": "2026-11-07", "days": "21"})
        self.assertEqual(
            [(item["kind"], item["date"]) for item in items],
            [
                ("episode", "2026-11-08"),
                ("movie", "2026-11-10"),
                ("episode", "2026-11-20"),
            ],
        )
        self.assertEqual(
            items[0],
            {
                "kind": "episode",
                "id": SEVERANCE,
                "season": 2,
                "episode": 1,
                "title": "Severance",
                "tmdb_id": None,  # no TMDB lookup given here
                "episode_name": None,
                "code": "S02E01",
                "date": "2026-11-08",
                "airs_at": None,  # TVMaze gave no time here
                "poster_url": f"https://static.tvmaze.com/{SEVERANCE}.jpg",
                "state": "not_out",
                "note": None,  # no library here: no pill (the owner's 3.1.0 rule)
                "network": None,  # the show has none here
                "order": 0,  # the calendar's first: it is in airing order
            },
        )
        self.assertEqual(
            items[1],
            {
                "kind": "movie",
                "id": DUNE,
                "season": None,
                "episode": None,
                "title": "Dune",
                "code": None,
                "date": "2026-11-10",
                "poster_url": f"https://image.tmdb.org/t/p/w342/{DUNE}.jpg",
                "state": "not_out",
            },
        )

    async def test_the_window_is_from_and_days_and_defaults_to_today_and_21(self) -> None:
        await self.follow(
            episode(1, date(2026, 11, 6), number=1),
            episode(2, date(2026, 11, 7), number=2),
            episode(3, date(2026, 11, 27), number=3),
            episode(4, date(2026, 11, 28), number=4),
        )
        self.assertEqual([item["episode"] for item in await self.items()], [2, 3])
        self.assertEqual(
            [item["episode"] for item in await self.items(**{"from": "2026-11-06", "days": "1"})],
            [1],
        )

    async def test_what_cant_be_read_is_a_bad_request(self) -> None:
        for query in (
            {"from": "someday"},
            {"days": "soon"},
            {"days": "0"},
            {"days": "100000"},
            {"from": "9999-12-31", "days": "21"},
        ):
            with self.subTest(query):
                reply = await self.ask(**query)
                self.assertEqual(reply.status, 400)
                self.assertEqual(reply.body["error"], "bad_request")

    async def test_movies_come_from_the_phones_profiles_watchlist_only(self) -> None:
        other = await self.profiles.add("Sam", ProfileColour.BLUE)
        await self.want(film(), digital=date(2026, 11, 10))
        await self.want(film(99, "Other"), person=other.id, digital=date(2026, 11, 10))
        await self.watchlist.load(self.person)  # the PC has the first person selected

        reply = await self.ask(self.phone_of(other.id))
        self.assertEqual([item["title"] for item in reply.body["items"]], ["Other"])
        self.assertEqual([item["title"] for item in await self.items()], ["Dune"])

    async def test_series_come_from_the_phones_profile_too(self) -> None:
        other = await self.profiles.add("Sam", ProfileColour.BLUE)
        await self.follow(episode(1, TODAY), person=other.id)
        self.assertEqual(await self.items(), [])
        reply = await self.ask(self.phone_of(other.id))
        self.assertEqual(len(reply.body["items"]), 1)

    async def test_a_deleted_person_gets_a_plain_answer_not_someone_elses_list(self) -> None:
        await self.want(film(), digital=date(2026, 11, 10))
        reply = await self.ask(self.phone_of(12345))
        self.assertEqual(reply.status, 401)
        self.assertEqual(reply.body["error"], "not_paired")
        self.assertIn("connect the phone again", reply.body["message"])
        self.assertNotIn("items", reply.body)

    async def test_aired_episode_can_download(self) -> None:
        aired = episode(1, TODAY).model_copy(update={"airstamp": NOW})
        later = episode(2, TODAY, number=2).model_copy(
            update={"airstamp": datetime(2026, 11, 7, 20, 0, tzinfo=UTC)}
        )
        await self.follow(aired, later)
        states = {item["episode"]: item["state"] for item in await self.items()}
        self.assertEqual(states, {1: "can_download", 2: "not_out"})

    async def test_a_special_has_no_number_to_download_by_so_it_stays_out(self) -> None:
        await self.follow(episode(1, TODAY, number=None), episode(2, TODAY, number=1))
        self.assertEqual([item["episode"] for item in await self.items()], [1])

    async def test_movie_out_uses_is_out(self) -> None:
        # No digital date: it counts as out 60 days after the cinemas, as on the PC.
        await self.want(film(1, "Out", release_date=date(2026, 9, 8)))
        await self.want(film(2, "Not yet", release_date=date(2026, 9, 9)))
        items = await self.items(days="10")
        self.assertEqual(
            [(item["title"], item["date"], item["state"]) for item in items],
            [("Out", "2026-11-07", "can_download"), ("Not yet", "2026-11-08", "not_out")],
        )

    async def test_a_film_out_before_the_window_stays_until_it_is_fetched(self) -> None:
        await self.want(film(1, "Old"), digital=date(2026, 1, 1))
        await self.want(film(2, "Old and in Plex"), digital=date(2026, 1, 1))
        with mock.patch.object(
            self.library, "plex_films", return_value=PlexFilms(tmdb=frozenset({2}))
        ):
            items = await self.items()
        self.assertEqual([item["title"] for item in items], ["Old"])
        self.assertEqual(items[0]["state"], "can_download")

    async def test_not_out_movie_has_its_date_not_a_button(self) -> None:
        await self.want(film(), digital=date(2026, 11, 20))
        items = await self.items()
        self.assertEqual(items[0]["date"], "2026-11-20")
        self.assertEqual(items[0]["state"], "not_out")

    async def test_a_film_past_the_window_waits_and_one_without_a_date_comes_last(self) -> None:
        await self.want(film(1, "Far off"), digital=date(2027, 6, 1))
        await self.want(film(2, "No date"))
        await self.want(film(3, "Soon"), digital=date(2026, 11, 9))
        items = await self.items()
        self.assertEqual(
            [(item["title"], item["date"], item["state"]) for item in items],
            [("Soon", "2026-11-09", "not_out"), ("No date", None, "not_out")],
        )

    async def grab_film(self) -> DownloadRecord:
        """A film on the list, seen there by a phone, then grabbed: it stays on the list,
        downloaded (its switch off)."""
        await self.want(film(), digital=date(2026, 11, 7))
        self.assertEqual([item["title"] for item in await self.items()], ["Dune"])
        grab = record(MediaType.MOVIE, DUNE, None, None)
        await self.db.history.add(grab)
        [kept] = await self.db.watchlist.entries(profile_id=self.person)
        self.assertEqual((kept.downloaded, kept.auto_download), (True, False))
        return grab

    async def test_downloaded_item_says_so(self) -> None:
        await self.with_plex()
        await self.follow(episode(1, date(2026, 11, 1), number=1))
        grab = await self.grab_film()
        self.downloads_page(
            (record(MediaType.TV, SEVERANCE, 2, 1), DownloadState.READY),
            (grab, DownloadState.READY),
            title="Dune (2021)",
        )
        items = await self.items(**{"from": "2026-11-01"})
        self.assertEqual(
            [(item["kind"], item["state"]) for item in items],
            [("episode", "downloaded"), ("movie", "downloaded")],
        )
        self.assertEqual(items[1]["title"], "Dune")
        self.assertEqual(items[1]["date"], "2026-11-07")
        self.assertEqual(items[1]["poster_url"], f"https://image.tmdb.org/t/p/w342/{DUNE}.jpg")

    async def test_a_grabbed_film_follows_the_same_state_rules(self) -> None:
        await self.with_plex()
        grab = await self.grab_film()
        for state, wanted in (
            (DownloadState.DOWNLOADING, "downloading"),
            (DownloadState.READY, "downloaded"),
            (DownloadState.UNKNOWN, "can_download"),
            (DownloadState.PROBLEM, "can_download"),
        ):
            with self.subTest(state):
                self.downloads_page((grab, state))
                self.assertEqual([item["state"] for item in await self.items()], [wanted])

    async def test_a_grabbed_film_shows_at_once_and_leaves_with_the_downloads_page(self) -> None:
        await self.with_plex()
        grab = await self.grab_film()
        listener = self.grabs.subscribe_grabs.call_args.args[0]
        listener(GrabTarget(media_type=MediaType.MOVIE, media_id=DUNE))
        self.assertEqual([item["state"] for item in await self.items()], ["downloading"])
        self.seconds += JUST_GRABBED_S + 1
        self.assertEqual(await self.items(), [])
        self.downloads_page((grab, DownloadState.READY))
        self.assertEqual([item["state"] for item in await self.items()], ["downloaded"])
        self.downloads_page()
        self.assertEqual(await self.items(), [])

    async def test_a_film_taken_off_the_list_after_its_grab_leaves_with_the_page(self) -> None:
        await self.with_plex()
        grab = await self.grab_film()
        await self.db.watchlist.remove(DUNE, profile_id=self.person)
        self.downloads_page((grab, DownloadState.READY))
        self.assertEqual(
            [(item["title"], item["state"]) for item in await self.items()],
            [("Dune", "downloaded")],
        )
        self.downloads_page()
        self.assertEqual(await self.items(), [])

    async def test_a_film_downloaded_long_ago_is_not_offered_as_still_to_come(self) -> None:
        await self.db.history.add(record(MediaType.MOVIE, DUNE, None, None))
        await self.want(film(), digital=date(2026, 11, 7))  # put on the list after its grab
        self.assertEqual(await self.items(), [])

    async def test_a_grabbed_film_not_seen_before_is_named_by_its_downloads_page_row(self) -> None:
        grab = record(MediaType.MOVIE, DUNE, None, None)
        self.downloads_page((grab, DownloadState.READY), title="Dune (2021)")
        items = await self.items()
        self.assertEqual(items[0]["title"], "Dune")
        self.assertEqual(items[0]["date"], grab.downloaded_at.date().isoformat())
        self.assertIsNone(items[0]["poster_url"])

    async def test_a_grabbed_film_of_someone_else_stays_off_this_phone(self) -> None:
        other = await self.profiles.add("Sam", ProfileColour.BLUE)
        await self.want(film(99, "Sams film"), person=other.id, digital=date(2026, 11, 7))
        await self.items()  # the lists as they are, seen by any phone
        grab = record(MediaType.MOVIE, 99, None, None)
        await self.db.history.add(grab)
        self.downloads_page((grab, DownloadState.READY))
        self.assertEqual(await self.items(), [])
        reply = await self.ask(self.phone_of(other.id))
        self.assertEqual([item["title"] for item in reply.body["items"]], ["Sams film"])

    async def test_what_the_downloads_page_says_is_the_state(self) -> None:
        await self.with_plex()
        await self.follow(episode(1, date(2026, 11, 1), number=1))
        expected = {
            DownloadState.DOWNLOADING: "downloading",
            DownloadState.WAITING: "downloading",
            DownloadState.PENDING: "downloading",
            DownloadState.STOPPED: "downloading",
            DownloadState.READY: "downloaded",
            DownloadState.UNKNOWN: "can_download",  # may be anything: the PC says "unknown"
            DownloadState.PROBLEM: "can_download",
            DownloadState.NOT_FOUND: "can_download",
        }
        self.assertEqual(set(expected), set(DownloadState))
        for state, wanted in expected.items():
            with self.subTest(state):
                self.downloads_page((record(MediaType.TV, SEVERANCE, 2, 1), state))
                items = await self.items(**{"from": "2026-11-01"})
                self.assertEqual(items[0]["state"], wanted)

    async def test_a_program_out_of_reach_never_makes_a_grab_downloaded(self) -> None:
        await self.follow(episode(1, date(2026, 11, 1), number=1))
        grab = record(MediaType.TV, SEVERANCE, 2, 1)
        self.downloads_page((grab, DownloadState.DOWNLOADING))
        items = await self.items(**{"from": "2026-11-01"})
        self.assertEqual(items[0]["state"], "downloading")
        self.downloads_page((grab, DownloadState.UNKNOWN))  # the next check couldn't ask
        items = await self.items(**{"from": "2026-11-01"})
        self.assertEqual(items[0]["state"], "can_download")

    async def test_a_grab_a_moment_ago_is_downloading_while_the_status_is_unknown(self) -> None:
        await self.follow(episode(1, date(2026, 11, 1), number=1))
        grab = record(MediaType.TV, SEVERANCE, 2, 1)
        target = GrabTarget(media_type=MediaType.TV, media_id=SEVERANCE, season=2, episode=1)
        self.grabs.subscribe_grabs.call_args.args[0](target)
        self.downloads_page((grab, DownloadState.UNKNOWN))
        with mock.patch.object(self.library, "downloaded_between", return_value=frozenset({1})):
            items = await self.items(**{"from": "2026-11-01"})
        self.assertEqual(items[0]["state"], "downloading")

    async def test_a_season_pack_on_the_downloads_page_counts_for_its_episodes(self) -> None:
        await self.follow(episode(1, date(2026, 11, 1), number=1))
        self.downloads_page((record(MediaType.TV, SEVERANCE, 2, None), DownloadState.DOWNLOADING))
        items = await self.items(**{"from": "2026-11-01"})
        self.assertEqual(items[0]["state"], "downloading")

    async def test_another_episode_on_the_downloads_page_changes_nothing(self) -> None:
        await self.follow(episode(1, date(2026, 11, 1), number=1))
        self.downloads_page((record(MediaType.TV, SEVERANCE, 2, 9), DownloadState.READY))
        items = await self.items(**{"from": "2026-11-01"})
        self.assertEqual(items[0]["state"], "can_download")

    async def test_a_grab_in_the_history_alone_shows_no_mark_as_on_the_pcs_cards(self) -> None:
        # Owner's decision for 3.1.0: without Plex the cards keep their Download button; a tap
        # says it was downloaded already.
        await self.follow(episode(1, date(2026, 11, 1), number=1))
        await self.db.history.add(record(MediaType.TV, SEVERANCE, 2, 1))
        items = await self.items(**{"from": "2026-11-01"})
        self.assertEqual(items[0]["state"], "can_download")

    async def test_in_plex_or_on_its_way_there_is_downloaded(self) -> None:
        await self.follow(
            episode(1, date(2026, 11, 1), number=1),
            episode(2, date(2026, 11, 1), number=2),
            episode(3, date(2026, 11, 1), number=3),
        )
        await self.want(film(), digital=date(2026, 11, 7))
        with (
            mock.patch.object(self.library, "plex_between", return_value=frozenset({1})),
            mock.patch.object(self.library, "downloaded_between", return_value=frozenset({2})),
            mock.patch.object(
                self.library, "plex_films", return_value=PlexFilms(tmdb=frozenset({DUNE}))
            ),
        ):
            items = await self.items(**{"from": "2026-11-01"})
        self.assertEqual(
            [item["state"] for item in items],
            ["downloaded", "downloaded", "can_download", "downloaded"],
        )

    async def test_what_the_folders_have_is_downloaded_beside_plex(self) -> None:
        # Two shelves: E1 in Plex, E2 and the film only in the user's own folders, E3 nowhere.
        await self.follow(
            episode(1, date(2026, 11, 1), number=1),
            episode(2, date(2026, 11, 1), number=2),
            episode(3, date(2026, 11, 1), number=3),
        )
        await self.want(film(), digital=date(2026, 11, 7))
        await self.db.plex.replace(PlexScan(episodes=frozenset({(SEVERANCE, 2, 1)})), NOW)
        await self.db.folders.replace(
            PlexScan(
                episodes=frozenset({(SEVERANCE, 2, 2)}), films=frozenset({(DUNE, None)})
            ),
            NOW,
        )
        await self.settings.update(
            plex_token="made-up-plex-token",
            folder_library_on=True,
            series_folders=(r"\\NAS\Series",),
        )
        items = await self.items(**{"from": "2026-11-01"})
        self.assertEqual(
            [item["state"] for item in items],
            ["downloaded", "downloaded", "can_download", "downloaded"],
        )

    async def test_each_episode_carries_the_pc_cards_pill(self) -> None:
        # E1 in Plex, E2 only in the folders (beside Plex: "downloaded"), E3 aired yesterday and
        # had nowhere ("new"), E4 aired days ago and had nowhere ("missing"), E5 not out yet.
        await self.follow(
            episode(1, date(2026, 11, 1), number=1),
            episode(2, date(2026, 11, 1), number=2),
            episode(3, date(2026, 11, 7), number=3),
            episode(4, date(2026, 11, 2), number=4),
            episode(5, date(2026, 11, 20), number=5),
        )
        await self.db.plex.replace(PlexScan(episodes=frozenset({(SEVERANCE, 2, 1)})), NOW)
        await self.db.folders.replace(PlexScan(episodes=frozenset({(SEVERANCE, 2, 2)})), NOW)
        await self.settings.update(
            plex_token="made-up-plex-token",
            folder_library_on=True,
            series_folders=(r"\\NAS\Series",),
        )
        with (
            mock.patch.object(self.library, "missing_between", return_value=frozenset({4})),
            mock.patch.object(self.library, "new_between", return_value=frozenset({3})),
        ):
            items = await self.items(**{"from": "2026-11-01"})
        notes = {item["episode"]: item["note"] for item in items}
        self.assertEqual(notes, {1: "in_plex", 2: "downloaded", 3: "new", 4: "missing", 5: None})

    async def test_a_grab_not_in_the_library_yet_says_it_is_on_its_way(self) -> None:
        # E1 grabbed lately and not had anywhere, E2 only in the folders (beside Plex), E3 in
        # Plex: all three used to say "downloaded"/"in_plex" alike; only E1 is `on_its_way`.
        await self.follow(
            episode(1, date(2026, 11, 1), number=1),
            episode(2, date(2026, 11, 1), number=2),
            episode(3, date(2026, 11, 1), number=3),
        )
        await self.db.history.add(record(MediaType.TV, SEVERANCE, 2, 1))
        await self.db.plex.replace(PlexScan(episodes=frozenset({(SEVERANCE, 2, 3)})), NOW)
        await self.db.folders.replace(PlexScan(episodes=frozenset({(SEVERANCE, 2, 2)})), NOW)
        await self.settings.update(
            plex_token="made-up-plex-token",
            folder_library_on=True,
            series_folders=(r"\\NAS\Series",),
        )
        with (
            mock.patch.object(self.library, "missing_between", return_value=frozenset()),
            mock.patch.object(self.library, "new_between", return_value=frozenset()),
        ):
            items = await self.items(**{"from": "2026-11-01"})
        self.assertEqual(
            {item["episode"]: (item["note"], item.get("on_its_way")) for item in items},
            {1: ("downloaded", True), 2: ("downloaded", None), 3: ("in_plex", None)},
        )

    async def test_the_flag_is_only_for_what_the_pc_grabbed(self) -> None:
        # The library service says which are grabs (`grabbed_between`); `note` stays as old
        # Companions know it.
        await self.follow(
            episode(1, date(2026, 11, 1), number=1), episode(2, date(2026, 11, 1), number=2)
        )
        await self.db.plex.replace(PlexScan(episodes=frozenset({(SEVERANCE, 2, 9)})), NOW)
        await self.settings.update(plex_token="made-up-plex-token")
        with (
            mock.patch.object(self.library, "downloaded_between", return_value=frozenset({1, 2})),
            mock.patch.object(self.library, "grabbed_between", return_value=frozenset({2})),
            mock.patch.object(self.library, "missing_between", return_value=frozenset()),
            mock.patch.object(self.library, "new_between", return_value=frozenset()),
        ):
            items = await self.items(**{"from": "2026-11-01"})
        self.assertEqual(
            [(item["episode"], item["note"], item.get("on_its_way")) for item in items],
            [(1, "downloaded", None), (2, "downloaded", True)],
        )

    async def test_without_a_library_there_is_no_flag(self) -> None:
        await self.follow(episode(1, date(2026, 11, 1), number=1))
        await self.db.history.add(record(MediaType.TV, SEVERANCE, 2, 1))
        (item,) = await self.items(**{"from": "2026-11-01"})
        self.assertNotIn("on_its_way", item)

    async def test_an_episode_whose_download_needs_you_says_so(self) -> None:
        """`needs_you: true` (2026-12-18): the journey's "needs you" titles, an episode's own key or
        its season pack's; only when true."""
        from app.services.journey import title_key

        wanted = [title_key(MediaType.TV, SEVERANCE, 2, 1), title_key(MediaType.TV, SEVERANCE, 3, None)]
        asked: list[int] = []

        async def needs_you() -> frozenset[str]:
            asked.append(1)
            return frozenset(wanted)

        self.service._needs_you = needs_you
        await self.follow(
            episode(1, date(2026, 11, 1), number=1),
            episode(2, date(2026, 11, 2), number=2),
            Episode(id=3, show_id=SEVERANCE, season=3, number=1, air_date=date(2026, 11, 3)),
        )
        items = await self.items(**{"from": "2026-11-01"})
        self.assertEqual(
            {(item["season"], item["episode"]): item.get("needs_you") for item in items},
            {(2, 1): True, (2, 2): None, (3, 1): True},
        )
        self.assertEqual(len(asked), 1)  # worked out once for the whole answer

    async def test_the_mark_reads_the_keys_of_a_real_journey(self) -> None:
        """The real `Journey` over fakes of what it reads (a given-up episode, a season pack the
        program has a problem with, a download going well): the keys the mark compares with are
        the journey's own, as `Services` builds them, not hand-made ones (2026-12-19)."""
        from tests.test_journey import FakeHad, FakeSchedule, FakeWatchlist

        gave_up = Episode(id=1, show_id=SEVERANCE, season=2, number=1, air_date=date(2026, 11, 1))
        given = GivenUp(
            label="Severance S02E01",
            tried_at=NOW - timedelta(days=1),
            episode=CalendarEntry(show=show(), episode=gave_up, is_tracked=True),
        )

        def grabbed(grab_id: int, season: int, number: int | None, state: DownloadState) -> DownloadEntry:
            release = f"Severance.S{season:02d}.1080p"
            return DownloadEntry(
                record=DownloadRecord(
                    id=grab_id, media_type=MediaType.TV, media_id=SEVERANCE, season=season,
                    episode=number, release_title=release, downloaded_at=NOW - timedelta(hours=2),
                ),
                title="Severance",
                show=show(),
                state=state,
                progress=0.4,
                task=RemoteTask(name=release, state=state, progress=0.4, task_id=f"t{grab_id}"),
            )

        overview = DownloadsOverview(
            entries=(
                grabbed(10, 3, None, DownloadState.PROBLEM),  # the season pack: needs you
                grabbed(11, 2, 2, DownloadState.DOWNLOADING),  # going well: doesn't
            ),
            synced=True,
        )

        async def given_up() -> tuple[GivenUp, ...]:
            return (given,)

        async def refused() -> tuple[()]:
            return ()

        journey = Journey(
            schedule=FakeSchedule(),
            had=FakeHad(),
            watchlist=FakeWatchlist(),
            given_up=given_up,
            queued=lambda: (),
            sorting=lambda: (),
            refused=refused,
            auto_paused=lambda: False,
            wait=lambda: timedelta(hours=6),
            now=lambda: NOW,
        )

        async def needs_you() -> frozenset[str]:  # as `Services.needs_you_keys` reads it
            found = await journey.titles(overview)
            return frozenset(one.key for one in found if one.group == "needs_you")

        self.assertEqual(
            await needs_you(), {f"episode:{SEVERANCE}:2:1", f"season:{SEVERANCE}:3"}
        )
        self.service._needs_you = needs_you
        await self.follow(
            episode(1, date(2026, 11, 1), number=1),
            episode(2, date(2026, 11, 2), number=2),
            Episode(id=3, show_id=SEVERANCE, season=3, number=1, air_date=date(2026, 11, 3)),
        )
        items = await self.items(**{"from": "2026-11-01"})
        self.assertEqual(
            {(item["season"], item["episode"]): item.get("needs_you") for item in items},
            {(2, 1): True, (2, 2): None, (3, 1): True},
        )

    async def test_a_pack_named_for_several_seasons_is_on_its_way_for_each(self) -> None:
        """"S01-S02" recorded under season 1 (2026-12-19): the Downloads page's pack is season 2's
        too, so season 2's episode says downloading."""
        await self.follow(episode(1, date(2026, 11, 1), number=1))  # season 2
        pack = DownloadRecord(
            media_type=MediaType.TV, media_id=SEVERANCE, season=1, episode=None,
            release_title="Severance S01-S02 1080p",
        )
        self.downloads_page((pack, DownloadState.DOWNLOADING))
        (item,) = await self.items(**{"from": "2026-11-01"})
        self.assertEqual(item["state"], "downloading")

    async def test_nothing_needs_you_by_default(self) -> None:
        await self.follow(episode(1, date(2026, 11, 1), number=1))
        (item,) = await self.items(**{"from": "2026-11-01"})
        self.assertNotIn("needs_you", item)

    async def test_what_needs_you_is_kept_for_a_moment_and_asked_again_later(self) -> None:
        keys = [frozenset({"episode:%d:2:1" % SEVERANCE}), frozenset[str]()]

        async def needs_you() -> frozenset[str]:
            return keys.pop(0)

        self.service._needs_you = needs_you
        await self.follow(episode(1, date(2026, 11, 1), number=1))
        (item,) = await self.items(**{"from": "2026-11-01"})
        self.assertTrue(item["needs_you"])
        self.seconds += 5
        (item,) = await self.items(**{"from": "2026-11-01"})
        self.assertTrue(item["needs_you"])  # still the same answer
        self.seconds += 20
        (item,) = await self.items(**{"from": "2026-11-01"})
        self.assertNotIn("needs_you", item)  # asked again: it was dealt with

    async def test_a_journey_that_cant_be_built_leaves_the_mark_out(self) -> None:
        async def needs_you() -> frozenset[str]:
            raise RuntimeError("secret detail")

        self.service._needs_you = needs_you
        await self.follow(episode(1, date(2026, 11, 1), number=1))
        with self.assertLogs("app.services.phone.coming_up", "WARNING") as logged:
            (item,) = await self.items(**{"from": "2026-11-01"})
        self.assertNotIn("needs_you", item)
        self.assertEqual(item["state"], "can_download")
        self.assertNotIn("secret", "\n".join(logged.output))

    async def test_with_the_folders_alone_what_is_had_is_in_the_library(self) -> None:
        await self.follow(episode(2, date(2026, 11, 1), number=2))
        await self.db.folders.replace(PlexScan(episodes=frozenset({(SEVERANCE, 2, 2)})), NOW)
        await self.settings.update(folder_library_on=True, series_folders=(r"\\NAS\Series",))
        self.service._folders_only = lambda: True
        (item,) = await self.items(**{"from": "2026-11-01"})
        self.assertEqual(item["note"], "in_library")

    async def test_suggestions_ranked_per_day_from_the_first_week_row_not_past(self) -> None:
        tracked = episode(1, date(2026, 11, 3), number=1)
        await self.follow(tracked)
        other = [show(id=100 + n, name=f"Show {n}", network="HBO" if n == 0 else None) for n in range(3)]

        def entry(one: Show, day: date) -> CalendarEntry:
            return CalendarEntry(
                show=one,
                episode=Episode(id=one.id * 10, show_id=one.id, season=1, number=2, air_date=day),
                is_tracked=False,
            )

        asked: list[tuple[date, date, int]] = []

        async def suggestions(start: date, end: date, *, profile_id: int, per_day: int) -> list[CalendarEntry]:
            asked.append((start, end, per_day))
            day = date(2026, 11, 9)
            return [entry(other[0], day), entry(other[0], day), entry(other[1], day),
                    entry(other[2], date(2026, 11, 10))]

        async def tmdb_id_of(one: Show) -> int | None:
            return 7000 + one.id

        self.service._tmdb_id_of = tmdb_id_of
        with mock.patch.object(self.library, "suggestions", suggestions):
            items = await self.items(**{"from": "2026-10-26", "days": "21", "suggestions": "1"})
        # The row of 26 Oct–1 Nov has passed (today is 7 Nov): suggestions from 2 Nov on.
        self.assertEqual(asked, [(date(2026, 11, 2), date(2026, 11, 15), 24)])
        picked = [item for item in items if item["kind"] == "suggestion"]
        self.assertEqual(
            [(item["id"], item["date"], item["rank"], item["tmdb_id"]) for item in picked],
            [(100, "2026-11-09", 0, 7100), (101, "2026-11-09", 1, 7101), (102, "2026-11-10", 0, 7102)],
        )
        self.assertEqual(picked[0]["code"], "S01E02")
        self.assertEqual([item["network"] for item in picked], ["HBO", None, None])
        without = await self.items(**{"from": "2026-10-26", "days": "21"})
        self.assertFalse(any(item["kind"] == "suggestion" for item in without))

    async def test_no_suggestions_when_every_row_has_passed(self) -> None:
        called = mock.AsyncMock(return_value=[])
        with mock.patch.object(self.library, "suggestions", called):
            await self.items(**{"from": "2026-10-01", "days": "14", "suggestions": "1"})
        called.assert_not_called()

    async def test_still_on_its_way_beats_the_mark_from_the_history(self) -> None:
        await self.follow(episode(2, date(2026, 11, 1), number=1))
        self.downloads_page((record(MediaType.TV, SEVERANCE, 2, 1), DownloadState.DOWNLOADING))
        with mock.patch.object(self.library, "downloaded_between", return_value=frozenset({2})):
            items = await self.items(**{"from": "2026-11-01"})
        self.assertEqual(items[0]["state"], "downloading")

    async def test_a_run_at_work_is_downloading(self) -> None:
        await self.follow(episode(1, date(2026, 11, 1), number=1))
        target = GrabTarget(media_type=MediaType.TV, media_id=SEVERANCE, season=2, episode=1)
        with mock.patch.object(self.queue, "is_active", return_value=True):
            items = await self.items(**{"from": "2026-11-01"})
        self.assertEqual(items[0]["state"], "downloading")  # waiting in the PC's queue
        async with self.quick._target_lock(target):  # any one-click run: queue, phone, automatic
            items = await self.items(**{"from": "2026-11-01"})
            self.assertEqual(items[0]["state"], "downloading")
        items = await self.items(**{"from": "2026-11-01"})
        self.assertEqual(items[0]["state"], "can_download")

    async def test_just_grabbed_is_downloading_until_the_downloads_page_catches_up(self) -> None:
        await self.with_plex()
        await self.follow(episode(1, date(2026, 11, 1), number=1))
        target = GrabTarget(media_type=MediaType.TV, media_id=SEVERANCE, season=2, episode=1)
        listener = self.grabs.subscribe_grabs.call_args.args[0]
        listener(target)
        items = await self.items(**{"from": "2026-11-01"})
        self.assertEqual(items[0]["state"], "downloading")
        self.downloads_page((record(MediaType.TV, SEVERANCE, 2, 1), DownloadState.READY))
        items = await self.items(**{"from": "2026-11-01"})
        self.assertEqual(items[0]["state"], "downloaded")
        self.status.latest = None
        self.seconds += JUST_GRABBED_S + 1
        items = await self.items(**{"from": "2026-11-01"})
        self.assertEqual(items[0]["state"], "can_download")

    async def test_a_poster_address_that_could_hold_a_key_is_left_out(self) -> None:
        for bad in (
            "https://images.example/p.jpg?api_key=SECRET",
            "https://user:SECRET@images.example/p.jpg",
            "https://images.example/p.jpg#SECRET",
            "file:///C:/posters/p.jpg",
        ):
            with self.subTest(bad):
                shown = show().model_copy(update={"poster_url": bad})
                await self.db.library.save_show(shown, (episode(1, TODAY),))
                await self.db.library.track(SEVERANCE, profile_id=self.person)
                items = await self.items()
                self.assertIsNone(items[0]["poster_url"])
                self.assertNotIn("SECRET", json.dumps(items))


class TmdbLookupTests(PhoneCase):
    """The TMDB ids of the shows (2026-12-06: a cold 60-day ask took tens of seconds): known ids at
    once, the rest looked up in the background, an ask waiting only so long."""

    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        self.asked: list[int] = []
        self.delays: dict[int, float] = {}
        self.answers: dict[int, int | None] = {}
        self.failing = False

        async def tmdb_id_of(one: Show) -> int | None:
            self.asked.append(one.id)
            await asyncio.sleep(self.delays.get(one.id, 0.0))
            if self.failing:
                raise RuntimeError("TMDB is down")
            return self.answers.get(one.id, 9000 + one.id)

        self.service = ComingUp(
            self.library,
            self.watchlist,
            cast(DownloadStatusService, self.status),
            self.grabs,
            self.quick,
            self.queue,
            self.profiles,
            self.films,
            now=lambda: NOW,
            clock=lambda: self.seconds,
            tmdb_id_of=tmdb_id_of,
        )
        self.addAsyncCleanup(self.service.settle)

    async def shows(self, count: int) -> None:
        for one in range(1, count + 1):
            await self.db.library.save_show(
                show(id=one, name=f"Show {one}"),
                [Episode(id=one * 10, show_id=one, season=1, number=1, air_date=date(2026, 11, 9 + one))],
            )
            await self.db.library.track(one, profile_id=self.person)

    async def ask(self, **query: str) -> Reply:
        request = Request("GET", "/v1/coming-up", query, {}, self.phone)
        reply = await self.service.routes()[("GET", "/v1/coming-up")](request)
        json.dumps(reply.body)
        self.assertEqual(reply.status, 200, reply.body)
        return reply

    def ids(self, reply: Reply) -> dict[int, int | None]:
        items = cast(list[dict[str, Any]], reply.body["items"])
        return {item["id"]: item["tmdb_id"] for item in items}

    async def test_an_ask_waits_only_so_long_and_the_next_has_the_rest(self) -> None:
        await self.shows(2)
        self.delays[2] = 0.4
        with mock.patch("app.services.phone.coming_up.LOOKUP_WAIT_S", 0.05):
            first = await self.ask(**{"from": "2026-11-07", "days": "21"})
        self.assertEqual(self.ids(first), {1: 9001, 2: None})
        self.assertIs(first.body["tmdb_pending"], True)
        await self.service.settle()
        second = await self.ask(**{"from": "2026-11-07", "days": "21"})
        self.assertEqual(self.ids(second), {1: 9001, 2: 9002})
        self.assertIs(second.body["tmdb_pending"], False)
        self.assertEqual(sorted(self.asked), [1, 2])  # each looked up once

    async def test_without_a_lookup_nothing_is_pending(self) -> None:
        await self.shows(1)
        self.service._tmdb_id_of = None
        reply = await self.ask(**{"from": "2026-11-07", "days": "21"})
        self.assertEqual(self.ids(reply), {1: None})
        self.assertIs(reply.body["tmdb_pending"], False)

    async def test_asks_at_the_same_time_share_one_lookup_per_show(self) -> None:
        await self.shows(3)
        for one in (1, 2, 3):
            self.delays[one] = 0.05
        window = {"from": "2026-11-07", "days": "21"}
        replies = await asyncio.gather(self.ask(**window), self.ask(**window), self.ask(**window))
        self.assertEqual([self.ids(reply) for reply in replies], [{1: 9001, 2: 9002, 3: 9003}] * 3)
        self.assertEqual(sorted(self.asked), [1, 2, 3])

    async def test_no_id_is_asked_again_only_after_a_while(self) -> None:
        await self.shows(1)
        self.answers[1] = None
        window = {"from": "2026-11-07", "days": "21"}
        self.assertEqual(self.ids(await self.ask(**window)), {1: None})
        await self.service.settle()
        await self.ask(**window)
        await self.service.settle()
        self.assertEqual(self.asked, [1])
        self.seconds += NO_ID_S + 1
        self.answers[1] = 777  # TMDB knows it now
        await self.ask(**window)
        await self.service.settle()
        self.assertEqual(self.ids(await self.ask(**window)), {1: 777})
        self.assertEqual(self.asked, [1, 1])

    async def test_a_lookup_that_fails_never_stops_the_list(self) -> None:
        await self.shows(2)
        self.failing = True
        reply = await self.ask(**{"from": "2026-11-07", "days": "21"})
        self.assertEqual(self.ids(reply), {1: None, 2: None})
        self.assertIs(reply.body["tmdb_pending"], False)
        await self.service.settle()
        await asyncio.sleep(0)
        self.assertEqual((self.service._lookups, self.service._background), ({}, set()))  # nothing kept
        await self.ask(**{"from": "2026-11-07", "days": "21"})  # not hammered again at once
        self.assertEqual(sorted(self.asked), [1, 2])

    async def test_the_first_ask_has_the_coming_shows_looked_up_in_the_background(self) -> None:
        await self.shows(5)
        reply = await self.ask(**{"from": "2026-11-10", "days": "1"})  # only show 1's day
        self.assertEqual(self.ids(reply), {1: 9001})
        await self.service.settle()
        self.assertEqual(sorted(self.asked), [1, 2, 3, 4, 5])
        later = await self.ask(**{"from": "2026-11-07", "days": "21"})
        self.assertEqual(len(self.ids(later)), 5)
        self.assertEqual(sorted(self.asked), [1, 2, 3, 4, 5])  # all there: nothing asked again

    async def test_a_small_ask_goes_before_the_queue_of_a_big_one(self) -> None:
        await self.shows(4)
        self.service._slots = _NewestFirst(1)
        for one in (1, 2, 3, 4):
            self.delays[one] = 0.03
        big = asyncio.create_task(self.ask(**{"from": "2026-11-07", "days": "21"}))
        await asyncio.sleep(0.01)  # one in flight, three queued
        small = await self.ask(**{"from": "2026-11-13", "days": "1"})  # show 4's day
        self.assertEqual(self.ids(small), {4: 9004})
        self.assertEqual(self.asked[:2], [1, 4])
        await big

    async def test_the_newest_first_gate_hands_places_out_and_survives_a_cancel(self) -> None:
        gate = _NewestFirst(1)
        await gate.enter(0)
        order: list[int] = []

        async def wait(key: int, *, urgent: bool = True) -> None:
            await gate.enter(key, urgent=urgent)
            order.append(key)
            gate.leave()

        tasks = [
            asyncio.create_task(wait(1)),
            asyncio.create_task(wait(2, urgent=False)),
            asyncio.create_task(wait(3)),
            asyncio.create_task(wait(4)),
        ]
        await asyncio.sleep(0)
        tasks[3].cancel()  # gone while waiting
        gate.bump(1)  # 1 is wanted again: first
        gate.leave()  # the first holder is done
        await asyncio.gather(*tasks, return_exceptions=True)
        self.assertEqual(order, [1, 3, 2])  # urgent newest first, the background one last
        await gate.enter(5)  # and every place is back
