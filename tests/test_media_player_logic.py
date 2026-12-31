"""The video player's pure logic (app/media_player_logic.py): no Tk, no VLC."""

from __future__ import annotations

import unittest

from app.media_player_logic import (
    KEYS,
    SPEEDS,
    Track,
    clock,
    controls_shown,
    countdown_from,
    first_geometry,
    first_mini,
    intro_button,
    fill_aspect,
    is_close_key,
    is_mini_key,
    anchored,
    mini_limits,
    mini_most,
    mini_shape,
    next_speed,
    pick_start_audio,
    pick_track,
    played_to_the_end,
    shape_ratio,
    signed_ms,
    speed_text,
    tucked,
)


class ClockTests(unittest.TestCase):
    def test_clock_formats(self) -> None:
        self.assertEqual(clock(4_360_000), "1:12:40")
        self.assertEqual(clock(245_000), "4:05")
        self.assertEqual(clock(0), "0:00")
        self.assertEqual(clock(59_999), "0:59")
        self.assertEqual(clock(3_600_000), "1:00:00")
        self.assertEqual(clock(36_000_000), "10:00:00")

    def test_clock_never_negative(self) -> None:
        self.assertEqual(clock(-1), "0:00")
        self.assertEqual(clock(-90_000), "0:00")


class ControlsShownTests(unittest.TestCase):
    def test_hidden_only_when_idle_playing_and_off_the_controls(self) -> None:
        self.assertFalse(controls_shown(1.5, paused=False, pointer_on_controls=False))
        self.assertFalse(controls_shown(10.0, paused=False, pointer_on_controls=False))

    def test_sooner_with_the_pointer_off_the_player(self) -> None:
        self.assertTrue(controls_shown(0.4, False, False, pointer_away=True))
        self.assertFalse(controls_shown(0.5, False, False, pointer_away=True))
        self.assertTrue(controls_shown(1.4, False, False, pointer_away=False))
        self.assertTrue(controls_shown(30.0, True, False, pointer_away=True))  # paused: they stay

    def test_shown_otherwise(self) -> None:
        self.assertTrue(controls_shown(1.4, paused=False, pointer_on_controls=False))
        self.assertTrue(controls_shown(0.0, paused=False, pointer_on_controls=False))
        self.assertTrue(controls_shown(30.0, paused=True, pointer_on_controls=False))
        self.assertTrue(controls_shown(30.0, paused=False, pointer_on_controls=True))


