"""The away helper's file: which one this system needs, and getting it, checked.

The helper (helpers/away, Go, built on Tailscale's tsnet) comes as one program per system, like the
video tools (app/services/media_tools.py): published as release files, fetched in the background
when "Use it away from home" is switched on, and kept only when it matches the SHA-256 written
here. It lives in `<data>/tailscale/bin`, never under `app/`.

`ASSETS_PUBLISHED` is False until the owner has OK'd publishing the files (and `ASSETS` holds the
hashes of the published builds, not of a local one): until then the feature is hidden
(`available()` False) unless a helper is already in place (`<data>/tailscale/bin`, or the file
$AIRGRABBER_AWAY_HELPER names, which the Docker image sets: its own build, no fetch).

Logs never give a URL, a path or an exception's text.
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
import os
import platform
import sys
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

import httpx

from app.i18n import N_, t

if TYPE_CHECKING:
    from app.config import AppPaths

log = logging.getLogger(__name__)

HELPER_ENV = "AIRGRABBER_AWAY_HELPER"  # a ready-made helper: the Docker image's, a developer's
# True once the files below are on the GitHub release `away-helper-1` (the owner's OK); this line and
# the hashes go in only together with that upload.
ASSETS_PUBLISHED = True
ASSET_URL = "https://github.com/drunkgummyboy/AirGrabber/releases/download/away-helper-1/"
CHUNK = 256 * 1024
TIMEOUT = httpx.Timeout(10.0, connect=5.0, read=60.0)
APPROX_MB = 22  # about what the download is (the page says it before it starts)

FETCH_FAILED_TEXT = N_("AirGrabber couldn't get the connection helper. It tries again by itself.")


@dataclass(frozen=True, slots=True)
class Asset:
    name: str
    sha256: str  # of the published file


# One per system. The hashes are those of the published files: built from helpers/away with Go 1.27.5,
# `CGO_ENABLED=0 go build -trimpath -buildvcs=false -ldflags "-s -w"` (`-buildvcs=false`: without it Go
# stamps the git checkout into the file and no other checkout makes the same one). Changing the
# helper or its dependencies means new files, a new release and new hashes here.
ASSETS: dict[str, Asset] = {
    "windows-amd64": Asset(
        "airgrab-away-windows-amd64.exe",
        "6d0819ba77a693d0d54a2202d86b26d1f6b89c705649d6f31b0d3a1fe010dcab",
    ),
    "windows-arm64": Asset(
        "airgrab-away-windows-arm64.exe",
        "e69efbf5f3727742ce219e057556312f24b5932cec1ad3cf6c11546b45c7e630",
    ),
    "linux-amd64": Asset(
        "airgrab-away-linux-amd64",
        "cdfe83f4b02e0e02caa293d6310f386e89e4dab6330c83103c004f4f5e3b49bf",
    ),
    "linux-arm64": Asset(
        "airgrab-away-linux-arm64",
        "a57cfdb11eab5e99deef14dd6ae0dddbec002635542e9ebaffdbd4ff21bdd1ce",
    ),
}


class HelperError(Exception):
    """The helper couldn't be fetched or didn't match its checksum (its text is translated and
    names no address)."""


def system_key(*, windows: bool | None = None, machine: str | None = None) -> str | None:
    """`windows-amd64` and so on for this system, None for one without a helper."""
    on_windows = sys.platform == "win32" if windows is None else windows
    arch = (machine if machine is not None else platform.machine()).lower()
    if arch in ("amd64", "x86_64", "x64"):
        arch = "amd64"
    elif arch in ("arm64", "aarch64"):
        arch = "arm64"
    else:
        return None
    key = f"{'windows' if on_windows else 'linux'}-{arch}"
    return key if key in ASSETS else None


def bin_folder(paths: AppPaths) -> Path:
    return paths.away / "bin"


def helper_file(paths: AppPaths, *, key: str | None = None) -> Path | None:
    """Where the helper is (or will be put); None when this system has none. The environment's
    file wins (a ready-made one: nothing is fetched for it)."""
    if override := os.environ.get(HELPER_ENV):
        return Path(os.path.realpath(override))
    key = key if key is not None else system_key()
    if key is None:
        return None
    # A file handed to another program goes as its real path (the Store's Python keeps AppData
    # in a private copy): CLAUDE.md.
    return Path(os.path.realpath(bin_folder(paths))) / ASSETS[key].name


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as source:
        while chunk := source.read(CHUNK):
            digest.update(chunk)
    return digest.hexdigest()


def in_place(paths: AppPaths, *, key: str | None = None) -> bool:
    """The helper is there and is the one written here (a ready-made one: just there)."""
    path = helper_file(paths, key=key)
    if path is None or not path.is_file():
        return False
    if os.environ.get(HELPER_ENV):
        return True
    key = key if key is not None else system_key()
    return key is not None and _sha256(path) == ASSETS[key].sha256


def available(paths: AppPaths, *, key: str | None = None) -> bool:
    """The feature can be offered: this system has a helper, and it is published or already here."""
    path = helper_file(paths, key=key)
    if path is None:
        return False
    return ASSETS_PUBLISHED or path.is_file()


class HelperFetcher:
    def __init__(
        self,
        paths: AppPaths,
        http: httpx.AsyncClient,
        *,
        base_url: str = ASSET_URL,
        key: str | None = None,
    ) -> None:
        """`base_url`, `key`: for tests."""
        self._paths = paths
        self._http = http
        self._base = base_url
        self._key = key if key is not None else system_key()
        self._lock = asyncio.Lock()

    async def ensure(self, on_progress: Callable[[float], None] = lambda _fraction: None) -> Path:
        """The helper's file, fetched and checked when it isn't there. Raises HelperError; nothing
        half-fetched is left."""
        key = self._key
        path = helper_file(self._paths, key=key)
        if key is None or path is None:
            raise HelperError(t(FETCH_FAILED_TEXT))
        async with self._lock:
            if await asyncio.to_thread(in_place, self._paths, key=key):
                on_progress(1.0)
                return path
            if os.environ.get(HELPER_ENV):  # a ready-made one that isn't there: nothing to fetch
                raise HelperError(t(FETCH_FAILED_TEXT))
            asset = ASSETS[key]
            await asyncio.to_thread(path.parent.mkdir, parents=True, exist_ok=True)
            part = path.with_name(path.name + ".part")
            try:
                await self._download(self._base + asset.name, part, on_progress)
                if await asyncio.to_thread(_sha256, part) != asset.sha256:
                    log.warning("The away helper didn't match its checksum")
                    raise HelperError(t(FETCH_FAILED_TEXT))
                await asyncio.to_thread(_put_in_place, part, path)
            except HelperError:
                raise
            except (httpx.HTTPError, OSError) as exc:
                log.warning("The away helper couldn't be fetched: %s", type(exc).__name__)
                raise HelperError(t(FETCH_FAILED_TEXT)) from None
            finally:
                await asyncio.to_thread(part.unlink, missing_ok=True)
            on_progress(1.0)
            return path

    async def _download(
        self, url: str, target: Path, on_progress: Callable[[float], None]
    ) -> None:
        async with self._http.stream("GET", url, timeout=TIMEOUT, follow_redirects=True) as reply:
            if reply.status_code != 200:
                log.warning("The away helper's download answered %d", reply.status_code)
                raise HelperError(t(FETCH_FAILED_TEXT))
            total = int(reply.headers.get("content-length") or 0)
            done = 0
            with target.open("wb") as out:
                async for chunk in reply.aiter_bytes(CHUNK):
                    await asyncio.to_thread(out.write, chunk)
                    done += len(chunk)
                    if total:
                        on_progress(min(done / total, 0.99))


def _put_in_place(part: Path, path: Path) -> None:
    if sys.platform != "win32":
        part.chmod(0o755)
    os.replace(part, path)
