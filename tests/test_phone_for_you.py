"""The four "For you" rows that replace "Because you follow …" on the apps' home (`GET /v1/for-you`,
app/services/phone/for_you.py): Waiting on your shelf, Finish what you started, Coming back soon and Hidden
gems for you. The real database, library, discovery and find over a fake TMDB; the library's lists and the
folders' places are fakes. Watched state is the device's own person's (the folders) or Plex's account's."""

from __future__ import annotations

import asyncio
import json
import logging
from datetime import UTC, date, datetime, timedelta
from typing import Any
from unittest import mock

from app.models import Episode, PairedPhone, ProfileColour, Show
from app.models.news import NewsEvent, NewsStore, TitleRef
from app.models.plex import PlexTitle
from app.services.discover_hide import hidden_from
from app.services.phone.for_you import ROWS, PhoneForYou
from app.services.phone.server import Reply, Request
from app.services.plex_library import LibraryContents, LibraryShow, Shelf
from app.services.tmdb import TMDBAuthError, TMDBError, TMDBNotConfigured
from app.services.watch_book import PlaceCount, WatchBook
from tests.test_phone_coming_up import NOW, SEVERANCE, TODAY, show
from tests.test_phone_find import FindCase
from tests.test_phone_suggestions import film, tmdb_show

LOGGER = "app.services.phone.for_you"


def show_title(key: str, name: str, *, tmdb: int | None, added: int, episodes: int = 10) -> PlexTitle:
    return PlexTitle(
        kind="show", key=key, title=name, tmdb_id=tmdb, episodes=episodes, seasons=2,
        added_at=datetime(2026, 1, added, tzinfo=UTC),
    )


def film_title(key: str, name: str, *, tmdb: int | None, added: int) -> PlexTitle:
    return PlexTitle(
        kind="movie", key=key, title=name, tmdb_id=tmdb, added_at=datetime(2026, 1, added, tzinfo=UTC)
    )


class FakeLibrary:
    """PlexLibraryService: the shelves on, and each shelf's cards."""

    def __init__(self) -> None:
        self.on: tuple[Shelf, ...] = ("plex",)
        self.titles: dict[str, list[PlexTitle]] = {"plex": [], "downloaded": []}
        self.twins: dict[str, PlexTitle] = {}
        self.merged = False

    def shelves(self) -> tuple[Shelf, ...]:
        return self.on

    def merged_for(self, one_list: bool | None) -> bool:
        return self.merged

    async def contents(
        self, *, profile_id: int, shelf: Shelf | None = None, one_list: bool | None = None
    ) -> LibraryContents:
        chosen = shelf or self.on[0]
        titles = (
            [t for part in self.on for t in self.titles[part]] if chosen == "all" else self.titles[chosen]
        )
        return LibraryContents(
            shows=tuple(LibraryShow(title=t) for t in titles if t.kind == "show"),
            films=tuple(t for t in titles if t.kind == "movie"),
            twins=self.twins if chosen == "all" else {},
        )


class FakeFolders:
    """FolderPlaying: each person's own places."""

    def __init__(self) -> None:
        self.on = False
        self.counts: dict[int, dict[tuple[str, int], PlaceCount]] = {}

    async def watch_counts(self, *, profile_id: int) -> dict[tuple[str, int], PlaceCount]:
        return self.counts.get(profile_id, {})


class FakeGenres:
    def __init__(self) -> None:
        self.names: dict[str, tuple[str, ...]] = {}

    def of(self, title: PlexTitle) -> tuple[str, ...]:
        return self.names.get(title.key, ())


