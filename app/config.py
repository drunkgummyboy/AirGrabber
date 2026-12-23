"""Filesystem locations and logging setup."""

from __future__ import annotations

import logging
import os
import sys
from dataclasses import dataclass
from logging.handlers import RotatingFileHandler
from pathlib import Path

from app import identity

DATA_DIR_ENV = "AIRGRABBER_DATA_DIR"
IN_IMAGE_ENV = "AIRGRABBER_IN_IMAGE"  # "1" in the Docker image (docker/Dockerfile)


def in_image() -> bool:
    """Running in AirGrabber's Docker image: its packages and tools come with it (no package
    check, no self-update)."""
    return os.environ.get(IN_IMAGE_ENV) == "1"


@dataclass(frozen=True, slots=True)
class AppPaths:
    root: Path

    @classmethod
    def default(cls) -> AppPaths:
        """Per-user data directory, overridable with $AIRGRABBER_DATA_DIR.

        Deliberately *not* next to the scripts: that folder is synced by Google Drive, and
        sync clients lock/upload SQLite's WAL files mid-write ("database is locked").
        """
        if override := os.environ.get(DATA_DIR_ENV):
            return cls(Path(override).expanduser())
        if sys.platform == "win32":
            base = Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local")
        else:
            base = Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local" / "share")
        return cls(base / identity.NAMES.folder)

    @property
    def database(self) -> Path:
        return self.root / "airgrabber.db"

    @property
    def databases(self) -> tuple[Path, ...]:
        """AirGrabber's and Forge's: what an update keeps a copy of (app/update_guard.py)."""
        return (self.database, self.forge / "forge.db")

    @property
    def posters(self) -> Path:
        return self.root / "posters"

    @property
    def logs(self) -> Path:
        return self.root / "logs"

    @property
    def prowlarr(self) -> Path:
        """AirGrabber's own Prowlarr (app/services/builtin_prowlarr.py): its release (`app`) and
        its own data (`data`: config.xml, databases, logs). A download, never in a backup."""
        return self.root / "prowlarr"

    @property
    def flaresolverr(self) -> Path:
        """AirGrabber's own FlareSolverr (app/services/builtin_flaresolverr.py): its release (`app`).
        A ~380 MB download, never in a backup; switching it off deletes it."""
        return self.root / "flaresolverr"

    @property
    def phone_app(self) -> Path:
        """The phone app this PC hands its phones (app/services/phone_app.py): version.json and
        the APK. A download (or, in the test copy, put there by hand), never in a backup."""
        return self.root / "phone-app"

    @property
    def away(self) -> Path:
        """"Use it away from home" (app/services/away): its helper (`bin`) and the helper's own
        state (`state`: the node's keys), never in a backup."""
        return self.root / "tailscale"

    @property
    def torrents(self) -> Path:
        """Cache of .torrent files handed to the torrent program ("open in my torrent program")."""
        return self.root / "torrents"

    @property
    def forge(self) -> Path:
        """Forge's data (forge.db, its caches). Not made by `ensure`: Forge makes it when it starts."""
        return self.root / "forge"

    def ensure(self) -> AppPaths:
        for directory in (self.root, self.posters, self.logs, self.torrents):
            directory.mkdir(parents=True, exist_ok=True)
        return self


def store_python(prefix: str | None = None) -> bool:
    """Whether this is the Microsoft Store's Python (it lives under WindowsApps). It writes AppData
    into a private copy of its own that other programs can't see under the usual name, so
    AirGrabber's data folder and what it writes for qBittorrent stay hidden from them. install.ps1
    skips it and installs the normal Python."""
    return "\\windowsapps\\" in (sys.prefix if prefix is None else prefix).lower()


def configure_logging(paths: AppPaths, level: int = logging.INFO) -> None:
    formatter = logging.Formatter("%(asctime)s %(levelname)-7s [%(name)s] %(message)s")
    handlers: list[logging.Handler] = [
        RotatingFileHandler(
            paths.logs / "airgrabber.log", maxBytes=2_000_000, backupCount=3, encoding="utf-8"
        )
    ]
    if sys.stderr is not None:  # None under pythonw.exe
        handlers.append(logging.StreamHandler())
    for handler in handlers:
        handler.setFormatter(formatter)

    root = logging.getLogger()
    root.setLevel(level)
    root.handlers[:] = handlers
    for noisy in ("aiosqlite", "httpx", "httpcore", "PIL"):
        logging.getLogger(noisy).setLevel(logging.WARNING)
