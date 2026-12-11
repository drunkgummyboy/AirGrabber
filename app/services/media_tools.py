"""The video tools (ffmpeg, ffprobe and yt-dlp) come with AirGrabber (the owner, 2026-11-21).

install.ps1 gets them during the install (`main.py --fetch-tools`, `fetch_once`); a copy that
lacks them (one updated from before, or an install whose fetch failed) fetches them once in the
background after its start (`MediaTools.run`, spawned from the main window), trying again every
RETRY_AFTER_S while it runs, and at the next start. When they are there, nothing happens.

They live in `AppPaths.forge / "tools"` (never under `app/`): `yt-dlp.exe`, and `ffmpeg/bin/`
(ffmpeg.exe, ffprobe.exe) with `ffmpeg/build.txt` naming the build. Away from Windows (the Docker
image) ffmpeg and ffprobe come with the system (the image's own, pinned when it is built:
`ffmpeg_bin`), and only yt-dlp, which goes stale fast, is fetched there: its Linux build, checked
the same way. Each comes from its published HTTPS source on GitHub: yt-dlp's own releases, kept
only when it matches its published SHA-256 sum (INTEGRATION.md D12), and ffmpeg as one pinned
release build (FFMPEG_BUILD: gyan.dev's static "essentials" build of a numbered FFmpeg release,
from its GitHub mirror), kept only when it matches the SHA-256 written here. A pinned file never
changes, so Windows' Smart App Control can come to know it; a nightly build (what 3.30 and before
fetched, a new file every day) it never knows, and blocks. A copy holding another build gets this
one in its place (the old one is used until then). MediaForge's trailers
(app/forge/clients/trailers.py), its video check (app/forge/core/file_check.py), the phone-sized
copies and the Cast streams use them. The trailers' fetch is this one: one lock per tools folder
keeps two from fetching at once.

Windows' application control (Smart App Control, App Control for Business) may still refuse to
start them: whoever starts one tells `note_start_error` / `note_exit`, and from then on, for this
run, they count as blocked (`blocked()`): nothing starts them again, so Windows doesn't keep
saying so, and the features that need them say BLOCKED_TEXT (the window's status bar and the
`video_tools_blocked` notice say it once, `when_blocked`). A new build put in place tries again.

While a fetch runs, its progress and, after a failure, why are kept per tools folder
(`fraction`, `problem`, `when_changed`), whoever started it.

Logs never give a URL, a path or an exception's text.
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
import os
import platform
import shutil
import stat
import sys
import zipfile
from collections.abc import Awaitable, Callable
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING

import httpx

from app import power
from app.health import RECORD
from app import APP_NAME, __version__
from app.i18n import N_, t

if TYPE_CHECKING:
    from app.config import AppPaths

log = logging.getLogger(__name__)

TOOLS_FOLDER = "tools"  # under AppPaths.forge
WINDOWS = sys.platform == "win32"  # where ffmpeg is fetched too (tests switch it)
# The programs' file names, here only (Windows' have .exe; the Docker image's none).
_SUFFIX = ".exe" if WINDOWS else ""
FFMPEG = "ffmpeg" + _SUFFIX
FFPROBE = "ffprobe" + _SUFFIX
YTDLP = "yt-dlp" + _SUFFIX
_YTDLP_LATEST = "https://github.com/yt-dlp/yt-dlp/releases/latest/download/"
SYSTEM_BIN = Path("/usr/bin")  # where the image's ffmpeg is when nothing on PATH says otherwise


def ytdlp_asset(*, windows: bool, machine: str) -> str:
    """yt-dlp's release file for this system: Windows', or the Linux build (x86-64 / ARM)."""
    if windows:
        return "yt-dlp.exe"
    if machine.lower() in ("aarch64", "arm64"):
        return "yt-dlp_linux_aarch64"
    return "yt-dlp_linux"


YTDLP_URL = _YTDLP_LATEST + ytdlp_asset(windows=WINDOWS, machine=platform.machine())
YTDLP_SUMS_URL = "https://github.com/yt-dlp/yt-dlp/releases/latest/download/SHA2-256SUMS"
# ffmpeg 9.1, gyan.dev's "essentials" build (static: ffmpeg.exe and ffprobe.exe, no DLLs; with
# libx265, NVENC, AMF, Quick Sync through libvpl, AAC and MP4), from gyan.dev's GitHub mirror. Its
# SHA-256 is the one gyan.dev and GitHub both publish for it (checked 2026-11-30). Another build:
# change all three, and the copies holding this one get the new one in its place.
FFMPEG_BUILD = "9.1-essentials"
FFMPEG_URL = (
    "https://github.com/GyanD/codexffmpeg/releases/download/9.1/ffmpeg-9.1-essentials_build.zip"
)
FFMPEG_SHA256 = "b9bbbb3acece000cbeec994f856649354e52c773807841e78908374b24d658fd"
BUILD_FILE = "build.txt"  # in the ffmpeg folder: which build is there
CHUNK = 1024 * 1024
# MediaForge waited up to 60 s per read for the tools (the shared client's own is 10 s).
TOOL_TIMEOUT = httpx.Timeout(10.0, connect=5.0, read=60.0)
RETRY_AFTER_S = 3600.0  # a failed background fetch, again while AirGrabber runs

# What the phone's features say while the tools aren't there (cast_stream.py, copies.py).
TOOLS_COMING_TEXT = N_(
    "AirGrabber is still getting its video tools (ffmpeg) for this PC, so try again in a few "
    "minutes."
)
TOOLS_ON_BATTERY_TEXT = N_("The video tools are fetched once the laptop is plugged in.")
TOOLS_NOT_YET_TEXT = N_(
    "AirGrabber couldn't get its video tools (ffmpeg) for this PC yet and tries again by itself, "
    "so try again later."
)

FETCH_FAILED_TEXT = N_("The download failed.")

BLOCKED_TEXT = N_(
    "Windows' Smart App Control blocks AirGrabber's video tools (ffmpeg), so video details, "
    "trailers, phone-sized copies and cast sound are off."
)
# How Windows' application control refuses a program: at its start (OSError.winerror:
# ERROR_SYSTEM_INTEGRITY_POLICY_VIOLATION, ERROR_ACCESS_DISABLED_BY_POLICY), or, for a DLL it
# loads, as the exit status (STATUS_SYSTEM_INTEGRITY_POLICY_VIOLATION, STATUS_INVALID_IMAGE_HASH,
# STATUS_ACCESS_DISABLED_BY_POLICY_*).
BLOCKED_WINERRORS = frozenset({4551, 1260})
BLOCKED_EXIT_STATUSES = frozenset(
    {0xC0E90002, 0xC0000428, 0xC0000361, 0xC0000362, 0xC0000363, 0xC0000364}
)

type Progress = Callable[[str, float], None]


class ToolInstallError(Exception):
    """yt-dlp or ffmpeg couldn't be downloaded or didn't match its published checksum (its text
    is translated and names no address)."""


# -- blocked by Windows (this run) -------------------------------------------------------------

_blocked = False
_block_listeners: list[Callable[[], object]] = []


def blocked() -> bool:
    """Windows' application control refused a video tool this run: nothing starts them again."""
    return _blocked


