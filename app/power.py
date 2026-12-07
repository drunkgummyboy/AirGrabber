"""Lighter on battery (the owner, 2026-12-07): on a laptop whose charger is out, heavy background
work waits until it is back, and the light checks run at half the pace.

- Waits (`wait_for_mains`): phone-sized copies not yet started (one already being made finishes),
  the folder library's timed rescans, the video tools' and the desktop app's background fetches.
  What the user asks for by hand ("Check now", a subtitle, a rename) runs as always.
- Half the pace (`pace`): the calendar's sync, the automatic downloads, Plex's check, the downloads'
  progress while its page is hidden, and MediaForge's look at the download folders.
- Unchanged: the magnet guard (it protects), whatever a screen is showing, the phone connection.

Only Windows is asked (GetSystemPowerStatus, `_read_status`: the seam tests fake; tests never read
this PC's power). Off Windows and in the Docker image it is always "on mains". Stdlib only.
"""

from __future__ import annotations

import asyncio
import ctypes
import logging
import sys
from collections.abc import Awaitable, Callable

from app.config import in_image

log = logging.getLogger(__name__)

SLOWER = 2.0  # a light check's wait on battery, times this
MAINS_LOOK_S = 60.0  # how often waiting work looks whether the charger is back
_NO_BATTERY = 128  # SYSTEM_POWER_STATUS.BatteryFlag: this PC has none
_UNPLUGGED = 0  # ACLineStatus (1: plugged in, 255: unknown)


class _PowerStatus(ctypes.Structure):
    _fields_ = [
        ("ACLineStatus", ctypes.c_ubyte),
        ("BatteryFlag", ctypes.c_ubyte),
        ("BatteryLifePercent", ctypes.c_ubyte),
        ("SystemStatusFlag", ctypes.c_ubyte),
        ("BatteryLifeTime", ctypes.c_uint32),
        ("BatteryFullLifeTime", ctypes.c_uint32),
    ]


def _read_status() -> tuple[int, int] | None:
    """(ACLineStatus, BatteryFlag) as Windows says; None when it doesn't."""
    if sys.platform != "win32":
        return None
    status = _PowerStatus()
    kernel32 = ctypes.windll.kernel32  # type: ignore[attr-defined,unused-ignore]
    if not kernel32.GetSystemPowerStatus(ctypes.byref(status)):
        return None
    return int(status.ACLineStatus), int(status.BatteryFlag)


def on_battery() -> bool:
    """This PC runs on its battery now. False whenever that can't be told."""
    if sys.platform != "win32" or in_image():
        return False
    try:
        status = _read_status()
    except (OSError, AttributeError, ValueError):
        return False
    if status is None:
        return False
    line, battery = status
    return line == _UNPLUGGED and not battery & _NO_BATTERY


def pace(seconds: float) -> float:
    """A light check's wait: `seconds`, or SLOWER times that on battery."""
    return seconds * SLOWER if on_battery() else seconds


async def wait_for_mains(sleep: Callable[[float], Awaitable[object]] = asyncio.sleep) -> None:
    """Return once the PC is on mains (at once when it already is), looking every MAINS_LOOK_S."""
    if not on_battery():
        return
    log.info("On battery: heavy background work waits for the charger")
    while on_battery():
        await sleep(MAINS_LOOK_S)
    log.info("On mains again")
