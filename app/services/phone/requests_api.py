"""The requests waiting for a library manager, for the devices (app/services/approvals.py).

- `GET /v1/requests`: `{"requests": [...], "can_answer": bool}`, the oldest first. Someone with
  the Settings right sees everyone's; anyone else their own person's.
- `POST /v1/requests/{id}/approve` (managers): does it now. `{"outcome": "approved", "message"}`;
  when it didn't go through the request stays: `{"outcome": "kept", "message"}`, with the call's
  own status when that was an error.
- `POST /v1/requests/{id}/decline` (managers): `{"outcome": "declined"}`.
- `DELETE /v1/requests/{id}`: the person who asked (or a manager) takes it back.

404 `no_longer_there` for one already answered, 409 `failed` while it is being approved.
"""

from __future__ import annotations

from app.i18n import N_, t
from app.services.approvals import Approvals, RequestBusy, RequestGone
from app.services.phone.asking import request_json
from app.services.phone.server import (
    Handler,
    Reply,
    Request,
    error_reply,
    manager_only,
    not_allowed,
)

GONE_TEXT = N_("That request has been answered already.")
BUSY_TEXT = N_("That request is being approved just now.")
APPROVED_TEXT = N_("Approved.")


def _gone() -> Reply:
    return error_reply(404, "no_longer_there", t(GONE_TEXT))


def _busy() -> Reply:
    return error_reply(409, "failed", t(BUSY_TEXT))


def _number(request: Request) -> int | None:
    text = request.query.get("id", "")
    return int(text) if text.isascii() and text.isdigit() and len(text) < 19 else None


class PhoneRequests:
    def __init__(self, approvals: Approvals) -> None:
        self._approvals = approvals

    def routes(self) -> dict[tuple[str, str], Handler]:
        return {
            ("GET", "/v1/requests"): self._list,
            ("POST", "/v1/requests/{id}/approve"): manager_only(self._approve),
            ("POST", "/v1/requests/{id}/decline"): manager_only(self._decline),
            ("DELETE", "/v1/requests/{id}"): self._withdraw,
        }

    async def _list(self, request: Request) -> Reply:
        assert request.phone is not None  # the server lets only paired phones through
        answers = request.allowed.settings
        found = await self._approvals.waiting(None if answers else request.phone.profile_id)
        items = [request_json(one, request.phone) for one in found]
        return Reply(200, {"requests": items, "can_answer": answers})

    async def _approve(self, request: Request) -> Reply:
        number = _number(request)
        if number is None:
            return _gone()
        try:
            answer = await self._approvals.approve(number)
        except RequestGone:
            return _gone()
        except RequestBusy:
            return _busy()
        message = answer.body.get("message")
        if answer.done:
            return Reply(200, {"outcome": "approved", "message": message or t(APPROVED_TEXT)})
        if answer.status >= 400:
            return Reply(answer.status, dict(answer.body))
        return Reply(200, {"outcome": "kept", "message": message})

    async def _decline(self, request: Request) -> Reply:
        number = _number(request)
        if number is None:
            return _gone()
        try:
            await self._approvals.decline(number)
        except RequestGone:
            return _gone()
        except RequestBusy:
            return _busy()
        return Reply(200, {"outcome": "declined"})

    async def _withdraw(self, request: Request) -> Reply:
        assert request.phone is not None
        number = _number(request)
        found = None if number is None else await self._approvals.get(number)
        if number is None or found is None:
            return _gone()
        if found.person_id != request.phone.profile_id and not request.allowed.settings:
            return not_allowed()
        try:
            await self._approvals.withdraw(number)
        except RequestGone:
            return _gone()
        except RequestBusy:
            return _busy()
        return Reply(200, {"outcome": "withdrawn"})