class StartAudioTests(unittest.TestCase):
    """The sound a video starts in when nothing was chosen (docs/companion/2026-12-29-one-question-contract.md, Part 2):
    the file's own first sound when its language is named and fine, else the first of `prefer` the file has."""

    ITALIAN = Track(1, "Italian", "Track 1 - [Italian]")
    ENGLISH = Track(2, "English", "Track 2 - [English]")
    KOREAN = Track(3, "Korean", "Track 3 - [Korean]")
    FINE = ("en", "nl")

    def pick(self, tracks: list[Track], current: int | None = None, prefer: tuple[str, ...] = ("en",)) -> int | None:
        return pick_start_audio(tracks, current, prefer, self.FINE)

    def test_english_first_stays(self) -> None:
        self.assertIsNone(self.pick([self.ENGLISH, self.ITALIAN]))

    def test_italian_first_with_english_in_the_file_starts_in_english(self) -> None:
        self.assertEqual(self.pick([self.ITALIAN, self.ENGLISH]), 2)

    def test_the_file_own_default_counts_not_the_list_order(self) -> None:
        self.assertIsNone(self.pick([self.ITALIAN, self.ENGLISH], current=2))
        self.assertEqual(self.pick([self.ENGLISH, self.ITALIAN], current=1), 2)

    def test_a_korean_film_keeps_its_own_sound_whatever_dub_it_has(self) -> None:
        self.assertIsNone(self.pick([self.KOREAN, self.ENGLISH], prefer=("ko", "en")))
        self.assertEqual(self.pick([self.ITALIAN, self.KOREAN, self.ENGLISH], prefer=("ko", "en")), 3)
        self.assertEqual(self.pick([self.ITALIAN, self.ENGLISH], prefer=("ko", "en")), 2)  # no Korean: English

    def test_a_language_the_person_understands_is_fine(self) -> None:
        self.assertIsNone(self.pick([Track(1, "Dutch", "Track 1 - [Dutch]"), self.ENGLISH]))

    def test_none_of_prefer_in_the_file_keeps_the_files_own(self) -> None:
        self.assertIsNone(self.pick([self.ITALIAN, Track(2, "French", "Track 2 - [French]")]))

    def test_a_first_sound_with_no_language_is_left_alone(self) -> None:
        self.assertIsNone(self.pick([Track(1, "", "Track 1"), self.ENGLISH]))
        self.assertIsNone(self.pick([Track(1, "", ""), self.ENGLISH]))

    def test_a_language_only_in_the_name_is_read(self) -> None:
        self.assertEqual(self.pick([Track(1, "", "Italian"), Track(2, "", "English 5.1")]), 2)
        self.assertEqual(self.pick([Track(1, "", "Italian"), Track(2, "", "Eng")]), None)  # "Eng" alone: not a name

    def test_commentary_and_audio_description_never_win(self) -> None:
        commentary = Track(2, "English", "Director's Commentary - [English]")
        described = Track(3, "English", "Audio Description - [English]")
        main = Track(4, "English", "Track 4 - [English]")
        self.assertEqual(self.pick([self.ITALIAN, commentary, described, main]), 4)
        self.assertIsNone(self.pick([self.ITALIAN, commentary, described]))  # only those: the file's own

    def test_a_film_in_any_language_a_title_can_have_keeps_its_own_sound(self) -> None:
        """Server's `prefer[0]` is TMDB's original language as an ISO 639-1 code: a track named by its three-letter code
        or its English name is that language (a Hindi film with an English dub stays in Hindi)."""
        names = {
            "hi": ("hin", "Hindi"), "he": ("heb", "Hebrew"), "th": ("tha", "Thai"), "uk": ("ukr", "Ukrainian"),
            "cs": ("ces", "Czech"), "fa": ("fas", "Persian"), "tl": ("fil", "Filipino"), "id": ("ind", "Indonesian"),
            "hu": ("hun", "Hungarian"), "ro": ("ron", "Romanian"), "el": ("ell", "Greek"), "vi": ("vie", "Vietnamese"),
            "ta": ("tam", "Tamil"), "zh": ("cmn", "Chinese"), "bg": ("bul", "Bulgarian"),
        }
        for code, (three, name) in names.items():
            for language in (three, name, code):
                with self.subTest(code, language=language):
                    own = Track(1, language, f"Track 1 - [{language}]")
                    self.assertIsNone(self.pick([own, self.ENGLISH], prefer=(code, "en")))

    def test_a_first_sound_in_a_language_we_dont_know_is_left_alone(self) -> None:
        self.assertIsNone(self.pick([Track(1, "tlh", "Track 1 - [tlh]"), self.ENGLISH]))

    def test_no_rule_no_pick(self) -> None:
        self.assertIsNone(self.pick([self.ITALIAN, self.ENGLISH], prefer=()))
        self.assertIsNone(self.pick([]))
        self.assertEqual(pick_start_audio([self.ITALIAN, self.ENGLISH], None, ("en",), ()), 2)  # no "fine": only prefer counts


