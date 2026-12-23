"""The tablet's My shows (`/v1/shows…`, app/services/phone/shows.py): the list, the switch,
unfollowing and "Download missing", for the phone's own person, by TMDB id. A real database and
LibraryService; a fake TMDB id lookup and a fake download queue. Nothing here reaches TMDB,
TVMaze, Plex or a torrent program."""

from __future__ import annotations

import asyncio
import json
import tempfile
import unittest
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from unittest import mock

from app.config import AppPaths
from app.database import Database
from app.i18n import t
from app.models import (
    DownloadRecord,
    Episode,
    GrabTarget,
    MediaType,
    GrabOutcome,
    GrabResult,
    PairedPhone,
    ProfileColour,
    QueueKey,
    QuickDownloadResult,
    SearchRequest,
    Show,
)
from app.models.plex import PlexScan
from app.services import Services
from app.services.download_queue import DownloadQueue, QueuedDownload
from app.services.downloads import GrabError
from app.services.library import LibraryService
from app.services.missing import MAX_PER_RUN
from app.services.notices import Notices
from app.services.phone.server import Reply, Request
from app.services.phone.service import NO_LIBRARY_TEXT
from app.services.phone.shows import UNDO_S, PhoneShows, show_status
from tests.plex_link import TOKEN
from tests.test_phone_coming_up import NOW, SEVERANCE, TODAY, PhoneCase, show

TMDB_SEVERANCE = 95396
ANDOR, TMDB_ANDOR = 1001, 83867
BLUEY, TMDB_BLUEY = 1002, 82728
ABBOTT, TMDB_ABBOTT = 1003, 125935
NO_TMDB = 1004  # a followed show TMDB knows no id of
NOT_FOLLOWING = "You don't follow that show, so follow it first."
BAD_IDS = ("abc", "-1", "12345678901", "１２", "1.5")  # "１２": digits, not ASCII


def aired(id: int, show_id: int, season: int, number: int | None, days: int) -> Episode:
    """An episode airing `days` from today (negative: that long ago)."""
    return Episode(
        id=id, show_id=show_id, season=season, number=number, air_date=TODAY + timedelta(days)
    )


SEVERANCE_EPISODES = (
    aired(1, SEVERANCE, 1, 1, -400),
    aired(2, SEVERANCE, 1, 2, -393),
    aired(3, SEVERANCE, 2, 1, -10),
    aired(4, SEVERANCE, 2, 2, -3),
    aired(5, SEVERANCE, 2, None, -1),  # a special, aired yesterday
    aired(6, SEVERANCE, 0, 1, -1),  # season 0's: a special too
    aired(7, SEVERANCE, 2, None, 2),  # a special still to air
    aired(8, SEVERANCE, 2, 3, 4),
)


class ShowsCase(PhoneCase):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        self.tmdb_ids = {
            SEVERANCE: TMDB_SEVERANCE,
            ANDOR: TMDB_ANDOR,
            BLUEY: TMDB_BLUEY,
            ABBOTT: TMDB_ABBOTT,
        }
        self.queued: list[QueuedDownload] = []
        self.already_queued: set[QueueKey] = set()
        self.fake_queue: Any = mock.Mock(spec=DownloadQueue)
        self.fake_queue.add_batch.side_effect = self.add_batch
        self.shows = PhoneShows(
            self.library,
            self.fake_queue,
            self.profiles,
            self.tmdb_id_of,
            now=lambda: NOW,
            clock=lambda: self.seconds,
        )

    async def tmdb_id_of(self, one: Show) -> int | None:
        return self.tmdb_ids.get(one.id)

    def add_batch(self, items: list[QueuedDownload]) -> tuple[QueueKey, ...]:
        """As the queue: what waits or runs already isn't queued again."""
        fresh = [item for item in items if item.key not in self.already_queued]
        self.queued += fresh
        return tuple(item.key for item in fresh)

    async def follow_show(
        self, one: Show, episodes: tuple[Episode, ...] = (), *, person: int | None = None
    ) -> None:
        await self.db.library.save_show(one, list(episodes))
        await self.db.library.track(one.id, profile_id=person or self.person)

    async def follow_severance(self, *, person: int | None = None) -> None:
        await self.follow_show(show(status="Running"), SEVERANCE_EPISODES, person=person)

    async def plex_connected(self) -> None:
        """A library: Plex, whose check found none of these shows' episodes."""
        await self.settings.update(plex_token=TOKEN)
        await self.db.plex.replace(PlexScan(), NOW)

    async def ask(
        self,
        method: str,
        path: str,
        body: dict[str, Any] | None = None,
        phone: PairedPhone | None = None,
    ) -> Reply:
        route = "/v1/shows"
        query: dict[str, str] = {}
        parts = path.split("/")
        if len(parts) > 3:
            query["id"] = parts[3]
            route += "/{id}" + ("/" + parts[4] if len(parts) > 4 else "")
        request = Request(method, path, query, body or {}, phone or self.phone)
        reply: Reply = await self.shows.routes()[(method, route)](request)
        json.dumps(reply.body)  # what the server sends
        return reply

    async def listed(self, phone: PairedPhone | None = None) -> list[dict[str, Any]]:
        reply = await self.ask("GET", "/v1/shows", phone=phone)
        self.assertEqual(reply.status, 200, reply.body)
        shows: list[dict[str, Any]] = reply.body["shows"]
        return shows

    async def switch(self, id: object, body: dict[str, Any]) -> Reply:
        return await self.ask("PATCH", f"/v1/shows/{id}", body)


