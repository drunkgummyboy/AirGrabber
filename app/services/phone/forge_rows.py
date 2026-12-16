"""MediaForge's queue as the window shows it, for the desktop app (contract
docs/companion/2026-11-30-old-window-contract.md, part 8; hello's `"forge_rows": true`): the window's own bands,
from MediaForge's Tk-free builder (`ForgeServices.queue_bands.rows`, app/forge/core/queue_bands.py, the same
`build_queue_rows` call the window makes).

- `GET /v1/forge/rows?show=all|needs|ready`: every row (`Row`, app/forge/core/list_row.py, as the window draws it:
  sections, bands with their state, question, destination, rule, chip, buttons and links, the episode lines, today's
  done heading), each band with its files' queue ids (`files`), the files "Keep the one I have ▾" leaves alone
  (`keeps`), the TMDB id its "Is this …?" names (`guess`, what "Yes, forge it" sends to the choose routes), its
  `media_kind` (movie / episode) and whether it is a watched download (`watched`: which choose route); every
  file's `file_key` (Leave it alone's pairs); the counts per filter and per kind; the Forge button's words
  (`forge_label`, as the window's: everything not done except downloads that wait for the owner); the empty list's
  words.
- `POST /v1/forge/rows/{id}/show-file` (a band's row key): "📂 Show file": Explorer opens on this PC at the band's
  files (one: selected; several: the first one's folder), for a manager's device on this PC only (403 `not_local`),
  on Windows only; 404 `no_longer_there` when the band or its files are gone.
- `GET` / `PATCH /v1/forge/page-choices` (added 2026-12-01): the page's own choices, MediaForge's settings as the
  window keeps them: `presets_manual` (the queue's Presets Auto | Manual) and `scan_subfolders` (+ Folder ▾'s "Scan
  subfolders"); a PATCH sends either, strictly true / false, all or nothing.
- The notice `forge_rows` (no values) when a band's library facts arrive (`queue_bands.subscribe`), at most one a
  second. With `forge_run` and `forge_subtitles` that covers what changes the rows by itself.

Managers only (403 `not_manager`); 503 `forge_starting` until MediaForge runs. Never a full path (names, folder
names and TMDB picture paths only); logs give counts only.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable
from typing import TYPE_CHECKING, Any

from app.i18n import N_, t
from app.services.phone.pc_settings import here_only, on_windows, windows_only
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

SHOWS = ("all", "needs", "ready")
CHOICES = ("presets_manual", "scan_subfolders")  # MediaForge's settings the page itself switches
STARTING_TEXT = N_("The Forge is still starting, so try again in a moment.")
FILE_GONE = N_("That file isn't there any more.")


def _starting() -> Reply:
    return error_reply(503, "forge_starting", t(STARTING_TEXT))


def _gone() -> Reply:
    return error_reply(404, "no_longer_there", t(FILE_GONE))


class PhoneForgeRows:
    def __init__(self, runtime: ForgeRuntime, *, windows: Callable[[], bool] = on_windows) -> None:
        self._runtime = runtime
        self._windows = windows

    def routes(self) -> dict[tuple[str, str], Handler]:
        return {
            ("GET", "/v1/forge/rows"): forge_only(self._rows),
            ("GET", "/v1/forge/page-choices"): forge_only(self._choices),
            ("PATCH", "/v1/forge/page-choices"): forge_only(self._change_choices),
            ("POST", "/v1/forge/rows/{id}/show-file"): here_only(
                windows_only(self._show_file, self._windows)
            ),
        }

    async def _rows(self, request: Request) -> Reply:
        show = request.query.get("show") or "all"
        if show not in SHOWS:
            return bad_request()
        services = self._runtime.services
        if services is None:
            return _starting()
        # Not at import time: no Forge module at the start.
        from app.forge.core.queue_rows import NEEDS_OWNER, forge_label

        built = await services.queue_bands.rows(
            "needs" if show == "needs" else "ready" if show == "ready" else "all"
        )
        # The files added by hand whose run would fetch a trailer (the window asks for the tools
        # first; a download never asks).
        wanting = {one.id for one in await services.hand_queue.files() if one.wants_trailers}
        rows: list[dict[str, Any]] = []
        for row in built.rows:
            body = row.model_dump(mode="json")
            if row.kind == "band":
                files = built.bands.get(row.key, ())
                body["files"] = list(files)
                body["keeps"] = list(built.keeps.get(row.key, ()))
                body["guess"] = built.guesses.get(row.key)
                # Its kind and whether it is a watched download (added 2026-12-01): which choose
                # route "Yes, forge it" takes; a file's `path_key` is `keys`.
                first = next((item for item in map(services.queue.get, files) if item), None)
                body["media_kind"] = first.media.kind.value if first is not None else None
                body["watched"] = first is not None and first.watched is not None
                body["wants_trailers"] = any(item_id in wanting for item_id in files)
            rows.append(body)
        pending = [
            item
            for item in services.queue.pending()
            if item.watched is None or item.status not in NEEDS_OWNER
        ]
        log.info("Forge rows: %d rows", len(rows))
        return Reply(
            200,
            {
                "counts": built.counts,
                "kinds": built.kinds,
                "forge_label": forge_label(len(pending)),
                "rows": rows,
                "keys": {str(item_id): key for item_id, key in built.keys.items()},
                "empty_title": built.empty_title,
                "empty_hint": built.empty_hint,
            },
        )

    async def _choices(self, request: Request) -> Reply:
        services = self._runtime.services
        if services is None:
            return _starting()
        current = services.settings.current
        return Reply(
            200,
            {"presets_manual": current.presets_manual, "scan_subfolders": current.scan_subfolders},
        )

    async def _change_choices(self, request: Request) -> Reply:
        services = self._runtime.services
        if services is None:
            return _starting()
        body = request.body
        if not body or body.keys() - set(CHOICES) or not all(isinstance(v, bool) for v in body.values()):
            return bad_request()
        await services.settings.update(**body)
        log.info("Forge rows: a device changed the page's choices: %s", ", ".join(sorted(body)))
        return await self._choices(request)

    async def _show_file(self, request: Request) -> Reply:
        services = self._runtime.services
        if services is None:
            return _starting()
        raw = request.query.get("id", "")
        try:
            key = int(raw)
        except ValueError:
            return bad_request()
        return await self._explorer(services, key)

    async def _explorer(self, services: ForgeServices, key: int) -> Reply:
        from app.forge.core import fsops
        from app.forge.ui.file_browser import explorer_target, open_explorer  # Tk-free

        built = await services.queue_bands.rows("all")
        ids = built.bands.get(key, ())
        queue = services.queue
        paths = [item.path for item in (queue.get(item_id) for item_id in ids) if item is not None]
        if not paths:
            return _gone()
        target, select = explorer_target(paths)
        if not await asyncio.to_thread(fsops.exists, target):  # a NAS can hang: in a thread
            return _gone()
        open_explorer(target, select=select)
        log.info("Forge rows: Explorer opened for a band of %d file(s)", len(paths))
        return Reply(204, {})
