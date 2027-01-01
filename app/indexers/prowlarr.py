"""Prowlarr: the user's own indexer manager, searched through its v1 API.

Secret hygiene: the API key travels only in the `X-Api-Key` header, but the `downloadUrl` of
every release embeds it. Those links are stored on the release and never logged or quoted.

Prowlarr answers one search only once every site it asks has answered, so a site that retries for
minutes (a 504, Cloudflare) would hold every other site's answer back past our time limit and leave
a search with nothing. When Prowlarr lists its sites (`/api/v1/indexer`) each enabled torrent site is
asked on its own, side by side, within one budget; the ones that answer count, the log says how many
were too slow or failed (counts only). Without that list it is one search over all sites, as before.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable
from datetime import datetime

import httpx
from pydantic import Field

from app.i18n import t
from app.indexers.base import (
    BaseIndexer,
    IndexerError,
    IndexerUnavailable,
    WireModel,
    http_url,
    magnet_link,
    text_queries,
)
from app.models.domain import SearchKind, SearchRequest, TorrentRelease
from app.models.types import Count

log = logging.getLogger(__name__)

_SEARCH_PATH = "/api/v1/search"
_INDEXER_PATH = "/api/v1/indexer"
_STATUS_PATH = "/api/v1/system/status"
_TV_CATEGORY = "5000"
_MOVIE_CATEGORY = "2000"
_MAX_QUERIES = 2
_LIMIT = "100"
# Prowlarr answers a search only once every site it asks has answered (each within 15 s, plus
# retries), so its searches get longer than the shared client's 10 s read timeout.
_SEARCH_TIMEOUT = httpx.Timeout(30.0, connect=5.0)
# Prowlarr's one search over every site waits for the slowest (a site that retries for minutes holds
# every other site's answer back), so each site is asked on its own: the ones that answer within
# this budget count, the rest are left. One budget for both queries, inside `search_timeout`.
_BUDGET_S = 34.0
_MIN_QUERY_S = 3.0  # less than this is left: no second query


def _lists_category(site: object, category: str) -> bool:
    """Whether a site of Prowlarr's list names the top-level `category` among its own. True when the
    list doesn't say (then the search keeps its category, as it always did)."""
    capabilities = site.get("capabilities") if isinstance(site, dict) else None
    categories = capabilities.get("categories") if isinstance(capabilities, dict) else None
    if not isinstance(categories, list):
        return True
    ids = {str(c.get("id")) for c in categories if isinstance(c, dict)}
    return not ids or category in ids


def _no_report(_found: list[TorrentRelease]) -> None:
    """For a search that wants only its end."""


def _answers(tasks: list[asyncio.Task[list[TorrentRelease]]]) -> list[TorrentRelease]:
    """What the sites that have answered so far found, in the sites' order (a failed one: nothing)."""
    found: list[TorrentRelease] = []
    for task in tasks:
        if task.done() and not task.cancelled() and task.exception() is None:
            found.extend(task.result())
    return found


class _ProwlarrRelease(WireModel):
    title: str
    protocol: str = "torrent"  # "torrent" or "usenet"
    indexer: str | None = None
    size: Count = 0
    seeders: Count = 0
    leechers: Count = 0
    info_hash: str | None = Field(default=None, alias="infoHash")
    magnet_url: str | None = Field(default=None, alias="magnetUrl")
    download_url: str | None = Field(default=None, alias="downloadUrl")
    info_url: str | None = Field(default=None, alias="infoUrl")
    publish_date: datetime | None = Field(default=None, alias="publishDate")


