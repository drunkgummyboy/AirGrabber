"""The Library as one list (docs/folder-library/2026-12-10-one-list-contract.md): a title in both Plex
and the folders once, matched by TMDB id, only while the owner chose "one" and both are there.
Fakes only: no Plex, no folder, no TMDB."""

from __future__ import annotations

import tempfile
import unittest
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, cast
from unittest import mock

from app.database import Database
from app.models import LibraryViewChoice, Settings, Show
from app.models.plex import PlexContinue, PlexScan, PlexTitle, PlexVideo
from app.services.plex import PlexError
from app.services.plex_library import (
    LibraryFilter,
    LibrarySort,
    PlexLibraryService,
    card_sources,
    merged_titles,
    shown_films,
)

NOW = datetime(2026, 12, 10, 12, 0, tzinfo=UTC)
OLD = NOW - timedelta(days=200)


def show(key: str, name: str, **values: Any) -> PlexTitle:
    return PlexTitle(kind="show", key=key, title=name, **values)


def film(key: str, name: str, **values: Any) -> PlexTitle:
    return PlexTitle(kind="movie", key=key, title=name, **values)


PLEX_ARK = show("1001", "The Ark", show_id=101, tmdb_id=2001, seasons=1, episodes=10, thumb="/t/1",
                added_at=OLD)
FOLDER_ARK = show("folder:show:2001", "The Ark", show_id=101, tmdb_id=2001, seasons=1, episodes=2,
                  added_at=NOW)
PLEX_DUNE = film("3001", "Dune", tmdb_id=438631, resolution="720p", added_at=OLD)
FOLDER_DUNE = film("folder:movie:438631", "Dune", tmdb_id=438631, resolution="4K", imdb_id="tt1160419",
                   year=2021, thumb="/dune.jpg", added_at=NOW)
PLEX_NAMELESS = film("3002", "Heat", resolution="1080p")  # no TMDB id: never matched
FOLDER_HEAT = film("folder:movie:949", "Heat", tmdb_id=949, resolution="1080p")


class PureTests(unittest.TestCase):
    def test_a_title_in_both_shows_once(self) -> None:
        cards, twins = merged_titles([PLEX_ARK, PLEX_DUNE, PLEX_NAMELESS],
                                     [FOLDER_ARK, FOLDER_DUNE, FOLDER_HEAT])
        self.assertEqual([card.key for card in cards], ["1001", "3001", "3002", "folder:movie:949"])
        self.assertEqual(twins, {"1001": FOLDER_ARK, "3001": FOLDER_DUNE})
        ark, dune = cards[0], cards[1]
        # Plex's card, with what the folder copy adds: the newest arrival, the better quality, the ids.
        self.assertEqual((ark.added_at, ark.episodes, ark.thumb), (NOW, 10, "/t/1"))
        self.assertEqual((dune.added_at, dune.resolution, dune.year, dune.imdb_id),
                         (NOW, "4K", 2021, "tt1160419"))
        self.assertEqual(dune.poster_path, "/dune.jpg")  # Plex has no picture: TMDB's
        self.assertEqual(card_sources(twins, dune), ("plex", "downloaded"))
        self.assertEqual(card_sources(twins, cards[2]), ("plex",))
        self.assertEqual(card_sources(twins, cards[3]), ("downloaded",))

    def test_a_show_and_a_film_with_one_id_stay_apart(self) -> None:
        cards, twins = merged_titles([show("1", "Fargo", tmdb_id=275)],
                                     [film("folder:movie:275", "Fargo", tmdb_id=275)])
        self.assertEqual((len(cards), twins), (2, {}))

    def test_plex_s_two_copies_of_a_film(self) -> None:
        small = film("1", "Dune", tmdb_id=438631, resolution="1080p")
        big = film("2", "Dune", tmdb_id=438631, resolution="4K")
        # Only in Plex: as Plex has them (as on Plex's own shelf).
        self.assertEqual(len(merged_titles([small, big], [])[0]), 2)
        # Also in the folders: one card, Plex's better copy.
        cards, twins = merged_titles([small, big], [FOLDER_DUNE])
        self.assertEqual([card.key for card in cards], ["2"])
        self.assertEqual(twins, {"2": FOLDER_DUNE})

    def test_recently_added_and_4k_across_the_list(self) -> None:
        cards, _ = merged_titles([PLEX_DUNE, PLEX_NAMELESS], [FOLDER_DUNE, FOLDER_HEAT])
        self.assertEqual([c.key for c in shown_films(cards, LibraryFilter.RECENT, LibrarySort.ADDED, now=NOW)],
                         ["3001"])
        self.assertEqual([c.key for c in shown_films(cards, LibraryFilter.UHD, LibrarySort.NAME)], ["3001"])


def video(key: str, *, season: int | None = None, episode: int | None = None,
          seen: int | None = None) -> PlexVideo:
    return PlexVideo(key=key, file="", season=season, episode=episode, last_viewed_at=seen,
                     view_offset_ms=60_000)


