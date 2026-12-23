"""The PC's Downloads page in the app (`/v1/downloads…`, app/services/phone/downloads_page.py), over
a fake DownloadStatusService holding real overviews, a fake queue, give-ups and download-again."""

from __future__ import annotations

import logging
import unittest
from collections.abc import Sequence
from datetime import UTC, date, datetime
from typing import Any

from app.models import (
    CalendarEntry,
    DownloadEntry,
    DownloadRecord,
    DownloadsOverview,
    DownloadState,
    Episode,
    FreeSpace,
    GivenUp,
    ListedDownload,
    MediaType,
    PairedPhone,
    QueuedItem,
    QueueKey,
    RemoteTask,
    Show,
    TaskEntry,
)
from app.models.downloads import MovedTo, Recognised
from app.services.download_status import Located
from app.services.notices import Notices
from app.services.phone.downloads_page import PhoneDownloadsPage, count_notices
from app.services.phone.server import Reply, Request

NOW = datetime(2026, 11, 30, 9, 0, tzinfo=UTC)
SHOW = Show(id=7, name="Gold Rush", poster_url="https://static.tvmaze.com/7.jpg")
RELEASE = "Gold.Rush.S17E08.1080p.WEB.h264-EDITH"


def phone(manager: bool = True) -> PairedPhone:
    return PairedPhone(
        id="dev1", name="Tablet", token_hash="h", profile_id=1, paired_at=NOW, manager=manager
    )


def grab(grab_id: int, state: DownloadState, *, task_id: str | None = "abc") -> DownloadEntry:
    task = (
        RemoteTask(name=RELEASE, progress=0.42, state=state, task_id=task_id, size=1000,
                   speed_bps=4_200_000, eta_s=720)
        if task_id is not None
        else None
    )
    return DownloadEntry(
        record=DownloadRecord(
            id=grab_id, media_type=MediaType.TV, media_id=7, season=17, episode=8,
            release_title=RELEASE, downloaded_at=NOW,
        ),
        title="Gold Rush S17E08",
        show=SHOW,
        state=state,
        progress=0.42,
        task=task,
        moved_to=MovedTo(folder=r"\\NAS\Series\Gold Rush", shown=("Series", "Gold Rush")),
    )


def task(task_id: str = "t9") -> TaskEntry:
    return TaskEntry(
        task=RemoteTask(name="Some.Linux.iso", progress=1.0, state=DownloadState.READY,
                        task_id=task_id, size=5),
        title="Some.Linux.iso",
        recognised=Recognised(name="Dune", movie_id=438631, poster_url="https://image.tmdb.org/t/p/w342/d.jpg"),
    )


class FakeStatus:
    def __init__(self, overview: DownloadsOverview) -> None:
        self.latest: DownloadsOverview | None = overview
        self.checks = 0
        self.calls: list[Any] = []
        self.problem: str | None = None
        self.watchers: list[str] = []

    def watch(self, who: str) -> int:
        self.watchers.append(who)
        return 15

    async def check(self) -> DownloadsOverview:
        self.checks += 1
        assert self.latest is not None
        return self.latest

    async def pause(self, item: ListedDownload) -> str | None:
        self.calls.append(("pause", item.title))
        return self.problem

    async def resume(self, item: ListedDownload) -> str | None:
        self.calls.append(("resume", item.title))
        return self.problem

    async def remove(self, item: ListedDownload) -> str | None:
        self.calls.append(("remove", item.title))
        return self.problem

    async def clear(self, history_ids: Sequence[int]) -> int:
        self.calls.append(("clear", list(history_ids)))
        return len(history_ids)

    async def clear_finished(self) -> str | None:
        self.calls.append(("clear finished",))
        return self.problem

    async def locate(self, entry: ListedDownload) -> Located:
        self.calls.append(("locate", entry.title))
        return self.located

    def open_folder(self, folder: str) -> bool:
        self.calls.append(("open", folder))
        return self.opens

    located = Located(r"\\NAS\Series\Gold Rush", "")
    opens = True


class FakeQueue:
    def __init__(self) -> None:
        self.items = [QueuedItem(key=(MediaType.TV, 7, 17, 9), label="Gold Rush S17E09"),
                      QueuedItem(key=(MediaType.MOVIE, 438631, None, None), label="Dune (2021)")]
        self.removed: list[QueueKey] = []

    @property
    def waiting(self) -> tuple[QueuedItem, ...]:
        return tuple(self.items)

    def remove(self, key: QueueKey) -> bool:
        self.removed.append(key)
        return True


