"""qBittorrent client (Web UI, Web API v2): a RemoteClient for magnets and .torrent files.

Protocol, per qBittorrent's "WebUI API" wiki (v4.1 – v5.x) and its source:
- `POST /api/v2/auth/login` with form fields `username` and `password`: HTTP 200 with "Ok." and
  a session cookie (`SID`) on success, "Fails." for a wrong user name or password (newer builds
  answer 401), HTTP 403 when the IP is banned after too many failed sign-ins;
- every request carries `Referer` and `Origin` set to the Web UI's own address, because the Web
  UI's CSRF check rejects requests whose Origin / Referer differ from the Host header;
- `GET /api/v2/app/version` → "v5.0.2" (HTTP 403 without a session);
- `POST /api/v2/torrents/add`, multipart/form-data with `urls` (magnet links, one per line) or
  `torrents` (file parts), plus `savepath` (a film's own folder when Settings has one): "Ok."
  or "Fails." (none added, e.g. a duplicate); HTTP 415 for an invalid .torrent file; newer builds answer JSON counts or HTTP 409;
- `POST /api/v2/auth/logout`;
- the Downloads page (read-only): `GET /api/v2/torrents/info` (optionally `hashes=a|b`) → a JSON
  list of torrents with `hash` (`infohash_v1` from v4.4), `name`, `progress` (0…1) and `state`
  (downloading, stalledDL, queuedDL, pausedDL / stoppedDL (v5), uploading, …, error,
  missingFiles), `size`, `added_on`, `dlspeed` (bytes/s) and `eta` (seconds; 8640000 = not
  known); `GET /api/v2/sync/maindata` →
  `server_state.free_space_on_disk`;
- the page's ⋯ menu: `POST /api/v2/torrents/stop` / `torrents/start` (v5; before it
  `torrents/pause` / `torrents/resume`, used when the new name answers 404) and
  `torrents/delete` with `deleteFiles=false` (the files stay, finished or not), each with
  `hashes=a|b`, on the status calls' kept session.
- the magnet guard (app/services/program_guard.py): `GET /api/v2/torrents/files?hash=` → a JSON
  list of the torrent's files (`name`: its path inside the torrent), empty while a magnet still
  fetches its metadata, HTTP 404 for a hash qBittorrent doesn't have; `torrents/delete` with
  `deleteFiles=true` (`remove_with_files`: everything it downloaded goes too).

Without a user name AirGrabber doesn't sign in (qBittorrent can skip sign-in for this network:
"Bypass authentication for clients in whitelisted IP subnets"). Secret hygiene as in remote.py:
the password travels in the login POST body only, and the session cookie stays in the
short-lived client's cookie jar. The read-only status calls keep their session cookie in memory
(for the settings it was made with) and send it in the Cookie header, signing in again only
when qBittorrent answers 403 (the session ended); it is never logged or shown.
"""

from __future__ import annotations

import contextlib
import json
import logging
import re
from collections.abc import AsyncIterator, Collection, Mapping
from dataclasses import dataclass

import httpx
from pydantic import SecretStr

from app import identity
from app.i18n import t
from app.models import DownloadState, RemoteKind, RemoteStatus, RemoteTask, Settings
from app.services.remote import (
    STATUS_TIMEOUT,
    DiskSpace,
    HttpClients,
    ReleaseRefused,
    RemoteError,
    base_name,
    byte_count,
    clamp_progress,
    destination,
    epoch_time,
    failure_text,
    host_of,
    normal_hash,
    seconds_left,
    number,
    redirect_text,
)
from app.services.settings import SettingsService

log = logging.getLogger(__name__)

PROGRAM = "qBittorrent"
_VERSION_RE = re.compile(r"^v?\d+(?:\.\d+)+[\w.+-]*$")
# Multipart parts: (field name, (file name or None for a plain field, content[, content type])).
_Part = tuple[str, tuple[str | None, bytes | str] | tuple[str, bytes, str]]

