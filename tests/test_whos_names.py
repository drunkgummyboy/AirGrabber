"""Who was mentioned in a film's subtitles (app/services/phone/whos_names.py; docs/companion/
2026-12-29-whos-who-contract.md). Pure: lines in, times out. In doubt: no mention."""

from __future__ import annotations

import time
import unittest
from typing import Any

from app.services.phone.whos_names import Character, Cue, find_mentions, parse_cues


def said(*lines: str, step: int = 1000) -> list[Cue]:
    return [Cue(at * step + 5000, line) for at, line in enumerate(lines)]


def who(cues: list[Cue], *characters: tuple[int, str]) -> dict[Any, list[int]]:
    return find_mentions(cues, [Character(key, name) for key, name in characters])


class WholeNamesTests(unittest.TestCase):
    def test_a_full_name_and_a_first_name_alone_with_a_capital(self) -> None:
        cues = said("Curtis Everett is here.", "Where is Curtis?", "curtis who?")
        self.assertEqual(who(cues, (1, "Curtis Everett")), {1: [5000, 6000]})

    def test_a_unique_last_name_alone_counts_too(self) -> None:
        self.assertEqual(who(said("Ask Everett."), (1, "Curtis Everett")), {1: [5000]})

    def test_whole_words_only_and_a_possessive_is_the_name(self) -> None:
        cues = said("Curtisville is far.", "That is Curtis's car.", "Curtiss!")
        self.assertEqual(who(cues, (1, "Curtis")), {1: [6000]})

    def test_accents_are_folded_both_ways(self) -> None:
        cues = said("Zoe, wait!", "Where is Zoë?")
        self.assertEqual(who(cues, (1, "Zoë Hart")), {1: [5000, 6000]})

    def test_a_mention_in_a_cue_with_two_lines_and_markup(self) -> None:
        cues = [Cue(61000, "<i>Hey,\nCurtis.</i>")]
        self.assertEqual(who(cues, (1, "Curtis")), {1: [61000]})

    def test_the_same_cue_twice_counts_once_and_times_are_sorted(self) -> None:
        cues = [Cue(9000, "Curtis, Curtis!"), Cue(2000, "Curtis?")]
        self.assertEqual(who(cues, (1, "Curtis")), {1: [2000, 9000]})

    def test_a_mention_after_the_position_has_its_true_time(self) -> None:
        cues = [Cue(252000, "Curtis?"), Cue(5_400_000, "Curtis is dead.")]
        self.assertEqual(who(cues, (1, "Curtis")), {1: [252000, 5_400_000]})


class DoubtTests(unittest.TestCase):
    def test_two_characters_with_one_first_name_never_get_it_alone(self) -> None:
        cues = said("John!", "John Smith left.", "Ask John Doe.", "Smith knows.", "Doe knows.")
        self.assertEqual(
            who(cues, (1, "John Smith"), (2, "John Doe")),
            {1: [6000, 8000], 2: [7000, 9000]},
        )

    def test_a_first_name_shared_with_a_one_name_character_is_in_doubt_too(self) -> None:
        cues = said("John!", "John Smith left.")
        self.assertEqual(who(cues, (1, "John Smith"), (2, "John")), {1: [6000]})

    def test_a_character_called_grace_is_not_every_grace(self) -> None:
        cues = said(
            "Grace, come here.",  # the start of a sentence: it may be the word
            "Her grace is great.",
            "Say grace.",
            "Thank you, Grace.",  # clearly a name
            "A month of grace.",
        )
        self.assertEqual(who(cues, (1, "Grace")), {1: [8000]})

    def test_a_character_called_will_is_not_every_will(self) -> None:
        cues = said("I will go.", "Will you come?", "Tell Will.", "Where there's a will, there's a way.")
        self.assertEqual(who(cues, (1, "Will")), {1: [7000]})

    def test_an_everyday_word_in_a_longer_name_is_never_alone(self) -> None:
        cues = said("Thank you, Will.", "Will Byers is gone.", "Byers is gone.")
        self.assertEqual(who(cues, (1, "Will Byers")), {1: [6000, 7000]})

    def test_a_dutch_subtitle_does_not_mistake_ben_for_a_name(self) -> None:
        cues = said("Ben je moe?", "Ik ben moe.", "Dag, Ben.", "Wil je koffie?")
        self.assertEqual(who(cues, (1, "Ben")), {1: [7000]})

    def test_a_line_in_capitals_gives_no_name_alone_but_a_full_name(self) -> None:
        cues = said("CURTIS! GET DOWN!", "CURTIS EVERETT IS HERE.", "Curtis!")
        self.assertEqual(who(cues, (1, "Curtis Everett")), {1: [6000, 7000]})

    def test_the_start_of_a_sentence_counts_for_a_name_that_is_no_word(self) -> None:
        cues = said("Curtis went home.", "- Curtis?", '"Curtis," she said.', "Wait. Curtis!")
        self.assertEqual(who(cues, (1, "Curtis")), {1: [5000, 6000, 7000, 8000]})

    def test_a_short_name_alone_is_never_enough(self) -> None:
        self.assertEqual(who(said("Bo!", "Bo Lin?"), (1, "Bo Lin")), {1: [6000]})


