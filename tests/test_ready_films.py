"""A film leaves a person's followed list by itself once it is really ready
(app/services/ready_films.py; docs/companion/2026-12-28-remove-ready-films-contract.md)."""

from __future__ import annotations

import asyncio
import tempfile
import unittest
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from app.config import AppPaths
from app.database import Database
from app.models import (
    DownloadsOverview,
    DownloadState,
    DownloadRecord,
    MediaType,
    Movie,
    ProfileColour,
    Settings,
    WatchlistEntry,
)
from app.models.plex import PlexFilms
from app.services import Services
from app.services.journey import Download, OtherAudio, Sorting, Stuck, Title
from app.services.ready_films import ReadyFilms
from tests.test_journey import FILM_RELEASE, SORTED, JourneyCase, film_grab
from tests.test_journey import NOW as JOURNEY_NOW

NOW = datetime(2026, 12, 28, 12, 0, tzinfo=UTC)
ADDED = NOW - timedelta(days=3)  # put on the list
GRABBED = NOW - timedelta(days=2)  # fetched afterwards
LOGGER = "app.services.ready_films"


def ready(movie_id: int = 900, **fields: Any) -> Title:
    """The journey's title of a film that is ready: what the journey itself says of one."""
    base = Title(
        key=f"movie:{movie_id}",
        kind="movie",
        title="Glass Harbour (2026)",
        step="ready",
        group="done",
        at=GRABBED,
        movie_id=movie_id,
        in_library=True,
        found_at=GRABBED,
        settled=True,
    )
    return replace(base, **fields)


class FakeJourney:
    def __init__(self) -> None:
        self.found: list[Title] = []
        self.asked: list[int] = []

    async def titles(self, overview: DownloadsOverview, days: int) -> list[Title]:
        self.asked.append(days)
        return list(self.found)


