"""What AirGrabber and the away helper say to each other: one JSON object per line.

AirGrabber to the helper (its stdin): `{"cmd": "login" | "logout" | "stop"}`.
The helper to AirGrabber (its stdout): `ready`, `state` (`needs_login`, `needs_machine_auth`,
`starting`, `stopped`, `signed_out`), `login_url` (`url`), `running` (`ips`, `name`, `expires`),
`connected` (a phone came through), `error` (`code`) and `stopped`. The source is helpers/away.

A line that isn't one of these is dropped (the helper is our own, but a line must never be able to
break the reader). Nothing here is ever logged: a URL, an address or an account's name.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any

MAX_LINE = 16 * 1024
COMMANDS = frozenset({"login", "logout", "stop"})
_EVENTS = frozenset(
    {"ready", "state", "login_url", "running", "connected", "error", "stopped"}
)
STATES = frozenset(
    {"needs_login", "needs_machine_auth", "starting", "stopped", "signed_out"}
)


@dataclass(frozen=True, slots=True)
class Event:
    kind: str
    state: str = ""
    url: str = ""
    code: str = ""
    name: str = ""
    expires: int = 0
    ips: tuple[str, ...] = field(default_factory=tuple)


def command(name: str) -> bytes:
    """One command line for the helper's stdin."""
    if name not in COMMANDS:
        raise ValueError("not a helper command")
    return json.dumps({"cmd": name}).encode("ascii") + b"\n"


def parse_event(line: bytes) -> Event | None:
    """The event a line says, or None for anything else."""
    if not 0 < len(line) <= MAX_LINE:
        return None
    try:
        data: Any = json.loads(line)
    except ValueError:
        return None
    if not isinstance(data, dict):
        return None
    kind = data.get("event")
    if kind not in _EVENTS:
        return None
    if kind == "state":
        state = data.get("state")
        return Event(kind, state=state) if state in STATES else None
    if kind == "login_url":
        url = data.get("url")
        return Event(kind, url=url) if isinstance(url, str) and url.startswith("https://") else None
    if kind == "error":
        code = data.get("code")
        return Event(kind, code=code if isinstance(code, str) else "")
    if kind == "running":
        ips = data.get("ips")
        name = data.get("name")
        expires = data.get("expires")
        return Event(
            kind,
            ips=tuple(ip for ip in ips if isinstance(ip, str)) if isinstance(ips, list) else (),
            name=name if isinstance(name, str) else "",
            expires=expires if isinstance(expires, int) and not isinstance(expires, bool) else 0,
        )
    return Event(kind)
