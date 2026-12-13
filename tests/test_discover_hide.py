"""Films and shows left out of the discovery lists by original language and by genre
(app/services/discover_hide.py): the settings, the choices, and DiscoveryService's lists. Search
by name and the other lookups leave nothing out."""

from __future__ import annotations

import unittest
from datetime import date, timedelta
from typing import Any

import httpx

from app.i18n import Language, set_language
from app.models import DiscoverShow, Movie, Settings, stored_settings
from app.services import Services
from app.services.discover_hide import (
    FILM_GENRE_CHOICES,
    SHOW_GENRE_CHOICES,
    Hidden,
    genre_choices,
    genre_groups,
    hidden_from,
    language_choices,
)
from app.services.discovery import SHELF_SIZE, DiscoveryService
from app.services.tmdb import TMDBClient
from app.services.tvmaze import TVMazeClient
from tests.test_discovery import (
    MOVIE_DISCOVER,
    MOVIE_TRENDING,
    TV_DISCOVER,
    TV_ON_AIR,
    TV_TRENDING,
    V3_KEY,
    DiscoveryTestCase,
    FakeAPIs,
)

HORROR = 27
COMEDY = 35
REALITY = 10764
TRENDING_PAGES = (MOVIE_TRENDING,)


def film(id: int, language: str | None = "en", genres: tuple[int, ...] = ()) -> dict[str, Any]:
    return {
        "id": id,
        "title": f"Film {id}",
        "original_language": language,
        "genre_ids": list(genres),
        "release_date": "2026-10-01",
    }


def series(id: int, language: str | None = "en", genres: tuple[int, ...] = ()) -> dict[str, Any]:
    return {
        "id": id,
        "name": f"Show {id}",
        "original_language": language,
        "genre_ids": list(genres),
        "first_air_date": "2026-10-01",
    }


def listing(items: list[dict[str, Any]], page: int = 1, pages: int = 1) -> dict[str, Any]:
    return {"page": page, "results": items, "total_pages": pages, "total_results": 20 * pages}


def numbers(items: Any) -> list[int]:
    return [item.id for item in items]


def shows(entries: Any) -> list[int]:
    return [entry.show.id for entry in entries]


class SettingsTests(unittest.TestCase):
    def test_nothing_is_hidden_until_chosen(self) -> None:
        settings = Settings()
        self.assertEqual(settings.discover_hide_languages, ())
        self.assertEqual(settings.discover_hide_film_genres, ())
        self.assertEqual(settings.discover_hide_show_genres, ())
        self.assertFalse(hidden_from(settings))

    def test_settings_stored_before_have_nothing_hidden(self) -> None:
        stored = Settings.model_validate(stored_settings({"weeks_to_show": 2}))
        self.assertEqual(stored.discover_hide_languages, ())
        self.assertFalse(hidden_from(stored))

    def test_what_is_stored_is_cleaned(self) -> None:
        settings = Settings.model_validate(
            {
                "discover_hide_languages": [" HI ", "hi", "ta", "x", 5, "hindi", "cn"],
                "discover_hide_film_genres": [HORROR, HORROR, -1, 0, "35", True, COMEDY],
                "discover_hide_show_genres": "10764",
            }
        )
        self.assertEqual(settings.discover_hide_languages, ("hi", "ta", "cn"))
        self.assertEqual(settings.discover_hide_film_genres, (HORROR, COMEDY))
        self.assertEqual(settings.discover_hide_show_genres, ())

    def test_it_survives_a_round_trip(self) -> None:
        settings = Settings(discover_hide_languages=("hi",), discover_hide_show_genres=(REALITY,))
        again = Settings.model_validate(settings.model_dump(mode="json"))
        self.assertEqual(again, settings)


