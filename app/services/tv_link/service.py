"""Linking AirGrabber to a TV, and opening the TV app through it when the app is closed (docs/companion/2026-12-30-send-to-tv-contract.md,
"The PC's part of opening the app").

Google's Android TV Remote service, version 2 (the one the Google TV phone app and Home Assistant use), is on the TV
already; this is a small client of it on asyncio, no new package, no thread (wire.py has the few messages):

- **linking** (once per TV; port 6467): TLS with AirGrabber's own key (keys.py, `<data>/tv-link/`), a pairing request, and the
  TV shows a code of six signs. `start` leaves that connection open for LIFETIME_S (2 minutes), `finish(code)` answers with the
  secret the code makes and, when the TV accepts it, hands back the SHA-256 of the **TV's certificate**, which is kept with the
  device and is what every later connection is compared with. One try per started link: a wrong code ends it.
- **opening** (port 6466): connect, compare the TV's certificate with the one kept **before anything is sent** (another one is
  `LinkLost`, never a silent new link), be let in (configure, set active, start), wake the TV with KEYCODE_WAKEUP only when it
  says it is off (never POWER, which can also switch it off), send the app link `<scheme>://open` (identity.NAMES.tv_scheme: the
  Nightwatch copy has its own), and close. No standing connection, and nothing else is ever sent: no other key, volume, text or app
  (wire.py has no function for it).

Only to the address the paired TV app itself came from, and only a home address (never the tailnet's). Never logged: an address,
a name, a code, a certificate, an app link; the log gets states ("linked", "opened", "no answer", "certificate differs").
Tests run a fake TV on loopback streams (tests/tv_link_fake.py), never a real one.
"""

from __future__ import annotations

import asyncio
import logging
import ssl
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from pathlib import Path

from app import identity
from app.services.phone.proxy_line import is_tailnet_address
from app.services.tv_link import keys, wire

log = logging.getLogger(__name__)

REMOTE_PORT = 6466
PAIRING_PORT = 6467
CONNECT_TIMEOUT_S = 5.0
STEP_TIMEOUT_S = 8.0  # the TV answers each step of the pairing by itself, no person is waited for in it
OPEN_TIMEOUT_S = 25.0  # all of an opening
WAKE_WAIT_S = 6.0  # for a TV that was off to say it is on
SETTLE_S = 1.0  # the link is sent; the TV gets this long to take it before the connection closes
LIFETIME_S = 120.0  # a started link ends after two minutes


class Unreachable(Exception):
    """The TV didn't answer (not there, off the network, a step didn't come in time)."""


class LinkLost(Exception):
    """The TV doesn't know our key any more, or shows another certificate than it did when it was linked."""


class WrongCode(Exception):
    """The code isn't the one the TV shows, or the started link has ended."""


class Unavailable(Exception):
    """This PC can't link (cryptography isn't installed)."""


@dataclass(slots=True)
class Connection:
    """An open connection to a TV's service: its streams and the certificate (DER) it showed."""

    reader: asyncio.StreamReader
    writer: asyncio.StreamWriter
    certificate: bytes

    async def close(self) -> None:
        self.writer.close()
        try:
            async with asyncio.timeout(2.0):
                await self.writer.wait_closed()
        except (OSError, TimeoutError, ssl.SSLError):
            pass


Opener = Callable[[str, int], Awaitable[Connection]]


def tls_opener(cert: Path, key: Path) -> Opener:
    """Connections over TLS with AirGrabber's key as the client; the TV's own certificate is no one's to check but ours (it is
    self-made), so it is kept and compared by `Connection.certificate`, not verified by name."""

    async def connect(address: str, port: int) -> Connection:
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        context.check_hostname = False
        context.verify_mode = ssl.CERT_NONE
        context.load_cert_chain(cert, key)
        reader, writer = await asyncio.open_connection(
            address, port, ssl=context, ssl_handshake_timeout=CONNECT_TIMEOUT_S
        )
        seen = writer.get_extra_info("ssl_object")
        certificate = seen.getpeercert(True) if seen is not None else None
        if not certificate:
            writer.close()
            raise ssl.SSLError("no certificate")
        return Connection(reader, writer, certificate)

    return connect


@dataclass(slots=True)
class _Pairing:
    connection: Connection
    client_cert: bytes
    address: str
    timer: asyncio.TimerHandle | None = None


