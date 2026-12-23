"""AirGrabber's own FlareSolverr, behind a switch that is off (the owner, 2026-12-18).

FlareSolverr is the helper that solves Cloudflare's "checking your browser" page, so a few more torrent
sites work in AirGrabber's own Prowlarr (app/services/prowlarr_setup.py adds them). It is a 380 MB
download (it carries its own Chrome), so unlike the built-in Prowlarr nothing is fetched until the person
switches it on (`Settings.flaresolverr_on`, Settings › Sources: "More sites"); switching it off ends it,
takes what it added out of Prowlarr and deletes the download again.

It is fetched and run the way the built-in Prowlarr is (app/services/builtin_prowlarr.py: its fetching,
unpacking, port check, process helpers and job object are used as they are): the project's unmodified
release of one pinned version (`FLARESOLVERR_VERSION`, MIT; the SHA-256 and the exact size of each file are
the ones GitHub publishes for the release asset, checked 2026-12-18), from its GitHub releases, one lock, a
download cut off beyond its pinned size, tried again every hour, kept under `<data>/flaresolverr`
(`AppPaths.flaresolverr`), never under `app/` and never in a backup. The Windows x64 and Linux x64 builds
exist; there is no arm64 build (and no 32-bit one): such a PC says it isn't available and the switch stays
greyed out with that reason.

It runs as a child process of the event loop (no thread), without a window, with HOST=127.0.0.1, a
free PORT and LANG=en_US in its environment (it listens nowhere else; Cloudflare's check is shown in the browser's
language and FlareSolverr only knows its English titles, so a Dutch Windows got an unsolved check and no cookies), started with AirGrabber and ended when AirGrabber
stops, with the Chrome it started (`end_tree`: taskkill /T on Windows, the process group elsewhere). A
Windows job object ends it even when AirGrabber is killed; away from Windows a pid file finds a leftover
(`reap_group`). The port is picked before it binds it, so, as for Prowlarr, `running` needs the system to say
that our process, and nothing else, holds the port (`owns_port`); when something else does, it is ended and
started again on another port.

Only while it can do something: not on a PC that only passes the work on (`client_only`), and only while
the Prowlarr is AirGrabber's own (never a Prowlarr the person installed or typed in: `own_prowlarr`). Once
it answers, `ready` runs with its address (prowlarr_setup.attach_flaresolverr gives the Prowlarr a proxy
pointing at it and the Cloudflare sites tagged with it). Off, `removed` takes our proxy and sites out of the
Prowlarr (`Settings.flaresolverr_seeded_set` above 0 says there is something to take out; it is asked again
every CLEAN_RETRY_S while the Prowlarr can't be reached) and the folder is deleted at once.

States (`FlareStatus.state`): off, not_available (this system has no build, this PC only passes work on, or the
Prowlarr isn't AirGrabber's own: `problem` says which), downloading (`done` of `total` bytes), starting,
running, failed (`problem`: one plain line; a fetch is tried again every hour, a program that stopped after
growing pauses).

Logs give states, versions and counts: never a URL, a port, a path, or an exception's text.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import os
import shutil
import signal
import stat
import sys
import time
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Final

import httpx

from app import power
from app.config import in_image
from app.i18n import N_, t
from app.services.builtin_prowlarr import (
    CREATE_NO_WINDOW,
    STOP_WAIT_S,
    Asset,
    Process,
    ProwlarrError,
    ProwlarrFiles,
    Spawn,
    free_port,
    owns_port,
    port_is_free,
    reap_leftover,
)
from app.services.media_tools import BLOCKED_EXIT_STATUSES, BLOCKED_WINERRORS
from app.services.process_job import EndWithUs

if TYPE_CHECKING:
    from app.config import AppPaths
    from app.services.settings import SettingsService

log = logging.getLogger(__name__)

# FlareSolverr v3.5.2 (2026-09-12, MIT). The SHA-256 and size of each file are the ones GitHub publishes for
# the release asset (checked 2026-12-18). Another version: change the version and every hash and size;
# copies holding another version get the new one in its place.
FLARESOLVERR_VERSION = "3.5.2"
RELEASE_URL = f"https://github.com/FlareSolverr/FlareSolverr/releases/download/v{FLARESOLVERR_VERSION}/"
ASSETS: dict[str, Asset] = {
    "windows-x64": Asset(
        "flaresolverr_windows_x64.zip",
        "309abd7c821546325ae6c509b40d969c5e39034be2314d21b3f5e0517feda7a7",
        378,
        "flaresolverr.exe",
        size=378_135_875,
    ),
    "linux-x64": Asset(
        "flaresolverr_linux_x64.tar.gz",
        "84f6df48849b2e1742692841805c4f284118fe4e2798b49d3a78159e89a46a91",
        263,
        "flaresolverr",
        size=262_840_948,
    ),
}
PID_FILE = "flaresolverr.pid"

FETCH_RETRY_S = 3600.0  # a failed fetch, again while AirGrabber runs
POLL_S = 5.0  # how often what should run is compared with what runs
IDLE_POLL_S = 30.0  # …while it is off or can't run (a switch or a change wakes it at once)
RETRY_S = (5.0, 15.0, 60.0, 300.0)  # the pauses between starts of a program that keeps stopping
BLOCKED_RETRY_S = 3600.0  # Windows said no: not again for an hour
STABLE_S = 120.0  # a run this long starts the pauses over
READY_POLL_S = 1.0
READY_SLOW_AFTER_S = 180.0  # then asked every SLOW_POLL_S (the first start unpacks and starts Chrome)
SLOW_POLL_S = 15.0
SETUP_RETRY_S = (60.0, 300.0, 3600.0)  # an unfinished setup is asked again after these, then hourly
RECHECK_S = 24 * 3600.0  # a finished setup is looked at again after this, while it runs (sites that failed)
CLEAN_RETRY_S = 60.0  # a Prowlarr that couldn't be asked to take our sites out: again after this
TREE_WAIT_S = 5.0  # a process group asked to end gets this long before it is killed

NEEDS_MAINS_TEXT = N_("FlareSolverr is fetched once the laptop is plugged in.")
FETCH_FAILED_TEXT = N_("AirGrabber couldn't get FlareSolverr. It tries again by itself.")
BLOCKED_TEXT = N_("Windows' Smart App Control blocks FlareSolverr, so it can't start.")
FAILED_TEXT = N_("FlareSolverr stopped. AirGrabber starts it again by itself.")
NOT_FOR_THIS_PC_TEXT = N_("FlareSolverr isn't available for this computer.")
CLIENT_ONLY_TEXT = N_("This computer leaves the background work to another one.")
IN_IMAGE_TEXT = N_("More sites aren't available in the Docker image yet.")
OWN_PROWLARR_ONLY_TEXT = N_("More sites work only with AirGrabber's own Prowlarr.")

type Ready = Callable[[str], Awaitable[bool | None]]  # False: not finished, ask again later
type Removed = Callable[[], Awaitable[bool]]  # False: not done (the Prowlarr can't be reached), ask later
type KillTree = Callable[[int], Awaitable[None]]


def system_key(*, windows: bool | None = None, machine: str | None = None) -> str | None:
    """`windows-x64` or `linux-x64` for this system, None for one without a build (the project builds
    x64 only: not arm64, not 32-bit)."""
    import platform

    on_windows = sys.platform == "win32" if windows is None else windows
    arch = (machine if machine is not None else platform.machine()).lower()
    if arch not in ("amd64", "x86_64", "x64"):
        return None
    return "windows-x64" if on_windows else "linux-x64"


def flaresolverr_folder(paths: AppPaths) -> Path:
    """`<data>/flaresolverr`, as its real path: a file handed to another program goes that way (the
    Store's Python keeps AppData in a private copy; CLAUDE.md)."""
    return Path(os.path.realpath(paths.flaresolverr))


_SYSTEM: Final = object()


def flaresolverr_files(
    folder: Path,
    http: httpx.AsyncClient,
    *,
    key: str | None | object = _SYSTEM,
    assets: Mapping[str, Asset] = ASSETS,
    base_url: str = RELEASE_URL,
) -> ProwlarrFiles:
    """The release's files (fetched like Prowlarr's: one lock, checksum, size cap, unpacked beside and
    moved into place). `key`: for tests (None: this system has no build)."""
    chosen = system_key() if key is _SYSTEM else key
    return ProwlarrFiles(
        folder,
        http,
        key=chosen if isinstance(chosen, str) else "none",
        assets=assets,
        base_url=base_url,
        version=FLARESOLVERR_VERSION,
        label="FlareSolverr",
    )


# -- its process and what it started -----------------------------------------------------------


async def spawn_group(args: Sequence[str], cwd: Path, env: Mapping[str, str]) -> Process:
    """The program, without a window; away from Windows in a session of its own, so it and its
    Chrome can be ended together."""
    flags = CREATE_NO_WINDOW if sys.platform == "win32" else 0
    return await asyncio.create_subprocess_exec(
        *args,
        cwd=cwd,
        stdin=asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.DEVNULL,
        stderr=asyncio.subprocess.DEVNULL,
        env=dict(env),
        creationflags=flags,
        start_new_session=sys.platform != "win32",
    )


async def end_tree(pid: int) -> None:
    """End the program with everything it started (its Chrome). Windows: taskkill /T /F. Elsewhere the
    process group (it leads one) is asked to end, then killed after TREE_WAIT_S."""
    if sys.platform == "win32":
        try:
            system = Path(os.environ.get("SystemRoot") or r"C:\Windows") / "System32"
            process = await asyncio.create_subprocess_exec(
                str(system / "taskkill.exe"),
                "/PID",
                str(pid),
                "/T",
                "/F",
                stdout=asyncio.subprocess.DEVNULL,
                stderr=asyncio.subprocess.DEVNULL,
                creationflags=CREATE_NO_WINDOW,
                cwd=str(system),
            )
            await asyncio.wait_for(process.wait(), 15.0)
        except (OSError, TimeoutError):
            log.info("FlareSolverr's programs couldn't all be ended by taskkill")
        return
    if pid <= 1:
        return
    with contextlib.suppress(OSError):
        os.killpg(pid, signal.SIGTERM)
    for _ in range(int(TREE_WAIT_S / 0.25)):
        try:
            os.killpg(pid, 0)
        except OSError:  # nothing is left in the group
            return
        await asyncio.sleep(0.25)
    with contextlib.suppress(OSError):
        os.killpg(pid, signal.SIGKILL)


def reap_group(pidfile: Path, program_dir: Path) -> bool:
    """End a FlareSolverr left running by a start that crashed (away from Windows; the job object does
    this there), with its Chrome. True when one was ended."""
    if sys.platform == "win32":
        return False
    try:
        pid = int(pidfile.read_text(encoding="utf-8").strip())
    except (OSError, ValueError):
        return False
    ended = reap_leftover(pidfile, program_dir)
    if ended and pid > 1:
        with contextlib.suppress(OSError):
            os.killpg(pid, signal.SIGKILL)
    return ended


def _program_env(port: int, home: Path) -> dict[str, str]:
    env = dict(os.environ)
    env.update(
        {
            "HOST": "127.0.0.1",  # nothing but this PC can reach it
            "PORT": str(port),
            "LOG_LEVEL": "info",
            "LOG_HTML": "false",
            "HEADLESS": "true",
            # Its browser's language. Cloudflare answers in the browser's language, and FlareSolverr only knows
            # the English titles of its check: with Windows in Dutch the check was never seen as one (no cookies).
            "LANG": "en_US",
        }
    )
    if sys.platform != "win32":
        env.setdefault("HOME", str(home))
    return env


def _remove_tree(folder: Path) -> bool:
    """Delete `folder` (read-only files too). True when it is gone."""

    def writable(function: Callable[[str], object], name: str, _error: BaseException) -> None:
        with contextlib.suppress(OSError):
            os.chmod(name, stat.S_IWRITE)
            function(name)

    shutil.rmtree(folder, onexc=writable)
    return not folder.exists()


@dataclass(frozen=True, slots=True)
class FlareStatus:
    state: str  # see the module's text
    done: int = 0  # `downloading`: bytes so far
    total: int = 0  # …and in all (0 when not known)
    problem: str = ""  # translated: why `failed` / `not_available`, or what it waits for
    megabytes: int = 0  # about what the download is
    sites_added: tuple[str, ...] = ()  # definition names of its sites that are in Prowlarr
    sites_failed: tuple[str, ...] = ()  # …and of those that could not be reached from this PC (tried again)


class BuiltInFlareSolverr:
    def __init__(
        self,
        paths: AppPaths,
        settings: SettingsService,
        http: httpx.AsyncClient,
        *,
        ready: Ready | None = None,
        removed: Removed | None = None,
        own_prowlarr: Callable[[], bool] = lambda: True,
        files: ProwlarrFiles | None = None,
        spawn: Spawn = spawn_group,
        job: EndWithUs | None = None,
        poll_s: float = POLL_S,
        sleep: Callable[[float], Awaitable[object]] = asyncio.sleep,
        clock: Callable[[], float] = time.monotonic,
        free: Callable[[int], bool] = port_is_free,
        pick: Callable[[], int] = free_port,
        owns: Callable[[int, int], bool | None] = owns_port,
        reap: Callable[[Path, Path], bool] = reap_group,
        kill_tree: KillTree = end_tree,
    ) -> None:
        """`ready(url)` runs once it answers (the Prowlarr gets its proxy and sites); `removed()` takes
        them out again; `own_prowlarr()` says the Prowlarr is AirGrabber's own. The rest: for tests."""
        self._settings = settings
        self._http = http
        self._ready = ready
        self._removed = removed
        self._own_prowlarr = own_prowlarr
        self._folder = flaresolverr_folder(paths)
        self._files = files or flaresolverr_files(self._folder, http)
        self._files.on_bytes = self._on_bytes
        self._spawn = spawn
        self._job = job or EndWithUs()
        self._poll_s = poll_s
        self._sleep = sleep
        self._clock = clock
        self._free = free
        self._pick = pick
        self._owns = owns
        self._reap = reap
        self._kill_tree = kill_tree
        self._verified = False  # the system said our process, and nothing else, holds the port
        self._port = 0
        self._avoid: int | None = None  # a port something else answered on: not that one again
        self._process: Process | None = None
        self._watcher: asyncio.Task[None] | None = None
        self._waiter: asyncio.Task[None] | None = None
        self._started_at = 0.0
        self._attempts = 0
        self._retry_at = 0.0
        self._clean_at = 0.0
        self._state = "off"
        self._done = 0
        self._total = 0
        self._problem = ""
        self._closed = False
        self._wake = asyncio.Event()
        self._recheck = asyncio.Event()  # the day is up (or a test says so): the setup looks again
        self._listeners: list[Callable[[], None]] = []
        self._last: FlareStatus | None = None
        self._said_stuck = False
        self._fetching: asyncio.Task[bool] | None = None  # the download, while there is one

    # -- what it is -----------------------------------------------------------------------

    @property
    def available(self) -> bool:
        """This system has a build to run."""
        return self._files.available

    @property
    def url(self) -> str | None:
        """Where it answers, once our process is confirmed to hold the port; None otherwise."""
        return f"http://127.0.0.1:{self._port}" if self._verified and self._port else None

    def status(self) -> FlareStatus:
        current = self._settings.current
        return FlareStatus(
            self._state,
            self._done,
            self._total,
            self._problem,
            self._files.megabytes,
            current.flaresolverr_added,
            current.flaresolverr_failed,
        )

    def unavailable(self) -> str:
        """Why it can't run on this PC now, in words ("" when it can)."""
        if in_image():  # the image has no Chrome libraries yet (the owner's Docker week): never offered
            return t(IN_IMAGE_TEXT)
        if not self._files.available:
            return t(NOT_FOR_THIS_PC_TEXT)
        if self._settings.current.client_only:
            return t(CLIENT_ONLY_TEXT)
        if not self._own_prowlarr():
            return t(OWN_PROWLARR_ONLY_TEXT)
        return ""

    def subscribe(self, listener: Callable[[], None]) -> Callable[[], None]:
        self._listeners.append(listener)

        def unsubscribe() -> None:
            if listener in self._listeners:
                self._listeners.remove(listener)

        return unsubscribe

    async def switch(self, on: bool) -> bool:
        """Switch it on or off (Settings › Sources' "More sites"). False, and nothing stored, when it
        can't be switched on here (`unavailable` says why); off always works."""
        if on and self.unavailable():
            return False
        await self._settings.update(flaresolverr_on=on)
        if not on and self._fetching is not None:
            self._fetching.cancel()  # no more of the 380 MB than has come
        if on:
            self._retry_at = 0.0  # the person asked: no waiting out an earlier failure
            self._attempts = 0
        self.kick()
        return True

    def kick(self) -> None:
        """Look at what should run now rather than at the next poll."""
        self._wake.set()

    # -- the loop -------------------------------------------------------------------------

    async def run(self) -> None:
        """Keep what runs as it should be; does nothing while it is off."""
        while not self._closed:
            try:
                await self._reconcile()
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                log.warning("FlareSolverr: %s", type(exc).__name__)
            self._publish()
            idle = self._state in ("off", "not_available")
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(self._wake.wait(), IDLE_POLL_S if idle else self._poll_s)
            self._wake.clear()

    async def aclose(self) -> None:
        self._closed = True
        await self._stop_process()
        self._job.close()
        self._wake.set()

    async def _reconcile(self) -> None:
        reason = self.unavailable()
        if not self._settings.current.flaresolverr_on:
            await self._stop_process()
            await self._clean_up()
            self._set("not_available" if reason else "off", reason)
            return
        if reason:
            await self._stop_process()
            self._set("not_available", reason)
            return
        if not await asyncio.to_thread(self._files.present):
            await self._stop_process()
            if self._clock() < self._retry_at:
                return
            if power.on_battery():
                self._set("downloading", t(NEEDS_MAINS_TEXT))
                return
            await self._fetch()
            if not await asyncio.to_thread(self._files.present):
                return
        if self._process is not None:
            if self._verified:  # still ours? (a program may have taken the port since)
                process = self._process
                if await asyncio.to_thread(self._owns, process.pid, self._port) is False:
                    await self._port_taken()
            return  # running, or just ended: `_watch` says so
        if self._clock() < self._retry_at:
            return
        await self._start()

    # -- switching off ----------------------------------------------------------------------

    async def _clean_up(self) -> None:
        """Off: what is in the Prowlarr goes (asked again later when it can't be reached), then the
        download (the 380 MB) is deleted whatever the Prowlarr said."""
        current = self._settings.current
        if current.flaresolverr_seeded_set > 0 and self._removed is not None and self._clock() >= self._clean_at:
            try:
                done = await self._removed()
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                log.warning("FlareSolverr: taking its sites out failed (%s)", type(exc).__name__)
                done = False
            if done:
                await self._settings.update(flaresolverr_seeded_set=0, flaresolverr_added=(), flaresolverr_failed=())
                log.info("FlareSolverr: what it added to Prowlarr is taken out")
            else:
                self._clean_at = self._clock() + CLEAN_RETRY_S
        if await asyncio.to_thread(self._folder.exists):
            if await asyncio.to_thread(_remove_tree, self._folder):
                log.info("FlareSolverr's files are deleted")
            elif not self._said_stuck:
                self._said_stuck = True
                log.warning("FlareSolverr's files couldn't all be deleted; tried again later")

    # -- fetching and starting -----------------------------------------------------------------

    async def _fetch(self) -> None:
        self._done = self._total = 0
        self._set("downloading")
        self._publish()
        task = asyncio.ensure_future(self._files.ensure())
        self._fetching = task
        try:
            await asyncio.wait({task})
        except asyncio.CancelledError:  # AirGrabber closes
            task.cancel()
            raise
        finally:
            self._fetching = None
            self._done = self._total = 0
        if task.cancelled():  # switched off meanwhile: the next look cleans up
            return
        error = task.exception()
        if isinstance(error, ProwlarrError):
            self._retry_at = self._clock() + FETCH_RETRY_S
            self._set("failed", t(FETCH_FAILED_TEXT))
        elif error is not None:
            raise error

    def _on_bytes(self, done: int, total: int) -> None:
        self._done = done
        self._total = total
        self._publish()

    async def _start(self) -> None:
        program = self._files.executable()
        if program is None:
            return
        try:
            port = self._choose_port()
            await asyncio.to_thread(self._reap, self._folder / PID_FILE, self._files.app_dir)
            home = self._folder / "home"
            await asyncio.to_thread(home.mkdir, parents=True, exist_ok=True)
            process = await self._spawn((str(program),), self._files.app_dir, _program_env(port, home))
        except OSError as exc:
            if getattr(exc, "winerror", None) in BLOCKED_WINERRORS:
                self._blocked()
            else:
                log.warning("FlareSolverr couldn't start (%s)", type(exc).__name__)
                self._pause_after_failure()
            return
        self._port = port
        self._avoid = None
        self._process = process
        self._verified = False
        self._started_at = self._clock()
        self._job.add(process.pid)
        with contextlib.suppress(OSError):
            await asyncio.to_thread((self._folder / PID_FILE).write_text, str(process.pid), "utf-8")
        self._set("starting")
        self._watcher = asyncio.create_task(self._watch(process), name="flaresolverr-watch")
        self._waiter = asyncio.create_task(self._await_ready(process, port), name="flaresolverr-ready")
        log.info("FlareSolverr started")

    def _choose_port(self) -> int:
        for _ in range(8):
            port = self._pick()
            if port != self._avoid and self._free(port):
                return port
        raise OSError("no free port")

    async def _watch(self, process: Process) -> None:
        code = await process.wait()
        if self._process is not process:
            return  # stopped on purpose
        self._process = None
        self._confirm(False)
        if self._waiter is not None:
            self._waiter.cancel()
        with contextlib.suppress(OSError):
            await self._kill_tree(process.pid)  # what it started goes with it
        (self._folder / PID_FILE).unlink(missing_ok=True)
        if code & 0xFFFFFFFF in BLOCKED_EXIT_STATUSES:
            self._blocked()
        else:
            if self._clock() - self._started_at >= STABLE_S:
                self._attempts = 0
            log.warning("FlareSolverr stopped (exit code %s)", code)
            self._pause_after_failure()
        self._publish()
        self.kick()

    def _pause_after_failure(self) -> None:
        self._retry_at = self._clock() + RETRY_S[min(self._attempts, len(RETRY_S) - 1)]
        self._attempts += 1
        self._set("failed", t(FAILED_TEXT))

    def _blocked(self) -> None:
        log.warning("Windows' application control blocks FlareSolverr; not tried again for an hour")
        self._retry_at = self._clock() + BLOCKED_RETRY_S
        self._set("failed", t(BLOCKED_TEXT))

    async def _await_ready(self, process: Process, port: int) -> None:
        """Ask `/` until it answers (the first start unpacks and starts Chrome), then until the system
        says our process holds the port: only then it runs and the Prowlarr is pointed at it."""
        began = self._clock()
        warned = False
        while process.returncode is None and not self._closed:
            if await self._answers(port):
                held = await asyncio.to_thread(self._owns, process.pid, port)
                if self._process is not process:
                    return
                if held is False:  # a program that took the port first answers in its place
                    await self._port_taken()
                    return
                if held is None:
                    if not warned:
                        log.warning("FlareSolverr's port can't be checked: it isn't used")
                        warned = True
                    await self._sleep(self._ready_pause(began))
                    continue
                self._confirm(True)
                self._set("running")
                self._publish()
                log.info("FlareSolverr answers")
                await self._setup_and_recheck(process, port)
                return
            await self._sleep(self._ready_pause(began))

    def _ready_pause(self, began: float) -> float:
        return SLOW_POLL_S if self._clock() - began > READY_SLOW_AFTER_S else READY_POLL_S

    def _confirm(self, confirmed: bool) -> None:
        if confirmed == self._verified:
            return
        self._verified = confirmed
        log.info("FlareSolverr's own address is %s", "confirmed" if confirmed else "not confirmed any more")

    async def _setup_and_recheck(self, process: Process, port: int) -> None:
        """The setup after the start, then again each RECHECK_S for as long as this FlareSolverr runs (a site
        whose test failed is tried again: `Settings.flaresolverr_failed`)."""
        if self._ready is None:
            return
        while True:
            await self._setup_until_done(process, port)
            self._recheck.clear()
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(self._recheck.wait(), RECHECK_S)
            if self._process is not process or process.returncode is not None or self._closed:
                return

    async def _setup_until_done(self, process: Process, port: int) -> None:
        """The setup after the start; while it says it isn't finished (the Prowlarr isn't up yet) again
        after SETUP_RETRY_S's pauses, for as long as this FlareSolverr runs."""
        if self._ready is None:
            return
        attempt = 0
        while True:
            try:
                finished = await self._ready(f"http://127.0.0.1:{port}") is not False
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                log.warning("FlareSolverr: the setup after its start failed (%s)", type(exc).__name__)
                finished = False
            if finished:
                return
            pause = SETUP_RETRY_S[min(attempt, len(SETUP_RETRY_S) - 1)]
            attempt += 1
            log.info("FlareSolverr: the setup isn't finished; trying again in %d min", round(pause / 60))
            await self._sleep(pause)
            if self._process is not process or process.returncode is not None or self._closed:
                return

    async def _port_taken(self) -> None:
        """Something else holds its port: it is ended, and started again on another port."""
        log.warning("Something else holds FlareSolverr's port: starting it again on another port")
        self._confirm(False)
        self._avoid = self._port
        await self._stop_process()
        self._pause_after_failure()
        self._retry_at = self._clock()  # another port needs no pause
        self._publish()
        self.kick()

    async def _answers(self, port: int) -> bool:
        try:
            reply = await self._http.get(
                f"http://127.0.0.1:{port}/",
                timeout=httpx.Timeout(5.0, connect=3.0),
                follow_redirects=False,
            )
            payload = reply.json() if reply.status_code == 200 else None
        except (httpx.HTTPError, httpx.InvalidURL, ValueError):
            return False
        return isinstance(payload, dict) and "flaresolverr" in str(payload.get("msg", "")).casefold()

    async def _stop_process(self) -> None:
        process, self._process = self._process, None
        self._confirm(False)
        for task in (self._waiter, self._watcher):
            if task is not None and task is not asyncio.current_task():
                task.cancel()
        self._waiter = self._watcher = None
        if process is None:
            return
        with contextlib.suppress(Exception):
            await self._kill_tree(process.pid)  # it and its Chrome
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
        log.info("FlareSolverr stopped")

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


__all__ = [
    "ASSETS",
    "FLARESOLVERR_VERSION",
    "BuiltInFlareSolverr",
    "FlareStatus",
    "flaresolverr_files",
    "flaresolverr_folder",
    "system_key",
]

