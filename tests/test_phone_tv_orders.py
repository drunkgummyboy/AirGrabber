"""Send to the TV app (app/services/phone/tv_orders.py, docs/companion/2026-12-30-send-to-tv-contract.md): the list of TVs,
orders and their states, the notice that goes to one TV only, linking, over the real phone server (loopback, a temporary
data folder) with a fake link and a fake clock. Never a real TV."""

from __future__ import annotations

import asyncio
import json
import unittest
from collections.abc import Callable
from typing import Any
from unittest import mock

from app.models import MANAGER, VIEWER_BEFORE, PairedPhone, ProfileColour
from app.services.backup import MACHINE_FIELDS
from app.services.notices import Notices
from app.services.phone.now_playing import NowPlaying
from app.services.phone.server import Handler, Reply, Request, error_reply
from app.services.phone import tv_orders
from app.services.phone.tv_orders import (
    KEEP_S,
    ORDER_WAIT_S,
    PLAY_WAIT_S,
    TvOrders,
    canonical_key,
)
from app.services.tv_link.service import LinkLost, Unavailable, Unreachable, WrongCode
from tests.test_phone_service import ServiceCase

CAN = {"X-Companion-Can": "tv-orders"}
FILM = "movie:603"
OTHER = "movie:604"
SECRET_TITLE = "The Matrix"
PIN = "ab" * 32


class FakeLink:
    """tv_link's TvLink as tv_orders.py uses it: nothing real, only what was asked of it."""

    def __init__(self) -> None:
        self.available = True
        self.calls: list[tuple[str, ...]] = []
        self.open_raises: BaseException | None = None
        self.open_gate: asyncio.Event | None = None
        self.start_raises: BaseException | None = None
        self.finish_raises: BaseException | None = None

    async def start(self, tv_id: str, address: str) -> None:
        self.calls.append(("start", tv_id, address))
        if self.start_raises is not None:
            raise self.start_raises

    async def finish(self, tv_id: str, code: str) -> str:
        self.calls.append(("finish", tv_id, code))
        if self.finish_raises is not None:
            raise self.finish_raises
        return PIN

    async def cancel(self, tv_id: str) -> None:
        self.calls.append(("cancel", tv_id))

    async def open(self, address: str, pin: str) -> None:
        self.calls.append(("open", address, pin))
        if self.open_gate is not None:
            await self.open_gate.wait()
        if self.open_raises is not None:
            raise self.open_raises


class OrdersCase(ServiceCase):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        self.now = [1000.0]
        self.notices = Notices()
        self.playing = NowPlaying()
        self.link = FakeLink()
        self.checked: list[tuple[str, int]] = []  # (key, the person it was checked for)
        self.refuse: dict[str, Reply] = {}

        async def check(request: Request) -> tuple[str, str, str, int | None] | Reply:
            key = request.query["key"]
            assert request.phone is not None
            self.checked.append((key, request.phone.profile_id))
            if key in self.refuse:
                return self.refuse[key]
            return key, SECRET_TITLE, "movie", 603

        self.orders = TvOrders(
            self.profiles, self.playing, check, self.link, self.notices.post_tv_order,
            clock=lambda: self.now[0],
        )
        routes: dict[tuple[str, str], Handler] = {**self.orders.routes(), **self.notices.routes()}
        self.service = self.make_service(routes)
        self.orders.attach(self.service)
        self.addAsyncCleanup(self.orders.aclose)
        patch = mock.patch.object(tv_orders, "NUDGE_S", 0.5)  # the real wait before the app is opened again is 5 s
        patch.start()
        self.addCleanup(patch.stop)
        self.service.on_asked = self.orders.heard
        self.notices.watching = self.orders.watching
        await self.service.set_on(True)
        self.boss = self.profiles.current_id
        await self.profiles.set_rights(self.boss, MANAGER)
        self.kim = (await self.profiles.add("Kim", ProfileColour.GREEN)).id
        self.sam = (await self.profiles.add("Sam", ProfileColour.PINK)).id
        await self.profiles.set_rights(self.sam, VIEWER_BEFORE)
        self.boss_phone = await self.pair_as(self.boss, kind="phone", name="Boss phone")
        self.kim_phone = await self.pair_as(self.kim, kind="phone", name="Kim phone")
        self.sam_phone = await self.pair_as(self.sam, kind="phone", name="Sam phone")
        self.tv = await self.pair_as(self.boss, kind="tv", name="Living room TV")
        self.other_tv = await self.pair_as(self.boss, kind="tv", name="Bedroom TV")

    async def ask(
        self, method: str, path: str, body: dict[str, Any] | None = None, token: str | None = None,
        headers: dict[str, str] | None = None,
    ) -> tuple[int, dict[str, Any]]:
        """ServiceCase.ask, where a 204's empty answer is {}."""
        reader, writer = await asyncio.open_connection("127.0.0.1", self.port, ssl=self.tls)
        data = b"" if body is None else json.dumps(body).encode()
        head = f"{method} {path} HTTP/1.1\r\nContent-Length: {len(data)}\r\n"
        if token is not None:
            head += f"Authorization: Bearer {token}\r\n"
        for name, value in (headers or {}).items():
            head += f"{name}: {value}\r\n"
        writer.write(head.encode() + b"\r\n" + data)
        await writer.drain()
        raw = await asyncio.wait_for(reader.read(), 5)
        writer.close()
        first, _, rest = raw.partition(b"\r\n\r\n")
        return int(first.split(b" ")[1]), (json.loads(rest) if rest.strip() else {})

    async def pair_as(self, person: int | None, *, kind: str | None, name: str) -> str:
        code = json.loads(self.service.new_pairing_payload(person))["code"]
        body: dict[str, Any] = {"code": code, "name": name}
        if kind is not None:
            body["kind"] = kind
        status, answer = await self.ask("POST", "/v1/pair", body)
        self.assertEqual(status, 200, answer)
        return str(answer["token"])

    def id_of(self, token: str) -> str:
        from app.services.phone.devices import _token_hash

        return next(one.id for one in self.service.phones() if one.token_hash == _token_hash(token))

    def device(self, token: str) -> PairedPhone:
        from app.services.phone.devices import _token_hash

        return next(one for one in self.service.phones() if one.token_hash == _token_hash(token))

    async def tv_says_hello(self, token: str | None = None) -> None:
        """The TV app asks something and says it takes orders."""
        status, _ = await self.ask("GET", "/v1/events", token=token or self.tv, headers=CAN)
        self.assertEqual(status, 200)

    async def tvs(self, token: str | None = None) -> list[dict[str, Any]]:
        status, body = await self.ask("GET", "/v1/tvs", token=token or self.boss_phone)
        self.assertEqual(status, 200, body)
        return list(body["tvs"])

    async def send(
        self, key: str = FILM, *, tv: str | None = None, token: str | None = None, **more: object
    ) -> tuple[int, dict[str, Any]]:
        tv_id = self.id_of(tv or self.tv)
        return await self.ask(
            "POST", f"/v1/tvs/{tv_id}/play", {"key": key, **more}, token=token or self.boss_phone
        )

    async def order_state(self, order: str, token: str | None = None) -> tuple[int, dict[str, Any]]:
        return await self.ask("GET", f"/v1/tvs/orders/{order}", token=token or self.boss_phone)

    async def take(self, token: str | None = None) -> tuple[int, dict[str, Any]]:
        return await self.ask("POST", "/v1/tv/order/take", {}, token=token or self.tv, headers=CAN)

    async def link_tv(self) -> None:
        """The TV is linked (its address is known: it asked once)."""
        await self.tv_says_hello()
        await self.service.set_tv_pin(self.id_of(self.tv), PIN)

    async def close_tv(self) -> None:
        """The TV app closes: nothing waits and 20 seconds pass."""
        self.now[0] += 100.0


