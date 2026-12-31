"""Linking to a TV and opening its app (app/services/tv_link): the wire's few messages against hand-made bytes, the key,
and the link against a fake TV on loopback streams (tests/tv_link_fake.py). Never a real TV."""

from __future__ import annotations

import asyncio
import logging
import ssl
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from app import identity
from app.services.tv_link import keys, service, wire
from app.services.tv_link.service import (
    PAIRING_PORT,
    REMOTE_PORT,
    LinkLost,
    TvLink,
    Unreachable,
    WrongCode,
    tls_opener,
)
from tests.tv_link_fake import _TV, OTHER_CERTIFICATE, FakeTv

TV_ADDRESS = "192.168.1.50"
SECRET_ADDRESS = "192.168.77.88"


class WireTests(unittest.TestCase):
    """Bytes worked out by hand from the protos (varints, tags `field << 3 | type`), so the encoder is checked by
    something other than itself."""

    def test_varints(self) -> None:
        self.assertEqual(wire.varint(0), b"\x00")
        self.assertEqual(wire.varint(127), b"\x7f")
        self.assertEqual(wire.varint(128), b"\x80\x01")
        self.assertEqual(wire.varint(300), b"\xac\x02")
        self.assertEqual(wire.read_varint(b"\xac\x02", 0), (300, 2))
        with self.assertRaises(wire.WireError):
            wire.read_varint(b"\x80", 0)  # cut off
        with self.assertRaises(wire.WireError):
            wire.read_varint(b"\xff" * 11, 0)  # longer than a varint can be

    def test_pairing_request(self) -> None:
        self.assertEqual(
            wire.pairing_request("AirGrabber").hex(),
            "0802" "10c801" "5217" "0a09" "61747672656d6f7465" "120a" "41697247726162626572",
        )

    def test_pairing_options_and_configuration(self) -> None:
        self.assertEqual(wire.pairing_options().hex(), "0802" "10c801" "a201" "08" "0a04" "08031006" "1801")
        self.assertEqual(wire.pairing_configuration().hex(), "0802" "10c801" "f201" "08" "0a04" "08031006" "1001")

    def test_pairing_secret(self) -> None:
        secret = bytes(range(32))
        self.assertEqual(wire.pairing_secret(secret).hex(), "0802" "10c801" "c202" "22" "0a20" + secret.hex())

    def test_remote_configure_and_active(self) -> None:
        self.assertEqual(
            wire.remote_configure(611).hex(),
            "0a1c" "08e304" "1217" "1801" "220131" "2a09" "61747672656d6f7465" "3205" "312e302e30",
        )
        self.assertEqual(wire.remote_set_active(611).hex(), "1203" "08e304")

    def test_ping_response(self) -> None:
        self.assertEqual(wire.ping_response(77).hex(), "4a02" "084d")

    def test_the_only_key_is_wakeup_and_never_power(self) -> None:
        self.assertEqual(wire.wake_key().hex(), "5205" "08e001" "1003")
        self.assertEqual(wire.KEYCODE_WAKEUP, 224)
        self.assertNotEqual(wire.KEYCODE_WAKEUP, 26)  # KEYCODE_POWER can switch a TV off
        keys_sendable = [name for name in dir(wire) if "key" in name.lower() and callable(getattr(wire, name))]
        self.assertEqual(sorted(keys_sendable), ["wake_key"])  # no other key can be made

    def test_launch_app_link(self) -> None:
        link = "airgrabber-tv://open"
        self.assertEqual(wire.launch_app_link(link).hex(), "d205" "16" "0a14" + link.encode().hex())

    def test_what_the_tv_says(self) -> None:
        self.assertEqual(wire.read_remote(bytes.fromhex("0a03" "08e304")), wire.RemoteIn("configure", 611))
        self.assertEqual(wire.read_remote(bytes.fromhex("c202" "02" "0801")), wire.RemoteIn("start", started=True))
        self.assertEqual(wire.read_remote(bytes.fromhex("c202" "00")), wire.RemoteIn("start", started=False))
        self.assertEqual(wire.read_remote(bytes.fromhex("4204" "08051001")), wire.RemoteIn("ping", 5))
        self.assertEqual(wire.read_remote(bytes.fromhex("1202" "0801")).kind, "set_active")
        self.assertEqual(wire.read_remote(bytes.fromhex("1a02" "0801")).kind, "error")
        self.assertEqual(wire.read_remote(bytes.fromhex("f201" "00")).kind, "other")

    def test_what_the_tv_says_while_pairing(self) -> None:
        def outer(status: int, field: int) -> bytes:
            return bytes.fromhex("0802") + b"\x10" + wire.varint(status) + wire.varint(field << 3 | 2) + b"\x00"

        self.assertEqual(wire.read_pairing(outer(200, 11)), wire.PoloIn(200, "request_ack"))
        self.assertEqual(wire.read_pairing(outer(200, 20)), wire.PoloIn(200, "options"))
        self.assertEqual(wire.read_pairing(outer(200, 31)), wire.PoloIn(200, "configuration_ack"))
        self.assertEqual(wire.read_pairing(outer(200, 41)), wire.PoloIn(200, "secret_ack"))
        self.assertEqual(wire.read_pairing(outer(402, 41)).status, 402)

    def test_a_field_it_does_not_know_is_read_past(self) -> None:
        fixed = bytes.fromhex("0d" "01020304")  # field 1, a 4-byte fixed value
        self.assertEqual(wire.parse(fixed + bytes.fromhex("1005")), {2: [5]})
        with self.assertRaises(wire.WireError):
            wire.parse(bytes.fromhex("0a05" "6162"))  # says 5 bytes, holds 2
        with self.assertRaises(wire.WireError):
            wire.parse(bytes.fromhex("0b"))  # a group: not supported

    def test_frames(self) -> None:
        self.assertEqual(wire.frame(b"abc"), b"\x03abc")

    async def _read(self, data: bytes) -> bytes:
        reader = asyncio.StreamReader()
        reader.feed_data(data)
        reader.feed_eof()
        return await wire.read_message(reader)

    def test_reading_a_message(self) -> None:
        self.assertEqual(asyncio.run(self._read(b"\x03abcrest")), b"abc")
        with self.assertRaises(asyncio.IncompleteReadError):
            asyncio.run(self._read(b"\x05ab"))
        with self.assertRaises(wire.WireError):
            asyncio.run(self._read(b"\xff\xff\xff\xff\x7f"))  # a length over the limit
        with self.assertRaises(wire.WireError):
            asyncio.run(self._read(b"\xff" * 8))  # a length that never ends


class KeysTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)

    def test_the_key_is_made_once_in_its_own_folder(self) -> None:
        cert, key = keys.ensure_client(self.root)
        self.assertEqual(cert.parent, self.root / "tv-link")
        self.assertEqual(key.parent, self.root / "tv-link")
        before = (cert.read_bytes(), key.read_bytes())
        again = keys.ensure_client(self.root)
        self.assertEqual(again, (cert, key))
        self.assertEqual((cert.read_bytes(), key.read_bytes()), before)

    def test_it_is_an_rsa_key_with_the_editions_own_name(self) -> None:
        from cryptography import x509
        from cryptography.hazmat.primitives.asymmetric import rsa

        cert, _key = keys.ensure_client(self.root)
        made = x509.load_pem_x509_certificate(cert.read_bytes())
        self.assertIsInstance(made.public_key(), rsa.RSAPublicKey)
        self.assertEqual(made.subject.rfc4514_string(), f"CN={identity.NAMES.folder}")

    def test_a_damaged_certificate_is_made_again(self) -> None:
        cert, key = keys.ensure_client(self.root)
        before = key.read_bytes()
        cert.write_bytes(b"not a certificate")
        keys.ensure_client(self.root)
        self.assertNotEqual(key.read_bytes(), before)  # a new key beside the new certificate
        keys.ensure_client(self.root)

    def test_the_secret_needs_the_code_on_the_screen(self) -> None:
        cert, _key = keys.ensure_client(self.root)
        fake = FakeTv(cert.read_bytes)
        code = fake.shown_code()
        secret = keys.pairing_secret(cert.read_bytes(), fake.certificate, code)
        self.assertEqual(len(secret), 32)
        self.assertEqual(secret[0], int(code[:2], 16))
        self.assertEqual(keys.pairing_secret(cert.read_bytes(), fake.certificate, code.lower()), secret)
        wrong_first = f"{(int(code[:2], 16) + 1) % 256:02X}{code[2:]}"
        for bad in (wrong_first, code[:5], code + "0", "GHIJKL", "", "０１２３４５"):
            with self.subTest(bad=bad), self.assertRaises(keys.WrongCode):
                keys.pairing_secret(cert.read_bytes(), fake.certificate, bad)

    def test_the_fingerprint_is_a_sha256_in_hex(self) -> None:
        self.assertEqual(len(keys.fingerprint(b"x")), 64)
        self.assertTrue(keys.same_fingerprint(keys.fingerprint(b"x"), keys.fingerprint(b"x")))
        self.assertFalse(keys.same_fingerprint(keys.fingerprint(b"x"), keys.fingerprint(b"y")))


