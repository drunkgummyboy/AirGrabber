"""The folder files' own sound and subtitle tracks, read in the background (app/services/phone/track_book.py,
docs/companion/2026-12-27-tv-people-and-cards-contract.md section 5): only for a file somebody asked about, one read at
a time, kept by size and time in this PC's own file, never waited for."""

from __future__ import annotations

import asyncio
import json
import logging
import tempfile
import unittest
from pathlib import Path
from typing import Any

from app.services.phone.play_tracks import tracks_from_probe
from app.services.phone.track_book import MOST_FILES, TRACKS_FILE, TrackBook


def streams(*items: tuple[str, str, dict[str, Any]]) -> dict[str, Any]:
    """ffprobe's JSON: (codec_type, language tag, disposition) per stream."""
    return {
        "streams": [
            {"codec_type": kind, "tags": {"language": language} if language else {}, "disposition": disposition}
            for kind, language, disposition in items
        ]
    }


FILM = streams(
    ("video", "", {}),
    ("audio", "eng", {"default": 1}),
    ("audio", "dut", {}),
    ("subtitle", "dut", {}),
    ("subtitle", "eng", {"forced": 1}),
    ("subtitle", "", {}),
)


class ParseTests(unittest.TestCase):
    def test_languages_and_marks_in_the_files_order(self) -> None:
        found = tracks_from_probe(FILM)
        assert found is not None
        self.assertEqual([(one.language, one.default) for one in found.audio], [("en", True), ("nl", False)])
        self.assertEqual(
            [(one.language, one.forced) for one in found.subtitles],
            [("nl", False), ("en", True), ("", False)],  # one that names no language is kept as "" (left out later)
        )
        self.assertIsNone(found.size)

    def test_a_subtitle_stream_marked_default_keeps_the_mark(self) -> None:
        found = tracks_from_probe(
            streams(("audio", "eng", {"default": 1}), ("subtitle", "dut", {"default": 1}), ("subtitle", "eng", {}))
        )
        assert found is not None
        self.assertEqual([(one.language, one.default) for one in found.subtitles], [("nl", True), ("en", False)])

    def test_something_that_is_not_ffprobes_answer(self) -> None:
        odd: list[object] = [None, [], "x", {"streams": "x"}, {}]
        for data in odd:
            self.assertIsNone(tracks_from_probe(data), data)
        found = tracks_from_probe({"streams": [{"codec_type": "video"}, "junk", 3]})
        assert found is not None
        self.assertEqual((found.audio, found.subtitles), ((), ()))  # a file with no sound: known, empty


