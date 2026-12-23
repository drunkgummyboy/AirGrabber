"""TMDB's discover lists the "Hidden gems for you" row asks (`TMDBClient.hidden_gem_shows` / `_movies`):
highly rated, enough votes to mean it, not too many to be famous, in the person's genres."""

from __future__ import annotations

from app.services.tmdb import GEM_MOST_VOTES, GEM_RATING, GEM_VOTES
from tests.test_tmdb import FakeTMDB, TMDBTestCase, ok, page

PARAMS = {
    "sort_by": "vote_average.desc",
    "vote_average.gte": str(GEM_RATING),
    "vote_count.gte": str(GEM_VOTES),
    "vote_count.lte": str(GEM_MOST_VOTES),
}


class GemRequestTests(TMDBTestCase):
    async def test_hidden_gem_films_ask_discover_with_a_vote_floor_and_ceiling(self) -> None:
        server = FakeTMDB(ok(page()))
        await self.client(server).hidden_gem_movies((18, 35))
        [request] = server.requests
        self.assert_request(request, "/discover/movie", {**PARAMS, "with_genres": "18|35"})

    async def test_hidden_gem_series_ask_discover_tv(self) -> None:
        server = FakeTMDB(ok(page()))
        await self.client(server).hidden_gem_shows((10765,))
        [request] = server.requests
        self.assert_request(request, "/discover/tv", {**PARAMS, "with_genres": "10765"})

    async def test_without_genres_nothing_is_asked(self) -> None:
        server = FakeTMDB(ok(page()))
        client = self.client(server)
        self.assertEqual(await client.hidden_gem_movies(()), [])
        self.assertEqual(await client.hidden_gem_shows(()), [])
        self.assertEqual(server.requests, [])

    async def test_the_answer_is_models(self) -> None:
        film = {
            "id": 7, "title": "Small", "original_title": "Small", "original_language": "en",
            "vote_average": 8.1, "vote_count": 900, "popularity": 12.5, "genre_ids": [18],
        }
        server = FakeTMDB(ok(page(film)))
        [movie] = await self.client(server).hidden_gem_movies((18,))
        self.assertEqual((movie.id, movie.popularity, movie.vote_count), (7, 12.5, 900))
