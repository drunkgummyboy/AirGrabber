"""Explorer's MediaForge menu → the desktop app (docs/player/2026-11-30-explorer-handover-contract.md).

`python -m app.player_host --forge [--confirm] [--preset P] FILE…` hands the files to the desktop app over its named
pipe (`\\\\.\\pipe\\AirGrabber.Desktop.<user>`): one JSON line out, one back (`{"ok": true}` once it is queued). No
pipe: the desktop app's exe (HKCU\\Software\\AirGrabber `DesktopApp`, a full .exe path) is started with `--background`
and the pipe tried every RETRY_S for WAIT_S. What went wrong is a Windows message box (`tell`) in the user's language.
It holds no token and reaches no server.

Stdlib only and blocking: a short process of its own (the player program's rule allows it). Every seam (`connect`,
`find_exe`, `start`, `sleep`, `clock`, `tell`) is a parameter; tests pass fakes. Logs: counts and outcomes, never a
path, a file name or a preset.
"""

from __future__ import annotations

import json
import logging
import os
import subprocess
import sys
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Protocol

from app import identity
from app.i18n import N_, t

log = logging.getLogger(__name__)

PIPE_PREFIX = f"\\\\.\\pipe\\{identity.NAMES.folder}.Desktop."
REGISTRY_KEY = rf"Software\{identity.NAMES.folder}"  # under HKEY_CURRENT_USER
DESKTOP_APP_VALUE = "DesktopApp"
BACKGROUND_FLAG = "--background"
MAX_PATHS = 200
MAX_LINE = 64 * 1024
RETRY_S = 0.25
WAIT_S = 30.0
_ERROR_PIPE_BUSY = 231
_NO_WINDOW: int = getattr(subprocess, "CREATE_NO_WINDOW", 0)

NO_DESKTOP_TEXT = N_("AirGrabber's app isn't installed, so the file wasn't added to MediaForge.")
NOT_OPENED_TEXT = N_("AirGrabber didn't open, so the file wasn't added to MediaForge.")
NOT_TAKEN_TEXT = N_("AirGrabber didn't take the file for MediaForge.")

EXIT_HANDED = 0
EXIT_NOT_HANDED = 6


class Pipe(Protocol):
    def write(self, data: bytes) -> object: ...

    def readline(self) -> bytes: ...

    def close(self) -> None: ...


class PipeAbsent(Exception):
    """Nobody listens on the pipe (yet)."""


@dataclass(frozen=True)
class ForgeRequest:
    paths: tuple[str, ...]
    confirm: bool
    preset: str | None

    def line(self) -> bytes:
        """The request's line (UTF-8, ending in a newline)."""
        body = {"v": 1, "type": "forge", "paths": list(self.paths), "confirm": self.confirm, "preset": self.preset}
        return (json.dumps(body, ensure_ascii=False) + "\n").encode("utf-8")


def pipe_name(user: str | None = None) -> str:
    """The desktop app's pipe for `user` (this Windows user by default)."""
    return PIPE_PREFIX + (user if user is not None else os.environ.get("USERNAME", "")).lower()


def open_pipe(name: str) -> Pipe:
    """The pipe as a file; PipeAbsent while no desktop app listens (or all its instances are busy)."""
    try:
        return open(name, "r+b", buffering=0)  # noqa: SIM115 - closed by `send`
    except FileNotFoundError:
        raise PipeAbsent from None
    except OSError as exc:
        if getattr(exc, "winerror", None) == _ERROR_PIPE_BUSY:
            raise PipeAbsent from None
        raise


def read_registry(key: str, name: str) -> str | None:
    """A string value under HKEY_CURRENT_USER; None when it isn't there (or off Windows)."""
    if sys.platform != "win32":
        return None
    import winreg

    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, key) as opened:
            value, kind = winreg.QueryValueEx(opened, name)
    except OSError:
        return None
    return value if kind == winreg.REG_SZ and isinstance(value, str) else None


def desktop_exe(
    read: Callable[[str, str], str | None] = read_registry, is_file: Callable[[str], bool] = os.path.isfile
) -> str | None:
    """The desktop app's exe (`DesktopApp`, a full path to an existing .exe), else None (no desktop app)."""
    value = (read(REGISTRY_KEY, DESKTOP_APP_VALUE) or "").strip()
    if not value.casefold().endswith(".exe") or not os.path.isabs(value) or not is_file(value):
        return None
    return value


