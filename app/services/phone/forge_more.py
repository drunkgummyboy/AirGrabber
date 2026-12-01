"""Three more of MediaForge's page for the desktop app (contract docs/companion/2026-11-30-forge-more-contract.md;
hello's `"forge_more": true`), as today's window has them (docs/forge/PAGE.md), over the Forge services the
MediaForge session made for them:

- **Subtitles by hand (CC ▾)**, `services.subtitle_requests` (app/forge/core/subtitle_requests.py):
  `GET /v1/forge/subtitles/offer`, `POST /v1/forge/history/{id}/subtitles` (a run's video rows) and
  `POST /v1/forge/queue/subtitles` (done queue files). A request answers at once and runs in the background,
  one try per video, journaled in its run (Undo takes it); each row's state is in the lists
  (`/v1/forge/history/{id}`'s files' `cc`, the queue files' `cc`), and every change posts the notice
  `forge_subtitles` (`GET /v1/events`), so the app reads them again instead of polling.
- **Leave it alone ▾**, `services.leave_alone` (app/forge/core/leave_alone.py), for any queue file not finished,
  watched or added by hand, as `{id, path_key}`: `POST /v1/forge/leave-alone/choices` (the menu) and
  `POST /v1/forge/leave-alone` (`scope` file or folder).
- **The preset card**, `services.hand_queue`: `GET /v1/forge/queue/card-options`, `PUT /v1/forge/queue/card`,
  `POST /v1/forge/queue/use-for-all`, `…/save-to-preset`, `…/save-as-preset` and `GET /v1/forge/queue/preview`.

Managers only (403 `not_manager`); 503 `forge_starting` until Forge runs. Logs: counts and outcomes only, never
a path, a file's or a preset's name.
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
    manager_only,
)

if TYPE_CHECKING:
    from app.forge.runtime import ForgeRuntime
    from app.forge.services import ForgeServices

log = logging.getLogger(__name__)

MAX_ITEMS = 500
MAX_TEXT = 500  # a preset's name or a Custom rule: longer than any real one
STARTING_TEXT = N_("The Forge is still starting, so try again in a moment.")
_KINDS = {"movie", "episode"}
_FOR_ALL = {"movies", "series", "all"}
_CARD_FIELDS = {"ids", "preset", "extras", "custom", "custom_off"}


def _starting() -> Reply:
    return error_reply(503, "forge_starting", t(STARTING_TEXT))


def _whole(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value >= 0


def _ids(value: object) -> list[int] | None:
    """A list of ids, at most MAX_ITEMS; None when it isn't one."""
    if not isinstance(value, list) or not value or len(value) > MAX_ITEMS:
        return None
    if not all(_whole(one) for one in value):
        return None
    return [int(one) for one in value]


def _languages(value: object) -> list[str] | None:
    if not isinstance(value, list) or not value or not all(isinstance(code, str) for code in value):
        return None
    return list(dict.fromkeys(value))


def _pairs(value: object) -> list[tuple[int, str]] | None:
    """`[{id, path_key}]` as the services' (id, file_key) pairs; None when it isn't that."""
    if not isinstance(value, list) or not value or len(value) > MAX_ITEMS:
        return None
    pairs: list[tuple[int, str]] = []
    for one in value:
        if not isinstance(one, dict):
            return None
        item_id, key = one.get("id"), one.get("path_key")
        if not isinstance(item_id, int) or not _whole(item_id) or not isinstance(key, str) or not key:
            return None
        pairs.append((item_id, key))
    return pairs


def _text(value: object) -> str | None:
    return value if isinstance(value, str) and len(value) <= MAX_TEXT else None


def _device(request: Request) -> str:
    return request.phone.id if request.phone is not None else "?"


async def _queue(services: ForgeServices) -> list[dict[str, Any]]:
    from app.services.phone.forge_pages import queue_page

    files: list[dict[str, Any]] = (await queue_page(services))["files"]
    return files


