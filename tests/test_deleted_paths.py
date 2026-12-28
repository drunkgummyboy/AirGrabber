"""Where a Deleted folder lies, as text (app/services/deleted_paths.py): the twin of MediaForge's `deleted_folder` /
`is_aside_path` for the readers of the library that never import Forge. Pure: no disk."""

from __future__ import annotations

import unittest

from app.services.deleted_paths import deleted_folder, is_aside


class DeletedFolderTests(unittest.TestCase):
    def test_beside_a_library_folder(self) -> None:
        self.assertEqual(deleted_folder("\\\\nas\\Multimedia\\Series"), "\\\\nas\\Multimedia\\Deleted")
        self.assertEqual(deleted_folder("D:\\Media\\Movies\\"), "D:\\Media\\Deleted")
        self.assertEqual(deleted_folder("/data/series"), "/data/Deleted")

    def test_at_the_top_of_a_drive_or_share_root(self) -> None:
        self.assertEqual(deleted_folder("M:\\"), "M:\\Deleted")
        self.assertEqual(deleted_folder("\\\\NAS\\Movies"), "\\\\NAS\\Movies\\Deleted")
        self.assertEqual(deleted_folder("\\\\NAS\\Movies\\"), "\\\\NAS\\Movies\\Deleted")
        self.assertEqual(deleted_folder("/"), "/Deleted")


class IsAsideTests(unittest.TestCase):
    LIBRARY = "\\\\nas\\Multimedia\\Series"

    def test_what_lies_in_it_is_aside_and_the_library_is_not(self) -> None:
        self.assertTrue(is_aside("\\\\nas\\Multimedia\\Deleted\\Series\\Show\\a.mkv", [self.LIBRARY]))
        self.assertTrue(is_aside("\\\\NAS\\multimedia\\deleted\\Series\\Show\\a.mkv", [self.LIBRARY]))  # Windows: no case
        self.assertFalse(is_aside("\\\\nas\\Multimedia\\Series\\Show\\a.mkv", [self.LIBRARY]))
        self.assertFalse(is_aside("\\\\nas\\Multimedia\\Deleted2\\a.mkv", [self.LIBRARY]))  # whole names only

    def test_a_root_librarys_own_is_inside_it(self) -> None:
        self.assertTrue(is_aside("M:\\Deleted\\Movies\\a.mkv", ["M:\\"]))
        self.assertFalse(is_aside("M:\\Movies\\a.mkv", ["M:\\"]))

    def test_a_posix_path_is_compared_by_case(self) -> None:
        self.assertTrue(is_aside("/data/Deleted/series/a.mkv", ["/data/series"]))
        self.assertFalse(is_aside("/data/deleted/series/a.mkv", ["/data/series"]))

    def test_no_library_or_an_empty_one_makes_nothing_aside(self) -> None:
        self.assertFalse(is_aside("\\\\nas\\Multimedia\\Deleted\\a.mkv", []))
        self.assertFalse(is_aside("\\\\nas\\Multimedia\\Deleted\\a.mkv", ["", "  "]))


if __name__ == "__main__":
    unittest.main()
