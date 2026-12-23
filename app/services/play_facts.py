"""What a problem report says about playing (2026-12-22): a friend pressed ▶ Play in the desktop app and nothing
opened, and the report held nothing that could tell why. These are the few facts that decide it, each a word, never a
path, an address, a name or a number of the person's:

- `Beam engine: ok | no_vlc | not_64bit | no_binding` (`vlc_lookup.engine_problem`: the library the player needs);
- `Desktop app registered: yes | no` (HKCU\\Software\\AirGrabber `DesktopApp` names a file that is there);
- `Server start: ok | missing | unreadable | not_python | store_python | other_install` (`ServerStart`, which the desktop
  app needs to find this install's Python for Beam; it runs only a command that is exactly this install's own,
  the Kotlin app's `trustedStart`: a Python on a drive, `<install>\\main.py`, `--server`).

Windows only; the reads are seams for the tests. Blocking (registry, files): run it in a thread.
"""

from __future__ import annotations

import ntpath
import os
import sys
from collections.abc import Callable, Mapping
from pathlib import Path

from app import desktop_install, vlc_lookup

SERVER_START_VALUE = "ServerStart"  # services/desktop_app.py's, written for the desktop app
_PYTHONS = frozenset({"pythonw.exe", "python.exe"})


def split_command(line: str) -> list[str]:
    """A command line as Windows splits simple quoting (the desktop app's `splitCommand`)."""
    parts: list[str] = []
    part: list[str] = []
    quoted = False
    any_text = False
    for char in line:
        if char == '"':
            quoted = not quoted
            any_text = True
        elif char.isspace() and not quoted:
            if any_text:
                parts.append("".join(part))
            part.clear()
            any_text = False
        else:
            part.append(char)
            any_text = True
    if any_text:
        parts.append("".join(part))
    return parts


def start_kind(line: str | None, install_dir: Path) -> str:
    """Whether `ServerStart` is this install's own start the desktop app will run, or why not, in one word."""
    if line is None:
        return "missing"
    parts = split_command(line)
    if len(parts) != 3:
        return "unreadable" if not parts else "other_install"
    program, script, flag = parts
    if len(program) < 4 or not program[0].isalpha() or program[1:3] != ":\\":
        return "unreadable"
    if ntpath.basename(program).lower() not in _PYTHONS:
        return "not_python"
    if "\\windowsapps\\" in program.lower():
        return "store_python"
    mine = ntpath.normcase(ntpath.abspath(str(Path(install_dir) / "main.py")))
    if flag != "--server" or ntpath.normcase(ntpath.abspath(script)) != mine:
        return "other_install"
    return "ok"


def facts(
    install_dir: Path,
    *,
    environ: Mapping[str, str] = os.environ,
    read_value: Callable[[str], str | None] = desktop_install.read_value,
    engine_problem: Callable[[Mapping[str, str]], str | None] = vlc_lookup.engine_problem,
    is_file: Callable[[str], bool] = os.path.isfile,
    windows: bool | None = None,
) -> tuple[str, ...]:
    """The lines above (none away from Windows). Never raises: a read that fails says "unreadable"."""
    if not (sys.platform == "win32" if windows is None else windows):
        return ()
    try:
        engine = engine_problem(environ) or "ok"
    except OSError:
        engine = "unreadable"
    try:
        exe = read_value(desktop_install.DESKTOP_APP_VALUE)
        start = read_value(SERVER_START_VALUE)
        registered = "yes" if exe and is_file(exe) else "no"
        kind = start_kind(start, install_dir)
    except OSError:
        registered, kind = "unreadable", "unreadable"
    return (
        f"Beam engine: {engine}",
        f"Desktop app registered: {registered}",
        f"Server start: {kind}",
    )
