"""Without a library the calendar, search and Download answer too, and open pages hear when the
library changes (`library_changed`, 2026-12-11)."""

from __future__ import annotations

import asyncio
import json
import tempfile
import unittest
from datetime import UTC, date, datetime
from pathlib import Path
from unittest import mock

from app.config import AppPaths
from app.models import Movie, PairedPhone
from app.services import Services
from app.services.discovery import DigitalFilm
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

    async def test_the_download_journey_answers_a_fresh_server(self) -> None:
        """Put together as AirGrabber runs it, with nothing downloaded yet."""
        phone = PairedPhone(
            id="d", name="This PC", token_hash="0" * 64,
            profile_id=self.services.profiles.current_id, paired_at=datetime.now(UTC),
            manager=True,
        )
        handler = self.services.phone._library_free_routes()[("GET", "/v1/downloads/journey")]
        reply = await handler(Request("GET", "/v1/downloads/journey", {}, {}, phone))
        assert isinstance(reply, Reply)
        self.assertEqual((reply.status, reply.body["titles"]), (200, []))

    async def test_the_bell_keeps_what_was_said(self) -> None:
        """Put together as AirGrabber runs it: a notice posted anywhere is in the bell."""
        phone = PairedPhone(
            id="d", name="This PC", token_hash="0" * 64,
            profile_id=self.services.profiles.current_id, paired_at=datetime.now(UTC),
            manager=True,
        )
        self.services.notices.post("auto_gave_up", label="Stick S01E01")
        handler = self.services.phone._library_free_routes()[("GET", "/v1/bell")]
        reply = await handler(Request("GET", "/v1/bell", {}, {}, phone))
        assert isinstance(reply, Reply)
        self.assertEqual(reply.status, 200)
        self.assertEqual([one["kind"] for one in reply.body["items"]], ["auto_gave_up"])
        self.assertEqual(reply.body["unread"], 1)

    async def test_the_one_search_answers_a_fresh_server(self) -> None:
        """Put together as AirGrabber runs it, with no TMDB key: the library group only."""
        phone = PairedPhone(
            id="d", name="This PC", token_hash="0" * 64,
            profile_id=self.services.profiles.current_id, paired_at=datetime.now(UTC),
        )
        handler = self.services.phone._library_free_routes()[("GET", "/v1/search")]
        with mock.patch.object(
            type(self.services.discovery), "has_tmdb_key",
            new_callable=mock.PropertyMock, return_value=False,
        ):
            reply = await handler(Request("GET", "/v1/search", {"q": "dune"}, {}, phone))
        assert isinstance(reply, Reply)
        self.assertEqual((reply.status, reply.body["library"]), (200, []))

    async def test_a_popular_calendar_film_can_go_on_the_watchlist(self) -> None:
        """Put together as AirGrabber runs it: the calendar's films are kept as found."""
        phone = PairedPhone(
            id="d", name="This PC", token_hash="0" * 64,
            profile_id=self.services.profiles.current_id, paired_at=datetime.now(UTC),
        )
        routes = self.services.phone._library_free_routes()
        today = date.today()
        film = DigitalFilm(Movie(id=949, title="Heat"), today, None)
        with mock.patch.object(
            self.services.discovery, "popular_digital", mock.AsyncMock(return_value=[film])
        ):
            query = {"films": "1", "days": "7"}
            reply = await routes[("GET", "/v1/coming-up")](
                Request("GET", "/v1/coming-up", query, {}, phone)
            )
        assert isinstance(reply, Reply)
        self.assertEqual([one["id"] for one in reply.body["films"]], [949])
        added = await routes[("POST", "/v1/watchlist")](
            Request("POST", "/v1/watchlist", {}, {"id": 949}, phone)
        )
        assert isinstance(added, Reply)
        self.assertEqual(added.status, 200, added.body)
        self.assertEqual([one["id"] for one in added.body["films"]], [949])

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
