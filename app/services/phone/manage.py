"""The paired devices, managed from a device (docs/docker/2026-11-22-server-design.md, 6): a
library manager's device only (403 `not_manager` for any other), so a server without a window
can be run from the desktop app or the Companion. `/v1/hello` says `"devices": true` and
`"invites": true`.

- `POST /v1/devices/invite`: a typed invite code for a device that can't scan (invites.py):
  `{"code": "AG7K-Q2MX", "expires_in": 300, "fingerprint_short": "3F2A 91BC 0D4E 77A1"}`.
- `GET /v1/devices`: `{"devices": [{"id", "name", "manager", "profile_id", "paired_at",
  "this_device"}, …]}`; never a token or its hash.
- `PATCH /v1/devices/{id}`: any of `name` (text), `manager` (true / false), `profile_id` (a
  person who is there), through `PhoneService.change_phone`. All or nothing: every field is
  checked first (400 `bad_request`, nothing changed). The answer is the device as listed.
- `DELETE /v1/devices/{id}`: unpairs it (`PhoneService.disconnect`); a device may unpair itself.
  204.

An unknown id is 404 `not_found`. A change or unpairing that would leave no library manager is
409 `last_manager` (checked under DeviceStore's lock, so two at once can't both pass): the
server is never left without one.

Logs: ids and field names only, never a name or a code.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from datetime import timedelta
from typing import Any, Protocol

from app.i18n import N_, t
from app.models import PairedPhone
from app.services.phone.devices import LastManager
from app.services.phone.invites import LIFETIME
from app.services.phone.server import (
    Handler,
    Reply,
    Request,
    bad_request,
    error_reply,
    manager_only,
)
from app.services.phone.settings import PERSON_TEXT
from app.services.profiles import ProfileService

log = logging.getLogger(__name__)

LAST_MANAGER_TEXT = N_(
    "This is the last library manager's device, so make another device a library manager first."
)
UNKNOWN_DEVICE_TEXT = N_("That device isn't connected to AirGrabber any more.")
_FIELDS = frozenset({"name", "manager", "profile_id"})


class ManagedDevices(Protocol):
    """What PhoneService offers these routes."""

    def phones(self) -> tuple[PairedPhone, ...]: ...

    async def change_phone(
        self,
        id: str,
        *,
        name: str | None = None,
        manager: bool | None = None,
        profile_id: int | None = None,
        keep_a_manager: bool = False,
    ) -> None: ...

    async def disconnect(self, id: str, *, keep_a_manager: bool = False) -> None: ...


def _last_manager() -> Reply:
    return error_reply(409, "last_manager", t(LAST_MANAGER_TEXT))


def _unknown() -> Reply:
    return error_reply(404, "not_found", t(UNKNOWN_DEVICE_TEXT))


def _whole_number(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def listed(phone: PairedPhone, asking: PairedPhone) -> dict[str, Any]:
    """A device as the list shows it: no token, no hash."""
    return {
        "id": phone.id,
        "name": phone.name,
        "manager": phone.manager,
        "profile_id": phone.profile_id,
        "paired_at": phone.paired_at.isoformat(timespec="seconds"),
        "this_device": phone.id == asking.id,
    }


class DeviceRoutes:
    def __init__(
        self,
        devices: ManagedDevices,
        profiles: ProfileService,
        new_invite: Callable[[], tuple[str, str]],
    ) -> None:
        """`new_invite`: a new invite code as shown, and the fingerprint's short form."""
        self._devices = devices
        self._profiles = profiles
        self._new_invite = new_invite

    def routes(self) -> dict[tuple[str, str], Handler]:
        return {
            ("POST", "/v1/devices/invite"): manager_only(self._invite),
            ("GET", "/v1/devices"): manager_only(self._list),
            ("PATCH", "/v1/devices/{id}"): manager_only(self._change),
            ("DELETE", "/v1/devices/{id}"): manager_only(self._remove),
        }

    def _find(self, id: str) -> PairedPhone | None:
        return next((phone for phone in self._devices.phones() if phone.id == id), None)

    async def _invite(self, request: Request) -> Reply:
        assert request.phone is not None
        code, short = self._new_invite()
        log.info("Device %s made an invite code", request.phone.id)
        expires_in = int(LIFETIME / timedelta(seconds=1))
        return Reply(200, {"code": code, "expires_in": expires_in, "fingerprint_short": short})

    async def _list(self, request: Request) -> Reply:
        asking = request.phone
        assert asking is not None
        return Reply(200, {"devices": [listed(one, asking) for one in self._devices.phones()]})

    async def _change(self, request: Request) -> Reply:
        asking = request.phone
        assert asking is not None
        id = request.query["id"]
        body = request.body
        name, manager, profile_id = body.get("name"), body.get("manager"), body.get("profile_id")
        if (
            body.keys() - _FIELDS
            or (name is not None and not isinstance(name, str))
            or (manager is not None and not isinstance(manager, bool))
            or (profile_id is not None and not _whole_number(profile_id))
        ):
            log.info("A device change was refused (bad request): device %s", id)
            return bad_request()
        if self._find(id) is None:
            return _unknown()
        if profile_id is not None and self._profiles.get(profile_id) is None:
            return error_reply(400, "bad_request", t(PERSON_TEXT))
        try:
            await self._devices.change_phone(
                id, name=name, manager=manager, profile_id=profile_id, keep_a_manager=True
            )
        except LastManager:
            log.info("A device change was refused (the last manager): device %s", id)
            return _last_manager()
        changed = self._find(id)
        if changed is None:  # unpaired in the meantime
            return _unknown()
        fields = sorted(key for key in _FIELDS if body.get(key) is not None)
        if fields:
            log.info("Device %s changed device %s: %s", asking.id, id, ", ".join(fields))
        return Reply(200, listed(changed, asking))

    async def _remove(self, request: Request) -> Reply:
        asking = request.phone
        assert asking is not None
        id = request.query["id"]
        if self._find(id) is None:
            return _unknown()
        try:
            await self._devices.disconnect(id, keep_a_manager=True)
        except LastManager:
            log.info("An unpairing was refused (the last manager): device %s", id)
            return _last_manager()
        log.info("Device %s unpaired device %s (%d left)", asking.id, id, len(self._devices.phones()))
        return Reply(204, {})