class ProwlarrIndexer(BaseIndexer):
    name = "prowlarr"
    label = "Prowlarr"
    kinds = frozenset(SearchKind)
    search_timeout = 40.0  # room for one slow 30 s answer plus the second query
    budget_s = _BUDGET_S

    def __init__(
        self,
        http: httpx.AsyncClient,
        *,
        url: Callable[[], str],
        api_key: Callable[[], str],
        max_concurrent: int = 8,  # one request per site, side by side
        retry_delay: float = 1.0,
    ) -> None:
        """`url` and `api_key` are read on every call, so changes in Settings apply at once."""
        super().__init__(http, max_concurrent=max_concurrent, retry_delay=retry_delay)
        self._url = url
        self._api_key = api_key
        # True while AirGrabber's own Prowlarr is still starting: a search then leaves it out
        # (no retries, no rest) and the other sources answer; it joins the next search once it is up.
        self.starting: Callable[[], bool] = lambda: False
        # Whether the API key may go to an address: False for AirGrabber's own Prowlarr until its
        # process is confirmed to hold the port (a program that took the port would get the key).
        # Checked on the address actually used, so Settings' Test button can't get round it.
        self.trusts: Callable[[str], bool] = lambda _url: True
        self.active = 0  # searches running now (moving to AirGrabber's own Prowlarr waits for them)

    def supports(self, request: SearchRequest) -> bool:
        return super().supports(request) and bool(self._base_url() and self._api_key().strip())

    async def search(self, request: SearchRequest) -> list[TorrentRelease]:
        return await self.search_streaming(request, _no_report)

    async def search_streaming(
        self, request: SearchRequest, report: Callable[[list[TorrentRelease]], None]
    ) -> list[TorrentRelease]:
        self.active += 1
        try:
            return await self._search_streaming(request, report)
        finally:
            self.active -= 1

    async def _search_streaming(
        self, request: SearchRequest, report: Callable[[list[TorrentRelease]], None]
    ) -> list[TorrentRelease]:
        """Every site of Prowlarr is asked at once; `report` gets what the sites that have answered
        found, each time more of them have, while the slow ones are still running (one slow site,
        LimeTorrents, took ~20 s to answer a search every time and held all of it back)."""
        if not self.supports(request):
            return []
        base, headers = self._connection()
        category = _MOVIE_CATEGORY if request.kind is SearchKind.MOVIE else _TV_CATEGORY
        loop = asyncio.get_running_loop()
        deadline = loop.time() + self.budget_s
        sites = await self._sites(base, headers, category)
        for query in text_queries(request)[:_MAX_QUERIES]:
            left = deadline - loop.time()
            if left < min(_MIN_QUERY_S, self.budget_s / 4):
                break
            params = {"query": query, "type": "search", "categories": category, "limit": _LIMIT}
            if sites is None:
                releases = await self._one_search(base, headers, params, left)
            else:
                releases = await self._site_searches(base, headers, params, sites, left, report)
            if releases:
                return releases
        return []

    async def _sites(
        self, base: str, headers: dict[str, str], category: str
    ) -> list[tuple[int, bool]] | None:
        """The torrent sites Prowlarr has switched on, as (id, whether the site lists `category`
        among its own); None when its list can't be read (then one search over all of them is made,
        as before). Prowlarr leaves out a site that lacks the category asked for: one that files
        everything as "Other" (TorrentsCSV) is asked without it."""
        try:
            payload = await self._get_json(base, _INDEXER_PATH, headers=headers, failed_attempts=1)
        except IndexerError:
            return None
        if not isinstance(payload, list):
            return None
        ids: list[tuple[int, bool]] = []
        for item in payload:
            number = item.get("id") if isinstance(item, dict) else None
            if not isinstance(number, int) or isinstance(number, bool):
                return None
            if item.get("enable") is False or str(item.get("protocol", "torrent")).lower() != "torrent":
                continue
            ids.append((number, _lists_category(item, category)))
        return ids

    async def _one_search(
        self, base: str, headers: dict[str, str], params: dict[str, str], left: float
    ) -> list[TorrentRelease]:
        timeout = _SEARCH_TIMEOUT if left >= 30.0 else httpx.Timeout(left, connect=5.0)
        payload = await self._get_json(
            base, _SEARCH_PATH, params, headers=headers, timeout=timeout
        )
        return self._parse_releases(_SEARCH_PATH, payload, self._release)

    async def _site_searches(
        self,
        base: str,
        headers: dict[str, str],
        params: dict[str, str],
        sites: list[tuple[int, bool]],
        left: float,
        report: Callable[[list[TorrentRelease]], None] = lambda _found: None,
    ) -> list[TorrentRelease]:
        """The same search asked of each site on its own, side by side, for at most `left` seconds:
        what the sites that answered found, in the sites' order. Raises when none answered.
        While some sites are still running, `report` gets what the others found (when that is
        something new): the search itself ends only with the last site or the time."""
        if not sites:
            return []
        timeout = httpx.Timeout(left, connect=5.0)

        async def ask(site: int, lists_category: bool) -> list[TorrentRelease]:
            asked = params if lists_category else {k: v for k, v in params.items() if k != "categories"}
            payload = await self._get_json(
                base,
                _SEARCH_PATH,
                {**asked, "indexerIds": str(site)},
                headers=headers,
                failed_attempts=1,  # Prowlarr's own retries are inside its answer
                timeout=timeout,
            )
            return self._parse_releases(_SEARCH_PATH, payload, self._release)

        tasks = [
            asyncio.create_task(ask(site, lists), name="prowlarr site") for site, lists in sites
        ]
        loop = asyncio.get_running_loop()
        end = loop.time() + left
        reported = 0
        try:
            pending = set(tasks)
            while pending and (remaining := end - loop.time()) > 0:
                _, pending = await asyncio.wait(
                    pending, timeout=remaining, return_when=asyncio.FIRST_COMPLETED
                )
                if not pending:
                    break
                so_far = _answers(tasks)
                if len(so_far) > reported:
                    reported = len(so_far)
                    report(so_far)
        finally:
            for task in tasks:
                if not task.done():
                    task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
        found: list[TorrentRelease] = []
        slow = failed = 0
        first_error: IndexerError | None = None
        for task in tasks:
            if task.cancelled():
                slow += 1
            elif (error := task.exception()) is None:
                found.extend(task.result())
            elif isinstance(error, IndexerError):
                failed += 1
                first_error = first_error or error
            else:
                raise error
        answered = len(tasks) - slow - failed
        report = log.info if slow or failed else log.debug
        report("Prowlarr: %d of %d sites answered, %d too slow, %d failed", answered, len(tasks), slow, failed)
        if not answered:
            if first_error is not None:
                raise first_error
            raise IndexerUnavailable(t("Prowlarr: no site answered in time"))
        return found

    def with_connection(self, url: str, api_key: str) -> ProwlarrIndexer:
        """The same indexer for another URL and key (Settings' Test connection tries what its
        fields hold without storing it)."""
        other = ProwlarrIndexer(self._http, url=lambda: url, api_key=lambda: api_key)
        other.starting = self.starting
        other.trusts = self.trusts
        return other

    async def test(self) -> str:
        """'Prowlarr <version>' when the configured URL and key work; IndexerError otherwise."""
        base, headers = self._connection()
        # One attempt: a Settings "Test" button should fail fast, not retry for ~18 s.
        payload = await self._get_json(base, _STATUS_PATH, headers=headers, failed_attempts=1)
        if isinstance(payload, dict):
            version = payload.get("version")
            app_name = payload.get("appName", "Prowlarr")
            if isinstance(version, str) and version and app_name == "Prowlarr":
                return f"Prowlarr {version}"
        raise IndexerError(
            t("Prowlarr: the URL answered, but not like Prowlarr does; check the URL")
        )

    def web_search_url(self, query: str) -> str | None:
        base = self._base_url()
        return f"{base}/search" if base else None

    def _base_url(self) -> str:
        """The configured URL without trailing slashes; http:// when it names no scheme."""
        url = self._url().strip().rstrip("/")
        if url and "://" not in url:
            url = f"http://{url}"
        return url

    def _connection(self) -> tuple[str, dict[str, str]]:
        base = self._base_url()
        key = self._api_key().strip()
        if not (base and key):
            raise IndexerError(t("Prowlarr is not set up: enter its URL and API key in Settings"))
        if not (key.isascii() and key.isprintable()):  # e.g. a pasted zero-width space
            raise IndexerError(t("Prowlarr API key contains invalid characters"))
        if not self.trusts(base):  # AirGrabber's own, not confirmed yet: the key stays here
            raise IndexerError(t("Prowlarr is starting: try again in a moment"))
        return base, {"X-Api-Key": key}

    def _status_error(self, path: str, status: int) -> IndexerError:
        if status == 401:
            return IndexerError(t("Prowlarr rejected the API key"))
        if status == 404:
            return IndexerError(t("Prowlarr: {path} not found (HTTP 404); check the URL", path=path))
        return super()._status_error(path, status)

    def _release(self, raw: object) -> TorrentRelease | None:
        item = _ProwlarrRelease.model_validate(raw)
        if item.protocol.lower() != "torrent":  # usenet hits need a download client we lack
            return None
        # Prowlarr sometimes hands out a magnet as downloadUrl, or a proxied link as magnetUrl.
        magnet = magnet_link(item.magnet_url) or magnet_link(item.download_url)
        download = http_url(item.download_url) or http_url(item.magnet_url)
        source = f"prowlarr:{item.indexer}" if item.indexer else self.name
        return TorrentRelease(
            title=item.title.strip(),
            source=source,
            size_bytes=item.size,
            seeders=item.seeders,
            leechers=item.leechers,
            info_hash=item.info_hash,
            magnet_uri=magnet,
            download_url=download,
            info_url=http_url(item.info_url),
            published_at=item.publish_date,
        )
