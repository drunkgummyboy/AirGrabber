"""The download journey (app/services/journey.py): one title per episode, season or film of the
last days with its step, built over fakes of everything it reads."""

from __future__ import annotations

import tempfile
import unittest
from collections.abc import Sequence
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

from app.database import Database
from app.models import (
    CalendarEntry,
    DownloadEntry,
    DownloadRecord,
    DownloadsOverview,
    DownloadState,
    Episode,
    GivenUp,
    MediaType,
    Movie,
    ProfileColour,
    QueuedItem,
    Recognised,
    RemoteTask,
    Show,
    TaskEntry,
    WatchlistEntry,
)
from app.models.downloads import MovedTo, QueueState
from app.models.plex import PlexFilms
from app.services.phone.downloads import given_key
from app.services.audio_flags import AudioFlags
from app.services.journey import Journey, Sorting, Title, counts
from app.services.journey_dismissed import JourneyDismissed
from app.services.notices import Notice
from app.services.stuck_downloads import StuckWatch

NOW = datetime(2026, 12, 13, 12, 0, tzinfo=UTC)
RUSH = Show(id=7, name="Gold Rush", poster_url="https://static.tvmaze.com/7.jpg")
RELEASE = "Gold.Rush.S17E08.1080p.WEB.h264-EDITH"
FILM_RELEASE = "Glass.Harbour.2026.1080p.WEB-DL"
SORTED = MovedTo(folder="x", shown=("Films", "Glass Harbour"))


def episode(number: int = 8, *, episode_id: int = 1708, aired: date = date(2026, 12, 11),
            season: int = 17) -> Episode:
    return Episode(
        id=episode_id, show_id=7, season=season, number=number, name="Ep",
        air_date=aired, airstamp=datetime(aired.year, aired.month, aired.day, 2, tzinfo=UTC),
    )


def grab(
    grab_id: int = 1,
    state: DownloadState = DownloadState.DOWNLOADING,
    *,
    number: int | None = 8,
    season: int = 17,
    when: datetime = NOW - timedelta(hours=2),
    progress: float | None = 0.42,
    release: str = RELEASE,
    moved: bool = False,
    task: bool = True,
) -> DownloadEntry:
    remote = RemoteTask(
        name=release, state=state, progress=progress or 0.0, task_id="abc", eta_s=180
    )
    return DownloadEntry(
        record=DownloadRecord(
            id=grab_id, media_type=MediaType.TV, media_id=7, season=season, episode=number,
            release_title=release, downloaded_at=when,
        ),
        title=f"Gold Rush S{season:02d}E{number:02d}" if number else f"Gold Rush Season {season}",
        show=RUSH,
        state=state,
        progress=progress,
        task=remote if task else None,
        moved_to=MovedTo(folder="x", shown=("Series", "Gold Rush")) if moved else None,
    )


def film_grab(grab_id: int = 2, state: DownloadState = DownloadState.READY, *,
              when: datetime = NOW - timedelta(hours=1)) -> DownloadEntry:
    return DownloadEntry(
        record=DownloadRecord(
            id=grab_id, media_type=MediaType.MOVIE, media_id=900, release_title=FILM_RELEASE,
            downloaded_at=when,
        ),
        title="Glass Harbour (2026)",
        state=state,
        progress=1.0,
    )


class FakeSchedule:
    def __init__(self) -> None:
        self.looking: list[tuple[CalendarEntry, int, datetime | None]] = []
        self.follows: dict[int, tuple[int, ...]] = {7: (1,)}
        self.asked: tuple[datetime, datetime] | None = None

    async def auto_looking(
        self, *, aired_from: datetime, aired_until: datetime
    ) -> list[tuple[CalendarEntry, int, datetime | None]]:
        self.asked = (aired_from, aired_until)
        return list(self.looking)

    async def followers(self) -> dict[int, tuple[int, ...]]:
        return dict(self.follows)

    async def get_show(self, show_id: int) -> Show | None:
        return RUSH if show_id == RUSH.id else None


class FakeHad:
    def __init__(self) -> None:
        self.has_library = True
        self.episode_ids: set[int] = set()
        self.stored = [episode()]
        self.films = PlexFilms()

    async def had_episodes(self, show_id: int) -> frozenset[int]:
        return frozenset(self.episode_ids)

    async def episodes(self, show_id: int) -> list[Episode]:
        return list(self.stored)

    async def plex_films(self) -> PlexFilms:
        return self.films


class FakeWatchlist:
    def __init__(self) -> None:
        self.entries: list[WatchlistEntry] = []
        self.on: dict[int, tuple[int, ...]] = {}

    async def films(self) -> list[WatchlistEntry]:
        return list(self.entries)

    async def owners(self) -> dict[int, tuple[int, ...]]:
        return dict(self.on)


