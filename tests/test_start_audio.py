"""Which sound a video starts with (docs/companion/2026-12-29-one-question-contract.md, part 2; owner
2026-12-29 "Yes, play English"): the answer `GET /v1/play/{key}` carries as `start_audio`, and the rule
`/v1/play/{key}/tracks`' `plays` follows. Pure."""

from __future__ import annotations

import unittest

from app.services.phone.play_tracks import plays
from app.services.phone.start_audio import start_audio, starting_sound


def track(language: str, default: bool = False) -> dict[str, object]:
    return {"language": language, "name": language, "default": default}


class StartAudioAnswerTests(unittest.TestCase):
    def test_a_korean_film_prefers_korean_then_english(self) -> None:
        self.assertEqual(
            start_audio("ko", ["en", "nl"]), {"prefer": ["ko", "en"], "fine": ["en", "nl"]}
        )

    def test_an_english_title_prefers_english_only(self) -> None:
        self.assertEqual(start_audio("en", ["en"]), {"prefer": ["en"], "fine": ["en"]})

    def test_an_unknown_original_language_prefers_english(self) -> None:
        self.assertEqual(start_audio(None, ["en"]), {"prefer": ["en"], "fine": ["en"]})

    def test_english_is_always_understood_once_and_first(self) -> None:
        answer = start_audio("fr", ["nl", "EN", "nl", "pt-BR", "und"])
        self.assertEqual(answer["fine"], ["en", "nl", "pt"])

    def test_the_languages_are_base_codes(self) -> None:
        self.assertEqual(start_audio("KO", [])["prefer"], ["ko", "en"])


class StartingSoundTests(unittest.TestCase):
    PREFER = ["ko", "en"]
    FINE = ["en", "nl"]

    def pick(self, *audio: dict[str, object]) -> str | None:
        return starting_sound(list(audio), self.PREFER, self.FINE)

    def test_a_first_sound_the_person_understands_stays(self) -> None:
        self.assertEqual(self.pick(track("en", True), track("it")), "en")
        self.assertEqual(self.pick(track("nl", True), track("en")), "nl")

    def test_a_first_sound_in_the_original_language_stays(self) -> None:
        self.assertEqual(self.pick(track("ko", True), track("en")), "ko")

    def test_the_default_track_is_the_files_first_not_the_first_listed(self) -> None:
        self.assertEqual(self.pick(track("it"), track("ko", True), track("en")), "ko")

    def test_a_foreign_first_sound_gives_way_to_the_first_preferred_the_file_has(self) -> None:
        self.assertEqual(self.pick(track("it", True), track("en")), "en")
        self.assertEqual(self.pick(track("it", True), track("en"), track("ko")), "ko")

    def test_with_none_of_the_preferred_the_files_own_sound_plays(self) -> None:
        self.assertEqual(self.pick(track("it", True), track("fr")), "it")

    def test_no_sound_named_is_nothing(self) -> None:
        self.assertIsNone(self.pick())


class PlaysFollowsTheRuleTests(unittest.TestCase):
    def test_the_title_page_says_english_for_an_italian_first_file_with_english(self) -> None:
        audio = [track("it", True), track("en")]
        start = start_audio(None, ["en"])
        self.assertEqual(plays(audio, [], "", "off", start)["audio"], "en")

    def test_a_korean_film_keeps_its_own_sound(self) -> None:
        audio = [track("ko", True), track("en")]
        self.assertEqual(plays(audio, [], "", "off", start_audio("ko", ["en"]))["audio"], "ko")

    def test_the_persons_own_rule_comes_first(self) -> None:
        audio = [track("ko", True), track("en")]
        start = start_audio("ko", ["en"])
        self.assertEqual(plays(audio, [], "en", "off", start)["audio"], "en")
        self.assertEqual(plays(audio, [], "ko", "off", start_audio(None, ["en"]))["audio"], "ko")

    def test_without_the_answer_it_is_the_files_default_as_before(self) -> None:
        audio = [track("it", True), track("en")]
        self.assertEqual(plays(audio, [], "", "off")["audio"], "it")


if __name__ == "__main__":
    unittest.main()
