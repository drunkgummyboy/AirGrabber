"""The phone connection's small HTTPS server: JSON over HTTP/1.1, one request per connection.

It answers only paired phones (`POST /v1/pair` being how a phone becomes one) and only addresses
on the home network; `manager_only` keeps a route to a library manager's phone. Never log a
token, a request's query or body, or an exception's text: any of them can hold a token or a file's
path.

A handler answers with a `Reply` (JSON), a `FileReply`: a file sent in pieces (a phone-sized
copy, gigabytes), `Range: bytes=N-` giving 206 from byte N (`file_range`, `range_start`), so a
broken copy resumes; or a `DataReply`: bytes already read (a subtitle).

`Request.local_address` is the address the phone reached this PC on (play links are made on it);
`Request.peer_address` is the TCP peer's own (the connection's, never a header): `is_loopback`
tells a program on this PC (this_pc.py's handover).
The play link server (play_links.py) shares the reading of a request's head (`parse_head`),
`range_span` (exact `bytes=N-M`, as TVs ask), `file_head`, `send_file`, `close_writer` and
`listen`.

Ports (docs/companion/2026-11-21-portability-contract.md): PORTS in order, 58760 first (what
older phones know), then 47760 (outside Windows' dynamic range, which Hyper-V, WSL2 and Docker
reserve pieces of: a bind there fails with "access denied"), then a free port Windows picks (0).
`listen` takes the first that can be bound; the service remembers it and tries it first next time.
`start(host=LOOPBACK)` listens on 127.0.0.1 only (the same-PC desktop app while the phone
connection is off, docs/docker/2026-11-22-server-design.md, 6a).
"""

from __future__ import annotations

import asyncio
import errno
import ipaddress
import json
import logging
import ssl
import traceback
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass, field
from functools import partial, wraps
from http.client import responses
from pathlib import Path
from typing import Any, BinaryIO, Literal, NamedTuple, cast
from urllib.parse import parse_qsl, unquote

from app import identity
from app.i18n import N_, t
from app.models import MANAGER, VIEWER_BEFORE, Allow, PairedPhone, Rights
from app.health import RECORD
from app.services.phone.devices import DeviceStore
from app.services.phone.proxy_line import PROXY_ACK, parse_proxy_line

log = logging.getLogger(__name__)

PORTS = identity.NAMES.phone_ports  # tried in this order (0: a free port Windows picks)
PORT = PORTS[0]  # 58760 (the test copy's own: app/identity.py)
LOOPBACK = "127.0.0.1"  # `start(host=LOOPBACK)`: reachable from this PC only
READ_TIMEOUT = 10.0  # seconds for a whole request to arrive; also for its answer to leave
TLS_TIMEOUT = 10.0  # seconds for the TLS greeting and goodbye, each
INGRESS_TIMEOUT = 5.0  # seconds for the away helper's PROXY line to arrive
LINGER_TIME = 2.0  # seconds to wait for what's still coming after an early answer
MAX_BODY = 64 * 1024
# A backup loaded from the app (backup_page.py) is bigger: these routes alone take up to this much,
# and only from a paired device (the body is read after the token is checked).
MAX_LARGE_BODY = 32 * 1024 * 1024
LARGE_BODY_ROUTES = frozenset({("POST", "/v1/backup/check"), ("POST", "/v1/backup/load")})
LARGE_BODY_EXTRA_S = 120.0  # more time for such a body to arrive (a phone on Wi-Fi)
FILE_CHUNK = 1024 * 1024  # a file's piece: read off the disk, then sent
MAX_CONNECTIONS = 32  # open at once, all sharing the loop with the window
_MAX_HEAD = 16 * 1024
_MAX_DISCARD = 4 * MAX_BODY  # thrown away after an early answer; a body just over the limit fits
_WARN_EVERY = 60.0  # seconds between warnings about one kind of refused connection
# No device token: pairing, and the standalone player's Find subtitles for a file from Explorer
# (play.py: a loopback peer with this run's file-mode secret from this-pc.json).
_PUBLIC_ROUTES = frozenset({("POST", "/v1/pair"), ("POST", "/v1/play/file/subtitles")})
# Answered as the device itself, whoever a TV names (tv_people.py): the list a TV picks a person from.
ACTS_AS_ITSELF = frozenset({("GET", "/v1/people")})
# These wait by design, so their length says nothing about AirGrabber's health.
_WAITING_ROUTES = frozenset({("GET", "/v1/events"), ("POST", "/v1/forge/scan")})
# What a Companion can do, said on every request as a comma-separated list
# (docs/folder-library/2026-11-16-companion-contract.md).
CAPABILITY_HEADER = "x-companion-can"
# What an app says of itself, on every request (devices.py's facts; `service._said`).
KIND_HEADER = "x-companion-kind"
VERSION_HEADER = "x-companion-version"
TV_ORDERS = "tv-orders"  # the TV app takes orders (tv_orders.py); only such a TV is listed and may be sent to
WHOS_WHO = "whos-who"  # it asks for who's who (whos_who.py) and may start the reading it needs
FOLDER_LIBRARY = "folder-library"  # it knows the folder library's routes and answers
# ▶ Play's own sentence for it too (app/services/playback.py's TIMED_OUT_TEXT): one Dutch entry.
FOLDER_TIMEOUT_TEXT = N_("The folder didn't answer in time. Try again.")

