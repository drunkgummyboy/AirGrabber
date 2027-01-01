"""`GET /v1/bell` and `POST /v1/bell/read` (app/services/phone/bell.py), over a real notice store
and fakes of the requests, MediaForge's waiting files and the sites."""

from __future__ import annotations

import logging
import tempfile
import unittest
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from app.database import Database
from app.models import PairedPhone, ProfileColour, ProwlarrState, ProwlarrStatus
from app.models.rights import ApprovalRequest
from app.models.rights import MANAGER, Rights
from app.services.journey import Sorting
from app.services.notice_store import NoticeStore
from app.services.notices import Notices
from app.services.phone.bell import PhoneBell
from app.services.phone.server import Reply, Request

NOW = datetime(2026, 12, 13, 12, 0, tzinfo=UTC)


def phone(device: str = "tablet", profile_id: int = 1) -> PairedPhone:
    return PairedPhone(
        id=device, name="Tablet", token_hash="h", profile_id=profile_id, paired_at=NOW
    )


class Clock:
    def __init__(self) -> None:
        self.now = NOW

    def __call__(self) -> datetime:
        return self.now


class BellCase(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        folder = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(folder.cleanup)
        self.db = await Database.open(Path(folder.name) / "airgrabber.db")
        self.addAsyncCleanup(self.db.close)
        self.clock = Clock()
        self.notices = Notices(clock=self.clock)
        self.store = NoticeStore(self.db.notices, now=self.clock)
        self.notices.subscribe(self.store.hear)
        self.requests: list[ApprovalRequest] = []
        self.sorting: list[Sorting] = []
        self.resting: tuple[str, ...] = ()
        self.built_in = 4
        self.prowlarr = ProwlarrStatus(state=ProwlarrState.NOT_INSTALLED)
        self.prowlarr_asked = 0

        async def waiting() -> tuple[ApprovalRequest, ...]:
            return tuple(self.requests)

        async def prowlarr() -> ProwlarrStatus:
            self.prowlarr_asked += 1
            return self.prowlarr

        self.bell = PhoneBell(
            self.store,
            waiting=waiting,
            sorting=lambda: tuple(self.sorting),
            resting=lambda: self.resting,
            built_in=lambda: self.built_in,
            prowlarr=prowlarr,
            post=self.notices.post,
            now=self.clock,
        )

    async def get(
        self, rights: Rights = MANAGER, device: str = "tablet", profile_id: int = 1
    ) -> dict[str, Any]:
        handler = self.bell.routes()[("GET", "/v1/bell")]
        reply = await handler(
            Request("GET", "/v1/bell", {}, {}, phone(device, profile_id), rights=rights)
        )
        self.assertEqual(reply.status, 200)
        assert isinstance(reply, Reply)
        return reply.body

    async def read(self, body: dict[str, Any], device: str = "tablet") -> Reply:
        handler = self.bell.routes()[("POST", "/v1/bell/read")]
        reply = await handler(
            Request("POST", "/v1/bell/read", {}, body, phone(device), rights=MANAGER)
        )
        assert isinstance(reply, Reply)
        return reply


class ItemTests(BellCase):
    async def test_the_kept_notices_newest_first_and_unread(self) -> None:
        self.notices.post("auto_downloaded", label="Gold Rush S17E08", quality="1080p")
        self.clock.now += timedelta(minutes=5)
        self.notices.post("auto_gave_up", label="Stick S01E01")
        body = await self.get()
        self.assertEqual((body["unread"], body["needs_you"]), (2, []))
        first, second = body["items"]
        self.assertEqual(
            (first["kind"], first["label"], first["read"], first["at"]),
            ("auto_gave_up", "Stick S01E01", False, self.clock.now.isoformat(timespec="seconds")),
        )
        self.assertEqual((second["kind"], second["quality"]), ("auto_downloaded", "1080p"))
        self.assertIsInstance(first["id"], int)

    async def test_someone_elses_and_the_managers_notices_are_left_out(self) -> None:
        sarah = (await self.db.profiles.add("Sarah", ProfileColour.BLUE, NOW)).id
        self.notices.post("request_approved", for_person=sarah, request_id=3, label="x")
        self.notices.post("report_received", for_managers=True, count=1)
        self.assertEqual(
            [one["kind"] for one in (await self.get(rights=Rights()))["items"]], []
        )
        hers = await self.get(rights=Rights(), profile_id=sarah)
        self.assertEqual([one["kind"] for one in hers["items"]], ["request_approved"])
        theirs = await self.get()
        self.assertEqual([one["kind"] for one in theirs["items"]], ["report_received"])

    async def test_reading_is_per_device(self) -> None:
        self.notices.post("auto_gave_up", label="A")
        self.notices.post("auto_gave_up", label="B")
        newest = (await self.get())["items"][0]["id"]
        reply = await self.read({"ids": [newest]})
        self.assertEqual((reply.status, reply.body), (200, {"unread": 1}))
        self.assertEqual([one["read"] for one in (await self.get())["items"]], [True, False])
        self.assertEqual((await self.get(device="phone"))["unread"], 2)

    async def test_mark_all_as_read(self) -> None:
        self.notices.post("auto_gave_up", label="A")
        self.notices.post("auto_gave_up", label="B")
        self.assertEqual((await self.read({"all": True})).body, {"unread": 0})
        self.assertEqual((await self.get())["unread"], 0)

    async def test_bad_bodies_are_refused(self) -> None:
        for body in ({}, {"ids": "1"}, {"ids": [True]}, {"ids": ["1"]}, {"all": "yes"}):
            with self.subTest(body=body):
                self.assertEqual((await self.read(body)).status, 400)

    async def test_the_log_has_counts_only(self) -> None:
        self.notices.post("auto_gave_up", label="Stick S01E01")
        with self.assertLogs("app", logging.DEBUG) as logs:
            await self.get()
        self.assertNotIn("Stick", " ".join(logs.output))


class NeedsYouTests(BellCase):
    def request(self) -> ApprovalRequest:
        return ApprovalRequest(
            id=5, person_id=2, person_name="Sarah", kind="download", label="Paper Kingdoms",
            asked_at=NOW, busy=False,
        )

    async def test_ask_first_requests_for_who_can_answer(self) -> None:
        self.requests = [self.request()]
        body = await self.get()
        (one,) = body["needs_you"]
        self.assertEqual(
            (one["type"], one["id"], one["kind"], one["label"], one["person"]),
            ("request", 5, "download", "Paper Kingdoms", {"id": 2, "name": "Sarah"}),
        )
        self.assertEqual(body["unread"], 1)
        self.assertEqual((await self.get(rights=Rights()))["needs_you"], [])

    async def test_a_new_ask_is_a_kept_item_for_managers_and_counts_once(self) -> None:
        self.requests = [self.request()]
        self.notices.post(
            "request_created", for_managers=True, request_id=5, person="Sarah",
            label="Paper Kingdoms", what="download",
        )
        body = await self.get()
        (item,) = body["items"]
        self.assertEqual(
            (item["kind"], item["person"], item["label"], item["what"], item["read"]),
            ("request_created", "Sarah", "Paper Kingdoms", "download", False),
        )
        self.assertEqual(len(body["needs_you"]), 1)
        self.assertEqual(body["unread"], 1)  # the waiting request, not the line about it as well
        reply = await self.read({"all": True})
        self.assertEqual(reply.body, {"unread": 1})  # still waiting for an answer
        self.requests = []
        self.assertEqual((await self.get())["unread"], 0)  # answered elsewhere, read here
        self.assertEqual((await self.get(rights=Rights()))["items"], [])  # not for viewers

    async def test_matches_to_choose_for_who_may_use_mediaforge(self) -> None:
        self.sorting = [
            Sorting(title="Black Doves", season=2, episode=1, names=("secret.file",),
                    needs="match", message="", item_id=4, path_key="abc"),
            Sorting(title="Other", season=None, episode=None, names=("y",), needs="pc",
                    message="The name is taken.", item_id=5, path_key="def"),
        ]
        body = await self.get()
        self.assertEqual(
            body["needs_you"],
            [{"type": "forge_choice", "title": "Black Doves", "season": 2, "episode": 1,
              "id": 4, "path_key": "abc"}],
        )
        self.assertNotIn("secret", str(body))
        self.assertEqual((await self.get(rights=Rights()))["needs_you"], [])

    async def test_sites_that_keep_failing(self) -> None:
        self.resting = ("Bitsearch",)
        self.prowlarr = ProwlarrStatus(
            state=ProwlarrState.CONNECTED_LOCAL, sites=5, sites_failing=4
        )
        (one,) = (await self.get())["needs_you"]
        self.assertEqual(
            one,
            {"type": "sites", "names": ["Bitsearch"], "failing": 4, "total": 5,
             "text": "Bitsearch didn't answer · 1 of 5 sites working"},
        )
        self.assertEqual((await self.get(rights=Rights()))["needs_you"], [])

    async def told(self, resting: tuple[str, ...], status: ProwlarrStatus, built_in: int = 4) -> bool:
        self.resting, self.prowlarr, self.built_in = resting, status, built_in
        self.clock.now += timedelta(minutes=6)
        return bool((await self.get())["needs_you"])

    async def test_a_site_or_two_that_fail_are_no_message_while_most_still_answer(self) -> None:
        """The owner's NAS, 2026-12-31: Bitsearch's own site was down, the others found 50 downloads."""
        five = ProwlarrStatus(state=ProwlarrState.CONNECTED_LOCAL, sites=5, sites_failing=0)
        self.assertFalse(await self.told(("Bitsearch",), five))
        self.assertFalse(await self.told(("Bitsearch", "YTS"), five.model_copy(update={"sites_failing": 2})))
        self.assertFalse(await self.told(("Bitsearch",), ProwlarrStatus(state=ProwlarrState.NOT_INSTALLED)))
        self.assertFalse(await self.told((), five.model_copy(update={"sites_failing": 4})))

    async def test_most_of_them_failing_is_told(self) -> None:
        none = ProwlarrStatus(state=ProwlarrState.NOT_INSTALLED)
        self.assertFalse(await self.told(("Bitsearch", "YTS"), none))  # half still answer
        self.assertTrue(await self.told(("Bitsearch", "YTS", "EZTV"), none))
        self.assertTrue(await self.told(("Bitsearch",), none, built_in=1))
        five = ProwlarrStatus(state=ProwlarrState.CONNECTED_LOCAL, sites=5, sites_failing=5)
        self.assertTrue(await self.told((), five))  # 5 of 9
        self.assertTrue(await self.told((), five.model_copy(update={"sites_failing": 3}), built_in=0))

    async def test_prowlarr_itself_not_answering_is_always_told(self) -> None:
        """Most of the searching goes through it."""
        for state in (ProwlarrState.NOT_CONNECTED, ProwlarrState.NOT_RUNNING, ProwlarrState.CONNECTED_REMOTE):
            self.assertTrue(await self.told(("Prowlarr",), ProwlarrStatus(state=state)))

    async def test_prowlarr_is_asked_at_most_every_five_minutes(self) -> None:
        await self.get()
        await self.get()
        self.assertEqual(self.prowlarr_asked, 1)
        self.clock.now += timedelta(minutes=6)
        await self.get()
        self.assertEqual(self.prowlarr_asked, 2)

    async def test_a_prowlarr_that_is_still_starting_is_no_warning_and_is_asked_again_soon(self) -> None:
        answers: list[BaseException | ProwlarrStatus] = [TimeoutError(), ProwlarrStatus(state=ProwlarrState.CONNECTED_LOCAL, sites=5, sites_failing=5)]

        async def starting() -> ProwlarrStatus:
            answer = answers.pop(0)
            if isinstance(answer, BaseException):
                raise answer
            return answer

        self.bell._prowlarr = starting
        with self.assertNoLogs("app.services.phone.bell", level="WARNING"):
            self.assertEqual((await self.get())["needs_you"], [])  # the bell answers without it
        self.clock.now += timedelta(seconds=40)  # not the five minutes of a settled answer
        (one,) = (await self.get())["needs_you"]
        self.assertEqual(one["failing"], 5)

    async def test_any_other_failure_of_prowlarr_is_still_a_warning_and_waits_five_minutes(self) -> None:
        asked = []

        async def broken() -> ProwlarrStatus:
            asked.append(1)
            raise RuntimeError("boom")

        self.bell._prowlarr = broken
        with self.assertLogs("app.services.phone.bell", level="WARNING") as logged:
            await self.get()
        self.assertIn("RuntimeError", logged.output[0])
        self.assertNotIn("boom", logged.output[0])
        self.clock.now += timedelta(seconds=40)
        await self.get()
        self.assertEqual(len(asked), 1)

    async def test_nothing_wrong_nothing_to_say(self) -> None:
        self.assertEqual((await self.get())["needs_you"], [])


class SignalTests(BellCase):
    async def test_something_new_and_reading_are_said(self) -> None:
        store = NoticeStore(
            self.db.notices, now=self.clock,
            kept_one=lambda: self.notices.post("bell_changed"),
        )
        self.notices.subscribe(store.hear)
        self.notices.post("auto_gave_up", label="A")
        await store.flush()
        self.assertEqual(len(self.notices.of_kind("bell_changed")), 1)
        await self.read({"all": True})
        self.assertEqual(len(self.notices.of_kind("bell_changed")), 2)


if __name__ == "__main__":
    unittest.main()
