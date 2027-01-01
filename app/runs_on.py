"""Where AirGrabber runs: on this PC ("here") or on a NAS / another computer ("elsewhere")
(docs/companion/2026-12-31-one-windows-app-contract.md, design 2026-12-31-one-windows-app-design.md).

One value both sides read before anything else: `HKCU\\Software\\<identity.NAMES.folder>` `RunsOn`. **Only the
Windows desktop app writes it**; main.py and the server only read it, at every start. `elsewhere` (any case, trimmed)
is elsewhere; a missing value, `here` or any other word is here.

It counts only where the app can open (`desktop_install.opens_app`: the app is in the install, not the Store's Python,
not a development copy, not `.use-window`) and never in the Docker image: a stale value must never leave a PC with
nothing to start, nor start a second server beside the one elsewhere.

Standard library only (main.py uses it before the package check). Nothing here raises.
"""

from __future__ import annotations

import logging
import sys
from collections.abc import Callable
from pathlib import Path

from app import desktop_install
from app.config import in_image
from app.i18n import N_

log = logging.getLogger(__name__)

VALUE = "RunsOn"
ELSEWHERE = "elsewhere"
SORTED_ELSEWHERE_TEXT = N_("AirGrabber runs on another computer, and it sorts your files there.")
MENU_NOTE = "forge-menu-away"  # in the data folder: Explorer's menu was taken away for "elsewhere"


def says_elsewhere(value: object) -> bool:
    return isinstance(value, str) and value.strip().lower() == ELSEWHERE


def elsewhere(install_dir: Path, *, read: Callable[[str], str | None] | None = None) -> bool:
    """AirGrabber runs elsewhere, and this PC can show it (see the module's text). `read`: the registry reader (tests)."""
    if in_image():
        return False
    try:
        value = (read or desktop_install.read_value)(VALUE)
    except Exception:  # an unreadable value is here: the usual way
        return False
    return says_elsewhere(value) and desktop_install.opens_app(install_dir)


# -- Explorer's MediaForge menu goes while elsewhere and comes back (contract §4) -------------------


def note_menu_away(data_dir: Path) -> bool:
    """Write the note that the menu is wanted back with "here". False when it couldn't be written."""
    try:
        (data_dir / MENU_NOTE).write_text("", encoding="utf-8")
    except OSError as exc:
        log.warning("The right-click menu's note couldn't be written (%s)", type(exc).__name__)
        return False
    return True


def menu_is_away(data_dir: Path) -> bool:
    return (data_dir / MENU_NOTE).is_file()


def forget_menu_away(data_dir: Path) -> None:
    try:
        (data_dir / MENU_NOTE).unlink(missing_ok=True)
    except OSError as exc:
        log.warning("The right-click menu's note couldn't be removed (%s)", type(exc).__name__)


# -- one sentence for a click that has nothing to do here ------------------------------------------


def tell(text: str) -> None:
    """A Windows message box with `text` (nothing elsewhere); never raises."""
    if sys.platform != "win32":
        return
    try:
        import ctypes

        ctypes.windll.user32.MessageBoxW(None, text, "AirGrabber", 0x40)
    except (AttributeError, OSError):
        pass
