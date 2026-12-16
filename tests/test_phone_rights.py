"""Rights per person over the real phone server (design 2026-12-12): each route goes by the right
of the person the phone follows, whatever the phone says."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from app.models import FAMILY, MANAGER, Allow, ProfileColour, Removal, Rights
from app.services.approvals import Answer, Approvals, Ask
from app.services.notices import Notices
from app.services.phone.requests_api import PhoneRequests
from app.services.phone.server import (
    Handler,
    Reply,
    Request,
    download_only,
    downloads_only,
    follow_only,
    forge_only,
    manager_only,
    may_download,
    may_unfollow,
)
from tests.test_phone_service import ServiceCase

NOTHING = Rights()
CHECKS = {
    "download": download_only,
    "stop": may_download,
    "follow": follow_only,
    "unfollow": may_unfollow,
    "downloads": downloads_only,
    "forge": forge_only,
    "settings": manager_only,
}


async def _done(request: Request) -> Reply:
    return Reply(200, {})


class RouteCheckTests(ServiceCase):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        routes: dict[tuple[str, str], Handler] = {
            ("POST", f"/v1/test/{name}"): check(_done) for name, check in CHECKS.items()
        }
        self.service = self.make_service(routes)
        await self.service.set_on(True)
        await self.pair("First")  # the first device: the first person's, a manager
        self.person = await self.profiles.add("Kim", ProfileColour.GREEN)
        _, body = await self.pair("Kim's phone", self.person.id)
        self.token = body["token"]

    async def allowed(self, rights: Rights) -> set[str]:
        """The checks Kim's phone gets through, the refusals being 403."""
        await self.profiles.set_rights(self.person.id, rights)
        through: set[str] = set()
        for name in CHECKS:
            status, body = await self.ask("POST", f"/v1/test/{name}", {}, token=self.token)
            if status == 200:
                through.add(name)
            else:
                refusal = "not_manager" if name == "settings" else "not_allowed"
                self.assertEqual((status, body["error"]), (403, refusal), name)
        return through

    async def test_each_route_goes_by_its_own_right(self) -> None:
        cases: list[tuple[Rights, set[str]]] = [
            (NOTHING, set()),
            (MANAGER, set(CHECKS)),
            (NOTHING.model_copy(update={"download": Allow.YES}), {"download", "stop"}),
            (NOTHING.model_copy(update={"download": Allow.ASK}), {"stop"}),
            (NOTHING.model_copy(update={"follow": Allow.YES}), {"follow", "unfollow"}),
            (NOTHING.model_copy(update={"follow": Allow.ASK}), {"unfollow"}),
            (NOTHING.model_copy(update={"downloads": True}), {"downloads"}),
            (NOTHING.model_copy(update={"forge": True}), {"forge"}),
            (NOTHING.model_copy(update={"settings": True}), {"settings"}),
            (NOTHING.model_copy(update={"tonight_remove": Removal.ALL}), set()),
        ]
        for rights, expected in cases:
            with self.subTest(rights=rights.model_dump(mode="json")):
                self.assertEqual(await self.allowed(rights), expected)

    async def test_hello_brings_the_persons_rights_and_follows_a_change(self) -> None:
        async def hello() -> tuple[Any, Any]:
            _, body = await self.ask("GET", "/v1/hello", token=self.token)
            return body["manager"], body["rights"]

        self.assertEqual(await hello(), (False, FAMILY.model_dump(mode="json")))
        await self.profiles.set_rights(self.person.id, MANAGER)
        self.assertEqual(await hello(), (True, MANAGER.model_dump(mode="json")))
        self.assertTrue(self.service.phones()[1].manager)

    async def test_a_person_who_is_gone_leaves_the_phone_nothing(self) -> None:
        await self.profiles.set_rights(self.person.id, MANAGER)
        await self.profiles.remove(self.person.id)
        status, body = await self.ask("POST", "/v1/test/download", {}, token=self.token)
        self.assertEqual((status, body["error"]), (403, "not_allowed"))