def note_start_error(exc: BaseException) -> bool:
    """A tool couldn't start: True when it was Windows' application control (then blocked)."""
    code = getattr(exc, "winerror", None)
    if isinstance(exc, OSError) and code in BLOCKED_WINERRORS:
        _mark(f"start refused, {code}")
        return True
    return False


def note_exit(code: int | None) -> bool:
    """A tool ended with `code`: True when that was Windows refusing one of its DLLs."""
    if not code:
        return False
    status = code & 0xFFFFFFFF
    if status in BLOCKED_EXIT_STATUSES:
        _mark(f"exit status 0x{status:08X}")
        return True
    return False


def when_blocked(listener: Callable[[], object]) -> Callable[[], None]:
    """`listener()` once they count as blocked (at once when they do already); the result
    stops it."""
    _block_listeners.append(listener)
    if _blocked:
        _call(listener)

    def stop() -> None:
        if listener in _block_listeners:
            _block_listeners.remove(listener)

    return stop


def clear_block() -> None:
    """A new build is in place (and tests): they may be tried again."""
    global _blocked
    _blocked = False


def _mark(kind: str) -> None:
    global _blocked
    if _blocked:
        return
    _blocked = True
    # The kind only: never the program's path.
    log.warning("Video tools: Windows' application control blocks them (%s); not tried again", kind)
    for listener in list(_block_listeners):
        _call(listener)


