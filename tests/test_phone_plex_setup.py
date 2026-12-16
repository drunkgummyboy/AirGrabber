"""Settings in the app, page 1: Plex (`/v1/plex…`, app/services/phone/plex_setup.py), against a
fake PlexService; and over the real phone server, where it answers without a library."""

from __future__ import annotations

import asyncio
import logging
import tempfile
import unittest
from unittest import mock
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from app.config import AppPaths
from app.models import PairedPhone
from app.models.plex import (
    PlexCounts,
    PlexLibrary,
    PlexPin,
    PlexProblem,
    PlexServer,
    PlexStatus,
)
from app.services.notices import Notices
from app.services.phone.plex_setup import LINK_URL, PhonePlex
from app.services.phone.server import Reply, Request
from app.services.phone.service import PhoneService
from app.services import Services
from app.services.plex import PlexError, PlexUnreachable
from tests.test_phone_service import HOME, ServiceCase

NOW = datetime(2026, 11, 29, 13, 0, tzinfo=UTC)
CODE = "AB12"
TOKEN = "account-token-secret"
LIVING = PlexServer(machine_id="abc123", name="Living room")
MUMS = PlexServer(machine_id="def456", name="Mum's Plex", owned=False)
SHOWS = PlexLibrary(key="1", title="TV Shows", kind="show")
FILMS = PlexLibrary(key="2", title="Films", kind="movie", on=False)


def phone(manager: bool = True) -> PairedPhone:
    return PairedPhone(
        id="dev1", name="Tablet", token_hash="h", profile_id=1, paired_at=NOW, manager=manager
    )


def request(
    method: str,
    path: str,
    body: dict[str, Any] | None = None,
    *,
    manager: bool = True,
    query: dict[str, str] | None = None,
) -> Request:
    return Request(method, path, query or {}, body or {}, phone(manager))


class FakePlex:
    """PlexService's part the page uses. `gate`: what `wait_for_pin`, `check`, `choose_server`
    and `set_library` wait on after their first status change (the test opens it)."""

    def __init__(self) -> None:
        self.connected = False
        self.server: PlexServer | None = None
        self.servers: tuple[PlexServer, ...] = ()
        self.libraries: tuple[PlexLibrary, ...] = ()
        self.problem: PlexProblem | None = None
        self.checking = False
        self.counts = PlexCounts()
        self.pin_error: Exception | None = None
        self.pins = 0
        self.entered: asyncio.Future[bool] = asyncio.get_running_loop().create_future()
        self.gate = asyncio.Event()
        self.calls: list[tuple[str, Any]] = []
        self.listeners: list[Callable[[], None]] = []
        self.places: list[tuple[str, str]] = []

    async def locations(self) -> list[tuple[str, str]]:
        return list(self.places)

    def _notify(self) -> None:
        for listener in list(self.listeners):
            listener()

    def subscribe(self, listener: Callable[[], None]) -> Callable[[], None]:
        self.listeners.append(listener)
        return lambda: self.listeners.remove(listener)

    async def status(self) -> PlexStatus:
        return PlexStatus(
            connected=self.connected,
            server=self.server,
            servers=self.servers,
            libraries=self.libraries,
            counts=self.counts,
            problem=self.problem if self.connected else None,
            checking=self.checking,
        )

    async def new_pin(self) -> PlexPin:
        if self.pin_error is not None:
            raise self.pin_error
        self.pins += 1
        return PlexPin(id=self.pins, code=CODE, expires_at=NOW + timedelta(minutes=15))

    async def wait_for_pin(self, pin: PlexPin) -> bool:
        self.calls.append(("wait", pin.id))
        entered = await self.entered
        if entered:
            self.connected = True
            self._notify()
        return entered

    async def check(self, *, again: bool = False) -> None:
        self.calls.append(("check", again))
        self.checking = True
        self._notify()
        await self.gate.wait()
        self.checking = False
        self.servers = (LIVING, MUMS)
        self.server = self.server or LIVING
        self.libraries = (SHOWS, FILMS)
        self._notify()

    async def choose_server(self, machine_id: str) -> None:
        self.calls.append(("server", machine_id))
        self.server = next(s for s in self.servers if s.machine_id == machine_id)
        self._notify()
        await self.check(again=True)

    async def set_library(self, key: str, on: bool) -> None:
        self.calls.append(("library", (key, on)))
        self.libraries = tuple(
            library.model_copy(update={"on": on}) if library.key == key else library
            for library in self.libraries
        )
        self._notify()
        await self.check(again=True)

    async def count_all(self) -> None:
        self.calls.append(("all", None))
        self.libraries = tuple(
            library.model_copy(update={"on": True}) for library in self.libraries
        )
        self._notify()
        await self.check(again=True)

    async def disconnect(self) -> None:
        self.calls.append(("disconnect", None))
        self.connected = False
        self.server = None
        self.servers = ()
        self.libraries = ()
        self._notify()


