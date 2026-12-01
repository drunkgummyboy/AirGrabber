"""Whether a standalone player runs from an install folder, so an update waits instead of swapping its files.

The host holds a named Windows mutex while it runs (`hold`, from `__main__.main`): `Local\\AirGrabberPlayer-<16 hex>`,
the hex a SHA-256 of the install folder (case folded), so two installs never share one. `is_running` (stdlib only, for
the updater) opens it without taking it. Off Windows nothing is held and nothing runs. Windows frees the mutex when
the process ends, however it ends. Nothing here is logged.
"""

from __future__ import annotations

import hashlib
import ntpath
import sys
from pathlib import Path


PREFIX = "Local\\AirGrabberPlayer-"
_SYNCHRONIZE = 0x00100000
APP_ROOT = Path(__file__).resolve().parents[2]  # the install folder (holding app/); no import of the host


def mutex_name(root: Path = APP_ROOT) -> str:
    """The mutex's name for the install folder `root` (the folder holding app/)."""
    folder = ntpath.normcase(ntpath.abspath(str(root)))
    return PREFIX + hashlib.sha256(folder.encode("utf-8")).hexdigest()[:16]


def hold(root: Path = APP_ROOT) -> int | None:
    """Take the mutex for this process's life; its handle, or None (off Windows, or it couldn't be made)."""
    if sys.platform != "win32":
        return None
    import ctypes

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CreateMutexW.restype = ctypes.c_void_p
    handle = kernel32.CreateMutexW(None, False, mutex_name(root))
    return int(handle) if handle else None


def is_running(root: Path = APP_ROOT) -> bool:
    """Whether a player host from `root` runs now (any user session's own Local namespace: this user's)."""
    if sys.platform != "win32":
        return False
    import ctypes

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.OpenMutexW.restype = ctypes.c_void_p
    handle = kernel32.OpenMutexW(_SYNCHRONIZE, False, mutex_name(root))
    if not handle:
        return False
    kernel32.CloseHandle(ctypes.c_void_p(handle))
    return True


def release(handle: int | None) -> None:
    """Let go of `hold`'s mutex (tests; a process that ends lets go by itself)."""
    if handle is None or sys.platform != "win32":
        return
    import ctypes

    ctypes.WinDLL("kernel32").CloseHandle(ctypes.c_void_p(handle))
