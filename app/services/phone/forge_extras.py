"""Three last pieces of MediaForge's window for the desktop app (contract
docs/companion/2026-12-07-forge-extras-contract.md), over MediaForge's own services:

- `POST /v1/forge/scan` (hello's `forge_scan`): "↻ Look for new downloads now"; answers once its two
  looks are done with the sentence the window says (`""` while nothing is watched).
- `POST /v1/forge/rules/preview` {rule} (hello's `forge_rule_preview`): what the rule editor says
  about a rule that isn't saved: the "Right now in …" lines, the names its presets would give, its
  notes (app/forge/core/rule_preview.py). Nothing is stored.
- `GET /v1/video-tools` and `POST /v1/video-tools/install` (hello's `video_tools`): the question
  before a run with trailers while yt-dlp and ffmpeg aren't there. The install is the app's on this
  PC only (403 `not_local`), answers 202 and runs in the background; the notice `video_tools`
  (no values) as a fetch starts, moves and ends, whoever started it.

Managers only (403 `not_manager`); 503 `forge_starting` until MediaForge runs. Logs: the action only,
never a folder or a rule's name.
"""

from __future__ import annotations

import logging
import time
from typing import TYPE_CHECKING, Any

from pydantic import ValidationError

from app.i18n import N_, t
from app.services.phone.pc_settings import here_only
from app.services.phone.server import (
    Handler,
    Reply,
    Request,
    bad_request,
    error_reply,
    forge_only,
    manager_only,
)

if TYPE_CHECKING:
    from app.forge.runtime import ForgeRuntime
    from app.forge.services import ForgeServices

log = logging.getLogger(__name__)

STARTING_TEXT = N_("The Forge is still starting, so try again in a moment.")


def _starting() -> Reply:
    return error_reply(503, "forge_starting", t(STARTING_TEXT))


def _tools(services: ForgeServices) -> dict[str, Any]:
    # Not at import time: no Forge module at the start.
    from app.forge.clients import trailers as words
    from app.forge.core.auto import TOOLS_NOT_THERE

    tools = services.trailers
    present, installing, blocked = tools.tools_present(), tools.installing, tools.blocked
    problem = None
    if blocked:
        problem = t(words.BLOCKED_TEXT)
    elif tools.problem and not present and not installing:
        problem = t(words.INSTALL_FAILED, reason=tools.problem)
    return {
        "present": present,
        "installing": installing,
        "blocked": blocked,
        "fraction": round(min(max(tools.fraction, 0.0), 1.0), 3)
        if installing and tools.fraction is not None
        else None,
        "problem": problem,
        # The window's question (only when not present, installing or blocked), the words over its
        # progress bar, and what it says when a run goes on without trailers.
        "ask": {
            "title": t(words.ASK_TITLE),
            "text": t(words.ASK_TEXT),
            "download": t(words.ASK_DOWNLOAD),
            "skip": t(words.ASK_SKIP),
        },
        "installing_text": t(words.DOWNLOADING_TEXT),
        "without_text": None if present else t(words.BLOCKED_TEXT if blocked else TOOLS_NOT_THERE),
    }


class PhoneForgeExtras:
    def __init__(self, runtime: ForgeRuntime) -> None:
        self._runtime = runtime

    def routes(self) -> dict[tuple[str, str], Handler]:
        return {
            ("POST", "/v1/forge/scan"): forge_only(self._scan),
            ("POST", "/v1/forge/rules/preview"): forge_only(self._preview),
            ("GET", "/v1/video-tools"): manager_only(self._video_tools),
            ("POST", "/v1/video-tools/install"): here_only(self._install),
        }

    async def _scan(self, request: Request) -> Reply:
        services = self._runtime.services
        if services is None:
            return _starting()
        from app.forge.core.auto import scan_message

        result = await services.auto.scan_now()  # None while nothing is watched
        log.info("A device had the download folders looked at")
        return Reply(200, {"message": scan_message(result, time.time())})

    async def _preview(self, request: Request) -> Reply:
        services = self._runtime.services
        if services is None:
            return _starting()
        from app.forge.models.rules import Rule

        rule = request.body.get("rule")
        if not isinstance(rule, dict) or request.body.keys() - {"rule"}:
            return bad_request()
        try:  # a rule as GET gave it may come back with its `notes` and `row`: ignored
            parsed = Rule.model_validate(rule)
        except ValidationError:
            return bad_request()
        outcome = await services.rules_page.preview(parsed, services.ignored.snapshot())
        if outcome is None:
            return bad_request()
        return Reply(200, outcome.model_dump(mode="json"))

    async def _video_tools(self, request: Request) -> Reply:
        services = self._runtime.services
        if services is None:
            return _starting()
        return Reply(200, _tools(services))

    async def _install(self, request: Request) -> Reply:
        services = self._runtime.services
        if services is None:
            return _starting()
        if services.trailers.blocked:  # Windows refuses them: nothing to fetch
            from app.forge.clients.trailers import BLOCKED_TEXT

            return error_reply(409, "failed", t(BLOCKED_TEXT))
        services.install_trailer_tools()
        log.info("A device asked for the video tools to be downloaded")
        return Reply(202, _tools(services))
