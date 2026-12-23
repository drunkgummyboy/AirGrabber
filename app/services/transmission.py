"""Transmission client (RPC): a RemoteClient for magnets and .torrent files.

Protocol, per Transmission's RPC spec (docs/rpc-spec.md; the method names below are the
original ones, which Transmission 4.1's JSON-RPC 2.0 still accepts):
- POST a JSON object `{"method": …, "arguments": {…}, "tag": n}` to `<address>/transmission/rpc`
  (the address as given when it already ends in `/rpc`); the answer is
  `{"result": "success" | <error text>, "arguments": {…}, "tag": n}`;
- CSRF protection: a request without the current `X-Transmission-Session-Id` header gets
  HTTP 409 with the right id in that header; the request is sent again once with it;
- authentication, when Transmission asks for it, is HTTP Basic (HTTP 401 when it fails), and
  HTTP 403 means this computer isn't on the RPC whitelist;
- `session-get` → `version` ("4.0.6 (38c164933e)") for Test connection;
- `torrent-add` with `filename` (a magnet link) or `metainfo` (the .torrent, base64), plus
  `download-dir` (a film's own destination when Settings has one); the answer holds
  `torrent-added`, or `torrent-duplicate` (also a success);
- the Downloads page (read-only): `torrent-get` with `fields` (hashString, name, percentDone,
  status 0–6, error 0–3, isFinished, totalSize, addedDate, doneDate, rateDownload, eta (-1 / -2: not
  known)) and, when every grab asked about has one, `ids` = their hashes; `free-space` with `path` (the destination in Settings, else
  `session-get`'s `download-dir`; the films destination too) → `size-bytes` and, from 4.0,
  `total_size`;
- the page's ⋯ menu: `torrent-stop`, `torrent-start` and `torrent-remove` with `ids` = the
  hashes, the last with `delete-local-data: false` (the files stay, finished or not).
- the magnet guard (app/services/program_guard.py): `torrent-get` with `ids` = the hash and
  `fields` hashString, files, metadataPercentComplete (`files`: each file's `name`, its path
  inside the torrent; none until a magnet's metadata is complete); `torrent-remove` with
  `delete-local-data: true` (`remove_with_files`: everything it downloaded goes too).

Secret hygiene as in remote.py: the password only travels in the Authorization header. The
status calls keep the session id Transmission handed out (in memory, per address), so they
skip the 409 handshake; Transmission has no sign-in of its own to keep.
"""

from __future__ import annotations

import base64
import contextlib
import logging
import re
from collections.abc import AsyncIterator, Collection, Mapping

import httpx

from app.i18n import t
from app.models import DownloadState, RemoteKind, RemoteStatus, RemoteTask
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

PROGRAM = "Transmission"
SESSION_HEADER = "X-Transmission-Session-Id"
_VERSION_RE = re.compile(r"\d+(?:\.\d+)+")
_MAX_RESULT = 200  # characters of Transmission's own error text shown
_FIELDS = (
    "hashString", "name", "percentDone", "status", "error", "isFinished", "totalSize", "addedDate",
    "rateDownload", "eta", "doneDate",
)
_LOCAL_ERROR = 3  # torrent "error" 3 = a local error (disk full, files gone); 1/2 = tracker's
# torrent "status": 0 stopped, 1 check-wait, 2 checking, 3 download-wait, 4 downloading,
# 5 seed-wait, 6 seeding.
_STATUSES: Mapping[int, DownloadState] = {
    0: DownloadState.STOPPED,
    1: DownloadState.WAITING,
    2: DownloadState.WAITING,
    3: DownloadState.WAITING,
    4: DownloadState.DOWNLOADING,
    5: DownloadState.READY,
    6: DownloadState.READY,
}


def rpc_url(address: str) -> str:
    """Transmission's RPC endpoint for the address in Settings."""
    base = address.rstrip("/")
    return base if base.endswith("/rpc") else f"{base}/transmission/rpc"


