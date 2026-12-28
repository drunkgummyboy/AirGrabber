"""Delete files in the composition root (app/services/__init__.py): the pieces are joined the way the contract says, over a
real `Services` in a temporary data folder. No network, no MediaForge running."""

from __future__ import annotations

import asyncio
import tempfile
import unittest
from datetime import UTC, datetime
from pathlib import Path
from unittest import mock

import httpx

from app.config import AppPaths
from app.forge.core.deleted import TitleMark
from app.forge.models.media import MediaKind
from app.models import GrabTarget, MediaType
from app.models.deleted import DeletedMark
from app.services import Services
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
        self.services = await Services.create(AppPaths(Path(tmp.name)))
        self.addAsyncCleanup(self.services.aclose)

    async def marks(self) -> list[tuple[str, int]]:
        rows = await self.services.deleted_marks._library._db.fetch_all("SELECT kind, tmdb_id FROM deleted_marks WHERE ended_at IS NULL")
        return [(r["kind"], r["tmdb_id"]) for r in rows]

    async def test_it_is_off_until_mediaforge_runs_and_has_its_loop_and_kinds(self) -> None:
        self.assertFalse(self.services.delete_files.available)
        assert self.services.phone.delete_available is not None
        self.assertFalse(self.services.phone.delete_available())
        routes = self.services.phone._routes_factory()
        for key in (("POST", "/v1/delete/look"), ("POST", "/v1/delete"), ("GET", "/v1/deleted"), ("DELETE", "/v1/deleted"),
                    ("DELETE", "/v1/deleted/{id}"), ("POST", "/v1/deleted/{id}/restore")):
            self.assertIn(key, routes)
        self.assertIn("deleted-look", TASK_NAMES)
        self.assertIn("files_deleted", KEPT_KINDS)
        self.assertIn("deleted_changed", PAGE_EVENTS)
        self.assertNotIn("deleted_changed", KEPT_KINDS)  # a page signal, not a bell entry

    async def test_a_put_back_by_mediaforges_own_road_ends_the_marks_of_those_titles(self) -> None:
        library = self.services.deleted_marks._library
        await library.mark_deleted(
            [DeletedMark(kind="movie", tmdb_id=603), DeletedMark(kind="movie", tmdb_id=604)], now=datetime.now(UTC)
        )
        self.services._forge_put_back((TitleMark(MediaKind.MOVIE, 603),))
        await self.services.delete_files.aclose()
        self.assertEqual(await self.marks(), [("movie", 604)])

    async def test_the_persons_own_download_click_ends_the_mark_of_that_film(self) -> None:
        library = self.services.deleted_marks._library
        await library.mark_deleted([DeletedMark(kind="movie", tmdb_id=603)], now=datetime.now(UTC))
        self.services.downloads.picked(GrabTarget(media_type=MediaType.MOVIE, media_id=603))
        await self.services.deleted_marks.aclose()
        self.assertEqual(await self.marks(), [])


if __name__ == "__main__":
    unittest.main()
