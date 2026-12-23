"""MediaForge's pages in the app, the routes over its services (docs/companion/
2026-11-29-forge-pages-contract.md; `/v1/hello` says `"forge_pages": true`). The Forge side is the
MediaForge session's (app/forge/core/owner_waits.py, adding.py, rules_page.py, history_page.py);
this file only checks what a device sends and shapes the answers.

- `POST /v1/forge/move` {items: [{id, path_key}]}: the watched files that wait for the owner (`GET
  /v1/forge`'s `ready`, forge.py) moved where their rules send them, as the PC's "Forge this".
- `POST /v1/forge/add` {paths, preset}: files and folders into the queue, as Explorer's menu and a
  drop do (paths as the server sees them; nothing is renamed: the app shows the queue).
- `GET /v1/forge/rules`, `PATCH /v1/forge/rules/{id}` {on?, mode?}, `POST /v1/forge/rules/{id}/move`
  {to}, `DELETE /v1/forge/rules/{id}`, `PUT /v1/forge/rules` {rules?, changes?}: Settings ›
  Sorting's rules and the page's settings, all or nothing; a refusal is 409 `rule_refused` with the
  PC's own sentence and the page as it is.
- `GET /v1/forge/history?q=&offset=&limit=`, `GET /v1/forge/history/{run}`, `POST
  /v1/forge/history/{run}/undo` {op_ids?}: History and its Undo.
- The queue of files added by hand (`hand_queue`, app/forge/core/hand_queue.py): `GET
  /v1/forge/queue`, `PUT /v1/forge/queue/preset` {ids, preset}, `POST /v1/forge/queue/forge`
  {ids?, top?} (`top`: TMDB's top result for the unsure ones first; a band's Forge this sends its
  files' queue ids and a watched download is one of them: those that wait for the owner go where
  their rules send them, `OwnerWaits.forge_now`, and count in `renamed`), `POST /v1/forge/queue/undo`
  {ids}, `POST /v1/forge/queue/clear` {what}, and a file's
  match: `GET /v1/forge/queue/{id}/search?path_key=&q=`, `POST /v1/forge/queue/{id}/choose`
  {path_key, tmdb_id}.
- Naming (`naming_page`, app/forge/core/naming_page.py): `GET /v1/forge/naming`, `POST
  /v1/forge/presets` {preset}, `PUT /v1/forge/presets/{name}` {preset}, `DELETE
  /v1/forge/presets/{name}`, `GET /v1/forge/presets/sample?format=&type=`, `PUT
  /v1/forge/naming/language` {code}, `DELETE /v1/forge/matches/{key}`, `DELETE /v1/forge/matches`;
  a refusal is 409 `naming_refused` with the PC's sentence and the page.
- The library tools (`library_tools`, app/forge/core/library_tools.py): `POST
  /v1/forge/library/fix`, `GET /v1/forge/library/duplicates`, `POST
  /v1/forge/library/duplicates/move` {scan, ids?, place?}.

Library managers only (403 `not_manager`), as the rest of `/v1/forge`; while MediaForge starts, 503
`forge_starting`. Logs: counts and the device's id; never a path, a file's or a rule's name.
"""

from __future__ import annotations

import logging
from datetime import datetime
from typing import TYPE_CHECKING, Any

from pydantic import ValidationError

from app.i18n import N_, t
from app.models.domain import TMDB_IMAGE_BASE
from app.services.phone.server import (
    Handler,
    Reply,
    Request,
    bad_request,
    error_reply,
    forge_only,
)

if TYPE_CHECKING:
    from app.forge.core.hand_queue import ForgeOutcome
    from app.forge.core.naming_page import NamingSaved
    from app.forge.core.owner_waits import MoveOutcome
    from app.forge.core.rules_page import RulesPage, RulesSaved
    from app.forge.models.preset import Preset
    from app.forge.models.rules import RuleMode
    from app.forge.runtime import ForgeRuntime
    from app.forge.services import ForgeServices

log = logging.getLogger(__name__)

MAX_PATHS = 500
MAX_ITEMS = 500
MAX_QUERY = 200
HISTORY_LIMIT = 50
MAX_FORMAT = 500  # a preset's format: longer than any real one
POSTER_SIZE = "w342"  # as /v1/forge's candidates (forge.py)

