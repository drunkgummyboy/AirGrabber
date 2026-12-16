"""Settings in the app, page 1: Plex (docs/companion/2026-11-29-plex-setup-contract.md; `/v1/hello`
says `"plex_setup": true`).

What the PC's Settings → Plex box does, for a device: sign in with Plex's code, pick the server,
tick the libraries that count, check now and disconnect. On a NAS there is no window, so this is
how a fresh server gets its library: these routes answer with a library or without one (the
wiring hands them over as `library_free_routes`). Reading is for every paired device, changing
for library managers only (403 `not_manager`).

The sign-in is Plex's PIN flow on this side (`PlexService.new_pin` / `wait_for_pin`, never a
password): the device only shows the code and plex.tv/link while this side waits for it, then
starts the first check as the PC's connect window does. One code at a time: a new one cancels
the wait for the one before. The account's token never goes back from these routes.

Choosing a server, ticking a library and "check now" start the work and answer as soon as it
has begun (`checking: true`), never after a whole library check: the device asks `GET /v1/plex`
again, or hears `plex_changed` on `/v1/events` when what it started is done.

Logs: the device's id and what was done; never a code, token, server name, address or library
title.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
from collections.abc import Awaitable, Callable, Coroutine
from datetime import UTC, datetime
from typing import Any, Protocol

from app.i18n import N_, t
from app.models.plex import PlexPin, PlexStatus
from app.services.phone.server import (
    Handler,
    Reply,
    Request,
    bad_request,
    error_reply,
    manager_only,
)
from app.services.phone.setup_found import places_of
from app.services.plex import PlexError

log = logging.getLogger(__name__)

LINK_URL = "https://plex.tv/link"
LOCATIONS_TIMEOUT_S = 6.0  # the libraries' folders and their look: the page never waits longer
STARTED_WAIT_S = 5.0  # the longest a change waits for its work to have begun before answering

UNREACHABLE_TEXT = N_("Plex didn't answer, so try again in a moment.")
UNKNOWN_SERVER_TEXT = N_("Plex doesn't list that server any more, so choose another one.")
UNKNOWN_LIBRARY_TEXT = N_("That library isn't on the Plex server any more, so check again.")
NOT_CONNECTED_TEXT = N_("AirGrabber isn't signed in to Plex, so sign in first.")


class PlexSetup(Protocol):
    """What this page asks of `PlexService`."""

    @property
    def connected(self) -> bool: ...

    async def status(self) -> PlexStatus: ...

    async def new_pin(self) -> PlexPin: ...

    async def wait_for_pin(self, pin: PlexPin) -> bool: ...

    async def check(self, *, again: bool = False) -> None: ...

    async def choose_server(self, machine_id: str) -> None: ...

    async def set_library(self, key: str, on: bool) -> None: ...

    async def count_all(self) -> None: ...

    async def disconnect(self) -> None: ...

    def subscribe(self, listener: Callable[[], None]) -> Callable[[], None]: ...

    async def locations(self) -> list[tuple[str, str]]: ...


def _local(moment: datetime | None) -> str | None:
    return None if moment is None else moment.astimezone().isoformat(timespec="seconds")


class PhonePlex:
    def __init__(
        self,
        plex: PlexSetup,
        *,
        changed: Callable[[], None] = lambda: None,
        now: Callable[[], datetime] = lambda: datetime.now(UTC),
        known_folders: Callable[[], list[str]] = list,
        welcoming: Callable[[], bool] = lambda: False,
    ) -> None:
        """`changed`: what this page started is done (`Notices.post_plex_changed`). `now`: for
        tests. `known_folders`: this PC's own folders, which teach how the server's paths map
        (a library's `locations`)."""
        self._known_folders = known_folders
        self._welcoming = welcoming
        self._plex = plex
        self._changed = changed
        self._now = now
        self._pin: PlexPin | None = None
        self._waiting: asyncio.Task[None] | None = None  # the wait for `_pin`
        self._work: set[asyncio.Task[None]] = set()  # checks and choices this page started

    def routes(self) -> dict[tuple[str, str], Handler]:
        return {
            ("GET", "/v1/plex"): self._read,
            ("DELETE", "/v1/plex"): manager_only(self._disconnect),
            ("POST", "/v1/plex/pin"): manager_only(self._new_pin),
            ("DELETE", "/v1/plex/pin"): manager_only(self._stop_waiting),
            ("PUT", "/v1/plex/server"): manager_only(self._choose_server),
            ("PUT", "/v1/plex/libraries/{key}"): manager_only(self._set_library),
            ("POST", "/v1/plex/check"): manager_only(self._check_now),
        }

    async def aclose(self) -> None:
        """Stop waiting for a code and cancel the work this page started."""
        tasks = [*self._work, *([self._waiting] if self._waiting is not None else [])]
        for task in tasks:
            task.cancel()
        for task in tasks:
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await task
        self._pin = None
        self._waiting = None

    # -- the page --------------------------------------------------------------------------------

    @property
    def signing_in(self) -> PlexPin | None:
        """The code this side is waiting for, while it waits."""
        waiting = self._waiting
        return self._pin if waiting is not None and not waiting.done() else None

    async def _page(self) -> Reply:
        status = await self._plex.status()
        connected = status.connected
        pin = self.signing_in
        counts = status.counts
        places: dict[str, list[dict[str, object]]] = {}
        if connected and status.libraries:
            try:
                places = await asyncio.wait_for(
                    self._places(), LOCATIONS_TIMEOUT_S
                )
            except (PlexError, TimeoutError, OSError):
                places = {}
        return Reply(
            200,
            {
                "connected": connected,
                "server": (
                    {"id": status.server.machine_id, "name": status.server.name}
                    if connected and status.server is not None
                    else None
                ),
                "servers": [
                    {"id": server.machine_id, "name": server.name, "owned": server.owned}
                    for server in (status.servers if connected else ())
                ],
                "libraries": [
                    {
                        "key": one.key,
                        "title": one.title,
                        "kind": one.kind,
                        "on": one.on,
                        # The library's folders: Plex's own path, as this PC sees it, and whether
                        # it is there now (empty until Plex has answered).
                        "locations": places.get(one.key, []),
                    }
                    for one in (status.libraries if connected else ())
                ],
                "counts": {
                    "episodes": counts.episodes if connected else 0,
                    "shows": counts.shows if connected else 0,
                    "films": counts.films if connected else 0,
                    "unmatched_shows": counts.unmatched_shows if connected else 0,
                    "checked_at": _local(counts.checked_at) if connected else None,
                },
                "problem": status.problem.value if status.problem is not None else None,
                "checking": status.checking,
                "signing_in": self._pin_body(pin) if pin is not None else None,
            },
        )

    async def _places(self) -> dict[str, list[dict[str, object]]]:
        return await places_of(await self._plex.locations(), self._known_folders())

    def _pin_body(self, pin: PlexPin) -> dict[str, Any]:
        # Whole seconds left as well: the app's countdown needn't trust its own clock.
        left = max(0, int((pin.expires_at - self._now()).total_seconds()))
        return {
            "code": pin.code,
            "expires_at": _local(pin.expires_at),
            "expires_in_s": left,
            "link": LINK_URL,
        }

    async def _read(self, request: Request) -> Reply:
        return await self._page()

    # -- signing in ------------------------------------------------------------------------------

    async def _new_pin(self, request: Request) -> Reply:
        await self._cancel_wait()
        try:
            pin = await self._plex.new_pin()
        except PlexError as exc:
            log.info("Plex setup: no sign-in code for a device (%s)", type(exc).__name__)
            return error_reply(502, "plex_unreachable", t(UNREACHABLE_TEXT))
        self._pin = pin
        self._waiting = asyncio.create_task(self._wait(pin), name="phone-plex-pin")
        log.info("Plex setup: a sign-in code for device %s", _device(request))
        return Reply(200, self._pin_body(pin))

    async def _wait(self, pin: PlexPin) -> None:
        """Wait for `pin` to be entered; then the first check (it picks a lone server)."""
        try:
            entered = await self._plex.wait_for_pin(pin)
        except Exception:
            log.exception("Plex setup: waiting for the code failed")
            entered = False
        self._pin = None  # entered or expired: no code to show any more
        if not entered:
            self._changed()  # expired: the page offers a new code
            return
        self._changed()  # signed in
        try:
            await self._plex.check()
        except Exception:
            log.info("Plex setup: the first check after signing in failed")
        self._changed()

    async def _cancel_wait(self) -> None:
        waiting = self._waiting
        self._waiting = None
        self._pin = None
        if waiting is not None and not waiting.done():
            waiting.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await waiting

    async def _stop_waiting(self, request: Request) -> Reply:
        await self._cancel_wait()
        return Reply(200, {})

    # -- the server and its libraries ------------------------------------------------------------

    async def _choose_server(self, request: Request) -> Reply:
        machine_id = request.body.get("id")
        if not isinstance(machine_id, str) or not machine_id:
            return bad_request()
        status = await self._plex.status()
        if not status.connected:
            return _not_connected()
        if all(server.machine_id != machine_id for server in status.servers):
            return error_reply(404, "not_found", t(UNKNOWN_SERVER_TEXT))
        await self._start(self._plex.choose_server(machine_id), "phone-plex-server")
        log.info("Plex setup: device %s chose a server", _device(request))
        return await self._page()

    async def _set_library(self, request: Request) -> Reply:
        key = request.query.get("key", "")
        on = request.body.get("on")
        if not key or not isinstance(on, bool):
            return bad_request()
        status = await self._plex.status()
        if not status.connected:
            return _not_connected()
        if all(library.key != key for library in status.libraries):
            return error_reply(404, "not_found", t(UNKNOWN_LIBRARY_TEXT))
        if not on and self._welcoming() and not any(
            library.on and library.key != key for library in status.libraries
        ):
            # The welcome asks which libraries hold your films and series; "none" is no answer to
            # that (4.0.0's welcome sent it for a list it had not been given yet).
            await self._start(self._plex.count_all(), "phone-plex-library")
            log.info(
                "Plex setup: device %s: the welcome left no library on, so all stay on",
                _device(request),
            )
        else:
            await self._start(self._plex.set_library(key, on), "phone-plex-library")
            log.info(
                "Plex setup: device %s ticked a library %s",
                _device(request),
                "on" if on else "off",
            )
        return await self._page()

    async def _check_now(self, request: Request) -> Reply:
        if not self._plex.connected:
            return _not_connected()
        await self._start(self._plex.check(), "phone-plex-check")
        log.info("Plex setup: device %s asked for a check", _device(request))
        return await self._page()

    async def _disconnect(self, request: Request) -> Reply:
        await self._cancel_wait()
        await self._plex.disconnect()
        log.info("Plex setup: device %s disconnected Plex", _device(request))
        self._changed()
        return await self._page()

    async def _start(self, work: Coroutine[Any, Any, None], name: str) -> None:
        """Run `work` on its own and wait until it has begun (its first status change: the
        choice stored, a check started) or ended, at most STARTED_WAIT_S; the device gets the
        page as it is then and hears `plex_changed` once `work` is done."""
        begun = asyncio.Event()
        unsubscribe = self._plex.subscribe(begun.set)
        task = asyncio.create_task(self._done_after(work), name=name)
        self._work.add(task)
        task.add_done_callback(self._work.discard)
        try:
            waiter = asyncio.create_task(begun.wait())
            try:
                await asyncio.wait(
                    {waiter, task}, timeout=STARTED_WAIT_S, return_when=asyncio.FIRST_COMPLETED
                )
            finally:
                waiter.cancel()
        finally:
            unsubscribe()

    async def _done_after(self, work: Awaitable[None]) -> None:
        try:
            await work
        except PlexError as exc:
            log.info("Plex setup: a device's change ran into %s", type(exc).__name__)
        except Exception:
            log.exception("Plex setup: a device's change failed")
        self._changed()


def _not_connected() -> Reply:
    return error_reply(409, "no_plex", t(NOT_CONNECTED_TEXT))


def _device(request: Request) -> str:
    return request.phone.id if request.phone is not None else "?"
