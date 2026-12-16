"""The first-start conversation's engine side (contract part 39; the apps draw the conversation):

- `GET /v1/setup` → `{"step", "answers", "skipped", "done"}`: where the conversation is. `PATCH` merges
  (`step` text or "" for none, `answers` keys into the stored ones, a key set to null leaves them,
  `skipped` the whole list, `done`); `PUT` replaces `step` / `answers` / `skipped` (what it leaves out
  is emptied). `done` is the old `setup_done` marker (null leaves it as it is): closing the conversation never sets it, only
  `done: true` does (the last "Open AirGrabber"). At most 4 KB, ids `[a-z][a-z0-9_]{0,39}`, an answer a
  text (200), true / false, a whole number or a list of up to 20 texts. This PC's own: never in a
  backup. The notice `setup_changed` (no values) says it moved; hello's `setup` is
  `{"needed", "step", "done"}` (`needed` = not done, and either no library yet or a place is kept: an
  install that already has Plex or folders and never started the conversation isn't asked).
- `GET /v1/setup/detect` → what is here already, as yes / no and names, for the first questions:
  `plex_local`, `plex_signed_in`, `torrent` `{state, program}`, `has_library`, `folders_set`, `tmdb_key`,
  `phone_connection`, `windows`, `in_image`.
- `GET /v1/setup/found?what=folders|plex` (both without `what`) → likely media folders
  `[{"path", "kind": series | films | downloads | unknown, "count_hint", "location": local | mapped
  | share, "reachable"}]` and `plex_local` `{"found", "name"}` (Plex Media Server on this PC: its
  registry key or something listening where it does; no token, nothing sent). Read-only; each drive
  in its own thread under a time limit (a sleeping share: `reachable` false).
- `GET /v1/setup/sorting` / `POST /v1/setup/sorting {"mode": "auto" | "manual" | "off"}`: AirGrabber's
  downloads sorted automatically, asked about each time, or left alone: AirGrabber's rule on with its
  mode (and Sorting's master switch on), or off. A mode that needs a folder it has none for is 409
  `rule_refused` with the rule's own sentence (nothing stored).

The first shows to follow are setup_shows.py's (`/v1/setup/shows`, `/v1/setup/follow`).

Managers only (403 `not_manager`); answers with a library or without one. Logs: the action only, never
an answer, a path or a folder's name.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
import sys
from collections.abc import Awaitable, Callable
from typing import TYPE_CHECKING, Any

from app.config import in_image
from app.i18n import N_, t
from app.models import PairedPhone, Settings
from app.services.phone.server import Handler, Reply, Request, bad_request, error_reply, manager_only
from app.services.phone.setup_found import FolderFinder, PlexHere
from app.services.settings import SettingsService

if TYPE_CHECKING:
    from app.forge.runtime import ForgeRuntime

log = logging.getLogger(__name__)

MAX_BYTES = 4096
_ID = re.compile(r"^[a-z][a-z0-9_]{0,39}$")
_TEXT_MAX = 200
_LIST_MAX = 20
_MODES = ("auto", "manual", "off")
_FIELDS = frozenset({"step", "answers", "skipped", "done"})
DETECT_TORRENT_S = 5.0

STARTING_TEXT = N_("The Forge is still starting, so try again in a moment.")
NO_FOLDER_TEXT = N_("Sorting needs a Series or a Films folder first, so choose one in Folders.")

Answer = str | bool | int | list[str]


def _answer_ok(value: object) -> bool:
    if isinstance(value, bool):
        return True
    if isinstance(value, int):
        return abs(value) < 2**31
    if isinstance(value, str):
        return len(value) <= _TEXT_MAX
    return (
        isinstance(value, list)
        and len(value) <= _LIST_MAX
        and all(isinstance(one, str) and len(one) <= _TEXT_MAX for one in value)
    )


class _Memory:
    """The stored place: `step`, `answers`, `skipped` (Settings.setup_state's JSON)."""

    def __init__(self, raw: str) -> None:
        self.step = ""
        self.answers: dict[str, Answer] = {}
        self.skipped: list[str] = []
        try:
            data = json.loads(raw) if raw else {}
        except ValueError:
            data = {}
        if not isinstance(data, dict):
            return
        step = data.get("step")
        if isinstance(step, str) and (not step or _ID.match(step)):
            self.step = step
        answers = data.get("answers")
        if isinstance(answers, dict):
            self.answers = {
                key: value for key, value in answers.items() if _ID.match(str(key)) and _answer_ok(value)
            }
        skipped = data.get("skipped")
        if isinstance(skipped, list):
            self.skipped = [one for one in skipped if isinstance(one, str) and _ID.match(one)]

    def dump(self) -> str:
        return json.dumps(
            {"step": self.step, "answers": self.answers, "skipped": self.skipped},
            separators=(",", ":"),
            ensure_ascii=False,
        )


def welcome_open(settings: Settings) -> bool:
    """The first-start conversation has a place kept and hasn't been finished."""
    memory = _Memory(settings.setup_state)
    return not settings.setup_done and bool(memory.step or memory.answers or memory.skipped)


def _ids(value: object) -> list[str] | None:
    if not isinstance(value, list) or len(value) > 40:
        return None
    if not all(isinstance(one, str) and _ID.match(one) for one in value):
        return None
    return list(dict.fromkeys(value))


class PhoneSetup:
    def __init__(
        self,
        settings: SettingsService,
        *,
        changed: Callable[[], None] = lambda: None,
        forge: ForgeRuntime | None = None,
        finder: FolderFinder | None = None,
        plex_here: PlexHere | None = None,
        plex_signed_in: Callable[[], bool] = lambda: False,
        has_library: Callable[[], bool] = lambda: False,
        phone_on: Callable[[], bool] = lambda: False,
        torrent: Callable[[], Awaitable[dict[str, Any]]] | None = None,
    ) -> None:
        """`changed`: `Notices.post_setup_changed`. `forge`: Forge's runtime (the sorting call
        starts it). The rest is what `detect` asks."""
        self._settings = settings
        self._changed = changed
        self._forge = forge
        self._finder = finder or FolderFinder()
        self._plex_here = plex_here or PlexHere()
        self._plex_signed_in = plex_signed_in
        self._has_library = has_library
        self._phone_on = phone_on
        self._torrent = torrent
        self._lock = asyncio.Lock()

    def routes(self) -> dict[tuple[str, str], Handler]:
        return {
            ("GET", "/v1/setup"): manager_only(self._read),
            ("PATCH", "/v1/setup"): manager_only(self._patch),
            ("PUT", "/v1/setup"): manager_only(self._put),
            ("GET", "/v1/setup/detect"): manager_only(self._detect),
            ("GET", "/v1/setup/found"): manager_only(self._found),
            ("GET", "/v1/setup/sorting"): manager_only(self._sorting_read),
            ("POST", "/v1/setup/sorting"): manager_only(self._sorting_set),
        }

    def hello(self, phone: PairedPhone) -> dict[str, Any]:
        """Hello's `setup`."""
        done = self._settings.current.setup_done
        memory = _Memory(self._settings.current.setup_state)
        in_progress = bool(memory.step or memory.answers or memory.skipped)
        needed = not done and (in_progress or not self._has_library())
        return {"needed": needed, "step": memory.step or None, "done": done}

    # -- the place -------------------------------------------------------------------------------

    def _body(self) -> dict[str, Any]:
        memory = _Memory(self._settings.current.setup_state)
        return {
            "step": memory.step or None,
            "answers": memory.answers,
            "skipped": memory.skipped,
            "done": self._settings.current.setup_done,
        }

    async def _read(self, request: Request) -> Reply:
        return Reply(200, self._body())

    async def _patch(self, request: Request) -> Reply:
        return await self._write(request, replace=False)

    async def _put(self, request: Request) -> Reply:
        return await self._write(request, replace=True)

    async def _write(self, request: Request, *, replace: bool) -> Reply:
        body = request.body
        if not body or not set(body) <= _FIELDS:
            return bad_request()
        async with self._lock:
            memory = _Memory(self._settings.current.setup_state)
            if replace:
                memory = _Memory("")
            step, answers, skipped, done = (body.get(k) for k in ("step", "answers", "skipped", "done"))
            if "step" in body:
                if step is None or step == "":
                    memory.step = ""
                elif isinstance(step, str) and _ID.match(step):
                    memory.step = step
                else:
                    return bad_request()
            if "answers" in body:
                if not isinstance(answers, dict):
                    return bad_request()
                for key, value in answers.items():
                    if not isinstance(key, str) or not _ID.match(key):
                        return bad_request()
                    if value is None and not replace:
                        memory.answers.pop(key, None)
                    elif _answer_ok(value):
                        memory.answers[key] = value
                    else:
                        return bad_request()
            if "skipped" in body:
                listed = _ids(skipped)
                if listed is None:
                    return bad_request()
                memory.skipped = listed
            if done is not None and not isinstance(done, bool):  # null: leave `done` as it is
                return bad_request()
            raw = memory.dump()
            if len(raw.encode("utf-8")) > MAX_BYTES:
                return bad_request()
            updates: dict[str, Any] = {"setup_state": raw}
            if isinstance(done, bool):
                updates["setup_done"] = done
            await self._settings.update(**updates)
        log.info("The first-start conversation's place was changed from a device")
        self._changed()
        return Reply(200, self._body())

    # -- what is here ----------------------------------------------------------------------------

    async def _detect(self, request: Request) -> Reply:
        current = self._settings.current
        torrent: dict[str, Any] | None = None
        if self._torrent is not None:
            try:
                state = await asyncio.wait_for(self._torrent(), DETECT_TORRENT_S)
                torrent = {"state": state.get("state"), "program": state.get("program")}
            except (TimeoutError, OSError, ValueError):
                torrent = None
        return Reply(
            200,
            {
                "plex_local": await self._plex_here.look(),
                "plex_signed_in": self._plex_signed_in(),
                "torrent": torrent,
                "has_library": self._has_library(),
                "folders_set": bool(current.series_folders or current.film_folders),
                "tmdb_key": bool(current.tmdb_api_key.get_secret_value()),
                "phone_connection": self._phone_on(),
                "windows": sys.platform == "win32",
                "in_image": in_image(),
            },
        )

    async def _found(self, request: Request) -> Reply:
        what = request.query.get("what", "")
        if what not in ("", "folders", "plex"):
            return bad_request()
        body: dict[str, Any] = {}
        if what in ("", "plex"):
            body["plex_local"] = await self._plex_here.look()
        if what in ("", "folders"):
            body["folders"] = [folder.body() for folder in await self._finder.found()]
        log.info("A device looked for what is on this PC (%s)", what or "all")
        return Reply(200, body)

    # -- sorting, as one answer --------------------------------------------------------------------

    async def _services(self) -> Any | None:
        if self._forge is None:
            return None
        return self._forge.services or await self._forge.start()

    def _starting(self) -> Reply:
        return error_reply(503, "forge_starting", t(STARTING_TEXT))

    async def _sorting_read(self, request: Request) -> Reply:
        services = await self._services()
        if services is None:
            return self._starting()
        return Reply(200, self._sorting_body(services))

    @staticmethod
    def _sorting_body(services: Any) -> dict[str, Any]:
        settings, rule = services.settings.current, services.rules.airgrabber_rule
        mode = "off" if not rule.on else rule.mode
        return {
            "mode": mode,
            "watching": settings.automatic != "off",
            "series_folder": settings.series_folder,
            "movies_folder": settings.movies_folder,
        }

    async def _sorting_set(self, request: Request) -> Reply:
        mode = request.body.get("mode")
        if mode not in _MODES or set(request.body) != {"mode"}:
            return bad_request()
        services = await self._services()
        if services is None:
            return self._starting()
        from app.forge.core.rules import rules_refusal  # not at import time (Forge starts lazily)

        rules = services.rules
        settings = services.settings.current
        if mode != "off" and not (settings.series_folder or settings.movies_folder):
            return error_reply(409, "rule_refused", t(NO_FOLDER_TEXT))  # nowhere to put anything
        current = list(rules.current)
        if mode == "off":
            changes: dict[str, Any] = {"use_airgrabber_downloads": False}
            wanted = [rule.model_copy(update={"on": False}) if rule.airgrabber else rule for rule in current]
            new_rules = None
        else:
            changes = {"use_airgrabber_downloads": True, "automatic": "on"}
            wanted = [
                rule.model_copy(update={"on": True, "mode": mode}) if rule.airgrabber else rule
                for rule in current
            ]
            new_rules = wanted
        after = services.settings.current.model_copy(update=changes)
        problem = rules_refusal(wanted, after)
        if problem is not None:
            log.info("A device's sorting choice was refused")
            return error_reply(409, "rule_refused", problem)
        await rules.save(new_rules, changes)
        log.info("Sorting was set to %s from a device", mode)
        return Reply(200, self._sorting_body(services))
