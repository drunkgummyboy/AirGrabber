"""The desktop app on this PC (docs/docker/2026-11-22-server-design.md, 6a): the handover file
(app/services/phone/this_pc.py), `/v1/pair`'s local code from a loopback peer only, and the
127.0.0.1-only listener while the phone connection is off on an install with the desktop app.

Every file goes to a temporary folder, the registry is a fake reader, and nothing listens on an
address other than 127.0.0.1 (switched on, the server is told to bind every address but binds
127.0.0.1, and the finder is a stand-in)."""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import os
import tempfile
import unittest
from collections.abc import Iterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest import mock

from app.i18n import t
from app.services.phone import this_pc
from app.services.phone.server import LOOPBACK, PhoneServer, Request, is_loopback
from app.services.phone.service import (
    BAD_PAIRING_TEXT,
    CODE_REFUSED_TEXT,
    OFF_TEXT,
    THIS_PC_NAME_TEXT,
    PairingUnavailable,
    PhoneService,
)
from app.services.phone.this_pc import (
    DESKTOP_APP_VALUE,
    FILE_NAME,
    MAX_WRONG,
    REGISTRY_KEY,
    ThisPcHandover,
    desktop_app_installed,
)
from tests.test_phone_service import PLEX, ServiceCase

REFUSED = {"error": "not_paired", "message": t(CODE_REFUSED_TEXT)}


@contextlib.contextmanager
def handover_allowed() -> Iterator[None]:
    """Windows, outside the image, not the Store's Python: where the file is written."""
    env = {key: value for key, value in os.environ.items() if key != "AIRGRABBER_IN_IMAGE"}
    with (
        mock.patch.object(this_pc, "sys", SimpleNamespace(platform="win32")),
        mock.patch.object(this_pc, "store_python", lambda: False),
        mock.patch.dict(os.environ, env, clear=True),
    ):
        yield


def read_file(folder: Path) -> dict[str, Any]:
    data: dict[str, Any] = json.loads((folder / FILE_NAME).read_text(encoding="utf-8"))
    return data


class HandoverFileTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name) / "AirGrabber"
        self.handover = ThisPcHandover(self.folder)
        allowed = handover_allowed()
        allowed.__enter__()
        self.addCleanup(allowed.__exit__, None, None, None)

    async def test_written_with_its_keys_atomically(self) -> None:
        await self.handover.publish("pc-1", 58760, "AB:CD")
        data = read_file(self.folder)
        self.assertEqual(set(data), {"v", "id", "port", "fp", "code", "file_secret"})
        self.assertEqual(
            (data["v"], data["id"], data["port"], data["fp"]), (1, "pc-1", 58760, "AB:CD")
        )
        self.assertGreaterEqual(len(data["code"]), 22)  # token_urlsafe(16): 128 bits
        self.assertEqual([one.name for one in self.folder.iterdir()], [FILE_NAME])  # no .part

    async def test_the_file_mode_secret_lasts_the_run(self) -> None:
        """2026-12-01: the standalone player's file mode; kept when the code changes, a new one per
        start, none once the server stopped."""
        await self.handover.publish("pc-1", 58760, "AB:CD")
        first = read_file(self.folder)
        secret = first["file_secret"]
        self.assertGreaterEqual(len(secret), 22)
        self.assertNotEqual(secret, first["code"])
        self.assertTrue(self.handover.file_secret_ok(secret))
        self.assertFalse(self.handover.file_secret_ok(secret + "x"))
        self.assertTrue(await self.handover.take(first["code"]))  # the code is renewed …
        self.assertEqual(read_file(self.folder)["file_secret"], secret)  # … the secret stays
        await self.handover.publish("pc-1", 58760, "AB:CD")
        self.assertFalse(self.handover.file_secret_ok(secret))  # a new start: a new one
        latest = read_file(self.folder)["file_secret"]
        await self.handover.remove()
        self.assertFalse(self.handover.file_secret_ok(latest))  # stopped: none works

    async def test_each_start_writes_a_new_code(self) -> None:
        await self.handover.publish("pc-1", 58760, "AB:CD")
        first = read_file(self.folder)["code"]
        await self.handover.publish("pc-1", 47760, "AB:CD")
        again = read_file(self.folder)
        self.assertNotEqual(again["code"], first)
        self.assertEqual(again["port"], 47760)
        self.assertFalse(await self.handover.take(first))

    async def test_the_code_works_once_and_is_renewed(self) -> None:
        await self.handover.publish("pc-1", 58760, "AB:CD")
        code = read_file(self.folder)["code"]
        self.assertTrue(await self.handover.take(code))
        renewed = read_file(self.folder)["code"]
        self.assertNotEqual(renewed, code)
        self.assertFalse(await self.handover.take(code))
        self.assertTrue(await self.handover.take(renewed))

    async def test_five_wrong_tries_replace_the_code(self) -> None:
        await self.handover.publish("pc-1", 58760, "AB:CD")
        code = read_file(self.folder)["code"]
        for _ in range(MAX_WRONG - 1):
            self.assertFalse(await self.handover.take("wrong"))
        self.assertEqual(read_file(self.folder)["code"], code)  # four leave it
        self.assertFalse(await self.handover.take("wrong"))
        self.assertNotEqual(read_file(self.folder)["code"], code)
        self.assertFalse(await self.handover.take(code))

    async def test_removed_at_stop_and_a_missing_file_is_fine(self) -> None:
        await self.handover.publish("pc-1", 58760, "AB:CD")
        code = read_file(self.folder)["code"]
        await self.handover.remove()
        self.assertFalse((self.folder / FILE_NAME).exists())
        self.assertFalse(await self.handover.take(code))
        await self.handover.remove()  # nothing there: nothing happens
        await self.handover.publish("pc-1", 58760, "AB:CD")
        (self.folder / FILE_NAME).unlink()
        await self.handover.remove()

    async def test_nothing_secret_is_logged(self) -> None:
        with self.assertLogs("app.services.phone.this_pc", logging.DEBUG) as logs:
            await self.handover.publish("pc-1", 58760, "AB:CD")
            code = read_file(self.folder)["code"]
            for _ in range(MAX_WRONG):
                await self.handover.take("wrong")
            renewed = read_file(self.folder)["code"]
            await self.handover.take(renewed)
            await self.handover.remove()
        said = "\n".join(logs.output)
        for secret in (code, renewed, str(self.folder), "58760"):
            self.assertNotIn(secret, said)


class NotWrittenTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name)

    async def assert_not_written(self) -> None:
        handover = ThisPcHandover(self.folder)
        with self.assertLogs("app.services.phone.this_pc", logging.INFO) as logs:
            await handover.publish("pc-1", 58760, "AB:CD")
            await handover.publish("pc-1", 58760, "AB:CD")  # said once
        self.assertEqual(len(logs.output), 1)
        self.assertIn("isn't written", logs.output[0])
        self.assertNotIn(str(self.folder), logs.output[0])
        self.assertEqual(list(self.folder.iterdir()), [])
        self.assertFalse(await handover.take(""))
        await handover.remove()

    async def test_not_off_windows(self) -> None:
        with handover_allowed(), mock.patch.object(this_pc, "sys", SimpleNamespace(platform="linux")):
            await self.assert_not_written()

    async def test_not_in_the_image(self) -> None:
        with handover_allowed(), mock.patch.dict(os.environ, {"AIRGRABBER_IN_IMAGE": "1"}):
            await self.assert_not_written()

    async def test_not_under_the_store_python(self) -> None:
        with handover_allowed(), mock.patch.object(this_pc, "store_python", lambda: True):
            await self.assert_not_written()

    async def test_the_default_place_is_local_app_data_whatever_the_data_folder(self) -> None:
        with (
            handover_allowed(),
            mock.patch.object(this_pc, "_local_app_data", lambda: self.folder),
            mock.patch.dict(os.environ, {"AIRGRABBER_DATA_DIR": str(self.folder / "elsewhere")}),
        ):
            handover = ThisPcHandover()
            await handover.publish("pc-1", 58760, "AB:CD")
            self.assertEqual(read_file(self.folder / "AirGrabber")["id"], "pc-1")
            await handover.remove()
            self.assertFalse((self.folder / "AirGrabber" / FILE_NAME).exists())


