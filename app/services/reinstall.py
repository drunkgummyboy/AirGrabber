"""Install AirGrabber again, from Settings (owner 2026-12-23: "Add an AirGrabber install command button to the
update page of settings"): a person whose install is damaged (VLC missing, packages in the wrong Python, the Store's
Python) fixes it with one click instead of opening PowerShell.

What a click does is what a person would do by hand (README.md's install command), in a window they can see:

1. a visible Windows PowerShell window is started (never a hidden one, never Python downloading or running the
   installer itself);
2. it waits until everything of this install has closed (the server, the window, the desktop app, Beam's host:
   each process whose program or command line is inside the install folder), for WAIT_LIMIT_S at most;
3. it runs `irm <install.ps1 of the branch the updater reads> | iex` with the switches that keep the person's choices
   (`switches`): `-NoQBittorrent` when downloads go to a program on a NAS or another PC, `-NoProwlarr` when
   AirGrabber's own Prowlarr is off, `-Beta` when they chose the beta versions (then the beta branch's installer is
   asked first, the main branch's when there is none). VLC is installed when missing (that is what the click is for). install.ps1
   starts AirGrabber again at its end, and never touches the data folder.

Then AirGrabber ends itself (the server stops, the window quits; the desktop app closes on its side after the
answer). Only this install's default folder is offered (`%LOCALAPPDATA%\\Programs\\AirGrabber`: that is where the
installer puts it), never a development copy (a folder with `tests/`), the owner's test copy or the Docker image,
and not away from Windows. The window's PowerShell is the system's own (`System32\\WindowsPowerShell`), started from the
system folder; its command holds only fixed text (no user data, no folder: the install folder is read from
%LOCALAPPDATA% there).

The decision about a click is `ReinstallService.begin`; the real start is `start_window` (tests replace it, so no test
ever starts PowerShell or install.ps1). Logs give states only: never an address, a folder or the command line.
"""

from __future__ import annotations

import asyncio
import logging
import os
import subprocess
import sys
from collections.abc import Callable
from enum import StrEnum
from pathlib import Path, PureWindowsPath

from app import identity, update_channel, update_guard
from app.config import in_image
from app.i18n import N_
from app.models import DownloadMode
from app.services.settings import SettingsService
from app.services.updates import BRANCH, GITHUB_REPO, INSTALL_DIR, UpdateService

log = logging.getLogger(__name__)

INSTALLER_URL = f"https://raw.githubusercontent.com/{GITHUB_REPO}/{BRANCH}/install.ps1"
BETA_INSTALLER_URL = f"https://raw.githubusercontent.com/{GITHUB_REPO}/{update_channel.BETA_BRANCH}/install.ps1"
BETA_SWITCH = "-Beta"  # install.ps1's: the beta branch's files, and the choice stored (docs/companion/2026-12-31-release-and-beta-contract.md §5)
WAIT_LIMIT_S = 180  # the window waits this long for AirGrabber to close
QUIT_DELAY_S = 0.5  # the answer leaves before AirGrabber quits
WINDOW_TITLE = "Install AirGrabber again"
_NEW_CONSOLE: int = getattr(subprocess, "CREATE_NEW_CONSOLE", 0)

TITLE = N_("Repair the install")
TEXT = N_(
    "Something doesn't work right, for instance the player can't start? Installing the latest version "
    "again often fixes it."
)
BUTTON = N_("Install AirGrabber again…")
CONFIRM_TITLE = N_("Install AirGrabber again?")
CONFIRM_TEXT = N_(
    "AirGrabber closes, installs the latest version again (with VLC if it is missing), keeps your library and "
    "settings, and opens again."
)
CONFIRM_BUTTON = N_("Install again")
NOT_OFFERED_TEXT = N_("This AirGrabber can't be installed again from here.")
PLAYER_OPEN_TEXT = N_("Close the video player first, then install AirGrabber again.")
FAILED_TEXT = N_("The installer window couldn't be opened, so nothing was changed.")


