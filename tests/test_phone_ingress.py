"""The away helper's door into the phone server (docs/companion/2026-11-30-old-window-contract.md,
part 38): a PROXY line names the tailnet address, which is then the peer; nothing that trusts a
loopback peer works through it."""

from __future__ import annotations

import asyncio
import unittest
from unittest import mock

from app.services.phone import server as server_module
from app.services.phone.proxy_line import PROXY_ACK, is_tailnet_address, parse_proxy_line
from app.services.phone.server import Reply, Request, is_loopback
from tests.test_phone_server import Answer, ServerCase, _close, _is_whole

LINE = b"PROXY TCP4 100.101.102.103 100.64.0.9 51234 58760\r\n"


class ProxyLineTests(unittest.TestCase):
    def test_a_good_line_names_both_tailnet_addresses(self) -> None:
        peer = parse_proxy_line(LINE)
        assert peer is not None
        self.assertEqual((peer.source, peer.destination), ("100.101.102.103", "100.64.0.9"))

    def test_the_ipv6_form_works(self) -> None:
        line = b"PROXY TCP6 fd7a:115c:a1e0::1 fd7a:115c:a1e0::2 5 6\r\n"
        peer = parse_proxy_line(line)
        assert peer is not None
        self.assertEqual(peer.source, "fd7a:115c:a1e0::1")

    def test_nothing_off_the_tailnet_passes(self) -> None:
        for line in (
            b"PROXY TCP4 127.0.0.1 100.64.0.9 1 2\r\n",  # the PC itself
            b"PROXY TCP4 192.168.1.5 100.64.0.9 1 2\r\n",  # the home network, not the tailnet
            b"PROXY TCP4 100.101.102.103 192.168.1.2 1 2\r\n",  # the PC reached on another address
            b"PROXY TCP4 100.128.0.1 100.64.0.9 1 2\r\n",  # just past 100.64.0.0/10
            b"PROXY TCP6 ::1 fd7a:115c:a1e0::2 1 2\r\n",
            b"PROXY TCP6 fd00::1 fd7a:115c:a1e0::2 1 2\r\n",
        ):
            with self.subTest(line=line):
                self.assertIsNone(parse_proxy_line(line))

    def test_anything_malformed_is_refused(self) -> None:
        for line in (
            b"",
            b"PROXY TCP4 100.101.102.103 100.64.0.9 1 2",  # no line end
            b"PROXY TCP4 100.101.102.103 100.64.0.9 1 2\n",  # a bare newline
            b"PROXY UNKNOWN\r\n",
            b"PROXY TCP4 100.101.102.103 100.64.0.9 1\r\n",  # a port short
            b"PROXY TCP4 100.101.102.103 100.64.0.9 0 2\r\n",
            b"PROXY TCP4 100.101.102.103 100.64.0.9 70000 2\r\n",
            b"PROXY TCP4 100.101.102.103 100.64.0.9 x 2\r\n",
            b"PROXY TCP6 100.101.102.103 100.64.0.9 1 2\r\n",  # the family lies
            b"PROXY TCP4 fd7a:115c:a1e0::1 fd7a:115c:a1e0::2 1 2\r\n",
            b"proxy TCP4 100.101.102.103 100.64.0.9 1 2\r\n",
            b"PROXY TCP4 100.101.102.103 100.64.0.9 1 2 3\r\n",
            b"PROXY TCP4 100.101.102.103 100.64.0.9 1 2\r\n" + b"x" * 200,
            "PROXY TCP4 100.101.102.103 100.64.0.9 1 é2\r\n".encode(),
        ):
            with self.subTest(line=line):
                self.assertIsNone(parse_proxy_line(line))

    def test_what_is_a_tailnet_address(self) -> None:
        self.assertTrue(is_tailnet_address("100.64.0.1"))
        self.assertTrue(is_tailnet_address("100.127.255.254"))
        self.assertTrue(is_tailnet_address("::ffff:100.101.102.103"))
        self.assertFalse(is_tailnet_address("100.63.255.255"))
        self.assertFalse(is_tailnet_address("10.0.0.1"))
        self.assertFalse(is_tailnet_address("not an address"))


