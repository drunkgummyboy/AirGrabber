"""Put the standalone "AirGrabber Player" into a folder of its own (docs/player/2026-11-29-standalone-player-design.md §6).

    python -m tools.build_player FOLDER

Copies only what the player's two processes import (`PLAYER_ENTRIES` in app/player_host/install.py, checked by
tests/test_player_host.py against their real imports) and writes `requirements-player.txt`: requirements.txt's lines
for `PLAYER_PACKAGES`, with their versions. For testers until stage 5's install.ps1 puts the player beside the server
and the desktop app. Then, in FOLDER:

    python -m pip install -r requirements-player.txt
    pythonw -m app.player_host --file "C:\\Videos\\film.mkv"

FOLDER must be empty or one this tool made before (it holds MARKER); its `app` folder is then replaced. A FOLDER
inside this project (or the project itself) is refused, and nothing else there is touched.
"""

from __future__ import annotations

import argparse
import os
import re
import shutil
import stat
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any

from app.player_host.install import PLAYER_ENTRIES, PLAYER_PACKAGES

SOURCE = Path(__file__).resolve().parent.parent
MARKER = ".airgrabber-player"
REQUIREMENTS = "requirements-player.txt"
_IGNORED = shutil.ignore_patterns("__pycache__", "*.pyc")
_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*")


class BuildProblem(Exception):
    """Why the folder wasn't made (one plain sentence)."""


def _clear_read_only(func: Callable[..., Any], path: str, _exc: BaseException) -> None:
    os.chmod(path, stat.S_IWRITE)
    func(path)


def player_requirements(text: str, packages: tuple[str, ...] = PLAYER_PACKAGES) -> list[str]:
    """requirements.txt's lines for `packages` (their versions kept), in `packages`' order; a package without a
    line goes in bare."""
    lines: dict[str, str] = {}
    for raw in text.splitlines():
        line = raw.split("#", 1)[0].strip()
        match = _NAME.match(line)
        if match:
            lines.setdefault(match.group(0).casefold().replace("_", "-"), line)
    return [lines.get(package.casefold(), package) for package in packages]


def build(folder: Path, source: Path = SOURCE) -> int:
    """Make `folder` the player's install; the number of files copied. Raises BuildProblem."""
    folder = folder.resolve()
    source = source.resolve()
    if folder == source or source in folder.parents:
        raise BuildProblem("The player's folder can't be inside this project.")
    if folder.exists():
        if not folder.is_dir():
            raise BuildProblem("That's a file, not a folder.")
        if any(folder.iterdir()) and not (folder / MARKER).is_file():
            raise BuildProblem("That folder isn't empty and wasn't made by this tool.")
    missing = [entry for entry in PLAYER_ENTRIES if not (source / entry).exists()]
    if missing:
        raise BuildProblem(f"These are missing here: {', '.join(missing)}")
    folder.mkdir(parents=True, exist_ok=True)
    if (folder / "app").exists():
        shutil.rmtree(folder / "app", onexc=_clear_read_only)  # copied read-only files too
    copied = 0
    for entry in PLAYER_ENTRIES:
        here, there = source / entry, folder / entry
        there.parent.mkdir(parents=True, exist_ok=True)
        if here.is_dir():
            shutil.copytree(here, there, ignore=_IGNORED)
            copied += sum(1 for one in there.rglob("*") if one.is_file())
        else:
            shutil.copy2(here, there)
            copied += 1
    text = (source / "requirements.txt").read_text(encoding="utf-8")
    (folder / REQUIREMENTS).write_text("\n".join(player_requirements(text)) + "\n", encoding="utf-8")
    (folder / MARKER).write_text("Made by python -m tools.build_player; its app folder is replaced each time.\n")
    return copied


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="tools.build_player", description="Make the standalone player's folder.")
    parser.add_argument("folder", type=Path)
    options = parser.parse_args(argv)
    try:
        copied = build(options.folder)
    except (BuildProblem, OSError) as problem:
        print(f"Not made: {problem}", file=sys.stderr)
        return 1
    print(f"{copied} files copied, and {REQUIREMENTS} written.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