class ListTests(ShowsCase):
    async def test_an_item_has_what_the_tablet_reads(self) -> None:
        await self.follow_severance()
        await self.plex_connected()
        self.assertEqual(
            await self.listed(),
            [
                {
                    "id": TMDB_SEVERANCE,  # TMDB's, never TVMaze's
                    "name": "Severance",
                    "poster_url": f"https://static.tvmaze.com/{SEVERANCE}.jpg",
                    "status": "continuing",
                    "imdb_id": None,  # TVMaze gave none here (added 2026-11-30)
                    "auto_download": False,
                    "next": {"season": 2, "number": 3, "date": (TODAY + timedelta(4)).isoformat()},
                    "last": {"season": 2, "number": 2, "date": (TODAY - timedelta(3)).isoformat()},
                    "missing": 2,  # the latest season's two aired episodes, as My shows says
                    "last_downloaded": None,  # never grabbed (added 2026-11-30)
                },
            ],
        )

    async def test_an_item_says_its_imdb_id(self) -> None:
        """"Open on IMDb" as in the window (2026-11-30)."""
        await self.follow_show(show(ANDOR, "Andor", imdb_id="tt9253284"))
        (item,) = await self.listed()
        self.assertEqual(item["imdb_id"], "tt9253284")

    async def test_last_downloaded_is_the_shows_latest_grab(self) -> None:
        await self.follow_severance()
        when = datetime(2026, 11, 20, 18, 30, tzinfo=UTC)
        await self.db.history.add(DownloadRecord(
            media_type=MediaType.TV, media_id=SEVERANCE, season=2, episode=1,
            release_title="Severance.S02E01.1080p-GRP", downloaded_at=when,
        ))
        (item,) = await self.listed()
        self.assertEqual(datetime.fromisoformat(item["last_downloaded"]), when)

    async def test_the_next_episodes_date_first_then_the_rest_by_name(self) -> None:
        await self.follow_severance()  # next in 4 days
        await self.follow_show(show(ANDOR, "Andor"), (aired(20, ANDOR, 1, 1, 1),))  # tomorrow
        await self.follow_show(show(BLUEY, "bluey", status="Ended"), (aired(30, BLUEY, 1, 1, -9),))
        await self.follow_show(show(ABBOTT, "Abbott Elementary"))  # nothing known
        self.assertEqual(
            [item["name"] for item in await self.listed()],
            ["Andor", "Severance", "Abbott Elementary", "bluey"],
        )

    async def test_next_and_last_skip_specials_and_may_be_null(self) -> None:
        await self.follow_show(
            show(ANDOR, "Andor"),
            (
                aired(20, ANDOR, 1, None, -2),  # specials either side of today
                aired(21, ANDOR, 0, 3, -1),
                aired(22, ANDOR, 1, None, 1),
                aired(23, ANDOR, 0, 4, 2),
            ),
        )
        await self.follow_show(show(BLUEY, "Bluey"), (aired(30, BLUEY, 1, 1, -9),))
        items = {item["name"]: item for item in await self.listed()}
        self.assertEqual((items["Andor"]["next"], items["Andor"]["last"]), (None, None))
        self.assertIsNone(items["Bluey"]["next"])
        self.assertEqual(
            items["Bluey"]["last"],
            {"season": 1, "number": 1, "date": (TODAY - timedelta(9)).isoformat()},
        )

    async def test_an_episode_airing_later_today_is_next_not_last(self) -> None:
        tonight = aired(20, ANDOR, 1, 2, 0).model_copy(
            update={"airstamp": NOW + timedelta(hours=8)}
        )
        this_morning = aired(21, ANDOR, 1, 1, 0).model_copy(
            update={"airstamp": NOW - timedelta(hours=3)}
        )
        await self.follow_show(show(ANDOR, "Andor"), (tonight, this_morning))
        [item] = await self.listed()
        self.assertEqual((item["next"]["number"], item["last"]["number"]), (2, 1))

    async def test_missing_is_null_without_a_library_and_a_count_with_one(self) -> None:
        await self.follow_severance()
        await self.follow_show(show(ANDOR, "Andor"), (aired(20, ANDOR, 1, 1, 1),))
        self.assertEqual({item["missing"] for item in await self.listed()}, {None})
        await self.plex_connected()
        self.assertEqual(
            {item["name"]: item["missing"] for item in await self.listed()},
            {"Severance": 2, "Andor": 0},
        )
        await self.db.plex.replace(  # Plex has one of the two now
            PlexScan(episodes=frozenset({(SEVERANCE, 2, 1)})), NOW
        )
        self.assertEqual((await self.listed())[1]["missing"], 1)

    async def test_another_persons_shows_arent_listed(self) -> None:
        other = await self.profiles.add("Sam", ProfileColour.BLUE)
        await self.follow_severance(person=other.id)
        self.assertEqual(await self.listed(), [])
        self.assertEqual(
            [item["id"] for item in await self.listed(self.phone_of(other.id))], [TMDB_SEVERANCE]
        )

    async def test_a_show_without_a_tmdb_id_isnt_listed(self) -> None:
        await self.follow_severance()
        await self.follow_show(show(NO_TMDB, "Unknown to TMDB"))
        self.assertEqual([item["id"] for item in await self.listed()], [TMDB_SEVERANCE])

    async def test_a_poster_that_could_hold_a_secret_is_left_out(self) -> None:
        await self.follow_show(
            Show(id=ANDOR, name="Andor", poster_url="https://example.com/p.jpg?key=secret")
        )
        [item] = await self.listed()
        self.assertNotIn("poster_url", item)

    def test_the_status_in_the_phones_words(self) -> None:
        for status, said in (
            ("Running", "continuing"),
            ("Ended", "ended"),
            ("To Be Determined", "unknown"),
            ("In Development", "unknown"),
            (None, "unknown"),
        ):
            with self.subTest(status):
                self.assertEqual(show_status(Show(id=1, name="x", status=status)), said)