class FakeGivenUp:
    def __init__(self) -> None:
        episode = Episode(id=501, show_id=7, season=17, number=10, air_date=date(2026, 11, 20))
        self.items = (GivenUp(label="Gold Rush S17E10", tried_at=NOW,
                              episode=CalendarEntry(show=SHOW, episode=episode, is_tracked=True)),)
        self.tried: list[str] = []

    async def listing(self) -> tuple[GivenUp, ...]:
        return self.items

    async def try_again(self, item: GivenUp) -> bool:
        self.tried.append(item.label)
        return True


class FakeAgain:
    def __init__(self) -> None:
        self.entries: list[str] = []

    def entry(self, entry: DownloadEntry, *, avoid: tuple[str, ...] = ()) -> bool:
        self.entries.append(entry.title)
        return True


class PageCase(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        overview = DownloadsOverview(
            entries=(grab(1, DownloadState.DOWNLOADING), grab(2, DownloadState.READY, task_id=None)),
            tasks=(task(),),
            program="Download Station",
            synced=True,
            removes_partial=True,
            space=FreeSpace(free_bytes=10, total_bytes=1000, low=True),
            checked_at=NOW,
        )
        self.status = FakeStatus(overview)
        self.queue = FakeQueue()
        self.given = FakeGivenUp()
        self.again = FakeAgain()
        self.blocked: list[str] = []
        self.seconds = 100.0

        async def block(group: str) -> None:
            self.blocked.append(group)

        self.windows = True
        self.looked_up: list[int] = []

        async def tmdb_id_of(show: Show) -> int | None:
            self.looked_up.append(show.id)
            return 70000 + show.id

        self.tmdb_id_of = tmdb_id_of
        self.routes = PhoneDownloadsPage(
            self.status,
            self.queue,
            self.given,
            self.again,
            block,
            clock=lambda: self.seconds,
            now=lambda: NOW,
            windows=lambda: self.windows,
            tmdb_id_of=self.tmdb_id_of,
        ).routes()

    async def ask(
        self,
        method: str,
        path: str,
        *,
        query: dict[str, str] | None = None,
        manager: bool = True,
        peer: str = "",
    ) -> Reply:
        handler = self.routes[(method, path)]
        return await handler(
            Request(method, path, query or {}, {}, phone(manager), peer_address=peer)
        )


class ListTests(PageCase):
    async def test_the_page(self) -> None:
        reply = await self.ask("GET", "/v1/downloads", manager=False)
        self.assertEqual(reply.status, 200)
        body = reply.body
        self.assertEqual((body["program"], body["synced"], body["removes_partial"]),
                         ("Download Station", True, True))
        self.assertEqual(body["space"]["low"], True)
        self.assertEqual(
            body["waiting"],
            [{"key": "tv:7:17:9", "label": "Gold Rush S17E09", "state": "waiting"},
             {"key": "movie:438631", "label": "Dune (2021)", "state": "waiting"}],
        )
        rows = {row["row"]: row for row in body["rows"]}
        first = rows["grab:1"]
        self.assertEqual((first["kind"], first["state"], first["progress"]), ("grab", "downloading", 0.42))
        self.assertEqual((first["speed_bps"], first["eta_s"]), (4_200_000, 720))
        self.assertEqual((first["can_pause"], first["can_resume"]), (True, False))
        self.assertEqual(first["moved_to"], ["Series", "Gold Rush"])  # never the whole path
        self.assertEqual(first["group"], "EDITH")
        self.assertEqual(first["show_id"], 7)
        self.assertEqual(rows["grab:2"]["in_program"], False)
        listed = rows["task:t9"]
        self.assertEqual((listed["kind"], listed["movie_id"]), ("task", 438631))
        (given,) = body["given_up"]
        self.assertEqual((given["key"], given["label"], given["show_id"]), ("episode:501", "Gold Rush S17E10", 7))
        self.assertNotIn("NAS", repr(body))

    async def test_an_old_overview_is_asked_again(self) -> None:
        await self.ask("GET", "/v1/downloads")
        await self.ask("GET", "/v1/downloads")
        self.assertEqual(self.status.checks, 1)  # fresh: once
        self.seconds += 11
        await self.ask("GET", "/v1/downloads")
        self.assertEqual(self.status.checks, 2)


class TmdbIdTests(PageCase):
    """A row's show's TMDB id beside TVMaze's (2026-11-30): what opens its window."""

    async def test_rows_and_given_up_episodes_say_it(self) -> None:
        body = (await self.ask("GET", "/v1/downloads")).body
        rows = {row["row"]: row for row in body["rows"]}
        self.assertEqual((rows["grab:1"]["show_id"], rows["grab:1"]["tmdb_id"]), (7, 70007))
        self.assertIsNone(rows["task:t9"]["tmdb_id"])  # a film: its movie_id is TMDB's
        self.assertEqual(body["given_up"][0]["tmdb_id"], 70007)
        self.assertEqual(self.looked_up, [7])  # one lookup per show


class WindowWordsTests(PageCase):
    """The window's own words for a row and a give-up (2026-11-30)."""

    async def test_each_row_has_the_windows_meta_line(self) -> None:
        body = (await self.ask("GET", "/v1/downloads")).body
        rows = {row["row"]: row for row in body["rows"]}
        self.assertIn("Renamed → Series › Gold Rush", rows["grab:1"]["meta"])
        self.assertTrue(rows["grab:1"]["meta"].startswith("Today "))
        self.assertEqual(rows["task:t9"]["meta"], "Recognised as Dune · 0.0 GB")  # as the window
        (given,) = body["given_up"]
        self.assertTrue(given["tried_text"].startswith("Last searched "))
        self.assertEqual((given["season"], given["episode"]), (17, 10))


class FolderTests(PageCase):
    """"Open the folder", which the desktop app on this PC asks for (2026-11-30)."""

    ROW = {"row": "grab:1"}

    async def test_on_this_pc_it_opens(self) -> None:
        can = await self.ask("GET", "/v1/downloads/{row}/folder", query=self.ROW, peer="127.0.0.1")
        self.assertEqual(can.body, {"can_open": True, "tip": ""})
        opened = await self.ask("POST", "/v1/downloads/{row}/open-folder", query=self.ROW, peer="127.0.0.1")
        self.assertEqual(opened.status, 204)
        self.assertIn(("open", r"\\NAS\Series\Gold Rush"), self.status.calls)
        self.assertNotIn("NAS", repr(can.body))  # the folder never goes to the device

    async def test_elsewhere_a_member_or_away_from_windows_it_doesnt(self) -> None:
        path = "/v1/downloads/{row}/open-folder"
        far = await self.ask("POST", path, query=self.ROW, peer="192.168.1.20")
        self.assertEqual((far.status, far.body["error"]), (403, "not_local"))
        member = await self.ask("POST", path, query=self.ROW, peer="127.0.0.1", manager=False)
        self.assertEqual(member.status, 403)
        self.windows = False
        linux = await self.ask("POST", path, query=self.ROW, peer="127.0.0.1")
        self.assertEqual((linux.status, linux.body["error"]), (409, "failed"))
        self.assertFalse(any(call[0] == "open" for call in self.status.calls))

    async def test_not_found_says_why(self) -> None:
        self.status.located = Located(None, "not_found")
        can = await self.ask("GET", "/v1/downloads/{row}/folder", query=self.ROW, peer="127.0.0.1")
        self.assertEqual(can.body["can_open"], False)
        self.assertEqual(can.body["tip"], "Not found in the folder where finished downloads end up")
        refused = await self.ask("POST", "/v1/downloads/{row}/open-folder", query=self.ROW, peer="127.0.0.1")
        self.assertEqual((refused.status, refused.body["error"]), (409, "failed"))
        gone = await self.ask("GET", "/v1/downloads/{row}/folder", query={"row": "grab:99"}, peer="127.0.0.1")
        self.assertEqual(gone.status, 404)


class CountTests(PageCase):
    """The window's ⬇ badge (2026-11-30)."""

    async def test_the_count_is_the_last_overviews_without_asking_the_program(self) -> None:
        reply = await self.ask("GET", "/v1/downloads/count", manager=False)
        self.assertEqual(reply.body, {"on_its_way": 1})  # the downloading grab; not the ready ones
        self.assertEqual(self.status.checks, 0)
        self.status.latest = None
        self.assertEqual((await self.ask("GET", "/v1/downloads/count")).body, {"on_its_way": None})

    def test_a_notice_when_the_count_changes(self) -> None:
        notices = Notices()
        heard = count_notices(notices.post_downloads_count)
        assert self.status.latest is not None
        heard(self.status.latest)  # 1 on its way
        heard(self.status.latest)  # the same: no notice
        heard(DownloadsOverview())  # none
        self.assertEqual(
            [(notice.kind, notice.values) for notice in notices.after(0)],
            [("downloads_count", {"on_its_way": 1}), ("downloads_count", {"on_its_way": 0})],
        )


class ActionTests(PageCase):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        await self.ask("GET", "/v1/downloads")

    async def test_pause_resume_remove(self) -> None:
        for action in ("pause", "resume", "remove"):
            reply = await self.ask("POST", f"/v1/downloads/{{row}}/{action}", query={"row": "grab:1"})
            self.assertEqual(reply.status, 200)
        self.assertEqual([call[0] for call in self.status.calls], ["pause", "resume", "remove"])

    async def test_a_grab_without_a_task_comes_off_the_list(self) -> None:
        await self.ask("POST", "/v1/downloads/{row}/remove", query={"row": "grab:2"})
        self.assertEqual(self.status.calls, [("clear", [2])])

    async def test_the_programs_refusal_is_409(self) -> None:
        self.status.problem = "Download Station didn't answer"
        reply = await self.ask("POST", "/v1/downloads/{row}/pause", query={"row": "grab:1"})
        self.assertEqual((reply.status, reply.body["message"]), (409, "Download Station didn't answer"))

    async def test_clear_finished(self) -> None:
        await self.ask("POST", "/v1/downloads/clear-finished")
        self.assertEqual(self.status.calls, [("clear finished",)])
        assert self.status.latest is not None
        self.status.latest = self.status.latest.model_copy(update={"synced": False})
        self.seconds += 11
        await self.ask("POST", "/v1/downloads/clear-finished")
        self.assertEqual(self.status.calls[-1], ("clear", [2]))  # the ready grab, off the list

    async def test_again_and_block(self) -> None:
        await self.ask("POST", "/v1/downloads/{row}/again", query={"row": "grab:1"})
        await self.ask("POST", "/v1/downloads/{row}/block", query={"row": "grab:1"})
        self.assertEqual(self.again.entries, ["Gold Rush S17E08"])
        self.assertEqual(self.blocked, ["EDITH"])
        reply = await self.ask("POST", "/v1/downloads/{row}/again", query={"row": "task:t9"})
        self.assertEqual(reply.status, 404)  # a task added in the program has no title to fetch

    async def test_the_queue_and_give_ups(self) -> None:
        await self.ask("DELETE", "/v1/downloads/waiting/{key}", query={"key": "movie:438631"})
        self.assertEqual(self.queue.removed, [(MediaType.MOVIE, 438631, None, None)])
        await self.ask("POST", "/v1/downloads/given-up/{key}/again", query={"key": "episode:501"})
        self.assertEqual(self.given.tried, ["Gold Rush S17E10"])
        for path, key in (("/v1/downloads/waiting/{key}", "tv:1:1:1"),):
            self.assertEqual((await self.ask("DELETE", path, query={"key": key})).status, 404)

    async def test_a_row_thats_gone(self) -> None:
        reply = await self.ask("POST", "/v1/downloads/{row}/pause", query={"row": "grab:99"})
        self.assertEqual((reply.status, reply.body["error"]), (404, "no_longer_there"))

    async def test_actions_are_for_a_manager(self) -> None:
        for method, path in self.routes:
            if method == "GET" or path == "/v1/downloads/watching":  # the page, the ⬇ count and "I am looking" are for everyone
                continue
            with self.subTest(path=path):
                reply = await self.ask(method, path, query={"row": "grab:1", "key": "x"}, manager=False)
                self.assertEqual(reply.status, 403)
        self.assertEqual(self.status.calls, [])

    async def test_logs_never_name_a_release_or_title(self) -> None:
        with self.assertLogs("app.services.phone.downloads_page", logging.INFO) as logs:
            await self.ask("POST", "/v1/downloads/{row}/block", query={"row": "grab:1"})
            await self.ask("POST", "/v1/downloads/{row}/pause", query={"row": "grab:1"})
        text = "\n".join(logs.output)
        for secret in ("EDITH", "Gold", "abc"):
            self.assertNotIn(secret, text)


if __name__ == "__main__":
    unittest.main()