STARTING_TEXT = N_("The Forge is still starting, so try again in a moment.")
NO_RUN_TEXT = N_("That run isn't in MediaForge's History any more.")
NO_RULE_TEXT = N_("That rule isn't there any more, so open the page again.")


def _starting() -> Reply:
    return error_reply(503, "forge_starting", t(STARTING_TEXT))


def _whole(value: object, *, low: int = 0) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value >= low


def _device(request: Request) -> str:
    return request.phone.id if request.phone is not None else "?"


def rules_page_json(page: RulesPage, services: ForgeServices | None = None) -> dict[str, Any]:
    """The rules page; with `services` also each rule's `row` (its row in the window's list,
    app/forge/core/rule_rows.py's `row_look`, in words) and the page's `status` (the Watch folders
    switch's dot and line: the renamer's last status; added 2026-11-30, hello's `sorting_page`)."""
    from app.forge.core.card_options import OPTION_LABELS
    from app.forge.core.rule_preview import TICKS_NOTE
    from app.forge.models.media import MediaKind
    from app.forge.models.rules import KIND_EXTRAS

    rows: list[dict[str, Any] | None] = [None] * len(page.rules)
    status: dict[str, str] | None = None
    if services is not None:
        from app.forge.core.rule_rows import row_look  # not at import time: no Forge module at the start

        settings = services.settings.current
        rows = [row_look(rule, settings)._asdict() for rule in page.rules]
        for row in rows:
            if row is not None:
                row["chips"] = list(row["chips"])
        auto = services.auto
        heard = auto.last_status if auto.last_status is not None else auto.status([])
        status = {"state": heard.state, "text": heard.text}
    return {
        "rules": [
            {
                **rule.model_dump(mode="json"),
                "notes": [note.model_dump() for note in notes],
                **({"row": row} if row is not None else {}),
            }
            for rule, notes, row in zip(page.rules, page.notes, rows, strict=True)
        ],
        **({"status": status} if status is not None else {}),
        "presets": [choice.model_dump(mode="json") for choice in page.presets],
        # The rule editor: the extras per kind in its order and words (a rule's own changes are
        # `shows.extras` / `films.extras`, over its preset's `extras`), its line under them, and
        # the folders AirGrabber's rule watches.
        "extra_choices": {
            name: [{"key": key, "label": t(OPTION_LABELS[key])} for key in KIND_EXTRAS[kind]]
            for name, kind in (("shows", MediaKind.EPISODE), ("films", MediaKind.MOVIE))
        },
        "ticks_note": t(TICKS_NOTE),
        "download_folders": list(page.download_folders),
        "series_folder": page.series_folder,
        "movies_folder": page.movies_folder,
        "automatic": page.automatic,
        "clean_downloads": page.clean_downloads,
        "notify_needs": page.notify_needs,
        "daily_summary": page.daily_summary,
        "remove_after_forge": page.remove_after_forge,
    }


