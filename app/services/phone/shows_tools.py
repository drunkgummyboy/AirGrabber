"""The shows' tools in the app (docs/companion/2026-11-30-shows-tools-contract.md; `/v1/hello` says
`"shows_tools": true`): what the PC has around My shows besides the list itself.

- `POST /v1/check-now` (managers): the tray's "Check for new episodes now": the library synced
  from TVMaze, then the automatic downloads run once (in the background; `check_done` when done).
- `GET /v1/shows/gaps` (with a library): My shows' "Find gaps in Plex…": per show the episodes the
  library doesn't have in the seasons it has some of (LibraryService.gaps), for the device's person.
  `POST /v1/shows/gaps/download` {show_id?}: those never grabbed queued as one batch per show
  (every show without `show_id`), as the gap finder's "⬇ Download".
- Import, for the device's person (LibraryService.import_shows): `POST /v1/shows/import` {lines}
  (names, TVMaze ids, or "tvdb:<id> <name>"); `POST /v1/shows/import/sonarr` {address, api_key}
  gives the lines of that Sonarr's series to choose from (a manager's device only, and only a home
  address: private IPv4, 100.64/10, IPv6 ULA / link-local, this PC, as the phone connection's
  own rule, `is_home_address`; a name must resolve to home addresses only; no redirects are
  followed: SonarrClient's own. The key is the one typed, sent only to that address, never stored); `POST /v1/shows/import/airdates` {text} matches an airdates.tv
  export on TVMaze. Importing and the airdates matching run in the background (TVMaze's rate
  limit makes them slow): `GET /v1/shows/import` says how far one is and what it found, and
  `import_done` / `airdates_done` notices say when. One at a time (409 `failed` meanwhile).

Logs: counts and the device's id, never a show's name, an address or a key.
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import ipaddress
import logging
from collections.abc import Awaitable, Callable, Sequence
from urllib.parse import urlsplit
from typing import Any, Literal, Protocol

from app.i18n import N_, t, tn
from app.models import CalendarEntry, GrabTarget, MediaType
from app.services.approvals import Ask, Subject
from app.services.download_queue import QueuedDownload
from app.services.phone.asking import AskRule
from app.services.phone.coming_up import person_gone, safe_poster
from app.services.phone.server import (
    Handler,
    Reply,
    Request,
    auto_download_for,
    bad_request,
    download_only,
    error_reply,
    follow_only,
    is_home_address,
    manager_only,
)
from app.services.profiles import ProfileService
from app.services.search import episode_request

log = logging.getLogger(__name__)

MAX_LINES = 2000
MAX_TEXT = 60_000  # an airdates.tv export's text, at most (within the phone server's body limit)
RESOLVE_TIMEOUT_S = 5.0
NOT_AT_HOME_TEXT = N_(
    "Use the Sonarr address on your home network, such as http://192.168.1.10:8989."
)
BUSY_TEXT = N_("AirGrabber is still busy with the last import, so wait for it to finish.")
NO_LIBRARY_TEXT = N_(
    "Connect Plex or count your own folders first, so AirGrabber knows what you have."
)


class Library(Protocol):
    @property
    def has_library(self) -> bool: ...

    async def gaps(self, *, profile_id: int) -> list[CalendarEntry]: ...

    async def sync(self) -> Any: ...

    async def import_shows(
        self,
        entries: Sequence[str],
        progress: Callable[[int, int], None] | None = None,
        *,
        profile_id: int,
        auto_download: bool | None = None,
    ) -> Any: ...


class Queue(Protocol):
    def add_batch(self, items: Any) -> tuple[Any, ...]: ...


class Auto(Protocol):
    async def run_once(self) -> Any: ...


class Sonarr(Protocol):
    async def import_lines(self, address: str, api_key: str) -> list[str]: ...


class Airdates(Protocol):
    async def find(
        self,
        export_text: str,
        progress: Callable[[int, int], None] | None = None,
        *,
        profile_id: int,
    ) -> Any: ...


class Notify(Protocol):
    def __call__(self, kind: str, **values: Any) -> Any: ...


JobKind = Literal["import", "airdates"]


class _Job:
    def __init__(self, kind: JobKind) -> None:
        self.kind: JobKind = kind
        self.done = 0
        self.total = 0
        self.result: dict[str, Any] | None = None
        self.task: asyncio.Task[None] | None = None

    def progress(self, done: int, total: int) -> None:
        self.done, self.total = done, total

    def as_json(self) -> dict[str, Any]:
        running = self.task is not None and not self.task.done()
        return {
            "kind": self.kind,
            "running": running,
            "done": self.done,
            "total": self.total,
            "result": self.result,
        }


def _import_lines(request: Request) -> list[str] | None:
    lines = request.body.get("lines")
    if (
        not isinstance(lines, list)
        or not lines
        or len(lines) > MAX_LINES
        or not all(isinstance(line, str) and len(line) <= 300 for line in lines)
    ):
        return None
    return lines


class PhoneShowsTools:
    def __init__(
        self,
        library: Library,
        queue: Queue,
        auto: Auto,
        sonarr: Sonarr,
        airdates: Airdates,
        profiles: ProfileService,
        notify: Notify,
        *,
        resolve: Callable[[str], Awaitable[list[str]]] | None = None,
    ) -> None:
        """`resolve`: a host name's addresses (tests); the system's resolver otherwise."""
        self._library = library
        self._queue = queue
        self._auto = auto
        self._sonarr = sonarr
        self._airdates = airdates
        self._profiles = profiles
        self._notify = notify
        self._resolve = resolve or _resolve
        self._check: asyncio.Task[None] | None = None
        self._job: _Job | None = None

    def routes(self) -> dict[tuple[str, str], Handler]:
        return {
            ("POST", "/v1/check-now"): manager_only(self._check_now),
            ("GET", "/v1/shows/gaps"): self._gaps,
            ("POST", "/v1/shows/gaps/download"): download_only(self._download_gaps),
            ("GET", "/v1/shows/import"): self._import_state,
            ("POST", "/v1/shows/import"): follow_only(self._import),
            # The server asks the address typed: a manager's device only.
            ("POST", "/v1/shows/import/sonarr"): manager_only(self._sonarr_lines),
            ("POST", "/v1/shows/import/airdates"): self._airdates_match,
        }

    async def aclose(self) -> None:
        tasks = [one for one in (self._check, self._job.task if self._job else None) if one]
        for task in tasks:
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await task

    def _person(self, request: Request) -> int | Reply:
        problem = person_gone(request.phone, self._profiles)
        if problem is not None:
            return problem
        assert request.phone is not None
        return request.phone.profile_id

    # -- check now -------------------------------------------------------------------------------

    async def _check_now(self, request: Request) -> Reply:
        if self._check is not None and not self._check.done():
            return Reply(202, {"started": False})  # one is running: it covers this one

        async def check() -> None:
            try:
                await self._library.sync()
                await self._auto.run_once()
            except Exception:
                log.exception("A device's check for new episodes failed")
            self._notify("check_done")

        self._check = asyncio.get_running_loop().create_task(check(), name="phone-check-now")
        log.info("A device asked for a check for new episodes")
        return Reply(202, {"started": True})

    # -- gaps ------------------------------------------------------------------------------------

    async def _gaps_by_show(self, person: int) -> dict[int, list[CalendarEntry]]:
        shows: dict[int, list[CalendarEntry]] = {}
        for entry in await self._library.gaps(profile_id=person):
            shows.setdefault(entry.show.id, []).append(entry)
        return shows

    async def _gaps(self, request: Request) -> Reply:
        person = self._person(request)
        if isinstance(person, Reply):
            return person
        if not self._library.has_library:
            return error_reply(409, "no_library", t(NO_LIBRARY_TEXT))
        shows = await self._gaps_by_show(person)
        body = []
        for entries in shows.values():
            show = entries[0].show
            body.append(
                {
                    "show_id": show.id,
                    "name": show.name,
                    "poster_url": safe_poster(show.poster_url),
                    "episodes": [
                        {
                            "season": entry.episode.season,
                            "episode": entry.episode.number,
                            "code": entry.episode.code,
                            "date": (
                                entry.episode.air_date.isoformat()
                                if entry.episode.air_date
                                else None
                            ),
                            "on_its_way": entry.is_downloaded,
                        }
                        for entry in entries
                    ],
                    "to_download": sum(1 for entry in entries if not entry.is_downloaded),
                }
            )
        body.sort(key=lambda one: str(one["name"]).casefold())
        return Reply(200, {"shows": body, "to_download": sum(one["to_download"] for one in body)})

    # -- ask first (asking.py) ------------------------------------------------------------------

    def asks(self) -> dict[tuple[str, str], AskRule]:
        return {
            ("POST", "/v1/shows/gaps/download"): AskRule("download", self._ask_gaps),
            ("POST", "/v1/shows/import"): AskRule("follow", self._ask_import),
        }

    async def _ask_gaps(self, request: Request) -> Ask | Reply:
        person = self._person(request)
        if isinstance(person, Reply):
            return person
        if not self._library.has_library:
            return error_reply(409, "no_library", t(NO_LIBRARY_TEXT))
        wanted = request.body.get("show_id")
        if wanted is not None and (not isinstance(wanted, int) or isinstance(wanted, bool)):
            return bad_request()
        if wanted is None:
            label = t("Missing episodes of every show")
        else:
            entries = (await self._gaps_by_show(person)).get(wanted)
            if not entries:
                return Reply(200, {"queued": 0})
            label = t("Missing episodes of {title}", title=entries[0].show.name)
        subject = Subject(media="tv", show_id=wanted)
        return Ask(f"gaps:{wanted or 'all'}", "missing", label, subject)

    async def _ask_import(self, request: Request) -> Ask | Reply:
        person = self._person(request)
        if isinstance(person, Reply):
            return person
        lines = _import_lines(request)
        if lines is None:
            return bad_request()
        label = tn("{n} show to follow", "{n} shows to follow", len(lines))
        digest = hashlib.sha256("\n".join(sorted(lines)).encode("utf-8")).hexdigest()[:16]
        return Ask(f"import:{digest}", "import", label)

    async def _download_gaps(self, request: Request) -> Reply:
        person = self._person(request)
        if isinstance(person, Reply):
            return person
        if not self._library.has_library:
            return error_reply(409, "no_library", t(NO_LIBRARY_TEXT))
        wanted = request.body.get("show_id")
        if wanted is not None and (not isinstance(wanted, int) or isinstance(wanted, bool)):
            return bad_request()
        queued = 0
        for show_id, entries in (await self._gaps_by_show(person)).items():
            if wanted is not None and show_id != wanted:
                continue
            items = [_item(entry) for entry in entries if not entry.is_downloaded]
            queued += len(self._queue.add_batch([one for one in items if one is not None]))
        log.info("A device queued %d gap(s)", queued)
        return Reply(200, {"queued": queued})

    # -- import ----------------------------------------------------------------------------------

    async def _import_state(self, request: Request) -> Reply:
        return Reply(200, {"job": self._job.as_json() if self._job is not None else None})

    def _busy(self) -> bool:
        job = self._job
        return job is not None and job.task is not None and not job.task.done()

    async def _import(self, request: Request) -> Reply:
        person = self._person(request)
        if isinstance(person, Reply):
            return person
        lines = _import_lines(request)
        if lines is None:
            return bad_request()
        if self._busy():
            return error_reply(409, "failed", t(BUSY_TEXT))
        job = _Job("import")
        switch = auto_download_for(request)

        async def run() -> None:
            try:
                result = await self._library.import_shows(
                    lines, job.progress, profile_id=person, auto_download=switch
                )
                job.result = {
                    "added": list(result.added),
                    "already_tracked": list(result.already_tracked),
                    "not_found": list(result.not_found),
                    "failed": list(result.failed),
                }
            except Exception:
                log.exception("A device's import failed")
                job.result = {"added": [], "already_tracked": [], "not_found": [], "failed": lines}
            log.info("A device's import: %d added", len(job.result["added"]))
            self._notify("import_done", added=len(job.result["added"]))

        job.task = asyncio.get_running_loop().create_task(run(), name="phone-import")
        self._job = job
        return Reply(202, {"job": job.as_json()})

    async def _sonarr_lines(self, request: Request) -> Reply:
        from app.services.sonarr import SonarrError

        address, key = request.body.get("address"), request.body.get("api_key")
        if not isinstance(address, str) or not isinstance(key, str) or not address.strip():
            return bad_request()
        if not await self._at_home(address.strip()):
            log.info("A device's Sonarr address isn't a home address: refused")
            return error_reply(400, "bad_request", t(NOT_AT_HOME_TEXT))
        try:
            lines = await self._sonarr.import_lines(address.strip(), key)
        except SonarrError as exc:  # plain words, no address or key
            return error_reply(409, "failed", str(exc))
        log.info("A device read %d series from a Sonarr", len(lines))
        return Reply(200, {"lines": lines})

    async def _at_home(self, address: str) -> bool:
        """Whether `address` (as typed: "nas:8989", "http://192.168.1.10:8989") names this home's
        network only: an IP literal that is a home address, or a name whose every address is."""
        text = address if "://" in address else f"http://{address}"
        try:
            host = urlsplit(text).hostname
        except ValueError:
            return False
        if not host:
            return False
        try:
            ipaddress.ip_address(host)
        except ValueError:
            pass
        else:
            return is_home_address(host)
        try:
            found = await asyncio.wait_for(self._resolve(host), RESOLVE_TIMEOUT_S)
        except (OSError, TimeoutError):
            return False
        return bool(found) and all(is_home_address(one) for one in found)

    async def _airdates_match(self, request: Request) -> Reply:
        from app.services.airdates import AirdatesError

        person = self._person(request)
        if isinstance(person, Reply):
            return person
        text = request.body.get("text")
        if not isinstance(text, str) or not text.strip() or len(text) > MAX_TEXT:
            return bad_request()
        if self._busy():
            return error_reply(409, "failed", t(BUSY_TEXT))
        job = _Job("airdates")

        async def run() -> None:
            try:
                preview = await self._airdates.find(text, job.progress, profile_id=person)
                job.result = {
                    "matches": [match.model_dump(mode="json") for match in preview.matches],
                    "unknown_ids": list(preview.unknown_ids),
                    "failed": preview.failed,
                }
            except AirdatesError as exc:
                job.result = {"matches": [], "unknown_ids": [], "failed": 0, "message": str(exc)}
            except Exception:
                log.exception("A device's airdates.tv matching failed")
                job.result = {"matches": [], "unknown_ids": [], "failed": 0}
            self._notify("airdates_done", matches=len(job.result["matches"]))

        job.task = asyncio.get_running_loop().create_task(run(), name="phone-airdates")
        self._job = job
        return Reply(202, {"job": job.as_json()})


async def _resolve(host: str) -> list[str]:
    """Every address `host` resolves to (the loop's resolver: no thread of our own)."""
    infos = await asyncio.get_running_loop().getaddrinfo(host, None)
    return list(dict.fromkeys(str(info[4][0]) for info in infos))


def _item(entry: CalendarEntry) -> QueuedDownload | None:
    """A gap's one-click download (the PC's `_tv_item`)."""
    episode, show = entry.episode, entry.show
    if episode.number is None:
        return None
    return QueuedDownload(
        label=f"{show.name} S{episode.season:02d}E{episode.number:02d}",
        target=GrabTarget(
            media_type=MediaType.TV,
            media_id=show.id,
            season=episode.season,
            episode=episode.number,
        ),
        request=episode_request(show, episode.season, episode.number),
    )
