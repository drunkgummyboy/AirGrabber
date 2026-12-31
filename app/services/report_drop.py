"""Send a problem report to AirGrabber's developer (the owner's choice, 2026-12-01: "Automatic
upload to me", "Locked drop, no accounts").

Sending (Settings › Updates & backup, "Send to the developer…"): the same report as "Make a report
file" (app/services/problem_report.py: the logs and about.txt) with the Windows user name taken out
of every path (`scrub`: C:\\Users\\<name>\\ → C:\\Users\\…\\), and the user's own optional words
about the problem (`note`, at most NOTE_MAX characters, scrubbed the same way) as note.txt, how well the
engine ran as health.json (app/health.py: numbers and fixed names only) and, from an app that sends
it, its own numbers as app-health.json, sealed to the developer's PUBLIC key
(`seal`: an ephemeral X25519 key per report, HKDF-SHA256, ChaCha20-Poly1305; only the private key
opens it), and uploaded as an attachment to a fixed ntfy.sh topic (TOPIC). The key and the topic
are public by design: what lies on the topic is unreadable without the private key. Needs
`cryptography` (optional in requirements.txt): without it the button says so.

Receiving (the developer's PC only: <data>/report-key.private exists, made by `python -m
tools.report_key`): `run`, a background loop (app/services/background.py), asks the topic for
what came after the last one it saw (`since`, kept in <data>/report-drop.json across restarts)
every POLL_S, downloads each new attachment from ntfy.sh itself (never another address), opens it
with the private key and keeps it as <data>/reports/<time>.zip; listeners hear how many came
(the window's notice, services.notices' `report_received`). What doesn't open is ignored: anything
anyone puts on the public topic is harmless.

The private key is a secret: never logged, never in a backup (a backup holds the database's
lists and settings, not the data folder's files), never in the repository or tests (they make
throwaway keys). Logs give "Report sent" / "Report received" and counts: never the topic, an id,
an address or what a report holds.
"""

from __future__ import annotations

import asyncio
import base64
import contextlib
import functools
import io
import json
import logging
import os
import re
import secrets
import zipfile
from collections.abc import Awaitable, Callable, Mapping
from datetime import datetime
from importlib.util import find_spec
from pathlib import Path
from typing import TYPE_CHECKING, Any

import httpx

from app import update_channel
from app.i18n import N_, t
from app.health import RECORD
from app.services import problem_report
from app.services.problem_report import ABOUT_FILE, LOG_FILES, Extras, about_text

if TYPE_CHECKING:
    from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey

log = logging.getLogger(__name__)

NTFY = "https://ntfy.sh"
TOPIC = "ag-eKHf5eRdbNN5roBohJAQ4Bj9"  # fixed and random; public by design (module notes)
# The developer's public key (base64 of its 32 raw bytes), from `python -m tools.report_key`.
# Empty until it is put here: sending then says it isn't set up yet. (Made 2026-12-02 on the owner's PC.)
PUBLIC_KEY = "mJ42VupnkW0Ox1eJkFkCo1zXnsPE/QD6O27U7+HL8SE="
KEY_FILE = "report-key.private"  # in the data folder, on the developer's PC only
STATE_FILE = "report-drop.json"  # the last message seen (`since`)
REPORTS_FOLDER = "reports"
NOTE_FILE = "note.txt"  # in the zip: what the sender wrote about the problem (optional)
NOTE_MAX = 2000  # characters
HEALTH_FILE = "health.json"  # in the zip: the engine's own numbers (app/health.py)
APP_HEALTH_FILE = "app-health.json"  # in the zip: the sending app's numbers, cleaned (health.app_health)
MAGIC = b"AGR1"  # a sealed report's first bytes (its version)
INFO = b"AirGrabber report drop v1"
MAX_BYTES = 14 * 1024 * 1024  # under ntfy.sh's attachment limit (15 MB)
POLL_S = 300.0  # the developer's PC asks the topic this often
TIMEOUT = httpx.Timeout(30.0, connect=10.0)

