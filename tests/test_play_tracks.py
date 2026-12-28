"""The pure part of `GET /v1/play/{key}/tracks` (app/services/phone/play_tracks.py) and the language codes."""

from __future__ import annotations

import unittest

from app.language_codes import base_language
from app.models.plex import PlexTrack
from app.services.phone.play_tracks import merged_subtitles, plays, sound_list


class LanguageCodeTests(unittest.TestCase):
    def test_base_codes(self) -> None:
        self.assertEqual(
            [base_language(code) for code in ("eng", "dut", "nld", "pt-BR", "EN", " nl ", "zh_TW")],
            ["en", "nl", "nl", "pt", "en", "nl", "zh"],
        )

    def test_no_language_is_empty(self) -> None:
        for code in (None, "", "und", "mul", "zxx", " "):
            self.assertEqual(base_language(code), "")


class ListTests(unittest.TestCase):
    def test_the_sound_that_names_no_language_is_left_out(self) -> None:
        self.assertIsNone(sound_list([PlexTrack(language="")]))
        self.assertEqual(
            sound_list([PlexTrack(language="en", default=True), PlexTrack(language="")]),
            [{"language": "en", "name": "English", "default": True}],
        )

    def test_subtitles_once_each_and_the_files_normalised(self) -> None:
        found = merged_subtitles(
            [PlexTrack(language="nl"), PlexTrack(language="nl"), PlexTrack(language="en", forced=True)],
            [("dut", False), ("eng", False), ("", False), ("nl", True)],
        )
        self.assertEqual(
            [(one["language"], one["forced"]) for one in found],
            [("nl", False), ("en", True), ("en", False), ("nl", True)],
        )
        self.assertEqual([one["default"] for one in found], [False, False, False, False])  # files carry no mark

    def test_the_files_default_mark_is_kept_whichever_copy_has_it(self) -> None:
        found = merged_subtitles(
            [PlexTrack(language="nl"), PlexTrack(language="nl", default=True), PlexTrack(language="en")],
            [("nl", False)],
        )
        self.assertEqual([(one["language"], one["default"]) for one in found], [("nl", True), ("en", False)])

    def test_an_unknown_language_is_named_by_its_code(self) -> None:
        [one] = merged_subtitles([], [("xx", False)])
        self.assertEqual((one["language"], one["name"]), ("xx", "XX"))


class PlaysTests(unittest.TestCase):
    AUDIO = [{"language": "nl", "name": "Dutch", "default": False}, {"language": "en", "name": "English", "default": True}]
    SUBS = [{"language": "nl", "name": "Dutch", "forced": False, "default": False}]

    def test_the_rule_wins_when_the_copy_has_it(self) -> None:
        self.assertEqual(plays(self.AUDIO, self.SUBS, "nl", "nl"), {"audio": "nl", "subtitles": "nl"})
        self.assertEqual(plays(self.AUDIO, self.SUBS, "eng", "off"), {"audio": "en", "subtitles": None})

    def test_without_a_rule_the_default_sound_and_no_subtitles(self) -> None:
        self.assertEqual(plays(self.AUDIO, self.SUBS, "", ""), {"audio": "en", "subtitles": None})

    def test_without_a_rule_the_subtitles_the_file_marks_as_default_start(self) -> None:
        # what the player really does: Always pick finds nothing to switch to, so libVLC's own choice stands
        subs = [
            {"language": "nl", "name": "Dutch", "forced": False, "default": False},
            {"language": "en", "name": "English", "forced": True, "default": True},
        ]
        self.assertEqual(plays(self.AUDIO, subs, "", "")["subtitles"], "en")  # forced or not, it starts
        plain = [{"language": "nl", "name": "Dutch", "forced": False, "default": True}]
        self.assertEqual(plays(self.AUDIO, plain, "", "")["subtitles"], "nl")
        self.assertIsNone(plays(self.AUDIO, self.SUBS, "", "")["subtitles"])  # nothing marked: none start
        self.assertEqual(plays(self.AUDIO, subs, "", "  ")["subtitles"], "en")

    def test_a_rule_the_file_cannot_meet_leaves_the_files_default(self) -> None:
        subs = [{"language": "nl", "name": "Dutch", "forced": False, "default": True}]
        self.assertEqual(plays(self.AUDIO, subs, "", "fr")["subtitles"], "nl")

    def test_off_means_none_even_when_the_file_marks_one(self) -> None:
        subs = [{"language": "nl", "name": "Dutch", "forced": False, "default": True}]
        self.assertIsNone(plays(self.AUDIO, subs, "", "off")["subtitles"])
        self.assertIsNone(plays(self.AUDIO, subs, "", "OFF")["subtitles"])

    def test_a_rule_takes_the_plain_subtitles_before_a_forced_one_before_the_default(self) -> None:
        subs = [
            {"language": "en", "name": "English", "forced": True, "default": False},
            {"language": "en", "name": "English", "forced": False, "default": False},
            {"language": "nl", "name": "Dutch", "forced": False, "default": True},
        ]
        self.assertEqual(plays(self.AUDIO, subs, "", "en")["subtitles"], "en")
        forced_only = [subs[0], subs[2]]
        self.assertEqual(plays(self.AUDIO, forced_only, "", "en")["subtitles"], "en")  # Beam takes a forced one too

    def test_no_default_mark_is_the_first_sound_and_no_sound_is_none(self) -> None:
        plain = [{"language": "fr", "name": "French", "default": False}]
        self.assertEqual(plays(plain, [], "", "")["audio"], "fr")
        self.assertEqual(plays(None, [], "en", "")["audio"], None)


if __name__ == "__main__":
    unittest.main()
