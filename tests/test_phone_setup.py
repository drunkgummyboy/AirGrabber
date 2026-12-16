"""The first-start conversation's engine side (app/services/phone/setup.py, setup_found.py): the stored
place, what is found on this PC, and sorting as one answer. Real settings store; fakes for Forge, the
drives, the registry and Plex's port; temporary folders. Nothing reads this PC's drives or registry."""

from __future__ import annotations

import json
import logging
import tempfile
import unittest
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from app.database import Database
from app.forge.core.rules import rules_from_settings
from app.forge.models.settings import ForgeSettings
from app.models import PairedPhone, Settings
from app.services.notices import Notices
from app.services.phone.server import Reply, Request
from app.services.phone.setup import MAX_BYTES, PhoneSetup, welcome_open
from app.services.phone.setup_found import FolderFinder, FoundFolder, PlexHere, kind_of, scan_root
from app.services.settings import SettingsService

NOW = datetime(2026, 12, 9, 12, 0, tzinfo=UTC)


def phone(manager: bool = True) -> PairedPhone:
    return PairedPhone(id="d1", name="This PC", token_hash="h", profile_id=1, paired_at=NOW, manager=manager)


def request(
    method: str,
    path: str,
    body: dict[str, Any] | None = None,
    *,
    query: dict[str, str] | None = None,
    manager: bool = True,
) -> Request:
    return Request(method, path, query or {}, body or {}, phone(manager))


class FakeRules:
    def __init__(self, settings: Any) -> None:
        self._settings = settings
        self.rules = tuple(rules_from_settings(settings.current))
        self.saved: list[tuple[Any, dict[str, Any]]] = []

    @property
    def current(self) -> tuple[Any, ...]:
        return self.rules

    @property
    def airgrabber_rule(self) -> Any:
        rule = next(rule for rule in self.rules if rule.airgrabber)
        return rule.model_copy(update={"on": self._settings.current.airgrabber_on})

    async def save(self, rules: Any, changes: dict[str, Any]) -> tuple[Any, ...]:
        self.saved.append((rules, dict(changes)))
        self._settings.current = self._settings.current.model_copy(update=changes)
        if rules is not None:
            self.rules = tuple(rules)
        return self.rules


class FakeForge:
    def __init__(self, ready: bool = True) -> None:
        settings = SimpleNamespace(current=ForgeSettings())
        self.ready = ready
        self.started = 0
        self.services: Any = None
        self._made = SimpleNamespace(settings=settings, rules=FakeRules(settings))
        if ready:
            self.services = self._made

    async def start(self) -> Any:
        self.started += 1
        self.services = self._made
        return self.services