class SwitchTests(ShowsCase):
    async def test_on_and_off_answer_the_item(self) -> None:
        await self.follow_severance()
        reply = await self.switch(TMDB_SEVERANCE, {"auto_download": True})
        self.assertEqual(reply.status, 200, reply.body)
        self.assertEqual(reply.body, {**(await self.listed())[0], "auto_download": True})
        [entry] = await self.library.tracked(profile_id=self.person)
        self.assertTrue(entry.auto_download)
        reply = await self.switch(TMDB_SEVERANCE, {"auto_download": False})
        self.assertIs(reply.body["auto_download"], False)
        [entry] = await self.library.tracked(profile_id=self.person)
        self.assertFalse(entry.auto_download)

    async def test_a_body_but_exactly_the_switch_is_a_bad_request(self) -> None:
        await self.follow_severance()
        for body in (
            {},
            {"auto_download": 1},
            {"auto_download": "true"},
            {"auto_download": None},
            {"auto_download": True, "name": "x"},
            {"auto": True},
        ):
            with self.subTest(body):
                reply = await self.switch(TMDB_SEVERANCE, body)
                self.assertEqual((reply.status, reply.body["error"]), (400, "bad_request"))
        [entry] = await self.library.tracked(profile_id=self.person)
        self.assertFalse(entry.auto_download)

    async def test_a_show_the_person_doesnt_follow_is_404(self) -> None:
        other = await self.profiles.add("Sam", ProfileColour.BLUE)
        await self.follow_severance(person=other.id)
        for id in (TMDB_SEVERANCE, 777, SEVERANCE):  # SEVERANCE: TVMaze's id is no TMDB one
            with self.subTest(id):
                reply = await self.switch(id, {"auto_download": True})
                self.assertEqual(
                    (reply.status, reply.body),
                    (404, {"error": "not_following", "message": t(NOT_FOLLOWING)}),
                )
        [entry] = await self.library.tracked(profile_id=other.id)
        self.assertFalse(entry.auto_download)