class FakePlex:
    def __init__(self) -> None:
        self.connected = True
        self.rows: list[PlexContinue] = []
        self.down = False
        self.watched: list[str] = []
        self.removed: list[str] = []

    async def titles(self) -> list[PlexTitle]:
        return [PLEX_ARK, PLEX_DUNE]

    async def checked_at(self) -> datetime:
        return NOW

    async def continue_watching(self) -> list[PlexContinue]:
        if self.down:
            raise PlexError("down")
        return list(self.rows)

    async def mark_watched(self, key: str) -> None:
        self.watched.append(key)

    async def remove_from_continue_watching(self, key: str) -> None:
        self.removed.append(key)


class FakeFolders:
    def __init__(self) -> None:
        self.on = True
        self.rows: list[PlexContinue] = []
        self.watched: list[tuple[str, int]] = []
        self.cleared: list[tuple[str, int]] = []

    async def titles(self) -> list[PlexTitle]:
        return [FOLDER_ARK, FOLDER_HEAT]

    async def checked_at(self) -> datetime:
        return OLD

    async def continue_watching(self, *, profile_id: int) -> list[PlexContinue]:
        return list(self.rows)

    async def mark_watched(self, one: PlexVideo, *, profile_id: int) -> None:
        self.watched.append((one.key, profile_id))

    async def clear_place(self, item: str, *, profile_id: int) -> None:
        self.cleared.append((item, profile_id))