_HOME_NETWORKS = tuple(
    ipaddress.ip_network(network)
    for network in (
        "10.0.0.0/8",
        "172.16.0.0/12",
        "192.168.0.0/16",
        "169.254.0.0/16",  # a link without a router
        "100.64.0.0/10",  # carrier-grade NAT: Tailscale, some providers' home networks
        "127.0.0.0/8",
        "::1/128",
        "fe80::/10",
        "fc00::/7",  # IPv6 unique local addresses (a home router's own IPv6 network)
    )
)

ErrorCode = Literal[
    "not_paired",
    "no_plex",
    "no_library",
    "plex_library",
    "not_manager",
    "not_allowed",  # 403: the person doesn't have the right this takes (app/models/rights.py)
    "rights_per_person",  # 409: a device's manager tick is gone; change the person (manage.py)
    "bad_request",
    "not_found",
    "forge_starting",
    "no_longer_there",
    "no_results",
    "failed",
    "no_tmdb_key",  # the actor and title pages: no TMDB key in Settings (person.py, title.py)
    "tmdb_key_refused",  # the actor and title pages: TMDB refuses the key in Settings
    "no_ffmpeg",  # Cast sound streams: MediaForge's ffmpeg isn't on this PC (cast_stream.py)
    "folder_timeout",  # 504: a folder (a share asleep) didn't answer in time; try again
    "last_manager",  # 409: it would leave no library manager's device (manage.py)
    "not_available",  # 409: FlareSolverr can't be switched on here; `message` says why (flaresolverr.py)
    "not_following",  # 404: the phone's person doesn't follow that show (shows.py)
    "no_such_show",  # 404: TVMaze has no show with that number (find.py's fix-match)
    "nothing_to_undo",  # 404: no removal of that show to undo now (shows.py)
    "plex_unreachable",  # 502: plex.tv didn't answer for a sign-in code (plex_setup.py)
    "folders_unreachable",  # 409: no folder of a list could be read (in time) (folder_setup.py)
    "rule_refused",  # 409: a rule on Sorting would be refused (forge_pages.py, folder_setup.py)
    "naming_refused",  # 409: a preset / language / match change refused (forge_pages.py)
    "not_local",  # 403: only the app on this PC itself may (server_control.py)
    "cannot_send",  # 409: this PC can't send a report to the developer (report_send.py)
    "unknown_person",  # 409: the person a TV names (`X-Companion-Person`) isn't there (tv_people.py)
    "no_such_place",  # 404: the place of a Move to isn't in the list (any more) (move_to.py)
    "nothing_to_move",  # 409: Move to has nothing to move; `message` says why (move_to.py)
    "nothing_to_delete",  # 409: Delete has nothing to delete; `message` says why (delete_files.py)
    "cannot_delete",  # 409: every file is on another drive than its Deleted folder (delete_files.py)
    "name_taken",  # 409: nothing could be put back, every name is in use (delete_files.py)
    "playing",  # 409: a file of it is playing now (move_to.py)
    "busy",  # 409: another move, or another MediaForge run, is going (move_to.py)
    "there_already",  # 409: some of it is in the place already; `there_already` lists them (move_to.py)
    "not_magnet",  # 400: the pasted link isn't a magnet link AirGrabber can use (add_magnet.py)
    "already_there",  # 409: the torrent program has that download already (add_magnet.py)
    "refused",  # 409: that release held a program before, so it is never sent (add_magnet.py)
    "no_program",  # 409: no torrent program to send a pasted link to (add_magnet.py)
    "no_offer",  # 409: the other Prowlarr answers again, or was never offered (search_sites.py)
    "tv_busy",  # 409: the TV app is playing something else; `title` says what (tv_orders.py)
    "tv_closed",  # 409: the TV app is closed and AirGrabber can't open it; `can_link` says if it could (tv_orders.py)
    "tv_unreachable",  # 409: the TV didn't answer a link (tv_orders.py)
    "wrong_code",  # 409: the code typed for a link isn't the one the TV shows, or the link ended (tv_orders.py)
]


@dataclass(frozen=True, slots=True)
class Request:
    """`query` also holds a route's `{id}`-like path values, which beat a query's own."""

    method: str
    path: str
    query: dict[str, str]
    body: dict[str, Any]
    phone: PairedPhone | None
    headers: Mapping[str, str] = field(default_factory=dict)  # lowercase names (Range)
    local_address: str = ""  # this PC's address the phone reached it on (the connection's own)
    peer_address: str = ""  # the TCP peer's address (the connection's own, never a header)
    rights: Rights | None = None  # what the phone may do, as the server worked it out

    @property
    def allowed(self) -> Rights:
        """What the asking phone may do (app/models/rights.py). Without `rights` (a request
        made by hand): by its `manager` flag."""
        if self.rights is not None:
            return self.rights
        return MANAGER if self.phone is not None and self.phone.manager else VIEWER_BEFORE