class ViewerTests(ShowsCase):
    """A viewer's phone (not a library manager's) may look and download, not change what is followed."""

    def viewer(self) -> PairedPhone:
        return self.phone_of(self.person).model_copy(update={"manager": False})

    async def test_changing_what_is_followed_is_for_who_may_follow(self) -> None:
        await self.follow_severance()
        for method, path, body in (
            ("PATCH", f"/v1/shows/{TMDB_SEVERANCE}", {"auto_download": True}),
            ("DELETE", f"/v1/shows/{TMDB_SEVERANCE}", None),
            ("POST", f"/v1/shows/{TMDB_SEVERANCE}/undo", None),
        ):
            with self.subTest(method=method, path=path):
                reply = await self.ask(method, path, body, self.viewer())
                self.assertEqual((reply.status, reply.body["error"]), (403, "not_allowed"))
        [entry] = await self.library.tracked(profile_id=self.person)
        self.assertFalse(entry.auto_download)
        self.assertEqual(len(await self.listed()), 1)

    async def test_a_viewer_still_sees_the_list_and_may_download_missing(self) -> None:
        await self.follow_severance()
        await self.plex_connected()
        self.assertEqual(len(await self.listed(self.viewer())), 1)
        reply = await self.ask("POST", f"/v1/shows/{TMDB_SEVERANCE}/missing", None, self.viewer())
        self.assertEqual((reply.status, reply.body), (200, {"queued": 2, "left": 0}))
        stop = await self.ask("DELETE", f"/v1/shows/{TMDB_SEVERANCE}/missing", None, self.viewer())
        self.assertEqual(stop.status, 204)


class UnfollowTests(ShowsCase):
    async def test_unfollowed_then_gone(self) -> None:
        await self.follow_severance()
        await self.follow_show(show(ANDOR, "Andor"))
        reply = await self.ask("DELETE", f"/v1/shows/{TMDB_SEVERANCE}")
        self.assertEqual(reply.status, 204)
        self.assertEqual([item["id"] for item in await self.listed()], [TMDB_ANDOR])
        self.assertEqual(await self.library.tracked_ids(profile_id=self.person), {ANDOR})
        again = await self.ask("DELETE", f"/v1/shows/{TMDB_SEVERANCE}")
        self.assertEqual((again.status, again.body["error"]), (404, "not_following"))

    async def test_undo_puts_the_follow_back_as_it_was(self) -> None:
        """The window's Undo after "Remove show" (2026-11-30): the Auto switch and since when."""
        await self.follow_severance()
        await self.library.set_auto_download(SEVERANCE, True, profile_id=self.person)
        before = await self.library.tracked(profile_id=self.person)
        await self.ask("DELETE", f"/v1/shows/{TMDB_SEVERANCE}")
        reply = await self.ask("POST", f"/v1/shows/{TMDB_SEVERANCE}/undo")
        self.assertEqual((reply.status, reply.body["id"], reply.body["auto_download"]), (200, TMDB_SEVERANCE, True))
        self.assertEqual(await self.library.tracked(profile_id=self.person), before)
        again = await self.ask("POST", f"/v1/shows/{TMDB_SEVERANCE}/undo")  # once only
        self.assertEqual((again.status, again.body["error"]), (404, "nothing_to_undo"))

    async def test_undo_only_for_a_while_and_only_what_this_person_removed(self) -> None:
        await self.follow_severance()
        never = await self.ask("POST", f"/v1/shows/{TMDB_SEVERANCE}/undo")
        self.assertEqual((never.status, never.body["error"]), (404, "nothing_to_undo"))
        await self.ask("DELETE", f"/v1/shows/{TMDB_SEVERANCE}")
        other = await self.profiles.add("Sam", ProfileColour.BLUE)
        theirs = await self.ask("POST", f"/v1/shows/{TMDB_SEVERANCE}/undo", phone=self.phone_of(other.id))
        self.assertEqual((theirs.status, theirs.body["error"]), (404, "nothing_to_undo"))
        self.seconds += UNDO_S + 1
        late = await self.ask("POST", f"/v1/shows/{TMDB_SEVERANCE}/undo")
        self.assertEqual((late.status, late.body["error"]), (404, "nothing_to_undo"))
        self.assertEqual(await self.library.tracked_ids(profile_id=self.person), set())

    async def test_someone_elses_follow_stays(self) -> None:
        other = await self.profiles.add("Sam", ProfileColour.BLUE)
        await self.follow_severance(person=other.id)
        reply = await self.ask("DELETE", f"/v1/shows/{TMDB_SEVERANCE}")
        self.assertEqual((reply.status, reply.body["error"]), (404, "not_following"))
        self.assertEqual(await self.library.tracked_ids(profile_id=other.id), {SEVERANCE})


