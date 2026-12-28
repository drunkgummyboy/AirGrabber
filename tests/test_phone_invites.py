"""Typed invite codes (app/services/phone/invites.py), pairing with one, the first device's
pairing-code.txt in the Docker image, and the managers' device routes (app/services/phone/manage.py):
docs/docker/2026-11-22-server-design.md, 6. Over the real server on a free port, in a temporary
data folder."""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import hmac
import json
import logging
import os
import re
import unittest
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from typing import Any
from unittest import mock

from app.i18n import t
from app.services.phone.invites import (
    ALPHABET,
    LIFETIME,
    MAX_WRONG,
    InviteCode,
    device_proof,
    server_proof,
    fingerprint_short,
    normalised,
)
from app.services.phone.manage import LAST_MANAGER_TEXT
from app.models import FAMILY, MANAGER, VIEWER_BEFORE, ProfileColour
from app.services.phone.server import Handler
from app.services.phone.service import CODE_REFUSED_TEXT, PAIRING_FILE, PhoneService
from tests.test_phone_service import HOME, PLEX, ServiceCase

NOW = datetime(2026, 11, 22, 12, tzinfo=UTC)
CODE_SHAPE = re.compile(rf"^[{ALPHABET}]{{4}}-[{ALPHABET}]{{4}}$")
REFUSED = {"error": "not_paired", "message": t(CODE_REFUSED_TEXT)}
WRONG = "0000-0000"  # a made code is this one 1 time in 2^40


class Clock:
    def __init__(self) -> None:
        self.now = NOW

    def __call__(self) -> datetime:
        return self.now


class InviteCodeTests(unittest.TestCase):
    def setUp(self) -> None:
        self.clock = Clock()
        self.invites = InviteCode(self.clock)

    def test_the_format_and_alphabet(self) -> None:
        self.assertEqual(len(ALPHABET), 32)  # 5 bits a character, 40 in all
        self.assertEqual(len(set(ALPHABET)), 32)
        self.assertFalse(set("ILOU") & set(ALPHABET))
        for _ in range(200):
            self.assertRegex(self.invites.new(), CODE_SHAPE)

    def test_single_use(self) -> None:
        code = self.invites.new()
        self.assertEqual(self.invites.take(code), normalised(code))
        self.assertIsNone(self.invites.take(code))
        self.assertFalse(self.invites.alive)

    def test_case_dash_and_spaces_dont_matter(self) -> None:
        for typed in (str.lower, lambda c: c.replace("-", ""), lambda c: f"  {c} \n"):
            code = self.invites.new()
            self.assertEqual(self.invites.take(typed(code)), code.replace("-", ""))

    def test_it_expires_after_five_minutes(self) -> None:
        self.assertEqual(LIFETIME, timedelta(minutes=5))
        code = self.invites.new()
        self.clock.now = NOW + LIFETIME - timedelta(seconds=1)
        self.assertTrue(self.invites.alive)
        self.clock.now = NOW + LIFETIME
        self.assertIsNone(self.invites.take(code))

    def test_five_wrong_tries_cancel_it(self) -> None:
        code = self.invites.new()
        for _ in range(MAX_WRONG - 1):
            self.assertIsNone(self.invites.take(WRONG))
        self.assertTrue(self.invites.alive)  # four leave it
        self.assertIsNone(self.invites.take(WRONG))
        self.assertIsNone(self.invites.take(code))

    def test_a_new_one_replaces_the_old(self) -> None:
        old = self.invites.new()
        new = self.invites.new()
        if old != new:  # 1 in 2^40 that they're alike
            self.assertIsNone(self.invites.take(old))
        self.assertIsNotNone(self.invites.take(new))

    def test_a_lasting_one_has_no_time_limit(self) -> None:
        code = self.invites.new(lasting=True)
        self.clock.now = NOW + timedelta(days=30)
        self.assertTrue(self.invites.lasting)
        self.assertIsNotNone(self.invites.take(code))

    def test_the_proofs_and_the_short_form(self) -> None:
        fingerprint = "3f2a91bc0d4e77a1" + "0" * 48
        device = hmac.new(b"AG7KQ2MX", b"device:" + fingerprint.encode(), hashlib.sha256)
        server = hmac.new(b"AG7KQ2MX", b"server:" + fingerprint.encode(), hashlib.sha256)
        self.assertEqual(device_proof("ag7k-q2mx ", fingerprint), device.hexdigest())
        self.assertEqual(server_proof("ag7k-q2mx ", fingerprint), server.hexdigest())
        self.assertNotEqual(device_proof("AG7KQ2MX", fingerprint), server_proof("AG7KQ2MX", fingerprint))
        self.assertEqual(fingerprint_short(fingerprint), "3F2A 91BC 0D4E 77A1")

    def test_a_proof_over_another_certificate_is_refused(self) -> None:
        """A stranger in between shows its own certificate: the device's proof is over that one."""
        mine, theirs = "a" * 64, "b" * 64
        code = self.invites.new()
        self.assertIsNone(self.invites.take_proof(device_proof(code, theirs), mine))
        self.assertEqual(self.invites.take_proof(device_proof(code, mine), mine), normalised(code))
        self.assertIsNone(self.invites.take_proof(device_proof(code, mine), mine))  # used up


