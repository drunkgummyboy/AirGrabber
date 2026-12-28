"""Play links (docs/folder-library/2026-11-16-companion-contract.md): short-lived, unguessable
plain-http links to a folder library video and its subtitles, for streaming on the phone's own
player (libVLC plays plain http without pinning) and on a TV (Cast, an LG through DLNA), which
can't do the phone connection's TLS pin or send its token.

`PhoneLibrary`'s `POST /v1/library/<video key>/play-link` makes one (`make`) on the address the
phone reached the PC on (`play_url_host`) and the port this server got (`port`: PLAY_PORTS in
order, 58762 first); this server, started and stopped with the phone connection, answers it:

- `/p/<token>/video.<ext>`: the video, `Range: bytes=N-M` / `bytes=N-` giving 206 with exactly
  those bytes (TVs ask that way), past the end 416;
- `/p/<token>/sub/<i>.vtt`: the link's subtitle `i`, an SRT as WebVTT on the way, a VTT as it
  is (any other file isn't served);
- `/c/<token>/stream.mp4[?t=<seconds>]`: a Cast sound stream (cast_stream.py, its own tokens):
  handed to `CastStreams.answer`, whose stream writes the rest of the connection itself.

A link made for a caller on this PC itself (the desktop app, over loopback) names this PC's own home
(LAN) address, never 127.0.0.1: a TV can't reach that (`link_host`): the address on the TV's own
network when the request says the TV's (`tv_address`, in the body or the query), else the first home
address (`this_pcs_addresses`' order). A PC without one keeps the loopback link (its own player).

`GET` and `HEAD` only, one request per connection, home addresses only (`is_home_address`). Every
answer carries `Access-Control-Allow-Origin: *` (Cast's subtitles) and DLNA's headers. A token is
`secrets.token_urlsafe(TOKEN_BYTES)`, good for PLAY_LINK_HOURS, kept in memory only (gone with the
server); an unknown or expired one is 404. A new link doesn't end the old ones; expired ones are
dropped when a new one is made. Every stat, open and read of the file (often a NAS's share) runs
in a worker thread under a time limit: a share asleep is 404, never a window that waits.

Never logged: a link, a token, an address, a path or a title; nor an exception's text.
"""

from __future__ import annotations

import asyncio
import functools
import ipaddress
import logging
import mimetypes
import re
import secrets
import stat
from collections.abc import Awaitable, Callable, Collection, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from http.client import responses
from pathlib import Path
from typing import TYPE_CHECKING, NamedTuple
from urllib.parse import unquote

from app import identity
from app.i18n import N_, t
from app.services.folder_library.scan import READ_TIMEOUT_S
from app.services.folder_library.sidecars import VTT_TYPE, srt_to_vtt, subtitle_text
from app.services.move_paths import same
from app.services.phone.copies import COPY_TYPE
from app.services.phone.proxy_line import PROXY_ACK, is_tailnet_address, parse_proxy_line
from app.services.phone.server import (
    _WARN_EVERY,
    INGRESS_TIMEOUT,
    LOOPBACK,
    MAX_CONNECTIONS,
    READ_TIMEOUT,
    FileReply,
    Refused,
    Reply,
    Request,
    bound_port,
    close_writer,
    error_reply,
    file_head,
    is_home_address,
    is_loopback,
    listen,
    parse_head,
    range_span,
    send_file,
)

if TYPE_CHECKING:
    from app.services.phone.cast_stream import CastStreams

log = logging.getLogger(__name__)

PLAY_PORT = identity.NAMES.play_ports[0]  # 58762 (the test copy's own: app/identity.py)
# Tried in this order (server.py's `listen`; 47762 is outside Windows' dynamic range, 0 a free
# port Windows picks): the links name the port it got (`port`), hello says it (`play_port`).
PLAY_PORTS = identity.NAMES.play_ports
PLAY_LINK_HOURS = 6
TOKEN_BYTES = 24
MAX_SUBTITLE_BYTES = 5 * 1024 * 1024  # a subtitle file bigger than this isn't one
# A TV that has enough buffered stops reading for a while: that long, its connection stays.
PAUSE_S = 300.0
# "Is it being watched" (`PlayLinks.in_use`, for "Move to …"): a link made this lately is about to be, one served
# this lately is being (a TV that paused keeps asking now and then; its open connection counts however long).
FRESH_LINK_S = 120
SERVED_LATELY_S = 60
_MAX_HEAD = 16 * 1024
_SUBTITLE = re.compile(r"(0|[1-9][0-9]{0,5})\.vtt")
_VIDEO_TYPES = {".mkv": COPY_TYPE}  # what Python's own table doesn't know
NOT_SERVING_TEXT = N_(
    "AirGrabber's player links aren't running right now, so try again in a moment."
)
_EVERY_ANSWER = (
    ("Access-Control-Allow-Origin", "*"),  # Cast fetches the subtitles from its own page
    ("transferMode.dlna.org", "Streaming"),
    (
        "contentFeatures.dlna.org",
        "DLNA.ORG_OP=01;DLNA.ORG_CI=0;DLNA.ORG_FLAGS=01700000000000000000000000000000",
    ),
)


