"""`POST /v1/releases` marks the release the person already has (`had`: "now", "before", null) and
`/v1/grab` refuses the very release being replaced (docs/companion/2026-12-29-already-had-release-contract.md).
Fake sources, a fake history and a fake Downloads page: nothing is searched or sent for real."""

from __future__ import annotations

import asyncio
from typing import Any
from unittest import mock

from app.models import (
    DownloadEntry,
    DownloadRecord,
    DownloadsOverview,
    DownloadState,
    MediaType,
    TorrentRelease,
)
from app.services.phone.server import Reply, Request
from app.services.replace_download import DownloadReplacer
from app.services.stuck_downloads import StuckWatch
from tests.test_phone_coming_up import DUNE, SEVERANCE
from tests.test_phone_downloads import EPISODE_BODY, MOVIE_BODY, DownloadsCase
from tests.test_search import MIB, fake, streaming

# What the person has: the 2160p one (grab 313), tried before: the 720p one (grab 300).
MINE = "Severance.S02E01.2160p.WEB-DL.DDP5.1.H.265-iT"
TRIED = "Severance.S02E01.720p.WEB.x264-OLD"
BEST = "Severance.S02E01.1080p.WEB.x264-GROUP"
NEW = "Severance.S02E01.1080p.BluRay.x264-OTHER"


def record(grab_id: int, title: str, h: int | None, *, size: int | None = 4000 * MIB,
           episode: int | None = 1) -> DownloadRecord:
    return DownloadRecord(
        id=grab_id, media_type=MediaType.TV, media_id=SEVERANCE, season=2, episode=episode,
        release_title=title, size_bytes=size, info_hash=None if h is None else f"{h:040x}",
    )


def entry(grab: DownloadRecord, state: DownloadState = DownloadState.DOWNLOADING) -> DownloadEntry:
    return DownloadEntry(record=grab, title="Severance S02E01", state=state, progress=0.5)


class LiveStatus:
    """DownloadStatusService as the replacer uses it, reading what the test's Downloads page holds."""

    def __init__(self, case: HadCase) -> None:
        self._case = case
        self.remove = mock.AsyncMock(return_value=None)

    @property
    def latest(self) -> DownloadsOverview | None:
        return self._case.status.latest  # type: ignore[no-any-return]


class HadCase(DownloadsCase):
    async def asyncSetUp(self) -> None:
        self.program = LiveStatus(self)
        self.replacer = DownloadReplacer(self.program, mock.Mock(spec=StuckWatch))
        await super().asyncSetUp()
        self.mine = record(313, MINE, 10)
        self.tried = record(300, TRIED, 11, size=1000 * MIB)
        self.history([self.mine, self.tried])
        self.page(self.mine)
        self.use_sources(
            self.good(BEST, h=20, seeders=900), self.good(NEW, h=21, seeders=40),
            self.good(MINE, h=10, seeders=200, size=4000 * MIB),
            self.good(TRIED, h=11, seeders=30),
        )

    def history(self, grabs: list[DownloadRecord] | None) -> None:
        self.grabs.grabs_of = mock.AsyncMock(return_value=grabs)

    def page(self, *grabs: DownloadRecord, state: DownloadState = DownloadState.DOWNLOADING) -> None:
        self.status.latest = DownloadsOverview(
            entries=tuple(entry(grab, state) for grab in grabs), synced=True
        )

    async def listed(self, body: dict[str, Any] | None = None, **more: Any) -> dict[str, Any]:
        reply = await self.post("/v1/releases", {**(body or EPISODE_BODY), **more})
        self.assertEqual(reply.status, 200, reply.body)
        return reply.body

    @staticmethod
    def had(body: dict[str, Any], *, hidden: bool = False) -> dict[str, str | None]:
        return {item["title"]: item["had"] for item in body["hidden" if hidden else "releases"]}


