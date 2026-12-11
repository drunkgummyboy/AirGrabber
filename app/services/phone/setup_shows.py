"""The first start's "First shows" (contract part 43; hello's `"setup_shows": true`): picks from TVMaze
alone, so a PC without a TMDB key has them too (the card was empty after skipping the key).

- `GET /v1/setup/shows` → `{"shows": [{"id", "title", "year", "poster_url", "following"}]}`: up to 12
  well-known shows with an episode this week (`LibraryService.airing_now`). `id` is TVMaze's;
  `following` is the asking device's person's.
- `GET /v1/setup/shows?q=<text>`: the same shape, TVMaze's search (it gives at most 10).
- `POST /v1/setup/follow {"ids": [...]}` → `{"followed": n}`: those the person follows now (the ones
  followed before count too). Only ids these routes handed out this run, else 410 `no_longer_there`
  and nothing is followed.

TVMaze out of reach: 502 `failed` with a sentence (a follow: only when none could be followed).
Managers only; answers with a library or without one. Logs: counts only.
"""

from __future__ import annotations

import logging
from typing import TypeGuard

from app.i18n import N_, t
from app.services.library import LibraryService
from app.services.phone.coming_up import person_gone, safe_poster
from app.services.phone.find import LONGEST, search_again
from app.services.phone.server import Handler, Reply, Request, bad_request, error_reply, manager_only
from app.services.profiles import ProfileService
from app.services.tvmaze import TVMazeError

log = logging.getLogger(__name__)

SHOWS = 12
MOST_IDS = 50

UNREACHABLE_TEXT = N_("AirGrabber couldn't reach TVMaze just now, so try again in a moment.")


def _whole_number(value: object) -> TypeGuard[int]:
    return isinstance(value, int) and not isinstance(value, bool)


def _unreachable(exc: TVMazeError) -> Reply:
    log.info("First shows: TVMaze couldn't be asked (%s)", type(exc).__name__)
    return error_reply(502, "failed", t(UNREACHABLE_TEXT))


class PhoneSetupShows:
    def __init__(self, library: LibraryService, profiles: ProfileService) -> None:
        self._library = library
        self._profiles = profiles
        self._handed: set[int] = set()  # TVMaze ids listed this run: what may be followed

    def routes(self) -> dict[tuple[str, str], Handler]:
        return {
            ("GET", "/v1/setup/shows"): manager_only(self._shows),
            ("POST", "/v1/setup/follow"): manager_only(self._follow),
        }

    async def _shows(self, request: Request) -> Reply:
        problem = person_gone(request.phone, self._profiles)
        if problem is not None:
            return problem
        assert request.phone is not None
        person = request.phone.profile_id
        text = request.query.get("q", "").strip()
        if len(text) > LONGEST:
            return bad_request()
        try:
            if text:
                found = await self._library.search(text, profile_id=person, limit=SHOWS)
                shows = [result.show for result in found]
            else:
                shows = await self._library.airing_now(limit=SHOWS)
        except TVMazeError as exc:
            return _unreachable(exc)
        followed = await self._library.tracked_ids(profile_id=person)
        self._handed.update(show.id for show in shows)
        log.info("First shows: %d listed", len(shows))
        return Reply(
            200,
            {
                "shows": [
                    {
                        "id": show.id,
                        "title": show.name,
                        "year": show.premiered.year if show.premiered else None,
                        "poster_url": safe_poster(show.poster_url),
                        "following": show.id in followed,
                    }
                    for show in shows
                ]
            },
        )

    async def _follow(self, request: Request) -> Reply:
        problem = person_gone(request.phone, self._profiles)
        if problem is not None:
            return problem
        assert request.phone is not None
        person = request.phone.profile_id
        ids = request.body.get("ids")
        if (
            not isinstance(ids, list)
            or not 0 < len(ids) <= MOST_IDS
            or not all(_whole_number(one) for one in ids)
        ):
            return bad_request()
        if not set(ids) <= self._handed:
            return search_again()
        already = await self._library.tracked_ids(profile_id=person)
        followed = 0
        failure: TVMazeError | None = None
        for show_id in dict.fromkeys(ids):
            if show_id not in already:
                try:
                    await self._library.track(show_id, profile_id=person)
                except TVMazeError as exc:
                    failure = exc
                    continue
            followed += 1
        if failure is not None and not followed:
            return _unreachable(failure)
        log.info("First shows: %d followed", followed)
        return Reply(200, {"followed": followed})