class CharacterNameTests(unittest.TestCase):
    def test_titles_and_voice_marks_are_left_out(self) -> None:
        cues = said("Noor is here.", "Dr. Noor is here.", "Mr. Noor?")
        self.assertEqual(who(cues, (1, "Dr. Noor (voice)")), {1: [5000, 6000, 7000]})

    def test_a_part_without_a_name_is_nobody(self) -> None:
        cues = said("The guard waits.", "Guard!", "The waiter came.")
        self.assertEqual(who(cues, (1, "Guard"), (2, "Waiter #2"), (3, "Man")), {})

    def test_young_and_old_are_only_ages(self) -> None:
        self.assertEqual(who(said("Where is Curtis?"), (1, "Young Curtis")), {1: [5000]})

    def test_alternatives_are_each_a_name(self) -> None:
        cues = said("Where is Neil?", "Call Cassidy.")
        self.assertEqual(who(cues, (1, "Neil / Cassidy")), {1: [5000, 6000]})

    def test_a_character_nobody_mentions_is_left_out(self) -> None:
        self.assertEqual(who(said("Hello."), (1, "Curtis")), {})


class ReadingTests(unittest.TestCase):
    SRT = (
        "\ufeff1\r\n00:00:05,000 --> 00:00:07,500\r\n<i>Hello</i>, {\\an8}Curtis.\r\n\r\n"
        "2\r\n01:02:03,004 --> 01:02:05,000\r\nTwo\r\nlines\r\n\r\n"
    )

    def test_an_srt(self) -> None:
        self.assertEqual(
            parse_cues(self.SRT, "srt"),
            [Cue(5000, "Hello, Curtis."), Cue(3_723_004, "Two lines")],
        )

    def test_a_vtt(self) -> None:
        vtt = "WEBVTT\n\n00:05.000 --> 00:07.000\nHi\n\n1:00:00.500 --> 1:00:01.000\n<v Bob>There</v>\n"
        self.assertEqual(parse_cues(vtt, "vtt"), [Cue(5000, "Hi"), Cue(3_600_500, "There")])

    def test_an_ass(self) -> None:
        ass = (
            "[Events]\nFormat: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n"
            "Dialogue: 0,0:00:05.50,0:00:07.00,Default,,0,0,0,,{\\i1}Hi, there{\\i0}\\Nfriend\n"
        )
        self.assertEqual(parse_cues(ass, "ass"), [Cue(5500, "Hi, there friend")])

    def test_a_format_line_without_a_text_field_is_no_lines(self) -> None:
        self.assertEqual(parse_cues("Format: Start, Subtext\nDialogue: 0:00:01.00,Hello", "ass"), [])

    def test_a_file_made_to_keep_it_busy_is_read_at_once(self) -> None:
        many = 200_000
        nasty = ["<" * many, "{" * many, "<a" * many, "1" * many, '" ' * many + "Grace", "Neil " * many, "." * many]
        cast = [Character(1, "Grace"), Character(2, "(" * many), Character(3, " " * many + "Neil")]
        began = time.perf_counter()
        for text in nasty:
            for fmt, whole in (
                ("srt", f"1\n00:00:01,000 --> 00:00:02,000\n{text}\n\n{text}"),
                ("ass", f"Dialogue: 0,0:00:01.00,0:00:02.00,Default,,0,0,0,,{text}\n{text}"),
            ):
                find_mentions(parse_cues(whole, fmt), cast)
        self.assertLess(time.perf_counter() - began, 10)  # it was hours; now well under a second

    def test_garbage_is_no_lines(self) -> None:
        self.assertEqual(parse_cues("nothing here", "srt"), [])
        self.assertEqual(parse_cues("", "ass"), [])


if __name__ == "__main__":
    unittest.main()