class ForYouCase(FindCase):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        self.tmdb.hidden_gem_movies = mock.AsyncMock(return_value=[])
        self.tmdb.hidden_gem_shows = mock.AsyncMock(return_value=[])
        self.discovery._hidden = lambda: hidden_from(self.settings.current)
        # The base case follows Severance with an episode today: a show mid-season, long aired.
        await self.follow(
            Episode(id=1, show_id=SEVERANCE, season=2, number=3, air_date=TODAY - timedelta(days=30))
        )
        self.plex_library = FakeLibrary()
        self.folders = FakeFolders()
        self.book = WatchBook()
        self.genres = FakeGenres()
        self.news = NewsStore()
        self.for_you = PhoneForYou(
            self.plex_library,
            self.folders,
            self.book,
            self.genres,
            self.library,
            lambda: self.news,
            self.discovery,
            self.find,
            self.profiles,
            tmdb_id_of=self.tmdb_id_of,
            now=lambda: NOW,
        )

    async def tmdb_id_of(self, show: Show) -> int | None:
        if show.id == 999:
            raise TMDBError("down")
        return show.id + 1_000_000 if show.id != 88 else None  # TMDB knows no 88

    async def rows(self, phone: PairedPhone | None = None) -> dict[str, dict[str, Any]]:
        reply = await self.get_for_you(phone)
        self.assertEqual(reply.status, 200, reply.body)
        return {row["key"]: row for row in reply.body["rows"]}

    async def get_for_you(self, phone: PairedPhone | None = None) -> Reply:
        request = Request("GET", "/v1/for-you", {}, {}, phone or self.phone)
        reply: Reply = await self.for_you.routes()[("GET", "/v1/for-you")](request)
        json.dumps(reply.body)  # what the server sends
        return reply

    def plex_watched(self, **counts: tuple[int, int, int | None]) -> None:
        """Plex's counts by title key ("k1" → ...)."""
        self.book.use_plex({key[1:]: value for key, value in counts.items()})


def keys_of(row: dict[str, Any]) -> list[str]:
    return [item["key"] for item in row["items"]]


class WaitingTests(ForYouCase):
    async def test_titles_nobody_started_oldest_added_first(self) -> None:
        self.plex_library.titles["plex"] = [
            show_title("1", "New", tmdb=11, added=20),
            show_title("2", "Old", tmdb=12, added=3),
            film_title("3", "Seen", tmdb=13, added=1),
            film_title("4", "Fresh", tmdb=14, added=10),
        ]
        self.plex_watched(k1=(0, 10, None), k2=(0, 10, None), k3=(1, 1, 1_700_000_000), k4=(0, 1, None))
        row = (await self.rows())["waiting"]
        self.assertEqual(keys_of(row), ["2", "4", "1"])
        self.assertEqual(row["title"], "Waiting on your shelf")
        self.assertEqual([item["kind"] for item in row["items"]], ["show", "movie", "show"])
        self.assertEqual(row["items"][0]["title"], "Old")

    async def test_a_plex_title_nobody_has_counted_yet_is_not_claimed_unstarted(self) -> None:
        self.plex_library.titles["plex"] = [show_title("1", "Unknown", tmdb=11, added=1)]
        self.assertNotIn("waiting", await self.rows())  # a start before Plex's first check

    async def test_a_show_started_halfway_is_not_waiting(self) -> None:
        self.plex_library.titles["plex"] = [show_title("1", "Begun", tmdb=11, added=1)]
        self.plex_watched(k1=(2, 10, None))
        self.assertNotIn("waiting", await self.rows())

    async def test_the_folders_titles_use_the_persons_own_places(self) -> None:
        self.plex_library.on = ("downloaded",)
        self.plex_library.titles["downloaded"] = [
            film_title("folder:movie:7", "Mine", tmdb=7, added=1),
            film_title("folder:movie:8", "Hers", tmdb=8, added=2),
        ]
        self.folders.on = True
        self.folders.counts = {self.person: {("movie", 7): PlaceCount(1, 0, NOW)}}
        self.assertEqual(keys_of((await self.rows())["waiting"]), ["folder:movie:8"])
        other = self.profiles.current_id + 1
        self.folders.counts[other] = {("movie", 8): PlaceCount(0, 1, NOW)}
        both = await self.rows(self.phone_of(self.person))
        self.assertEqual(keys_of(both["waiting"]), ["folder:movie:8"])

    async def test_a_title_in_both_places_counts_as_started_when_either_says_so(self) -> None:
        self.plex_library.on = ("plex", "downloaded")
        self.plex_library.titles["plex"] = [film_title("5", "Both", tmdb=9, added=1)]
        self.plex_library.titles["downloaded"] = [film_title("folder:movie:9", "Both", tmdb=9, added=1)]
        self.folders.on = True
        self.plex_watched(k5=(0, 1, None))
        self.folders.counts = {self.person: {("movie", 9): PlaceCount(1, 0, NOW)}}
        self.assertNotIn("waiting", await self.rows())

    async def test_a_title_in_both_places_comes_once(self) -> None:
        self.plex_library.on = ("plex", "downloaded")
        self.plex_library.titles["plex"] = [film_title("5", "Both", tmdb=9, added=1)]
        self.plex_library.titles["downloaded"] = [film_title("folder:movie:9", "Both", tmdb=9, added=1)]
        self.folders.on = True
        self.plex_watched(k5=(0, 1, None))
        self.assertEqual(len((await self.rows())["waiting"]["items"]), 1)

    async def test_in_the_one_list_a_title_in_both_places_is_one_card_from_the_merged_shelf(self) -> None:
        self.plex_library.on = ("plex", "downloaded")
        self.plex_library.merged = True
        plex = film_title("5", "Both", tmdb=9, added=1)
        folder = film_title("folder:movie:9", "Both", tmdb=9, added=1)
        self.plex_library.titles["plex"] = [plex]
        self.plex_library.titles["downloaded"] = [folder]
        self.plex_library.twins = {"5": folder}
        self.folders.on = True
        self.plex_watched(k5=(0, 1, None))
        [item] = (await self.rows())["waiting"]["items"]
        self.assertEqual((item["shelf"], item["sources"]), ("all", ["plex", "downloaded"]))

    async def test_at_most_a_row_full(self) -> None:
        self.plex_library.titles["plex"] = [
            film_title(str(n), f"F{n}", tmdb=100 + n, added=1 + n % 28) for n in range(1, 40)
        ]
        self.book.use_plex({str(n): (0, 1, None) for n in range(1, 40)})
        self.assertEqual(len((await self.rows())["waiting"]["items"]), 20)

    async def test_without_a_library_there_is_no_row(self) -> None:
        self.plex_library.on = ()
        self.assertEqual(await self.rows(), {})

    async def test_an_item_is_the_librarys_card_for_the_title(self) -> None:
        self.plex_library.titles["plex"] = [film_title("4", "Fresh", tmdb=14, added=1)]
        self.plex_watched(k4=(0, 1, None))
        [item] = (await self.rows())["waiting"]["items"]
        self.assertEqual(
            {k: item[k] for k in ("key", "title", "tmdb_id", "plex_key", "play_key", "shelf")},
            {
                "key": "4", "title": "Fresh", "tmdb_id": 14, "plex_key": "4",
                "play_key": "plex:4", "shelf": "plex",
            },
        )