class ServiceCase(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self.plex, self.folders = FakePlex(), FakeFolders()
        self.one = True
        library = mock.Mock()
        library.tracked_ids = mock.AsyncMock(return_value=frozenset({101}))
        library.gaps = mock.AsyncMock(return_value=[])
        library.cached_shows = mock.AsyncMock(return_value={})
        library.had_counts = mock.AsyncMock(return_value={101: (2, 12)})
        self.library = library
        self.service = PlexLibraryService(
            cast(Any, self.plex), library, folders=cast(Any, self.folders), person=lambda: 3,
            one_list=lambda: self.one,
        )


class ContentsTests(ServiceCase):
    async def test_one_list(self) -> None:
        self.assertTrue(self.service.can_merge and self.service.merged)
        self.assertEqual(self.service.shelves(), ("plex", "downloaded"))
        contents = await self.service.contents(profile_id=1, shelf="all")
        (ark,) = contents.shows
        # The episodes of both places together, followed, once.
        self.assertEqual((ark.title.key, ark.title.seasons, ark.title.episodes, ark.following),
                         ("1001", 2, 12, True))
        self.assertEqual([f.key for f in contents.films], ["3001", "folder:movie:949"])
        self.assertEqual(contents.twins, {"1001": FOLDER_ARK})
        self.assertEqual(contents.checked_at, OLD)  # as fresh as its older part
        # A device that doesn't know the one list: a part by name, or none (the main one), as before.
        plex = await self.service.contents(profile_id=1, shelf="plex")
        self.assertEqual([f.key for f in plex.films], ["3001"])
        self.assertEqual(await self.service.contents(profile_id=1), plex)
        # The folder titles Plex has too, with Plex's keys (for a device that merges its own Plex list).
        self.assertEqual(await self.service.pairs(), {"folder:show:2001": ("1001",)})

    async def test_two_parts_is_as_before(self) -> None:
        self.one = False
        self.assertTrue(self.service.can_merge)
        self.assertFalse(self.service.merged)
        asked = await self.service.contents(profile_id=1, shelf="all")  # an outdated ask: the main one
        self.assertEqual(asked, await self.service.contents(profile_id=1, shelf="plex"))
        self.assertEqual(asked.twins, {})
        self.assertIsNone(await self.service.pairs())

    async def test_a_devices_own_choice(self) -> None:
        self.one = False  # the PC shows two parts; this device asks for one list
        self.assertTrue(self.service.merged_for(True))
        mine = await self.service.contents(profile_id=1, shelf="all", one_list=True)
        self.assertEqual(mine.twins, {"1001": FOLDER_ARK})
        self.assertEqual(await self.service.pairs(True), {"folder:show:2001": ("1001",)})
        self.assertIsNone(await self.service.pairs())  # the PC's stays
        self.one = True  # and the other way round
        self.assertFalse(self.service.merged_for(False))
        mine = await self.service.contents(profile_id=1, shelf="all", one_list=False)
        self.assertEqual(mine.twins, {})
        self.assertIsNone(await self.service.pairs(False))
        self.folders.on = False  # one source: nothing to choose, whatever a device said
        self.assertFalse(self.service.merged_for(True))

    async def test_without_both_there_is_no_choice(self) -> None:
        self.folders.on = False
        self.assertFalse(self.service.can_merge or self.service.merged)
        self.folders.on, self.plex.connected = True, False
        self.assertFalse(self.service.can_merge or self.service.merged)
        self.assertEqual((await self.service.contents(profile_id=1, shelf="all")).twins, {})

    async def test_the_pages_are_told_when_it_flips(self) -> None:
        heard: list[int] = []
        self.service.on_page_change(lambda: heard.append(1))
        self.one = False
        self.service.settings_changed(Settings())
        self.assertEqual(len(heard), 1)  # one list became two parts
        self.one = True
        self.service.settings_changed(Settings())
        self.service.settings_changed(Settings())
        self.assertEqual(len(heard), 2)
        self.folders.on = False
        self.service.settings_changed(Settings())
        self.assertEqual(len(heard), 3)


class ContinueTests(ServiceCase):
    def rows(self) -> None:
        self.plex.rows = [
            PlexContinue(title=PLEX_ARK, video=video("71", season=1, episode=1, seen=100)),
            PlexContinue(title=PLEX_DUNE, video=video("3001", seen=300)),
        ]
        self.folders.rows = [
            PlexContinue(title=FOLDER_ARK, video=video("episode:2001:1:1", season=1, episode=1, seen=200)),
            PlexContinue(title=FOLDER_ARK, video=video("episode:2001:1:2", season=1, episode=2, seen=50)),
        ]

    async def test_one_row_newest_first_each_video_once(self) -> None:
        self.rows()
        items = await self.service.continue_watching("all")
        # S01E01 is in both: the one watched last (the folders'); S01E02 and Dune from their own.
        self.assertEqual([item.video.key for item in items], ["3001", "episode:2001:1:1", "episode:2001:1:2"])

    async def test_a_folder_next_up_waits_for_plex_to_say_it_for_a_show_plex_has(self) -> None:
        """Plex's own row already goes on in a show it has: the folders' next-episode card (no
        place in it) would be a second, differing card for the same show."""
        self.plex.rows = [PlexContinue(title=PLEX_ARK, video=video("72", season=1, episode=2, seen=100))]
        self.folders.rows = [
            PlexContinue(
                title=FOLDER_ARK,
                video=PlexVideo(key="episode:2001:1:3", file="", season=1, episode=3, last_viewed_at=200),
            ),
            PlexContinue(title=FOLDER_DUNE, video=video("movie:438631", seen=150)),
        ]
        self.assertEqual(
            [i.video.key for i in await self.service.continue_watching("all")], ["movie:438631", "72"]
        )
        self.plex.rows = []  # Plex has nothing to go on with for it: the folders' card stays
        self.assertEqual(
            [i.video.key for i in await self.service.continue_watching("all")],
            ["episode:2001:1:3", "movie:438631"],
        )

    async def test_a_tie_goes_to_the_folder_copy(self) -> None:
        self.plex.rows = [PlexContinue(title=PLEX_ARK, video=video("71", season=1, episode=1))]
        self.folders.rows = [
            PlexContinue(title=FOLDER_ARK, video=video("episode:2001:1:1", season=1, episode=1))
        ]
        self.assertEqual([i.video.key for i in await self.service.continue_watching("all")], ["episode:2001:1:1"])

    async def test_plex_not_answering_leaves_the_folders(self) -> None:
        self.rows()
        self.plex.down = True
        self.assertEqual([i.video.key for i in await self.service.continue_watching("all")],
                         ["episode:2001:1:1", "episode:2001:1:2"])

    async def test_watched_and_removed_reach_both_copies(self) -> None:
        self.rows()
        first = next(i for i in await self.service.continue_watching("all") if i.video.key == "episode:2001:1:1")
        await self.service.continue_watched(first, profile_id=4)
        self.assertEqual((self.folders.watched, self.plex.watched), ([("episode:2001:1:1", 4)], ["71"]))
        await self.service.continue_removed(self.plex.rows[0], profile_id=4)
        self.assertEqual((self.plex.removed, self.folders.cleared), (["71"], [("episode:2001:1:1", 4)]))

    async def test_two_parts_touch_one_copy_only(self) -> None:
        self.rows()
        self.one = False
        await self.service.continue_watched(self.folders.rows[0], profile_id=4)
        self.assertEqual((len(self.folders.watched), self.plex.watched), (1, []))


class CountTests(unittest.IsolatedAsyncioTestCase):
    async def test_the_episodes_of_both_places_each_once(self) -> None:
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as folder:
            db = await Database.open(Path(folder) / "library.db")
            try:
                await db.library.save_show(Show(id=1, name="The Ark"), [])
                await db.plex.replace(PlexScan(episodes=frozenset({(1, 1, 1), (1, 1, 2)})), NOW)
                await db.folders.replace(PlexScan(episodes=frozenset({(1, 1, 2), (1, 2, 1)})), NOW)
                self.assertEqual(await db.library.had_counts(), {1: (2, 3)})
            finally:
                await db.close()


class SettingTests(unittest.TestCase):
    def test_two_parts_is_the_default_and_a_strange_value_falls_back(self) -> None:
        self.assertIs(Settings().library_view, LibraryViewChoice.TWO)
        self.assertIs(Settings.model_validate({"library_view": "one"}).library_view, LibraryViewChoice.ONE)
        self.assertIs(Settings.model_validate({"library_view": "grid"}).library_view, LibraryViewChoice.TWO)


if __name__ == "__main__":
    unittest.main()