NO_CRYPTO_TEXT = N_(
    "Sending needs the cryptography package, which isn't installed. Make a report file instead "
    "and send it yourself."
)
NOT_SET_UP_TEXT = N_("Sending to the developer isn't set up in this version yet. Make a report file instead.")
TOO_BIG_TEXT = N_("The report is too big to send. Make a report file instead and send it yourself.")
SEND_FAILED_TEXT = N_("The report couldn't be sent. Check your internet connection, then try again.")

_USER_PATH = re.compile(r"(?i)([a-z]:[\\/]+users[\\/]+)([^\\/:*?\"<>|\r\n]+)")


class ReportDropError(Exception):
    """Sending failed; its text is translated and plain (no address, no path)."""


# -- the report -------------------------------------------------------------------------------------


def scrub(text: str, user: str | None = None) -> str:
    """`text` without the Windows user name: every C:\\Users\\<name> (any drive, either slash)
    becomes C:\\Users\\…, and `user` (this PC's) anywhere else in a path too."""
    text = _USER_PATH.sub(lambda match: match.group(1) + "…", text)
    if user and len(user) > 1:
        text = re.sub(rf"(?i)(?<=[\\/]){re.escape(user)}(?=[\\/])", "…", text)
    return text


def build(
    logs: Path,
    *,
    version: str,
    now: datetime,
    user: str | None = None,
    note: str = "",
    health: Mapping[str, Any] | None = None,
    from_app: Mapping[str, Any] | None = None,
    extras: Extras | None = None,
) -> bytes:
    """The report as a zip in memory: about.txt, the sender's `note` (note.txt, when there is
    one: trimmed, cut at NOTE_MAX characters), the `health` numbers and the app's (`from_app`),
    and the logs there are, each scrubbed, with the player's and the desktop app's own (`extras`, problem_report.py:
    its play facts go in about.txt). Blocking."""
    more = problem_report.collect_extras(logs) if extras is None else extras
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        archive.writestr(
            ABOUT_FILE, about_text(version, now, facts=more.facts, channel=update_channel.read(logs.parent))
        )
        words = note.strip()[:NOTE_MAX].strip()
        if words:
            archive.writestr(NOTE_FILE, scrub(words, user))
        for file, numbers in ((HEALTH_FILE, health), (APP_HEALTH_FILE, from_app)):
            if numbers is not None:
                archive.writestr(file, scrub(json.dumps(numbers, indent=1), user))
        for name in LOG_FILES:
            source = logs / name
            if source.is_file():
                text = source.read_text(encoding="utf-8", errors="replace")
                archive.writestr(name, scrub(text, user))
        for name, text in more.files:
            archive.writestr(name, scrub(text, user))
    return buffer.getvalue()


def windows_user() -> str | None:
    return os.environ.get("USERNAME") or Path.home().name or None


# -- sealing ----------------------------------------------------------------------------------------


def available() -> bool:
    """`cryptography` is installed (it is optional)."""
    return find_spec("cryptography") is not None


def _key(shared: bytes, ephemeral: bytes, recipient: bytes) -> bytes:
    from cryptography.hazmat.primitives import hashes
    from cryptography.hazmat.primitives.kdf.hkdf import HKDF

    return HKDF(algorithm=hashes.SHA256(), length=32, salt=ephemeral + recipient, info=INFO).derive(
        shared
    )


def seal(plain: bytes, public_key: bytes) -> bytes:
    """`plain` sealed to `public_key` (32 raw X25519 bytes): MAGIC, the ephemeral public key, a
    nonce, then ChaCha20-Poly1305's ciphertext. Only the matching private key opens it."""
    from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey, X25519PublicKey
    from cryptography.hazmat.primitives.ciphers.aead import ChaCha20Poly1305
    from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat

    ephemeral = X25519PrivateKey.generate()
    ephemeral_public = ephemeral.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw)
    shared = ephemeral.exchange(X25519PublicKey.from_public_bytes(public_key))
    key = _key(shared, ephemeral_public, public_key)
    nonce = secrets.token_bytes(12)
    header = MAGIC + ephemeral_public
    return header + nonce + ChaCha20Poly1305(key).encrypt(nonce, plain, header)