class FinishTests(ForYouCase):
    async def test_shows_stopped_partway_with_how_many_are_left(self) -> None:
        self.plex_library.titles["plex"] = [
            show_title("1", "Halfway", tmdb=11, added=1, episodes=10),
            show_title("2", "Done", tmdb=12, added=2, episodes=8),
            show_title("3", "Never", tmdb=13, added=3, episodes=8),
            film_title("4", "A film", tmdb=14, added=4),
        ]
        self.plex_watched(
            k1=(4, 10, 1_700_000_000), k2=(8, 8, 1_700_000_100), k3=(0, 8, None), k4=(1, 1, 1_700_000_200)
        )
        row = (await self.rows())["finish"]
        self.assertEqual(keys_of(row), ["1"])
        [item] = row["items"]
        self.assertEqual((item["left"], item["watched"], item["left_text"]), (6, 4, "6 episodes left"))
        self.assertEqual(row["title"], "Finish what you started")

    async def test_one_episode_left_says_so_in_the_singular(self) -> None:
        self.plex_library.titles["plex"] = [show_title("1", "Nearly", tmdb=11, added=1, episodes=5)]
        self.plex_watched(k1=(4, 5, None))
        [item] = (await self.rows())["finish"]["items"]
        self.assertEqual((item["left"], item["left_text"]), (1, "1 episode left"))

    async def test_the_one_watched_most_recently_comes_first(self) -> None:
        self.plex_library.titles["plex"] = [
            show_title("1", "Older", tmdb=11, added=1),
            show_title("2", "Newer", tmdb=12, added=2),
            show_title("3", "Unknown time", tmdb=13, added=3),
        ]
        self.plex_watched(k1=(1, 10, 1_700_000_000), k2=(1, 10, 1_700_900_000), k3=(1, 10, None))
        self.assertEqual(keys_of((await self.rows())["finish"]), ["2", "1", "3"])

    async def test_a_folder_show_counts_the_persons_own_watched_and_halfway_episodes(self) -> None:
        self.plex_library.on = ("downloaded",)
        self.plex_library.titles["downloaded"] = [
            show_title("folder:show:5", "Mine", tmdb=5, added=1, episodes=6),
            show_title("folder:show:6", "Barely", tmdb=6, added=2, episodes=6),
        ]
        self.folders.on = True
        self.folders.counts = {
            self.person: {("show", 5): PlaceCount(2, 1, NOW), ("show", 6): PlaceCount(0, 1, NOW)}
        }
        row = (await self.rows())["finish"]
        self.assertEqual({i["key"]: i["left"] for i in row["items"]}, {"folder:show:5": 4, "folder:show:6": 6})

    async def test_other_people_watching_does_not_count(self) -> None:
        self.plex_library.on = ("downloaded",)
        self.plex_library.titles["downloaded"] = [show_title("folder:show:5", "Mine", tmdb=5, added=1)]
        self.folders.on = True
        self.folders.counts = {self.person + 1: {("show", 5): PlaceCount(3, 0, NOW)}}
        self.assertNotIn("finish", await self.rows())

    async def test_a_show_without_a_known_episode_count_is_left_out(self) -> None:
        title = show_title("1", "No count", tmdb=11, added=1).model_copy(update={"episodes": None})
        self.plex_library.titles["plex"] = [title]
        self.book.use_plex({})
        self.folders.on = False
        self.assertNotIn("finish", await self.rows())


