"""Replacing a download (4.2): "Choose another…" on a download that is still in the torrent program
takes the old one out once the new release was sent; the journey says when a title has more than one
download in the program; `DELETE /v1/downloads/{row}` takes a single one out; `stuck_swapped` is kept
for the bell. Fakes only: nothing is sent to a torrent program."""

from __future__ import annotations

import asyncio
import json
import logging
import unittest
from datetime import timedelta
from typing import Any
from unittest import mock

from app.models import (
    DownloadEntry,
    DownloadRecord,
    DownloadsOverview,
    DownloadState,
    GrabTarget,
    MediaType,
    RemoteTask,
)
from app.models.downloads import MovedTo
from app.services.downloads import GrabError
from app.services.notice_store import KEPT_KINDS
from app.services.phone.downloads import PhoneDownloads
from app.services.phone.journey import PhoneJourney
from app.services.phone.server import Reply, Request
from app.services.replace_download import DownloadReplacer, Refusal
from app.services.stuck_downloads import StuckWatch
from tests.test_journey import NOW, JourneyCase, grab
from tests.test_phone_downloads import (
    EPISODE_BODY,
    EPISODE_TARGET,
    MOVIE_BODY,
    DownloadsCase,
)
from tests.test_phone_downloads_page import PageCase
from tests.test_phone_coming_up import SEVERANCE
from tests.test_phone_journey import Profiles, phone

LOG_SECRET = "SECRET"


def stuck_entry(
    grab_id: int = 5,
    state: DownloadState = DownloadState.DOWNLOADING,
    *,
    task_id: str | None = "old",
    title: str = "Severance S02E01",
    season: int = 2,
    episode: int | None = 1,
    media_id: int = SEVERANCE,
    moved: bool = False,
) -> DownloadEntry:
    task = (
        RemoteTask(name="Severance.S02E01.1080p.WEB-OLD", state=state, progress=0.0,
                   task_id=task_id)
        if task_id is not None
        else None
    )
    return DownloadEntry(
        record=DownloadRecord(
            id=grab_id, media_type=MediaType.TV, media_id=media_id, season=season,
            episode=episode, release_title="Severance.S02E01.1080p.WEB-OLD",
            downloaded_at=NOW - timedelta(hours=7),
        ),
        title=title,
        state=state,
        progress=0.0,
        task=task,
        moved_to=MovedTo(folder="x", shown=("Series",)) if moved else None,
    )


class FakeStatus:
    """DownloadStatusService as the replacer uses it."""

    def __init__(self, *entries: DownloadEntry) -> None:
        self.latest: DownloadsOverview | None = DownloadsOverview(entries=entries, synced=True)
        self.remove = mock.AsyncMock(return_value=None)


class ReplacerTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self.old = stuck_entry()
        self.status = FakeStatus(self.old)
        self.watch = mock.Mock(spec=StuckWatch)
        self.told: list[str] = []
        self.replacer = DownloadReplacer(self.status, self.watch, lambda one: self.told.append(one.title))

    def test_the_grab_a_row_names_is_found_when_it_is_the_same_title(self) -> None:
        self.assertIs(self.replacer.lookup("grab:5", EPISODE_TARGET), self.old)

    def test_a_row_that_is_gone_is_none(self) -> None:
        self.assertIsNone(self.replacer.lookup("grab:99", EPISODE_TARGET))
        self.status.latest = None
        self.assertIsNone(self.replacer.lookup("grab:5", EPISODE_TARGET))

    def test_only_a_grab_row_can_be_replaced(self) -> None:
        for row in ("task:old", "5", "grab:", "grab:x", "grab:5:6", "", None, 5, ["grab:5"]):
            with self.subTest(row=row):
                self.assertIs(self.replacer.lookup(row, EPISODE_TARGET), Refusal.NOT_A_GRAB)

    def test_another_title_is_refused(self) -> None:
        other_episode = GrabTarget(media_type=MediaType.TV, media_id=SEVERANCE, season=2, episode=2)
        pack = GrabTarget(media_type=MediaType.TV, media_id=SEVERANCE, season=2)
        film = GrabTarget(media_type=MediaType.MOVIE, media_id=SEVERANCE)
        for target in (other_episode, pack, film):
            with self.subTest(target=target):
                self.assertIs(self.replacer.lookup("grab:5", target), Refusal.OTHER_TITLE)

    def test_a_download_that_finished_is_refused(self) -> None:
        for entry in (
            stuck_entry(6, DownloadState.READY),
            stuck_entry(7, DownloadState.DOWNLOADING, moved=True),
            stuck_entry(8, DownloadState.NOT_FOUND, task_id=None),
        ):
            with self.subTest(grab=entry.record.id):
                self.status.latest = DownloadsOverview(entries=(entry,), synced=True)
                found = self.replacer.lookup(f"grab:{entry.record.id}", EPISODE_TARGET)
                if entry.state is DownloadState.NOT_FOUND:
                    self.assertIs(found, entry)  # the program never had it: nothing finished
                else:
                    self.assertIs(found, Refusal.FINISHED)

    def test_a_finished_one_that_starts_in_another_language_can_be_replaced(self) -> None:
        # "Choose another…" on it: the new release is sent, the file in the library stays.
        entry = stuck_entry(7, DownloadState.READY, moved=True)
        self.status.latest = DownloadsOverview(entries=(entry,), synced=True)
        replacer = DownloadReplacer(self.status, self.watch, flagged=lambda one: one is entry)
        self.assertIs(replacer.lookup("grab:7", EPISODE_TARGET), entry)

    async def test_replacing_a_finished_one_in_another_language_asks_for_the_swap(self) -> None:
        # Nothing is taken out of the program (the file is MediaForge's by now): the swap is
        # asked for, so the new copy takes the old file's place once it has been sorted.
        entry = stuck_entry(7, DownloadState.READY, moved=True)
        asked: list[DownloadEntry] = []
        replacer = DownloadReplacer(
            self.status, self.watch, lambda one: self.told.append(one.title),
            flagged=lambda one: one is entry, swap=asked.append,
        )
        with self.assertLogs("app.services.replace_download", logging.INFO) as logged:
            self.assertIsNone(await replacer.replace(entry))
        self.assertEqual(asked, [entry])
        self.status.remove.assert_not_awaited()
        self.watch.removed.assert_not_called()
        self.assertEqual(self.told, [])  # no "swapped" notice: nothing was swapped yet
        self.assertNotIn("Severance", " ".join(logged.output))

    async def test_a_stuck_one_never_asks_for_a_swap(self) -> None:
        asked: list[DownloadEntry] = []
        replacer = DownloadReplacer(self.status, self.watch, swap=asked.append)
        self.assertIsNone(await replacer.replace(self.old))
        self.assertEqual(asked, [])

    async def test_replacing_takes_the_task_out_and_says_so(self) -> None:
        self.assertIsNone(await self.replacer.replace(self.old))
        self.status.remove.assert_awaited_once_with(self.old)
        self.watch.removed.assert_called_once_with(self.old)
        self.assertEqual(self.told, ["Severance S02E01"])

    async def test_the_notice_may_be_async_and_gets_the_entry(self) -> None:
        heard: list[DownloadEntry] = []

        async def told(one: DownloadEntry) -> None:
            await asyncio.sleep(0)
            heard.append(one)

        replacer = DownloadReplacer(self.status, self.watch, told)
        self.assertIsNone(await replacer.replace(self.old))
        self.assertEqual(heard, [self.old])

    async def test_a_notice_that_fails_doesnt_undo_the_replacement(self) -> None:
        def told(one: DownloadEntry) -> None:
            raise RuntimeError("secret title")

        replacer = DownloadReplacer(self.status, self.watch, told)
        with self.assertLogs("app.services.replace_download", logging.INFO) as logs:
            self.assertIsNone(await replacer.replace(self.old))
        self.watch.removed.assert_called_once_with(self.old)
        self.assertNotIn("secret", "\n".join(logs.output))

    async def test_a_program_that_refuses_leaves_it_and_says_nothing(self) -> None:
        self.status.remove.return_value = "Download Station didn't answer."
        problem = await self.replacer.replace(self.old)
        self.assertEqual(problem, "Download Station didn't answer.")
        self.watch.removed.assert_not_called()
        self.assertEqual(self.told, [])

    async def test_a_failure_nobody_planned_for_is_a_plain_line_and_logs_the_type_only(self) -> None:
        self.status.remove.side_effect = RuntimeError(f"{LOG_SECRET} task name")
        with self.assertLogs("app.services.replace_download", logging.INFO) as logs:
            problem = await self.replacer.replace(self.old)
        assert problem is not None
        self.assertNotIn(LOG_SECRET, problem)
        self.assertNotIn(LOG_SECRET, "\n".join(logs.output))
        self.watch.removed.assert_not_called()
        self.assertEqual(self.told, [])

    async def test_the_log_gives_the_grabs_id_only(self) -> None:
        with self.assertLogs("app.services.replace_download", logging.INFO) as logs:
            await self.replacer.replace(self.old)
        text = "\n".join(logs.output)
        self.assertIn("5", text)
        for word in ("Severance", "WEB-OLD", "old"):
            self.assertNotIn(word, text)


