"""Report a problem (Settings → Updates & backup): AirGrabber's logs and a few facts about this PC in one zip
on the desktop, for the user to send to whoever helps them with AirGrabber.

Nothing is sent anywhere: the user sends the file themselves. What goes in is what the log rules
(CLAUDE.md) already keep free of keys, tokens, passwords, paths and titles: `airgrabber.log` with
its older parts and `install.log`, plus `about.txt` (AirGrabber's, Windows' and Python's versions
and when the file was made). No settings, no database. The log line about it gives no file name.
"""

from __future__ import annotations

import asyncio
import ctypes
import logging
import os
import platform
import sys
import zipfile
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from app import identity, update_channel
from app.config import DATA_DIR_ENV, store_python
from app.services import play_facts

log = logging.getLogger(__name__)

LOG_FILES = (
    "airgrabber.log",
    "airgrabber.log.1",
    "airgrabber.log.2",
    "airgrabber.log.3",
    "install.log",
)
ABOUT_FILE = "about.txt"
# What playing needs to be told from a report (2026-12-22: a friend's ▶ Play "opened nothing" and no log said why): the
# player's own log (app/player_host: logs give kinds and counts only, never a path, title or link), the desktop app's
# (`<data>\desktop\desktop.log`: states and reasons only) and `play_facts`' few words, in about.txt.
PLAYER_LOG_NAMES = ("player.log", "player.log.1", "player.log.2")
DESKTOP_LOG_PATH = ("desktop", "desktop.log")
TAIL_BYTES = 200_000  # a log longer than this gives its newest part
INSTALL_DIR = Path(__file__).resolve().parents[2]
_CSIDL_DESKTOPDIRECTORY = 0x0010
_MAX_PATH = 260


def report_name(now: datetime) -> str:
    """The zip's name: the moment it was made, to the second (two never share one)."""
    return f"AirGrabber problem report {now:%Y-%m-%d %H-%M-%S}.zip"


def desktop_folder() -> Path | None:
    """The user's desktop (Windows knows where, also when OneDrive moved it); None without one."""
    if sys.platform == "win32":
        buffer = ctypes.create_unicode_buffer(_MAX_PATH)
        shell = ctypes.windll.shell32  # type: ignore[attr-defined,unused-ignore]
        if shell.SHGetFolderPathW(None, _CSIDL_DESKTOPDIRECTORY, None, 0, buffer) == 0:
            found = Path(buffer.value)
            if buffer.value and found.is_dir():
                return found
    fallback = Path.home() / "Desktop"
    return fallback if fallback.is_dir() else None


@dataclass(frozen=True)
class Extras:
    """What a report holds besides AirGrabber's own logs: `facts` (lines for about.txt) and `files` ((name in the zip,
    text): the player's and the desktop app's logs)."""

    facts: tuple[str, ...] = ()
    files: tuple[tuple[str, str], ...] = ()


def read_tail(path: Path, limit: int = TAIL_BYTES) -> str | None:
    """The newest `limit` bytes of a text file (from its first whole line when it was cut); None when it isn't
    there or doesn't read."""
    try:
        with path.open("rb") as handle:
            size = handle.seek(0, os.SEEK_END)
            cut = size > limit
            handle.seek(max(0, size - limit))
            data = handle.read()
    except OSError:
        return None
    text = data.decode("utf-8", errors="replace")
    if cut:
        text = text.partition("\n")[2]
    return text


def player_log_folders(logs: Path, environ: Mapping[str, str] = os.environ) -> list[Path]:
    """Where the standalone player writes `player.log`: `<data>\\logs` when it was given AIRGRABBER_DATA_DIR (it uses
    that as its data folder), else `%LOCALAPPDATA%\\<AirGrabber> Player\\logs` (app/player_host/__main__.py)."""
    folders: list[Path] = []
    override = environ.get(DATA_DIR_ENV)
    if override:
        folders.append(Path(override) / "logs")
    base = environ.get("LOCALAPPDATA")
    if base:
        folders.append(Path(base) / f"{identity.NAMES.folder} Player" / "logs")
    return [folder for folder in folders if folder.is_dir() and not _same(folder, logs)]


def _same(one: Path, other: Path) -> bool:
    try:
        return os.path.samefile(one, other)
    except OSError:
        return False