class DownloadMissingTests(ShowsCase):
    async def missing(self, id: int = TMDB_SEVERANCE) -> Reply:
        return await self.ask("POST", f"/v1/shows/{id}/missing")

    async def test_the_missing_episodes_are_queued_oldest_first(self) -> None:
        await self.follow_severance()
        await self.plex_connected()
        reply = await self.missing()
        self.assertEqual((reply.status, reply.body), (200, {"queued": 2, "left": 0}))
        self.assertEqual(
            [item.target for item in self.queued],
            [
                GrabTarget(media_type=MediaType.TV, media_id=SEVERANCE, season=2, episode=1),
                GrabTarget(media_type=MediaType.TV, media_id=SEVERANCE, season=2, episode=2),
            ],
        )
        self.assertEqual(self.queued[0].label, "Severance S02E01")
        self.fake_queue.add_batch.assert_called_once()  # one batch, as the PC's

    async def test_at_most_max_per_run_and_left_says_how_many_more(self) -> None:
        many = tuple(aired(100 + n, ANDOR, 1, n, -400 + n) for n in range(1, MAX_PER_RUN + 6))
        await self.follow_show(show(ANDOR, "Andor"), many)
        await self.plex_connected()
        reply = await self.ask("POST", f"/v1/shows/{TMDB_ANDOR}/missing")
        self.assertEqual(reply.body, {"queued": MAX_PER_RUN, "left": 5})
        self.assertEqual(
            [item.target.episode for item in self.queued], list(range(1, MAX_PER_RUN + 1))
        )

    async def test_queued_counts_only_what_went_into_the_queue_now(self) -> None:
        await self.follow_severance()
        await self.plex_connected()
        self.already_queued.add((MediaType.TV, SEVERANCE, 2, 1))
        self.assertEqual((await self.missing()).body, {"queued": 1, "left": 0})

    async def test_without_a_library_nothing_is_missing(self) -> None:
        await self.follow_severance()
        reply = await self.missing()
        self.assertEqual(
            (reply.status, reply.body),
            (409, {"error": "no_library", "message": t(NO_LIBRARY_TEXT)}),
        )
        self.fake_queue.add_batch.assert_not_called()

    async def test_a_show_the_person_doesnt_follow_is_404(self) -> None:
        await self.plex_connected()
        reply = await self.missing(777)
        self.assertEqual((reply.status, reply.body["error"]), (404, "not_following"))
        self.fake_queue.add_batch.assert_not_called()


class HeldDownloads:
    """The queue's quick downloads, each waiting until a test says how it went."""

    def __init__(self) -> None:
        self.asked: dict[int, asyncio.Future[QuickDownloadResult]] = {}  # by episode number

    async def download(
        self, request: SearchRequest, target: GrabTarget, *, again: bool = False,
        by_hand: bool = False,
    ) -> QuickDownloadResult:
        assert target.episode is not None
        answer: asyncio.Future[QuickDownloadResult] = asyncio.get_running_loop().create_future()
        self.asked[target.episode] = answer
        return await answer


GRABBED = QuickDownloadResult(
    found=True, grab=GrabResult(outcome=GrabOutcome.SENT, message="Sent")
)
NOTHING_GOOD = QuickDownloadResult(found=False)
ALREADY = QuickDownloadResult(found=False, already_downloaded=True)