class Begun(StrEnum):
    STARTED = "started"
    NOT_OFFERED = "not_offered"
    PLAYER_OPEN = "player_open"
    FAILED = "failed"

# What a refused click says, by why (the route's 409 `failed` and the window's line).
BEGUN_WORDS = {
    Begun.NOT_OFFERED: NOT_OFFERED_TEXT,
    Begun.PLAYER_OPEN: PLAYER_OPEN_TEXT,
    Begun.FAILED: FAILED_TEXT,
}


def default_install_dir(environ: dict[str, str] | None = None) -> Path | None:
    """Where install.ps1 puts AirGrabber (`%LOCALAPPDATA%\\Programs\\AirGrabber`); None without %LOCALAPPDATA%."""
    base = (environ if environ is not None else os.environ).get("LOCALAPPDATA")
    return Path(base) / "Programs" / "AirGrabber" if base else None


def powershell_exe(environ: dict[str, str] | None = None) -> str:
    """Windows PowerShell 5.1 by its full name (the system's own, never one found on the PATH)."""
    root = (environ if environ is not None else os.environ).get("SystemRoot") or r"C:\Windows"
    return str(PureWindowsPath(root, "System32", "WindowsPowerShell", "v1.0", "powershell.exe"))


def switches(settings: SettingsService, *, beta: bool = False) -> tuple[str, ...]:
    """install.ps1's switches that keep this person's choices: no local qBittorrent when downloads go to a
    program on a NAS or another PC, no Prowlarr of its own when it is switched off, `-Beta` (always last) when they
    chose the beta versions. Never `-NoVLC`."""
    current = settings.current
    chosen: list[str] = []
    if current.download_mode is DownloadMode.REMOTE:
        chosen.append("-NoQBittorrent")
    if not current.prowlarr_builtin:
        chosen.append("-NoProwlarr")
    if beta:
        chosen.append(BETA_SWITCH)
    return tuple(chosen)


def _installer(beta: bool) -> str:
    """The expression that fetches install.ps1: the beta branch's first for a beta copy (the main branch's when there is
    none yet), else the one the updater reads."""
    if beta:
        return f"try {{ irm '{BETA_INSTALLER_URL}' }} catch {{ irm '{INSTALLER_URL}' }}"
    return f"irm '{INSTALLER_URL}'"


def script(chosen: tuple[str, ...]) -> str:
    """The PowerShell window's command (Windows PowerShell 5.1: no &&, ternaries or ??; single quotes only, so it
    travels as one argument). Fixed text and the fixed switches above."""
    return (
        "$ErrorActionPreference = 'Stop'; "
        f"$Host.UI.RawUI.WindowTitle = '{WINDOW_TITLE}'; "
        "[Net.ServicePointManager]::SecurityProtocol = [Net.ServicePointManager]::SecurityProtocol -bor "
        "[Net.SecurityProtocolType]::Tls12; "
        "$prefix = (Join-Path $env:LOCALAPPDATA 'Programs\\AirGrabber') + '\\'; "
        "Write-Host 'Waiting for AirGrabber to close...'; "
        f"$until = (Get-Date).AddSeconds({WAIT_LIMIT_S}); "
        "$open = @(); "
        "do { "
        "try { $open = @(Get-CimInstance Win32_Process | Where-Object { $_.ProcessId -ne $PID -and "
        "(($_.ExecutablePath -and $_.ExecutablePath.StartsWith($prefix, [StringComparison]::OrdinalIgnoreCase)) -or "
        "($_.CommandLine -and $_.CommandLine.IndexOf($prefix, [StringComparison]::OrdinalIgnoreCase) -ge 0)) }) } "
        "catch { Start-Sleep -Seconds 5; $open = @() }; "
        "if ($open.Count -eq 0) { break }; "
        "Start-Sleep -Seconds 1 "
        "} while ((Get-Date) -lt $until); "
        "if ($open.Count -gt 0) { "
        "Write-Host 'AirGrabber is still open. Close it, then run Install AirGrabber again once more.' "
        "-ForegroundColor Yellow; "
        "$null = Read-Host 'Press Enter to close' "
        "} else { "
        f"& ([scriptblock]::Create(({_installer(BETA_SWITCH in chosen)}))){''.join(' ' + s for s in chosen)} "
        "}"
    )