class TransmissionClient:
    kind = RemoteKind.TRANSMISSION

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
        self._kept_id: tuple[str, str] | None = None  # (RPC address, session id): status calls

    async def test(self) -> str:
        """Read the version. E.g. "Transmission 4.0.6"."""
        async with self._session() as session:
            arguments = await session.call("session-get", {})
        version = arguments.get("version")
        match = _VERSION_RE.search(version) if isinstance(version, str) else None
        return f"{PROGRAM} {match.group(0)}" if match else PROGRAM

    async def add_magnet(self, magnet: str, *, movie: bool = False) -> None:
        if not magnet.startswith("magnet:"):
            raise ValueError("not a magnet link")
        async with self._session(movie=movie) as session:
            await session.add({"filename": magnet})
            log.info("Added a magnet link to Transmission on %s", session.host)

    async def add_torrent(self, content: bytes, filename: str, *, movie: bool = False) -> None:
        async with self._session(movie=movie) as session:
            await session.add({"metainfo": base64.b64encode(content).decode("ascii")})
            log.info("Added a .torrent file to Transmission on %s", session.host)

    async def status(self, hashes: Collection[str] = ()) -> RemoteStatus:
        """Transmission's torrents with their progress (read-only)."""
        arguments: dict[str, object] = {"fields": list(_FIELDS)}
        if hashes:
            arguments["ids"] = sorted(hashes)
        async with self._session(keep_id=True, timeout=STATUS_TIMEOUT) as session:
            answer = await session.call("torrent-get", arguments)
        torrents = answer.get("torrents")
        if not isinstance(torrents, list):
            raise RemoteError(session.unexpected())
        tasks = [task for item in torrents if (task := _remote_task(item)) is not None]
        return RemoteStatus(program=PROGRAM, tasks=tuple(tasks))

    async def pause(self, task_ids: Collection[str]) -> None:
        """Stop these torrents (`torrent-stop`, by hash)."""
        await self._act("torrent-stop", task_ids, {})

    async def resume(self, task_ids: Collection[str]) -> None:
        """Start these torrents (`torrent-start`, by hash)."""
        await self._act("torrent-start", task_ids, {})

    async def remove(self, task_ids: Collection[str]) -> None:
        """Remove these torrents with `delete-local-data: false`: everything they downloaded,
        finished or not, stays on the disk. An unknown hash is no error."""
        await self._act("torrent-remove", task_ids, {"delete-local-data": False})

    async def file_names(self, task: RemoteTask) -> tuple[str, ...] | None:
        """The torrent's files (`torrent-get` `files` for its hash); None while a magnet's
        metadata isn't complete, or when Transmission doesn't have it."""
        task_id = task.task_id or task.info_hash
        if not task_id:
            return None
        arguments = {
            "ids": [task_id.lower()],
            "fields": ["hashString", "files", "metadataPercentComplete"],
        }
        async with self._session(keep_id=True, timeout=STATUS_TIMEOUT) as session:
            answer = await session.call("torrent-get", arguments)
        torrents = answer.get("torrents")
        if not isinstance(torrents, list):
            raise RemoteError(session.unexpected())
        for raw in torrents:
            if not isinstance(raw, dict):
                continue
            metadata = number(_field(raw, "metadataPercentComplete", "metadata_percent_complete"))
            files = raw.get("files")
            if (metadata is not None and metadata < 1.0) or not isinstance(files, list):
                return None
            names = (item.get("name") for item in files if isinstance(item, dict))
            found = tuple(base_name(name) for name in names if isinstance(name, str) and name)
            return found or None
        return None

    async def remove_with_files(self, task_ids: Collection[str]) -> bool:
        """Remove these torrents with `delete-local-data: true`: what they downloaded,
        finished or not, is deleted too."""
        await self._act("torrent-remove", task_ids, {"delete-local-data": True})
        return True

    async def _act(
        self, method: str, task_ids: Collection[str], arguments: Mapping[str, object]
    ) -> None:
        hashes = [task_id.lower() for task_id in dict.fromkeys(task_ids)]
        if not hashes:
            return
        async with self._session(keep_id=True) as session:
            await session.call(method, {"ids": hashes, **arguments})
        log.info("Transmission: %s for %d torrent(s)", method, len(hashes))

    async def free_space(self) -> DiskSpace | None:
        """Free space where Transmission saves: the destination in Settings, else its own
        download folder; with a films destination elsewhere, the fuller of the two (a films
        folder Transmission can't measure yet is left out)."""
        settings = self._settings.current
        films = settings.movie_remote_destination.strip()
        spaces: list[DiskSpace | None] = []
        async with self._session(keep_id=True, timeout=STATUS_TIMEOUT) as session:
            path = settings.remote_destination.strip()
            if not path:
                answer = await session.call("session-get", {"fields": ["download-dir"]})
                folder = answer.get("download-dir")
                path = folder if isinstance(folder, str) else ""
            if path:
                spaces.append(_disk_space(await session.call("free-space", {"path": path})))
            if films and films != path:
                try:
                    spaces.append(_disk_space(await session.call("free-space", {"path": films})))
                except RemoteError:
                    log.info("No free space for Transmission's films folder")
        known = [space for space in spaces if space is not None]
        return min(known, key=lambda space: space.free) if known else None

    @contextlib.asynccontextmanager
    async def _session(
        self,
        *,
        keep_id: bool = False,
        movie: bool = False,
        timeout: httpx.Timeout | None = None,
    ) -> AsyncIterator[_Session]:
        """One operation's session; `keep_id`: start with (and keep) the session id of the
        status calls before, so they skip the 409 handshake. A film's (`movie`) adds go to the
        films destination. `timeout`: instead of the clients' own (STATUS_TIMEOUT)."""
        settings = self._settings.current  # one snapshot for the whole operation
        if not settings.remote_url:
            raise RemoteError(t("Transmission isn't set up: enter its address in Settings."))
        auth: httpx.Auth | None = None
        if settings.remote_username:
            auth = httpx.BasicAuth(
                settings.remote_username, settings.remote_password.get_secret_value()
            )
        url = rpc_url(settings.remote_url)
        kept = self._kept_id
        async with await self._http.client(
            settings.remote_verify_tls, auth=auth, timeout=timeout
        ) as http:
            session = _Session(
                http,
                url,
                host_of(settings.remote_url),
                destination(settings, movie=movie),
                signed_in=auth is not None,
                session_id=kept[1] if keep_id and kept is not None and kept[0] == url else None,
            )
            try:
                yield session
            finally:
                if keep_id and session.session_id is not None:
                    self._kept_id = (url, session.session_id)


