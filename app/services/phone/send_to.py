"""Send to phone for another phone, from the app (docs/companion/2026-11-30-send-to-contract.md;
`/v1/hello` says `"send_to": true`): what the PC's Library window does with "📱 Send to phone" and
the phone's menu in Settings ("What's on it"), for a library manager's device, through the PC's own
PhoneSends (sends.py): orders and each phone's last report are this PC's (Settings.phone_orders /
phone_contents).

- `GET /v1/phones/{id}/contents`: what that phone last said it holds, and the orders still open
  for it (with a phone-sized copy's state);
- `POST /v1/phones/{id}/send` {title, episodes?, phone_sized?}: a film, or a show's episodes, by
  the title's key as `/v1/library` / Plex's lists give it (the PC's titles only: a key it doesn't
  know is 404); `phone_sized` only for a 4K film on a PC that makes copies;
- `DELETE /v1/phones/{id}/orders/{order}`: take back an order not carried out yet;
- `POST /v1/phones/{id}/remove` {key}: have an item taken off that phone at its next check-in.

Managers only (403 `not_manager`), any paired phone as the target (404 for one that isn't
paired). Behind the library gate, as sends.py's own route. Logs: ids and counts, never a title.
"""

from __future__ import annotations

import logging
import re
from typing import Protocol

from app.i18n import N_, t
from app.models import PairedPhone
from app.models.plex import PlexEpisode, PlexTitle
from app.services.phone.sends import PhoneSends, order_json
from app.services.phone.server import (
    Handler,
    Reply,
    Request,
    bad_request,
    error_reply,
    manager_only,
)
from app.services.settings import SettingsService

log = logging.getLogger(__name__)

MAX_EPISODES = 200
_KEY = re.compile(r"[A-Za-z0-9:]{1,80}")

NO_PHONE_TEXT = N_("That phone isn't connected to AirGrabber any more.")
NO_TITLE_TEXT = N_("AirGrabber doesn't have that title any more, so look again.")
NOT_PHONE_SIZED_TEXT = N_("Only a 4K film can go phone-sized, on a PC that makes those copies.")


class Titles(Protocol):
    async def titles(self) -> list[PlexTitle]: ...


class PhoneSendTo:
    def __init__(
        self, settings: SettingsService, sends: PhoneSends, plex: Titles, folders: Titles
    ) -> None:
        self._settings = settings
        self._sends = sends
        self._plex = plex
        self._folders = folders

    def routes(self) -> dict[tuple[str, str], Handler]:
        return {
            ("GET", "/v1/phones/{id}/contents"): manager_only(self._contents),
            ("POST", "/v1/phones/{id}/send"): manager_only(self._send),
            ("DELETE", "/v1/phones/{id}/orders/{order}"): manager_only(self._cancel),
            ("POST", "/v1/phones/{id}/remove"): manager_only(self._remove),
        }

    def _phone(self, request: Request) -> PairedPhone | None:
        wanted = request.query.get("id", "")
        return next((p for p in self._settings.current.phone_devices if p.id == wanted), None)

    def _page(self, phone: PairedPhone) -> Reply:
        report = self._sends.contents_of(phone.id)
        orders = []
        for order in self._sends.orders_for(phone.id):
            body = order_json(order)
            body["action"] = order.action  # take it along, or take it off
            state = self._sends.copy_state(order)
            body["copy"] = (
                {"state": state[0], "progress": state[1], "problem": state[2]}
                if state is not None
                else None
            )
            if state is not None and self._sends.waits_for_charger(order):
                body["copy"]["waits_for_charger"] = True
            orders.append(body)
        return Reply(
            200,
            {
                "phone": {"id": phone.id, "name": phone.name},
                "items": [item.model_dump(mode="json") for item in report.items] if report else [],
                "reported_at": (
                    report.reported_at.astimezone().isoformat(timespec="seconds")
                    if report is not None
                    else None
                ),
                "orders": orders,
            },
        )

    async def _contents(self, request: Request) -> Reply:
        phone = self._phone(request)
        if phone is None:
            return _no_phone()
        return self._page(phone)

    async def _title(self, key: str) -> PlexTitle | None:
        for source in (self._plex, self._folders):
            for title in await source.titles():
                if title.key == key:
                    return title
        return None

    async def _send(self, request: Request) -> Reply:
        phone = self._phone(request)
        if phone is None:
            return _no_phone()
        body = request.body
        key, raw, sized = body.get("title"), body.get("episodes"), body.get("phone_sized", False)
        if not isinstance(key, str) or not key or not isinstance(sized, bool):
            return bad_request()
        title = await self._title(key)
        if title is None:
            return error_reply(404, "not_found", t(NO_TITLE_TEXT))
        if title.kind == "movie":
            if raw is not None:
                return bad_request()
            if sized and not self._sends.phone_sized_possible(title):
                return error_reply(400, "bad_request", t(NOT_PHONE_SIZED_TEXT))
            added = await self._sends.send_film(phone, title, phone_sized=sized)
        else:
            episodes = _episodes(raw)
            if episodes is None or sized:
                return bad_request()
            added = await self._sends.send_episodes(phone, title, episodes)
        log.info("A device sent %d item(s) to phone %s", added, phone.id)
        reply = self._page(phone)
        reply.body["added"] = added
        return reply

    async def _cancel(self, request: Request) -> Reply:
        phone = self._phone(request)
        if phone is None:
            return _no_phone()
        order = request.query.get("order", "")
        if not any(one.id == order for one in self._sends.orders_for(phone.id)):
            return error_reply(404, "not_found", t(NO_TITLE_TEXT))
        await self._sends.cancel(order)
        return self._page(phone)

    async def _remove(self, request: Request) -> Reply:
        phone = self._phone(request)
        if phone is None:
            return _no_phone()
        key = request.body.get("key")
        if not isinstance(key, str) or not _KEY.fullmatch(key):
            return bad_request()
        await self._sends.remove(phone.id, key)
        log.info("A device asked phone %s to remove an item", phone.id)
        return self._page(phone)


def _episodes(raw: object) -> list[PlexEpisode] | None:
    if not isinstance(raw, list) or not raw or len(raw) > MAX_EPISODES:
        return None
    found: list[PlexEpisode] = []
    for one in raw:
        if not isinstance(one, dict):
            return None
        key, season, number = one.get("key"), one.get("season"), one.get("episode")
        name = one.get("title", "")
        if not isinstance(key, str) or not _KEY.fullmatch(key) or not isinstance(name, str):
            return None
        if not all(_count(value) for value in (season, number)):
            return None
        found.append(PlexEpisode(key=key, season=season, episode=number, title=name[:200]))
    return found


def _count(value: object) -> bool:
    """None, or a whole number from 0."""
    return value is None or (isinstance(value, int) and not isinstance(value, bool) and value >= 0)


def _no_phone() -> Reply:
    return error_reply(404, "not_found", t(NO_PHONE_TEXT))

