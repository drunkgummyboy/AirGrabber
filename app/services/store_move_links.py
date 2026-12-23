"""The last step of the move off the Microsoft Store's Python (app/store_move.py): AirGrabber's shortcuts
start the new Python.

install.ps1 wrote them with the pythonw.exe it found then, the Store's among them. They are real files
(the new Python sees them, the Store's private copy doesn't hide them), and nothing else rewrites
them: the Start menu's AirGrabber and MediaForge, the desktop's AirGrabber, and the Startup folder's.
Each is changed only when it starts THIS install's main.py through a python.exe / pythonw.exe (never
another copy's, never another program), and only its target: arguments, icon, working folder and
AppUserModelID stay. Explorer's "Open with", the right-click menu and the desktop app's `ServerStart`
catch up by themselves at the new Python's first start (each is rewritten with the Python running it).

Read and written through PowerShell (app/services/powershell.py), injectable, so tests never start it.
A shortcut that can't be written is logged (the count, never a name or path) and the move goes on:
whatever still starts the Store's Python is forwarded to the new one (store_move.forward).
"""

from __future__ import annotations

import base64
import binascii
import logging
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path, PureWindowsPath

from app import windows_user
from app.services.app_identity import default_programs_dir, starts_this_install
from app.services.powershell import (
    HELPER_TYPE,
    LOAD_HELPER,
    PowerShellRunner,
    helper_env,
    run_powershell,
)
from app.services.startup import default_startup_dir

log = logging.getLogger(__name__)

LINK_ENV = "AIRGRABBER_MOVE_LNK"
TARGET_ENV = "AIRGRABBER_MOVE_TARGET"
_TARGET_TAG = "TARGET:"
_ARGUMENTS_TAG = "ARGUMENTS:"
_PYTHONS = frozenset({"python.exe", "pythonw.exe"})
_NAMES = (("programs", "AirGrabber.lnk"), ("programs", "MediaForge.lnk"), ("desktop", "AirGrabber.lnk"), ("startup", "AirGrabber.lnk"))


def _base64_line(tag: str, expression: str) -> str:
    return f"'{tag}' + [Convert]::ToBase64String([Text.Encoding]::UTF8.GetBytes([string]({expression})))"


# Prints the shortcut's target and arguments.
READ_SCRIPT = "; ".join(
    (
        "$ErrorActionPreference = 'Stop'",
        f"$link = (New-Object -ComObject WScript.Shell).CreateShortcut($env:{LINK_ENV})",
        _base64_line(_TARGET_TAG, "$link.TargetPath"),
        _base64_line(_ARGUMENTS_TAG, "$link.Arguments"),
    )
)
# Only the target changes; the AppUserModelID is read first and put back (saving may drop it).
WRITE_SCRIPT = "; ".join(
    (
        "$ErrorActionPreference = 'Stop'",
        LOAD_HELPER,
        f"$id = [{HELPER_TYPE}]::Get($env:{LINK_ENV})",
        f"$link = (New-Object -ComObject WScript.Shell).CreateShortcut($env:{LINK_ENV})",
        f"$link.TargetPath = $env:{TARGET_ENV}",
        "$link.Save()",
        f"if ($id) {{ [{HELPER_TYPE}]::Set($env:{LINK_ENV}, $id) }}",
    )
)


@dataclass(frozen=True, slots=True)
class LinkFolders:
    programs: Path | None  # the Start menu's Programs
    desktop: Path | None
    startup: Path | None


def default_folders() -> LinkFolders:
    return LinkFolders(
        programs=default_programs_dir(), desktop=windows_user.desktop_folder(), startup=default_startup_dir()
    )


def parse_read_output(stdout: str) -> tuple[str, str] | None:
    """(target, arguments) from READ_SCRIPT's output."""
    found: dict[str, str] = {}
    for line in stdout.splitlines():
        for tag in (_TARGET_TAG, _ARGUMENTS_TAG):
            if line.startswith(tag):
                try:
                    found[tag] = base64.b64decode(line[len(tag) :].strip(), validate=True).decode()
                except (binascii.Error, UnicodeDecodeError):
                    return None
    if _TARGET_TAG not in found or _ARGUMENTS_TAG not in found:
        return None
    return found[_TARGET_TAG], found[_ARGUMENTS_TAG]


async def repoint(
    install_dir: Path,
    python: str,
    *,
    folders: LinkFolders | None = None,
    run: PowerShellRunner | None = None,
) -> int:
    """Point this install's shortcuts at `python` (a pythonw.exe). How many were changed. Never raises."""
    where = folders if folders is not None else default_folders()
    runner = run if run is not None else run_powershell
    changed = failed = 0
    for place, name in _NAMES:
        folder = getattr(where, place)
        link = folder / name if folder is not None else None
        if link is None or not link.is_file():
            continue
        try:
            if await _repoint_one(link, install_dir, python, runner):
                changed += 1
        except (OSError, TimeoutError):
            failed += 1
    log.info("Move: %d shortcuts now start the new Python, %d couldn't be changed", changed, failed)
    return changed


async def _repoint_one(link: Path, install_dir: Path, python: str, run: PowerShellRunner) -> bool:
    env: Mapping[str, str] = {**helper_env(), LINK_ENV: str(link)}
    result = await run(READ_SCRIPT, env)
    read = parse_read_output(result.stdout) if result.returncode == 0 else None
    if read is None:
        return False
    target, arguments = read
    if not starts_this_install(arguments, install_dir):
        return False
    if PureWindowsPath(target).name.casefold() not in _PYTHONS:
        return False
    if PureWindowsPath(target) == PureWindowsPath(python):
        return False
    written = await run(WRITE_SCRIPT, {**env, TARGET_ENV: python})
    return written.returncode == 0
