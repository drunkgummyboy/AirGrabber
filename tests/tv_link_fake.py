"""A fake TV for tests/test_tv_link.py: the two services of Google's Android TV Remote (pairing and remote) on
loopback streams, speaking wire.py's messages. Never a real TV, never the network beyond 127.0.0.1.

`FakeTv.opener` is what `TvLink(opener=…)` takes: it connects to the fake's own ports (plain TCP: the TLS side has its
own test), and hands back a fixed certificate as the TV's. What the TV received is kept in `heard`, so a test can say that
nothing but the few messages of an opening was ever sent."""

from __future__ import annotations

import asyncio
import ssl
from collections.abc import Callable
from datetime import UTC, datetime, timedelta

from app.services.tv_link import keys, wire
from app.services.tv_link.service import Connection


def make_tv_certificate() -> tuple[bytes, bytes, bytes]:
    """(certificate DER, certificate PEM, private key PEM) of a TV's own, RSA like a real one."""
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import rsa
    from cryptography.x509.oid import NameOID

    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "fake-tv")])
    start = datetime.now(UTC) - timedelta(days=1)
    made = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(start)
        .not_valid_after(start + timedelta(days=3650))
        .sign(key, hashes.SHA256())
    )
    return (
        made.public_bytes(serialization.Encoding.DER),
        made.public_bytes(serialization.Encoding.PEM),
        key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        ),
    )


_TV = make_tv_certificate()
OTHER_CERTIFICATE = make_tv_certificate()[0]  # a second certificate, for a TV that shows another on its remote port