class MarkTests(HadCase):
    async def test_now_before_and_null_with_replaces(self) -> None:
        body = await self.listed(replaces="grab:313")
        self.assertEqual(
            self.had(body), {MINE: "now", TRIED: "before", BEST: None, NEW: None}
        )

    async def test_the_same_info_hash_is_the_same_release_whatever_its_name(self) -> None:
        self.use_sources(self.good("Severance S02E01 2160p iT WEB", h=10, source="prowlarr:Lime"))
        body = await self.listed(replaces="grab:313")
        self.assertEqual(self.had(body), {"Severance S02E01 2160p iT WEB": "now"})

    async def test_the_same_name_with_dots_against_spaces_and_another_hash(self) -> None:
        name = "Severance S02E01 2160p WEB DL DDP5 1 H 265 iT"  # another site's spelling and hash
        self.use_sources(self.good(name, h=99, size=4010 * MIB))
        self.assertEqual(self.had(await self.listed(replaces="grab:313")), {name: "now"})

    async def test_the_same_short_name_with_another_size_is_not_marked(self) -> None:
        short = "Severance.S02E01.1080p.WEB"
        mine = record(313, short, 10, size=1000 * MIB)
        self.history([mine])
        self.page(mine)
        self.use_sources(self.good(short, h=50, size=2500 * MIB), self.good(short + "x", h=51))
        body = await self.listed(replaces="grab:313")
        self.assertEqual(self.had(body), {short: None, short + "x": None})

    async def test_a_merged_release_is_marked_by_what_it_was_merged_from(self) -> None:
        self.use_indexers(
            fake("one", result=[self.good(MINE, h=10, size=4000 * MIB)]),
            fake("two", result=[self.good("Severance S02E01 2160p iT", h=10, source="two")]),
        )
        body = await self.listed(replaces="grab:313")
        (item,) = body["releases"]
        self.assertIn("+", item["source"])
        self.assertEqual(item["had"], "now")

    async def test_without_replaces_a_grab_the_page_lists_is_now(self) -> None:
        body = await self.listed()
        self.assertEqual(self.had(body)[MINE], "now")
        self.assertEqual(self.had(body)[TRIED], "before")
        # A finished one the page still lists counts too.
        self.page(self.mine, state=DownloadState.READY)
        self.assertEqual(self.had(await self.listed())[MINE], "now")

    async def test_with_replaces_only_that_grab_is_now(self) -> None:
        second = record(314, BEST, 20, size=1000 * MIB)  # the page lists another grab of the title too
        self.history([self.mine, self.tried, second])
        self.page(self.mine, second)
        self.assertEqual(self.had(await self.listed())[BEST], "now")
        body = await self.listed(replaces="grab:313")
        self.assertEqual((self.had(body)[MINE], self.had(body)[BEST]), ("now", "before"))

    async def test_a_grab_only_the_history_has_is_before(self) -> None:
        self.page()  # the page lists nothing
        body = await self.listed()
        self.assertEqual(self.had(body)[MINE], "before")
        self.assertEqual(self.had(await self.listed(replaces="grab:313"))[MINE], "before")

    async def test_the_page_of_another_title_marks_nothing_now(self) -> None:
        other = record(77, MINE, 10, episode=2)
        self.page(other)
        self.history([])
        self.assertEqual(set(self.had(await self.listed()).values()), {None})

    async def test_hidden_releases_carry_it_too(self) -> None:
        cam = "Severance.S02E01.HDCAM.x264-GROUP"
        self.history([self.mine, record(250, cam, 31, size=900 * MIB)])
        self.use_sources(self.good(BEST, h=20), self.good(cam, h=31, seeders=400))
        body = await self.listed(replaces="grab:313")
        self.assertEqual(self.had(body, hidden=True), {cam: "before"})
        self.assertEqual(self.had(body), {BEST: None})

    async def test_a_film_is_marked_like_an_episode(self) -> None:
        from datetime import date

        from tests.test_phone_coming_up import film

        await self.want(film(release_date=date(2021, 10, 22)), digital=date(2021, 10, 22))
        dune = DownloadRecord(
            id=8, media_type=MediaType.MOVIE, media_id=DUNE, release_title="Dune.2021.1080p.WEB-X",
            info_hash=f"{70:040x}", size_bytes=2000 * MIB,
        )
        self.history([dune])
        self.status.latest = DownloadsOverview(
            entries=(DownloadEntry(record=dune, title="Dune (2021)", state=DownloadState.READY),)
        )
        self.use_sources(
            self.good("Dune.2021.1080p.WEB-X", h=70, size=2000 * MIB),
            self.good("Dune.2021.1080p.BluRay-Y", h=71),
        )
        body = await self.listed(MOVIE_BODY)
        self.assertEqual(self.had(body), {"Dune.2021.1080p.WEB-X": "now", "Dune.2021.1080p.BluRay-Y": None})


