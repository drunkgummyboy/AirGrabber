"""The window's Discover and Movies shelves for the desktop app (`/v1/discover`, `/v1/discover/more`,
app/services/phone/discover.py). The real DiscoveryService, watchlist, suggestions and find over a
fake TMDB and TVMaze (tests/test_phone_find.py's FindCase); taps go through the real routes."""

from __future__ import annotations

import json
from datetime import date, timedelta
from typing import Any
from unittest import mock

from app.i18n import current_language, set_language
from app.models import Episode, MovieDetails, PairedPhone, TVDetails
from app.models.plex import PlexShows
from app.services.discover_hide import hidden_from
from app.services.discovery import SHELF_SIZE
from app.services.phone.discover import PhoneDiscover, chip_id, service_list
from app.services.phone.server import Reply, Request
from app.services.shelf_filter import Genre
from app.services.tmdb import TMDBAuthError, TMDBError, TMDBNotConfigured
from tests.plex_link import TOKEN
from tests.test_phone_coming_up import NOW, SEVERANCE, TODAY, show
from tests.test_phone_find import FindCase
from tests.test_phone_suggestions import OUT_LAST_YEAR, PACK, film, tmdb_show

SOON = TODAY + timedelta(days=5)
DROPPED = TODAY - timedelta(days=3)
TITLES = ("Arrival", "Severance", "Paradise", "Slow Horses", "Dune", "Reacher")


class DiscoverCase(FindCase):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        self.tmdb.find_tv = mock.AsyncMock(return_value=None)
        self.tmdb.tv_recommendations = mock.AsyncMock(return_value=[])
        self.discover = self.new_discover()

    def new_discover(self) -> PhoneDiscover:
        return PhoneDiscover(
            self.discovery,
            self.library,
            self.watchlist,
            self.profiles,
            self.suggestions,
            self.find,
            self.settings,
            now=lambda: NOW,
        )

    async def get(
        self, path: str, query: dict[str, str], phone: PairedPhone | None = None
    ) -> Reply:
        request = Request("GET", path, query, {}, phone or self.phone)
        reply: Reply = await self.discover.routes()[("GET", path)](request)
        json.dumps(reply.body)  # what the server sends
        return reply

    async def page(self, kind: str, **query: str) -> dict[str, Any]:
        reply = await self.get("/v1/discover", {"kind": kind, **query})
        self.assertEqual(reply.status, 200, reply.body)
        return reply.body

    def digital(self, dropped: list[Any], upcoming: list[Any], *, goes_on: bool = False) -> None:
        """TMDB's digital releases: `dropped` in the last 14 days, `upcoming` in the next 21; each
        film's details say when it came or comes out digitally."""
        days = {movie.id: DROPPED for movie in dropped} | {movie.id: SOON for movie in upcoming}

        async def releases(start: date, end: date, *, page: int = 1) -> list[Any]:
            if page != 1 and not goes_on:
                return []
            return list(dropped if end == TODAY else upcoming)

        self.tmdb.digital_releases.side_effect = releases
        self.tmdb.movie_details.side_effect = lambda id: MovieDetails(
            id=id, digital_release=days.get(id, OUT_LAST_YEAR)
        )


def keys(body: dict[str, Any]) -> list[str]:
    return [shelf["key"] for shelf in body["shelves"]]


def shelf(body: dict[str, Any], key: str) -> dict[str, Any]:
    found: dict[str, Any] = next(one for one in body["shelves"] if one["key"] == key)
    return found


def ids(items: list[dict[str, Any]]) -> list[int]:
    return [item["id"] for item in items]


