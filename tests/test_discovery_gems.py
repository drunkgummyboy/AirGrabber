"""`DiscoveryService.gem_films` / `gem_shows`: TMDB's hidden gems (client side of "Hidden gems for you"):
only the little-known (popularity under the ceiling), nothing the person left out in Settings, a short list,
asked of TMDB once per half hour per set of genres."""

from __future__ import annotations

from unittest import mock

from app.services.discover_hide import hidden_from
from app.services.discovery import SHELF_SIZE
from app.services.tmdb import GEM_POPULARITY
from tests.test_phone_suggestions import SuggestionsCase, film, tmdb_show


class GemTests(SuggestionsCase):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        self.tmdb.hidden_gem_movies = mock.AsyncMock(return_value=[])
        self.tmdb.hidden_gem_shows = mock.AsyncMock(return_value=[])
        self.discovery._hidden = lambda: hidden_from(self.settings.current)

    async def test_a_famous_film_is_no_hidden_gem(self) -> None:
        self.tmdb.hidden_gem_movies.return_value = [
            film(1, popularity=GEM_POPULARITY - 1),
            film(2, popularity=GEM_POPULARITY + 1),
        ]
        found = await self.discovery.gem_films((18,))
        self.assertEqual([movie.id for movie in found], [1])

    async def test_a_film_in_a_hidden_language_or_genre_is_left_out(self) -> None:
        await self.settings.update(
            discover_hide_languages=("hi",), discover_hide_film_genres=(27,)
        )
        self.tmdb.hidden_gem_movies.return_value = [
            film(1, original_language="en", genre_ids=(18,)),
            film(2, original_language="hi", genre_ids=(18,)),
            film(3, original_language="en", genre_ids=(27,)),
        ]
        self.assertEqual([m.id for m in await self.discovery.gem_films((18, 27))], [1])

    async def test_shows_the_same(self) -> None:
        await self.settings.update(discover_hide_show_genres=(10764,))
        self.tmdb.hidden_gem_shows.return_value = [
            tmdb_show(1, "Fine", genre_ids=(18,)),
            tmdb_show(2, "Reality", genre_ids=(10764,)),
            tmdb_show(3, "Famous", popularity=GEM_POPULARITY + 5),
        ]
        self.assertEqual([s.id for s in await self.discovery.gem_shows((18,))], [1])

    async def test_a_short_list(self) -> None:
        self.tmdb.hidden_gem_movies.return_value = [film(n) for n in range(1, SHELF_SIZE + 6)]
        self.assertEqual(len(await self.discovery.gem_films((18,))), SHELF_SIZE)

    async def test_the_same_genres_are_asked_of_tmdb_once(self) -> None:
        self.tmdb.hidden_gem_movies.return_value = [film(1)]
        await self.discovery.gem_films((18, 35))
        await self.discovery.gem_films((35, 18))
        self.assertEqual(self.tmdb.hidden_gem_movies.await_count, 1)
        await self.discovery.gem_films((18,))
        self.assertEqual(self.tmdb.hidden_gem_movies.await_count, 2)

    async def test_a_new_key_forgets_them(self) -> None:
        self.tmdb.hidden_gem_movies.return_value = [film(1)]
        await self.discovery.gem_films((18,))
        self.discovery.clear_cache()
        await self.discovery.gem_films((18,))
        self.assertEqual(self.tmdb.hidden_gem_movies.await_count, 2)