class PhoneForgePages:
    def __init__(self, runtime: ForgeRuntime) -> None:
        self._runtime = runtime

    def routes(self) -> dict[tuple[str, str], Handler]:
        return {
            ("POST", "/v1/forge/move"): forge_only(self._move),
            ("POST", "/v1/forge/add"): forge_only(self._add),
            ("GET", "/v1/forge/rules"): forge_only(self._rules),
            ("PUT", "/v1/forge/rules"): forge_only(self._save_rules),
            ("PATCH", "/v1/forge/rules/{id}"): forge_only(self._change_rule),
            ("POST", "/v1/forge/rules/{id}/move"): forge_only(self._move_rule),
            ("DELETE", "/v1/forge/rules/{id}"): forge_only(self._delete_rule),
            ("GET", "/v1/forge/history"): forge_only(self._history),
            ("GET", "/v1/forge/history/{id}"): forge_only(self._run_files),
            ("POST", "/v1/forge/history/{id}/undo"): forge_only(self._undo),
            ("GET", "/v1/forge/queue"): forge_only(self._queue),
            ("PUT", "/v1/forge/queue/preset"): forge_only(self._queue_preset),
            ("POST", "/v1/forge/queue/forge"): forge_only(self._queue_forge),
            ("POST", "/v1/forge/queue/undo"): forge_only(self._queue_undo),
            ("POST", "/v1/forge/queue/clear"): forge_only(self._queue_clear),
            ("POST", "/v1/forge/queue/remove"): forge_only(self._queue_remove),
            ("GET", "/v1/forge/queue/{id}/search"): forge_only(self._queue_search),
            ("POST", "/v1/forge/queue/{id}/choose"): forge_only(self._queue_choose),
            ("GET", "/v1/forge/naming"): forge_only(self._naming),
            ("PUT", "/v1/forge/naming/language"): forge_only(self._naming_language),
            ("GET", "/v1/forge/presets/sample"): forge_only(self._preset_sample),
            ("POST", "/v1/forge/presets"): forge_only(self._preset_add),
            ("PUT", "/v1/forge/presets/{name}"): forge_only(self._preset_change),
            ("DELETE", "/v1/forge/presets/{name}"): forge_only(self._preset_delete),
            ("DELETE", "/v1/forge/matches"): forge_only(self._matches_forget_all),
            ("DELETE", "/v1/forge/matches/{key}"): forge_only(self._match_forget),
            ("POST", "/v1/forge/library/fix"): forge_only(self._library_fix),
            ("GET", "/v1/forge/library/duplicates"): forge_only(self._duplicates),
            ("POST", "/v1/forge/library/duplicates/move"): forge_only(self._duplicates_move),
        }

    def _services(self) -> ForgeServices | None:
        return self._runtime.services

    # -- moving and adding -----------------------------------------------------------------------

    async def _move(self, request: Request) -> Reply:
        services = self._services()
        if services is None:
            return _starting()
        items = request.body.get("items")
        if not isinstance(items, list) or not items or len(items) > MAX_ITEMS:
            return bad_request()
        wanted: list[tuple[int, str]] = []
        for item in items:
            if not isinstance(item, dict):
                return bad_request()
            item_id, key = item.get("id"), item.get("path_key")
            if not _whole(item_id) or not isinstance(key, str) or not key:
                return bad_request()
            assert isinstance(item_id, int)
            wanted.append((item_id, key))
        outcome = await services.owner_waits.move_now(wanted)
        log.info(
            "Device %s moved %d waiting file(s) (%d held, %d failed, %d gone)",
            _device(request), outcome.moved, outcome.held, outcome.failed, outcome.gone,
        )
        return Reply(200, outcome.model_dump())

    async def _add(self, request: Request) -> Reply:
        services = self._services()
        if services is None:
            return _starting()
        paths, preset = request.body.get("paths"), request.body.get("preset")
        if (
            not isinstance(paths, list)
            or not paths
            or len(paths) > MAX_PATHS
            or not all(isinstance(path, str) and path.strip() for path in paths)
            or not (preset is None or (isinstance(preset, str) and preset))
        ):
            return bad_request()
        outcome = await services.adding.add([path.strip() for path in paths], preset)
        log.info("Device %s added %d file(s) to the queue", _device(request), outcome.added)
        if outcome.problem:  # refused, or not read in time: nothing added
            return error_reply(409, "failed", outcome.message)
        return Reply(
            200, {"added": outcome.added, "ids": list(outcome.ids), "message": outcome.message}
        )

    # -- the rules -------------------------------------------------------------------------------

    async def _rules(self, request: Request) -> Reply:
        services = self._services()
        if services is None:
            return _starting()
        return Reply(200, rules_page_json(await services.rules_page.page(), services))

    async def _saved(self, services: ForgeServices, saved: RulesSaved, what: str) -> Reply:
        page = saved.page if saved.page is not None else await services.rules_page.page()
        if not saved.saved:
            log.info("A device's rules change was refused (%s)", what)
            return Reply(
                409,
                {
                    "error": "rule_refused",
                    "message": saved.problem,
                    "page": rules_page_json(page, services),
                },
            )
        log.info("A device changed the rules (%s)", what)
        return Reply(200, rules_page_json(page, services))

    def _rule_id(self, request: Request) -> int | None:
        text = request.query.get("id", "")
        return int(text) if text.isascii() and text.isdigit() and len(text) <= 9 else None

    async def _change_rule(self, request: Request) -> Reply:
        services = self._services()
        if services is None:
            return _starting()
        rule_id = self._rule_id(request)
        body = request.body
        unknown = body.keys() - {"on", "mode"}
        on, mode = body.get("on"), body.get("mode")
        if (
            rule_id is None
            or unknown
            or not body
            or ("on" in body and not isinstance(on, bool))
            or ("mode" in body and mode not in ("auto", "manual"))
        ):
            return bad_request()
        if not await self._known(services, rule_id):
            return error_reply(404, "not_found", t(NO_RULE_TEXT))
        saved: RulesSaved | None = None
        if isinstance(on, bool):
            saved = await services.rules_page.set_on(rule_id, on)
            if not saved.saved:
                return await self._saved(services, saved, "on")
        if mode in ("auto", "manual"):
            chosen: RuleMode = "auto" if mode == "auto" else "manual"
            saved = await services.rules_page.set_mode(rule_id, chosen)
        assert saved is not None
        return await self._saved(services, saved, ", ".join(sorted(body)))

    async def _known(self, services: ForgeServices, rule_id: int) -> bool:
        page = await services.rules_page.page()
        return any(rule.id == rule_id for rule in page.rules)

    async def _move_rule(self, request: Request) -> Reply:
        services = self._services()
        if services is None:
            return _starting()
        rule_id, to = self._rule_id(request), request.body.get("to")
        if rule_id is None or not _whole(to):
            return bad_request()
        assert isinstance(to, int)
        if not await self._known(services, rule_id):
            return error_reply(404, "not_found", t(NO_RULE_TEXT))
        return await self._saved(services, await services.rules_page.move(rule_id, to), "order")

    async def _delete_rule(self, request: Request) -> Reply:
        services = self._services()
        if services is None:
            return _starting()
        rule_id = self._rule_id(request)
        if rule_id is None:
            return bad_request()
        if not await self._known(services, rule_id):
            return error_reply(404, "not_found", t(NO_RULE_TEXT))
        return await self._saved(services, await services.rules_page.delete(rule_id), "delete")

    async def _save_rules(self, request: Request) -> Reply:
        from app.forge.models.rules import Rule

        services = self._services()
        if services is None:
            return _starting()
        body = request.body
        if body.keys() - {"rules", "changes"} or not body:
            return bad_request()
        rules = body.get("rules")
        changes = body.get("changes", {})
        if not isinstance(changes, dict) or not (rules is None or isinstance(rules, list)):
            return bad_request()
        try:
            parsed = (
                None
                if rules is None
                else [Rule.model_validate(_without_notes(rule)) for rule in rules]
            )
        except (ValidationError, TypeError):
            return bad_request()
        saved = await services.rules_page.save(parsed, changes)
        what = ", ".join([*(["rules"] if parsed is not None else []), *sorted(changes)])
        return await self._saved(services, saved, what or "nothing")

    # -- History ---------------------------------------------------------------------------------

    async def _history(self, request: Request) -> Reply:
        services = self._services()
        if services is None:
            return _starting()
        query = request.query.get("q", "")
        offset_text = request.query.get("offset", "0")
        limit_text = request.query.get("limit", str(HISTORY_LIMIT))
        if (
            len(query) > MAX_QUERY
            or not offset_text.isdigit()
            or not limit_text.isdigit()
            or not 1 <= int(limit_text) <= HISTORY_LIMIT
        ):
            return bad_request()
        found = await services.history_page.runs(
            query, offset=int(offset_text), limit=int(limit_text)
        )
        return Reply(
            200,
            {"runs": [_run(run) for run in found.runs], "more": found.more},
        )

    async def _run_files(self, request: Request) -> Reply:
        services = self._services()
        if services is None:
            return _starting()
        run_id = self._rule_id(request)
        if run_id is None:
            return bad_request()
        files = await services.history_page.files(run_id)
        if not files:
            return error_reply(404, "not_found", t(NO_RUN_TEXT))
        return Reply(200, {"files": [one.model_dump(mode="json") for one in files]})

    async def _undo(self, request: Request) -> Reply:
        services = self._services()
        if services is None:
            return _starting()
        run_id = self._rule_id(request)
        op_ids = request.body.get("op_ids")
        if run_id is None or not (
            op_ids is None
            or (isinstance(op_ids, list) and op_ids and all(_whole(op) for op in op_ids))
        ):
            return bad_request()
        outcome = await services.history_page.undo(run_id, op_ids)
        log.info("Device %s undid %d file(s) of a run", _device(request), outcome.undone)
        body = outcome.model_dump()
        body["skipped"] = [{"file_name": name, "why": why} for name, why in outcome.skipped]
        return Reply(200, body)


    # -- the queue of files added by hand ---------------------------------------------------------

    async def _queue_page(self, services: ForgeServices) -> dict[str, Any]:
        return await queue_page(services)

    async def _queue(self, request: Request) -> Reply:
        services = self._services()
        if services is None:
            return _starting()
        return Reply(200, await self._queue_page(services))

    async def _queue_preset(self, request: Request) -> Reply:
        services = self._services()
        if services is None:
            return _starting()
        ids, preset = _ids(request.body.get("ids")), request.body.get("preset")
        if ids is None or not isinstance(preset, str) or not preset:
            return bad_request()
        problem = await services.hand_queue.set_preset(ids, preset)
        if problem is not None:
            return error_reply(400, "bad_request", problem)
        log.info("Device %s chose a preset for %d file(s)", _device(request), len(ids))
        return Reply(200, await self._queue_page(services))

    async def _queue_forge(self, request: Request) -> Reply:
        services = self._services()
        if services is None:
            return _starting()
        raw = request.body.get("ids")
        ids = None if raw is None else _ids(raw)
        top = request.body.get("top", False)  # "Use top results" for the unsure ones
        if (raw is not None and ids is None) or not isinstance(top, bool):
            return bad_request()
        outcome = await services.hand_queue.forge(ids, top=top)
        # The downloads that wait for the owner (a Manual rule, a first look) are in the app's
        # bands too, and their Forge this sends the same ids: they go where their rules send them.
        moved = await services.owner_waits.forge_now(ids)
        log.info(
            "Device %s renamed %d file(s) (%d failed, %d without a library folder) and moved "
            "%d waiting download(s) (%d still waiting, %d failed)",
            _device(request), outcome.renamed, outcome.failed, outcome.no_library,
            moved.moved, moved.held, moved.failed,
        )
        return Reply(200, {**_forged_together(outcome, moved), **await self._queue_page(services)})

    async def _queue_undo(self, request: Request) -> Reply:
        services = self._services()
        if services is None:
            return _starting()
        ids = _ids(request.body.get("ids"))
        if ids is None:
            return bad_request()
        outcome = await services.hand_queue.undo(ids)
        log.info("Device %s put back %d file(s)", _device(request), outcome.put_back)
        return Reply(200, {**outcome.model_dump(), **await self._queue_page(services)})

    async def _queue_clear(self, request: Request) -> Reply:
        services = self._services()
        if services is None:
            return _starting()
        what = request.body.get("what", "finished")
        if what not in ("finished", "all"):
            return bad_request()
        cleared = services.hand_queue.clear("all" if what == "all" else "finished")
        return Reply(200, {"cleared": cleared, **await self._queue_page(services)})

    async def _queue_remove(self, request: Request) -> Reply:
        """These files off the list, unless one is being renamed (the desktop app's confirm
        window's Cancel)."""
        services = self._services()
        if services is None:
            return _starting()
        ids = _ids(request.body.get("ids"))
        if ids is None:
            return bad_request()
        removed = services.hand_queue.remove(ids)
        log.info("Device %s took %d file(s) off the queue", _device(request), removed)
        return Reply(200, {"removed": removed, **await self._queue_page(services)})

    async def _queue_search(self, request: Request) -> Reply:
        services = self._services()
        if services is None:
            return _starting()
        item_id, key = self._rule_id(request), request.query.get("path_key", "")
        query = request.query.get("q", "")
        if item_id is None or not key or len(query) > MAX_QUERY:
            return bad_request()
        found = await services.hand_queue.search(item_id, key, query)
        if not found.found:
            return error_reply(410, "no_longer_there", found.message)
        if not found.candidates and found.message:  # TMDB couldn't be asked
            return error_reply(502, "failed", found.message)
        return Reply(
            200,
            {
                "candidates": [
                    {
                        "tmdb_id": one.tmdb_id,
                        "kind": one.kind.value,
                        "title": one.title,
                        "year": one.year,
                        "poster_url": (
                            f"{TMDB_IMAGE_BASE}{POSTER_SIZE}{one.poster_path}"
                            if one.poster_path
                            else None
                        ),
                    }
                    for one in found.candidates
                ]
            },
        )

    async def _queue_choose(self, request: Request) -> Reply:
        services = self._services()
        if services is None:
            return _starting()
        item_id = self._rule_id(request)
        key, tmdb_id = request.body.get("path_key"), request.body.get("tmdb_id")
        if item_id is None or not isinstance(key, str) or not key or not _whole(tmdb_id, low=1):
            return bad_request()
        assert isinstance(tmdb_id, int)
        outcome = await services.hand_queue.choose_match(item_id, key, tmdb_id)
        if not outcome.chosen:
            log.info("A device's match for a hand-added file wasn't taken")
            return error_reply(409, "failed", outcome.message)
        log.info("Device %s chose a hand-added file's match", _device(request))
        return Reply(200, await self._queue_page(services))


    # -- naming: presets, the names' language, remembered matches ---------------------------------

    async def _naming(self, request: Request) -> Reply:
        services = self._services()
        if services is None:
            return _starting()
        return Reply(200, (await services.naming_page.page()).model_dump(mode="json"))

    async def _named(self, services: ForgeServices, saved: NamingSaved, what: str) -> Reply:
        page = saved.page if saved.page is not None else await services.naming_page.page()
        body = page.model_dump(mode="json")
        if not saved.saved:
            log.info("A device's naming change was refused (%s)", what)
            return Reply(409, {"error": "naming_refused", "message": saved.problem, "page": body})
        log.info("A device changed the naming (%s)", what)
        return Reply(200, body)

    async def _naming_language(self, request: Request) -> Reply:
        services = self._services()
        if services is None:
            return _starting()
        code = request.body.get("code")
        if not isinstance(code, str) or not code:
            return bad_request()
        return await self._named(services, await services.naming_page.set_language(code), "language")

    async def _preset_sample(self, request: Request) -> Reply:
        from app.forge.core.naming_page import sample
        from app.forge.models.media import TypeHint

        fmt, kind = request.query.get("format", ""), request.query.get("type", "auto")
        if not fmt or len(fmt) > MAX_FORMAT or kind not in {hint.value for hint in TypeHint}:
            return bad_request()
        return Reply(200, sample(fmt, TypeHint(kind)).model_dump(mode="json"))

    def _preset_of(self, request: Request) -> Preset | None:
        from app.forge.models.preset import Preset

        body = request.body.get("preset")
        if not isinstance(body, dict) or len(str(body.get("format", ""))) > MAX_FORMAT:
            return None
        try:
            return Preset.model_validate({k: v for k, v in body.items() if k != "sample"})
        except ValidationError:
            return None

    async def _preset_add(self, request: Request) -> Reply:
        services = self._services()
        if services is None:
            return _starting()
        preset = self._preset_of(request)
        if preset is None:
            return bad_request()
        return await self._named(services, await services.naming_page.save_preset(preset), "add")

    async def _preset_change(self, request: Request) -> Reply:
        services = self._services()
        if services is None:
            return _starting()
        preset, old = self._preset_of(request), request.query.get("name", "")
        if preset is None or not old:
            return bad_request()
        saved = await services.naming_page.save_preset(preset, old_name=old)
        return await self._named(services, saved, "change")

    async def _preset_delete(self, request: Request) -> Reply:
        services = self._services()
        if services is None:
            return _starting()
        name = request.query.get("name", "")
        if not name:
            return bad_request()
        return await self._named(services, await services.naming_page.delete_preset(name), "delete")

    async def _match_forget(self, request: Request) -> Reply:
        services = self._services()
        if services is None:
            return _starting()
        key = request.query.get("key", "")
        if not key:
            return bad_request()
        return await self._named(services, await services.naming_page.forget_match(key), "match")

    async def _matches_forget_all(self, request: Request) -> Reply:
        services = self._services()
        if services is None:
            return _starting()
        saved = await services.naming_page.forget_all_matches()
        return await self._named(services, saved, "all matches")

    # -- the library tools: Fix my library, Find duplicates -------------------------------------

    async def _library_fix(self, request: Request) -> Reply:
        services = self._services()
        if services is None:
            return _starting()
        outcome = await services.library_tools.fix_library()
        log.info("Device %s put the library into the queue (%d file(s))", _device(request), outcome.added)
        if outcome.problem:
            return error_reply(409, "failed", outcome.message)
        return Reply(
            200, {"added": outcome.added, "ids": list(outcome.ids), "message": outcome.message}
        )

    async def _duplicates(self, request: Request) -> Reply:
        services = self._services()
        if services is None:
            return _starting()
        found = await services.library_tools.find_duplicates()
        if not found.found:  # no library folders, or they didn't answer in time
            return error_reply(409, "failed", found.message)
        log.info("Device %s looked for duplicates (%d found)", _device(request), len(found.duplicates))
        return Reply(200, found.model_dump(mode="json"))

    async def _duplicates_move(self, request: Request) -> Reply:
        services = self._services()
        if services is None:
            return _starting()
        scan, raw, place = request.body.get("scan"), request.body.get("ids"), request.body.get("place")
        ids = None if raw is None else _ids(raw)
        if (
            not isinstance(scan, str)
            or not scan
            or (raw is not None and ids is None)
            or not (place is None or (isinstance(place, str) and place.strip()))
        ):
            return bad_request()
        moved = await services.library_tools.move_aside(
            scan, ids, place.strip() if isinstance(place, str) else None
        )
        log.info("Device %s moved %d extra copy(ies) aside", _device(request), moved.moved)
        if moved.problem:
            return error_reply(409, "failed", moved.message)
        return Reply(200, moved.model_dump())


