"""The Prowlarr side of AirGrabber's own FlareSolverr (app/services/prowlarr_setup.py: `attach_flaresolverr`
and `detach_flaresolverr`), against a stateful fake Prowlarr (httpx.MockTransport, no network, no real
FlareSolverr)."""

from __future__ import annotations

import copy
import json
import logging
import unittest
from typing import Any

import httpx

from app.services import prowlarr_setup as module
from app.services.prowlarr_setup import (
    CURATED,
    FLARE_CURATED,
    FLARE_DONE,
    FLARE_PRESENT,
    FLARE_PROXY_NAME,
    FLARE_TAG,
    ProwlarrSetupService,
)
from tests import test_prowlarr_setup as base
from tests.test_prowlarr_setup import BASE, FIXTURES, KEY, FakeProwlarr, OwnProwlarr, kept_fields, load, ok, settings_service

LOGGER = "app.services.prowlarr_setup"
FLARE = "http://127.0.0.1:51888"
SOLVER_SCHEMA = [
    {
        "id": 0,
        "name": "Http",
        "implementation": "Http",
        "configContract": "HttpSettings",
        "fields": [{"name": "host", "type": "textbox", "value": None}],
    },
    {
        "id": 0,
        "name": "FlareSolverr",
        "implementation": "FlareSolverr",
        "implementationName": "FlareSolverr",
        "configContract": "FlareSolverrSettings",
        "fields": [
            {"name": "host", "label": "Host", "type": "textbox", "value": "http://localhost:8191/"},
            {"name": "requestTimeout", "label": "Request Timeout", "type": "number", "value": 60},
            {"name": "infoLink", "type": "info", "value": None},
        ],
        "tags": [],
    },
]


def eztv_entry() -> dict[str, Any]:
    """EZTV as Prowlarr's schema lists it (the fixture's reduced schema has no EZTV): Uindex's shape."""
    entry: dict[str, Any] = copy.deepcopy(
        next(e for e in load("indexer_schema.json") if e["definitionName"] == "uindex")
    )
    entry.update({"definitionName": "eztv", "name": "EZTV"})
    return entry


class StatefulProwlarr(FakeProwlarr):
    """A Prowlarr that keeps its tags, proxies and sites. `unreachable`: nothing answers."""

    def __init__(self) -> None:
        super().__init__()
        self.tags: list[dict[str, Any]] = []
        self.proxies: list[dict[str, Any]] = []
        self.sites: list[dict[str, Any]] = []
        self.next_id = 100
        self.schema = [*load("indexer_schema.json"), eztv_entry()]
        self.unreachable = False
        self.schema_down = False  # the list of definitions answers badly
        self.refuse_sites: set[str] = set()  # definitions whose test fails when added
        self.refuse_proxy = False

    def new_id(self) -> int:
        self.next_id += 1
        return self.next_id

    async def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        if self.unreachable:
            raise httpx.ConnectError("refused")
        path, method = request.url.path, request.method
        body: Any = json.loads(request.content) if request.content else {}
        if path == "/ping":
            return ok({"status": "OK"})
        if path == "/api/v1/appprofile":
            return ok(load("appprofile.json"))
        if path == "/api/v1/indexer/schema":
            return httpx.Response(500) if self.schema_down else ok(self.schema)
        if path == "/api/v1/tag":
            if method == "POST":
                tag = {"id": self.new_id(), "label": body["label"]}
                self.tags.append(tag)
                return ok(tag, 201)
            return ok(self.tags)
        if path.startswith("/api/v1/tag/") and method == "DELETE":
            self.tags = [t for t in self.tags if t["id"] != int(path.rsplit("/", 1)[1])]
            return ok({})
        if path == "/api/v1/indexerProxy/schema":
            return ok(SOLVER_SCHEMA)
        if path == "/api/v1/indexerProxy":
            if method == "POST":
                if self.refuse_proxy:
                    return ok([{"errorMessage": "Unable to connect"}], 400)
                proxy = {**body, "id": self.new_id()}
                self.proxies.append(proxy)
                return ok(proxy, 201)
            return ok(self.proxies)
        if path.startswith("/api/v1/indexerProxy/"):
            number = int(path.rsplit("/", 1)[1])
            if method == "PUT":
                self.proxies = [body if p["id"] == number else p for p in self.proxies]
                return ok(body)
            if method == "DELETE":
                self.proxies = [p for p in self.proxies if p["id"] != number]
                return ok({})
        if path == "/api/v1/indexer":
            if method == "POST":
                if body["definitionName"] in self.refuse_sites:
                    return ok([{"errorMessage": "Unable to access, blocked by CloudFlare"}], 400)
                entry = next((e for e in self.schema if e["definitionName"] == body["definitionName"]), None)
                site = {**body, "id": self.new_id(), "fields": kept_fields(body["fields"], entry)}
                self.sites.append(site)
                return ok(site, 201)
            return ok(self.sites)
        if path.startswith("/api/v1/indexer/") and method == "DELETE":
            self.sites = [s for s in self.sites if s["id"] != int(path.rsplit("/", 1)[1])]
            return ok({})
        return httpx.Response(404)

    def calls(self, method: str, prefix: str) -> list[httpx.Request]:
        return [r for r in self.requests if r.method == method and r.url.path.startswith(prefix)]