@dataclass(frozen=True, slots=True)
class Reply:
    status: int
    body: dict[str, Any]


@dataclass(frozen=True, slots=True)
class FileReply:
    """A file to send: the bytes from `start` to `end` (included; None: the last byte) of the
    file at `path`, `size` bytes in all (206 with Content-Range when `partial`)."""

    path: Path
    content_type: str
    size: int
    start: int = 0
    partial: bool = False
    end: int | None = None

    @property
    def last(self) -> int:
        """The last byte sent (-1 for an empty file)."""
        return self.size - 1 if self.end is None else self.end

    @property
    def length(self) -> int:
        return self.last + 1 - self.start


@dataclass(frozen=True, slots=True)
class DataReply:
    """Bytes already read (a subtitle file, small), sent as they are with a 200."""

    content_type: str
    data: bytes


AnyReply = Reply | FileReply | DataReply
Handler = Callable[[Request], Awaitable[Reply]]
Route = Callable[[Request], Awaitable[AnyReply]]  # what the server takes: a Handler too


class _Answer(NamedTuple):
    data: bytes
    may_still_come: int = 0  # bytes of the request not read yet that the other side may send
    file: FileReply | None = None  # sent after `data` (its head), in pieces


_MOST_DIGITS = 19  # a byte position past this many digits is no file's


def _range_parts(headers: Mapping[str, str]) -> tuple[int, str] | None:
    """The request's `Range: bytes=N-…`: N and what follows the dash (as sent); None when there
    is none, or it isn't one."""
    wanted = headers.get("range", "").strip()
    if not wanted:
        return None
    unit, _, spec = wanted.partition("=")
    first, dash, last = spec.partition("-")
    if unit.strip().lower() != "bytes" or not dash or not _a_number(first):
        return None
    return int(first), last.strip()


def _a_number(text: str) -> bool:
    """Plain digits a byte position can be (int() refuses the longest texts)."""
    return text.isascii() and text.isdigit() and len(text) <= _MOST_DIGITS


def range_start(headers: Mapping[str, str], size: int) -> int | None | Literal[False]:
    """Where a file of `size` bytes is to be sent from by the request's `Range: bytes=N-` (or
    `bytes=N-M`, read as to the end): N; None for the whole file (no Range, or one not
    understood); False when it starts past the end (416)."""
    parts = _range_parts(headers)
    if parts is None:
        return None
    start = parts[0]
    return False if start >= size else start


def range_span(headers: Mapping[str, str], size: int) -> tuple[int, int] | None | Literal[False]:
    """The bytes of a file of `size` bytes the request's `Range: bytes=N-M` (or `bytes=N-`: to
    the end) asks for, both ends included, the end cut to the file's: (N, M); None for the whole
    file (no Range, or one not understood); False when it starts past the end (416)."""
    parts = _range_parts(headers)
    if parts is None:
        return None
    start, last_text = parts
    if not last_text:
        last = size - 1
    elif _a_number(last_text):
        last = min(int(last_text), size - 1)
    else:
        return None
    if start >= size:
        return False
    return None if last < start else (start, last)


def file_range(path: Path, content_type: str, headers: Mapping[str, str]) -> FileReply | None:
    """The file at `path` as a FileReply, from where the request's Range asks (`range_start`);
    None when it starts past the end (416). Blocking: it stats the file."""
    size = path.stat().st_size
    start = range_start(headers, size)
    if start is False:
        return None
    if start is None:
        return FileReply(path, content_type, size)
    return FileReply(path, content_type, size, start=start, partial=True)


def knows_folders(request: Request) -> bool:
    """The Companion asking knows the folder library (`X-Companion-Can: folder-library`)."""
    said = request.headers.get(CAPABILITY_HEADER, "")
    return FOLDER_LIBRARY in (part.strip().casefold() for part in said.split(","))


def says(headers: Mapping[str, str], capability: str) -> bool:
    """The request's `X-Companion-Can` names `capability`."""
    said = headers.get(CAPABILITY_HEADER, "")
    return capability in (part.strip().casefold() for part in said.split(","))


def knows_whos_who(request: Request) -> bool:
    """The Companion asking asks for who's who (`X-Companion-Can: whos-who`): only for it is anything read ahead,
    and only for it does `GET /v1/now-playing` list what the TV app plays."""
    said = request.headers.get(CAPABILITY_HEADER, "")
    return WHOS_WHO in (part.strip().casefold() for part in said.split(","))


def error_reply(status: int, code: ErrorCode, message: str) -> Reply:
    """An error the app can act on; `message` is one translated sentence saying what to do."""
    return Reply(status, {"error": code, "message": message})