class ReadyFilmsCase(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(self.tmp.cleanup)
        self.db = await Database.open(Path(self.tmp.name) / "library.db")
        self.addAsyncCleanup(self.db.close)
        await self.db.profiles.add("Sam", ProfileColour.GREEN, when=NOW)  # person 2
        self.journey = FakeJourney()
        self.overview: DownloadsOverview | None = DownloadsOverview()
        self.switched: tuple[int, ...] = (1,)  # who has it on
        self.library = True
        self.gone: set[int] = set()
        self.removed: list[tuple[int, int]] = []
        self.refuse: set[int] = set()
        self.films = self.watch()

    def watch(self) -> ReadyFilms:
        async def lists(person: int) -> list[WatchlistEntry]:
            return await self.db.watchlist.entries(profile_id=person)

        async def remove(movie_id: int, person: int) -> None:
            if movie_id in self.refuse:
                raise RuntimeError("the list is busy")
            self.removed.append((movie_id, person))
            await self.db.watchlist.remove(movie_id, profile_id=person)

        return ReadyFilms(
            self.journey,
            lambda: self.overview,
            people=lambda: self.switched,
            lists=lists,
            remove=remove,
            exists=lambda person: person not in self.gone,
            has_library=lambda: self.library,
        )

    async def put_on(
        self,
        movie_id: int = 900,
        *,
        person: int = 1,
        added: datetime = ADDED,
        grabbed: datetime | None = GRABBED,
    ) -> None:
        """A film on a person's list, and (once per film) a grab of it in the history."""
        movie = Movie(id=movie_id, title=f"Film {movie_id}")
        await self.db.watchlist.add(movie, profile_id=person, auto_download=False, when=added)
        if grabbed is not None:
            await self.db.history.add(
                DownloadRecord(
                    media_type=MediaType.MOVIE,
                    media_id=movie_id,
                    release_title=f"Film.{movie_id}.1080p",
                    downloaded_at=grabbed,
                )
            )

    async def on_list(self, person: int = 1) -> set[int]:
        return {entry.movie_id for entry in await self.db.watchlist.entries(profile_id=person)}


class RemovalTests(ReadyFilmsCase):
    async def test_a_ready_film_leaves_the_list(self) -> None:
        await self.put_on()
        self.journey.found = [ready()]
        self.assertEqual(await self.films.check(), 1)
        self.assertEqual(self.removed, [(900, 1)])
        self.assertEqual(await self.on_list(), set())

    async def test_it_is_off_for_everyone_until_someone_switches_it_on(self) -> None:
        self.switched = ()
        await self.put_on()
        self.journey.found = [ready()]
        self.assertEqual(await self.films.check(), 0)
        self.assertEqual((self.removed, self.journey.asked), ([], []))  # not even looked at

    async def test_only_the_lists_of_people_who_have_it_on_lose_the_film(self) -> None:
        await self.put_on(person=1)
        await self.put_on(person=2, grabbed=None)  # the same film, the same grab
        self.journey.found = [ready()]
        await self.films.check()
        self.assertEqual(self.removed, [(900, 1)])
        self.assertEqual(await self.on_list(2), {900})

    async def test_every_person_who_has_it_on_loses_it_from_their_own_list(self) -> None:
        self.switched = (1, 2)
        await self.put_on(person=1)
        await self.put_on(person=2, grabbed=None)
        self.journey.found = [ready()]
        await self.films.check()
        self.assertEqual(sorted(self.removed), [(900, 1), (900, 2)])

    async def test_a_film_that_was_grabbed_before_it_was_put_on_the_list_stays(self) -> None:
        await self.put_on(added=NOW - timedelta(hours=1))  # grabbed two days ago
        self.journey.found = [ready()]
        self.assertEqual(await self.films.check(), 0)
        self.assertEqual(await self.on_list(), {900})

    async def test_the_journeys_own_grab_time_counts_too(self) -> None:
        """The history's latest grab is only the first look: the title's grab decides."""
        await self.put_on()
        self.journey.found = [ready(found_at=ADDED - timedelta(hours=1))]
        self.assertEqual(await self.films.check(), 0)
        self.journey.found = [ready(found_at=None)]
        self.assertEqual(await self.films.check(), 0)

    async def test_a_film_put_back_by_hand_stays_until_a_new_download_is_ready(self) -> None:
        await self.put_on()
        self.journey.found = [ready()]
        await self.films.check()
        self.assertEqual(await self.on_list(), set())
        back = NOW - timedelta(hours=2)  # put back on the list, the old grab behind it
        await self.put_on(added=back, grabbed=None)
        self.assertEqual(await self.films.check(), 0)
        self.assertEqual(await self.on_list(), {900})
        fetched = NOW - timedelta(hours=1)  # fetched again, and that one is ready
        await self.db.history.add(
            DownloadRecord(
                media_type=MediaType.MOVIE,
                media_id=900,
                release_title="Film.900.2160p",
                downloaded_at=fetched,
            )
        )
        self.journey.found = [ready(found_at=fetched)]
        self.assertEqual(await self.films.check(), 1)
        self.assertEqual(await self.on_list(), set())

    async def test_a_film_that_was_never_fetched_stays_and_nothing_is_looked_up(self) -> None:
        await self.put_on(grabbed=None)
        self.journey.found = [ready()]
        self.assertEqual(await self.films.check(), 0)
        self.assertEqual(self.journey.asked, [])

    async def test_a_film_the_journey_does_not_know_stays(self) -> None:
        await self.put_on()
        self.journey.found = [ready(901)]
        self.assertEqual(await self.films.check(), 0)

    async def test_what_is_not_ready_stays(self) -> None:
        stuck = Stuck("other_audio", "It starts in Italian.", "choose")
        one = Download(row="grab:1", grab_id=1, state="downloading", progress=0.1, found_at=GRABBED)
        not_ready: dict[str, Title] = {
            "downloading": ready(step="downloading", group="busy", settled=False),
            "waiting to be sorted": ready(step="sorting", group="busy", settled=False),
            "MediaForge needs a choice": ready(
                step="sorting",
                group="needs_you",
                settled=False,
                stuck=Stuck("choose_match", "MediaForge isn't sure.", "match"),
            ),
            "another language": ready(
                group="needs_you", stuck=stuck, other_audio=OtherAudio("it", False, 1)
            ),
            "the program has a problem": ready(
                step="downloading", group="needs_you", settled=False,
                stuck=Stuck("program", "A problem.", "choose"),
            ),
            "given up": ready(
                step="looking", group="needs_you", settled=False,
                stuck=Stuck("gave_up", "No good release.", "choose"),
            ),
            "refused": ready(
                step="looking", group="needs_you", settled=False,
                stuck=Stuck("refused", "It held a program.", "choose"),
            ),
            "still being looked for": ready(step="looking", group="busy", settled=False),
            "being added to the library": ready(step="adding", group="busy", in_library=False),
            "not sorted or finished yet": ready(settled=False),
            "a second download under way": ready(downloads=(one, replace(one, grab_id=2))),
            "a stuck mark without a step": ready(stuck=Stuck("stalled_again", "Trying another.")),
            "not a film": ready(kind="task"),
        }
        await self.put_on()
        for name, title in not_ready.items():
            with self.subTest(name):
                self.journey.found = [title]
                self.assertEqual(await self.films.check(), 0)
                self.assertEqual(await self.on_list(), {900})

    async def test_with_a_library_the_library_has_to_have_it(self) -> None:
        await self.put_on()
        self.journey.found = [ready(in_library=False)]
        self.assertEqual(await self.films.check(), 0)
        self.assertEqual(await self.on_list(), {900})
        self.journey.found = [ready(in_library=True)]
        self.assertEqual(await self.films.check(), 1)

    async def test_without_a_library_a_settled_film_is_enough(self) -> None:
        self.library = False
        await self.put_on()
        self.journey.found = [ready(in_library=False, settled=False)]
        self.assertEqual(await self.films.check(), 0)
        self.journey.found = [ready(in_library=False)]
        self.assertEqual(await self.films.check(), 1)

    async def test_nothing_is_taken_off_before_the_first_check_of_the_downloads(self) -> None:
        await self.put_on()
        self.overview = None
        self.journey.found = [ready()]
        self.assertEqual(await self.films.check(), 0)
        self.assertEqual(await self.on_list(), {900})

    async def test_a_person_who_is_gone_is_skipped(self) -> None:
        self.switched = (1, 2)
        self.gone = {2}
        await self.put_on(person=2)
        self.journey.found = [ready()]
        self.assertEqual(await self.films.check(), 0)

    async def test_a_film_that_fails_to_go_does_not_hold_the_others_back(self) -> None:
        await self.put_on(900)
        await self.put_on(901)
        self.refuse = {900}
        self.journey.found = [ready(900), ready(901)]
        with self.assertLogs(LOGGER, "WARNING") as logged:
            self.assertEqual(await self.films.check(), 1)
        self.assertEqual(await self.on_list(), {900})
        self.assertNotIn("900", " ".join(logged.output))  # no ids of films or people
        self.assertNotIn("Film", " ".join(logged.output))

    async def test_after_a_restart_what_got_ready_while_it_was_closed_goes(self) -> None:
        await self.put_on()
        self.journey.found = [ready()]
        self.films = self.watch()  # nothing remembered: the lists and the history say it all
        self.assertEqual(await self.films.check(), 1)

    async def test_switching_it_off_again_takes_nothing_else(self) -> None:
        await self.put_on(900)
        await self.put_on(901)
        self.journey.found = [ready(900)]
        await self.films.check()
        self.switched = ()
        self.journey.found = [ready(901)]
        self.assertEqual(await self.films.check(), 0)
        self.assertEqual(await self.on_list(), {901})


class HearingTests(ReadyFilmsCase):
    async def test_heard_runs_one_check_at_a_time(self) -> None:
        await self.put_on()
        self.journey.found = [ready()]
        self.films.heard(DownloadsOverview())
        self.films.heard(DownloadsOverview())
        await self.films.settle()
        self.assertEqual(self.removed, [(900, 1)])

    async def test_an_event_with_nothing_to_look_at_yet_does_not_stop_the_next_one(self) -> None:
        await self.put_on()
        self.overview = None
        self.films.heard()
        await self.films.settle()
        self.overview = DownloadsOverview()
        self.journey.found = [ready()]
        self.films.heard()
        await self.films.settle()
        self.assertEqual(self.removed, [(900, 1)])

    async def test_switching_it_on_checks_at_once(self) -> None:
        self.switched = ()
        self.films = self.watch()
        await self.put_on()
        self.journey.found = [ready()]
        self.switched = (1,)
        self.films.on_settings(Settings(remove_ready_films=(1,)))
        await self.films.settle()
        self.assertEqual(self.removed, [(900, 1)])

    async def test_a_person_added_to_it_checks_but_switching_off_or_other_changes_do_not(self) -> None:
        self.films.on_settings(Settings(remove_ready_films=(1,)))  # as it was: nothing new
        self.films.on_settings(Settings(remove_ready_films=(1,), calendar_only_watchlist=(1,)))
        self.switched = ()
        self.films.on_settings(Settings(remove_ready_films=()))  # switched off
        await self.films.settle()
        self.assertEqual(self.journey.asked, [])
        await self.put_on(person=2)
        self.switched = (2,)
        self.films.on_settings(Settings(remove_ready_films=(2,)))
        await self.films.settle()
        self.assertEqual(self.journey.asked, [30])  # a month: what the Downloads page lists


class LiveJourneyTests(JourneyCase):
    """The cases the owner worried about, over the real journey: its "ready" is the only truth."""

    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        self.entries: tuple[Any, ...] = ()
        self.removed: list[int] = []
        added = JOURNEY_NOW - timedelta(days=3)
        self.on_the_list = [
            WatchlistEntry(
                movie=Movie(id=900, title="Glass Harbour"),
                added_at=added,
                downloaded=True,
                downloaded_at=JOURNEY_NOW - timedelta(days=1),
            )
        ]

        async def lists(person: int) -> list[WatchlistEntry]:
            return list(self.on_the_list)

        async def remove(movie_id: int, person: int) -> None:
            self.removed.append(movie_id)

        self.films = ReadyFilms(
            self.journey,
            lambda: DownloadsOverview(entries=self.entries, synced=True),
            people=lambda: (1,),
            lists=lists,
            remove=remove,
            exists=lambda person: True,
            has_library=lambda: self.had.has_library,
        )

    async def gone_after(self, *entries: Any) -> bool:
        self.entries = entries
        self.removed.clear()
        await self.films.check()
        return self.removed == [900]

    def moved(self, **fields: Any) -> Any:
        return film_grab(**fields).model_copy(update={"moved_to": SORTED})

    async def test_a_new_film_goes_once_it_is_sorted_and_the_library_has_it(self) -> None:
        self.assertFalse(await self.gone_after(self.moved(when=JOURNEY_NOW - timedelta(days=1))))
        self.had.films = PlexFilms(tmdb=frozenset({900}))
        self.assertTrue(await self.gone_after(self.moved(when=JOURNEY_NOW - timedelta(days=1))))

    async def test_a_film_that_is_downloading_never_goes(self) -> None:
        self.had.films = PlexFilms(tmdb=frozenset({900}))
        for state in (DownloadState.DOWNLOADING, DownloadState.WAITING, DownloadState.PENDING):
            with self.subTest(state=state):
                self.assertFalse(await self.gone_after(film_grab(state=state)))

    async def test_an_upgrade_waits_for_the_new_download_not_the_old_copy(self) -> None:
        """In the library from the start: "in the library" says nothing about the new download."""
        self.had.films = PlexFilms(tmdb=frozenset({900}))
        yesterday = JOURNEY_NOW - timedelta(days=1)
        # Downloading, paused, never picked up, lost to the program: the film stays.
        for state in (
            DownloadState.DOWNLOADING,
            DownloadState.STOPPED,
            DownloadState.PROBLEM,
            DownloadState.NOT_FOUND,
            DownloadState.UNKNOWN,
        ):
            with self.subTest(state=state):
                self.assertFalse(await self.gone_after(film_grab(state=state, when=yesterday)))
        # Finished a moment ago, not sorted yet: MediaForge has not had its turn.
        self.assertFalse(await self.gone_after(film_grab()))
        # Sorted: it goes. Or a day has passed with nothing to sort it (no rule moves it).
        self.assertTrue(await self.gone_after(self.moved()))
        self.assertTrue(await self.gone_after(film_grab(when=JOURNEY_NOW - timedelta(days=2))))

    async def test_a_film_waiting_in_mediaforge_stays(self) -> None:
        self.had.films = PlexFilms(tmdb=frozenset({900}))
        self.sorting = [
            Sorting(
                title="Glass Harbour", season=None, episode=None, names=(FILM_RELEASE, "x"),
                needs="match", message="", item_id=4, path_key="abc",
            )
        ]
        self.assertFalse(await self.gone_after(film_grab(when=JOURNEY_NOW - timedelta(days=2))))
        self.sorting[0] = replace(self.sorting[0], needs="working")
        self.assertFalse(await self.gone_after(film_grab(when=JOURNEY_NOW - timedelta(days=2))))

    async def test_a_newer_download_that_is_not_ready_holds_the_film(self) -> None:
        self.had.films = PlexFilms(tmdb=frozenset({900}))
        old = self.moved(grab_id=2, when=JOURNEY_NOW - timedelta(days=2))
        new = film_grab(grab_id=3, state=DownloadState.DOWNLOADING, when=JOURNEY_NOW - timedelta(hours=1))
        self.assertFalse(await self.gone_after(old, new))

    async def test_without_a_library_it_goes_once_sorted_or_after_a_day(self) -> None:
        self.had.has_library = False
        self.assertFalse(await self.gone_after(film_grab()))
        self.assertTrue(await self.gone_after(self.moved()))
        self.assertTrue(await self.gone_after(film_grab(when=JOURNEY_NOW - timedelta(days=2))))

    async def test_a_film_grabbed_before_it_was_listed_stays(self) -> None:
        self.had.films = PlexFilms(tmdb=frozenset({900}))
        self.on_the_list[0] = self.on_the_list[0].model_copy(
            update={"added_at": JOURNEY_NOW - timedelta(hours=1)}
        )
        self.assertFalse(await self.gone_after(self.moved(when=JOURNEY_NOW - timedelta(days=2))))


class WiringTests(unittest.IsolatedAsyncioTestCase):
    """The real services: what carries it (no loop of its own), in the window and the server alike."""

    async def asyncSetUp(self) -> None:
        asyncio.get_running_loop().slow_callback_duration = 1.0  # httpx loads its CA bundle
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(self.tmp.cleanup)
        self.services = await Services.create(AppPaths(Path(self.tmp.name)))
        self.addAsyncCleanup(self.services.aclose)
        self.me = self.services.profiles.current_id
        self.journey = FakeJourney()
        self.journey.found = [ready()]
        self.services.ready_films._journey = self.journey

    async def put_on(self, person: int) -> None:
        db = self.services._db
        await db.watchlist.add(
            Movie(id=900, title="Glass Harbour"), profile_id=person, auto_download=False, when=ADDED
        )
        if not await db.history.listed(5):
            await db.history.add(
                DownloadRecord(
                    media_type=MediaType.MOVIE, media_id=900, release_title="x", downloaded_at=GRABBED
                )
            )

    async def on_list(self, person: int) -> bool:
        return await self.services._db.watchlist.entry(900, profile_id=person) is not None

    def checked(self) -> None:
        """The downloads were checked (what the loop does every few minutes)."""
        self.services.download_status._raw = DownloadsOverview()
        self.services.download_status._publish()

    async def test_switching_it_on_clears_what_is_ready_already(self) -> None:
        await self.put_on(self.me)
        self.checked()
        await self.services.ready_films.settle()
        self.assertTrue(await self.on_list(self.me))  # off: nothing happened
        await self.services.settings.update(remove_ready_films=(self.me,))
        await self.services.ready_films.settle()
        self.assertFalse(await self.on_list(self.me))

    async def test_a_check_of_the_downloads_does_it_whatever_the_automatic_downloads_do(self) -> None:
        await self.services.settings.update(
            remove_ready_films=(self.me,), auto_paused_until=datetime(2100, 1, 1, tzinfo=UTC)
        )
        await self.put_on(self.me)
        self.checked()
        await self.services.ready_films.settle()
        self.assertFalse(await self.on_list(self.me))

    async def test_a_change_in_the_library_does_it_too(self) -> None:
        await self.services.settings.update(remove_ready_films=(self.me,))
        await self.put_on(self.me)
        self.services.download_status.latest = DownloadsOverview()
        self.services.notices.post("library_changed")
        await self.services.ready_films.settle()
        self.assertFalse(await self.on_list(self.me))

    async def test_it_works_for_a_person_who_is_not_the_one_selected_and_the_apps_hear(self) -> None:
        sam = await self.services.profiles.add("Sam", self.services.profiles.current.colour)
        await self.services.settings.update(remove_ready_films=(sam.id,))
        await self.put_on(sam.id)
        await self.put_on(self.me)
        before = len(self.services.notices.of_kind("watchlist_changed"))
        self.checked()
        await self.services.ready_films.settle()
        self.assertFalse(await self.on_list(sam.id))
        self.assertTrue(await self.on_list(self.me))  # theirs was not switched on
        self.assertGreater(len(self.services.notices.of_kind("watchlist_changed")), before)

    async def test_the_selected_persons_list_in_memory_follows(self) -> None:
        await self.services.settings.update(remove_ready_films=(self.me,))
        await self.put_on(self.me)
        await self.services.watchlist.load()
        self.assertTrue(self.services.watchlist.contains(900))
        self.checked()
        await self.services.ready_films.settle()
        self.assertFalse(self.services.watchlist.contains(900))


if __name__ == "__main__":
    unittest.main()