class ListTests(OrdersCase):
    async def test_a_tv_that_never_said_tv_orders_is_not_listed(self) -> None:
        self.assertEqual(await self.tvs(), [])
        await self.ask("GET", "/v1/events", token=self.tv)  # a TV asks, but doesn't say it
        self.assertEqual(await self.tvs(), [])
        self.assertFalse(self.device(self.tv).tv_orders)

    async def test_saying_it_once_lists_the_tv_for_good_and_keeps_where_it_asked_from(self) -> None:
        await self.tv_says_hello()
        device = self.device(self.tv)
        self.assertTrue(device.tv_orders)
        self.assertEqual(device.tv_address, "127.0.0.1")
        self.now[0] += 1000.0
        (listed,) = await self.tvs()
        self.assertEqual(
            listed,
            {
                "id": device.id,
                "name": "Living room TV",
                "state": "closed",
                "linked": False,
                "can_link": True,
                "playing": None,
            },
        )

    async def test_a_tv_is_open_for_twenty_seconds_after_it_asks(self) -> None:
        await self.tv_says_hello()
        self.assertEqual((await self.tvs())[0]["state"], "open")
        self.now[0] += 19.0
        self.assertEqual((await self.tvs())[0]["state"], "open")
        self.now[0] += 2.0
        self.assertEqual((await self.tvs())[0]["state"], "closed")

    async def test_a_tv_app_waiting_on_events_is_open_however_long(self) -> None:
        await self.tv_says_hello()
        self.now[0] += 1000.0
        self.assertEqual((await self.tvs())[0]["state"], "closed")
        waiting = asyncio.create_task(
            self.ask("GET", "/v1/events?wait=3", token=self.tv, headers=CAN)
        )
        await asyncio.sleep(0.3)
        self.now[0] += 1000.0
        self.assertEqual((await self.tvs())[0]["state"], "open")
        self.notices.post("something")
        await waiting
        self.assertEqual((await self.tvs())[0]["state"], "open")  # it asked just now
        self.now[0] += 25.0
        self.assertEqual((await self.tvs())[0]["state"], "closed")

    async def test_waiting_without_saying_tv_orders_is_not_being_open(self) -> None:
        await self.tv_says_hello()
        self.now[0] += 1000.0
        waiting = asyncio.create_task(self.ask("GET", "/v1/events?wait=1", token=self.tv))
        await asyncio.sleep(0.2)
        self.assertEqual((await self.tvs())[0]["state"], "closed")
        await waiting

    async def test_only_a_tv_is_listed_not_a_phone_that_says_it_takes_orders(self) -> None:
        await self.ask("GET", "/v1/events", token=self.kim_phone, headers=CAN)
        self.assertEqual(await self.tvs(), [])
        self.assertFalse(self.device(self.kim_phone).tv_orders)

    async def test_what_the_tv_app_plays_is_in_its_entry(self) -> None:
        await self.tv_says_hello()
        self.playing.app_started(self.id_of(self.tv), "Living room TV", FILM, SECRET_TITLE)
        self.assertEqual((await self.tvs())[0]["playing"], {"title": SECRET_TITLE})
        self.now[0] += 1000.0  # the app closed: what it played is no news
        self.assertIsNone((await self.tvs())[0]["playing"])

    async def test_linked_and_can_link(self) -> None:
        await self.link_tv()
        self.assertTrue((await self.tvs())[0]["linked"])
        self.assertTrue((await self.tvs())[0]["can_link"])
        self.assertFalse((await self.tvs(self.sam_phone))[0]["can_link"])  # no Settings right
        self.assertTrue((await self.tvs(self.sam_phone))[0]["linked"])
        self.link.available = False
        entry = (await self.tvs())[0]
        self.assertEqual((entry["linked"], entry["can_link"]), (False, False))  # this PC can't without cryptography

    async def test_a_list_is_for_every_paired_device_and_not_for_the_unpaired(self) -> None:
        status, body = await self.ask("GET", "/v1/tvs")
        self.assertEqual((status, body["error"]), (401, "not_paired"))

    async def test_a_tv_that_is_gone_from_the_devices_is_gone_from_the_list(self) -> None:
        await self.tv_says_hello()
        await self.service.disconnect(self.id_of(self.tv))
        self.assertEqual(await self.tvs(), [])

    async def test_the_tv_itself_does_not_list_itself(self) -> None:
        await self.tv_says_hello()
        await self.tv_says_hello(self.other_tv)
        status, body = await self.ask("GET", "/v1/tvs", token=self.tv)
        self.assertEqual([one["name"] for one in body["tvs"]], ["Bedroom TV"])

    async def test_the_list_is_in_name_order(self) -> None:
        await self.tv_says_hello()
        await self.tv_says_hello(self.other_tv)
        self.assertEqual([one["name"] for one in await self.tvs()], ["Bedroom TV", "Living room TV"])

    async def test_hello_says_tv_orders(self) -> None:
        status, body = await self.ask("GET", "/v1/hello", token=self.boss_phone)
        self.assertEqual(status, 200)
        self.assertIs(body["tv_orders"], True)


