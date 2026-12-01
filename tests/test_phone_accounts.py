"""Settings › Accounts & keys in the app (`/v1/accounts…`, app/services/phone/accounts.py): no secret
ever goes back to a device; checks use what's sent, else what's stored."""

from __future__ import annotations

import logging
import tempfile
import unittest
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from app.database import Database
from app.forge.models.subtitles import KeyRejected, LoginRejected, SubtitleAccount
from app.models import PairedPhone
from app.services.phone.accounts import PhoneAccounts
from app.services.phone.server import Reply, Request
from app.services.settings import SettingsService
from app.services.tmdb import TMDBError

NOW = datetime(2026, 11, 30, 9, 0, tzinfo=UTC)
TMDB_KEY = "tmdb-key-secret"
OS_KEY = "os-key-secret"
PASSWORD = "os-password-secret"


def phone(manager: bool = True) -> PairedPhone:
    return PairedPhone(
        id="dev1", name="Tablet", token_hash="h", profile_id=1, paired_at=NOW, manager=manager
    )


class FakeTmdb:
    def __init__(self) -> None:
        self.keys: list[str] = []
        self.error: Exception | None = None

    async def check_tmdb_key(self, key: str) -> bool:
        self.keys.append(key)
        if self.error is not None:
            raise self.error
        return key == TMDB_KEY


class FakeSubtitles:
    def __init__(self) -> None:
        self.calls: list[Any] = []

    async def sign_in(self, username: str, password: str) -> SubtitleAccount:
        self.calls.append(("sign in", username, password))
        if password != PASSWORD:
            raise LoginRejected("OpenSubtitles doesn't know that name and password.")
        return SubtitleAccount(level="VIP Member", allowed_downloads=1000, vip=True)

    async def check_key(self, key: str) -> None:
        self.calls.append(("key", key))
        if key != OS_KEY:
            raise KeyRejected("OpenSubtitles doesn't accept that key.")


class AccountsCase(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        folder = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(folder.cleanup)
        self.db = await Database.open(Path(folder.name) / "library.db")
        self.addAsyncCleanup(self.db.close)
        self.settings = await SettingsService.load(self.db.settings)
        self.tmdb = FakeTmdb()
        self.subtitles = FakeSubtitles()
        self.forge = SimpleNamespace(services=SimpleNamespace(subtitles=self.subtitles))
        self.routes = PhoneAccounts(self.settings, self.tmdb, self.forge).routes()

    async def ask(self, method: str, path: str, body: dict[str, Any] | None = None, *,
                  manager: bool = True) -> Reply:
        handler = self.routes[(method, path)]
        return await handler(Request(method, path, {}, body or {}, phone(manager)))


class AccountsTests(AccountsCase):
    async def test_set_and_never_shown(self) -> None:
        body = (await self.ask("PATCH", "/v1/accounts", {
            "tmdb_api_key": f" {TMDB_KEY} ", "opensubtitles_username": "beau",
            "opensubtitles_password": PASSWORD, "opensubtitles_own_key": OS_KEY,
        })).body
        self.assertEqual(body, {
            "tmdb": {"has_key": True},
            "opensubtitles": {"username": "beau", "has_password": True, "has_own_key": True},
        })
        for secret in (TMDB_KEY, OS_KEY, PASSWORD):
            self.assertNotIn(secret, repr(body))
        self.assertEqual(self.settings.current.tmdb_api_key.get_secret_value(), TMDB_KEY)
        body = (await self.ask("PATCH", "/v1/accounts", {"opensubtitles_own_key": ""})).body
        self.assertIs(body["opensubtitles"]["has_own_key"], False)

    async def test_bad_bodies_and_a_viewer(self) -> None:
        self.assertEqual((await self.ask("PATCH", "/v1/accounts", {"tmdb_api_key": 5})).status, 400)
        self.assertEqual((await self.ask("PATCH", "/v1/accounts", {"plex_token": "x"})).status, 400)
        for method, path in self.routes:
            with self.subTest(path=path):
                self.assertEqual((await self.ask(method, path, manager=False)).status, 403)

    async def test_tmdb_check(self) -> None:
        reply = await self.ask("POST", "/v1/accounts/tmdb-check", {"api_key": TMDB_KEY})
        self.assertEqual(reply.body["ok"], True)
        reply = await self.ask("POST", "/v1/accounts/tmdb-check", {"api_key": "wrong"})
        self.assertEqual(reply.body["ok"], False)
        await self.settings.update(tmdb_api_key=TMDB_KEY)
        await self.ask("POST", "/v1/accounts/tmdb-check")  # the stored one
        self.assertEqual(self.tmdb.keys[-1], TMDB_KEY)
        self.tmdb.error = TMDBError("away")
        reply = await self.ask("POST", "/v1/accounts/tmdb-check")
        self.assertEqual(reply.body["ok"], False)
        self.assertNotIn(TMDB_KEY, repr(reply.body))

    async def test_opensubtitles_checks(self) -> None:
        reply = await self.ask("POST", "/v1/accounts/opensubtitles-check", {"own_key": OS_KEY})
        self.assertEqual(reply.body["ok"], True)
        reply = await self.ask("POST", "/v1/accounts/opensubtitles-check",
                               {"username": "beau", "password": PASSWORD})
        self.assertEqual((reply.body["ok"], reply.body["level"]), (True, "VIP Member"))
        reply = await self.ask("POST", "/v1/accounts/opensubtitles-check",
                               {"username": "beau", "password": "wrong"})
        self.assertEqual(reply.body["ok"], False)
        self.assertIn("doesn't know", reply.body["message"])
        self.forge.services = None
        reply = await self.ask("POST", "/v1/accounts/opensubtitles-check", {"own_key": OS_KEY})
        self.assertEqual(reply.status, 503)

    async def test_logs_hold_no_secret(self) -> None:
        with self.assertLogs("app.services.phone.accounts", logging.INFO) as logs:
            await self.ask("PATCH", "/v1/accounts", {"tmdb_api_key": TMDB_KEY,
                                                     "opensubtitles_password": PASSWORD})
        text = "\n".join(logs.output)
        self.assertNotIn(TMDB_KEY, text)
        self.assertNotIn(PASSWORD, text)


if __name__ == "__main__":
    unittest.main()