class DesktopAppTests(unittest.TestCase):
    def test_the_registry_value_says_so(self) -> None:
        asked: list[tuple[str, str]] = []

        def reader(value: str | None) -> this_pc.RegistryRead:
            def read(key: str, name: str) -> str | None:
                asked.append((key, name))
                return value

            return read

        with mock.patch.object(this_pc, "sys", SimpleNamespace(platform="win32")):
            self.assertTrue(desktop_app_installed(reader("1")))
            self.assertFalse(desktop_app_installed(reader("")))
            self.assertFalse(desktop_app_installed(reader(None)))
            self.assertFalse(desktop_app_installed())  # tests/__init__.py: the real one finds none
        self.assertEqual(asked[0], (REGISTRY_KEY, DESKTOP_APP_VALUE))
        self.assertEqual(REGISTRY_KEY, r"Software\AirGrabber")

    def test_a_registry_that_refuses_says_no(self) -> None:
        def refuses(key: str, name: str) -> str | None:
            raise PermissionError

        with mock.patch.object(this_pc, "sys", SimpleNamespace(platform="win32")):
            self.assertFalse(desktop_app_installed(refuses))

    def test_never_off_windows(self) -> None:
        with mock.patch.object(this_pc, "sys", SimpleNamespace(platform="linux")):
            self.assertFalse(desktop_app_installed(lambda key, name: "1"))

    def test_loopback_peers(self) -> None:
        for address in ("127.0.0.1", "127.8.9.10", "::1", "::ffff:127.0.0.1"):
            self.assertTrue(is_loopback(address), address)
        for address in ("192.168.1.20", "::ffff:192.168.1.20", "fe80::1", "0.0.0.0", "", "x"):
            self.assertFalse(is_loopback(address), address)


class ThisPcCase(ServiceCase):
    desktop = False  # whether the install has the desktop app

    async def asyncSetUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        allowed = handover_allowed()
        allowed.__enter__()
        self.addCleanup(allowed.__exit__, None, None, None)
        self.hosts: list[str | None] = []  # what each server start was told to bind
        real_start = PhoneServer.start
        hosts = self.hosts

        async def start_on_loopback(
            server: PhoneServer, ports: Any = (), *, host: str | None = None
        ) -> None:
            hosts.append(host)
            await real_start(server, ports, host=LOOPBACK)  # never a real network address

        patcher = mock.patch.object(PhoneServer, "start", start_on_loopback)
        patcher.start()
        self.addCleanup(patcher.stop)
        await super().asyncSetUp()
        await self.settings.update(**PLEX)

    def make_service(self, routes: Any = None) -> PhoneService:
        service = PhoneService(
            self.settings,
            self.paths,
            self.profiles,
            routes_factory=lambda: routes or {},
            port=self.port,
            finder_port=self.finder_port,
            addresses=lambda: ["192.168.1.20"],
            this_pc=ThisPcHandover(self.folder),
            desktop_app=lambda: self.desktop,
        )
        self.addAsyncCleanup(service.aclose)
        fake_finder = mock.Mock()

        async def start_finder() -> None:  # the real one binds every address
            service._finders.append(fake_finder)

        service._start_finder = start_finder  # type: ignore[method-assign]
        return service

    async def run_until(self, done: Any) -> None:
        """`run` until `done()` says so (5 s at most), then stop running it."""
        task = asyncio.create_task(self.service.run(retry_s=0.05))
        try:
            async with asyncio.timeout(5):
                while not done():
                    await asyncio.sleep(0.02)
        finally:
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task

    def local_and_written(self) -> bool:
        return self.service.local_only and self.file_there()

    def code(self) -> str:
        code: str = read_file(self.folder)["code"]
        return code

    def file_there(self) -> bool:
        return (self.folder / FILE_NAME).exists()

    async def pair_here(self, code: Any, peer: str) -> tuple[int, dict[str, Any]]:
        body = {"local_code": code, "name": "x"}
        request = Request("POST", "/v1/pair", {}, body, None, peer_address=peer)
        reply = await self.service._pair(request)
        return reply.status, reply.body