class SendTests(OrdersCase):
    async def test_an_order_to_an_open_tv_waits_for_it(self) -> None:
        await self.tv_says_hello()
        status, body = await self.send()
        self.assertEqual(status, 202, body)
        self.assertEqual(body["state"], "waiting")
        self.assertEqual(await self.order_state(body["order"]), (200, {"state": "waiting"}))
        self.assertEqual([call for call in self.link.calls if call[0] == "open"], [])  # nothing to open

    async def test_the_video_is_checked_for_the_senders_person_not_the_tvs(self) -> None:
        await self.tv_says_hello()
        await self.send(token=self.kim_phone)
        self.assertEqual(self.checked, [(FILM, self.kim)])
        self.assertNotEqual(self.kim, self.device(self.tv).profile_id)

    async def test_a_video_the_play_route_would_refuse_is_refused_the_same_way_and_nothing_reaches_the_tv(self) -> None:
        await self.tv_says_hello()
        self.refuse[FILM] = error_reply(404, "no_longer_there", "gone")
        status, body = await self.send()
        self.assertEqual((status, body["error"]), (404, "no_longer_there"))
        self.assertEqual(self.notices.after(0), [])
        status, taken = await self.take()
        self.assertEqual(status, 204)

    async def test_a_tv_that_is_not_ours_is_a_404(self) -> None:
        for target in ("nobody", self.id_of(self.kim_phone), self.id_of(self.boss_phone)):
            with self.subTest(target=target):
                status, body = await self.ask("POST", f"/v1/tvs/{target}/play", {"key": FILM}, token=self.boss_phone)
                self.assertEqual((status, body["error"]), (404, "not_found"))
        await self.tv_says_hello()
        status, _ = await self.ask("POST", f"/v1/tvs/{self.id_of(self.tv)}/play", {"key": FILM}, token=self.tv)
        self.assertEqual(status, 404)  # a TV can't send to itself

    async def test_a_tv_that_never_said_tv_orders_cannot_be_sent_to(self) -> None:
        status, _ = await self.send()
        self.assertEqual(status, 404)

    async def test_bad_bodies(self) -> None:
        await self.tv_says_hello()
        for body in ({}, {"key": ""}, {"key": 5}, {"key": "x" * 300}, {"key": FILM, "from_start": "yes"}, {"key": FILM, "instead": 1}):
            with self.subTest(body=body):
                status, answer = await self.ask(
                    "POST", f"/v1/tvs/{self.id_of(self.tv)}/play", body, token=self.boss_phone
                )
                self.assertEqual((status, answer["error"]), (400, "bad_request"))

    async def test_a_device_nobody_picked_a_person_for_may_not_send(self) -> None:
        await self.tv_says_hello()
        phones = self.settings.current.phone_devices
        sender = self.id_of(self.boss_phone)
        await self.settings.update(
            phone_devices=tuple(one.model_copy(update={"unpicked": True}) if one.id == sender else one for one in phones)
        )
        status, body = await self.send()
        self.assertEqual((status, body["error"]), (403, "not_allowed"))

    async def test_a_tv_nobody_picked_a_person_for_is_not_listed_and_gets_nothing(self) -> None:
        await self.tv_says_hello()
        tv = self.id_of(self.tv)
        phones = self.settings.current.phone_devices
        await self.settings.update(
            phone_devices=tuple(one.model_copy(update={"unpicked": True}) if one.id == tv else one for one in phones)
        )
        self.assertEqual(await self.tvs(), [])
        status, _ = await self.send()
        self.assertEqual(status, 404)

    async def test_a_closed_unlinked_tv_is_tv_closed_with_can_link(self) -> None:
        await self.tv_says_hello()
        await self.close_tv()
        status, body = await self.send()
        self.assertEqual((status, body["error"], body["can_link"]), (409, "tv_closed", True))
        status, body = await self.send(token=self.sam_phone)
        self.assertEqual((status, body["error"], body["can_link"]), (409, "tv_closed", False))
        self.link.available = False
        status, body = await self.send()
        self.assertEqual((status, body["can_link"]), (409, False))
        self.assertEqual(self.notices.after(0), [])

    async def test_a_closed_linked_tv_is_opened_and_the_order_is_opening_then_waiting(self) -> None:
        await self.link_tv()
        await self.close_tv()
        self.link.open_gate = asyncio.Event()
        status, body = await self.send()
        self.assertEqual((status, body["state"]), (202, "opening"))
        await asyncio.sleep(0.05)
        self.assertEqual(self.link.calls[-1], ("open", "127.0.0.1", PIN))
        self.assertEqual(await self.order_state(body["order"]), (200, {"state": "opening"}))
        self.link.open_gate.set()
        await asyncio.sleep(0.05)
        self.assertEqual(await self.order_state(body["order"]), (200, {"state": "waiting"}))

    async def test_a_second_order_while_the_app_is_being_opened_does_not_open_it_twice(self) -> None:
        await self.link_tv()
        await self.close_tv()
        self.link.open_gate = asyncio.Event()
        await self.send()
        await self.send(OTHER)
        await asyncio.sleep(0.05)
        self.link.open_gate.set()
        await asyncio.sleep(0.05)
        self.assertEqual(len([call for call in self.link.calls if call[0] == "open"]), 1)

    async def test_the_tv_app_opened_by_the_link_takes_the_order_at_start(self) -> None:
        await self.link_tv()
        await self.close_tv()
        status, body = await self.send()
        self.assertEqual(status, 202)
        status, taken = await self.take()  # the app starts and asks
        self.assertEqual(status, 200)
        self.assertEqual(taken["order"], body["order"])
        self.assertEqual(await self.order_state(body["order"]), (200, {"state": "taken"}))

    async def test_a_link_that_is_lost_ends_the_order_and_the_tv_is_not_linked_any_more_this_run(self) -> None:
        await self.link_tv()
        await self.close_tv()
        self.link.open_raises = LinkLost()
        _, body = await self.send()
        await asyncio.sleep(0.05)
        self.assertEqual(await self.order_state(body["order"]), (200, {"state": "failed", "why": "link_lost"}))
        self.assertFalse((await self.tvs())[0]["linked"])
        status, again = await self.send()
        self.assertEqual((status, again["error"]), (409, "tv_closed"))  # the app offers the link again

    async def test_a_tv_that_does_not_answer_ends_the_order(self) -> None:
        await self.link_tv()
        await self.close_tv()
        self.link.open_raises = Unreachable()
        _, body = await self.send()
        await asyncio.sleep(0.05)
        self.assertEqual(await self.order_state(body["order"]), (200, {"state": "failed", "why": "no_answer"}))
        self.assertTrue((await self.tvs())[0]["linked"])

    async def test_an_unexpected_failure_while_opening_ends_the_order_too(self) -> None:
        await self.link_tv()
        await self.close_tv()
        self.link.open_raises = RuntimeError("boom")
        _, body = await self.send()
        await asyncio.sleep(0.05)
        self.assertEqual(await self.order_state(body["order"]), (200, {"state": "failed", "why": "no_answer"}))

    async def test_a_link_without_cryptography_ends_the_order_as_a_lost_link(self) -> None:
        await self.link_tv()
        await self.close_tv()
        self.link.open_raises = Unavailable()
        _, body = await self.send()
        await asyncio.sleep(0.05)
        self.assertEqual(await self.order_state(body["order"]), (200, {"state": "failed", "why": "link_lost"}))

    async def test_an_away_device_may_not_list_send_or_link(self) -> None:
        await self.tv_says_hello()
        tv = self.id_of(self.tv)
        away = [
            Request("GET", "/v1/tvs", {}, {}, self.device(self.boss_phone), peer_address="100.101.102.103", rights=MANAGER),
            Request("POST", "/v1/tvs/{id}/play", {"id": tv}, {"key": FILM}, self.device(self.boss_phone), peer_address="100.101.102.103", rights=MANAGER),
            Request("POST", "/v1/tvs/{id}/link/start", {"id": tv}, {}, self.device(self.boss_phone), peer_address="100.101.102.103", rights=MANAGER),
        ]
        routes = self.orders.routes()
        for request, (method, pattern) in zip(
            away,
            (("GET", "/v1/tvs"), ("POST", "/v1/tvs/{id}/play"), ("POST", "/v1/tvs/{id}/link/start")),
            strict=True,
        ):
            reply = await routes[(method, pattern)](request)
            self.assertEqual((reply.status, reply.body["error"]), (409, "failed"), pattern)
        self.assertEqual(self.link.calls, [])


