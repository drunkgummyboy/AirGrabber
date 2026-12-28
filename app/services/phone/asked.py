"""What a request about a title's files names, and who may ask (shared by Move to … and Delete…): `What` and its
parser, and the Settings-right gate. Moved out of `phone/move_to.py` (2026-12-28) so both routes use the one reading
of `{"kind", "tmdb_id", "season"?, "episode"?, "which"?}`."""

from __future__ import annotations

from typing import Any

from app.services.move_files import What
from app.services.phone.server import Handler, Reply, Request, not_manager

_KINDS = ("movie", "show", "season", "episode")
_WHICH = ("watched", "all")


def count_of(value: Any, *, low: int) -> int | None:
    if isinstance(value, bool) or not isinstance(value, int) or not low <= value <= 10**9:
        return None
    return value


def parse_what(body: Any) -> What | None:
    """`what` as a request says it; None when it isn't one."""
    if not isinstance(body, dict):
        return None
    kind = body.get("kind")
    tmdb = count_of(body.get("tmdb_id"), low=1)
    which = body.get("which", "all")
    if kind not in _KINDS or tmdb is None or which not in _WHICH:
        return None
    season = episode = None
    if kind in ("season", "episode"):
        season = count_of(body.get("season"), low=0)
        if season is None:
            return None
    if kind == "episode":
        episode = count_of(body.get("episode"), low=0)
        if episode is None:
            return None
    return What(kind=kind, tmdb_id=tmdb, season=season, episode=episode, which=which)


def settings_only(handler: Handler) -> Handler:
    """`handler` for a person with the Settings right (a library manager); any other gets 403 `not_manager`."""

    async def checked(request: Request) -> Reply:
        if request.phone is None or not request.allowed.settings:
            return not_manager()
        return await handler(request)

    return checked


def person_of(request: Request) -> int:
    return request.phone.profile_id if request.phone is not None else 0