class ReplaceRouteCase(DownloadsCase):
    async def asyncSetUp(self) -> None:
        self.told: list[str] = []
        self.old = stuck_entry()
        self.program = FakeStatus(self.old)
        self.watch = mock.Mock(spec=StuckWatch)
        self.replacer = DownloadReplacer(self.program, self.watch, lambda one: self.told.append(one.title))
        await super().asyncSetUp()

    async def refs(self) -> str:
        reply = await self.post("/v1/releases", EPISODE_BODY)
        return str(reply.body["releases"][0]["ref"])


class ReplaceOnChooseTests(ReplaceRouteCase):
    async def test_the_new_release_goes_first_then_the_old_task_goes(self) -> None:
        order: list[str] = []

        async def sent(*args: Any) -> Any:
            order.append("grab")
            return self.sent()

        self.grabs.grab.side_effect = sent

        async def removed(*args: Any) -> None:
            order.append("remove")

        self.program.remove.side_effect = removed
        reply = await self.post("/v1/grab", {"ref": await self.refs(), "replaces": "grab:5"})
        self.assertEqual(reply.status, 200, reply.body)
        self.assertEqual(order, ["grab", "remove"])
        self.assertEqual(reply.body["outcome"], "grabbed")
        self.assertIs(reply.body["replaced"], True)
        self.assertNotIn("replace_problem", reply.body)
        self.assertEqual(self.grabs.grab.await_args.args[1], EPISODE_TARGET)
        self.program.remove.assert_awaited_once_with(self.old)
        self.assertEqual(self.told, ["Severance S02E01"])

    def sent(self) -> Any:
        from tests.test_phone_downloads import SENT

        return SENT

    async def test_a_send_that_fails_leaves_the_old_download_alone(self) -> None:
        self.grabs.grab.side_effect = GrabError("The program said no.")
        ref = await self.refs()
        reply = await self.post("/v1/grab", {"ref": ref, "replaces": "grab:5"})
        self.assertEqual((reply.status, reply.body["error"]), (502, "failed"))
        self.program.remove.assert_not_awaited()
        self.assertEqual(self.told, [])
        # The release stays chosen: the same tap can be tried again, still replacing.
        self.grabs.grab.side_effect = None
        self.grabs.grab.return_value = self.sent()
        again = await self.post("/v1/grab", {"ref": ref, "replaces": "grab:5"})
        self.assertIs(again.body["replaced"], True)
        self.program.remove.assert_awaited_once_with(self.old)

    async def test_a_removal_that_fails_says_so_in_the_answer_and_the_grab_stands(self) -> None:
        self.program.remove.return_value = "Download Station didn't answer."
        reply = await self.post("/v1/grab", {"ref": await self.refs(), "replaces": "grab:5"})
        self.assertEqual((reply.status, reply.body["outcome"]), (200, "grabbed"))
        self.assertIs(reply.body["replaced"], False)
        self.assertEqual(reply.body["replace_problem"], "Download Station didn't answer.")
        self.assertEqual(self.told, [])

    async def test_an_old_companion_without_replaces_changes_nothing(self) -> None:
        reply = await self.post("/v1/grab", {"ref": await self.refs()})
        self.assertEqual(reply.body["outcome"], "grabbed")
        self.assertNotIn("replaced", reply.body)
        self.program.remove.assert_not_awaited()

    async def test_a_row_that_is_gone_already_counts_as_replaced(self) -> None:
        reply = await self.post("/v1/grab", {"ref": await self.refs(), "replaces": "grab:99"})
        self.assertEqual(reply.body["outcome"], "grabbed")
        self.assertIs(reply.body["replaced"], True)
        self.program.remove.assert_not_awaited()
        self.assertEqual(self.told, [])

    async def test_a_row_of_another_title_is_refused_before_anything_is_sent(self) -> None:
        self.program.latest = DownloadsOverview(
            entries=(stuck_entry(6, episode=2, title="Severance S02E02"),), synced=True
        )
        ref = await self.refs()
        reply = await self.post("/v1/grab", {"ref": ref, "replaces": "grab:6"})
        self.assertEqual(reply.status, 400)
        self.grabs.grab.assert_not_awaited()
        self.program.remove.assert_not_awaited()
        # Nothing was used up: the chosen release can still be sent without replacing.
        self.assertEqual((await self.post("/v1/grab", {"ref": ref})).body["outcome"], "grabbed")

    async def test_what_is_no_grab_row_is_a_bad_request(self) -> None:
        ref = await self.refs()
        for value in ("task:old", 5, ["grab:5"], ""):
            with self.subTest(value=value):
                reply = await self.post("/v1/grab", {"ref": ref, "replaces": value})
                self.assertEqual(reply.status, 400)
        self.grabs.grab.assert_not_awaited()

    async def test_a_download_that_finished_cant_be_replaced(self) -> None:
        self.program.latest = DownloadsOverview(
            entries=(stuck_entry(5, DownloadState.READY),), synced=True
        )
        reply = await self.post("/v1/grab", {"ref": await self.refs(), "replaces": "grab:5"})
        self.assertEqual((reply.status, reply.body["error"]), (409, "failed"))
        self.grabs.grab.assert_not_awaited()
        self.program.remove.assert_not_awaited()

    async def test_a_film_is_replaced_like_an_episode(self) -> None:
        from datetime import date

        from tests.test_phone_coming_up import DUNE, film

        await self.want(film(release_date=date(2021, 10, 22)), digital=date(2021, 10, 22))
        self.use_sources(self.good("Dune.2021.1080p.WEB.x264-GROUP"))
        movie = DownloadEntry(
            record=DownloadRecord(id=8, media_type=MediaType.MOVIE, media_id=DUNE,
                                  release_title="Dune.2021.720p", downloaded_at=NOW),
            title="Dune (2021)", state=DownloadState.PROBLEM, progress=0.0,
            task=RemoteTask(name="Dune.2021.720p", state=DownloadState.PROBLEM, task_id="film"),
        )
        self.program.latest = DownloadsOverview(entries=(movie,), synced=True)
        reply = await self.post("/v1/releases", MOVIE_BODY)
        ref = reply.body["releases"][0]["ref"]
        done = await self.post("/v1/grab", {"ref": ref, "replaces": "grab:8"})
        self.assertIs(done.body["replaced"], True, done.body)
        self.program.remove.assert_awaited_once_with(movie)

    async def test_the_answer_is_json_without_a_link_or_a_release(self) -> None:
        reply = await self.post("/v1/grab", {"ref": await self.refs(), "replaces": "grab:5"})
        text = json.dumps(reply.body)
        self.assertNotIn("WEB-OLD", text)
        self.assertNotIn("magnet", text)