class NudgeTests(OrdersCase):
    """A linked TV's order that isn't taken: the app may be gone though the TV looked open, so it is opened through the link, once."""

    def opens(self) -> int:
        return len([call for call in self.link.calls if call[0] == "open"])

    async def wait_for_nudge(self) -> None:
        await asyncio.sleep(1.0)

    async def test_an_order_nobody_takes_gets_the_app_opened_once_and_stays_waiting(self) -> None:
        await self.link_tv()
        _, sent = await self.send()
        self.assertEqual(sent["state"], "waiting")
        await self.wait_for_nudge()
        self.assertEqual(self.opens(), 1)
        self.assertEqual(self.link.calls[-1], ("open", "127.0.0.1", PIN))
        self.assertEqual(await self.order_state(sent["order"]), (200, {"state": "waiting"}))
        await self.wait_for_nudge()
        self.assertEqual(self.opens(), 1)  # once per order

    async def test_while_the_app_is_brought_up_the_phone_sees_opening(self) -> None:
        await self.link_tv()
        self.link.open_gate = asyncio.Event()
        _, sent = await self.send()
        await self.wait_for_nudge()
        self.assertEqual(await self.order_state(sent["order"]), (200, {"state": "opening"}))
        self.link.open_gate.set()
        await asyncio.sleep(0.05)
        self.assertEqual(await self.order_state(sent["order"]), (200, {"state": "waiting"}))

    async def test_the_app_that_takes_the_order_after_the_second_try_plays_it(self) -> None:
        await self.link_tv()
        _, sent = await self.send()  # the first try: the app looked open and said nothing
        await self.wait_for_nudge()  # the second: the PC opens it through the link
        self.assertEqual(self.opens(), 1)
        status, taken = await self.take()  # and now the app is there
        self.assertEqual((status, taken["order"]), (200, sent["order"]))
        self.orders.progress(self.device(self.tv), FILM, "playing")
        self.assertEqual(await self.order_state(sent["order"]), (200, {"state": "playing"}))

    async def test_an_order_taken_in_time_is_never_opened_for(self) -> None:
        await self.link_tv()
        await self.send()
        self.assertEqual((await self.take())[0], 200)
        await self.wait_for_nudge()
        self.assertEqual(self.opens(), 0)

    async def test_an_unlinked_tv_is_not_opened_for(self) -> None:
        await self.tv_says_hello()
        await self.send()
        await self.wait_for_nudge()
        self.assertEqual(self.link.calls, [])

    async def test_an_order_taken_while_the_app_is_being_opened_stays_taken(self) -> None:
        await self.link_tv()
        self.link.open_gate = asyncio.Event()
        _, sent = await self.send()
        await self.wait_for_nudge()
        self.assertEqual((await self.take())[0], 200)  # the app came up by itself meanwhile
        self.link.open_gate.set()
        await asyncio.sleep(0.05)
        self.assertEqual(await self.order_state(sent["order"]), (200, {"state": "taken"}))

    async def test_a_lost_link_marks_it_lost_but_the_order_keeps_its_minute(self) -> None:
        await self.link_tv()
        self.link.open_raises = LinkLost()
        _, sent = await self.send()
        await self.wait_for_nudge()
        self.assertEqual(await self.order_state(sent["order"]), (200, {"state": "waiting"}))
        self.assertFalse((await self.tvs())[0]["linked"])
        status, taken = await self.take()  # the app was there after all
        self.assertEqual((status, taken["order"]), (200, sent["order"]))

    async def test_a_tv_that_does_not_answer_keeps_the_order_waiting_too(self) -> None:
        await self.link_tv()
        self.link.open_raises = Unreachable()
        _, sent = await self.send()
        await self.wait_for_nudge()
        self.assertEqual(await self.order_state(sent["order"]), (200, {"state": "waiting"}))
        self.assertTrue((await self.tvs())[0]["linked"])
        self.now[0] += ORDER_WAIT_S + 1
        self.assertEqual(await self.order_state(sent["order"]), (200, {"state": "failed", "why": "no_answer"}))

    async def test_an_order_that_opened_the_app_already_is_not_opened_for_again(self) -> None:
        await self.link_tv()
        await self.close_tv()
        _, sent = await self.send()
        self.assertEqual(sent["state"], "opening")
        await self.wait_for_nudge()
        self.assertEqual(self.opens(), 1)

    async def test_a_newer_order_ends_the_older_ones_wait(self) -> None:
        await self.link_tv()
        _, first = await self.send()
        _, second = await self.send(OTHER)
        await self.wait_for_nudge()
        self.assertEqual(self.opens(), 1)  # for the second only
        self.assertEqual((await self.order_state(first["order"]))[1], {"state": "failed", "why": "no_answer"})
        self.assertEqual((await self.order_state(second["order"]))[1], {"state": "waiting"})


