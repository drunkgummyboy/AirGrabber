"""Typed invite codes, for a device that can't scan a QR code (docs/docker/2026-11-22-server-design.md, 6).

A library manager's device asks for one (`POST /v1/devices/invite`, manage.py): 8 characters of
Crockford's base32 (no I, L, O or U: nothing to mistake), 40 bits from `secrets`, shown as
`XXXX-XXXX`. It works once, for 5 minutes, and MAX_WRONG wrong tries cancel it; a new one cancels
the one before. The code itself never travels: the device that typed it (case, the dash and
spaces around it don't matter) sends `POST /v1/pair` `{"invite_proof": …}`, `device_proof`:
HMAC-SHA256 keyed with the code (its 8 characters, upper case) over "device:" and the certificate
fingerprint *it sees* (lowercase hex, as the QR code carries it). The server checks it against its
own fingerprint, so a stranger in between (another certificate) who passes it on is refused, and
learns no code to pair with itself. The answer carries `fingerprint_proof`, `server_proof` (the
same over "server:"), which the device checks: the server knew the code. `fingerprint_short` is
what both screens show to compare as well: a stranger who caught a proof could only try to work
the code out from it while the invite lives (5 minutes), and the screens would still differ.

The first device on a fresh server in the Docker image gets a `lasting` one, written to
`pairing-code.txt` in the data folder (service.py): good until it is used or the server starts
again. Its wrong tries cancel it too, and the service then writes a new one.

A first code from the setup (`AIRGRABBER_FIRST_CODE`, the Docker image only; docs/companion/2026-12-31-one-windows-app-contract.md
§5, §6): 16 to 64 characters of the same alphabet (80 bits and more), spaces, dashes and case ignored. It is the first
device's lasting invite, but wrong tries never cancel it (80 bits can't be guessed, and a stranger's five tries must not
kill the person's one code). `finder_hint` is what the finder adds to its `AGC? *` answer while it is armed.

Never log a code.
"""

from __future__ import annotations

import hashlib
import hmac
import secrets
from collections.abc import Callable
from datetime import UTC, datetime, timedelta

ALPHABET = "0123456789ABCDEFGHJKMNPQRSTVWXYZ"  # Crockford's base32: no I, L, O, U
LENGTH = 8  # 40 bits
LIFETIME = timedelta(minutes=5)
MAX_WRONG = 5  # wrong tries before the invite is cancelled
FIRST_MIN = 16  # characters of a first code: 16 x 5 bits = 80 bits
FIRST_MAX = 64


def _now() -> datetime:
    return datetime.now(UTC)


def normalised(typed: str) -> str:
    """The code as it is compared: spaces around it and the dash gone, upper case."""
    return typed.strip().replace("-", "").upper()


def first_code(text: object) -> str | None:
    """A first code as it is compared (every space and dash gone, upper case), or None when `text` isn't one: not text, too
    short for 80 bits, too long, or a character outside the alphabet. Never logged either way."""
    if not isinstance(text, str):
        return None
    code = "".join(text.split()).replace("-", "").upper()
    if not FIRST_MIN <= len(code) <= FIRST_MAX or any(char not in ALPHABET for char in code):
        return None
    return code


def shown(code: str) -> str:
    """`XXXX-XXXX`."""
    return f"{code[:4]}-{code[4:]}"


def fingerprint_short(fingerprint: str) -> str:
    """What both screens show to compare: the SHA-256 fingerprint's first 16 hex characters,
    upper case, in groups of 4 (`3F2A 91BC 0D4E 77A1`)."""
    head = fingerprint.replace(":", "").upper()[:16]
    return " ".join(head[start : start + 4] for start in range(0, len(head), 4))


def _proof(code: str, side: bytes, fingerprint: str) -> str:
    key = normalised(code).encode()
    return hmac.new(key, side + fingerprint.lower().encode(), hashlib.sha256).hexdigest()


def device_proof(code: str, fingerprint: str) -> str:
    """What the device sends: HMAC-SHA256 (hex) keyed with the code (normalised) over
    "device:" + the fingerprint it sees."""
    return _proof(code, b"device:", fingerprint)


def finder_hint(code: str, fingerprint: str) -> str:
    """What the finder adds to its `AGC? *` answer while a first code is armed: the same HMAC over "finder:" + the
    certificate fingerprint. The device reads the certificate it sees and compares: only the server that was given the code,
    with that very certificate, matches; a keyed hash of public data tells a sniffer nothing."""
    return _proof(code, b"finder:", fingerprint)


def server_proof(code: str, fingerprint: str) -> str:
    """What the server answers: the same over "server:" + its own fingerprint (never what the
    device sent, so it can't just be echoed back)."""
    return _proof(code, b"server:", fingerprint)


class InviteCode:
    """The one invite alive at a time."""

    def __init__(self, clock: Callable[[], datetime] = _now) -> None:
        self._clock = clock
        self._code: str | None = None  # normalised; None: no invite works now
        self._expires: datetime | None = None  # None with a code: until used (`lasting`)
        self._wrong = 0
        self._first = False  # the code is the setup's first code: wrong tries never cancel it
        self.person: int | None = None  # who the invite alive (or just taken) was made for

    @property
    def alive(self) -> bool:
        """An invite works now."""
        if self._code is None:
            return False
        if self._expires is not None and self._clock() >= self._expires:
            self.cancel()
            return False
        return True

    @property
    def lasting(self) -> bool:
        """The invite alive is the first device's (no time limit)."""
        return self.alive and self._expires is None

    @property
    def first_code(self) -> str | None:
        """The setup's first code while it is armed and nothing has used it up (or replaced it)."""
        return self._code if self._first and self.alive else None

    def arm_first(self, code: str) -> None:
        """The setup's first code (`first_code`'s result) as the lasting invite: no device has paired."""
        self.person = None
        self._code = code
        self._expires = None
        self._wrong = 0
        self._first = True

    def new(self, *, lasting: bool = False, person: int | None = None) -> str:
        """A new invite, as shown (`XXXX-XXXX`); it cancels the one before. `lasting`: good
        until used or replaced, not LIFETIME."""
        self.person = person
        self._code = "".join(secrets.choice(ALPHABET) for _ in range(LENGTH))
        self._expires = None if lasting else self._clock() + LIFETIME
        self._wrong = 0
        self._first = False
        return shown(self._code)

    def take_proof(self, proof: str, fingerprint: str) -> str | None:
        """The code (normalised) when `proof` is the invite's `device_proof` over this server's
        `fingerprint`, which is then used up; None otherwise (a wrong one counts a try, as
        `take`'s)."""
        if not self.alive:
            return None
        assert self._code is not None
        expected = device_proof(self._code, fingerprint)
        if hmac.compare_digest(expected.encode(), proof.strip().lower().encode("utf-8", "replace")):
            code = self._code
            self.cancel()
            return code
        self._wrong += 1
        if self._wrong >= MAX_WRONG and not self._first:
            self.cancel()
        return None

    def cancel(self) -> None:
        self._code = self._expires = None
        self._wrong = 0
        self._first = False

    def take(self, typed: str) -> str | None:
        """The code (normalised) when `typed` is the invite alive, which is then used up; None
        otherwise. A wrong one counts a try: MAX_WRONG of them cancel the invite."""
        if not self.alive:
            return None
        assert self._code is not None
        wanted = normalised(typed)
        if hmac.compare_digest(self._code.encode(), wanted.encode("utf-8", "replace")):
            code = self._code
            self.cancel()
            return code
        self._wrong += 1
        if self._wrong >= MAX_WRONG and not self._first:
            self.cancel()
        return None