class FlareCase(base.SetupTestCase):
    def setUp(self) -> None:
        super().setUp()
        self.stateful = StatefulProwlarr()
        self.server = self.stateful

    def connected(self, **values: Any) -> ProwlarrSetupService:
        settings = settings_service(prowlarr_url=BASE, prowlarr_api_key=KEY, **values)
        self.settings = settings
        service = self.service(settings)
        service.attach_builtin(OwnProwlarr(FIXTURES / "config.xml"))
        return service

    @property
    def tag_id(self) -> int:
        return int(next(t["id"] for t in self.stateful.tags if t["label"] == FLARE_TAG))


class ListTests(unittest.TestCase):
    def test_the_sites_are_ones_a_person_can_search_for_films_and_series_and_not_in_the_first_list(self) -> None:
        names = [name for name, _ in FLARE_CURATED]
        self.assertEqual(len(names), len(set(names)))
        self.assertFalse(set(names) & {name.casefold() for name, _ in CURATED})
        for name, priority in FLARE_CURATED:
            self.assertTrue(1 <= priority <= 50, name)
        self.assertEqual(FLARE_DONE, FLARE_PRESENT + module.FLARE_LIST)

    def test_the_list_is_in_the_schema_prowlarr_gave_us(self) -> None:
        schema = {e["definitionName"].casefold() for e in [*load("indexer_schema.json"), eztv_entry()]}
        for name, _ in FLARE_CURATED:
            self.assertIn(name.casefold(), schema)


