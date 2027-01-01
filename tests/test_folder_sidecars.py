"""A folder library video's subtitle files (app/services/folder_library/sidecars.py): which of its
folder's files belong to it, and an SRT as WebVTT. Pure: names and texts only, no disk."""

from __future__ import annotations

import asyncio
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from app.forge.core import subtitles as forge_subtitles
from app.forge.core.subtitles import SUBTITLE_EXTENSIONS
from app.services.folder_library import sidecars as sidecars_module
from app.services.folder_library.sidecars import Sidecar, judged, sidecars, srt_to_vtt
from tests.forge.core.test_subtitle_shape import ass, srt

VIDEO = Path("/nas/films/Film (2020)/Film.mkv")  # only its name counts here


class SidecarTests(unittest.TestCase):
    def test_sidecars_next_to_a_video(self) -> None:
        names = [
            "Film.nl.srt",
            "Film 2.nl.srt",  # another video's
            "Film.en.forced.srt",
            "Film.nl.txt",  # not a subtitle
            "Film.mkv",
            "Film.srt",
            "Film.eng.ass",
        ]
        found = sidecars(VIDEO, names)
        self.assertEqual(
            [(one.language, one.forced, one.format) for one in found],
            [
                ("nl", False, "srt"),
                ("en", True, "srt"),
                (None, False, "srt"),
                ("eng", False, "ass"),
            ],
        )
        self.assertEqual(found[0], Sidecar(VIDEO.with_name("Film.nl.srt"), "nl", False, "srt"))
        self.assertTrue({".srt", ".ass"} <= SUBTITLE_EXTENSIONS)  # MediaForge's

    def test_any_case_and_the_other_formats(self) -> None:
        found = sidecars(VIDEO, ["film.NL.SRT", "Film.Forced.vtt", "Film.ssa", "Film.nl.sub"])
        self.assertEqual(
            [(one.path.name, one.language, one.forced, one.format) for one in found],
            [
                ("film.NL.SRT", "nl", False, "srt"),
                ("Film.Forced.vtt", None, True, "vtt"),
                ("Film.ssa", None, False, "ssa"),
                # A .sub (VobSub, MicroDVD) is none of the contract's formats: left out.
            ],
        )

    def test_a_word_that_isnt_a_language_says_none(self) -> None:
        [found] = sidecars(VIDEO, ["Film.Directors Cut.srt"])
        self.assertIsNone(found.language)
        [found] = sidecars(VIDEO, ["Film.pt-BR.srt"])
        self.assertEqual(found.language, "pt-br")


class OtherSubtitlesTests(unittest.TestCase):
    """"Film.en.2.srt" is English too (Find other subtitles); the newest of a language is its first."""

    def test_a_numbered_file_is_its_language_and_the_newest_comes_first(self) -> None:
        names = ["Film.en.srt", "Film.nl.srt", "Film.en.2.srt", "Film.en.3.srt", "Film.srt", "Film.nl.2.srt"]
        found = sidecars(VIDEO, names)
        self.assertEqual(
            [(one.path.name, one.language) for one in found],
            [  # each language's files keep the places they had, the newest of them first
                ("Film.en.3.srt", "en"),
                ("Film.nl.2.srt", "nl"),
                ("Film.en.2.srt", "en"),
                ("Film.en.srt", "en"),
                ("Film.srt", None),
                ("Film.nl.srt", "nl"),
            ],
        )

    def test_a_forced_numbered_one_and_a_number_that_is_not_ours(self) -> None:
        found = sidecars(VIDEO, ["Film.en.forced.2.srt", "Film.en.12.srt", "Film.2.srt"])
        self.assertEqual(
            [(one.path.name, one.language, one.forced) for one in found],
            [("Film.en.forced.2.srt", "en", True), ("Film.en.12.srt", "en", False), ("Film.2.srt", None, False)],
        )

    def test_without_numbers_the_folders_order_stays(self) -> None:
        names = ["Film.nl.srt", "Film.en.forced.srt", "Film.srt", "Film.eng.ass", "Film.en.srt"]
        self.assertEqual(
            [one.path.name for one in sidecars(VIDEO, names)],
            names,
        )