class PickTrackTests(unittest.TestCase):
    TRACKS = (
        Track(1, "en", "English"),
        Track(2, "nl", "Nederlands"),
        Track(3, "de", ""),
    )

    def test_always_pick_missing_language_keeps_default(self) -> None:
        self.assertIsNone(pick_track([Track(1, "en", "")], "nl", ""))

    def test_rule_picks_its_language(self) -> None:
        self.assertEqual(pick_track(self.TRACKS, "nl", ""), 2)

    def test_no_rule_no_carry_keeps_default(self) -> None:
        self.assertIsNone(pick_track(self.TRACKS, "", ""))
        self.assertIsNone(pick_track([], "", ""))

    def test_carried_beats_rule(self) -> None:
        self.assertEqual(pick_track(self.TRACKS, "nl", "de"), 3)

    def test_carried_missing_falls_back_to_rule(self) -> None:
        self.assertEqual(pick_track(self.TRACKS, "nl", "fr"), 2)

    def test_subtitles_off_rule(self) -> None:
        self.assertEqual(pick_track(self.TRACKS, "off", "", subtitles=True), -1)
        self.assertEqual(pick_track([], "Off", "", subtitles=True), -1)

    def test_carried_off_beats_rule(self) -> None:
        self.assertEqual(pick_track(self.TRACKS, "nl", "off", subtitles=True), -1)

    def test_carried_language_beats_off_rule(self) -> None:
        self.assertEqual(pick_track(self.TRACKS, "off", "en", subtitles=True), 1)

    def test_audio_off_keeps_default(self) -> None:
        self.assertIsNone(pick_track(self.TRACKS, "off", ""))
        self.assertIsNone(pick_track(self.TRACKS, "", "off"))
        self.assertEqual(pick_track(self.TRACKS, "nl", "off"), 2)

    def test_first_matching_track_wins(self) -> None:
        tracks = (Track(4, "en", "Commentary"), Track(5, "en", "Main"))
        self.assertEqual(pick_track(tracks, "en", ""), 4)

    def test_three_letter_codes_and_names_match(self) -> None:
        self.assertEqual(pick_track([Track(7, "dut", "")], "nl", ""), 7)
        self.assertEqual(pick_track([Track(7, "nld", "")], "nl", ""), 7)
        self.assertEqual(pick_track([Track(8, "ENG", "")], "en", ""), 8)
        self.assertEqual(pick_track([Track(9, "English", "")], "en", ""), 9)
        self.assertEqual(pick_track([Track(9, "en-US", "")], "en", ""), 9)

    def test_name_used_when_language_unknown(self) -> None:
        tracks = (Track(1, "", "Track 1 - [English]"), Track(2, "", "Track 2 - [Dutch]"))
        self.assertEqual(pick_track(tracks, "nl", ""), 2)

    def test_bracket_at_the_end_wins_over_words_in_the_title(self) -> None:
        tracks = (
            Track(1, "", "Ondertitels voor doven en slechthorenden - [Dutch]"),
            Track(2, "", "Track 2 - [English]"),
        )
        self.assertEqual(pick_track(tracks, "en", ""), 2)
        self.assertEqual(pick_track(tracks, "nl", "", subtitles=True), 1)

    def test_bracket_with_a_code_or_more_words(self) -> None:
        self.assertEqual(pick_track([Track(1, "", "Track 1 - [en]")], "en", ""), 1)
        self.assertEqual(pick_track([Track(1, "", "Track 1 - [English SDH]")], "en", ""), 1)

    def test_codes_in_a_name_are_ordinary_words(self) -> None:
        self.assertIsNone(pick_track([Track(3, "", "Commentary - it is fun")], "it", ""))
        dutch_title = Track(3, "", "Ondertitels voor doven en slechthorenden")
        self.assertIsNone(pick_track([dutch_title], "en", ""))
        self.assertIsNone(pick_track([Track(3, "", "Meer dan woorden")], "da", ""))

    def test_full_name_in_a_name_without_bracket(self) -> None:
        self.assertEqual(pick_track([Track(5, "", "Italian commentary")], "it", ""), 5)

    def test_other_languages_do_not_match(self) -> None:
        self.assertIsNone(pick_track([Track(1, "eng", "English")], "nl", ""))
        self.assertIsNone(pick_track([Track(1, "", "")], "nl", ""))


class IntroButtonTests(unittest.TestCase):
    def test_shown_during_the_intro(self) -> None:
        self.assertTrue(intro_button(30_000, (30_000, 95_000)))
        self.assertTrue(intro_button(60_000, (30_000, 95_000)))

    def test_not_shown_outside_it(self) -> None:
        self.assertFalse(intro_button(29_999, (30_000, 95_000)))
        self.assertFalse(intro_button(95_000, (30_000, 95_000)))
        self.assertFalse(intro_button(200_000, (30_000, 95_000)))

    def test_not_shown_without_a_marker(self) -> None:
        self.assertFalse(intro_button(60_000, None))


