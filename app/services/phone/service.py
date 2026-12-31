"""The phone connection as a whole (`services.phone`): on or off, pairing, and being found.

Every copy has it since 3.23.0 (OPEN_TO_EVERYONE, the owner, 2026-11-20). Before, it existed only on a
PC whose data folder held the file ENABLED_MARKER: without it there was no Settings page, `run` returned
at once and nothing started, whatever the settings said. Setting OPEN_TO_EVERYONE back to False brings
that back, with the hidden switch (the owner, 2026-11-10): seven quick clicks on "Version …" in
Settings → Updates & backup write or delete that file (`switch_here`); it counts from the next start,
and the paired phones stay in the settings either way. While it is open the clicks do nothing.

Off (the default) it does nothing: no port, no certificate (but see the desktop app below). On,
it runs the HTTPS server (app/services/phone/server.py) and a small UDP finder, which tells a phone that knows this PC's id
where it is now, for when the PC's address changes. After the HTTPS server it starts the play
link server (app/services/phone/play_links.py, plain http for the phone's player and TVs; a port
in use there leaves the rest running). A start that fails never stops the app: it says why in one
plain sentence (`problem`), and `run` tries again now and then, for a port that a closing
AirGrabber still held.

Ports (docs/companion/2026-11-21-portability-contract.md): Windows' dynamic range, where 58760 –
58762 are, may be reserved by Hyper-V, WSL2 or Docker. The server tries the port it got last time
(`Settings.phone_port`, this PC's own), then server.py's PORTS (58760, 47760, a free one); the
finder listens on each of FINDER_PORTS it can (58761, 47761) and answers with the server's port;
the play link server tries play_links.py's PLAY_PORTS and hello says its port (`play_port`).
`problem` names the port only when none at all could be bound. `check_network` (firewall.py,
asked by the page) finds a Public network or a firewall rule blocking "Python": `network_hint`.

No library, no phone app (the owner's decision): without one (Plex or the user's own folders,
app/services/library_source.py) no code is made, and every route but `/v1/pair` and `/v1/hello`
answers 409 with one plain sentence. `/v1/hello` also says where the phone finds a newer
Companion (`app_update`, companion_app.py). It says where the library is (`"library": "plex" |
"folders" | null`, the main source: "plex" whenever Plex is connected), whether the user's own
folders are on, also beside Plex (`"folders"`, `folders_on`: the two shelves,
docs/folder-library/2026-11-16-alongside-plex-design.md, the phone's Downloaded section), and keeps
`"plex": null` without Plex. A Companion that knows the folder library
says so on every request (`X-Companion-Can: folder-library`, `knows_folders`); one that doesn't
sees what it always saw: `no_plex` unless Plex is the library, so an older Companion sees "no Plex"
and nothing else. With the header, no library at all is `no_library`
(docs/folder-library/2026-11-16-companion-contract.md). The page follows the library
(`has_library`).

A phone pairs by scanning a code (`new_pairing_payload`) made for a person, or for nobody: then it
follows the person selected at that moment with no more than a viewer's rights until someone picks
a person for it (the very first device follows the first person who can manage); the phone has no
say in it. Settings changes each phone's name and person afterward (`change_phone`), and with the
person what it may do; the server reads the phone at every request, so that counts at once.
The Plex token goes out only in `/v1/pair`'s and `/v1/hello`'s answers: never in the code, never
in a log.

The desktop app on this PC (docs/docker/2026-11-22-server-design.md, 6a) connects without
pairing: each start of the phone server writes the handover file (this_pc.py) with a one-time
local code, which `/v1/pair` takes as `local_code` from a loopback peer only (the TCP peer, never
a header), as a library manager named "This PC". A wrong code, or one from anywhere else, gets the
same 401 as a phone's wrong code. On an install that has the desktop app (`desktop_app_installed`:
HKCU\\Software\\AirGrabber's `DesktopApp`) the phone server listens on 127.0.0.1 only while the
phone connection is off (`local_only`): no finder, no play links, no phone-sized copies, and the
page doesn't count it as running. Switched on, it listens on every address as before. Without
the desktop app nothing listens while it's off, as before.

A device that can't scan (a desktop app on another PC, docs/docker/2026-11-22-server-design.md,
6) pairs with a typed invite code a library manager's device asked for (`POST
/v1/devices/invite`, manage.py; invites.py): `/v1/pair` takes a proof of it bound to the
certificate the device sees (`invite_proof`, never the code), and its answer adds
`fingerprint_proof`. An invite for nobody pairs a viewer too, except the first device: in the Docker
image, a start with no device paired writes a lasting invite (until used or the next start) to
`pairing-code.txt` in the data folder, deleted once any device has paired (`_first_device_code`).
Managers also list, change and unpair devices there (manage.py), never leaving none of them.

Nothing here logs a token, a code, an address or an exception's text.
"""

from __future__ import annotations

import asyncio
import errno
import ipaddress
import json
import logging
import os
import socket
import ssl
import sys
import uuid
from collections.abc import Awaitable, Callable, Iterable, Mapping, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, cast

from app.health import RECORD
from app import __version__, identity
from app.config import AppPaths, in_image
from app.i18n import N_, t
from app.models import PairedPhone, Profile, Rights
from app.models.plex import PlexServer
from app.services.phone.cast_stream import CastStreams
from app.services.phone.certificate import ensure_certificate
from app.services.phone.companion_app import app_update
from app.services.phone.copies import PhoneCopies
from app.services.phone.devices import (
    DeviceStore,
    PairingCode,
    clean_kind,
    is_older,
    rights_of,
)
from app.services.phone.tv_people import acting_phone, may_become_a_tv, named
from app.services.phone.firewall import NetworkCheck, NetworkFacts
from app.services.phone.invites import MAX_WRONG as MAX_WRONG_INVITES
from app.services.phone import first_code
from app.services.phone.invites import InviteCode, finder_hint, fingerprint_short, server_proof
from app.services.phone.library import PLEX_LIBRARY_TEXT as PLEX_LIBRARY_TEXT  # re-exported
from app.services.phone.manage import DeviceRoutes
from app.services.phone.play_links import PLAY_PORTS, PlayLinks
from app.services.phone.plex_address import phone_plex_address
from app.services.phone.sends import PhoneSends
from app.services.phone.server import (
    KIND_HEADER,
    LOOPBACK,
    PORTS,
    VERSION_HEADER,
    AnyReply,
    PhoneServer,
    Reply,
    Request,
    Route,
    error_reply,
    is_home_address,
    is_loopback,
    knows_folders,
)
from app.services.phone.server_control import ServerControl
from app.services.magnet_paste import MagnetPaste
from app.services.reinstall import ReinstallService
from app.services.self_check import SelfCheck
from app.services.phone.this_pc import ThisPcHandover, desktop_app_installed
from app.services.library_source import LibrarySource, folders_on, library_shown, library_source
from app.services.phone_app import PhoneApp
from app.services.plex import plex_connected, server_token
from app.services.profiles import ProfileService
from app.services.settings import SettingsService

log = logging.getLogger(__name__)

OPEN_TO_EVERYONE = True  # every copy has the phone connection, marker or not (False: only with the marker)
ENABLED_MARKER = "phone-connection.enabled"  # a file directly in the data folder (AppPaths.root)

API_VERSION = 1  # a Companion refuses any other: new abilities are hello's keys, not a new version


def server_details(run_mode: str) -> dict[str, str | bool]:
    """hello's `server`: how this AirGrabber runs (`kind` "window" / "server"), on which system
    (`platform` "windows" / "linux" / "macos" / "other"), whether inside a container image
    (`in_image`: AIRGRABBER_IN_IMAGE=1), and its version."""
    platform = {"win32": "windows", "linux": "linux", "darwin": "macos"}.get(sys.platform, "other")
    return {
        "kind": run_mode,
        "platform": platform,
        "in_image": in_image(),
        "version": __version__,
    }
# Listened on each that can be bound (one is enough): 58761 and 47761; the test copy's own are
# 58771 and 47771, the real AirGrabber beside it holding the others (app/identity.py).
FINDER_PORTS = identity.NAMES.finder_ports
MAX_PHONE_NAME = 60  # what a phone calls itself; the request isn't signed in yet
RETRY_S = 30.0  # between tries while it's on but not (all) running

