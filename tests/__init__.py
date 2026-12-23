"""AirGrabber's tests (stdlib unittest: python -m unittest discover -s tests -t .).

No test changes a real window's frame: the pop-ups made borderless (app/ui/borderless.py) get
their close button and drag bindings, but the Win32 / DWM side is a stand-in that does
nothing (`InertNative`), so every window keeps the title bar Tk gave it. Likewise no test hooks a
real window for Explorer drops (app/forge/ui/file_drops.py) unless it asks for the real one.
No test starts a video player: ▶ Play's real starts (app/services/playback.py's `_start_process` /
`_open_with_windows`) raise; tests give PlaybackService a fake `launch` or patch those two. The
same for AirGrabber's own player (app/ui/media_player.py's `start_player_process`): tests give
MediaPlayerHost a fake `starter`.

No window reads its icon from an .ico file either (`wm iconbitmap`). The app reads each icon
once per root (app/ui/branding.py), but every test makes a root of its own, customtkinter reads
its own icon file for each one 200 ms after it opens, and Tk on Windows never gives back an
icon it read from a file (about 21 GDI and 7 USER objects for app/assets/airgrabber.ico), while
Windows allows a process 10,000 of each. `REAL_ICONBITMAP` is Tk's own, for a test that needs it.

customtkinter remembers every window it has seen in class-wide tables (ScalingTracker's,
AppearanceModeTracker's apps) and never forgets one. The app forgets each window it closes
(`install_window_release` in app/ui/widgets.py, from MainWindow), but a test's root is a
window too: a destroyed root leaves the tables together with every window of its interpreter
(`forget_root`). Otherwise each test's dead root, holding its Tcl interpreter and that
interpreter's GDI objects, stays until the run ends, and a whole run ran out of them ("Fail to
allocate bitmap")."""

from __future__ import annotations

from typing import Any

from app import desktop_install, power, store_move, windows_user
from app.player_host import fallback as player_fallback
from app.player_host import host as player_host
from app.services import desktop_app, open_with, playback, problem_report, reinstall
from app.services.phone import this_pc


def _refuse_player(*_args: Any, **_kwargs: Any) -> None:
    raise AssertionError("tests must never start a video player: fake PlaybackService's launch")


playback._start_process = _refuse_player
playback._open_with_windows = _refuse_player


async def _refuse_media_player(*_args: Any, **_kwargs: Any) -> Any:
    raise AssertionError("tests must never start AirGrabber's player: give MediaPlayerHost a starter")


player_host.start_player_process = _refuse_media_player  # the standalone host's: a fake `starter`
# The standalone host's way when Beam can't run (app/player_host/fallback.py): a fake `opener`, never a real player.
player_fallback._start_process = _refuse_player
player_fallback._open_with_windows = _refuse_player

# What a problem report adds from this PC (the player's and the desktop app's logs, the registry's play facts):
# nothing in tests unless a test asks for `problem_report.gather_extras` with a folder of its own.
problem_report.collect_extras = lambda logs: problem_report.Extras()


def _refuse_open_with(*_args: Any, **_kwargs: Any) -> None:
    raise AssertionError("tests must never change Explorer's Open with: give open_with a registry")


# Explorer's "Open with" AirGrabber player (app/services/open_with.py): the real registry's
# writers raise and its reads find nothing, whatever a test forgets to fake.
open_with._write_key = _refuse_open_with
open_with._delete_tree = _refuse_open_with
open_with._delete_value = _refuse_open_with
open_with._assoc_changed = _refuse_open_with
open_with._read_value = lambda key, name: None


async def _no_open_with(on: bool) -> None:
    """MainWindow's start and Settings' tick: nothing is registered in tests."""


open_with.apply = _no_open_with

# What Windows says about the user (app/windows_user.py) never comes from this PC: the
# Downloads folder is %USERPROFILE%\Downloads unless a test fakes it.
windows_user._known_downloads = lambda: None
windows_user._known_pictures = lambda: None
windows_user._known_desktop = lambda: None

# The desktop app's handover (app/services/phone/this_pc.py): never written to this PC's
# %LOCALAPPDATA% (a test passes a folder of its own), and the registry's DesktopApp is never
# there (a test passes a reader of its own), so a phone service listens as on a window-only install.
this_pc._local_app_data = lambda: None
this_pc._read_value = lambda key, name: None


# The window's side (borderless frames, Explorer drops, the player, icons, customtkinter's tables):
# only where its packages are (tools/server_tests.py runs the suite without them, as the image).
try:
    from tests.window_setup import REAL_ICONBITMAP, forget_root
except ModuleNotFoundError as missing:
    if (missing.name or "").split(".")[0] not in {"tkinter", "_tkinter", "customtkinter"}:
        raise
    HAS_WINDOW = False
else:
    HAS_WINDOW = True

__all__ = ["HAS_WINDOW", "REAL_ICONBITMAP", "forget_root"]


# This PC's power (app/power.py) is never read: every test is on mains unless it says
# otherwise, also on a laptop running its suite on battery.
power._read_status = lambda: None


def _refuse_desktop(*_args: Any, **_kwargs: Any) -> None:
    raise AssertionError("tests must never start a program or write the registry: pass a fake")


# The desktop app (stage 5, app/desktop_install.py, app/services/desktop_app.py): no test starts a
# program (the server, the desktop app, the player host) or writes HKCU\Software\AirGrabber, and
# the registry's values are never this PC's, whatever a test forgets to fake.
desktop_install.start_detached = _refuse_desktop
desktop_app._write_registry = _refuse_desktop
desktop_app._read_registry = lambda name: None
desktop_install._read_value = lambda name: None
desktop_install._delete_value = _refuse_desktop


def _refuse_store_move(*_args: Any, **_kwargs: Any) -> Any:
    raise AssertionError("tests must never move AirGrabber off a Python or install one: give store_move Ports")


# The move off the Microsoft Store's Python (app/store_move.py): no test runs winget or pip, starts a
# Python, or looks through this PC's Pythons; a test hands `attempt` its own `Ports`.
store_move.real_ports = _refuse_store_move


def _refuse_installer_window(*_args: Any, **_kwargs: Any) -> Any:
    raise AssertionError("tests must never start PowerShell or install.ps1: patch reinstall.start_window")


# "Install AirGrabber again" (app/services/reinstall.py): no test opens the installer's window.
reinstall.start_window = _refuse_installer_window
