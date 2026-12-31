"""A Prowlarr on this PC that works and holds only AirGrabber's own sites is moved to AirGrabber's own (owner
2026-12-28, "Yes, switch them"): anything of the person's, a doubt, another computer or a choice they made leaves it alone;
ours is fetched, started and given its sites before the address changes; the old one is only ever read.
Over fakes and MockTransport: never a real Prowlarr."""

from __future__ import annotations

import copy
import json
import unittest
from typing import Any
from unittest import mock

import httpx

from app.services import builtin_prowlarr as module
from app.services.builtin_prowlarr import (
    MOVE_DOUBT_S,
    MOVE_FIRST_S,
    MOVE_LEFT_S,
    MOVE_PREPARE_S,
    MOVE_RETRY_S,
    BuiltInProwlarr,
)
from app.services.prowlarr_setup import CURATED, MIRRORS, ProwlarrSetupService
from tests.test_prowlarr_setup import STATUS, kept_fields, load, ok, schema_entry_of
from tests.test_prowlarr_use_own import KEY, OLD, UseOwnCase

SCHEMA = load("indexer_schema.json")
OURS = "http://127.0.0.1:51234"
LOGGER = "app.services.builtin_prowlarr"


def stored(definition: str, priority: int, number: int, **more: Any) -> dict[str, Any]:
    """A site as a real Prowlarr keeps one setup added: the definition's default settings, and the address it
    fills in by itself for a definition with one address (`kept_fields`); the mirror setup wrote for a site whose
    first address is dead (`MIRRORS`, seen on a real one: kickasstorrents-ws on https://kickasstorrents.bz/)."""
    entry = next(item for item in SCHEMA if item["definitionName"].casefold() == definition.casefold())
    stored_site = {
        "id": number,
        "name": entry["name"],
        "definitionName": entry["definitionName"],
        "enable": True,
        "priority": priority,
        "tags": [],
        "appProfileId": 1,
        # every field, with its type, info texts too: a real Prowlarr answers all of them
        "fields": kept_fields([{"name": f["name"], "type": f.get("type"), "value": f.get("value")} for f in entry["fields"]], entry),
        **more,
    }
    if definition.casefold() in MIRRORS:  # its first address is dead: setup wrote a mirror's (a real one kept it as written)
        for field in stored_site["fields"]:
            if field["name"] == "baseUrl":
                field["value"] = MIRRORS[definition.casefold()][0]
    return stored_site


def clean_old() -> list[dict[str, Any]]:
    return [stored(definition, priority, number) for number, (definition, priority) in enumerate(CURATED, start=30)]