class LocalCodeTests(ThisPcCase):
    desktop = True  # the handover file is written only on an install with the desktop app

    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        await self.service.set_on(True)


    async def test_the_code_pairs_this_pc_once_as_a_manager(self) -> None:
        code = self.code()
        self.assertEqual(read_file(self.folder)["port"], self.port)
        self.assertEqual(read_file(self.folder)["fp"], self.service._fingerprint)
        with self.assertLogs("app.services.phone", logging.DEBUG) as logs:
            status, body = await self.ask(
                "POST", "/v1/pair", {"local_code": code, "name": "Whatever it says"}
            )
            again = await self.ask("POST", "/v1/pair", {"local_code": code})
        self.assertEqual(status, 200)
        (device,) = self.service.phones()
        self.assertEqual(device.name, t(THIS_PC_NAME_TEXT))
        self.assertEqual(device.name, "This PC")
        self.assertTrue(device.manager)
        self.assertEqual(body["phone_id"], device.id)
        self.assertTrue(body["manager"])
        self.assertNotEqual(device.token_hash, body["token"])  # only its hash is kept
        status, hello = await self.ask("GET", "/v1/hello", token=body["token"])
        self.assertEqual((status, hello["phone_id"]), (200, device.id))
        self.assertEqual(again, (401, REFUSED))  # used up
        renewed = self.code()
        self.assertNotEqual(renewed, code)
        said = "\n".join(logs.output)
        for secret in (code, renewed, body["token"], str(self.folder)):
            self.assertNotIn(secret, said)

    async def test_a_wrong_code_gets_what_a_wrong_phone_code_gets(self) -> None:
        self.assertEqual(await self.ask("POST", "/v1/pair", {"local_code": "wrong"}), (401, REFUSED))
        phone_code = await self.ask("POST", "/v1/pair", {"code": "wrong", "name": "Phone"})
        self.assertEqual(phone_code, (401, REFUSED))
        self.assertEqual(
            await self.ask("POST", "/v1/pair", {"local_code": 5}),
            (400, {"error": "bad_request", "message": t(BAD_PAIRING_TEXT)}),
        )
        self.assertEqual(self.service.phones(), ())

    async def test_only_from_a_loopback_peer(self) -> None:
        code = self.code()
        for peer in ("192.168.1.20", "fe80::1", "::ffff:192.168.1.20", ""):
            self.assertEqual(await self.pair_here(code, peer), (401, REFUSED))
        for _ in range(MAX_WRONG):  # another peer's tries don't count against the code
            await self.pair_here("wrong-" + code, "192.168.1.20")
        self.assertEqual(self.code(), code)
        self.assertEqual(self.service.phones(), ())
        status, _ = await self.pair_here(code, "::ffff:127.0.0.1")
        self.assertEqual(status, 200)

    async def test_five_wrong_tries_replace_the_code(self) -> None:
        code = self.code()
        for _ in range(MAX_WRONG):
            self.assertEqual(await self.pair_here("wrong", "127.0.0.1"), (401, REFUSED))
        self.assertNotEqual(self.code(), code)
        self.assertEqual(await self.pair_here(code, "127.0.0.1"), (401, REFUSED))
        status, _ = await self.pair_here(self.code(), "::1")
        self.assertEqual(status, 200)

    async def test_the_phone_code_still_pairs_a_phone(self) -> None:
        status, body = await self.pair("Living room phone")
        self.assertEqual(status, 200)
        self.assertEqual(self.service.phones()[0].name, "Living room phone")
        self.assertTrue(self.file_there())

    async def test_the_file_goes_when_it_stops(self) -> None:
        code = self.code()
        # Switched off with the desktop app here: back to this PC only, with a new code.
        await self.service.set_on(False)
        self.assertTrue(self.service.local_only)
        self.assertNotEqual(self.code(), code)
        self.assertEqual(await self.pair_here(code, "127.0.0.1"), (401, REFUSED))
        await self.service.aclose()  # the app closing: the file goes
        self.assertFalse(self.file_there())

    async def test_the_file_goes_when_the_app_closes(self) -> None:
        await self.service.aclose()
        self.assertFalse(self.file_there())


class WindowOnlyInstallTests(ThisPcCase):
    async def test_off_nothing_listens_as_before(self) -> None:
        await self.run_a_moment(self.service)
        self.assertFalse(await self.port_is_open())
        self.assertFalse(self.service.local_only)
        self.assertFalse(self.file_there())
        self.assertEqual(self.hosts, [])

    async def test_on_it_listens_on_every_address(self) -> None:
        await self.service.set_on(True)
        self.assertEqual(self.hosts, [None])
        self.assertTrue(self.service.running)
        self.assertFalse(self.service.local_only)
        self.assertEqual(self.service.port, self.port)
        self.assertTrue(self.service._finders)