class BusyTests(OrdersCase):
    async def play(self, key: str, *, paused: bool = False, title: str = "Alien") -> None:
        device = self.id_of(self.tv)
        self.playing.app_started(device, "Living room TV", key, title)
        if paused:
            self.playing.app_progress(device, "Living room TV", key, "paused", 5000)

    async def test_a_tv_playing_something_else_is_busy_and_says_what(self) -> None:
        await self.tv_says_hello()
        await self.play(OTHER)
        status, body = await self.send()
        self.assertEqual((status, body["error"], body["title"]), (409, "tv_busy", "Alien"))
        self.assertEqual(self.notices.after(0), [])

    async def test_a_paused_film_is_busy_too(self) -> None:
        await self.tv_says_hello()
        await self.play(OTHER, paused=True)
        status, body = await self.send()
        self.assertEqual((status, body["error"]), (409, "tv_busy"))

    async def test_instead_replaces_it(self) -> None:
        await self.tv_says_hello()
        await self.play(OTHER)
        status, body = await self.send(instead=True)
        self.assertEqual((status, body["state"]), (202, "waiting"))

    async def test_the_same_video_again_is_not_busy(self) -> None:
        await self.tv_says_hello()
        await self.play("movie:0603")  # spelled another way
        status, _ = await self.send()
        self.assertEqual(status, 202)

    async def test_a_note_of_a_closed_app_is_no_reason_to_refuse(self) -> None:
        await self.link_tv()
        await self.play(OTHER)
        await self.close_tv()
        status, body = await self.send()
        self.assertEqual((status, body["state"]), (202, "opening"))  # opened first, then it takes the order

    async def test_the_busy_check_is_after_the_video_check(self) -> None:
        await self.tv_says_hello()
        await self.play(OTHER)
        self.refuse[FILM] = error_reply(404, "no_longer_there", "gone")
        status, body = await self.send()
        self.assertEqual((status, body["error"]), (404, "no_longer_there"))


