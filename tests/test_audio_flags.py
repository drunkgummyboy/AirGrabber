"""Videos found to start in another language (app/services/audio_flags.py): kept for a while in a
small file of this PC's, by a hash of the video's path, never the path itself."""

from __future__ import annotations

import json
import tempfile
import unittest
from datetime import UTC, datetime, timedelta
from pathlib import Path

from app.services.audio_flags import KEPT_DAYS, SWAP_HOURS, AudioFlags

NOW = datetime(2026, 12, 21, 12, 0, tzinfo=UTC)


class AudioFlagsTests(unittest.TestCase):
    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.file = Path(folder.name) / "audio-flags.json"
        self.now = NOW
        self.video = Path(folder.name) / "Secret Show" / "Secret Show S01E01.mkv"

    def flags(self) -> AudioFlags:
        return AudioFlags(self.file, now=lambda: self.now)

    def test_a_video_that_starts_in_another_language_is_remembered(self) -> None:
        flags = self.flags()
        self.assertIsNone(flags.of(flags.key(self.video)))
        flags.heard(self.video, "it", True)
        kept = flags.of(flags.key(self.video))
        assert kept is not None
        self.assertEqual((kept.language, kept.english), ("it", True))
        again = self.flags().of(flags.key(self.video))  # across a restart
        self.assertEqual(again, kept)

    def test_the_file_holds_no_path_or_name(self) -> None:
        self.flags().heard(self.video, "cs", False)
        text = self.file.read_text(encoding="utf-8")
        self.assertNotIn("Secret", text)
        self.assertNotIn("mkv", text)

    def test_a_video_read_fine_later_is_forgotten(self) -> None:
        flags = self.flags()
        flags.heard(self.video, "it", True)
        flags.heard(self.video, None, False)
        self.assertIsNone(flags.of(flags.key(self.video)))

    def test_forget_and_an_unknown_key(self) -> None:
        flags = self.flags()
        flags.heard(self.video, "it", True)
        self.assertTrue(flags.forget(flags.key(self.video)))
        self.assertFalse(flags.forget(flags.key(self.video)))
        self.assertFalse(flags.forget("nothing"))

    def test_old_ones_are_let_go(self) -> None:
        flags = self.flags()
        flags.heard(self.video, "it", True)
        self.now = NOW + timedelta(days=KEPT_DAYS + 1)
        self.assertIsNone(self.flags().of(flags.key(self.video)))

    def test_a_damaged_file_is_nothing_known(self) -> None:
        self.file.write_text("{not json", encoding="utf-8")
        flags = self.flags()
        self.assertIsNone(flags.of("x"))
        flags.heard(self.video, "it", True)
        self.assertEqual(len(json.loads(self.file.read_text(encoding="utf-8"))), 1)

    def test_listeners_hear_changes_only(self) -> None:
        flags = self.flags()
        heard: list[int] = []
        flags.subscribe(lambda: heard.append(1))
        flags.heard(self.video, None, False)  # nothing known and nothing wrong: no change
        self.assertEqual(heard, [])
        flags.heard(self.video, "it", True)
        flags.heard(self.video, "it", True)
        self.assertEqual(len(heard), 1)
        flags.forget(flags.key(self.video))
        self.assertEqual(len(heard), 2)

    def test_a_replacement_asked_for_is_remembered_for_a_few_days(self) -> None:
        flags = self.flags()
        key = flags.key(self.video)
        flags.heard(self.video, "it", True)
        self.assertFalse(flags.swap_asked(key))
        flags.ask_swap([key, "unknown"])
        self.assertTrue(flags.swap_asked(key))
        self.assertTrue(self.flags().swap_asked(key))  # across a restart
        self.assertFalse(flags.swap_asked("unknown"))  # only a flagged video can be swapped
        self.now = NOW + timedelta(hours=SWAP_HOURS + 1)
        self.assertFalse(self.flags().swap_asked(key))

    def test_a_replacement_can_be_called_off(self) -> None:
        flags = self.flags()
        key = flags.key(self.video)
        flags.heard(self.video, "it", True)
        flags.ask_swap([key])
        flags.cancel_swap(key)
        self.assertFalse(flags.swap_asked(key))
        self.assertIsNotNone(flags.of(key))  # still flagged: the card stays

    def test_asking_for_a_replacement_changes_nothing_a_card_shows(self) -> None:
        flags = self.flags()
        heard: list[int] = []
        flags.heard(self.video, "it", True)
        flags.subscribe(lambda: heard.append(1))
        flags.ask_swap([flags.key(self.video)])
        self.assertEqual(heard, [])

    def test_hearing_the_same_flag_again_keeps_the_asked_replacement(self) -> None:
        flags = self.flags()
        key = flags.key(self.video)
        flags.heard(self.video, "it", True)
        flags.ask_swap([key])
        flags.heard(self.video, "it", True)
        self.assertTrue(flags.swap_asked(key))

    def test_an_older_file_without_the_mark_still_loads(self) -> None:
        flags = self.flags()
        key = flags.key(self.video)
        self.file.write_text(json.dumps({key: ["it", True, NOW.isoformat()]}), encoding="utf-8")
        loaded = self.flags()
        self.assertIsNotNone(loaded.of(key))
        self.assertFalse(loaded.swap_asked(key))

    def test_the_file_still_holds_no_path_with_a_replacement_asked(self) -> None:
        flags = self.flags()
        flags.heard(self.video, "it", True)
        flags.ask_swap([flags.key(self.video)])
        self.assertNotIn("Secret", self.file.read_text(encoding="utf-8"))

    def test_without_a_file_it_lives_in_memory(self) -> None:
        flags = AudioFlags(None)
        flags.heard(self.video, "it", True)
        self.assertIsNotNone(flags.of(flags.key(self.video)))


if __name__ == "__main__":
    unittest.main()
