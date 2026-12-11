"""Without a library the calendar, search and Download answer too, and open pages hear when the
library changes (`library_changed`, 2026-12-11)."""

from __future__ import annotations

import asyncio
import json
import tempfile
import unittest
from datetime import UTC, datetime
from pathlib import Path

from app.config import AppPaths
from app.models import PairedPhone
from app.services import Services
from app.services.phone.server import Reply, Request

# What isn't about what is had.
BROWSE = {
    ("GET", "/v1/coming-up"),
    ("POST", "/v1/download"),
    ("POST", "/v1/releases"),
    ("POST", "/v1/grab"),
    ("GET", "/v1/find"),
    ("GET", "/v1/find/series/{id}"),
    ("POST", "/v1/shows/{id}/fix-match"),
    ("GET", "/v1/title"),
    ("GET", "/v1/person"),
    ("GET", "/v1/collection/{tmdb_id}"),
}
# What is: these stay 409 without a library.
ABOUT_WHAT_IS_HAD = {
    ("POST", "/v1/shows/{id}/missing"),
    ("GET", "/v1/library"),
    ("GET", "/v1/library-page"),
    ("GET", "/v1/suggestions"),
    ("PUT", "/v1/on-phone"),
}


class WithoutALibraryTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        asyncio.get_running_loop().slow_callback_duration = 1.0  # httpx loads its CA bundle
        folder = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(folder.cleanup)
        self.services = await Services.create(AppPaths(Path(folder.name)))
        self.addAsyncCleanup(self.services.aclose)

    def changes(self) -> list[str]:
        return [
            str(notice.values["source"])
            for notice in self.services.notices.after(0)
            if notice.kind == "library_changed"
        ]

    async def test_browsing_answers_without_a_library(self) -> None:
        free = set(self.services.phone._library_free_routes())
        guarded = set(self.services.phone._routes_factory())
        self.assertEqual(BROWSE - free, set())
        self.assertEqual(BROWSE & guarded, set())
        self.assertEqual(ABOUT_WHAT_IS_HAD - guarded, set())
        self.assertEqual(ABOUT_WHAT_IS_HAD & free, set())

    async def test_the_calendar_answers_a_fresh_server(self) -> None:
        phone = PairedPhone(
            id="d", name="This PC", token_hash="0" * 64,
            profile_id=self.services.profiles.current_id, paired_at=datetime.now(UTC),
        )
        handler = self.services.phone._library_free_routes()[("GET", "/v1/coming-up")]
        reply = await handler(Request("GET", "/v1/coming-up", {}, {}, phone))
        assert isinstance(reply, Reply)
        self.assertEqual((reply.status, reply.body["items"]), (200, []))

    async def test_a_change_to_the_folders_is_said_without_their_paths(self) -> None:
        await self.services.settings.update(film_folders=("Z:\\Private films",))
        self.assertEqual(self.changes(), ["folders"])
        await self.services.settings.update(calendar_weeks=2)  # nothing of the library
        self.assertEqual(self.changes(), ["folders"])
        everything = json.dumps([one.as_json() for one in self.services.notices.after(0)])
        self.assertNotIn("Private", everything)

    async def test_what_a_source_has_changing_is_said_with_its_source(self) -> None:
        await self.services.folder_library.switch_off()
        self.assertEqual(self.changes(), ["folders"])
        await self.services.plex.disconnect()
        self.assertEqual(self.changes(), ["folders", "plex"])