class AttachTests(FlareCase):
    async def test_it_gives_prowlarr_a_proxy_a_tag_and_the_sites_that_need_them(self) -> None:
        service = self.connected()
        self.assertTrue(await service.attach_flaresolverr(FLARE))
        self.assertEqual([t["label"] for t in self.stateful.tags], [FLARE_TAG])
        (proxy,) = self.stateful.proxies
        self.assertEqual(proxy["name"], FLARE_PROXY_NAME)
        self.assertEqual(proxy["implementation"], "FlareSolverr")
        self.assertEqual(proxy["configContract"], "FlareSolverrSettings")
        self.assertEqual(proxy["tags"], [self.tag_id])
        fields = {f["name"]: f["value"] for f in proxy["fields"]}
        self.assertEqual(fields["host"], FLARE + "/")
        self.assertEqual(fields["requestTimeout"], 60)
        self.assertNotIn("infoLink", fields)
        self.assertEqual(
            {s["definitionName"].casefold(): s["priority"] for s in self.stateful.sites},
            {name.casefold(): priority for name, priority in FLARE_CURATED},
        )
        for site in self.stateful.sites:
            self.assertEqual(site["tags"], [self.tag_id])
            self.assertTrue(site["enable"])
        self.assertEqual(self.settings.current.flaresolverr_seeded_set, FLARE_DONE)
        self.assert_secret_hygiene()

    async def test_the_proxy_comes_first_so_the_sites_are_tested_through_it(self) -> None:
        await self.connected().attach_flaresolverr(FLARE)
        first_proxy = next(i for i, r in enumerate(self.stateful.requests) if r.url.path == "/api/v1/indexerProxy" and r.method == "POST")
        first_site = next(i for i, r in enumerate(self.stateful.requests) if r.url.path == "/api/v1/indexer" and r.method == "POST")
        self.assertLess(first_proxy, first_site)

    async def test_the_proxy_is_marked_as_there_before_the_sites_are_done(self) -> None:
        self.stateful.refuse_sites = {"never"}
        service = self.connected()
        original = self.stateful.__call__

        async def stop_at_the_schema(request: httpx.Request) -> httpx.Response:
            if request.url.path == "/api/v1/indexer/schema":
                return httpx.Response(500)
            return await original(request)

        service._http = httpx.AsyncClient(transport=httpx.MockTransport(stop_at_the_schema))
        self.addAsyncCleanup(service._http.aclose)
        self.assertFalse(await service.attach_flaresolverr(FLARE))
        self.assertEqual(len(self.stateful.proxies), 1)
        self.assertEqual(self.settings.current.flaresolverr_seeded_set, FLARE_PRESENT)  # a switch-off knows

    async def test_a_site_that_prowlarrs_test_refuses_is_left_out_and_the_rest_is_done(self) -> None:
        self.stateful.refuse_sites = {"1337x"}
        service = self.connected()
        self.assertTrue(await service.attach_flaresolverr(FLARE))
        self.assertNotIn("1337x", {s["definitionName"] for s in self.stateful.sites})
        self.assertEqual(len(self.stateful.sites), len(FLARE_CURATED) - 1)
        self.assertEqual(self.settings.current.flaresolverr_seeded_set, FLARE_DONE)

    async def test_it_remembers_which_sites_are_in_and_which_could_not_be_reached(self) -> None:
        self.stateful.refuse_sites = {"1337x", "extratorrent-st"}
        service = self.connected()
        self.assertTrue(await service.attach_flaresolverr(FLARE))
        self.assertEqual(self.settings.current.flaresolverr_added, ("eztv", "uindex"))
        self.assertEqual(self.settings.current.flaresolverr_failed, ("1337x", "extratorrent-st"))

    async def test_a_site_prowlarr_already_had_counts_as_there(self) -> None:
        self.stateful.sites = [base.site("1337x", "1337x", 5, 7)]
        await self.connected().attach_flaresolverr(FLARE)
        self.assertIn("1337x", self.settings.current.flaresolverr_added)
        self.assertEqual(self.settings.current.flaresolverr_failed, ())

    async def test_every_site_added_means_no_failures_are_remembered(self) -> None:
        await self.connected().attach_flaresolverr(FLARE)
        self.assertEqual(self.settings.current.flaresolverr_added, tuple(n for n, _ in FLARE_CURATED))
        self.assertEqual(self.settings.current.flaresolverr_failed, ())

    async def test_a_site_that_could_not_be_reached_is_tried_again_when_asked_again(self) -> None:
        self.stateful.refuse_sites = {"1337x"}
        service = self.connected()
        await service.attach_flaresolverr(FLARE)
        self.assertNotIn("1337x", {s["definitionName"] for s in self.stateful.sites})
        self.stateful.refuse_sites = set()
        self.time.now += module.FLARE_RETRY_GAP_S
        self.assertTrue(await service.attach_flaresolverr(FLARE))
        mine = [s for s in self.stateful.sites if s["definitionName"] == "1337x"]
        self.assertEqual([s["tags"] for s in mine], [[self.tag_id]])
        self.assertIn("1337x", self.settings.current.flaresolverr_added)
        self.assertEqual(self.settings.current.flaresolverr_failed, ())

    async def test_a_retry_adds_only_what_failed_and_leaves_what_the_person_took_out_out(self) -> None:
        self.stateful.refuse_sites = {"1337x"}
        service = self.connected()
        await service.attach_flaresolverr(FLARE)
        self.stateful.sites = [s for s in self.stateful.sites if s["definitionName"] != "uindex"]  # taken out by hand
        self.stateful.refuse_sites = set()
        self.time.now += module.FLARE_RETRY_GAP_S
        await service.attach_flaresolverr(FLARE)
        self.assertEqual(
            sorted(s["definitionName"] for s in self.stateful.sites),
            ["1337x", "extratorrent-st", "eztv"],
        )

    async def test_a_site_that_still_fails_stays_on_the_list_and_is_not_asked_again_within_the_gap(self) -> None:
        self.stateful.refuse_sites = {"1337x"}
        service = self.connected()
        await service.attach_flaresolverr(FLARE)
        tries = len(self.stateful.calls("POST", "/api/v1/indexer"))
        await service.attach_flaresolverr(FLARE)  # a new start a moment later
        self.assertEqual(len(self.stateful.calls("POST", "/api/v1/indexer")), tries)
        self.time.now += module.FLARE_RETRY_GAP_S
        await service.attach_flaresolverr(FLARE)
        self.assertEqual(len(self.stateful.calls("POST", "/api/v1/indexer")), tries + 1)  # that one site only
        self.assertEqual(self.settings.current.flaresolverr_failed, ("1337x",))

    async def test_a_site_the_person_added_meanwhile_is_not_added_twice(self) -> None:
        self.stateful.refuse_sites = {"1337x"}
        service = self.connected()
        await service.attach_flaresolverr(FLARE)
        self.stateful.sites.append(base.site("1337x", "1337x", 5, 7))
        self.time.now += module.FLARE_RETRY_GAP_S
        await service.attach_flaresolverr(FLARE)
        self.assertEqual(len([s for s in self.stateful.sites if s["definitionName"] == "1337x"]), 1)
        self.assertEqual(self.settings.current.flaresolverr_failed, ())

    async def test_a_copy_that_added_its_sites_before_the_list_was_kept_asks_for_the_missing_ones(self) -> None:
        service = self.connected(flaresolverr_seeded_set=FLARE_DONE)  # sites were tried, nothing was written down
        self.assertTrue(await service.attach_flaresolverr(FLARE))
        self.assertEqual(len(self.stateful.sites), len(FLARE_CURATED))
        self.assertEqual(self.settings.current.flaresolverr_added, tuple(n for n, _ in FLARE_CURATED))

    async def test_a_prowlarr_that_fails_during_a_retry_keeps_the_list(self) -> None:
        self.stateful.refuse_sites = {"1337x"}
        service = self.connected()
        await service.attach_flaresolverr(FLARE)
        self.stateful.unreachable = True
        self.time.now += module.FLARE_RETRY_GAP_S
        await service.attach_flaresolverr(FLARE)
        self.assertEqual(self.settings.current.flaresolverr_failed, ("1337x",))
        self.assertEqual(self.settings.current.flaresolverr_added, ("eztv", "uindex", "extratorrent-st"))

    async def test_a_retry_that_gets_no_answer_in_time_says_so_and_is_asked_again_at_once(self) -> None:
        service = self.connected(flaresolverr_seeded_set=FLARE_DONE)  # a copy from before the list was kept
        original = self.stateful.__call__
        slow = {"on": True}

        async def too_slow(request: httpx.Request) -> httpx.Response:
            if slow["on"] and request.method == "POST" and request.url.path == "/api/v1/indexer":
                raise httpx.ReadTimeout("slow")  # Prowlarr and FlareSolverr have only just started
            return await original(request)

        service._http = httpx.AsyncClient(transport=httpx.MockTransport(too_slow))
        self.addAsyncCleanup(service._http.aclose)
        self.assertFalse(await service.attach_flaresolverr(FLARE))  # the setup comes back after a minute
        self.assertEqual(self.stateful.sites, [])
        self.assertEqual(self.settings.current.flaresolverr_failed, tuple(n for n, _ in FLARE_CURATED))
        slow["on"] = False
        self.assertTrue(await service.attach_flaresolverr(FLARE))  # no day, no gap: it was never finished
        self.assertEqual(len(self.stateful.sites), len(FLARE_CURATED))
        self.assertEqual(self.settings.current.flaresolverr_failed, ())

    async def test_a_site_is_given_the_time_a_test_through_flaresolverr_takes(self) -> None:
        """Prowlarr asks FlareSolverr for 60 s and tries twice: over two minutes for a test that fails."""
        service = self.connected()
        original = self.stateful.__call__
        waits: list[float] = []

        async def noting(request: httpx.Request) -> httpx.Response:
            if request.method == "POST" and request.url.path == "/api/v1/indexer":
                waits.append(request.extensions["timeout"]["read"])
            return await original(request)

        service._http = httpx.AsyncClient(transport=httpx.MockTransport(noting))
        self.addAsyncCleanup(service._http.aclose)
        await service.attach_flaresolverr(FLARE)
        self.assertEqual(len(waits), len(FLARE_CURATED))
        self.assertTrue(all(wait > 130 for wait in waits), waits)

    async def test_a_site_whose_test_ran_on_after_we_stopped_waiting_is_found_there_next_time(self) -> None:
        service = self.connected(flaresolverr_seeded_set=FLARE_DONE)
        self.stateful.sites = [base.site("EZTV", "eztv", 11, 7)]  # Prowlarr finished its test and added it
        self.assertTrue(await service.attach_flaresolverr(FLARE))
        self.assertEqual([s["definitionName"] for s in self.stateful.sites].count("eztv"), 1)
        self.assertIn("eztv", self.settings.current.flaresolverr_added)

    async def test_a_retry_that_cannot_ask_prowlarr_is_not_finished_either(self) -> None:
        service = self.connected(flaresolverr_seeded_set=FLARE_DONE)
        original = self.stateful.__call__

        async def no_schema(request: httpx.Request) -> httpx.Response:
            if request.url.path == "/api/v1/indexer/schema":
                return httpx.Response(500)
            return await original(request)

        service._http = httpx.AsyncClient(transport=httpx.MockTransport(no_schema))
        self.addAsyncCleanup(service._http.aclose)
        self.assertFalse(await service.attach_flaresolverr(FLARE))

    async def test_a_proxy_prowlarr_cannot_reach_is_tried_again_later(self) -> None:
        self.stateful.refuse_proxy = True
        service = self.connected()
        self.assertFalse(await service.attach_flaresolverr(FLARE))
        self.assertEqual(self.stateful.sites, [])
        self.assertEqual(self.settings.current.flaresolverr_seeded_set, FLARE_PRESENT)  # the tag is there
        self.stateful.refuse_proxy = False
        self.assertTrue(await service.attach_flaresolverr(FLARE))
        self.assertEqual(len(self.stateful.proxies), 1)
        self.assertEqual([t["label"] for t in self.stateful.tags], [FLARE_TAG])  # not a second tag

    async def test_a_new_port_updates_the_proxy_and_adds_nothing_twice(self) -> None:
        service = self.connected()
        await service.attach_flaresolverr(FLARE)
        sites = len(self.stateful.sites)
        self.assertTrue(await service.attach_flaresolverr("http://127.0.0.1:52999"))
        (proxy,) = self.stateful.proxies
        self.assertEqual({f["name"]: f["value"] for f in proxy["fields"]}["host"], "http://127.0.0.1:52999/")
        self.assertEqual(len(self.stateful.sites), sites)
        self.assertEqual(len(self.stateful.tags), 1)
        self.assertEqual(len(self.stateful.calls("PUT", "/api/v1/indexerProxy/")), 1)
        # the same address again: nothing to change
        await service.attach_flaresolverr("http://127.0.0.1:52999")
        self.assertEqual(len(self.stateful.calls("PUT", "/api/v1/indexerProxy/")), 1)

    async def test_a_site_the_person_took_out_stays_out(self) -> None:
        service = self.connected()
        await service.attach_flaresolverr(FLARE)
        self.stateful.sites = [s for s in self.stateful.sites if s["definitionName"] != "1337x"]
        await service.attach_flaresolverr("http://127.0.0.1:52999")
        self.assertNotIn("1337x", {s["definitionName"] for s in self.stateful.sites})

    async def test_a_site_prowlarr_already_had_is_not_added_again_or_touched(self) -> None:
        self.stateful.sites = [base.site("1337x", "1337x", 5, 7)]
        service = self.connected()
        await service.attach_flaresolverr(FLARE)
        mine = [s for s in self.stateful.sites if s["definitionName"] == "1337x"]
        self.assertEqual(len(mine), 1)
        self.assertEqual(mine[0]["tags"], [])
        self.assertEqual(mine[0]["priority"], 5)

    async def test_it_only_goes_into_ones_own_prowlarr(self) -> None:
        foreign = settings_service(prowlarr_url="http://192.168.1.5:9696", prowlarr_api_key=KEY)
        service = self.service(foreign)
        service.attach_builtin(OwnProwlarr(FIXTURES / "config.xml"))
        self.assertFalse(await service.attach_flaresolverr(FLARE))
        plain = self.service(settings_service(prowlarr_url=BASE, prowlarr_api_key=KEY))
        self.assertFalse(await plain.attach_flaresolverr(FLARE))  # no own Prowlarr at all
        self.assertEqual(self.stateful.requests, [])

    async def test_a_prowlarr_that_is_not_confirmed_yet_gets_nothing_and_no_key(self) -> None:
        service = self.connected()
        assert service._builtin is not None
        service._builtin.trusts = lambda url: False  # type: ignore[method-assign]
        self.assertFalse(await service.attach_flaresolverr(FLARE))
        self.assertEqual(self.stateful.requests, [])

    async def test_a_prowlarr_that_does_not_answer_is_asked_again_later(self) -> None:
        self.stateful.unreachable = True
        service = self.connected()
        self.assertFalse(await service.attach_flaresolverr(FLARE))
        self.assertEqual(self.settings.current.flaresolverr_seeded_set, 0)

    async def test_logs_name_sites_and_counts_never_an_address_a_key_or_a_port(self) -> None:
        service = self.connected()
        with self.assertLogs(LOGGER, logging.DEBUG) as logs:
            await service.attach_flaresolverr(FLARE)
            await service.detach_flaresolverr()
        text = "\n".join(logs.output)
        for secret in (KEY, "51888", "127.0.0.1", "9696", "http"):
            self.assertNotIn(secret, text)