class ReplaceAfterApprovalTests(ReplaceRouteCase):
    """"Ask first": the approved call is replayed, `replaces` with it."""

    async def test_an_approved_choice_replaces_too(self) -> None:
        ref = await self.refs()
        rule = self.service.asks()[("POST", "/v1/grab")]
        body = {"ref": ref, "replaces": "grab:5"}
        asked = await rule.describe(Request("POST", "/v1/grab", {}, body, self.phone))
        self.assertNotIsInstance(asked, Reply)
        assert asked is not None and not isinstance(asked, Reply)
        assert rule.replay is not None
        reply = await rule.replay(Request("POST", "/v1/grab", {}, body, self.phone), asked.call)
        self.assertEqual(reply.body["outcome"], "grabbed", reply.body)
        self.assertIs(reply.body["replaced"], True)
        self.program.remove.assert_awaited_once_with(self.old)

    async def test_an_approval_that_finds_nothing_leaves_the_old_one(self) -> None:
        self.use_sources()  # the sources have nothing now
        keep = {"asked": EPISODE_BODY, "id": None, "memory": {}, "title": "gone", "size": 1}
        replay = Request(
            "POST", "/v1/grab", {}, {"ref": "x", "replaces": "grab:5"}, self.phone
        )
        rule = self.service.asks()[("POST", "/v1/grab")]
        assert rule.replay is not None
        reply = await rule.replay(replay, keep)
        self.assertNotIn("replaced", reply.body)
        self.program.remove.assert_not_awaited()