class CountdownTests(unittest.TestCase):
    def test_countdown_without_credits(self) -> None:
        self.assertEqual(countdown_from(3_000_000, None), 2_980_000)

    def test_countdown_from_credits(self) -> None:
        self.assertEqual(countdown_from(3_000_000, 2_850_000), 2_850_000)

    def test_countdown_of_a_very_short_video(self) -> None:
        self.assertEqual(countdown_from(5_000, None), 0)

    def test_credits_outside_the_video_are_passed_over(self) -> None:
        self.assertEqual(countdown_from(3_000_000, -5_000), 2_980_000)
        self.assertEqual(countdown_from(3_000_000, 3_000_000), 2_980_000)
        self.assertEqual(countdown_from(3_000_000, 9_000_000), 2_980_000)
        self.assertEqual(countdown_from(0, 2_850_000), 0)  # the length unknown yet


class EndTests(unittest.TestCase):
    """libVLC's end event also comes when a read fails part-way: only near the end is it one."""

    def test_within_a_minute_of_the_end(self) -> None:
        self.assertTrue(played_to_the_end(545_000, 600_000, None))  # 5 % would be 30 s
        self.assertTrue(played_to_the_end(540_000, 600_000, None))
        self.assertFalse(played_to_the_end(535_000, 600_000, None))

    def test_within_five_percent_of_a_long_video(self) -> None:
        self.assertTrue(played_to_the_end(9_600_000, 10_000_000, None))  # 400 s before
        self.assertFalse(played_to_the_end(9_400_000, 10_000_000, None))

    def test_past_the_credits(self) -> None:
        self.assertTrue(played_to_the_end(2_450_000, 2_700_000, 2_400_000))
        self.assertFalse(played_to_the_end(2_350_000, 2_700_000, 2_400_000))

    def test_part_way_is_no_end(self) -> None:
        self.assertFalse(played_to_the_end(1_200_000, 2_700_000, None))
        self.assertFalse(played_to_the_end(0, 2_700_000, None))

    def test_unknown_length_is_no_end(self) -> None:
        self.assertFalse(played_to_the_end(1_200_000, 0, None))
        self.assertFalse(played_to_the_end(0, 0, 2_400_000))


class KeysTests(unittest.TestCase):
    def test_keys(self) -> None:
        expected = {
            "space": "pause",
            "f": "fullscreen",
            "Escape": "escape",
            "Left": "back",
            "Right": "forward",
            "Up": "louder",
            "Down": "softer",
            "m": "mute",
            "v": "subtitle_track",
            "b": "audio_track",
            "g": "subtitles_earlier",
            "h": "subtitles_later",
            "j": "audio_earlier",
            "k": "audio_later",
            "bracketleft": "slower",
            "bracketright": "faster",
            "equal": "normal_speed",
            "n": "next",
            "p": "previous",
            "a": "aspect",
        }
        for keysym, action in expected.items():
            with self.subTest(keysym=keysym):
                self.assertEqual(KEYS[keysym], action)

    def test_capital_letters_act_the_same(self) -> None:
        for letter in "fmvbghjknpa":
            with self.subTest(letter=letter):
                self.assertEqual(KEYS[letter.upper()], KEYS[letter])

    def test_keys_are_read_only(self) -> None:
        with self.assertRaises(TypeError):
            KEYS["x"] = "y"  # type: ignore[index]


class FirstGeometryTests(unittest.TestCase):
    def test_seventy_percent_wide_sixteen_by_nine_centred(self) -> None:
        x, y, w, h = first_geometry((0, 0, 1920, 1040))
        self.assertEqual((w, h), (1344, 756))
        self.assertEqual((x, y), (288, 142))

    def test_offset_work_area(self) -> None:
        self.assertEqual(first_geometry((1920, 40, 1920, 1040)), (2208, 182, 1344, 756))

    def test_at_most_ninety_percent_tall(self) -> None:
        x, y, w, h = first_geometry((0, 0, 3000, 1000))
        self.assertEqual(h, 900)
        self.assertEqual(w, 1600)
        self.assertEqual((x, y), (700, 50))


