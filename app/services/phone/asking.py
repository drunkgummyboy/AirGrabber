"""Ask first on the phone routes (docs/companion/2026-12-12-permissions-design.md): what a person
who may only ask would do is kept as a request (app/services/approvals.py) instead, and done when a
manager approves it.

`Asking.guard` wraps the routes that have an `AskRule`. For a person whose right is "Ask first" the
rule's `describe` looks at the call: a Reply answers it as it stands (it can't be done at all), None
means there is nothing to ask (done already, or a switch going off), anything else is kept and
answered 202 `{"outcome": "waiting", "message", "request"}`. Approving makes the same call again
with that one right set to Yes, through the rule's `replay` when it needs what this run had in
memory, so requests survive a restart.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from typing import Any, Literal

from app.i18n import N_, t
from app.models import Allow, ApprovalRequest, PairedPhone
from app.services.approvals import Answer, Approvals, Ask
from app.services.phone.server import AnyReply, Reply, Request, Route
from app.services.profiles import ProfileService

ASKED_TEXT = N_("A library manager has to approve this first: {label}.")
CANT_TEXT = N_("That can't be done just now, so try again later.")

Path = tuple[str, str]  # (method, path pattern)
Describe = Callable[[Request], Awaitable["Ask | Reply | None"]]
Replay = Callable[[Request, Mapping[str, Any]], Awaitable[Reply]]


@dataclass(frozen=True, slots=True)
class AskRule:
    """`right`: the one that may say "Ask first"; `describe` and `replay`: see the module."""

    right: Literal["download", "follow"]
    describe: Describe
    replay: Replay | None = None


def request_json(request: ApprovalRequest, phone: PairedPhone) -> dict[str, Any]:
    """A request as the devices read it."""
    return {
        "id": request.id,
        "kind": request.kind,
        "label": request.label,
        "person": {"id": request.person_id, "name": request.person_name},
        "asked_at": request.asked_at.isoformat(timespec="seconds"),
        "busy": request.busy,
        "mine": request.person_id == phone.profile_id,
        "media": request.media,
        "tmdb_id": request.tmdb_id,
        "show_id": request.show_id,
        "season": request.season,
        "episode": request.episode,
        "key": request.key,
    }


class Asking:
    def __init__(
        self,
        approvals: Approvals,
        profiles: ProfileService,
        *,
        now: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self._approvals = approvals
        self._profiles = profiles
        self._now = now
        self._rules: dict[Path, tuple[AskRule, Route]] = {}
        self._wrapped: dict[Path, Route] = {}
        approvals.doer = self.do

    def guard(
        self, routes: Mapping[Path, Route], rules: Mapping[Path, AskRule]
    ) -> dict[Path, Route]:
        """`routes`, those with a rule answering "Ask first" with a request."""
        guarded = dict(routes)
        for route, rule in rules.items():
            if route in routes:
                self._rules[route] = (rule, routes[route])
                guarded[route] = self._wrapped[route] = self._guarded(route, rule, routes[route])
        return guarded

    def apply(self, routes: Mapping[Path, Route]) -> dict[Path, Route]:
        """`routes` with the ones `guard` wrapped in their place."""
        return {route: self._wrapped.get(route, handler) for route, handler in routes.items()}

    def _guarded(self, route: Path, rule: AskRule, handler: Route) -> Route:
        async def answer(request: Request) -> AnyReply:
            rights = request.allowed
            if getattr(rights, rule.right) is not Allow.ASK:
                return await handler(request)
            assert request.phone is not None  # the server lets only paired phones through
            found = await rule.describe(request)
            if isinstance(found, Reply):
                return found
            if found is None:  # nothing to ask: as someone who may
                allowed = rights.model_copy(update={rule.right: Allow.YES})
                return await handler(replace(request, rights=allowed))
            call = {
                "method": route[0],
                "path": route[1],
                "query": dict(request.query),
                "body": dict(request.body),
                "view": request.phone.library_view,
                "keep": dict(found.call),
            }
            kept = await self._approvals.ask(request.phone.profile_id, replace(found, call=call))
            return Reply(
                202,
                {
                    "outcome": "waiting",
                    "message": t(ASKED_TEXT, label=kept.label),
                    "request": request_json(kept, request.phone),
                },
            )

        return answer

    async def do(self, person: int, call: Mapping[str, Any]) -> Answer:
        """`Approvals.doer`: the call that was asked, as that person with the right it asked
        for."""
        known = self._rules.get((str(call.get("method")), str(call.get("path"))))
        if known is None:  # a request from a version that had another route
            return Answer(False, 409, {"error": "failed", "message": t(CANT_TEXT)})
        rule, handler = known
        rights = self._profiles.rights(person).model_copy(update={rule.right: Allow.YES})
        phone = PairedPhone(
            id="approval",
            name="",
            token_hash="",
            profile_id=person,
            paired_at=self._now(),
            manager=rights.settings,
            library_view=call.get("view"),
        )
        request = Request(
            call["method"], call["path"], call["query"], call["body"], phone, rights=rights
        )
        if rule.replay is not None:
            reply: AnyReply = await rule.replay(request, call["keep"])
        else:
            reply = await handler(request)
        assert isinstance(reply, Reply)  # the routes with a rule answer in JSON
        done = reply.status < 400 and reply.body.get("outcome") != "nothing_found"
        return Answer(done, reply.status, reply.body)