class ReplaceNeedsTheDownloadsRightTests(ReplaceRouteCase):
    """Removing a download is the Downloads page's right (`downloads`), not every downloader's."""

    async def test_someone_without_the_downloads_right_cannot_replace(self) -> None:
        ref = await self.refs()
        phone = self.phone.model_copy(update={"manager": False})
        reply = await self.post("/v1/grab", {"ref": ref, "replaces": "grab:5"}, phone)
        self.assertEqual((reply.status, reply.body["error"]), (403, "not_allowed"))
        self.grabs.grab.assert_not_awaited()  # refused before anything is sent
        self.program.remove.assert_not_awaited()
        # The same tap without `replaces` is a plain grab, as before.
        plain = await self.post("/v1/grab", {"ref": ref}, phone)
        self.assertEqual(plain.body["outcome"], "grabbed")
        self.program.remove.assert_not_awaited()

    async def test_asking_first_with_replaces_needs_the_right_too(self) -> None:
        ref = await self.refs()
        rule = self.service.asks()[("POST", "/v1/grab")]
        phone = self.phone.model_copy(update={"manager": False})
        asked = await rule.describe(
            Request("POST", "/v1/grab", {}, {"ref": ref, "replaces": "grab:5"}, phone)
        )
        assert isinstance(asked, Reply)
        self.assertEqual((asked.status, asked.body["error"]), (403, "not_allowed"))

    async def test_an_approval_names_that_it_replaces_a_download(self) -> None:
        ref = await self.refs()
        rule = self.service.asks()[("POST", "/v1/grab")]
        plain = await rule.describe(Request("POST", "/v1/grab", {}, {"ref": ref}, self.phone))
        replacing = await rule.describe(
            Request("POST", "/v1/grab", {}, {"ref": ref, "replaces": "grab:5"}, self.phone)
        )
        assert plain is not None and replacing is not None
        assert not isinstance(plain, Reply) and not isinstance(replacing, Reply)
        self.assertIn("replaces", replacing.label.lower())
        self.assertNotIn("replaces", plain.label.lower())
        self.assertNotEqual(plain.thing, replacing.thing)  # not one request for both

    async def test_an_approval_replayed_without_the_right_replaces_nothing(self) -> None:
        ref = await self.refs()
        rule = self.service.asks()[("POST", "/v1/grab")]
        body = {"ref": ref, "replaces": "grab:5"}
        asked = await rule.describe(Request("POST", "/v1/grab", {}, body, self.phone))
        assert asked is not None and not isinstance(asked, Reply) and rule.replay is not None
        later = self.phone.model_copy(update={"manager": False})  # the right was taken away
        reply = await rule.replay(Request("POST", "/v1/grab", {}, body, later), asked.call)
        self.assertEqual(reply.status, 403)
        self.program.remove.assert_not_awaited()


