"""What Windows says about the user (app/windows_user.py), with fakes for Windows' answers: the
Downloads folder where Windows has it, and qBittorrent's default save folder following it."""

from __future__ import annotations

import importlib.util
import sys
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from app import windows_user
from app.services import qbittorrent_setup
from app.windows_user import downloads_folder, pictures_folder


def failing() -> str | None:
    raise OSError("Windows said no")


class DownloadsFolderTests(unittest.TestCase):
    def test_where_windows_has_it(self) -> None:
        self.assertEqual(downloads_folder(lambda: r"D:\Alex\Downloads"), Path(r"D:\Alex\Downloads"))

    def test_the_profiles_downloads_when_windows_wont_say(self) -> None:
        for known in (lambda: None, lambda: "", failing):
            with self.subTest(known=known):
                self.assertEqual(downloads_folder(known), Path.home() / "Downloads")

    def test_qbittorrents_default_save_folder_follows_it(self) -> None:
        original = windows_user._known_downloads
        windows_user._known_downloads = lambda: r"E:\Downloads"
        self.addCleanup(setattr, windows_user, "_known_downloads", original)
        self.assertEqual(qbittorrent_setup.default_save_path(), Path(r"E:\Downloads"))
        self.assertEqual(qbittorrent_setup.save_path(None), r"E:\Downloads")
        # A save folder in qBittorrent's own settings still wins.
        text = "[BitTorrent]\nSession\\DefaultSavePath=F:/Torrents\n"
        self.assertEqual(qbittorrent_setup.save_path(text), r"F:\Torrents")


class PicturesFolderTests(unittest.TestCase):
    def test_where_windows_has_it(self) -> None:
        self.assertEqual(pictures_folder(lambda: r"D:\Alex\Pictures"), Path(r"D:\Alex\Pictures"))

    def test_the_profiles_pictures_when_windows_wont_say(self) -> None:
        for known in (lambda: None, lambda: "", failing):
            with self.subTest(known=known):
                self.assertEqual(pictures_folder(known), Path.home() / "Pictures")


@unittest.skipUnless(sys.platform == "win32", "Windows' own call")
class SharedFunctionTests(unittest.TestCase):
    def test_lookups_at_the_same_moment_dont_trip_over_each_other(self) -> None:
        # ctypes.windll.shell32 is one object for the whole program: each lookup set argtypes on
        # it with its own GUID type, so a second one at the same time (the settings overview asks
        # on a worker thread) made the first raise ArgumentError (2026-12-13).
        spec = importlib.util.spec_from_file_location("windows_user_copy", windows_user.__file__)
        assert spec is not None and spec.loader is not None
        copy = importlib.util.module_from_spec(spec)  # tests/__init__.py fakes the real one
        spec.loader.exec_module(copy)
        setattr(copy, "_DOWNLOADS_ID", (0, 0, 0, (0,) * 8))  # no such folder: reads nothing of this PC's
        self.addCleanup(sys.setswitchinterval, sys.getswitchinterval())
        sys.setswitchinterval(1e-6)  # hand the threads over as often as Python can
        with ThreadPoolExecutor(8) as pool:
            found = list(pool.map(lambda _: copy._known_downloads(), range(4000)))
        self.assertEqual(set(found), {None})
