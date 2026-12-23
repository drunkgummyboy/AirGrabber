"""What AirGrabber knows about a finished download: the show or film its grab was for
(app/services/grabbed_titles.py), so MediaForge needn't ask. History and shows live in a real
database; only TMDB's id for a TVMaze show is faked."""

from __future__ import annotations

import tempfile
import unittest
from datetime import date
from pathlib import Path

from app.database import Database
from app.forge.core.parser import parse_filename
from app.models import DownloadRecord, MediaType, Show
from app.services.grabbed_titles import GrabbedTitles

MURDERS, NUMBERS, GOLD, WITCHES, SHOGUN = 1, 2, 3, 4, 5
TMDB = {MURDERS: 107113, NUMBERS: 254630, GOLD: 34634, WITCHES: 207863, SHOGUN: 126308}
NAMES = {
    MURDERS: ("Only Murders in the Building", 2021),
    NUMBERS: ("12 12 12", 2026),
    GOLD: ("Gold Rush", 2010),
    WITCHES: ("Anne Rice's Mayfair Witches", 2023),
    SHOGUN: ("Shōgun", 2024),
}


class GrabbedTitlesTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.db = await Database.open(Path(folder.name) / "airgrabber.db")
        self.addAsyncCleanup(self.db.close)
        for show_id, (name, year) in NAMES.items():
            await self.db.library.save_show(
                Show(id=show_id, name=name, premiered=date(year, 1, 5))
            )
        self.asked: list[int] = []
        self.titles = GrabbedTitles(self.db.history, self.db.library.get_show, self.tmdb_id_of)

    async def tmdb_id_of(self, show: Show) -> int | None:
        self.asked.append(show.id)
        return TMDB.get(show.id)

    async def grab(
        self,
        media_id: int,
        release: str,
        season: int | None = None,
        episode: int | None = None,
        media_type: MediaType = MediaType.TV,
    ) -> None:
        await self.db.history.add(
            DownloadRecord(
                media_type=media_type,
                media_id=media_id,
                season=season,
                episode=episode,
                release_title=release,
            )
        )

    async def find(self, file_name: str) -> int | None:
        return await self.titles.tmdb_id(parse_filename(file_name))

    async def test_an_episodes_grab_names_the_show(self) -> None:
        await self.grab(MURDERS, "Only Murders in the Building S06E03 ITA ENG 1080p", 6, 3)
        await self.grab(NUMBERS, "12 12 12 S01E07 1080p WEB H264-CAKES", 1, 7)
        await self.grab(GOLD, "Gold Rush S17E12 Catch Tony 1080p AMZN WEB-DL", 17, 12)
        found = [
            await self.find(name)
            for name in (
                "Only.Murders.in.the.Building.S06E03.Il.fiore.della.serra.ITA.ENG.1080p.mkv",
                "12.12.12.s01e07.1080p.web.h264-cakes[EZTVx.to].mkv",
                "Gold Rush S17E12 Catch Tony if You Can 1080p AMZN WEB-DL[EZTVx.to].mkv",
            )
        ]
        self.assertEqual(found, [107113, 254630, 34634])

    async def test_a_season_packs_grab_names_each_of_its_files(self) -> None:
        # The files call themselves WEB-DL where the grab's title said WEBRip.
        await self.grab(WITCHES, "Anne Rices Mayfair Witches S01 1080p AMZN WEBRip x264-NTb", 1)
        self.assertEqual(
            await self.find(
                "Anne.Rices.Mayfair.Witches.S01E03.Second.Line.1080p.AMZN.WEB-DL-NTb[eztv.re].mkv"
            ),
            207863,
        )

    async def test_a_pack_of_several_seasons_names_each_seasons_files(self) -> None:
        await self.grab(WITCHES, "Anne Rice's Mayfair Witches 2023-2025 [S01-S02] 1080p", 2)
        self.assertEqual(await self.find("Anne.Rices.Mayfair.Witches.S01E01.mkv"), 207863)

    async def test_only_what_was_grabbed_is_known(self) -> None:
        await self.grab(MURDERS, "Only Murders in the Building S06E03 1080p", 6, 3)
        # Another episode, and another show: neither was AirGrabber's download.
        self.assertIsNone(await self.find("Only.Murders.in.the.Building.S06E05.1080p.mkv"))
        self.assertIsNone(await self.find("Murders.S06E03.1080p.mkv"))
        self.assertEqual(self.asked, [])

    async def test_two_grabbed_shows_of_one_name_are_left_to_the_owner(self) -> None:
        await self.db.library.save_show(Show(id=9, name="Gold Rush", premiered=date(2020, 1, 1)))
        await self.grab(GOLD, "Gold Rush S01E01 720p", 1, 1)
        await self.grab(9, "Gold Rush S01E01 1080p", 1, 1)
        self.assertIsNone(await self.find("Gold.Rush.S01E01.2160p.mkv"))
        # Its year says which of the two it is.
        self.assertEqual(await self.find("Gold.Rush.2010.S01E01.2160p.mkv"), 34634)

    async def test_a_year_that_is_not_the_shows_is_another_show(self) -> None:
        await self.grab(GOLD, "Gold Rush S17E12 1080p", 17, 12)
        self.assertIsNone(await self.find("Gold.Rush.1998.S17E12.1080p.mkv"))

    async def test_a_name_without_its_accents_is_still_the_show(self) -> None:
        await self.grab(SHOGUN, "Shogun 2024 S01 2160p DSNP", 1)
        self.assertEqual(await self.find("Shogun.2024.S01E02.2160p.mkv"), 126308)

    async def test_the_releases_own_name_is_its_grab(self) -> None:
        # A release named differently from the show AirGrabber grabbed it for.
        await self.grab(GOLD, "Goldrush.Alaska.S17E12.1080p.WEB-EDITH", 17, 12)
        self.assertEqual(await self.find("Goldrush.Alaska.S17E12.1080p.WEB-EDITH.mkv"), 34634)

    async def test_a_films_grab_is_known_by_its_name_and_year(self) -> None:
        await self.grab(
            693134, "Dune Part Two 2024 2160p WEB-DL-GROUP", media_type=MediaType.MOVIE
        )
        self.assertEqual(await self.find("Dune.Part.Two.2024.1080p.BluRay.mkv"), 693134)
        self.assertIsNone(await self.find("Dune.Part.Two.1984.1080p.BluRay.mkv"))
        # A show's episode is never a film's grab.
        self.assertIsNone(await self.find("Dune.Part.Two.2024.S01E01.mkv"))


if __name__ == "__main__":
    unittest.main()