class JourneyDownloadsTests(JourneyCase):
    async def test_a_title_with_two_downloads_in_the_program_lists_both_newest_first(self) -> None:
        old = grab(1, DownloadState.DOWNLOADING, when=NOW - timedelta(hours=3), progress=0.0)
        new = grab(2, DownloadState.DOWNLOADING, when=NOW - timedelta(hours=1), progress=0.4,
                   release="Gold.Rush.S17E08.720p.HDTV.x264-OTHER")
        title = await self.one(old, new)
        self.assertEqual(title.row, "grab:2")  # the card is the newest
        self.assertEqual(
            [(one.row, one.grab_id, one.state, one.progress) for one in title.downloads],
            [("grab:2", 2, "downloading", 0.4), ("grab:1", 1, "downloading", 0.0)],
        )
        self.assertEqual(title.downloads[0].quality, "720p HDTV")
        self.assertEqual(title.downloads[1].found_at, NOW - timedelta(hours=3))

    async def test_a_stuck_one_beside_a_working_one_is_listed_with_its_state(self) -> None:
        stuck = grab(1, DownloadState.PROBLEM, when=NOW - timedelta(hours=3))
        working = grab(2, DownloadState.DOWNLOADING, when=NOW - timedelta(hours=1))
        title = await self.one(stuck, working)
        self.assertEqual([one.state for one in title.downloads], ["downloading", "problem"])

    async def test_one_download_has_no_list(self) -> None:
        self.assertEqual((await self.one(grab(1))).downloads, ())

    async def test_a_finished_one_beside_a_new_one_is_not_two_downloads(self) -> None:
        done = grab(1, DownloadState.READY, when=NOW - timedelta(hours=3), moved=True)
        new = grab(2, DownloadState.DOWNLOADING, when=NOW - timedelta(hours=1))
        self.assertEqual((await self.one(done, new)).downloads, ())

    async def test_a_download_the_program_never_had_is_not_one_in_the_program(self) -> None:
        sent = grab(2, DownloadState.PENDING, when=NOW - timedelta(minutes=1), task=False)
        old = grab(1, DownloadState.PROBLEM, when=NOW - timedelta(hours=3))
        self.assertEqual((await self.one(old, sent)).downloads, ())

    async def test_another_title_is_its_own_card(self) -> None:
        a = grab(1, number=8)
        b = grab(2, number=9)
        for title in await self.titles(a, b):
            self.assertEqual(title.downloads, ())


