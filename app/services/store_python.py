"""The Microsoft Store's Python and what it can't do for other programs (the owner's friend,
2026-12-01).

That Python (app/config.py's `store_python`) runs AirGrabber inside the Store's package: what it
writes under AppData (qBittorrent's settings file, the Startup folder's shortcut) and into
HKEY_CURRENT_USER (Explorer's right-click menu, "Open with", torrent links) goes into a private copy
only it sees. qBittorrent, Explorer and Windows never see it, while AirGrabber reads its own copy
back and believes it worked. So those features refuse up front with STORE_PYTHON_TEXT instead of
reporting success: qBittorrent's setup, look, save folder and reinstall ("Use qBittorrent
instead", Set up my library's qBittorrent step), Explorer's menu, "Open with", Start with
Windows. install.ps1 skips that Python and brings the library over (Copy-StoreData): installing
again is the cure.
"""

from __future__ import annotations

from app import config
from app.i18n import N_, t

# What install.ps1's README one-liner is (README.md): the installer skips the Store's Python.
INSTALL_LINE = "irm is.gd/airgrabber | iex"
STORE_PYTHON_TITLE = N_("Install AirGrabber again")
INSTALL_HOW = N_("In PowerShell, run:")

STORE_PYTHON_TEXT = N_(
    "AirGrabber runs on the Microsoft Store's Python, which can't change other programs' or "
    "Windows' settings. Install AirGrabber again with its installer (your library comes along), "
    "then try again."
)


def blocked() -> bool:
    """This is the Store's Python: writing for another program would only reach its copy."""
    return config.store_python()


def tell_once(told: bool) -> bool:
    """Whether the start says it now: on the Store's Python, and not said before."""
    return blocked() and not told


def reason() -> str | None:
    """STORE_PYTHON_TEXT (translated) on the Store's Python; else None."""
    return t(STORE_PYTHON_TEXT) if blocked() else None