class _Session:
    def __init__(
        self,
        http: httpx.AsyncClient,
        url: str,
        host: str,
        destination: str,
        *,
        signed_in: bool,
        session_id: str | None = None,
    ) -> None:
        self._http = http
        self._url = url
        self.host = host
        self._destination = destination
        self._signed_in = signed_in
        self._session_id: str | None = session_id
        self._tag = 0

    @property
    def session_id(self) -> str | None:
        return self._session_id

    async def add(self, arguments: dict[str, object]) -> None:
        if self._destination:
            arguments["download-dir"] = self._destination
        # A non-success result of torrent-add (e.g. "invalid or corrupt torrent file") is this
        # release's: the program answered.
        added = await self.call("torrent-add", arguments, refusal=ReleaseRefused)
        if "torrent-added" not in added and "torrent-duplicate" not in added:
            raise RemoteError(self._unexpected())

    async def call(
        self,
        method: str,
        arguments: Mapping[str, object],
        *,
        refusal: type[RemoteError] = RemoteError,
    ) -> dict[str, object]:
        """Call one RPC method; returns its `arguments`. A non-success `result` raises
        `refusal`."""
        self._tag += 1
        body = {"method": method, "arguments": dict(arguments), "tag": self._tag}
        response = await self._post(body)
        if response.status_code == 409 and SESSION_HEADER in response.headers:
            self._session_id = response.headers[SESSION_HEADER]
            response = await self._post(body)  # once: the id Transmission just handed out
        if not response.is_success:
            raise RemoteError(self._status_text(response.status_code))
        try:
            payload = response.json()
        except ValueError:  # JSONDecodeError and UnicodeDecodeError
            payload = None
        if not isinstance(payload, dict):
            raise RemoteError(self._unexpected())
        result = payload.get("result")
        if result != "success":
            reason = result.strip()[:_MAX_RESULT] if isinstance(result, str) else ""
            raise (refusal if reason else RemoteError)(
                t("Transmission refused it: {reason}.", reason=reason)
                if reason
                else self._unexpected()
            )
        answer = payload.get("arguments")
        return answer if isinstance(answer, dict) else {}

    async def _post(self, body: Mapping[str, object]) -> httpx.Response:
        """POST without raising inside `except`: no httpx exception becomes a RemoteError's
        context. Redirects are reported."""
        headers = {SESSION_HEADER: self._session_id} if self._session_id else {}
        response: httpx.Response | None = None
        failure = ""
        try:
            response = await self._http.post(self._url, json=body, headers=headers)
        except (httpx.HTTPError, httpx.InvalidURL) as exc:
            failure = failure_text(exc, self.host, PROGRAM)
        if response is None:
            raise RemoteError(failure)
        if response.is_redirect:
            raise RemoteError(redirect_text(response, self.host))
        return response

    def _status_text(self, status: int) -> str:
        if status == 401:
            if self._signed_in:
                return t("Transmission: wrong user name or password.")
            return t("Transmission wants a user name and password: enter them in Settings.")
        if status == 403:
            return t(
                "Transmission refused this computer: add its address to Transmission's RPC "
                "whitelist, or turn the whitelist off."
            )
        if status in (404, 409):
            return t(
                "No Transmission answered at {host}. Check the address and that remote "
                "access (RPC) is on.",
                host=self.host,
            )
        return t("Transmission at {host} answered HTTP {status}.", host=self.host, status=status)

    def _unexpected(self) -> str:
        return t("Transmission at {host} sent a reply AirGrabber doesn't understand.", host=self.host)

    def unexpected(self) -> str:
        return self._unexpected()


