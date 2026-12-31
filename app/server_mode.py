"""AirGrabber without a window: `main.py --server` (docs/docker/2026-11-22-server-design.md, 1).

All the work a start with the window runs (app/services/background.py), MediaForge's watching and
moving, the update check, and the phone connection: the only way in. No Tk, no tray. What a window
would have said goes to `services.notices` (the phone's `GET /v1/events`).

It ends when:
- it is asked to (Ctrl+C, `docker stop`'s SIGTERM): `End.QUIT`;
- a plain start of AirGrabber asks for the window: `End.WINDOW`. It leaves without answering, so
  that start waits for it to close and then runs as the window (app/single_instance.py's
  `show_running`);
- a right-click or "Open with" request was handed over: `End.FORGE`. main.py starts the window
  hidden, which then takes the request from the mailbox;
- an update was made ready: `End.RESTART`, at RESTART_HOUR local time (nobody is watching then),
  after which main.py installs it and starts the server again.

In the Docker image two things more: the phone connection is switched on at every start (off is the
default elsewhere, but there it is the only way in: without it no device could ever pair, or come
back after someone switched it off), and ALIVE_FILE is touched while the server answers devices,
which is all docker/Dockerfile's HEALTHCHECK looks at.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable
from datetime import datetime, timedelta
from enum import StrEnum
from functools import partial
from pathlib import Path
from typing import TYPE_CHECKING, Any, Protocol

from app import update_guard
from app.config import in_image
from app.services import open_with
from app.services.background import Spawn, start_background
from app.services.download_again import StuckSwaps
from app.services.updates import UpdateError

if TYPE_CHECKING:
    from app.forge.services import ForgeServices
    from app.services import Services
    from app.services.program_guard import CaughtProgram

log = logging.getLogger(__name__)

FORGE_START_DELAY_S = 15.0  # MediaForge starts a while after the rest, as with the window
REQUEST_POLL_S = 0.5  # how often a second start's requests are looked for
UPDATE_FIRST_S = 60.0  # the first update check, once the start has settled
UPDATE_EVERY_S = 12 * 3600.0  # a server runs for weeks: checked again this often
RESTART_HOUR = 4  # a ready update is installed at this hour, local time
PLAYER_POLL_S = 60.0  # a player open at that hour: looked at again this often, until the hour ends
INSTALL_DIR = Path(__file__).resolve().parents[1]
# The image's HEALTHCHECK looks at this file's age (docker/Dockerfile). In memory (a container's
# /dev/shm always is): a file in the data folder would keep a NAS's disks from sleeping.
ALIVE_FILE = Path("/dev/shm/airgrabber-alive")
ALIVE_EVERY_S = 30.0


class End(StrEnum):
    QUIT = "quit"
    WINDOW = "window"  # a plain start asked for the window: it runs once this one is gone
    FORGE = "forge"  # a hand-over arrived: start the window hidden, it takes it
    RESTART = "restart"  # an update is ready: install it and start again


class StartRequests(Protocol):
    """What a second start asks (app/single_instance.py's InstanceLock)."""

    def show_requested(self) -> bool: ...

    def forge_requested(self) -> bool: ...


def seconds_until(now: datetime, hour: int) -> float:
    """Seconds from `now` (local time) to the next `hour`:00 (tomorrow's when it has passed)."""
    target = now.replace(hour=hour, minute=0, second=0, microsecond=0)
    if target <= now:
        target += timedelta(days=1)
    return (target - now).total_seconds()


class ServerMode:
    """One run without a window. `spawn`: app.ui.tasks.spawn (logs a failure); `clock`: local
    time (tests move it); the delays are for tests."""

    def __init__(
        self,
        services: Services,
        requests: StartRequests,
        spawn: Spawn,
        *,
        clock: Callable[[], datetime] = datetime.now,
        forge_delay_s: float = FORGE_START_DELAY_S,
        poll_s: float = REQUEST_POLL_S,
        update_first_s: float = UPDATE_FIRST_S,
        update_every_s: float = UPDATE_EVERY_S,
        restart_hour: int = RESTART_HOUR,
        player_open: Callable[[], bool] | None = None,
        player_poll_s: float = PLAYER_POLL_S,
        alive_file: Path = ALIVE_FILE,
        alive_every_s: float = ALIVE_EVERY_S,
    ) -> None:
        self._services = services
        self._requests = requests
        self._spawn = spawn
        self._clock = clock
        self._forge_delay_s = forge_delay_s
        self._poll_s = poll_s
        self._update_first_s = update_first_s
        self._update_every_s = update_every_s
        self._restart_hour = restart_hour
        # A standalone player from this folder (app/player_host/running.py): never swapped under it.
        self._player_open = player_open or (lambda: update_guard.player_open(INSTALL_DIR))
        self._player_poll_s = player_poll_s
        self._alive_file = alive_file
        self._alive_every_s = alive_every_s
        self._stopped = asyncio.Event()
        self._end = End.QUIT
        self._told_versions: set[str] = set()  # "update available" once per version

    @property
    def end(self) -> End:
        return self._end

    def stop(self, end: End = End.QUIT) -> None:
        """End the run (the first reason given wins). Safe from a signal handler on the loop."""
        if not self._stopped.is_set():
            self._end = end
            self._stopped.set()

    async def run(self) -> End:
        """Start everything, then wait until `stop`. Returns why it ended."""
        services = self._services
        services.phone.run_mode = "server"
        # Once, as the window's status bar says it at its start.
        went_back = services.updates.take_went_back()
        if went_back is not None:
            services.notices.post_went_back(went_back)
        # What this start repaired in a damaged database (app/db_guard.py), once.
        services.db_safety.post_repaired(services.db_safety.take_repair())
        # Windows' "Installed apps" shows this version, as after the window's start.
        self._spawn(services.updates.register_install(), name="installed-apps-entry")
        # Explorer's "Open with" Beam, as Settings says: with the desktop app no window starts, so the server
        # writes it (nothing away from Windows, nor in a test copy; a registration of another copy stays).
        self._spawn(
            open_with.apply(services.settings.current.open_with_player), name="open-with"
        )
        if in_image():
            if not services.settings.current.phone_connection_on:
                await services.settings.update(phone_connection_on=True)  # the only way in
                log.info("The phone connection is on: it is the only way in here")
            self._spawn(self._show_alive(), name="alive")
        start_background(services, self._spawn)
        unsubscribe_caught = services.program_guard.subscribe(self._program_caught)
        # Downloads that stopped moving: swapped for the next best release, as the window does.
        swaps = StuckSwaps(
            services.download_status,
            services.downloads,
            services.download_again,
            hours=lambda: services.settings.current.stuck_swap_hours,
            told=lambda entry: services.notice_ids.post_entry("stuck_swapped", entry),
            gave_up=lambda entry: services.notice_ids.post_entry("stuck_given_up", entry),
            watch=services.stuck_watch,
        )
        swaps.start()
        # The desktop app on this PC may stop or restart a Windows PC's hidden server (the
        # owner's choice: it is the one AirGrabber icon); elsewhere attach offers nothing.
        services.server_control.attach(
            lambda restart: self.stop(End.RESTART if restart else End.QUIT)
        )
        self._spawn(self._start_forge(), name="forge-start")
        self._spawn(self._set_up_prowlarr(), name="prowlarr-setup")
        self._spawn(self._check_updates(), name="update-check")
        self._spawn(self._watch_requests(), name="start-requests")
        log.info("AirGrabber runs without a window")
        await self._stopped.wait()
        unsubscribe_caught()
        services.server_control.detach()
        await swaps.aclose()
        log.info("Leaving the server mode (%s)", self._end.value)
        return self._end

    async def _show_alive(self) -> None:
        """The image's sign of life: ALIVE_FILE touched while devices can connect. A loop that
        hangs, or a phone server that couldn't start, lets it grow old."""
        while True:
            running = self._services.phone.running
            if running:
                try:
                    self._alive_file.touch()
                except OSError as exc:
                    log.warning("No sign of life for the health check (%s)", type(exc).__name__)
                    return
            await asyncio.sleep(self._alive_every_s if running else min(2.0, self._alive_every_s))

    async def _start_forge(self) -> None:
        self._services.forge.when_ready(self._forge_ready)
        await asyncio.sleep(self._forge_delay_s)
        await self._services.forge.start()

    def _forge_ready(self, forge: ForgeServices) -> None:
        """MediaForge's notifications (a run's summary, files waiting) become notices: no
        window, no tray to show them."""
        notices = self._services.notices

        def notify(title: str, text: str) -> None:
            notices.post("forge", title=title, text=text)

        forge.auto.notify = notify

    def _program_caught(self, caught: CaughtProgram) -> None:
        """A magnet's download held a program and was removed (app/services/program_guard.py,
        which logs it): a notice says so, and it is downloaded again without that release (as
        the window does)."""
        self._services.notices.post_program_caught(caught)
        if caught.entry is not None:
            self._services.download_again.entry(caught.entry, avoid=caught.avoid)

    async def _set_up_prowlarr(self) -> None:
        """As the window's start: a Prowlarr on this PC connected when none is set (its own
        log lines), and what it did told as the status bar does."""
        result = await self._services.prowlarr_setup.run()
        self._services.notices.post_prowlarr_setup(result)

    async def _watch_requests(self) -> None:
        while not self._stopped.is_set():
            if self._requests.show_requested():
                log.info("A start of AirGrabber asked for the window")
                self.stop(End.WINDOW)
                return
            if self._requests.forge_requested():
                log.info("A request was handed over: the window takes it")
                self.stop(End.FORGE)
                return
            await asyncio.sleep(self._poll_s)

    async def _check_updates(self) -> None:
        await asyncio.sleep(self._update_first_s)
        while True:
            if await self._check_once():
                await self._wait_for_the_night()
                self.stop(End.RESTART)
                return
            await asyncio.sleep(self._update_every_s)

    async def _wait_for_the_night(self) -> None:
        """Until `restart_hour`:00. A player still open then (someone watches a film): looked at
        every `player_poll_s` until that hour has passed, then the next night."""
        while True:
            when = seconds_until(self._clock(), self._restart_hour)
            log.info("The update is installed in %.0f minutes", when / 60)
            await asyncio.sleep(when)
            while self._player_open() and self._clock().hour == self._restart_hour:
                await asyncio.sleep(self._player_poll_s)
            if not self._player_open():
                return
            log.info("A player is still open: the update waits for the next night")

    async def _check_once(self) -> bool:
        """One check. True once an update is ready to install (staged)."""
        services = self._services
        try:
            info = await services.updates.check()
        except UpdateError as exc:
            log.info("Update check: %s", exc)
            return False
        if not info.available:
            return False
        if info.installable and services.settings.current.auto_update:
            try:
                version = await services.updates.stage()
            except UpdateError as exc:
                log.warning("Downloading the update failed: %s", exc)
                return False
            services.notices.post("update_ready", version=version)
            return True
        if info.latest not in self._told_versions:
            self._told_versions.add(info.latest)
            # In the Docker image: "update the container" (a new image is pulled, never installed
            # from here); elsewhere this copy can't install it itself (a development copy).
            services.notices.post("update_available", version=info.latest, container=in_image())
        return False


def stop_on_signals(loop: asyncio.AbstractEventLoop, server: ServerMode) -> Callable[[], Any]:
    """Ctrl+C (and SIGTERM where there is one: `docker stop`) end the run cleanly. Returns a
    function that puts the old handlers back."""
    import signal

    names = ("SIGINT", "SIGTERM", "SIGBREAK")
    numbers = [getattr(signal, name) for name in names if hasattr(signal, name)]
    restore: list[Callable[[], object]] = []

    def stop_soon(*_args: object) -> None:
        loop.call_soon_threadsafe(server.stop)

    for number in numbers:
        try:
            loop.add_signal_handler(number, server.stop)
        except (NotImplementedError, RuntimeError):  # Windows' loops have none
            try:
                old = signal.signal(number, stop_soon)
            except (OSError, ValueError):  # not the main thread, or not this system's
                continue
            restore.append(partial(signal.signal, number, old))
        else:
            restore.append(partial(loop.remove_signal_handler, number))

    def put_back() -> None:
        for undo in restore:
            undo()

    return put_back
