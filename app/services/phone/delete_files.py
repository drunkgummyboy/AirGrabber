"""Delete files on the phone connection (owner 2026-12-28; contract docs/companion/2026-12-28-delete-files-contract.md §2.1;
wire samples in the Companion's desktop/src/test/resources/wire/delete-files/). **Every route needs the Settings right** (a
library manager; this PC always has it): 403 `not_manager` for any other, the list and the put-back included.

- `POST /v1/delete/look {"what"}` → files and bytes per shelf (`downloaded`, `plex`, `both`), `not_reached`, `playing`,
  `nothing`, `label` (an episode's "S01E03", or "S01E03-E04" when its file holds two; "" otherwise); `POST /v1/delete {"what","from"}` → 202 `{"id"}`; `GET /v1/delete/{id}`; `POST /v1/delete/{id}/cancel`.
- `GET /v1/deleted` (what Deleted holds), `POST /v1/deleted/{id}/restore`, `DELETE /v1/deleted/{id}` (for good, one group),
  `DELETE /v1/deleted` ("Empty now").
- Refusals: 409 `nothing_to_delete` / `cannot_delete` (one sentence), `playing`, `busy`, `name_taken`, 404 `no_longer_there`,
  400 `bad_request`, 502 `plex_unreachable`, 503 `forge_starting`, 504 `folder_timeout`.
- **A group's route can never reach "Empty now"**: its id is read as a whole number first (400 for a missing, empty or
  not-a-number one), and the service checks it against what Deleted holds (404) before MediaForge is asked.

Logs: the action and counts only, never a name, path, title or id.
"""

from __future__ import annotations

import logging
import re
from typing import Any

from app.i18n import N_, t
from app.services.delete_files import (
    FROM,
    CannotDelete,
    DeleteService,
    NameTaken,
    NoLongerThere,
    NothingToDelete,
)
from app.services.move_files import What
from app.services.move_to import Busy, FolderTimeout, ForgeStarting, Playing
from app.services.phone.asked import parse_what, person_of, settings_only
from app.services.phone.server import Handler, Reply, Request, bad_request, error_reply, folder_timeout
from app.services.plex import PlexError

log = logging.getLogger(__name__)

PLAYING_TEXT = N_("Something of it is playing right now, so wait until it has stopped.")
BUSY_TEXT = N_("Another delete or move is going, so wait until it has finished.")
STARTING_TEXT = N_("MediaForge is still starting, so try again in a moment.")
PLEX_TEXT = N_("Plex doesn't answer, so try again in a moment.")
UNKNOWN_TEXT = N_("AirGrabber doesn't know that any more.")
NAME_TAKEN_TEXT = N_("Something else has their names now, so nothing was put back. They are still in Deleted.")

_WHOLE = re.compile(r"[0-9]{1,9}")  # a group's id: digits only, as `GET /v1/deleted` gives it


def group_id(request: Request) -> int | None:
    """The `{id}` of a Deleted files route as a whole number of at least 1; None for a missing, empty or other one."""
    text = request.query.get("id")
    if not isinstance(text, str) or _WHOLE.fullmatch(text) is None:
        return None
    number = int(text)
    return number if number >= 1 else None


class PhoneDeleteFiles:
    def __init__(self, service: DeleteService) -> None:
        self._service = service

    def routes(self) -> dict[tuple[str, str], Handler]:
        return {
            ("POST", "/v1/delete/look"): settings_only(self._look),
            ("POST", "/v1/delete"): settings_only(self._start),
            ("GET", "/v1/delete/{id}"): settings_only(self._status),
            ("POST", "/v1/delete/{id}/cancel"): settings_only(self._cancel),
            ("GET", "/v1/deleted"): settings_only(self._list),
            ("POST", "/v1/deleted/{id}/restore"): settings_only(self._restore),
            ("DELETE", "/v1/deleted/{id}"): settings_only(self._end_group),
            ("DELETE", "/v1/deleted"): settings_only(self._empty_now),
        }

    @staticmethod
    def _refused(refusal: Exception) -> Reply:
        if isinstance(refusal, NothingToDelete):
            return error_reply(409, "nothing_to_delete", str(refusal))
        if isinstance(refusal, CannotDelete):
            return error_reply(409, "cannot_delete", str(refusal))
        if isinstance(refusal, Playing):
            return error_reply(409, "playing", t(PLAYING_TEXT))
        if isinstance(refusal, Busy):
            return error_reply(409, "busy", t(BUSY_TEXT))
        if isinstance(refusal, NameTaken):
            return error_reply(409, "name_taken", t(NAME_TAKEN_TEXT))
        if isinstance(refusal, NoLongerThere):
            return error_reply(404, "no_longer_there", t(UNKNOWN_TEXT))
        if isinstance(refusal, FolderTimeout):
            return folder_timeout()
        if isinstance(refusal, ForgeStarting):
            return error_reply(503, "forge_starting", t(STARTING_TEXT))
        raise refusal

    # -- one delete --------------------------------------------------------------------------------------------

    async def _look(self, request: Request) -> Reply:
        what = parse_what(request.body.get("what"))
        if what is None:
            return bad_request()
        try:
            answer = await self._service.look(what, person=person_of(request))
        except (FolderTimeout, ForgeStarting) as refusal:
            return self._refused(refusal)
        except PlexError:
            return error_reply(502, "plex_unreachable", t(PLEX_TEXT))
        return Reply(200, answer)

    async def _start(self, request: Request) -> Reply:
        what = parse_what(request.body.get("what"))
        shelf = request.body.get("from")
        if what is None or not isinstance(shelf, str) or shelf not in FROM:
            return bad_request()
        try:
            job_id = await self._service.start(what, shelf, person=person_of(request))
        except (NothingToDelete, CannotDelete, Playing, Busy, FolderTimeout, ForgeStarting) as refusal:
            return self._refused(refusal)
        except PlexError:
            return error_reply(502, "plex_unreachable", t(PLEX_TEXT))
        return Reply(202, {"id": job_id})

    async def _status(self, request: Request) -> Reply:
        status = self._service.status(request.query.get("id", ""))
        if status is None:
            return error_reply(404, "no_longer_there", t(UNKNOWN_TEXT))
        return Reply(200, status)

    async def _cancel(self, request: Request) -> Reply:
        if not self._service.cancel(request.query.get("id", "")):
            return error_reply(404, "no_longer_there", t(UNKNOWN_TEXT))
        log.info("Delete files: stop asked")
        return Reply(204, {})

    # -- Deleted files -----------------------------------------------------------------------------------------

    async def _list(self, _request: Request) -> Reply:
        try:
            return Reply(200, await self._service.listing())
        except ForgeStarting as refusal:
            return self._refused(refusal)

    async def _restore(self, request: Request) -> Reply:
        wanted = group_id(request)
        if wanted is None:
            return bad_request()
        try:
            return Reply(200, await self._service.restore(wanted))
        except (NoLongerThere, NameTaken, Busy, FolderTimeout, ForgeStarting) as refusal:
            return self._refused(refusal)

    async def _end_group(self, request: Request) -> Reply:
        wanted = group_id(request)
        if wanted is None:
            return bad_request()  # never "everything": that is `_empty_now`'s alone
        return await self._ended(self._service.end_group(wanted))

    async def _empty_now(self, _request: Request) -> Reply:
        return await self._ended(self._service.empty_now())

    async def _ended(self, ending: Any) -> Reply:
        try:
            return Reply(200, await ending)
        except (NoLongerThere, Busy, FolderTimeout, ForgeStarting) as refusal:
            return self._refused(refusal)
