"""The standalone player's Find subtitles for a file from Explorer, both halves together, in-process (no server
started: the owner's rule; no real %LOCALAPPDATA%): the player host's client (app/player_host/file_subtitles.py)
reads the this-pc.json that the server's handover (app/services/phone/this_pc.py) wrote into a temporary folder,
and its requests reach the server's real route handler (app/services/phone/play.py) through an httpx transport
that does what the server does for them (no device token: a public route; a loopback peer). MediaForge's fetch is
faked."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from typing import Any, cast

import httpx

from app.player_host.client import ServerProblem
from app.player_host.file_subtitles import FileSubtitles, read_this_pc
from app.services.phone import server as phone_server
from app.services.phone.play import PhonePlay
from app.services.phone.server import Request
from app.services.phone.this_pc import ThisPcHandover
from tests.test_phone_play import FakeFinder
from tests.test_phone_this_pc import handover_allowed

ROUTE = ("POST", "/v1/play/file/subtitles")


class JointTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.local = Path(tmp.name) / "local"  # stands for %LOCALAPPDATA%
        self.videos = Path(tmp.name) / "videos"
        self.videos.mkdir()
        self.film = self.videos / "Dune.2021.1080p.WEB.x264-GROUP.mkv"
        self.film.write_bytes(b"")
        allowed = handover_allowed()
        allowed.__enter__()
        self.addCleanup(allowed.__exit__, None, None, None)
        self.handover = ThisPcHandover(self.local / "AirGrabber")
        await self.handover.publish("pc-1", 58760, "AB:CD")
        self.finder: FakeFinder | None = FakeFinder("saved")
        settings: Any = None
        self.page = PhonePlay(
            lambda: settings, cast(Any, None), cast(Any, None), cast(Any, None), cast(Any, None), None,
            subtitles=lambda: cast(Any, self.finder),
            file_secret_ok=self.handover.file_secret_ok,
            windows=lambda: True,
        )
        self.handler = self.page.file_routes()[ROUTE]
        self.pinned: list[tuple[str, str]] = []
        self.sent: list[httpx.Request] = []

        async def pin(base: str, fingerprint: str) -> bool:
            self.pinned.append((base, fingerprint))
            return True

        self.client = FileSubtitles(
            read=lambda: read_this_pc(lambda: self.local),
            pin=pin,
            transport=httpx.MockTransport(self.serve),
        )

    async def serve(self, sent: httpx.Request) -> httpx.Response:
        """What the server does for this route: no token (a public route), the TCP peer as the address."""
        self.sent.append(sent)
        assert ROUTE in phone_server._PUBLIC_ROUTES
        assert "authorization" not in sent.headers
        headers = {name.lower(): value for name, value in sent.headers.items()}
        request = Request("POST", sent.url.path, {}, json.loads(sent.content), None, headers,
                          local_address="127.0.0.1", peer_address="127.0.0.1")
        reply = await self.handler(request)
        return httpx.Response(reply.status, json=reply.body)

    async def test_found_and_loaded_from_beside_the_file(self) -> None:
        found = await self.client.fetch(str(self.film), "en")
        self.assertEqual((found.outcome, found.path), ("saved", str(self.videos / "Dune.2021.1080p.WEB.x264-GROUP.en.srt")))
        self.assertEqual(self.pinned, [("https://127.0.0.1:58760", "AB:CD")])  # this-pc.json's port and fingerprint
        assert self.finder is not None
        (_, languages, identity), = self.finder.asked
        self.assertEqual((languages, identity.release), (["en"], self.film.name))

    async def test_a_restarted_server_is_read_again(self) -> None:
        """The host read the old secret; the server restarted (a new one): 403, then this-pc.json again."""
        stale = read_this_pc(lambda: self.local)
        assert stale is not None
        calls = iter([stale, None])

        def read() -> Any:
            first = next(calls, None)
            return first if first is not None else read_this_pc(lambda: self.local)

        await self.handover.publish("pc-1", 58760, "AB:CD")  # a new run: a new secret
        client = FileSubtitles(read=read, pin=lambda base, fp: _true(), transport=httpx.MockTransport(self.serve))
        found = await client.fetch(str(self.film), "en")
        self.assertEqual(found.outcome, "saved")
        self.assertEqual([one.url.path for one in self.sent], ["/v1/play/file/subtitles"] * 2)

    async def test_mediaforge_off_and_a_file_thats_gone(self) -> None:
        self.finder = None
        with self.assertRaises(ServerProblem) as off:
            await self.client.fetch(str(self.film), "en")
        self.assertEqual(off.exception.kind, "unavailable")
        self.assertTrue(off.exception.message)  # the server's own plain line
        self.finder = FakeFinder("saved")
        with self.assertRaises(ServerProblem) as gone:
            await self.client.fetch(str(self.videos / "Gone.mkv"), "en")
        self.assertEqual(gone.exception.kind, "no_longer_there")

    async def test_no_secret_once_the_server_stopped(self) -> None:
        await self.handover.remove()
        self.assertFalse(self.client.available())  # no this-pc.json: Find subtitles stays off


async def _true() -> bool:
    return True