class MiniTests(unittest.TestCase):
    WORK = (0, 0, 2560, 1552)

    def test_first_mini_bottom_right(self) -> None:
        self.assertEqual(
            first_mini(self.WORK, 1.5), (2560 - 720 - 24, 1552 - 405 - 24, 720, 405)
        )
        self.assertEqual(
            first_mini((100, 0, 1920, 1040), 1.0),
            (100 + 1920 - 480 - 16, 1040 - 270 - 16, 480, 270),
        )

    def test_tucked_flush_into_a_corner(self) -> None:
        self.assertEqual(tucked((30, 40, 720, 405), self.WORK, 1.5), (0, 0, 720, 405))
        near = (2560 - 720 - 60, 1552 - 405 - 10, 720, 405)
        self.assertEqual(tucked(near, self.WORK, 1.5), (2560 - 720, 1552 - 405, 720, 405))

    def test_tucked_flush_along_one_edge(self) -> None:
        self.assertEqual(tucked((30, 500, 720, 405), self.WORK, 1.5), (0, 500, 720, 405))
        self.assertEqual(tucked((900, 1552 - 405 - 50, 720, 405), self.WORK, 1.5), (900, 1552 - 405, 720, 405))

    def test_past_an_edge_comes_back_flush(self) -> None:
        self.assertEqual(tucked((-300, 500, 720, 405), self.WORK, 1.5), (0, 500, 720, 405))
        self.assertEqual(tucked((2400, -50, 720, 405), self.WORK, 1.5), (2560 - 720, 0, 720, 405))
        # A second screen to the left: its own work area.
        self.assertEqual(tucked((-1900, 20, 720, 405), (-1920, 0, 1920, 1040), 1.0), (-1920, 0, 720, 405))

    def test_not_tucked_in_the_middle(self) -> None:
        rect = (900, 500, 720, 405)
        self.assertEqual(tucked(rect, self.WORK, 1.5), rect)

    def test_mini_shape(self) -> None:
        least = (600, 338)
        self.assertEqual(mini_shape((800, 405), (720, 405), least), (800, 450))
        self.assertEqual(mini_shape((720, 500), (720, 405), least), (889, 500))
        self.assertEqual(mini_shape((500, 200), (720, 405), least), (600, 338))
        self.assertEqual(mini_shape((720, 405), (720, 405), least), (720, 405))

    def test_mini_shape_at_most(self) -> None:
        least, most = (600, 338), (1200, 675)
        self.assertEqual(mini_shape((1500, 700), (720, 405), least, most), most)
        self.assertEqual(mini_shape((900, 900), (900, 506), least, most), most)
        self.assertEqual(mini_shape((1000, 500), (720, 405), least, most), (1000, 562))

    def test_mini_shape_in_another_shape(self) -> None:
        wide = 2.39
        least, most = (400, 167), (800, 335)
        self.assertEqual(mini_shape((600, 300), (500, 300), least, most, wide), (600, 251))  # the width led
        self.assertEqual(mini_shape((600, 200), (600, 300), least, most, wide), (478, 200))  # the height led
        self.assertEqual(mini_shape((300, 100), (600, 300), least, most, wide), least)
        self.assertEqual(mini_shape((2000, 900), (600, 300), least, most, wide), most)
        self.assertEqual(mini_shape((500, 400), (400, 400), (300, 225), (600, 450), 4 / 3), (500, 375))
        self.assertEqual(mini_shape((500, 400), (500, 300), (300, 225), (600, 450), 4 / 3), (533, 400))
        self.assertEqual(mini_shape((640, 400), (600, 400), (300, 225), (600, 450), 4 / 3), (600, 450))

    def test_the_shape_of_a_video(self) -> None:
        self.assertEqual(shape_ratio((0, 0)), 16 / 9)  # not known yet, or sound alone
        self.assertEqual(shape_ratio((1920, 1080)), 1920 / 1080)
        self.assertAlmostEqual(shape_ratio((1920, 804)), 2.388, places=2)
        self.assertEqual(shape_ratio((640, 480)), 4 / 3)
        self.assertEqual(shape_ratio((1920, 0)), 16 / 9)
        self.assertEqual(shape_ratio((1920, 1080), "4:3"), 4 / 3)  # the person's picture shape counts
        self.assertEqual(shape_ratio((0, 0), "21:9"), 21 / 9)
        for odd in ("", "x", "16:0", "16:", ":9", "-1:2"):
            self.assertEqual(shape_ratio((1920, 1080), odd), 1920 / 1080, odd)
        self.assertEqual(shape_ratio((10000, 100)), 3.0)  # a broken size makes no sliver
        self.assertEqual(shape_ratio((100, 10000)), 0.5)

    def test_mini_limits_by_width_for_wide_pictures_by_height_for_tall_ones(self) -> None:
        work = (0, 0, 2560, 1552)
        self.assertEqual(mini_limits(16 / 9, work, 1.0), ((400, 225), (800, 450)))  # as before
        self.assertEqual(mini_limits(16 / 9, work, 1.5), ((600, 338), (1200, 675)))
        least, most = mini_limits(2.39, work, 1.0)
        self.assertEqual((least, most), ((400, 167), (800, 335)))  # not squeezed to 400 x 225
        self.assertEqual(mini_limits(4 / 3, work, 1.0), ((300, 225), (600, 450)))
        least, most = mini_limits(1.0, work, 1.0)
        self.assertEqual((least, most), ((300, 300), (450, 450)))
        # Narrow: never narrower than the floor, and the most never below the least.
        self.assertEqual(mini_limits(0.5, work, 1.0), ((300, 600), (300, 600)))
        # A small screen: half its width.
        self.assertEqual(mini_limits(2.39, (0, 0, 1366, 728), 1.0)[1], (683, 286))

    def test_anchored_keeps_the_nearest_corner(self) -> None:
        work = (0, 0, 1920, 1040)
        corner = (1424, 750, 480, 270)  # bottom right
        self.assertEqual(anchored(corner, (480, 201), work), (1424, 819, 480, 201))
        self.assertEqual(anchored(corner, (360, 270), work), (1544, 750, 360, 270))
        top_left = (20, 20, 480, 270)
        self.assertEqual(anchored(top_left, (480, 201), work), (20, 20, 480, 201))
        top_right = (1424, 20, 480, 270)
        self.assertEqual(anchored(top_right, (600, 450), work), (1304, 20, 600, 450))

    def test_mini_most(self) -> None:
        self.assertEqual(mini_most(self.WORK, 1.5), (1200, 675))  # MINI_MOST at 150 %
        self.assertEqual(mini_most((0, 0, 1366, 728), 1.0), (683, 384))  # half a small screen
        self.assertEqual(mini_most((0, 0, 640, 480), 1.0), (400, 225))  # never below MINI_LEAST

    def test_ctrl_h(self) -> None:
        self.assertTrue(is_mini_key("h", 0x4))
        self.assertTrue(is_mini_key("H", 0x4 | 0x1))
        self.assertFalse(is_mini_key("h", 0))
        self.assertFalse(is_mini_key("j", 0x4))

    def test_ctrl_w(self) -> None:
        self.assertTrue(is_close_key("w", 0x4))
        self.assertTrue(is_close_key("W", 0x4 | 0x1))
        self.assertFalse(is_close_key("w", 0))
        self.assertFalse(is_close_key("h", 0x4))


