"""Use it away from home, as the apps see it: /v1/away, hello's `away`, the pairing code's hosts
(docs/companion/2026-11-30-old-window-contract.md, part 38)."""

from __future__ import annotations

import asyncio
import json
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from typing import Any, cast

from app.config import AppPaths
from app.models import PairedPhone
from app.services import Services
from app.services.away.service import AwayService, AwayStatus, Fallback
from app.services.phone.away import PhoneAway
from app.services.phone.server import Reply, Request
from app.services.phone.play_links import PlayLinks
from app.services.phone.service import PhoneService
from tests.test_play_links import _free_port
from tests.test_phone_service import HOME, PLEX, ServiceCase

NOW = datetime(2026, 12, 9, 12, 0)
URL = "https://login.example.test/a/xyz"


class StubAway:
    """The service's face (`AwayService`'s status and switches)."""

    def __init__(self) -> None:
        self.current = AwayStatus("off")
        self.available = True
        self.calls: list[str] = []

    def status(self) -> AwayStatus:
        return self.current

    def shown(self) -> bool:
        return self.available

    async def switch(self, on: bool) -> None:
        self.calls.append(f"switch {on}")
        self.current = AwayStatus("starting" if on else "off")

    async def sign_in(self) -> None:
        self.calls.append("sign_in")

    async def sign_out(self) -> None:
        self.calls.append("sign_out")
        self.current = AwayStatus("off")

    async def install_app(self) -> None:
        self.calls.append("install_app")
        self.current = AwayStatus("blocked", fallback=Fallback("installing", "none"))

    async def allow_firewall(self) -> None:
        self.calls.append("allow_firewall")


def phone(manager: bool = True) -> PairedPhone:
    return PairedPhone(
        id="p1", name="Pixel", token_hash="0" * 64, profile_id=1, paired_at=NOW, manager=manager
    )


