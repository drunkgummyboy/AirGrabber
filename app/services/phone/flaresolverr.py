"""Settings › Sources' "More sites" for the apps (contract 2026-12-18-flaresolverr-contract.md; hello's
`flaresolverr`, present where this PC can offer it at all).

AirGrabber's own FlareSolverr (app/services/builtin_flaresolverr.py) is the helper that gets a few more torrent
sites past Cloudflare's check. It is a download of about 380 MB, so it is off until someone switches it on, and
switching it off deletes it again (and takes its sites out of AirGrabber's own Prowlarr).

`GET /v1/search-sites/flaresolverr` (every paired device) and hello's `flaresolverr` say where it stands:
`{"state", "on", "can_switch", "problem", "done", "total", "megabytes"}` with `state` one of `off`,
`downloading` (`done` of `total` bytes, `total` 0 while it isn't known; `problem` may say it waits for the
charger), `starting`, `running`, `failed` (`problem`: one plain line; it tries again by itself) and
`not_available` (`problem` says why: this computer has no build, it leaves the background work to another one,
or the Prowlarr isn't AirGrabber's own: the switch is greyed out). `on` is the switch itself, `can_switch`
whether it can be switched on now. `megabytes` is for the line "More sites (downloads 380 MB)".
`sites` says what became of the sites it brings (`{"added": [...], "failed": [...]}`, their names: the ones in
AirGrabber's Prowlarr, and the ones whose test failed, a site blocked here or Cloudflare's check not passed;
those are asked again at each start and daily) and `sites_note` is one plain line about the failed ones, in
the PC's language ("" when none failed). Show the added ones, never the whole list as if it were in.

`PUT /v1/search-sites/flaresolverr` `{"on": true|false}` (library managers: 403 `not_manager`) answers the same
body; switching on where it can't run is 409 `not_available` with the reason in `message`. Switching it off
always works. The notice `flaresolverr_changed` (a state change only, not the download's progress: ask the GET
about that) carries the same `state`.

Logs: the device's id and the new state, nothing more.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from typing import Any, Protocol

from app.i18n import N_, t, tn
from app.services.builtin_flaresolverr import FlareStatus
from app.services.prowlarr_setup import flare_site_name
from app.services.phone.server import (
    Handler,
    Reply,
    Request,
    bad_request,
    error_reply,
    manager_only,
)

log = logging.getLogger(__name__)

NOT_SAVED_TEXT = N_("AirGrabber couldn't switch that. Try again.")


class FlareSide(Protocol):
    """AirGrabber's own FlareSolverr as the routes use it (BuiltInFlareSolverr)."""

    def status(self) -> FlareStatus: ...

    def unavailable(self) -> str: ...

    async def switch(self, on: bool) -> bool: ...


class PhoneFlareSolverr:
    def __init__(self, side: FlareSide, is_on: Callable[[], bool]) -> None:
        """`is_on()`: the switch itself (`Settings.flaresolverr_on`)."""
        self._side = side
        self._is_on = is_on

    def body(self) -> dict[str, Any]:
        return flaresolverr_body(self._side, self._is_on())

    def routes(self) -> dict[tuple[str, str], Handler]:
        return {
            ("GET", "/v1/search-sites/flaresolverr"): self._read,
            ("PUT", "/v1/search-sites/flaresolverr"): manager_only(self._change),
        }

    async def _read(self, request: Request) -> Reply:
        return Reply(200, self.body())

    async def _change(self, request: Request) -> Reply:
        wanted = request.body.get("on")
        if set(request.body) != {"on"} or not isinstance(wanted, bool):
            return bad_request()
        device = request.phone.id if request.phone is not None else "?"
        if not await self._side.switch(wanted):
            reason = self._side.unavailable() or t(NOT_SAVED_TEXT)
            log.info("Device %s switched FlareSolverr on where it can't run", device)
            return error_reply(409, "not_available", reason)
        log.info("Device %s switched FlareSolverr %s", device, "on" if wanted else "off")
        return Reply(200, self.body())


def state_notices(side: FlareSide, post: Callable[[str], object]) -> Callable[[], None]:
    """A listener for the side's changes that says a new state (not progress) with `post`."""
    first = side.status()
    last = (first.state, first.sites_added, first.sites_failed)

    def changed() -> None:
        nonlocal last
        status = side.status()
        now = (status.state, status.sites_added, status.sites_failed)
        if now != last:
            last = now
            post(status.state)

    return changed


def flaresolverr_body(side: FlareSide, on: bool) -> dict[str, Any]:
    """The state the apps show (see the module's text)."""
    status = side.status()
    failed = [flare_site_name(name) for name in status.sites_failed]
    return {
        "state": status.state,
        "on": on,
        "can_switch": not side.unavailable(),
        "problem": status.problem,
        "done": status.done,
        "total": status.total,
        "megabytes": status.megabytes,
        "sites": {
            "added": [flare_site_name(name) for name in status.sites_added],
            "failed": failed,
        },
        "sites_note": (
            tn(
                "{names} can't be reached from this PC right now. AirGrabber tries again by itself.",
                "These sites can't be reached from this PC right now: {names}. AirGrabber tries again by itself.",
                len(failed),
                names=", ".join(failed),
            )
            if failed
            else ""
        ),
    }