# Only when no port at all could be bound (each one tried, the last a free one Windows picks).
PORT_BUSY_TEXT = N_(
    "Windows wouldn't give the phone connection a network port, so restart your PC and try "
    "again."
)
# What keeps phones out though it runs (firewall.py): Windows' own question calls AirGrabber
# "Python", the program that runs it.
PUBLIC_NETWORK_TEXT = N_(
    "Windows treats this network as public, so your phone can't reach this PC: in Windows' "
    "Settings → Network & internet, open this network's properties and choose Private network."
)
FIREWALL_BLOCKS_TEXT = N_(
    "Windows Firewall is blocking “Python” (that's AirGrabber), so your phone can't reach this "
    "PC: in Windows Security → Firewall & network protection → Allow an app through firewall, "
    "tick “Python” for Private networks."
)
START_FAILED_TEXT = N_(
    "AirGrabber couldn't start the phone connection, so restart AirGrabber and try again."
)
FINDER_BUSY_TEXT = N_(
    "Another program is in the way of the phone connection, so your phone may not find this PC "
    "when its address changes: restart your PC to fix it."
)
CERTIFICATE_REMADE_TEXT = N_(
    "AirGrabber had to replace its security certificate, so phones connected earlier won't "
    "connect any more: connect each of them again."
)
PACKAGES_MISSING_TEXT = N_(
    "AirGrabber couldn't install what the phone connection needs, so check your internet "
    "connection: it tries again when you start it tomorrow."
)
OFF_TEXT = N_("The phone connection isn't running, so turn it on first.")
NO_NETWORK_TEXT = N_(
    "This PC isn't on a home network, so connect it to the same network as your phone and try "
    "again."
)
CODE_REFUSED_TEXT = N_(
    "That code has expired or was already used, so show a new code in AirGrabber's Settings and "
    "scan that one."
)
BAD_PAIRING_TEXT = N_("AirGrabber couldn't read that code, so scan it again.")
NEEDS_LIBRARY_TEXT = N_(
    "Connect Plex in Settings → Plex & library or choose your own folders in Settings → "
    "Folders first to use the phone app."
)
# For a Companion that doesn't know the folder library: what it has always been told.
NO_PLEX_TEXT = N_("AirGrabber isn't connected to Plex, so connect Plex in AirGrabber on your PC.")
NO_LIBRARY_TEXT = N_(
    "AirGrabber has no library yet, so connect Plex or choose your folders in AirGrabber's "
    "Settings → Plex & library or Settings → Folders."
)
PHONE_NAME_TEXT = N_("Phone")
ME_TEXT = N_("Me")  # a person with no name yet, as /v1/people says it (people.py)
THIS_PC_NAME_TEXT = N_("This PC")  # the desktop app on this PC, paired by its local code
PAIRING_FILE = "pairing-code.txt"  # in the data folder, in the Docker image (`_first_device_code`)
# The file's second line: a file, like the log, so English (CLAUDE.md).
PAIRING_FILE_HELP = (
    "Type this code in AirGrabber's desktop app or the AirGrabber app on your phone to pair the first device "
    "with this server. It works once, until the server starts again."
)

# Windows says "access denied" for a port it keeps for itself (Hyper-V's ranges, for one).
_PORT_ERRORS = frozenset({errno.EADDRINUSE, errno.EACCES, 10013})


def _ports(ports: int | Sequence[int]) -> tuple[int, ...]:
    return (ports,) if isinstance(ports, int) else tuple(ports)


class PairingUnavailable(Exception):
    """No code can be made now; `str()` says why in one plain sentence."""


def home_only(addresses: Iterable[str]) -> list[str]:
    """The addresses a phone at home can reach this PC on, in order, without repeats."""
    found: list[str] = []
    for text in addresses:
        try:
            address = ipaddress.ip_address(text)
        except ValueError:
            continue
        if (
            is_home_address(text)
            and not address.is_loopback
            and not address.is_link_local
            and text not in found
        ):
            found.append(text)
    return found


_SHARED_NETWORK = ipaddress.ip_network("100.64.0.0/10")  # carrier-grade NAT: Tailscale, VPNs


def ranked_addresses(default_route: str | None, others: Iterable[str]) -> list[str]:
    """The pairing code's host list (docs/companion/2026-11-21-portability-contract.md): every
    home address of this PC (`home_only`), in the order a phone at home best tries them: the
    private-range IPv4 ones first (the one the default route leaves by before the rest), then
    carrier-grade NAT ones (100.64.0.0/10: Tailscale, a VPN's, also when a full-tunnel VPN
    holds the default route), then IPv6 unique local ones."""
    found = home_only([*([default_route] if default_route else []), *others])

    def tier(text: str) -> int:
        address = ipaddress.ip_address(text)
        if isinstance(address, ipaddress.IPv6Address):
            return 2
        return 1 if address in _SHARED_NETWORK else 0

    return sorted(found, key=tier)  # stable: the default route's first within its tier


def _default_route_address() -> str | None:
    """The IPv4 address this PC's traffic leaves by (the default route's adapter)."""
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
            # Sends nothing: it only makes Windows pick the adapter. (An address reserved for
            # documentation, so it goes by the default route.)
            probe.connect(("192.0.2.1", 9))
            return str(probe.getsockname()[0])
    except OSError:
        return None


def _host_addresses() -> list[str]:
    """Every address of this PC Windows lists for its name: IPv4, then IPv6 (no zone)."""
    found: list[str] = []
    name = socket.gethostname()
    try:
        found += socket.gethostbyname_ex(name)[2]
    except OSError:
        pass
    try:
        for *_, address in socket.getaddrinfo(name, None, socket.AF_INET6):
            found.append(str(address[0]).partition("%")[0])
    except OSError:
        pass
    return found


def this_pcs_addresses() -> list[str]:
    """This PC's home-network addresses, in the order `ranked_addresses` gives them."""
    return ranked_addresses(_default_route_address(), _host_addresses())


