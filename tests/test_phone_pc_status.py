"""The PC's status and updates in the app (`/v1/pc…`, app/services/phone/pc_status.py): over a fake
UpdateService and the real ServerControl; installing and going back only on a manager's tap, never
where the copy can't update itself."""

from __future__ import annotations

import asyncio
import sys
import tempfile
import unittest
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from unittest import mock

from app.database import Database
from app.models import PairedPhone, UpdateInfo
from app.services.phone import server_control
from app.services.phone.pc_status import PhonePc, whats_new_now
from app.services.phone.server import Reply, Request
from app.services.phone.server_control import ServerControl
from app.services.settings import SettingsService
from app.services.updates import UpdateError

NOW = datetime(2026, 11, 30, 9, 0, tzinfo=UTC)


def phone(manager: bool = True) -> PairedPhone:
    return PairedPhone(
        id="dev1", name="Tablet", token_hash="h", profile_id=1, paired_at=NOW, manager=manager
    )


class FakeUpdates:
    def __init__(self) -> None:
        self.current = "3.30.0"
        self.installable = True
        self.previous_version: str | None = "3.29.0"
        self.returns_to_window = False
        self.latest = "3.31.0"
        self.error: UpdateError | None = None
        self.staged: list[str] = []
        self.went_back = 0
        # The release / beta choice (docs/companion/2026-12-31-release-and-beta-contract.md)
        self.channel = "release"
        self.channel_offered = True
        self.keeps: str | None = None
        self.set_to: list[str] = []
        self.write_works = True

    async def set_channel(self, word: str) -> bool:
        self.set_to.append(word)
        if not self.write_works or word not in ("release", "beta"):
            return False
        self.channel = word
        return True

    async def check(self) -> UpdateInfo:
        if self.error is not None:
            raise self.error
        newer = self.latest != self.current
        return UpdateInfo(current=self.current, latest=self.latest, available=newer,
                          installable=self.installable)

    async def stage(self) -> str:
        self.staged.append(self.latest)
        return self.latest

    async def go_back(self) -> bool:
        self.went_back += 1
        return True


