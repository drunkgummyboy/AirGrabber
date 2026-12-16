"""The people sharing AirGrabber, in the app (docs/companion/2026-11-30-people-contract.md;
`/v1/hello` says `"people": true`): the PC's name button's list, Add, rename / recolour and
remove (app/services/profiles.py's ProfileService, as the PC's People window changes them).

`GET /v1/people` is for every paired device; changes are for library managers (403
`not_manager`). A name that can't be one (empty, used twice, …), the last person, or a person
who is gone is 400 `bad_request` with the PC's own sentence. Each person carries `rights`
(app/models/rights.py) and the answer `presets` (manager, family); POST and PATCH take `rights`,
any of its fields. A change that would leave nobody who can manage is 409 `last_manager`. Removing a person takes their
followed series and watchlist with them (downloads stay), as on the PC; a device following that
person is then told to choose someone else (`person_gone`). Logs: ids and counts, never a name.
"""

from __future__ import annotations

import logging
from typing import Any

from app.i18n import N_, t
from app.models.profiles import Profile, ProfileColour
from app.models.rights import FAMILY, MANAGER, Rights
from app.services.phone.server import (
    Handler,
    Reply,
    Request,
    bad_request,
    error_reply,
    manager_only,
)
from app.services.profiles import (
    LastManagerPerson,
    ProfileError,
    ProfileService,
    name_problem,
)

log = logging.getLogger(__name__)

ME_TEXT = N_("Me")  # the first person while they have no name (as the PC shows them)
_COLOURS = frozenset(colour.value for colour in ProfileColour)


def _person(person: Profile, rights: Rights) -> dict[str, Any]:
    return {
        "id": person.id,
        "name": person.name or t(ME_TEXT),
        "named": person.name is not None,
        "colour": person.colour.value,
        "rights": rights.model_dump(mode="json"),
    }


def changed_rights(current: Rights, value: object) -> Rights | None:
    """`current` with the fields sent; None when `value` isn't a set of them with known values."""
    if not isinstance(value, dict) or not value or value.keys() - Rights.model_fields.keys():
        return None
    wanted = current.model_dump(mode="json") | value
    changed = Rights.model_validate(wanted)  # an unknown value reads as No: not what was sent
    return changed if changed.model_dump(mode="json") == wanted else None


def _last_manager(exc: LastManagerPerson) -> Reply:
    return error_reply(409, "last_manager", str(exc))


class PhonePeople:
    def __init__(self, profiles: ProfileService) -> None:
        self._profiles = profiles

    def routes(self) -> dict[tuple[str, str], Handler]:
        return {
            ("GET", "/v1/people"): self._list,
            ("POST", "/v1/people"): manager_only(self._add),
            ("PATCH", "/v1/people/{id}"): manager_only(self._change),
            ("DELETE", "/v1/people/{id}"): manager_only(self._remove),
        }

    def _page(self) -> Reply:
        return Reply(
            200,
            {
                "people": [
                    _person(person, self._profiles.rights(person.id))
                    for person in self._profiles.people
                ],
                "presets": {
                    "manager": MANAGER.model_dump(mode="json"),
                    "family": FAMILY.model_dump(mode="json"),
                },
                "colours": [colour.value for colour in ProfileColour],
                "selected_on_pc": self._profiles.current_id,
            },
        )

    async def _list(self, request: Request) -> Reply:
        return self._page()

    def _id(self, request: Request) -> int | None:
        text = request.query.get("id", "")
        return int(text) if text.isascii() and text.isdigit() and len(text) <= 9 else None

    async def _add(self, request: Request) -> Reply:
        name = request.body.get("name")
        colour = request.body.get("colour", ProfileColour.BLUE.value)
        rights: Rights | None = None
        if "rights" in request.body:
            rights = changed_rights(FAMILY, request.body["rights"])
            if rights is None:
                return bad_request()
        if not isinstance(name, str) or colour not in _COLOURS:
            return bad_request()
        try:
            person = await self._profiles.add(name, ProfileColour(colour))
            if rights is not None:
                await self._profiles.set_rights(person.id, rights)
        except ProfileError as exc:
            return error_reply(400, "bad_request", str(exc))
        log.info("Device %s added person %d", _device(request), person.id)
        return self._page()

    async def _change(self, request: Request) -> Reply:
        person_id = self._id(request)
        body = request.body
        if person_id is None or not body or body.keys() - {"name", "colour", "rights"}:
            return bad_request()
        person = self._profiles.get(person_id)
        if person is None:
            return error_reply(400, "bad_request", t("That person isn't there any more"))
        name = body.get("name", person.name)
        colour = body.get("colour", person.colour.value)
        if not (name is None or isinstance(name, str)) or colour not in _COLOURS:
            return bad_request()
        rights: Rights | None = None
        if "rights" in body:
            rights = changed_rights(self._profiles.rights(person_id), body["rights"])
            if rights is None:
                return bad_request()
        others = self._profiles.people
        if name and (problem := name_problem(name, others, own=person_id)) is not None:
            return error_reply(400, "bad_request", problem)  # before anything is changed
        try:
            if rights is not None:
                await self._profiles.set_rights(person_id, rights)
            await self._profiles.update(person_id, name=name, colour=ProfileColour(colour))
        except LastManagerPerson as exc:
            return _last_manager(exc)
        except ProfileError as exc:
            return error_reply(400, "bad_request", str(exc))
        log.info("Device %s changed person %d", _device(request), person_id)
        return self._page()

    async def _remove(self, request: Request) -> Reply:
        person_id = self._id(request)
        if person_id is None:
            return bad_request()
        if self._profiles.get(person_id) is None:
            return error_reply(400, "bad_request", t("That person isn't there any more"))
        try:
            await self._profiles.remove(person_id)
        except LastManagerPerson as exc:
            return _last_manager(exc)
        except ProfileError as exc:
            return error_reply(400, "bad_request", str(exc))
        log.info("Device %s removed person %d", _device(request), person_id)
        return self._page()


def _device(request: Request) -> str:
    return request.phone.id if request.phone is not None else "?"