def _call(listener: Callable[[], object]) -> None:
    try:
        listener()
    except Exception as exc:
        log.warning("Video tools: a block listener failed (%s)", type(exc).__name__)


def tools_folder(paths: AppPaths) -> Path:
    return paths.forge / TOOLS_FOLDER


def ffmpeg_bin(tools: Path) -> Path:
    """ffmpeg's bin folder (FFMPEG, FFPROBE): in a tools folder on Windows, else the system's
    (the folder of the ffmpeg on PATH; SYSTEM_BIN when there is none)."""
    if WINDOWS:
        return tools / "ffmpeg" / "bin"
    found = shutil.which(FFMPEG)
    return Path(found).parent if found else SYSTEM_BIN


def sha256_for(sums_text: str, filename: str) -> str | None:
    for line in sums_text.splitlines():
        parts = line.split()
        if len(parts) == 2 and parts[1].lstrip("*") == filename:
            return parts[0].lower()
    return None


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(CHUNK), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _extract_bin(zip_path: Path, target: Path) -> None:
    """Keep only <top>/bin/* from the ffmpeg build (not ffplay, which nothing here uses)."""
    with zipfile.ZipFile(zip_path) as z:
        for info in z.infolist():
            parts = PurePosixPath(info.filename).parts
            if len(parts) != 3 or parts[1] != "bin" or info.is_dir():
                continue
            if parts[2].lower().startswith("ffplay"):
                continue
            target.mkdir(parents=True, exist_ok=True)
            part = target / f"{parts[2]}.part"  # a start cut short leaves no half a program
            with z.open(info) as src, part.open("wb") as dst:
                shutil.copyfileobj(src, dst)
            os.replace(part, target / parts[2])


def _build_in(folder: Path) -> str | None:
    """The build an ffmpeg folder holds (None: none named; 3.30 and before wrote none)."""
    try:
        return (folder / BUILD_FILE).read_text(encoding="utf-8").strip()
    except OSError:
        return None


def _put_in_place(new: Path, folder: Path) -> None:
    """The new ffmpeg folder where the old one was; the old one only goes once the new one is
    there. Raises OSError (the old one in use: it stays)."""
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


def _make_runnable(path: Path) -> None:
    """The fetched yt-dlp, runnable by its owner (Linux: a download is never executable)."""
    path.chmod(path.stat().st_mode | stat.S_IXUSR | stat.S_IRUSR)


# One lock per tools folder (and loop): the trailers' fetch and the background one never at once.
_LOCKS: dict[str, tuple[asyncio.AbstractEventLoop, asyncio.Lock]] = {}


def _key(folder: Path) -> str:
    return os.path.normcase(os.path.abspath(folder))


def _lock_for(folder: Path) -> asyncio.Lock:
    loop = asyncio.get_running_loop()
    for key in [key for key, (old, _lock) in _LOCKS.items() if old.is_closed()]:
        del _LOCKS[key]  # a closed loop's (tests run many) is let go
    held = _LOCKS.get(_key(folder))
    if held is None or held[0] is not loop:
        held = _LOCKS[_key(folder)] = (loop, asyncio.Lock())
    return held[1]


# Per tools folder: how far the file being fetched is, why the last fetch failed, who wants to hear.
_FRACTIONS: dict[str, float] = {}
_PROBLEMS: dict[str, str] = {}
_CHANGE_LISTENERS: dict[str, list[Callable[[], object]]] = {}


def _changed(folder: Path) -> None:
    for listener in list(_CHANGE_LISTENERS.get(_key(folder), ())):
        _call(listener)