class DevicesCase(ServiceCase):
    async def asyncSetUp(self) -> None:
        self.clock = Clock()
        await super().asyncSetUp()
        await self.settings.update(**PLEX)

    def make_service(self, routes: dict[tuple[str, str], Handler] | None = None) -> PhoneService:
        service = PhoneService(
            self.settings,
            self.paths,
            self.profiles,
            routes_factory=lambda: routes or {},
            port=self.port,
            finder_port=self.finder_port,
            addresses=lambda: [HOME],
            clock=self.clock,
        )
        self.addAsyncCleanup(service.aclose)
        return service

    async def ask(
        self,
        method: str,
        path: str,
        body: dict[str, Any] | None = None,
        token: str | None = None,
        headers: dict[str, str] | None = None,
    ) -> tuple[int, dict[str, Any]]:
        """As ServiceCase's, with an empty answer (204) as {}."""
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
        with contextlib.suppress(OSError):
            await writer.wait_closed()
        first, _, rest = raw.partition(b"\r\n\r\n")
        return int(first.split(b" ")[1]), json.loads(rest) if rest else {}

    async def pair_by_qr(self, name: str, person: int | None = None) -> dict[str, Any]:
        status, body = await self.pair(name, person)
        self.assertEqual(status, 200)
        return body

    async def invite(self, token: str, person: int | None = None) -> dict[str, Any]:
        wanted = {} if person is None else {"profile_id": person}
        status, body = await self.ask("POST", "/v1/devices/invite", wanted, token=token)
        self.assertEqual(status, 200)
        return body

    async def pair_invite(self, code: str, name: str = "Desk PC") -> tuple[int, dict[str, Any]]:
        proof = device_proof(code, self.fingerprint())  # the code itself never travels
        return await self.ask("POST", "/v1/pair", {"invite_proof": proof, "name": name})

    def fingerprint(self) -> str:
        return str(json.loads(self.service.new_pairing_payload())["fp"])


