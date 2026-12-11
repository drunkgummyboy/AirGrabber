"""Use it away from home, for the apps' Settings (contract part 38; the engine is app/services/away).

- `GET /v1/away` → the card's state: `{"available", "state", "signed_in", "connected", "hosts",
  "login_url", "account", "expires", "progress", "problem", "size_mb"}`. Managers only. `available`
  false: this system has no helper (or none is published yet): show no card. `state`: off,
  needs_phone_connection, unavailable, getting_helper (`progress` 0..1 or null), starting,
  needs_login (`login_url`: Tailscale's sign-in page, for the person to open), running (`hosts`,
  `account`, `expires`), expired (sign in again, `login_url`), blocked, failed. `problem`: a plain
  sentence for blocked / failed / unavailable / needs_phone_connection, else null.
- `POST /v1/away {"on": true | false}`: switch it on (the helper is fetched and started) or off.
- `POST /v1/away/sign-in`: a new sign-in link (after an expiry or a sign-out).
- `POST /v1/away/sign-out`: leave the Tailscale account and switch it off.
- `POST /v1/away/fallback/install` and `/v1/away/fallback/firewall`: the last resort when Windows
  blocks the helper (`state` `blocked`): install Tailscale's own app with winget (Windows asks first;
  the answer says `fallback.state` `installing` and the work goes on), and make one firewall rule for
  the phone port from the tailnet's addresses only (Windows asks first). `fallback` in every body:
  `{"state": none | offer | installing | needs_signin | running, "firewall": none | offer | asking
  | done, "problem": sentence | null}`.
  Each answers the new state as `GET` does. Managers only (403 `not_manager`): the sign-in link
  and the account's name are the person's own. They work with a library or without one (a new
  server has none yet, and this is how a phone reaches it from outside).
- Hello's `away`: `{"available", "state", "hosts"}` for every paired device (a viewer's phone needs
  `hosts` to reach this PC from outside), and `login_url` for a manager's, while it waits for one.
  The notice `away_changed` (no values) says any of it moved.

Nothing here is logged.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from app.models import PairedPhone
from app.services.away.helper import APPROX_MB
from app.services.away.service import AwayService, AwayStatus
from app.services.phone.server import Handler, Reply, Request, bad_request, manager_only


def _body(away: AwayService, status: AwayStatus) -> dict[str, Any]:
    return {
        "available": away.shown(),
        "state": status.state,
        "signed_in": status.signed_in,
        "connected": status.connected,
        "hosts": list(status.hosts),
        "login_url": status.login_url,
        "account": status.account,
        "expires": status.expires,
        "progress": status.progress,
        "problem": status.problem,
        "size_mb": APPROX_MB,
        "fallback": {
            "state": status.fallback.state,
            "firewall": status.fallback.firewall,
            "problem": status.fallback.problem,
        },
    }


class PhoneAway:
    def __init__(self, away: Callable[[], AwayService]) -> None:
        self._away = away

    def routes(self) -> dict[tuple[str, str], Handler]:
        return {
            ("GET", "/v1/away"): manager_only(self._read),
            ("POST", "/v1/away"): manager_only(self._switch),
            ("POST", "/v1/away/sign-in"): manager_only(self._sign_in),
            ("POST", "/v1/away/sign-out"): manager_only(self._sign_out),
            ("POST", "/v1/away/fallback/install"): manager_only(self._install_app),
            ("POST", "/v1/away/fallback/firewall"): manager_only(self._firewall),
        }

    def hello(self, phone: PairedPhone) -> dict[str, Any]:
        """Hello's `away` for this device."""
        away = self._away()
        status = away.status()
        about: dict[str, Any] = {
            "available": away.shown(),
            "state": status.state,
            "hosts": list(status.hosts),
        }
        if phone.manager and status.login_url:
            about["login_url"] = status.login_url
        return about

    async def _read(self, request: Request) -> Reply:
        away = self._away()
        return Reply(200, _body(away, away.status()))

    async def _switch(self, request: Request) -> Reply:
        on = request.body.get("on")
        if set(request.body) != {"on"} or not isinstance(on, bool):
            return bad_request()
        away = self._away()
        await away.switch(on)
        return Reply(200, _body(away, away.status()))

    async def _sign_in(self, request: Request) -> Reply:
        away = self._away()
        await away.sign_in()
        return Reply(200, _body(away, away.status()))

    async def _install_app(self, request: Request) -> Reply:
        away = self._away()
        await away.install_app()  # winget runs on; the state says `installing` meanwhile
        return Reply(200, _body(away, away.status()))

    async def _firewall(self, request: Request) -> Reply:
        away = self._away()
        await away.allow_firewall()
        return Reply(200, _body(away, away.status()))

    async def _sign_out(self, request: Request) -> Reply:
        away = self._away()
        await away.sign_out()
        return Reply(200, _body(away, away.status()))