class SyncAndSpeedTests(unittest.TestCase):
    def test_signed_ms(self) -> None:
        self.assertEqual(signed_ms(150), "+150")
        self.assertEqual(signed_ms(-50), "−50")
        self.assertEqual(signed_ms(0), "0")

    def test_speeds_step_through_the_list_and_stop_at_its_ends(self) -> None:
        self.assertEqual(SPEEDS, (0.5, 0.75, 1.0, 1.25, 1.5, 2.0))
        self.assertEqual(next_speed(1.0, 1), 1.25)
        self.assertEqual(next_speed(1.25, -1), 1.0)
        self.assertEqual(next_speed(2.0, 1), 2.0)
        self.assertEqual(next_speed(0.5, -1), 0.5)
        self.assertEqual(next_speed(1.1, 1), 1.25)  # between two: the next one up
        self.assertEqual(next_speed(1.1, -1), 1.0)

    def test_speed_text(self) -> None:
        self.assertEqual(speed_text(1.25), "1.25")
        self.assertEqual(speed_text(1.0), "1")
        self.assertEqual(speed_text(0.5, ","), "0,5")
        self.assertEqual(speed_text(2.0, ","), "2")

    def test_fill_aspect_is_the_window_shape(self) -> None:
        self.assertEqual(fill_aspect(1920, 1080), "16:9")
        self.assertEqual(fill_aspect(1000, 1000), "1:1")
        self.assertEqual(fill_aspect(1366, 768), "683:384")
        self.assertIsNone(fill_aspect(0, 768))