class SeriesShelfTests(DiscoverCase):
    async def test_the_windows_shelves_in_its_order(self) -> None:
        self.tmdb.trending_tv.return_value = [tmdb_show(1, "Paradise")]
        self.tmdb.tv_on_the_air.return_value = [tmdb_show(2, "Slow Horses")]
        self.tmdb.tv_premieres.return_value = [tmdb_show(3, "Reacher")]
        body = await self.page("series")
        self.assertEqual(body["kind"], "series")
        self.assertEqual(keys(body), ["trending", "on_air", "premieres"])
        self.assertEqual(
            [(one["icon"], one["title"], one["tone"]) for one in body["shelves"]],
            [
                ("🔥", "Trending This Week", "hot"),
                ("📺", "Currently Airing", "muted"),
                ("🌟", "Upcoming Premieres", "new"),
            ],
        )
        self.assertTrue(all(one["more"] is False for one in body["shelves"]))  # no See more
        self.assertEqual(ids(shelf(body, "on_air")["items"]), [2])
        self.assertTrue(body["can_hide"])

    async def test_an_item_has_what_the_card_shows(self) -> None:
        self.tmdb.trending_tv.return_value = [
            tmdb_show(1, "Paradise", genre_ids=(18, 10765, 37), overview="A town.", vote_average=8.04,
                      vote_count=10)
        ]
        self.tmdb.tv_details.side_effect = lambda id: TVDetails(id=id, networks=("Hulu", "Disney+"))
        item = shelf(await self.page("series"), "trending")["items"][0]
        self.assertEqual(
            item,
            {
                "kind": "series",
                "id": 1,
                "title": "Paradise",
                "year": 2022,
                "date": "2022-02-18",
                "rating": 8.0,
                "poster_url": "https://image.tmdb.org/t/p/w342/1.jpg",
                "overview": "A town.",
                "genres": ["drama", "sci_fi"],  # Western has no chip
                "network": "Hulu",
                "services": ["Hulu", "Disney+"],
                "following": False,
                "had": False,
                "only_in_folders": False,
            },
        )

    async def test_no_votes_no_rating_and_no_details_no_network(self) -> None:
        self.tmdb.trending_tv.return_value = [tmdb_show(1, "Paradise")]
        self.tmdb.tv_details.side_effect = TMDBError("down")
        item = shelf(await self.page("series"), "trending")["items"][0]
        self.assertIsNone(item["rating"])
        self.assertIsNone(item["network"])
        self.assertEqual(item["services"], [])

    async def test_services_most_shows_first_then_by_name(self) -> None:
        networks = {1: ("Netflix",), 2: ("apple tv+", "Netflix"), 3: ("BBC One",), 4: ("Netflix",)}
        self.tmdb.trending_tv.return_value = [tmdb_show(id, f"Show {id}") for id in (1, 2, 3)]
        self.tmdb.tv_on_the_air.return_value = [tmdb_show(1, "Show 1"), tmdb_show(4, "Show 4")]
        self.tmdb.tv_details.side_effect = lambda id: TVDetails(id=id, networks=networks[id])
        body = await self.page("series")
        self.assertEqual(
            body["services"],
            [{"id": name, "name": name} for name in ("Netflix", "apple tv+", "BBC One")],
        )
        self.assertEqual(self.tmdb.tv_details.await_count, 4)  # each show once

    async def test_what_the_phones_person_follows_says_so(self) -> None:
        self.tmdb.trending_tv.return_value = [tmdb_show(1, "Severance"), tmdb_show(2, "Paradise")]
        items = shelf(await self.page("series"), "trending")["items"]
        self.assertEqual([item["following"] for item in items], [True, False])

    async def test_because_you_follow_after_the_rest(self) -> None:
        await self.db.library.save_show(
            show(imdb_id="tt11280740"), [Episode(id=1, show_id=SEVERANCE, season=2, number=1)]
        )
        self.tmdb.find_tv.return_value = 95396
        self.tmdb.tv_recommendations.return_value = [tmdb_show(7, "Pluribus")]
        body = await self.page("series")
        self.assertEqual(keys(body), ["trending", "on_air", "premieres", "because"])
        because = shelf(body, "because")
        self.assertEqual((because["icon"], because["tone"]), ("💡", "muted"))
        self.assertEqual(because["title"], "Because you follow Severance")
        self.assertEqual(ids(because["items"]), [7])

    async def test_had_only_with_a_library(self) -> None:
        self.tmdb.trending_tv.return_value = [tmdb_show(1, "Paradise")]
        self.tmdb.tv_details.side_effect = lambda id: TVDetails(id=id, imdb_id="tt1")
        with mock.patch.object(
            self.discovery, "plex_shows", mock.AsyncMock(return_value=PlexShows(imdb=frozenset({"tt1"})))
        ):
            item = shelf(await self.page("series"), "trending")["items"][0]
        self.assertTrue(item["had"])
        self.assertFalse(item["only_in_folders"])
        item = shelf(await self.page("series"), "trending")["items"][0]  # no library: never had
        self.assertFalse(item["had"])

    async def test_a_shelf_that_failed_says_so_in_the_windows_words(self) -> None:
        self.tmdb.trending_tv.return_value = [tmdb_show(1, "Paradise")]
        self.tmdb.tv_on_the_air.side_effect = TMDBError("down")
        body = await self.page("series")
        on_air = shelf(body, "on_air")
        self.assertTrue(on_air["failed"])
        self.assertEqual(on_air["items"], [])
        self.assertEqual(on_air["failed_text"], "Couldn't load Currently Airing right now.")
        self.assertIsNone(shelf(body, "trending")["failed_text"])

    async def test_refresh_asks_tmdb_again(self) -> None:
        await self.page("series")
        await self.page("series")
        self.assertEqual(self.tmdb.trending_tv.await_count, 1)  # the dashboard's 30 minutes
        await self.page("series", refresh="1")
        self.assertEqual(self.tmdb.trending_tv.await_count, 2)