# qBittorrent's torrent states (torrents/info "state"), v4.1 – v5.x.
_STATES: Mapping[str, DownloadState] = {
    "error": DownloadState.PROBLEM,
    "missingFiles": DownloadState.PROBLEM,
    "uploading": DownloadState.READY,
    "stalledUP": DownloadState.READY,
    "forcedUP": DownloadState.READY,
    "queuedUP": DownloadState.READY,
    "checkingUP": DownloadState.READY,
    "pausedUP": DownloadState.READY,
    "stoppedUP": DownloadState.READY,
    "downloading": DownloadState.DOWNLOADING,
    "forcedDL": DownloadState.DOWNLOADING,
    "stalledDL": DownloadState.DOWNLOADING,
    "metaDL": DownloadState.DOWNLOADING,
    "forcedMetaDL": DownloadState.DOWNLOADING,
    "moving": DownloadState.DOWNLOADING,
    "queuedDL": DownloadState.WAITING,
    "checkingDL": DownloadState.WAITING,
    "checkingResumeData": DownloadState.WAITING,
    "allocating": DownloadState.WAITING,
    "pausedDL": DownloadState.STOPPED,
    "stoppedDL": DownloadState.STOPPED,
}


@dataclass(frozen=True, slots=True)
class _KeptCookies:
    """The status calls' session cookie, for the settings it was made with."""

    key: tuple[str, str, SecretStr, bool]
    cookies: Mapping[str, str]


class _Refused(RemoteError):
    """qBittorrent answered with an error status (kept, so a status call can sign in again)."""

    def __init__(self, message: str, status: int) -> None:
        super().__init__(message)
        self.status = status


