"""The desktop app comes with AirGrabber on Windows (stage 5, docs/docker/2026-11-30-one-pc-install-design.md).

Which version: the installed release's `app/desktop_release.json` (`version`, `file`, `size`, `sha256`). Without
that file (every release until the desktop app ships) nothing here does anything. With it:

- **fetching** (`ensure`): the `desktop-app` GitHub release's file, streamed into `<install>\\.update-desktop` with
  its size capped and its SHA-256 checked, unpacked there (paths checked), `version.txt` and the `ready` marker
  written last (app/desktop_install.py swaps it in). An update that names a desktop version not on the PC fetches
  it before it is staged (`fetch_for_update`), so a release without the window never lands without its app;
- **the loop** (`run`, in app/services/background.py's list): every CHECK_EVERY_S, while the app is closed (its
  mutex): two starts of the version in place that never reached the server's hello put the version before back
  and skip it; the wanted version goes in place (from `.update-desktop`, or back from `.previous-desktop`);
  a version missing is fetched (again after RETRY_AFTER_S when that failed). Every RESTART_POLL_S: the app's
  Restart (`<data>\\desktop-restart`): swapped if one waits, then `desktop\\AirGrabber.exe` started (`--background`
  when its window was closed; nothing from the file but that one true / false), the file removed;
- **the registry**: `HKCU\\Software\\AirGrabber` `DesktopApp` (REG_SZ, the exe's full path: Explorer's hand-over
  helper reads it, and the phone server listens on 127.0.0.1 for it, this_pc.py) and `ServerStart` (the
  server's start command line, server_control's `start_command`: the desktop app's only way to start the
  server, since hello never sends one), written when the exe is there and they differ;
- **hello's `desktop_update`**: `{"version", "ready": true}` while a version waits for the app's Restart.

While the old window is chosen (`files.window_chosen`, the way back) versions are still fetched and swapped
in, but nothing opens the app: no `desktop_update`, no Restart, `DesktopApp` removed (`ServerStart` stays:
the app's own icon uses it to open the window).

Only on Windows, never in the Docker image or a development copy. Logs give versions only: never a URL, a path or
an exception's text.
"""

from __future__ import annotations

import asyncio
import hashlib
import io
import json
import logging
import re
import shutil
import subprocess
import sys
import time
import zipfile
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING, Any

import httpx

from app import power
from app.health import RECORD
from app import desktop_install as files
from app.config import in_image, store_python
from app.i18n import t
from app import identity
from app.update_guard import is_development_copy, remove_tree

if TYPE_CHECKING:
    from app.config import AppPaths

log = logging.getLogger(__name__)

RELEASE_FILE = ("app", "desktop_release.json")  # in the install folder and in an update's archive
RELEASE_URL = "https://github.com/drunkgummyboy/AirGrabber/releases/download/desktop-app/"
MAX_BYTES = 400 * 1024 * 1024
CHUNK = 1024 * 1024
TIMEOUT = httpx.Timeout(10.0, connect=5.0, read=60.0)
FIRST_S = 20.0  # after a start, once it has settled
CHECK_EVERY_S = 60.0
RESTART_POLL_S = 2.0  # the app waits on this to come back after its Restart
RETRY_AFTER_S = 3600.0
BACKGROUND_FLAG = "--background"
REGISTRY_KEY = rf"Software\{identity.NAMES.folder}"  # under HKEY_CURRENT_USER
DESKTOP_APP_VALUE = "DesktopApp"
SERVER_START_VALUE = "ServerStart"
_FILE_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,99}\.zip$")
_VERSION = re.compile(r"^\d+(\.\d+){1,3}$")
_SHA256 = re.compile(r"^[0-9a-f]{64}$")


class DesktopFetchError(Exception):
    """The desktop app couldn't be fetched; the message is fit for the UI."""


@dataclass(frozen=True, slots=True)
class DesktopRelease:
    version: str
    file: str
    size: int
    sha256: str


