"""The desktop app on this PC connects without pairing (docs/docker/2026-11-22-server-design.md, 6a).

The handover file: `%LOCALAPPDATA%\\AirGrabber\\this-pc.json`, always there whatever
AIRGRABBER_DATA_DIR says, so the desktop app knows where to look. It holds this PC's id, the
phone server's port, its certificate's SHA-256 fingerprint and a one-time local code (128 bits,
`secrets`), never a device token:

    {"v": 1, "id": "<pc id>", "port": 58760, "fp": "<fingerprint>", "code": "<local code>",
     "file_secret": "<file-mode secret>"}

`file_secret` (added 2026-12-01, the hub's rule for the standalone player's file mode): another 128-bit `secrets`
value, made once per run of the phone server (not one-time, not the code), which the player host sends in the
FILE_SECRET_HEADER to `POST /v1/play/file/subtitles` (play.py): loopback alone would admit other Windows users'
processes, and only this user's can read this file in their own %LOCALAPPDATA%. Never logged, like the code.

It is written (a `.part` file, then `os.replace`) each time the phone server starts, and again
with a new code after each use and after MAX_WRONG wrong tries; it is deleted when the server
stops. The desktop app pins the fingerprint, then sends the code to `POST /v1/pair` as
`local_code`; the service takes it only from a loopback peer (service.py's `_pair`).

Nothing is written off Windows, in the Docker image (no Windows user, no %LOCALAPPDATA%: 6's
typed code there) or under the Microsoft Store's Python (it writes AppData into a private copy
the desktop app can't see); one log line says it isn't, without the path.

`desktop_app_installed` is whether this install has the desktop app (install.ps1 writes
HKCU\\Software\\AirGrabber's `DesktopApp`): then the phone server listens on 127.0.0.1 while the
phone connection is off. The registry is read through `_read_value`, which tests/__init__.py
replaces (it finds nothing), and `_local_app_data` likewise (nowhere to write): tests pass a
folder and a registry of their own.

Never log the code, the file's path or the port.
"""

from __future__ import annotations

import asyncio
import hmac
import json
import logging
import os
import secrets
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any

from app import identity
from app.config import in_image, store_python

log = logging.getLogger(__name__)

FILE_NAME = "this-pc.json"
FORMAT_VERSION = 1
MAX_WRONG = 5  # wrong codes before the code is replaced
FOLDER_NAME = identity.NAMES.folder  # under %LOCALAPPDATA%
REGISTRY_KEY = rf"Software\{FOLDER_NAME}"  # under HKEY_CURRENT_USER
DESKTOP_APP_VALUE = "DesktopApp"  # a non-empty string: this install has the desktop app


def _local_app_data() -> Path | None:
    """%LOCALAPPDATA% (the same fallback as AppPaths.default's)."""
    return Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local")


def _read_value(key: str, name: str) -> str | None:
    """A string value under HKEY_CURRENT_USER; None when the key or value is missing."""
    import winreg

    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, key) as handle:
            value, _kind = winreg.QueryValueEx(handle, name)
    except OSError:
        return None
    return value if isinstance(value, str) else None


RegistryRead = Callable[[str, str], str | None]  # (key, value name) -> the string, or None


def desktop_app_installed(read: RegistryRead | None = None) -> bool:
    """This install has the desktop app: HKCU\\Software\\AirGrabber's `DesktopApp` is a
    non-empty string. False off Windows. Blocking (the registry): call it in a thread."""
    if sys.platform != "win32":
        return False
    reader = read if read is not None else _read_value  # looked up now: tests replace it
    try:
        value = reader(REGISTRY_KEY, DESKTOP_APP_VALUE)
    except OSError:
        return False
    return bool(value)


def _why_not_written() -> str | None:
    """Why no handover file is written here, in a few words for the log (None: it is)."""
    if sys.platform != "win32":
        return "not Windows"
    if in_image():
        return "the Docker image"
    if store_python():
        return "the Microsoft Store's Python"
    return None