class LinkCase(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.tv = FakeTv(lambda: (self.root / "tv-link" / "client.pem").read_bytes())
        await self.tv.start()
        self.addAsyncCleanup(self.tv.stop)
        self.link = TvLink(self.root, opener=self.tv.opener)
        self.addAsyncCleanup(self.link.aclose)
        self.pin = keys.fingerprint(self.tv.certificate)
        patch = mock.patch.object(service, "SETTLE_S", 0.05)  # the real wait after the link is a second
        patch.start()
        self.addCleanup(patch.stop)

    async def linked(self) -> str:
        await self.link.start("tv1", TV_ADDRESS)
        return await self.link.finish("tv1", self.tv.shown_code())


class LinkingTests(LinkCase):
    async def test_a_link_started_and_finished_gives_the_tvs_certificate(self) -> None:
        await self.link.start("tv1", TV_ADDRESS)
        self.assertEqual(self.link.waiting, 1)
        self.assertEqual(self.tv.heard, ["pairing:request", "pairing:options", "pairing:configuration"])
        pin = await self.link.finish("tv1", self.tv.shown_code())
        self.assertEqual(pin, self.pin)
        self.assertEqual(self.tv.heard[-1], "pairing:secret")
        self.assertEqual(self.link.waiting, 0)

    async def test_the_pin_is_the_certificate_the_remote_port_shows(self) -> None:
        # The pairing port (6467) and the remote port (6466) may show different certificates: the one every opening meets is kept.
        self.tv.remote_certificate = OTHER_CERTIFICATE
        pin = await self.linked()
        self.assertEqual(pin, keys.fingerprint(OTHER_CERTIFICATE))
        self.assertNotEqual(pin, self.pin)
        await self.link.open(TV_ADDRESS, pin)  # and opening with it works at once
        self.assertEqual(self.tv.link_heard, ["airgrabber-tv://open"])

    async def test_one_certificate_on_both_ports_is_the_same_pin(self) -> None:
        with self.assertLogs("app.services.tv_link.service", "INFO") as logged:
            self.assertEqual(await self.linked(), self.pin)
        text = "\n".join(logged.output)
        self.assertIn("the same certificate on both ports", text)
        self.assertNotIn(self.pin, text)

    async def test_two_certificates_are_told_in_the_log_without_naming_either(self) -> None:
        self.tv.remote_certificate = OTHER_CERTIFICATE
        with self.assertLogs("app.services.tv_link.service", "INFO") as logged:
            pin = await self.linked()
        text = "\n".join(logged.output)
        self.assertIn("another certificate on the remote port", text)
        self.assertNotIn(pin, text)
        self.assertNotIn(self.pin, text)

    async def test_a_remote_port_that_does_not_answer_means_the_link_failed(self) -> None:
        await self.link.start("tv1", TV_ADDRESS)
        code = self.tv.shown_code()
        self.tv.refuse_remote = True
        with self.assertRaises(Unreachable):
            await self.link.finish("tv1", code)
        self.assertEqual(self.link.waiting, 0)

    async def test_a_remote_port_that_refuses_our_key_means_the_link_failed(self) -> None:
        await self.link.start("tv1", TV_ADDRESS)
        code = self.tv.shown_code()
        self.tv.refuse_key = True
        with self.assertRaises(Unreachable):
            await self.link.finish("tv1", code)

    async def test_the_remote_port_is_met_only_after_the_secret_was_accepted(self) -> None:
        await self.link.start("tv1", TV_ADDRESS)
        code = self.tv.shown_code()
        wrong = f"{(int(code[:2], 16) + 1) % 256:02X}{code[2:]}"
        before = self.tv.remote_connections
        with self.assertRaises(WrongCode):
            await self.link.finish("tv1", wrong)
        self.assertEqual(self.tv.remote_connections, before)  # a wrong code never reaches the remote port

    async def test_the_code_may_be_typed_in_lower_case(self) -> None:
        await self.link.start("tv1", TV_ADDRESS)
        self.assertEqual(await self.link.finish("tv1", self.tv.shown_code().lower()), self.pin)

    async def test_a_wrong_code_ends_the_link_and_a_new_start_begins_again(self) -> None:
        await self.link.start("tv1", TV_ADDRESS)
        code = self.tv.shown_code()
        wrong = f"{(int(code[:2], 16) + 1) % 256:02X}{code[2:]}"
        with self.assertRaises(WrongCode):
            await self.link.finish("tv1", wrong)
        self.assertEqual(self.link.waiting, 0)
        with self.assertRaises(WrongCode):  # one try per started link: even the right code now
            await self.link.finish("tv1", code)
        self.assertNotIn("pairing:secret", self.tv.heard)  # it was refused before it reached the TV
        self.assertEqual(await self.linked(), self.pin)

    async def test_a_code_the_tv_refuses_is_a_wrong_code_too(self) -> None:
        await self.link.start("tv1", TV_ADDRESS)
        code = self.tv.shown_code()
        self.tv.code_tail = "ffff"  # the TV now expects another secret than the one the code makes
        with self.assertRaises(WrongCode):
            await self.link.finish("tv1", code)
        self.assertEqual(self.tv.heard[-1], "pairing:secret")

    async def test_finish_without_a_start_is_a_wrong_code(self) -> None:
        with self.assertRaises(WrongCode):
            await self.link.finish("tv1", "AB1234")

    async def test_a_started_link_ends_after_its_time(self) -> None:
        short = TvLink(self.root, opener=self.tv.opener, lifetime_s=0.05)
        await short.start("tv1", TV_ADDRESS)
        await asyncio.sleep(0.2)
        self.assertEqual(short.waiting, 0)
        with self.assertRaises(WrongCode):
            await short.finish("tv1", self.tv.shown_code())

    async def test_the_link_waits_for_two_minutes(self) -> None:
        self.assertEqual(service.LIFETIME_S, 120.0)

    async def test_starting_again_ends_the_first_link(self) -> None:
        await self.link.start("tv1", TV_ADDRESS)
        await self.link.start("tv1", TV_ADDRESS)
        self.assertEqual(self.link.waiting, 1)
        self.assertEqual(await self.link.finish("tv1", self.tv.shown_code()), self.pin)

    async def test_cancel_ends_it(self) -> None:
        await self.link.start("tv1", TV_ADDRESS)
        await self.link.cancel("tv1")
        self.assertEqual(self.link.waiting, 0)
        await self.link.cancel("tv1")  # nothing to end: no harm

    async def test_a_tv_that_does_not_answer_is_unreachable(self) -> None:
        self.tv.refuse_connection = True
        with self.assertRaises(Unreachable):
            await self.link.start("tv1", TV_ADDRESS)
        self.assertEqual(self.link.waiting, 0)

    async def test_a_tv_that_refuses_a_step_is_unreachable(self) -> None:
        async def say_nothing(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
            await reader.read()  # takes the connection and says nothing at all until it is closed
            writer.close()

        silent = await asyncio.start_server(say_nothing, "127.0.0.1", 0)
        self.addAsyncCleanup(silent.wait_closed)
        self.addCleanup(silent.close)
        self.tv.pairing_port = silent.sockets[0].getsockname()[1]
        with mock.patch.object(service, "STEP_TIMEOUT_S", 0.1), self.assertRaises(Unreachable):
            await self.link.start("tv1", TV_ADDRESS)

    async def test_only_a_home_address_is_ever_asked(self) -> None:
        for address in ("8.8.8.8", "100.101.102.103", "example.com", "", "fd7a:115c:a1e0::1"):
            with self.subTest(address=address), self.assertRaises(Unreachable):
                await self.link.start("tv1", address)
        self.assertEqual(self.tv.connections, 0)


class OpeningTests(LinkCase):
    async def test_an_open_tv_is_given_the_app_link_and_nothing_else(self) -> None:
        await self.link.open(TV_ADDRESS, self.pin)
        self.assertEqual(self.tv.link_heard, ["airgrabber-tv://open"])
        self.assertEqual(
            [kind for kind in self.tv.heard if kind != "remote:ping_response"],
            ["remote:configure", "remote:set_active", "remote:app_link"],
        )

    async def test_a_ping_is_answered(self) -> None:
        await self.link.open(TV_ADDRESS, self.pin)
        self.assertIn("remote:ping_response", self.tv.heard)

    async def test_a_tv_that_is_off_is_woken_with_wakeup_never_power(self) -> None:
        self.tv.on = False
        await self.link.open(TV_ADDRESS, self.pin)
        keys_sent = [kind for kind in self.tv.heard if kind.startswith("remote:key")]
        self.assertEqual(keys_sent, ["remote:key:224"])
        self.assertLess(self.tv.heard.index("remote:key:224"), self.tv.heard.index("remote:app_link"))
        self.assertEqual(self.tv.link_heard, ["airgrabber-tv://open"])

    async def test_a_tv_that_is_on_is_sent_no_key(self) -> None:
        await self.link.open(TV_ADDRESS, self.pin)
        self.assertEqual([kind for kind in self.tv.heard if kind.startswith("remote:key")], [])

    async def test_a_tv_that_does_not_wake_still_gets_the_link(self) -> None:
        self.tv.on = False
        self.tv.wake_turns_on = False
        with mock.patch.object(service, "WAKE_WAIT_S", 0.1):
            await self.link.open(TV_ADDRESS, self.pin)
        self.assertEqual(self.tv.link_heard, ["airgrabber-tv://open"])
        self.assertEqual([kind for kind in self.tv.heard if kind.startswith("remote:key")], ["remote:key:224"])

    async def test_another_certificate_is_a_lost_link_and_nothing_is_sent(self) -> None:
        with self.assertRaises(LinkLost):
            await self.link.open(TV_ADDRESS, keys.fingerprint(b"another tv's certificate"))
        await asyncio.sleep(0.05)
        self.assertEqual(self.tv.heard, [])
        self.assertEqual(self.tv.link_heard, [])

    async def test_a_tv_that_does_not_know_our_key_is_a_lost_link(self) -> None:
        self.tv.refuse_key = True
        with self.assertRaises(LinkLost):
            await self.link.open(TV_ADDRESS, self.pin)

    async def test_a_tv_that_hangs_up_before_a_word_is_a_lost_link(self) -> None:
        self.tv.hang_up_early = True
        with self.assertRaises(LinkLost):
            await self.link.open(TV_ADDRESS, self.pin)

    async def test_a_tv_that_does_not_answer_is_unreachable(self) -> None:
        self.tv.refuse_connection = True
        with self.assertRaises(Unreachable):
            await self.link.open(TV_ADDRESS, self.pin)

    async def test_a_tv_that_says_nothing_ends_in_time(self) -> None:
        self.tv.silent = True
        with mock.patch.object(service, "OPEN_TIMEOUT_S", 0.2), self.assertRaises(Unreachable):
            await self.link.open(TV_ADDRESS, self.pin)

    async def test_a_remote_service_that_cannot_open_an_app_link_gets_nothing(self) -> None:
        self.tv.features = 1 | 2
        with self.assertRaises(Unreachable):
            await self.link.open(TV_ADDRESS, self.pin)
        self.assertEqual(self.tv.link_heard, [])

    async def test_the_nightwatch_copy_opens_its_own_app_link(self) -> None:
        nightwatch = TvLink(self.root, opener=self.tv.opener, scheme=identity.names(True).tv_scheme)
        await nightwatch.open(TV_ADDRESS, self.pin)
        self.assertEqual(self.tv.link_heard, ["airgrabber-tv-nightwatch://open"])

    async def test_only_a_home_address_is_ever_asked(self) -> None:
        for address in ("8.8.8.8", "100.101.102.103", "example.com"):
            with self.subTest(address=address), self.assertRaises(Unreachable):
                await self.link.open(address, self.pin)
        self.assertEqual(self.tv.connections, 0)

    async def test_the_log_gets_states_never_an_address_a_code_or_a_certificate(self) -> None:
        records: list[str] = []

        class Catch(logging.Handler):
            def emit(self, record: logging.LogRecord) -> None:
                records.append(record.getMessage())

        handler = Catch(logging.DEBUG)
        logger = logging.getLogger("app.services.tv_link")
        logger.addHandler(handler)
        previous = logger.level
        logger.setLevel(logging.DEBUG)
        self.addCleanup(logger.removeHandler, handler)
        self.addCleanup(logger.setLevel, previous)
        await self.link.start("tv1", SECRET_ADDRESS)
        code = self.tv.shown_code()
        await self.link.finish("tv1", code)
        await self.link.open(SECRET_ADDRESS, self.pin)
        with self.assertRaises(LinkLost):
            await self.link.open(SECRET_ADDRESS, keys.fingerprint(b"other"))
        text = "\n".join(records)
        self.assertTrue(records)
        for secret in (SECRET_ADDRESS, code, self.pin, "airgrabber-tv", "tv1"):
            self.assertNotIn(secret, text)


class IdentityTests(unittest.TestCase):
    def test_each_edition_has_its_own_scheme_and_the_link_uses_it(self) -> None:
        self.assertEqual(identity.names(False).tv_scheme, "airgrabber-tv")
        self.assertEqual(identity.names(True).tv_scheme, "airgrabber-tv-nightwatch")
        with tempfile.TemporaryDirectory() as folder:
            self.assertEqual(TvLink(Path(folder)).app_link, f"{identity.NAMES.tv_scheme}://open")


class TlsTests(unittest.IsolatedAsyncioTestCase):
    """The real TLS side against a loopback server made like a TV's: it asks for our certificate and shows its own."""

    async def test_the_connection_shows_our_certificate_and_returns_the_tvs(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            cert, key = keys.ensure_client(root)
            tv_cert, tv_key = root / "tv.pem", root / "tv-key.pem"
            tv_cert.write_bytes(_TV[1])
            tv_key.write_bytes(_TV[2])
            context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            context.load_cert_chain(tv_cert, tv_key)
            context.verify_mode = ssl.CERT_REQUIRED
            context.load_verify_locations(cadata=cert.read_text())
            seen: list[bytes] = []

            async def handle(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
                ssl_object = writer.get_extra_info("ssl_object")
                seen.append(ssl_object.getpeercert(True))
                writer.write(b"hello")
                await writer.drain()
                writer.close()

            server = await asyncio.start_server(handle, "127.0.0.1", 0, ssl=context)
            self.addCleanup(server.close)
            port = server.sockets[0].getsockname()[1]
            connection = await tls_opener(cert, key)("127.0.0.1", port)
            self.assertEqual(connection.certificate, _TV[0])
            self.assertEqual(await connection.reader.readexactly(5), b"hello")
            await connection.close()
            from cryptography import x509
            from cryptography.hazmat.primitives import serialization

            ours = x509.load_pem_x509_certificate(cert.read_bytes()).public_bytes(serialization.Encoding.DER)
            self.assertEqual(seen, [ours])

    async def test_a_server_that_does_not_know_our_key_is_refused_with_an_ssl_error(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            cert, key = keys.ensure_client(root)
            other_root = root / "other"
            other_cert, _other_key = keys.ensure_client(other_root)
            tv_cert, tv_key = root / "tv.pem", root / "tv-key.pem"
            tv_cert.write_bytes(_TV[1])
            tv_key.write_bytes(_TV[2])
            context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            context.load_cert_chain(tv_cert, tv_key)
            context.verify_mode = ssl.CERT_REQUIRED
            context.load_verify_locations(cadata=other_cert.read_text())  # knows somebody else's key only

            async def handle(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
                writer.close()

            server = await asyncio.start_server(handle, "127.0.0.1", 0, ssl=context)
            self.addCleanup(server.close)
            port = server.sockets[0].getsockname()[1]
            link = TvLink(root, remote_port=port)
            pin = keys.fingerprint(_TV[0])
            with self.assertRaises(LinkLost):
                await link.open("127.0.0.1", pin)

    def test_the_ports_are_googles(self) -> None:
        self.assertEqual((REMOTE_PORT, PAIRING_PORT), (6466, 6467))


if __name__ == "__main__":
    unittest.main()