class ComingBackTests(ForYouCase):
    async def season_break(self, *, next_day: date, season: int = 3, number: int = 1) -> None:
        """Severance: season 2 aired, the next season's episode comes on `next_day`."""
        await self.follow(
            Episode(id=20, show_id=SEVERANCE, season=2, number=10, air_date=TODAY - timedelta(days=60)),
            Episode(id=21, show_id=SEVERANCE, season=season, number=number, air_date=next_day),
        )

    async def test_a_followed_show_with_a_dated_new_season_soonest_first(self) -> None:
        await self.season_break(next_day=TODAY + timedelta(days=40))
        row = (await self.rows())["coming_back"]
        [item] = row["items"]
        self.assertEqual(
            {k: item[k] for k in ("kind", "show_id", "tmdb_id", "title", "season", "date", "days", "state")},
            {
                "kind": "series", "show_id": SEVERANCE, "tmdb_id": SEVERANCE + 1_000_000,
                "title": "Severance", "season": 3,
                "date": (TODAY + timedelta(days=40)).isoformat(), "days": 40, "state": "dated",
            },
        )
        self.assertEqual((row["title"], item["season_text"]), ("Coming back soon", "Season 3"))

    async def test_a_show_in_the_middle_of_a_season_is_not_coming_back(self) -> None:
        await self.follow(
            Episode(id=20, show_id=SEVERANCE, season=2, number=4, air_date=TODAY - timedelta(days=7)),
            Episode(id=21, show_id=SEVERANCE, season=2, number=5, air_date=TODAY + timedelta(days=7)),
        )
        self.assertNotIn("coming_back", await self.rows())

    async def test_a_first_seasons_premiere_is_not_coming_back(self) -> None:
        await self.follow(
            Episode(id=21, show_id=SEVERANCE, season=1, number=1, air_date=TODAY + timedelta(days=9))
        )
        self.assertNotIn("coming_back", await self.rows())

    async def test_only_what_this_person_follows(self) -> None:
        await self.season_break(next_day=TODAY + timedelta(days=40))
        other = await self.profiles.add("Sam", ProfileColour.PINK)
        rows = await self.rows(self.phone_of(other.id))
        self.assertNotIn("coming_back", rows)

    async def test_a_season_with_no_date_yet_comes_after_the_dated_ones(self) -> None:
        await self.season_break(next_day=TODAY + timedelta(days=40))
        await self.db.library.save_show(
            show(77, "Second"),
            [Episode(id=30, show_id=77, season=1, number=8, air_date=TODAY - timedelta(days=90))],
        )
        await self.db.library.track(77, profile_id=self.person)
        self.news = NewsStore(
            events=(
                NewsEvent(code="renewed", title=TitleRef(media="series", id=77), season=2, seen=TODAY),
                # one for a show nobody here follows, and an old one: both left out
                NewsEvent(code="renewed", title=TitleRef(media="series", id=999), season=2, seen=TODAY),
                NewsEvent(
                    code="renewed", title=TitleRef(media="series", id=SEVERANCE), season=3, seen=TODAY
                ),
            )
        )
        items = (await self.rows())["coming_back"]["items"]
        self.assertEqual(
            [(i["show_id"], i["state"], i["date"], i["season"]) for i in items],
            [
                (SEVERANCE, "dated", (TODAY + timedelta(days=40)).isoformat(), 3),
                (77, "announced", None, 2),
            ],
        )
        self.assertIsNone(items[1]["days"])
        self.assertEqual(items[1]["tmdb_id"], 77 + 1_000_000)

    async def test_a_show_tmdb_cant_place_is_still_in_the_row(self) -> None:
        await self.db.library.save_show(
            show(88, "Unplaced"),
            [
                Episode(id=40, show_id=88, season=1, number=8, air_date=TODAY - timedelta(days=90)),
                Episode(id=41, show_id=88, season=2, number=1, air_date=TODAY + timedelta(days=9)),
            ],
        )
        await self.db.library.track(88, profile_id=self.person)
        [item] = (await self.rows())["coming_back"]["items"]
        self.assertEqual((item["show_id"], item["tmdb_id"]), (88, None))