class NoticeTests(OrdersCase):
    async def test_the_notice_goes_to_that_tv_only_and_holds_nothing(self) -> None:
        await self.tv_says_hello()
        await self.tv_says_hello(self.other_tv)
        _, body = await self.send(token=self.kim_phone)
        heard: dict[str, list[dict[str, Any]]] = {}
        for name, token in (
            ("tv", self.tv), ("other_tv", self.other_tv), ("sender", self.kim_phone),
            ("boss", self.boss_phone), ("sam", self.sam_phone),
        ):
            status, answer = await self.ask("GET", "/v1/events", token=token, headers=CAN)
            self.assertEqual(status, 200)
            heard[name] = [one for one in answer["events"] if one["kind"] == "tv_order"]
        self.assertEqual(len(heard["tv"]), 1)
        for name in ("other_tv", "sender", "boss", "sam"):
            self.assertEqual(heard[name], [], name)
        notice = heard["tv"][0]
        self.assertEqual(set(notice), {"id", "at", "kind"})  # no title, key, person or order in it
        text = json.dumps(notice)
        for secret in (SECRET_TITLE, FILM, "Kim", body["order"]):
            self.assertNotIn(secret, text)

    async def test_the_notice_wakes_a_tv_app_that_is_waiting(self) -> None:
        await self.tv_says_hello()
        waiting = asyncio.create_task(self.ask("GET", "/v1/events?wait=5", token=self.tv, headers=CAN))
        await asyncio.sleep(0.2)
        await self.send()
        status, body = await asyncio.wait_for(waiting, 3)
        self.assertEqual([one["kind"] for one in body["events"]], ["tv_order"])

    async def test_the_notice_is_not_kept_for_the_bell(self) -> None:
        from app.services.notice_store import KEPT_KINDS

        self.assertNotIn("tv_order", KEPT_KINDS)


class TakeTests(OrdersCase):
    async def test_the_tv_takes_its_order_once(self) -> None:
        await self.tv_says_hello()
        _, sent = await self.send(token=self.kim_phone, from_start=True)
        status, taken = await self.take()
        self.assertEqual(status, 200)
        self.assertEqual(
            taken,
            {
                "order": sent["order"],
                "key": FILM,
                "title": SECRET_TITLE,
                "kind": "movie",
                "tmdb_id": 603,
                "from_start": True,
                "person": self.kim,
                "sent_by": "Kim",
            },
        )
        status, _ = await self.take()
        self.assertEqual(status, 204)
        self.assertEqual(await self.order_state(sent["order"], self.kim_phone), (200, {"state": "taken"}))

    async def test_no_order_is_a_204(self) -> None:
        await self.tv_says_hello()
        self.assertEqual((await self.take())[0], 204)

    async def test_another_tv_does_not_get_it(self) -> None:
        await self.tv_says_hello()
        await self.tv_says_hello(self.other_tv)
        await self.send()
        self.assertEqual((await self.take(self.other_tv))[0], 204)
        self.assertEqual((await self.take())[0], 200)

    async def test_only_a_tv_may_take(self) -> None:
        await self.tv_says_hello()
        await self.send()
        status, body = await self.ask("POST", "/v1/tv/order/take", {}, token=self.boss_phone)
        self.assertEqual((status, body["error"]), (403, "not_allowed"))
        self.assertEqual((await self.take())[0], 200)  # still there

    async def test_an_order_nobody_took_in_time_is_not_handed_out(self) -> None:
        await self.tv_says_hello()
        _, sent = await self.send()
        self.now[0] += ORDER_WAIT_S + 1
        self.assertEqual((await self.take())[0], 204)
        self.assertEqual(await self.order_state(sent["order"]), (200, {"state": "failed", "why": "no_answer"}))

    async def test_the_tv_says_it_could_not_play_it(self) -> None:
        await self.tv_says_hello()
        _, sent = await self.send()
        await self.take()
        status, _ = await self.ask("POST", f"/v1/tv/order/{sent['order']}/failed", {}, token=self.tv, headers=CAN)
        self.assertEqual(status, 204)
        self.assertEqual(await self.order_state(sent["order"]), (200, {"state": "failed", "why": "cannot_play"}))

    async def test_only_that_tv_may_say_so(self) -> None:
        await self.tv_says_hello()
        await self.tv_says_hello(self.other_tv)
        _, sent = await self.send()
        status, _ = await self.ask("POST", f"/v1/tv/order/{sent['order']}/failed", {}, token=self.other_tv, headers=CAN)
        self.assertEqual(status, 404)
        status, _ = await self.ask("POST", f"/v1/tv/order/{sent['order']}/failed", {}, token=self.boss_phone)
        self.assertEqual(status, 403)
        self.assertEqual(await self.order_state(sent["order"]), (200, {"state": "waiting"}))


