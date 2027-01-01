"""AirGrabber brings its own Prowlarr (the owner, 2026-12-09), so a new person installs nothing.

Prowlarr is the helper that searches more torrent sites. Until now install.ps1 asked about it and
winget installed it machine-wide (an administrator prompt, a Windows service). Now AirGrabber carries
it the way it carries ffmpeg and yt-dlp (app/services/media_tools.py): the official portable release
of one pinned version (`PROWLARR_VERSION`, with the SHA-256 written here), fetched from Prowlarr's
GitHub releases in the background, one lock, tried again every hour while AirGrabber runs, kept
under `<data>/prowlarr` (`AppPaths.prowlarr`: `app` the release, `data` Prowlarr's own data), never
under `app/` and never in a backup. We download their unmodified release (GPL-3; README's licences).

It runs as a child process of the event loop (no thread), without a window (`Prowlarr.Console.exe`
under CREATE_NO_WINDOW, `-nobrowser`, `-data=<its folder>`), started with AirGrabber (the window and
`--server`) and stopped when AirGrabber stops. A Windows job object ends it even when AirGrabber is
killed (process_job.py); away from Windows a pid file finds a leftover (`reap_leftover`). A start
writes its config.xml first (`prepare_config`): 127.0.0.1 only, a free port, a generated API key, no
sign-in for local addresses, its own updater off (the pin is the version), analytics off.

Only while this PC has no Prowlarr of its own: an installed one (the installer's config.xml) or an
address the person typed always wins; one already connected stays (`foreign`). Not started with
`client_only` or when `Settings.prowlarr_builtin` is off (install.ps1 -NoProwlarr). Once it answers,
`ready` runs (the automatic setup connects AirGrabber to it and adds the curated sites); searches
simply have no Prowlarr results until then.

States (`BuiltInStatus.state`): off, unavailable (no build for this system), getting, starting,
running, blocked (Windows' application control refused it), failed (a start or the fetch failed;
tried again with growing pauses).

The API key is a secret: it lives in config.xml and Settings only and travels in a header. Logs give
states and counts: never a URL, a port, a path, the key, or an exception's text.

The key only goes to our own Prowlarr. The port is picked before Prowlarr binds it, so another program
could take it first and answer in its place. Prowlarr's /ping needs no key and is only a first sign:
`running` (and `trusts`, which the setup and the searches ask before they send the key to this address, 127.0.0.1
and the port alone: any other spelling of it is refused)
needs the system to say that our process, and nothing else, holds the port (`owns_port`:
GetExtendedTcpTable on Windows, /proc/net/tcp and the process's own socket files on Linux). It is asked
again at every poll while Prowlarr runs. When something else holds it, Prowlarr is ended and started
again on another port; a check that can't be made (None) leaves it unconfirmed, never trusted.

`ready` (the automatic setup) runs once Prowlarr is confirmed. A first start answers /ping before it has
downloaded its site list, so the setup may find nothing to add: it then says it isn't finished (False)
and is asked again after SETUP_RETRY_S (1 min, 5 min, then hourly) for as long as this Prowlarr runs; a
restart runs it again. The log says when the address is confirmed or isn't any more, and how a setup went
(counts only).
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import json
import logging
import os
import platform
import secrets
import shutil
import signal
import socket
import struct
import sys
import tarfile
import time
import xml.etree.ElementTree as ET
import zipfile
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import IO, TYPE_CHECKING, Protocol
from urllib.parse import urlsplit

import httpx

from pydantic import SecretStr

from app import power
from app.config import in_image
from app.i18n import N_, t
from app.indexers import ProwlarrIndexer
from app.services.media_tools import BLOCKED_EXIT_STATUSES, BLOCKED_WINERRORS
from app.services.process_job import EndWithUs
from app.services.prowlarr_setup import (
    AUTO_TOLD_TEXT,
    CONFIG_PATH,
    CURATED_SET,
    MOVED_TEXT,
    USE_OLD_CLICK_NOTE,
    LocalProwlarr,
    OldReport,
    on_this_pc,
    read_local_config,
)

if TYPE_CHECKING:
    from app.config import AppPaths
    from app.services.settings import SettingsService

log = logging.getLogger(__name__)

# Prowlarr 3.1.0.5799 (master, released 2026-11-23). The SHA-256 of each file is the one GitHub
# publishes for the release asset (checked 2026-12-09). Another version: change the version and
# every hash; copies holding another version get the new one in its place (their data is kept).
PROWLARR_VERSION = "3.1.0.5799"
RELEASE_URL = f"https://github.com/Prowlarr/Prowlarr/releases/download/v{PROWLARR_VERSION}/"
CHUNK = 1024 * 1024
TIMEOUT = httpx.Timeout(10.0, connect=5.0, read=60.0)
MAX_UNPACKED = 2 * 1024**3  # what a release may unpack to (it is ~350 MB): a bomb is refused
BUILD_FILE = "build.txt"  # in the release's folder: which version is there
PID_FILE = "prowlarr.pid"

FETCH_RETRY_S = 3600.0  # a failed fetch, again while AirGrabber runs
POLL_S = 5.0  # how often what should run is compared with what runs
RETRY_S = (5.0, 15.0, 60.0, 300.0)  # the pauses between starts of a Prowlarr that keeps stopping
BLOCKED_RETRY_S = 3600.0  # Windows said no: not again for an hour
STABLE_S = 120.0  # a run this long starts the pauses over
READY_POLL_S = 1.0
SETUP_RETRY_S = (60.0, 300.0, 3600.0)  # an unfinished setup is asked again after these, then hourly
READY_SLOW_AFTER_S = 180.0  # then asked every SLOW_POLL_S (a first start builds its database)
SLOW_POLL_S = 15.0
STOP_WAIT_S = 8.0
CREATE_NO_WINDOW = 0x08000000
# Another Prowlarr on this PC that blocks ours (`foreign`) and no longer answers: asked every
# FOREIGN_PROBE_S; the time it was seen silent is added up (a gap over FOREIGN_GAP_S means this
# PC was off, and isn't counted) and kept across restarts in FOREIGN_FILE (a hash of the address
# and numbers); at FOREIGN_DEAD_S the person is offered ours (`offer`). Every try refused
# (nothing to connect to) for FOREIGN_REFUSED_S offers it sooner (a Windows start gives a slow
# Prowlarr a few minutes); one answer of any kind starts that count again.
FOREIGN_PROBE_S = 60.0
# A page that shows Prowlarr's state is open (`opened`): two refused tries QUICK_GAP_S apart offer AirGrabber's own at once,
# whatever the stored count says; a look isn't started again within QUICK_REST_S of the last one.
QUICK_GAP_S = 10.0
QUICK_REST_S = 10.0
FOREIGN_GAP_S = 180.0
FOREIGN_DEAD_S = 3600.0
FOREIGN_REFUSED_S = 300.0
FOREIGN_FILE = "prowlarr-foreign.json"
# By itself (owner 2026-12-28, "Yes, by itself"): the other Prowlarr on this PC refused every try
# to connect for AUTO_DEAD_S, counted from the first failed try, and tries really were made: in at
# least AUTO_TOTAL different clock hours since then, and in AUTO_HOURS of the last AUTO_SPREAD
# hours (a PC that slept for days, then tried once, doesn't count as a day). One answer of
# any kind (a slow one, a wrong key, an error page) starts the count again. Ours is then watched
# AUTO_PROVE_S: if it isn't running by then, the old address, key and choice are put back.
AUTO_DEAD_S = 86400.0
AUTO_SPREAD = 6
AUTO_HOURS = 3
AUTO_TOTAL = 8
AUTO_KEEP_HOURS = 168  # the hours of tries kept: a week
AUTO_PROVE_S = 1800.0
# Moving a Prowlarr that works (owner 2026-12-28, "Yes, switch them"; docs/companion/2026-12-28-prowlarr-use-own-contract.md):
# its address answers, this PC is to run ours, and it holds only AirGrabber's own sites (`audit_old`: read-only calls).
# The first look MOVE_FIRST_S after the loop started; ours is then fetched, started and given its sites while
# searches still go to the old one (MOVE_PREPARE_S at most), and only then the address changes, in one write.
# What it found is kept in MOVE_FILE: a Prowlarr with things of the person's is looked at again after
# MOVE_LEFT_S, one that didn't answer or couldn't be read after MOVE_DOUBT_S, a step that failed after MOVE_RETRY_S.
MOVE_FIRST_S = 600.0
MOVE_PREPARE_S = 1800.0
MOVE_SETTLE_S = 3.0
MOVE_RETRY_S = 3 * 86400.0
MOVE_LEFT_S = 7 * 86400.0
MOVE_DOUBT_S = 86400.0
MOVE_FILE = "prowlarr-move.json"
_MOVE_DOUBT = frozenset({"no_answer", "key", "unreadable"})
_MOVE_STEPS = frozenset({"prepare_failed", "sites", "site_missing", "carry_off", "changed"})

NEEDS_MAINS_TEXT = N_("Prowlarr is fetched once the laptop is plugged in.")
FETCH_FAILED_TEXT = N_("AirGrabber couldn't get Prowlarr. It tries again by itself.")
BLOCKED_TEXT = N_("Windows' Smart App Control blocks Prowlarr, so it can't start.")
FAILED_TEXT = N_("Prowlarr stopped. AirGrabber starts it again by itself.")

type Progress = Callable[[float], None]


class ProwlarrError(Exception):
    """Prowlarr couldn't be fetched or didn't match its checksum (its text is translated and
    names no address)."""


@dataclass(frozen=True, slots=True)
class Asset:
    name: str
    sha256: str  # of the published file
    megabytes: int  # about what the download is
    executable: str  # inside the release's folder: the program without a window or tray icon
    size: int = 0  # the file's exact size in bytes, when it is pinned: a download is cut off beyond it


ASSETS: dict[str, Asset] = {
    "windows-x64": Asset(
        f"Prowlarr.master.{PROWLARR_VERSION}.windows-core-x64.zip",
        "576ae07fbd8858e3b7504dc0dc083f192dbe1b8f4fb69a1d98ff90d9db712904",
        114,
        "Prowlarr.Console.exe",
    ),
    "windows-x86": Asset(
        f"Prowlarr.master.{PROWLARR_VERSION}.windows-core-x86.zip",
        "79a6b895ac59227f68f94f5beb7f7c45e6348948caebeead1d2e7d5470913a21",
        107,
        "Prowlarr.Console.exe",
    ),
    "linux-x64": Asset(
        f"Prowlarr.master.{PROWLARR_VERSION}.linux-core-x64.tar.gz",
        "e9c66fd3d2c5e94ca51e2495eb9e99ee16004dc396cac4e74905d1408fe31767",
        99,
        "Prowlarr",
    ),
    "linux-arm64": Asset(
        f"Prowlarr.master.{PROWLARR_VERSION}.linux-core-arm64.tar.gz",
        "1e74262cf955ee60b8091d100a109d66402e5786ede5f3b68fa77347d562174a",
        95,
        "Prowlarr",
    ),
}


def system_key(*, windows: bool | None = None, machine: str | None = None) -> str | None:
    """`windows-x64` and so on for this system, None for one without a build. Windows on ARM runs
    the x64 build (Windows emulates it)."""
    on_windows = sys.platform == "win32" if windows is None else windows
    arch = (machine if machine is not None else platform.machine()).lower()
    if on_windows:
        if arch in ("amd64", "x86_64", "x64", "arm64", "aarch64"):
            return "windows-x64"
        return "windows-x86" if arch in ("x86", "i386", "i686") else None
    if arch in ("amd64", "x86_64", "x64"):
        return "linux-x64"
    return "linux-arm64" if arch in ("arm64", "aarch64") else None


def prowlarr_folder(paths: AppPaths) -> Path:
    """`<data>/prowlarr`, as its real path: a file handed to another program goes that way (the
    Store's Python keeps AppData in a private copy; CLAUDE.md)."""
    return Path(os.path.realpath(paths.prowlarr))


# -- the release's files ----------------------------------------------------------------------


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as source:
        while chunk := source.read(CHUNK):
            digest.update(chunk)
    return digest.hexdigest()


def _parts(name: str) -> tuple[str, ...] | None:
    """The archive member's path below the release's own top folder; None when it has to be
    skipped (nothing below the top, or a way out of the folder: absolute, `..`, a drive)."""
    parts = PurePosixPath(name.replace("\\", "/")).parts
    if not parts:
        return None
    if parts[0] == "/" or any(part in ("..", "") or ":" in part for part in parts):
        raise ProwlarrError(t(FETCH_FAILED_TEXT))
    below = parts[1:]
    return below or None


def _inside(target: Path, destination: Path) -> bool:
    root = os.path.realpath(target)
    return os.path.commonpath([root, os.path.realpath(destination)]) == root


def _copy_member(source: IO[bytes], destination: Path, written: list[int]) -> None:
    destination.parent.mkdir(parents=True, exist_ok=True)
    with destination.open("wb") as out:
        while chunk := source.read(CHUNK):
            written[0] += len(chunk)
            if written[0] > MAX_UNPACKED:
                raise ProwlarrError(t(FETCH_FAILED_TEXT))
            out.write(chunk)


def extract(archive: Path, target: Path, label: str = "Prowlarr") -> None:
    """The release's files into `target`, without the archive's top folder. Refuses a member that
    would land outside `target` and an archive that unpacks to more than MAX_UNPACKED; links and
    devices in a tar are left out. Raises ProwlarrError (the archive isn't what it should be).
    `label` names the program in the log (AirGrabber's own FlareSolverr unpacks the same way)."""
    target.mkdir(parents=True, exist_ok=True)
    written = [0]
    try:
        if zipfile.is_zipfile(archive):  # by what it holds: the download's name says nothing
            _extract_zip(archive, target, written)
        else:
            _extract_tar(archive, target, written)
    except (zipfile.BadZipFile, tarfile.TarError, EOFError) as exc:
        log.warning("The %s archive is not usable (%s)", label, type(exc).__name__)
        raise ProwlarrError(t(FETCH_FAILED_TEXT)) from None


def _extract_zip(archive: Path, target: Path, written: list[int]) -> None:
    with zipfile.ZipFile(archive) as bundle:
        if sum(info.file_size for info in bundle.infolist()) > MAX_UNPACKED:
            raise ProwlarrError(t(FETCH_FAILED_TEXT))
        for info in bundle.infolist():
            parts = _parts(info.filename)
            if parts is None:
                continue
            destination = target.joinpath(*parts)
            if not _inside(target, destination):
                raise ProwlarrError(t(FETCH_FAILED_TEXT))
            if info.is_dir():
                destination.mkdir(parents=True, exist_ok=True)
                continue
            with bundle.open(info) as source:
                _copy_member(source, destination, written)


def _extract_tar(archive: Path, target: Path, written: list[int]) -> None:
    with tarfile.open(archive, "r:gz") as bundle:
        for member in bundle:
            parts = _parts(member.name)
            if parts is None or not (member.isreg() or member.isdir()):
                continue  # a link or a device: nothing Prowlarr needs
            destination = target.joinpath(*parts)
            if not _inside(target, destination):
                raise ProwlarrError(t(FETCH_FAILED_TEXT))
            if member.isdir():
                destination.mkdir(parents=True, exist_ok=True)
                continue
            source = bundle.extractfile(member)
            if source is None:
                continue
            with source:
                _copy_member(source, destination, written)
            if sys.platform != "win32":
                destination.chmod(0o755 if member.mode & 0o111 else 0o644)


def _put_in_place(new: Path, folder: Path) -> None:
    """The new release where the old one was; the old one only goes once the new one is there.
    Raises OSError (the old one in use: it stays)."""
    old = folder.with_name(folder.name + ".old")
    shutil.rmtree(old, ignore_errors=True)
    if folder.exists():
        os.replace(folder, old)
    try:
        os.replace(new, folder)
    except OSError:
        if old.exists() and not folder.exists():
            os.replace(old, folder)
        raise
    shutil.rmtree(old, ignore_errors=True)


class ProwlarrFiles:
    """The release's files under `<data>/prowlarr`: which version is there, and getting it."""

    def __init__(
        self,
        folder: Path,
        http: httpx.AsyncClient,
        *,
        key: str | None = None,
        assets: Mapping[str, Asset] = ASSETS,
        base_url: str = RELEASE_URL,
        version: str = PROWLARR_VERSION,
        label: str = "Prowlarr",
    ) -> None:
        """`key`, `assets`, `base_url`, `version`: for tests (and for AirGrabber's own FlareSolverr,
        which fetches the same way, builtin_flaresolverr.py); `label` names the program in the log."""
        self._folder = folder
        self._http = http
        self._key = key if key is not None else system_key()
        self._assets = assets
        self._base = base_url
        self._version = version
        self._label = label
        self._lock = asyncio.Lock()
        # Called with (bytes so far, bytes in all: 0 when not known) while the file comes in.
        self.on_bytes: Callable[[int, int], None] | None = None

    @property
    def available(self) -> bool:
        """This system has a build."""
        return self._key is not None and self._key in self._assets

    @property
    def app_dir(self) -> Path:
        return self._folder / "app"

    @property
    def data_dir(self) -> Path:
        return self._folder / "data"

    @property
    def megabytes(self) -> int:
        return self._assets[self._key].megabytes if self._key and self._key in self._assets else 0

    def executable(self) -> Path | None:
        if not self.available or self._key is None:
            return None
        return self.app_dir / self._assets[self._key].executable

    def present(self) -> bool:
        """The program is there and is this release's version."""
        program = self.executable()
        if program is None or not program.is_file():
            return False
        try:
            return (self.app_dir / BUILD_FILE).read_text(encoding="utf-8").strip() == self._version
        except OSError:
            return False

    @property
    def busy(self) -> bool:
        return self._lock.locked()

    async def ensure(self, on_progress: Progress = lambda _fraction: None) -> bool:
        """The release, fetched and checked when it isn't there (or is another version): True
        when this call fetched it. Raises ProwlarrError; nothing half-fetched is left and an older
        release stays until the new one is in its place."""
        if not self.available or self._key is None:
            raise ProwlarrError(t(FETCH_FAILED_TEXT))
        async with self._lock:
            if await asyncio.to_thread(self.present):
                on_progress(1.0)
                return False
            asset = self._assets[self._key]
            await asyncio.to_thread(self._folder.mkdir, parents=True, exist_ok=True)
            archive = self._folder / "download.part"
            new = self._folder / "app.new"
            try:
                await self._download(self._base + asset.name, archive, on_progress, asset.size)
                if await asyncio.to_thread(_sha256, archive) != asset.sha256:
                    log.warning("%s didn't match its checksum", self._label)
                    raise ProwlarrError(t(FETCH_FAILED_TEXT))
                await asyncio.to_thread(shutil.rmtree, new, True)
                await asyncio.to_thread(extract, archive, new, self._label)
                if not (new / asset.executable).is_file():
                    log.warning("The %s archive doesn't hold its program", self._label)
                    raise ProwlarrError(t(FETCH_FAILED_TEXT))
                await asyncio.to_thread((new / BUILD_FILE).write_text, self._version + "\n", "utf-8")
                await asyncio.to_thread(_put_in_place, new, self.app_dir)
            except ProwlarrError:
                raise
            except (httpx.HTTPError, httpx.InvalidURL, OSError) as exc:
                log.warning("%s couldn't be fetched (%s)", self._label, type(exc).__name__)
                raise ProwlarrError(t(FETCH_FAILED_TEXT)) from None
            finally:
                await asyncio.to_thread(archive.unlink, missing_ok=True)
                await asyncio.to_thread(shutil.rmtree, new, True)
            on_progress(1.0)
            log.info("%s fetched", self._label)
            return True

    async def _download(self, url: str, target: Path, on_progress: Progress, size: int = 0) -> None:
        """The file into `target`. `size`, when the release's exact size is pinned: more than that
        comes from something else and the download stops there."""
        async with self._http.stream("GET", url, timeout=TIMEOUT, follow_redirects=True) as reply:
            if reply.status_code != 200:
                log.warning("%s's download answered %d", self._label, reply.status_code)
                raise ProwlarrError(t(FETCH_FAILED_TEXT))
            try:
                total = int(reply.headers.get("content-length") or 0)
            except ValueError:
                total = 0
            if size and total > size:
                log.warning("%s's download is bigger than it should be", self._label)
                raise ProwlarrError(t(FETCH_FAILED_TEXT))
            total = total or size
            done = 0
            with target.open("wb") as out:
                async for chunk in reply.aiter_bytes(CHUNK):
                    await asyncio.to_thread(out.write, chunk)
                    done += len(chunk)
                    if size and done > size:
                        log.warning("%s's download is bigger than it should be", self._label)
                        raise ProwlarrError(t(FETCH_FAILED_TEXT))
                    if total:
                        on_progress(min(done / total, 0.99))
                    if self.on_bytes is not None:
                        self.on_bytes(done, total)


# -- config.xml -------------------------------------------------------------------------------

_API_KEY_LENGTH = 32  # hex characters; Prowlarr's own keys are 32 too
_MAX_CONFIG_BYTES = 64 * 1024


def port_is_free(port: int) -> bool:
    """Nothing listens on 127.0.0.1:`port` and it can be bound now."""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        try:
            probe.bind(("127.0.0.1", port))
        except OSError:
            return False
    return True


def free_port() -> int:
    """A port the system gives for 127.0.0.1 now."""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        probe.bind(("127.0.0.1", 0))
        port: int = probe.getsockname()[1]
    return port


def _read_root(path: Path) -> ET.Element:
    """The `<Config>` element of an existing config.xml; a new one when there is none or it isn't
    usable (a config we can't read is never kept: Prowlarr rebuilds what is missing)."""
    try:
        with path.open("rb") as source:
            data = source.read(_MAX_CONFIG_BYTES + 1)
        text = data.decode("utf-8-sig")
        if len(data) <= _MAX_CONFIG_BYTES and "<!doctype" not in text.casefold():
            root = ET.fromstring(text)
            if root.tag == "Config":
                return root
    except (OSError, UnicodeDecodeError, ET.ParseError, ValueError):
        pass
    return ET.Element("Config")


def prepare_config(
    data_dir: Path,
    *,
    free: Callable[[int], bool] = port_is_free,
    pick: Callable[[], int] = free_port,
) -> LocalProwlarr:
    """Write Prowlarr's config.xml in `data_dir` for a start: what it must be, with whatever else
    Prowlarr keeps there left as it was. The key and the port stay the same from one start to the
    next (the port only changes when something else holds it). Returns where it will answer."""
    data_dir.mkdir(parents=True, exist_ok=True)
    path = data_dir / "config.xml"
    root = _read_root(path)

    def text_of(tag: str) -> str:
        return (root.findtext(tag) or "").strip()

    key = text_of("ApiKey")
    if not (len(key) == _API_KEY_LENGTH and all(c in "0123456789abcdefABCDEF" for c in key)):
        key = secrets.token_hex(_API_KEY_LENGTH // 2)
    port_text = text_of("Port")
    port = int(port_text) if port_text.isascii() and port_text.isdigit() else 0
    if not (1024 <= port <= 65535 and free(port)):
        port = pick()
    wanted = {
        "BindAddress": "127.0.0.1",
        "Port": str(port),
        "ApiKey": key,
        "UrlBase": "",
        "EnableSsl": "False",
        "LaunchBrowser": "False",
        # Local addresses need no sign-in: nothing but this PC can reach 127.0.0.1. "None" would
        # leave a window on Prowlarr's own page that can't be closed ("select a valid method");
        # "External" is the method for "someone else signs people in" and, like None, asks for
        # no sign-in at all (same handler in Prowlarr's source).
        "AuthenticationMethod": "External",
        "AuthenticationRequired": "DisabledForLocalAddresses",
        # The pinned version is the version: Prowlarr's own updater would replace our files.
        "UpdateMechanism": "External",
        "UpdateAutomatically": "False",
        "AnalyticsEnabled": "False",
        "LogLevel": "info",
    }
    for tag, value in wanted.items():
        element = root.find(tag)
        if element is None:
            element = ET.SubElement(root, tag)
        element.text = value
    # The host names it answers to: this one (Prowlarr adds localhost and this PC's name itself).
    # Needed whenever sign-in is not required for local addresses, and keeps a web page that points
    # its own name at this address from talking to it. A list the person made stays.
    hosts = root.find("AllowedHosts")
    if hosts is None:
        hosts = ET.SubElement(root, "AllowedHosts")
    if not (hosts.text or "").strip():
        hosts.text = "127.0.0.1"
    part = path.with_name("config.xml.part")
    payload = ET.tostring(root, encoding="unicode").encode("utf-8")
    descriptor = os.open(part, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(descriptor, "wb") as out:
        out.write(payload)
    os.replace(part, path)
    return LocalProwlarr(f"http://127.0.0.1:{port}", key)


# -- who holds the port -----------------------------------------------------------------------

_LOOPBACK = "127.0.0.1"
_EVERY_ADDRESS = "0.0.0.0"
_TCP_TABLE_OWNER_PID_LISTENER = 3
_ROW = struct.Struct("<I4sIIII")  # MIB_TCPROW_OWNER_PID: state, address, port, remote address, port, pid
_NO_SPACE = 122  # ERROR_INSUFFICIENT_BUFFER


def _parse_tcp_table(data: bytes) -> list[tuple[str, int, int]]:
    """The rows of a MIB_TCPTABLE_OWNER_PID as (local address, local port, owning pid); nothing when
    the table is cut short."""
    if len(data) < 4:
        return []
    (count,) = struct.unpack_from("<I", data, 0)
    if 4 + count * _ROW.size > len(data):
        return []
    rows: list[tuple[str, int, int]] = []
    for index in range(count):
        _state, address, port, _remote, _remote_port, pid = _ROW.unpack_from(data, 4 + index * _ROW.size)
        rows.append((socket.inet_ntoa(address), socket.ntohs(port & 0xFFFF), pid))
    return rows


def _held_by(rows: Sequence[tuple[str, int, int]], pid: int, port: int) -> bool:
    """`pid` listens on `port` (127.0.0.1 or every address) and no other program does."""
    holders = {owner for address, found, owner in rows if found == port and address in (_LOOPBACK, _EVERY_ADDRESS)}
    return holders == {pid}


def _windows_rows() -> list[tuple[str, int, int]] | None:
    import ctypes
    from ctypes import wintypes

    function = ctypes.WinDLL("iphlpapi").GetExtendedTcpTable
    function.argtypes = (
        ctypes.c_void_p,
        ctypes.POINTER(wintypes.DWORD),
        wintypes.BOOL,
        wintypes.ULONG,
        ctypes.c_int,
        wintypes.ULONG,
    )
    function.restype = wintypes.DWORD
    size = wintypes.DWORD(0)
    for _ in range(5):  # the table may grow between the two calls
        buffer = ctypes.create_string_buffer(max(size.value, 1))
        code = function(buffer, ctypes.byref(size), False, socket.AF_INET, _TCP_TABLE_OWNER_PID_LISTENER, 0)
        if code == 0:
            return _parse_tcp_table(buffer.raw[: size.value])
        if code != _NO_SPACE:
            return None
    return None


def _socket_held_by(net_tcp: str, inodes: set[str], port: int) -> bool:
    """/proc/net/tcp: there is a listening socket on `port` (127.0.0.1 or every address) and each
    one is among `inodes`."""
    found = False
    for line in net_tcp.splitlines()[1:]:
        fields = line.split()
        if len(fields) < 10 or fields[3] != "0A":  # listening
            continue
        address, _, local_port = fields[1].partition(":")
        if address not in ("0100007F", "00000000") or int(local_port, 16) != port:
            continue
        found = True
        if fields[9] not in inodes:
            return False
    return found


def _linux_owns(pid: int, port: int) -> bool:
    inodes: set[str] = set()
    try:
        entries = os.listdir(f"/proc/{pid}/fd")
    except FileNotFoundError:  # no such process: it holds nothing (Windows' table says the same)
        entries = []  # without /proc altogether, reading its table below fails: "couldn't say"
    for entry in entries:
        with contextlib.suppress(OSError):  # a file that closed meanwhile
            target = os.readlink(f"/proc/{pid}/fd/{entry}")
            if target.startswith("socket:["):
                inodes.add(target[8:-1])
    return _socket_held_by(Path("/proc/net/tcp").read_text(encoding="ascii"), inodes, port)


def owns_port(pid: int, port: int) -> bool | None:
    """Whether process `pid` is the only program listening on 127.0.0.1:`port`: True; something
    else does (or nothing): False; the system couldn't say: None. Blocking: call it in a thread."""
    try:
        if sys.platform == "win32":
            rows = _windows_rows()
            return None if rows is None else _held_by(rows, pid, port)
        return _linux_owns(pid, port)
    except Exception as exc:  # the type only: this runs in a thread and must not raise
        log.warning("Prowlarr's port couldn't be checked (%s)", type(exc).__name__)
        return None


def _destination(url: str) -> tuple[str, int] | None:
    """The host (as written, lower case) and port `url` goes to; None when it can't be read."""
    text = url.strip()
    try:
        parts = urlsplit(text if "://" in text else f"http://{text}")
        host = parts.hostname
        port = parts.port or {"https": 443}.get(parts.scheme.lower(), 80)
    except ValueError:
        return None
    return (host, port) if host else None


def _write_whole(path: Path, text: str) -> None:
    """The file is there whole or as before: a stop in the middle leaves the old one, never half of a new one."""
    part = path.with_name(path.name + ".part")
    part.write_text(text, encoding="utf-8")
    os.replace(part, path)


_LOCAL_NAMES = frozenset({"localhost", "127.0.0.1", "::1", "0.0.0.0", ""})


def _same_place(address: str) -> str:
    """The address as the counts take it: the same Prowlarr however the text is spelled (localhost / 127.0.0.1, capitals,
    a slash at the end, the usual port left out); another port or host is another place."""
    try:
        parts = urlsplit(address.strip())
        scheme = parts.scheme.lower()
        host = (parts.hostname or "").lower()
        port = parts.port or (443 if scheme == "https" else 80)
    except ValueError:
        return address.strip().rstrip("/").casefold()
    return f"{scheme}|{'loopback' if host in _LOCAL_NAMES else host}|{port}|{parts.path.rstrip('/')}"


def _port_of(base_url: str) -> int:
    """The port in a `http://127.0.0.1:port` address (0 when it has none)."""
    try:
        return urlsplit(base_url).port or 0
    except ValueError:
        return 0


# -- a leftover from a crash (away from Windows) ----------------------------------------------


def _proc_cmdline(pid: int) -> str | None:
    try:
        raw = Path(f"/proc/{pid}/cmdline").read_bytes()
    except OSError:
        return None
    return raw.replace(b"\0", b" ").decode("utf-8", "replace")


def reap_leftover(
    pidfile: Path,
    data_dir: Path,
    *,
    cmdline: Callable[[int], str | None] = _proc_cmdline,
    terminate: Callable[[int], None] | None = None,
    wait: Callable[[float], None] = time.sleep,
) -> bool:
    """End a Prowlarr left running by a start that crashed (its pid is in `pidfile` and its
    command line names `data_dir`). True when one was ended. On Windows the job object does this
    already, so nothing happens there."""
    if sys.platform == "win32":
        return False
    try:
        pid = int(pidfile.read_text(encoding="utf-8").strip())
    except (OSError, ValueError):
        return False
    pidfile.unlink(missing_ok=True)
    line = cmdline(pid)
    if pid <= 1 or line is None or str(data_dir) not in line:
        return False  # gone, or the number now belongs to another program
    send = terminate or _terminate
    send(pid)
    for _ in range(20):
        wait(0.25)
        if cmdline(pid) is None:
            return True
    with contextlib.suppress(OSError):
        os.kill(pid, signal.SIGKILL)
    log.info("A leftover Prowlarr was ended")
    return True


def _terminate(pid: int) -> None:
    with contextlib.suppress(OSError):
        os.kill(pid, signal.SIGTERM)


async def store_choice(paths: AppPaths, on: bool) -> int:
    """`main.py --builtin-prowlarr on|off` (install.ps1 -NoProwlarr): store whether this PC brings
    its own Prowlarr, without starting anything. 0 when stored."""
    from app.database import Database  # only this install-time entry needs the database
    from app.services.settings import SettingsService

    database = await Database.open(paths.database)
    try:
        settings = await SettingsService.load(database.settings)
        await settings.update(prowlarr_builtin=on)
    finally:
        await database.close()
    return 0


# -- running it -------------------------------------------------------------------------------


class Process(Protocol):
    """What the service needs of Prowlarr's process (`asyncio.subprocess.Process` is one)."""

    pid: int

    @property
    def returncode(self) -> int | None: ...

    async def wait(self) -> int: ...

    def terminate(self) -> None: ...

    def kill(self) -> None: ...


type Spawn = Callable[[Sequence[str], Path, Mapping[str, str]], Awaitable[Process]]
type Ready = Callable[[], Awaitable[bool | None]]  # False: not finished, ask again later


async def spawn_process(args: Sequence[str], cwd: Path, env: Mapping[str, str]) -> Process:
    flags = CREATE_NO_WINDOW if sys.platform == "win32" else 0
    return await asyncio.create_subprocess_exec(
        *args,
        cwd=cwd,
        stdin=asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.DEVNULL,
        stderr=asyncio.subprocess.DEVNULL,
        env=dict(env),
        creationflags=flags,
    )


@dataclass(frozen=True, slots=True)
class BuiltInStatus:
    state: str  # see the module's text
    fraction: float | None = None  # `getting`: how far the download is, when known
    problem: str = ""  # translated: why `failed`, `blocked`, or what it waits for


def _program_env(folder: Path) -> dict[str, str]:
    env = dict(os.environ)
    if sys.platform != "win32":
        # The image has no ICU, no home folder: its Prowlarr needs neither.
        env.setdefault("DOTNET_SYSTEM_GLOBALIZATION_INVARIANT", "1")
        env.setdefault("HOME", str(folder / "data"))
    return env


class MoveSide(Protocol):
    """What moving a Prowlarr that works needs of the setup (ProwlarrSetupService): its read-only look at the
    old one, and ours given its sites."""

    async def audit_old(self, base: str, key: str) -> OldReport: ...

    async def prepare_own(self, base: str, key: str, old: OldReport) -> str: ...


class BuiltInProwlarr:
    def __init__(
        self,
        paths: AppPaths,
        settings: SettingsService,
        http: httpx.AsyncClient,
        *,
        ready: Ready | None = None,
        installed_config: Path | None = None,
        files: ProwlarrFiles | None = None,
        spawn: Spawn = spawn_process,
        job: EndWithUs | None = None,
        poll_s: float = POLL_S,
        sleep: Callable[[float], Awaitable[object]] = asyncio.sleep,
        clock: Callable[[], float] = time.monotonic,
        free: Callable[[int], bool] = port_is_free,
        pick: Callable[[], int] = free_port,
        owns: Callable[[int, int], bool | None] = owns_port,
        reap: Callable[[Path, Path], bool] = reap_leftover,
        wall: Callable[[], float] = time.time,
        announce: Callable[[str], object] | None = None,
        mover: MoveSide | None = None,
        busy: Callable[[], bool] | None = None,
    ) -> None:
        """`ready` runs once Prowlarr answers (the automatic setup); `installed_config` is where
        an installed Prowlarr keeps its config.xml (default: the installer's); `announce` says a
        sentence to the person (a notice); `mover` (the setup) and `busy` (a search runs through
        Prowlarr) are what moving a Prowlarr that works needs. The rest: for tests."""
        self._settings = settings
        self._http = http
        self._ready = ready
        self._installed = CONFIG_PATH if installed_config is None else installed_config
        self._folder = prowlarr_folder(paths)
        self._files = files or ProwlarrFiles(self._folder, http)
        self._spawn = spawn
        self._job = job or EndWithUs()
        self._poll_s = poll_s
        self._sleep = sleep
        self._clock = clock
        self._free = free
        self._pick = pick
        self._owns = owns
        self._reap = reap
        self._wall = wall
        self._announce = announce
        self._foreign_file = self._folder.parent / FOREIGN_FILE
        self._mover = mover
        self._busy = busy
        self._move_file = self._folder.parent / MOVE_FILE
        self._move_read = False
        self._move_next = 0.0  # wall time before which the old one isn't looked at again
        self._move_reason = ""  # the last word said about it (a log line only when it changes)
        self._ours_seen = False  # Settings pointed at ours once: an address typed since is the person's choice
        self._move_never = False
        self._preparing = False  # ours is fetched, started and given its sites, though the old one still wins
        self._prep_began = 0.0
        self._prep_old: OldReport | None = None
        self._prep_ready = False  # ours holds the sites
        self._tended_from: float | None = None
        self._pending_kind = "dead"  # what `_pending` waits for: "dead" (a day) or "moved" (one that worked)
        self._dead_s = 0.0  # seconds the other Prowlarr on this PC was seen silent
        self._probed_at: float | None = None  # wall time of the last look at it
        self._probed_for = ""  # a hash of the address those numbers are about
        self._counts_read = False
        self._offered = False
        self._quick_offer = False  # two refused tries made while a page was open (memory only)
        self._quick_task: asyncio.Task[None] | None = None
        self._quick_ended = -1e9
        self._last_seen = ""  # what the last look at the other Prowlarr found: well, odd, refused
        self._silent_since: float | None = None  # wall time of the first refused try of the unbroken run
        self._how = ""  # how ours came to be in use: "moved" (a working one) or "day" (a dead one); prowlarr-move.json
        self._refused_s = 0.0  # seconds in which every try was refused, one after the other
        self._refused_last = False  # the last try was refused
        self._dead_first: float | None = None  # wall time of the first refused try of this silence
        self._dead_hours: list[int] = []  # the clock hours (wall // 3600) a refused try fell in
        self._pending: float | None = None  # wall time ours was switched to by itself, not yet running
        self._verified = False  # the system said our process, and nothing else, holds the port
        self._said_spelling = False
        self._port = 0
        self._avoid: int | None = None  # a port something else answered on: not that one again
        self._process: Process | None = None
        self._watcher: asyncio.Task[None] | None = None
        self._waiter: asyncio.Task[None] | None = None
        self._started_at = 0.0
        self._attempts = 0
        self._retry_at = 0.0
        self._state = "off"
        self._fraction: float | None = None
        self._problem = ""
        self._closed = False
        self._wake = asyncio.Event()
        self._listeners: list[Callable[[], None]] = []
        self._last: BuiltInStatus | None = None

    # -- what it is -----------------------------------------------------------------------

    @property
    def config_path(self) -> Path:
        return self._files.data_dir / "config.xml"

    @property
    def available(self) -> bool:
        """This system has a build to run."""
        return self._files.available

    @property
    def megabytes(self) -> int:
        return self._files.megabytes

    def local(self) -> LocalProwlarr | None:
        """Where it answers and its key, from its config.xml (None before the first start)."""
        return read_local_config(self.config_path)

    def foreign(self) -> bool:
        """This PC has a Prowlarr that isn't ours, which wins: an installed one the person isn't
        yet connected to, or an address they typed."""
        current = self._settings.current
        mine = self.local()
        url = current.prowlarr_url.strip().rstrip("/")
        key = current.prowlarr_api_key.get_secret_value()
        if url or key:
            return mine is None or url != mine.base_url
        if current.prowlarr_own_only:  # this PC chose its own (`switch_to_own`)
            return False
        return read_local_config(self._installed) is not None

    def wanted(self) -> bool:
        """It should run: switched on, this PC does the work, and no other Prowlarr wins."""
        current = self._settings.current
        return current.prowlarr_builtin and not current.client_only and (self._preparing or not self.foreign())

    def status(self) -> BuiltInStatus:
        return BuiltInStatus(self._state, self._fraction, self._problem)

    def trusts(self, url: str) -> bool:
        """The API key may go to `url`. Our own Prowlarr is only ever at the literal 127.0.0.1 and its
        port (what config.xml and Settings hold), and only that address is checked (`owns_port` reads
        the IPv4 loopback): the key goes there once our process is seen to hold the port, never again
        after it stops or something else takes it. Any other address on that port (localhost, ::1,
        0.0.0.0, this PC's name or its network address, a number) is refused whatever holds it: it
        could reach another program, and nothing of ours writes it. Every other port is the
        person's own Prowlarr. An address that can't be read gets no key."""
        if not url.strip():
            return True  # nothing to send it to
        mine = self.local()
        if mine is None:
            return True
        found = _destination(url)
        if found is None:
            return False
        host, port = found
        if port != _port_of(mine.base_url):
            return True
        if host != _LOOPBACK:
            if not self._said_spelling:
                self._said_spelling = True
                log.info("Prowlarr: only the address AirGrabber wrote gets the API key")
            return False
        return self._verified

    def subscribe(self, listener: Callable[[], None]) -> Callable[[], None]:
        self._listeners.append(listener)

        def unsubscribe() -> None:
            if listener in self._listeners:
                self._listeners.remove(listener)

        return unsubscribe

    @property
    def offer(self) -> bool:
        """The other Prowlarr on this PC is not answering (every try refused for about five
        minutes, or no good answer for an hour): "Use AirGrabber's own"."""
        return self._offered

    def _refresh_offered(self) -> None:
        """The offer follows the counts (five minutes of refusals, an hour without a good answer) and the quick look."""
        self._set_offered(self._dead_s >= FOREIGN_DEAD_S or self._refused_s >= FOREIGN_REFUSED_S or self._quick_offer)

    def _note_seen(self, seen: str) -> None:
        """What a look found, for the report's words (`report_facts`): well, odd or refused, and since when."""
        self._last_seen = seen
        if seen != "refused":
            self._silent_since = None
        elif self._silent_since is None:
            self._silent_since = self._wall()

    def own_cannot(self) -> str:
        """Why AirGrabber's own Prowlarr would not run here whatever is asked: "not_available" (no build for this system),
        "client_only" (this PC passes its work on); "" when it can (switching it on is the caller's)."""
        if not self.available:
            return "not_available"
        if self._settings.current.client_only:
            return "client_only"
        return ""

    def opened(self) -> None:
        """A page that shows Prowlarr's state is open (prowlarr-status asked): the other Prowlarr on this PC is looked at beside
        the request, which never waits for it. Two refused tries QUICK_GAP_S apart offer AirGrabber's own at once (the next
        read shows it), any answer takes the offer away, and one look runs at a time. Nothing automatic hangs on it:
        the counts and the day's rules are the loop's own."""
        if self._closed:
            return
        task = self._quick_task
        if (task is not None and not task.done()) or self._clock() - self._quick_ended < QUICK_REST_S:
            return
        try:
            self._quick_task = asyncio.get_running_loop().create_task(self._quick_look(), name="prowlarr-quick-look")
        except RuntimeError:  # no loop: nothing to look beside
            return

    async def _quick_look(self) -> None:
        try:
            address = await asyncio.to_thread(self._blocker)
            if not address:
                if address is None and self._quick_offer:
                    self._quick_offer = False
                    self._refresh_offered()
                return
            for attempt in range(2):
                if attempt:
                    await self._sleep(QUICK_GAP_S)
                    if self._closed or await asyncio.to_thread(self._blocker) != address:
                        return
                seen = await self._look(address)
                self._note_seen(seen)
                if seen != "refused":
                    await self._took_answer(seen)
                    return
            self._quick_offer = True
            self._refresh_offered()
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            log.warning("Prowlarr: a look beside a page failed (%s)", type(exc).__name__)
        finally:
            self._quick_ended = self._clock()

    async def _took_answer(self, seen: str) -> None:
        """The other Prowlarr answered (well, or a bad answer): the offer the quick look or the five minutes made ends."""
        if seen == "well":
            self._dead_s = 0.0
        self._refused_s, self._refused_last = 0.0, False
        self._quick_offer = False
        self._refresh_offered()
        await self._save_counts()

    def _set_offered(self, offered: bool) -> None:
        """The offer starts or ends: said once, as a state only."""
        if offered != self._offered:
            log.info("Prowlarr: AirGrabber's own is offered" if offered else "Prowlarr: the offer of AirGrabber's own is no longer made")
        self._offered = offered

    async def use_own(self) -> bool:
        """The person's click on the offer: switch to ours (`switch_to_own`) when it still holds
        (the other one still doesn't answer, looked at once more now). The address and key it
        replaces are kept for "Use the old one again". False, nothing changed, when it doesn't."""
        if not self._offered:
            return False
        address = await asyncio.to_thread(self._blocker)
        seen = await self._look(address) if address else None
        # An answer ends the offer, a bad one too, unless the hour's rule made it.
        alive = seen == "well" or (seen == "odd" and self._dead_s < FOREIGN_DEAD_S)
        if address is None or alive:
            self._quick_offer = False
            self._set_offered(False)
            self._dead_s, self._refused_s, self._refused_last = 0.0, 0.0, False
            await self._save_counts()
            return False
        current = self._settings.current
        await self._settings.update(
            prowlarr_previous_url=current.prowlarr_url,
            prowlarr_previous_key=current.prowlarr_api_key,
            prowlarr_own_by_click=True,
        )
        await self.switch_to_own()
        return True

    async def switch_to_own(self) -> None:
        """This PC uses AirGrabber's own Prowlarr, for good: the old address and key go, ours is
        switched on, and a Prowlarr an old install left behind (its config.xml, wherever it
        points) no longer wins. The installed Prowlarr itself is never touched. Ended only by an
        address and key the person fills in themselves (`_end_choice_if_overridden`). The one
        place that does it, whoever asks (the offer's click, Install)."""
        await self._settings.update(
            prowlarr_url="",
            prowlarr_api_key=SecretStr(""),
            prowlarr_builtin=True,
            prowlarr_own_only=True,
        )
        self._set_offered(False)
        self._preparing, self._prep_old, self._prep_ready = False, None, False
        self._dead_s, self._refused_s, self._refused_last = 0.0, 0.0, False
        self._dead_first, self._dead_hours = None, []
        await self._save_counts()
        log.info("Prowlarr: this PC uses AirGrabber's own")
        await self.enable()

    @property
    def can_use_old(self) -> bool:
        """It switched to its own by itself, or on the person's click, and the person hasn't gone
        back or typed an address."""
        current = self._settings.current
        return current.prowlarr_own_only and (current.prowlarr_auto_switched or current.prowlarr_own_by_click)

    @property
    def use_old_note(self) -> str:
        """The true sentence beside "Use the old one again" ("" without it): why ours is in use, the way it came about."""
        if not self.can_use_old:
            return ""
        if self._settings.current.prowlarr_own_by_click:
            return t(USE_OLD_CLICK_NOTE)
        self._load_move_once()
        return t(MOVED_TEXT if self._how == "moved" else AUTO_TOLD_TEXT)

    async def use_old(self) -> bool:
        """"Use the old one again": the address and key the switch replaced (by itself or by the
        person's click) come back, and the automatic switch never happens again on this PC
        (`prowlarr_auto_switched` stays, and is set after a click: they chose the old one)."""
        if not self.can_use_old:
            return False
        current = self._settings.current
        await self._settings.update(
            prowlarr_url=current.prowlarr_previous_url,
            prowlarr_api_key=current.prowlarr_previous_key,
            prowlarr_own_only=False,
            prowlarr_auto_switched=True,
            prowlarr_own_by_click=False,
            prowlarr_previous_url="",
            prowlarr_previous_key=SecretStr(""),
        )
        self._pending = None
        await self._save_counts()
        log.info("Prowlarr: back to the old one")
        self.kick()
        return True

    async def _auto_switch(self) -> None:
        """The other Prowlarr on this PC has been dead for a day: switch to ours, the same way as
        the click (`switch_to_own`), keeping what it replaces for the way back, and watch that ours
        comes up (`_check_pending`)."""
        current = self._settings.current
        await self._settings.update(
            prowlarr_previous_url=current.prowlarr_url,
            prowlarr_previous_key=current.prowlarr_api_key,
            prowlarr_auto_switched=True,
        )
        await self._ensure_move()
        self._how = "day"
        await self._save_move()
        await self.switch_to_own()
        self._pending, self._pending_kind = self._wall(), "dead"
        await self._save_counts()
        log.info("Prowlarr: the other one was silent for a day; switching to AirGrabber's own")

    async def _check_pending(self) -> None:
        """After a switch by itself: once ours runs, say it (once); if it isn't running after
        AUTO_PROVE_S, put the old address, key and choice back (counted again from nothing, so
        a day later at the earliest)."""
        await self._ensure_counts()
        if self._pending is None:
            return
        current = self._settings.current
        if not (current.prowlarr_own_only and current.prowlarr_auto_switched):
            self._pending = None  # the person went another way meanwhile
            await self._save_counts()
            return
        if self._state == "running" and self._verified:
            self._pending = None
            await self._save_counts()
            if self._announce is not None:
                self._announce(t(MOVED_TEXT if self._pending_kind == "moved" else AUTO_TOLD_TEXT))
            log.info("Prowlarr: AirGrabber's own runs in place of the %s one", "old" if self._pending_kind == "moved" else "silent")
            return
        elapsed = self._wall() - self._pending
        if elapsed < 0:  # the clock went back
            self._pending = self._wall()
            return
        if elapsed < AUTO_PROVE_S:
            return
        await self._settings.update(
            prowlarr_url=current.prowlarr_previous_url,
            prowlarr_api_key=current.prowlarr_previous_key,
            prowlarr_own_only=False,
            prowlarr_auto_switched=False,
            prowlarr_own_by_click=False,
            prowlarr_previous_url="",
            prowlarr_previous_key=SecretStr(""),
        )
        self._pending = None
        self._dead_first, self._dead_hours = None, []
        await self._save_counts()
        log.warning("Prowlarr: its own didn't come up; the old address and key are back")
        self.kick()

    # -- moving from a Prowlarr that works ----------------------------------------------------

    def _move_gate(self) -> str:
        """Why the Prowlarr in use is not to be moved to ours now; "" when it may be looked at. Settings and
        files only (no request). Words: off, done, chose, not_connected, own, elsewhere, dead."""
        current = self._settings.current
        if self._mover is None or in_image() or not self.available:
            return "off"
        if not current.prowlarr_builtin or current.client_only or ProwlarrIndexer.name in current.disabled_indexers:
            return "off"
        if current.prowlarr_own_only or current.prowlarr_auto_switched:
            return "done"  # ours is in use, or it was switched once (also after "Use the old one again")
        if self._move_never:
            return "chose"
        url = current.prowlarr_url.strip().rstrip("/")
        if not url or not current.prowlarr_api_key.get_secret_value():
            return "not_connected"
        mine = self.local()
        if mine is not None and url == mine.base_url:
            return "own"
        if not on_this_pc(url, read_local_config(self._installed)):
            return "elsewhere"
        if self._ours_seen or (mine is not None and current.prowlarr_seeded_url.strip().rstrip("/") == mine.base_url):
            return "chose"  # Settings pointed at ours and an address was typed since: that is a choice
        if self._offered:
            return "dead"  # not working: the offer and the switch after a day are for it
        return ""

    # -- the problem report's words ---------------------------------------------------------

    def report_facts(self) -> tuple[str, ...]:
        """How Prowlarr stands, for a problem report's about.txt (`problem_report.set_live_facts`), words and numbers only,
        never an address, port, key, site name or path. From what is already known: nothing is asked of the other Prowlarr,
        and a failure here never reaches the report. Blocking (a config.xml is read): run it in a thread.
        - `Prowlarr: own | other_answers | other_silent | other_unknown | other_computer | off`
        - `Own Prowlarr offered: yes | no`
        - `Silent for: N min` (only with other_silent)
        - `Own Prowlarr not used because: <word>` (only while ours isn't in use; the words of the log's `Prowlarr move: …` and
          not_available, client_only, builtin_off, search_off, image, went_back, nothing_connected, other_computer, waiting,
          not_looked_at_yet)
        - `Background work here: yes | no`"""
        try:
            return self._report_lines()
        except Exception as exc:  # never delays or breaks a report
            log.info("Prowlarr: the report's words couldn't be made (%s)", type(exc).__name__)
            return ()

    def _report_lines(self) -> tuple[str, ...]:
        current = self._settings.current
        mine = self.local()
        url = current.prowlarr_url.strip().rstrip("/")
        installed = read_local_config(self._installed)
        ours = current.prowlarr_own_only or (mine is not None and url == mine.base_url)
        other = bool(url) and not ours or (not url and (installed is not None or bool(current.prowlarr_api_key.get_secret_value())))
        if ours:
            kind = "own"
        elif not other:
            kind = "off"
        elif url and not on_this_pc(url, installed):
            kind = "other_computer"
        elif self._last_seen == "refused":
            kind = "other_silent"
        elif self._last_seen in ("well", "odd"):
            kind = "other_answers"
        else:
            kind = "other_unknown"
        lines = [f"Prowlarr: {kind}", f"Own Prowlarr offered: {'yes' if self._offered else 'no'}"]
        if kind == "other_silent" and self._silent_since is not None:
            lines.append(f"Silent for: {max(0, round((self._wall() - self._silent_since) / 60))} min")
        if not ours:
            lines.append(f"Own Prowlarr not used because: {self._not_used_because(kind)}")
        lines.append(f"Background work here: {'no' if current.client_only else 'yes'}")
        return tuple(lines)

    def _not_used_because(self, kind: str) -> str:
        current = self._settings.current
        if not self.available:
            return "not_available"
        if current.client_only:
            return "client_only"
        if not current.prowlarr_builtin:
            return "builtin_off"
        if ProwlarrIndexer.name in current.disabled_indexers:
            return "search_off"
        if in_image():
            return "image"
        if kind == "other_computer":
            return "other_computer"
        gate = self._move_gate() if self._mover is not None else ""
        if gate == "done":
            return "went_back"
        if gate == "not_connected":
            return "nothing_connected"
        if gate == "dead":
            return "waiting"  # silent: the offer, and the switch after a day
        if gate:
            return gate
        return self._move_reason or "not_looked_at_yet"

    async def _tend_move(self) -> None:
        """One step towards moving a Prowlarr that works to ours; nothing changes for the person until `_move_to_own`."""
        if self._mover is None:
            return
        await self._ensure_move()
        word = await asyncio.to_thread(self._move_gate)
        if word == "own" and not self._ours_seen:
            self._ours_seen = True
            await self._save_move()
        if word == "chose" and not self._move_never:
            self._move_never = True
            await self._save_move()
        if word:
            if self._preparing:
                await self._end_prepare()
            await self._say_move(word)
            return
        now = self._wall()
        if self._preparing:
            await self._go_on_preparing(now)
            return
        if self._tended_from is None:
            self._tended_from = self._clock()
        if self._clock() - self._tended_from < MOVE_FIRST_S or now < self._move_next:
            return
        current = self._settings.current
        report = await self._mover.audit_old(current.prowlarr_url.strip().rstrip("/"), current.prowlarr_api_key.get_secret_value())
        if report.left_alone:
            await self._move_over(report.left_alone)
            return
        self._prep_old, self._prep_ready, self._prep_began = report, False, self._clock()
        self._preparing = True
        await self._say_move("preparing")
        self.kick()

    async def _go_on_preparing(self, now: float) -> None:
        """Ours is fetched and started (a state `wanted` allows now), then given its sites; the old one is looked at once
        more, and when nothing changed and no search runs through it, the address changes."""
        assert self._mover is not None and self._prep_old is not None
        waited = self._clock() - self._prep_began
        if waited > MOVE_PREPARE_S or (self._state in ("failed", "blocked", "unavailable") and waited > MOVE_SETTLE_S):
            await self._abort_move("prepare_failed")
            return
        local = self.local()
        if self._state != "running" or not self._verified or local is None:
            return
        if not self._prep_ready:
            why = await self._mover.prepare_own(local.base_url, local.api_key, self._prep_old)
            if why:
                await self._abort_move(why)
                return
            self._prep_ready = True
        if self._busy is not None and self._busy():
            return  # a search runs through the old one: not now
        current = self._settings.current
        again = await self._mover.audit_old(current.prowlarr_url.strip().rstrip("/"), current.prowlarr_api_key.get_secret_value())
        if again != self._prep_old:
            await self._abort_move(again.left_alone or "changed")
            return
        await self._move_to_own(local)

    async def _move_to_own(self, local: LocalProwlarr) -> None:
        """The address and key change to ours in one write (no moment without one), the old ones kept for "Use the old
        one again", which also ends the switches by itself for good. What `_check_pending` then watches and says once."""
        current = self._settings.current
        self._pending, self._pending_kind = self._wall(), "moved"
        self._how = "moved"
        await self._save_move()
        await self._save_counts()
        await self._settings.update(
            prowlarr_previous_url=current.prowlarr_url,
            prowlarr_previous_key=current.prowlarr_api_key,
            prowlarr_auto_switched=True,
            prowlarr_url=local.base_url,
            prowlarr_api_key=SecretStr(local.api_key),
            prowlarr_seeded_url=local.base_url,
            prowlarr_seeded_set=CURATED_SET,
            prowlarr_builtin=True,
            prowlarr_own_only=True,
        )
        self._preparing, self._prep_old, self._prep_ready = False, None, False
        self._set_offered(False)
        self._dead_s, self._refused_s, self._refused_last = 0.0, 0.0, False
        self._dead_first, self._dead_hours = None, []
        await self._save_counts()
        await self._say_move("moved")
        self.kick()

    async def _end_prepare(self) -> None:
        """Nothing is moved (the person's settings changed): ours is stopped again (`wanted` says no)."""
        self._preparing, self._prep_old, self._prep_ready = False, None, False
        self.kick()

    async def _abort_move(self, word: str) -> None:
        """A step failed: nothing changed for the person, ours stops again, and it is tried again in days."""
        await self._end_prepare()
        await self._move_over(word)

    async def _move_over(self, word: str) -> None:
        """The old one is left alone for now: looked at again after a time that fits the word."""
        delay = MOVE_RETRY_S if word in _MOVE_STEPS else MOVE_DOUBT_S if word in _MOVE_DOUBT else MOVE_LEFT_S
        self._move_next = self._wall() + delay
        await self._say_move(word)

    async def _say_move(self, word: str) -> None:
        """One log line when the state changes: a word and nothing else (never an address, a key or a site's name)."""
        if word == self._move_reason:
            return
        self._move_reason = word
        log.info("Prowlarr move: %s", word)
        await self._save_move()

    async def _ensure_move(self) -> None:
        if not self._move_read:
            self._move_read = True
            await asyncio.to_thread(self._read_move)

    def _load_move_once(self) -> None:
        """What prowlarr-move.json holds, read once (a few bytes) when a sentence needs it before the loop has."""
        if not self._move_read:
            self._move_read = True
            self._read_move()

    def _read_move(self) -> None:
        try:
            raw = json.loads(self._move_file.read_text(encoding="utf-8"))
            self._move_next = float(raw.get("next", 0.0))
            self._move_reason = str(raw.get("reason", ""))
            self._ours_seen = bool(raw.get("ours_seen", False))
            self._move_never = bool(raw.get("never", False))
            self._how = str(raw.get("how", ""))
        except (OSError, ValueError, TypeError, AttributeError) as exc:
            if not isinstance(exc, FileNotFoundError):
                log.info("Prowlarr: what the move found couldn't be read; looking again (%s)", type(exc).__name__)
            self._move_next, self._move_reason, self._ours_seen, self._move_never = 0.0, "", False, False
            self._how = ""

    async def _save_move(self) -> None:
        text = json.dumps(
            {
                "next": self._move_next,
                "reason": self._move_reason,
                "ours_seen": self._ours_seen,
                "never": self._move_never,
                "how": self._how,
            }
        )

        def write() -> None:
            try:
                _write_whole(self._move_file, text)
            except OSError as exc:
                log.debug("Prowlarr: what the move found wasn't kept (%s)", type(exc).__name__)

        await asyncio.to_thread(write)

    def _blocker(self) -> str | None:
        """The address of the other Prowlarr on this PC that keeps ours from starting; "" when
        there is none to ask (a key with nothing behind it); None when nothing blocks (ours is
        the one in use, the other is on another computer, or this PC isn't to run ours)."""
        current = self._settings.current
        if not current.prowlarr_builtin or current.client_only or current.prowlarr_own_only or not self.available:
            return None
        installed = read_local_config(self._installed)
        url = current.prowlarr_url.strip().rstrip("/")
        key = current.prowlarr_api_key.get_secret_value()
        if url:
            mine = self.local()
            if mine is not None and url == mine.base_url:
                return None
            return url if on_this_pc(url, installed) else None
        if key or installed is not None:
            return installed.base_url if installed is not None else ""
        return None

    async def _look_at_foreign(self) -> None:
        """One look at the Prowlarr that blocks ours (at most every FOREIGN_PROBE_S), adding up
        how long it has been silent."""
        await self._ensure_counts()
        address = await asyncio.to_thread(self._blocker)
        if address is None:
            self._quick_offer, self._silent_since, self._last_seen = False, None, ""
            if self._dead_s or self._refused_s or self._offered or self._dead_first is not None:
                self._dead_s, self._refused_s, self._refused_last = 0.0, 0.0, False
                self._set_offered(False)
                self._dead_first, self._dead_hours = None, []
                await self._save_counts()
            return
        if address == "":  # nothing can answer
            self._set_offered(True)
            return
        mark = hashlib.sha256(_same_place(address).encode()).hexdigest()[:16]
        now = self._wall()
        if mark != self._probed_for:
            self._probed_for, self._dead_s, self._probed_at = mark, 0.0, None
            self._refused_s, self._refused_last = 0.0, False
            self._dead_first, self._dead_hours = None, []
            self._quick_offer, self._silent_since, self._last_seen = False, None, ""
        if self._probed_at is not None and 0 <= now - self._probed_at < FOREIGN_PROBE_S:
            return
        seen = await self._look(address)
        self._note_seen(seen)
        if seen != "refused":
            self._quick_offer = False
        gap = now - self._probed_at if self._probed_at is not None else 0.0
        counted = 0 < gap <= FOREIGN_GAP_S  # a longer gap means this PC was off
        if seen == "well":
            self._dead_s = 0.0
        elif counted:
            self._dead_s += gap
        if seen == "refused":
            if self._refused_last and counted:  # the try before was refused too: no answer in between
                self._refused_s += gap
            self._refused_last = True
        else:  # an answer of any kind starts the five minutes again
            self._refused_s, self._refused_last = 0.0, False
        if seen == "refused":
            if self._dead_first is None:
                self._dead_first = now
            hour = int(now // 3600)
            if hour not in self._dead_hours:
                self._dead_hours = [h for h in self._dead_hours if h > hour - AUTO_KEEP_HOURS] + [hour]
        else:  # an answer of any kind: it is alive, the day starts again
            self._dead_first, self._dead_hours = None, []
        self._probed_at = now
        self._refresh_offered()
        await self._save_counts()
        if self._auto_due(now):
            await self._auto_switch()

    def _auto_due(self, now: float) -> bool:
        """A day of refused tries, some of them in the last hours, and this PC is to run ours."""
        if self._dead_first is None or now - self._dead_first < AUTO_DEAD_S:
            return False
        hour = int(now // 3600)
        if len(self._dead_hours) < AUTO_TOTAL:
            return False
        if sum(1 for h in self._dead_hours if h > hour - AUTO_SPREAD) < AUTO_HOURS:
            return False
        current = self._settings.current
        if ProwlarrIndexer.name in current.disabled_indexers:  # they don't search through Prowlarr
            return False
        return not (current.prowlarr_auto_switched or in_image() or not self.available)

    async def _ensure_counts(self) -> None:
        if not self._counts_read:
            self._counts_read = True
            await asyncio.to_thread(self._read_counts)

    def _read_counts(self) -> None:
        try:
            raw = json.loads(self._foreign_file.read_text(encoding="utf-8"))
            self._probed_for = str(raw["for"])
            self._dead_s = max(0.0, float(raw["dead_s"]))
            self._probed_at = float(raw["at"])
            first = raw.get("first")
            self._dead_first = None if first is None else float(first)
            self._dead_hours = [int(h) for h in raw.get("hours", [])][-AUTO_KEEP_HOURS:]
            self._refused_s = max(0.0, float(raw.get("refused_s", 0.0)))
            self._refused_last = bool(raw.get("refused_last", False))
            pending = raw.get("pending")
            self._pending = None if pending is None else float(pending)
            self._pending_kind = "moved" if raw.get("kind") == "moved" else "dead"
        except (OSError, ValueError, KeyError, TypeError) as exc:
            if not isinstance(exc, FileNotFoundError):  # cut off or damaged: a fresh start, said once
                log.info("Prowlarr: the count of the other Prowlarr couldn't be read; counting again (%s)", type(exc).__name__)
            self._probed_for, self._dead_s, self._probed_at = "", 0.0, None
            self._dead_first, self._dead_hours, self._pending = None, [], None
            self._refused_s, self._refused_last = 0.0, False
            self._pending_kind = "dead"

    async def _save_counts(self) -> None:
        text = json.dumps(
            {
                "for": self._probed_for,
                "dead_s": self._dead_s,
                "at": self._probed_at,
                "first": self._dead_first,
                "hours": self._dead_hours,
                "pending": self._pending,
                "kind": self._pending_kind,
                "refused_s": self._refused_s,
                "refused_last": self._refused_last,
            }
        )

        def write() -> None:
            try:
                _write_whole(self._foreign_file, text)
            except OSError as exc:
                log.debug("Prowlarr: the count wasn't kept (%s)", type(exc).__name__)

        await asyncio.to_thread(write)

    async def _end_choice_if_overridden(self) -> None:
        """An address and key the person fills in themselves, other than ours, win again."""
        current = self._settings.current
        if not current.prowlarr_own_only:
            return
        url = current.prowlarr_url.strip().rstrip("/")
        key = current.prowlarr_api_key.get_secret_value()
        if not (url or key):
            return
        mine = self.local()
        if mine is not None and url == mine.base_url:
            return
        await self._settings.update(
            prowlarr_own_only=False,
            prowlarr_own_by_click=False,
            prowlarr_previous_url="",
            prowlarr_previous_key=SecretStr(""),
        )
        await self._ensure_move()
        self._move_never = True  # a choice: a Prowlarr that works is not moved to ours after it
        await self._save_move()
        log.info("Prowlarr: an address of their own ends this PC's choice of AirGrabber's own")

    async def enable(self) -> None:
        """Switch it on again (Settings' Install Prowlarr after -NoProwlarr)."""
        await self._settings.update(prowlarr_builtin=True)
        self._retry_at = 0.0  # the person asked: no waiting out an earlier failure
        self._attempts = 0
        self.kick()

    def kick(self) -> None:
        """Look at what should run now rather than at the next poll."""
        self._wake.set()

    # -- the loop -------------------------------------------------------------------------

    async def run(self) -> None:
        """Keep what runs as it should be; does nothing while it isn't wanted."""
        while not self._closed:
            try:
                await self._reconcile()
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                log.warning("Prowlarr: %s", type(exc).__name__)
            try:
                await self._end_choice_if_overridden()
                await self._look_at_foreign()
                await self._check_pending()
                await self._tend_move()
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                log.warning("Prowlarr: %s", type(exc).__name__)
            self._publish()
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(self._wake.wait(), self._poll_s)
            self._wake.clear()

    async def aclose(self) -> None:
        self._closed = True
        if self._quick_task is not None:
            self._quick_task.cancel()
        await self._stop_process()
        self._job.close()
        self._wake.set()

    async def _reconcile(self) -> None:
        if not self._files.available:
            await self._stop_process()
            self._set("unavailable")
            return
        if not await asyncio.to_thread(self.wanted):
            await self._stop_process()
            self._set("off")
            return
        if not await asyncio.to_thread(self._files.present):
            await self._stop_process()
            if self._clock() < self._retry_at:
                return
            if power.on_battery():
                self._set("getting", t(NEEDS_MAINS_TEXT))
                return
            await self._fetch()
            if not await asyncio.to_thread(self._files.present):
                return
        if self._process is not None:
            if self._verified:  # still ours? (a program may have taken the port since)
                process = self._process
                if await asyncio.to_thread(self._owns, process.pid, self._port) is False:
                    await self._port_taken()
            return  # running, or just ended: `_ended` says so
        if self._clock() < self._retry_at:
            return
        await self._start()

    async def _fetch(self) -> None:
        self._set("getting")
        self._fraction = None
        self._publish()
        try:
            await self._files.ensure(self._on_progress)
        except ProwlarrError as exc:
            self._retry_at = self._clock() + FETCH_RETRY_S
            self._set("failed", str(exc))
        finally:
            self._fraction = None

    def _on_progress(self, fraction: float) -> None:
        self._fraction = fraction
        self._publish()

    async def _start(self) -> None:
        program = self._files.executable()
        if program is None:
            return
        data = self._files.data_dir
        try:
            before = self.local()
            avoid = self._avoid

            def free(port: int) -> bool:
                return port != avoid and self._free(port)

            local = await asyncio.to_thread(prepare_config, data, free=free, pick=self._pick)
            self._avoid = None
            self._port = _port_of(local.base_url)
            await self._follow_port(before, local)
            await asyncio.to_thread(self._reap, self._folder / PID_FILE, data)
            args = (str(program), f"-data={data}", "-nobrowser")
            process = await self._spawn(args, self._files.app_dir, _program_env(self._folder))
        except OSError as exc:
            if getattr(exc, "winerror", None) in BLOCKED_WINERRORS:
                self._blocked()
            else:
                log.warning("Prowlarr couldn't start (%s)", type(exc).__name__)
                self._pause_after_failure()
            return
        self._process = process
        self._verified = False
        self._started_at = self._clock()
        self._job.add(process.pid)
        with contextlib.suppress(OSError):
            await asyncio.to_thread((self._folder / PID_FILE).write_text, str(process.pid), "utf-8")
        self._set("starting")
        self._watcher = asyncio.create_task(self._watch(process), name="prowlarr-watch")
        self._waiter = asyncio.create_task(self._await_ready(process, local), name="prowlarr-ready")
        log.info("Prowlarr started")

    async def _follow_port(self, before: LocalProwlarr | None, now: LocalProwlarr) -> None:
        """When something else took our port and it had to change, Settings (which points at us)
        follows, or the next check would take our own address for another Prowlarr's."""
        if before is None or before.base_url == now.base_url:
            return
        current = self._settings.current
        changes: dict[str, str] = {}
        if current.prowlarr_url.strip().rstrip("/") == before.base_url:
            changes["prowlarr_url"] = now.base_url
        if current.prowlarr_seeded_url.strip().rstrip("/") == before.base_url:
            changes["prowlarr_seeded_url"] = now.base_url
        if changes:
            await self._settings.update(**changes)

    async def _watch(self, process: Process) -> None:
        code = await process.wait()
        if self._process is not process:
            return  # stopped on purpose
        self._process = None
        self._confirm(False, "Prowlarr stopped")
        if self._waiter is not None:
            self._waiter.cancel()
        (self._folder / PID_FILE).unlink(missing_ok=True)
        if code & 0xFFFFFFFF in BLOCKED_EXIT_STATUSES:
            self._blocked()
        else:
            if self._clock() - self._started_at >= STABLE_S:
                self._attempts = 0
            log.warning("Prowlarr stopped (exit code %s)", code)
            self._pause_after_failure()
        self._publish()
        self.kick()

    def _pause_after_failure(self) -> None:
        self._retry_at = self._clock() + RETRY_S[min(self._attempts, len(RETRY_S) - 1)]
        self._attempts += 1
        self._set("failed", t(FAILED_TEXT))

    def _blocked(self) -> None:
        log.warning("Windows' application control blocks Prowlarr; not tried again for an hour")
        self._retry_at = self._clock() + BLOCKED_RETRY_S
        self._set("blocked", t(BLOCKED_TEXT))

    async def _await_ready(self, process: Process, local: LocalProwlarr) -> None:
        """Ask /ping until it answers (a first start builds its database first), then until the system
        says our process holds the port: only then it runs and the key may go there."""
        began = self._clock()
        warned = False
        while process.returncode is None and not self._closed:
            if await self._answers(local.base_url):
                held = await asyncio.to_thread(self._owns, process.pid, self._port)
                if self._process is not process:
                    return
                if held is False:  # a program that took the port first answers in its place
                    await self._port_taken()
                    return
                if held is None:
                    if not warned:
                        log.warning("Prowlarr's port can't be checked: the key isn't sent")
                        warned = True
                    await self._sleep(SLOW_POLL_S if self._clock() - began > READY_SLOW_AFTER_S else READY_POLL_S)
                    continue
                self._confirm(True)
                self._set("running")
                self._publish()
                log.info("Prowlarr answers")
                await self._setup_until_done(process)
                return
            slow = self._clock() - began > READY_SLOW_AFTER_S
            await self._sleep(SLOW_POLL_S if slow else READY_POLL_S)

    def _confirm(self, confirmed: bool, why: str = "") -> None:
        """Record whether our process is confirmed to hold the port; a change is said in the log."""
        if confirmed == self._verified:
            return
        self._verified = confirmed
        if confirmed:
            log.info("Prowlarr's own address is confirmed: the API key may go there")
        else:
            log.info("Prowlarr's own address isn't confirmed any more: %s", why)

    async def _setup_until_done(self, process: Process) -> None:
        """The setup after the start; while it says it isn't finished (the site list isn't downloaded
        yet on a first start) again after SETUP_RETRY_S's pauses, for as long as this Prowlarr runs."""
        if self._ready is None:
            return
        attempt = 0
        while True:
            try:
                finished = await self._ready() is not False
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                log.warning("Prowlarr: the setup after its start failed (%s)", type(exc).__name__)
                finished = False
            if finished:
                return
            pause = SETUP_RETRY_S[min(attempt, len(SETUP_RETRY_S) - 1)]
            attempt += 1
            log.info("Prowlarr: the setup isn't finished; trying again in %d min", round(pause / 60))
            await self._sleep(pause)
            if self._process is not process or process.returncode is not None or self._closed:
                return

    async def _port_taken(self) -> None:
        """Something else holds Prowlarr's port: it is ended, and started again on another port."""
        log.warning("Something else holds Prowlarr's port: starting it again on another port")
        self._confirm(False, "something else holds its port")
        self._avoid = self._port
        await self._stop_process()
        self._pause_after_failure()
        self._publish()
        self.kick()

    async def _answers(self, base: str) -> bool:
        return await self._look(base) == "well"

    async def _look(self, base: str) -> str:
        """One /ping (no key is sent): "well" (it says OK), "refused" (nothing to connect to) or
        "odd" (connected, but a slow answer, an error page or something else: it is alive)."""
        try:
            reply = await self._http.get(
                base + "/ping", timeout=httpx.Timeout(5.0, connect=3.0), follow_redirects=False
            )
            payload = reply.json() if reply.status_code == 200 else None
        except (httpx.ConnectError, httpx.ConnectTimeout):
            return "refused"
        except (httpx.HTTPError, httpx.InvalidURL, ValueError):
            return "odd"
        ok = isinstance(payload, dict) and str(payload.get("status", "")).casefold() == "ok"
        return "well" if ok else "odd"

    async def _stop_process(self) -> None:
        process, self._process = self._process, None
        self._confirm(False, "Prowlarr is being stopped")
        for task in (self._waiter, self._watcher):
            if task is not None and task is not asyncio.current_task():
                task.cancel()
        self._waiter = self._watcher = None
        if process is None:
            return
        with contextlib.suppress(ProcessLookupError, OSError):
            process.terminate()
        try:
            await asyncio.wait_for(process.wait(), STOP_WAIT_S)
        except TimeoutError:
            with contextlib.suppress(ProcessLookupError, OSError):
                process.kill()
            with contextlib.suppress(Exception):
                await process.wait()
        (self._folder / PID_FILE).unlink(missing_ok=True)
        log.info("Prowlarr stopped")

    def _set(self, state: str, problem: str = "") -> None:
        self._state = state
        self._problem = problem

    def _publish(self) -> None:
        now = self.status()
        if now != self._last:
            self._last = now
            for listener in tuple(self._listeners):
                with contextlib.suppress(Exception):
                    listener()