class DesktopAppInstallTests(ThisPcCase):
    desktop = True

    async def assert_local_only(self) -> None:
        self.assertTrue(self.service.local_only)
        self.assertEqual(self.hosts[-1], LOOPBACK)
        server = self.service._server
        assert server is not None and server._server is not None
        bound = {str(sock.getsockname()[0]) for sock in server._server.sockets}
        self.assertEqual(bound, {LOOPBACK})
        self.assertEqual(self.service._finders, [])  # no finder
        self.assertFalse(self.service.running)  # the page doesn't offer a code
        self.assertIsNone(self.service.port)
        self.assertTrue(await self.port_is_open())
        self.assertEqual(read_file(self.folder)["port"], self.port)
        with self.assertRaises(PairingUnavailable) as refused:
            self.service.new_pairing_payload()
        self.assertEqual(str(refused.exception), t(OFF_TEXT))

    async def test_off_it_listens_on_127_0_0_1_only(self) -> None:
        await self.run_until(self.local_and_written)
        await self.assert_local_only()
        self.assertEqual(read_file(self.folder)["id"], self.settings.current.phone_pc_id)
        self.assertFalse(self.service.ever_started)  # Windows hasn't asked about the network
        status, body = await self.ask("POST", "/v1/pair", {"local_code": self.code()})
        self.assertEqual(status, 200)
        self.assertTrue(self.service.phones()[0].manager)

    async def test_on_as_before_then_off_back_to_127_0_0_1(self) -> None:
        await self.run_until(self.local_and_written)
        local_code = self.code()
        await self.service.set_on(True)
        self.assertEqual(self.hosts[-1], None)  # every address, restarted
        self.assertTrue(self.service.running)
        self.assertFalse(self.service.local_only)
        self.assertEqual(self.service.port, self.port)
        self.assertTrue(self.service._finders)
        self.assertNotEqual(self.code(), local_code)  # a new start, a new code
        json.loads(self.service.new_pairing_payload())
        await self.service.set_on(False)
        await self.assert_local_only()
        self.assertTrue(self.file_there())

    async def test_switched_on_in_the_settings_run_restarts_it_for_phones(self) -> None:
        await self.run_until(self.local_and_written)
        await self.settings.update(phone_connection_on=True)
        await self.run_until(lambda: self.service.running)
        self.assertEqual(self.hosts, [LOOPBACK, None])
        self.assertTrue(self.service.running)

    async def test_the_registry_is_asked_once(self) -> None:
        asked = 0

        def desktop() -> bool:
            nonlocal asked
            asked += 1
            return True

        self.service._desktop_app_check = desktop
        await self.run_until(self.local_and_written)
        await self.service.set_on(True)
        await self.service.set_on(False)
        self.assertEqual(asked, 1)


class FirstStartTests(ThisPcCase):
    """The registry's `DesktopApp` set after the phone server first looked (a first start): it
    answers the desktop app at once, without a restart (2026-11-30, before the owner's first try)."""

    async def test_off_told_at_once_listens_on_127_0_0_1_and_writes_the_file(self) -> None:
        task = asyncio.create_task(self.service.run(retry_s=60))  # one look, then a long wait
        try:
            await asyncio.sleep(0.2)
            self.assertIsNone(self.service._server)  # no desktop app yet: nothing listens
            self.assertFalse(self.file_there())
            self.desktop = True  # the desktop-app service just set the registry
            with self.assertLogs("app.services.phone", "INFO"):
                await self.service.desktop_app_marked()
            self.assertTrue(self.local_and_written())
        finally:
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task

    async def test_off_found_by_the_next_look_too(self) -> None:
        task = asyncio.create_task(self.service.run(retry_s=0.05))
        try:
            await asyncio.sleep(0.2)
            self.assertFalse(self.file_there())
            self.desktop = True  # set by install.ps1 or the app itself: asked again, found
            async with asyncio.timeout(5):
                while not self.local_and_written():
                    await asyncio.sleep(0.02)
        finally:
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task

    async def test_on_the_file_is_written_once_told(self) -> None:
        await self.service.set_on(True)
        self.assertTrue(self.service.running)
        self.assertFalse(self.file_there())
        self.desktop = True
        await self.service.desktop_app_marked()
        self.assertTrue(self.service.running)  # still for phones too
        self.assertEqual(read_file(self.folder)["port"], self.port)

    async def test_told_while_closed_does_nothing(self) -> None:
        await self.service.aclose()
        self.desktop = True
        await self.service.desktop_app_marked()
        self.assertFalse(self.file_there())


class NoHandoverWithoutTheDesktopAppTests(ThisPcCase):
    """An install without the desktop app (every install today): nothing new, as 3.28.1."""

    async def test_no_handover_file_with_the_phone_connection_on(self) -> None:
        await self.service.set_on(True)
        self.assertTrue(self.service.running)
        self.assertFalse((self.folder / "this-pc.json").exists())


if __name__ == "__main__":
    unittest.main()