class PlayingTests(OrdersCase):
    async def report(self, key: str, state: str, *, token: str | None = None) -> None:
        status, _ = await self.ask(
            "POST", f"/v1/test/progress/{key}", {"state": state}, token=token or self.tv, headers=CAN
        )
        self.assertEqual(status, 204)

    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()

    def progress(self, key: str, state: str, *, tv: str | None = None) -> None:
        """What play.py does for a TV's progress report."""
        self.orders.progress(self.device(tv or self.tv), key, state)

    async def sent_and_taken(self) -> str:
        await self.tv_says_hello()
        _, sent = await self.send()
        await self.take()
        return str(sent["order"])

    async def test_playing_only_after_a_report_that_it_plays(self) -> None:
        order = await self.sent_and_taken()
        self.assertEqual((await self.order_state(order))[1], {"state": "taken"})  # it took it: not playing yet
        self.progress(FILM, "playing")
        self.assertEqual((await self.order_state(order))[1], {"state": "playing"})

    async def test_a_report_for_another_video_or_a_pause_is_not_playing(self) -> None:
        order = await self.sent_and_taken()
        self.progress(OTHER, "playing")
        self.progress(FILM, "paused")
        self.progress(FILM, "stopped")
        self.assertEqual((await self.order_state(order))[1], {"state": "taken"})

    async def test_another_tvs_report_is_not_playing(self) -> None:
        order = await self.sent_and_taken()
        await self.tv_says_hello(self.other_tv)
        self.progress(FILM, "playing", tv=self.other_tv)
        self.assertEqual((await self.order_state(order))[1], {"state": "taken"})

    async def test_a_report_before_it_was_taken_does_not_count(self) -> None:
        await self.tv_says_hello()
        _, sent = await self.send()
        self.progress(FILM, "playing")  # the film it was already playing
        self.assertEqual((await self.order_state(sent["order"]))[1], {"state": "waiting"})

    async def test_a_phone_reporting_progress_is_not_a_tv(self) -> None:
        order = await self.sent_and_taken()
        self.orders.progress(self.device(self.boss_phone), FILM, "playing")
        self.orders.progress(None, FILM, "playing")
        self.assertEqual((await self.order_state(order))[1], {"state": "taken"})

    async def test_the_spelling_of_the_key_does_not_matter(self) -> None:
        order = await self.sent_and_taken()
        self.progress("movie:0603", "playing")
        self.assertEqual((await self.order_state(order))[1], {"state": "playing"})

    async def test_an_order_taken_but_never_played_ends(self) -> None:
        order = await self.sent_and_taken()
        self.now[0] += PLAY_WAIT_S - 1
        self.assertEqual((await self.order_state(order))[1], {"state": "taken"})
        self.now[0] += 2
        self.assertEqual((await self.order_state(order))[1], {"state": "failed", "why": "no_answer"})
        self.progress(FILM, "playing")  # too late
        self.assertEqual((await self.order_state(order))[1], {"state": "failed", "why": "no_answer"})

    async def test_an_order_that_plays_stays_playing(self) -> None:
        order = await self.sent_and_taken()
        self.progress(FILM, "playing")
        self.now[0] += 10_000
        self.assertEqual((await self.order_state(order))[1], {"state": "playing"})

    async def test_a_newer_order_replaces_the_one_before(self) -> None:
        await self.tv_says_hello()
        _, first = await self.send()
        _, second = await self.send(OTHER)
        self.assertEqual((await self.order_state(first["order"]))[1], {"state": "failed", "why": "no_answer"})
        status, taken = await self.take()
        self.assertEqual((status, taken["order"], taken["key"]), (200, second["order"], OTHER))

    async def test_a_newer_order_leaves_the_one_that_plays(self) -> None:
        order = await self.sent_and_taken()
        self.progress(FILM, "playing")
        await self.send(OTHER, instead=True)
        self.assertEqual((await self.order_state(order))[1], {"state": "playing"})

    async def test_every_order_ends_by_itself(self) -> None:
        await self.tv_says_hello()
        _, sent = await self.send()
        self.now[0] += ORDER_WAIT_S + 1
        self.assertEqual((await self.order_state(sent["order"]))[1], {"state": "failed", "why": "no_answer"})

    async def test_only_the_sender_may_ask_about_an_order(self) -> None:
        await self.tv_says_hello()
        _, sent = await self.send()
        for token in (self.kim_phone, self.tv, self.sam_phone):
            status, body = await self.order_state(sent["order"], token)
            self.assertEqual((status, body["error"]), (404, "not_found"))
        self.assertEqual((await self.order_state("nonsense"))[0], 404)

    async def test_old_ended_orders_are_forgotten(self) -> None:
        await self.tv_says_hello()
        _, sent = await self.send()
        self.now[0] += ORDER_WAIT_S + 1
        await self.order_state(sent["order"])
        self.now[0] += KEEP_S + 1
        await self.send(OTHER)  # makes room: ended orders older than KEEP_S go
        self.assertEqual((await self.order_state(sent["order"]))[0], 404)

    def test_the_two_ways_a_key_is_named(self) -> None:
        self.assertEqual(canonical_key("plex:123"), "plex:123")
        self.assertEqual(canonical_key("movie:0603"), "movie:603")
        self.assertEqual(canonical_key("episode:1396:1:2"), "episode:1396:1:2")
        self.assertIsNone(canonical_key("nonsense"))


