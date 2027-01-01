"""Backups from the app (`/v1/backup…`, app/services/phone/backup_page.py), through the real
BackupService on a real database: the PC's rules hold (no Plex token ever, keys only when asked),
and loading answers as the PC's load does."""

from __future__ import annotations

import json
import tempfile
import unittest
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from unittest import mock

from app.database import BackupRepository, Database
from app.models import PairedPhone
from app.services.backup import BackupService
from app.services.phone.backup_page import PhoneBackup
from app.services.phone.server import (
    LARGE_BODY_ROUTES,
    MAX_BODY,
    MAX_LARGE_BODY,
    DataReply,
    Refused,
    Reply,
    Request,
    _body_size,
)
from app.services.profiles import ProfileService
from app.services.settings import SettingsService

NOW = datetime(2026, 11, 30, 9, 0, tzinfo=UTC)
PLEX_TOKEN = "made-up-plex-token"
TMDB_KEY = "tmdb-key-secret"


def phone(manager: bool = True) -> PairedPhone:
    return PairedPhone(
        id="dev1", name="Tablet", token_hash="h", profile_id=1, paired_at=NOW, manager=manager
    )


class BackupCase(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        folder = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(folder.cleanup)
        self.db = await Database.open(Path(folder.name) / "library.db")
        self.addAsyncCleanup(self.db.close)
        self.settings = await SettingsService.load(self.db.settings)
        await self.settings.update(plex_token=PLEX_TOKEN, tmdb_api_key=TMDB_KEY)
        self.profiles = ProfileService(self.db.profiles, self.settings, mock.AsyncMock())
        await self.profiles.load()
        self.own_prowlarr: str | None = None  # where this machine's own built-in Prowlarr answers
        self.backups = BackupService(
            BackupRepository(self.db), self.settings, self.profiles, own_prowlarr=lambda: self.own_prowlarr
        )
        self.routes = PhoneBackup(self.backups).routes()

    async def ask(self, method: str, path: str, body: dict[str, Any] | None = None, *,
                  query: dict[str, str] | None = None, manager: bool = True) -> Any:
        handler = self.routes[(method, path)]
        return await handler(Request(method, path, query or {}, body or {}, phone(manager)))

    async def saved(self, secrets: str = "0") -> dict[str, Any]:
        reply = await self.ask("GET", "/v1/backup", query={"secrets": secrets})
        assert isinstance(reply, DataReply)
        self.assertEqual(reply.content_type, "application/json")
        data: dict[str, Any] = json.loads(reply.data)
        return data


class SaveTests(BackupCase):
    async def test_the_pcs_rules(self) -> None:
        plain = await self.saved("0")
        self.assertEqual(plain["format"], "airgrabber-backup")
        self.assertNotIn(TMDB_KEY, json.dumps(plain))
        with_keys = await self.saved("1")
        self.assertIn(TMDB_KEY, json.dumps(with_keys))
        for backup in (plain, with_keys):
            self.assertNotIn(PLEX_TOKEN, json.dumps(backup))  # never, not even with the keys
            self.assertNotIn("plex_token", backup["settings"])

    async def test_a_manager_only(self) -> None:
        for method, path in self.routes:
            with self.subTest(path=path):
                reply = await self.ask(method, path, {"mode": "add", "backup": {}}, manager=False)
                assert isinstance(reply, Reply)
                self.assertEqual(reply.status, 403)
        reply = await self.ask("GET", "/v1/backup", query={"secrets": "yes"})
        assert isinstance(reply, Reply)
        self.assertEqual(reply.status, 400)


class OwnMachineTests(BackupCase):
    """The machine's own Prowlarr and folders (backup.py, 2026-12-31) through the app's routes."""

    NAS = {"prowlarr_url": "http://127.0.0.1:42960", "prowlarr_api_key": "nas-built-in-key"}

    async def test_the_saved_file_leaves_the_own_built_in_prowlarr_out(self) -> None:
        await self.settings.update(prowlarr_url="http://127.0.0.1:62111", prowlarr_api_key="pc-built-in-key")
        self.own_prowlarr = "http://127.0.0.1:62111"
        text = json.dumps(await self.saved("1"))
        self.assertNotIn("62111", text)
        self.assertNotIn("pc-built-in-key", text)
        self.own_prowlarr = None  # before its first start: nothing is known, the file is as before
        self.assertIn("62111", json.dumps(await self.saved("1")))

    async def test_an_old_file_from_a_pc_does_not_switch_off_the_nas_prowlarr(self) -> None:
        old = await self.saved("1")
        old["settings"].update(
            {"prowlarr_url": "http://127.0.0.1:62111", "prowlarr_api_key": "pc-built-in-key",
             "download_dir": "\\\\server\\share\\downloads", "language": "nl"}
        )
        await self.settings.update(**self.NAS)
        reply = await self.ask("POST", "/v1/backup/load", {"backup": old, "mode": "replace"})
        self.assertEqual(reply.status, 200, reply.body)
        result = reply.body["result"]
        self.assertTrue(result["prowlarr_kept"])
        self.assertTrue(result["settings_replaced"])
        current = self.settings.current
        self.assertEqual(
            (current.prowlarr_url, current.prowlarr_api_key.get_secret_value()),
            (self.NAS["prowlarr_url"], self.NAS["prowlarr_api_key"]),
        )
        self.assertEqual(current.language.value, "nl")  # the rest is the backup's
        # TMDB's key was in the file: that one was taken, so the result says keys came from it
        self.assertEqual(current.tmdb_api_key.get_secret_value(), TMDB_KEY)
        self.assertTrue(result["secrets_loaded"])

    async def test_a_file_with_only_the_pcs_prowlarr_key_says_no_key_was_taken(self) -> None:
        await self.settings.update(tmdb_api_key="")
        old = await self.saved("1")
        old["settings"].update({"prowlarr_url": "http://127.0.0.1:62111", "prowlarr_api_key": "pc-built-in-key"})
        await self.settings.update(**self.NAS)
        summary = (await self.ask("POST", "/v1/backup/check", {"backup": old})).body["summary"]
        self.assertTrue(summary["secrets"])  # the file holds one
        result = (await self.ask("POST", "/v1/backup/load", {"backup": old, "mode": "replace"})).body["result"]
        self.assertFalse(result["secrets_loaded"])  # but it was not taken
        self.assertTrue(result["prowlarr_kept"])
        self.assertIn("folders_kept", result)


class LoadTests(BackupCase):
    async def test_check_then_load(self) -> None:
        backup = await self.saved("0")
        reply = await self.ask("POST", "/v1/backup/check", {"backup": backup})
        self.assertEqual(reply.status, 200)
        summary = reply.body["summary"]
        self.assertEqual((summary["people"], summary["secrets"]), (1, False))
        reply = await self.ask("POST", "/v1/backup/load", {"backup": backup, "mode": "add"})
        self.assertEqual(reply.status, 200)
        self.assertEqual(reply.body["result"]["mode"], "add")
        self.assertEqual(self.settings.current.plex_token.get_secret_value(), PLEX_TOKEN)  # kept

    async def test_not_a_backup(self) -> None:
        reply = await self.ask("POST", "/v1/backup/check", {"backup": {"format": "something"}})
        self.assertEqual(reply.status, 400)
        self.assertIn("isn't an AirGrabber backup", reply.body["message"])
        newer = {**await self.saved(), "version": 999, "app_version": "9.0.0"}
        reply = await self.ask("POST", "/v1/backup/check", {"backup": newer})
        self.assertIn("newer AirGrabber", reply.body["message"])
        for body in ({}, {"backup": "x"}, {"backup": {}, "mode": "merge"}):
            with self.subTest(body=body):
                self.assertEqual((await self.ask("POST", "/v1/backup/load", body)).status, 400)


class LargeBodyTests(unittest.TestCase):
    def test_only_the_backup_routes_take_a_large_body(self) -> None:
        self.assertEqual(
            LARGE_BODY_ROUTES, {("POST", "/v1/backup/check"), ("POST", "/v1/backup/load")}
        )
        big = {"content-length": str(MAX_BODY + 1)}
        with self.assertRaises(Refused):
            _body_size(big)
        self.assertEqual(_body_size(big, MAX_LARGE_BODY), MAX_BODY + 1)
        with self.assertRaises(Refused):
            _body_size({"content-length": str(MAX_LARGE_BODY + 1)}, MAX_LARGE_BODY)


if __name__ == "__main__":
    unittest.main()