class PcCase(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        folder = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(folder.cleanup)
        self.db = await Database.open(Path(folder.name) / "library.db")
        self.addAsyncCleanup(self.db.close)
        self.settings = await SettingsService.load(self.db.settings)
        self.updates = FakeUpdates()
        self.control = ServerControl()
        self.restarts: list[bool] = []
        patcher = mock.patch.object(server_control, "STOP_DELAY_S", 0.01)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.trayed: list[bool] = []

        async def keep_tray() -> None:
            self.trayed.append(True)

        self.routes = PhonePc(
            self.updates, self.settings, self.control, lambda: "server", keep_tray=keep_tray
        ).routes()

    def on_a_windows_server(self) -> None:
        with (
            mock.patch.object(sys, "platform", "win32"),
            mock.patch.object(server_control, "in_image", return_value=False),
        ):
            self.control.attach(self.restarts.append)

    async def ask(self, method: str, path: str, body: dict[str, Any] | None = None, *,
                  manager: bool = True, peer: str = "127.0.0.1") -> Reply:
        handler = self.routes[(method, path)]
        return await handler(Request(method, path, {}, body or {}, phone(manager), peer_address=peer))


class ReadTests(PcCase):
    async def test_the_page(self) -> None:
        body = (await self.ask("GET", "/v1/pc", manager=False)).body
        self.assertEqual((body["version"], body["run_mode"]), ("3.30.0", "server"))
        self.assertEqual((body["installable"], body["previous_version"]), (True, "3.29.0"))
        self.assertIs(body["auto_update"], True)
        self.assertIsNone(body["update"])  # no check yet
        self.assertIs(body["restarts_at_once"], False)

    def test_whats_new_is_the_newest_at_most_this_version(self) -> None:
        notes = whats_new_now("3.30.0")
        self.assertEqual(notes["version"], "3.30.0")
        self.assertTrue(notes["lines"])
        self.assertEqual(whats_new_now("3.28.5")["version"], "3.28.1")
        self.assertEqual(whats_new_now("4.2.0")["features"][0]["title"], "News for what you follow")
        self.assertEqual(whats_new_now("4.1.0")["features"], [])  # only the newest release keeps its Features
        self.assertEqual(whats_new_now("3.28.0")["features"], [])  # older releases: lines only


class ChannelTests(PcCase):
    """Settings › Updates & backup's "Which versions do you get?" (contract 2026-12-31 §4)."""

    async def test_the_page_says_where_it_stands_in_words(self) -> None:
        channel = (await self.ask("GET", "/v1/pc", manager=False)).body["channel"]
        self.assertEqual(
            channel,
            {
                "offered": True,
                "value": "release",
                "keeps": None,
                "title": "Which versions do you get?",
                "release_text": "Tried by others first.",
                "beta_text": "New things first, sometimes with rough edges.",
                "keeps_text": None,
            },
        )

    async def test_a_beta_copy_back_on_release_keeps_its_version(self) -> None:
        self.updates.keeps = "4.4.1"
        channel = (await self.ask("GET", "/v1/pc")).body["channel"]
        self.assertEqual(channel["keeps"], "4.4.1")
        self.assertEqual(channel["keeps_text"], "You keep version 4.4.1 until a newer release comes out.")

    async def test_the_words_are_in_the_pcs_language(self) -> None:
        from app.i18n import set_language

        self.addCleanup(set_language, "en")
        set_language("nl")
        self.updates.keeps = "4.4.1"
        channel = (await self.ask("GET", "/v1/pc")).body["channel"]
        self.assertEqual(channel["title"], "Welke versies krijg je?")
        self.assertEqual(channel["release_text"], "Eerst door anderen uitgeprobeerd.")
        self.assertEqual(channel["beta_text"], "Nieuwe dingen als eerste, soms met oneffenheden.")
        self.assertEqual(channel["keeps_text"], "Je houdt versie 4.4.1 totdat er een nieuwere release uitkomt.")

    async def test_not_offered_where_the_copy_cannot_update_itself(self) -> None:
        self.updates.channel_offered = False
        channel = (await self.ask("GET", "/v1/pc")).body["channel"]
        self.assertIs(channel["offered"], False)
        reply = await self.ask("PUT", "/v1/pc/channel", {"channel": "beta"})
        self.assertEqual((reply.status, reply.body["error"]), (409, "failed"))
        self.assertTrue(reply.body["message"])
        self.assertEqual(self.updates.set_to, [])

    async def test_to_beta_changes_then_looks_at_once(self) -> None:
        reply = await self.ask("PUT", "/v1/pc/channel", {"channel": "beta"})
        self.assertEqual(reply.status, 200)
        self.assertEqual(reply.body["channel"]["value"], "beta")
        self.assertEqual(reply.body["update"], {"latest": "3.31.0", "available": True, "skipped": False})
        self.assertNotIn("check_failed", reply.body)
        self.assertEqual(self.updates.set_to, ["beta"])
        self.assertEqual(self.updates.staged, [])  # looking is not installing

    async def test_a_check_that_fails_does_not_undo_the_change(self) -> None:
        self.updates.error = UpdateError("Could not reach GitHub.")
        reply = await self.ask("PUT", "/v1/pc/channel", {"channel": "beta"})
        self.assertEqual(reply.status, 200)
        self.assertEqual(reply.body["channel"]["value"], "beta")
        self.assertIs(reply.body["check_failed"], True)
        self.assertIsNone(reply.body["update"])

    async def test_back_to_release_also_looks(self) -> None:
        await self.ask("PUT", "/v1/pc/channel", {"channel": "beta"})
        self.updates.keeps = "4.4.1"
        reply = await self.ask("PUT", "/v1/pc/channel", {"channel": "release"})
        self.assertEqual(reply.body["channel"]["value"], "release")
        self.assertEqual(reply.body["channel"]["keeps"], "4.4.1")

    async def test_the_same_choice_is_a_200_without_a_check(self) -> None:
        self.updates.error = UpdateError("would fail")
        reply = await self.ask("PUT", "/v1/pc/channel", {"channel": "release"})
        self.assertEqual(reply.status, 200)
        self.assertNotIn("check_failed", reply.body)
        self.assertEqual(self.updates.set_to, [])

    async def test_nothing_but_the_two_words(self) -> None:
        for body in ({}, {"channel": "nightwatch"}, {"channel": 1}, {"channel": None}, {"channel": "Beta"},
                     {"channel": "beta", "more": True}, {"value": "beta"}):
            with self.subTest(body=body):
                reply = await self.ask("PUT", "/v1/pc/channel", body)
                self.assertEqual((reply.status, reply.body["error"]), (400, "bad_request"))
        self.assertEqual(self.updates.set_to, [])

    async def test_only_a_manager_on_this_pc(self) -> None:
        for peer in ("192.168.1.30", "100.64.0.7", ""):
            with self.subTest(peer=peer):
                reply = await self.ask("PUT", "/v1/pc/channel", {"channel": "beta"}, peer=peer)
                self.assertEqual((reply.status, reply.body["error"]), (403, "not_local"))
        reply = await self.ask("PUT", "/v1/pc/channel", {"channel": "beta"}, manager=False)
        self.assertEqual((reply.status, reply.body["error"]), (403, "not_manager"))
        self.assertEqual(self.updates.set_to, [])

    async def test_a_file_that_cannot_be_written_is_said(self) -> None:
        self.updates.write_works = False
        reply = await self.ask("PUT", "/v1/pc/channel", {"channel": "beta"})
        self.assertEqual((reply.status, reply.body["error"]), (409, "failed"))
        self.assertEqual(self.updates.channel, "release")

    async def test_the_log_gives_the_word_and_the_device_only(self) -> None:
        with self.assertLogs("app.services.phone.pc_status", "INFO") as logs:
            await self.ask("PUT", "/v1/pc/channel", {"channel": "beta"})
        text = "\n".join(logs.output)
        self.assertIn("beta", text)
        self.assertIn("dev1", text)


class CheckTests(PcCase):
    async def test_check(self) -> None:
        body = (await self.ask("POST", "/v1/pc/check-update")).body
        self.assertEqual(body["update"], {"latest": "3.31.0", "available": True, "skipped": False})
        self.updates.error = UpdateError("Could not reach GitHub.")
        reply = await self.ask("POST", "/v1/pc/check-update")
        self.assertEqual((reply.status, reply.body["message"]), (502, "Could not reach GitHub."))


class InstallTests(PcCase):
    async def test_made_ready_installed_at_the_next_close(self) -> None:
        reply = await self.ask("POST", "/v1/pc/install-update")
        self.assertEqual(reply.status, 200)
        self.assertEqual((reply.body["ready"], reply.body["restarts_now"]), ("3.31.0", False))
        self.assertEqual(self.updates.staged, ["3.31.0"])

    async def test_a_windows_server_restarts_at_once(self) -> None:
        self.on_a_windows_server()
        reply = await self.ask("POST", "/v1/pc/install-update")
        self.assertEqual((reply.status, reply.body["restarts_now"]), (202, True))
        self.assertIs(reply.body["waits_for_player"], False)
        self.assertEqual(self.restarts, [])  # the answer leaves first
        await asyncio.sleep(0.05)
        self.assertEqual(self.restarts, [True])

    async def test_never_where_it_cant_update_itself(self) -> None:
        self.updates.installable = False  # the Docker image, a development copy
        reply = await self.ask("POST", "/v1/pc/install-update")
        self.assertEqual(reply.status, 409)
        reply = await self.ask("POST", "/v1/pc/go-back")
        self.assertEqual(reply.status, 409)
        self.assertEqual((self.updates.staged, self.updates.went_back), ([], 0))

    async def test_nothing_newer(self) -> None:
        self.updates.latest = "3.30.0"
        reply = await self.ask("POST", "/v1/pc/install-update")
        self.assertEqual(reply.status, 409)
        self.assertEqual(self.updates.staged, [])

    async def test_go_back(self) -> None:
        reply = await self.ask("POST", "/v1/pc/go-back")
        self.assertEqual((reply.status, reply.body["going_back_to"]), (200, "3.29.0"))
        self.assertEqual(self.updates.went_back, 1)
        self.assertNotIn("opens_window", reply.body)
        self.assertEqual(self.trayed, [])
        self.updates.previous_version = None
        self.assertEqual((await self.ask("POST", "/v1/pc/go-back")).status, 409)

    async def test_going_back_to_a_version_with_only_the_window(self) -> None:
        self.updates.returns_to_window = True
        reply = await self.ask("POST", "/v1/pc/go-back")
        self.assertIs(reply.body["opens_window"], True)
        self.assertEqual(self.trayed, [True])  # Start with Windows opens the window again

    async def test_auto_update(self) -> None:
        body = (await self.ask("PUT", "/v1/pc/auto-update", {"on": False})).body
        self.assertIs(body["auto_update"], False)
        self.assertEqual((await self.ask("PUT", "/v1/pc/auto-update", {"on": "no"})).status, 400)

    async def test_only_a_managers_tap(self) -> None:
        for method, path in (("POST", "/v1/pc/check-update"), ("POST", "/v1/pc/install-update"),
                             ("POST", "/v1/pc/go-back"), ("PUT", "/v1/pc/auto-update")):
            with self.subTest(path=path):
                reply = await self.ask(method, path, {"on": False}, manager=False)
                self.assertEqual(reply.status, 403)
        self.assertEqual((self.updates.staged, self.updates.went_back), ([], 0))
        self.assertIs(self.settings.current.auto_update, True)


if __name__ == "__main__":
    unittest.main()