def _disk_space(answer: Mapping[str, object]) -> DiskSpace | None:
    """free-space's answer: `size-bytes` and, from 4.0, `total_size`."""
    free = number(answer.get("size-bytes"))
    total = number(answer.get("total_size"))
    if free is None or free < 0:
        return None
    return DiskSpace(int(free), int(total) if total is not None and total > 0 else None)


def _field(raw: Mapping[str, object], name: str, snake: str) -> object:
    """A torrent field by its RPC name, or by Transmission 4.1's JSON-RPC (snake_case) one."""
    return raw.get(name, raw.get(snake))


def _remote_task(raw: object) -> RemoteTask | None:
    """One torrent of torrent-get."""
    if not isinstance(raw, dict):
        return None
    name = raw.get("name")
    progress = clamp_progress(number(_field(raw, "percentDone", "percent_done")) or 0.0)
    status = number(raw.get("status"))
    error = number(raw.get("error"))
    finished = _field(raw, "isFinished", "is_finished") is True
    state = transmission_state(
        int(status) if status is not None else None,
        int(error) if error is not None else 0,
        progress,
        finished=finished,
    )
    if state is DownloadState.READY:
        progress = 1.0
    info_hash = normal_hash(_field(raw, "hashString", "hash_string"))
    return RemoteTask(
        name=name if isinstance(name, str) else "",
        info_hash=info_hash,
        progress=progress,
        state=state,
        task_id=info_hash,  # the hash: Transmission's own ids change when it restarts
        size=byte_count(_field(raw, "totalSize", "total_size")),
        added_at=epoch_time(_field(raw, "addedDate", "added_date")),
        speed_bps=byte_count(_field(raw, "rateDownload", "rate_download")),
        eta_s=seconds_left(raw.get("eta")),  # -1 / -2: not known
        completed_at=epoch_time(_field(raw, "doneDate", "done_date")),
    )


def transmission_state(
    status: int | None, error: int, progress: float, *, finished: bool = False
) -> DownloadState:
    """A torrent's DownloadState. Tracker warnings and errors (error 1, 2) don't stop a
    download; a local error (3) does."""
    if error == _LOCAL_ERROR:
        return DownloadState.PROBLEM
    if finished or progress >= 1.0:
        return DownloadState.READY
    if status is None:
        return DownloadState.WAITING
    return _STATUSES.get(status, DownloadState.WAITING)
