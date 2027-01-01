"""Settings in the app, page 2: the search sites (`/v1/search-sites…`,
app/services/phone/search_sites.py), with the real settings store and a fake Prowlarr test."""

from __future__ import annotations

import asyncio
import logging
import tempfile
from collections.abc import Callable
import unittest
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from app.database import Database
from app.indexers import IndexerError
from app.models import PairedPhone, ProwlarrState, ProwlarrStatus
from app.services.phone.search_sites import PhoneSearchSites
from app.services.phone.server import Reply, Request
from app.services.settings import SettingsService

NOW = datetime(2026, 11, 29, 13, 0, tzinfo=UTC)
KEY = "prowlarr-key-secret"
URL = "http://192.168.1.10:9696"


def phone(manager: bool) -> PairedPhone:
    return PairedPhone(
        id="dev1", name="Tablet", token_hash="h", profile_id=1, paired_at=NOW, manager=manager
    )


class FakeSearch:
    def __init__(self) -> None:
        self.tests: list[tuple[str | None, str | None]] = []
        self.error: IndexerError | None = None

    async def test_prowlarr(self, url: str | None = None, api_key: str | None = None) -> str:
        self.tests.append((url, api_key))
        if self.error is not None:
            raise self.error
        return "Prowlarr 1.24.3"