class FakeTv:
    """`client_cert`: the PEM of the certificate the link uses (the fake TV needs it to work out the secret its code makes)."""

    def __init__(self, client_cert: Callable[[], bytes], *, certificate: bytes | None = None) -> None:
        self.certificate = certificate if certificate is not None else _TV[0]
        self._client_cert = client_cert
        self.on = True  # the TV's screen
        self.features = 1 | 2 | 32 | 64 | 512 | 4 | 8  # what the remote service says it can do
        self.refuse_key = False  # the TV doesn't know our key: the handshake fails
        self.refuse_connection = False  # nothing listens
        self.refuse_remote = False  # the remote port alone doesn't answer
        self.remote_connections = 0  # how many times the remote port was asked for
        self.remote_certificate: bytes | None = None  # what the remote port (6466) shows when it isn't the pairing port's
        self.silent = False  # connects, then says nothing
        self.hang_up_early = False  # connects, then closes before a word
        self.wake_turns_on = True
        self.ping_first = True
        self.code_tail = "1234"
        self.heard: list[str] = []  # what the TV received: "pairing:request", "remote:configure", "remote:key:224", …
        self.link_heard: list[str] = []  # the app links it received
        self.connections = 0
        self._servers: list[asyncio.Server] = []
        self.remote_port = 0
        self.pairing_port = 0

    async def start(self) -> None:
        remote = await asyncio.start_server(self._remote, "127.0.0.1", 0)
        pairing = await asyncio.start_server(self._pairing, "127.0.0.1", 0)
        self._servers = [remote, pairing]
        self.remote_port = remote.sockets[0].getsockname()[1]
        self.pairing_port = pairing.sockets[0].getsockname()[1]

    async def stop(self) -> None:
        for server in self._servers:
            server.close()
        for server in self._servers:
            await server.wait_closed()

    def shown_code(self) -> str:
        """The code the TV shows: its first byte is the first byte of the hash the rest of it makes (as the real one's)."""
        import hashlib

        from cryptography import x509

        client = x509.load_pem_x509_certificate(self._client_cert())
        server = x509.load_der_x509_certificate(self.certificate)
        digest = hashlib.sha256()
        for part in (*keys._numbers(client), *keys._numbers(server)):
            digest.update(part)
        digest.update(bytes.fromhex(self.code_tail))
        return f"{digest.digest()[0]:02X}{self.code_tail}"

    async def opener(self, address: str, port: int) -> Connection:
        """What `TvLink(opener=…)` takes: ports 6466 / 6467 (or the ones the link was told) lead to this fake's own."""
        if self.refuse_connection:
            raise ConnectionRefusedError
        if port == self._remote_port_asked:
            self.remote_connections += 1
            if self.refuse_remote:
                raise ConnectionRefusedError
        if self.refuse_key and port == self._remote_port_asked:
            raise ssl.SSLError("tlsv13 alert certificate required")
        real = self.remote_port if port == self._remote_port_asked else self.pairing_port
        reader, writer = await asyncio.open_connection("127.0.0.1", real)
        shown = self.remote_certificate if port == self._remote_port_asked and self.remote_certificate is not None else self.certificate
        return Connection(reader, writer, shown)

    _remote_port_asked = 6466

    # -- the pairing service -------------------------------------------------------------------

    async def _pairing(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        self.connections += 1
        try:
            while True:
                data = await wire.read_message(reader)
                fields = wire.parse(data)
                if 10 in fields:
                    self.heard.append("pairing:request")
                    writer.write(wire.frame(wire._outer(11, b"")))
                elif 20 in fields:
                    self.heard.append("pairing:options")
                    writer.write(wire.frame(wire._outer(20, b"")))
                elif 30 in fields:
                    self.heard.append("pairing:configuration")
                    writer.write(wire.frame(wire._outer(31, b"")))
                elif 40 in fields:
                    self.heard.append("pairing:secret")
                    inner = fields[40][0]
                    assert isinstance(inner, bytes)
                    sent = wire.parse(inner)[1][0]
                    expected = keys.pairing_secret(self._client_cert(), self.certificate, self.shown_code())
                    if sent == expected:
                        writer.write(wire.frame(wire._outer(41, b"")))
                    else:
                        writer.write(wire.frame(wire._number(1, 2) + wire._number(2, 402)))
                await writer.drain()
        except (asyncio.IncompleteReadError, ConnectionError, wire.WireError):
            pass
        finally:
            writer.close()

    # -- the remote service ----------------------------------------------------------------------

    async def _remote(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        self.connections += 1
        try:
            if self.hang_up_early:
                return
            if self.silent:
                await reader.read()
                return
            if self.ping_first:
                writer.write(wire.frame(wire._bytes(8, wire._number(1, 7))))  # RemotePingRequest val1=7
            writer.write(wire.frame(wire._bytes(1, wire._number(1, self.features))))  # RemoteConfigure
            await writer.drain()
            while True:
                data = await wire.read_message(reader)
                fields = wire.parse(data)
                if 1 in fields:
                    self.heard.append("remote:configure")
                    writer.write(wire.frame(wire._bytes(2, wire._number(1, 1))))  # RemoteSetActive
                elif 2 in fields:
                    self.heard.append("remote:set_active")
                    started = wire._bytes(40, wire._number(1, 1) if self.on else b"")
                    writer.write(wire.frame(started))
                elif 9 in fields:
                    self.heard.append("remote:ping_response")
                elif 10 in fields:
                    inner = fields[10][0]
                    assert isinstance(inner, bytes)
                    code = wire.parse(inner)[1][0]
                    self.heard.append("remote:key:" + str(code))
                    if code == 224 and self.wake_turns_on:
                        self.on = True
                        writer.write(wire.frame(wire._bytes(40, wire._number(1, 1))))
                elif 90 in fields:
                    inner = fields[90][0]
                    assert isinstance(inner, bytes)
                    link = wire.parse(inner)[1][0]
                    assert isinstance(link, bytes)
                    self.heard.append("remote:app_link")
                    self.link_heard.append(link.decode())
                else:
                    self.heard.append("remote:other")
                await writer.drain()
        except (asyncio.IncompleteReadError, ConnectionError, wire.WireError):
            pass
        finally:
            writer.close()
