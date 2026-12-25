"""`GET /v1/downloads/journey?days=7` (docs/companion/2026-12-13-journey-contract.md; `/v1/hello`
says `"journey": true`): the download journey's titles (app/services/journey.py), with their
chips' counts. `days` 1 to 30. Anyone paired may read it; `can_act` says whether this device may
use the Downloads page's actions, and a MediaForge reference (`match`) is given only to a device
whose person may use MediaForge, as is MediaForge's own reason for what it holds. Like `/v1/downloads`
it is the whole household's: every paired device sees each title and who it is for. The log gets
counts only.

A title that has more than one unfinished download in the torrent program (a swap's leftover, a
double add) also lists them as `downloads` (`row`, `grab_id`, `state`, `progress`, `found_at`, and
`quality` / `size_bytes` / `release` when known; newest first, the card is the first): each `row` can be taken out
with `DELETE /v1/downloads/{row}` (downloads_page.py). No key with one (hello's `replace_download`).

A title whose download was given up on with no other release found (step `looking`, stuck code `no_release`) has
no row to remove: it carries `stop_looking` (its own `key`; no key on other titles), and `DELETE
/v1/downloads/looking/{key}` (the Downloads page's right; hello's `stop_looking`) drops its card:
`{"stopped": true, "key"}`, or 404 `no_longer_there`. Only the card goes (this run's note): the show's follow and
its automatic downloads are untouched, so a followed episode may come back as "No good release was found".
The card of a release refused for holding a program and removed (stuck code `refused`, `needs_you`; no grab,
nothing to remove) carries `stop_looking` the same way and is dropped by the same route: what is written down
is that its notice was seen (`services/journey_dismissed.py`, kept 7 days), the refused hash stays refused, and a
new refusal of the title shows the card again. No key while a replacement is on its way (`refused_again`).

A download whose video starts in a language nobody asked for (MediaForge's file check; hello's `other_audio`)
is `needs_you`, step `ready`, stuck code `other_audio` with action `choose`, and carries `other_audio`
(`language`: base code, `english`: English is in the file too, `count`: videos; no key on other titles).
"Choose another…" is `/v1/grab` with `replaces` = its `row` (nothing is removed: the file stays), and `DELETE
/v1/downloads/audio/{row}` keeps it (the Downloads page's right): `{"kept": true, "row"}`, or 404
`no_longer_there`.
"""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable, Iterable
from dataclasses import replace
from datetime import datetime
from typing import TYPE_CHECKING, Any

from app.i18n import t
from app.models import DownloadsOverview, Show
from app.services.journey import DAYS, DAYS_MAX, Download, Journey, Sorting, Title, counts
from app.services.phone.coming_up import person_gone, safe_poster
from app.services.phone.downloads_page import GONE_TEXT
from app.services.phone.forge import _elsewhere, _reason, _waiting, path_key
from app.services.phone.server import Handler, Reply, Request, downloads_only, error_reply
from app.services.profiles import ProfileService

if TYPE_CHECKING:  # Forge's types: only typed here
    from app.forge.runtime import ForgeRuntime

log = logging.getLogger(__name__)

TmdbIds = Callable[[Iterable[Show | None]], Awaitable[dict[int, int | None]]]


def forge_sorting(runtime: ForgeRuntime) -> Callable[[], tuple[Sorting, ...]]:
    """MediaForge's watched downloads that aren't sorted yet; none while it is off."""

    def current() -> tuple[Sorting, ...]:
        services = runtime.services
        if services is None:
            return ()
        from app.forge.core.queue import ItemStatus
        from app.forge.models.media import MediaKind

        busy = (ItemStatus.LOOKING_UP, ItemStatus.READY, ItemStatus.WORKING)
        found = []
        for item in services.queue.items:
            if item.watched is None:
                continue
            if _waiting(item):
                needs = "match"
            elif _elsewhere(item):
                needs = "pc"
            elif item.status in busy:
                needs = "working"
            else:
                continue
            parsed = item.parsed
            episodes = parsed.kind is MediaKind.EPISODE
            folder = item.path.parent
            found.append(Sorting(
                title=parsed.title,
                season=parsed.season if episodes else None,
                episode=parsed.episode if episodes else None,
                # A file straight in the watched folder has no release folder of its own.
                names=(item.path.stem,) if folder == item.watched else (item.path.stem, folder.name),
                needs=needs,
                message=_reason(item) if needs == "pc" else "",
                item_id=item.id,
                path_key=path_key(item.path),
            ))
        return tuple(found)

    return current