class TvLink:
    """`root`: the data folder (the key is in `<root>/tv-link`). `opener`: how a connection is made (tests: a fake TV).
    `scheme`, `client_name`: this edition's own (identity.NAMES). `lifetime_s`: how long a started link waits for its code."""

    def __init__(
        self,
        root: Path,
        *,
        opener: Opener | None = None,
        scheme: str | None = None,
        client_name: str | None = None,
        lifetime_s: float = LIFETIME_S,
        remote_port: int = REMOTE_PORT,
        pairing_port: int = PAIRING_PORT,
    ) -> None:
        self._root = root
        self._opener = opener
        self._scheme = scheme if scheme is not None else identity.NAMES.tv_scheme
        self._client_name = client_name if client_name is not None else identity.NAMES.folder
        self._lifetime_s = lifetime_s
        self._remote_port = remote_port
        self._pairing_port = pairing_port
        self._pairings: dict[str, _Pairing] = {}
        self._cert: Path | None = None
        self._key: Path | None = None

    @property
    def available(self) -> bool:
        """This PC can link and open (cryptography is there)."""
        return keys.available()

    @property
    def app_link(self) -> str:
        return f"{self._scheme}://open"

    # -- the key ---------------------------------------------------------------------------------

    async def _client(self) -> tuple[Path, Path]:
        if not self.available:
            raise Unavailable
        if self._cert is None or self._key is None or not (self._cert.is_file() and self._key.is_file()):
            self._cert, self._key = await asyncio.to_thread(keys.ensure_client, self._root)
        assert self._cert is not None and self._key is not None
        return self._cert, self._key

    async def _connect(self, address: str, port: int) -> Connection:
        """A connection, or Unreachable; an SSLError (the TV refused our key) is passed on as it is."""
        if not _home(address):
            raise Unreachable
        opener = self._opener
        if opener is None:
            cert, key = await self._client()
            opener = tls_opener(cert, key)
        try:
            async with asyncio.timeout(CONNECT_TIMEOUT_S + 1.0):
                return await opener(address, port)
        except (TimeoutError, ConnectionError):
            raise Unreachable from None
        except ssl.SSLError:
            raise
        except OSError:
            raise Unreachable from None

    # -- linking ---------------------------------------------------------------------------------

    async def start(self, tv_id: str, address: str) -> None:
        """Make the TV show its code. Raises Unreachable (it doesn't answer), Unavailable. A link that was started for this
        TV before ends."""
        await self.cancel(tv_id)
        cert, _key = await self._client()  # the key is made before the TV is asked for anything
        try:
            connection = await self._connect(address, self._pairing_port)
        except ssl.SSLError:
            raise Unreachable from None
        try:
            await self._pairing_steps(connection)
        except BaseException:
            await connection.close()
            raise
        pairing = _Pairing(connection, cert.read_bytes(), address)
        pairing.timer = asyncio.get_running_loop().call_later(self._lifetime_s, self._expired, tv_id)
        self._pairings[tv_id] = pairing
        log.info("TV link: waiting for the code")

    async def _pairing_steps(self, connection: Connection) -> None:
        """The pairing request, up to the TV showing its code (its configuration ack)."""
        connection.writer.write(wire.frame(wire.pairing_request(self._client_name)))
        try:
            await connection.writer.drain()
            while True:
                async with asyncio.timeout(STEP_TIMEOUT_S):
                    said = wire.read_pairing(await wire.read_message(connection.reader))
                if said.status != wire.STATUS_OK:
                    raise Unreachable
                if said.kind == "request_ack":
                    connection.writer.write(wire.frame(wire.pairing_options()))
                elif said.kind == "options":
                    connection.writer.write(wire.frame(wire.pairing_configuration()))
                elif said.kind == "configuration_ack":
                    return
                else:
                    raise Unreachable
                await connection.writer.drain()
        except (TimeoutError, OSError, asyncio.IncompleteReadError, wire.WireError, ssl.SSLError):
            raise Unreachable from None

    def _expired(self, tv_id: str) -> None:
        pairing = self._pairings.pop(tv_id, None)
        if pairing is not None:
            asyncio.get_running_loop().create_task(pairing.connection.close())
            log.info("TV link: the code was not typed in time")

    async def cancel(self, tv_id: str) -> None:
        """End the link started for this TV, if there is one."""
        pairing = self._pairings.pop(tv_id, None)
        if pairing is not None:
            if pairing.timer is not None:
                pairing.timer.cancel()
            await pairing.connection.close()

    @property
    def waiting(self) -> int:
        """Links started and not finished."""
        return len(self._pairings)

    async def finish(self, tv_id: str, code: str) -> str:
        """Answer the TV with the code typed. Returns the fingerprint of the TV's certificate (what to keep to recognise it by).
        One try per started link: whatever the answer, the link is over afterwards. WrongCode, Unreachable."""
        pairing = self._pairings.pop(tv_id, None)
        if pairing is None:
            raise WrongCode
        if pairing.timer is not None:
            pairing.timer.cancel()
        connection = pairing.connection
        try:
            try:
                secret = keys.pairing_secret(pairing.client_cert, connection.certificate, code)
            except keys.WrongCode:
                raise WrongCode from None
            connection.writer.write(wire.frame(wire.pairing_secret(secret)))
            try:
                await connection.writer.drain()
                async with asyncio.timeout(STEP_TIMEOUT_S):
                    said = wire.read_pairing(await wire.read_message(connection.reader))
            except TimeoutError:
                raise Unreachable from None
            except (OSError, asyncio.IncompleteReadError, wire.WireError, ssl.SSLError):
                raise WrongCode from None  # the TV hung up on a secret it didn't like
            if said.status != wire.STATUS_OK or said.kind != "secret_ack":
                raise WrongCode
            pin = await self._remote_pin(pairing.address, keys.fingerprint(connection.certificate))
            log.info("TV link: linked")
            return pin
        finally:
            await connection.close()

    async def _remote_pin(self, address: str, pairing_pin: str) -> str:
        """The fingerprint to keep: the certificate the remote port (6466, where every opening meets the TV) shows, taken right
        after the person proved the TV with its code. The pairing port's may differ. A remote port that doesn't answer or refuses
        our key means the link doesn't work: Unreachable, instead of a link that fails later."""
        try:
            connection = await self._connect(address, self._remote_port)
        except ssl.SSLError:
            log.info("TV link: the remote port refused our key")
            raise Unreachable from None
        except Unreachable:
            log.info("TV link: the remote port didn't answer")
            raise
        try:
            pin = keys.fingerprint(connection.certificate)
        finally:
            await connection.close()
        if keys.same_fingerprint(pin, pairing_pin):
            log.info("TV link: the same certificate on both ports")
        else:
            log.info("TV link: another certificate on the remote port")
        return pin

    # -- opening the app -------------------------------------------------------------------------

    async def open(self, address: str, pin: str) -> None:
        """Open the TV app on the TV at `address`, whose certificate must be the one `pin` names. Raises LinkLost (another
        certificate, or the TV doesn't know our key), Unreachable (it doesn't answer in time), Unavailable."""
        try:
            async with asyncio.timeout(OPEN_TIMEOUT_S):
                await self._open(address, pin)
        except TimeoutError:
            log.info("TV link: no answer")
            raise Unreachable from None

    async def _open(self, address: str, pin: str) -> None:
        try:
            connection = await self._connect(address, self._remote_port)
        except ssl.SSLError:
            log.info("TV link: the TV refused our key")
            raise LinkLost from None
        except Unreachable:
            log.info("TV link: no answer")
            raise
        try:
            if not keys.same_fingerprint(keys.fingerprint(connection.certificate), pin):
                log.info("TV link: the certificate differs")
                raise LinkLost
            await self._let_in_and_open(connection)
            log.info("TV link: opened")
        finally:
            await connection.close()

    async def _let_in_and_open(self, connection: Connection) -> None:
        reader, writer = connection.reader, connection.writer
        features = 0
        woke = False
        said_anything = False
        try:
            while True:
                data = await wire.read_message(reader)
                said_anything = True
                said = wire.read_remote(data)
                if said.kind == "ping":
                    writer.write(wire.frame(wire.ping_response(said.number)))
                elif said.kind == "configure":
                    features = said.number & wire.OUR_FEATURES
                    if not features & wire.FEATURE_APP_LINK:
                        raise Unreachable  # a remote service that can't open an app link
                    writer.write(wire.frame(wire.remote_configure(features)))
                elif said.kind == "set_active":
                    writer.write(wire.frame(wire.remote_set_active(features)))
                elif said.kind == "start":
                    if not said.started and not woke:
                        woke = True
                        writer.write(wire.frame(wire.wake_key()))
                        await writer.drain()
                        if not await self._until_on(connection):
                            log.info("TV link: the TV didn't wake in time")
                    writer.write(wire.frame(wire.launch_app_link(self.app_link)))
                    await writer.drain()
                    await self._settle(connection)
                    return
                await writer.drain()
        except (OSError, asyncio.IncompleteReadError, wire.WireError, ssl.SSLError):
            if not said_anything:
                log.info("TV link: the TV closed on our key")
                raise LinkLost from None
            raise Unreachable from None

    async def _until_on(self, connection: Connection) -> bool:
        """After the wake key: answer pings until the TV says it is on (at most WAKE_WAIT_S)."""
        try:
            async with asyncio.timeout(WAKE_WAIT_S):
                while True:
                    said = wire.read_remote(await wire.read_message(connection.reader))
                    if said.kind == "ping":
                        connection.writer.write(wire.frame(wire.ping_response(said.number)))
                        await connection.writer.drain()
                    elif said.kind == "start" and said.started:
                        return True
        except (TimeoutError, OSError, asyncio.IncompleteReadError, wire.WireError, ssl.SSLError):
            return False

    async def _settle(self, connection: Connection) -> None:
        """The link is sent: let the TV take it (answering its pings) before the connection closes."""
        try:
            async with asyncio.timeout(SETTLE_S):
                while True:
                    said = wire.read_remote(await wire.read_message(connection.reader))
                    if said.kind == "ping":
                        connection.writer.write(wire.frame(wire.ping_response(said.number)))
                        await connection.writer.drain()
        except (TimeoutError, OSError, asyncio.IncompleteReadError, wire.WireError, ssl.SSLError):
            return

    async def aclose(self) -> None:
        """The PC quits: started links end."""
        for tv_id in list(self._pairings):
            await self.cancel(tv_id)


def _home(address: str) -> bool:
    """A home address of the person's network: never a name, never the tailnet's."""
    from app.services.phone.server import is_home_address

    return is_home_address(address) and not is_tailnet_address(address)
