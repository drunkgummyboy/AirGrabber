"""Settings › Sources' "More sites" for the apps (app/services/phone/flaresolverr.py): the state, the switch
and who may use it. A fake FlareSolverr stands in for the real one."""

from __future__ import annotations

import unittest
from datetime import UTC, datetime
from typing import Any

from app.models import PairedPhone
from app.services.builtin_flaresolverr import FlareStatus
from app.services.notices import PAGE_EVENTS, Notices
from app.services.phone.flaresolverr import PhoneFlareSolverr, flaresolverr_body, state_notices
from app.services.phone.server import Reply, Request

NOW = datetime(2026, 12, 18, 12, 0, tzinfo=UTC)


def phone(manager: bool) -> PairedPhone:
    return PairedPhone(
        id="dev1", name="Tablet", token_hash="h", profile_id=1, paired_at=NOW, manager=manager
    )


class FakeSide:
    def __init__(self) -> None:
        self.state = FlareStatus("off", megabytes=378)
        self.reason = ""
        self.on = False
        self.switched: list[bool] = []
        self.listeners: list[Any] = []

    def status(self) -> FlareStatus:
        return self.state

    def unavailable(self) -> str:
        return self.reason

    async def switch(self, on: bool) -> bool:
        if on and self.reason:
            return False
        self.on = on
        self.switched.append(on)
        return True


class RouteTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self.side = FakeSide()
        self.routes = PhoneFlareSolverr(self.side, lambda: self.side.on).routes()

    async def ask(self, method: str, body: dict[str, Any] | None = None, *, manager: bool = True) -> Reply:
        path = "/v1/search-sites/flaresolverr"
        return await self.routes[(method, path)](Request(method, path, {}, body or {}, phone(manager)))

    async def test_any_device_reads_the_state(self) -> None:
        reply = await self.ask("GET", manager=False)
        self.assertEqual(reply.status, 200)
        self.assertEqual(
            reply.body,
            {
                "state": "off",
                "on": False,
                "can_switch": True,
                "problem": "",
                "done": 0,
                "total": 0,
                "megabytes": 378,
                "sites": {"added": [], "failed": []},
                "sites_note": "",
            },
        )

    async def test_it_says_which_sites_are_in_and_which_cannot_be_reached_from_here(self) -> None:
        self.side.state = FlareStatus(
            "running", sites_added=("eztv", "uindex"), sites_failed=("1337x", "extratorrent-st")
        )
        body = (await self.ask("GET", manager=False)).body
        self.assertEqual(body["sites"], {"added": ["EZTV", "Uindex"], "failed": ["1337x", "ExtraTorrent.st"]})
        self.assertIn("1337x, ExtraTorrent.st", body["sites_note"])
        self.assertIn("tries again", body["sites_note"])
        self.assertNotIn("EZTV", body["sites_note"])

    async def test_no_note_while_every_site_is_in(self) -> None:
        self.side.state = FlareStatus("running", sites_added=("eztv", "1337x"))
        body = (await self.ask("GET", manager=False)).body
        self.assertEqual(body["sites"]["added"], ["EZTV", "1337x"])
        self.assertEqual(body["sites_note"], "")

    async def test_a_site_the_list_has_no_name_for_is_told_by_its_definition(self) -> None:
        self.side.state = FlareStatus("running", sites_failed=("newsite",))
        self.assertEqual((await self.ask("GET")).body["sites"]["failed"], ["newsite"])

    async def test_a_download_is_told_in_bytes(self) -> None:
        self.side.state = FlareStatus("downloading", 1000, 4000, megabytes=378)
        body = (await self.ask("GET")).body
        self.assertEqual((body["state"], body["done"], body["total"]), ("downloading", 1000, 4000))

    async def test_a_manager_switches_it_on_and_off_and_gets_the_new_state(self) -> None:
        reply = await self.ask("PUT", {"on": True})
        self.assertEqual(reply.status, 200)
        self.assertTrue(reply.body["on"])
        reply = await self.ask("PUT", {"on": False})
        self.assertFalse(reply.body["on"])
        self.assertEqual(self.side.switched, [True, False])

    async def test_a_device_without_the_settings_right_may_not(self) -> None:
        reply = await self.ask("PUT", {"on": True}, manager=False)
        self.assertEqual(reply.status, 403)
        self.assertEqual(reply.body["error"], "not_manager")
        self.assertEqual(self.side.switched, [])

    async def test_where_it_cannot_run_the_switch_is_refused_with_the_reason(self) -> None:
        self.side.reason = "FlareSolverr isn't available for this computer."
        self.side.state = FlareStatus("not_available", problem=self.side.reason)
        reply = await self.ask("PUT", {"on": True})
        self.assertEqual(reply.status, 409)
        self.assertEqual(reply.body["error"], "not_available")
        self.assertEqual(reply.body["message"], self.side.reason)
        body = (await self.ask("GET")).body
        self.assertFalse(body["can_switch"])
        self.assertEqual(body["problem"], self.side.reason)
        self.assertEqual((await self.ask("PUT", {"on": False})).status, 200)  # off always works

    async def test_anything_but_a_plain_true_or_false_is_a_bad_request(self) -> None:
        for body in ({}, {"on": "yes"}, {"on": 1}, {"on": True, "more": 1}, {"other": True}):
            with self.subTest(body=body):
                reply = await self.ask("PUT", body)
                self.assertEqual(reply.status, 400)
        self.assertEqual(self.side.switched, [])


class NoticeTests(unittest.TestCase):
    def test_a_new_state_is_said_once_and_progress_is_not(self) -> None:
        side = FakeSide()
        said: list[str] = []
        changed = state_notices(side, said.append)
        side.state = FlareStatus("downloading", 10, 100)
        changed()
        side.state = FlareStatus("downloading", 50, 100)
        changed()
        side.state = FlareStatus("running")
        changed()
        changed()
        self.assertEqual(said, ["downloading", "running"])

    def test_a_change_in_the_sites_is_said_too_so_the_apps_read_them_again(self) -> None:
        side = FakeSide()
        side.state = FlareStatus("running")
        said: list[str] = []
        changed = state_notices(side, said.append)
        side.state = FlareStatus("running", sites_failed=("1337x",))
        changed()
        changed()
        side.state = FlareStatus("running", sites_added=("1337x",))
        changed()
        self.assertEqual(said, ["running", "running"])

    def test_the_notice_goes_to_managers_and_is_a_known_page_event(self) -> None:
        notices = Notices()
        notices.post_flaresolverr_changed("running")
        (notice,) = notices.of_kind("flaresolverr_changed")
        self.assertTrue(notice.for_managers)
        self.assertEqual(notice.values, {"state": "running"})
        self.assertIn("flaresolverr_changed", PAGE_EVENTS)

    def test_the_body_never_holds_an_address_or_a_path(self) -> None:
        side = FakeSide()
        side.state = FlareStatus("running", megabytes=378)
        text = str(flaresolverr_body(side, True))
        self.assertNotIn("127.0.0.1", text)
        self.assertNotIn("http", text)
