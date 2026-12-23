"""Which seasons a season pack's release name says it holds (app/pack_seasons.py)."""

from __future__ import annotations

import unittest

from app.pack_seasons import covers, seasons_of


class SeasonsOfTests(unittest.TestCase):
    def test_a_range_holds_every_season_in_it(self) -> None:
        for title, season, seasons in (
            ("Tulsa King S01-S03_1080p", 1, (1, 2, 3)),
            ("Show S1-S4 x265", 2, (1, 2, 3, 4)),
            ("Show.S01-03.720p", 1, (1, 2, 3)),
            ("Show S01 - S02 WEB", 2, (1, 2)),
            ("Show.Seasons.1-4.1080p", 2, (1, 2, 3, 4)),
            ("Show Season 1 to 3", 1, (1, 2, 3)),
        ):
            with self.subTest(title=title):
                self.assertEqual(seasons_of(title, season), seasons)

    def test_anything_else_is_the_recorded_season_alone(self) -> None:
        for title, season in (
            ("Tulsa.King.S02.COMPLETE.1080p.AMZN.WEB-DL", 2),
            ("Show S01E01-E05 720p", 1),  # episodes, not seasons
            ("Show S01E02-S01E04", 1),
            ("Show S01-S03", 5),  # a range without the recorded season
            ("Show S03-S01", 1),  # backwards
            ("Show S01-S99", 1),  # too wide to be real
            ("Show x264-S05 foo", 5),
            ("", 1),
        ):
            with self.subTest(title=title):
                self.assertEqual(seasons_of(title, season), (season,))

    def test_sql_twin(self) -> None:
        self.assertEqual(covers("Show S01-S03", 1, 3), 1)
        self.assertEqual(covers("Show S01-S03", 1, 4), 0)
        self.assertEqual(covers("Show S01-S03", None, 2), 0)
        self.assertEqual(covers(None, 1, 2), 0)


if __name__ == "__main__":
    unittest.main()