class EarlyAndFollowUpTests(HadCase):
    async def test_an_early_answer_and_the_rest_carry_it_alike(self) -> None:
        gate = asyncio.Event()
        slow = self.good(MINE, h=10, size=4000 * MIB, source="prowlarr:Lime")
        self.use_indexers(fake("quick", result=[self.good(BEST, h=20)]), fake("slow", result=[slow], gate=gate))
        early = await self.listed(early=True, replaces="grab:313")
        self.assertEqual(self.had(early), {BEST: None})
        gate.set()
        rest = await self.listed(search_id=early["search_id"], replaces="grab:313")
        self.assertEqual(self.had(rest), {BEST: None, MINE: "now"})

    async def test_the_early_answer_streams_a_release_the_person_has(self) -> None:
        gate = asyncio.Event()  # the site's full answer waits: what streamed is all the early answer has
        self.use_indexers(
            streaming(
                "fast", early=[self.good(MINE, h=10, size=4000 * MIB)],
                result=[self.good(BEST, h=20)], gate=gate,
            )
        )
        early = await self.listed(early=True)
        self.assertTrue(early["searching"])
        self.assertEqual(self.had(early), {MINE: "now"})

    async def test_replaces_is_not_part_of_what_the_releases_were_asked_about(self) -> None:
        body = await self.listed(replaces="grab:313")
        ref = body["releases"][0]["ref"]
        rule = self.service.asks()[("POST", "/v1/grab")]
        asked = await rule.describe(Request("POST", "/v1/grab", {}, {"ref": ref}, self.phone))
        assert asked is not None and not isinstance(asked, Reply)
        self.assertNotIn("replaces", asked.call["asked"])


class StarTests(HadCase):
    async def test_the_star_without_replaces_is_what_a_tap_takes(self) -> None:
        body = await self.listed()
        self.assertEqual([i["title"] for i in body["releases"] if i["recommended"]], [BEST])

    async def test_with_replaces_the_star_goes_to_the_best_one_without_a_had(self) -> None:
        self.history([self.mine, self.tried, record(301, BEST, 20, size=1000 * MIB)])
        body = await self.listed(replaces="grab:313")
        self.assertEqual([i["title"] for i in body["releases"] if i["recommended"]], [NEW])
        (starred,) = [i for i in body["releases"] if i["recommended"]]
        self.assertTrue(starred["reason"])
        self.assertEqual(self.had(body)[BEST], "before")  # tried before: listed, never starred again

    async def test_with_replaces_no_star_when_every_acceptable_one_has_it(self) -> None:
        self.history(
            [self.mine, self.tried, record(301, BEST, 20, size=1000 * MIB),
             record(302, NEW, 21, size=1000 * MIB)]
        )
        body = await self.listed(replaces="grab:313")
        self.assertEqual([i["title"] for i in body["releases"] if i["recommended"]], [])
        self.assertTrue(all("reason" not in i for i in body["releases"]))

    async def test_a_replaces_that_does_not_count_leaves_the_star_alone(self) -> None:
        self.history([self.mine, self.tried, record(301, BEST, 20, size=1000 * MIB)])
        self.page(self.mine, record(6, MINE, 10, episode=2))
        for replaces in ("grab:999", "grab:6", 5, "task:old"):
            with self.subTest(replaces=replaces):
                body = await self.listed(replaces=replaces)
                self.assertEqual([i["title"] for i in body["releases"] if i["recommended"]], [BEST])


