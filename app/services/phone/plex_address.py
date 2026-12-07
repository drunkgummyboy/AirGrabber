"""The Plex address the phone is handed (`/v1/hello` and `/v1/pair`'s `plex.uri` and `plex.lan_uri`;
contract part 29).

What AirGrabber stores (`plex_server_uri`) is the first address of Plex's server that answered the PC:
usually a `https://192-168-1-5.<hash>.plex.direct:32400` name, which a router with DNS-rebinding
protection may not resolve for the phone; on a PC that runs Plex itself it can even be
`https://127.0.0.1:32400` / `localhost`, which on a phone is the phone.

- `uri` is that address as it is (so an older Companion sees what it always saw), unless it is this PC's
  own (loopback / localhost: Plex runs here): then it is the LAN address below, or "" when none can be
  worked out (the phone then uses plex.tv's connections).
- `lan_uri` (new, optional, only beside a `uri` that isn't itself that address) is, whenever one can be
  worked out, a plain LAN address (`http://192.168.1.5:32400`) for a phone whose router refuses the
  `*.plex.direct` name, or a server that isn't reached by name:
  1. the local connections plex.tv lists for the chosen server (`PlexServer.connections`, as
     `connection_order` knows them: a plain `http://address:port` one, or the IP a `*.plex.direct` name
     spells), the address the PC itself reached first, then a private IPv4 one, then `100.64/10`, then IPv6;
  2. else the IP the stored `*.plex.direct` name spells, or the stored address itself when it is an IP;
  3. only when the stored address is this PC's own: this PC's own first home address with the stored port
     (that is `uri`; there is no `lan_uri` then).

Never loopback; never public, link-local or relay. The phone must verify `GET <address>/identity` names
`server_id` before sending the Plex token to a plain-http address (`lan_uri`, or any http `uri`), and
never remember such an address (contract part 29).

Pure: nothing here asks the network. Logs: none (an address is never logged).
"""

from __future__ import annotations

import ipaddress
from collections.abc import Callable, Iterable, Sequence
from urllib.parse import urlsplit

from app.models.plex import PlexServer
from app.services.phone.server import is_home_address, is_loopback

_PLEX_DIRECT = ".plex.direct"
_CARRIER_NAT = ipaddress.ip_network("100.64.0.0/10")


def _host_port(uri: str) -> tuple[str, int | None] | None:
    """(host, port) of an http(s) address; None for anything else or one that doesn't read."""
    try:
        parts = urlsplit(uri.strip())
        port = parts.port
    except ValueError:
        return None
    if parts.scheme not in ("http", "https") or not parts.hostname:
        return None
    return parts.hostname, port


def _spelled_ip(host: str) -> ipaddress.IPv4Address | ipaddress.IPv6Address | None:
    """The IP address `host` is, or that a `*.plex.direct` name spells in its first label
    ("192-168-1-5.hash.plex.direct", an IPv6 one with its dashes as colons)."""
    host = host.strip("[]")
    try:
        return ipaddress.ip_address(host)
    except ValueError:
        pass
    if not host.lower().endswith(_PLEX_DIRECT):
        return None
    label = host.split(".", 1)[0]
    for text in (label.replace("-", "."), label.replace("-", ":")):
        try:
            return ipaddress.ip_address(text)
        except ValueError:
            continue
    return None


def _usable(address: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    """A home address a phone on the home network can reach this PC's Plex on."""
    text = str(address)
    return is_home_address(text) and not is_loopback(text) and not address.is_link_local


def _tier(address: ipaddress.IPv4Address | ipaddress.IPv6Address) -> int:
    if isinstance(address, ipaddress.IPv6Address):
        return 2
    return 1 if address in _CARRIER_NAT else 0


def _plain(address: ipaddress.IPv4Address | ipaddress.IPv6Address, port: int | None) -> str:
    host = f"[{address}]" if address.version == 6 else str(address)
    return f"http://{host}" if port is None else f"http://{host}:{port}"


def _is_this_pc(host: str) -> bool:
    return host.strip("[]").lower() == "localhost" or is_loopback(host.strip("[]"))


def phone_plex_address(
    stored: str,
    servers: Iterable[PlexServer],
    machine_id: str,
    pc_addresses: Callable[[], Sequence[str]],
) -> tuple[str, str | None]:
    """(`uri`, `lan_uri`) to hand the phone (module notes). `stored`: `plex_server_uri`;
    `servers`: plex.tv's last list; `machine_id`: the chosen server's; `pc_addresses`: this PC's
    home addresses, best first (asked only when the stored address is this PC's own)."""
    seen = _host_port(stored)
    own = seen is not None and _is_this_pc(seen[0])
    candidates: list[tuple[ipaddress.IPv4Address | ipaddress.IPv6Address, int | None]] = []
    first: tuple[ipaddress.IPv4Address | ipaddress.IPv6Address, int | None] | None = None
    if seen is not None and not own:
        spelled = _spelled_ip(seen[0])
        if spelled is not None and _usable(spelled):
            first = (spelled, seen[1])  # the one the PC itself reached
    server = next((one for one in servers if one.machine_id == machine_id), None)
    if server is not None:
        for connection in server.connections:
            if not connection.local:
                continue
            found = _host_port(connection.uri)
            spelled = _spelled_ip(found[0]) if found is not None else None
            if found is not None and spelled is not None and _usable(spelled):
                candidates.append((spelled, found[1]))
    candidates.sort(key=lambda one: _tier(one[0]))  # stable: Plex's order within a tier
    if first is not None:
        candidates.insert(0, first)
    if candidates:
        address, port = candidates[0]
        lan = _plain(address, port)
        if own:
            return lan, None  # Plex runs here: the phone can't use the stored address at all
        return stored, (None if lan == stored else lan)
    if own and seen is not None:
        for text in pc_addresses():
            try:
                address = ipaddress.ip_address(text)
            except ValueError:
                continue
            if _usable(address):
                return _plain(address, seen[1]), None
        return "", None
    return stored, None