def open_sealed(blob: bytes, private_key: X25519PrivateKey) -> bytes | None:
    """What `seal` sealed, with the private key; None when it isn't one or doesn't open."""
    from cryptography.exceptions import InvalidTag
    from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PublicKey
    from cryptography.hazmat.primitives.ciphers.aead import ChaCha20Poly1305
    from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat

    if len(blob) < 4 + 32 + 12 + 16 or not blob.startswith(MAGIC):
        return None
    ephemeral_public = blob[4:36]
    nonce, body = blob[36:48], blob[48:]
    recipient = private_key.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw)
    try:
        shared = private_key.exchange(X25519PublicKey.from_public_bytes(ephemeral_public))
        key = _key(shared, ephemeral_public, recipient)
        return ChaCha20Poly1305(key).decrypt(nonce, body, MAGIC + ephemeral_public)
    except (InvalidTag, ValueError):
        return None


def load_private_key(path: Path) -> X25519PrivateKey | None:
    """The private key in `path` (base64 of its 32 raw bytes); None when unreadable."""
    from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey

    try:
        raw = base64.b64decode(path.read_text(encoding="ascii").strip(), validate=True)
        return X25519PrivateKey.from_private_bytes(raw)
    except (OSError, ValueError):
        return None


# -- sending and receiving --------------------------------------------------------------------------