class OddReplacesTests(HadCase):
    async def test_nothing_is_refused_for_replaces(self) -> None:
        other = record(6, MINE, 10, episode=2)
        for replaces in ("grab:999", "grab:6", 5, ["grab:313"], "", "task:old", None):
            with self.subTest(replaces=replaces):
                self.page(self.mine, other)
                reply = await self.post("/v1/releases", {**EPISODE_BODY, "replaces": replaces})
                self.assertEqual(reply.status, 200, reply.body)
                # As if it wasn't sent: the page's grab of this title is "now".
                self.assertEqual(self.had(reply.body)[MINE], "now")

    async def test_replaces_needs_no_right_and_no_replacer(self) -> None:
        self.replacer = None
        self.use_sources(self.good(MINE, h=10, size=4000 * MIB))
        phone = self.phone.model_copy(update={"manager": False})
        reply = await self.post("/v1/releases", {**EPISODE_BODY, "replaces": "grab:313"}, phone)
        self.assertEqual(reply.status, 200, reply.body)
        self.assertEqual(self.had(reply.body), {MINE: "now"})


class HistoryTests(HadCase):
    async def test_the_history_is_read_once_per_answer(self) -> None:
        await self.listed(replaces="grab:313")
        self.grabs.grabs_of.assert_awaited_once()
        self.grabs.grabs_of.reset_mock()
        await self.listed()
        self.grabs.grabs_of.assert_awaited_once()

    async def test_a_history_that_cannot_be_read_leaves_the_list_unmarked(self) -> None:
        self.history(None)
        body = await self.listed(replaces="grab:313")
        self.assertEqual(set(self.had(body).values()), {None})
        self.assertEqual(len(body["releases"]), 4)

    async def test_a_history_that_raises_leaves_the_list_unmarked(self) -> None:
        self.grabs.grabs_of = mock.AsyncMock(side_effect=OSError("disk SECRET-PATH"))
        with self.assertLogs("app.services.phone.downloads", level="DEBUG") as logs:
            body = await self.listed(replaces="grab:313")
        self.assertEqual(set(self.had(body).values()), {None})
        self.assertEqual(len(body["releases"]), 4)
        text = "\n".join(logs.output)  # the kind of failure, never its words or a release
        for word in ("SECRET-PATH", "WEB-DL", "x264", MINE):
            self.assertNotIn(word, text)


