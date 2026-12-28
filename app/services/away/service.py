"""Use it away from home: AirGrabber on the person's own Tailscale network (the owner, 2026-12-09;
the plan is the notes folder's 2026-12-09-away-builtin-pc.md, the wire shape contract part 38).

AirGrabber runs its own small helper (helpers/away, Tailscale's tsnet, userspace networking: no
driver, no service, no admin rights, no firewall rule) as a subprocess and speaks JSON lines to it
(protocol.py). The helper is one more device of the person's own account; their phone, signed in to
the same account, reaches this PC's phone connection through it. It is fetched like the video tools
(helper.py) and runs only while `away_on` and the phone connection run. It hands each connection to
the phone server's ingress door (`PhoneServer.start_ingress`) behind a PROXY line, so a remote phone
is never taken for the PC itself.

Sign-in is Tailscale's own page: the helper reports a link, AirGrabber's pages open it (a click by
the person), and Tailscale offers Google, Microsoft, Apple, GitHub or a passkey: no password of
ours. A node key lasts 180 days; then the state is `expired` and the page asks to sign in again.

States (`AwayStatus.state`): off, needs_phone_connection, unavailable (no helper for this system,
or none published yet), getting_helper, starting, needs_login, running, expired, blocked (Windows'
application control refused the helper), failed (it stopped; started again with growing pauses).

When Windows refuses the helper (`blocked`) the card may offer Tailscale's own signed app as the last
resort (tailscale_app.py; only on the person's click, never any change to a Windows protection):
installed with winget, the person signs in there, and its address is then this PC's (`fallback`).

Logs give states and counts only: never an address, a link, a name or an account.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import os
import sys
import time
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING, Protocol

import httpx

from app.i18n import N_, t
from app.services.away.helper import HelperError, HelperFetcher, available, system_key
from app.services.away.protocol import Event, command, parse_event
from app.services.away.tailscale_app import TailscaleApp

if TYPE_CHECKING:
    from app.config import AppPaths
    from app.services.settings import SettingsService

log = logging.getLogger(__name__)

NEEDS_PHONE_TEXT = N_(
    "Turn on the phone connection first: away from home works through it."
)
UNAVAILABLE_TEXT = N_("Away from home isn't ready in this version yet.")
BLOCKED_TEXT = N_(
    "Windows' Smart App Control blocks AirGrabber's connection helper, so away from home is off."
)
FALLBACK_FAILED_TEXT = N_("That didn't work. Try again in a moment.")
FAILED_TEXT = N_("The connection helper stopped. AirGrabber starts it again by itself.")

POLL_S = 3.0  # how often what should run is compared with what runs
RETRY_S = (5.0, 15.0, 60.0, 300.0)  # the pauses between starts of a helper that keeps stopping
BLOCKED_RETRY_S = 3600.0  # Windows said no: not again for an hour
APP_CHECK_S = 10.0  # how often Tailscale's app is asked for its address while the helper is blocked
STOP_WAIT_S = 3.0
BLOCKED_WINERRORS = frozenset({4551, 1260})  # as media_tools.py: application control's refusals
CREATE_NO_WINDOW = 0x08000000

type State = str  # see the module's text


class Process(Protocol):
    """What the service needs of the helper's process (`asyncio.subprocess.Process` is one)."""

    stdin: asyncio.StreamWriter | None
    stdout: asyncio.StreamReader | None

    @property
    def returncode(self) -> int | None: ...

    async def wait(self) -> int: ...

    def kill(self) -> None: ...


type Spawn = Callable[[Sequence[str], Mapping[str, str]], Awaitable[Process]]
type Ingress = Callable[[], Awaitable[Mapping[int, int] | None]]


async def spawn_process(args: Sequence[str], env: Mapping[str, str]) -> Process:
    if sys.platform == "win32":
        return await asyncio.create_subprocess_exec(
            *args,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
            env=dict(env),
            creationflags=CREATE_NO_WINDOW,
        )
    return await asyncio.create_subprocess_exec(
        *args,
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.DEVNULL,
        env=dict(env),
    )


