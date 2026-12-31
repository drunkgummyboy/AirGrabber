"""Knowing a subtitle that only has the foreign lines by what is in the file
(app/forge/core/subtitles.py: `shape_of`, `ShapeBook`, `has_subtitle(foreign=)`; contract
docs/companion/2026-12-29-other-subtitles-contract.md, part 1): the measured case is 93 lines in
81 minutes beside one of 1100; a quiet film, a short episode, an .ass file, UTF-16, a file that
can't be read and a big one are all "full" unless the numbers say otherwise. Temporary folders
only: nothing reads this PC's files."""

from __future__ import annotations

import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from app.forge.core import subtitles as module
from app.forge.core.subtitles import (
    BIG_FILE,
    Shape,
    ShapeBook,
    has_subtitle,
    shape_of,
    subtitle_serial,
)


def stamp(seconds: float) -> str:
    whole, milli = divmod(round(seconds * 1000), 1000)
    hours, rest = divmod(whole, 3600)
    minutes, secs = divmod(rest, 60)
    return f"{hours:02d}:{minutes:02d}:{secs:02d},{milli:03d}"


def srt(lines: int, minutes: float, *, begins: float = 60.0) -> str:
    """`lines` cues spread over `minutes`, the first at `begins` seconds."""
    step = minutes * 60 / lines
    blocks = []
    for number in range(lines):
        start = begins + number * step
        blocks.append(f"{number + 1}\n{stamp(start)} --> {stamp(start + min(2.0, step * 0.8))}\nLine {number}\n")
    return "\n".join(blocks)


def ass(lines: int, minutes: float) -> str:
    step = minutes * 60 / lines
    head = "[Script Info]\nTitle: x\n\n[Events]\nFormat: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n"
    rows = []
    for number in range(lines):
        start = 60 + number * step
        end = start + 2

        def clock(value: float) -> str:
            hours, rest = divmod(int(value), 3600)
            minutes_, secs = divmod(rest, 60)
            return f"{hours}:{minutes_:02d}:{secs:02d}.00"

        rows.append(f"Dialogue: 0,{clock(start)},{clock(end)},Default,,0,0,0,,Line {number}")
    return head + "\n".join(rows) + "\n"


class ShapeTests(unittest.TestCase):
    def test_an_srt_counts_its_cues_and_what_time_it_covers(self) -> None:
        shape = shape_of(srt(93, 81, begins=31 * 60).encode())
        assert shape is not None
        self.assertEqual(shape.lines, 93)
        self.assertAlmostEqual(shape.seconds / 60, 81, delta=1.5)

    def test_ass_and_vtt_too(self) -> None:
        shape = shape_of(ass(120, 60).encode())
        assert shape is not None
        self.assertEqual(shape.lines, 120)
        vtt = "WEBVTT\n\n" + srt(50, 30).replace(",", ".")
        found = shape_of(vtt.encode())
        assert found is not None
        self.assertEqual(found.lines, 50)
        self.assertEqual(shape_of(b"WEBVTT\n\n00:05.000 --> 00:07.000\nHi\n"), Shape(1, 2.0))

    def test_utf16_with_a_bom_and_old_western_text(self) -> None:
        text = srt(80, 90)
        for data in (text.encode("utf-16"), ("é" + text).encode("cp1252"), b"\xef\xbb\xbf" + text.encode()):
            shape = shape_of(data)
            assert shape is not None
            self.assertEqual(shape.lines, 80)

    def test_a_file_made_to_keep_it_busy_is_read_at_once(self) -> None:
        began = time.perf_counter()
        for text in ("\n" * 400_000, "Dialogue:" * 40_000, "Dialogue:\n" * 40_000, "Dialogue: 0," + " " * 400_000):
            self.assertIsNone(module.shape_of(text.encode()))
        self.assertLess(time.perf_counter() - began, 10)  # it was minutes; now well under a second

    def test_a_text_without_any_cue_has_no_shape(self) -> None:
        for data in (b"", b"subtitle 2", b"\x00\x01\x02" * 50, "just words".encode("utf-16")):
            self.assertIsNone(shape_of(data))

    def test_what_a_name_says_about_its_number(self) -> None:
        self.assertEqual(subtitle_serial("Film.en.srt"), 1)
        self.assertEqual(subtitle_serial("Film.en.2.srt"), 2)
        self.assertEqual(subtitle_serial("Film.EN.forced.3.SRT"), 3)
        self.assertEqual(subtitle_serial("Film.2.srt"), 1)  # a 2 right after the stem is not a number of ours
        self.assertEqual(subtitle_serial("Film.en.12.srt"), 1)