class MovieShelfTests(DiscoverCase):
    async def test_the_windows_shelves_in_its_order(self) -> None:
        self.digital([film(1)], [film(3)])
        self.tmdb.trending_movies.return_value = [film(2)]
        body = await self.page("movie")
        self.assertEqual(keys(body), ["just_dropped", "trending", "upcoming"])
        self.assertEqual(
            [(one["icon"], one["title"], one["tone"]) for one in body["shelves"]],
            [
                ("📀", "Just Dropped (Digital)", "new"),
                ("🔥", "Trending Movies", "hot"),
                ("📅", "Upcoming Digital", "muted"),
            ],
        )
        self.assertEqual([ids(one["items"]) for one in body["shelves"]], [[1], [2], [3]])
        self.assertIsInstance(body["listing"], int)
        self.assertEqual(body["services"], [])

    async def test_an_item_has_what_the_card_shows(self) -> None:
        self.digital([], [film(3, "Dune", genre_ids=(878, 12), vote_average=7.25, vote_count=3)])
        await self.want(film(3, "Dune"))
        item = shelf(await self.page("movie"), "upcoming")["items"][0]
        self.assertEqual(
            item,
            {
                "kind": "movie",
                "id": 3,
                "title": "Dune",
                "year": 2025,
                "date": OUT_LAST_YEAR.isoformat(),
                "rating": 7.2,
                "poster_url": "https://image.tmdb.org/t/p/w342/3.jpg",
                "overview": "",
                "genres": ["sci_fi"],
                "out": False,  # digitally in 5 days: Download stays locked
                "on_watchlist": True,
                "had": False,
                "only_in_folders": False,
            },
        )

    async def test_out_follows_the_digital_release(self) -> None:
        self.digital([film(1)], [film(3)])
        body = await self.page("movie")
        self.assertTrue(shelf(body, "just_dropped")["items"][0]["out"])
        self.assertFalse(shelf(body, "upcoming")["items"][0]["out"])

    async def test_had_and_the_hide_switch_only_with_a_library(self) -> None:
        self.tmdb.trending_movies.return_value = [film(1), film(2)]
        body = await self.page("movie")
        self.assertFalse(body["can_hide"])
        self.assertEqual([item["had"] for item in shelf(body, "trending")["items"]], [False, False])
        await self.plex_has(films=frozenset({(2, None)}))
        body = await self.page("movie")
        self.assertTrue(body["can_hide"])
        self.assertEqual([item["had"] for item in shelf(body, "trending")["items"]], [False, True])
        self.assertEqual(body["words"]["hide"], "Hide what I already have")
        self.assertEqual(
            body["words"]["hide_tip"], "Hides the films you have in Plex (your watchlist always stays)"
        )

    async def test_more_where_tmdbs_list_goes_on(self) -> None:
        self.digital([film(id) for id in range(1, SHELF_SIZE + 3)], [film(90)])
        body = await self.page("movie")
        self.assertTrue(shelf(body, "just_dropped")["more"])
        self.assertEqual(len(shelf(body, "just_dropped")["items"]), SHELF_SIZE)
        self.assertFalse(shelf(body, "upcoming")["more"])