class DetachTests(FlareCase):
    async def test_it_takes_out_what_it_added_and_nothing_else(self) -> None:
        self.stateful.sites = [base.site("Knaben", "Knaben", 10, 7)]
        service = self.connected()
        await service.attach_flaresolverr(FLARE)
        self.assertTrue(await service.detach_flaresolverr())
        self.assertEqual([s["definitionName"] for s in self.stateful.sites], ["Knaben"])
        self.assertEqual(self.stateful.proxies, [])
        self.assertEqual(self.stateful.tags, [])
        self.assert_secret_hygiene()

    async def test_a_site_prowlarr_gave_its_one_address_is_still_one_of_ours(self) -> None:
        service = self.connected()
        await service.attach_flaresolverr(FLARE)
        uindex = next(s for s in self.stateful.sites if s["definitionName"] == "uindex")
        self.assertEqual({f["name"]: f["value"] for f in uindex["fields"]}["baseUrl"], "https://uindex.org/")  # as a real one keeps it
        self.assertTrue(await service.detach_flaresolverr())
        self.assertEqual(self.stateful.sites, [])
        self.assertEqual(self.stateful.tags, [])

    async def test_a_site_with_another_address_than_the_definitions_first_stays(self) -> None:
        service = self.connected()
        await service.attach_flaresolverr(FLARE)
        for site in self.stateful.sites:
            if site["definitionName"] == "1337x":  # five addresses: the person picked the second
                site["fields"] = [{"name": "baseUrl", "value": "https://1337x.st/"}]
        self.assertTrue(await service.detach_flaresolverr())
        self.assertEqual([s["definitionName"] for s in self.stateful.sites], ["1337x"])

    async def test_without_the_definitions_nothing_is_taken_out_and_it_is_asked_again(self) -> None:
        service = self.connected()
        await service.attach_flaresolverr(FLARE)
        sites = len(self.stateful.sites)
        self.stateful.schema_down = True
        self.assertFalse(await service.detach_flaresolverr())
        self.assertEqual(self.stateful.calls("DELETE", "/api"), [])  # nothing was judged, so nothing was taken out
        self.assertEqual(len(self.stateful.sites), sites)
        self.stateful.schema_down = False
        self.assertTrue(await service.detach_flaresolverr())
        self.assertEqual(self.stateful.sites, [])

    async def test_a_site_that_no_longer_looks_as_it_was_added_stays_with_its_tag(self) -> None:
        service = self.connected()
        await service.attach_flaresolverr(FLARE)
        changed = next(s for s in self.stateful.sites if s["definitionName"] == "1337x")
        changed["priority"] = 3  # the person moved it up
        own_address = next(s for s in self.stateful.sites if s["definitionName"] == "uindex")
        own_address["fields"] = [{"name": "baseUrl", "value": "https://mirror.example.org/"}]
        tagged_more = next(s for s in self.stateful.sites if s["definitionName"] == "eztv")
        tagged_more["tags"] = [*tagged_more["tags"], 99]
        self.assertTrue(await service.detach_flaresolverr())
        left = {s["definitionName"] for s in self.stateful.sites}
        self.assertEqual(left, {"1337x", "uindex", "eztv"})  # moved, own address, more tags: kept; the rest went
        self.assertEqual(self.stateful.proxies, [])
        self.assertEqual(len(self.stateful.tags), 1)  # still used by what stays: not taken away

    async def test_a_proxy_of_the_persons_own_is_left_alone(self) -> None:
        self.stateful.proxies = [
            {"id": 5, "name": "My FlareSolverr", "implementation": "FlareSolverr", "tags": [], "fields": []}
        ]
        service = self.connected()
        await service.attach_flaresolverr(FLARE)
        await service.detach_flaresolverr()
        self.assertEqual([p["name"] for p in self.stateful.proxies], ["My FlareSolverr"])

    async def test_nothing_of_ours_in_it_is_done_at_once(self) -> None:
        service = self.connected()
        self.assertTrue(await service.detach_flaresolverr())
        self.assertEqual(self.stateful.calls("DELETE", "/api"), [])

    async def test_no_prowlarr_of_ours_means_nothing_of_ours_is_in_it(self) -> None:
        plain = self.service(settings_service(prowlarr_url="http://192.168.1.5:9696", prowlarr_api_key=KEY))
        self.assertTrue(await plain.detach_flaresolverr())
        self.assertEqual(self.stateful.requests, [])

    async def test_a_prowlarr_that_does_not_answer_is_asked_again_later(self) -> None:
        service = self.connected()
        await service.attach_flaresolverr(FLARE)
        self.stateful.unreachable = True
        self.assertFalse(await service.detach_flaresolverr())
        self.stateful.unreachable = False
        self.assertTrue(await service.detach_flaresolverr())
        self.assertEqual(self.stateful.proxies, [])
        self.assertEqual(self.stateful.tags, [])
