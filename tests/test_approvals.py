"""Requests waiting for a library manager ("Ask first", design 2026-12-12): kept on the PC, one
per person and thing, answered once."""

from __future__ import annotations

import asyncio
import tempfile
import unittest
from collections.abc import Mapping
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from unittest import mock

from app.database import Database
from app.models import ProfileColour
from app.services import SettingsService
from app.services.approvals import Answer, Approvals, Ask, RequestBusy, RequestGone, Subject
from app.services.profiles import ProfileService
from app.services.watchlist import WatchlistService

NOW = datetime(2026, 12, 12, 12, 0, tzinfo=UTC)


def ask(thing: str = "download:movie:949", label: str = "Heat (1995)", **call: Any) -> Ask:
    return Ask(
        thing,
        "download",
        label,
        Subject(media="movie", tmdb_id=949),
        {"method": "POST", "path": "/v1/download", "query": {}, "body": {"id": 949}, **call},
    )


class ApprovalsCase(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "airgrabber.db"
        self.posted: list[tuple[str, dict[str, Any]]] = []
        self.done: list[tuple[int, Mapping[str, Any]]] = []
        self.answer = Answer(True, 200, {"message": "Sent"})
        self.gate: asyncio.Event | None = None
        self.now = NOW
        await self.open()
        self.kim = await self.profiles.add("Kim", ProfileColour.GREEN)

    async def open(self) -> None:
        self.db = await Database.open(self.path)
        self.addAsyncCleanup(self.db.close)
        settings = await SettingsService.load(self.db.settings)
        self.profiles = ProfileService(
            self.db.profiles, settings, mock.MagicMock(spec=WatchlistService)
        )
        await self.profiles.load()
        self.approvals = Approvals(
            self.db.requests, self.profiles, self.post, now=lambda: self.now
        )
        self.approvals.doer = self.do

    def post(self, kind: str, **values: Any) -> None:
        self.posted.append((kind, values))

    async def do(self, person: int, call: Mapping[str, Any]) -> Answer:
        self.done.append((person, call))
        if self.gate is not None:
            await self.gate.wait()
        return self.answer

    def kinds(self) -> list[str]:
        return [kind for kind, _ in self.posted]


class AskTests(ApprovalsCase):
    async def test_asking_keeps_it_and_tells_the_managers(self) -> None:
        kept = await self.approvals.ask(self.kim.id, ask())
        self.assertEqual(
            (kept.person_id, kept.person_name, kept.kind, kept.label, kept.asked_at),
            (self.kim.id, "Kim", "download", "Heat (1995)", NOW),
        )
        self.assertEqual((kept.media, kept.tmdb_id, kept.busy), ("movie", 949, False))
        self.assertEqual(await self.approvals.waiting(), (kept,))
        self.assertEqual(
            self.posted,
            [
                ("request_created", {"for_managers": True, "request_id": kept.id, "person": "Kim",
                                 "label": "Heat (1995)", "what": "download"}),
                ("requests_changed", {}),
            ],
        )
        self.assertEqual(self.done, [])

    async def test_the_same_thing_again_joins_the_open_one(self) -> None:
        first = await self.approvals.ask(self.kim.id, ask())
        self.posted.clear()
        self.now = NOW + timedelta(hours=1)
        again = await self.approvals.ask(self.kim.id, ask(body={"id": 949, "again": True}))
        self.assertEqual((again.id, again.asked_at), (first.id, NOW))
        self.assertEqual(len(await self.approvals.waiting()), 1)
        self.assertNotIn("request_created", self.kinds())  # no second knock on the door
        await self.approvals.approve(first.id)
        self.assertEqual(self.done[0][1]["body"], {"id": 949, "again": True})  # the latest ask

    async def test_each_person_has_their_own_oldest_first(self) -> None:
        await self.approvals.ask(self.kim.id, ask())
        self.now = NOW + timedelta(minutes=1)
        sam = await self.profiles.add("Sam", ProfileColour.PINK)
        await self.approvals.ask(sam.id, ask())
        everyone = await self.approvals.waiting()
        self.assertEqual([one.person_name for one in everyone], ["Kim", "Sam"])
        self.assertEqual([one.person_name for one in await self.approvals.waiting(sam.id)], ["Sam"])

    async def test_requests_survive_a_restart_and_go_with_their_person(self) -> None:
        await self.approvals.ask(self.kim.id, ask())
        await self.db.close()
        await self.open()
        self.assertEqual([one.label for one in await self.approvals.waiting()], ["Heat (1995)"])
        await self.profiles.remove(self.kim.id)
        self.assertEqual(await self.approvals.waiting(), ())


class AnswerTests(ApprovalsCase):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        self.request = await self.approvals.ask(self.kim.id, ask())
        self.posted.clear()

    async def test_approving_does_it_for_that_person_and_tells_them(self) -> None:
        answer = await self.approvals.approve(self.request.id)
        self.assertEqual(answer, self.answer)
        [(person, call)] = self.done
        self.assertEqual((person, call["path"], call["body"]), (self.kim.id, "/v1/download", {"id": 949}))
        self.assertEqual(await self.approvals.waiting(), ())
        self.assertEqual(
            self.posted,
            [
                ("request_approved", {"for_person": self.kim.id, "request_id": self.request.id,
                                      "label": "Heat (1995)", "what": "download"}),
                ("requests_changed", {}),
            ],
        )
        with self.assertRaises(RequestGone):
            await self.approvals.approve(self.request.id)

    async def test_an_approval_that_didnt_go_through_keeps_the_request(self) -> None:
        self.answer = Answer(False, 502, {"message": "No sources"})
        self.assertEqual(await self.approvals.approve(self.request.id), self.answer)
        [still] = await self.approvals.waiting()
        self.assertEqual((still.id, still.busy), (self.request.id, False))
        self.assertNotIn("request_approved", self.kinds())

    async def test_a_doer_that_fails_leaves_it_waiting(self) -> None:
        async def broken(person: int, call: Mapping[str, Any]) -> Answer:
            raise OSError("no")

        self.approvals.doer = broken
        with self.assertRaises(OSError):
            await self.approvals.approve(self.request.id)
        self.assertEqual([one.busy for one in await self.approvals.waiting()], [False])

    async def test_two_managers_at_once_do_it_once(self) -> None:
        self.gate = asyncio.Event()
        first = asyncio.ensure_future(self.approvals.approve(self.request.id))
        while not self.done:
            await asyncio.sleep(0)
        self.assertEqual([one.busy for one in await self.approvals.waiting()], [True])
        for answer in (
            self.approvals.approve, self.approvals.decline, self.approvals.withdraw
        ):
            with self.assertRaises(RequestBusy):
                await answer(self.request.id)
        self.gate.set()
        await first
        self.assertEqual(len(self.done), 1)

    async def test_declining_tells_the_person_and_does_nothing(self) -> None:
        await self.approvals.decline(self.request.id)
        self.assertEqual((self.done, await self.approvals.waiting()), ([], ()))
        self.assertEqual(
            self.posted[0],
            ("request_declined", {"for_person": self.kim.id, "request_id": self.request.id,
                                  "label": "Heat (1995)", "what": "download"}),
        )
        with self.assertRaises(RequestGone):
            await self.approvals.decline(self.request.id)

    async def test_withdrawing_says_nothing_to_anyone(self) -> None:
        await self.approvals.withdraw(self.request.id)
        self.assertEqual((await self.approvals.waiting(), self.kinds()), ((), ["requests_changed"]))

    async def test_the_window_hears_every_change(self) -> None:
        heard: list[int] = []
        stop = self.approvals.subscribe(lambda: heard.append(1))
        await self.approvals.ask(self.kim.id, ask("download:movie:11"))
        await self.approvals.decline(self.request.id)
        stop()
        await self.approvals.withdraw((await self.approvals.waiting())[0].id)
        self.assertEqual(len(heard), 2)

    async def test_the_log_never_names_anything(self) -> None:
        with self.assertLogs("app.services.approvals", "INFO") as logs:
            await self.approvals.approve(self.request.id)
        said = "\n".join(logs.output)
        self.assertNotIn("Heat", said)
        self.assertNotIn("Kim", said)