class SeeMoreTests(DiscoverCase):
    async def test_the_next_films_of_a_shelf(self) -> None:
        self.digital([film(id) for id in range(1, SHELF_SIZE + 3)], [])
        body = await self.page("movie")
        query = {"kind": "movie", "shelf": "just_dropped", "page": "2", "listing": str(body["listing"])}
        reply = await self.get("/v1/discover/more", query)
        self.assertEqual(reply.status, 200, reply.body)
        self.assertEqual(ids(reply.body["items"]), [SHELF_SIZE + 1, SHELF_SIZE + 2])
        self.assertFalse(reply.body["more"])
        self.assertEqual(reply.body["items"][0]["kind"], "movie")

    async def test_what_makes_no_sense_is_a_bad_request(self) -> None:
        good = {"kind": "movie", "shelf": "trending", "page": "2", "listing": "0"}
        for change in (
            {"kind": "series"},  # the window's Discover page has no See more
            {"kind": "tv"},
            {"shelf": "watchlist"},
            {"page": "1"},
            {"page": "x"},
            {"page": "501"},
            {"listing": "-1"},
        ):
            reply = await self.get("/v1/discover/more", {**good, **change})
            self.assertEqual(reply.status, 400, change)
        self.tmdb.trending_movies_page.assert_not_awaited()

    async def test_a_film_only_see_more_offered_can_be_downloaded(self) -> None:
        self.digital([film(id) for id in range(1, SHELF_SIZE + 2)], [])
        listing = (await self.page("movie"))["listing"]
        last = SHELF_SIZE + 1
        reply = await self.get(
            "/v1/discover/more",
            {"kind": "movie", "shelf": "just_dropped", "page": "2", "listing": str(listing)},
        )
        self.assertEqual(ids(reply.body["items"]), [last])
        self.use_sources(self.good(f"Film.{last}.2025.1080p.WEB.x264-GROUP"))
        tap = await self.post("/v1/download", {"kind": "movie", "id": last})
        self.assertEqual(tap.body.get("outcome"), "grabbed", tap.body)


class TapTests(DiscoverCase):
    async def test_an_upcoming_film_can_go_on_the_watchlist(self) -> None:
        self.digital([], [film(3, "Dune")])
        self.assertIsNone(await self.find.film(3))
        await self.page("movie")
        found = await self.find.film(3)
        assert found is not None
        self.assertEqual(found.movie.title, "Dune")

    async def test_a_because_series_can_be_followed_and_downloaded(self) -> None:
        await self.db.library.save_show(
            show(imdb_id="tt11280740"), [Episode(id=1, show_id=SEVERANCE, season=2, number=1)]
        )
        self.tmdb.find_tv.return_value = 95396
        self.tmdb.tv_recommendations.return_value = [tmdb_show(7, "Pluribus")]
        self.tmdb.tv.return_value = tmdb_show(7, "Pluribus")
        self.assertIsNone(await self.suggestions.show(7, self.person))
        await self.page("series")
        self.assertIsNotNone(await self.suggestions.show(7, self.person))
        follow = await self.follow_it({"id": 7})
        self.assertEqual(follow.body["outcome"], "following", follow.body)
        self.use_sources(self.good(PACK))
        tap = await self.post("/v1/download", {"kind": "series", "id": 7})
        self.assertNotEqual(tap.body.get("error"), "no_longer_there", tap.body)