class InviteRouteTests(DevicesCase):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        await self.service.set_on(True)
        self.manager = await self.pair_by_qr("Sam's phone")
        self.viewer = await self.pair_by_qr("Kim's phone", await self.viewer_person())

    async def test_managers_only(self) -> None:
        status, body = await self.ask("POST", "/v1/devices/invite", {}, token=self.viewer["token"])
        self.assertEqual((status, body["error"]), (403, "not_manager"))
        status, _ = await self.ask("POST", "/v1/devices/invite", {})
        self.assertEqual(status, 401)

    async def test_a_device_nobody_picked_a_person_for_is_a_viewer_until_someone_does(
        self,
    ) -> None:
        old = await self.pair_by_qr("Old app")  # follows the selected person, who manages
        self.assertEqual((old["manager"], old["rights"]), (False, VIEWER_BEFORE.model_dump(mode="json")))
        phone = self.service.phones()[-1]
        self.assertTrue(phone.unpicked)
        status, refused = await self.ask("POST", "/v1/devices/invite", {}, token=old["token"])
        self.assertEqual((status, refused["error"]), (403, "not_manager"))
        # Picking a person, the same one too, gives that person's rights.
        status, listed = await self.ask(
            "PATCH", f"/v1/devices/{phone.id}", {"profile_id": phone.profile_id},
            token=self.manager["token"],
        )
        self.assertEqual((status, listed["person_picked"], listed["manager"]), (200, True, True))
        status, hello = await self.ask("GET", "/v1/hello", token=old["token"])
        self.assertIs(hello["rights"]["settings"], True)

    async def test_a_typed_code_for_nobody_pairs_a_viewer_too(self) -> None:
        code = (await self.invite(self.manager["token"]))["code"]
        status, body = await self.pair_invite(code)
        self.assertEqual((status, body["manager"]), (200, False))
        self.assertTrue(self.service.phones()[-1].unpicked)

    async def test_such_a_device_never_may_more_than_the_person_it_follows(self) -> None:
        kid = await self.profiles.add("Kid", ProfileColour.PINK)  # may only ask
        await self.profiles.switch(kid.id)
        body = await self.pair_by_qr("Old app")
        self.assertEqual(body["rights"], FAMILY.model_dump(mode="json") | {"follow": "no"})
        await self.profiles.set_rights(kid.id, MANAGER)  # nor more than a viewer
        status, hello = await self.ask("GET", "/v1/hello", token=body["token"])
        self.assertEqual((hello["manager"], hello["rights"]), (False, VIEWER_BEFORE.model_dump(mode="json")))
        self.assertFalse(self.service.phones()[-1].manager)

    async def test_the_answer(self) -> None:
        body = await self.invite(self.manager["token"])
        self.assertEqual(set(body), {"code", "expires_in", "fingerprint_short"})
        self.assertRegex(body["code"], CODE_SHAPE)
        self.assertEqual(body["expires_in"], 300)
        self.assertEqual(body["fingerprint_short"], fingerprint_short(self.fingerprint()))
        self.assertRegex(body["fingerprint_short"], r"^[0-9A-F]{4}( [0-9A-F]{4}){3}$")

    async def test_pairing_by_invite_as_a_viewer_with_the_proof(self) -> None:
        person = await self.viewer_person()
        code = (await self.invite(self.manager["token"], person))["code"]
        status, body = await self.pair_invite(f" {code.lower().replace('-', '')} ", "Desk\nPC")
        self.assertEqual(status, 200)
        self.assertIs(body["manager"], False)
        self.assertTrue(body["token"])
        self.assertEqual(body["fingerprint_proof"], server_proof(code, self.fingerprint()))
        phone = self.service.phones()[-1]
        self.assertEqual((phone.name, phone.manager), ("Desk PC", False))
        self.assertEqual(phone.profile_id, person)
        status, hello = await self.ask("GET", "/v1/hello", token=body["token"])
        self.assertEqual((status, hello["devices"], hello["invites"]), (200, True, True))
        self.assertEqual(hello["api_version"], 1)

    async def test_used_expired_and_wrong_codes_get_the_same_refusal(self) -> None:
        code = (await self.invite(self.manager["token"]))["code"]
        ok, _ = await self.pair_invite(code, "One")
        self.assertEqual(ok, 200)
        self.assertEqual(await self.pair_invite(code, "Two"), (401, REFUSED))
        code = (await self.invite(self.manager["token"]))["code"]
        self.clock.now = NOW + LIFETIME
        self.assertEqual(await self.pair_invite(code, "Three"), (401, REFUSED))
        self.assertEqual(await self.pair_invite(WRONG, "Four"), (401, REFUSED))
        self.assertEqual(len(self.service.phones()), 3)

    async def test_five_wrong_tries_and_a_new_invite_replacing_the_old(self) -> None:
        code = (await self.invite(self.manager["token"]))["code"]
        for _ in range(MAX_WRONG):
            await self.pair_invite(WRONG, "Thief")
        self.assertEqual((await self.pair_invite(code, "Late"))[0], 401)
        old = (await self.invite(self.manager["token"]))["code"]
        new = (await self.invite(self.manager["token"]))["code"]
        if old != new:
            self.assertEqual((await self.pair_invite(old, "Old"))[0], 401)
        self.assertEqual((await self.pair_invite(new, "New"))[0], 200)

    async def test_anything_but_text_is_a_bad_request(self) -> None:
        await self.invite(self.manager["token"])
        for body in ({"invite_proof": 5, "name": "x"}, {"invite_proof": "ab" * 32}):
            with self.subTest(body=body):
                status, reply = await self.ask("POST", "/v1/pair", body)
                self.assertEqual((status, reply["error"]), (400, "bad_request"))

    async def test_the_other_pairings_still_work(self) -> None:
        await self.invite(self.manager["token"])  # an invite alive changes nothing for them
        body = await self.pair_by_qr("Third phone", await self.viewer_person())
        self.assertIs(body["manager"], False)
        self.assertNotIn("fingerprint_proof", body)

    async def test_a_code_for_a_person_since_removed_pairs_nobody(self) -> None:
        person = await self.profiles.add("Guest", ProfileColour.PINK)
        code = (await self.invite(self.manager["token"], person.id))["code"]
        await self.profiles.remove(person.id)
        self.assertEqual(await self.pair_invite(code, "Guest's phone"), (401, REFUSED))
        person = await self.profiles.add("Guest", ProfileColour.PINK)
        payload = json.loads(self.service.new_pairing_payload(person.id))
        await self.profiles.remove(person.id)
        status, _ = await self.ask(
            "POST", "/v1/pair", {"code": payload["code"], "name": "Guest's phone"}
        )
        self.assertEqual(status, 401)
        self.assertEqual(len(self.service.phones()), 2)

    async def test_an_invite_for_nobody_is_refused(self) -> None:
        for person in (999, "1", True):
            with self.subTest(person=person):
                status, body = await self.ask(
                    "POST", "/v1/devices/invite", {"profile_id": person}, token=self.manager["token"]
                )
                self.assertEqual((status, body["error"]), (400, "bad_request"))

    async def test_no_code_reaches_the_log(self) -> None:
        with self.assertLogs("app", logging.DEBUG) as logs:
            code = (await self.invite(self.manager["token"]))["code"]
            await self.pair_invite(WRONG, "Thief")
            await self.pair_invite(code, "Desk PC")
        said = "\n".join(logs.output)
        for secret in (code, code.replace("-", ""), "Desk PC"):
            self.assertNotIn(secret, said)