class HiddenTests(unittest.TestCase):
    def test_a_film_by_its_language_or_a_genre(self) -> None:
        hidden = Hidden(languages=frozenset({"hi"}), film_genres=frozenset({HORROR}))
        self.assertTrue(hidden.film(Movie(id=1, title="a", original_language="hi")))
        self.assertTrue(hidden.film(Movie(id=2, title="b", genre_ids=(18, HORROR))))
        self.assertFalse(hidden.film(Movie(id=3, title="c", original_language="en", genre_ids=(18,))))
        self.assertFalse(hidden.film(Movie(id=4, title="d")))  # TMDB says no language

    def test_films_and_shows_have_their_own_genres(self) -> None:
        hidden = Hidden(film_genres=frozenset({COMEDY}))
        self.assertFalse(hidden.show(DiscoverShow(id=1, name="a", genre_ids=(COMEDY,))))
        hidden = Hidden(show_genres=frozenset({COMEDY}))
        self.assertTrue(hidden.show(DiscoverShow(id=1, name="a", genre_ids=(COMEDY,))))
        self.assertFalse(hidden.film(Movie(id=1, title="a", genre_ids=(COMEDY,))))


class ChoiceTests(unittest.TestCase):
    def test_the_indian_languages_come_first_then_by_name(self) -> None:
        choices = language_choices()
        self.assertEqual([code for code, _ in choices[:5]], ["hi", "ta", "te", "ml", "kn"])
        names = [name for _, name in choices[5:]]
        self.assertEqual(names, sorted(names, key=str.casefold))
        self.assertIn(("cn", "Cantonese"), choices)  # TMDB's own code
        self.assertEqual(len({code for code, _ in choices}), len(choices))

    def test_a_chosen_language_outside_the_list_can_still_be_unticked(self) -> None:
        self.assertIn(("eu", "EU"), language_choices(("eu", "hi")))

    def test_names_are_translated(self) -> None:
        set_language(Language.NL)
        self.addCleanup(set_language, Language.EN)
        self.assertEqual(dict(language_choices())["de"], "Duits")
        self.assertEqual(dict(genre_choices(FILM_GENRE_CHOICES))[HORROR], "Horror")
        self.assertEqual(dict(genre_choices(SHOW_GENRE_CHOICES))[10767], "Praatprogramma")

    def test_tmdbs_genres_for_each_kind(self) -> None:
        films = dict(genre_choices(FILM_GENRE_CHOICES))
        series_ = dict(genre_choices(SHOW_GENRE_CHOICES))
        self.assertEqual(len(films), 19)
        self.assertEqual(len(series_), 16)
        self.assertEqual(films[878], "Science Fiction")
        self.assertEqual(series_[10765], "Sci-Fi & Fantasy")


class GroupTests(unittest.TestCase):
    """One choice for a film genre and the series genre that goes with it."""

    def test_every_genre_is_in_exactly_one_choice(self) -> None:
        groups = genre_groups()
        films = [id for group in groups for id in group.film_ids]
        series_ = [id for group in groups for id in group.show_ids]
        self.assertEqual(sorted(films), sorted(id for id, _ in FILM_GENRE_CHOICES))
        self.assertEqual(sorted(series_), sorted(id for id, _ in SHOW_GENRE_CHOICES))
        self.assertEqual(len({group.key for group in groups}), len(groups))

    def test_which_go_together(self) -> None:
        pairs = {group.key: (group.film_ids, group.show_ids) for group in genre_groups()}
        self.assertEqual(pairs["action"], ((28,), (10759,)))
        self.assertEqual(pairs["adventure"], ((12,), ()))
        self.assertEqual(pairs["sci_fi"], ((878, 14), (10765,)))
        self.assertEqual(pairs["family"], ((10751,), (10751, 10762)))
        self.assertEqual(pairs["war"], ((10752,), (10768,)))
        self.assertEqual(pairs["comedy"], ((35,), (35,)))
        self.assertEqual(pairs["reality"], ((), (10764,)))

    def test_by_name_as_shown(self) -> None:
        names = [group.name for group in genre_groups()]
        self.assertEqual(names, sorted(names, key=str.casefold))
        set_language(Language.NL)
        self.addCleanup(set_language, Language.EN)
        by_key = {group.key: group.name for group in genre_groups()}
        self.assertEqual(by_key["war"], "Oorlog en politiek")