class ProblemTests(DiscoverCase):
    async def test_what_makes_no_sense_is_a_bad_request(self) -> None:
        for query in ({}, {"kind": "tv"}, {"kind": "movie", "refresh": "yes"}):
            reply = await self.get("/v1/discover", query)
            self.assertEqual(reply.status, 400, query)

    async def test_no_key_a_refused_key_and_tmdb_down(self) -> None:
        cases = [
            (TMDBNotConfigured(), 409, "no_tmdb_key", "Add your TMDB API key"),
            (TMDBAuthError("401"), 409, "tmdb_key_refused", "Check the key"),
            (TMDBError("down"), 502, "failed", "AirGrabber couldn't reach TMDB"),
        ]
        for failure, status, code, words in cases:
            self.discovery.clear_cache()
            for name in ("trending_tv", "tv_on_the_air", "tv_premieres"):
                getattr(self.tmdb, name).side_effect = failure
            reply = await self.get("/v1/discover", {"kind": "series"})
            self.assertEqual((reply.status, reply.body["error"]), (status, code))
            self.assertIn(words, reply.body["message"])

    async def test_a_removed_person_gets_the_usual_answer(self) -> None:
        reply = await self.get("/v1/discover", {"kind": "movie"}, self.phone_of(person=999))
        self.assertEqual(reply.status, 401)

    async def test_the_log_gets_counts_only(self) -> None:
        self.digital([film(1, "Arrival")], [film(2, "Dune")], goes_on=True)
        self.tmdb.trending_tv.return_value = [tmdb_show(1, "Paradise"), tmdb_show(2, "Slow Horses")]
        self.tmdb.tv_details.side_effect = lambda id: TVDetails(id=id, networks=("Reacher",))
        with self.assertLogs("app.services.phone.discover", "INFO") as logs:
            listing = (await self.page("movie"))["listing"]
            await self.page("series")
            await self.get(
                "/v1/discover/more",
                {"kind": "movie", "shelf": "upcoming", "page": "2", "listing": str(listing)},
            )
        text = "\n".join(logs.output)
        for title in TITLES:
            self.assertNotIn(title, text)
        self.assertNotIn("95396", text)


class WordsTests(DiscoverCase):
    async def test_the_filters_words_for_the_device_to_fill_in(self) -> None:
        words = (await self.page("series"))["words"]
        self.assertEqual(words["all"], "All")
        self.assertEqual(words["hide"], "Hide shows I follow")
        self.assertEqual(words["all_hidden"], "You already follow every show here.")
        self.assertEqual(
            words["nothing_in"], "Nothing in {genre} here right now. Pick another genre or All."
        )
        self.assertEqual(
            words["nothing_from"],
            "Nothing from {service} here right now. Pick another service or All services.",
        )

    async def test_in_dutch(self) -> None:
        before = current_language()
        self.addCleanup(set_language, before)
        set_language("nl")
        body = await self.page("series")
        self.assertEqual(shelf(body, "trending")["title"], "Populair deze week")
        self.assertEqual(body["words"]["hide"], "Verberg series die ik volg")
        self.assertIn("{genre}", body["words"]["nothing_in"])
        self.assertEqual(body["genres"][0], {"id": "action", "name": "Actie"})

    async def test_every_chip_in_the_bars_order(self) -> None:
        genres = (await self.page("movie"))["genres"]
        self.assertEqual([one["id"] for one in genres], [chip_id(genre) for genre in Genre])
        self.assertEqual(genres[-1], {"id": "horror", "name": "Horror"})


class HelperTests(DiscoverCase):
    def test_service_list(self) -> None:
        self.assertEqual(service_list([("B",), ("a", "B"), ("c",)]), ["B", "a", "c"])


class HiddenTests(DiscoverCase):
    """What Settings leaves out is gone from the shelves and See more (app/services/discover_hide.py)."""

    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        self.discovery._hidden = lambda: hidden_from(self.settings.current)

    async def test_left_out_of_the_shelves(self) -> None:
        await self.settings.update(discover_hide_languages=("hi",))
        indian = film(2, "Jawan").model_copy(update={"original_language": "hi"})
        self.digital([film(1, "Arrival"), indian], [])
        self.tmdb.trending_movies.return_value = [indian, film(3, "Dune")]
        body = await self.page("movie")
        self.assertEqual(ids(shelf(body, "just_dropped")["items"]), [1])
        self.assertEqual(ids(shelf(body, "trending")["items"]), [3])