class IngressTests(ServerCase):
    async def _ingress(self, extra: dict[tuple[str, str], server_module.Handler] | None = None) -> int:
        await self._start(extra)
        return await self.server.start_ingress()

    async def _through_the_door(
        self, port: int, line: bytes = LINE, request: bytes | None = None
    ) -> Answer | None:
        """As the helper does: the PROXY line, the one-byte ACK, then the phone's TLS."""
        reader, writer = await asyncio.open_connection("127.0.0.1", port)
        try:
            writer.write(line)
            await writer.drain()
            ack = await asyncio.wait_for(reader.read(1), 3)
            if ack != PROXY_ACK:
                return None
            await writer.start_tls(self.client_tls)
            writer.write(
                request
                or f"GET /v1/hello HTTP/1.1\r\nHost: pc\r\nAuthorization: Bearer {self.token}\r\n\r\n".encode()
            )
            await writer.drain()
            received = b""
            while not _is_whole(received):
                chunk = await asyncio.wait_for(reader.read(65536), 5)
                if not chunk:
                    break
                received += chunk
            return Answer(received)
        finally:
            await _close(writer)

    async def test_the_tailnet_address_is_the_peer_and_the_pc_is_never_loopback(self) -> None:
        port = await self._ingress()
        answer = await self._through_the_door(port)
        assert answer is not None
        self.assertEqual(answer.status, 200)
        [seen] = self.seen
        self.assertEqual(seen.peer_address, "100.101.102.103")
        self.assertEqual(seen.local_address, "100.64.0.9")
        self.assertFalse(is_loopback(seen.peer_address))
        self.assertFalse(is_loopback(seen.local_address))

    async def test_the_pcs_own_door_still_sees_a_loopback_peer(self) -> None:
        await self._start()
        await self.server.start_ingress()
        await self._call("GET", "/v1/hello", token=self.token)
        self.assertTrue(is_loopback(self.seen[0].peer_address))

    async def test_the_pairing_code_and_pc_only_actions_never_work_through_it(self) -> None:
        """Handlers that trust a loopback peer read `is_loopback(request.peer_address)`."""

        async def pc_only(request: Request) -> Reply:
            return Reply(200 if is_loopback(request.peer_address) else 403, {})

        port = await self._ingress({("GET", "/v1/pc-only"): pc_only})
        request = f"GET /v1/pc-only HTTP/1.1\r\nHost: pc\r\nAuthorization: Bearer {self.token}\r\n\r\n".encode()
        answer = await self._through_the_door(port, request=request)
        assert answer is not None
        self.assertEqual(answer.status, 403)
        direct = await self._call("GET", "/v1/pc-only", token=self.token)
        self.assertEqual(direct.status, 200)

    async def test_a_wrong_line_is_dropped_without_an_ack(self) -> None:
        port = await self._ingress()
        for line in (
            b"PROXY TCP4 127.0.0.1 100.64.0.9 1 2\r\n",
            b"PROXY TCP4 192.168.1.5 100.64.0.9 1 2\r\n",
            b"GET /v1/hello HTTP/1.1\r\n",
            b"\x16\x03\x01\x02\x00\r\n",  # a TLS greeting where the line should be
        ):
            with self.subTest(line=line):
                self.assertIsNone(await self._through_the_door(port, line))
        self.assertEqual(self.seen, [])

    async def test_a_connection_that_sends_no_line_is_dropped(self) -> None:
        port = await self._ingress()
        with mock.patch.object(server_module, "INGRESS_TIMEOUT", 0.2):
            reader, writer = await asyncio.open_connection("127.0.0.1", port)
            try:
                self.assertEqual(await asyncio.wait_for(reader.read(1), 3), b"")
            finally:
                await _close(writer)

    async def test_the_door_stays_the_same_and_closes_with_the_server(self) -> None:
        port = await self._ingress()
        self.assertEqual(await self.server.start_ingress(), port)
        await self.server.stop()
        self.assertIsNone(self.server.ingress_port)
        with self.assertRaises(OSError):
            await asyncio.open_connection("127.0.0.1", port)

    async def test_a_phone_without_a_token_is_still_refused_through_it(self) -> None:
        port = await self._ingress()
        answer = await self._through_the_door(
            port, request=b"GET /v1/hello HTTP/1.1\r\nHost: pc\r\n\r\n"
        )
        assert answer is not None
        self.assertEqual((answer.status, answer.body["error"]), (401, "not_paired"))

    async def test_the_log_never_names_an_address(self) -> None:
        port = await self._ingress()
        with self.assertLogs(level="DEBUG") as logged:
            await self._through_the_door(port)
            await self._through_the_door(port, b"PROXY TCP4 192.168.1.5 100.64.0.9 1 2\r\n")
            server_module.log.debug("end")
        said = "\n".join(logged.output)
        for secret in ("100.101.102.103", "100.64.0.9", "192.168.1.5"):
            self.assertNotIn(secret, said)


if __name__ == "__main__":
    unittest.main()
