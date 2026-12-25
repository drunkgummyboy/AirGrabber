"""The server's part of the 2026-12-18 "unify" round: the bell keeps every notice a device can
switch (MediaForge's, a new version, a swapped download, the give-ups with the key the release
chooser takes), and Coming up's `on_its_way` flag (tests/test_phone_coming_up.py), the journey's
queued and old give-up items (tests/test_journey.py) are tested beside their code."""

from __future__ import annotations

import unittest

from app.models import AutoGaveUp, AutoMovieGaveUp
from app.models.rights import FAMILY, MANAGER, VIEWER_BEFORE, Rights
from app.services.notice_store import KEPT_KINDS
from app.services.notices import Notices
from app.services.phone.server import Request


class BellKeepsWhatCanBeSwitchedTests(unittest.TestCase):
    def test_every_kind_with_a_switch_is_kept(self) -> None:
        wanted = {
            "stuck_swapped",  # a download given up on and replaced
            "forge",  # MediaForge's notifications: files sorted, files that need you
            "update_ready", "update_available",  # a new version
            "auto_gave_up", "auto_movie_gave_up",  # the give-ups
        }
        self.assertLessEqual(wanted, KEPT_KINDS)

    def test_a_give_up_carries_the_key_the_release_chooser_takes(self) -> None:
        notices = Notices()
        notices.post_auto(AutoGaveUp(label="Gold Rush S17E08", key="episode:1708"))
        notices.post_auto(AutoMovieGaveUp(title="Dune", key="movie:438631"))
        episode, movie = notices.after(0)
        self.assertEqual(
            (episode.kind, episode.values["label"], episode.values["given_key"]),
            ("auto_gave_up", "Gold Rush S17E08", "episode:1708"),
        )
        self.assertEqual(
            (movie.kind, movie.values["title"], movie.values["given_key"]),
            ("auto_movie_gave_up", "Dune", "movie:438631"),
        )

    def test_without_a_key_nothing_extra_is_sent(self) -> None:
        notices = Notices()
        notices.post_auto(AutoGaveUp(label="Gold Rush S17E08"))
        (only,) = notices.after(0)
        self.assertEqual(only.values["label"], "Gold Rush S17E08")
        self.assertNotIn("given_key", only.values)


class ForgeWordsGoToTheForgeRightTests(unittest.TestCase):
    """MediaForge's notices name files, so only people with the Forge right hear them (the bell and
    /v1/events), like the Forge routes themselves."""

    def request(self, rights: Rights) -> Request:
        return Request("GET", "/v1/events", {}, {}, None, rights=rights)

    def test_only_the_forge_right_hears_a_forge_notice(self) -> None:
        notice = Notices().post("forge", title="Sorted", text="Gold Rush S17E08.mkv")
        self.assertTrue(notice.heard_by(self.request(MANAGER)))
        self.assertFalse(notice.heard_by(self.request(FAMILY)))
        self.assertFalse(notice.heard_by(self.request(VIEWER_BEFORE)))

    def test_other_notices_are_unchanged(self) -> None:
        notice = Notices().post("update_ready", version="4.2.0")
        self.assertTrue(notice.heard_by(self.request(FAMILY)))


if __name__ == "__main__":
    unittest.main()
