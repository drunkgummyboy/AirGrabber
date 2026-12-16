"""Settings › Sorting's two boxes for the desktop app (contract docs/companion/2026-11-30-old-window-contract.md,
§18; hello's `"sorting_boxes": true`), from MediaForge's own service (`ForgeServices.sorting_boxes`,
app/forge/core/sorting_boxes.py), which the window's boxes use too:

- `GET /v1/forge/sorting/ignored`: the "Ignored" box (what Sorting leaves alone): its title, hint, rows (`id`, `name`,
  `folder`, `text`), its empty line and the button's words. An entry goes by its name only.
- `POST /v1/forge/sorting/ignored/{id}/stop`: "Stop ignoring"; `…/again`: its Undo (an entry stopped this run).
- `GET /v1/forge/sorting/airgrabber`: the "AirGrabber's downloads" box: its folders (`id`, `path` as the window
  shows it, `text` why or why not it is watched, `bright`, `can_add`), what to choose in Settings › Folders (`ask`)
  and the add button's words.
- `POST /v1/forge/sorting/airgrabber/{id}/add-rule`: "Add a rule for this folder" (stored as Sorting stores it).

An action answers `{"done", "problem", "box"}` (the box as it is afterward; `problem` the window's words when it
couldn't). The notice `forge_sorting` (no values) when either box changes (an ignore change, MediaForge's settings).
Managers only (403 `not_manager`); 503 `forge_starting` until MediaForge runs. Logs: the action only, never a name
or a folder.
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Any

from app.i18n import N_, t
from app.services.phone.server import (
    Handler,
    Reply,
    Request,
    bad_request,
    error_reply,
    forge_only,
)

if TYPE_CHECKING:
    from app.forge.runtime import ForgeRuntime
    from app.forge.services import ForgeServices

log = logging.getLogger(__name__)

STARTING_TEXT = N_("The Forge is still starting, so try again in a moment.")
ID_LONGEST = 512


def _starting() -> Reply:
    return error_reply(503, "forge_starting", t(STARTING_TEXT))


class PhoneForgeSorting:
    def __init__(self, runtime: ForgeRuntime) -> None:
        self._runtime = runtime

    def routes(self) -> dict[tuple[str, str], Handler]:
        return {
            ("GET", "/v1/forge/sorting/ignored"): forge_only(self._ignored),
            ("POST", "/v1/forge/sorting/ignored/{id}/stop"): forge_only(self._stop),
            ("POST", "/v1/forge/sorting/ignored/{id}/again"): forge_only(self._again),
            ("GET", "/v1/forge/sorting/airgrabber"): forge_only(self._airgrabber),
            ("POST", "/v1/forge/sorting/airgrabber/{id}/add-rule"): forge_only(self._add_rule),
        }

    def _entry(self, request: Request) -> str | None:
        raw = request.query.get("id", "")
        return raw if 0 < len(raw) <= ID_LONGEST else None

    async def _ignored(self, request: Request) -> Reply:
        services = self._runtime.services
        if services is None:
            return _starting()
        return Reply(200, services.sorting_boxes.ignored_box().model_dump(mode="json"))

    async def _airgrabber(self, request: Request) -> Reply:
        services = self._runtime.services
        if services is None:
            return _starting()
        return Reply(200, services.sorting_boxes.airgrabber_box().model_dump(mode="json"))

    async def _changed(self, services: ForgeServices, changed: Any, box: Any, what: str) -> Reply:
        log.info("Sorting: a device's %s %s", what, "done" if changed.done else "refused")
        return Reply(200, {"done": changed.done, "problem": changed.problem, "box": box.model_dump(mode="json")})

    async def _stop(self, request: Request) -> Reply:
        services, entry = self._runtime.services, self._entry(request)
        if services is None:
            return _starting()
        if entry is None:
            return bad_request()
        changed = await services.sorting_boxes.stop_ignoring(entry)
        return await self._changed(services, changed, services.sorting_boxes.ignored_box(), "stop ignoring")

    async def _again(self, request: Request) -> Reply:
        services, entry = self._runtime.services, self._entry(request)
        if services is None:
            return _starting()
        if entry is None:
            return bad_request()
        changed = await services.sorting_boxes.ignore_again(entry)
        return await self._changed(services, changed, services.sorting_boxes.ignored_box(), "ignore again")

    async def _add_rule(self, request: Request) -> Reply:
        services, entry = self._runtime.services, self._entry(request)
        if services is None:
            return _starting()
        if entry is None:
            return bad_request()
        changed = await services.sorting_boxes.add_rule_for(entry)
        return await self._changed(services, changed, services.sorting_boxes.airgrabber_box(), "rule for a folder")