class GemTests(ForYouCase):
    async def watched_dramas(self) -> None:
        self.plex_library.titles["plex"] = [
            film_title("1", "Seen A", tmdb=11, added=1),
            show_title("2", "Seen B", tmdb=12, added=2),
            film_title("3", "Seen C", tmdb=13, added=3),
            film_title("4", "Unseen", tmdb=14, added=4),
        ]
        self.plex_watched(k1=(1, 1, None), k2=(3, 10, None), k3=(1, 1, None), k4=(0, 1, None))
        self.genres.names = {
            "1": ("Drama", "Crime"),
            "2": ("Drama", "Science Fiction"),
            "3": ("Drama",),
            "4": ("Horror",),
        }

    async def test_the_persons_most_watched_genres_ask_tmdb(self) -> None:
        await self.watched_dramas()
        await self.rows()
        films = self.tmdb.hidden_gem_movies.await_args.args[0]
        shows = self.tmdb.hidden_gem_shows.await_args.args[0]
        # Drama (3 watched), then Crime and Science Fiction (1 each, by name): three genres at most
        self.assertEqual(set(films), {18, 80, 878})
        self.assertEqual(set(shows), {18, 80, 10765})
        self.assertNotIn(27, films)  # Horror: only an unwatched title has it

    async def test_nothing_watched_nothing_asked(self) -> None:
        self.plex_library.titles["plex"] = [film_title("4", "Unseen", tmdb=14, added=4)]
        self.plex_watched(k4=(0, 1, None))
        self.genres.names = {"4": ("Horror",)}
        await self.rows()
        self.tmdb.hidden_gem_movies.assert_not_awaited()

    async def test_the_row_holds_what_tmdb_found_with_its_rating(self) -> None:
        await self.watched_dramas()
        self.tmdb.hidden_gem_movies.return_value = [film(501, "Quiet Film", vote_average=8.24, vote_count=900)]
        self.tmdb.hidden_gem_shows.return_value = [tmdb_show(601, "Quiet Show", vote_average=7.9, vote_count=500)]
        row = (await self.rows())["hidden_gems"]
        self.assertEqual(row["title"], "Hidden gems for you")
        self.assertEqual(
            [(i["kind"], i["id"], i["title"], i["rating"], i["state"]) for i in row["items"]],
            [("movie", 501, "Quiet Film", 8.2, "new"), ("series", 601, "Quiet Show", 7.9, "new")],
        )

    async def test_what_is_had_or_followed_is_left_out(self) -> None:
        await self.watched_dramas()
        self.tmdb.hidden_gem_movies.return_value = [film(501, "In Plex"), film(502, "Fresh")]
        self.tmdb.hidden_gem_shows.return_value = [tmdb_show(601, "Followed")]
        with (
            mock.patch.object(self.find, "items_of") as items_of,
        ):
            items_of.return_value = (
                [
                    {"kind": "movie", "id": 501, "state": "in_library", "title": "In Plex"},
                    {"kind": "movie", "id": 503, "state": "downloading", "title": "Coming"},
                    {"kind": "movie", "id": 502, "state": "new", "title": "Fresh"},
                    {"kind": "movie", "id": 504, "state": "on_list", "title": "Wanted"},
                ],
                [
                    {"kind": "series", "id": 601, "state": "following", "title": "Followed"},
                    {"kind": "series", "id": 602, "state": "in_library", "title": "Had"},
                ],
            )
            row = (await self.rows())["hidden_gems"]
        self.assertEqual([i["id"] for i in row["items"]], [502, 504])

    async def test_tmdb_trouble_leaves_the_row_out_and_the_rest_stays(self) -> None:
        await self.watched_dramas()
        for failure in (TMDBNotConfigured("no key"), TMDBAuthError("refused"), TMDBError("down")):
            self.tmdb.hidden_gem_movies.side_effect = failure
            self.discovery.clear_cache()
            rows = await self.rows()
            self.assertNotIn("hidden_gems", rows)
            self.assertIn("finish", rows)

    async def test_what_settings_leaves_out_stays_out(self) -> None:
        await self.watched_dramas()
        await self.settings.update(discover_hide_languages=("hi",))
        self.tmdb.hidden_gem_movies.return_value = [
            film(501, "Hindi", original_language="hi", genre_ids=(18,)),
            film(502, "English", original_language="en", genre_ids=(18,)),
        ]
        row = (await self.rows())["hidden_gems"]
        self.assertEqual([i["id"] for i in row["items"]], [502])


