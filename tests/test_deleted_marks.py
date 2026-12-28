"""Titles deleted on purpose (app/services/deleted_marks.py, `deleted_marks` in the database, migration 16): never
missing, never due, never a pack, not fetched again by the watchlist; they end with a put-back or the person's own
Download click. Temporary databases and fakes only."""

from __future__ import annotations

import tempfile
import unittest
from datetime import UTC, datetime, timedelta
from pathlib import Path

from app.database import MIGRATIONS, Database
from app.models import Episode, GrabTarget, MediaType, Show
from app.models.deleted import DeletedMark
from app.services.deleted_marks import ENDED_KEPT_FOR, PENDING_FOR, DeletedMarks

NOW = datetime(2026, 12, 28, 12, 0, tzinfo=UTC)
SHOW = 77  # TVMaze
TMDB = 95396
FILM = 603


def mark(season: int, episode: int, end: int | None = None, tmdb: int = TMDB) -> DeletedMark:
    return DeletedMark(kind="episode", tmdb_id=tmdb, season=season, episode=episode, episode_end=end)


def film(tmdb: int = FILM) -> DeletedMark:
    return DeletedMark(kind="movie", tmdb_id=tmdb)


class MarksCase(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.db = await Database.open(Path(self.tmp.name) / "a.db")
        self.marks = DeletedMarks(self.db.library, now=lambda: self.now)
        self.now = NOW
        await self.db.library.save_show(
            Show(id=SHOW, name="Severance", premiered="2022-02-18"),
            [
                Episode(
                    id=700 + number, show_id=SHOW, season=1, number=number,
                    airstamp=NOW - timedelta(days=5 + number),
                )
                for number in range(1, 6)
            ],
        )
        await self.db.library.track(SHOW, profile_id=1)
        await self.db.library.set_auto_download(SHOW, True, since=NOW - timedelta(days=30), profile_id=1)

    async def asyncTearDown(self) -> None:
        await self.db.close()
        self.tmp.cleanup()

    async def matched(self) -> None:
        """The folders matched the show to TVMaze (what a library check does)."""
        async with self.db.transaction() as conn:
            await conn.execute(
                "INSERT INTO folder_titles (kind, rating_key, title, show_id, tmdb_id) "
                "VALUES ('show', 'folder:show:95396', 'x', ?, ?)",
                (SHOW, TMDB),
            )

    async def due(self) -> list[int]:
        entries = await self.db.library.auto_due(
            aired_from=NOW - timedelta(days=30), aired_until=NOW, limit=100, backlog=None
        )
        return sorted(entry.episode.id for entry in entries)

    async def stored(self) -> list[tuple[str, int, int | None, int | None, int | None, int]]:
        rows = await self.db.fetch_all(
            "SELECT kind, tmdb_id, show_id, season, episode, pending FROM deleted_marks WHERE ended_at IS NULL ORDER BY kind, season, episode"
        )
        return [(r["kind"], r["tmdb_id"], r["show_id"], r["season"], r["episode"], r["pending"]) for r in rows]


class TheTableTests(MarksCase):
    async def test_it_is_the_sixteenth_step_and_adds_one_table_only(self) -> None:
        self.assertEqual(len(MIGRATIONS), 16)
        self.assertNotIn("ALTER TABLE", MIGRATIONS[15])
        self.assertNotIn("DROP", MIGRATIONS[15])
        row = await self.db.fetch_one("PRAGMA user_version")
        assert row is not None
        self.assertEqual(row[0], 16)

    async def test_a_range_is_one_mark_per_episode_and_a_second_write_adds_none(self) -> None:
        await self.matched()
        first = await self.marks.write([mark(1, 2, 3), film()])
        self.assertEqual(
            sorted((m.kind, m.season, m.episode) for m in first),
            [("episode", 1, 2), ("episode", 1, 3), ("movie", None, None)],
        )
        self.assertEqual(await self.marks.write([mark(1, 3)]), [])
        self.assertEqual(len(await self.stored()), 3)

    async def test_a_film_never_borrows_a_shows_id(self) -> None:
        await self.matched()
        await self.marks.write([film(TMDB)])  # a film whose TMDB number is the show's
        self.assertEqual(await self.stored(), [("movie", TMDB, None, None, None, 1)])

    async def test_an_unmatched_show_is_completed_later(self) -> None:
        await self.marks.write([mark(1, 2)])
        self.assertIsNone((await self.stored())[0][2])
        await self.matched()
        self.assertEqual(await self.db.library.complete_deleted(), 1)
        self.assertEqual((await self.stored())[0][2], SHOW)
        self.assertEqual(await self.db.library.complete_deleted(), 0)


class WhatTheyChangeTests(MarksCase):
    async def test_a_deleted_episode_is_not_due_but_the_others_are(self) -> None:
        self.assertEqual(await self.due(), [701, 702, 703, 704, 705])
        await self.matched()
        await self.marks.write([mark(1, 2)])
        self.assertEqual(await self.due(), [701, 703, 704, 705])

    async def test_it_is_not_missing_but_it_is_not_had_either(self) -> None:
        await self.matched()
        await self.marks.write([mark(1, 2)])
        self.assertEqual(await self.db.library.deleted_ids(SHOW), frozenset({702}))
        self.assertEqual(await self.db.library.plex_ids(SHOW), frozenset())  # no have cue
        self.assertEqual(await self.db.library.folder_ids(SHOW), frozenset())

    async def test_a_season_with_a_deleted_episode_is_known_and_another_is_not(self) -> None:
        await self.matched()
        await self.marks.write([mark(1, 2)])
        self.assertTrue(await self.db.library.deleted_in_season(SHOW, 1))
        self.assertFalse(await self.db.library.deleted_in_season(SHOW, 2))

    async def test_a_deleted_film_is_in_the_set_the_watchlist_skips(self) -> None:
        await self.marks.write([film(), mark(1, 1)])
        self.assertEqual(await self.db.library.deleted_films(), frozenset({FILM}))


class TheEndTests(MarksCase):
    async def test_a_put_back_ends_exactly_those_titles(self) -> None:
        await self.matched()
        await self.marks.write([mark(1, 1), mark(1, 2, 3), film()])
        self.assertEqual(await self.marks.take_away([mark(1, 2, 3)]), 2)
        self.assertEqual(
            [(r[3], r[4]) for r in await self.stored() if r[0] == "episode"], [(1, 1)]
        )
        self.assertEqual(await self.db.library.deleted_films(), frozenset({FILM}))

    async def test_the_persons_own_download_ends_the_mark_of_that_title_only(self) -> None:
        await self.matched()
        await self.marks.write([mark(1, 1), mark(1, 2), mark(2, 1), film()])
        await self.marks.downloaded(GrabTarget(media_type=MediaType.TV, media_id=SHOW, season=1, episode=2))
        self.assertEqual(
            [(r[3], r[4]) for r in await self.stored() if r[0] == "episode"], [(1, 1), (2, 1)]
        )
        await self.marks.downloaded(GrabTarget(media_type=MediaType.TV, media_id=SHOW, season=1))  # a season pack
        self.assertEqual(
            [(r[3], r[4]) for r in await self.stored() if r[0] == "episode"], [(2, 1)]
        )
        await self.marks.downloaded(GrabTarget(media_type=MediaType.MOVIE, media_id=FILM))
        self.assertEqual(await self.db.library.deleted_films(), frozenset())

    async def test_the_download_services_pick_ends_it_in_the_background(self) -> None:
        """`DownloadService.picked` (a chosen release, the person's Download click) is what the apps' taps reach."""
        from app.services.downloads import DownloadService

        await self.matched()
        await self.marks.write([mark(1, 1), film()])
        downloads = DownloadService.__new__(DownloadService)  # only `picked` and its listener are used
        downloads._by_hand = None
        downloads._on_picked = None
        downloads.use_picked(self.marks.picked)
        downloads.picked(GrabTarget(media_type=MediaType.TV, media_id=SHOW, season=1, episode=1))
        downloads.picked(GrabTarget(media_type=MediaType.MOVIE, media_id=FILM))
        await self.marks.aclose()
        self.assertEqual(await self.stored(), [])

    async def test_a_download_of_another_show_or_film_ends_nothing(self) -> None:
        await self.matched()
        await self.marks.write([mark(1, 1), film()])
        await self.marks.downloaded(GrabTarget(media_type=MediaType.TV, media_id=SHOW + 1, season=1, episode=1))
        await self.marks.downloaded(GrabTarget(media_type=MediaType.MOVIE, media_id=FILM + 1))
        self.assertEqual(len(await self.stored()), 2)

    async def test_trim_takes_away_what_never_went_and_keeps_what_was_there_before(self) -> None:
        await self.matched()
        await self.marks.keep(await self.marks.write([mark(1, 5)]))  # an older delete's, settled
        written = await self.marks.write([mark(1, 1), mark(1, 2), mark(1, 5)])  # (1,5) is not new
        self.assertEqual(sorted(m.episode or 0 for m in written), [1, 2])
        taken = await self.marks.trim(written, [mark(1, 1)])
        self.assertEqual(taken, 1)
        self.assertEqual([(r[4], r[5]) for r in await self.stored()], [(1, 0), (5, 0)])

    async def test_a_refusal_takes_away_what_it_wrote_and_no_more(self) -> None:
        await self.matched()
        await self.marks.keep(await self.marks.write([mark(1, 5)]))
        written = await self.marks.write([mark(1, 5), mark(1, 4)])
        await self.marks.take_away(written)
        self.assertEqual([r[4] for r in await self.stored()], [5])


class EndedMarksTests(MarksCase):
    """A mark that was ended stays ended: the daily look writes the marks of the groups still in Deleted, and must not bring
    one back (owner 2026-12-28: a film they asked for again counted as deleted on purpose for up to 30 days)."""

    async def test_a_film_the_person_downloaded_is_not_marked_again_by_the_daily_look(self) -> None:
        await self.marks.keep(await self.marks.write([film()]))  # one group in Deleted holds it
        await self.marks.downloaded(GrabTarget(media_type=MediaType.MOVIE, media_id=FILM))
        self.assertEqual(await self.db.library.deleted_films(), frozenset())
        await self.marks.reconcile([film()])  # the daily look, the group is still there
        self.assertEqual(await self.db.library.deleted_films(), frozenset())
        self.assertEqual(await self.db.library.deleted_count(), 0)

    async def test_an_episode_put_back_from_one_of_two_groups_stays_unmarked_after_the_daily_look(self) -> None:
        await self.matched()
        await self.marks.keep(await self.marks.write([mark(1, 1), mark(1, 2)]))
        await self.marks.take_away([mark(1, 1)])  # put back from the first group; the second still holds it
        await self.marks.reconcile([mark(1, 1), mark(1, 2)])
        self.assertEqual([r[4] for r in await self.stored()], [2])
        self.assertEqual(await self.due(), [701, 703, 704, 705])  # episode 1 is wanted again, episode 2 is not
        self.assertEqual(await self.db.library.deleted_ids(SHOW), frozenset({702}))
        self.assertTrue(await self.db.library.deleted_in_season(SHOW, 1))  # episode 2 still marks the season

    async def test_the_season_stops_marking_when_its_last_mark_ended(self) -> None:
        await self.matched()
        await self.marks.keep(await self.marks.write([mark(1, 1)]))
        await self.marks.take_away([mark(1, 1)])
        await self.marks.reconcile([mark(1, 1)])
        self.assertFalse(await self.db.library.deleted_in_season(SHOW, 1))

    async def test_a_new_delete_of_the_title_makes_the_ended_mark_live_again_and_a_refusal_takes_it_away_again(self) -> None:
        await self.matched()
        await self.marks.keep(await self.marks.write([film(), mark(1, 3)]))
        await self.marks.downloaded(GrabTarget(media_type=MediaType.MOVIE, media_id=FILM))
        await self.marks.downloaded(GrabTarget(media_type=MediaType.TV, media_id=SHOW, season=1, episode=3))
        self.assertEqual(await self.stored(), [])
        written = await self.marks.write([film(), mark(1, 3)])  # deleted again
        self.assertEqual(sorted(m.kind for m in written), ["episode", "movie"])  # reported as written
        self.assertEqual([(r[0], r[5]) for r in await self.stored()], [("episode", 1), ("movie", 1)])  # live, pending
        await self.marks.take_away(written)  # the job was refused
        self.assertEqual(await self.stored(), [])
        await self.marks.reconcile([film(), mark(1, 3)])  # and the daily look doesn't bring them back
        self.assertEqual(await self.stored(), [])

    async def test_a_mark_made_live_again_is_a_young_pending_one_the_start_up_look_leaves_alone(self) -> None:
        """Ended long ago, deleted again now: the job is still running (no group holds it yet), so the look right after
        must not take it away as a stale pending mark."""
        await self.marks.keep(await self.marks.write([film()]))
        await self.marks.take_away([film()])
        self.now = NOW + timedelta(days=10)
        await self.marks.write([film()])
        self.now += timedelta(minutes=5)
        await self.marks.reconcile([])
        self.assertEqual(await self.db.library.deleted_films(), frozenset({FILM}))

    async def test_ending_what_is_already_ended_changes_nothing(self) -> None:
        await self.marks.keep(await self.marks.write([film(), mark(1, 1)]))
        self.assertEqual(await self.db.library.unmark_deleted([film(), mark(1, 1)], now=NOW), 2)
        before = await self.db.fetch_all("SELECT ended_at FROM deleted_marks ORDER BY kind")
        self.assertEqual(await self.db.library.unmark_deleted([film(), mark(1, 1)], now=NOW + timedelta(days=1)), 0)
        self.assertEqual(await self.db.fetch_all("SELECT ended_at FROM deleted_marks ORDER BY kind"), before)

    async def test_ending_a_whole_season_twice_ends_it_once(self) -> None:
        await self.matched()
        await self.marks.keep(await self.marks.write([mark(1, 1), mark(1, 2)]))
        whole = DeletedMark(kind="episode", tmdb_id=TMDB, season=1, episode=None)
        self.assertEqual(await self.db.library.unmark_deleted([whole], now=NOW, season_pack=True), 2)
        self.assertEqual(await self.db.library.unmark_deleted([whole], now=NOW, season_pack=True), 0)
        await self.marks.keep(await self.marks.write([mark(1, 1)]))
        self.assertEqual(await self.db.library.unmark_download(SHOW, movie=False, season=1, episode=None, now=NOW), 1)
        self.assertEqual(await self.db.library.unmark_download(SHOW, movie=False, season=1, episode=None, now=NOW), 0)

    async def test_a_mark_that_is_live_is_not_reported_as_written_again(self) -> None:
        await self.marks.write([film()])
        self.assertEqual(await self.marks.write([film()]), [])

    async def test_a_mark_lost_by_a_database_restore_is_still_written_again(self) -> None:
        await self.matched()
        await self.marks.keep(await self.marks.write([mark(1, 1), mark(1, 2)]))
        await self.marks.take_away([mark(1, 1)])  # ended
        async with self.db.transaction() as conn:  # a restored backup that lacks episode 2's mark
            await conn.execute("DELETE FROM deleted_marks WHERE episode = 2")
        await self.marks.reconcile([mark(1, 1), mark(1, 2)])
        self.assertEqual([(r[4], r[5]) for r in await self.stored()], [(2, 0)])

    async def test_an_ended_mark_is_forgotten_after_the_longest_time_deleted_keeps_anything(self) -> None:
        await self.marks.keep(await self.marks.write([film()]))
        await self.marks.take_away([film()])
        self.now = NOW + ENDED_KEPT_FOR - timedelta(days=1)
        await self.marks.reconcile([])
        self.assertEqual(await self.ended(), 1)
        self.now = NOW + ENDED_KEPT_FOR + timedelta(days=1)
        await self.marks.reconcile([])
        self.assertEqual(await self.ended(), 0)

    async def ended(self) -> int:
        row = await self.db.fetch_one("SELECT COUNT(*) AS n FROM deleted_marks WHERE ended_at IS NOT NULL")
        return int(row["n"]) if row else 0


class ARestartTests(MarksCase):
    async def test_a_pending_mark_that_never_went_is_taken_away_after_an_hour_not_before(self) -> None:
        await self.matched()
        await self.marks.write([mark(1, 1), mark(1, 2)])
        self.now = NOW + PENDING_FOR - timedelta(minutes=1)
        self.assertEqual(await self.marks.reconcile([]), 0)
        self.assertEqual(len(await self.stored()), 2)
        self.now = NOW + PENDING_FOR + timedelta(minutes=1)
        self.assertEqual(await self.marks.reconcile([mark(1, 2)]), 1)
        self.assertEqual([(r[4], r[5]) for r in await self.stored()], [(2, 0)])

    async def test_a_settled_mark_stays_whatever_the_groups_hold(self) -> None:
        await self.matched()
        await self.marks.keep(await self.marks.write([film(), mark(1, 3)]))  # "deleted for good" later: no group
        self.now = NOW + timedelta(days=90)
        self.assertEqual(await self.marks.reconcile([]), 0)
        self.assertEqual(len(await self.stored()), 2)

    async def test_the_marks_of_every_group_are_written_again(self) -> None:
        """A database put back from a backup can have lost a mark."""
        await self.matched()
        await self.marks.reconcile([mark(1, 4), film()])
        self.assertEqual(len(await self.stored()), 2)
        self.assertTrue(all(row[5] == 0 for row in await self.stored()))


class NoLoopTests(unittest.TestCase):
    def test_a_pick_with_no_loop_running_is_only_ignored(self) -> None:
        DeletedMarks(object()).picked(GrabTarget(media_type=MediaType.MOVIE, media_id=FILM))  # type: ignore[arg-type]


if __name__ == "__main__":
    unittest.main()