def folder_timeout() -> Reply:
    """504: the folder holding the file (often a NAS's share, asleep) didn't answer within the
    folder library's time limit; unlike `no_longer_there`, the file may well be there."""
    return error_reply(504, "folder_timeout", t(FOLDER_TIMEOUT_TEXT))


def is_home_address(ip: str) -> bool:
    try:
        address = ipaddress.ip_address(ip)
    except ValueError:
        return False
    if isinstance(address, ipaddress.IPv6Address) and address.ipv4_mapped is not None:
        address = address.ipv4_mapped
    return any(address in network for network in _HOME_NETWORKS)


def is_loopback(ip: str) -> bool:
    """`ip` is this PC's own: 127.0.0.0/8 or ::1, also written as IPv4-mapped IPv6."""
    try:
        address = ipaddress.ip_address(ip)
    except ValueError:
        return False
    if isinstance(address, ipaddress.IPv6Address) and address.ipv4_mapped is not None:
        address = address.ipv4_mapped
    return address.is_loopback


Opener = Callable[[str | None, int], Awaitable[asyncio.Server]]  # (host, port) -> listening


def bound_port(server: asyncio.Server) -> int:
    """The port a server listens on (its first socket's)."""
    return int(server.sockets[0].getsockname()[1])


async def listen(
    open_on: Opener, ports: Sequence[int], host: str | None = None
) -> tuple[asyncio.Server, int]:
    """Listen on every address of this PC (`host` None; else on that address only) on the first
    of `ports` that can be bound (0: a free port Windows picks, the same one for IPv4 and IPv6):
    the server and its port. Raises the last OSError when none can be."""
    failed: OSError | None = None
    for port in ports:
        try:
            if port == 0:
                if host is not None:  # one address: one free port, nothing to match
                    server = await open_on(host, 0)
                    return server, bound_port(server)
                return await _on_a_free_port(open_on)
            return await open_on(host, port), port
        except OSError as exc:
            failed = exc
    raise failed if failed is not None else OSError(errno.EADDRINUSE, "no port to try")


async def _on_a_free_port(open_on: Opener) -> tuple[asyncio.Server, int]:
    # Port 0 on every address would give IPv4 and IPv6 a port each: one is found on IPv4, then
    # taken on all of them; if that fails (just taken), IPv4 alone on a new free one.
    probe = await open_on("0.0.0.0", 0)
    port = bound_port(probe)
    probe.close()
    await probe.wait_closed()
    try:
        return await open_on(None, port), port
    except OSError:
        server = await open_on("0.0.0.0", 0)
        return server, bound_port(server)


class Refused(Exception):
    """A request that can't be read; becomes a `bad_request` reply."""

    def __init__(self, status: int = 400) -> None:
        super().__init__()
        self.status = status


def _bad_request(status: int) -> Reply:
    return error_reply(
        status,
        "bad_request",
        t("AirGrabber couldn't read that request, so try again or update the AirGrabber app."),
    )


def bad_request() -> Reply:
    """For a handler: what the phone sent makes no sense."""
    return _bad_request(400)


def _not_paired() -> Reply:
    return error_reply(
        401,
        "not_paired",
        t(
            "This phone isn't connected to AirGrabber any more, "
            "so connect it again from AirGrabber's Settings."
        ),
    )


def _not_manager() -> Reply:
    return error_reply(
        403,
        "not_manager",
        t(
            "Only a library manager can do this, so ask the person who set up AirGrabber "
            "to let you, under People."
        ),
    )


def not_manager() -> Reply:
    """For a handler that lets every phone in but keeps some of what it does to a library
    manager's phone (`manager_only` keeps a whole route)."""
    return _not_manager()


def manager_only(handler: Handler) -> Handler:
    """`handler`, for a library manager's phone only: any other gets a `not_manager` reply."""

    @wraps(handler)
    async def for_a_manager(request: Request) -> Reply:
        if request.phone is None or not request.phone.manager:
            return _not_manager()
        return await handler(request)

    return for_a_manager


def not_allowed() -> Reply:
    """The asking person doesn't have the right this takes."""
    return error_reply(
        403,
        "not_allowed",
        t("You can't do this, so ask a library manager to change what you can do, under People."),
    )


def _needs(right: Callable[[Rights], bool]) -> Callable[[Handler], Handler]:
    def only(handler: Handler) -> Handler:
        @wraps(handler)
        async def checked(request: Request) -> Reply:
            if request.phone is None or not right(request.allowed):
                return not_allowed()
            return await handler(request)

        return checked

    return only


# `handler` for a person with that right only (403 `not_allowed`). The follow one takes Yes: a
# call that is to be asked for first never reaches the handler (asking.py answers it).
forge_only = _needs(lambda rights: rights.forge)
downloads_only = _needs(lambda rights: rights.downloads)
follow_only = _needs(lambda rights: rights.follow is Allow.YES)
download_only = _needs(lambda rights: rights.download is Allow.YES)
# Stopping a "Download missing" run: one's own, asked for or approved.
may_download = _needs(lambda rights: rights.download is not Allow.NO)
# Stopping following, and taking that back: with "Ask first" too.
may_unfollow = _needs(lambda rights: rights.follow is not Allow.NO)