def _utc_now() -> datetime:
    return datetime.now(UTC)


@dataclass(frozen=True, slots=True)
class _Link:
    video: Path
    subtitles: tuple[Path, ...]
    expires: datetime


# What answers a connection itself once its request is read (a Cast sound stream).
Stream = Callable[[asyncio.StreamReader, asyncio.StreamWriter], Awaitable[None]]


class _Answer(NamedTuple):
    head: bytes
    body: bytes = b""
    file: FileReply | None = None  # sent after the head, in pieces
    stream: Stream | None = None  # run after the head (and writes its own)
    token: str | None = None  # the link a video was asked for through (`in_use`)


def play_url_host(local_address: str) -> str | None:
    """How a link names this PC at `local_address` (the address the phone reached it on): an
    IPv4 address as it is (also one written as IPv6, "::ffff:a.b.c.d"), an IPv6 one in brackets
    (a zone's "%" as "%25"); None when it isn't a home address."""
    try:
        address = ipaddress.ip_address(local_address)
    except ValueError:
        return None
    if not is_home_address(local_address):
        return None
    if isinstance(address, ipaddress.IPv6Address):
        if address.ipv4_mapped is not None:
            return str(address.ipv4_mapped)
        return f"[{str(address).replace('%', '%25')}]"
    return str(address)


# This PC's own home addresses, best first (service.py's `this_pcs_addresses`); tests give their own.
Addresses = Callable[[], Sequence[str]]
_TV_ADDRESS_LONGEST = 64
_SAME_NETWORK_BITS = 16  # a TV that shares this many leading bits is on the same home network


def no_addresses() -> list[str]:
    """The default `Addresses`: none known, so a loopback caller keeps the loopback link."""
    return []


def tv_address_of(request: Request) -> str | None:
    """The TV's address a request says (`tv_address` in its body, else its query); None without a
    usable text. Only used to choose among this PC's own addresses, never put in a link or a log."""
    value = request.body.get("tv_address")
    if value is None:
        value = request.query.get("tv_address")
    if isinstance(value, str) and 0 < len(value) <= _TV_ADDRESS_LONGEST:
        return value
    return None


def _bits_shared(first: ipaddress.IPv4Address, second: ipaddress.IPv4Address) -> int:
    return 32 - (int(first) ^ int(second)).bit_length()


def link_host(request: Request, addresses: Addresses = no_addresses) -> str | None:
    """How a link made for `request` names this PC. A caller on another device: the address it
    reached this PC on (`play_url_host`). A caller on this PC (loopback): this PC's own home
    address, since a TV can't use 127.0.0.1: the one that shares the most leading bits with the
    request's `tv_address` (at least a /16: the same home network), else the first of `addresses`;
    with none, the loopback one as before (this PC's own player)."""
    if not is_loopback(request.local_address):
        return play_url_host(request.local_address)
    own = [one for one in addresses() if not is_loopback(one) and play_url_host(one) is not None]
    if not own:
        return play_url_host(request.local_address)
    chosen = own[0]
    wanted = tv_address_of(request)
    try:
        tv = ipaddress.ip_address(wanted) if wanted is not None else None
    except ValueError:
        tv = None
    if isinstance(tv, ipaddress.IPv6Address) and tv.ipv4_mapped is not None:
        tv = tv.ipv4_mapped
    if isinstance(tv, ipaddress.IPv4Address):
        best = _SAME_NETWORK_BITS - 1
        for one in own:
            address = ipaddress.ip_address(one)
            if isinstance(address, ipaddress.IPv6Address) and address.ipv4_mapped is not None:
                address = address.ipv4_mapped
            if isinstance(address, ipaddress.IPv4Address):
                shared = _bits_shared(address, tv)
                if shared > best:
                    best, chosen = shared, one
    return play_url_host(chosen)