class MissingRunTests(ShowsCase):
    """2026-12-07 (hello's `missing_runs`): how far "Download missing" is, and its Stop. A real
    download queue, one download at a time."""

    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        self.downloads = HeldDownloads()
        self.queue = DownloadQueue(self.downloads, workers=1)  # type: ignore[arg-type]
        self.addAsyncCleanup(self.queue.aclose)
        self.told = 0
        self.use_shows()
        await self.follow_severance()
        await self.plex_connected()

    def use_shows(self, done_s: float = 30.0) -> None:
        def told() -> None:
            self.told += 1

        self.shows = PhoneShows(
            self.library,
            self.queue,
            self.profiles,
            self.tmdb_id_of,
            now=lambda: NOW,
            clock=lambda: self.seconds,
            runs_changed=told,
            run_done_s=done_s,
        )

    async def start(self) -> Reply:
        reply = await self.ask("POST", f"/v1/shows/{TMDB_SEVERANCE}/missing")
        await self.settle()
        return reply

    async def stop(self) -> Reply:
        reply = await self.ask("DELETE", f"/v1/shows/{TMDB_SEVERANCE}/missing")
        await self.settle()
        return reply

    async def settle(self) -> None:
        for _ in range(5):
            await asyncio.sleep(0)

    async def answer(self, number: int, result: QuickDownloadResult | Exception) -> None:
        if isinstance(result, Exception):
            self.downloads.asked[number].set_exception(result)
        else:
            self.downloads.asked[number].set_result(result)
        await self.settle()

    async def runs(self, phone: PairedPhone | None = None) -> list[dict[str, Any]]:
        request = Request("GET", "/v1/shows/missing-runs", {}, {}, phone or self.phone)
        reply = await self.shows.routes()[("GET", "/v1/shows/missing-runs")](request)
        assert isinstance(reply, Reply)
        self.assertEqual(reply.status, 200, reply.body)
        json.dumps(reply.body)
        found: list[dict[str, Any]] = reply.body["runs"]
        return found

    async def run_now(self) -> tuple[Any, ...]:
        (run,) = await self.runs()
        self.assertEqual(run["id"], TMDB_SEVERANCE)
        return (
            run["index"], run["total"], run["done"], run["downloaded"], run["not_found"],
            run["left"], run["error"],
        )

    async def test_no_run_no_runs(self) -> None:
        self.assertEqual(await self.runs(), [])

    async def test_it_says_which_one_it_is_on_and_how_it_went(self) -> None:
        self.assertEqual((await self.start()).body, {"queued": 2, "left": 0})
        self.assertEqual(await self.run_now(), (1, 2, False, 0, 0, 0, None))
        before = self.told
        await self.answer(1, GRABBED)
        self.assertEqual(await self.run_now(), (2, 2, False, 1, 0, 0, None))
        self.assertGreater(self.told, before)
        before = self.told
        await self.answer(2, NOTHING_GOOD)
        self.assertEqual(await self.run_now(), (2, 2, True, 1, 1, 0, None))
        self.assertGreater(self.told, before)

    async def test_downloaded_already_counts_as_downloaded(self) -> None:
        await self.start()
        await self.answer(1, ALREADY)
        await self.answer(2, GRABBED)
        self.assertEqual(await self.run_now(), (2, 2, True, 2, 0, 0, None))

    async def test_a_failed_grab_ends_it_with_why(self) -> None:
        await self.start()
        await self.answer(1, GrabError("The folder is full."))
        self.assertEqual(await self.run_now(), (2, 2, True, 0, 0, 0, "The folder is full."))

    async def test_left_says_what_the_cap_left_for_next_time(self) -> None:
        many = tuple(aired(100 + n, ANDOR, 1, n, -400 + n) for n in range(1, MAX_PER_RUN + 6))
        await self.follow_show(show(ANDOR, "Andor"), many)
        before = self.told
        await self.ask("POST", f"/v1/shows/{TMDB_ANDOR}/missing")
        (run,) = await self.runs()
        self.assertEqual((run["total"], run["left"]), (MAX_PER_RUN, 5))
        self.assertLessEqual(self.told - before, 3)  # not one notice per episode queued

    async def test_while_it_looks_for_them_its_index_is_0(self) -> None:
        gate = asyncio.Event()
        real = self.library.missing_episodes

        async def slow(*args: Any, **kwargs: Any) -> Any:
            await gate.wait()
            return await real(*args, **kwargs)

        with mock.patch.object(self.library, "missing_episodes", slow):
            asking = asyncio.create_task(self.start())
            await asyncio.sleep(0.05)
            self.assertEqual(await self.run_now(), (0, 0, False, 0, 0, 0, None))
            gate.set()
            await asking
        self.assertEqual(await self.run_now(), (1, 2, False, 0, 0, 0, None))

    async def test_nothing_missing_is_a_finished_run_of_none(self) -> None:
        with mock.patch.object(self.library, "missing_episodes", mock.AsyncMock(return_value=[])):
            await self.start()
        self.assertEqual(await self.run_now(), (0, 0, True, 0, 0, 0, None))

    async def test_a_run_that_couldnt_look_is_gone(self) -> None:
        broken = mock.AsyncMock(side_effect=RuntimeError("no database"))
        with mock.patch.object(self.library, "missing_episodes", broken):
            with self.assertRaises(RuntimeError):
                await self.start()
        self.assertEqual(await self.runs(), [])

    async def test_a_second_tap_leaves_the_run_going(self) -> None:
        await self.start()
        await self.answer(1, NOTHING_GOOD)
        self.assertEqual(await self.run_now(), (2, 2, False, 0, 1, 0, None))
        await self.start()  # the one not found is asked for again: part of the same run
        self.assertEqual(await self.run_now(), (1, 2, False, 0, 0, 0, None))
        await self.answer(2, GRABBED)
        await self.answer(1, GRABBED)
        self.assertEqual(await self.run_now(), (2, 2, True, 2, 0, 0, None))

    async def test_stop_drops_what_still_waits(self) -> None:
        await self.start()
        reply = await self.stop()
        self.assertEqual((reply.status, reply.body), (204, {}))
        self.assertEqual(self.queue.waiting, ())
        self.assertEqual(await self.run_now(), (2, 2, False, 0, 0, 0, None))  # one still runs
        await self.answer(1, GRABBED)
        self.assertEqual(await self.run_now(), (2, 2, True, 1, 0, 0, None))
        self.assertNotIn(2, self.downloads.asked)

    async def test_stop_while_it_still_looks_queues_nothing(self) -> None:
        gate = asyncio.Event()
        real = self.library.missing_episodes

        async def slow(*args: Any, **kwargs: Any) -> Any:
            await gate.wait()
            return await real(*args, **kwargs)

        with mock.patch.object(self.library, "missing_episodes", slow):
            asking = asyncio.create_task(self.start())
            await asyncio.sleep(0.05)
            await self.stop()
            gate.set()
            reply = await asking
        self.assertEqual(reply.body, {"queued": 0, "left": 2})
        self.assertEqual(self.downloads.asked, {})
        self.assertEqual(await self.runs(), [])

    async def test_stop_without_a_run_is_fine(self) -> None:
        self.assertEqual((await self.stop()).status, 204)

    async def test_each_person_sees_their_own(self) -> None:
        other = self.phone_of((await self.profiles.add("Sam", ProfileColour.BLUE)).id)
        await self.start()
        self.assertEqual(await self.runs(other), [])

    async def test_a_finished_run_goes_after_a_while_and_says_so(self) -> None:
        self.use_shows(done_s=0.05)
        await self.start()
        await self.answer(1, GRABBED)
        await self.answer(2, GRABBED)
        self.assertEqual(len(await self.runs()), 1)
        before = self.told
        await asyncio.sleep(0.2)
        self.assertEqual(await self.runs(), [])
        self.assertEqual(self.told, before + 1)