class JudgedTests(unittest.IsolatedAsyncioTestCase):
    """A subtitle with only the foreign lines is `forced` by what is in it, not only by its name."""

    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        self.video = self.tmp / "Film.mkv"
        self.book = forge_subtitles.ShapeBook()
        patcher = mock.patch.object(forge_subtitles, "SHAPES", self.book)
        patcher.start()
        self.addCleanup(patcher.stop)

    def write(self, name: str, content: str | bytes) -> None:
        (self.tmp / name).write_bytes(content.encode() if isinstance(content, str) else content)

    async def forced(self, names: list[str]) -> dict[str, bool]:
        return {one.path.name: one.forced for one in await judged(sidecars(self.video, names))}

    async def test_the_measured_case(self) -> None:
        self.write("Film.en.srt", srt(93, 81, begins=31 * 60))
        self.write("Film.nl.srt", srt(1100, 115))
        self.assertEqual(await self.forced(["Film.en.srt", "Film.nl.srt"]), {"Film.en.srt": True, "Film.nl.srt": False})

    async def test_what_is_there_is_not_changed_for_a_normal_subtitle_or_a_forced_name(self) -> None:
        self.write("Film.en.srt", srt(900, 110))
        self.write("Film.nl.forced.srt", srt(900, 110))
        self.assertEqual(
            await self.forced(["Film.en.srt", "Film.nl.forced.srt"]),
            {"Film.en.srt": False, "Film.nl.forced.srt": True},
        )

    async def test_an_ass_file_and_a_utf16_one(self) -> None:
        self.write("Film.en.ass", ass(60, 80))
        self.write("Film.nl.srt", srt(300, 80).encode("utf-16"))
        self.assertEqual(
            await self.forced(["Film.en.ass", "Film.nl.srt"]), {"Film.en.ass": True, "Film.nl.srt": False}
        )

    async def test_a_file_that_is_gone_or_cant_be_read_is_full(self) -> None:
        self.assertEqual(await self.forced(["Film.en.srt"]), {"Film.en.srt": False})
        self.write("Film.en.srt", srt(93, 81))
        with mock.patch.object(forge_subtitles, "_read_head", side_effect=OSError("share")):
            self.assertEqual(await self.forced(["Film.en.srt"]), {"Film.en.srt": False})

    async def test_a_share_that_doesnt_answer_leaves_the_list_as_the_names_say(self) -> None:
        self.write("Film.en.srt", srt(93, 81))
        found = sidecars(self.video, ["Film.en.srt", "Film.nl.forced.srt"])

        def hang(paths: object) -> set[Path]:
            time.sleep(0.5)
            return set()

        started = asyncio.get_running_loop().time()
        with mock.patch.object(self.book, "foreign_among", hang):
            answer = await judged(found, timeout=0.05)
        self.assertLess(asyncio.get_running_loop().time() - started, 0.4)
        self.assertEqual(answer, found)

    async def test_the_order_and_the_other_fields_stay(self) -> None:
        self.write("Film.en.srt", srt(93, 81))
        self.write("Film.en.2.srt", srt(1000, 110))
        found = await judged(sidecars(self.video, ["Film.en.srt", "Film.en.2.srt"]))
        self.assertEqual([(one.path.name, one.language, one.forced, one.format) for one in found],
                         [("Film.en.2.srt", "en", False, "srt"), ("Film.en.srt", "en", True, "srt")])


class VttTests(unittest.TestCase):
    def test_srt_to_vtt(self) -> None:
        srt = (
            "\ufeff1\r\n"
            "00:00:01,500 --> 00:00:03,000\r\n"
            "Hello there.\r\n"
            "\r\n"
            "2\r\n"
            "0:01:02,250 --> 0:01:04,000 X1:10 X2:20 Y1:30 Y2:40\r\n"
            "Two\r\n"
            "lines.\r\n"
        )
        self.assertEqual(
            srt_to_vtt(srt),
            "WEBVTT\n"
            "\n"
            "1\n"
            "00:00:01.500 --> 00:00:03.000\n"
            "Hello there.\n"
            "\n"
            "2\n"
            "00:01:02.250 --> 00:01:04.000\n"
            "Two\n"
            "lines.\n",
        )

    def test_an_empty_srt_is_an_empty_vtt(self) -> None:
        self.assertEqual(srt_to_vtt(""), "WEBVTT\n")

    def test_the_source_holds_no_invisible_byte_order_mark(self) -> None:
        # Written as "\ufeff": an invisible character in the source is easily lost in an edit.
        source = Path(sidecars_module.__file__).read_text(encoding="utf-8")
        self.assertNotIn("\ufeff", source)
        self.assertEqual(srt_to_vtt("\ufeff"), "WEBVTT\n")


if __name__ == "__main__":
    unittest.main()