class Folder(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        self.video = self.tmp / "Film.mkv"
        self.book = ShapeBook()

    def write(self, name: str, content: str | bytes) -> Path:
        path = self.tmp / name
        path.write_bytes(content.encode() if isinstance(content, str) else content)
        return path

    def foreign(self, *names: str) -> set[str]:
        return {path.name for path in self.book.foreign_among([self.tmp / name for name in names])}


class ForeignLinesTests(Folder):
    def test_the_measured_case_beside_its_full_twin(self) -> None:
        self.write("Film.en.srt", srt(93, 81, begins=31 * 60))
        self.write("Film.nl.srt", srt(1100, 115))
        self.assertEqual(self.foreign("Film.en.srt", "Film.nl.srt"), {"Film.en.srt"})

    def test_the_measured_case_alone_by_how_few_lines_an_hour(self) -> None:
        self.write("Film.en.srt", srt(93, 81, begins=31 * 60))
        self.assertEqual(self.foreign("Film.en.srt"), {"Film.en.srt"})

    def test_a_normal_subtitle_is_full(self) -> None:
        self.write("Film.en.srt", srt(900, 110))
        self.write("Film.nl.srt", srt(1000, 110))
        self.assertEqual(self.foreign("Film.en.srt", "Film.nl.srt"), set())

    def test_a_quiet_film_beside_a_subtitle_that_is_as_quiet_is_full(self) -> None:
        """A film with few lines in every language: the twin says it is the film that is quiet."""
        self.write("Film.en.srt", srt(150, 100))  # 90 an hour: alone it would look foreign-only
        self.write("Film.nl.srt", srt(170, 100))
        self.assertEqual(self.foreign("Film.en.srt", "Film.nl.srt"), set())
        self.assertEqual(self.foreign("Film.en.srt"), {"Film.en.srt"})  # alone, the numbers decide

    def test_a_quiet_film_a_bit_over_the_limit_is_full(self) -> None:
        self.write("Film.en.srt", srt(190, 70))  # 163 an hour
        self.assertEqual(self.foreign("Film.en.srt"), set())
        self.write("Film.en.2.srt", srt(120, 70))  # under 200 lines, but 103 an hour
        self.assertEqual(self.foreign("Film.en.2.srt"), set())

    def test_a_short_episode_is_full(self) -> None:
        self.write("Film.en.srt", srt(190, 24))  # 475 an hour
        self.assertEqual(self.foreign("Film.en.srt"), set())

    def test_a_very_short_quiet_piece_is_full(self) -> None:
        """6 lines in 5 minutes is 72 an hour but says nothing: too little time to judge."""
        self.write("Film.en.srt", srt(6, 5))
        self.assertEqual(self.foreign("Film.en.srt"), set())

    def test_a_quarter_of_the_twin_says_it_even_in_a_short_episode(self) -> None:
        self.write("Film.en.srt", srt(60, 24))
        self.write("Film.nl.srt", srt(300, 24))
        self.assertEqual(self.foreign("Film.en.srt", "Film.nl.srt"), {"Film.en.srt"})

    def test_exactly_a_quarter_is_full(self) -> None:
        self.write("Film.en.srt", srt(75, 24))
        self.write("Film.nl.srt", srt(300, 24))
        self.assertEqual(self.foreign("Film.en.srt", "Film.nl.srt"), set())

    def test_the_numbered_ones_are_judged_each_by_the_others_beside_them(self) -> None:
        self.write("Film.en.srt", srt(93, 81))
        self.write("Film.en.2.srt", srt(1000, 110))
        self.assertEqual(self.foreign("Film.en.srt", "Film.en.2.srt"), {"Film.en.srt"})

    def test_a_forced_name_is_never_judged_and_never_a_twin(self) -> None:
        self.write("Film.en.forced.srt", srt(900, 110))
        self.write("Film.en.srt", srt(93, 81))
        self.write("Film.nl.forced.srt", srt(2000, 110))
        self.assertEqual(
            self.foreign("Film.en.forced.srt", "Film.en.srt", "Film.nl.forced.srt"), {"Film.en.srt"}
        )

    def test_ass_and_utf16_are_judged_like_srt(self) -> None:
        self.write("Film.en.ass", ass(60, 80))
        self.write("Film.nl.srt", srt(1100, 115).encode("utf-16"))
        self.assertEqual(self.foreign("Film.en.ass", "Film.nl.srt"), {"Film.en.ass"})


class CheapReadingTests(Folder):
    def test_a_big_file_is_full_without_being_read(self) -> None:
        big = self.write("Film.en.srt", b"x" * (BIG_FILE + 1))
        with mock.patch.object(module, "_read_head", side_effect=AssertionError("read")) as read:
            self.assertEqual(self.book.foreign_among([big]), set())
        read.assert_not_called()

    def test_a_big_twin_counts_by_its_size_without_being_read(self) -> None:
        self.write("Film.en.srt", srt(40, 80))
        twin = self.write("Film.nl.srt", srt(1500, 115))
        self.assertGreater(twin.stat().st_size, BIG_FILE)
        english = self.tmp / "Film.en.srt"
        real = module._read_head
        seen: list[str] = []

        def spy(path: Path) -> bytes:
            seen.append(path.name)
            return real(path)

        with mock.patch.object(module, "_read_head", spy):
            self.assertEqual(self.book.foreign_among([english, twin]), {english})
        self.assertEqual(seen, ["Film.en.srt"])

    def test_what_was_read_is_remembered_by_path_size_and_time(self) -> None:
        path = self.write("Film.en.srt", srt(93, 81))
        real = module._read_head
        calls: list[Path] = []

        def spy(target: Path) -> bytes:
            calls.append(target)
            return real(target)

        with mock.patch.object(module, "_read_head", spy):
            self.assertEqual(self.book.foreign_among([path]), {path})
            self.assertEqual(self.book.foreign_among([path]), {path})
            self.assertEqual(len(calls), 1)
            path.write_bytes(srt(900, 110).encode())  # another size: read again
            self.assertEqual(self.book.foreign_among([path]), set())
            self.assertEqual(len(calls), 2)
            stat = path.stat()
            os.utime(path, ns=(stat.st_atime_ns, stat.st_mtime_ns + 5_000_000_000))  # another time
            self.book.foreign_among([path])
            self.assertEqual(len(calls), 3)

    def test_a_file_that_cant_be_read_counts_as_full(self) -> None:
        path = self.write("Film.en.srt", srt(93, 81))
        with mock.patch.object(module, "_read_head", side_effect=OSError("share")):
            self.assertEqual(self.book.foreign_among([path]), set())
        self.assertEqual(self.book.foreign_among([path]), {path})  # not remembered as unreadable

    def test_a_file_that_is_gone_counts_as_full(self) -> None:
        self.assertEqual(self.book.foreign_among([self.tmp / "Film.en.srt"]), set())

    def test_a_cue_less_file_counts_as_full(self) -> None:
        path = self.write("Film.en.srt", "nothing to see")
        self.assertEqual(self.book.foreign_among([path]), set())


class HasSubtitleTests(unittest.TestCase):
    VIDEO = Path("D:/Films/Film.mkv")

    def test_a_numbered_file_is_that_language(self) -> None:
        self.assertTrue(has_subtitle(self.VIDEO, "en", ["Film.en.2.srt"]))
        self.assertTrue(has_subtitle(self.VIDEO, "en", ["Film.en.2.srt"], full=True))
        self.assertFalse(has_subtitle(self.VIDEO, "nl", ["Film.en.2.srt"]))
        self.assertTrue(has_subtitle(self.VIDEO, "pt-BR", ["Film.pt-BR.3.srt"]))

    def test_a_file_known_to_have_only_foreign_lines_is_not_a_full_one(self) -> None:
        names = ["Film.en.srt", "Film.nl.srt"]
        self.assertTrue(has_subtitle(self.VIDEO, "en", names, full=True))
        self.assertFalse(has_subtitle(self.VIDEO, "en", names, full=True, foreign={"Film.en.srt"}))
        self.assertTrue(has_subtitle(self.VIDEO, "en", names, foreign={"Film.en.srt"}))  # a rename's own check
        self.assertTrue(
            has_subtitle(self.VIDEO, "en", [*names, "Film.en.2.srt"], full=True, foreign={"Film.en.srt"})
        )

    def test_the_names_compare_without_case(self) -> None:
        self.assertFalse(has_subtitle(self.VIDEO, "en", ["FILM.EN.SRT"], full=True, foreign={"film.en.srt"}))


if __name__ == "__main__":
    unittest.main()