class EveryRouteTests(ShowsCase):
    ROUTES = (
        ("PATCH", "/v1/shows/{}", {"auto_download": True}),
        ("DELETE", "/v1/shows/{}", None),
        ("POST", "/v1/shows/{}/missing", None),
        ("DELETE", "/v1/shows/{}/missing", None),
    )

    async def test_an_id_that_is_no_tmdb_number_is_a_bad_request(self) -> None:
        await self.follow_severance()
        await self.plex_connected()
        for method, path, body in self.ROUTES:
            for id in BAD_IDS:
                with self.subTest(method=method, id=id):
                    reply = await self.ask(method, path.format(id), body)
                    self.assertEqual((reply.status, reply.body["error"]), (400, "bad_request"))
        self.assertEqual(len(await self.listed()), 1)

    async def test_a_phone_whose_person_was_removed_gets_person_gone(self) -> None:
        await self.follow_severance()
        gone = self.phone_of(12345)
        for method, path, body in (("GET", "/v1/shows", None), *self.ROUTES):
            with self.subTest(method=method):
                reply = await self.ask(method, path.format(TMDB_SEVERANCE), body, gone)
                self.assertEqual((reply.status, reply.body["error"]), (401, "not_paired"))
                self.assertNotIn("shows", reply.body)
        self.assertEqual(len(await self.listed()), 1)

    async def test_the_log_never_names_a_show_or_its_id(self) -> None:
        await self.follow_severance()
        await self.plex_connected()
        with self.assertLogs(level="INFO") as logged:
            await self.listed()
            await self.switch(TMDB_SEVERANCE, {"auto_download": True})
            await self.ask("POST", f"/v1/shows/{TMDB_SEVERANCE}/missing")
            await self.ask("DELETE", f"/v1/shows/{TMDB_SEVERANCE}")
            await self.ask("DELETE", f"/v1/shows/{TMDB_SEVERANCE}")  # not following now
        said = "\n".join(logged.output)
        self.assertIn("Phone shows: 1 shows listed", said)
        self.assertIn("2 missing episodes queued", said)
        for secret in ("Severance", str(TMDB_SEVERANCE)):
            self.assertNotIn(secret, said)
        mine = [line for line in logged.output if "Phone shows" in line]
        self.assertEqual(len(mine), 4)  # one line per call at most (none for the 404)