def not_serving() -> Reply:
    """503: no link can be made while this server isn't running (its port couldn't be bound;
    the phone connection tries again by itself)."""
    return error_reply(503, "failed", t(NOT_SERVING_TEXT))


def video_type(path: Path) -> str:
    """The Content-Type a video's extension says ("video/x-matroska", "video/mp4", …)."""
    suffix = path.suffix.lower()
    found = _VIDEO_TYPES.get(suffix) or _types().guess_type(f"video{suffix}")[0]
    return found or "application/octet-stream"


@functools.cache
def _types() -> mimetypes.MimeTypes:
    """Python's own table only: Windows' registry gives whatever programs put there."""
    return mimetypes.MimeTypes()


def subtitle_bytes(path: Path, *, convert: bool, most: int = MAX_SUBTITLE_BYTES) -> bytes | None:
    """The subtitle file's bytes (`convert`: an SRT's as WebVTT, UTF-8); None when it's over
    `most` bytes. Blocking: for a worker thread."""
    with path.open("rb") as source:
        data = source.read(most + 1)
    if len(data) > most:
        return None
    return srt_to_vtt(subtitle_text(data)).encode() if convert else data


def file_size(path: Path) -> int | None:
    """The size of the file at `path`; None when it's no file. Raises OSError (ValueError for a
    path no file can have) when it can't be reached."""
    found = path.stat()
    return found.st_size if stat.S_ISREG(found.st_mode) else None


def _plain(status: int, *extra: tuple[str, str]) -> _Answer:
    """An answer without a body."""
    head = (
        f"HTTP/1.1 {status} {responses.get(status, '')}\r\n"
        + "".join(f"{name}: {value}\r\n" for name, value in (*_EVERY_ANSWER, *extra))
        + "Content-Length: 0\r\nConnection: close\r\n\r\n"
    )
    return _Answer(head.encode())


def plain_head(status: int, *extra: tuple[str, str]) -> bytes:
    """The head of an answer without a body, with the headers every answer here carries."""
    return _plain(status, *extra).head


def _data(content_type: str, data: bytes, *, with_body: bool) -> _Answer:
    head = (
        "HTTP/1.1 200 OK\r\n"
        f"Content-Type: {content_type}\r\n"
        f"Content-Length: {len(data)}\r\n"
        + "".join(f"{name}: {value}\r\n" for name, value in _EVERY_ANSWER)
        + "Connection: close\r\n\r\n"
    )
    return _Answer(head.encode(), data if with_body else b"")