class SetupCase(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.db = await Database.open(self.root / "library.db")
        self.addAsyncCleanup(self.db.close)
        self.settings = await SettingsService.load(self.db.settings)
        self.notices = Notices()
        self.forge = FakeForge()
        self.roots: list[tuple[str, Any]] = []
        self.registry: str | None = None
        self.plex_answers = False

        async def answers() -> bool:
            return self.plex_answers

        self.torrent_answer: dict[str, Any] = {"state": "missing", "program": None}

        async def torrent() -> dict[str, Any]:
            return self.torrent_answer

        self.finder = FolderFinder(roots=lambda: self.roots, timeout_s=2.0)
        self.page = PhoneSetup(
            self.settings,
            changed=self.notices.post_setup_changed,
            forge=self.forge,  # type: ignore[arg-type]
            finder=self.finder,
            plex_here=PlexHere(registry=lambda: self.registry, answers=answers),
            plex_signed_in=lambda: False,
            has_library=lambda: False,
            phone_on=lambda: True,
            torrent=torrent,
        )
        self.routes = self.page.routes()

    async def ask(
        self,
        method: str,
        path: str,
        body: dict[str, Any] | None = None,
        *,
        query: dict[str, str] | None = None,
        manager: bool = True,
    ) -> Reply:
        return await self.routes[(method, path)](request(method, path, body, query=query, manager=manager))

    def kinds(self) -> list[str]:
        return [notice.kind for notice in self.notices.after(0)]


class PlaceTests(SetupCase):
    async def test_nothing_yet(self) -> None:
        reply = await self.ask("GET", "/v1/setup")
        self.assertEqual(reply.status, 200)
        self.assertEqual(reply.body, {"step": None, "answers": {}, "skipped": [], "done": False})
        self.assertEqual(self.page.hello(phone()), {"needed": True, "step": None, "done": False})

    async def test_a_patch_merges_and_a_null_takes_an_answer_out(self) -> None:
        await self.ask("PATCH", "/v1/setup", {"step": "library", "answers": {"library": "plex", "away": True}})
        reply = await self.ask("PATCH", "/v1/setup", {"answers": {"movies": "D:\\Films", "away": None}})
        self.assertEqual(reply.body["answers"], {"library": "plex", "movies": "D:\\Films"})
        self.assertEqual(reply.body["step"], "library")  # left as it was
        reply = await self.ask("PATCH", "/v1/setup", {"skipped": ["tmdb", "away", "tmdb"]})
        self.assertEqual(reply.body["skipped"], ["tmdb", "away"])
        self.assertEqual(self.kinds(), ["setup_changed"] * 3)  # no values in the notice

    async def test_an_install_with_a_library_isnt_asked_unless_the_conversation_began(self) -> None:
        library = [False]
        self.page._has_library = lambda: library[0]
        self.assertTrue(self.page.hello(phone())["needed"])  # a new PC, no library
        library[0] = True  # an upgrading user with Plex who never saw the conversation
        self.assertFalse(self.page.hello(phone())["needed"])
        await self.ask("PATCH", "/v1/setup", {"step": "sorting"})  # the conversation was begun, then closed
        self.assertTrue(self.page.hello(phone())["needed"])
        await self.ask("PATCH", "/v1/setup", {"done": True})
        self.assertFalse(self.page.hello(phone())["needed"])
        library[0] = False
        self.assertFalse(self.page.hello(phone())["needed"])  # done is done

    async def test_done_null_leaves_it_as_it_is(self) -> None:
        await self.ask("PATCH", "/v1/setup", {"done": True})
        reply = await self.ask("PATCH", "/v1/setup", {"step": "away", "done": None})
        self.assertEqual((reply.status, reply.body["done"], reply.body["step"]), (200, True, "away"))
        self.assertTrue(self.settings.current.setup_done)

    async def test_it_survives_a_restart_and_the_hello_follows_it(self) -> None:
        await self.ask("PATCH", "/v1/setup", {"step": "sorting"})
        again = await SettingsService.load(self.db.settings)
        self.assertEqual(json.loads(again.current.setup_state)["step"], "sorting")
        self.assertEqual(self.page.hello(phone()), {"needed": True, "step": "sorting", "done": False})

    async def test_closing_never_marks_it_done_only_done_true_does(self) -> None:
        await self.ask("PATCH", "/v1/setup", {"step": "finish"})
        self.assertFalse(self.settings.current.setup_done)
        reply = await self.ask("PATCH", "/v1/setup", {"done": True})
        self.assertTrue(reply.body["done"])
        self.assertTrue(self.settings.current.setup_done)
        self.assertEqual(self.page.hello(phone())["needed"], False)
        reply = await self.ask("PATCH", "/v1/setup", {"done": False})  # reopened
        self.assertFalse(reply.body["done"])

    async def test_a_put_replaces_what_it_names_and_empties_the_rest(self) -> None:
        await self.ask("PATCH", "/v1/setup", {"step": "a", "answers": {"x": "1"}, "skipped": ["b"]})
        reply = await self.ask("PUT", "/v1/setup", {"step": "c", "answers": {"y": 2}})
        self.assertEqual(reply.body, {"step": "c", "answers": {"y": 2}, "skipped": [], "done": False})

    async def test_what_makes_no_sense_is_refused_and_nothing_stored(self) -> None:
        before = self.settings.current.setup_state
        bodies: list[dict[str, Any]] = [
            {},
            {"nope": 1},
            {"step": "Not An Id"},
            {"step": 3},
            {"answers": []},
            {"answers": {"Bad Key": "x"}},
            {"answers": {"k": {"nested": 1}}},
            {"answers": {"k": "x" * 201}},
            {"answers": {"k": ["a"] * 21}},
            {"skipped": "tmdb"},
            {"skipped": ["Not An Id"]},
            {"done": "yes"},
            {"answers": {f"k{n}": "x" * 190 for n in range(30)}},  # over 4 KB together
        ]
        for body in bodies:
            with self.subTest(body=str(body)[:40]):
                self.assertEqual((await self.ask("PATCH", "/v1/setup", body)).status, 400)
        self.assertEqual(self.settings.current.setup_state, before)
        self.assertLess(MAX_BYTES, 30 * 190)

    async def test_managers_only_and_never_logged(self) -> None:
        for method, path in (("GET", "/v1/setup"), ("PATCH", "/v1/setup"), ("GET", "/v1/setup/detect")):
            reply = await self.ask(method, path, {"step": "a"}, manager=False)
            self.assertEqual(reply.body["error"], "not_manager")
        with self.assertLogs(level=logging.INFO) as logged:
            await self.ask("PATCH", "/v1/setup", {"answers": {"movies": "D:\\SecretFilms"}})
        self.assertNotIn("SecretFilms", "\n".join(logged.output))

    async def test_a_stored_state_that_is_garbage_reads_as_empty(self) -> None:
        await self.settings.update(setup_state="{not json")
        self.assertEqual((await self.ask("GET", "/v1/setup")).body["answers"], {})


class DetectTests(SetupCase):
    async def test_what_is_here(self) -> None:
        self.registry = "Living room"
        await self.settings.update(series_folders=("D:\\Series",))
        body = (await self.ask("GET", "/v1/setup/detect")).body
        self.assertEqual(body["plex_local"], {"found": True, "name": "Living room"})
        self.assertEqual(body["torrent"], {"state": "missing", "program": None})
        self.assertEqual(
            (body["plex_signed_in"], body["has_library"], body["folders_set"], body["phone_connection"]),
            (False, False, True, True),
        )
        self.assertFalse(body["tmdb_key"])
        self.assertIn("windows", body)
        self.assertIn("in_image", body)

    async def test_plex_by_its_port_when_the_registry_has_nothing(self) -> None:
        self.plex_answers = True
        body = (await self.ask("GET", "/v1/setup/detect")).body
        self.assertEqual(body["plex_local"], {"found": True, "name": None})
        self.plex_answers = False
        body = (await self.ask("GET", "/v1/setup/detect")).body
        self.assertEqual(body["plex_local"], {"found": False, "name": None})

    async def test_a_registry_key_without_a_name_is_still_plex(self) -> None:
        self.registry = ""
        self.assertEqual(
            (await self.ask("GET", "/v1/setup/detect")).body["plex_local"], {"found": True, "name": None}
        )

    async def test_a_torrent_check_that_fails_is_null_not_an_error(self) -> None:
        async def fails() -> dict[str, Any]:
            raise OSError("winget")

        self.page._torrent = fails
        self.assertIsNone((await self.ask("GET", "/v1/setup/detect")).body["torrent"])


class FoundTests(SetupCase):
    def make_drive(self) -> Path:
        drive = self.root / "D"
        for name in ("Films", "Series", "Downloads", "Photos", "Windows", "Media/Movies", "Media/Misc"):
            (drive / name).mkdir(parents=True)
        for n in range(3):
            (drive / "Films" / f"film{n}.mkv").touch()
        (drive / "Photos" / "Series").mkdir()  # two levels down: found as well
        (drive / "Windows" / "Films").mkdir()  # Windows' own folder: never looked into
        return drive

    async def test_names_say_what_a_folder_holds(self) -> None:
        for name, kind in (("Films", "films"), ("movies", "films"), ("TV Shows", "series"), ("Series", "series"),
                           ("Downloads", "downloads"), ("Media", "unknown"), ("Holidays", None)):
            self.assertEqual(kind_of(name), kind, name)

    async def test_two_levels_down_a_drive_and_a_count_hint(self) -> None:
        drive = self.make_drive()
        self.roots = [(str(drive), "local")]
        folders = (await self.ask("GET", "/v1/setup/found", query={"what": "folders"})).body["folders"]
        by_path = {Path(one["path"]).relative_to(drive).as_posix(): one for one in folders}
        self.assertEqual(
            set(by_path),
            {"Films", "Series", "Downloads", "Media", "Media/Movies", "Photos/Series"},
        )
        self.assertEqual(by_path["Films"]["kind"], "films")
        self.assertEqual(by_path["Films"]["count_hint"], 3)
        self.assertEqual((by_path["Films"]["location"], by_path["Films"]["reachable"]), ("local", True))
        self.assertEqual(by_path["Media"]["kind"], "unknown")
        self.assertEqual(by_path["Media/Movies"]["kind"], "films")
        self.assertNotIn("plex_local", (await self.ask("GET", "/v1/setup/found", query={"what": "folders"})).body)

    async def test_those_that_say_what_they_hold_come_first(self) -> None:
        self.roots = [(str(self.make_drive()), "local")]
        kinds = [one["kind"] for one in (await self.ask("GET", "/v1/setup/found")).body["folders"]]
        self.assertEqual(kinds, sorted(kinds, key=lambda k: (k == "unknown", k == "downloads")))

    async def test_a_share_that_is_asleep_is_not_reachable_and_never_a_wait(self) -> None:
        import time

        def asleep(root: str, location: Any) -> list[FoundFolder]:
            time.sleep(1.0)
            return []

        self.finder = FolderFinder(roots=lambda: [("Z:\\", "mapped"), ("C:\\", "local")], scan=asleep, timeout_s=0.1)
        self.page = PhoneSetup(self.settings, finder=self.finder)
        folders = (await self.page._found(request("GET", "/v1/setup/found", query={"what": "folders"}))).body["folders"]
        self.assertEqual(
            folders,
            [{"path": "Z:\\", "kind": "unknown", "count_hint": None, "location": "mapped", "reachable": False}],
        )  # a local drive that doesn't answer is just left out

    async def test_a_drive_that_cant_be_read_is_left_out(self) -> None:
        self.roots = [(str(self.root / "nowhere"), "local")]
        self.assertEqual((await self.ask("GET", "/v1/setup/found", query={"what": "folders"})).body["folders"], [])

    async def test_plex_alone(self) -> None:
        self.registry = "Den"
        body = (await self.ask("GET", "/v1/setup/found", query={"what": "plex"})).body
        self.assertEqual(body, {"plex_local": {"found": True, "name": "Den"}})

    async def test_something_else_is_a_bad_request(self) -> None:
        self.assertEqual((await self.ask("GET", "/v1/setup/found", query={"what": "files"})).status, 400)

    async def test_a_scan_never_writes(self) -> None:
        drive = self.make_drive()
        before = sorted(p.relative_to(drive).as_posix() for p in drive.rglob("*"))
        scan_root(str(drive), "local")
        self.assertEqual(sorted(p.relative_to(drive).as_posix() for p in drive.rglob("*")), before)

    async def test_the_log_never_gets_a_path(self) -> None:
        self.roots = [(str(self.make_drive()), "local")]
        with self.assertLogs(level=logging.INFO) as logged:
            await self.ask("GET", "/v1/setup/found")
        self.assertNotIn("Films", "\n".join(logged.output))


class SortingTests(SetupCase):
    async def test_a_mode_without_a_folder_is_refused_with_a_sentence(self) -> None:
        reply = await self.ask("POST", "/v1/setup/sorting", {"mode": "auto"})
        self.assertEqual((reply.status, reply.body["error"]), (409, "rule_refused"))
        self.assertTrue(reply.body["message"])
        self.assertEqual(self.forge.services.rules.saved, [])

    async def test_automatic_asks_each_time_and_leave_alone(self) -> None:
        rules = self.forge.services.rules
        settings = self.forge.services.settings
        settings.current = settings.current.model_copy(update={"series_folder": "D:\\Series"})
        auto = await self.ask("POST", "/v1/setup/sorting", {"mode": "auto"})
        self.assertEqual((auto.status, auto.body["mode"]), (200, "auto"))
        self.assertEqual(rules.saved[-1][1], {"use_airgrabber_downloads": True, "automatic": "on"})
        self.assertTrue(auto.body["watching"])
        manual = await self.ask("POST", "/v1/setup/sorting", {"mode": "manual"})
        self.assertEqual(manual.body["mode"], "manual")
        off = await self.ask("POST", "/v1/setup/sorting", {"mode": "off"})
        self.assertEqual(off.body["mode"], "off")
        self.assertEqual(rules.saved[-1], (None, {"use_airgrabber_downloads": False}))  # the other rules stay
        self.assertEqual((await self.ask("GET", "/v1/setup/sorting")).body["mode"], "off")

    async def test_leaving_it_alone_needs_no_folder(self) -> None:
        self.assertEqual((await self.ask("POST", "/v1/setup/sorting", {"mode": "off"})).status, 200)

    async def test_what_makes_no_sense(self) -> None:
        for body in ({}, {"mode": "sometimes"}, {"mode": "auto", "x": 1}):
            self.assertEqual((await self.ask("POST", "/v1/setup/sorting", body)).status, 400)

    async def test_forge_is_started_when_needed_and_a_failed_start_says_so(self) -> None:
        self.forge = FakeForge(ready=False)
        self.page._forge = self.forge  # type: ignore[assignment]
        reply = await self.ask("GET", "/v1/setup/sorting")
        self.assertEqual((reply.status, self.forge.started), (200, 1))
        failing = FakeForge(ready=False)

        async def nothing() -> None:
            return None

        failing.start = nothing  # type: ignore[method-assign]
        self.page._forge = failing  # type: ignore[assignment]
        self.assertEqual((await self.ask("GET", "/v1/setup/sorting")).body["error"], "forge_starting")


if __name__ == "__main__":
    unittest.main()


class WelcomeOpenTests(unittest.TestCase):
    def test_open_while_a_place_is_kept_and_it_is_not_done(self) -> None:
        kept = '{"step":"plex_libs","answers":{},"skipped":[]}'
        self.assertFalse(welcome_open(Settings()))
        self.assertTrue(welcome_open(Settings(setup_state=kept)))
        self.assertTrue(welcome_open(Settings(setup_state='{"answers":{"lang":"nl"}}')))
        self.assertFalse(welcome_open(Settings(setup_state=kept, setup_done=True)))
