"""Where the health record hears from: the outside services (by kind, never an address) and the
background loops. MockTransport only."""

from __future__ import annotations

import json
import unittest
from typing import Any
from unittest.mock import patch

import httpx

from app.indexers import base as indexer_module
from app.indexers.prowlarr import ProwlarrIndexer
from app.services import plex as plex_module
from app.services import tmdb as tmdb_module
from app.services import tvmaze as tvmaze_module
from app.health import Health


class CallKindTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.health = Health()
        self.status = 503

        def handle(request: httpx.Request) -> httpx.Response:
            return httpx.Response(self.status, json={})

        self.http = httpx.AsyncClient(transport=httpx.MockTransport(handle))
        self.addAsyncCleanup(self.http.aclose)
        for module in (tmdb_module, tvmaze_module, plex_module, indexer_module):
            patcher = patch.object(module, "RECORD", self.health)
            patcher.start()
            self.addCleanup(patcher.stop)

    def calls(self) -> dict[str, Any]:
        found: dict[str, Any] = self.health.as_dict()["calls"]
        self.assertNotIn("secret", json.dumps(found))
        self.assertNotIn("http", json.dumps(found))
        return found

    async def test_tmdb(self) -> None:
        client = tmdb_module.TMDBClient(self.http, lambda: "secretkey", retry_delay=0)

        with self.assertRaises(tmdb_module.TMDBError):
            await client.trending_tv()

        self.assertEqual(self.calls()["tmdb"]["failed"], 3)

    async def test_tvmaze(self) -> None:
        client = tvmaze_module.TVMazeClient(self.http, retry_delay=0)

        with self.assertRaises(tvmaze_module.TVMazeError):
            await client.search_shows("secret show")

        self.assertEqual(self.calls()["tvmaze"]["failed"], 3)

    async def test_plex_by_what_it_asked(self) -> None:
        client = plex_module.PlexClient(self.http, client_id=lambda: "id")

        with self.assertRaises(plex_module.PlexUnreachable):
            await client.identity("http://secret-address:32400")

        self.assertEqual(self.calls()["plex.identity"]["failed"], 1)

    async def test_a_search_site_by_its_name(self) -> None:
        prowlarr = ProwlarrIndexer(
            self.http, url=lambda: "http://secret-address:9696", api_key=lambda: "secretkey",
            retry_delay=0,
        )

        with self.assertRaises(indexer_module.IndexerError):
            await prowlarr.test()

        self.assertEqual(self.calls()["search.prowlarr"]["failed"], 1)


class LoopTests(unittest.TestCase):
    def test_the_health_loop_is_one_of_the_background_loops(self) -> None:
        from app.services.background import TASK_NAMES

        self.assertIn("health", TASK_NAMES)


if __name__ == "__main__":
    unittest.main()