class BookCase(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.file = self.root / "Film.mkv"
        self.reads: list[Path] = []
        self.answer: dict[str, Any] | None = FILM
        self.gate: asyncio.Event | None = None
        self.running = 0
        self.most = 0
        self.clock = 1000.0
        self.book = self.new_book()
        self.addAsyncCleanup(self.book.aclose)

    def new_book(self) -> TrackBook:
        return TrackBook(self.probe, path=self.root / TRACKS_FILE, clock=lambda: self.clock)

    async def probe(self, path: Path) -> dict[str, Any] | None:
        self.reads.append(path)
        self.running += 1
        self.most = max(self.most, self.running)
        try:
            if self.gate is not None:
                await self.gate.wait()
            return self.answer
        finally:
            self.running -= 1

    async def settle(self) -> None:
        await self.book.settle()


class BookTests(BookCase):
    async def test_unknown_until_read_and_asking_never_waits(self) -> None:
        self.gate = asyncio.Event()
        self.assertIsNone(self.book.known(self.file, 10, 5))
        self.book.ask(self.file, 10, 5)  # returns at once, the read is on its way
        self.assertIsNone(self.book.known(self.file, 10, 5))
        self.gate.set()
        await self.settle()
        found = self.book.known(self.file, 10, 5)
        assert found is not None
        self.assertEqual([one.language for one in found.audio], ["en", "nl"])
        self.assertEqual(found.size, 10)

    async def test_one_read_per_file_and_one_at_a_time(self) -> None:
        self.gate = asyncio.Event()
        other = self.root / "Other.mkv"
        for _ in range(3):
            self.book.ask(self.file, 10, 5)  # asked again while its read is on its way
        self.book.ask(other, 20, 6)
        await asyncio.sleep(0.02)
        self.gate.set()
        await self.settle()
        self.assertEqual(sorted(self.reads), sorted([self.file, other]))
        self.assertEqual(self.most, 1)

    async def test_a_known_file_is_not_read_again_a_changed_one_is(self) -> None:
        self.book.ask(self.file, 10, 5)
        await self.settle()
        self.book.ask(self.file, 10, 5)
        await self.settle()
        self.assertEqual(len(self.reads), 1)
        self.assertIsNone(self.book.known(self.file, 11, 5))  # another size: another file
        self.assertIsNone(self.book.known(self.file, 10, 6))  # another time
        self.book.ask(self.file, 11, 5)
        await self.settle()
        self.assertEqual(len(self.reads), 2)

    async def test_what_could_not_be_read_is_unknown_and_not_tried_again_at_once(self) -> None:
        self.answer = None  # a share asleep, no ffprobe, too slow
        self.book.ask(self.file, 10, 5)
        await self.settle()
        self.assertIsNone(self.book.known(self.file, 10, 5))
        self.book.ask(self.file, 10, 5)
        await self.settle()
        self.assertEqual(len(self.reads), 1)  # not hammered
        self.clock += 601
        self.answer = FILM
        self.book.ask(self.file, 10, 5)
        await self.settle()
        self.assertIsNotNone(self.book.known(self.file, 10, 5))

    async def test_a_probe_that_fails_is_unknown(self) -> None:
        async def broken(path: Path) -> dict[str, Any] | None:
            raise OSError("share gone")

        book = TrackBook(broken, path=None, clock=lambda: self.clock)
        book.ask(self.file, 10, 5)
        await book.settle()
        self.assertIsNone(book.known(self.file, 10, 5))
        await book.aclose()


class FileTests(BookCase):
    async def test_kept_across_a_restart_without_a_path_or_name(self) -> None:
        self.book.ask(self.file, 10, 5)
        await self.settle()
        await self.book.aclose()
        text = (self.root / TRACKS_FILE).read_text(encoding="utf-8")
        self.assertNotIn("Film", text)
        self.assertNotIn(str(self.root), text)
        again = self.new_book()
        self.addAsyncCleanup(again.aclose)
        found = again.known(self.file, 10, 5)
        assert found is not None
        self.assertEqual([one.language for one in found.audio], ["en", "nl"])
        self.assertEqual([(one.language, one.forced, one.default) for one in found.subtitles],
                         [("nl", False, False), ("en", True, False), ("", False, False)])

    async def test_a_default_marked_subtitle_survives_the_cache_file(self) -> None:
        self.answer = streams(("audio", "eng", {"default": 1}), ("subtitle", "dut", {"default": 1}))
        self.book.ask(self.file, 10, 5)
        await self.settle()
        await self.book.aclose()
        again = self.new_book()
        self.addAsyncCleanup(again.aclose)
        found = again.known(self.file, 10, 5)
        assert found is not None
        self.assertEqual([(one.language, one.default) for one in found.subtitles], [("nl", True)])

    async def test_a_damaged_or_foreign_file_is_ignored(self) -> None:
        for content in (b"not json", b"[]", b'{"version": 9, "files": {}}', b'{"version": 1, "files": {"a": [1]}}'):
            (self.root / TRACKS_FILE).write_bytes(content)
            book = self.new_book()
            self.assertIsNone(book.known(self.file, 10, 5))
            await book.aclose()

    async def test_only_the_newest_are_kept(self) -> None:
        for number in range(MOST_FILES + 5):
            self.book.ask(self.root / f"f{number}.mkv", 10, number)
            await self.settle()
        self.assertIsNone(self.book.known(self.root / "f0.mkv", 10, 0))
        self.assertIsNotNone(self.book.known(self.root / f"f{MOST_FILES + 4}.mkv", 10, MOST_FILES + 4))
        data = json.loads((self.root / TRACKS_FILE).read_text(encoding="utf-8"))
        self.assertLessEqual(len(data["files"]), MOST_FILES)

    async def test_the_log_says_counts_only(self) -> None:
        with self.assertLogs("app.services.phone.track_book", logging.INFO) as logs:
            self.book.ask(self.file, 10, 5)
            await self.settle()
        text = "\n".join(logs.output)
        self.assertNotIn("Film", text)
        self.assertNotIn(str(self.root), text)


if __name__ == "__main__":
    unittest.main()