def _ids(value: object) -> list[int] | None:
    """A list of queue ids, at most MAX_ITEMS; None when it isn't one."""
    if not isinstance(value, list) or not value or len(value) > MAX_ITEMS:
        return None
    if not all(_whole(one) for one in value):
        return None
    return [int(one) for one in value]


def _local(moment: datetime | None) -> str | None:
    """Local time with its offset (a naive time is this PC's local one), as `checked_at`s are."""
    return None if moment is None else moment.astimezone().isoformat(timespec="seconds")


def _run(run: Any) -> dict[str, Any]:
    body: dict[str, Any] = run.model_dump(mode="json")
    body["started_at"] = _local(run.started_at)
    body["finished_at"] = _local(run.finished_at)
    return body


def _forged_together(hand: ForgeOutcome, moved: MoveOutcome) -> dict[str, Any]:
    """What `POST /v1/forge/queue/forge` answers: the files added by hand and the downloads
    that waited for the owner, counted together; the words of whichever did something."""
    body: dict[str, Any] = hand.model_dump()
    body["renamed"] += moved.moved
    body["failed"] += moved.failed
    if moved.moved or moved.held or moved.failed:
        did_something = hand.renamed or hand.skipped or hand.failed or hand.no_library
        body["message"] = f"{hand.message} {moved.message}" if did_something else moved.message
    return body


async def queue_page(services: ForgeServices) -> dict[str, Any]:
    """The queue as its routes answer (also forge_more.py's card routes)."""
    return {"files": [_hand_file(one) for one in await services.hand_queue.files()]}


def _hand_file(entry: Any) -> dict[str, Any]:
    body: dict[str, Any] = entry.model_dump(mode="json")
    body["path_key"] = body.pop("key")
    body["folders"] = list(entry.folders)
    return body


def _without_notes(rule: object) -> object:
    """A rule as GET gave it may come back with its `notes` and `row` (shown only): they change
    nothing."""
    if isinstance(rule, dict):
        return {key: value for key, value in rule.items() if key not in ("notes", "row")}
    return rule
