"""The phone app comes from its PC (app/services/phone_app.py, app/services/phone/phone_app.py;
docs/companion/2026-12-13-phone-app-from-pc-contract.md): what the PC offers from its folder, the
two routes, and the real edition's fetch. GitHub is a MockTransport."""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import tempfile
import unittest
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from unittest import mock

import httpx

from app import identity
from app.config import AppPaths
from app.models import PairedPhone
from app.services import Services, phone_app
from app.services.background import TASK_NAMES
from app.services.phone.phone_app import PhoneAppRoutes
from app.services.phone.server import FileReply, Reply, Request
from app.services.phone_app import PhoneApp, parse_release

APK = b"PK\x03\x04 the phone app " * 100
SHA = hashlib.sha256(APK).hexdigest()


def version_json(code: int = 1081, name: str = "4.1.0-nightwatch.81", sha: str | None = SHA) -> str:
    fields: dict[str, Any] = {"versionCode": code, "versionName": name}
    if sha is not None:
        fields["sha256"] = sha
    return json.dumps(fields)


class FolderCase(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.tmp = Path(temp.name)
        self.folder = self.tmp / "data" / "phone-app"
        self.install = self.tmp / "install"
        (self.install / "app").mkdir(parents=True)
        self.requests: list[str] = []
        self.answers: dict[str, httpx.Response] = {}
        http = httpx.AsyncClient(transport=httpx.MockTransport(self.github))
        self.addAsyncCleanup(http.aclose)
        self.now = 1000.0
        self.app = PhoneApp(http, self.folder, self.install, clock=lambda: self.now)
        self.routes = PhoneAppRoutes(self.app).routes()

    def github(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(str(request.url))
        return self.answers.get(str(request.url), httpx.Response(404))

    def put(self, apk: bytes = APK, *, name: str = "AirGrabber-Nightwatch-81.apk",
            described: str | None = None) -> None:
        self.folder.mkdir(parents=True, exist_ok=True)
        (self.folder / name).write_bytes(apk)
        (self.folder / "version.json").write_text(described or version_json(), encoding="utf-8")

    async def ask(self, path: str, headers: dict[str, str] | None = None) -> Reply | FileReply:
        phone = PairedPhone(
            id="dev1", name="Phone", token_hash="h", profile_id=1,
            paired_at=datetime(2026, 12, 13, tzinfo=UTC), manager=False,
        )
        answer = await self.routes[("GET", path)](
            Request("GET", path, {}, {}, phone, headers=headers or {})
        )
        assert isinstance(answer, Reply | FileReply)
        return answer


class OfferTests(FolderCase):
    async def test_an_empty_folder_offers_nothing(self) -> None:
        self.assertIsNone(await self.app.refresh())
        self.assertIsNone(self.app.version_code)
        for path in ("/v1/phone-app/version.json", "/v1/phone-app/app.apk"):
            reply = await self.ask(path)
            assert isinstance(reply, Reply)
            self.assertEqual((reply.status, reply.body["error"]), (404, "not_found"))

    async def test_what_the_folder_holds_is_offered(self) -> None:
        self.put()
        await self.app.refresh()
        self.assertEqual(self.app.version_code, 1081)
        described = await self.ask("/v1/phone-app/version.json")
        assert isinstance(described, Reply)
        self.assertEqual(
            described.body,
            {"versionCode": 1081, "versionName": "4.1.0-nightwatch.81", "sha256": SHA},
        )
        sent = await self.ask("/v1/phone-app/app.apk")
        assert isinstance(sent, FileReply)
        self.assertEqual((sent.path.read_bytes(), sent.size, sent.partial), (APK, len(APK), False))
        self.assertEqual(sent.content_type, "application/vnd.android.package-archive")

    async def test_the_file_that_matches_the_checksum_is_the_one(self) -> None:
        self.put(b"an older try", name="AirGrabber-Nightwatch-80.apk")
        self.put()
        os.utime(self.folder / "AirGrabber-Nightwatch-80.apk")  # even when touched last
        await self.app.refresh()
        sent = await self.ask("/v1/phone-app/app.apk")
        assert isinstance(sent, FileReply)
        self.assertEqual(sent.path.name, "AirGrabber-Nightwatch-81.apk")

    async def test_what_cannot_be_trusted_is_not_offered(self) -> None:
        for described in (
            version_json(sha=None),
            version_json(sha="0" * 64),
            version_json(code=0),
            version_json(name=""),
            "not json",
            "[1]",
        ):
            with self.subTest(described=described[:60]):
                self.put(described=described)
                self.assertIsNone(await self.app.refresh())

    async def test_an_upper_case_checksum_counts(self) -> None:
        self.put(described=version_json(sha=SHA.upper()))
        offer = await self.app.refresh()
        assert offer is not None
        self.assertEqual(offer.sha256, SHA)

    async def test_a_file_that_is_too_large_is_not_offered(self) -> None:
        self.put()
        with mock.patch.object(phone_app, "MAX_BYTES", len(APK) - 1):
            self.assertIsNone(await self.app.refresh())

    async def test_new_files_are_seen_at_the_next_look_and_old_ones_hashed_once(self) -> None:
        self.put()
        with mock.patch.object(phone_app, "_checksum", wraps=phone_app._checksum) as hashed:
            await self.app.refresh()
            await self.app.refresh()
            self.assertEqual(hashed.call_count, 1)
        newer = APK + b"2"
        self.put(newer, name="AirGrabber-Nightwatch-82.apk",
                 described=version_json(1082, sha=hashlib.sha256(newer).hexdigest()))
        await self.app.refresh()
        self.assertEqual(self.app.version_code, 1082)

    async def test_part_of_the_file_when_asked(self) -> None:
        self.put()
        await self.app.refresh()
        sent = await self.ask("/v1/phone-app/app.apk", {"range": "bytes=10-"})
        assert isinstance(sent, FileReply)
        self.assertEqual((sent.start, sent.partial), (10, True))


class FetchTests(FolderCase):
    NAME = "AirGrabber-Companion-4.1.0.apk"
    URL = phone_app.RELEASE_URL + NAME

    def release(self, **changes: Any) -> None:
        fields: dict[str, Any] = {
            "version_code": 101, "version_name": "4.1.0", "file": self.NAME,
            "size": len(APK), "sha256": SHA,
        } | changes
        (self.install / "app" / "phone_release.json").write_text(
            json.dumps(fields), encoding="utf-8"
        )

    async def test_the_named_file_is_fetched_once_and_offered(self) -> None:
        self.release()
        self.answers[self.URL] = httpx.Response(200, content=APK)
        with self.assertLogs("app.services.phone_app", "INFO") as logs:
            await self.app.check()
        offer = await self.app.refresh()
        assert offer is not None
        self.assertEqual((offer.version_code, offer.version_name, offer.sha256), (101, "4.1.0", SHA))
        self.assertEqual(offer.path.name, "AirGrabber-Companion.apk")
        self.assertNotIn(str(self.tmp), "\n".join(logs.output))
        self.assertNotIn("http", "\n".join(logs.output))
        await self.app.check()
        self.assertEqual(self.requests, [self.URL])

    async def test_a_bad_download_keeps_the_old_one_and_waits(self) -> None:
        self.put(described=version_json(100, "4.0.0"))
        self.release(sha256=hashlib.sha256(b"something else").hexdigest())
        for answer in (
            httpx.Response(200, content=APK),  # the wrong checksum
            httpx.Response(200, content=APK + b"x"),  # longer than named
            httpx.Response(404),
        ):
            with self.subTest(status=answer.status_code):
                self.answers[self.URL] = answer
                self.now += phone_app.RETRY_AFTER_S
                with self.assertLogs("app.services.phone_app", "WARNING"):
                    await self.app.check()
                offer = await self.app.refresh()
                assert offer is not None
                self.assertEqual(offer.version_code, 100)
                self.assertEqual(list(self.folder.glob("*.part")), [])
        asked = len(self.requests)
        await self.app.check()  # not again at once
        self.assertEqual(len(self.requests), asked)

    async def test_nothing_is_fetched_without_a_release_that_names_one(self) -> None:
        await self.app.check()
        self.release(file="../evil.apk")
        await self.app.check()
        self.assertEqual(self.requests, [])

    async def test_the_test_copy_and_a_development_folder_never_fetch(self) -> None:
        self.release()
        with mock.patch.object(identity, "TEST_COPY", True):
            await self.app.check()
        (self.install / "tests").mkdir()
        await self.app.check()
        self.assertEqual(self.requests, [])

    async def test_the_loop_checks_and_goes_on_after_a_failure(self) -> None:
        with mock.patch.object(phone_app, "FIRST_S", 0), \
                mock.patch.object(phone_app, "CHECK_EVERY_S", 0), \
                mock.patch.object(PhoneApp, "check", side_effect=[OSError("x"), None, None]) as check:
            task = asyncio.create_task(self.app.run())
            with self.assertLogs("app.services.phone_app", "WARNING"):
                for _ in range(200):
                    if check.await_count >= 2:
                        break
                    await asyncio.sleep(0.01)
            task.cancel()
        self.assertGreaterEqual(check.await_count, 2)


class WiringTests(unittest.IsolatedAsyncioTestCase):
    async def test_the_app_answers_without_a_library_and_fetches_in_the_background(self) -> None:
        asyncio.get_running_loop().slow_callback_duration = 1.0  # httpx loads its CA bundle
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as folder:
            paths = AppPaths(Path(folder))
            services = await Services.create(paths)
            try:
                free = set(services.phone._library_free_routes())
                self.assertLessEqual(set(PhoneAppRoutes(services.phone_app).routes()), free)
                self.assertIs(services.phone.phone_app, services.phone_app)
                self.assertEqual(services.phone_app._folder, paths.phone_app)
                self.assertEqual(paths.phone_app, Path(folder) / "phone-app")
                self.assertIn("phone-app", TASK_NAMES)
            finally:
                await services.aclose()


class ParseTests(unittest.TestCase):
    def test_anything_else_is_none(self) -> None:
        good: dict[str, Any] = {
            "version_code": 101, "version_name": "4.1.0", "file": "a.apk", "size": 9,
            "sha256": "ab" * 32,
        }
        self.assertIsNotNone(parse_release(json.dumps(good)))
        for change in ({"version_code": 0}, {"version_code": True}, {"version_name": 4},
                       {"file": "a.zip"}, {"file": "a/b.apk"}, {"size": 0}, {"size": 10**10},
                       {"sha256": "zz"}):
            with self.subTest(change=change):
                self.assertIsNone(parse_release(json.dumps(good | change)))


if __name__ == "__main__":
    unittest.main()
