"""AirGrabber's own identity in Windows: its AppUserModelID.

Without one, Windows files AirGrabber under python(w).exe: notifications are titled "Python" and
its taskbar button groups with any other Python program. main.py gives the process the ID before
any window or the tray icon exists (`set_process_app_id`); every shortcut AirGrabber makes carries
the same ID (install.ps1, app/services/startup.py, app/services/app_identity.py), because Windows
takes a notification's name and icon from the Start-menu shortcut that has it.

The owner's test copy (2026-12-13): an install with `nightwatch.edition` beside main.py runs next
to the real AirGrabber and must never be noticed by it. It has its own names (`Names`: data folder,
registry key, mutex and events, desktop pipe, AppUserModelIDs, ports) and writes none of the
entries the two would share (`refuse_shared_write`). No release holds the marker.

Stdlib only: main.py uses this before the package check. Elsewhere than Windows the Windows calls
are no-ops.
"""

from __future__ import annotations

import ctypes
import logging
import sys
from dataclasses import dataclass
from pathlib import Path

log = logging.getLogger(__name__)

EDITION_FILE = "nightwatch.edition"  # beside main.py


def is_test_copy(install: Path) -> bool:
    return (install / EDITION_FILE).is_file()


@dataclass(frozen=True, slots=True)
class Names:
    """What one edition calls what two installs on one PC must not share."""

    folder: str  # under %LOCALAPPDATA%, the registry key under HKCU\\Software, the mutex, the pipe
    app_id: str
    player_app_id: str
    phone_ports: tuple[int, ...]  # tried in this order (0: a free one Windows picks)
    play_ports: tuple[int, ...]
    finder_ports: tuple[int, ...]  # UDP, each one that can be bound (app/services/phone/service.py)
    # The scheme of the link that opens the TV app (app/services/tv_link): `<scheme>://open`. Each edition's own TV app
    # answers its own only, so a TV with both never opens the wrong one.
    tv_scheme: str


def names(test_copy: bool) -> Names:
    if test_copy:
        return Names(
            "AirGrabber Nightwatch",
            "drunkgummyboy.AirGrabber.Nightwatch",
            "drunkgummyboy.AirGrabber.Nightwatch.Player",
            (58770, 47770, 0),
            (58772, 47772, 0),
            (58771, 47771),
            "airgrabber-tv-nightwatch",
        )
    return Names(
        "AirGrabber",
        "drunkgummyboy.AirGrabber",
        "drunkgummyboy.AirGrabber.Player",
        (58760, 47760, 0),
        (58762, 47762, 0),
        (58761, 47761),
        "airgrabber-tv",
    )


TEST_COPY = is_test_copy(Path(__file__).resolve().parents[1])
NAMES = names(TEST_COPY)


class SharedWriteRefused(OSError):
    """The test copy was about to change something the real AirGrabber shares with it."""


def refuse_shared_write() -> None:
    """Call before writing anything shared (a registry entry under Software\\Classes, a Start-menu
    or Startup shortcut, qBittorrent's settings): raises in the test copy."""
    if TEST_COPY:
        raise SharedWriteRefused("the test copy leaves this to the real AirGrabber")


# One ID for every copy (installed and development copies share one data folder). Keep in step
# with install.ps1's $AppId.
APP_USER_MODEL_ID = NAMES.app_id  # "drunkgummyboy.AirGrabber"

# The video player's process (app/media_player.py): a taskbar button of its own, with the
# player's icon (app/assets/player.ico, Beam's logo), so it isn't taken for AirGrabber (owner, 2026-11-15).
PLAYER_APP_USER_MODEL_ID = NAMES.player_app_id  # "drunkgummyboy.AirGrabber.Player"

# The player's own name (owner, 2026-12-01): its title bar and its own screens. A name, so the same in every
# language. Seen from outside the player (owner, 2026-12-02: Explorer's "Open with", the file type's description, the
# Start menu, the installed apps, its message boxes) it is the full name.
PLAYER_NAME = "Beam"
PLAYER_FULL_NAME = "Beam Player"


def set_process_app_id(app_id: str = APP_USER_MODEL_ID) -> bool:
    """Give this process `app_id`. Call it before the first window or tray icon exists.

    False (logged) when Windows refuses; always False outside Windows.
    """
    if sys.platform != "win32":
        return False
    try:
        from ctypes import wintypes

        shell32 = ctypes.WinDLL("shell32")
        setter = shell32.SetCurrentProcessExplicitAppUserModelID
        setter.argtypes = (wintypes.LPCWSTR,)
        setter.restype = ctypes.c_long  # HRESULT
        result = int(setter(app_id))
    except (OSError, AttributeError) as exc:
        log.warning("Could not set the AppUserModelID: %r", exc)
        return False
    if result < 0:
        log.warning("Could not set the AppUserModelID (HRESULT 0x%08X)", result & 0xFFFFFFFF)
        return False
    return True