class PlayLinks:
    def __init__(
        self, *, now: Callable[[], datetime] = _utc_now, cast: CastStreams | None = None
    ) -> None:
        """`cast`: the Cast sound streams served under `/c/` (none: those are 404)."""
        self._now = now
        self._cast = cast
        self._links: dict[str, _Link] = {}
        self._server: asyncio.Server | None = None
        self._port: int | None = None
        self._ingress: asyncio.Server | None = None  # the away helper's door (start_ingress)
        self.ingress_port: int | None = None
        self._connections: set[asyncio.Task[None]] = set()
        self._next_warning: dict[str, float] = {}
        self._served: dict[str, datetime] = {}  # a link's token -> when its video was last asked for
        self._sending: dict[str, int] = {}  # a link's token -> video answers being sent now

    def in_use(self, videos: Collection[str]) -> bool:
        """One of `videos` (paths as this PC has them) is behind a link that is being watched or about to be:
        made in the last FRESH_LINK_S, asked for in the last SERVED_LATELY_S, or being sent now. Never says
        which; nothing is logged."""
        if not videos:
            return False
        now = self._now()
        for token, link in self._links.items():
            if link.expires <= now or not any(same(link.video, one) for one in videos):
                continue
            made = link.expires - timedelta(hours=PLAY_LINK_HOURS)
            served = self._served.get(token)
            if (
                now - made <= timedelta(seconds=FRESH_LINK_S)
                or (served is not None and now - served <= timedelta(seconds=SERVED_LATELY_S))
                or self._sending.get(token, 0) > 0
            ):
                return True
        return False

    @property
    def running(self) -> bool:
        return self._server is not None

    @property
    def port(self) -> int | None:
        """The port the links are served on, while it runs (None: not running)."""
        return self._port

    def make(self, video: Path, subtitles: Sequence[Path]) -> tuple[str, datetime]:
        """A new link to `video` and its `subtitles` (served as `sub/<their place>.vtt`): its
        token and when it stops working. The links before it stay; expired ones are dropped."""
        now = self._now()
        self._links = {token: link for token, link in self._links.items() if link.expires > now}
        token = secrets.token_urlsafe(TOKEN_BYTES)
        expires = now + timedelta(hours=PLAY_LINK_HOURS)
        self._links[token] = _Link(video, tuple(subtitles), expires)
        return token, expires

    async def start(self, ports: int | Sequence[int] = PLAY_PORTS) -> None:
        """Listen on every address of this PC, on the first of `ports` that can be bound.
        Raises OSError when none can be (each in use, or kept by Windows)."""
        if self._server is not None:
            return

        async def open_on(host: str | None, port: int) -> asyncio.Server:
            return await asyncio.start_server(self._accept, host=host, port=port, limit=_MAX_HEAD)

        self._server, self._port = await listen(
            open_on, (ports,) if isinstance(ports, int) else ports
        )
        if self._cast is not None:
            self._cast.serving(self._port)
        log.info("Play link server listening on port %d", self._port)

    async def start_ingress(self) -> int:
        """The away helper's door for the phone's player (app/services/away): a listener on
        127.0.0.1, on a free port, whose connections each start with a PROXY line naming the
        tailnet address the phone really has (as `PhoneServer.start_ingress`). What comes through
        it is a tailnet peer: video and subtitles by a link's token, never a Cast sound stream.
        Returns its port; asking again gives the same one."""
        if self._ingress is not None and self.ingress_port is not None:
            return self.ingress_port
        self._ingress = await asyncio.start_server(
            self._accept_ingress, host=LOOPBACK, port=0, limit=_MAX_HEAD
        )
        self.ingress_port = bound_port(self._ingress)
        return self.ingress_port

    async def _accept_ingress(
        self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> None:
        """The helper's PROXY line first (a bad or late one drops the connection), then the ACK
        that lets the player's bytes through."""
        try:
            async with asyncio.timeout(INGRESS_TIMEOUT):
                line = await reader.readuntil(b"\r\n")
        except (TimeoutError, OSError, asyncio.IncompleteReadError, asyncio.LimitOverrunError):
            writer.close()
            return
        peer = parse_proxy_line(line)
        if peer is None:
            self._warn_now_and_then("Refused a tailnet play connection with a wrong header")
            writer.close()
            return
        try:
            writer.write(PROXY_ACK)
            await writer.drain()
        except OSError:
            writer.close()
            return
        self._accept(reader, writer, peer=peer.source)

    async def stop(self) -> None:
        """Stop listening, drop every open connection and forget every link."""
        server, self._server = self._server, None
        self._port = None
        ingress, self._ingress = self._ingress, None
        self.ingress_port = None
        if ingress is not None:
            ingress.close()
            ingress.abort_clients()
            await ingress.wait_closed()
        self._links = {}
        if self._cast is not None:
            self._cast.forget()  # its ffmpegs end with the connections below
            self._cast.serving(None)
        if server is None:
            return
        server.close()
        server.abort_clients()
        connections = tuple(self._connections)
        for connection in connections:
            connection.cancel()
        await asyncio.gather(*connections, return_exceptions=True)
        await server.wait_closed()
        log.info("Play link server stopped")

    def _accept(
        self,
        reader: asyncio.StreamReader,
        writer: asyncio.StreamWriter,
        *,
        peer: str | None = None,
    ) -> None:
        """`peer`: the address the away helper's PROXY line named (else the connection's own)."""
        if peer is None:
            seen = writer.get_extra_info("peername")
            peer = str(seen[0]) if seen else None
        if peer is None or not is_home_address(peer):
            self._warn_now_and_then("Refused a play link connection from outside the home network")
            writer.close()
            return
        if len(self._connections) >= MAX_CONNECTIONS:
            self._warn_now_and_then("Refused a play link connection: too many are open")
            writer.close()
            return
        connection = asyncio.create_task(
            self._serve(reader, writer, tailnet=is_tailnet_address(peer)), name="play-link"
        )
        self._connections.add(connection)
        connection.add_done_callback(self._connections.discard)

    def _warn_now_and_then(self, message: str) -> None:
        now = asyncio.get_running_loop().time()
        if now >= self._next_warning.get(message, 0.0):
            self._next_warning[message] = now + _WARN_EVERY
            log.warning(message)

    async def _serve(
        self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter, *, tailnet: bool
    ) -> None:
        try:
            answer = await self._answer(reader, tailnet=tailnet)
            if answer is not None:
                token = answer.token
                if token is not None:
                    self._served[token] = self._now()
                    self._sending[token] = self._sending.get(token, 0) + 1
                try:
                    async with asyncio.timeout(READ_TIMEOUT):
                        writer.write(answer.head + answer.body)
                        await writer.drain()
                    if answer.file is not None:
                        await send_file(writer, answer.file, send_timeout=PAUSE_S)
                finally:
                    if token is not None:
                        self._sending[token] -= 1
                        self._served[token] = self._now()
                if answer.stream is not None:
                    await answer.stream(reader, writer)
        except OSError:  # a timeout is one too
            log.debug("A play link connection ended early")
        except Exception as exc:
            log.error("Play links: answering failed: %s", type(exc).__name__)
        finally:
            await close_writer(writer)

    async def _answer(self, reader: asyncio.StreamReader, *, tailnet: bool) -> _Answer | None:
        """What to send back, or None when the other side went away before finishing. A `tailnet`
        peer (away from home) gets video and subtitles only: Cast sound streams are home-only."""
        try:
            async with asyncio.timeout(READ_TIMEOUT):
                raw_head = await reader.readuntil(b"\r\n\r\n")
            method, target, headers = parse_head(raw_head)
        except (Refused, asyncio.LimitOverrunError):
            return _plain(400)
        except TimeoutError:
            return _plain(408)
        except (asyncio.IncompleteReadError, OSError):
            return None
        if method not in ("GET", "HEAD"):
            return _plain(405, ("Allow", "GET, HEAD"))
        with_body = method == "GET"
        path, _, query = target.partition("?")
        parts = path.split("/")
        if len(parts) == 4 and parts[1] == "c" and self._cast is not None and not tailnet:
            head, stream = self._cast.answer(
                parts[2], unquote(parts[3]), query, with_body=with_body
            )
            return _Answer(head, stream=stream)
        if len(parts) not in (4, 5) or parts[:2] != ["", "p"]:
            return _plain(404)
        link = self._link(parts[2])
        if link is None:
            return _plain(404)
        name = [unquote(part) for part in parts[3:]]
        if len(name) == 1:
            if name[0].casefold() != f"video{link.video.suffix}".casefold():
                return _plain(404)
            return (await self._video(link.video, headers, with_body=with_body))._replace(token=parts[2])
        matched = _SUBTITLE.fullmatch(name[1]) if name[0] == "sub" else None
        if matched is None or int(matched[1]) >= len(link.subtitles):
            return _plain(404)
        return await self._subtitle(link.subtitles[int(matched[1])], with_body=with_body)

    def _link(self, token: str) -> _Link | None:
        """The link with this token while it works; None for any other."""
        link = self._links.get(token)
        if link is None:
            return None
        if link.expires <= self._now():
            del self._links[token]
            return None
        return link

    async def _video(self, path: Path, headers: dict[str, str], *, with_body: bool) -> _Answer:
        try:
            async with asyncio.timeout(READ_TIMEOUT_S):
                size = await asyncio.to_thread(file_size, path)
        except (OSError, TimeoutError, ValueError) as exc:
            log.info("Play links: a video can't be reached: %s", type(exc).__name__)
            return _plain(404)
        if size is None:
            return _plain(404)
        span = range_span(headers, size)
        if span is False:
            return _plain(416, ("Content-Range", f"bytes */{size}"))
        if span is None:
            reply = FileReply(path, video_type(path), size)
        else:
            start, end = span
            reply = FileReply(path, video_type(path), size, start=start, partial=True, end=end)
        return _Answer(file_head(reply, _EVERY_ANSWER), file=reply if with_body else None)

    async def _subtitle(self, path: Path, *, with_body: bool) -> _Answer:
        kind = path.suffix.lower()
        if kind not in (".srt", ".vtt"):
            return _plain(404)
        try:
            async with asyncio.timeout(READ_TIMEOUT_S):
                data = await asyncio.to_thread(subtitle_bytes, path, convert=kind == ".srt")
        except (OSError, TimeoutError, ValueError) as exc:
            log.info("Play links: a subtitle file can't be read: %s", type(exc).__name__)
            return _plain(404)
        if data is None:
            log.info("Play links: a subtitle file is too big to send")
            return _plain(404)
        return _data(VTT_TYPE, data, with_body=with_body)
