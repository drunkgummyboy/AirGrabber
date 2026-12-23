"""What Plex says was watched of each title (Plex's own account, as Continue watching is) and the
in-memory `WatchBook` that keeps it for the "For you" rows (app/services/watch_book.py): read from the
section listing the check already makes, handed on like the genre tags, never stored."""

from __future__ import annotations

import unittest
from datetime import UTC, datetime

from app.models.plex import PlexItemReply, PlexTitle
from app.services.plex import match_scan
from app.services.watch_book import WatchBook, WatchCount
from tests.test_plex import PlexTestCase

KNOWN = [(1, 5, None)]


def show_item(key: str, **fields: object) -> PlexItemReply:
    return PlexItemReply.model_validate(
        {"ratingKey": key, "title": f"Show {key}", "Guid": [{"id": "tvdb://5"}], **fields}
    )


class ScanCountsTests(unittest.TestCase):
    def test_a_show_says_how_many_of_its_episodes_were_watched_and_when(self) -> None:
        show = show_item("1", leafCount=10, viewedLeafCount=4, lastViewedAt=1_700_000_000)
        scan = match_scan(shows=[show], episodes=[], films=[], known=KNOWN)
        self.assertEqual(scan.watched, {"1": (4, 10, 1_700_000_000)})

    def test_a_show_without_the_numbers_has_none_known(self) -> None:
        scan = match_scan(shows=[show_item("1")], episodes=[], films=[], known=KNOWN)
        self.assertEqual(scan.watched, {})

    def test_a_show_nobody_watched_has_zero_viewed(self) -> None:
        scan = match_scan(shows=[show_item("1", leafCount=8)], episodes=[], films=[], known=KNOWN)
        self.assertEqual(scan.watched, {"1": (0, 8, None)})

    def test_a_film_is_one_watched_or_none(self) -> None:
        seen = PlexItemReply.model_validate(
            {"ratingKey": "2", "title": "Heat", "Guid": [{"id": "tmdb://949"}], "viewCount": 2}
        )
        fresh = PlexItemReply.model_validate(
            {"ratingKey": "3", "title": "Dune", "Guid": [{"id": "tmdb://438631"}]}
        )
        scan = match_scan(shows=[], episodes=[], films=[seen, fresh], known=[])
        self.assertEqual(scan.watched["2"][:2], (1, 1))
        self.assertEqual(scan.watched["3"], (0, 1, None))

    def test_the_wire_names_are_plexs(self) -> None:
        item = PlexItemReply.model_validate({"viewedLeafCount": "3", "leafCount": 9})
        self.assertEqual((item.viewed_leaf_count, item.leaf_count), (3, 9))


class WatchBookTests(unittest.TestCase):
    def test_it_knows_nothing_until_a_check_told_it(self) -> None:
        book = WatchBook()
        title = PlexTitle(kind="show", key="1", title="A")
        self.assertIsNone(book.of(title))

    def test_a_check_replaces_what_it_knew(self) -> None:
        book = WatchBook()
        title = PlexTitle(kind="show", key="1", title="A")
        book.use_plex({"1": (2, 6, 1_700_000_000)})
        self.assertEqual(
            book.of(title),
            WatchCount(viewed=2, total=6, last=datetime.fromtimestamp(1_700_000_000, UTC)),
        )
        book.use_plex({})
        self.assertIsNone(book.of(title))

    def test_a_title_the_check_gave_no_numbers_is_unknown_not_unwatched(self) -> None:
        book = WatchBook()
        book.use_plex({"1": (0, 3, None)})
        self.assertIsNone(book.of(PlexTitle(kind="show", key="2", title="B")))
        count = book.of(PlexTitle(kind="show", key="1", title="A"))
        assert count is not None
        self.assertEqual((count.viewed, count.last), (0, None))


class PlexTellsTests(PlexTestCase):
    async def test_the_counts_are_handed_on_after_a_check_and_dropped_at_disconnect(self) -> None:
        heard: list[dict[str, tuple[int, int, int | None]]] = []
        unsubscribe = self.plex.subscribe_watched(lambda counts: heard.append(dict(counts)))
        await self.plex.check()
        [counts] = heard
        self.assertEqual(set(counts) - {t.key for t in await self.db.plex.titles()}, set())
        await self.plex.disconnect()
        self.assertEqual(heard[-1], {})
        unsubscribe()
        await self.plex.disconnect()
        self.assertEqual(len(heard), 2)


if __name__ == "__main__":
    unittest.main()