@dataclass(frozen=True, slots=True)
class Fallback:
    """Tailscale's own app, offered only while Windows blocks the helper (contract part 38).
    `state`: none · offer (not installed: the install button) · installing · needs_signin (installed,
    the person signs in there) · running (its address is this PC's). `firewall`: none · offer (the
    scoped rule's button) · asking (Windows' question is open) · done. `problem`: the last attempt's
    plain sentence."""

    state: str = "none"
    firewall: str = "none"
    problem: str | None = None


@dataclass(frozen=True, slots=True)
class AwayStatus:
    state: State
    signed_in: bool = False  # signed in to Tailscale at some point (until sign-out)
    connected: bool = False  # a phone came through it once
    hosts: tuple[str, ...] = ()  # this PC's tailnet addresses, while running
    login_url: str = ""  # Tailscale's sign-in page, while needs_login / expired
    account: str = ""  # the account's name, while running (only ever shown, never logged)
    expires: int = 0  # when the sign-in lapses (unix seconds, 0: not known)
    progress: float | None = None  # while getting_helper
    problem: str | None = None  # translated, for blocked / failed / unavailable / needs_phone
    fallback: Fallback = Fallback()


class AwayService:
    def __init__(
        self,
        settings: SettingsService,
        paths: AppPaths,
        http: httpx.AsyncClient,
        *,
        ingress: Ingress,
        changed: Callable[[], None] = lambda: None,
        spawn: Spawn = spawn_process,
        fetcher: HelperFetcher | None = None,
        app: TailscaleApp | None = None,
        key: str | None = None,
        poll_s: float = POLL_S,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        """`ingress`: the phone server's door while it runs ({tailnet port: local port}, None
        while it doesn't), `changed`: told when `status()` is another. The rest: for tests."""
        self._settings = settings
        self._paths = paths
        self._ingress = ingress
        self._changed = changed
        self._spawn = spawn
        self._key = key if key is not None else system_key()
        self._fetcher = fetcher or HelperFetcher(paths, http, key=self._key)
        self._poll_s = poll_s
        self._clock = clock
        self._wake = asyncio.Event()
        self._process: Process | None = None
        self._reader: asyncio.Task[None] | None = None
        self._forwards: dict[int, int] = {}
        self._stopping = False
        self._failures = 0
        self._retry_at = 0.0
        self._closed = False
        self._login_url = ""
        self._hosts: tuple[str, ...] = ()
        self._account = ""
        self._expires = 0
        self._progress: float | None = None
        self._state: State = "off"
        self._problem: str | None = None
        self._last: AwayStatus | None = None
        self._app = app if app is not None else TailscaleApp()
        self._via_app = False  # Tailscale's own app is the way in (the helper is blocked)
        self._app_hosts: tuple[str, ...] = ()
        self._app_installed = False
        self._app_next = 0.0
        self._ports = ""  # the phone server's port(s), as the firewall rule names them
        self._busy = ""  # "installing" / "asking": a click's work is going on
        self._fallback_problem: str | None = None
        self._jobs: set[asyncio.Task[None]] = set()
        self._listeners: list[Callable[[], None]] = []

    # -- what the pages ask -------------------------------------------------------------------

    def shown(self) -> bool:
        """The page may offer it (a helper for this system, published or already here)."""
        return available(self._paths, key=self._key)

    def status(self) -> AwayStatus:
        current = self._settings.current
        return AwayStatus(
            state=self._state,
            signed_in=current.away_signed_in,
            connected=current.away_connected,
            hosts=self.hosts(),
            login_url=self._login_url if self._state in ("needs_login", "expired") else "",
            account=self._account if self._state == "running" else "",
            expires=self._expires if self._state == "running" else 0,
            progress=self._progress if self._state == "getting_helper" else None,
            problem=self._problem,
            fallback=self._fallback(),
        )

    def _fallback(self) -> Fallback:
        if not (self._state == "blocked" or self._via_app) or not self._app.possible():
            return Fallback()
        if self._busy == "installing":
            state = "installing"
        elif self._via_app:
            state = "running"
        elif self._app_installed:
            state = "needs_signin"
        else:
            state = "offer"
        if self._settings.current.away_firewall and self._settings.current.away_firewall == self._ports:
            rule = "done"
        elif self._busy == "asking":
            rule = "asking"
        elif self._via_app or self._app_installed:
            rule = "offer"
        else:
            rule = "none"
        return Fallback(state, rule, self._fallback_problem)

    def subscribe(self, listener: Callable[[], None]) -> Callable[[], None]:
        """Call `listener` (on the loop) whenever the status moved; returns the way to stop."""
        self._listeners.append(listener)

        def unsubscribe() -> None:
            if listener in self._listeners:
                self._listeners.remove(listener)

        return unsubscribe

    def hosts(self) -> tuple[str, ...]:
        """This PC's tailnet addresses for the pairing code and hello (empty unless running):
        the helper's, or Tailscale's own app's when that is the way in."""
        if self._via_app:
            return self._app_hosts
        return self._hosts if self._state == "running" else ()

    async def switch(self, on: bool) -> None:
        """Turn it on (the helper is fetched and started) or off (it stops; the sign-in stays)."""
        await self._settings.update(away_on=on)
        if not on:
            self._drop_rule()
        self.kick()

    async def sign_in(self) -> None:
        """A new sign-in link (after a sign-out or an expiry), starting it when it isn't on."""
        if not self._settings.current.away_on:
            await self._settings.update(away_on=True)
        elif self._process is not None:
            await self._send("login")
        self.kick()

    async def sign_out(self) -> None:
        """Leave the person's Tailscale account and turn it off; the next switch-on asks again."""
        if self._process is not None:
            await self._send("logout")
            await asyncio.sleep(0.2)
        await self._settings.update(away_on=False, away_signed_in=False)
        self._login_url = ""
        self._drop_rule()
        self.kick()

    async def install_app(self) -> None:
        """The fallback's install button (only while the helper is blocked): Tailscale's app with
        winget; Windows asks its question; the person then signs in in that app."""
        if self._busy or self._state != "blocked" or not self._app.possible():
            return
        self._busy = "installing"
        self._fallback_problem = None
        self._publish()
        self._job(self._install_app())

    async def allow_firewall(self) -> None:
        """The fallback's firewall button: one inbound rule for the phone port from the tailnet's
        addresses only; Windows asks first."""
        if self._busy or not (self._state == "blocked" or self._via_app):
            return
        forwards = await self._ingress()
        if not forwards:
            return
        self._busy = "asking"
        self._fallback_problem = None
        self._publish()
        self._job(self._make_rule(sorted(forwards)))

    def _drop_rule(self) -> None:
        """Away is off: our firewall rule goes too (Windows asks first); if that is declined it
        stays, and is tried again the next time."""
        if self._settings.current.away_firewall and self._app.possible():
            self._job(self._remove_rule())

    async def _remove_rule(self) -> None:
        try:
            if await self._app.remove_rule() is None:
                await self._settings.update(away_firewall="")
        except Exception as exc:
            log.warning("Away from home: removing the firewall rule failed (%s)", type(exc).__name__)

    def _job(self, work: Awaitable[None]) -> None:
        task = asyncio.ensure_future(work)
        self._jobs.add(task)
        task.add_done_callback(self._jobs.discard)

    async def wait_jobs(self) -> None:
        """Wait for what a click started (tests)."""
        while self._jobs:
            await asyncio.gather(*self._jobs, return_exceptions=True)
            await asyncio.sleep(0)  # one that just ended leaves the list now, not never

    async def _install_app(self) -> None:
        try:
            self._fallback_problem = await self._app.install()
        except Exception as exc:
            log.warning("Away from home: installing Tailscale's app failed (%s)", type(exc).__name__)
            self._fallback_problem = t(FALLBACK_FAILED_TEXT)
        finally:
            self._busy = ""
            self._app_next = 0.0  # look at the app at once
        self.kick()
        self._publish()

    async def _make_rule(self, ports: list[int]) -> None:
        try:
            self._fallback_problem = await self._app.allow_ports(ports)
            if self._fallback_problem is None:
                await self._settings.update(away_firewall=",".join(str(p) for p in sorted(ports)))
        except Exception as exc:
            log.warning("Away from home: the firewall rule failed (%s)", type(exc).__name__)
            self._fallback_problem = t(FALLBACK_FAILED_TEXT)
        finally:
            self._busy = ""
        self._publish()

    async def _look_at_app(self) -> None:
        """While the helper is blocked: is Tailscale's app there, and does it have an address?"""
        if not self._app.possible() or self._clock() < self._app_next:
            return
        self._app_next = self._clock() + APP_CHECK_S
        self._app_installed = self._app.installed()
        self._app_hosts = await self._app.addresses() if self._app_installed else ()
        if self._app_hosts and not self._via_app:
            self._via_app = True
            self._set("running")
            log.info("Away from home: running through Tailscale's own app")
        elif not self._app_hosts and self._via_app:
            self._via_app = False
            self._set("blocked", t(BLOCKED_TEXT))

    def kick(self) -> None:
        """Look at what should run now rather than at the next poll."""
        self._wake.set()

    # -- the loop -----------------------------------------------------------------------------

    async def run(self) -> None:
        """Keep what runs as it should be; does nothing while it is off."""
        while not self._closed:
            try:
                await self._reconcile()
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                log.warning("Away from home: %s", type(exc).__name__)
            self._publish()
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(self._wake.wait(), self._poll_s)
            self._wake.clear()

    async def aclose(self) -> None:
        self._closed = True
        await self._stop_process()
        for job in tuple(self._jobs):
            job.cancel()
        await asyncio.gather(*self._jobs, return_exceptions=True)
        self._wake.set()

    async def _reconcile(self) -> None:
        current = self._settings.current
        if not current.away_on or current.client_only:
            await self._stop_process()
            self._via_app = False
            self._app_hosts = ()
            self._set("off")
            return
        if not available(self._paths, key=self._key):
            await self._stop_process()
            self._set("unavailable", t(UNAVAILABLE_TEXT))
            return
        forwards = await self._ingress()
        if not forwards:
            await self._stop_process()
            self._set("needs_phone_connection", t(NEEDS_PHONE_TEXT))
            return
        self._ports = ",".join(str(port) for port in sorted(forwards))
        if self._process is None and (
            self._via_app or (self._state == "blocked" and self._clock() < self._retry_at)
        ):
            await self._look_at_app()  # Windows said no: only Tailscale's own app is left
            return
        if self._process is not None:
            if self._process.returncode is not None:
                return  # it just ended: `_ended` is about to say so (and kick)
            if self._forwards == dict(forwards):
                return
            await self._stop_process()  # the phone server moved to other ports
        if self._clock() < self._retry_at:
            return
        try:
            self._set("getting_helper")
            self._progress = None
            path = await self._fetcher.ensure(self._on_progress)
        except HelperError as exc:
            self._failed(str(exc))
            return
        await self._start(path, dict(forwards))

    def _on_progress(self, fraction: float) -> None:
        self._progress = fraction
        self._publish()

    async def _start(self, path: object, forwards: dict[int, int]) -> None:
        state_dir = os.path.realpath(self._paths.away / "state")
        await asyncio.to_thread(os.makedirs, state_dir, 0o700, True)
        args = [
            str(path),
            "--dir",
            state_dir,
            "--hostname",
            f"airgrabber-{self._settings.current.phone_pc_id[:6] or 'pc'}",
        ]
        for tailnet_port, local_port in sorted(forwards.items()):
            args += ["--forward", f"{tailnet_port}=127.0.0.1:{local_port}"]
        env = {**os.environ, "TS_NO_LOGS_NO_SUPPORT": "1"}
        self._set("starting")
        try:
            process = await self._spawn(args, env)
        except OSError as exc:
            if getattr(exc, "winerror", None) in BLOCKED_WINERRORS:
                log.warning("Away from home: Windows refused the helper")
                self._retry_at = self._clock() + BLOCKED_RETRY_S
                self._app_next = 0.0
                self._set("blocked", t(BLOCKED_TEXT))
            else:
                self._failed(t(FAILED_TEXT))
            return
        self._process = process
        self._forwards = forwards
        self._stopping = False
        self._reader = asyncio.create_task(self._read(process), name="away-helper")
        log.info("Away from home: the helper started")

    async def _read(self, process: Process) -> None:
        closing = False
        try:
            assert process.stdout is not None
            while line := await process.stdout.readline():
                event = parse_event(line)
                if event is not None:
                    await self._handle(event)
                    self._publish()
        except (OSError, ValueError, asyncio.LimitOverrunError):
            with contextlib.suppress(ProcessLookupError, OSError):
                process.kill()
        except asyncio.CancelledError:
            closing = True
            raise
        finally:
            # Cancelled: AirGrabber is closing and the helper hasn't been told to end yet, so
            # waiting for it here would never finish; `aclose` stops it.
            if not closing:
                with contextlib.suppress(Exception):
                    await process.wait()
                self._ended(process)

    def _ended(self, process: Process) -> None:
        if self._process is not process:
            return
        self._process = None
        if self._stopping or self._closed:
            return
        log.warning("Away from home: the helper ended (%s)", process.returncode)
        self._failed(t(FAILED_TEXT))
        self.kick()

    def _failed(self, text: str) -> None:
        pause = RETRY_S[min(self._failures, len(RETRY_S) - 1)]
        self._failures += 1
        self._retry_at = self._clock() + pause
        self._hosts = ()
        self._set("failed", text)

    async def _handle(self, event: Event) -> None:
        current = self._settings.current
        if event.kind == "ready":
            self._set("starting")
        elif event.kind == "state":
            if event.state == "needs_login":
                self._set("expired" if current.away_signed_in else "needs_login")
                await self._send("login")  # the link comes with it
            elif event.state == "signed_out":
                self._login_url = ""
                self._hosts = ()
                await self._settings.update(away_signed_in=False)
                self._set("needs_login")
            elif event.state in ("starting", "needs_machine_auth"):
                self._set("starting")
        elif event.kind == "login_url":
            self._login_url = event.url
        elif event.kind == "running":
            ips = sorted(event.ips, key=lambda ip: ":" in ip)  # IPv4 first
            self._hosts = tuple(ips)
            self._account = event.name
            self._expires = event.expires
            self._login_url = ""
            self._failures = 0
            self._set("running")
            if not current.away_signed_in:
                await self._settings.update(away_signed_in=True)
            log.info("Away from home: running")
        elif event.kind == "connected":
            if not current.away_connected:
                await self._settings.update(away_connected=True)
        elif event.kind == "error":
            log.warning("Away from home: the helper said %s", event.code[:20])

    async def _send(self, name: str) -> None:
        process = self._process
        if process is None or process.stdin is None:
            return
        try:
            process.stdin.write(command(name))
            await process.stdin.drain()
        except (OSError, ConnectionError):
            pass

    async def _stop_process(self) -> None:
        process, self._process = self._process, None
        reader, self._reader = self._reader, None
        self._hosts = ()
        if process is None:
            return
        self._stopping = True
        try:
            if process.stdin is not None:
                with contextlib.suppress(OSError, ConnectionError):
                    process.stdin.write(command("stop"))
                    await process.stdin.drain()
                    process.stdin.close()
            try:
                await asyncio.wait_for(process.wait(), STOP_WAIT_S)
            except TimeoutError:
                with contextlib.suppress(ProcessLookupError, OSError):
                    process.kill()
                with contextlib.suppress(Exception):
                    await process.wait()
        finally:
            if reader is not None:
                reader.cancel()
                await asyncio.gather(reader, return_exceptions=True)
            self._stopping = False

    def _set(self, state: State, problem: str | None = None) -> None:
        self._state = state
        self._problem = problem

    def _publish(self) -> None:
        now = self.status()
        if now != self._last:
            self._last = now
            self._changed()
            for listener in tuple(self._listeners):
                listener()