class QBittorrentClient:
    kind = RemoteKind.QBITTORRENT

    def __init__(
        self,
        settings: SettingsService,
        *,
        timeout: float = 15.0,
        transport: httpx.AsyncBaseTransport | None = None,  # tests only
        http: HttpClients | None = None,  # shared with the other remote clients
    ) -> None:
        self._settings = settings
        self._http = http or HttpClients(timeout=timeout, transport=transport)
        self._kept: _KeptCookies | None = None  # the status calls' session

    async def test(self) -> str:
        """Sign in, read the version, sign out. E.g. "qBittorrent v5.0.2"."""
        async with self._session() as session:
            version = (await session.request("GET", "app/version")).text.strip()
        return f"{PROGRAM} {version}" if _VERSION_RE.match(version) else PROGRAM

    async def add_magnet(self, magnet: str, *, movie: bool = False) -> None:
        if not magnet.startswith("magnet:"):
            raise ValueError("not a magnet link")
        async with self._session(movie=movie) as session:
            await session.add([("urls", (None, magnet))])
            log.info("Added a magnet link to qBittorrent on %s", session.host)

    async def add_torrent(self, content: bytes, filename: str, *, movie: bool = False) -> None:
        async with self._session(movie=movie) as session:
            await session.add([("torrents", (filename, content, "application/x-bittorrent"))])
            log.info("Added a .torrent file to qBittorrent on %s", session.host)

    async def status(self, hashes: Collection[str] = ()) -> RemoteStatus:
        """qBittorrent's torrents with their progress (read-only, on a kept session)."""
        params = {"hashes": "|".join(sorted(hashes))} if hashes else None
        response = await self._read("torrents/info", params)
        try:
            payload = response.json()
        except ValueError:  # JSONDecodeError and UnicodeDecodeError
            payload = None
        if not isinstance(payload, list):
            raise RemoteError(_unexpected(response))
        tasks = [task for item in payload if (task := _remote_task(item)) is not None]
        return RemoteStatus(program=PROGRAM, tasks=tuple(tasks))

    async def free_space(self) -> DiskSpace | None:
        """Free space on qBittorrent's default save disk (sync/maindata's server_state)."""
        response = await self._read("sync/maindata", None)
        try:
            payload = response.json()
        except ValueError:
            return None
        state = payload.get("server_state") if isinstance(payload, dict) else None
        free = number(state.get("free_space_on_disk")) if isinstance(state, dict) else None
        return DiskSpace(int(free)) if free is not None and free >= 0 else None

    async def set_save_path(self, folder: str) -> None:
        """qBittorrent's default save folder, through its preferences (`app/setPreferences`,
        `save_path`), on the kept session. Raises RemoteError. The folder is never logged."""
        if identity.TEST_COPY:  # one qBittorrent for both (app/identity.py)
            raise RemoteError(t("This is the test copy: it leaves qBittorrent's settings alone."))
        await self._call(
            "POST", "app/setPreferences", data={"json": json.dumps({"save_path": folder})}
        )
        log.info("qBittorrent: its save folder was set through its Web UI")

    async def pause(self, task_ids: Collection[str]) -> None:
        """Stop these torrents (`torrents/stop`; `torrents/pause` before v5), on the kept
        session."""
        await self._act(("torrents/stop", "torrents/pause"), task_ids, {})

    async def resume(self, task_ids: Collection[str]) -> None:
        """Start these torrents (`torrents/start`; `torrents/resume` before v5), on the kept
        session."""
        await self._act(("torrents/start", "torrents/resume"), task_ids, {})

    async def remove(self, task_ids: Collection[str]) -> None:
        """Remove these torrents with `deleteFiles=false`: everything they downloaded, finished
        or not, stays on the disk. qBittorrent answers 200 for a hash it doesn't know."""
        await self._act(("torrents/delete",), task_ids, {"deleteFiles": "false"})

    async def file_names(self, task: RemoteTask) -> tuple[str, ...] | None:
        """The torrent's files (`torrents/files`), on the kept session; None while a magnet
        still fetches its metadata (an empty list) or qBittorrent doesn't have it (404)."""
        listed = await self._files_payload(task)
        if listed is None:
            return None
        names = (item.get("name") for item in listed)
        found = tuple(base_name(name) for name in names if isinstance(name, str) and name)
        return found or None

    async def file_paths(self, task: RemoteTask) -> tuple[str, ...] | None:
        """The torrent's files with their whole paths (`torrents/files`), on the kept session; None as
        `file_names` answers None."""
        listed = await self._files_payload(task)
        if listed is None:
            return None
        found = tuple(
            name for item in listed if isinstance(name := item.get("name"), str) and name
        )
        return found or None

    async def _files_payload(self, task: RemoteTask) -> list[dict[str, object]] | None:
        task_id = task.task_id or task.info_hash
        if not task_id:
            return None
        try:
            response = await self._read("torrents/files", {"hash": task_id.lower()})
        except _Refused as exc:
            if exc.status == 404:
                return None
            raise
        try:
            payload = response.json()
        except ValueError:  # JSONDecodeError and UnicodeDecodeError
            payload = None
        if not isinstance(payload, list):
            raise RemoteError(_unexpected(response))
        return [item for item in payload if isinstance(item, dict)]

    async def remove_with_files(self, task_ids: Collection[str]) -> bool:
        """Remove these torrents with `deleteFiles=true`: what they downloaded, finished or
        not, is deleted too."""
        await self._act(("torrents/delete",), task_ids, {"deleteFiles": "true"})
        return True

    async def _act(
        self, paths: tuple[str, ...], task_ids: Collection[str], fields: Mapping[str, str]
    ) -> None:
        """POST `hashes=a|b` (+ `fields`) to the first of `paths` this qBittorrent knows (5.0
        renamed pause / resume to stop / start; an older one answers 404 to the new name)."""
        hashes = [task_id.lower() for task_id in dict.fromkeys(task_ids)]
        if not hashes:
            return
        data = {"hashes": "|".join(hashes), **fields}
        for index, path in enumerate(paths):
            try:
                await self._call("POST", path, data=data)
            except _Refused as exc:
                if exc.status != 404 or index == len(paths) - 1:
                    raise
                continue
            log.info("qBittorrent: %s for %d torrent(s)", path.rsplit("/", 1)[-1], len(hashes))
            return

    async def _read(self, path: str, params: Mapping[str, str] | None) -> httpx.Response:
        """GET a read-only API path on the kept session (see `_call`), within STATUS_TIMEOUT
        (the Downloads page's calls: a hanging program is given up on soon)."""
        return await self._call("GET", path, params=params, timeout=STATUS_TIMEOUT)

    async def _call(
        self,
        method: str,
        path: str,
        *,
        params: Mapping[str, str] | None = None,
        data: Mapping[str, str] | None = None,
        timeout: httpx.Timeout | None = None,
    ) -> httpx.Response:
        """Send one API request on the kept session; when qBittorrent ended that session
        (403), sign in once more and send it again. `timeout`: instead of the clients' own."""
        settings = self._settings.current  # one snapshot for the whole operation
        key = _login_key(settings)
        kept = self._kept if self._kept is not None and self._kept.key == key else None
        if kept is not None:
            try:
                async with self._session(
                    sign_in=False, cookies=kept.cookies, timeout=timeout
                ) as session:
                    return await session.request(method, path, params=params, data=data)
            except _Refused as exc:
                if exc.status not in (401, 403):
                    raise
            log.info("The qBittorrent session ended; signing in again")
            self._kept = None
        async with self._session(sign_out=False, timeout=timeout) as session:
            if session.cookies:
                self._kept = _KeptCookies(key, session.cookies)
            return await session.request(method, path, params=params, data=data)

    @contextlib.asynccontextmanager
    async def _session(
        self,
        *,
        sign_in: bool = True,
        sign_out: bool = True,
        cookies: Mapping[str, str] | None = None,
        movie: bool = False,
        timeout: httpx.Timeout | None = None,
    ) -> AsyncIterator[_Session]:
        """One operation's session: signed in (with a user name) and out again; the status
        calls keep it (`sign_out=False`) or reuse its `cookies` (`sign_in=False`). A film's
        (`movie`) adds go to the films destination."""
        settings = self._settings.current  # one snapshot for the whole operation
        if not settings.remote_url:
            raise RemoteError(t("qBittorrent isn't set up: enter its address in Settings."))
        base = settings.remote_url.rstrip("/")
        headers = {"Referer": f"{_normalized(base)}/", "Origin": _origin(base)}
        if cookies:
            headers["Cookie"] = "; ".join(f"{name}={value}" for name, value in cookies.items())
        async with await self._http.client(
            settings.remote_verify_tls, headers=headers, timeout=timeout
        ) as http:
            session = _Session(http, base, destination(settings, movie=movie))
            if sign_in and settings.remote_username:
                await session.login(
                    settings.remote_username, settings.remote_password.get_secret_value()
                )
            try:
                yield session
            finally:
                if sign_out:
                    await session.logout()


