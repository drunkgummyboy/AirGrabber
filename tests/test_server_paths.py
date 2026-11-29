"""The move to a server's path map (app/services/server_paths.py): pure."""

from __future__ import annotations

import unittest

from app.services.server_paths import PathPair, clean_pairs, to_server

NAS = PathPair(r"\\Owner-NAS\video\series", "/media/series/")
FILMS = PathPair(r"D:\Media\Films", "/media/films")


class ToServerTests(unittest.TestCase):
    def test_a_path_below_a_pair(self) -> None:
        pairs = clean_pairs([NAS, FILMS])
        self.assertEqual(
            to_server(r"\\owner-nas\VIDEO\Series\The Ark (2023)\Season 01\e1.mkv", pairs),
            "/media/series/The Ark (2023)/Season 01/e1.mkv",
        )
        self.assertEqual(to_server("d:/media/films/Dune (2021)", pairs), "/media/films/Dune (2021)")
        self.assertEqual(to_server("D:\\Media\\Films\\", pairs), "/media/films")  # the folder itself

    def test_whole_names_only_and_unknown_folders(self) -> None:
        pairs = clean_pairs([NAS, FILMS])
        self.assertIsNone(to_server(r"\\Owner-NAS\video\series2\x.mkv", pairs))
        self.assertIsNone(to_server(r"E:\Media\Films\x.mkv", pairs))  # another drive
        for not_one in ("", "Films", "D:Films", "/media/films/x.mkv", r"\\NAS"):
            with self.subTest(path=not_one):
                self.assertIsNone(to_server(not_one, pairs))

    def test_the_longest_pair_wins(self) -> None:
        pairs = clean_pairs([PathPair(r"\\nas\video", "/video"), PathPair(r"\\nas\video\kids", "/kids")])
        self.assertEqual(to_server(r"\\nas\video\kids\Bluey\e1.mkv", pairs), "/kids/Bluey/e1.mkv")
        self.assertEqual(to_server(r"\\nas\video\series\x.mkv", pairs), "/video/series/x.mkv")

    def test_unusable_pairs_are_left_out(self) -> None:
        pairs = clean_pairs(
            [
                PathPair("Films", "/media/films"),  # not a full Windows path
                PathPair(r"D:\Films", "media/films"),  # not an absolute server path
                PathPair(r"D:\Media\Films", "/a"),
                PathPair(r"d:/media/films/", "/b"),  # the same folder again: the first one wins
            ]
        )
        self.assertEqual(pairs, (PathPair(r"D:\Media\Films", "/a"),))


if __name__ == "__main__":
    unittest.main()
