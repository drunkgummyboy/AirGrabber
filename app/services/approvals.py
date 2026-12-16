"""Requests waiting for a library manager ("Ask first", docs/companion/2026-12-12-permissions-design.md).

A person whose right is "Ask first" asks; the request is kept here (the database, so it survives a
restart), one per person and thing, until a manager approves or declines it, or the person takes
it back. Approving does what was asked at that moment, through `doer` (the phone routes'
app/services/phone/asking.py, which makes the same call as if the person had been allowed); one that
didn't go through stays. `post` (Notices.post) tells the devices; the window listens with
`subscribe`. Logs give ids and counts only.
"""

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any, NamedTuple

from app.database import RequestRepository
from app.i18n import N_, t
from app.models import ApprovalRequest, Subject
from app.services.profiles import ProfileService

__all__ = [
    "Answer", "Approvals", "Ask", "AskedNotice", "Doer", "RequestBusy", "RequestGone", "Subject",
    "asked_notice",
]

log = logging.getLogger(__name__)

ME_TEXT = N_("Me")  # the first person while they have no name (as the PC shows them)


class AskedNotice(NamedTuple):
    """How the window tells that someone asked: a tray notification (title, body) and the status
    bar's line (`status`)."""

    title: str
    body: str
    status: str


def asked_notice(person: str | None, label: str, what: str) -> AskedNotice:
    """The `request_created` notice in words (the apps word it themselves, from the same values)."""
    who = person or t("Someone")
    if what == "download":
        title = t("{person} asks to download {title}", person=who, title=label)
    elif what == "follow":
        title = t("{person} asks to follow {title}", person=who, title=label)
    else:
        title = t("{person} has a request: {label}", person=who, label=label)
    return AskedNotice(title, t("Answer it on a manager's device."), title)


@dataclass(frozen=True, slots=True)
class Ask:
    """Something to ask for. `thing`: what makes two asks the same one; `call`: what `doer` needs
    to do it (plain JSON values, never a link)."""

    thing: str
    kind: str
    label: str
    subject: Subject = field(default_factory=Subject)
    call: Mapping[str, Any] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class Answer:
    """What doing it gave: `done` when the request is finished with."""

    done: bool
    status: int
    body: Mapping[str, Any]


Doer = Callable[[int, Mapping[str, Any]], Awaitable[Answer]]


class RequestGone(LookupError):
    """Answered, withdrawn or never there."""


class RequestBusy(RuntimeError):
    """It is being approved just now."""


class Approvals:
    def __init__(
        self,
        repository: RequestRepository,
        profiles: ProfileService,
        post: Callable[..., object],
        *,
        now: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self._repository = repository
        self._profiles = profiles
        self._post = post
        self._now = now
        self.doer: Doer | None = None
        self._busy: set[int] = set()
        self._lock = asyncio.Lock()
        self._listeners: list[Callable[[], None]] = []

    def subscribe(self, listener: Callable[[], None]) -> Callable[[], None]:
        """Call `listener` whenever the list of requests changes; returns a function that
        unsubscribes it."""
        self._listeners.append(listener)

        def stop() -> None:
            if listener in self._listeners:
                self._listeners.remove(listener)

        return stop

    async def waiting(self, person: int | None = None) -> tuple[ApprovalRequest, ...]:
        """The open requests, the oldest first; `person`: only theirs."""
        found = []
        for request_id, profile_id, payload, asked_at in await self._repository.all():
            if person is not None and profile_id != person:
                continue
            request = self._read(request_id, profile_id, payload, asked_at)
            if request is not None:
                found.append(request)
        return tuple(found)

    async def get(self, request_id: int) -> ApprovalRequest | None:
        return next((one for one in await self.waiting() if one.id == request_id), None)

    async def ask(self, person: int, ask: Ask) -> ApprovalRequest:
        """Keep `ask` for that person (or join their open one for the same thing)."""
        payload = json.dumps(
            {
                "kind": ask.kind,
                "label": ask.label,
                "subject": ask.subject.model_dump(exclude_none=True),
                "call": dict(ask.call),
            }
        )
        async with self._lock:
            request_id, new = await self._repository.put(person, ask.thing, payload, self._now())
        request = await self.get(request_id)
        if request is None:  # the person went while it was stored
            raise RequestGone(request_id)
        if new:
            log.info("Request %d asked by person %d", request_id, person)
            self._post(
                "request_created",
                for_managers=True,
                request_id=request_id,
                person=request.person_name,
                label=request.label,
                what=request.kind,
            )
        self._changed()
        return request

    async def approve(self, request_id: int) -> Answer:
        """Do what was asked. Raises RequestGone / RequestBusy; what `doer` raises leaves the
        request waiting."""
        assert self.doer is not None
        async with self._lock:
            request, call = await self._open(request_id)
            self._busy.add(request_id)
        try:
            answer = await self.doer(request.person_id, call)
            if answer.done:
                await self._repository.remove(request_id)
        finally:
            self._busy.discard(request_id)
        log.info("Request %d approved: %s", request_id, "done" if answer.done else "still waiting")
        if answer.done:
            self._tell("request_approved", request)
            self._changed()
        return answer

    async def decline(self, request_id: int) -> ApprovalRequest:
        async with self._lock:
            request, _ = await self._open(request_id)
            await self._repository.remove(request_id)
        log.info("Request %d declined", request_id)
        self._tell("request_declined", request)
        self._changed()
        return request

    async def withdraw(self, request_id: int) -> None:
        async with self._lock:
            await self._open(request_id)
            await self._repository.remove(request_id)
        log.info("Request %d withdrawn", request_id)
        self._changed()

    async def _open(self, request_id: int) -> tuple[ApprovalRequest, Mapping[str, Any]]:
        if request_id in self._busy:
            raise RequestBusy(request_id)
        for found_id, profile_id, payload, asked_at in await self._repository.all():
            if found_id == request_id:
                request = self._read(found_id, profile_id, payload, asked_at)
                if request is not None:
                    return request, json.loads(payload)["call"]
        raise RequestGone(request_id)

    def _read(
        self, request_id: int, profile_id: int, payload: str, asked_at: str
    ) -> ApprovalRequest | None:
        person = self._profiles.get(profile_id)
        if person is None:
            return None
        try:
            kept = json.loads(payload)
            return ApprovalRequest(
                id=request_id,
                person_id=profile_id,
                person_name=person.name or t(ME_TEXT),
                kind=kept["kind"],
                label=kept["label"],
                asked_at=datetime.fromisoformat(asked_at),
                busy=request_id in self._busy,
                **kept.get("subject", {}),
            )
        except (ValueError, KeyError, TypeError):
            log.warning("Request %d can't be read: left out", request_id)
            return None

    def _tell(self, kind: str, request: ApprovalRequest) -> None:
        self._post(
            kind,
            for_person=request.person_id,
            request_id=request.id,
            label=request.label,
            what=request.kind,
        )

    def _changed(self) -> None:
        self._post("requests_changed")
        for listener in list(self._listeners):
            try:
                listener()
            except Exception:
                log.exception("A requests listener failed")