class ReportDrop:
    """Sending a report to the developer, and on the developer's PC receiving them (module
    notes). Everything it reaches is passed in, so tests use MockTransport and throwaway keys."""

    def __init__(
        self,
        http: httpx.AsyncClient,
        logs: Path,
        data: Path,
        version: str,
        *,
        public_key: str = PUBLIC_KEY,
        topic: str = TOPIC,
        base: str = NTFY,
        now: Callable[[], datetime] = datetime.now,
        user: Callable[[], str | None] = windows_user,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
        crypto: Callable[[], bool] = available,
        health: Callable[[], Mapping[str, Any]] = RECORD.as_dict,
    ) -> None:
        self._health = health
        self._http = http
        self._logs = logs
        self._data = data
        self._version = version
        self._public_key = public_key
        self._topic = topic
        self._base = base.rstrip("/")
        self._now = now
        self._user = user
        self._sleep = sleep
        self._crypto = crypto
        self._listeners: list[Callable[[int, Path], object]] = []

    # -- sending --

    def cannot_send(self) -> str | None:
        """Why sending can't work here (translated), or None."""
        if not self._crypto():
            return t(NO_CRYPTO_TEXT)
        if not self._public_key:
            return t(NOT_SET_UP_TEXT)
        return None

    async def send(self, note: str = "", *, from_app: Mapping[str, Any] | None = None) -> None:
        """Build, scrub, seal and upload the report, with the sender's optional `note` and the
        sending app's numbers (`from_app`). Raises ReportDropError (plain words). The note is never
        logged."""
        reason = self.cannot_send()
        if reason is not None:
            raise ReportDropError(reason)
        now = self._now()
        user = self._user()
        try:
            health: Mapping[str, Any] | None = self._health()
        except Exception as exc:  # the report goes without it
            log.warning("Report: the health numbers couldn't be read (%s)", type(exc).__name__)
            health = None
        plain = await asyncio.to_thread(
            functools.partial(
                build,
                self._logs,
                version=self._version,
                now=now,
                user=user,
                note=note,
                health=health,
                from_app=from_app,
            )
        )
        public = base64.b64decode(self._public_key)
        sealed = await asyncio.to_thread(seal, plain, public)
        if len(sealed) > MAX_BYTES:
            log.info("Report not sent: too big (%d KB)", len(sealed) // 1024)
            raise ReportDropError(t(TOO_BIG_TEXT))
        try:
            response = await self._http.put(
                f"{self._base}/{self._topic}",
                content=sealed,
                headers={"Filename": f"report-{now:%Y%m%d-%H%M%S}.bin"},
                timeout=TIMEOUT,
            )
        except httpx.HTTPError as exc:  # the type only: its text holds the address
            log.warning("Report not sent (%s)", type(exc).__name__)
            raise ReportDropError(t(SEND_FAILED_TEXT)) from None
        if response.status_code >= 300:
            log.warning("Report not sent (HTTP %d)", response.status_code)
            raise ReportDropError(t(SEND_FAILED_TEXT))
        log.info("Report sent (%d KB)", len(sealed) // 1024)

    # -- receiving (the developer's PC) --

    @property
    def receiving(self) -> bool:
        """This is the developer's PC: its private key is in the data folder."""
        return (self._data / KEY_FILE).is_file()

    @property
    def reports_folder(self) -> Path:
        return self._data / REPORTS_FOLDER

    def when_received(self, listener: Callable[[int, Path], object]) -> None:
        """`listener(count, folder)` after a poll that kept `count` new reports."""
        self._listeners.append(listener)

    async def run(self) -> None:
        """After the start: on the developer's PC (and with `cryptography`) poll every POLL_S;
        elsewhere nothing. Never raises."""
        if not self.receiving or not self._crypto():
            return
        while True:
            try:
                with RECORD.loop_run("report-drop"):
                    await self.poll_once()
            except Exception as exc:  # the type only: a message could hold an address
                log.warning("Report drop: a poll failed (%s)", type(exc).__name__)
            await self._sleep(POLL_S)

    async def poll_once(self) -> int:
        """Fetch what came since the last poll, keep what opens: how many were kept."""
        key = await asyncio.to_thread(load_private_key, self._data / KEY_FILE)
        if key is None:
            log.warning("Report drop: the private key couldn't be read")
            return 0
        since = await asyncio.to_thread(self._since)
        try:
            response = await self._http.get(
                f"{self._base}/{self._topic}/json",
                params={"poll": "1", "since": since or "all"},
                timeout=TIMEOUT,
            )
        except httpx.HTTPError as exc:
            log.info("Report drop: the topic didn't answer (%s)", type(exc).__name__)
            return 0
        if response.status_code != 200:
            log.info("Report drop: the topic said HTTP %d", response.status_code)
            return 0
        kept, last = 0, since
        for line in response.text.splitlines():
            message = _message(line)
            if message is None:
                continue
            last = message.get("id") or last
            if await self._keep(message, key):
                kept += 1
        if last != since and isinstance(last, str):
            await asyncio.to_thread(self._remember, last)
        if kept:
            log.info("Report received (%d)", kept)
            for listener in list(self._listeners):
                with contextlib.suppress(Exception):
                    listener(kept, self.reports_folder)
        return kept

    async def _keep(self, message: dict[str, Any], key: X25519PrivateKey) -> bool:
        attachment = message.get("attachment")
        if message.get("event") != "message" or not isinstance(attachment, dict):
            return False
        url = attachment.get("url")
        size = attachment.get("size")
        # Only ntfy.sh's own files: an attachment line may name any address.
        if not isinstance(url, str) or not url.startswith(f"{self._base}/file/"):
            return False
        if isinstance(size, int) and size > MAX_BYTES:
            return False
        try:
            response = await self._http.get(url, timeout=TIMEOUT)
        except httpx.HTTPError:
            return False
        if response.status_code != 200 or len(response.content) > MAX_BYTES:
            return False
        plain = await asyncio.to_thread(open_sealed, response.content, key)
        if plain is None:
            return False  # not a report for this key: ignored
        when = message.get("time")
        stamp = datetime.fromtimestamp(when) if isinstance(when, int) else self._now()
        await asyncio.to_thread(self._save, plain, stamp)
        return True

    def _save(self, plain: bytes, when: datetime) -> None:
        folder = self.reports_folder
        folder.mkdir(parents=True, exist_ok=True)
        target = folder / f"{when:%Y-%m-%d %H-%M-%S}.zip"
        index = 1
        while target.exists():
            index += 1
            target = folder / f"{when:%Y-%m-%d %H-%M-%S} ({index}).zip"
        target.write_bytes(plain)

    def _since(self) -> str | None:
        try:
            stored = json.loads((self._data / STATE_FILE).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        since = stored.get("since") if isinstance(stored, dict) else None
        return since if isinstance(since, str) and since else None

    def _remember(self, since: str) -> None:
        path = self._data / STATE_FILE
        part = path.with_name(path.name + ".part")
        part.write_text(json.dumps({"since": since}), encoding="utf-8")
        os.replace(part, path)


def _message(line: str) -> dict[str, Any] | None:
    try:
        found = json.loads(line)
    except ValueError:
        return None
    return found if isinstance(found, dict) else None