class GrabTheOneBeingReplacedTests(HadCase):
    async def refs(self, **more: Any) -> dict[str, str]:
        body = await self.listed(**more)
        return {item["title"]: item["ref"] for item in body["releases"]}

    async def test_the_very_release_being_replaced_is_refused_before_anything_is_sent(self) -> None:
        refs = await self.refs(replaces="grab:313")
        reply = await self.post("/v1/grab", {"ref": refs[MINE], "replaces": "grab:313"})
        self.assertEqual((reply.status, reply.body["error"]), (409, "failed"))
        self.assertEqual(reply.body["message"], "You already have this one, so choose another.")
        self.grabs.grab.assert_not_awaited()
        self.program.remove.assert_not_awaited()
        # The ref isn't used up: it still grabs where nothing is replaced.
        again = await self.post("/v1/grab", {"ref": refs[MINE]})
        self.assertEqual(again.body["outcome"], "grabbed")

    async def test_an_older_app_is_stopped_too(self) -> None:
        # It never asked /v1/releases with `replaces`, so its list had no marks.
        refs = await self.refs()
        reply = await self.post("/v1/grab", {"ref": refs[MINE], "replaces": "grab:313"})
        self.assertEqual((reply.status, reply.body["error"]), (409, "failed"))

    async def test_one_tried_before_can_be_chosen(self) -> None:
        refs = await self.refs(replaces="grab:313")
        reply = await self.post("/v1/grab", {"ref": refs[TRIED], "replaces": "grab:313"})
        self.assertEqual(reply.body["outcome"], "grabbed", reply.body)
        self.assertIs(reply.body["replaced"], True)

    async def test_without_replaces_the_same_one_can_be_downloaded_again(self) -> None:
        refs = await self.refs()
        reply = await self.post("/v1/grab", {"ref": refs[MINE]})
        self.assertEqual(reply.body["outcome"], "grabbed", reply.body)

    async def test_a_row_that_is_gone_does_not_stop_it(self) -> None:
        refs = await self.refs()
        reply = await self.post("/v1/grab", {"ref": refs[MINE], "replaces": "grab:999"})
        self.assertEqual(reply.body["outcome"], "grabbed", reply.body)

    async def test_the_same_name_with_another_hash_is_stopped_too(self) -> None:
        name = "Severance S02E01 2160p WEB DL DDP5 1 H 265 iT"
        self.use_sources(self.good(name, h=99, size=4010 * MIB))
        ref = (await self.listed(replaces="grab:313"))["releases"][0]["ref"]
        reply = await self.post("/v1/grab", {"ref": ref, "replaces": "grab:313"})
        self.assertEqual((reply.status, reply.body["error"]), (409, "failed"))


class AfterApprovalTests(HadCase):
    async def test_asking_first_about_the_very_release_is_refused_at_once(self) -> None:
        ref = (await self.listed(replaces="grab:313"))["releases"][0]["ref"]
        title = next(i["ref"] for i in (await self.listed())["releases"] if i["title"] == MINE)
        rule = self.service.asks()[("POST", "/v1/grab")]
        asked = await rule.describe(
            Request("POST", "/v1/grab", {}, {"ref": title, "replaces": "grab:313"}, self.phone)
        )
        assert isinstance(asked, Reply)
        self.assertEqual((asked.status, asked.body["error"]), (409, "failed"))
        other = await rule.describe(
            Request("POST", "/v1/grab", {}, {"ref": ref, "replaces": "grab:313"}, self.phone)
        )
        self.assertNotIsInstance(other, Reply)

    async def test_an_approved_replay_of_the_very_release_sends_nothing(self) -> None:
        rule = self.service.asks()[("POST", "/v1/grab")]
        assert rule.replay is not None
        keep = {"asked": EPISODE_BODY, "id": None, "memory": {}, "title": MINE, "size": 4000 * MIB}
        replay = Request("POST", "/v1/grab", {}, {"ref": "x", "replaces": "grab:313"}, self.phone)
        reply = await rule.replay(replay, keep)
        self.assertEqual((reply.status, reply.body["error"]), (409, "failed"))
        self.grabs.grab.assert_not_awaited()
        self.program.remove.assert_not_awaited()

    async def test_an_approved_replay_of_another_release_replaces_as_before(self) -> None:
        rule = self.service.asks()[("POST", "/v1/grab")]
        assert rule.replay is not None
        keep = {"asked": EPISODE_BODY, "id": None, "memory": {}, "title": BEST, "size": 1000 * MIB}
        replay = Request("POST", "/v1/grab", {}, {"ref": "x", "replaces": "grab:313"}, self.phone)
        reply = await rule.replay(replay, keep)
        self.assertEqual(reply.body["outcome"], "grabbed", reply.body)
        self.assertIs(reply.body["replaced"], True)
        self.grabs.grab.assert_awaited_once()
