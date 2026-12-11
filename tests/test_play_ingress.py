"""The away helper's door into the play link server (contract part 38): the phone's player away
from home. A PROXY line names the tailnet address; video and subtitles by token only, never Cast."""

from __future__ import annotations

import asyncio
import unittest
from unittest import mock

from app.services.phone.play_links import PlayLinks
from app.services.phone.proxy_line import PROXY_ACK
from tests.test_play_links import Fetched, LinksCase, _free_port

LINE = b"PROXY TCP4 100.101.102.103 100.64.0.9 51234 58762\r\n"


class PlayDoorTests(LinksCase):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        self.door = await self.links.start_ingress()

    async def through(self, path: str, line: bytes = LINE, headers: str = "") -> Fetched | None:
        """As the helper does: the PROXY line, the one-byte ACK, then the player's plain request."""
        reader, writer = await asyncio.open_connection("127.0.0.1", self.door)
        try:
            writer.write(line)
            await writer.drain()
            if await asyncio.wait_for(reader.read(1), 3) != PROXY_ACK:
                return None
            writer.write(f"GET {path} HTTP/1.1\r\nHost: pc\r\n{headers}\r\n".encode())
            await writer.drain()
            return Fetched(await asyncio.wait_for(reader.read(), 5))
        finally:
            writer.close()

    async def test_a_tailnet_player_gets_the_video_and_its_ranges(self) -> None:
        token, _ = self.links.make(self.video, [])
        whole = await self.through(f"/p/{token}/video.mkv")
        assert whole is not None
        self.assertEqual((whole.status, whole.body), (200, self.data))
        part = await self.through(f"/p/{token}/video.mkv", headers="Range: bytes=2-4\r\n")
        assert part is not None
        self.assertEqual((part.status, part.body), (206, self.data[2:5]))

    async def test_a_wrong_token_or_name_is_a_404_as_at_home(self) -> None:
        token, _ = self.links.make(self.video, [])
        for path in (f"/p/{token}x/video.mkv", f"/p/{token}/video.mp4", "/p/zzz/video.mkv"):
            with self.subTest(path=path):
                answer = await self.through(path)
                assert answer is not None
                self.assertEqual(answer.status, 404)

    async def test_an_expired_link_is_gone_through_the_door_too(self) -> None:
        token, _ = self.links.make(self.video, [])
        self.now = self.now.replace(year=self.now.year + 1)
        answer = await self.through(f"/p/{token}/video.mkv")
        assert answer is not None
        self.assertEqual(answer.status, 404)

    async def test_a_wrong_line_is_dropped_without_an_ack(self) -> None:
        token, _ = self.links.make(self.video, [])
        for line in (
            b"PROXY TCP4 127.0.0.1 100.64.0.9 1 2\r\n",  # the PC itself
            b"PROXY TCP4 192.168.1.5 100.64.0.9 1 2\r\n",  # the home network
            b"GET /p/x/video.mkv HTTP/1.1\r\n",
            b"garbage\r\n",
        ):
            with self.subTest(line=line):
                self.assertIsNone(await self.through(f"/p/{token}/video.mkv", line))

    async def test_cast_sound_streams_stay_home_only(self) -> None:
        cast = mock.MagicMock()
        cast.answer.return_value = (b"HTTP/1.1 200 OK\r\n\r\n", None)
        links = PlayLinks(now=lambda: self.now, cast=cast)
        port = _free_port()
        await links.start(port)
        self.addAsyncCleanup(links.stop)
        door = await links.start_ingress()
        reader, writer = await asyncio.open_connection("127.0.0.1", door)
        writer.write(LINE)
        await writer.drain()
        self.assertEqual(await asyncio.wait_for(reader.read(1), 3), PROXY_ACK)
        writer.write(b"GET /c/token/stream.mp4 HTTP/1.1\r\nHost: pc\r\n\r\n")
        await writer.drain()
        answer = Fetched(await asyncio.wait_for(reader.read(), 5))
        writer.close()
        self.assertEqual(answer.status, 404)
        cast.answer.assert_not_called()
        at_home = await self._home_cast(port)  # the same path from the home network is answered
        self.assertEqual(at_home, 200)
        cast.answer.assert_called_once()

    async def _home_cast(self, port: int) -> int:
        reader, writer = await asyncio.open_connection("127.0.0.1", port)
        writer.write(b"GET /c/token/stream.mp4 HTTP/1.1\r\nHost: pc\r\n\r\n")
        await writer.drain()
        answer = Fetched(await asyncio.wait_for(reader.read(), 5))
        writer.close()
        return answer.status

    async def test_the_door_is_the_same_until_the_server_stops(self) -> None:
        self.assertEqual(await self.links.start_ingress(), self.door)
        self.assertEqual(self.links.ingress_port, self.door)
        await self.links.stop()
        self.assertIsNone(self.links.ingress_port)
        with self.assertRaises(OSError):
            await asyncio.open_connection("127.0.0.1", self.door)


if __name__ == "__main__":
    unittest.main()