class _Session:
    def __init__(self, http: httpx.AsyncClient, base_url: str, destination: str) -> None:
        self._http = http
        self._base = base_url
        self.host = host_of(base_url)
        self._destination = destination
        self._signed_in = False
        self.cookies: dict[str, str] = {}  # the sign-in's session cookie (SID)

    async def login(self, username: str, password: str) -> None:
        response = await self.request(
            "POST",
            "auth/login",
            data={"username": username, "password": password},
            refused="sign-in",
        )
        if response.text.strip() == "Fails.":
            raise RemoteError(t("qBittorrent: wrong user name or password."))
        self._signed_in = True
        self.cookies = dict(response.cookies.items())

    async def logout(self) -> None:
        if not self._signed_in:
            return
        try:
            await self.request("POST", "auth/logout")
        except RemoteError as exc:  # never mask the operation's own outcome
            log.warning("qBittorrent logout on %s failed: %s", self.host, exc)
        finally:
            self._signed_in = False

    async def add(self, parts: list[_Part]) -> None:
        fields = list(parts)
        if self._destination:
            fields.append(("savepath", (None, self._destination)))
        response = await self.request("POST", "torrents/add", files=fields, refused="add")
        if not _added(response):  # "Fails.": this release (e.g. one it has already)
            raise ReleaseRefused(
                t(
                    "qBittorrent didn't add the torrent. It may have it already, or the save "
                    "folder may not be usable."
                )
            )

    async def request(
        self,
        method: str,
        path: str,
        *,
        data: Mapping[str, str] | None = None,
        files: list[_Part] | None = None,
        params: Mapping[str, str] | None = None,
        refused: str = "",
    ) -> httpx.Response:
        """Send a request; raise RemoteError (outside any `except`, so no httpx exception is
        its context) unless qBittorrent answered with a success status."""
        url = f"{self._base}/api/v2/{path}"
        response: httpx.Response | None = None
        failure = ""
        try:
            response = await self._http.request(
                method, url, data=data, files=files, params=params
            )
        except (httpx.HTTPError, httpx.InvalidURL) as exc:
            failure = failure_text(exc, self.host, PROGRAM)
        if response is None:
            raise RemoteError(failure)
        if response.is_redirect:
            raise RemoteError(redirect_text(response, self.host))
        if response.is_success:
            return response
        if refused == "add" and response.status_code in (409, 415):  # this release's
            raise ReleaseRefused(self._status_text(response.status_code, refused))
        raise _Refused(self._status_text(response.status_code, refused), response.status_code)

    def _status_text(self, status: int, refused: str) -> str:
        if refused == "sign-in" and status == 401:
            return t("qBittorrent: wrong user name or password.")
        if refused == "sign-in" and status == 403:
            return t(
                "qBittorrent has blocked this computer after too many failed sign-ins. "
                "Try again later, or restart qBittorrent."
            )
        if status in (401, 403):
            return t(
                "qBittorrent wants a user name and password: enter those of its Web UI in "
                "Settings."
            )
        if refused == "add" and status == 415:
            return t("qBittorrent says this .torrent file isn't valid.")
        if refused == "add" and status == 409:
            return t("qBittorrent didn't add the torrent. It may have it already.")
        if status == 404:
            return t(
                "No qBittorrent Web UI answered at {host}. Check the address and that "
                "the Web UI is on (Tools → Options → Web UI).",
                host=self.host,
            )
        return t("qBittorrent at {host} answered HTTP {status}.", host=self.host, status=status)


