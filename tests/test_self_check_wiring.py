"""The check after an update in the composition root (app/services/__init__.py): joined as the contract says, over a real
`Services` in a temporary data folder. No network; this folder holds `tests/`, so the real check is off here."""

from __future__ import annotations

import asyncio
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import httpx

from app import identity
from app.config import AppPaths
from app.services import Services
from app.services import self_check as self_check_module
from app.services.background import TASK_NAMES
from app.services.notice_store import KEPT_KINDS
from app.services.notices import PAGE_EVENTS


class Wiring(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(tmp.cleanup)
        asyncio.get_running_loop().slow_callback_duration = 1.0
        patch = mock.patch.object(httpx.AsyncClient, "send", side_effect=AssertionError("no network calls"))
        patch.start()
        self.addCleanup(patch.stop)
        self.root = Path(tmp.name)
        self.services = await Services.create(AppPaths(self.root))
        self.addAsyncCleanup(self.services.aclose)

    async def test_it_does_not_apply_in_a_folder_with_tests(self) -> None:
        self.assertFalse(self.services.self_check.available)
        self.assertIsNone(self.services.self_check.view())
        self.assertIs(self.services.phone.self_check, self.services.self_check)
        await self.services.self_check.check()  # nothing is looked at here
        self.assertFalse((self.root / self_check_module.FILE).exists())

    async def test_it_has_its_loop_routes_and_kinds(self) -> None:
        routes = self.services.phone._library_free_routes()
        for key in (("POST", "/v1/windows/check"), ("POST", "/v1/windows/check/{id}/repair"), ("DELETE", "/v1/windows/check/{id}")):
            self.assertIn(key, routes)
        self.assertIn("self-check", TASK_NAMES)
        self.assertIn("self_check_missing", KEPT_KINDS)
        self.assertIn("self_check_changed", PAGE_EVENTS)
        self.assertNotIn("self_check_changed", KEPT_KINDS)  # a page signal, not a bell entry

    async def test_the_message_is_one_kept_notice_for_managers(self) -> None:
        check = self.services.self_check
        check._told(["vlc", "qbittorrent"])
        (notice,) = self.services.notices.of_kind("self_check_missing")
        self.assertTrue(notice.for_managers)
        self.assertEqual(notice.values, {"items": "vlc,qbittorrent", "count": 2})

    async def test_a_change_is_a_page_event(self) -> None:
        self.services.self_check._changed()
        self.assertEqual(len(self.services.notices.of_kind("self_check_changed")), 1)

    async def test_it_applies_only_on_windows_to_an_installed_copy_that_does_its_own_work(self) -> None:
        check = self.services.self_check
        with (
            mock.patch("app.services.sys.platform", "win32"),
            mock.patch("app.config.in_image", lambda: False),
            mock.patch("app.services.updates.is_development_copy", lambda folder: False),
        ):
            self.assertTrue(check.available)
            await self.services.settings.update(client_only=True)
            self.assertFalse(check.available)  # this PC leaves the work to another
            await self.services.settings.update(client_only=False)
            self.assertTrue(check.available)
            with mock.patch("app.services.sys.platform", "linux"):
                self.assertFalse(check.available)
            with mock.patch("app.config.in_image", lambda: True):
                self.assertFalse(check.available)
            with mock.patch("app.services.updates.is_development_copy", lambda folder: True):
                self.assertFalse(check.available)

    async def test_the_owners_test_copy_leaves_its_shared_names_alone(self) -> None:
        # the quiet repairs (shortcuts, entry, registry) are the real AirGrabber's names: not for the test copy
        with mock.patch.object(identity, "TEST_COPY", True):
            self.assertFalse(self.services.self_check._quiet_allowed())
        with mock.patch.object(identity, "TEST_COPY", False):
            self.assertTrue(self.services.self_check._quiet_allowed())


if __name__ == "__main__":
    unittest.main()