class ShowsChangedTests(unittest.IsolatedAsyncioTestCase):
    """Following, unfollowing and the switch each post one `shows_changed`, as wired."""

    async def asyncSetUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(self.tmp.cleanup)
        self.db = await Database.open(Path(self.tmp.name) / "library.db")
        self.addAsyncCleanup(self.db.close)
        tvmaze = mock.Mock()
        tvmaze.get_show_with_episodes = mock.AsyncMock(
            return_value=(show(status="Running"), list(SEVERANCE_EPISODES))
        )
        self.library = LibraryService(self.db.library, self.db.history, tvmaze)
        self.notices = Notices()
        self.library.on_follows_changed(self.notices.post_shows_changed)

    def kinds(self) -> list[str]:
        return [notice.kind for notice in self.notices.after(0)]

    async def test_follow_switch_and_unfollow_each_post_one(self) -> None:
        await self.library.track(SEVERANCE, profile_id=1)
        self.assertEqual(self.kinds(), ["shows_changed"])
        await self.library.set_auto_download(SEVERANCE, True, profile_id=1)
        self.assertEqual(self.kinds(), ["shows_changed"] * 2)
        record = await self.library.untrack(SEVERANCE, profile_id=1)
        self.assertEqual(self.kinds(), ["shows_changed"] * 3)
        assert record is not None
        await self.library.restore(record)  # the PC's Undo follows it again
        self.assertEqual(self.kinds(), ["shows_changed"] * 4)
        self.assertEqual(
            [notice.as_json() for notice in self.notices.after(3)][0].keys(),
            {"id", "at", "kind"},  # no values: never a title or an id
        )

    async def test_a_sync_or_a_plex_check_posts_none(self) -> None:
        self.library.notify_changed()
        self.assertEqual(self.kinds(), [])


class WiringTests(unittest.IsolatedAsyncioTestCase):
    async def test_the_app_offers_the_routes_and_posts_shows_changed(self) -> None:
        asyncio.get_running_loop().slow_callback_duration = 1.0  # httpx loads its CA bundle
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as folder:
            services = await Services.create(AppPaths(Path(folder)))
            try:
                guarded = set(services.phone._routes_factory())
                free = set(services.phone._library_free_routes())
                follow = services.phone._library_free_routes().get(("POST", "/v1/follow"))
                viewer = PairedPhone(
                    id="v", name="Viewer", token_hash="0" * 64, profile_id=1,
                    paired_at=datetime.now(UTC), manager=False,
                )
                if follow is not None:  # still a library manager's only
                    refused = await follow(Request("POST", "/v1/follow", {}, {"id": 1}, viewer))
                    assert isinstance(refused, Reply)
                    self.assertEqual(refused.status, 403)
                services.library.notify_changed()  # not a follow change
                await services.library.set_auto_download(1, True, profile_id=1)
                # (the film watchlist's own first read says watchlist_changed: not this page's)
                kinds = [
                    notice.kind for notice in services.notices.after(0)
                    if notice.kind != "watchlist_changed"
                ]
            finally:
                await services.aclose()
        self.assertLessEqual(  # beside the Plex page's (test_phone_plex_setup.py)
            {
                ("GET", "/v1/shows"),
                ("PATCH", "/v1/shows/{id}"),
                ("DELETE", "/v1/shows/{id}"),
                ("POST", "/v1/shows/{id}/undo"),
                ("GET", "/v1/shows/missing-runs"),
                ("DELETE", "/v1/shows/{id}/missing"),
            },
            free,
        )
        self.assertIn(("POST", "/v1/shows/{id}/missing"), guarded)  # needs a library
        # The first start on a PC without a library (2026-12-10): Settings, following a show, and
        # what AirGrabber says it did.
        self.assertLessEqual(
            {
                ("GET", "/v1/settings"),
                ("PATCH", "/v1/settings"),
                ("POST", "/v1/follow"),
                ("GET", "/v1/events"),
                ("GET", "/v1/setup/shows"),
                ("POST", "/v1/setup/follow"),
                ("POST", "/v1/desktop/way-back"),  # the old window needs no library either
            },
            free,
        )
        self.assertFalse(free & guarded)
        # MediaForge needs no library, as in the window: all of its pages (2026-12-11).
        forge = {
            key for key in free | guarded
            if key[1].startswith("/v1/forge") or key[1] == "/v1/video-tools"
        }
        self.assertIn(("GET", "/v1/forge/rules"), forge)
        self.assertEqual(forge - free, set())
        self.assertEqual(kinds, ["shows_changed"])
