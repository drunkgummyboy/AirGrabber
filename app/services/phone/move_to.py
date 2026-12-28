"""Move to … on the phone connection (owner 2026-12-28; contract docs/companion/2026-12-28-move-to-contract.md §2, §3;
wire samples in the Companion's desktop/src/test/resources/wire/move-to/):

- `GET /v1/move-places` → `{"places":[{"id","name","shows":bool,"films":bool,"shows_folder"?,"films_folder"?}]}`,
  for a person with the MediaForge right; the folders only for one with the Settings right.
- `PUT /v1/move-places {"places":[{"id"?,"name","shows_folder","films_folder"}]}` (the Settings right): all or
  nothing; 400 `bad_request` with one sentence for a missing name, a name twice, no folder, a folder that isn't there,
  a folder MediaForge watches, too many; 504 `folder_timeout` for a share asleep; 503 `forge_starting` while
  MediaForge's rules can't be read. Answers with the list as GET gives it.
- `POST /v1/move-to/look {"place","what"}` and `POST /v1/move-to {"place","what","taken"}` (the MediaForge right),
  `GET /v1/move-to/{id}`, `POST /v1/move-to/{id}/cancel`; `what` is `{"kind": "movie"|"show"|"season"|"episode",
  "tmdb_id","season"?,"episode"?,"which"?: "watched"|"all"}`. A client names a title and a place, never a path.
  Refusals: 404 `no_such_place`, 409 `nothing_to_move` (one sentence), `playing`, `busy`, `there_already` (with
  `there_already` the list), 504 `folder_timeout`, 503 `forge_starting`, 502 `plex_unreachable`.

Logs: the action and counts only, never a name, path, title or id.
"""

from __future__ import annotations

import logging
from typing import Any

from app.i18n import N_, t
from app.models import MovePlace
from app.services.move_files import What
from app.services.phone.asked import count_of as _count
from app.services.phone.asked import parse_what, person_of as _person, settings_only
from app.services.move_places import ForgeNotReady, MovePlaces, PlacesRefused
from app.services.move_to import (
    TAKEN,
    Busy,
    FolderTimeout,
    ForgeStarting,
    MoveToService,
    NothingToMove,
    PlaceMissing,
    Playing,
    ThereAlready,
)
from app.services.phone.server import (
    Handler,
    Reply,
    Request,
    bad_request,
    error_reply,
    folder_timeout,
    forge_only,
    not_manager,
)
from app.services.plex import PlexError

log = logging.getLogger(__name__)

NO_PLACE_TEXT = N_("That place isn't in the list any more, so choose another one.")
PLAYING_TEXT = N_("Something of it is playing right now, so wait until it has stopped.")
BUSY_TEXT = N_("Another move is going, so wait until it has finished.")
THERE_ALREADY_TEXT = N_("Some of it is in that place already, so choose what to do with those.")
STARTING_TEXT = N_("MediaForge is still starting, so try again in a moment.")
PLEX_TEXT = N_("Plex doesn't answer, so try again in a moment.")
UNKNOWN_TEXT = N_("AirGrabber doesn't know that move any more.")


def _place_json(place: MovePlace, *, folders: bool) -> dict[str, Any]:
    shown: dict[str, Any] = {
        "id": place.id,
        "name": place.name,
        "shows": bool(place.shows_folder.strip()),
        "films": bool(place.films_folder.strip()),
    }
    if folders:
        shown["shows_folder"] = place.shows_folder
        shown["films_folder"] = place.films_folder
    return shown


class PhoneMoveTo:
    def __init__(self, places: MovePlaces, service: MoveToService) -> None:
        self._places = places
        self._service = service

    def routes(self) -> dict[tuple[str, str], Handler]:
        return {
            ("GET", "/v1/move-places"): forge_only(self._list),
            ("PUT", "/v1/move-places"): settings_only(self._put_places),
            ("POST", "/v1/move-to/look"): forge_only(self._look),
            ("POST", "/v1/move-to"): forge_only(self._start),
            ("GET", "/v1/move-to/{id}"): forge_only(self._status),
            ("POST", "/v1/move-to/{id}/cancel"): forge_only(self._cancel),
        }

    # -- the places --------------------------------------------------------------------------------------------

    async def _list(self, request: Request) -> Reply:
        folders = request.allowed.settings
        places = await self._places.places()
        return Reply(200, {"places": [_place_json(place, folders=folders) for place in places]})

    async def _put_places(self, request: Request) -> Reply:
        wanted = request.body.get("places")
        if not isinstance(wanted, list):
            return bad_request()
        try:
            await self._places.replace(wanted)
        except PlacesRefused as refused:
            log.info("A change of Move to places was refused")
            return error_reply(400, "bad_request", str(refused))
        except TimeoutError:
            return folder_timeout()
        except ForgeNotReady:
            return error_reply(503, "forge_starting", t(STARTING_TEXT))
        log.info("Move to places were changed (%d)", len(self._places.current))
        return await self._list(request)

    # -- one move ----------------------------------------------------------------------------------------------

    @staticmethod
    def _asked(request: Request) -> tuple[What, int] | None:
        what = parse_what(request.body.get("what"))
        place = _count(request.body.get("place"), low=1)
        return None if what is None or place is None else (what, place)

    @staticmethod
    def _refused(refusal: Exception) -> Reply:
        if isinstance(refusal, PlaceMissing):
            return error_reply(404, "no_such_place", t(NO_PLACE_TEXT))
        if isinstance(refusal, NothingToMove):
            return error_reply(409, "nothing_to_move", str(refusal))
        if isinstance(refusal, Playing):
            return error_reply(409, "playing", t(PLAYING_TEXT))
        if isinstance(refusal, Busy):
            return error_reply(409, "busy", t(BUSY_TEXT))
        if isinstance(refusal, ThereAlready):
            reply = error_reply(409, "there_already", t(THERE_ALREADY_TEXT))
            return Reply(409, {**reply.body, "there_already": refusal.items})
        if isinstance(refusal, FolderTimeout):
            return folder_timeout()
        if isinstance(refusal, ForgeStarting):
            return error_reply(503, "forge_starting", t(STARTING_TEXT))
        raise refusal

    async def _look(self, request: Request) -> Reply:
        asked = self._asked(request)
        if asked is None:
            return bad_request()
        what, place = asked
        try:
            look = await self._service.look(what, place, person=_person(request))
        except (PlaceMissing, FolderTimeout, ForgeStarting) as refusal:
            return self._refused(refusal)
        except PlexError:
            return error_reply(502, "plex_unreachable", t(PLEX_TEXT))
        log.info("Move to: looked (%d of %d)", look.files, look.all)
        return Reply(
            200,
            {
                "files": look.files,
                "watched": look.watched,
                "all": look.all,
                "there_already": look.there_already,
                "nothing": look.nothing,
                "playing": look.playing,
            },
        )

    async def _start(self, request: Request) -> Reply:
        asked = self._asked(request)
        taken = request.body.get("taken", "ask")
        if asked is None or taken not in TAKEN:
            return bad_request()
        what, place = asked
        try:
            job_id = await self._service.start(what, place, str(taken), person=_person(request))
        except (PlaceMissing, NothingToMove, Playing, Busy, ThereAlready, FolderTimeout, ForgeStarting) as refusal:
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
        log.info("Move to: stop asked")
        return Reply(204, {})
