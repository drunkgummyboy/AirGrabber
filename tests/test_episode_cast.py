"""An episode's own cast (TMDB's /tv/{id}/season/{s}/episode/{e}/credits): its regulars, then its guests."""

from __future__ import annotations

import unittest

import httpx

from app.models import MediaType
from app.services.tmdb import TMDBClient, TMDBNotFound

KEY = "0123456789abcdef0123456789abcdef"
CREDITS = {
    "id": 1,
    "cast": [
        {"id": 10, "name": "Ana Reyes", "character": "Curtis", "profile_path": "/a.jpg", "order": 0},
        {"id": 11, "name": "Bo Lin", "character": "", "profile_path": None, "order": 1},
    ],
    "guest_stars": [
        {"id": 12, "name": "Cy Dahl", "character": "Dr. Noor", "profile_path": "/c.jpg", "order": 500},
        {"id": 10, "name": "Ana Reyes", "character": "Curtis (voice)", "profile_path": "/a.jpg", "order": 501},
        {"id": 13, "name": "  ", "character": "Nobody"},
    ],
}


class EpisodeCastTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.seen: list[httpx.Request] = []
        self.status = 200

        def serve(request: httpx.Request) -> httpx.Response:
            self.seen.append(request)
            if self.status != 200:
                return httpx.Response(self.status, json={"status_code": 34})
            return httpx.Response(200, json=CREDITS)

        self.http = httpx.AsyncClient(transport=httpx.MockTransport(serve))
        self.addAsyncCleanup(self.http.aclose)
        self.tmdb = TMDBClient(self.http, lambda: KEY, retry_delay=0)

    async def test_the_regulars_then_the_guests_each_person_once(self) -> None:
        cast = await self.tmdb.episode_cast(7171, 2, 3)
        self.assertEqual(self.seen[0].url.path, "/3/tv/7171/season/2/episode/3/credits")
        self.assertEqual(
            [(one.id, one.name, one.character) for one in cast],
            [(10, "Ana Reyes", "Curtis"), (11, "Bo Lin", ""), (12, "Cy Dahl", "Dr. Noor")],
        )
        self.assertEqual(cast[0].photo_url("w185"), "https://image.tmdb.org/t/p/w185/a.jpg")

    async def test_an_episode_tmdb_does_not_know_is_raised_as_not_found(self) -> None:
        self.status = 404
        with self.assertRaises(TMDBNotFound):
            await self.tmdb.episode_cast(7171, 9, 9)

    async def test_the_film_cast_is_the_existing_one(self) -> None:
        self.assertTrue(hasattr(self.tmdb, "cast"))
        self.assertIs(MediaType.MOVIE.value, "movie")


if __name__ == "__main__":
    unittest.main()