def _write_pairing_file(target: Path, code: str) -> None:
    """The code on its first line, how to use it on the next: a `.part` file, then
    `os.replace`, readable by its owner only where the system has such modes."""
    part = target.with_name(target.name + ".part")
    part.unlink(missing_ok=True)  # one left from before would keep its own mode
    handle = os.open(part, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(handle, "w", encoding="utf-8", newline="\n") as file:
        file.write(f"{code}\n{PAIRING_FILE_HELP}\n")
    os.replace(part, target)


def _delete_pairing_file(target: Path) -> None:
    target.with_name(target.name + ".part").unlink(missing_ok=True)
    target.unlink(missing_ok=True)


def _said(request: Request) -> tuple[object, object]:
    """What a device says about itself (`kind`, `app_version`): in the body of the pair POST, in
    a query (`/v1/hello?kind=phone&app_version=0.17.2`), or in the two headers every request of
    the apps carries (`X-Companion-Kind`, `X-Companion-Version`: all that GET /v1/hello of an app
    holds, its pair body being the only one with the facts); in that order. Not yet checked
    (devices.py's `clean_kind`, `clean_version`)."""
    body, query, headers = request.body, request.query, request.headers
    return (
        body.get("kind", query.get("kind", headers.get(KIND_HEADER))),
        body.get("app_version", query.get("app_version", headers.get(VERSION_HEADER))),
    )


def _clean_name(name: str) -> str:
    """What a phone calls itself as shown in Settings: one line, of a sensible size."""
    printable = "".join(char if char.isprintable() else " " for char in name)
    cleaned = " ".join(printable.split())[:MAX_PHONE_NAME].rstrip()
    return cleaned or t(PHONE_NAME_TEXT)


ANY_PC_QUESTION = b"AGC? *"


class _Finder(asyncio.DatagramProtocol):
    """Answers `AGC? <pc id>` with `AGC! <pc id> <port>`, on the home network only. And `AGC? *`
    (a device pairing with a typed invite, which doesn't know the PC's id yet; docs/docker design
    6a, 2026-12-02) with the same answer, but only while a typed invite works (`inviting`): a PC
    with none stays quiet, so a device's try there is never a wrong try against its invite."""

    def __init__(
        self,
        pc_id: str,
        port: int,
        inviting: Callable[[], bool] = lambda: False,
        hint: Callable[[], str | None] = lambda: None,
    ) -> None:
        """`hint`: with the setup's first code armed, what `AGC? *` answers add as a fourth field (invites.finder_hint),
        so a device that knows the code tells this server from another on the network (contract 2026-12-31 §6)."""
        self._question = f"AGC? {pc_id}".encode()
        self._answer = f"AGC! {pc_id} {port}".encode()
        self._inviting = inviting
        self._hint = hint
        self._transport: asyncio.DatagramTransport | None = None

    def connection_made(self, transport: asyncio.BaseTransport) -> None:
        self._transport = cast(asyncio.DatagramTransport, transport)

    def datagram_received(self, data: bytes, addr: tuple[str | Any, int]) -> None:
        anyone = data == ANY_PC_QUESTION and self._inviting()
        if (data == self._question or anyone) and is_home_address(str(addr[0])) and self._transport:
            hint = self._hint() if anyone else None
            self._transport.sendto(self._answer + (b" " + hint.encode() if hint else b""), addr)

    def error_received(self, exc: Exception) -> None:
        # Windows reports an earlier answer that found nobody home on the next read.
        log.debug("The phone finder got %s", type(exc).__name__)


class PhoneService:
    def __init__(
        self,
        settings: SettingsService,
        paths: AppPaths,
        profiles: ProfileService,
        routes_factory: Callable[[], Mapping[tuple[str, str], Route]],
        *,
        library_free_routes: Callable[[], Mapping[tuple[str, str], Route]] = dict,
        port: int | Sequence[int] = PORTS,
        finder_port: int | Sequence[int] = FINDER_PORTS,
        addresses: Callable[[], list[str]] = this_pcs_addresses,
        sends: PhoneSends | None = None,
        copies: PhoneCopies | None = None,
        play_links: PlayLinks | None = None,
        play_port: int | Sequence[int] = PLAY_PORTS,
        cast: CastStreams | None = None,
        network_check: NetworkCheck | None = None,
        this_pc: ThisPcHandover | None = None,
        desktop_app: Callable[[], bool] = desktop_app_installed,
        clock: Callable[[], datetime] | None = None,
        plex_servers: Callable[[], Sequence[PlexServer]] = tuple,
    ) -> None:
        """`routes_factory`: the routes of everything else the phone may ask (read at each
        start), each answering only while there is a library (`_needs_library`);
        `library_free_routes`: the ones that answer without one as well (My shows, shows.py). `play_links`: the play link server, run with the connection (the routes make
        its links). `port`, `finder_port`, `play_port`: the ports tried, in order (the server's
        after the one it got last time, `Settings.phone_port`). `network_check`: whether Windows
        keeps phones out (firewall.py's `check_network`; none: never asked). `this_pc`: the
        handover file for the desktop app on this PC (this_pc.py; none: in %LOCALAPPDATA%).
        `desktop_app`: whether this install has the desktop app (blocking, asked once in a
        thread). `plex_servers`: plex.tv's last list of Plex servers (PlexService's
        `known_servers`), for the Plex address the phone is handed (plex_address.py).
        `clock`: the typed invites' (invites.py; none: the real one). `port`,
        `finder_port`, `play_port`, `addresses`, `clock`: for tests."""
        self._settings = settings
        self._paths = paths
        self._profiles = profiles
        self._routes_factory = routes_factory
        self._library_free_routes = library_free_routes
        self._ports = _ports(port)
        self._finder_ports = _ports(finder_port)
        self._addresses = addresses
        self._network_check = network_check
        self._plex_servers = plex_servers
        self._network: NetworkFacts | None = None  # the last check's word (None: none yet)
        # "window", or "server" for a start without one (`main.py --server`, set before `run`):
        # hello's `server.kind` (docs/docker/2026-11-22-server-design.md, 11).
        self.run_mode = "window"
        # The hidden server's stop / restart for the desktop app (server_control.py; set by the
        # wiring): hello's `server_control` where it is offered.
        self.server_control: ServerControl | None = None
        # "Install AirGrabber again" (reinstall.py; set by the wiring): hello's `reinstall` says whether it is offered.
        self.reinstall: ReinstallService | None = None
        # Release or Beta (pc_status.py's `PUT /v1/pc/channel`; set by the wiring): hello's `update_channel` says whether it is offered.
        self.update_channel: Callable[[], bool] = lambda: False
        self.self_check: SelfCheck | None = None  # the check after an update (self_check.py)
        # Paste a magnet link on the Downloads page (magnet_paste.py; set by the wiring): hello's `add_magnet`.
        self.magnets: MagnetPaste | None = None
        # Delete files (delete_files.py; set by the wiring): hello's `delete_files` says whether MediaForge's side runs.
        self.delete_available: Callable[[], bool] | None = None
        # Hello's `desktop_update` (app/services/desktop_app.py; set by the wiring): a version
        # of the desktop app waiting for its Restart.
        self.desktop_update: Callable[[], dict[str, Any] | None] | None = None
        # The version of the desktop app this release names (app/desktop_release.json; set by the
        # wiring): `update_waiting` of This PC's device in `GET /v1/devices`.
        self.desktop_version: Callable[[], str | None] | None = None
        # Hello's `app_from_pc` (app/services/phone_app.py; set by the wiring): the version code
        # of the phone app this PC can hand out, looked at again at each hello and pairing.
        self.phone_app: PhoneApp | None = None
        # Hello's `way_back` (app/services/phone/way_back.py; set by the wiring): {} where the
        # desktop app can go back to the old window.
        self.way_back: Callable[[], dict[str, Any] | None] | None = None
        # Hello's `flaresolverr` (app/services/phone/flaresolverr.py; set by the wiring): where AirGrabber's
        # own FlareSolverr stands ("More sites"), present where this PC can offer it at all.
        self.flaresolverr: Callable[[], dict[str, Any]] | None = None
        # Hello's `away` for a device and the tailnet addresses the pairing code adds
        # (app/services/phone/away.py, app/services/away; set by the wiring).
        self.away_hello: Callable[[PairedPhone], dict[str, Any]] | None = None
        self.away_hosts: Callable[[], Sequence[str]] = tuple
        # The first-start conversation's place (app/services/phone/setup.py): hello's `setup`.
        self.setup_hello: Callable[[PairedPhone], dict[str, Any]] | None = None
        # Told of every request of a paired device (tv_orders.py: a TV app that is there, and where it asked from).
        self.on_asked: Callable[[PairedPhone, Mapping[str, str], str], Awaitable[None]] | None = None
        self._checking: asyncio.Task[None] | None = None
        # What was sent to each phone and what it holds (its menu in Settings).
        self.sends = sends if sends is not None else PhoneSends(settings)
        # Phone-sized copies of 4K films (copies.py): started with the server, said in hello.
        self.copies = copies
        self._play_links = play_links
        self._play_ports = _ports(play_port)
        # Cast sound streams (cast_stream.py, served by the play link server): said in hello.
        self._cast = cast
        # Read once: the page and the service agree until the next start.
        self.available = OPEN_TO_EVERYONE or (paths.root / ENABLED_MARKER).is_file()
        # The hidden switch has something to switch while it isn't open to everyone.
        self.can_switch = not OPEN_TO_EVERYONE
        self._devices = DeviceStore(settings, clock=clock)
        # Without a window the last person who can manage needs a device to do it with.
        profiles.needs_device = lambda: self.run_mode == "server"
        self._code = PairingCode()
        # Typed invites (invites.py), the first device's in the image too: one at a time.
        self._invites = InviteCode(clock) if clock is not None else InviteCode()
        self._pairing_file: Path | None = None  # pairing-code.txt, while this start's is there
        self._first: str | None = None  # the setup's first code (normalised), while it can still pair a device
        self._server: PhoneServer | None = None
        self._finders: list[asyncio.DatagramTransport] = []
        self._fingerprint = ""  # of the certificate in use, once it runs
        self._this_pc = this_pc if this_pc is not None else ThisPcHandover()
        self._desktop_app_check = desktop_app
        self._desktop_app: bool | None = None  # what `desktop_app` said (None: not asked yet)
        self._local_only = False  # the server listens on 127.0.0.1 only (switched off)
        self._local_problem: str | None = None  # why that didn't start (for the log, not the page)
        self._lock = asyncio.Lock()  # one start or stop at a time
        self._closed = False
        self._listeners: list[Callable[[], None]] = []
        self.problem: str | None = None  # why it isn't (fully) working, in one plain sentence
        self._had_library = library_source(settings.current)
        self._unsubscribe_settings = settings.subscribe(self._settings_changed)

    def switched_on_here(self) -> bool:
        """Whether this PC's data folder holds ENABLED_MARKER now (the next start's say)."""
        return (self._paths.root / ENABLED_MARKER).is_file()

    async def switch_here(self, on: bool) -> None:
        """The hidden switch: write or delete ENABLED_MARKER. Counts from the next start; raises
        OSError when the file can't be written or deleted."""
        marker = self._paths.root / ENABLED_MARKER
        if on:
            await asyncio.to_thread(marker.write_text, "", encoding="utf-8")
        else:
            await asyncio.to_thread(marker.unlink, missing_ok=True)
        log.info("Phone features switched %s here (from the next start)", "on" if on else "off")

    # -- what the page shows ---------------------------------------------------------------------

    @property
    def on(self) -> bool:
        """What the switch says, whether or not it managed to start."""
        return self._settings.current.phone_connection_on

    @property
    def running(self) -> bool:
        """Phones can connect now (not while it listens for this PC only, `local_only`)."""
        return self._server is not None and not self._local_only

    @property
    def local_only(self) -> bool:
        """It is off, and the server listens on 127.0.0.1 only: for the desktop app on this PC,
        never for phones."""
        return self._server is not None and self._local_only

    @property
    def port(self) -> int | None:
        """The port phones connect on now (None: not running, or for this PC only)."""
        return self._server.port if self._server is not None and not self._local_only else None

    @property
    def network_hint(self) -> str | None:
        """What keeps phones out though it runs (the last `check_network`'s word), in plain
        words; None when nothing does, or it isn't known."""
        facts = self._network
        if facts is None:
            return None
        lines = [t(PUBLIC_NETWORK_TEXT)] if facts.public else []
        if facts.blocked:
            lines.append(t(FIREWALL_BLOCKS_TEXT))
        return "\n".join(lines) or None

    async def check_network(self) -> None:
        """Ask Windows whether the network is Public or its firewall blocks this Python (one
        question at a time; a later call while one runs waits for that one)."""
        if self._network_check is None:
            return
        if self._checking is None or self._checking.done():
            self._checking = asyncio.ensure_future(self._check_network())
        await asyncio.shield(self._checking)

    async def _check_network(self) -> None:
        assert self._network_check is not None
        try:
            facts = await self._network_check()
        except Exception as exc:  # a hint, never a failure
            log.warning("Network check failed: %s", type(exc).__name__)
            return
        if facts != self._network:
            self._network = facts
            self._notify()

    @property
    def ever_started(self) -> bool:
        """It has been on on this PC before (so Windows has already asked about the network)."""
        return bool(self._settings.current.phone_fingerprint)

    @property
    def notice(self) -> str | None:
        """Phones connected earlier trust another certificate than the one in use, so they'll
        refuse this PC: said until one connects again, or they're all disconnected."""
        current = self._settings.current
        if (
            self._fingerprint
            and current.phone_devices
            and current.phone_fingerprint != self._fingerprint
        ):
            return t(CERTIFICATE_REMADE_TEXT)
        return None

    def phones(self) -> tuple[PairedPhone, ...]:
        return self._settings.current.phone_devices

    def last_seen(self, phone: PairedPhone) -> datetime | None:
        """When the device last asked something (devices.py: a little behind in the settings,
        right here)."""
        return self._devices.last_seen(phone)

    def update_waiting(self, phone: PairedPhone) -> bool:
        """Whether this device's app is older than the one this PC hands out: a phone, foldable or
        tablet against the phone app's version.json, This PC's own app against the release's
        desktop app. False when either version is unknown, and for any other device."""
        latest: str | None = None
        if phone.this_pc:
            latest = self.desktop_version() if self.desktop_version is not None else None
        elif phone.kind in ("phone", "foldable", "tablet"):
            latest = self.phone_app.version_name if self.phone_app is not None else None
        return is_older(phone.app_version, latest)

    @property
    def people(self) -> tuple[Profile, ...]:
        """AirGrabber's people, whom a phone can belong to."""
        return self._profiles.people

    @property
    def library_source(self) -> LibrarySource | None:
        """Where the library is: Plex, the user's own folders, or None."""
        return library_source(self._settings.current)

    @property
    def has_library(self) -> bool:
        """There is a library (Plex or the folders): without one the phone app has nothing to
        show."""
        return self.library_source is not None

    def _settings_changed(self, current: Any) -> None:
        """The library came, went or moved between Plex and the folders: the page follows."""
        now = library_source(current)
        if now != self._had_library:
            self._had_library = now
            self._notify()

    def subscribe(self, listener: Callable[[], None]) -> Callable[[], None]:
        """Call `listener` after every change the page shows. Returns what unsubscribes it."""
        self._listeners.append(listener)

        def unsubscribe() -> None:
            if listener in self._listeners:
                self._listeners.remove(listener)

        return unsubscribe

    def _notify(self) -> None:
        for listener in list(self._listeners):
            try:
                listener()
            except Exception:
                log.exception("Phone connection listener failed")

    # -- on and off ------------------------------------------------------------------------------

    async def set_on(self, on: bool) -> None:
        """Turn it on or off, also for the next start. A start that fails sets `problem`."""
        await self._settings.update(phone_connection_on=on)
        async with self._lock:
            if on:
                await self._start()
            else:
                await self._stop()
                self.problem = None
                if await self._wants_local():
                    await self._start_local()
        self._notify()

    async def run(self, retry_s: float = RETRY_S) -> None:
        """For as long as the app runs: start it when the settings say on, and try again what
        failed. While it's off: only the 127.0.0.1 listener on an install with the desktop app,
        nothing otherwise. Ends at once on a PC without the connection."""
        if not self.available:
            return
        while not self._closed:
            if self.on:
                if not self._fully_running:
                    async with self._lock:
                        # It may have been turned off while waiting for the lock.
                        if self.on:
                            with RECORD.loop_run("phone"):
                                await self._start()
                    self._notify()
            elif self._server is None and await self._wants_local():
                async with self._lock:
                    if not self.on:
                        await self._start_local()
            await asyncio.sleep(retry_s)

    async def _wants_local(self) -> bool:
        """This install has the desktop app. A yes is kept; a no (or a registry that fails) is
        asked again next time: the server may set `DesktopApp` after this start's first look."""
        if self._desktop_app:
            return True
        try:
            found = bool(await asyncio.to_thread(self._desktop_app_check))
        except Exception as exc:
            if self._desktop_app is None:  # said once
                log.warning("Couldn't tell whether the desktop app is here: %s", type(exc).__name__)
            found = False
        self._desktop_app = found
        return found

    async def desktop_app_marked(self) -> None:
        """`DesktopApp` was just set (app/services/desktop_app.py): the desktop app is here now, so
        while off listen on 127.0.0.1 at once, and while running write this-pc.json, without
        waiting for a restart."""
        self._desktop_app = None  # ask again
        if self._closed or not self.available or not await self._wants_local():
            return
        async with self._lock:
            server = self._server
            if server is None:
                if not self.on:
                    await self._start_local()
            elif server.port is not None and self._fingerprint:
                await self._this_pc.publish(
                    self._settings.current.phone_pc_id, server.port, self._fingerprint
                )
        log.info("The desktop app is here now: the phone server answers it")
        self._notify()

    async def aclose(self) -> None:
        """The app is closing: stop, and don't start again."""
        self._unsubscribe_settings()
        if self._checking is not None:
            self._checking.cancel()
        async with self._lock:
            self._closed = True
            await self._stop()
        if self.copies is not None:
            await self.copies.aclose()

    @property
    def _fully_running(self) -> bool:
        return (
            self._server is not None
            and not self._local_only
            and bool(self._finders)
            and (self._play_links is None or self._play_links.running)
        )

    async def _start(self) -> None:
        """Start what isn't running; `problem` says what didn't work out."""
        if self._closed or not self.available:
            return
        if self._local_only:  # it listened for this PC only: phones need every address
            await self._stop()
        self._local_problem = None
        problem = None
        if self._server is None:
            problem = await self._start_server()
        if self._server is not None and not self._finders:
            problem = await self._start_finder()
        if self._server is not None:
            # After the phone server; its problem is said when the rest has none.
            links_problem = await self._start_play_links()
            problem = problem or links_problem
        self.problem = problem

    async def _start_local(self) -> None:
        """While it's off, on an install with the desktop app: the phone server on 127.0.0.1
        only (no finder, no play links). A failure is logged; the page doesn't show it."""
        if self._closed or not self.available or self._server is not None:
            return
        self._local_problem = await self._start_server(local_only=True)

    async def _start_server(self, *, local_only: bool = False) -> str | None:
        try:
            cert, key, fingerprint = await asyncio.to_thread(ensure_certificate, self._paths)
        except ImportError as exc:  # the optional cryptography couldn't be installed
            self._log_start_failure("No package for the phone connection's certificate", exc)
            return t(PACKAGES_MISSING_TEXT)
        except (OSError, ValueError) as exc:
            self._log_start_failure("No certificate for the phone connection", exc)
            return t(START_FAILED_TEXT)
        await self._remember_identity(fingerprint, local_only=local_only)
        self._fingerprint = fingerprint
        others = {
            key: self._needs_library(handler) for key, handler in self._routes_factory().items()
        }
        routes = {**others, **self._library_free_routes(), **self._own_routes()}
        server = PhoneServer(
            routes, self._devices, cert, key, rights_of=self.rights_of, acting=self.acting_phone,
            heard=self._asked,
        )
        remembered = self._settings.current.phone_port
        ports = self._ports
        if remembered > 0:  # the one it got last time first: the phones know it
            ports = (remembered, *(one for one in ports if one != remembered))
        try:
            await server.start(ports, host=LOOPBACK if local_only else None)
        except ssl.SSLError as exc:
            # The key doesn't go with the certificate. Without the certificate the next try makes
            # a new pair (`notice` then tells about the phones paired before).
            self._log_start_failure("The phone connection's key is unusable", exc)
            cert.unlink(missing_ok=True)
            return t(START_FAILED_TEXT)
        except OSError as exc:
            self._log_start_failure("The phone connection can't start", exc)
            return t(PORT_BUSY_TEXT if exc.errno in _PORT_ERRORS else START_FAILED_TEXT)
        self._server = server
        self._local_only = local_only
        self._local_problem = None
        if server.port is not None and server.port != remembered:
            await self._settings.update(phone_port=server.port)
        if server.port is not None and await self._wants_local():  # the desktop app is here
            await self._this_pc.publish(
                self._settings.current.phone_pc_id, server.port, fingerprint
            )
        if not local_only:
            await self._first_device_code()
        if self.copies is not None and not local_only:
            await self.copies.start()  # tries the card once: hello says what it found
            self.sends.resume_copies()  # sent phone-sized from the PC before a restart
        return None

    async def _remember_identity(self, fingerprint: str, *, local_only: bool = False) -> None:
        """This PC's id, made once, and the certificate the paired phones trust. With phones
        paired, another certificate than theirs stays unsaved: that's how `notice` knows. For
        this PC only (`local_only`) just the id: `ever_started` stays about the network."""
        current = self._settings.current
        changes: dict[str, str] = {}
        if not current.phone_pc_id:
            changes["phone_pc_id"] = uuid.uuid4().hex
        if not local_only and (not current.phone_fingerprint or not current.phone_devices):
            changes["phone_fingerprint"] = fingerprint
        if changes:
            await self._settings.update(**changes)

    async def _start_finder(self) -> str | None:
        """The finder on each of its ports that can be bound (one is enough), answering with
        the port the phone server got."""
        pc_id = self._settings.current.phone_pc_id
        assert self._server is not None and self._server.port is not None
        server_port = self._server.port
        failed: OSError | None = None
        for port in self._finder_ports:
            try:
                transport, _ = await asyncio.get_running_loop().create_datagram_endpoint(
                    lambda: _Finder(pc_id, server_port, lambda: self._invites.alive, self._finder_hint),
                    local_addr=("0.0.0.0", port),
                )
            except OSError as exc:
                failed = exc
                continue
            self._finders.append(transport)
        if not self._finders:
            self._log_start_failure("The phone finder can't start", failed or OSError())
            return t(FINDER_BUSY_TEXT)
        return None

    async def _start_play_links(self) -> str | None:
        """The play link server, once the phone server runs; a port in use is said, and leaves
        the phone server running."""
        if self._play_links is None or self._play_links.running:
            return None
        try:
            await self._play_links.start(self._play_ports)
        except OSError as exc:
            self._log_start_failure("The play link server can't start", exc)
            return t(PORT_BUSY_TEXT if exc.errno in _PORT_ERRORS else START_FAILED_TEXT)
        return None

    def _log_start_failure(self, what: str, exc: Exception) -> None:
        """The first time as a warning, not every time `run` tries again; never the exception's
        text, which holds a file's path."""
        first = self.problem is None and self._local_problem is None
        level = logging.WARNING if first else logging.DEBUG
        log.log(level, "%s: %s %s", what, type(exc).__name__, getattr(exc, "errno", None))

    async def _stop(self) -> None:
        self._code = PairingCode()  # a code shown before doesn't outlive the connection
        self._invites.cancel()  # nor an invite (the first device's file gets a new one)
        await self._drop_pairing_file()
        finders, self._finders = self._finders, []
        for finder in finders:
            finder.close()
        if self._play_links is not None:
            await self._play_links.stop()
        server, self._server = self._server, None
        self._local_only = False
        await self._this_pc.remove()
        if server is not None:
            await server.stop()
        await self._devices.flush()  # when each device was last seen, until now

    async def open_ingress(self) -> dict[int, int] | None:
        """The away helper's doors ({tailnet port: 127.0.0.1 port}) while the phone connection
        runs for phones; None while it doesn't (it listens for this PC only, or is off)."""
        server = self._server
        if server is None or server.port is None or self._local_only:
            return None
        doors = {server.port: await server.start_ingress()}
        links = self._play_links
        if links is not None and links.port is not None:  # the phone's player, away from home
            doors[links.port] = await links.start_ingress()
        return doors

    # -- pairing ---------------------------------------------------------------------------------

    def new_pairing_payload(self, profile_id: int | None = None) -> str:
        """What the code on the screen holds; it cancels the code before it. `profile_id`: the
        person the device that scans it follows (none: the one selected on the PC). Raises
        PairingUnavailable when a phone couldn't connect anyway."""
        if not self.has_library:
            raise PairingUnavailable(t(NEEDS_LIBRARY_TEXT))
        if self._server is None or self._server.port is None or self._local_only:
            raise PairingUnavailable(t(OFF_TEXT))
        hosts = [*self._addresses()]
        hosts += [one for one in self.away_hosts() if one not in hosts]  # away from home too
        if not hosts:
            raise PairingUnavailable(t(NO_NETWORK_TEXT))
        return json.dumps(
            {
                "v": 1,
                "id": self._settings.current.phone_pc_id,
                "hosts": hosts,
                "port": self._server.port,  # the one it got (PORTS: 58760 unless that failed)
                "fp": self._fingerprint,
                "code": self._code.new(datetime.now(UTC), profile_id),
            },
            separators=(",", ":"),
        )

    async def _asked(self, phone: PairedPhone, headers: Mapping[str, str], peer: str) -> None:
        if self.on_asked is not None:
            await self.on_asked(phone, headers, peer)

    async def remember_tv(self, id: str, *, address: str | None) -> None:
        """A TV app said `tv-orders` (and from which home address): kept with the device (devices.py)."""
        await self._devices.remember_tv(id, address=address)

    async def set_tv_pin(self, id: str, pin: str | None) -> bool:
        """The certificate (SHA-256, hex) a TV's remote service showed when it was linked; None: unlinked."""
        return await self._devices.set_tv_pin(id, pin)

    def rights_of(self, phone: PairedPhone) -> Rights:
        """What a paired device may do now (devices.py)."""
        return rights_of(phone, self._profiles)

    def acting_phone(self, phone: PairedPhone, headers: Mapping[str, str]) -> PairedPhone | Reply:
        """`phone` as one request asks to be answered: a TV that names a person (tv_people.py)."""
        return acting_phone(phone, headers, self._profiles)

    async def disconnect(self, id: str, *, keep_a_manager: bool = False) -> None:
        """This phone's token stops working at once. `keep_a_manager`: without a window, raise
        LastManager (devices.py) instead when it is the last manager's device (with a window the
        PC can always manage)."""
        await self._devices.remove(id, keep_a_manager=keep_a_manager and self.run_mode == "server")
        self._notify()

    async def change_phone(
        self,
        id: str,
        *,
        name: str | None = None,
        profile_id: int | None = None,
        library_view: str | None = None,
        keep_a_manager: bool = False,
    ) -> None:
        """A phone's new name (cleaned up as a phone's own is), person or own library view
        ("pc", "two", "one"); None leaves that as it is. A person who isn't there any more
        changes nothing. Its rights are the person's. `keep_a_manager`: without a window, raise
        LastManager (devices.py) instead of leaving no manager's device."""
        if profile_id is not None and self._profiles.get(profile_id) is None:
            profile_id = None
        manager: bool | None = None
        if profile_id is not None:
            this_pc = any(one.id == id and one.this_pc for one in self.phones())
            manager = this_pc or self._profiles.rights(profile_id).settings
        await self._devices.change(
            id,
            name=_clean_name(name) if name is not None else None,
            manager=manager,
            profile_id=profile_id,
            library_view=library_view,
            keep_a_manager=keep_a_manager and self.run_mode == "server",
        )
        self._notify()

    def _needs_library(self, handler: Route) -> Route:
        """`handler` while there is a library the asking Companion knows: Plex for any, the
        folders only for one that says it knows them. Otherwise 409: `no_library` for one that
        knows the folders, `no_plex` (what it has always been told) for one that doesn't."""

        async def guarded(request: Request) -> AnyReply:
            source = self.library_source
            knows = knows_folders(request)
            if source == "plex" or (source == "folders" and knows):
                return await handler(request)
            if source is None and knows:
                return error_reply(409, "no_library", t(NO_LIBRARY_TEXT))
            return error_reply(409, "no_plex", t(NO_PLEX_TEXT))

        return guarded

    def file_secret_ok(self, secret: str) -> bool:
        """Whether `secret` is this run's file-mode secret (this_pc.py): the standalone player's
        Find subtitles for a file from Explorer (play.py)."""
        return self._this_pc.file_secret_ok(secret)

    def _own_routes(self) -> dict[tuple[str, str], Route]:
        """Pairing, hello and the devices (manage.py), with a library or without one: a fresh
        server's first device is how one gets set up."""
        devices = DeviceRoutes(self, self._profiles, self._new_invite).routes()
        return {("POST", "/v1/pair"): self._pair, ("GET", "/v1/hello"): self._hello, **devices}

    def _new_invite(self, profile_id: int | None = None) -> tuple[str, str]:
        """A new typed invite (it cancels the one before), for that person, and the
        fingerprint's short form."""
        return self._invites.new(person=profile_id), fingerprint_short(self._fingerprint)

    def _finder_hint(self) -> str | None:
        """What the finder adds to its `AGC? *` answer: only while the setup's first code is armed."""
        code = self._invites.first_code
        return finder_hint(code, self._fingerprint) if code is not None and self._first == code else None

    async def _arm_first_code(self) -> bool:
        """The setup's first code (`first_code.py`) as the first device's lasting invite, written nowhere. True when it is
        armed; a code that isn't one, or was used up, leaves everything as without it. A device already paired (or one that
        paired and was removed) spends it for good: that is how a later start knows."""
        self._first = None
        code = first_code.from_setup()
        if code is None:
            return False
        if self._settings.current.phone_devices:
            await self._spend_first_code(code)
            return False
        if await asyncio.to_thread(first_code.is_spent, self._paths.root, code):
            return False
        self._invites.arm_first(code)
        self._first = code
        log.info("A first code from the setup is waiting for the first device")
        return True

    async def _spend_first_code(self, code: str | None = None) -> None:
        """Written before the device that used (or passed) it is added; the memory goes first, so nothing waits on a disk.
        A note that can't be written is said (no code in it); this start still takes the code away."""
        code = code or self._first
        if code is None:
            return
        self._first = None
        if self._invites.first_code == code:
            self._invites.cancel()
        try:
            await asyncio.to_thread(first_code.spend, self._paths.root, code)
        except OSError as exc:
            log.warning("The first code's used-up note couldn't be written: %s", type(exc).__name__)

    async def _first_device_code(self) -> None:
        """In the Docker image, with no device paired: the setup's first code (nothing is written), else a lasting
        invite in pairing-code.txt in the data folder (with one paired, a file left from before goes). Never the code in
        the log."""
        if not in_image():
            return
        armed = await self._arm_first_code()
        if armed:
            await self._drop_pairing_file(left_from_before=True)  # an earlier start's file would show another code
            return
        if self._settings.current.phone_devices:
            await self._drop_pairing_file(left_from_before=True)
            return
        code = self._invites.new(lasting=True)
        target = self._paths.root / PAIRING_FILE
        try:
            await asyncio.to_thread(_write_pairing_file, target, code)
        except OSError as exc:
            self._invites.cancel()  # nobody can read it: none works
            log.warning("The pairing code file couldn't be written: %s", type(exc).__name__)
            return
        self._pairing_file = target
        log.info("A pairing code for the first device is in the data folder")

    async def _drop_pairing_file(self, *, left_from_before: bool = False) -> None:
        """pairing-code.txt goes, when this start wrote it (`left_from_before`: or not)."""
        target, self._pairing_file = self._pairing_file, None
        if target is None and left_from_before:
            target = self._paths.root / PAIRING_FILE
        if target is None:
            return
        try:
            await asyncio.to_thread(_delete_pairing_file, target)
        except OSError as exc:
            log.warning("The pairing code file couldn't be deleted: %s", type(exc).__name__)

    def _gone(self, chosen: int | None) -> bool:
        """A code made for a person who has since been removed: it pairs nobody (the fallback
        could be someone who may do more)."""
        return chosen is not None and self._profiles.get(chosen) is None

    async def _add_device(
        self, name: str, chosen: int | None, request: Request
    ) -> tuple[PairedPhone, str]:
        """A new device, following the person its code was made for. Without one: the person
        selected on the PC, as a viewer's phone until someone picks a person for it (`unpicked`);
        the very first device follows the first person who can manage."""
        unpicked = False
        if chosen is not None:
            profile_id = chosen
        elif not self._settings.current.phone_devices:
            managers = (one for one in self._profiles.people if self._profiles.rights(one.id).settings)
            profile_id = next(managers, self._profiles.current).id
        else:
            profile_id, unpicked = self._profiles.current_id, True
        manager = not unpicked and self._profiles.rights(profile_id).settings
        kind, version = _said(request)
        if clean_kind(kind) == "tv" and not may_become_a_tv(
            profile_id, unpicked=unpicked, profiles=self._profiles
        ):
            kind = None  # kind is only what a device says: a TV of someone who asks first isn't
        return await self._devices.add(
            _clean_name(name), profile_id, manager=manager, unpicked=unpicked,
            kind=kind, app_version=version,
        )

    async def _pair(self, request: Request) -> Reply:
        """By the key sent: `local_code` (the desktop app on this PC), `invite_proof` (a typed code),
        else `code` (the QR code a phone scanned)."""
        if "local_code" in request.body:
            return await self._pair_this_pc(request)
        if "invite_proof" in request.body:
            return await self._pair_invite(request)
        code = request.body.get("code")
        name = request.body.get("name")
        if not isinstance(code, str) or not isinstance(name, str):
            return error_reply(400, "bad_request", t(BAD_PAIRING_TEXT))
        if not self._code.take(code, datetime.now(UTC)) or self._gone(self._code.person):
            return error_reply(401, "not_paired", t(CODE_REFUSED_TEXT))
        await self._spend_first_code()  # any device that pairs ends the setup's first code, before it is added
        phone, token = await self._add_device(name, self._code.person, request)
        # Someone is using this certificate now: the note about the earlier one has done its work.
        await self._settings.update(phone_fingerprint=self._fingerprint)
        await self._drop_pairing_file()
        self._notify()
        await self._look_for_phone_app()
        return Reply(200, {"token": token, **self._about(phone)})

    async def _pair_invite(self, request: Request) -> Reply:
        """A typed invite (invites.py): a viewer, unless it is the first device (the image's
        pairing-code.txt), which manages. A wrong, expired or used code gets what a phone's
        wrong code gets; the first device's, tried wrong too often, is replaced in its file."""
        typed = request.body.get("invite_proof")
        name = request.body.get("name")
        if not isinstance(typed, str) or not isinstance(name, str):
            return error_reply(400, "bad_request", t(BAD_PAIRING_TEXT))
        was_lasting = self._invites.lasting
        code = self._invites.take_proof(typed, self._fingerprint)
        if code is None:
            if was_lasting and not self._invites.alive:
                log.warning(
                    "The first device's pairing code was tried wrong %d times: replaced",
                    MAX_WRONG_INVITES,
                )
                await self._first_device_code()
            return error_reply(401, "not_paired", t(CODE_REFUSED_TEXT))
        if self._gone(self._invites.person):
            return error_reply(401, "not_paired", t(CODE_REFUSED_TEXT))
        await self._spend_first_code()
        phone, token = await self._add_device(name, self._invites.person, request)
        await self._settings.update(phone_fingerprint=self._fingerprint)
        await self._drop_pairing_file()
        log.info("Device %s paired with an invite code", phone.id)
        self._notify()
        proof = server_proof(code, self._fingerprint)
        await self._look_for_phone_app()
        return Reply(200, {"token": token, **self._about(phone), "fingerprint_proof": proof})

    async def _pair_this_pc(self, request: Request) -> Reply:
        """The desktop app on this PC, with the handover file's code (this_pc.py): from a
        loopback peer only, as a library manager named "This PC". A wrong code or another peer
        gets what a phone's wrong code gets; another peer's doesn't count as a try."""
        code = request.body.get("local_code")
        if not isinstance(code, str):
            return error_reply(400, "bad_request", t(BAD_PAIRING_TEXT))
        if not is_loopback(request.peer_address) or not await self._this_pc.take(code):
            return error_reply(401, "not_paired", t(CODE_REFUSED_TEXT))
        await self._spend_first_code()
        phone, token = await self._devices.add(
            t(THIS_PC_NAME_TEXT), self._profiles.current_id, manager=True, this_pc=True,
            kind="pc", app_version=_said(request)[1],
        )
        # The desktop app pinned this certificate: as for a phone, the note has done its work.
        await self._settings.update(phone_fingerprint=self._fingerprint)
        await self._drop_pairing_file()
        self._notify()
        await self._look_for_phone_app()
        return Reply(200, {"token": token, **self._about(phone)})

    async def _hello(self, request: Request) -> Reply:
        assert request.phone is not None  # the server lets only paired phones through
        kind, version = _said(request)
        known = request.phone
        if clean_kind(kind) == "tv" and known.kind != "tv" and (
            known.kind is not None
            or not may_become_a_tv(known.profile_id, unpicked=known.unpicked, profiles=self._profiles)
        ):
            kind = None  # saying it is a TV counts only where nothing is gained (tv_people.py)
        await self._devices.describe(known.id, kind=kind, app_version=version)
        await self._look_for_phone_app()
        # the device as it is now (it may just have said it is a TV), asking as the request says
        phone = next((one for one in self.phones() if one.id == known.id), known)
        phone = phone.model_copy(update={"profile_id": known.profile_id})
        about = self._about(phone)
        if phone.kind == "tv":
            person = self._profiles.get(phone.profile_id)
            about["tv_person"] = {
                "id": phone.profile_id,
                "name": (person.name if person is not None else None) or t(ME_TEXT),
                "asked": not phone.unpicked and named(request.headers) is not None,
            }
        return Reply(200, about)

    async def _look_for_phone_app(self) -> None:
        if self.phone_app is not None:
            await self.phone_app.refresh()

    def _about(self, phone: PairedPhone) -> dict[str, Any]:
        rights = self.rights_of(phone)
        about = {
            "phone_id": phone.id,
            # The Settings right, under the name an older app knows it by.
            "manager": rights.settings,
            # What the device's person may do (app/models/rights.py).
            "rights": rights.model_dump(mode="json"),
            "api_version": API_VERSION,
            "app_version": __version__,
            "plex": self._plex_details(),
            "library": self.library_source,
            "folders": folders_on(self._settings.current),
            # How the Library shows with both: "two" parts or "one" list; null with one source.
            "library_view": library_shown(self._settings.current, phone.library_view),
            # This device's own choice ("pc": the same as the PC; PATCH /v1/settings sets it).
            "library_view_device": phone.library_view or "pc",
            "phone_copies": self.copies is not None and self.copies.available,
            # `GET /v1/phone-copies` and `DELETE …?cancel=1` (copies.py): the copies list and Cancel
            "phone_copy_list": self.copies is not None,
            # `/v1/releases`' `hidden` list and each site's `web_url` (downloads.py)
            "releases_hidden": True,
            # `GET /v1/shows/missing-runs`, `DELETE …/missing` and the `missing_run` notice (shows.py)
            "missing_runs": True,
            "fix_show_match": True,  # `POST /v1/shows/{id}/fix-match` (find.py)
            "find": True,  # `/v1/find` (find.py); an older PC has no such key
            "search_all": True,  # `/v1/search` (search_all.py): library, films, series, people
            "person": True,  # `/v1/person` (person.py), and `progress` on what's downloading
            "title": True,  # `/v1/title` (title.py): any TMDB title's page
            "settings": True,  # `/v1/settings` (settings.py): the phone's Settings screen
            # `/v1/cast-stream` (cast_stream.py): MediaForge's ffmpeg is there to convert sound
            "cast_sound": self._cast is not None and self._cast.available,
            # `/v1/cast-link` (cast_stream.py): the original file as a play link for a TV
            "cast_link": self._cast is not None and self._cast.can_link,
            # Where the phone checks for and fetches a newer Companion (companion_app.py).
            "app_update": app_update(),
            "events": True,  # `GET /v1/events` (app/services/notices.py): what AirGrabber did
            "requests": True,  # "Ask first" and `/v1/requests` (approvals.py)
            "devices": True,  # `/v1/devices…` (manage.py): managers list, change and unpair
            "invites": True,  # `POST /v1/devices/invite` and `/v1/pair`'s `invite` (invites.py)
            # `kind` and `app_version` at `/v1/pair` and `/v1/hello`; `kind`, `app_version`, `last_seen`
            # and `update_waiting` in `GET /v1/devices` (devices.py, manage.py)
            "device_facts": True,
            # A device the PC holds as a TV may name the person it asks for (`X-Companion-Person`),
            # and a TV's hello says `tv_person` (tv_people.py, 2026-12-27)
            "tv_people": True,
            # `details=1` on `/v1/library-page`, `…/continue`, `/v1/shortlist` and `/v1/for-you` adds each
            # card's `backdrop_url`, `overview`, `genres`, `rating`, `length_min` (card_details.py, 2026-12-27)
            "card_details": True,
            # The finder also answers `AGC? *` while a typed invite works (Type a code, design 6a)
            "finder_any": True,
            # `/v1/shortlist` keeps one row per film; each item says every key it answers to (`keys`)
            "shortlist_keys": True,
            # `/v1/report/drop`, `/send`, `/received/open` (report_send.py): "Send to the developer…"
            "report_send": True,
            # `POST /v1/report/send`'s optional `note` is written into the report (report_send.py)
            "report_note": True,
            # `POST /v1/report/send`'s optional `app_health`: the app's own numbers (health.py, part 32)
            "report_health": True,
            # `/v1/now-playing` (now_playing.py): what plays on a TV, to reopen its remote from any app
            "now_playing": True,
            # `GET /v1/play/{key}/who`: who was mentioned (whos_who.py, 2026-12-29); the app says
            # `X-Companion-Can: whos-who` to have the lines read ahead and the TV app's playing listed
            "whos_who": True,
            # `GET /v1/tvs`, `POST /v1/tvs/{id}/play`, `GET /v1/tvs/orders/{order}`, the link's routes and, for the TV
            # app, notice `tv_order` and `POST /v1/tv/order/take` (tv_orders.py, 2026-12-30). A TV app says
            # `X-Companion-Can: tv-orders`.
            "tv_orders": True,
            # The "Which versions do you get?" row is offered (docs/companion/2026-12-31-release-and-beta-contract.md).
            "update_channel": self.update_channel(),
            "tracking": True,  # `/v1/shows…` (shows.py): the tablet's My shows
            # The calendar, search, title pages and Download answer without a library too.
            "browse_without_library": True,
            "plex_setup": True,  # `/v1/plex…` (plex_setup.py): Plex's sign-in, server, libraries
            "search_sites": True,  # `/v1/search-sites…` (search_sites.py): sites, Prowlarr, skips
            "folder_setup": True,  # `/v1/folders…` (folder_setup.py): the lists, counting, browse
            # `/v1/download-program…` (download_program.py): where downloads go, its test
            "download_program": True,
            "play": True,  # `/v1/play/{key}` and its progress (play.py): the standalone player
            # `/v1/forge/move|add|rules…|history…` (forge_pages.py), `ready` in `/v1/forge`
            "forge_pages": True,
            "forge_naming": True,  # `/v1/forge/naming|presets…|matches…|library…` (forge_pages.py)
            # Coming up's episodes carry `note` (the PC card's pill); `suggestions=1` (coming_up.py)
            "calendar_parity": True,
            # `GET /v1/coming-up?films=1` has the calendar's films, and `/v1/settings` the person's
            # "Only my watchlist" (calendar_films.py).
            "calendar_films": True,
            # Coming up's episodes: `on_its_way: true` beside `note: "downloaded"` for a recent grab
            # that isn't in the library yet (the apps say "On its way", not "✓ Downloaded")
            "calendar_on_its_way": True,
            "journey": True,  # `/v1/downloads/journey` (journey.py): each title's road
            # Each journey title and each of its `downloads` carries `release`: the release's name as
            # it was grabbed (journey.py, phone/journey.py)
            "journey_release": True,
            # `POST /v1/grab`'s `replaces` (downloads.py), journey titles' `downloads` and
            # `DELETE /v1/downloads/{row}` (downloads_page.py): replace a download, remove one of several
            "replace_download": True,
            # `DELETE /v1/downloads/looking/{key}` (journey.py) and a title's `stop_looking`: "Stop
            # looking" on a card of a download given up on when no other release was found
            "stop_looking": True,
            # A title whose video starts in another language carries `other_audio`; `DELETE
            # /v1/downloads/audio/{row}` keeps it (journey.py)
            "other_audio": True,
            # `POST /v1/releases` with `early: true` answers without waiting for a slow source, then
            # `search_id` asks for the rest (downloads.py)
            "releases_early": True,
            # Every release of `POST /v1/releases` also has `site`, `version`, `speed`, `tags` and
            # `warnings` (release_facts.py)
            "release_facts": True,
            # Every release of `POST /v1/releases` also has `had` ("now" / "before" / null), the
            # request may carry `replaces`, and `/v1/grab` refuses the release being replaced
            # (had_release.py)
            "release_had": True,
            "bell": True,  # `/v1/bell…` (bell.py): notices kept 7 days, "needs you"
            "downloads_page": True,  # `/v1/downloads…` (downloads_page.py): the PC's Downloads page
            # `GET /v1/downloads/count`, notice `downloads_count`: the ⬇ badge (downloads_page.py)
            "live": True,  # `POST /v1/downloads/watching`, notice `downloads_changed` (downloads_live.py)
            "downloads_count": True,
            # `POST /v1/shows/{id}/undo`: Undo after "Remove show" (shows.py)
            "shows_undo": True,
            # `/v1/library-page…` (library_page.py): the window's Library page, Continue watching
            "library_page": True,
            # `POST /v1/library/check` and `checking` on `GET /v1/library-page` (library_check.py)
            "library_check": True,
            # `POST /v1/library-page/continue/watched` and `…/continue/remove`, notice
            # `continue_changed`: a Continue watching card's Mark as watched / Remove (library_page.py)
            "continue_actions": True,
            # Plex film cards' `needs_fix` and TMDB posters for films Plex got wrong, `POST
            # /v1/library-page/fix-match` (managers), notice `library_page` (library_page.py)
            "plex_fix_match": True,
            # Downloads rows' `meta`, given-up `tried_text`, Choose… and Open the folder
            "downloads_more": True,
            # `GET /v1/spotlight`, `GET /v1/status-line` (frame.py): the window's band and status bar
            "spotlight": True,
            "status_line": True,
            # `GET /v1/news`, notice `news_changed` (news.py): the band about what the person follows
            "news": True,
            # `GET` / `PATCH /v1/looks`, notice `looks_changed` (looks.py): the window's looks
            "looks": True,
            # `/v1/watchlist` films carry the window's card words (watchlist_words.py)
            "watchlist_words": True,
            # `GET /v1/settings/overview` (overview.py): Settings → Overview's cards
            "settings_overview": True,
            # `/v1/search-sites/prowlarr-status` and `…/prowlarr-install` (search_sites.py)
            "prowlarr_panel": True,
            # `prowlarr-status`'s and `/v1/search-sites`' `use_own`, `POST /v1/search-sites/prowlarr-use-own`
            "prowlarr_use_own": True,
            # `use_old` and POST …/prowlarr-use-old: back to the old Prowlarr after a switch by itself
            "prowlarr_use_old": True,
            # `GET /v1/forge/rows`, `…/{id}/show-file`, notice `forge_rows` (forge_rows.py)
            "forge_rows": True,
            # `/v1/forge/rules` gains each rule's `row` and the page's `status` (forge_pages.py)
            "sorting_page": True,
            # `/v1/forge/sorting/…`, notice `forge_sorting` (forge_sorting.py): Sorting's two boxes
            "sorting_boxes": True,
            # `POST /v1/forge/scan`, `…/rules/preview`, `/v1/video-tools…`, notice `video_tools`
            # (forge_extras.py)
            "forge_scan": True,
            "forge_rule_preview": True,
            "forge_top": True,  # `POST /v1/forge/queue/forge`'s `top`: "Use top results"
            "video_tools": True,
            # `/v1/title`'s keys and dates, `/v1/releases`' sites and ★, episodes' play keys
            "title_more": True,
            # `age` / `age_country` in `GET /v1/title`: the Dutch age mark, else the Belgian one (title.py, 2026-12-27)
            "age_mark": True,
            # `GET /v1/play/{key}/tracks`: the copy's sound and subtitle languages (play_tracks.py, 2026-12-27)
            "play_tracks": True,
            # `phone.remove_ready_films` on `/v1/settings`: a film leaves the person's list once it is really
            # ready (ready_films.py, 2026-12-28)
            "remove_ready_films": True,
            # `GET|PUT /v1/move-places`, `/v1/move-to…` and the `moved_to` notice (move_to.py, 2026-12-28)
            "move_to": True,
            # `POST /v1/downloads/magnet`: paste a magnet link (add_magnet.py, 2026-12-28); only where this copy can
            # send a magnet somewhere (a torrent program set up, or Windows' own in APP mode)
            "add_magnet": self.magnets is not None and self.magnets.available,
            # `similar` in `GET /v1/title` (title.py): TMDB's recommendations, find-shaped items
            "title_similar": True,
            # `genre` and `genres` / `genres_complete` on `GET /v1/library-page` (library_page.py)
            "library_genres": True,
            # `quality`, `watched`, `years`, `length`, `rating`, `status`, `added`, `count_only` and `count` /
            # `facts_complete` / `watched_known` on `GET /v1/library-page` (library_filters.py, 2026-12-25)
            "library_filters": True,
            # `have` on a series' episode, `counts` and `summary` on its seasons (find.py,
            # 2026-12-20): where an episode is (Plex, the folders, or left them lately)
            "episode_have": True,
            # `still_url`, `length_min`, `seen`, `position_ms`, `seen_in`, `watch_key` on a series' episodes,
            # and `specials` / `watch_complete` on it (find.py, 2026-12-26; the TV app's episode list)
            "episode_watch": True,
            # a title this run no longer remembers (a restart) is asked of TMDB by its id, so a page
            # the app already had still opens, follows and downloads (find.py, 2026-12-21)
            "find_by_id": True,
            # `needs_you: true` on a Coming up episode (coming_up.py) and `POST /v1/releases`'
            # `"kind": "upgrade"` for a film only the user's own folders have (upgrade.py)
            "calendar_needs_you": True,
            "upgrade_folders": True,
            # `GET` / `PATCH /v1/forge/page-choices` (forge_rows.py): Presets Auto | Manual, Scan subfolders
            "forge_page_choices": True,
            # `GET /v1/forge/activity`, notice `forge_activity` (forge_activity.py): History › Activity
            "forge_activity": True,
            # `/v1/library-setup…`, notice `library_setup` (pc_library.py): Set up my library
            "library_setup": True,
            "setup_shows": True,  # `/v1/setup/shows`, `/v1/setup/follow` (setup_shows.py)
            # `/v1/torrent-app/use-instead` and `…/use-again` (pc_settings.py)
            "use_instead": True,
            "people": True,  # `/v1/people…` (people.py): add, rename / recolour, remove a person
            "watchlist": True,  # `/v1/watchlist…` (watchlist.py): the person's films and switches
            # `/v1/discover` and `/v1/discover/more` (discover.py): the window's Discover / Movies shelves
            "discover_shelves": True,
            # `GET /v1/for-you` (for_you.py): the four rows that replace "Because you follow …" on the
            # home: Waiting on your shelf, Finish what you started, Coming back soon, Hidden gems
            "for_you_waiting": True,
            "for_you_finish": True,
            "for_you_coming_back": True,
            "for_you_hidden_gems": True,
            # `POST /v1/windows/store-python/move` ("Try moving again" when AirGrabber's move off the
            # Microsoft Store's Python failed; the box's `failed` / `can_move`: app/store_move.py)
            "store_python_move": True,
            # The automatic and stuck notices (`auto_downloaded`, `auto_movie_downloaded`, `auto_gave_up`,
            # `auto_movie_gave_up`, `stuck_swapped`, `stuck_given_up`) carry `media`, `tmdb_id`, `show_id`,
            # `season`, `episode` and `poster` (notice_ids.py), for the Windows app's pop-up cards
            "notice_ids": True,
            # `POST /v1/windows/reinstall` ("Install AirGrabber again", this PC only): true where this copy can
            "reinstall": self.reinstall is not None and self.reinstall.available,
            # `POST /v1/windows/check…` and `GET /v1/windows`' `check` (self_check.py, 2026-12-28): true where this copy
            # checks itself after an update (Windows' installed copies); notice `self_check_missing` (kept)
            "self_check": self.self_check is not None and self.self_check.available,
            # `POST /v1/delete…`, `GET|DELETE /v1/deleted…` (delete_files.py, 2026-12-28): only to a person with the
            # Settings right, and only while MediaForge's deleted-files seam runs
            "delete_files": rights.settings and self.delete_available is not None and self.delete_available(),
            # `/v1/settings`' `discover_hide_*`: languages and genres left out of the discovery lists
            "discover_hide": True,
            # `/v1/torrent-app`, `/v1/phone-connection`, `/v1/windows…`, `/v1/subtitles/quota`
            # (pc_settings.py): the rest of the PC's Settings, for the desktop app
            "pc_settings": True,
            # `POST /v1/releases` takes `"kind": "upgrade"` (upgrade.py): Library's Upgrade, 1080p and 4K
            "upgrade": True,
            # `/v1/forge/subtitles/offer`, `…/subtitles`, `/v1/forge/leave-alone…`, the card (forge_more.py)
            "forge_more": True,
            # `GET /v1/forge/run`, `POST /v1/forge/run/cancel`, notice `forge_run` (forge_run.py)
            "forge_run": True,
            "pc_status": True,  # `/v1/pc…` (pc_status.py): version, updates, go back, What's new
            "accounts": True,  # `/v1/accounts…` (accounts.py): TMDB / OpenSubtitles keys, checks
            "backup": True,  # `/v1/backup…` (backup_page.py): save and load, the PC's rules
            "send_to": True,  # `/v1/phones/{id}/…` (send_to.py): Send to phone for another phone
            # check now, gaps, import (shows_tools.py); /v1/shows' last_downloaded
            "shows_tools": True,
            "report": True,  # `GET /v1/report` (report_page.py): the problem report, for managers
            # What runs here: a window or a server without one, on which system.
            "server": server_details(self.run_mode),
        }
        control = self.server_control.hello() if self.server_control is not None else None
        if control is not None:  # a Windows PC's hidden server only
            about["server_control"] = control
            about["retire"] = control  # `POST /v1/server/retire` (server_control.py): AirGrabber moves elsewhere
        if self.away_hello is not None:  # "Use it away from home" (app/services/phone/away.py)
            away = self.away_hello(phone)
            links = self._play_links
            if away.get("hosts") and links is not None and links.ingress_port is not None:
                away["play_port"] = links.port  # the player's links, on the same hosts
            about["away"] = away
        if self.setup_hello is not None:
            about["setup"] = self.setup_hello(phone)
        offered = self.phone_app.version_code if self.phone_app is not None else None
        if offered is not None:  # the phone takes its update from this PC, not from GitHub
            about["app_from_pc"] = offered
        waiting = self.desktop_update() if self.desktop_update is not None else None
        if waiting is not None:  # stage 5: a desktop app version waits for the app's Restart
            about["desktop_update"] = waiting
        back = self.way_back() if self.way_back is not None else None
        if back is not None:
            about["way_back"] = back
        if self.flaresolverr is not None:  # `GET /v1/search-sites/flaresolverr` says the same
            about["flaresolverr"] = self.flaresolverr()
        # The port the play links and Cast streams are served on, while that server runs
        # (missing like on an older PC otherwise: 58762).
        play_port = self._play_links.port if self._play_links is not None else None
        if play_port is not None:
            about["play_port"] = play_port
        return about

    def _plex_details(self) -> dict[str, str] | None:
        """How the phone reaches Plex; None until AirGrabber has found its server itself.
        `uri` is the address the PC itself uses, or a LAN address when that is this PC's own
        loopback; `lan_uri` (only when there is a different one) a plain LAN address for a
        phone that can't use `uri` (plex_address.py, contract part 29)."""
        current = self._settings.current
        if not plex_connected(current) or not current.plex_server_uri:
            return None
        uri, lan = phone_plex_address(
            current.plex_server_uri,
            self._plex_servers(),
            current.plex_server_id,
            self._addresses,
        )
        details = {
            "uri": uri,
            "token": server_token(current),  # the server's own when it has one (shared, Home)
            "server_id": current.plex_server_id,
            "server_name": current.plex_server_name,
        }
        if lan is not None and lan != uri:
            details["lan_uri"] = lan
        return details