def start_window(argv: list[str], folder: str) -> None:
    """Start the PowerShell window on its own, with a console of its own (visible). Raises OSError. Tests
    replace this (tests/__init__.py): no test starts PowerShell."""
    subprocess.Popen(  # fixed text only, see `script`
        argv,
        cwd=folder,
        creationflags=_NEW_CONSOLE,
        stdin=subprocess.DEVNULL,
        close_fds=True,
    )


class ReinstallService:
    """Whether this copy can be installed again from Settings, and doing it."""

    def __init__(
        self,
        settings: SettingsService,
        updates: UpdateService,
        stop: Callable[[], bool],
        stop_offered: Callable[[], bool],
        *,
        install_dir: Path = INSTALL_DIR,
        windows: Callable[[], bool] = lambda: sys.platform == "win32",
        player_open: Callable[[], bool] | None = None,
        data_dir: Path | None = None,
    ) -> None:
        """`stop` ends AirGrabber once the answer has left (the hidden server's) and `stop_offered` says whether it
        can; the window's own quit is attached by the window (`attach_window`)."""
        self._settings = settings
        self._updates = updates
        self._stop = stop
        self._stop_offered = stop_offered
        self._dir = install_dir
        self._data_dir = data_dir  # where the Release / Beta choice's file is
        self._windows = windows
        self._player_open = player_open or (lambda: update_guard.player_open(install_dir))
        self._window_quit: Callable[[], None] | None = None

    def attach_window(self, quit_app: Callable[[], None] | None) -> None:
        """The window's way to quit, while a window runs (None: it has gone)."""
        self._window_quit = quit_app

    @property
    def available(self) -> bool:
        """Hello's `reinstall`: Windows, an installed copy at the installer's own place (not the image, a folder
        with `tests/`, the owner's test copy, nor a copy that can't update itself), and a way to end AirGrabber."""
        if not self._windows() or in_image() or identity.TEST_COPY:
            return False
        if not self._updates.installable:
            return False
        if not _same_folder(self._dir, default_install_dir()):
            return False
        return self._stop_offered() or self._window_quit is not None

    async def begin(self) -> Begun:
        """Open the installer's window, then end AirGrabber (after the answer has left)."""
        if not self.available:
            log.info("Installing again was asked for, but this copy can't")
            return Begun.NOT_OFFERED
        if self._player_open():
            log.info("Installing again was asked for while a player is open")
            return Begun.PLAYER_OPEN
        argv = [
            powershell_exe(),
            "-NoProfile",
            "-Command",
            script(switches(self._settings, beta=update_channel.is_beta(self._data_dir))),
        ]
        try:
            start_window(argv, _system_folder())
        except OSError as exc:
            log.warning("The installer's window couldn't be opened (%s)", type(exc).__name__)
            return Begun.FAILED
        log.info("The installer's window is open: AirGrabber closes")
        window_quit = self._window_quit
        if self._stop_offered():
            self._stop()
        elif window_quit is not None:
            asyncio.get_running_loop().call_later(QUIT_DELAY_S, window_quit)
        return Begun.STARTED


def _same_folder(one: Path, other: Path | None) -> bool:
    if other is None:
        return False
    try:
        return os.path.normcase(os.path.realpath(one)) == os.path.normcase(os.path.realpath(other))
    except OSError:
        return False


def _system_folder() -> str:
    return os.environ.get("SystemRoot") or str(Path(sys.executable).parent)
