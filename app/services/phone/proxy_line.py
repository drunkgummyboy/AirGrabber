"""The one line a tailnet connection starts with when the away helper hands it to AirGrabber.

The away helper (helpers/away, app/services/away) receives a phone's connection on the tailnet
and passes it on to an "ingress" listener on 127.0.0.1 (`PhoneServer.start_ingress`,
`PlayLinks.start_ingress`). Everything that arrives there comes from this PC's own helper, so it
would look like the PC itself: the desktop app's pairing code, the file-mode secret and the PC-only
actions all trust a loopback peer (`is_loopback`). So the helper starts each connection with a PROXY
line (version 1, as HAProxy defines it) naming the tailnet address the phone really has; the
listener takes THAT as the peer and answers `PROXY_ACK` (one byte) before the phone's bytes (its TLS
greeting) are let through. Only Tailscale's own addresses are accepted, on both ends.

Stdlib only; never logs an address.
"""

from __future__ import annotations

import ipaddress
from dataclasses import dataclass

PROXY_ACK = b"K"
MAX_LINE = 107  # the longest a version 1 line may be, line end included
_TAILNET_NETWORKS = (
    ipaddress.ip_network("100.64.0.0/10"),  # Tailscale's IPv4 addresses
    ipaddress.ip_network("fd7a:115c:a1e0::/48"),  # and its IPv6 ones
)


@dataclass(frozen=True, slots=True)
class ProxyPeer:
    source: str  # the phone's tailnet address
    destination: str  # this PC's tailnet address, the one the phone reached it on


def is_tailnet_address(text: str) -> bool:
    """A Tailscale address (100.64.0.0/10, fd7a:115c:a1e0::/48), IPv4-mapped IPv6 too."""
    try:
        address = ipaddress.ip_address(text)
    except ValueError:
        return False
    if isinstance(address, ipaddress.IPv6Address) and address.ipv4_mapped is not None:
        address = address.ipv4_mapped
    return any(address in network for network in _TAILNET_NETWORKS)


def parse_proxy_line(line: bytes) -> ProxyPeer | None:
    """`PROXY TCP4|TCP6 SOURCE DESTINATION SPORT DPORT\\r\\n` with both addresses on the tailnet,
    else None (the connection is dropped)."""
    if not 0 < len(line) <= MAX_LINE or not line.endswith(b"\r\n"):
        return None
    try:
        parts = line[:-2].decode("ascii").split(" ")
    except UnicodeDecodeError:
        return None
    if len(parts) != 6 or parts[0] != "PROXY" or parts[1] not in ("TCP4", "TCP6"):
        return None
    _, family, source, destination, source_port, destination_port = parts
    if not (_port(source_port) and _port(destination_port)):
        return None
    if not (is_tailnet_address(source) and is_tailnet_address(destination)):
        return None
    wanted = 4 if family == "TCP4" else 6
    if ipaddress.ip_address(source).version != wanted:
        return None
    return ProxyPeer(source, destination)


def _port(text: str) -> bool:
    return text.isascii() and text.isdigit() and 0 < int(text) < 65536