class RoutesCase(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self.away = StubAway()
        self.routes = PhoneAway(lambda: cast(AwayService, self.away)).routes()

    async def call(
        self, method: str, path: str, body: dict[str, Any] | None = None, *, manager: bool = True
    ) -> Reply:
        request = Request(method, path, {}, body or {}, phone(manager))
        reply: Reply = await self.routes[(method, path)](request)
        json.dumps(reply.body)  # what the server sends
        return reply


class RouteTests(RoutesCase):
    async def test_the_card_state_has_everything_the_apps_need(self) -> None:
        self.away.current = AwayStatus(
            "running", signed_in=True, connected=True, hosts=("100.101.102.103",),
            account="Sam", expires=1_800_000_000,
        )
        reply = await self.call("GET", "/v1/away")
        self.assertEqual(reply.status, 200)
        self.assertEqual(
            reply.body,
            {
                "available": True,
                "state": "running",
                "signed_in": True,
                "connected": True,
                "hosts": ["100.101.102.103"],
                "login_url": "",
                "account": "Sam",
                "expires": 1_800_000_000,
                "progress": None,
                "problem": None,
                "size_mb": 22,
                "fallback": {"state": "none", "firewall": "none", "problem": None},
            },
        )

    async def test_the_fallback_is_part_of_the_state(self) -> None:
        self.away.current = AwayStatus(
            "blocked", problem="blocked", fallback=Fallback("needs_signin", "offer", "tried")
        )
        body = (await self.call("GET", "/v1/away")).body
        self.assertEqual(
            body["fallback"], {"state": "needs_signin", "firewall": "offer", "problem": "tried"}
        )

    async def test_the_fallback_clicks_go_to_the_service(self) -> None:
        reply = await self.call("POST", "/v1/away/fallback/install")
        self.assertEqual(reply.body["fallback"]["state"], "installing")
        await self.call("POST", "/v1/away/fallback/firewall")
        self.assertEqual(self.away.calls, ["install_app", "allow_firewall"])

    async def test_a_sign_in_waits_with_its_link(self) -> None:
        self.away.current = AwayStatus("needs_login", login_url=URL)
        self.assertEqual((await self.call("GET", "/v1/away")).body["login_url"], URL)

    async def test_the_fetch_shows_its_progress(self) -> None:
        self.away.current = AwayStatus("getting_helper", progress=0.4)
        self.assertEqual((await self.call("GET", "/v1/away")).body["progress"], 0.4)

    async def test_where_there_is_no_helper_the_card_is_not_available(self) -> None:
        self.away.available = False
        self.assertIs((await self.call("GET", "/v1/away")).body["available"], False)

    async def test_the_switch_takes_only_a_yes_or_no(self) -> None:
        reply = await self.call("POST", "/v1/away", {"on": True})
        self.assertEqual((reply.status, reply.body["state"]), (200, "starting"))
        reply = await self.call("POST", "/v1/away", {"on": False})
        self.assertEqual(reply.body["state"], "off")
        self.assertEqual(self.away.calls, ["switch True", "switch False"])
        for body in ({}, {"on": 1}, {"on": "yes"}, {"on": True, "more": 1}, {"off": True}):
            with self.subTest(body=body):
                reply = await self.call("POST", "/v1/away", body)
                self.assertEqual((reply.status, reply.body["error"]), (400, "bad_request"))
        self.assertEqual(len(self.away.calls), 2)

    async def test_sign_in_and_sign_out(self) -> None:
        await self.call("POST", "/v1/away/sign-in")
        await self.call("POST", "/v1/away/sign-out")
        self.assertEqual(self.away.calls, ["sign_in", "sign_out"])

    async def test_only_a_manager_may_use_any_of_it(self) -> None:
        for method, path, body in (
            ("GET", "/v1/away", None),
            ("POST", "/v1/away", {"on": True}),
            ("POST", "/v1/away/sign-in", None),
            ("POST", "/v1/away/sign-out", None),
            ("POST", "/v1/away/fallback/install", None),
            ("POST", "/v1/away/fallback/firewall", None),
        ):
            with self.subTest(path=path):
                reply = await self.call(method, path, body, manager=False)
                self.assertEqual((reply.status, reply.body["error"]), (403, "not_manager"))
        self.assertEqual(self.away.calls, [])


class HelloTests(unittest.TestCase):
    def setUp(self) -> None:
        self.away = StubAway()
        self.part = PhoneAway(lambda: cast(AwayService, self.away))

    def test_every_device_gets_the_state_and_the_addresses(self) -> None:
        self.away.current = AwayStatus("running", hosts=("100.101.102.103",), account="Sam")
        for manager in (True, False):
            with self.subTest(manager=manager):
                self.assertEqual(
                    self.part.hello(phone(manager)),
                    {"available": True, "state": "running", "hosts": ["100.101.102.103"]},
                )

    def test_the_link_goes_to_a_manager_only(self) -> None:
        self.away.current = AwayStatus("needs_login", login_url=URL)
        self.assertEqual(self.part.hello(phone(True))["login_url"], URL)
        self.assertNotIn("login_url", self.part.hello(phone(False)))
        self.away.current = AwayStatus("running", login_url=URL)  # a stale link is never shown
        self.assertEqual(self.part.hello(phone(True))["login_url"], URL)  # the service clears it

    def test_nothing_else_about_the_account_leaks(self) -> None:
        self.away.current = AwayStatus("running", hosts=("100.64.0.1",), account="Sam", expires=5)
        said = json.dumps(self.part.hello(phone(False)))
        self.assertNotIn("Sam", said)


class WiringTests(unittest.IsolatedAsyncioTestCase):
    async def test_the_app_offers_the_routes_hello_and_the_pairing_hosts(self) -> None:
        asyncio.get_running_loop().slow_callback_duration = 1.0  # httpx loads its CA bundle
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as folder:
            services = await Services.create(AppPaths(Path(folder)))
            try:
                free = set(services.phone._library_free_routes())
                guarded = set(services.phone._routes_factory())
                about = services.phone._about(phone())
                kinds_before = len(services.notices.after(0))
                services.notices.post_away_changed()
                kinds = [notice.kind for notice in services.notices.after(kinds_before)]
                self.assertEqual(services.phone.away_hosts(), ())
                self.assertEqual(await services.phone.open_ingress(), None)  # not running
                self.assertIn("away", [name for name, _ in _tasks(services)])
            finally:
                await services.aclose()
        self.assertLessEqual(
            {
                ("GET", "/v1/away"),
                ("POST", "/v1/away"),
                ("POST", "/v1/away/sign-in"),
                ("POST", "/v1/away/sign-out"),
            },
            free,  # with a library or without one
        )
        self.assertFalse({key for key in free if key[1].startswith("/v1/away")} & guarded)
        self.assertEqual(about["away"]["state"], "off")
        self.assertEqual(about["away"]["hosts"], [])
        self.assertEqual(kinds, ["away_changed"])


class ServiceTests(ServiceCase):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        await self.settings.update(**PLEX)
        self.play_port = _free_port()
        self.service = PhoneService(
            self.settings,
            self.paths,
            self.profiles,
            routes_factory=lambda: {},
            port=self.port,
            finder_port=self.finder_port,
            addresses=lambda: [HOME],
            play_links=PlayLinks(),
            play_port=self.play_port,
        )
        self.addAsyncCleanup(self.service.aclose)
        await self.service.set_on(True)

    async def test_the_door_for_the_helper_opens_with_the_server_and_closes_with_it(self) -> None:
        doors = await self.service.open_ingress()
        assert doors is not None
        links = self.service._play_links
        assert links is not None and links.port is not None
        self.assertEqual(sorted(doors), sorted([self.port, links.port]))  # the ports phones know
        local_port = doors[self.port]
        self.assertNotEqual(local_port, self.port)
        self.assertEqual(await self.service.open_ingress(), doors)  # the same ones again
        await self.service.set_on(False)
        self.assertIsNone(await self.service.open_ingress())
        for door in doors.values():
            with self.assertRaises(OSError):
                await asyncio.open_connection("127.0.0.1", door)

    async def test_no_door_while_it_listens_for_this_pc_only(self) -> None:
        await self.service.set_on(False)
        self.assertIsNone(await self.service.open_ingress())

    async def test_the_pairing_code_carries_the_tailnet_address_too(self) -> None:
        self.service.away_hosts = lambda: ("100.101.102.103", HOME)
        payload = json.loads(self.service.new_pairing_payload())
        self.assertEqual(payload["hosts"], [HOME, "100.101.102.103"])  # each once, home first
        self.service.away_hosts = tuple
        self.assertEqual(json.loads(self.service.new_pairing_payload())["hosts"], [HOME])

    async def test_hello_says_where_away_from_home_stands(self) -> None:
        stub = StubAway()
        stub.current = AwayStatus("running", hosts=("100.101.102.103",))
        part = PhoneAway(lambda: cast(AwayService, stub))
        self.service.away_hello = part.hello
        about = self.service._about(phone())
        self.assertEqual(about["away"], {"available": True, "state": "running", "hosts": ["100.101.102.103"]})
        self.service.away_hello = None
        self.assertNotIn("away", self.service._about(phone()))  # an older wiring: no such key

    async def test_hello_carries_the_first_start_conversations_place(self) -> None:
        from app.services.phone.setup import PhoneSetup

        page = PhoneSetup(self.settings)
        self.service.setup_hello = page.hello
        self.assertEqual(
            self.service._about(phone())["setup"], {"needed": True, "step": None, "done": False}
        )
        await self.settings.update(setup_done=True)
        self.assertFalse(self.service._about(phone())["setup"]["needed"])
        self.service.setup_hello = None
        self.assertNotIn("setup", self.service._about(phone()))  # an older wiring: no such key

    async def test_hello_names_the_players_port_once_its_door_is_open(self) -> None:
        stub = StubAway()
        stub.current = AwayStatus("running", hosts=("100.101.102.103",))
        self.service.away_hello = PhoneAway(lambda: cast(AwayService, stub)).hello
        links = self.service._play_links
        assert links is not None
        self.assertNotIn("play_port", self.service._about(phone())["away"])  # no door yet
        await self.service.open_ingress()
        away = self.service._about(phone())["away"]
        self.assertEqual(away["play_port"], links.port)
        self.assertEqual(away["hosts"], ["100.101.102.103"])
        stub.current = AwayStatus("off")  # nothing to reach it by: no port either
        self.assertNotIn("play_port", self.service._about(phone())["away"])


def _tasks(services: Services) -> list[tuple[str, Any]]:
    from app.services.background import background_work

    work = background_work(services)
    try:
        return [(name, None) for name, _ in work]
    finally:
        for _, coroutine in work:
            coroutine.close()


if __name__ == "__main__":
    unittest.main()
