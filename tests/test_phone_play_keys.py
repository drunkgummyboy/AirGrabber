"""▶ Play's and Send to phone's keys for the info windows (app/services/phone/play_keys.py): a fake play
service; nothing reaches Plex or a folder."""

from __future__ import annotations

import unittest
from types import SimpleNamespace
from typing import Any, cast

from app.models import Show
from app.models.plex import PlexTitle, PlexVideo
from app.services.phone.play_keys import EpisodeWatch, PlayKeys, watch_of
from app.services.playback import EpisodeCopies, ShowCopies
from app.services.plex import PlexError

SHOW = Show(id=1, name="Severance")


class FakePlayback:
    def __init__(self) -> None:
        self.film_title: PlexTitle | None = None
        self.titles: Any = object()
        self.kept: list[PlexVideo] | None = None
        self.videos: list[PlexVideo] = []
        self.copies: ShowCopies | None = None
        self.down = False
        self.persons: list[int | None] = []

    async def film(self, tmdb_id: int | None, imdb_id: str | None = None) -> PlexTitle | None:
        return self.film_title

    async def show(self, show: Show) -> Any:
        return self.titles

    def kept_episodes(self, titles: Any, *, profile_id: int | None = None) -> list[PlexVideo] | None:
        return self.kept

    def kept_copies(self, titles: Any, *, profile_id: int | None = None) -> ShowCopies | None:
        self.persons.append(profile_id)
        return self.copies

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


PLEX = "plex:900"
FOLDER = "episode:95396:1:2"


def plex_copy(**extra: Any) -> PlexVideo:
    return PlexVideo(key="900", file="", season=1, episode=2, **extra)


def folder_copy(**extra: Any) -> PlexVideo:
    return PlexVideo(key=FOLDER, file="", season=1, episode=2, **extra)


def pair(plex: PlexVideo | None, folders: PlexVideo | None, **merged: Any) -> EpisodeCopies:
    base = folders if folders is not None else plex
    assert base is not None
    return EpisodeCopies(plex, folders, base.model_copy(update=merged))


class WatchOfTests(unittest.TestCase):
    """Which copy's seen mark and place the TV is told (S4, docs/companion/2026-12-26-tv-episodes-contract.md):
    the one watched last, never watched the folders' copy, Plex-only Plex's."""

    def test_the_copy_watched_last_counts(self) -> None:
        plex = plex_copy(view_offset_ms=600_000, duration_ms=3_000_000, last_viewed_at=2_000)
        folders = folder_copy(view_offset_ms=90_000, duration_ms=2_900_000, last_viewed_at=1_000)
        self.assertEqual(
            watch_of(pair(plex, folders)),
            EpisodeWatch(key=PLEX, seen=False, position_ms=600_000, length_ms=3_000_000, where="plex"),
        )
        newer = folders.model_copy(update={"last_viewed_at": 3_000})
        self.assertEqual(
            watch_of(pair(plex, newer)),
            EpisodeWatch(key=FOLDER, seen=False, position_ms=90_000, length_ms=2_900_000, where="folders"),
        )

    def test_never_watched_is_the_folders_copy_and_a_tie_too(self) -> None:
        self.assertEqual(watch_of(pair(plex_copy(), folder_copy())).key, FOLDER)
        both = pair(plex_copy(last_viewed_at=5), folder_copy(last_viewed_at=5))
        self.assertEqual(watch_of(both).where, "folders")

    def test_only_one_watched_is_that_one(self) -> None:
        watched = plex_copy(watched=True, last_viewed_at=2_000)
        self.assertEqual(
            watch_of(pair(watched, folder_copy(), watched=True)),
            EpisodeWatch(key=PLEX, seen=True, position_ms=None, length_ms=None, where="plex"),
        )
        self.assertEqual(
            watch_of(pair(plex_copy(), folder_copy(view_offset_ms=5, last_viewed_at=1))).where, "folders"
        )

    def test_a_watched_episode_has_no_place(self) -> None:
        one = watch_of(pair(None, folder_copy(watched=True, view_offset_ms=7_000, last_viewed_at=1)))
        self.assertEqual((one.seen, one.position_ms, one.where), (True, None, "folders"))

    def test_a_plex_mark_carries_to_a_folder_copy_with_no_place_of_its_own(self) -> None:
        # Plex watched it (no date it says), the folder copy has never been played.
        one = watch_of(pair(plex_copy(watched=True), folder_copy(), watched=True))
        self.assertEqual((one.seen, one.where), (True, "folders"))
        # A folder copy left halfway after that is being watched again: not seen, with its place.
        again = watch_of(
            pair(plex_copy(watched=True), folder_copy(view_offset_ms=9_000, last_viewed_at=9), watched=True)
        )
        self.assertEqual((again.seen, again.position_ms), (False, 9_000))

    def test_the_other_copys_length_stands_in(self) -> None:
        one = watch_of(pair(plex_copy(duration_ms=2_700_000), folder_copy()))
        self.assertEqual(one.length_ms, 2_700_000)
        self.assertIsNone(watch_of(pair(None, folder_copy())).length_ms)

    def test_a_plex_only_episode_is_the_merged_one_with_the_persons_folder_marks(self) -> None:
        # merged_episodes marks a Plex copy watched when the person watched it from the folders.
        one = watch_of(pair(plex_copy(), None, watched=True))
        self.assertEqual((one.key, one.seen, one.where), (PLEX, True, "plex"))


class WatchingTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.playback = FakePlayback()

        async def plex_titles() -> list[PlexTitle]:
            return []

        self.keys = PlayKeys(cast(Any, self.playback), plex_titles)

    async def test_the_kept_copies_become_each_episodes_watch(self) -> None:
        self.playback.copies = ShowCopies(
            {
                (1, 2): pair(plex_copy(), folder_copy(view_offset_ms=50, last_viewed_at=4)),
                (0, 1): pair(None, folder_copy(watched=True, last_viewed_at=3)),
            },
            complete=True,
        )
        watching = await self.keys.watching(SHOW, 7)
        self.assertTrue(watching.complete)
        self.assertEqual(sorted(watching.episodes), [(0, 1), (1, 2)])
        self.assertEqual(watching.episodes[1, 2].position_ms, 50)
        self.assertEqual(self.playback.persons, [7])

    async def test_nothing_kept_is_not_known(self) -> None:
        watching = await self.keys.watching(SHOW, 7)
        self.assertEqual((watching.episodes, watching.complete), ({}, False))
        self.playback.titles = None  # neither place has the show
        self.assertEqual((await self.keys.watching(SHOW, 7)).complete, False)

    async def test_plex_not_answering_is_said(self) -> None:
        self.playback.copies = ShowCopies({(1, 2): pair(None, folder_copy())}, complete=False)
        self.assertFalse((await self.keys.watching(SHOW, 7)).complete)
