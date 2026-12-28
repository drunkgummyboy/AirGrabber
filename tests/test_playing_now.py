"""What the players say is playing right now (app/services/playing_now.py), and the play routes that tell it
(app/services/phone/play.py)."""

from __future__ import annotations

import unittest

from app.services.playing_now import PAUSED_FOR_S, PLAYING_FOR_S, PlayingNow


class BookTests(unittest.TestCase):
    def setUp(self) -> None:
        self.now = 1000.0
        self.book = PlayingNow(lambda: self.now)

    def test_a_video_heard_playing_counts_for_a_while_and_then_no_more(self) -> None:
        self.book.heard("movie:603", "playing")
        self.assertTrue(self.book.playing(["movie:603"]))
        self.now += PLAYING_FOR_S - 1
        self.assertTrue(self.book.playing(["x", "movie:603"]))
        self.now += 2
        self.assertFalse(self.book.playing(["movie:603"]))

    def test_each_report_renews_it(self) -> None:
        for _ in range(5):
            self.book.heard("movie:603", "playing")
            self.now += PLAYING_FOR_S - 5
        self.assertTrue(self.book.playing(["movie:603"]))

    def test_paused_holds_longer_and_stopped_ends_it_at_once(self) -> None:
        self.book.heard("plex:42", "paused")
        self.now += PLAYING_FOR_S + 60
        self.assertTrue(self.book.playing(["plex:42"]))
        self.now += PAUSED_FOR_S
        self.assertFalse(self.book.playing(["plex:42"]))
        self.book.heard("plex:42", "playing")
        self.book.heard("plex:42", "stopped")
        self.assertFalse(self.book.playing(["plex:42"]))

    def test_a_start_counts_and_an_unknown_state_does_not(self) -> None:
        self.book.started("episode:1:1:2")
        self.book.heard("movie:1", "buffering")
        self.assertEqual(self.book.keys(), {"episode:1:1:2"})

    def test_other_videos_are_not_it(self) -> None:
        self.book.heard("movie:603", "playing")
        self.assertFalse(self.book.playing(["movie:604", "plex:603"]))
        self.assertFalse(self.book.playing([]))


if __name__ == "__main__":
    unittest.main()