class RoundFourTests(unittest.TestCase):
    """Round 4 (owner, 2026-11-21): Ends at, Skip credits, the sound output gone."""

    def test_ends_at(self) -> None:
        from app.media_player_logic import ends_at

        self.assertIsNone(ends_at(1_000.0, 0, 0, 1.0))
        self.assertEqual(ends_at(1_000.0, 60_000, 660_000, 1.0), 1_600.0)
        self.assertEqual(ends_at(1_000.0, 60_000, 660_000, 2.0), 1_300.0)  # at 2×
        self.assertEqual(ends_at(1_000.0, 700_000, 660_000, 1.0), 1_000.0)

    def test_credits_button(self) -> None:
        from app.media_player_logic import credits_button

        self.assertTrue(credits_button(5_000_000, 6_000_000, 5_000_000, False))
        self.assertFalse(credits_button(4_999_000, 6_000_000, 5_000_000, False))  # before
        self.assertFalse(credits_button(5_000_000, 6_000_000, 5_000_000, True))  # the countdown
        self.assertFalse(credits_button(5_000_000, 6_000_000, None, False))  # no marker
        self.assertFalse(credits_button(5_999_000, 6_000_000, 5_000_000, False))  # the last 2 s

    def test_device_gone(self) -> None:
        from app.media_player_logic import device_gone

        self.assertTrue(device_gone("headphones", "speakers", False))
        self.assertFalse(device_gone("speakers", "headphones", True))  # plugged in / picked
        self.assertFalse(device_gone(None, "speakers", False))  # the first look
        self.assertFalse(device_gone("speakers", "speakers", False))


class RoundThreeTests(unittest.TestCase):
    """Round 3 (owner, 2026-11-21): the sleep timer's steps and fade, the chapters' jumps."""

    CHAPTERS = [(0, "Opening"), (600_000, ""), (1_200_000, "Finale")]

    def test_t_steps_round(self) -> None:
        from app.media_player_logic import SLEEP_END, next_sleep

        self.assertEqual(next_sleep(0), 15)
        self.assertEqual(next_sleep(90), SLEEP_END)
        self.assertEqual(next_sleep(SLEEP_END), 0)
        self.assertEqual(next_sleep(7), 0)  # not a step: off

    def test_the_fade(self) -> None:
        from app.media_player_logic import SLEEP_FADE_S, faded_volume

        self.assertEqual(faded_volume(80, SLEEP_FADE_S + 1), 80)
        self.assertEqual(faded_volume(80, SLEEP_FADE_S / 2), 40)
        self.assertEqual(faded_volume(80, -3), 0)

    def test_chapter_index(self) -> None:
        from app.media_player_logic import chapter_index

        self.assertIsNone(chapter_index([], 5))
        self.assertIsNone(chapter_index([(10_000, "")], 5))
        self.assertEqual(chapter_index(self.CHAPTERS, 600_000), 1)
        self.assertEqual(chapter_index(self.CHAPTERS, 5_000_000), 2)

    def test_chapter_steps(self) -> None:
        from app.media_player_logic import chapter_step

        chapters = self.CHAPTERS
        self.assertEqual(chapter_step(chapters, 700_000, 1), 1_200_000)
        self.assertIsNone(chapter_step(chapters, 1_300_000, 1))  # the last: none after it
        self.assertEqual(chapter_step(chapters, 700_000, -1), 600_000)  # well into it: its start
        self.assertEqual(chapter_step(chapters, 601_000, -1), 0)  # just into it: the one before
        self.assertEqual(chapter_step(chapters, 1_000, -1), 0)  # the first: its start
        self.assertIsNone(chapter_step([], 1_000, 1))
        self.assertEqual(chapter_step([(5_000, "")], 1_000, 1), 5_000)  # before the first

    def test_the_new_keys(self) -> None:
        for keysym, action in (
            ("d", "voices"),
            ("D", "voices"),
            ("l", "brighter"),
            ("t", "sleep"),
            ("Next", "next_chapter"),
            ("Prior", "previous_chapter"),
            ("question", "shortcuts"),
            ("F1", "shortcuts"),
        ):
            self.assertEqual(KEYS[keysym], action)


if __name__ == "__main__":
    unittest.main()
