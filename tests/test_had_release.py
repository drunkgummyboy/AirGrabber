"""Which release of a list the person has (or had) already (`app/services/had_release.py`; contract
docs/companion/2026-12-29-already-had-release-contract.md): the same info hash, or the same name
(dots and spaces are one) with sizes within 2% or one unknown. A different one with an equally short
name is not marked."""

from __future__ import annotations

import unittest

from app.models import DownloadRecord, GrabTarget, MediaType, TorrentRelease
from app.services.had_release import (
    Had,
    grabs_for,
    same_release,
)

MIB = 1024 * 1024
EPISODE = GrabTarget(media_type=MediaType.TV, media_id=7, season=2, episode=1)
_hashes = iter(range(1_000, 1_000_000))  # clear of the small numbers the tests give by hand


def release(title: str, *, size: int = 1000 * MIB, h: int | None = None, **fields: object) -> TorrentRelease:
    number = next(_hashes) if h is None else h
    return TorrentRelease(
        title=title, source="apibay", size_bytes=size, info_hash=f"{number:040x}", **fields
    )


def record(
    title: str, *, size: int | None = 1000 * MIB, h: int | None = None, id: int | None = 1,
    target: GrabTarget = EPISODE,
) -> DownloadRecord:
    return DownloadRecord(
        id=id, media_type=target.media_type, media_id=target.media_id, season=target.season,
        episode=target.episode, release_title=title, size_bytes=size,
        info_hash=None if h is None else f"{h:040x}",
    )


class SameReleaseTests(unittest.TestCase):
    def test_the_same_info_hash_is_the_same_release(self) -> None:
        mine = record("Severance.S02E01.2160p.WEB-DL-iT", h=5)
        # Another name for it (another site's), another size: the hash says it is the one.
        self.assertTrue(same_release(release("Severance S02E01 2160p iT", h=5, size=5 * MIB), mine))
        self.assertTrue(same_release(release("x", h=5), record("y", h=5, size=None)))

    def test_the_hash_is_compared_without_case(self) -> None:
        mine = record("a", h=0xABCDEF)
        theirs = release("b", h=0xABCDEF).model_copy(update={"info_hash": f"{0xABCDEF:040x}".upper()})
        self.assertTrue(same_release(theirs, mine))

    def test_the_same_name_with_dots_against_spaces(self) -> None:
        mine = record("Severance.S02E01.1080p.WEB.x264-GROUP")
        self.assertTrue(same_release(release("Severance S02E01 1080p WEB x264-GROUP"), mine))
        self.assertTrue(same_release(release("severance.s02e01.1080p.web.x264-group"), mine))

    def test_the_same_short_name_with_another_size_is_another_release(self) -> None:
        mine = record("Ebenezer 2026 1080p WEB", size=2000 * MIB)
        self.assertFalse(same_release(release("Ebenezer 2026 1080p WEB", size=4000 * MIB), mine))
        self.assertFalse(same_release(release("Ebenezer.2026.1080p.WEB", size=1900 * MIB), mine))  # -5%

    def test_sizes_within_two_percent_are_the_same(self) -> None:
        mine = record("Ebenezer 2026 1080p WEB", size=1000 * MIB)
        self.assertTrue(same_release(release("Ebenezer 2026 1080p WEB", size=1019 * MIB), mine))
        self.assertTrue(same_release(release("Ebenezer 2026 1080p WEB", size=981 * MIB), mine))
        self.assertFalse(same_release(release("Ebenezer 2026 1080p WEB", size=1030 * MIB), mine))

    def test_a_size_that_is_not_known_matches_the_name_alone(self) -> None:
        self.assertTrue(
            same_release(release("Ebenezer 2026 1080p WEB", size=0), record("Ebenezer.2026.1080p.WEB"))
        )
        self.assertTrue(
            same_release(
                release("Ebenezer 2026 1080p WEB"), record("Ebenezer.2026.1080p.WEB", size=None)
            )
        )

    def test_another_name_is_another_release(self) -> None:
        mine = record("Ebenezer.2026.1080p.WEB-DL.x264-GRP")
        self.assertFalse(same_release(release("Ebenezer.2026.1080p.WEB-DL.x265-GRP"), mine))
        self.assertFalse(same_release(release("Ebenezer.2026.2160p.WEB-DL.x264-GRP"), mine))

    def test_a_name_that_folds_to_nothing_never_matches(self) -> None:
        self.assertFalse(same_release(release("!!!"), record("???")))

    def test_two_different_hashes_with_the_same_name_still_need_the_size(self) -> None:
        mine = record("Ebenezer 2026 1080p WEB", h=1, size=1000 * MIB)
        self.assertTrue(same_release(release("Ebenezer 2026 1080p WEB", h=2, size=1000 * MIB), mine))
        self.assertFalse(same_release(release("Ebenezer 2026 1080p WEB", h=2, size=2000 * MIB), mine))


class GrabsForTests(unittest.TestCase):
    def test_only_the_same_episode_film_or_pack_counts(self) -> None:
        other_episode = GrabTarget(media_type=MediaType.TV, media_id=7, season=2, episode=2)
        pack = GrabTarget(media_type=MediaType.TV, media_id=7, season=2)
        film = GrabTarget(media_type=MediaType.MOVIE, media_id=7)
        history = [
            record("a", target=EPISODE), record("b", target=other_episode),
            record("c", target=pack), record("d", target=film),
        ]
        self.assertEqual([one.release_title for one in grabs_for(history, EPISODE)], ["a"])
        self.assertEqual([one.release_title for one in grabs_for(history, pack)], ["c"])
        self.assertEqual([one.release_title for one in grabs_for(history, film)], ["d"])


class HadTests(unittest.TestCase):
    def test_now_before_and_none(self) -> None:
        mine = record("Severance.S02E01.2160p.WEB-iT", h=1, id=313)
        old = record("Severance.S02E01.1080p.WEB-OLD", h=2, id=300)
        had = Had(now=(mine,), before=(old, mine))
        self.assertEqual(had.of(release("x", h=1)), "now")
        self.assertEqual(had.of(release("x", h=2)), "before")
        self.assertIsNone(had.of(release("Severance.S02E01.720p.WEB-NEW")))

    def test_now_wins_over_before(self) -> None:
        mine = record("Severance.S02E01.2160p.WEB-iT", h=1)
        self.assertEqual(Had(now=(mine,), before=(mine,)).of(release("x", h=1)), "now")

    def test_nothing_known_marks_nothing(self) -> None:
        self.assertIsNone(Had().of(release("x", h=1)))


if __name__ == "__main__":
    unittest.main()