class RequestRouteTests(ServiceCase):
    """`/v1/requests` and who hears which notice."""

    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        self.notices = Notices()
        self.approvals = Approvals(self.db.requests, self.profiles, self.notices.post)
        self.approvals.doer = self.do
        self.answer = Answer(True, 200, {"outcome": "grabbed", "message": "Sent"})
        routes = {**PhoneRequests(self.approvals).routes(), **self.notices.routes()}
        self.service = self.make_service(routes)
        await self.service.set_on(True)
        _, boss = await self.pair("Boss's phone")
        self.boss = boss["token"]
        self.kim = await self.profiles.add("Kim", ProfileColour.GREEN)
        sam = await self.profiles.add("Sam", ProfileColour.PINK)
        self.kims = (await self.pair("Kim's phone", self.kim.id))[1]["token"]
        self.sams = (await self.pair("Sam's phone", sam.id))[1]["token"]
        self.asked = await self.approvals.ask(self.kim.id, Ask("thing", "download", "Heat (1995)"))

    async def do(self, person: int, call: Mapping[str, Any]) -> Answer:
        return self.answer

    async def listed(self, token: str) -> tuple[list[str], bool]:
        status, body = await self.ask("GET", "/v1/requests", token=token)
        self.assertEqual(status, 200, body)
        return [one["label"] for one in body["requests"]], body["can_answer"]

    async def heard(self, token: str) -> list[str]:
        _, body = await self.ask("GET", "/v1/events", token=token)
        return [event["kind"] for event in body["events"]]

    async def act(self, method: str, token: str, end: str = "") -> tuple[int, Any]:
        path = f"/v1/requests/{self.asked.id}{end}"
        return await self.ask(method, path, {} if method == "POST" else None, token=token)

    async def test_a_manager_sees_all_and_others_their_own(self) -> None:
        self.assertEqual(await self.listed(self.boss), (["Heat (1995)"], True))
        self.assertEqual(await self.listed(self.kims), (["Heat (1995)"], False))
        self.assertEqual(await self.listed(self.sams), ([], False))

    async def test_each_hears_what_is_theirs(self) -> None:
        self.assertEqual(await self.heard(self.boss), ["request_created", "requests_changed"])
        self.assertEqual(await self.heard(self.sams), ["requests_changed"])
        status, body = await self.act("POST", self.boss, "/approve")
        self.assertEqual((status, body["outcome"], body["message"]), (200, "approved", "Sent"))
        self.assertEqual(
            await self.heard(self.kims),
            ["requests_changed", "request_approved", "requests_changed"],
        )
        self.assertNotIn("request_approved", await self.heard(self.sams))

    async def test_only_a_manager_answers(self) -> None:
        for end in ("/approve", "/decline"):
            status, body = await self.act("POST", self.kims, end)
            self.assertEqual((status, body["error"]), (403, "not_manager"))
        status, body = await self.act("POST", self.boss, "/decline")
        self.assertEqual((status, body["outcome"]), (200, "declined"))
        status, body = await self.act("POST", self.boss, "/approve")
        self.assertEqual((status, body["error"]), (404, "no_longer_there"))

    async def test_only_the_asker_takes_it_back(self) -> None:
        status, body = await self.act("DELETE", self.sams)
        self.assertEqual((status, body["error"]), (403, "not_allowed"))
        status, body = await self.act("DELETE", self.kims)
        self.assertEqual((status, body["outcome"]), (200, "withdrawn"))
        self.assertEqual(await self.listed(self.boss), ([], True))

    async def test_what_didnt_go_through_stays(self) -> None:
        self.answer = Answer(False, 200, {"outcome": "nothing_found", "message": "Nothing yet"})
        status, body = await self.act("POST", self.boss, "/approve")
        self.assertEqual((status, body), (200, {"outcome": "kept", "message": "Nothing yet"}))
        self.answer = Answer(False, 502, {"error": "failed", "message": "No sources"})
        status, body = await self.act("POST", self.boss, "/approve")
        self.assertEqual((status, body["message"]), (502, "No sources"))
        self.assertEqual(await self.listed(self.boss), (["Heat (1995)"], True))

    async def test_hello_says_requests(self) -> None:
        _, hello = await self.ask("GET", "/v1/hello", token=self.kims)
        self.assertIs(hello["requests"], True)