class RouteTests(ForYouCase):
    async def test_every_row_is_left_out_when_empty_and_the_route_still_answers(self) -> None:
        reply = await self.get_for_you()
        self.assertEqual((reply.status, reply.body), (200, {"rows": []}))

    async def test_the_rows_come_in_the_order_the_owner_listed_them(self) -> None:
        self.assertEqual(ROWS, ("waiting", "finish", "coming_back", "hidden_gems"))

    async def test_a_removed_person_is_not_paired(self) -> None:
        gone = self.phone_of(self.person + 99)
        reply = await self.get_for_you(gone)
        self.assertEqual(reply.status, 401)

    async def test_the_log_gives_counts_only(self) -> None:
        self.plex_library.titles["plex"] = [film_title("4", "Secret Title", tmdb=14, added=1)]
        self.plex_watched(k4=(0, 1, None))
        with self.assertLogs(LOGGER, logging.INFO) as logs:
            await self.rows()
        text = " ".join(logs.output)
        self.assertNotIn("Secret", text)
        self.assertIn("1 item", text)


class DetailsTests(ForYouCase):
    """`details=1`: every row's items carry story, scene picture, genres, rating and length."""

    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        from app.services.phone.card_details import CardDetails
        from app.services.phone.genre_book import GenreBook
        from app.services.phone.library_facts import FactBook
        from tests.test_library_facts import FakeTMDB

        self.facts_tmdb = FakeTMDB()
        self.facts_tmdb.films[14] = (101, 7.5, 80)
        self.facts_tmdb.stories[14] = ("A story", "/f14.jpg")
        facts = FactBook(self.facts_tmdb, lambda: True)  # type: ignore[arg-type]
        genres = GenreBook(self.facts_tmdb, lambda: True)  # type: ignore[arg-type]
        self.addAsyncCleanup(facts.aclose)
        self.addAsyncCleanup(genres.aclose)
        self.for_you._details = CardDetails(facts, genres)
        self.plex_library.titles["plex"] = [film_title("4", "A Film", tmdb=14, added=1)]
        self.plex_watched(k4=(0, 1, None))

    async def waiting(self, query: dict[str, str]) -> dict[str, Any]:
        request = Request("GET", "/v1/for-you", query, {}, self.phone)
        reply: Reply = await self.for_you.routes()[("GET", "/v1/for-you")](request)
        json.dumps(reply.body)
        [item] = next(row for row in reply.body["rows"] if row["key"] == "waiting")["items"]
        found: dict[str, Any] = item
        return found

    async def test_the_items_have_details_only_when_asked(self) -> None:
        plain = await self.waiting({})
        self.assertFalse({"overview", "backdrop_url", "genres", "length_min"} & plain.keys())
        first = await self.waiting({"details": "1"})
        self.assertIsNone(first["overview"])  # not waited for
        await asyncio.sleep(0.05)
        second = await self.waiting({"details": "1"})
        self.assertEqual((second["overview"], second["length_min"], second["rating"]), ("A story", 101, 7.5))
        self.assertEqual(second["title"], "A Film")
