"""▶ Play's and Send to phone's keys for the info windows (app/services/phone/play_keys.py): a fake play
service; nothing reaches Plex or a folder."""

from __future__ import annotations

import unittest
from types import SimpleNamespace
from typing import Any, cast

from app.models import Show
from app.models.plex import PlexTitle, PlexVideo
from app.services.phone.play_keys import PlayKeys
from app.services.plex import PlexError

SHOW = Show(id=1, name="Severance")


class FakePlayback:
    def __init__(self) -> None:
        self.film_title: PlexTitle | None = None
        self.titles: Any = object()
        self.kept: list[PlexVideo] | None = None
        self.videos: list[PlexVideo] = []
        self.down = False
        self.persons: list[int | None] = []

    async def film(self, tmdb_id: int | None, imdb_id: str | None = None) -> PlexTitle | None:
        return self.film_title

    async def show(self, show: Show) -> Any:
        return self.titles

    def kept_episodes(self, titles: Any, *, profile_id: int | None = None) -> list[PlexVideo] | None:
        return self.kept

    async def episodes(self, titles: Any, *, profile_id: int | None = None) -> list[PlexVideo]:
        self.persons.append(profile_id)
        if self.down:
            raise PlexError("down")
        return self.videos


class PlayKeysTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.playback = FakePlayback()
        self.plex = [PlexTitle(kind="movie", key="501", title="Dune", tmdb_id=438631)]

        async def plex_titles() -> list[PlexTitle]:
            return self.plex

        self.keys = PlayKeys(cast(Any, self.playback), plex_titles)

    async def test_a_film_in_plex_and_in_the_folders(self) -> None:
        self.playback.film_title = PlexTitle(kind="movie", key="folder:movie:438631", title="Dune", tmdb_id=438631)
        self.assertEqual(await self.keys.film(438631, None), ("movie:438631", "501"))  # plays from the folder
        self.playback.film_title = self.plex[0]
        self.assertEqual(await self.keys.film(438631, None), ("plex:501", "501"))
        self.playback.film_title = None
        self.assertEqual(await self.keys.film(1, "tt0"), (None, None))

    async def test_episodes_by_season_and_number(self) -> None:
        self.playback.videos = [
            PlexVideo(key="900", file="", season=1, episode=1),
            PlexVideo(key="episode:95396:1:2", file="", season=1, episode=2),  # the folder copy
            PlexVideo(key="901", file="", season=0, episode=None),
        ]
        self.assertEqual(await self.keys.episodes(SHOW), {(1, 1): "plex:900", (1, 2): "episode:95396:1:2"})
        self.playback.down = True
        self.assertEqual(await self.keys.episodes(SHOW), {})
        self.playback.titles = None
        self.assertEqual(await self.keys.episodes(SHOW), {})

    async def test_a_series_next_episode_and_its_title_keys(self) -> None:
        """The top ▶ Play and Send to phone (2026-12-01): the device's person's first unwatched episode."""
        self.playback.titles = SimpleNamespace(
            plex=PlexTitle(kind="show", key="700", title="Severance"),
            folders=PlexTitle(kind="show", key="folder:show:95396", title="Severance"),
        )
        self.playback.videos = [
            PlexVideo(key="900", file="", season=1, episode=1, watched=True),
            PlexVideo(key="episode:95396:1:2", file="", season=1, episode=2),
        ]
        keys = await self.keys.series(SHOW, 7)
        self.assertEqual(keys, {"play_key": "episode:95396:1:2", "plex_key": "700", "folder_key": "folder:show:95396"})
        self.assertEqual(self.playback.persons, [7])
        self.playback.titles = None
        self.assertEqual(await self.keys.series(SHOW, 7), {"play_key": None, "plex_key": None, "folder_key": None})