class PageCase(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.plex = FakePlex()
        self.notices = Notices()
        self.welcoming = False
        self.page = PhonePlex(
            self.plex, changed=self.notices.post_plex_changed, now=lambda: NOW,
            welcoming=lambda: self.welcoming,
        )
        self.addAsyncCleanup(self.page.aclose)
        self.routes = self.page.routes()

    async def ask(
        self,
        method: str,
        path: str,
        body: dict[str, Any] | None = None,
        *,
        manager: bool = True,
        query: dict[str, str] | None = None,
    ) -> Reply:
        handler = self.routes[(method, path)]
        return await handler(request(method, path, body, manager=manager, query=query))

    def kinds(self) -> list[str]:
        return [notice.kind for notice in self.notices.after(0)]

    async def settle(self) -> None:
        for _ in range(5):
            await asyncio.sleep(0)

    async def signed_in(self) -> None:
        """Signed in and the first check done: two servers, two libraries."""
        await self.ask("POST", "/v1/plex/pin")
        self.plex.entered.set_result(True)
        self.plex.gate.set()
        await self.settle()
        self.plex.gate.clear()
        self.plex.calls.clear()


class ReadTests(PageCase):
    async def test_not_connected(self) -> None:
        reply = await self.ask("GET", "/v1/plex", manager=False)
        self.assertEqual(reply.status, 200)
        self.assertEqual(
            reply.body,
            {
                "connected": False,
                "server": None,
                "servers": [],
                "libraries": [],
                "counts": {
                    "episodes": 0,
                    "shows": 0,
                    "films": 0,
                    "unmatched_shows": 0,
                    "checked_at": None,
                },
                "problem": None,
                "checking": False,
                "signing_in": None,
            },
        )

    async def test_connected_any_device_reads_it(self) -> None:
        await self.signed_in()
        self.plex.counts = PlexCounts(
            episodes=1234, shows=56, films=789, unmatched_shows=3, checked_at=NOW
        )
        self.plex.problem = PlexProblem.UNREACHABLE
        reply = await self.ask("GET", "/v1/plex", manager=False)
        self.assertEqual(reply.status, 200)
        body = reply.body
        self.assertEqual(body["server"], {"id": "abc123", "name": "Living room"})
        self.assertEqual(
            body["servers"],
            [
                {"id": "abc123", "name": "Living room", "owned": True},
                {"id": "def456", "name": "Mum's Plex", "owned": False},
            ],
        )
        self.assertEqual(
            body["libraries"],
            [
                {"key": "1", "title": "TV Shows", "kind": "show", "on": True, "locations": []},
                {"key": "2", "title": "Films", "kind": "movie", "on": False, "locations": []},
            ],
        )
        self.assertEqual(body["counts"]["episodes"], 1234)
        self.assertEqual(
            datetime.fromisoformat(body["counts"]["checked_at"]), NOW
        )  # local time with its offset
        self.assertEqual(body["problem"], "unreachable")
        self.assertIs(body["checking"], False)
        self.assertNotIn(TOKEN, repr(body))


class LocationsTests(PageCase):
    """Each library's folders as this PC sees them (contract part 39, S4)."""

    async def test_a_library_folder_that_is_here_and_one_that_is_not(self) -> None:
        import tempfile

        with tempfile.TemporaryDirectory() as here:
            self.plex.places = [("1", here), ("2", "/volume1/not/here/at/all")]
            await self.signed_in()
            libraries = (await self.ask("GET", "/v1/plex")).body["libraries"]
        self.assertEqual(libraries[0]["locations"], [{"path": here, "pc_path": here, "reachable": True}])
        self.assertEqual(
            libraries[1]["locations"],
            [{"path": "/volume1/not/here/at/all", "pc_path": None, "reachable": False}],
        )

    async def test_a_server_folder_is_mapped_through_the_folders_this_pc_knows(self) -> None:
        import tempfile
        from pathlib import Path

        with tempfile.TemporaryDirectory() as root:
            films = Path(root) / "Multimedia" / "Films"
            films.mkdir(parents=True)
            self.page = PhonePlex(
                self.plex, known_folders=lambda: [str(films)], now=lambda: NOW
            )
            self.addAsyncCleanup(self.page.aclose)
            self.routes = self.page.routes()
            self.plex.places = [("2", "/volume9/Multimedia/Films")]
            await self.signed_in()
            [where] = (await self.ask("GET", "/v1/plex")).body["libraries"][1]["locations"]
        self.assertEqual(where["path"], "/volume9/Multimedia/Films")
        self.assertEqual((where["pc_path"], where["reachable"]), (str(films), True))

    async def test_a_network_path_a_server_names_is_never_probed(self) -> None:
        """A Plex server could name a share on another machine: asking Windows if it exists would sign in there."""
        self.plex.places = [
            ("1", r"\\attacker\share\Films"),
            ("2", "//attacker/share/Films"),
            ("1", r"\\?\UNC\a\b"),
            ("2", r"\/attacker/share"),  # Windows reads these as shares too
            ("1", r"/\attacker\share"),
            ("2", "relative/folder"),
            ("1", r"\??\UNC\attacker\share"),  # NT and device prefixes
            ("2", "/??/UNC/attacker/share"),
            ("1", r"\.\UNC\attacker\share"),
        ]
        await self.signed_in()
        with mock.patch("app.services.phone.setup_found.os.path.isdir") as probe:
            body = (await self.ask("GET", "/v1/plex")).body
        probe.assert_not_called()
        places = [one for library in body["libraries"] for one in library["locations"]]
        self.assertEqual(len(places), 9)
        self.assertTrue(all(one["reachable"] is False and one["pc_path"] is None for one in places))

    async def test_a_plex_that_does_not_answer_leaves_them_empty(self) -> None:
        async def fails() -> list[tuple[str, str]]:
            raise PlexError("down")

        self.plex.locations = fails  # type: ignore[method-assign]
        await self.signed_in()
        body = (await self.ask("GET", "/v1/plex")).body
        self.assertEqual([one["locations"] for one in body["libraries"]], [[], []])


class SignInTests(PageCase):
    async def test_a_code_then_the_wait_on_this_side(self) -> None:
        reply = await self.ask("POST", "/v1/plex/pin")
        self.assertEqual(reply.status, 200)
        self.assertEqual(reply.body["code"], CODE)
        self.assertEqual(reply.body["link"], LINK_URL)
        self.assertEqual(reply.body["expires_in_s"], 15 * 60)
        self.assertEqual(datetime.fromisoformat(reply.body["expires_at"]), NOW + timedelta(minutes=15))
        await self.settle()
        page = (await self.ask("GET", "/v1/plex")).body
        self.assertEqual(page["signing_in"], reply.body)
        self.assertEqual(self.plex.calls, [("wait", 1)])

    async def test_entered_signs_in_and_starts_the_first_check(self) -> None:
        await self.ask("POST", "/v1/plex/pin")
        self.plex.entered.set_result(True)
        await self.settle()
        page = (await self.ask("GET", "/v1/plex")).body
        self.assertIs(page["connected"], True)
        self.assertIsNone(page["signing_in"])
        self.assertIs(page["checking"], True)
        self.assertEqual(self.kinds(), ["plex_changed"])
        self.plex.gate.set()
        await self.settle()
        page = (await self.ask("GET", "/v1/plex")).body
        self.assertIs(page["checking"], False)
        self.assertEqual(page["server"]["id"], "abc123")
        self.assertEqual(self.kinds(), ["plex_changed", "plex_changed"])

    async def test_expired_says_so_and_stays_signed_out(self) -> None:
        await self.ask("POST", "/v1/plex/pin")
        self.plex.entered.set_result(False)
        await self.settle()
        page = (await self.ask("GET", "/v1/plex")).body
        self.assertIs(page["connected"], False)
        self.assertIsNone(page["signing_in"])
        self.assertEqual(self.kinds(), ["plex_changed"])

    async def test_a_new_code_cancels_the_wait_for_the_one_before(self) -> None:
        await self.ask("POST", "/v1/plex/pin")
        await self.settle()
        self.plex.entered = asyncio.get_running_loop().create_future()  # the first one's is gone
        reply = await self.ask("POST", "/v1/plex/pin")
        await self.settle()
        self.assertEqual(self.plex.calls, [("wait", 1), ("wait", 2)])
        page = (await self.ask("GET", "/v1/plex")).body
        self.assertEqual(page["signing_in"], reply.body)

    async def test_cancel_stops_waiting(self) -> None:
        await self.ask("POST", "/v1/plex/pin")
        await self.settle()
        reply = await self.ask("DELETE", "/v1/plex/pin")
        self.assertEqual((reply.status, reply.body), (200, {}))
        page = (await self.ask("GET", "/v1/plex")).body
        self.assertIsNone(page["signing_in"])
        self.assertEqual(self.kinds(), [])

    async def test_plex_tv_away_is_502(self) -> None:
        self.plex.pin_error = PlexUnreachable("Plex didn't answer (new pin)")
        reply = await self.ask("POST", "/v1/plex/pin")
        self.assertEqual(reply.status, 502)
        self.assertEqual(reply.body["error"], "plex_unreachable")
        self.assertTrue(reply.body["message"])

    async def test_logs_never_hold_the_code(self) -> None:
        with self.assertLogs("app.services.phone.plex_setup", logging.INFO) as logs:
            await self.ask("POST", "/v1/plex/pin")
        self.assertNotIn(CODE, "\n".join(logs.output))


class ManagerOnlyTests(PageCase):
    async def test_every_change_is_for_a_manager(self) -> None:
        changes: list[tuple[str, str, dict[str, Any], dict[str, str] | None]] = [
            ("POST", "/v1/plex/pin", {}, None),
            ("DELETE", "/v1/plex/pin", {}, None),
            ("PUT", "/v1/plex/server", {"id": "abc123"}, None),
            ("PUT", "/v1/plex/libraries/{key}", {"on": False}, {"key": "1"}),
            ("POST", "/v1/plex/check", {}, None),
            ("DELETE", "/v1/plex", {}, None),
        ]
        for method, path, body, query in changes:
            with self.subTest(path=path, method=method):
                reply = await self.ask(method, path, body, manager=False, query=query)
                self.assertEqual(reply.status, 403)
                self.assertEqual(reply.body["error"], "not_manager")
        self.assertEqual(self.plex.calls, [])
        self.assertEqual(self.plex.pins, 0)


class ServerAndLibraryTests(PageCase):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        await self.signed_in()
        self.notices = Notices()  # only what follows
        self.page._changed = self.notices.post_plex_changed

    async def test_choosing_a_server_answers_once_it_has_begun(self) -> None:
        reply = await self.ask("PUT", "/v1/plex/server", {"id": "def456"})
        self.assertEqual(reply.status, 200)
        self.assertEqual(reply.body["server"], {"id": "def456", "name": "Mum's Plex"})
        self.assertEqual(self.plex.calls[0], ("server", "def456"))
        self.assertEqual(self.kinds(), [])  # the check is still running
        self.plex.gate.set()
        await self.settle()
        self.assertEqual(self.kinds(), ["plex_changed"])

    async def test_a_server_not_listed_is_404(self) -> None:
        reply = await self.ask("PUT", "/v1/plex/server", {"id": "elsewhere"})
        self.assertEqual(reply.status, 404)
        self.assertEqual(reply.body["error"], "not_found")
        self.assertEqual(self.plex.calls, [])

    async def test_a_server_without_an_id_is_400(self) -> None:
        for body in ({}, {"id": 5}, {"id": ""}):
            with self.subTest(body=body):
                reply = await self.ask("PUT", "/v1/plex/server", body)
                self.assertEqual(reply.status, 400)

    async def test_ticking_a_library(self) -> None:
        reply = await self.ask(
            "PUT", "/v1/plex/libraries/{key}", {"on": True}, query={"key": "2"}
        )
        self.assertEqual(reply.status, 200)
        self.assertIs(reply.body["checking"], True)
        self.assertEqual(reply.body["libraries"][1]["on"], True)
        self.assertEqual(self.plex.calls[0], ("library", ("2", True)))

    async def test_a_library_strictly_true_or_false_and_known(self) -> None:
        for body, key, status in (({"on": 1}, "1", 400), ({}, "1", 400), ({"on": True}, "9", 404)):
            with self.subTest(body=body, key=key):
                reply = await self.ask(
                    "PUT", "/v1/plex/libraries/{key}", body, query={"key": key}
                )
                self.assertEqual(reply.status, status)
        self.assertEqual(self.plex.calls, [])

    async def switch_films_on_then(self, key: str) -> Reply:
        """Both libraries on, then `key` switched off."""
        for library, on in (("2", True), (key, False)):
            reply = await self.ask(
                "PUT", "/v1/plex/libraries/{key}", {"on": on}, query={"key": library}
            )
            self.plex.gate.set()
            await self.settle()
            self.plex.gate.clear()
        return reply

    async def test_the_welcome_never_switches_every_library_off(self) -> None:
        self.welcoming = True
        await self.switch_films_on_then("2")  # one stays on: as asked
        self.assertEqual([lib.on for lib in self.plex.libraries], [True, False])
        self.plex.calls.clear()
        with self.assertLogs("app.services.phone.plex_setup", "INFO"):
            reply = await self.ask(
                "PUT", "/v1/plex/libraries/{key}", {"on": False}, query={"key": "1"}
            )
        self.assertEqual(reply.status, 200)
        self.assertEqual([one["on"] for one in reply.body["libraries"]], [True, True])
        self.assertEqual(self.plex.calls[0], ("all", None))
        self.assertNotIn(("library", ("1", False)), self.plex.calls)

    async def test_after_the_welcome_every_library_may_be_off(self) -> None:
        await self.switch_films_on_then("2")
        await self.ask("PUT", "/v1/plex/libraries/{key}", {"on": False}, query={"key": "1"})
        self.assertEqual([lib.on for lib in self.plex.libraries], [False, False])

    async def test_check_now(self) -> None:
        reply = await self.ask("POST", "/v1/plex/check")
        self.assertEqual(reply.status, 200)
        self.assertIs(reply.body["checking"], True)
        self.plex.gate.set()
        await self.settle()
        self.assertEqual(self.kinds(), ["plex_changed"])

    async def test_disconnect(self) -> None:
        reply = await self.ask("DELETE", "/v1/plex")
        self.assertEqual(reply.status, 200)
        self.assertIs(reply.body["connected"], False)
        self.assertEqual(reply.body["servers"], [])
        self.assertEqual(self.kinds(), ["plex_changed"])


class NotConnectedTests(PageCase):
    async def test_changes_that_need_plex_are_409(self) -> None:
        for method, path, body, query in (
            ("POST", "/v1/plex/check", {}, None),
            ("PUT", "/v1/plex/server", {"id": "abc123"}, None),
            ("PUT", "/v1/plex/libraries/{key}", {"on": True}, {"key": "1"}),
        ):
            with self.subTest(path=path):
                reply = await self.ask(method, path, body, query=query)
                self.assertEqual(reply.status, 409)
                self.assertEqual(reply.body["error"], "no_plex")
        self.assertEqual(self.plex.calls, [])


class CloseTests(PageCase):
    async def test_aclose_stops_the_wait_and_the_work(self) -> None:
        await self.ask("POST", "/v1/plex/pin")
        await self.settle()
        await self.page.aclose()
        page = (await self.ask("GET", "/v1/plex")).body
        self.assertIsNone(page["signing_in"])


class OverTheServerTests(ServiceCase):
    """Wired as the app wires it (`library_free_routes`): it answers on a PC with no library."""

    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        self.plex = FakePlex()
        self.page = PhonePlex(self.plex)
        self.addAsyncCleanup(self.page.aclose)
        self.service = PhoneService(
            self.settings,
            self.paths,
            self.profiles,
            routes_factory=dict,
            library_free_routes=self.page.routes,
            port=self.port,
            finder_port=self.finder_port,
            addresses=lambda: [HOME],
            network_check=self.fake_network_check,
        )
        self.addAsyncCleanup(self.service.aclose)
        await self.service.set_on(True)
        # The QR code needs a library; a NAS's first device pairs with its invite instead.
        _, paired = await self.pair("Tablet")
        self.token = paired["token"]
        await self.settings.update(plex_token="")  # no Plex, folders off: no library

    async def test_the_page_and_hello_without_a_library(self) -> None:
        token = self.token
        status, _ = await self.ask("GET", "/v1/coming-up", token=token)
        self.assertEqual(status, 404)  # not wired here; a library route would be 409
        status, body = await self.ask("GET", "/v1/plex", token=token)
        self.assertEqual(status, 200)
        self.assertIs(body["connected"], False)
        status, hello = await self.ask("GET", "/v1/hello", token=token)
        self.assertEqual(status, 200)
        self.assertIs(hello["plex_setup"], True)
        status, body = await self.ask("POST", "/v1/plex/pin", token=token)
        self.assertEqual(status, 200)
        self.assertEqual(body["code"], CODE)

    async def test_not_paired_is_kept_out(self) -> None:
        status, body = await self.ask("GET", "/v1/plex")
        self.assertEqual(status, 401)


class WiringTests(unittest.IsolatedAsyncioTestCase):
    async def test_the_app_offers_the_page_without_a_library(self) -> None:
        asyncio.get_running_loop().slow_callback_duration = 1.0  # httpx loads its CA bundle
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as folder:
            services = await Services.create(AppPaths(Path(folder)))
            try:
                guarded = set(services.phone._routes_factory())
                free = set(services.phone._library_free_routes())
                self.assertFalse(services.phone_plex._welcoming())
                await services.settings.update(setup_state='{"step":"plex_libs"}')
                self.assertTrue(services.phone_plex._welcoming())
            finally:
                await services.aclose()
        pages = set(PhonePlex(FakePlex()).routes()) | {  # and page 2, the search sites
            ("GET", "/v1/search-sites"),
            ("PATCH", "/v1/search-sites"),
            ("POST", "/v1/search-sites/prowlarr-test"),
            ("GET", "/v1/folders"),  # and page 3, the folders
            ("PUT", "/v1/folders/{kind}"),
            ("GET", "/v1/folders/browse"),
            ("GET", "/v1/download-program"),  # and page 4, the download program
            ("PATCH", "/v1/download-program"),
        }
        self.assertLessEqual(pages, free)
        self.assertFalse(pages & guarded)


if __name__ == "__main__":
    unittest.main()
