"""What each person has watched of the folder library's titles (`FolderPlaying.watch_counts`): from their
own `watch_places` rows, never another person's and never Plex's."""

from __future__ import annotations

from app.models.plex import PlexVideo
from app.services.watch_book import PlaceCount
from tests.test_folder_playing import ARRIVAL, ARRIVAL_ID, DUNE, DUNE_ID, SEVERANCE_ID, FolderTestCase


class WatchCountsTests(FolderTestCase):
    async def episode(self, season: int, number: int) -> PlexVideo:
        videos = await self.playing.show_videos(
            (await self.playing.titles())[2], profile_id=self.person
        )
        return next(v for v in videos if (v.season, v.episode) == (season, number))

    async def test_nothing_watched_is_nothing(self) -> None:
        self.assertEqual(await self.playing.watch_counts(profile_id=1), {})

    async def test_a_film_watched_or_left_halfway(self) -> None:
        dune = await self.playing.film_video(DUNE, profile_id=1)
        arrival = await self.playing.film_video(ARRIVAL, profile_id=1)
        assert dune is not None and arrival is not None
        await self.playing.mark_watched(dune, profile_id=1)
        await self.playing.report(arrival, 600_000, 7_000_000, profile_id=1)
        counts = await self.playing.watch_counts(profile_id=1)
        self.assertEqual((counts[("movie", DUNE_ID)].viewed, counts[("movie", DUNE_ID)].partial), (1, 0))
        self.assertEqual(
            (counts[("movie", ARRIVAL_ID)].viewed, counts[("movie", ARRIVAL_ID)].partial), (0, 1)
        )

    async def test_a_show_counts_its_watched_episodes_and_those_left_halfway(self) -> None:
        await self.playing.mark_watched(await self.episode(1, 1), profile_id=1)
        await self.playing.mark_watched(await self.episode(1, 2), profile_id=1)
        await self.playing.report(await self.episode(2, 1), 300_000, 3_000_000, profile_id=1)
        self.later()
        count = (await self.playing.watch_counts(profile_id=1))[("show", SEVERANCE_ID)]
        self.assertEqual((count.viewed, count.partial), (2, 1))
        self.assertIsNotNone(count.last)

    async def test_it_is_the_persons_own(self) -> None:
        await self.playing.mark_watched(await self.episode(1, 1), profile_id=1)
        self.assertEqual(await self.playing.watch_counts(profile_id=2), {})

    async def test_an_unwatched_place_without_progress_counts_for_nothing(self) -> None:
        video = await self.episode(1, 1)
        await self.playing.mark_watched(video, profile_id=1)
        await self.playing.mark_unwatched(video.key, profile_id=1)
        self.assertEqual(await self.playing.watch_counts(profile_id=1), {})

    def test_place_count_is_a_plain_value(self) -> None:
        self.assertEqual(PlaceCount(1, 0, None), PlaceCount(viewed=1, partial=0, last=None))