class JourneyCase(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.schedule = FakeSchedule()
        self.had = FakeHad()
        self.watchlist = FakeWatchlist()
        self.given: list[GivenUp] = []
        self.queued: list[QueuedItem] = []
        self.sorting: list[Sorting] = []
        self.refused: list[Notice] = []
        self.film_posters: dict[int, str] = {}
        self.paused = False
        self.watch = StuckWatch(now=lambda: NOW)
        self.swap_hours = 6

        async def given_up() -> tuple[GivenUp, ...]:
            return tuple(self.given)

        async def refused() -> tuple[Notice, ...]:
            return tuple(self.refused)

        self.journey = Journey(
            schedule=self.schedule,
            had=self.had,
            watchlist=self.watchlist,
            given_up=given_up,
            queued=lambda: tuple(self.queued),
            sorting=lambda: tuple(self.sorting),
            refused=refused,
            auto_paused=lambda: self.paused,
            wait=lambda: timedelta(hours=6),
            now=lambda: NOW,
            stuck=self.watch,
            swap_hours=lambda: self.swap_hours,
            dismissed=JourneyDismissed(None, now=lambda: NOW),
            posters=lambda movie_id: self.film_posters.get(movie_id),
        )

    async def titles(self, *entries: DownloadEntry, days: int = 7, **more: Any) -> list[Title]:
        return await self.journey.titles(
            DownloadsOverview(entries=entries, synced=True, **more), days
        )

    async def one(self, *entries: DownloadEntry, **more: Any) -> Title:
        found = await self.titles(*entries, **more)
        self.assertEqual(len(found), 1, [title.key for title in found])
        return found[0]


class GrabTests(JourneyCase):
    async def test_a_download_shows_progress_time_left_and_who_it_is_for(self) -> None:
        title = await self.one(grab())
        self.assertEqual((title.key, title.kind), ("episode:7:17:8", "episode"))
        self.assertEqual((title.step, title.group, title.stuck), ("downloading", "busy", None))
        self.assertEqual((title.progress, title.time_left_s), (0.42, 180))
        self.assertEqual(title.people, (1,))
        self.assertEqual(title.row, "grab:1")

    async def test_two_people_following_make_one_row_with_both(self) -> None:
        self.schedule.follows = {7: (1, 2)}
        self.assertEqual((await self.one(grab())).people, (1, 2))

    async def test_the_newest_grab_of_a_title_wins(self) -> None:
        old = grab(1, DownloadState.PROBLEM, when=NOW - timedelta(days=2))
        new = grab(2, when=NOW - timedelta(minutes=5))
        title = await self.one(new, old)
        self.assertEqual((title.row, title.step, title.stuck), ("grab:2", "downloading", None))

    async def test_grabs_older_than_the_days_asked_are_left_out(self) -> None:
        old = grab(when=NOW - timedelta(days=9), state=DownloadState.READY)
        self.assertEqual(await self.titles(old), [])
        self.assertEqual(len(await self.titles(old, days=10)), 1)

    async def test_an_old_grab_still_downloading_stays(self) -> None:
        self.assertEqual(len(await self.titles(grab(when=NOW - timedelta(days=9)))), 1)

    async def test_what_the_program_says_is_wrong(self) -> None:
        for state, code, action in (
            (DownloadState.PROBLEM, "program", "choose"),
            (DownloadState.STOPPED, "paused", "resume"),
            (DownloadState.NOT_FOUND, "not_started", "choose"),
        ):
            with self.subTest(state=state):
                title = await self.one(grab(state=state))
                assert title.stuck is not None
                self.assertEqual((title.stuck.code, title.stuck.action), (code, action))
                self.assertEqual((title.step, title.group), ("downloading", "needs_you"))

    async def test_sent_but_not_picked_up_yet_is_found(self) -> None:
        title = await self.one(grab(state=DownloadState.PENDING, progress=None, task=False))
        self.assertEqual((title.step, title.group), ("found", "busy"))

    async def test_no_progress_to_be_had_is_busy_for_a_day_only(self) -> None:
        fresh = await self.one(grab(state=DownloadState.UNKNOWN, progress=None, task=False))
        self.assertEqual((fresh.step, fresh.group, fresh.progress), ("downloading", "busy", None))
        old = await self.one(
            grab(state=DownloadState.UNKNOWN, progress=None, task=False,
                 when=NOW - timedelta(days=2))
        )
        self.assertEqual((old.step, old.group), ("downloading", "other"))

    async def test_a_season_pack_is_one_row(self) -> None:
        title = await self.one(grab(number=None, release="Gold.Rush.S17.1080p"))
        self.assertEqual((title.key, title.kind, title.episode), ("season:7:17", "season", None))

    async def test_a_task_added_in_the_program_is_a_row_too(self) -> None:
        task = TaskEntry(
            task=RemoteTask(name="Linux.iso", state=DownloadState.DOWNLOADING, progress=0.5,
                            task_id="zz"),
            title="Linux.iso",
        )
        title = await self.one(tasks=(task,))
        self.assertEqual((title.key, title.kind, title.row), ("task:zz", "task", "task:zz"))
        self.assertEqual((title.step, title.people), ("downloading", ()))


class FilmPosterTests(JourneyCase):
    """A film that isn't on the watchlist still gets its picture (`posters`: FilmPosters.of)."""

    async def test_a_film_off_the_watchlist_gets_the_poster_this_pc_knows(self) -> None:
        self.film_posters[900] = "https://image.tmdb.org/t/p/w342/found.jpg"
        title = await self.one(film_grab())
        self.assertEqual(title.poster_url, "https://image.tmdb.org/t/p/w342/found.jpg")

    async def test_without_one_known_yet_there_is_none_and_the_answer_does_not_wait(self) -> None:
        self.assertIsNone((await self.one(film_grab())).poster_url)
        self.film_posters[900] = "https://image.tmdb.org/t/p/w342/found.jpg"  # the next answer
        self.assertIsNotNone((await self.one(film_grab())).poster_url)

    async def test_the_watchlist_poster_comes_first(self) -> None:
        self.watchlist.entries = [WatchlistEntry(
            movie=Movie(id=900, title="Glass Harbour", poster_path="/g.jpg"), added_at=NOW)]
        self.film_posters[900] = "https://image.tmdb.org/t/p/w342/other.jpg"
        title = await self.one(film_grab())
        self.assertEqual(title.poster_url, "https://image.tmdb.org/t/p/w342/g.jpg")

    async def test_a_task_recognised_as_a_film_gets_it_too(self) -> None:
        self.film_posters[900] = "https://image.tmdb.org/t/p/w342/found.jpg"
        task = TaskEntry(
            task=RemoteTask(name="Glass.Harbour.2026", state=DownloadState.DOWNLOADING,
                            progress=0.5, task_id="zz"),
            title="Glass Harbour (2026)", recognised=Recognised(name="Glass Harbour", movie_id=900),
        )
        title = await self.one(tasks=(task,))
        self.assertEqual((title.kind, title.movie_id), ("task", 900))
        self.assertEqual(title.poster_url, "https://image.tmdb.org/t/p/w342/found.jpg")

    async def test_a_show_is_not_given_a_film_poster(self) -> None:
        self.film_posters[7] = "https://image.tmdb.org/t/p/w342/found.jpg"  # a TVMaze id by chance
        self.assertIsNone((await self.one(grab())).poster_url)


class AfterDownloadTests(JourneyCase):
    async def test_in_the_library_is_ready(self) -> None:
        self.had.episode_ids = {1708}
        title = await self.one(grab(state=DownloadState.READY))
        self.assertEqual((title.step, title.group, title.in_library), ("ready", "done", True))

    async def test_downloaded_but_not_seen_yet_is_adding_for_a_day(self) -> None:
        fresh = await self.one(grab(state=DownloadState.READY, moved=True))
        self.assertEqual((fresh.step, fresh.group, fresh.in_library), ("adding", "busy", False))
        old = await self.one(grab(state=DownloadState.READY, when=NOW - timedelta(days=2)))
        self.assertEqual((old.step, old.group, old.in_library), ("ready", "done", False))

    async def test_without_a_library_downloaded_is_ready(self) -> None:
        self.had.has_library = False
        title = await self.one(grab(state=DownloadState.READY))
        self.assertEqual((title.step, title.in_library), ("ready", False))

    async def test_a_season_is_in_the_library_once_every_aired_episode_is(self) -> None:
        self.had.stored = [episode(1, episode_id=1), episode(2, episode_id=2),
                           episode(3, episode_id=3, aired=date(2026, 12, 20))]
        self.had.episode_ids = {1}
        pack = grab(state=DownloadState.READY, number=None, release="Gold.Rush.S17")
        self.assertEqual((await self.one(pack)).step, "adding")
        self.had.episode_ids = {1, 2}
        self.assertEqual((await self.one(pack)).step, "ready")

    async def test_a_film_is_ready_once_the_library_has_it(self) -> None:
        self.watchlist.on = {900: (2,)}
        self.assertEqual((await self.one(film_grab())).step, "adding")
        self.had.films = PlexFilms(tmdb=frozenset({900}))
        title = await self.one(film_grab())
        self.assertEqual((title.step, title.movie_id, title.people), ("ready", 900, (2,)))

    async def test_a_finished_download_is_settled_once_sorted_or_after_its_day(self) -> None:
        self.had.has_library = False
        fresh = await self.one(film_grab())  # finished an hour ago, nothing has moved it
        self.assertEqual((fresh.step, fresh.settled), ("ready", False))
        moved = await self.one(film_grab().model_copy(update={"moved_to": SORTED}))
        self.assertEqual((moved.step, moved.settled), ("ready", True))
        old = await self.one(film_grab(when=NOW - timedelta(days=2)))
        self.assertEqual((old.step, old.settled), ("ready", True))

    async def test_the_programs_own_finish_time_starts_the_day(self) -> None:
        self.had.has_library = False
        task = RemoteTask(name=FILM_RELEASE, state=DownloadState.READY, progress=1.0,
                          completed_at=NOW - timedelta(hours=1))
        slow = film_grab(when=NOW - timedelta(days=3)).model_copy(update={"task": task})
        title = await self.one(slow)  # grabbed days ago, finished an hour ago
        self.assertEqual((title.step, title.settled), ("ready", False))

    async def test_a_film_the_library_has_is_not_settled_by_an_unfinished_download(self) -> None:
        """An upgrade: the library has the film from the start, so "ready" says nothing yet."""
        self.had.films = PlexFilms(tmdb=frozenset({900}))
        for state in (DownloadState.UNKNOWN, DownloadState.NOT_FOUND, DownloadState.DOWNLOADING):
            with self.subTest(state=state):
                title = await self.one(film_grab(state=state, when=NOW - timedelta(days=2)))
                self.assertFalse(title.settled)
        finished = await self.one(film_grab(when=NOW - timedelta(days=2)))
        self.assertEqual((finished.step, finished.in_library, finished.settled), ("ready", True, True))

    async def test_mediaforge_waiting_for_a_choice(self) -> None:
        self.sorting = [Sorting(title="gold rush", season=17, episode=8, names=("x", "y"),
                                needs="match", message="", item_id=4, path_key="abc")]
        title = await self.one(grab(state=DownloadState.READY))
        assert title.stuck is not None
        self.assertEqual((title.step, title.group), ("sorting", "needs_you"))
        self.assertEqual((title.stuck.code, title.stuck.action), ("choose_match", "match"))
        self.assertEqual(title.match, (4, "abc"))

    async def test_mediaforge_is_matched_by_the_release_name(self) -> None:
        self.sorting = [Sorting(title="", season=None, episode=None, names=(FILM_RELEASE, "Down"),
                                needs="pc", message="The name is taken.", item_id=5,
                                path_key="k")]
        title = await self.one(film_grab())
        assert title.stuck is not None
        self.assertEqual(
            (title.step, title.stuck.code, title.stuck.text),
            ("sorting", "sort_on_pc", "The name is taken."),
        )

    async def test_mediaforge_busy_with_it_is_not_stuck(self) -> None:
        self.sorting = [Sorting(title="Gold Rush", season=17, episode=8, names=("x", "y"),
                                needs="working", message="", item_id=4, path_key="abc")]
        title = await self.one(grab(state=DownloadState.READY))
        self.assertEqual((title.step, title.group, title.stuck), ("sorting", "busy", None))

    async def test_mediaforge_does_not_hold_back_what_is_still_downloading(self) -> None:
        self.sorting = [Sorting(title="Gold Rush", season=17, episode=8, names=(RELEASE, "y"),
                                needs="match", message="", item_id=4, path_key="abc")]
        self.assertEqual((await self.one(grab())).step, "downloading")


class OtherAudioTests(JourneyCase):
    """A sorted video that starts in a language nobody asked for (audio_flags.py)."""

    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        self.audio = AudioFlags(None)
        self.journey._audio = self.audio
        self.videos = [Path("Series") / f"Gold Rush S17E{number:02d}.mkv" for number in (8, 9)]

    def sorted_grab(self, *videos: Path, **values: Any) -> DownloadEntry:
        entry = grab(state=DownloadState.READY, **values)
        keys = tuple(AudioFlags.key(video) for video in videos or self.videos[:1])
        place = MovedTo(folder="x", shown=("Series", "Gold Rush"), videos=keys)
        return entry.model_copy(update={"moved_to": place})

    async def test_it_needs_the_person_with_choose_another(self) -> None:
        self.had.episode_ids = {1708}
        self.audio.heard(self.videos[0], "it", True)
        title = await self.one(self.sorted_grab())
        self.assertEqual((title.step, title.group, title.row), ("ready", "needs_you", "grab:1"))
        assert title.stuck is not None and title.other_audio is not None
        self.assertEqual(
            (title.stuck.code, title.stuck.text, title.stuck.action),
            ("other_audio", "It starts in Italian. English is in the file too.", "choose"),
        )
        self.assertEqual(
            (title.other_audio.language, title.other_audio.english, title.other_audio.count),
            ("it", True, 1),
        )
        self.assertTrue(title.in_library)

    async def test_without_english_it_says_so(self) -> None:
        self.audio.heard(self.videos[0], "cs", False)
        title = await self.one(self.sorted_grab())
        assert title.stuck is not None
        self.assertEqual(title.stuck.text, "It's in Czech, with no English sound.")

    async def test_a_season_pack_counts_its_videos(self) -> None:
        for video in self.videos:
            self.audio.heard(video, "it", True)
        title = await self.one(self.sorted_grab(*self.videos, number=None))
        assert title.stuck is not None and title.other_audio is not None
        self.assertEqual(title.other_audio.count, 2)
        self.assertEqual(
            title.stuck.text, "2 episodes start in Italian. English is in the files too."
        )

    async def test_a_sorted_video_that_is_fine_is_just_ready(self) -> None:
        self.had.episode_ids = {1708}
        title = await self.one(self.sorted_grab())
        self.assertEqual((title.group, title.stuck, title.other_audio), ("done", None, None))

    async def test_it_stays_however_old_until_chosen_or_kept(self) -> None:
        self.audio.heard(self.videos[0], "it", True)
        old = self.sorted_grab(when=NOW - timedelta(days=12))
        self.assertEqual((await self.one(old)).group, "needs_you")

    async def test_the_newer_grab_of_it_speaks(self) -> None:
        self.audio.heard(self.videos[0], "it", True)
        new = grab(2, when=NOW - timedelta(minutes=5))
        title = await self.one(new, self.sorted_grab())
        self.assertEqual((title.row, title.group, title.other_audio), ("grab:2", "busy", None))

    async def test_keeping_it_takes_the_flag_off(self) -> None:
        self.had.episode_ids = {1708}
        self.audio.heard(self.videos[0], "it", True)
        overview = DownloadsOverview(entries=(self.sorted_grab(),), synced=True)
        self.assertFalse(self.journey.keep_audio(overview, "grab:9"))
        self.assertTrue(self.journey.keep_audio(overview, "grab:1"))
        self.assertFalse(self.journey.keep_audio(overview, "grab:1"))  # kept already
        self.assertEqual((await self.one(*overview.entries)).group, "done")


class NotGrabbedTests(JourneyCase):
    def entry(self, number: int = 8, episode_id: int = 1708) -> CalendarEntry:
        return CalendarEntry(
            show=RUSH, episode=episode(number, episode_id=episode_id), is_tracked=True
        )

    async def test_a_search_that_found_nothing_says_so_with_the_next_try(self) -> None:
        self.schedule.looking = [(self.entry(), 2, NOW - timedelta(minutes=10))]
        title = await self.one()
        assert title.stuck is not None
        self.assertEqual((title.step, title.group), ("looking", "other"))
        self.assertEqual((title.stuck.code, title.stuck.action), ("no_release", "choose"))
        self.assertEqual(title.next_try, NOW + timedelta(minutes=20))
        self.assertEqual(title.people, (1,))
        assert self.schedule.asked is not None
        self.assertEqual(
            self.schedule.asked, (NOW - timedelta(days=7), NOW - timedelta(hours=6))
        )

    async def test_an_episode_not_tried_yet_is_looking_without_a_reason(self) -> None:
        self.schedule.looking = [(self.entry(), 0, None)]
        title = await self.one()
        self.assertEqual((title.step, title.stuck, title.next_try), ("looking", None, None))

    async def test_paused_automatic_downloads_say_so(self) -> None:
        self.paused = True
        self.schedule.looking = [(self.entry(), 1, NOW)]
        title = await self.one()
        assert title.stuck is not None
        self.assertEqual((title.stuck.code, title.next_try), ("auto_paused", None))

    async def test_a_watchlist_film_being_searched_for(self) -> None:
        movie = Movie(
            id=900, title="Glass Harbour", release_date=date(2026, 12, 1), poster_path="/g.jpg"
        )
        self.watchlist.entries = [
            WatchlistEntry(
                movie=movie, added_at=NOW - timedelta(days=40),
                digital_release=date(2026, 12, 1), tries=3,
                last_try=NOW - timedelta(hours=1),
            ),
            WatchlistEntry(  # not out yet: nothing to look for
                movie=Movie(id=901, title="Later"), added_at=NOW,
                digital_release=date(2027, 3, 1),
            ),
        ]
        self.watchlist.on = {900: (1, 2)}
        title = await self.one()
        self.assertEqual((title.key, title.title), ("movie:900", "Glass Harbour (2026)"))
        self.assertEqual((title.step, title.people), ("looking", (1, 2)))
        self.assertEqual(title.next_try, NOW + timedelta(hours=3))
        self.assertEqual(title.poster_url, "https://image.tmdb.org/t/p/w342/g.jpg")

    async def test_given_up_needs_you(self) -> None:
        self.given = [GivenUp(label="Gold Rush S17E08", tried_at=NOW - timedelta(days=1),
                              episode=self.entry())]
        title = await self.one()
        assert title.stuck is not None
        self.assertEqual((title.group, title.stuck.code), ("needs_you", "gave_up"))
        self.assertEqual(title.given_up, "episode:1708")  # the key the release chooser takes
        self.assertEqual(title.given_up, given_key(self.given[0]))  # the very one the routes build

    async def test_given_up_long_ago_still_needs_you(self) -> None:
        # Not limited to the days asked for: it stays until somebody chooses (2026-12-18).
        self.given = [GivenUp(label="x", tried_at=NOW - timedelta(days=30), episode=self.entry())]
        title = await self.one()
        assert title.stuck is not None
        self.assertEqual((title.group, title.stuck.code, title.at), ("needs_you", "gave_up", NOW - timedelta(days=30)))

    async def test_a_film_given_up_carries_its_key_for_the_chooser(self) -> None:
        film = Movie(id=900, title="Glass Harbour")
        self.given = [GivenUp(label="Glass Harbour (2026)", tried_at=NOW - timedelta(days=40), movie=film)]
        title = await self.one()
        self.assertEqual((title.key, title.given_up, title.group), ("movie:900", "movie:900", "needs_you"))
        self.assertEqual(title.given_up, given_key(self.given[0]))

    async def test_what_was_grabbed_since_settles_an_old_give_up(self) -> None:
        self.given = [GivenUp(label="x", tried_at=NOW - timedelta(days=30), episode=self.entry())]
        title = await self.one(grab())
        self.assertEqual((title.step, title.group, title.given_up), ("downloading", "busy", None))

    async def test_a_download_waiting_in_the_queue_is_found_not_looking(self) -> None:
        self.queued = [QueuedItem(key=(MediaType.MOVIE, 900, None, None),
                                  label="Glass Harbour (2026)", state=QueueState.WAITING)]
        title = await self.one()
        self.assertEqual((title.step, title.group, title.stuck), ("found", "busy", None))

    async def test_a_download_asked_for_is_looking(self) -> None:
        self.queued = [QueuedItem(key=(MediaType.MOVIE, 900, None, None),
                                  label="Glass Harbour (2026)", state=QueueState.RUNNING)]
        title = await self.one()
        self.assertEqual((title.step, title.group, title.stuck), ("looking", "busy", None))

    async def test_a_later_grab_replaces_the_search(self) -> None:
        self.schedule.looking = [(self.entry(), 2, NOW)]
        self.assertEqual((await self.one(grab())).step, "downloading")


class RefusedTests(JourneyCase):
    def refusal(self, at: datetime = NOW - timedelta(hours=1)) -> Notice:
        return Notice(
            1, at, "program_caught",
            {"title": "Gold Rush S17E08", "media_type": "tv", "media_id": 7, "season": 17,
             "episode": 8, "again": 1},
        )

    async def test_a_refused_release_being_replaced(self) -> None:
        self.refused = [self.refusal()]
        self.queued = [QueuedItem(key=(MediaType.TV, 7, 17, 8), label="Gold Rush S17E08")]
        title = await self.one()
        assert title.stuck is not None
        self.assertEqual((title.stuck.code, title.group), ("refused_again", "busy"))
        self.assertEqual((title.show, title.people), (RUSH, (1,)))

    async def test_a_refused_release_with_nothing_after_it(self) -> None:
        self.refused = [self.refusal()]
        title = await self.one()
        assert title.stuck is not None
        self.assertEqual(
            (title.key, title.step, title.stuck.code, title.group),
            ("episode:7:17:8", "looking", "refused", "needs_you"),
        )

    async def test_a_later_grab_settles_a_refusal(self) -> None:
        self.refused = [self.refusal(NOW - timedelta(hours=3))]
        self.assertIsNone((await self.one(grab())).stuck)

    async def test_a_refused_card_carries_the_key_to_send_it_away(self) -> None:
        self.refused = [self.refusal()]
        title = await self.one()
        self.assertEqual(title.stop_looking, "episode:7:17:8")

    async def test_a_replacement_on_its_way_has_nothing_to_stop(self) -> None:
        self.refused = [self.refusal()]
        self.queued = [QueuedItem(key=(MediaType.TV, 7, 17, 8), label="Gold Rush S17E08")]
        self.assertIsNone((await self.one()).stop_looking)
        self.assertFalse(await self.journey.stop_looking("episode:7:17:8"))
        self.assertEqual(len(await self.titles()), 1)

    async def test_stopping_looking_sends_the_card_away_for_good(self) -> None:
        self.refused = [self.refusal()]
        self.assertTrue(await self.journey.stop_looking("episode:7:17:8"))
        self.assertEqual(await self.titles(), [])
        self.assertFalse(await self.journey.stop_looking("episode:7:17:8"))  # nothing left
        self.assertFalse(await self.journey.stop_looking("episode:7:17:9"))

    async def test_a_new_refusal_of_the_title_brings_the_card_back(self) -> None:
        self.refused = [self.refusal()]
        await self.journey.stop_looking("episode:7:17:8")
        later = Notice(2, NOW + timedelta(hours=1), "program_caught", dict(self.refusal().values))
        self.refused = [later, *self.refused]
        self.assertEqual((await self.one()).stop_looking, "episode:7:17:8")

    async def test_it_leaves_the_follow_and_the_automatic_downloads_alone(self) -> None:
        self.refused = [self.refusal()]
        self.queued = []
        await self.journey.stop_looking("episode:7:17:8")
        self.assertEqual(self.schedule.follows, {7: (1,)})  # still followed by the same person
        self.assertEqual(self.watch.unreplaced(), ())


def still(grab_id: int = 1, hours: int = 2) -> DownloadEntry:
    """A grab whose task has had nothing for `hours`."""
    entry = grab(grab_id, progress=0.0)
    assert entry.task is not None
    task = entry.task.model_copy(update={"added_at": NOW - timedelta(hours=hours)})
    return entry.model_copy(update={"task": task})


class StalledTests(JourneyCase):
    def heard(self, *entries: DownloadEntry) -> list[DownloadEntry]:
        """What the swapper hears before the journey is asked."""
        return self.watch.stuck(
            DownloadsOverview(entries=entries, synced=True), self.swap_hours
        )

    async def test_a_still_download_says_since_when_and_when_it_is_swapped(self) -> None:
        self.heard(still())
        title = await self.one(still())
        self.assertTrue(title.watched)
        self.assertEqual(title.still_since, NOW - timedelta(hours=2))
        self.assertEqual(title.swap_at, NOW + timedelta(hours=4))
        self.assertEqual((title.swap_never, title.swaps_done), (None, 0))

    async def test_a_download_swapped_enough_needs_the_person(self) -> None:
        [due] = self.heard(still(hours=7))
        self.watch.gave_up(due)
        title = await self.one(still(hours=7))
        self.assertEqual((title.swap_never, title.group), ("tried_enough", "needs_you"))
        assert title.stuck is not None
        self.assertEqual((title.stuck.code, title.stuck.action), ("given_up", "choose"))

    async def test_swaps_off_says_so(self) -> None:
        self.swap_hours = 0
        self.heard(still())
        title = await self.one(still())
        self.assertEqual((title.swap_at, title.swap_never), (None, "swaps_off"))

    async def test_a_swap_being_searched_keeps_its_row(self) -> None:
        [due] = self.heard(still(hours=7))
        self.watch.removed(due)
        self.queued.append(QueuedItem(label="Gold Rush S17E08", key=(MediaType.TV, 7, 17, 8)))
        title = await self.one()
        self.assertEqual((title.step, title.group, title.swaps_done), ("looking", "busy", 1))
        assert title.stuck is not None
        self.assertEqual((title.stuck.code, title.stuck.action), ("stalled_again", None))

    async def test_between_removing_and_searching_it_is_still_there(self) -> None:
        self.heard(still(hours=7))
        title = await self.one()
        self.assertEqual((title.key, title.step, title.group),
                         ("episode:7:17:8", "looking", "busy"))

    async def test_the_new_release_shows_as_the_second_try(self) -> None:
        [due] = self.heard(still(hours=7))
        self.watch.removed(due)
        self.heard(grab(2, when=NOW))
        title = await self.one(grab(2, when=NOW))
        self.assertEqual((title.row, title.step, title.swaps_done), ("grab:2", "downloading", 1))

    async def test_no_other_release_needs_you(self) -> None:
        [due] = self.heard(still(hours=7))
        self.watch.removed(due)
        title = await self.one()
        self.assertEqual((title.group, title.people, title.swaps_done), ("needs_you", (1,), 1))
        assert title.stuck is not None
        self.assertEqual((title.stuck.code, title.stuck.action), ("no_release", "choose"))

    async def test_one_the_library_has_after_all_is_not_missed(self) -> None:
        [due] = self.heard(still(hours=7))
        self.watch.removed(due)
        self.had.episode_ids = {1708}
        self.assertEqual(await self.titles(), [])

    async def test_no_other_release_can_be_stopped_looking_for(self) -> None:
        [due] = self.heard(still(hours=7))
        self.watch.removed(due)
        title = await self.one()
        self.assertEqual(title.stop_looking, "episode:7:17:8")  # the key to send
        self.assertTrue(await self.journey.stop_looking("episode:7:17:8"))
        self.assertEqual(await self.titles(), [])  # the card is gone
        self.assertFalse(await self.journey.stop_looking("episode:7:17:8"))  # nothing left

    async def test_a_swap_still_being_made_has_nothing_to_stop(self) -> None:
        self.heard(still(hours=7))  # the old download is still in the program
        title = await self.one()
        self.assertIsNone(title.stop_looking)
        self.assertFalse(await self.journey.stop_looking("episode:7:17:8"))
        self.assertEqual((await self.one()).step, "looking")

    async def test_stopping_one_title_leaves_the_others_and_a_later_swap_alone(self) -> None:
        [due] = self.heard(still(hours=7))
        self.watch.removed(due)
        self.assertFalse(await self.journey.stop_looking("episode:7:17:9"))
        self.assertFalse(await self.journey.stop_looking("movie:7"))
        self.assertEqual((await self.one()).group, "needs_you")
        await self.journey.stop_looking("episode:7:17:8")
        self.heard(grab(2, when=NOW))  # a newer grab of the title later: an ordinary card
        title = await self.one(grab(2, when=NOW))
        self.assertEqual((title.row, title.step, title.stop_looking), ("grab:2", "downloading", None))


class SentAwayTests(unittest.TestCase):
    def test_it_is_kept_across_a_restart_and_lapses_after_a_week(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "gone.json"
            JourneyDismissed(path, now=lambda: NOW).drop("episode:7:17:8")
            again = JourneyDismissed(path, now=lambda: NOW)
            self.assertTrue(again.covers("episode:7:17:8", NOW - timedelta(hours=1)))
            self.assertFalse(again.covers("episode:7:17:8", NOW + timedelta(hours=1)))
            self.assertFalse(again.covers("movie:7", NOW - timedelta(hours=1)))
            JourneyDismissed(path, now=lambda: NOW + timedelta(days=8)).drop("movie:9")
            late = JourneyDismissed(path, now=lambda: NOW + timedelta(days=8))
            self.assertFalse(late.covers("episode:7:17:8", NOW - timedelta(hours=1)))

    def test_a_damaged_file_is_an_empty_list(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "gone.json"
            path.write_text("[not json", encoding="utf-8")
            self.assertFalse(JourneyDismissed(path, now=lambda: NOW).covers("movie:7", NOW))


class CountTests(JourneyCase):
    async def test_the_chips(self) -> None:
        self.had.episode_ids = {1708}
        done = grab(state=DownloadState.READY)
        busy = grab(2, number=9, release="Gold.Rush.S17E09")
        stuck = grab(3, DownloadState.PROBLEM, number=10, release="Gold.Rush.S17E10")
        found = await self.titles(done, busy, stuck)
        self.assertEqual(
            counts(found, NOW), {"all": 3, "busy": 1, "needs_you": 1, "done_today": 1}
        )


class QueryTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        folder = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(folder.cleanup)
        self.db = await Database.open(Path(folder.name) / "airgrabber.db")
        self.addAsyncCleanup(self.db.close)
        await self.db.library.save_show(RUSH, [episode(), episode(9, episode_id=1709)])
        self.other = (await self.db.profiles.add("Sarah", ProfileColour.BLUE, NOW)).id
        since = NOW - timedelta(days=30)
        for person in (1, self.other):
            await self.db.library.track(7, profile_id=person, auto_download=True)
        async with self.db.transaction() as conn:
            await conn.execute("UPDATE tracked_shows SET auto_since = ?", (since.isoformat(),))

    async def test_followers_of_each_show(self) -> None:
        self.assertEqual(await self.db.library.followers(), {7: (1, self.other)})

    async def test_episodes_being_looked_for_come_with_their_tries(self) -> None:
        await self.db.library.record_auto_attempt(1708, NOW)
        found = await self.db.library.auto_looking(
            aired_from=NOW - timedelta(days=7), aired_until=NOW
        )
        self.assertEqual(
            [(entry.episode.id, tries, last) for entry, tries, last in found],
            [(1708, 1, NOW), (1709, 0, None)],
        )

    async def test_films_on_whose_lists(self) -> None:
        movie = Movie(id=900, title="Glass Harbour")
        for person in (1, self.other):
            await self.db.watchlist.add(movie, profile_id=person, auto_download=True, when=NOW)
        self.assertEqual(await self.db.watchlist.owners(), {900: (1, self.other)})


if __name__ == "__main__":
    unittest.main()
