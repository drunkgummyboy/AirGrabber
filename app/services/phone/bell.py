"""The bell (4.1; docs/companion/2026-12-13-bell-contract.md; `/v1/hello` says `"bell": true`).

`GET /v1/bell`: `needs_you` (worked out on each ask, never stored: "Ask first" requests for who
may answer them, MediaForge's files waiting for a choice for who may use MediaForge, and, for who has the
Settings right, the search sites once searching really suffers: most of them fail, or Prowlarr itself does
(owner 2026-12-31: one site that is down is no message; Settings' Search sites says which)) and `items`, the kept notices of the last 7 days
this device may hear, newest first, each with its `read` mark. `unread` counts the unread items
and everything under `needs_you` (a new ask, `request_created`, only under `needs_you` while it waits).
`POST /v1/bell/read` `{"ids": [...]}` or `{"all": true}`: read, for this device only.
Notice `bell_changed` (no values): something new was kept or something was read.

Prowlarr is asked at most every PROWLARR_EVERY, and given PROWLARR_WAIT_S; one that doesn't answer in
time (AirGrabber's own, still starting) is no warning and is asked again after PROWLARR_AGAIN. Logs: counts only.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable, Iterable, Sequence
from datetime import UTC, datetime, timedelta
from typing import Any

from app.i18n import t
from app.indexers.prowlarr import ProwlarrIndexer
from app.models import ProwlarrState, ProwlarrStatus
from app.models.rights import ApprovalRequest
from app.services.journey import Sorting
from app.services.notice_store import NoticeStore
from app.services.notices import Notice
from app.services.phone.asking import request_json
from app.services.phone.server import Handler, Reply, Request, bad_request

log = logging.getLogger(__name__)

PROWLARR_EVERY = timedelta(minutes=5)
PROWLARR_WAIT_S = 2.0
PROWLARR_AGAIN = timedelta(seconds=30)  # after no answer in time
MAX_IDS = 500
COUNTED_ELSEWHERE = frozenset({"request_created"})  # `needs_you` counts it while it waits


def _unread_notices(notices: Sequence[Notice], read: Iterable[int]) -> int:
    """Those not read yet. A new ask (`request_created`) is not counted: while it waits, the
    request is already counted under `needs_you`."""
    seen = set(read)
    return sum(n.id not in seen and n.kind not in COUNTED_ELSEWHERE for n in notices)


class PhoneBell:
    def __init__(
        self,
        store: NoticeStore,
        *,
        waiting: Callable[[], Awaitable[Sequence[ApprovalRequest]]],
        sorting: Callable[[], Sequence[Sorting]],
        resting: Callable[[], Sequence[str]],  # the built-in sites (and Prowlarr) being skipped
        built_in: Callable[[], int],  # how many built-in sites are switched on
        prowlarr: Callable[[], Awaitable[ProwlarrStatus]],
        post: Callable[[str], object],
        now: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self._store = store
        self._waiting = waiting
        self._sorting = sorting
        self._resting = resting
        self._built_in = built_in
        self._prowlarr = prowlarr
        self._post = post
        self._now = now
        self._sites: tuple[datetime, ProwlarrStatus | None, timedelta] | None = None  # asked at, answer, kept for

    def routes(self) -> dict[tuple[str, str], Handler]:
        return {
            ("GET", "/v1/bell"): self._get,
            ("POST", "/v1/bell/read"): self._read,
        }

    async def _visible(self, request: Request) -> list[Notice]:
        return [notice for notice in await self._store.kept() if notice.heard_by(request)]

    async def _needs_you(self, request: Request) -> list[dict[str, Any]]:
        assert request.phone is not None  # the server lets only paired phones through
        found: list[dict[str, Any]] = []
        if request.allowed.settings:
            found += [
                {"type": "request", **request_json(one, request.phone)}
                for one in await self._waiting()
            ]
        if request.allowed.forge:
            found += [
                {
                    "type": "forge_choice",
                    "title": item.title,
                    "season": item.season,
                    "episode": item.episode,
                    "id": item.item_id,
                    "path_key": item.path_key,
                }
                for item in self._sorting()
                if item.needs == "match"
            ]
        if request.allowed.settings:
            sites = await self._site_trouble()
            if sites is not None:
                found.append(sites)
        return found

    async def _site_trouble(self) -> dict[str, Any] | None:
        names = list(self._resting())
        status = await self._prowlarr_status()
        failing = total = None
        if (
            status is not None
            and status.state is ProwlarrState.CONNECTED_LOCAL
            and status.sites
            and status.sites_failing
        ):
            failing, total = status.sites_failing, status.sites
        if not self._suffers(names, status):
            return None
        parts = []
        if names:
            parts.append(t("{names} didn't answer", names=", ".join(names)))
        if failing is not None and total is not None:
            parts.append(
                t("{working} of {total} sites working", working=max(total - failing, 0),
                  total=total)
            )
        if not parts:
            return None
        return {
            "type": "sites",
            "names": names,
            "failing": failing,
            "total": total,
            "text": " · ".join(parts),
        }

    def _suffers(self, names: Sequence[str], status: ProwlarrStatus | None) -> bool:
        """More than half of what is searched fails, or Prowlarr itself (most of the searching goes through it)."""
        if ProwlarrIndexer.label in names:
            return True
        through = status.sites or 0 if status is not None and status.state is ProwlarrState.CONNECTED_LOCAL else 0
        failing = (status.sites_failing or 0) if status is not None and through else 0
        return (len(names) + failing) * 2 > self._built_in() + through

    async def _prowlarr_status(self) -> ProwlarrStatus | None:
        now = self._now()
        if self._sites is not None and now - self._sites[0] < self._sites[2]:
            return self._sites[1]
        status: ProwlarrStatus | None = None
        kept = PROWLARR_EVERY
        try:
            async with asyncio.timeout(PROWLARR_WAIT_S):
                status = await self._prowlarr()
        except TimeoutError:  # most likely AirGrabber's own Prowlarr, still starting: the bell goes without it
            log.info("Prowlarr didn't answer the bell in time")
            kept = PROWLARR_AGAIN
        except Exception as exc:  # noqa: BLE001 - the bell answers without it; the type only
            log.warning("Asking Prowlarr for the bell failed (%s)", type(exc).__name__)
        self._sites = (now, status, kept)
        return status

    async def _get(self, request: Request) -> Reply:
        assert request.phone is not None
        needs = await self._needs_you(request)
        notices = await self._visible(request)
        read = await self._store.read_by(request.phone.id)
        items = [{**notice.as_json(), "read": notice.id in read} for notice in notices]
        unread = len(needs) + _unread_notices(notices, read)
        log.info("Bell: %d items, %d unread for a device", len(items), unread)
        return Reply(200, {"needs_you": needs, "items": items, "unread": unread})

    async def _read(self, request: Request) -> Reply:
        assert request.phone is not None
        body = request.body
        visible = await self._visible(request)
        if body.get("all") is True and body.keys() == {"all"}:
            wanted = [notice.id for notice in visible]
        else:
            ids = body.get("ids")
            if (
                body.keys() != {"ids"}
                or not isinstance(ids, list)
                or len(ids) > MAX_IDS
                or any(type(one) is not int for one in ids)
            ):
                return bad_request()
            seen = {notice.id for notice in visible}
            wanted = [one for one in ids if one in seen]
        await self._store.mark_read(request.phone.id, wanted)
        self._post("bell_changed")
        read = await self._store.read_by(request.phone.id)
        unread = len(await self._needs_you(request)) + _unread_notices(visible, read)
        return Reply(200, {"unread": unread})