def parse_release(text: str) -> DesktopRelease | None:
    """`desktop_release.json`'s content, checked; None when it isn't one."""
    try:
        data = json.loads(text)
    except ValueError:
        return None
    if not isinstance(data, dict):
        return None
    version, file, size, sha = (data.get(k) for k in ("version", "file", "size", "sha256"))
    if not (isinstance(version, str) and _VERSION.match(version)):
        return None
    if not (isinstance(file, str) and _FILE_NAME.match(file)):
        return None
    if not (isinstance(size, int) and not isinstance(size, bool) and 0 < size <= MAX_BYTES):
        return None
    if not (isinstance(sha, str) and _SHA256.match(sha.lower())):
        return None
    return DesktopRelease(version, file, size, sha.lower())


def installed_release(install_dir: Path) -> DesktopRelease | None:
    if identity.TEST_COPY:  # its desktop app is put there by hand: never fetched over
        return None
    try:
        text = install_dir.joinpath(*RELEASE_FILE).read_text(encoding="utf-8")
    except OSError:
        return None
    return parse_release(text)


def release_in_archive(data: bytes) -> DesktopRelease | None:
    """The desktop release an update's GitHub archive names (`<top>/app/desktop_release.json`)."""
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            for info in archive.infolist():
                parts = PurePosixPath(info.filename).parts
                if tuple(parts[1:]) == RELEASE_FILE:
                    return parse_release(archive.read(info).decode("utf-8", errors="replace"))
    except (zipfile.BadZipFile, OSError):
        return None
    return None


def supported(install_dir: Path) -> bool:
    """Windows, not the Docker image, not a development copy, not the Microsoft Store's Python (the
    app can't connect there, so the old window stays)."""
    if sys.platform != "win32" or in_image() or store_python():
        return False
    return not is_development_copy(install_dir)


def start_line(command: dict[str, Any]) -> str:
    """server_control's start command as one Windows command line."""
    return subprocess.list2cmdline([command["program"], *command["arguments"]])