def _quiet(_step: str, _fraction: float) -> None:
    pass


class MediaTools:
    def __init__(
        self,
        tools_dir: Path,
        http: httpx.AsyncClient,
        *,
        ytdlp_url: str = YTDLP_URL,
        ytdlp_sums_url: str = YTDLP_SUMS_URL,
        ffmpeg_url: str = FFMPEG_URL,
        ffmpeg_sha256: str = FFMPEG_SHA256,
        ffmpeg_build: str = FFMPEG_BUILD,
        retry_after_s: float = RETRY_AFTER_S,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        """`tools_dir`: `AppPaths.forge / "tools"`. The rest: for tests."""
        self._tools = tools_dir
        self._http = http
        self._urls = (ytdlp_url, ytdlp_sums_url)
        self._ffmpeg = (ffmpeg_url, ffmpeg_sha256.lower(), ffmpeg_build)
        self._retry_after_s = retry_after_s
        self._sleep = sleep
        self._failed = False  # the last background try failed (until the next one)
        self._listeners: list[Callable[[], Awaitable[None]]] = []

    @property
    def tools_dir(self) -> Path:
        return self._tools

    @property
    def ytdlp(self) -> Path:
        return self._tools / YTDLP

    @property
    def ffmpeg_bin(self) -> Path:
        return ffmpeg_bin(self._tools)

    def present(self) -> bool:
        """yt-dlp, ffmpeg and ffprobe are all there (whichever ffmpeg build)."""
        return self.ytdlp.is_file() and self._ffmpeg_there()

    def _ffmpeg_there(self) -> bool:
        return (self.ffmpeg_bin / FFMPEG).is_file() and (self.ffmpeg_bin / FFPROBE).is_file()

    def _ffmpeg_current(self) -> bool:
        """ffmpeg is this release's build (away from Windows: the system's, always)."""
        if not WINDOWS:
            return True
        return self._ffmpeg_there() and _build_in(self._tools / "ffmpeg") == self._ffmpeg[2]

    def complete(self) -> bool:
        """Present, with this release's ffmpeg build: nothing to fetch."""
        return self.ytdlp.is_file() and self._ffmpeg_current()

    @property
    def busy(self) -> bool:
        """Being fetched right now (here, or by the trailers' fetch)."""
        held = _LOCKS.get(_key(self._tools))
        return held is not None and held[1].locked()

    @property
    def fraction(self) -> float | None:
        """How far the file being fetched now is (each file counts from 0); None: not fetching,
        or not known yet."""
        return _FRACTIONS.get(_key(self._tools))

    @property
    def problem(self) -> str | None:
        """Why the last fetch failed (translated); None once one succeeds or starts."""
        return _PROBLEMS.get(_key(self._tools))

    def when_changed(self, listener: Callable[[], object]) -> Callable[[], None]:
        """`listener()` when a fetch of this folder starts, moves or ends; the result stops it."""
        listeners = _CHANGE_LISTENERS.setdefault(_key(self._tools), [])
        listeners.append(listener)

        def stop() -> None:
            if listener in listeners:
                listeners.remove(listener)

        return stop

    def missing_text(self) -> str:
        """What a feature that needs them says while they aren't there, or Windows blocks them
        (translated)."""
        if blocked():
            return t(BLOCKED_TEXT)
        if power.on_battery() and not self.busy:
            return t(TOOLS_ON_BATTERY_TEXT)
        return t(TOOLS_NOT_YET_TEXT if self._failed and not self.busy else TOOLS_COMING_TEXT)

    def when_blocked(self, listener: Callable[[], object]) -> Callable[[], None]:
        """`when_blocked` (this run's, whichever copy of the tools noticed)."""
        return when_blocked(listener)

    def when_fetched(self, listener: Callable[[], Awaitable[None]]) -> None:
        """`listener()` once the background fetch (`run`) finds them there after they were
        missing (whoever fetched them)."""
        self._listeners.append(listener)

    # -- fetching ----------------------------------------------------------------------------

    async def ensure(self, on_progress: Progress = _quiet) -> bool:
        """Fetch what isn't there (yt-dlp; ffmpeg, or this release's build of it): True when
        this call fetched something. Raises ToolInstallError (nothing half-fetched left; an
        older ffmpeg build stays until the new one is in its place)."""
        async with _lock_for(self._tools):
            if await asyncio.to_thread(self.complete):
                on_progress("done", 1.0)
                return False
            key = _key(self._tools)
            _PROBLEMS.pop(key, None)
            _changed(self._tools)

            def moved(step: str, fraction: float) -> None:
                _FRACTIONS[key] = fraction
                _changed(self._tools)
                on_progress(step, fraction)

            try:
                await self._install(moved)
            except ToolInstallError as exc:
                _PROBLEMS[key] = str(exc)
                raise
            except Exception:  # a full disk and the like
                _PROBLEMS[key] = t(FETCH_FAILED_TEXT)
                raise
            finally:
                _FRACTIONS.pop(key, None)
                # Told once the lock is free again, so `busy` is already False.
                asyncio.get_running_loop().call_soon(_changed, self._tools)
            on_progress("done", 1.0)
            return True

    async def run(self) -> None:
        """After AirGrabber's start (spawned on the loop): fetch them when they're missing (or
        ffmpeg is another build); a failure tries again every RETRY_AFTER_S while AirGrabber
        runs. Never raises."""
        if await asyncio.to_thread(self.complete):
            return
        if await asyncio.to_thread(self.present):
            log.info("Video tools: another ffmpeg build is there, fetching this release's")
        else:
            log.info("Video tools missing: fetching them")
        while True:
            await power.wait_for_mains(self._sleep)  # a big fetch: not on battery
            try:
                with RECORD.loop_run("media-tools"):
                    await self.ensure()
            except ToolInstallError:  # its own warning said why, without the address
                self._failed = True
            except Exception as exc:  # the type only: a message could hold a path
                log.warning("Video tools: fetching failed (%s)", type(exc).__name__)
                self._failed = True
            else:
                self._failed = False
                log.info("Video tools are there")
                await self._tell()
                return
            log.info("Video tools: trying again in %.0f min", self._retry_after_s / 60)
            await self._sleep(self._retry_after_s)

    async def _tell(self) -> None:
        for listener in list(self._listeners):
            try:
                await listener()
            except Exception as exc:
                log.warning("Video tools: a listener failed (%s)", type(exc).__name__)

    async def _download(self, url: str, dest: Path, step: str, on_progress: Progress) -> None:
        async with self._http.stream("GET", url, timeout=TOOL_TIMEOUT) as resp:
            if resp.status_code != 200:
                raise ToolInstallError(
                    t("{step}: download failed (HTTP {status})", step=step, status=resp.status_code)
                )
            try:
                total = int(resp.headers.get("content-length", "0"))
            except ValueError:
                total = 0
            done = 0
            with dest.open("wb") as f:
                async for chunk in resp.aiter_bytes(CHUNK):
                    f.write(chunk)
                    done += len(chunk)
                    if total:
                        on_progress(step, min(done / total, 0.99))

    async def _sums(self, url: str, step: str) -> str:
        resp = await self._http.get(url, timeout=TOOL_TIMEOUT)
        if resp.status_code != 200:
            raise ToolInstallError(
                t("{step}: checksum list unavailable (HTTP {status})", step=step, status=resp.status_code)
            )
        return resp.text

    async def _fetch_verified(
        self, url: str, sums_url: str, dest: Path, step: str, on_progress: Progress
    ) -> None:
        name = url.rsplit("/", 1)[-1]
        expected = sha256_for(await self._sums(sums_url, step), name)
        if expected is None:
            raise ToolInstallError(t("{step}: no published checksum for {name}", step=step, name=name))
        await self._fetch_pinned(url, expected, dest, step, on_progress)

    async def _fetch_pinned(
        self, url: str, expected: str, dest: Path, step: str, on_progress: Progress
    ) -> None:
        part = dest.with_name(dest.name + ".part")
        try:
            await self._download(url, part, step, on_progress)
            if await asyncio.to_thread(_sha256, part) != expected:
                raise ToolInstallError(t("{step}: the download doesn't match its checksum", step=step))
            os.replace(part, dest)
        finally:
            part.unlink(missing_ok=True)

    async def _install(self, on_progress: Progress) -> None:
        ytdlp_url, ytdlp_sums = self._urls
        self._tools.mkdir(parents=True, exist_ok=True)
        fetched_ytdlp = False
        new = self._tools / "ffmpeg.new"
        try:
            try:
                if not await asyncio.to_thread(self.ytdlp.is_file):
                    await self._fetch_verified(
                        ytdlp_url, ytdlp_sums, self.ytdlp, "yt-dlp", on_progress
                    )
                    fetched_ytdlp = True
                    if not WINDOWS:
                        await asyncio.to_thread(_make_runnable, self.ytdlp)
                if not WINDOWS:
                    if not await asyncio.to_thread(self.present):  # ffmpeg is the system's
                        raise ToolInstallError(t("ffmpeg isn't installed on this system."))
                    log.info("Video tools fetched")
                    return
                if not await asyncio.to_thread(self._ffmpeg_current):
                    await self._install_ffmpeg(new, on_progress)
            except httpx.HTTPError as exc:
                # Never the exception's text: it may hold the address.
                log.warning("Video tools: download failed (%s)", type(exc).__name__)
                raise ToolInstallError(t("Download failed: could not reach GitHub.")) from None
        except ToolInstallError:
            log.warning("Video tools couldn't be fetched")
            if fetched_ytdlp and not await asyncio.to_thread(self._ffmpeg_there):
                self.ytdlp.unlink(missing_ok=True)  # a first fetch leaves nothing half there
            shutil.rmtree(new, ignore_errors=True)  # an older ffmpeg build stays
            raise
        log.info("Video tools fetched")

    async def _install_ffmpeg(self, new: Path, on_progress: Progress) -> None:
        """This release's ffmpeg build into `ffmpeg/`, in place of whatever was there."""
        url, sha256, build = self._ffmpeg
        await asyncio.to_thread(shutil.rmtree, new, True)  # a start cut short
        zip_path = self._tools / "ffmpeg.zip"
        try:
            await self._fetch_pinned(url, sha256, zip_path, "ffmpeg", on_progress)
            await asyncio.to_thread(_extract_bin, zip_path, new / "bin")
        finally:
            zip_path.unlink(missing_ok=True)
        if not ((new / "bin" / FFMPEG).is_file() and (new / "bin" / FFPROBE).is_file()):
            raise ToolInstallError(t("ffmpeg: the download doesn't hold ffmpeg and ffprobe."))
        await asyncio.to_thread((new / BUILD_FILE).write_text, build + "\n", "utf-8")
        try:
            await asyncio.to_thread(_put_in_place, new, self._tools / "ffmpeg")
        except OSError as exc:  # the type only: its text holds the path
            log.warning("Video tools: the older ffmpeg couldn't be replaced (%s)", type(exc).__name__)
            raise ToolInstallError(
                t("ffmpeg: the older copy is in use, so it's replaced later.")
            ) from None
        clear_block()  # a new build: worth a try again


async def fetch_once(paths: AppPaths, *, http: httpx.AsyncClient | None = None) -> int:
    """`main.py --fetch-tools` (install.ps1): fetch them unless they are there. 0 when they are
    there now, 1 when they couldn't be fetched (the app tries again after its start). Never
    raises."""
    client = http or httpx.AsyncClient(
        timeout=httpx.Timeout(10.0, connect=5.0),
        follow_redirects=True,  # GitHub's latest/download links redirect
        headers={"User-Agent": f"{APP_NAME}/{__version__}"},
    )
    try:
        await MediaTools(tools_folder(paths), client).ensure()
    except ToolInstallError:
        return 1
    except Exception as exc:  # the type only: a message could hold a path
        log.warning("Video tools: fetching failed (%s)", type(exc).__name__)
        return 1
    finally:
        if http is None:
            await client.aclose()
    return 0