@contextlib.contextmanager
def in_the_image(on: bool = True) -> Iterator[None]:
    env = {key: value for key, value in os.environ.items() if key != "AIRGRABBER_IN_IMAGE"}
    if on:
        env["AIRGRABBER_IN_IMAGE"] = "1"
    with mock.patch.dict(os.environ, env, clear=True):
        yield


class PairingFileTests(DevicesCase):
    def code_in_file(self) -> str:
        lines = (self.root / PAIRING_FILE).read_text(encoding="utf-8").splitlines()
        self.assertEqual(len(lines), 2)
        self.assertIn("pair", lines[1])
        return lines[0]

    async def test_written_in_the_image_with_no_devices_and_gone_after_a_pairing(self) -> None:
        with in_the_image(), self.assertLogs("app", logging.DEBUG) as logs:
            await self.service.set_on(True)
            code = self.code_in_file()
            self.assertRegex(code, CODE_SHAPE)
            self.assertFalse((self.root / (PAIRING_FILE + ".part")).exists())
            status, body = await self.pair_invite(code)
            self.assertEqual(status, 200)
            self.assertIs(body["manager"], True)  # the first device manages
            self.assertIn("fingerprint_proof", body)
            self.assertFalse((self.root / PAIRING_FILE).exists())
            self.assertEqual((await self.pair_invite(code, "Again"))[0], 401)
        said = "\n".join(logs.output)
        self.assertIn("A pairing code for the first device is in the data folder", said)
        self.assertNotIn(code, said)
        self.assertNotIn(code.replace("-", ""), said)

    async def test_it_outlives_five_minutes(self) -> None:
        with in_the_image():
            await self.service.set_on(True)
            code = self.code_in_file()
            self.clock.now = NOW + timedelta(hours=6)
            self.assertEqual((await self.pair_invite(code))[0], 200)

    async def test_wrong_tries_write_a_new_code(self) -> None:
        with in_the_image(), self.assertLogs("app", logging.DEBUG) as logs:
            await self.service.set_on(True)
            code = self.code_in_file()
            for _ in range(MAX_WRONG):
                await self.pair_invite(WRONG, "Thief")
            renewed = self.code_in_file()
            if renewed != code:
                self.assertEqual((await self.pair_invite(code, "Late"))[0], 401)
            self.assertEqual((await self.pair_invite(renewed))[0], 200)
        said = "\n".join(logs.output)
        self.assertNotIn(code, said)
        self.assertNotIn(renewed, said)

    async def test_a_qr_pairing_also_takes_it_away(self) -> None:
        with in_the_image():
            await self.service.set_on(True)
            self.assertTrue((self.root / PAIRING_FILE).exists())
            await self.pair_by_qr("Sam's phone")
            self.assertFalse((self.root / PAIRING_FILE).exists())

    async def test_each_start_a_new_code_and_none_after_a_stop(self) -> None:
        with in_the_image():
            await self.service.set_on(True)
            first = self.code_in_file()
            await self.service.set_on(False)
            self.assertFalse((self.root / PAIRING_FILE).exists())
            await self.service.set_on(True)
            again = self.code_in_file()
            if again != first:
                self.assertEqual((await self.pair_invite(first, "Old"))[0], 401)
            self.assertEqual((await self.pair_invite(again))[0], 200)

    async def test_not_with_a_device_paired_and_a_stale_one_goes(self) -> None:
        await self.service.set_on(True)
        await self.pair_by_qr("Sam's phone")
        await self.service.set_on(False)
        (self.root / PAIRING_FILE).write_text("OLD0-CODE\n", encoding="utf-8")
        with in_the_image():
            await self.service.set_on(True)
        self.assertFalse((self.root / PAIRING_FILE).exists())

    async def test_not_outside_the_image(self) -> None:
        with in_the_image(False):
            await self.service.set_on(True)
        self.assertFalse((self.root / PAIRING_FILE).exists())