class PhoneJourney:
    def __init__(
        self,
        journey: Journey,
        overview: Callable[[], Awaitable[DownloadsOverview]],
        profiles: ProfileService,
        *,
        tmdb_ids: TmdbIds,  # a show's TMDB id (what opens its window)
        now: Callable[[], datetime] = lambda: datetime.now().astimezone(),
    ) -> None:
        self._journey = journey
        self._overview = overview
        self._profiles = profiles
        self._tmdb_ids = tmdb_ids
        self._now = now

    def routes(self) -> dict[tuple[str, str], Handler]:
        return {
            ("GET", "/v1/downloads/journey"): self._get,
            ("DELETE", "/v1/downloads/looking/{key}"): downloads_only(self._stop_looking),
            ("DELETE", "/v1/downloads/audio/{row}"): downloads_only(self._keep_audio),
        }

    async def _stop_looking(self, request: Request) -> Reply:
        key = request.query.get("key", "")
        if not await self._journey.stop_looking(key):
            return error_reply(404, "no_longer_there", t(GONE_TEXT))
        log.info("Download journey: a device stopped looking for a title")
        return Reply(200, {"stopped": True, "key": key})

    async def _keep_audio(self, request: Request) -> Reply:
        row = request.query.get("row", "")
        if not self._journey.keep_audio(await self._overview(), row):
            return error_reply(404, "no_longer_there", t(GONE_TEXT))
        log.info("Download journey: a device kept a download in another language")
        return Reply(200, {"kept": True, "row": row})

    async def _get(self, request: Request) -> Reply:
        problem = person_gone(request.phone, self._profiles)
        if problem is not None:
            return problem
        asked = request.query.get("days", "")
        days = DAYS
        if asked.isascii() and asked.isdigit() and len(asked) < 6:
            days = min(max(int(asked), 1), DAYS_MAX)
        overview = await self._overview()
        titles = await self._journey.titles(overview, days)
        tmdb = await self._tmdb_ids([title.show for title in titles])
        forge = request.allowed.forge
        log.info("Download journey: %d titles for a device", len(titles))
        return Reply(
            200,
            {
                "days": days,
                "program": overview.program,
                "problem": overview.problem,
                "checking": overview.checking,
                "can_act": request.allowed.downloads,
                "counts": counts(titles, self._now()),
                "titles": [self._title(title, tmdb, forge) for title in titles],
            },
        )

    def _title(
        self, title: Title, tmdb: dict[int, int | None], forge: bool
    ) -> dict[str, Any]:
        people = [self._profiles.get(person) for person in title.people]
        show_poster = title.show.poster_url if title.show is not None else None
        stuck = title.stuck
        match = title.match if forge else None
        if stuck is not None and stuck.code == "sort_on_pc" and not forge:
            # MediaForge's reason can name files and folders: only for who may use MediaForge.
            stuck = replace(stuck, text=t("Sort it out in MediaForge."))
        stalled: dict[str, Any] = {}
        if title.watched:
            stalled = {
                "still_since": None if title.still_since is None else _local(title.still_since),
                "swap_at": None if title.swap_at is None else _local(title.swap_at),
                "swap_never": title.swap_never,
            }
        if title.watched or title.swaps_done:
            stalled["swaps_done"] = title.swaps_done
        stalled.update(_facts(title))
        if title.stop_looking is not None:
            stalled["stop_looking"] = title.stop_looking
        if title.other_audio is not None:
            stalled["other_audio"] = {
                "language": title.other_audio.language,
                "english": title.other_audio.english,
                "count": title.other_audio.count,
            }
        return {
            **stalled,
            "key": title.key,
            "kind": title.kind,
            "title": title.title,
            "step": title.step,
            "group": title.group,
            "at": _local(title.at),
            "show_id": title.show_id,
            "tmdb_id": tmdb.get(title.show_id) if title.show_id is not None else None,
            "movie_id": title.movie_id,
            "season": title.season,
            "episode": title.episode,
            "poster_url": safe_poster(title.poster_url or show_poster),
            "people": [
                {"id": person.id, "name": person.name, "colour": person.colour.value}
                for person in people
                if person is not None
            ],
            "stuck": (
                None
                if stuck is None
                else {"code": stuck.code, "text": stuck.text, "action": stuck.action}
            ),
            "progress": title.progress,
            "time_left_s": title.time_left_s,
            "next_try": None if title.next_try is None else _local(title.next_try),
            "in_library": title.in_library,
            "row": title.row,
            "given_up": title.given_up,
            "match": None if match is None else {"id": match[0], "path_key": match[1]},
        }


def _facts(title: Title) -> dict[str, Any]:
    """The Downloads page's facts of a title, each only when it is known (no key otherwise):
    quality words and `release`, the release's name as it was grabbed (hello's `journey_release`;
    never a link, a hash or a path: `sorted_to` is the shown place's words)."""
    moments = {
        key: _local(moment)
        for key, moment in (
            ("found_at", title.found_at),
            ("downloaded_at", title.downloaded_at),
            ("sorted_at", title.sorted_at),
        )
        if moment is not None
    }
    numbers = {
        key: value
        for key, value in (
            ("quality", title.quality),
            ("release", title.release),
            ("size_bytes", title.size_bytes),
            ("downloaded_bytes", title.downloaded_bytes),
            ("speed_bps", title.speed_bps),
        )
        if value is not None
    }
    place = {"sorted_to": list(title.sorted_to)} if title.sorted_to else {}
    several = {"downloads": [_download(one) for one in title.downloads]} if title.downloads else {}
    return {**numbers, **moments, **place, **several}


def _download(one: Download) -> dict[str, Any]:
    """One of a title's several downloads: its row removes it (`DELETE /v1/downloads/{row}`);
    quality words, size and the release's name only when known."""
    body: dict[str, Any] = {
        "row": one.row,
        "grab_id": one.grab_id,
        "state": one.state,
        "progress": one.progress,
        "found_at": _local(one.found_at),
    }
    if one.quality is not None:
        body["quality"] = one.quality
    if one.size_bytes is not None:
        body["size_bytes"] = one.size_bytes
    if one.release is not None:
        body["release"] = one.release
    return body


def _local(moment: datetime) -> str:
    return moment.astimezone().isoformat(timespec="seconds")
