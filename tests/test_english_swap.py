"""A replacement for a video that starts in another language (app/services/english_swap.py; owner's
OK 2026-12-21): the new copy takes the old one's place by itself, only when the person asked for it
from that card and the new file's own sound doesn't start in another language."""

from __future__ import annotations

import unittest
from datetime import UTC, datetime
from pathlib import Path

from app.services.audio_flags import AudioFlags
from app.services.english_swap import EnglishSwap

NOW = datetime(2026, 12, 21, 12, 0, tzinfo=UTC)
OLD = Path("Library") / "Series" / "Secret Show" / "Secret Show - S01E01.mkv"
NEW = Path("Downloads") / "Secret.Show.S01E01.1080p" / "Secret.Show.S01E01.1080p.mkv"


class Sound:
    """The file check's `sound`, as a fake: what each download's sound starts with."""

    def __init__(self, answer: tuple[str | None, bool] | None) -> None:
        self.answer = answer
        self.asked: list[Path] = []

    async def __call__(self, video: Path) -> tuple[str | None, bool] | None:
        self.asked.append(video)
        return self.answer


class EnglishSwapTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self.flags = AudioFlags(None, now=lambda: NOW)
        self.flags.heard(OLD, "it", True)
        self.key = self.flags.key(OLD)

    def swap(self, answer: tuple[str | None, bool] | None) -> tuple[EnglishSwap, Sound]:
        sound = Sound(answer)
        return EnglishSwap(self.flags, sound), sound

    async def test_a_replacement_asked_for_from_the_card_goes_ahead_when_the_new_file_is_fine(
        self,
    ) -> None:
        swap, sound = self.swap((None, True))
        self.flags.ask_swap([self.key])
        self.assertTrue(await swap.wanted(NEW, [OLD]))
        self.assertEqual(sound.asked, [NEW])

    async def test_without_the_ask_nothing_is_replaced_and_nothing_is_read(self) -> None:
        swap, sound = self.swap((None, True))  # a flag alone is not the person's wish
        self.assertFalse(await swap.wanted(NEW, [OLD]))
        self.assertEqual(sound.asked, [])

    async def test_a_copy_that_is_not_flagged_is_never_replaced(self) -> None:
        swap, sound = self.swap((None, True))
        other = OLD.with_name("Secret Show - S01E02.mkv")
        self.flags.ask_swap([self.key])
        self.assertFalse(await swap.wanted(NEW, [other]))
        self.assertEqual(sound.asked, [])

    async def test_a_new_file_that_starts_in_another_language_replaces_nothing(self) -> None:
        swap, _ = self.swap(("cs", False))
        self.flags.ask_swap([self.key])
        with self.assertLogs("app.services.english_swap", "INFO") as logged:
            self.assertFalse(await swap.wanted(NEW, [OLD]))
        self.assertFalse(self.flags.swap_asked(self.key))  # asked once; the card stays flagged
        self.assertIsNotNone(self.flags.of(self.key))
        text = " ".join(logged.output)
        self.assertNotIn("Secret", text)
        self.assertNotIn("cs", text.split(":", 2)[-1].split())  # no language names in the log

    async def test_a_new_file_that_cant_be_read_replaces_nothing(self) -> None:
        swap, _ = self.swap(None)
        self.flags.ask_swap([self.key])
        self.assertFalse(await swap.wanted(NEW, [OLD]))
        self.assertFalse(self.flags.swap_asked(self.key))

    async def test_a_replaced_copy_is_no_longer_flagged(self) -> None:
        swap, _ = self.swap((None, True))
        self.flags.ask_swap([self.key])
        swap.replaced([OLD])
        self.assertIsNone(self.flags.of(self.key))

    async def test_the_log_never_names_a_path(self) -> None:
        swap, _ = self.swap((None, True))
        self.flags.ask_swap([self.key])
        with self.assertLogs("app.services.english_swap", "INFO") as logged:
            await swap.wanted(NEW, [OLD])
            swap.replaced([OLD])
        for line in logged.output:
            self.assertNotIn("Secret", line)
            self.assertNotIn("mkv", line)


if __name__ == "__main__":
    unittest.main()