class Pages(FakeAPIs):
    """FakeAPIs with later pages of the TV lists (FakeAPIs answers every page alike)."""

    def __init__(self, today: Any) -> None:
        super().__init__(today)
        self.tv_pages: dict[tuple[str, int], Any] = {}

    def _tmdb(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        number = int(request.url.params.get("page", "1"))
        if path in (TV_TRENDING, TV_ON_AIR, TV_DISCOVER) and number > 1:
            payload = self.tv_pages.get((path, number), listing([], number))
            if isinstance(payload, int):
                return httpx.Response(payload)
            return httpx.Response(200, json=payload)
        return super()._tmdb(request)


class HideCase(DiscoveryTestCase):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        self.hidden = Hidden()
        self.pages = Pages(lambda: self.today)
        self.server = self.pages
        await self.http.aclose()
        self.http = httpx.AsyncClient(
            transport=httpx.MockTransport(self.server), follow_redirects=True
        )
        self.tmdb_client = TMDBClient(self.http, lambda: self.key, retry_delay=0)
        self.service = DiscoveryService(
            self.tmdb_client,
            TVMazeClient(self.http, retry_delay=0),
            self.library,
            clock=lambda: self.now,
            hidden=lambda: self.hidden,
        )
        for path in (TV_TRENDING, TV_ON_AIR, TV_DISCOVER, MOVIE_TRENDING):
            self.server.tmdb[path] = listing([])
        self.server.digital.clear()

    def hide(self, *languages: str, films: tuple[int, ...] = (), shows_: tuple[int, ...] = ()) -> None:
        self.hidden = Hidden(frozenset(languages), frozenset(films), frozenset(shows_))


class TVListTests(HideCase):
    async def test_left_out_of_every_series_shelf(self) -> None:
        for number, path in enumerate((TV_TRENDING, TV_ON_AIR, TV_DISCOVER)):
            base = number * 10
            self.server.tmdb[path] = listing(
                [series(base + 1), series(base + 2, "hi"), series(base + 3, genres=(REALITY,))]
            )
        self.hide("hi", shows_=(REALITY,))
        board = await self.service.tv_dashboard(profile_id=1)
        self.assertEqual(shows(board.trending), [1])
        self.assertEqual(shows(board.on_air), [11])
        self.assertEqual(shows(board.premieres), [21])

    async def test_a_thin_shelf_is_filled_from_the_next_page(self) -> None:
        self.server.tmdb[TV_ON_AIR] = listing(
            [series(n, "hi" if n > 5 else "en") for n in range(1, 21)], 1, 3
        )
        self.pages.tv_pages[(TV_ON_AIR, 2)] = listing(
            [series(5), *(series(n) for n in range(21, 61))], 2, 3
        )
        self.hide("hi")
        board = await self.service.tv_dashboard(profile_id=1)
        self.assertEqual(shows(board.on_air), [1, 2, 3, 4, 5, *range(21, 34)])  # show 5 once
        self.assertEqual(self.server.count(TV_ON_AIR), 2)

    async def test_no_further_page_when_nothing_was_left_out(self) -> None:
        self.server.tmdb[TV_ON_AIR] = listing([series(1)], 1, 3)
        self.hide("hi")
        await self.service.tv_dashboard(profile_id=1)
        self.assertEqual(self.server.count(TV_ON_AIR), 1)

    async def test_it_stops_after_a_few_pages_and_at_the_lists_end(self) -> None:
        self.server.tmdb[TV_ON_AIR] = listing([series(1, "hi")], 1, 50)
        for page in range(2, 20):
            self.pages.tv_pages[(TV_ON_AIR, page)] = listing([series(page, "hi")], page, 50)
        self.server.tmdb[TV_TRENDING] = listing([series(100, "hi")], 1, 2)
        self.pages.tv_pages[(TV_TRENDING, 2)] = listing([series(101)], 2, 2)
        self.hide("hi")
        board = await self.service.tv_dashboard(profile_id=1)
        self.assertEqual(shows(board.on_air), [])
        self.assertEqual(self.server.count(TV_ON_AIR), 4)
        self.assertEqual(shows(board.trending), [101])
        self.assertEqual(self.server.count(TV_TRENDING), 2)

    async def test_a_further_page_that_fails_keeps_what_there_is(self) -> None:
        self.server.tmdb[TV_ON_AIR] = listing([series(1), series(2, "hi")], 1, 3)
        self.pages.tv_pages[(TV_ON_AIR, 2)] = 500
        self.hide("hi")
        board = await self.service.tv_dashboard(profile_id=1)
        self.assertEqual(shows(board.on_air), [1])
        self.assertEqual(board.failed, ())

    async def test_recommendations_too(self) -> None:
        await self.add_tracked(55050, "Link Click")
        self.server.shows[55050] = {"id": 55050, "name": "Link Click"}
        self.service._tracked_via_tmdb[7] = 55050
        self.server.tmdb["/3/tv/7/recommendations"] = listing([series(1, "hi"), series(2)])
        self.hide("hi")
        board = await self.service.tv_dashboard(profile_id=1)
        self.assertEqual(shows(board.because), [2])

    async def test_changing_the_choice_takes_effect_at_once(self) -> None:
        self.server.tmdb[TV_TRENDING] = listing([series(1), series(2, "hi")])
        board = await self.service.tv_dashboard(profile_id=1)
        self.assertEqual(shows(board.trending), [1, 2])
        self.hide("hi")
        board = await self.service.tv_dashboard(profile_id=1)
        self.assertEqual(shows(board.trending), [1])
        self.hide()
        board = await self.service.tv_dashboard(profile_id=1)
        self.assertEqual(shows(board.trending), [1, 2])
        self.hide("hi")
        await self.service.tv_dashboard(profile_id=1)
        await self.service.tv_dashboard(profile_id=1)  # the same choice: from the cache
        self.assertEqual(self.server.count(TV_TRENDING), 4)


class MovieListTests(HideCase):
    def trending(self, page: int, items: list[dict[str, Any]], pages: int) -> None:
        if page == 1:
            self.server.tmdb[MOVIE_TRENDING] = listing(items, 1, pages)
        else:
            self.server.trending[page] = listing(items, page, pages)

    async def test_left_out_of_every_movie_shelf(self) -> None:
        self.trending(1, [film(1), film(2, "hi"), film(3, genres=(HORROR,))], 1)
        self.server.digital[("just_dropped", 1)] = listing([film(11), film(12, "hi")])
        self.server.digital[("upcoming", 1)] = listing([film(21), film(22, "te")])
        self.hide("hi", "te", films=(HORROR,))
        board = await self.service.movie_dashboard()
        self.assertEqual(numbers(board.trending), [1])
        self.assertEqual(numbers(board.just_dropped), [11])
        self.assertEqual(numbers(board.upcoming), [21])
        asked = {request.url.path for request in self.server.requests}
        self.assertNotIn("/3/movie/12", asked)  # not even its release date

    async def test_a_thin_trending_shelf_is_filled_and_see_more_goes_on_after_it(self) -> None:
        self.trending(1, [film(n, "hi" if n % 2 else "en") for n in range(1, 21)], 4)
        self.trending(2, [film(n) for n in range(21, 41)], 4)
        self.trending(3, [film(n) for n in range(41, 61)], 4)
        self.hide("hi")
        board = await self.service.movie_dashboard()
        english = [*range(2, 21, 2), *range(21, 41)]
        self.assertEqual(numbers(board.trending), english[:SHELF_SIZE])
        self.assertIn("trending", board.more)
        more = await self.service.more_movies("trending", 2, listing=board.listing)
        self.assertEqual(numbers(more.movies), english[SHELF_SIZE:] + list(range(41, 61)))
        self.assertTrue(more.more)
        self.assertEqual(self.server.count(MOVIE_TRENDING), 3)

    async def test_a_see_more_page_with_nothing_left_goes_on_to_the_next(self) -> None:
        self.trending(1, [film(n) for n in range(1, 21)], 5)
        self.trending(2, [film(n, "hi") for n in range(21, 41)], 5)
        self.trending(3, [film(41)], 5)
        self.trending(4, [film(61)], 5)
        self.hide("hi")
        board = await self.service.movie_dashboard()
        second = await self.service.more_movies("trending", 2, listing=board.listing)
        self.assertEqual(numbers(second.movies), [19, 20, 41])
        third = await self.service.more_movies("trending", 3, listing=board.listing)
        self.assertEqual(numbers(third.movies), [61])
        again = await self.service.more_movies("trending", 2, listing=board.listing)
        self.assertEqual(numbers(again.movies), [19, 20, 41])
        self.assertEqual(self.server.count(MOVIE_TRENDING), 4)

    async def test_a_thin_digital_shelf_takes_two_more_pages(self) -> None:
        for page, items in enumerate(
            ([film(1), film(2, "hi")], [film(3, "hi")], [film(4)], [film(5)], [film(6)], [film(7)]),
            start=1,
        ):
            self.server.digital[("just_dropped", page)] = listing(items, page, 9)
        self.hide("hi")
        board = await self.service.movie_dashboard()
        self.assertEqual(numbers(board.just_dropped), [1, 4, 5, 6, 7])
        more = await self.service.more_movies("just_dropped", 2, listing=board.listing)
        self.assertEqual(numbers(more.movies), [])
        asked = sorted(
            int(request.url.params.get("page", "1"))
            for request in self.server.of(MOVIE_DISCOVER)
            if date.fromisoformat(request.url.params["release_date.gte"]) <= self.today
        )
        self.assertEqual(asked[:6], [1, 2, 3, 4, 5, 6])
        self.assertEqual(asked[6:8], [7, 8])  # See more goes on after them

    async def test_nothing_hidden_asks_no_further_page(self) -> None:
        self.trending(1, [film(1)], 5)
        await self.service.movie_dashboard()
        self.assertEqual(self.server.count(MOVIE_TRENDING), 1)

    async def test_a_cached_dashboard_is_fetched_again_after_a_change(self) -> None:
        self.trending(1, [film(1), film(2, "hi")], 1)
        board = await self.service.movie_dashboard()
        self.assertEqual(numbers(board.trending), [1, 2])
        self.now += timedelta(minutes=1)
        self.hide("hi")
        board = await self.service.movie_dashboard()
        self.assertEqual(numbers(board.trending), [1])

    async def test_search_by_name_leaves_nothing_out(self) -> None:
        self.server.tmdb["/3/search/movie"] = listing([film(1, "hi", (HORROR,))])
        self.server.tmdb["/3/search/tv"] = listing([series(2, "hi")])
        self.hide("hi", films=(HORROR,))
        self.assertEqual(numbers(await self.service.search_movies("x")), [1])
        self.assertEqual(numbers(await self.service.search_shows("x")), [2])


class WiringTests(HideCase):
    async def test_the_app_reads_the_current_settings(self) -> None:
        import tempfile
        from pathlib import Path

        from app.config import AppPaths

        folder = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(folder.cleanup)
        services = await Services.create(AppPaths(Path(folder.name)))
        self.addAsyncCleanup(services.aclose)
        self.assertFalse(services.discovery._hidden())
        await services.settings.update(discover_hide_languages=("hi",))
        self.assertEqual(services.discovery._hidden().languages, frozenset({"hi"}))


if __name__ == "__main__":
    unittest.main()