class SitesCase(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.db = await Database.open(Path(folder.name) / "library.db")
        self.addAsyncCleanup(self.db.close)
        self.settings = await SettingsService.load(self.db.settings)
        self.search = FakeSearch()
        self.routes = PhoneSearchSites(self.settings, self.search).routes()

    async def ask(
        self, method: str, path: str, body: dict[str, Any] | None = None, *, manager: bool = True
    ) -> Reply:
        handler = self.routes[(method, path)]
        return await handler(Request(method, path, {}, body or {}, phone(manager)))

    async def change(self, body: dict[str, Any]) -> Reply:
        return await self.ask("PATCH", "/v1/search-sites", body)


class ReadTests(SitesCase):
    async def test_a_new_install(self) -> None:
        reply = await self.ask("GET", "/v1/search-sites", manager=False)
        self.assertEqual(reply.status, 200)
        self.assertEqual(
            reply.body,
            {
                "sites": [
                    {"id": "apibay", "name": "APIBay", "on": True},
                    {"id": "eztv", "name": "EZTV", "on": True},
                    {"id": "bitsearch", "name": "Bitsearch", "on": True},
                    {"id": "yts", "name": "YTS", "on": True},
                ],
                "prowlarr": {"on": True, "url": "", "has_key": False, "use_own": False},
                "skip_words": ["cam", "telesync", "hdcam", "sample"],
                "preferred_groups": [],
                "blocked_groups": [],
                "learned_groups": [],
            },
        )

    async def test_the_key_never_comes_back(self) -> None:
        await self.settings.update(
            prowlarr_url=URL,
            prowlarr_api_key=KEY,
            disabled_indexers=("eztv", "prowlarr", "newsite"),
            learned_groups=("flux",),
        )
        body = (await self.ask("GET", "/v1/search-sites")).body
        self.assertEqual(
            body["prowlarr"], {"on": False, "url": URL, "has_key": True, "use_own": False}
        )
        self.assertEqual([site["on"] for site in body["sites"]], [True, False, True, True])
        self.assertEqual(body["learned_groups"], ["flux"])
        self.assertNotIn(KEY, repr(body))


class RestingTests(SitesCase):
    async def test_a_site_that_is_down_says_so_beside_its_switch(self) -> None:
        resting = {"bitsearch": 12, "prowlarr": 3}
        self.routes = PhoneSearchSites(self.settings, self.search, resting=lambda: resting).routes()
        sites = {site["id"]: site for site in (await self.ask("GET", "/v1/search-sites", {})).body["sites"]}
        self.assertEqual(sites["bitsearch"]["note"], "Didn't answer. Tried again in 12 min.")
        self.assertNotIn("note", sites["apibay"])

    async def test_one_that_is_switched_off_says_nothing(self) -> None:
        await self.settings.update(disabled_indexers=("bitsearch",))
        self.routes = PhoneSearchSites(self.settings, self.search, resting=lambda: {"bitsearch": 12}).routes()
        self.assertFalse([s for s in (await self.ask("GET", "/v1/search-sites", {})).body["sites"] if "note" in s])


class ChangeTests(SitesCase):
    async def test_sites_and_prowlarr_switch_are_one_setting_keeping_unknown_ids(self) -> None:
        await self.settings.update(disabled_indexers=("yts", "newsite"))
        reply = await self.change({"sites": {"apibay": False, "yts": True}, "prowlarr": {"on": False}})
        self.assertEqual(reply.status, 200)
        self.assertEqual(
            self.settings.current.disabled_indexers, ("apibay", "prowlarr", "newsite")
        )
        self.assertEqual([site["on"] for site in reply.body["sites"]], [False, True, True, True])
        self.assertIs(reply.body["prowlarr"]["on"], False)

    async def test_prowlarr_address_and_key(self) -> None:
        reply = await self.change({"prowlarr": {"url": URL + "/", "api_key": f" {KEY} "}})
        self.assertEqual(reply.status, 200)
        self.assertEqual(self.settings.current.prowlarr_url, URL)
        self.assertEqual(self.settings.current.prowlarr_api_key.get_secret_value(), KEY)
        self.assertEqual(reply.body["prowlarr"], {"on": True, "url": URL, "has_key": True, "use_own": False})
        reply = await self.change({"prowlarr": {"api_key": ""}})
        self.assertIs(reply.body["prowlarr"]["has_key"], False)

    async def test_lists_are_stored_as_the_pc_stores_them(self) -> None:
        reply = await self.change(
            {"skip_words": [" CAM ", "Sample"], "preferred_groups": ["NTB"], "blocked_groups": []}
        )
        self.assertEqual(reply.status, 200)
        self.assertEqual(self.settings.current.excluded_keywords, ("cam", "sample"))
        self.assertEqual(self.settings.current.preferred_groups, ("ntb",))
        self.assertEqual(reply.body["skip_words"], ["cam", "sample"])

    async def test_what_is_only_shown_may_come_back(self) -> None:
        reply = await self.change({"learned_groups": ["x"], "prowlarr": {"has_key": True}})
        self.assertEqual(reply.status, 200)
        self.assertEqual(self.settings.current.learned_groups, ())

    async def test_all_or_nothing(self) -> None:
        bad: list[dict[str, Any]] = [
            {"sites": {"apibay": False, "nope": True}},
            {"sites": {"apibay": 0}},
            {"sites": []},
            {"prowlarr": {"on": "yes"}},
            {"prowlarr": {"url": 5}},
            {"prowlarr": {"port": 9696}},
            {"skip_words": "cam, sample"},
            {"skip_words": ["cam", 3]},
            {"colour": "red"},
            {"sites": {"apibay": False}, "prowlarr": {"url": "not an address"}},
        ]
        for body in bad:
            with self.subTest(body=body):
                reply = await self.change(body)
                self.assertEqual(reply.status, 400)
                self.assertEqual(reply.body["error"], "bad_request")
        self.assertEqual(self.settings.current.disabled_indexers, ())
        self.assertEqual(self.settings.current.prowlarr_url, "")

    async def test_a_bad_address_says_so(self) -> None:
        reply = await self.change({"prowlarr": {"url": "ftp://nas"}})
        self.assertIn("http://192.168.1.10:9696", reply.body["message"])

    async def test_changes_are_for_a_manager(self) -> None:
        for method, path in (
            ("PATCH", "/v1/search-sites"),
            ("POST", "/v1/search-sites/prowlarr-test"),
        ):
            with self.subTest(path=path):
                reply = await self.ask(method, path, {"sites": {"apibay": False}}, manager=False)
                self.assertEqual(reply.status, 403)
                self.assertEqual(reply.body["error"], "not_manager")
        self.assertEqual(self.settings.current.disabled_indexers, ())
        self.assertEqual(self.search.tests, [])

    async def test_logs_name_fields_never_values(self) -> None:
        with self.assertLogs("app.services.phone.search_sites", logging.INFO) as logs:
            await self.change({"prowlarr": {"url": URL, "api_key": KEY}, "blocked_groups": ["evil"]})
        text = "\n".join(logs.output)
        for secret in (KEY, URL, "192.168", "evil"):
            self.assertNotIn(secret, text)


class TestTests(SitesCase):
    async def test_with_the_fields_sent(self) -> None:
        reply = await self.ask(
            "POST", "/v1/search-sites/prowlarr-test", {"url": URL + "/", "api_key": KEY}
        )
        self.assertEqual(reply.body, {"ok": True, "message": "Prowlarr 1.24.3"})
        self.assertEqual(self.search.tests, [(URL, KEY)])
        self.assertEqual(self.settings.current.prowlarr_url, "")  # nothing stored

    async def test_the_stored_key_when_none_is_sent(self) -> None:
        await self.settings.update(prowlarr_url=URL, prowlarr_api_key=KEY)
        await self.ask("POST", "/v1/search-sites/prowlarr-test")
        self.assertEqual(self.search.tests, [(URL, KEY)])

    async def test_the_stored_key_never_goes_to_another_address(self) -> None:
        await self.settings.update(prowlarr_url=URL, prowlarr_api_key=KEY)
        await self.ask("POST", "/v1/search-sites/prowlarr-test", {"url": URL + "/"})  # the same
        await self.ask("POST", "/v1/search-sites/prowlarr-test", {"url": "http://evil.example:1"})
        self.assertEqual(self.search.tests, [(URL, KEY), ("http://evil.example:1", "")])

    async def test_a_new_address_without_a_key_clears_the_stored_one(self) -> None:
        await self.settings.update(prowlarr_url=URL, prowlarr_api_key=KEY)
        await self.change({"prowlarr": {"url": URL + "/"}})  # the same address: kept
        self.assertEqual(self.settings.current.prowlarr_api_key.get_secret_value(), KEY)
        reply = await self.change({"prowlarr": {"url": "http://192.168.1.99:9696"}})
        self.assertIs(reply.body["prowlarr"]["has_key"], False)

    async def test_a_failure_is_its_sentence(self) -> None:
        self.search.error = IndexerError("Prowlarr rejected the API key")
        reply = await self.ask("POST", "/v1/search-sites/prowlarr-test", {"url": URL})
        self.assertEqual(reply.status, 200)
        self.assertEqual(reply.body, {"ok": False, "message": "Prowlarr rejected the API key"})

    async def test_a_bad_address_is_not_tried(self) -> None:
        reply = await self.ask("POST", "/v1/search-sites/prowlarr-test", {"url": "nas"})
        self.assertIs(reply.body["ok"], False)
        self.assertEqual(self.search.tests, [])


if __name__ == "__main__":
    unittest.main()


class FakeProwlarr:
    def __init__(self) -> None:
        self.state = ProwlarrStatus(state=ProwlarrState.NOT_INSTALLED)
        self.works = True
        self.gate = asyncio.Event()
        self.offered = False  # the other Prowlarr on this PC has been silent for an hour
        self.switched = 0
        self.went_back = 0
        self.by_itself = False  # AirGrabber switched to its own by itself
        self.problem = ""  # what own_problem says (why its own can't start here)
        self.install_problem = ""

    def own_problem(self) -> str:
        return self.problem

    async def use_old(self) -> bool:
        if not self.by_itself:
            return False
        self.went_back += 1
        self.by_itself = False
        return True

    async def use_own(self) -> bool:
        if not self.offered:
            return False
        self.switched += 1
        self.offered = False
        return True

    async def status(self) -> ProwlarrStatus:
        return self.state

    async def install(self, progress: Callable[[str], None] | None = None) -> bool:
        if progress is not None:
            progress("Setting up Prowlarr…")
        await self.gate.wait()
        if self.works:
            self.state = ProwlarrStatus(
                state=ProwlarrState.CONNECTED_LOCAL, sites=12, address="http://user:pw@localhost:9696/x"
            )
        return self.works


class PanelTests(SitesCase):
    """Quality & sources' Prowlarr panel (2026-11-30, hello's `prowlarr_panel`)."""

    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        self.prowlarr = FakeProwlarr()
        self.service = PhoneSearchSites(self.settings, self.search, self.prowlarr, windows=lambda: True)
        self.routes = self.service.routes()

    async def install(self, peer: str = "127.0.0.1", manager: bool = True) -> Reply:
        handler = self.routes[("POST", "/v1/search-sites/prowlarr-install")]
        return await handler(Request("POST", "/v1/search-sites/prowlarr-install", {}, {}, phone(manager), peer_address=peer))

    async def test_the_windows_words_and_an_install(self) -> None:
        body = (await self.ask("GET", "/v1/search-sites/prowlarr-status", manager=False)).body
        self.assertEqual((body["state"], body["text"], body["install_button"]),
                         ("not_installed", "Prowlarr isn't installed", True))
        started = await self.install()
        self.assertEqual((started.status, started.body["state"]), (202, "installing"))
        await asyncio.sleep(0)
        self.assertEqual((await self.ask("GET", "/v1/search-sites/prowlarr-status")).body["text"],
                         "Setting up Prowlarr…")
        self.prowlarr.gate.set()
        await self.service.jobs.wait()
        done = (await self.ask("GET", "/v1/search-sites/prowlarr-status")).body
        self.assertEqual((done["text"], done["open_url"]),
                         ("✓ Connected to Prowlarr on this PC · 12 sites", "http://localhost:9696"))

    async def test_a_failed_install_says_so(self) -> None:
        self.prowlarr.works = False
        self.prowlarr.gate.set()
        await self.install()
        await self.service.jobs.wait()
        body = (await self.ask("GET", "/v1/search-sites/prowlarr-status")).body
        self.assertEqual((body["text"], body["install_failed"]), ("Couldn't install it automatically.", True))

    async def test_its_own_prowlarr_while_it_is_fetched_and_once_it_runs(self) -> None:
        self.prowlarr.state = ProwlarrStatus(
            state=ProwlarrState.GETTING, built_in=True, fraction=0.4
        )
        body = (await self.ask("GET", "/v1/search-sites/prowlarr-status")).body
        self.assertEqual(
            (body["state"], body["text"], body["tone"], body["progress"], body["built_in"]),
            ("getting", "Getting Prowlarr ready… 40%", "muted", 0.4, True),
        )
        self.assertFalse(body["install_button"])
        self.prowlarr.state = ProwlarrStatus(
            state=ProwlarrState.CONNECTED_LOCAL, sites=5, address="http://127.0.0.1:51234", built_in=True
        )
        body = (await self.ask("GET", "/v1/search-sites/prowlarr-status")).body
        self.assertEqual(body["text"], "✓ Prowlarr is built in · 5 sites")
        self.assertEqual((body["built_in"], body["progress"]), (True, None))

    async def test_the_install_button_without_windows_only_for_its_own_prowlarr(self) -> None:
        service = PhoneSearchSites(self.settings, self.search, self.prowlarr, windows=lambda: False)
        handler = service.routes()[("GET", "/v1/search-sites/prowlarr-status")]
        for possible in (False, True):
            with self.subTest(possible=possible):
                self.prowlarr.state = ProwlarrStatus(
                    state=ProwlarrState.NOT_INSTALLED, built_in_possible=possible
                )
                reply = await handler(Request("GET", "/v1/search-sites/prowlarr-status", {}, {}, phone(True)))
                self.assertIs(reply.body["install_button"], possible)

    async def use_own(self, manager: bool = True) -> Reply:
        path = "/v1/search-sites/prowlarr-use-own"
        return await self.routes[("POST", path)](Request("POST", path, {}, {}, phone(manager)))

    async def test_the_offer_is_in_the_panel_and_the_page(self) -> None:
        for offered in (False, True):
            self.prowlarr.offered = offered
            panel = (await self.ask("GET", "/v1/search-sites/prowlarr-status", manager=False)).body
            page = (await self.ask("GET", "/v1/search-sites", manager=False)).body
            self.assertIs(panel["use_own"], offered)
            self.assertIs(page["prowlarr"]["use_own"], offered)

    async def test_an_app_that_does_not_know_the_offer_gets_its_install_button(self) -> None:
        self.prowlarr.state = ProwlarrStatus(
            state=ProwlarrState.NOT_RUNNING, address="http://localhost:9696"
        )
        for offered in (False, True):
            self.prowlarr.offered = offered
            panel = (await self.ask("GET", "/v1/search-sites/prowlarr-status", manager=False)).body
            self.assertEqual(panel["state"], "not_running")
            self.assertIs(panel["install_button"], offered)

    async def test_a_click_on_the_offer_switches_and_answers_with_the_panel(self) -> None:
        self.prowlarr.offered = True
        reply = await self.use_own()
        self.assertEqual(reply.status, 202)
        self.assertIs(reply.body["use_own"], False)
        self.assertEqual(self.prowlarr.switched, 1)

    async def test_a_click_with_no_offer_is_a_409_and_changes_nothing(self) -> None:
        reply = await self.use_own()
        self.assertEqual((reply.status, reply.body["error"]), (409, "no_offer"))
        self.assertIsInstance(reply.body["message"], str)
        self.assertEqual(self.prowlarr.switched, 0)

    async def use_old(self, manager: bool = True) -> Reply:
        path = "/v1/search-sites/prowlarr-use-old"
        return await self.routes[("POST", path)](Request("POST", path, {}, {}, phone(manager)))

    async def test_use_the_old_one_again_goes_back_once(self) -> None:
        self.prowlarr.by_itself = True
        self.prowlarr.state = ProwlarrStatus(state=ProwlarrState.CONNECTED_LOCAL, use_old=True)
        panel = (await self.ask("GET", "/v1/search-sites/prowlarr-status")).body
        self.assertIs(panel["use_old"], True)
        reply = await self.use_old()
        self.assertEqual(reply.status, 202)
        self.assertEqual(self.prowlarr.went_back, 1)
        again = await self.use_old()
        self.assertEqual((again.status, again.body["error"]), (409, "no_offer"))
        self.assertEqual(self.prowlarr.went_back, 1)

    async def test_the_way_back_is_for_a_manager(self) -> None:
        self.prowlarr.by_itself = True
        reply = await self.use_old(manager=False)
        self.assertEqual((reply.status, reply.body["error"]), (403, "not_manager"))
        self.assertEqual(self.prowlarr.went_back, 0)

    async def test_the_click_is_for_a_manager(self) -> None:
        self.prowlarr.offered = True
        reply = await self.use_own(manager=False)
        self.assertEqual((reply.status, reply.body["error"]), (403, "not_manager"))
        self.assertEqual(self.prowlarr.switched, 0)

    async def test_install_only_on_this_pc_by_a_manager(self) -> None:
        far = await self.install(peer="192.168.1.20")
        self.assertEqual((far.status, far.body["error"]), (403, "not_local"))
        self.assertEqual((await self.install(manager=False)).status, 403)