class PhoneForgeMore:
    def __init__(self, runtime: ForgeRuntime) -> None:
        self._runtime = runtime

    def routes(self) -> dict[tuple[str, str], Handler]:
        return {
            ("GET", "/v1/forge/subtitles/offer"): manager_only(self._offer),
            ("POST", "/v1/forge/history/{id}/subtitles"): manager_only(self._history_subtitles),
            ("POST", "/v1/forge/queue/subtitles"): manager_only(self._queue_subtitles),
            ("POST", "/v1/forge/leave-alone/choices"): manager_only(self._leave_choices),
            ("POST", "/v1/forge/leave-alone"): manager_only(self._leave),
            ("GET", "/v1/forge/queue/card-options"): manager_only(self._card_options),
            ("PUT", "/v1/forge/queue/card"): manager_only(self._card),
            ("POST", "/v1/forge/queue/use-for-all"): manager_only(self._use_for_all),
            ("POST", "/v1/forge/queue/save-to-preset"): manager_only(self._save_to_preset),
            ("POST", "/v1/forge/queue/save-as-preset"): manager_only(self._save_as_preset),
            ("GET", "/v1/forge/queue/preview"): manager_only(self._preview),
        }

    def _services(self) -> ForgeServices | None:
        return self._runtime.services

    # -- subtitles -------------------------------------------------------------------------------

    async def _offer(self, request: Request) -> Reply:
        services = self._services()
        if services is None:
            return _starting()
        return Reply(200, services.subtitle_requests.offer().model_dump(mode="json"))

    async def _history_subtitles(self, request: Request) -> Reply:
        services = self._services()
        if services is None:
            return _starting()
        run_id = request.query.get("id", "")
        op_ids, languages = _ids(request.body.get("op_ids")), _languages(request.body.get("languages"))
        if not run_id.isdigit() or len(run_id) > 12 or op_ids is None or languages is None:
            return bad_request()
        started = await services.subtitle_requests.fetch_history(int(run_id), op_ids, languages)
        log.info("Device %s asked for subtitles in History: %s", _device(request), started.started)
        return Reply(200, started.model_dump(mode="json"))

    async def _queue_subtitles(self, request: Request) -> Reply:
        services = self._services()
        if services is None:
            return _starting()
        ids, languages = _ids(request.body.get("ids")), _languages(request.body.get("languages"))
        if ids is None or languages is None:
            return bad_request()
        started = await services.subtitle_requests.fetch_queue(ids, languages)
        log.info("Device %s asked for subtitles in the queue: %s", _device(request), started.started)
        return Reply(200, started.model_dump(mode="json"))

    # -- leave it alone --------------------------------------------------------------------------

    async def _leave_choices(self, request: Request) -> Reply:
        services = self._services()
        if services is None:
            return _starting()
        pairs = _pairs(request.body.get("items"))
        if pairs is None:
            return bad_request()
        return Reply(200, services.leave_alone.choices(pairs).model_dump(mode="json"))

    async def _leave(self, request: Request) -> Reply:
        services = self._services()
        if services is None:
            return _starting()
        pairs, scope = _pairs(request.body.get("items")), request.body.get("scope")
        if pairs is None or scope not in ("file", "folder"):
            return bad_request()
        leave = services.leave_alone
        left = await (leave.leave_files(pairs) if scope == "file" else leave.leave_folder(pairs))
        if left.problem:
            return error_reply(409, "failed", left.message)
        log.info("Device %s left %d file(s) alone (%s)", _device(request), left.left, scope)
        return Reply(200, {"left": left.left, "message": left.message})

    # -- the preset card -------------------------------------------------------------------------

    async def _card_options(self, request: Request) -> Reply:
        from app.forge.models.media import MediaKind

        services = self._services()
        if services is None:
            return _starting()
        kind = request.query.get("kind", "")
        if kind not in _KINDS:
            return bad_request()
        buttons = services.hand_queue.card_options(MediaKind(kind))
        return Reply(200, {"buttons": [button.model_dump(mode="json") for button in buttons]})

    async def _card(self, request: Request) -> Reply:
        services = self._services()
        if services is None:
            return _starting()
        body = request.body
        ids = _ids(body.get("ids"))
        preset, extras, custom = body.get("preset"), body.get("extras"), body.get("custom")
        custom_off = body.get("custom_off", False)
        if (
            ids is None
            or body.keys() - _CARD_FIELDS
            or (preset is not None and not _text(preset))
            or (extras is not None and not isinstance(extras, dict))
            or (custom is not None and _text(custom) is None)
            or not isinstance(custom_off, bool)
            or (preset is None and extras is None and custom is None and not custom_off)
        ):
            return bad_request()
        problem = await services.hand_queue.change_card(
            ids, preset=preset, extras=extras, custom=custom, custom_off=custom_off
        )
        if problem is not None:
            return error_reply(400, "bad_request", problem)
        log.info("Device %s changed the preset card for %d file(s)", _device(request), len(ids))
        return Reply(200, {"files": await _queue(services)})

    async def _use_for_all(self, request: Request) -> Reply:
        services = self._services()
        if services is None:
            return _starting()
        ids, kinds = _ids(request.body.get("ids")), request.body.get("kinds")
        if ids is None or kinds not in _FOR_ALL:
            return bad_request()
        used = await services.hand_queue.use_for_all(ids, kinds)
        return Reply(200, {**used.model_dump(mode="json"), "files": await _queue(services)})

    async def _save_to_preset(self, request: Request) -> Reply:
        services = self._services()
        if services is None:
            return _starting()
        ids = _ids(request.body.get("ids"))
        if ids is None:
            return bad_request()
        saved = await services.hand_queue.save_to_preset(ids)
        return Reply(200, {**saved.model_dump(mode="json"), "files": await _queue(services)})

    async def _save_as_preset(self, request: Request) -> Reply:
        services = self._services()
        if services is None:
            return _starting()
        ids, name = _ids(request.body.get("ids")), _text(request.body.get("name"))
        replace = request.body.get("replace", False)
        if ids is None or not name or not name.strip() or not isinstance(replace, bool):
            return bad_request()
        saved = await services.hand_queue.save_as_preset(ids, name.strip(), replace=replace)
        return Reply(200, {**saved.model_dump(mode="json"), "files": await _queue(services)})

    async def _preview(self, request: Request) -> Reply:
        services = self._services()
        if services is None:
            return _starting()
        raw = request.query.get("ids", "")
        ids: list[int] | None = None
        if raw:
            parts = raw.split(",")
            if len(parts) > MAX_ITEMS or not all(part.isdigit() and len(part) <= 12 for part in parts):
                return bad_request()
            ids = [int(part) for part in parts]
        outcome = await services.hand_queue.preview(ids)
        return Reply(200, outcome.model_dump(mode="json"))