def auto_download_for(request: Request) -> bool | None:
    """The automatic-download switch a follow or a watchlist add starts with: Settings' own
    (None) for a person who may download, else off."""
    return None if request.allowed.download is Allow.YES else False


def _not_found() -> Reply:
    return error_reply(
        404,
        "not_found",
        t("AirGrabber doesn't know that request, so update AirGrabber here and the app on your phone."),
    )


def _failed() -> Reply:
    return error_reply(
        500, "failed", t("Something went wrong in AirGrabber, so try again in a moment.")
    )


def _as_http(reply: Reply) -> bytes:
    # All ASCII (\u escapes, whatever the text holds); a 204 has none (a phone's HTTP library
    # refuses a body there).
    body = b"" if reply.status == 204 else json.dumps(reply.body).encode()
    head = (
        f"HTTP/1.1 {reply.status} {responses.get(reply.status, '')}\r\n"
        "Content-Type: application/json; charset=utf-8\r\n"
        f"Content-Length: {len(body)}\r\n"
        "Connection: close\r\n\r\n"
    )
    return head.encode() + body


def file_head(reply: FileReply, extra: Sequence[tuple[str, str]] = ()) -> bytes:
    """The answer's head for `reply`, with the `extra` headers (name, value) besides."""
    status = 206 if reply.partial else 200
    head = (
        f"HTTP/1.1 {status} {responses[status]}\r\n"
        f"Content-Type: {reply.content_type}\r\n"
        f"Content-Length: {reply.length}\r\n"
        "Accept-Ranges: bytes\r\n"
    )
    if reply.partial:
        head += f"Content-Range: bytes {reply.start}-{reply.last}/{reply.size}\r\n"
    head += "".join(f"{name}: {value}\r\n" for name, value in extra)
    return (head + "Connection: close\r\n\r\n").encode()


def _data_http(reply: DataReply) -> bytes:
    head = (
        "HTTP/1.1 200 OK\r\n"
        f"Content-Type: {reply.content_type}\r\n"
        f"Content-Length: {len(reply.data)}\r\n"
        "Connection: close\r\n\r\n"
    )
    return head.encode() + reply.data


def parse_head(raw: bytes) -> tuple[str, str, dict[str, str]]:
    """(method, target, headers with lowercase names). Latin-1 can't fail on any byte."""
    request_line, *header_lines = raw.removesuffix(b"\r\n\r\n").decode("latin-1").split("\r\n")
    parts = request_line.split(" ")
    if len(parts) != 3 or not parts[2].startswith("HTTP/1."):
        raise Refused
    headers: dict[str, str] = {}
    for line in header_lines:
        name, colon, value = line.partition(":")
        if not colon:
            raise Refused
        headers[name.strip().lower()] = value.strip()
    return parts[0], parts[1], headers


def _bearer_token(headers: Mapping[str, str]) -> str | None:
    """The token sent, if it could be one: tokens are plain ASCII, and `DeviceStore.find` can't
    take every text (a lone surrogate fails to encode)."""
    scheme, _, token = headers.get("authorization", "").partition(" ")
    token = token.strip()
    if scheme.lower() != "bearer" or not token or not token.isascii():
        return None
    return token


def _body_size(headers: Mapping[str, str], limit: int = MAX_BODY) -> int:
    if "transfer-encoding" in headers:
        raise Refused
    value = headers.get("content-length", "0")
    if not (value.isascii() and value.isdigit()):
        raise Refused
    # Too long a number can't be a size, and int() refuses the longest ones.
    if len(value) > len(str(limit)) or int(value) > limit:
        raise Refused(413)
    return int(value)


def _announced_size(headers: Mapping[str, str]) -> int:
    """How much body may come after answering without reading it."""
    try:
        return _body_size(headers)
    except Refused:
        return _MAX_DISCARD


def _parse_body(raw: bytes) -> dict[str, Any] | None:
    """The JSON object sent (nothing sent is an empty one), or None if it isn't one."""
    if not raw:
        return {}
    try:
        body = json.loads(raw)
        # JSON's \ud800 gets past the parsing as a lone surrogate, which no handler should meet.
        json.dumps(body, ensure_ascii=False).encode()
    except (ValueError, RecursionError):  # UnicodeError is a ValueError
        return None
    return body if isinstance(body, dict) else None


def _path_values(pattern: str, path: str) -> dict[str, str] | None:
    """What the route's `{name}` parts hold in this path, or None if it isn't this route."""
    wanted = pattern.split("/")
    sent = path.split("/")
    if len(wanted) != len(sent):
        return None
    values: dict[str, str] = {}
    for want, have in zip(wanted, sent, strict=True):
        if want.startswith("{") and want.endswith("}"):
            if not have:
                return None
            values[want[1:-1]] = unquote(have)
        elif want != have:
            return None
    return values