class JourneyRouteTests(JourneyCase):
    async def route(self, *entries: DownloadEntry) -> dict[str, Any]:
        async def overview() -> DownloadsOverview:
            return DownloadsOverview(entries=entries, synced=True)

        async def tmdb_ids(shows: Any) -> dict[int, int | None]:
            return {}

        routes = PhoneJourney(
            self.journey, overview, Profiles(),  # type: ignore[arg-type]
            tmdb_ids=tmdb_ids, now=lambda: NOW,
        ).routes()
        reply = await routes[("GET", "/v1/downloads/journey")](
            Request("GET", "/v1/downloads/journey", {}, {}, phone())
        )
        json.dumps(reply.body)
        self.assertEqual(reply.status, 200)
        (title,) = reply.body["titles"]
        return dict(title)

    async def test_two_downloads_come_as_a_list_the_apps_can_show(self) -> None:
        old = grab(1, DownloadState.DOWNLOADING, when=NOW - timedelta(hours=3), progress=0.0)
        new = grab(2, DownloadState.DOWNLOADING, when=NOW - timedelta(hours=1), progress=0.4)
        body = await self.route(old, new)
        self.assertEqual(
            body["downloads"],
            [
                {"row": "grab:2", "grab_id": 2, "state": "downloading", "progress": 0.4,
                 "found_at": (NOW - timedelta(hours=1)).astimezone().isoformat(timespec="seconds"),
                 "quality": "1080p WEB", "release": "Gold.Rush.S17E08.1080p.WEB.h264-EDITH"},
                {"row": "grab:1", "grab_id": 1, "state": "downloading", "progress": 0.0,
                 "found_at": (NOW - timedelta(hours=3)).astimezone().isoformat(timespec="seconds"),
                 "quality": "1080p WEB", "release": "Gold.Rush.S17E08.1080p.WEB.h264-EDITH"},
            ],
        )
        self.assertNotIn("magnet", json.dumps(body))  # the release's name only: never a link

    async def test_one_download_has_no_downloads_key(self) -> None:
        self.assertNotIn("downloads", await self.route(grab(1)))


class DeleteOneDownloadTests(PageCase):
    async def delete(self, row: str, *, manager: bool = True) -> Reply:
        return await self.ask("DELETE", "/v1/downloads/{row}", query={"row": row}, manager=manager)

    async def test_a_single_download_is_taken_out_of_the_program_and_the_list(self) -> None:
        reply = await self.delete("grab:1")
        self.assertEqual((reply.status, reply.body), (200, {"removed": True, "row": "grab:1"}))
        self.assertEqual(self.status.calls, [("remove", "Gold Rush S17E08")])

    async def test_a_row_that_is_not_there_any_more_is_404(self) -> None:
        reply = await self.delete("grab:77")
        self.assertEqual((reply.status, reply.body["error"]), (404, "no_longer_there"))
        self.assertEqual(self.status.calls, [])

    async def test_the_program_refusing_is_409_with_its_line(self) -> None:
        self.status.problem = "Download Station didn't answer."
        reply = await self.delete("grab:1")
        self.assertEqual((reply.status, reply.body["error"]), (409, "failed"))
        self.assertEqual(reply.body["message"], "Download Station didn't answer.")

    async def test_a_download_the_program_doesnt_have_is_only_taken_off_the_list(self) -> None:
        reply = await self.delete("grab:2")  # READY, no task
        self.assertEqual(reply.status, 200)
        self.assertEqual(self.status.calls, [("clear", [2])])

    async def test_only_who_may_use_the_downloads_page(self) -> None:
        reply = await self.delete("grab:1", manager=False)
        self.assertEqual(reply.status, 403)
        self.assertEqual(self.status.calls, [])

    async def test_a_task_added_in_the_program_can_go_too(self) -> None:
        reply = await self.delete("task:t9")
        self.assertEqual(reply.status, 200)
        self.assertEqual(self.status.calls, [("remove", "Some.Linux.iso")])

    async def test_the_log_gives_no_title(self) -> None:
        with self.assertLogs("app.services.phone.downloads_page", logging.INFO) as logs:
            await self.delete("grab:1")
        self.assertNotIn("Gold Rush", "\n".join(logs.output))


class BellTests(unittest.TestCase):
    def test_a_swapped_download_is_kept_for_the_bell(self) -> None:
        self.assertIn("stuck_swapped", KEPT_KINDS)