class LinkTests(OrdersCase):
    async def start(self, token: str | None = None, tv: str | None = None) -> tuple[int, dict[str, Any]]:
        return await self.ask("POST", f"/v1/tvs/{self.id_of(tv or self.tv)}/link/start", {}, token=token or self.boss_phone)

    async def finish(self, code: object = "AB1234", token: str | None = None) -> tuple[int, dict[str, Any]]:
        return await self.ask(
            "POST", f"/v1/tvs/{self.id_of(self.tv)}/link/finish", {"code": code}, token=token or self.boss_phone
        )

    async def test_start_makes_the_tv_show_a_code(self) -> None:
        await self.tv_says_hello()
        status, body = await self.start()
        self.assertEqual((status, body), (202, {"expires_in": 120}))
        self.assertEqual(self.link.calls, [("start", self.id_of(self.tv), "127.0.0.1")])

    async def test_a_tv_that_does_not_answer_is_tv_unreachable(self) -> None:
        await self.tv_says_hello()
        self.link.start_raises = Unreachable()
        status, body = await self.start()
        self.assertEqual((status, body["error"]), (409, "tv_unreachable"))

    async def test_finish_keeps_the_tvs_certificate_with_the_device(self) -> None:
        await self.tv_says_hello()
        await self.start()
        status, body = await self.finish("ab1234")
        self.assertEqual((status, body), (200, {"linked": True}))
        self.assertEqual(self.link.calls[-1], ("finish", self.id_of(self.tv), "ab1234"))
        self.assertEqual(self.device(self.tv).tv_pin, PIN)
        self.assertTrue((await self.tvs())[0]["linked"])

    async def test_a_wrong_code_is_wrong_code_and_nothing_is_kept(self) -> None:
        await self.tv_says_hello()
        self.link.finish_raises = WrongCode()
        status, body = await self.finish()
        self.assertEqual((status, body["error"]), (409, "wrong_code"))
        self.assertIsNone(self.device(self.tv).tv_pin)

    async def test_a_tv_that_goes_quiet_while_linking(self) -> None:
        await self.tv_says_hello()
        self.link.finish_raises = Unreachable()
        status, body = await self.finish()
        self.assertEqual((status, body["error"]), (409, "tv_unreachable"))

    async def test_bad_codes_are_a_bad_request(self) -> None:
        await self.tv_says_hello()
        for code in (5, None, "x" * 40, ["AB1234"]):
            with self.subTest(code=code):
                status, body = await self.finish(code)
                self.assertEqual((status, body["error"]), (400, "bad_request"))

    async def test_a_new_link_after_a_lost_one_is_trusted_again(self) -> None:
        await self.link_tv()
        await self.close_tv()
        self.link.open_raises = LinkLost()
        await self.send()
        await asyncio.sleep(0.05)
        self.assertFalse((await self.tvs())[0]["linked"])
        await self.start()
        await self.finish()
        self.assertTrue((await self.tvs())[0]["linked"])

    async def test_unlinking_forgets_it(self) -> None:
        await self.link_tv()
        status, _ = await self.ask("DELETE", f"/v1/tvs/{self.id_of(self.tv)}/link", token=self.boss_phone)
        self.assertEqual(status, 204)
        self.assertIsNone(self.device(self.tv).tv_pin)
        self.assertFalse((await self.tvs())[0]["linked"])
        self.assertIn(("cancel", self.id_of(self.tv)), self.link.calls)

    async def test_removing_the_device_removes_its_link(self) -> None:
        await self.link_tv()
        tv = self.id_of(self.tv)
        await self.service.disconnect(tv)
        self.assertFalse(any(one.id == tv for one in self.service.phones()))  # the pin was part of the device

    async def test_only_the_settings_right_may_link(self) -> None:
        await self.tv_says_hello()
        for token in (self.kim_phone, self.sam_phone):
            answers = (
                await self.start(token),
                await self.finish("AB1234", token),
                await self.ask("DELETE", f"/v1/tvs/{self.id_of(self.tv)}/link", token=token),
            )
            for status, body in answers:
                self.assertEqual((status, body["error"]), (403, "not_manager"))
        self.assertEqual(self.link.calls, [])

    async def test_a_tv_may_not_link_either(self) -> None:
        await self.tv_says_hello()
        status, body = await self.start(token=self.tv)
        self.assertEqual((status, body["error"]), (403, "not_manager"))  # a TV never has the Settings right

    async def test_a_tv_that_is_not_ours_is_a_404(self) -> None:
        status, body = await self.ask("POST", "/v1/tvs/nobody/link/start", {}, token=self.boss_phone)
        self.assertEqual((status, body["error"]), (404, "not_found"))

    async def test_a_pc_that_cannot_link_says_so(self) -> None:
        await self.tv_says_hello()
        self.link.available = False
        status, body = await self.start()
        self.assertEqual((status, body["error"]), (409, "failed"))

    async def test_a_tv_whose_address_is_not_known_is_unreachable(self) -> None:
        await self.tv_says_hello()
        tv = self.id_of(self.tv)
        phones = self.settings.current.phone_devices
        await self.settings.update(
            phone_devices=tuple(one.model_copy(update={"tv_address": None}) if one.id == tv else one for one in phones)
        )
        status, body = await self.start()
        self.assertEqual((status, body["error"]), (409, "tv_unreachable"))
        self.assertEqual(self.link.calls, [])


class Constants(unittest.TestCase):
    def test_the_wait_before_the_app_is_opened_again_is_five_seconds(self) -> None:
        self.assertEqual(tv_orders.NUDGE_S, 5.0)  # (the other cases patch it short)


class WhereItIsKept(unittest.TestCase):
    def test_a_device_with_none_of_it_still_loads(self) -> None:
        old = PairedPhone.model_validate(
            {"id": "a", "name": "n", "token_hash": "h", "profile_id": 1, "paired_at": "2026-12-01T00:00:00Z"}
        )
        self.assertEqual((old.tv_orders, old.tv_address, old.tv_pin), (False, None, None))

    def test_the_devices_are_this_pcs_own_and_never_in_a_backup(self) -> None:
        self.assertIn("phone_devices", MACHINE_FIELDS)


class Seams(unittest.TestCase):
    def test_a_notice_for_one_device_is_heard_by_nobody_else(self) -> None:
        notices = Notices()
        notice = notices.post("tv_order", for_device="d1")
        mine = Request("GET", "/v1/events", {}, {}, PairedPhone.model_validate(
            {"id": "d1", "name": "n", "token_hash": "h", "profile_id": 1, "paired_at": "2026-12-01T00:00:00Z"}))
        other = Request("GET", "/v1/events", {}, {}, PairedPhone.model_validate(
            {"id": "d2", "name": "n", "token_hash": "h", "profile_id": 1, "paired_at": "2026-12-01T00:00:00Z"}))
        self.assertTrue(notice.heard_by(mine))
        self.assertFalse(notice.heard_by(other))
        self.assertFalse(notice.heard_by(Request("GET", "/v1/events", {}, {}, None)))
        self.assertEqual(notice.as_json()["kind"], "tv_order")


if __name__ == "__main__":
    unittest.main()