# What a live part of AirGrabber adds to about.txt (Prowlarr's standing): set by `Services`; read in the report's thread.
_live_facts: Callable[[], tuple[str, ...]] = lambda: ()


def set_live_facts(provider: Callable[[], tuple[str, ...]]) -> None:
    """`provider` gives the report's live lines (blocking: it runs in the report's thread; it must never raise)."""
    global _live_facts
    _live_facts = provider


def gather_extras(
    logs: Path,
    *,
    environ: Mapping[str, str] = os.environ,
    install_dir: Path = INSTALL_DIR,
    facts: Callable[[Path], tuple[str, ...]] = play_facts.facts,
    live: Callable[[], tuple[str, ...]] | None = None,
) -> Extras:
    """The player's and the desktop app's logs (the newest part of each) and the play facts. Blocking (reads)."""
    files: list[tuple[str, str]] = []
    seen: set[str] = set()
    for folder in player_log_folders(logs, environ):
        for name in PLAYER_LOG_NAMES:
            text = read_tail(folder / name)
            if text is not None and name not in seen:
                seen.add(name)
                files.append((name, text))
    desktop = read_tail(logs.parent.joinpath(*DESKTOP_LOG_PATH))
    if desktop is not None:
        files.append((DESKTOP_LOG_PATH[-1], desktop))
    try:
        more = (live or _live_facts)()
    except Exception:  # a report never waits for, or breaks on, these
        more = ()
    return Extras(facts=(*facts(install_dir), *more), files=tuple(files))


# What `make_report` and the sent report add when not given `extras`: tests/__init__.py swaps in an empty one, so no
# test reads this PC's logs or registry.
collect_extras: Callable[[Path], Extras] = gather_extras


def about_text(
    version: str,
    now: datetime,
    *,
    store: bool | None = None,
    facts: tuple[str, ...] = (),
    channel: str | None = None,
) -> str:
    """`store`: whether this is the Microsoft Store's Python (`store_python()` when not given). `channel`: "release" or
    "beta" (app/update_channel.py): a tester's report is recognised by it (`Versions: …`)."""
    if store is None:
        store = store_python()
    text = (
        f"AirGrabber {version}\n"
        f"Windows: {platform.platform()}\n"
        f"Python: {platform.python_version()}{' (Microsoft Store)' if store else ''}\n"
        f"Made: {now.isoformat(timespec='seconds')}\n"
    )
    if channel is not None:
        text += f"Versions: {channel}\n"
    return text + "".join(f"{line}\n" for line in facts)


def make_report(logs: Path, into: Path, *, version: str, now: datetime, extras: Extras | None = None) -> Path:
    """Write the zip into `into` and return it (blocking: run it through a thread). The logs that
    aren't there are left out. Raises OSError when the zip can't be written."""
    target = into / report_name(now)
    more = collect_extras(logs) if extras is None else extras
    with zipfile.ZipFile(target, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        archive.writestr(
            ABOUT_FILE, about_text(version, now, facts=more.facts, channel=update_channel.read(logs.parent))
        )
        for name in LOG_FILES:
            source = logs / name
            if source.is_file():
                archive.write(source, name)
        for name, text in more.files:
            archive.writestr(name, text)
    return target


class ProblemReports:
    """Makes the report file (Settings → Updates' "Report a problem")."""

    def __init__(
        self,
        logs: Path,
        fallback: Path,
        version: str,
        *,
        desktop: Callable[[], Path | None] = desktop_folder,
        now: Callable[[], datetime] = datetime.now,
    ) -> None:
        """`logs`: the logs folder; `fallback`: where the file goes without a desktop (the data
        folder)."""
        self._logs = logs
        self._fallback = fallback
        self._version = version
        self._desktop = desktop
        self._now = now

    async def save(self) -> tuple[Path, bool]:
        """Make the report file: (where it is, whether that's the desktop). Raises OSError."""
        desktop = await asyncio.to_thread(self._desktop)
        into = desktop if desktop is not None else self._fallback
        path = await asyncio.to_thread(
            make_report, self._logs, into, version=self._version, now=self._now()
        )
        log.info("Made a problem report (%s)", "desktop" if desktop is not None else "data folder")
        return path, desktop is not None