def start_desktop(exe: str) -> None:
    """`AirGrabber.exe --background` (the tray, no window), left to run on its own."""
    subprocess.Popen(  # noqa: S603 - the exe the installer wrote
        [exe, BACKGROUND_FLAG],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        creationflags=_NO_WINDOW,
        close_fds=True,
    )


def send(request: ForgeRequest, pipe: Pipe) -> bool:
    """One request on an open pipe: True when the desktop app answered `{"ok": true}`."""
    try:
        pipe.write(request.line())
        answer = pipe.readline()
    except OSError:
        return False
    finally:
        try:
            pipe.close()
        except OSError:
            pass
    try:
        data = json.loads(answer.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        return False
    return isinstance(data, dict) and data.get("ok") is True


def hand_over(
    request: ForgeRequest,
    *,
    connect: Callable[[str], Pipe] = open_pipe,
    find_exe: Callable[[], str | None] = desktop_exe,
    start: Callable[[str], None] = start_desktop,
    sleep: Callable[[float], None] = time.sleep,
    clock: Callable[[], float] = time.monotonic,
    tell: Callable[[str], None] | None = None,
    name: str | None = None,
) -> int:
    """Hand `request` to the desktop app (starting it when it isn't running); EXIT_HANDED or EXIT_NOT_HANDED."""
    say = tell or _message_box
    pipe_at = name or pipe_name()
    if not request.paths or len(request.paths) > MAX_PATHS or len(request.line()) > MAX_LINE:
        log.info("Hand-over: %d file(s) can't go in one request", len(request.paths))
        say(t(NOT_TAKEN_TEXT))
        return EXIT_NOT_HANDED
    try:
        pipe = connect(pipe_at)
    except PipeAbsent:
        exe = find_exe()
        if exe is None:
            log.info("Hand-over: no desktop app")
            say(t(NO_DESKTOP_TEXT))
            return EXIT_NOT_HANDED
        try:
            start(exe)
        except OSError as exc:
            log.warning("Hand-over: the desktop app didn't start (%s)", type(exc).__name__)
            say(t(NOT_OPENED_TEXT))
            return EXIT_NOT_HANDED
        log.info("Hand-over: the desktop app was started")
        waited = _wait_for(pipe_at, connect, sleep, clock)
        if waited is None:
            log.info("Hand-over: the desktop app never answered")
            say(t(NOT_OPENED_TEXT))
            return EXIT_NOT_HANDED
        pipe = waited
    except OSError as exc:
        log.warning("Hand-over: the pipe failed (%s)", type(exc).__name__)
        say(t(NOT_OPENED_TEXT))
        return EXIT_NOT_HANDED
    if not send(request, pipe):
        log.info("Hand-over: the desktop app didn't take %d file(s)", len(request.paths))
        say(t(NOT_TAKEN_TEXT))
        return EXIT_NOT_HANDED
    log.info("Hand-over: %d file(s) handed to the desktop app (confirm: %s)", len(request.paths), request.confirm)
    return EXIT_HANDED


def _wait_for(
    name: str, connect: Callable[[str], Pipe], sleep: Callable[[float], None], clock: Callable[[], float]
) -> Pipe | None:
    until = clock() + WAIT_S
    while clock() < until:
        sleep(RETRY_S)
        try:
            return connect(name)
        except PipeAbsent:
            continue
        except OSError:
            return None
    return None


def request_from(files: Sequence[str], *, confirm: bool, preset: str | None) -> ForgeRequest:
    """The request for Explorer's files (made absolute; empty ones dropped)."""
    paths = tuple(os.path.abspath(one) for one in files if one.strip())
    return ForgeRequest(paths=paths, confirm=confirm, preset=preset or None)


def run_forge(files: Sequence[str], *, confirm: bool, preset: str | None) -> int:
    """main.py's `--forge … FILES` once the desktop app exists (stage 5): hand them over; EXIT_HANDED or
    EXIT_NOT_HANDED. Stdlib only, fine before logging and the package check; the message boxes use the language
    set (`app.i18n.set_language`) before the call."""
    return hand_over(request_from(files, confirm=confirm, preset=preset))


def _message_box(text: str) -> None:
    if sys.platform != "win32":
        return
    import ctypes

    try:
        ctypes.windll.user32.MessageBoxW(None, text, "AirGrabber", 0x40)
    except (AttributeError, OSError):
        pass