class PhoneServer:
    def __init__(
        self,
        routes: Mapping[tuple[str, str], Route],
        devices: DeviceStore,
        cert: Path,
        key: Path,
        *,
        rights_of: Callable[[PairedPhone], Rights] | None = None,
        acting: Callable[[PairedPhone, Mapping[str, str]], PairedPhone | Reply] | None = None,
        heard: Callable[[PairedPhone, Mapping[str, str], str], Awaitable[None]] | None = None,
    ) -> None:
        """`rights_of`: what a paired phone may do, asked at every request; the phone's
        `manager` flag is the Settings right from then on. `acting`: the phone as this request
        asks to be answered (a TV naming the person it asks for, tv_people.py), or the reply that
        says it can't be, except on routes in `ACTS_AS_ITSELF`. `heard`: told of every request of a paired device
        (the device, its headers, the TCP peer's address) before it is answered: a TV app that is there
        (tv_orders.py); a failure never fails the request."""
        self._routes = routes
        self._heard = heard
        self._devices = devices
        self._rights_of = rights_of
        self._acting = acting
        self._cert = cert
        self._key = key
        self._server: asyncio.Server | None = None
        self.port: int | None = None  # the port it listens on, while it runs
        self._ingress: asyncio.Server | None = None  # the away helper's door (start_ingress)
        self.ingress_port: int | None = None
        self._connections: set[asyncio.Task[None]] = set()
        self._next_warning: dict[str, float] = {}

    @property
    def running(self) -> bool:
        return self._server is not None

    async def start(self, ports: int | Sequence[int] = PORTS, *, host: str | None = None) -> None:
        """Listen on every address of this PC (`host` None; LOOPBACK: this PC only), on the
        first of `ports` that can be bound (`listen`). Raises OSError when none can be (each in
        use, or kept by Windows)."""
        if self._server is not None:
            return
        context = self._tls_context()

        # TLS starts per connection, in _serve: whoever gets refused doesn't even get a handshake.
        async def open_on(host: str | None, port: int) -> asyncio.Server:
            return await asyncio.start_server(
                partial(self._accept, context), host=host, port=port, limit=_MAX_HEAD
            )

        self._server, self.port = await listen(
            open_on, (ports,) if isinstance(ports, int) else ports, host
        )
        log.info("Phone connection listening on port %d", self.port)

    def _tls_context(self) -> ssl.SSLContext:
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.minimum_version = ssl.TLSVersion.TLSv1_2
        context.load_cert_chain(self._cert, self._key)
        return context

    async def start_ingress(self) -> int:
        """The away helper's door (app/services/away): a listener on 127.0.0.1, on a free port,
        whose connections each start with a PROXY line (proxy_line.py) naming the tailnet address
        the phone really has. That address, never 127.0.0.1, is then the peer (and the PC's own
        tailnet address the one it reached), so nothing that trusts a loopback peer (this_pc.py's
        pairing code, the file-mode secret, the PC-only actions) works through it. Returns its
        port; asking again gives the same one."""
        if self._ingress is not None and self.ingress_port is not None:
            return self.ingress_port
        context = self._tls_context()
        self._ingress = await asyncio.start_server(
            partial(self._accept_ingress, context), host=LOOPBACK, port=0, limit=_MAX_HEAD
        )
        self.ingress_port = bound_port(self._ingress)
        return self.ingress_port

    async def stop(self) -> None:
        """Stop listening and drop every open connection, also those still being worked on."""
        server, self._server = self._server, None
        self.port = None
        ingress, self._ingress = self._ingress, None
        self.ingress_port = None
        if ingress is not None:
            ingress.close()
            ingress.abort_clients()
        if server is None:
            if ingress is not None:
                await ingress.wait_closed()
            return
        server.close()
        server.abort_clients()
        connections = tuple(self._connections)
        for connection in connections:
            connection.cancel()
        await asyncio.gather(*connections, return_exceptions=True)
        await server.wait_closed()
        if ingress is not None:
            await ingress.wait_closed()
        log.info("Phone connection stopped")

    async def _accept_ingress(
        self,
        context: ssl.SSLContext,
        reader: asyncio.StreamReader,
        writer: asyncio.StreamWriter,
    ) -> None:
        """A connection the away helper hands over: its PROXY line first (a bad one, a late one
        or one naming an address off the tailnet drops it), then the ACK that lets the phone's
        bytes through, then as any other connection with the tailnet address as its peer."""
        try:
            async with asyncio.timeout(INGRESS_TIMEOUT):
                line = await reader.readuntil(b"\r\n")
        except (TimeoutError, OSError, asyncio.IncompleteReadError, asyncio.LimitOverrunError):
            writer.close()
            return
        peer = parse_proxy_line(line)
        if peer is None:
            self._warn_now_and_then("Refused a tailnet connection with a wrong header")
            writer.close()
            return
        try:
            writer.write(PROXY_ACK)
            await writer.drain()
        except OSError:
            writer.close()
            return
        self._accept(context, reader, writer, peer=peer.source, local=peer.destination)

    def _accept(
        self,
        context: ssl.SSLContext,
        reader: asyncio.StreamReader,
        writer: asyncio.StreamWriter,
        *,
        peer: str | None = None,
        local: str | None = None,
    ) -> None:
        """`peer` / `local`: the addresses the away helper's PROXY line named (else the
        connection's own)."""
        if peer is None:
            seen = writer.get_extra_info("peername")
            peer = str(seen[0]) if seen else None
        if peer is None or not is_home_address(peer):
            self._warn_now_and_then("Refused a connection from outside the home network")
            writer.close()
            return
        if len(self._connections) >= MAX_CONNECTIONS:
            self._warn_now_and_then("Refused a connection: too many are open")
            writer.close()
            return
        # The phone's TLS greeting may be on its way already; left to the plain reader, it's lost.
        cast(asyncio.ReadTransport, writer.transport).pause_reading()
        connection = asyncio.create_task(
            self._serve(context, reader, writer, peer=peer, local=local), name="phone-connection"
        )
        self._connections.add(connection)
        connection.add_done_callback(self._connections.discard)

    def _warn_now_and_then(self, message: str) -> None:
        now = asyncio.get_running_loop().time()
        if now >= self._next_warning.get(message, 0.0):
            self._next_warning[message] = now + _WARN_EVERY
            log.warning(message)

    async def _serve(
        self,
        context: ssl.SSLContext,
        reader: asyncio.StreamReader,
        writer: asyncio.StreamWriter,
        *,
        peer: str | None = None,
        local: str | None = None,
    ) -> None:
        # A handshake that doesn't finish never reaches the streams, so writer.wait_closed() would
        # wait for nothing and keep the connection's place taken.
        try:
            await writer.start_tls(
                context, ssl_handshake_timeout=TLS_TIMEOUT, ssl_shutdown_timeout=TLS_TIMEOUT
            )
        except Exception:
            log.debug("A phone connection never finished its TLS handshake")
            writer.transport.abort()
            return
        except asyncio.CancelledError:
            writer.transport.abort()
            raise
        try:
            answer = await self._answer(
                reader,
                local if local is not None else _local_address(writer),
                peer if peer is not None else _peer_address(writer),
            )
            if answer is not None:
                async with asyncio.timeout(READ_TIMEOUT):
                    writer.write(answer.data)
                    await writer.drain()
                if answer.file is not None:
                    await send_file(writer, answer.file)
                await _discard(reader, answer.may_still_come)
        except OSError:  # a timeout is one too
            log.debug("A phone connection ended early")
        finally:
            await close_writer(writer)

    async def _answer(
        self, reader: asyncio.StreamReader, local_address: str, peer_address: str = ""
    ) -> _Answer | None:
        """What to send back, or None when the other side went away before finishing."""
        try:
            return await self._answer_request(reader, local_address, peer_address)
        except Refused as refused:
            return _Answer(_as_http(_bad_request(refused.status)), _MAX_DISCARD)
        except asyncio.LimitOverrunError:
            return _Answer(_as_http(_bad_request(400)), _MAX_DISCARD)
        except TimeoutError:
            return _Answer(_as_http(_bad_request(408)), _MAX_DISCARD)
        except (asyncio.IncompleteReadError, OSError):
            return None
        except Exception as exc:
            _log_failure("reading a request", exc)
            return _Answer(_as_http(_failed()), _MAX_DISCARD)

    async def _answer_request(
        self, reader: asyncio.StreamReader, local_address: str, peer_address: str = ""
    ) -> _Answer:
        deadline = asyncio.get_running_loop().time() + READ_TIMEOUT
        async with asyncio.timeout_at(deadline):
            raw_head = await reader.readuntil(b"\r\n\r\n")
        method, target, headers = parse_head(raw_head)
        path, _, query_text = target.partition("?")

        found = self._find_route(method, path)
        phone = None
        if found is None or (method, found[0]) not in _PUBLIC_ROUTES:
            token = _bearer_token(headers)
            phone = self._devices.find(token) if token is not None else None
            if phone is None:
                return _Answer(_as_http(_not_paired()), _announced_size(headers))
            await self._devices.saw(phone.id)  # when it was last seen (devices.py: in memory)
            if self._heard is not None:
                try:
                    await self._heard(phone, headers, peer_address)
                except Exception as exc:  # noqa: BLE001 - what a request is for doesn't depend on it
                    _log_failure("noting who asked", exc)
        if found is None:
            return _Answer(_as_http(_not_found()), _announced_size(headers))
        pattern, handler, path_values = found
        if phone is not None and self._acting is not None and (method, pattern) not in ACTS_AS_ITSELF:
            acted = self._acting(phone, headers)
            if isinstance(acted, Reply):
                return _Answer(_as_http(acted), _announced_size(headers))
            phone = acted

        large = (method, pattern) in LARGE_BODY_ROUTES
        size = _body_size(headers, MAX_LARGE_BODY if large else MAX_BODY)
        async with asyncio.timeout_at(deadline + (LARGE_BODY_EXTRA_S if large else 0.0)):
            raw_body = await reader.readexactly(size)
        body = _parse_body(raw_body)
        if body is None:
            return _Answer(_as_http(_bad_request(400)))
        query = dict(parse_qsl(query_text, keep_blank_values=True)) | path_values
        rights = None
        if phone is not None and self._rights_of is not None:
            rights = self._rights_of(phone)
            phone = phone.model_copy(update={"manager": rights.settings})
        request = Request(
            method, path, query, body, phone, headers, local_address, peer_address, rights
        )
        try:
            if (method, pattern) in _WAITING_ROUTES:
                reply = await handler(request)
            else:
                with RECORD.route(f"{method} {pattern}") as call:
                    reply = await handler(request)
                    if isinstance(reply, Reply):
                        call.status(reply.status)
            if isinstance(reply, FileReply):
                return _Answer(file_head(reply), file=reply)
            if isinstance(reply, DataReply):
                return _Answer(_data_http(reply))
            return _Answer(_as_http(reply))
        except Exception as exc:
            _log_failure(f"answering {method} {pattern}", exc)
            return _Answer(_as_http(_failed()))

    def _find_route(self, method: str, path: str) -> tuple[str, Route, dict[str, str]] | None:
        for (route_method, pattern), handler in self._routes.items():
            if route_method == method:
                values = _path_values(pattern, path)
                if values is not None:
                    return pattern, handler, values
        return None


