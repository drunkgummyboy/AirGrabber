"""MediaForge's History › Activity for the desktop app (contract docs/companion/2026-11-30-old-window-contract.md,
§20; hello's `"forge_activity": true`): the window's own Activity lines (`ForgeServices.activity`, the
`ActivityFeed` its panel shows: what Forge did, Preview's lines among them, in the interface language), newest last.

- `GET /v1/forge/activity?after=<n>`: `{"total": n, "lines": [{"text", "level": "info" | "warning" | "error",
  "success"}]}`. `total` counts every line said this run; with `after` (a `total` read before) only the lines said
  since (at most the feed's last MAX_LINES). Without `after`: every line kept.
- The notice `forge_activity` (no values) when lines were added, at most one a second.

Managers only (403 `not_manager`); before MediaForge runs, nothing: `{"total": 0, "lines": []}`. The lines may name a
file: they go to the device, never to the log.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from typing import TYPE_CHECKING, Any

from app.services.phone.server import (
    Handler,
    Reply,
    Request,
    bad_request,
    forge_only,
)

if TYPE_CHECKING:
    from app.forge.core.activity import ActivityLine
    from app.forge.runtime import ForgeRuntime
    from app.forge.services import ForgeServices

log = logging.getLogger(__name__)


def _level(level: int) -> str:
    if level >= logging.ERROR:
        return "error"
    if level >= logging.WARNING:
        return "warning"
    return "info"


def line_json(line: ActivityLine) -> dict[str, Any]:
    return {"text": line.text, "level": _level(line.level), "success": line.success}


class PhoneForgeActivity:
    def __init__(self, runtime: ForgeRuntime) -> None:
        self._runtime = runtime
        self._total = 0  # every line said this run (the feed keeps only its last MAX_LINES)

    def watch(self, started: ForgeServices, changed: Callable[[], object]) -> None:
        """Count the feed's lines from MediaForge's start on, and tell `changed` (a notice)."""

        def heard(_line: ActivityLine) -> None:
            self._total += 1
            changed()

        self._total = len(started.activity.lines())
        started.activity.subscribe(heard)

    def routes(self) -> dict[tuple[str, str], Handler]:
        return {("GET", "/v1/forge/activity"): forge_only(self._lines)}

    async def _lines(self, request: Request) -> Reply:
        raw = request.query.get("after", "")
        if raw and not (raw.isascii() and raw.isdigit() and len(raw) <= 12):
            return bad_request()
        services = self._runtime.services
        if services is None:
            return Reply(200, {"total": 0, "lines": []})
        kept = services.activity.lines()
        total = max(self._total, len(kept))
        if raw:
            new = max(0, total - int(raw))
            kept = kept[len(kept) - min(new, len(kept)) :] if new else ()
        return Reply(200, {"total": total, "lines": [line_json(line) for line in kept]})