class ProwlarrApi:
    """One Prowlarr's API (the old one's, or ours): its lists, what it refuses, and every request it got."""

    def __init__(self, indexers: list[dict[str, Any]] | None = None) -> None:
        self.indexers = copy.deepcopy(indexers or [])
        self.lists: dict[str, list[Any]] = {
            "/api/v1/tag": [],
            "/api/v1/indexerProxy": [],
            "/api/v1/applications": [],
            "/api/v1/downloadclient": [],
            "/api/v1/notification": [],
            "/api/v1/appprofile": load("appprofile.json"),
        }
        self.errors: dict[str, httpx.Response | Exception] = {}  # a path that answers badly, or not at all
        self.refuse: set[str] = set()  # definitions whose test fails when one is added
        self.requests: list[tuple[str, str]] = []
        self.next_id = 100

    def __call__(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        self.requests.append((request.method, path))
        if path in self.errors:
            error = self.errors[path]
            if isinstance(error, Exception):
                raise error
            return error
        if request.method == "GET":
            if path == "/api/v1/system/status":
                return ok(STATUS)
            if path == "/api/v1/indexer":
                return ok(self.indexers)
            if path == "/api/v1/indexer/schema":
                return ok(SCHEMA)
            if path in self.lists:
                return ok(self.lists[path])
        if request.method == "POST" and path == "/api/v1/indexer":
            data = json.loads(request.content)
            if data["definitionName"].casefold() in self.refuse:
                return ok([{"errorMessage": "unable to connect to the site"}], 400)
            self.next_id += 1
            data["id"] = self.next_id
            data["fields"] = kept_fields(data["fields"], schema_entry_of(data["definitionName"]))  # as a real one keeps it
            self.indexers.append(data)
            return ok(data, 201)
        if request.method == "PUT" and path.startswith("/api/v1/indexer/"):
            data = json.loads(request.content)
            self.indexers = [data if item["id"] == data["id"] else item for item in self.indexers]
            return ok(data)
        return httpx.Response(404)

    def methods(self) -> set[str]:
        return {method for method, _path in self.requests}

    def enabled(self, definition: str) -> bool | None:
        for item in self.indexers:
            if item["definitionName"].casefold() == definition.casefold():
                return bool(item["enable"])
        return None


class MoveCase(UseOwnCase):
    async def asyncSetUp(self) -> None:
        self.busy = False  # a search runs through Prowlarr
        self.old = ProwlarrApi(clean_old())
        self.ours = ProwlarrApi()
        await super().asyncSetUp()
        self.github.api = self.route
        await self.old_address()
        self.service._tended_from = None

    def route(self, request: httpx.Request) -> httpx.Response | None:
        api = {9696: self.old, 51234: self.ours}.get(request.url.port or 0)
        return api(request) if api is not None else None

    def make(self, files: Any = None, **settings: Any) -> BuiltInProwlarr:
        service = super().make(files, **settings)
        setup = ProwlarrSetupService(self.http, self.settings, config_path=self.installed)
        setup.attach_builtin(service)
        service._mover = setup
        service._busy = lambda: self.busy
        return service

    async def step(self, service: BuiltInProwlarr | None = None, seconds: float = 60.0) -> None:
        """One turn of the loop (what `run` does), then time goes on."""
        service = service or self.service
        await service._reconcile()
        await self.settle()
        await service._look_at_foreign()
        await service._check_pending()
        await service._tend_move()
        await self.settle()
        self.wall[0] += seconds
        self.clock.now += seconds

    async def until_moved(self, service: BuiltInProwlarr | None = None, turns: int = 40) -> None:
        service = service or self.service
        await self.step(service)
        self.clock.now += MOVE_FIRST_S  # the first look is not at the very start
        for _ in range(turns):
            if self.settings.current.prowlarr_own_only:
                return
            await self.step(service)

    def write_ours_config(self) -> None:
        """Ours has run before: its config.xml is there (it is not started)."""
        module.prepare_config(self.service._files.data_dir, free=lambda _port: True, pick=lambda: 51234)

    def left_alone(self, url: str = OLD, *, switched: bool = False) -> None:
        """Nothing changed for the person and nothing of ours runs."""
        current = self.settings.current
        self.assertEqual((current.prowlarr_url, current.prowlarr_api_key.get_secret_value()), (url, KEY))
        self.assertFalse(current.prowlarr_own_only)
        self.assertEqual(current.prowlarr_auto_switched, switched)
        self.assertEqual((current.prowlarr_previous_url, current.prowlarr_previous_key.get_secret_value()), ("", ""))

    async def never(self, turns: int = 25, reason: str = "", **kept: Any) -> None:
        await self.step()
        self.clock.now += MOVE_FIRST_S
        for _ in range(turns):
            await self.step()
        self.left_alone(**kept)
        if reason:
            self.assertEqual(self.service._move_reason, reason)
        self.assertFalse(self.service._preparing)
        self.assertEqual(self.ours.requests, [])  # ours was not even asked
        self.assertEqual(self.old.methods() - {"GET"}, set())


class MovedTests(MoveCase):
    async def test_a_prowlarr_with_only_our_sites_is_moved_once_ours_answers_and_has_its_sites(self) -> None:
        await self.until_moved()
        current = self.settings.current
        self.assertEqual((current.prowlarr_url, current.prowlarr_api_key.get_secret_value()), (OURS, self.service.local().api_key))  # type: ignore[union-attr]
        self.assertTrue(current.prowlarr_own_only and current.prowlarr_auto_switched)
        self.assertEqual((current.prowlarr_previous_url, current.prowlarr_previous_key.get_secret_value()), (OLD, KEY))
        self.assertEqual(current.prowlarr_seeded_url, OURS)
        held = {item["definitionName"].casefold() for item in self.ours.indexers}
        self.assertEqual(held, {definition.casefold() for definition, _p in CURATED})  # its sites were there first
        self.assertEqual(self.service.status().state, "running")
        self.assertTrue(self.service.wanted())
        self.assertFalse(self.service.foreign())

    def address(self, api: ProwlarrApi, definition: str) -> Any:
        site = next(item for item in api.indexers if item["definitionName"].casefold() == definition.casefold())
        return next(field["value"] for field in site["fields"] if field["name"] == "baseUrl")

    def set_address(self, definition: str, address: str | None) -> None:
        site = next(item for item in self.old.indexers if item["definitionName"].casefold() == definition.casefold())
        for field in site["fields"]:
            if field["name"] == "baseUrl":
                field["value"] = address

    async def test_the_five_sites_as_a_real_prowlarr_keeps_them_are_still_only_ours(self) -> None:
        # Seen on a real Prowlarr (2026-12-29): the two sites with one address have it filled in, the others have none,
        # kickasstorrents.ws has the mirror setup chose. A fake that kept every address empty hid that the move never happened.
        self.assertEqual(
            {definition: self.address(self.old, definition) for definition, _p in CURATED},
            {
                "Knaben": "https://knaben.org/",
                "TorrentsCSV": "https://torrents-csv.com/",
                "limetorrents": None,
                "kickasstorrents-ws": "https://kickasstorrents.bz/",
                "nyaasi": None,
            },
        )
        assert self.service._mover is not None
        report = await self.service._mover.audit_old(OLD, KEY)
        self.assertEqual((report.left_alone, len(report.on)), ("", len(CURATED)))
        await self.until_moved()
        self.assertTrue(self.settings.current.prowlarr_own_only)
        self.assertEqual(self.address(self.ours, "Knaben"), "https://knaben.org/")  # ours is a real one's too: filled in on its own

    async def test_the_first_address_of_a_definition_is_untouched_whatever_its_spelling(self) -> None:
        self.set_address("limetorrents", "https://www.limetorrents.fun/")  # the first of its five
        self.set_address("Knaben", "HTTPS://KNABEN.ORG")  # capitals and no slash
        self.set_address("kickasstorrents-ws", "https://kkickass.com")  # a mirror setup tries
        await self.until_moved()
        self.assertTrue(self.settings.current.prowlarr_own_only)

    async def test_a_second_address_of_the_list_while_ours_is_prepared_stops_the_move(self) -> None:
        await self.step()
        self.clock.now += MOVE_FIRST_S
        await self.step()
        self.assertTrue(self.service._preparing)
        self.set_address("nyaasi", "https://nyaa.land/")  # the person picked a mirror just now: the second look sees it
        for _ in range(10):
            await self.step()
        self.left_alone()
        self.assertFalse(self.service._preparing)
        self.assertEqual(self.service._move_reason, "changed_site")

    async def test_the_address_does_not_change_before_ours_has_its_sites(self) -> None:
        await self.step()
        self.clock.now += MOVE_FIRST_S
        seen: list[str] = []
        real = self.service._move_to_own

        async def watch(local: Any) -> None:
            seen.append(self.settings.current.prowlarr_url)
            self.assertEqual(len(self.ours.indexers), len(CURATED))  # the sites are in before the switch
            await real(local)

        with mock.patch.object(self.service, "_move_to_own", watch):
            await self.until_moved()
        self.assertEqual(seen, [OLD])

    async def test_while_ours_is_prepared_it_may_run_though_the_old_one_still_wins(self) -> None:
        await self.step()
        self.clock.now += MOVE_FIRST_S
        await self.step()
        self.assertTrue(self.service._preparing)
        self.assertTrue(self.service.wanted())
        self.assertTrue(self.service.foreign())  # the person's settings still point at the old one
        self.assertEqual(self.settings.current.prowlarr_url, OLD)

    async def test_it_is_said_once_in_the_words_of_the_notice(self) -> None:
        await self.until_moved()
        await self.step()
        await self.step()
        self.assertEqual(self.said, ["AirGrabber now uses its own Prowlarr. Your old one is still on this PC."])

    async def test_the_old_one_is_only_ever_read(self) -> None:
        await self.until_moved()
        self.assertEqual(self.old.methods(), {"GET"})
        self.assertTrue(self.old.requests)

    async def test_nothing_is_looked_at_before_the_first_ten_minutes(self) -> None:
        await self.step()
        for _ in range(5):
            await self.step()
        self.assertEqual(self.old.requests, [])
        self.assertEqual(self.settings.current.prowlarr_url, OLD)

    async def test_a_second_start_does_nothing(self) -> None:
        await self.until_moved()
        await self.step()
        before = (len(self.old.requests), len(self.ours.requests), self.settings.current)
        again = self.make()
        self.addAsyncCleanup(again.aclose)
        await self.until_moved(again, turns=5)
        for _ in range(5):
            await self.step(again)
        self.assertEqual((len(self.old.requests), len(self.ours.requests)), before[:2])
        self.assertEqual(self.said, ["AirGrabber now uses its own Prowlarr. Your old one is still on this PC."])

    async def test_use_the_old_one_again_goes_back_and_it_never_switches_again(self) -> None:
        await self.until_moved()
        await self.step()
        self.assertTrue(self.service.can_use_old)
        self.assertTrue(await self.service.use_old())
        self.assertEqual(self.settings.current.prowlarr_url, OLD)
        self.assertFalse(self.settings.current.prowlarr_own_only)
        self.assertTrue(self.settings.current.prowlarr_auto_switched)
        for _ in range(30):
            self.clock.now += MOVE_FIRST_S
            await self.step(seconds=3600.0)
        self.assertEqual(self.settings.current.prowlarr_url, OLD)
        self.assertFalse(self.settings.current.prowlarr_own_only)

    async def test_a_site_the_person_switched_off_stays_off_in_ours(self) -> None:
        self.old.indexers[1]["enable"] = False  # TorrentsCSV
        await self.until_moved()
        self.assertTrue(self.settings.current.prowlarr_own_only)
        self.assertFalse(self.ours.enabled("TorrentsCSV"))
        self.assertTrue(self.ours.enabled("Knaben"))
        self.assertEqual(self.old.methods(), {"GET"})

    async def test_an_address_that_is_one_of_our_mirrors_is_still_ours(self) -> None:
        for site in self.old.indexers:
            if site["definitionName"] == "kickasstorrents-ws":
                for field in site["fields"]:
                    if field["name"] == "baseUrl":
                        field["value"] = "https://kickasstorrents.bz"  # what setup writes (a trailing slash does not matter)
        await self.until_moved()
        self.assertTrue(self.settings.current.prowlarr_own_only)

    async def test_a_site_the_old_one_has_working_that_ours_cannot_add_stops_the_move(self) -> None:
        self.ours.refuse.add("limetorrents")
        await self.until_moved(turns=15)
        self.left_alone()
        self.assertFalse(self.service._preparing)

    async def test_a_site_that_is_off_in_the_old_one_and_that_ours_cannot_add_does_not(self) -> None:
        self.old.indexers[2]["enable"] = False  # limetorrents
        self.ours.refuse.add("limetorrents")
        await self.until_moved()
        self.assertTrue(self.settings.current.prowlarr_own_only)


class LeftAloneTests(MoveCase):
    """Anything of their own, or any doubt: the old one stays, and nothing of ours is even asked."""

    async def test_an_extra_site(self) -> None:
        self.old.indexers.append(stored("1337x", 11, 77))
        await self.never(reason="own_sites")

    async def test_a_curated_site_twice(self) -> None:
        self.old.indexers.append(stored("Knaben", 10, 78))
        await self.never(reason="own_sites")

    async def test_a_login_or_cookie_on_a_curated_site(self) -> None:
        self.old.indexers[0]["fields"].append({"name": "cookie", "value": "uid=1; pass=2"})
        await self.never(reason="changed_site")

    async def test_a_changed_setting_on_a_curated_site(self) -> None:
        for field in self.old.indexers[0]["fields"]:
            if field["name"] == "torrentBaseSettings.appMinimumSeeders":
                field["value"] = 5
        await self.never()

    async def test_a_changed_priority(self) -> None:
        self.old.indexers[0]["priority"] = 1
        await self.never()

    async def test_a_tag_on_a_site(self) -> None:
        self.old.indexers[0]["tags"] = [3]
        await self.never(reason="changed_site")

    async def test_an_address_of_its_own(self) -> None:
        for field in self.old.indexers[0]["fields"]:
            if field["name"] == "baseUrl":
                field["value"] = "https://knaben.example.org/"
        await self.never(reason="changed_site")

    async def test_another_address_of_the_definitions_list_may_be_a_mirror_the_person_picked(self) -> None:
        for definition, address in (
            ("nyaasi", "https://nyaa.land/"),  # the third of its five
            ("limetorrents", "https://limetorrents.torrentbay.st/"),
            ("kickasstorrents-ws", "https://kick4ss.com/"),  # in the list, but not one setup tries
        ):
            with self.subTest(definition):
                self.old.indexers = clean_old()
                self.set_address_of(definition, address)
                self.service._move_next, self.service._move_reason = 0.0, ""
                await self.never(turns=3, reason="changed_site")

    async def test_an_address_the_definition_does_not_list_is_theirs(self) -> None:
        for definition, address in (
            ("nyaasi", "https://nyaa.example/"),
            ("limetorrents", "https://limetorrents.example/"),
            ("TorrentsCSV", "https://torrents-csv.example/"),
        ):
            with self.subTest(definition):
                self.old.indexers = clean_old()
                self.set_address_of(definition, address)
                self.service._move_next, self.service._move_reason = 0.0, ""
                await self.never(turns=3, reason="changed_site")

    def set_address_of(self, definition: str, address: str) -> None:
        site = next(item for item in self.old.indexers if item["definitionName"].casefold() == definition.casefold())
        for field in site["fields"]:
            if field["name"] == "baseUrl":
                field["value"] = address

    async def test_a_site_in_another_app_profile(self) -> None:
        self.old.indexers[3]["appProfileId"] = 2
        await self.never(reason="changed_site")

    async def test_a_foreign_tag(self) -> None:
        self.old.lists["/api/v1/tag"] = [{"id": 1, "label": "mine"}]
        await self.never(reason="tags")

    async def test_a_proxy(self) -> None:
        self.old.lists["/api/v1/indexerProxy"] = [{"id": 1, "name": "x", "implementation": "Http", "tags": [], "fields": []}]
        await self.never(reason="proxy")

    async def test_a_connected_application(self) -> None:
        self.old.lists["/api/v1/applications"] = [{"id": 1, "name": "Sonarr"}]
        await self.never(reason="application")

    async def test_a_download_client(self) -> None:
        self.old.lists["/api/v1/downloadclient"] = [{"id": 1, "name": "qB"}]
        await self.never(reason="download_client")

    async def test_a_notification(self) -> None:
        self.old.lists["/api/v1/notification"] = [{"id": 1, "name": "Mail"}]
        await self.never(reason="notifications")

    async def test_a_custom_app_profile(self) -> None:
        self.old.lists["/api/v1/appprofile"] = [*load("appprofile.json"), {"id": 2, "name": "Mine"}]
        await self.never(reason="profiles")

    async def test_a_wrong_key(self) -> None:
        self.old.errors["/api/v1/system/status"] = httpx.Response(401)
        await self.never(reason="key")

    async def test_a_list_it_cannot_read(self) -> None:
        self.old.errors["/api/v1/indexer"] = httpx.Response(200, text="not json")
        await self.never(reason="unreadable")

    async def test_an_answer_that_is_an_error(self) -> None:
        self.old.errors["/api/v1/applications"] = httpx.Response(500)
        await self.never()

    async def test_a_time_out(self) -> None:
        self.old.errors["/api/v1/tag"] = httpx.ReadTimeout("slow")
        await self.never(reason="unreadable")

    async def test_a_site_whose_definition_it_cannot_judge(self) -> None:
        self.old.indexers[0]["definitionName"] = "Knaben"
        self.old.indexers[0]["fields"] = "garbage"
        await self.never()

    async def test_the_reason_is_a_word_said_once_and_never_names_anything(self) -> None:
        self.old.indexers.append(stored("1337x", 11, 77))
        with self.assertLogs(LOGGER, "INFO") as logs:
            await self.never(turns=40)
        moves = [line for line in logs.output if "Prowlarr move" in line]
        self.assertEqual(len(moves), 1, logs.output)
        self.assertTrue(moves[0].endswith("own_sites"))
        text = "\n".join(logs.output)
        for secret in ("127.0.0.1", "9696", KEY, "1337"):
            self.assertNotIn(secret, text)

    async def test_it_is_looked_at_again_after_a_week_not_before(self) -> None:
        self.old.indexers.append(stored("1337x", 11, 77))
        await self.never()
        asked = len(self.old.requests)
        self.wall[0] += MOVE_LEFT_S - 5000
        await self.step()
        self.assertEqual(len(self.old.requests), asked)
        self.old.indexers.pop()  # the person took it out
        self.wall[0] += 6000
        await self.until_moved()
        self.assertTrue(self.settings.current.prowlarr_own_only)

    async def test_a_doubt_is_asked_again_after_a_day(self) -> None:
        self.old.errors["/api/v1/tag"] = httpx.ReadTimeout("slow")
        await self.never()
        del self.old.errors["/api/v1/tag"]
        self.wall[0] += MOVE_DOUBT_S + 100
        await self.until_moved()
        self.assertTrue(self.settings.current.prowlarr_own_only)


class NeverTests(MoveCase):
    async def test_a_prowlarr_on_another_computer(self) -> None:
        await self.configure(prowlarr_url="http://192.168.1.50:9696")
        await self.never(url="http://192.168.1.50:9696")

    async def test_where_this_pc_does_not_run_its_own(self) -> None:
        for values in ({"client_only": True}, {"prowlarr_builtin": False}, {"disabled_indexers": ("prowlarr",)}):
            with self.subTest(values):
                await self.configure(client_only=False, prowlarr_builtin=True, disabled_indexers=())
                await self.configure(**values)
                await self.never(turns=3)

    async def test_in_the_image_and_without_a_build_for_this_system(self) -> None:
        with mock.patch.object(module, "in_image", return_value=True):
            await self.never(turns=3)
        with mock.patch.object(type(self.service), "available", new_callable=mock.PropertyMock, return_value=False):
            await self.never(turns=3)

    async def test_after_use_the_old_one_again(self) -> None:
        await self.configure(prowlarr_auto_switched=True)  # what going back leaves
        await self.never(turns=5, switched=True)

    async def test_an_address_typed_after_ours_was_in_use_is_a_choice(self) -> None:
        self.write_ours_config()
        local = self.service.local()
        assert local is not None
        await self.configure(prowlarr_url=local.base_url, prowlarr_api_key=local.api_key)  # Settings point at ours
        await self.step()
        self.assertTrue(self.service._ours_seen)
        await self.configure(prowlarr_url=OLD, prowlarr_api_key=KEY)  # they type the old one
        await self.never(turns=5)

    async def test_the_same_when_only_settings_remember_it(self) -> None:
        """From before this version: Settings point at the old one, but the seeded address is ours."""
        self.write_ours_config()
        local = self.service.local()
        assert local is not None
        await self.configure(prowlarr_seeded_url=local.base_url)
        await self.never(turns=5)

    async def test_a_dead_one_is_the_offers_not_the_moves(self) -> None:
        self.old_is("refused")
        for _ in range(10):
            await self.step()
        self.assertTrue(self.service.offer)
        self.clock.now += MOVE_FIRST_S
        await self.step()
        self.assertFalse(self.service._preparing)
        self.assertEqual(self.old.requests, [])

    async def test_the_click_ends_a_preparation(self) -> None:
        await self.step()
        self.clock.now += MOVE_FIRST_S
        await self.step()
        self.assertTrue(self.service._preparing)
        await self.service.switch_to_own()
        self.assertFalse(self.service._preparing)

    async def test_a_choice_made_while_ours_is_prepared_ends_it_and_ours_stops(self) -> None:
        await self.step()
        self.clock.now += MOVE_FIRST_S
        await self.step()
        self.assertTrue(self.service._preparing)
        await self.configure(prowlarr_builtin=False)
        await self.step()
        self.assertFalse(self.service._preparing)
        self.assertFalse(self.service.wanted())
        self.assertEqual(self.settings.current.prowlarr_url, OLD)


class FailureTests(MoveCase):
    async def test_ours_that_will_not_start_changes_nothing_and_is_tried_again_in_days(self) -> None:
        self.spawn_error = OSError("blocked")
        await self.step()
        self.clock.now += MOVE_FIRST_S
        for _ in range(8):
            await self.step()
        self.assertFalse(self.service._preparing)  # it said so as soon as it saw that ours would not start
        self.left_alone()
        self.assertFalse(self.service.wanted())
        asked = len(self.old.requests)
        self.wall[0] += MOVE_RETRY_S - 500
        await self.step()
        self.assertEqual(len(self.old.requests), asked)  # days, not at every start
        self.spawn_error = None
        self.wall[0] += 1000
        await self.until_moved()
        self.assertTrue(self.settings.current.prowlarr_own_only)

    async def test_ours_that_never_answers_gives_up_after_half_an_hour(self) -> None:
        self.github.ping_on[51234] = "refused"  # starting, and starting, and starting
        await self.step()
        self.clock.now += MOVE_FIRST_S
        for _ in range(5):
            await self.step()
        self.assertTrue(self.service._preparing)
        self.left_alone()
        self.clock.now += MOVE_PREPARE_S
        await self.step()
        self.assertFalse(self.service._preparing)
        self.left_alone()
        self.assertFalse(self.service.wanted())

    async def test_ours_that_cannot_add_its_sites_changes_nothing(self) -> None:
        for definition, _priority in CURATED:
            self.ours.refuse.add(definition.casefold())
        await self.until_moved(turns=15)
        self.left_alone()
        self.assertFalse(self.service._preparing)
        self.assertFalse(self.service.wanted())
        self.assertTrue(self.service.trusts(OLD))  # searches still go to the old one
        self.assertEqual(self.old.methods() - {"GET"}, set())

    async def test_ours_that_answers_badly_to_the_sites_changes_nothing(self) -> None:
        self.ours.errors["/api/v1/indexer"] = httpx.Response(500)
        await self.until_moved(turns=15)
        self.left_alone()

    async def test_the_old_one_changing_while_ours_is_prepared_stops_the_move(self) -> None:
        await self.step()
        self.clock.now += MOVE_FIRST_S
        await self.step()
        self.old.lists["/api/v1/applications"] = [{"id": 1, "name": "Sonarr"}]  # the person connected one just now
        for _ in range(10):
            await self.step()
        self.left_alone()
        self.assertFalse(self.service._preparing)

    async def test_no_move_while_a_search_runs_through_it(self) -> None:
        self.busy = True
        await self.until_moved(turns=12)
        self.left_alone()
        self.assertTrue(self.service._preparing)
        self.busy = False
        await self.until_moved()
        self.assertTrue(self.settings.current.prowlarr_own_only)

    async def test_the_old_one_stopping_during_the_wait_changes_nothing(self) -> None:
        self.busy = True
        await self.until_moved(turns=12)
        self.old.errors["/api/v1/system/status"] = httpx.ConnectError("gone")
        self.busy = False
        for _ in range(10):
            await self.step()
        self.left_alone()


class RestartTests(MoveCase):
    async def test_a_restart_while_ours_is_prepared_leaves_the_old_state_and_starts_over(self) -> None:
        await self.step()
        self.clock.now += MOVE_FIRST_S
        await self.step()
        self.assertTrue(self.service._preparing)
        await self.service.aclose()
        again = self.make()
        self.addAsyncCleanup(again.aclose)
        self.left_alone()
        self.assertFalse(again.wanted())
        await self.until_moved(again)
        self.assertTrue(self.settings.current.prowlarr_own_only)

    async def test_a_restart_right_after_the_switch_keeps_it_and_says_it_once(self) -> None:
        await self.until_moved()
        again = self.make()
        self.addAsyncCleanup(again.aclose)
        for _ in range(6):
            await self.step(again)
        self.assertTrue(self.settings.current.prowlarr_own_only)
        self.assertEqual(len(self.said), 1)
        self.assertTrue(again.can_use_old)
        later = self.make()
        self.addAsyncCleanup(later.aclose)
        for _ in range(3):
            await self.step(later)
        self.assertEqual(len(self.said), 1)

    async def test_a_restart_after_it_was_left_alone_does_not_ask_again_at_once(self) -> None:
        self.old.indexers.append(stored("1337x", 11, 77))
        await self.never()
        asked = len(self.old.requests)
        again = self.make()
        self.addAsyncCleanup(again.aclose)
        await self.step(again)
        self.clock.now += MOVE_FIRST_S
        for _ in range(5):
            await self.step(again)
        self.assertEqual(len(self.old.requests), asked)

    async def test_a_restart_that_left_the_switch_half_way_is_undone_if_ours_never_runs(self) -> None:
        """The write happened but ours never came up: the old address and key are back after half an hour."""
        await self.until_moved()
        self.service._pending = self.wall[0] - 10
        self.service._pending_kind = "moved"
        await self.service._save_counts()
        self.spawn_error = OSError("blocked")
        await self.service.aclose()
        again = self.make()
        self.addAsyncCleanup(again.aclose)
        for _ in range(4):
            await self.step(again, seconds=600.0)
        self.assertEqual(self.settings.current.prowlarr_url, OLD)
        self.assertFalse(self.settings.current.prowlarr_own_only)
        self.spawn_error = None  # ours would start now: it is still not tried again by itself (the seeded address says ours was in use)
        self.wall[0] += MOVE_LEFT_S
        self.clock.now += MOVE_FIRST_S
        for _ in range(20):
            await self.step(again)
        self.assertEqual(self.settings.current.prowlarr_url, OLD)
        self.assertFalse(again._preparing)


if __name__ == "__main__":
    unittest.main()