def _local_address(writer: asyncio.StreamWriter) -> str:
    """This PC's address the connection came in on ("" when it can't be told)."""
    own = writer.get_extra_info("sockname")
    return str(own[0]) if isinstance(own, tuple) and own else ""


def _peer_address(writer: asyncio.StreamWriter) -> str:
    """The TCP peer's address ("" when it can't be told)."""
    peer = writer.get_extra_info("peername")
    return str(peer[0]) if isinstance(peer, tuple) and peer else ""


def _log_failure(where: str, exc: Exception) -> None:
    """Where it went wrong and the exception's kind; never its text, which may hold secrets."""
    frames = "".join(traceback.format_tb(exc.__traceback__))
    log.error("Phone connection: %s failed: %s\n%s", where, type(exc).__name__, frames)


async def send_file(
    writer: asyncio.StreamWriter, reply: FileReply, *, send_timeout: float = READ_TIMEOUT
) -> None:
    """The file's bytes (`reply.start` to its `last`) in FILE_CHUNK pieces. Opened, read and
    closed in a worker thread (the disk, or a share, mustn't hold up the window), the open and
    each piece's read given READ_TIMEOUT, its sending `send_timeout`: a share that drops mid-copy
    ends the connection, not just the copy. Raises OSError (TimeoutError is one) when it can't go
    on."""
    opening = asyncio.ensure_future(asyncio.to_thread(_opened_at, reply.path, reply.start))
    try:
        async with asyncio.timeout(READ_TIMEOUT):
            source = await asyncio.shield(opening)
    except BaseException:
        opening.add_done_callback(_close_when_opened)  # opened too late: closed all the same
        raise
    try:
        left = reply.length
        while left > 0:
            async with asyncio.timeout(READ_TIMEOUT):
                piece = await asyncio.to_thread(source.read, min(FILE_CHUNK, left))
            if not piece:
                raise OSError("the file got shorter while it was being sent")
            left -= len(piece)
            async with asyncio.timeout(send_timeout):
                writer.write(piece)
                await writer.drain()
    finally:
        _close_later(source)


