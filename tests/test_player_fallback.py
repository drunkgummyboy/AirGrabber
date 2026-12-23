"""When Beam can't run, the video opens in VLC / Windows' own player (app/player_host/fallback.py): only a video file
of this PC by an absolute Windows path, VLC first, never a link, never a program. Nothing real is started."""

from __future__ import annotations

from collections.abc import Sequence
from unittest import TestCase

from app.player_host.fallback import find_vlc, open_elsewhere, open_in_vlc, openable

VIDEO = r"D:\Media\TV\The Ark (2023)\Season 02\The Ark - S02E02.mkv"
SHARE = r"\\nas\video\Movies\Dune.mp4"
VLC = r"C:\Program Files\VideoLAN\VLC\vlc.exe"
ENVIRON = {"ProgramFiles": r"C:\Program Files", "ProgramFiles(x86)": r"C:\Program Files (x86)"}


class OpenableTests(TestCase):
    def test_a_video_by_an_absolute_windows_path(self) -> None:
        self.assertTrue(openable(VIDEO))
        self.assertTrue(openable(SHARE))
        self.assertTrue(openable(VIDEO.upper()))  # MKV

    def test_nothing_else(self) -> None:
        for path in (
            "",
            "http://192.168.1.10:58762/p/token/video.mkv",  # a play link is never opened
            r"D:\Media\setup.exe",  # a program
            r"D:\Media\notes.txt",
            r"D:\Media\run.mkv.bat",
            "movie.mkv",  # relative
            "/volume1/video/movie.mkv",  # a NAS's POSIX path
            "D:movie.mkv",  # drive-relative
            "D:\\Media\\a\nb.mkv",
        ):
            self.assertFalse(openable(path), path)


class OpenElsewhereTests(TestCase):
    def setUp(self) -> None:
        self.started: list[list[str]] = []
        self.opened: list[str] = []

    def start(self, args: Sequence[str]) -> None:
        self.started.append(list(args))

    def go(self, path: str = VIDEO, *, vlc: bool = True, which: str | None = None, windows: bool = True) -> str:
        return open_elsewhere(
            path,
            environ=ENVIRON,
            is_file=lambda candidate: vlc and candidate == VLC,
            which=lambda _name: which,
            start=self.start,
            startfile=self.opened.append,
            windows=windows,
        )

    def test_vlc_first(self) -> None:
        self.assertEqual(self.go(), "vlc")
        self.assertEqual((self.started, self.opened), ([[VLC, VIDEO]], []))

    def test_vlc_on_the_path(self) -> None:
        self.assertEqual(self.go(vlc=False, which=r"C:\Tools\vlc.exe"), "vlc")
        self.assertEqual(self.started, [[r"C:\Tools\vlc.exe", VIDEO]])

    def test_else_windows_own_player(self) -> None:
        self.assertEqual(self.go(vlc=False), "windows")
        self.assertEqual((self.started, self.opened), ([], [VIDEO]))

    def test_a_share(self) -> None:
        self.assertEqual(self.go(SHARE, vlc=False), "windows")
        self.assertEqual(self.opened, [SHARE])

    def test_a_link_or_a_program_raises(self) -> None:
        for path in ("http://192.168.1.10:58762/p/token/video.mkv", r"D:\Media\setup.exe"):
            with self.assertRaises(OSError):
                self.go(path)
        self.assertEqual((self.started, self.opened), ([], []))

    def test_only_on_windows(self) -> None:
        with self.assertRaises(OSError):
            self.go(windows=False)
        self.assertEqual((self.started, self.opened), ([], []))

    def test_find_vlc_in_x86_too(self) -> None:
        x86 = r"C:\Program Files (x86)\VideoLAN\VLC\vlc.exe"
        self.assertEqual(find_vlc(ENVIRON, is_file=lambda path: path == x86, which=lambda _name: None), x86)
        self.assertIsNone(find_vlc({}, is_file=lambda _path: False, which=lambda _name: None))


class OpenInVlcTests(TestCase):
    def go(self, path: str = VIDEO, *, vlc: bool = True) -> list[list[str]]:
        started: list[list[str]] = []
        open_in_vlc(
            path,
            environ=ENVIRON,
            is_file=lambda candidate: vlc and candidate == VLC,
            which=lambda _name: None,
            start=lambda args: started.append(list(args)),
            windows=True,
        )
        return started

    def test_vlc_and_nothing_else(self) -> None:
        self.assertEqual(self.go(), [[VLC, VIDEO]])

    def test_no_vlc_raises_and_starts_nothing(self) -> None:
        with self.assertRaises(OSError):
            self.go(vlc=False)

    def test_a_link_or_a_program_raises(self) -> None:
        for path in ("http://192.168.1.10:58762/p/token/video.mkv", r"D:\Media\setup.exe"):
            with self.assertRaises(OSError):
                self.go(path)