class DesktopAppService:
    def __init__(
        self,
        http: httpx.AsyncClient,
        install_dir: Path,
        data_dir: Path,
        *,
        server_start: Callable[[], dict[str, Any]],
        running: Callable[[Path], bool] = files.is_running,
        start: Callable[[list[str], Path], None] | None = None,
        write_registry: Callable[[str, str], None] | None = None,
        read_registry: Callable[[str], str | None] | None = None,
        delete_registry: Callable[[str], None] | None = None,
        enabled: bool | None = None,
        marks: bool | None = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        """`server_start`: server_control's `start_command` (app/services/phone/server_control.py), for
        the registry's `ServerStart` only. `enabled`: fetching, swapping and Restart (not in a
        development copy); `marks`: the registry's two values while `desktop\\AirGrabber.exe` is there
        (Windows outside the image, a development copy too: the owner tries the desktop app from it)."""
        self._http = http
        self._dir = install_dir
        self._data = data_dir
        self._server_start = server_start
        self._running = running
        self._start = start or files.start_detached
        self._write_registry = write_registry or _write_registry
        self._read_registry = read_registry or _read_registry
        self._delete_registry = delete_registry
        self._enabled = supported(install_dir) if enabled is None else enabled
        self._marks = (sys.platform == "win32" and not in_image()) if marks is None else marks
        # Told when `DesktopApp` was just set (the phone server then listens on 127.0.0.1 and
        # writes this-pc.json at once: PhoneService.desktop_app_marked).
        self.on_marked: Callable[[], Awaitable[None]] | None = None
        self._clock = clock
        self._failed_at: float | None = None
        self._lock = asyncio.Lock()

    # -- what others ask ---------------------------------------------------------------------------

    def release_version(self) -> str | None:
        """The desktop app version this release names (`desktop_release.json`), or None where it
        names none (a development folder, the test copy): `GET /v1/devices`' `update_waiting`."""
        release = installed_release(self._dir)
        return release.version if release is not None else None

    def hello(self) -> dict[str, Any] | None:
        """Hello's `desktop_update`: the version waiting for the app's Restart; None otherwise."""
        if not self._enabled or files.window_chosen(self._dir):
            return None
        staged = files.staged_version(self._dir)
        if staged is None or staged == files.installed_version(self._dir):
            return None
        return {"version": staged, "ready": True}

    async def fetch_for_update(self, archive: bytes) -> None:
        """Before an update is staged: the desktop version it names, fetched when the PC lacks it.
        Raises DesktopFetchError (the update then isn't staged, and is tried again later)."""
        if not self._enabled:
            return
        release = release_in_archive(archive)
        if release is not None:
            await self.ensure(release)

    async def install_now(self) -> int:
        """`main.py --fetch-desktop` (install.ps1): the version this release names, in place now
        (the app isn't running during the install). 0 when it is there (or none is named), 1
        when it couldn't be fetched. Never raises."""
        if not self._enabled:
            return 0
        release = installed_release(self._dir)
        if release is None:
            return 0
        try:
            await self.ensure(release)
        except DesktopFetchError:
            return 1
        except Exception as exc:
            log.warning("The desktop app couldn't be fetched (%s)", type(exc).__name__)
            return 1
        await asyncio.to_thread(self._put_in_place, release)
        await self._mark()
        return 0 if files.installed_version(self._dir) == release.version else 1

    # -- the loop --------------------------------------------------------------------------------

    async def run(self) -> None:
        """While AirGrabber runs (app/services/background.py). The registry first, at once: the
        phone server reads it to know the desktop app is here (a first start of an install, or a
        development copy, has nothing set yet)."""
        await self.mark_now()
        if not self._enabled:
            return
        await asyncio.sleep(FIRST_S)
        next_check = 0.0
        while True:
            try:
                if self._clock() >= next_check:
                    next_check = self._clock() + CHECK_EVERY_S
                    with RECORD.loop_run("desktop-app"):
                        await self.check()
                await self.restart_if_asked()
            except Exception as exc:  # the type only: a message could hold a path
                log.warning("The desktop app's check failed (%s)", type(exc).__name__)
            await asyncio.sleep(RESTART_POLL_S)

    async def check(self) -> None:
        """One pass: a version that never got going goes back; the wanted one goes in place or
        is fetched; the registry follows."""
        release = installed_release(self._dir)
        if release is None:
            await self._mark()  # a desktop app put there by hand (or by install.ps1) still counts
            return
        await asyncio.to_thread(self._go_back_if_failing)
        await asyncio.to_thread(self._put_in_place, release)
        if self._wants_fetch(release) and not power.on_battery():  # a big fetch
            try:
                await self.ensure(release)
            except DesktopFetchError:
                self._failed_at = self._clock()
            else:
                await asyncio.to_thread(self._put_in_place, release)
        await self._mark()

    async def restart_if_asked(self) -> bool:
        """The app's Restart: once it has closed, what waits is swapped in and it starts again."""
        window = files.restart_asked(self._data)
        if window is None or self._running(self._dir):
            return False
        if files.window_chosen(self._dir):
            files.restart_done(self._data)
            return False
        await asyncio.to_thread(files.swap_in, self._dir, running=False)
        files.restart_done(self._data)
        if not files.present(self._dir):
            return False
        arguments = [] if window else [BACKGROUND_FLAG]
        try:
            self._start([str(files.exe(self._dir)), *arguments], self._dir / files.DESKTOP_DIR)
        except OSError as exc:
            log.warning("The desktop app couldn't be started again (%s)", type(exc).__name__)
            return False
        log.info("The desktop app was started again after its Restart")
        return True

    # -- the steps -------------------------------------------------------------------------------

    def _go_back_if_failing(self) -> None:
        version = files.installed_version(self._dir)
        if version is None or self._running(self._dir):
            return
        if files.failed_starts(self._data, version) < files.MAX_FAILED_STARTS:
            return
        if files.previous_version(self._dir) is None:  # the first app here: the window again
            log.warning("The desktop app %s never got going: no version before", version)
            files.fall_back_to_window(self._dir, self._data, version)
            return
        files.skip(self._dir, version)
        files.forget_starts(self._data)
        back = files.change_back(self._dir, running=False)
        log.warning("The desktop app %s never got going: %s", version, back or "not put back")

    def _put_in_place(self, release: DesktopRelease) -> None:
        if self._running(self._dir) or files.installed_version(self._dir) == release.version:
            return
        if files.skipped_version(self._dir) == release.version:
            return
        if files.staged_version(self._dir) == release.version:
            files.swap_in(self._dir, running=False)
        elif files.previous_version(self._dir) == release.version:
            files.change_back(self._dir, running=False)

    def _wants_fetch(self, release: DesktopRelease) -> bool:
        if release.version in (
            files.installed_version(self._dir),
            files.staged_version(self._dir),
            files.previous_version(self._dir),
            files.skipped_version(self._dir),
        ):
            return False
        return self._failed_at is None or self._clock() - self._failed_at >= RETRY_AFTER_S

    async def ensure(self, release: DesktopRelease) -> None:
        """`release` on this PC: in place, waiting, or the version before; else fetched into
        `.update-desktop`. Raises DesktopFetchError."""
        async with self._lock:
            if release.version in (
                files.installed_version(self._dir),
                files.staged_version(self._dir),
                files.previous_version(self._dir),
            ):
                return
            staging = self._dir / files.STAGING_DIR
            await asyncio.to_thread(remove_tree, staging)
            try:
                await asyncio.to_thread(staging.mkdir, parents=True, exist_ok=True)
                part = staging / "download.part"
                digest = await self._download(release, part)
                if digest != release.sha256:
                    raise DesktopFetchError(t("The AirGrabber app's download doesn't match its checksum."))
                await asyncio.to_thread(_unpack, part, staging, release.version)
            except DesktopFetchError:
                await asyncio.to_thread(remove_tree, staging)
                raise
            except (OSError, zipfile.BadZipFile) as exc:
                await asyncio.to_thread(remove_tree, staging)
                log.warning("The desktop app couldn't be unpacked (%s)", type(exc).__name__)
                raise DesktopFetchError(t("The AirGrabber app couldn't be unpacked.")) from exc
            log.info("The desktop app %s is ready", release.version)

    async def _download(self, release: DesktopRelease, part: Path) -> str:
        digest = hashlib.sha256()
        done = 0
        try:
            async with self._http.stream("GET", RELEASE_URL + release.file, timeout=TIMEOUT) as resp:
                if resp.status_code != 200:
                    log.warning("The desktop app's download: HTTP %s", resp.status_code)
                    raise DesktopFetchError(
                        t("The AirGrabber app couldn't be downloaded (HTTP {status}).", status=resp.status_code)
                    )
                with part.open("wb") as out:
                    async for chunk in resp.aiter_bytes(CHUNK):
                        done += len(chunk)
                        if done > release.size:
                            raise DesktopFetchError(t("The AirGrabber app's download is too large."))
                        digest.update(chunk)
                        out.write(chunk)
        except httpx.HTTPError as exc:
            log.warning("The desktop app's download failed (%s)", type(exc).__name__)
            raise DesktopFetchError(t("The AirGrabber app couldn't be downloaded.")) from exc
        if done != release.size:
            raise DesktopFetchError(t("The AirGrabber app's download was cut short."))
        return digest.hexdigest()

    async def mark_now(self) -> None:
        """`DesktopApp` and `ServerStart` as they should be (where this copy marks at all)."""
        if self._marks:
            await self._mark()

    async def _mark(self) -> None:
        """`DesktopApp` and `ServerStart` as they should be, while the exe is there; a `DesktopApp`
        just set is told to `on_marked`."""
        if not files.present(self._dir):
            return
        newly = False
        wanted = {
            DESKTOP_APP_VALUE: str(files.exe(self._dir)),
            SERVER_START_VALUE: start_line(self._server_start()),
        }
        if files.window_chosen(self._dir):
            del wanted[DESKTOP_APP_VALUE]
            await asyncio.to_thread(
                files.forget_app_mark, self._dir, read=self._read_registry, delete=self._delete_registry
            )
        for name, value in wanted.items():
            try:
                if await asyncio.to_thread(self._read_registry, name) != value:
                    await asyncio.to_thread(self._write_registry, name, value)
                    log.info("The registry's %s was set for the desktop app", name)
                    newly = newly or name == DESKTOP_APP_VALUE
            except OSError as exc:
                log.warning("The registry's %s couldn't be set (%s)", name, type(exc).__name__)
        if newly and self.on_marked is not None:
            await self.on_marked()


async def fetch_once(paths: AppPaths, install_dir: Path, *, http: httpx.AsyncClient | None = None) -> int:
    """`main.py --fetch-desktop` (install.ps1). 0 when the desktop app this release names is in
    place (or it names none), 1 when not. Never raises."""
    from app import APP_NAME, __version__
    from app.services.phone.server_control import start_command

    client = http or httpx.AsyncClient(
        timeout=TIMEOUT,
        follow_redirects=True,  # release downloads redirect to GitHub's file host
        headers={"User-Agent": f"{APP_NAME}/{__version__}"},
    )
    try:
        service = DesktopAppService(
            client, install_dir, paths.root, server_start=lambda: start_command(install_dir)
        )
        return await service.install_now()
    finally:
        if http is None:
            await client.aclose()


def _unpack(part: Path, staging: Path, version: str) -> None:
    """The zip into `staging/new` (its single top folder dropped when AirGrabber.exe is under
    one), `version.txt`, then the `ready` marker last. Raises OSError / BadZipFile /
    DesktopFetchError."""
    new = staging / files.NEW_DIR
    root = new.resolve()
    with zipfile.ZipFile(part) as archive:
        names = [PurePosixPath(info.filename).parts for info in archive.infolist()]
        tops = {parts[0] for parts in names if parts}
        strip = 0 if (files.EXE_NAME,) in names else 1
        if strip and (len(tops) != 1 or (next(iter(tops)), files.EXE_NAME) not in names):
            raise DesktopFetchError(t("The AirGrabber app's download has an unexpected layout."))
        for info, parts in zip(archive.infolist(), names, strict=True):
            inner = parts[strip:]
            if not inner:
                continue
            destination = root.joinpath(*inner).resolve()
            if ".." in inner or not destination.is_relative_to(root):
                raise DesktopFetchError(t("The AirGrabber app's download contains unsafe paths."))
            if info.is_dir():
                destination.mkdir(parents=True, exist_ok=True)
                continue
            destination.parent.mkdir(parents=True, exist_ok=True)
            with archive.open(info) as source, destination.open("wb") as out:
                shutil.copyfileobj(source, out)
    part.unlink(missing_ok=True)
    (new / files.VERSION_FILE).write_text(version, encoding="utf-8")
    (staging / files.READY_FILE).write_text(version, encoding="utf-8")


def _read_registry(name: str) -> str | None:
    if sys.platform != "win32":
        return None
    import winreg

    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, REGISTRY_KEY) as handle:
            value, _kind = winreg.QueryValueEx(handle, name)
    except FileNotFoundError:
        return None
    return value if isinstance(value, str) else None


def _write_registry(name: str, value: str) -> None:
    if sys.platform != "win32":
        return
    import winreg

    with winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, REGISTRY_KEY, 0, winreg.KEY_SET_VALUE) as handle:
        winreg.SetValueEx(handle, name, 0, winreg.REG_SZ, value)