def _close_later(source: BinaryIO) -> None:
    """Close the file in a worker thread, without waiting: after a read that gave up, closing
    waits for that read to end."""
    closing = asyncio.get_running_loop().run_in_executor(None, source.close)
    closing.add_done_callback(_retrieve)


def _close_when_opened(opening: asyncio.Future[BinaryIO]) -> None:
    if not opening.cancelled() and opening.exception() is None:
        _close_later(opening.result())


def _retrieve(done: asyncio.Future[Any]) -> None:
    """An outcome nobody waits for (its exception's text may hold a path: never logged)."""
    if not done.cancelled():
        done.exception()


def _opened_at(path: Path, start: int) -> BinaryIO:
    source = path.open("rb")
    try:
        source.seek(start)
    except BaseException:
        source.close()
        raise
    return source


async def _discard(reader: asyncio.StreamReader, most: int) -> None:
    """Throw away what's still coming, shortly. Closing with bytes unread resets the connection,
    which can cost the phone the answer it was just sent. (TLS can't half-close here: the answer's
    Content-Length tells the phone where it ends.)"""
    try:
        async with asyncio.timeout(LINGER_TIME):
            while most > 0:
                data = await reader.read(min(most, 65536))
                if not data:
                    return
                most -= len(data)
    except TimeoutError:
        pass


async def close_writer(writer: asyncio.StreamWriter) -> None:
    writer.close()
    try:
        async with asyncio.timeout(TLS_TIMEOUT):
            await writer.wait_closed()
    except (OSError, TimeoutError):
        writer.transport.abort()
