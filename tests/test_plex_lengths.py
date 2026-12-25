"""A Plex film's length (the section listing's `duration`), handed on after each check for the Library page's
Length filter (app/services/phone/library_facts.py), like the genre tags and the watched counts; never stored."""

from __future__ import annotations

import unittest

from app.models.plex import PlexItemReply
from app.services.plex import match_scan
from app.services.watch_book import WatchBook
from tests.test_plex import PlexTestCase


def film_item(key: str, **fields: object) -> PlexItemReply:
    return PlexItemReply.model_validate(
        {"ratingKey": key, "title": f"Film {key}", "Guid": [{"id": f"tmdb://{key}00"}], **fields}
    )


class ScanLengthsTests(unittest.TestCase):
    def test_a_film_has_its_length_in_minutes(self) -> None:
        scan = match_scan(shows=[], episodes=[], films=[film_item("1", duration=8_160_000)], known=[])
        self.assertEqual(scan.lengths, {"1": 136})

    def test_it_rounds_to_the_minute_and_leaves_out_what_plex_did_not_say(self) -> None:
        films = [
            film_item("1", duration=5_430_000),  # 90.5 minutes
            film_item("2"),
            film_item("3", duration=0),
            film_item("4", duration=20_000),  # under half a minute: nothing to filter by
        ]
        scan = match_scan(shows=[], episodes=[], films=films, known=[])
        self.assertEqual(scan.lengths, {"1": 91})

    def test_a_show_has_no_length(self) -> None:
        show = PlexItemReply.model_validate(
            {"ratingKey": "9", "title": "S", "Guid": [{"id": "tvdb://5"}], "duration": 3_000_000}
        )
        scan = match_scan(shows=[show], episodes=[], films=[], known=[(1, 5, None)])
        self.assertEqual(scan.lengths, {})


class PlexTellsLengthsTests(PlexTestCase):
    async def test_the_lengths_are_handed_on_after_a_check_and_dropped_at_disconnect(self) -> None:
        heard: list[dict[str, int]] = []
        unsubscribe = self.plex.subscribe_lengths(lambda lengths: heard.append(dict(lengths)))
        await self.plex.check()
        [lengths] = heard
        self.assertTrue(all(isinstance(minutes, int) and minutes > 0 for minutes in lengths.values()))
        await self.plex.disconnect()
        self.assertEqual(heard[-1], {})
        unsubscribe()
        await self.plex.disconnect()
        self.assertEqual(len(heard), 2)


class WatchBookKnownTests(unittest.TestCase):
    def test_it_is_known_once_a_check_told_it_something(self) -> None:
        book = WatchBook()
        self.assertFalse(book.known)
        book.use_plex({"1": (0, 3, None)})
        self.assertTrue(book.known)
        book.use_plex({})
        self.assertFalse(book.known)


if __name__ == "__main__":
    unittest.main()