class DeviceRouteTests(DevicesCase):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        await self.service.set_on(True)
        self.manager = await self.pair_by_qr("Sam's phone")
        self.viewer = await self.pair_by_qr("Kim's phone", person=await self.viewer_person())
        self.token = self.manager["token"]

    async def test_managers_only(self) -> None:
        viewer = self.viewer["token"]
        for method, path, body in (
            ("GET", "/v1/devices", None),
            ("PATCH", f"/v1/devices/{self.viewer['phone_id']}", {"name": "x"}),
            ("DELETE", f"/v1/devices/{self.manager['phone_id']}", None),
        ):
            with self.subTest(method=method):
                status, reply = await self.ask(method, path, body, token=viewer)
                self.assertEqual((status, reply["error"]), (403, "not_manager"))
        self.assertEqual(len(self.service.phones()), 2)
        self.assertFalse(self.service.phones()[1].manager)

    async def test_the_list(self) -> None:
        status, body = await self.ask("GET", "/v1/devices", token=self.token)
        self.assertEqual(status, 200)
        sam, kim = body["devices"]
        keys = {
            "id", "name", "manager", "this_pc", "profile_id", "person_picked", "paired_at",
            "this_device", "kind", "app_version", "last_seen", "update_waiting",
        }
        self.assertEqual((set(sam), set(kim)), (keys, keys))
        self.assertEqual(
            (sam["id"], sam["name"], sam["manager"], sam["this_device"]),
            (self.manager["phone_id"], "Sam's phone", True, True),
        )
        self.assertEqual((kim["manager"], kim["this_device"]), (False, False))
        self.assertEqual((sam["profile_id"], sam["this_pc"]), (self.profiles.current_id, False))
        datetime.fromisoformat(sam["paired_at"])
        raw = json.dumps(body)
        for phone in self.service.phones():
            self.assertNotIn(phone.token_hash, raw)
        self.assertNotIn(self.token, raw)

    async def test_patch_changes_name_and_person_and_the_rights_go_with_them(self) -> None:
        other = await self.profiles.add("Bo", self.profiles.current.colour)
        await self.profiles.set_rights(other.id, MANAGER)
        id = self.viewer["phone_id"]
        status, body = await self.ask(
            "PATCH",
            f"/v1/devices/{id}",
            {"name": " Kim's\ttablet ", "profile_id": other.id},
            token=self.token,
        )
        self.assertEqual(status, 200)
        self.assertEqual(
            (body["name"], body["manager"], body["profile_id"], body["this_device"]),
            ("Kim's tablet", True, other.id, False),
        )
        phone = self.service.phones()[1]
        self.assertEqual(
            (phone.name, phone.manager, phone.profile_id), ("Kim's tablet", True, other.id)
        )

    async def test_patch_is_all_or_nothing(self) -> None:
        id = self.viewer["phone_id"]
        for body in (
            {"name": 5},
            {"name": "New", "profile_id": True},
            {"name": "New", "profile_id": "1"},
            {"name": "New", "colour": "red"},
            {"name": "New", "profile_id": 999},  # nobody
        ):
            with self.subTest(body=body):
                status, reply = await self.ask("PATCH", f"/v1/devices/{id}", body, token=self.token)
                self.assertEqual((status, reply["error"]), (400, "bad_request"))
        phone = self.service.phones()[1]
        self.assertEqual((phone.name, phone.manager), ("Kim's phone", False))

    async def test_unknown_ids_are_404(self) -> None:
        for method, body in (("PATCH", {"name": "x"}), ("DELETE", None)):
            with self.subTest(method=method):
                status, reply = await self.ask(method, "/v1/devices/nobody", body, token=self.token)
                self.assertEqual((status, reply["error"]), (404, "not_found"))
        self.assertEqual(len(self.service.phones()), 2)

    async def test_a_tick_is_refused_the_rights_are_the_persons(self) -> None:
        id = self.viewer["phone_id"]
        status, body = await self.ask(
            "PATCH", f"/v1/devices/{id}", {"manager": True}, token=self.token
        )
        self.assertEqual((status, body["error"]), (409, "rights_per_person"))
        self.assertFalse(self.service.phones()[1].manager)

    async def test_without_a_window_the_last_managers_device_stays(self) -> None:
        self.service.run_mode = "server"
        own = f"/v1/devices/{self.manager['phone_id']}"
        other = await self.viewer_person()
        status, body = await self.ask(
            "PATCH", own, {"name": "Renamed", "profile_id": other}, token=self.token
        )
        self.assertEqual(
            (status, body), (409, {"error": "last_manager", "message": t(LAST_MANAGER_TEXT)})
        )
        status, body = await self.ask("DELETE", own, token=self.token)
        self.assertEqual((status, body["error"]), (409, "last_manager"))
        sam = self.service.phones()[0]
        self.assertEqual((sam.name, sam.manager), ("Sam's phone", True))  # nothing changed
        # With a second manager's device, it may move to someone who can't manage.
        await self.service.change_phone(
            self.viewer["phone_id"], profile_id=self.profiles.current_id
        )
        status, body = await self.ask("PATCH", own, {"profile_id": other}, token=self.token)
        self.assertEqual((status, body["manager"]), (200, False))

    async def test_with_a_window_the_last_managers_device_may_go(self) -> None:
        status, _ = await self.ask(
            "DELETE", f"/v1/devices/{self.manager['phone_id']}", token=self.token
        )
        self.assertEqual(status, 204)

    async def test_delete_unpairs(self) -> None:
        status, _ = await self.ask(
            "DELETE", f"/v1/devices/{self.viewer['phone_id']}", token=self.token
        )
        self.assertEqual(status, 204)
        self.assertEqual([phone.id for phone in self.service.phones()], [self.manager["phone_id"]])
        status, _ = await self.ask("GET", "/v1/hello", token=self.viewer["token"])
        self.assertEqual(status, 401)

    async def test_a_device_may_unpair_itself_unless_it_is_the_last_manager(self) -> None:
        self.service.run_mode = "server"
        await self.service.change_phone(
            self.viewer["phone_id"], profile_id=self.profiles.current_id
        )
        status, _ = await self.ask(
            "DELETE", f"/v1/devices/{self.manager['phone_id']}", token=self.token
        )
        self.assertEqual(status, 204)
        status, _ = await self.ask("GET", "/v1/devices", token=self.token)
        self.assertEqual(status, 401)

    async def test_logs_give_ids_not_names(self) -> None:
        id = self.viewer["phone_id"]
        with self.assertLogs("app", logging.DEBUG) as logs:
            await self.ask("PATCH", f"/v1/devices/{id}", {"name": "Secret name"}, token=self.token)
            await self.ask("DELETE", f"/v1/devices/{id}", token=self.token)
        said = "\n".join(logs.output)
        self.assertIn(id, said)
        self.assertNotIn("Secret name", said)
        self.assertNotIn("Kim's phone", said)


if __name__ == "__main__":
    unittest.main()