def _login_key(settings: Settings) -> tuple[str, str, SecretStr, bool]:
    """What a kept session depends on (SecretStr compares the passwords themselves)."""
    return (
        settings.remote_url,
        settings.remote_username,
        settings.remote_password,
        settings.remote_verify_tls,
    )


def _unexpected(response: httpx.Response) -> str:
    host = host_of(str(response.request.url))
    return t("qBittorrent at {host} sent a reply AirGrabber doesn't understand.", host=host)


def _remote_task(raw: object) -> RemoteTask | None:
    """One torrent of torrents/info."""
    if not isinstance(raw, dict):
        return None
    name = raw.get("name")
    info_hash = normal_hash(raw.get("infohash_v1")) or normal_hash(raw.get("hash"))
    progress = clamp_progress(number(raw.get("progress")) or 0.0)
    state_name = raw.get("state")
    state = qbittorrent_state(state_name if isinstance(state_name, str) else "", progress)
    if state is DownloadState.READY:
        progress = 1.0
    task_id = raw.get("hash")  # the torrent's id in the API (v1 hash, or a v2 one cut short)
    return RemoteTask(
        name=name if isinstance(name, str) else "",
        info_hash=info_hash,
        progress=progress,
        state=state,
        task_id=task_id.strip().lower() if isinstance(task_id, str) and task_id.strip() else None,
        size=byte_count(raw.get("size", raw.get("total_size"))),
        added_at=epoch_time(raw.get("added_on")),
        speed_bps=byte_count(raw.get("dlspeed")),
        eta_s=seconds_left(raw.get("eta")),
        completed_at=epoch_time(raw.get("completion_on")),
    )


def qbittorrent_state(state: str, progress: float) -> DownloadState:
    """A torrent's DownloadState from its qBittorrent state; an unknown one goes by its
    progress."""
    found = _STATES.get(state)
    if found is None:
        return DownloadState.READY if progress >= 1.0 else DownloadState.WAITING
    if found is DownloadState.STOPPED and progress >= 1.0:
        return DownloadState.READY
    return found


def _normalized(base_url: str) -> str:
    """The address as httpx requests it (a default port left out)."""
    try:
        return str(httpx.URL(base_url)).rstrip("/")
    except httpx.InvalidURL:
        return base_url


def _origin(base_url: str) -> str:
    """scheme://host[:port] as httpx sends it in the Host header (default ports left out),
    which qBittorrent compares the Origin with."""
    try:
        url = httpx.URL(base_url)
        return f"{url.scheme}://{url.netloc.decode('ascii')}"
    except (httpx.InvalidURL, UnicodeDecodeError):
        return base_url


def _added(response: httpx.Response) -> bool:
    """Whether torrents/add added something: "Ok." (v2.x up to qBittorrent 5.1), or JSON
    counts (newer builds), or an empty success."""
    text = response.text.strip()
    if text == "Fails.":
        return False
    if text.startswith("{"):
        try:
            counts = json.loads(text)
        except ValueError:
            return True
        if isinstance(counts, dict):
            added = counts.get("success_count", 0)
            pending = counts.get("pending_count", 0)
            if isinstance(added, int) and isinstance(pending, int) and "success_count" in counts:
                return added + pending > 0
    return True