def _write(target: Path, data: dict[str, Any]) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    part = target.with_name(target.name + ".part")
    part.write_text(json.dumps(data, separators=(",", ":")), encoding="utf-8")
    os.replace(part, target)


def _delete(target: Path) -> None:
    target.with_name(target.name + ".part").unlink(missing_ok=True)
    target.unlink(missing_ok=True)


class ThisPcHandover:
    """The handover file and its one-time code, for as long as the phone server runs."""

    def __init__(self, folder: Path | None = None) -> None:
        """`folder`: where the file goes (tests); None: %LOCALAPPDATA%\\AirGrabber."""
        self._folder = folder
        self._code: str | None = None  # the code in the file (None: none works now)
        self._wrong = 0
        self._details: tuple[str, int, str] | None = None  # (pc id, port, fingerprint) while up
        self._file_secret: str | None = None  # the file mode's secret for this run (None: none works)
        self._target: Path | None = None  # the file written, while up
        self._told = False  # the "isn't written" line, once
        self._lock = asyncio.Lock()  # one write or delete at a time

    def _where(self) -> Path | None:
        why = _why_not_written()
        if why is None and self._folder is None:
            base = _local_app_data()
            if base is None:
                why = "no local app data folder"
            else:
                return base / FOLDER_NAME / FILE_NAME
        if why is not None:
            if not self._told:
                self._told = True
                log.info("The handover file for the desktop app isn't written (%s)", why)
            return None
        assert self._folder is not None
        return self._folder / FILE_NAME

    async def publish(self, pc_id: str, port: int, fingerprint: str) -> None:
        """The phone server has started: write the file with a new code."""
        async with self._lock:
            self._target = self._where()
            self._details = (pc_id, port, fingerprint)
            self._file_secret = secrets.token_urlsafe(16) if self._target is not None else None
            await self._renew()

    async def take(self, code: str) -> bool:
        """Whether `code` is the file's code. A right one is used up and a wrong one counts a
        try (MAX_WRONG of them use it up too); either way a used-up code is replaced at once."""
        current = self._code
        if current is None:
            return False
        if hmac.compare_digest(current.encode(), code.encode()):
            self._code = None  # before any await: it works once
            async with self._lock:
                await self._renew()
            log.info("The desktop app on this PC used its local code")
            return True
        self._wrong += 1
        if self._wrong >= MAX_WRONG:
            self._code = None
            log.warning("The local code was tried wrong %d times: replaced", MAX_WRONG)
            async with self._lock:
                await self._renew()
        return False

    def file_secret_ok(self, secret: str) -> bool:
        """Whether `secret` is this run's file-mode secret (the player host's, from the file)."""
        current = self._file_secret
        return current is not None and hmac.compare_digest(current.encode(), secret.encode())

    async def remove(self) -> None:
        """The phone server stopped: no code works and the file goes (a missing one is fine)."""
        async with self._lock:
            self._code = None
            self._file_secret = None
            self._details = None
            target, self._target = self._target, None
            if target is None:
                return
            try:
                await asyncio.to_thread(_delete, target)
            except OSError as exc:
                log.warning("The handover file couldn't be deleted: %s", type(exc).__name__)

    async def _renew(self) -> None:
        """A new code, written to the file (with the lock held). Nothing while the server is
        down, or where no file is written (no code works there)."""
        self._wrong = 0
        if self._details is None or self._target is None:
            self._code = None
            return
        pc_id, port, fingerprint = self._details
        code = secrets.token_urlsafe(16)  # 128 bits
        data = {"v": FORMAT_VERSION, "id": pc_id, "port": port, "fp": fingerprint, "code": code}
        if self._file_secret is not None:
            data["file_secret"] = self._file_secret
        try:
            await asyncio.to_thread(_write, self._target, data)
        except OSError as exc:
            self._code = None  # nobody can read it: none works
            self._file_secret = None
            log.warning("The handover file couldn't be written: %s", type(exc).__name__)
            return
        self._code = code
