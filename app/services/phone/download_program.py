"""Settings in the app, page 4: the download program
(docs/companion/2026-11-29-download-program-contract.md; `/v1/hello` says
`"download_program": true`).

What the PC's Settings → Torrent program holds, for a device: where a Download goes (`download_mode`:
the torrent program on a NAS or another computer, a folder the .torrent files are saved into, or,
on a Windows PC only, the program on that PC), the remote program's form (Download Station,
qBittorrent or Transmission: its address, sign-in, certificate check and download folders) with
"Test connection", and the folder mode's folders.

The remote password is a secret: it never goes back to a device, only whether one is stored
(`has_password`); a PATCH sets it ("" clears it). The stored password only ever goes to the stored
program at the stored address: a PATCH that changes the address or the program without one clears
it, and a test of another address or program uses only a password sent with it. While the program
is the qBittorrent AirGrabber set up on this PC (`airgrabbers_own`), AirGrabber looks after its
settings: a PATCH of `remote.*` that would keep pointing at it (qBittorrent at this PC's own
address: its port, sign-in, folders, certificate check) is 400. One that switches away (another
program, or an address elsewhere) is allowed from any manager, and nothing points back at it
afterwards (`qbittorrent_local.may_point_here`); choosing another way to download works too. "The
torrent program on this PC" (APP) isn't offered on a server without Windows (the Docker image) nor
in it.

Reading is for every paired device; changing and testing for library managers (403
`not_manager`). A PATCH is all or nothing: each field checked, then the Settings model, then one
`SettingsService.update`. A folder of the folder mode must be there (asked in a thread under
FOLDER_TIMEOUT_S). It answers with a library or without one.

Logs: the device's id and the names of the fields changed; never an address, account, password
or folder.
"""

from __future__ import annotations

import asyncio
import logging
import os
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any, Protocol

from pydantic import ValidationError

from app.config import in_image
from app.i18n import N_, t
from app.models import DownloadMode, RemoteKind, Settings
from app.services.phone.server import (
    Handler,
    Reply,
    Request,
    bad_request,
    error_reply,
    folder_timeout,
    manager_only,
)
from app.services.qbittorrent_local import local_port, set_up_by_airgrabber
from app.services.remote import RemoteError
from app.services.settings import SettingsService

log = logging.getLogger(__name__)

FOLDER_TIMEOUT_S = 10.0

# The remote form's fields: the device's name -> AirGrabber's Settings field.
_REMOTE = {
    "kind": "remote_kind",
    "url": "remote_url",
    "username": "remote_username",
    "password": "remote_password",
    "verify_tls": "remote_verify_tls",
    "destination": "remote_destination",
    "films_destination": "movie_remote_destination",
}
_REMOTE_TEXTS = frozenset({"url", "username", "password", "destination", "films_destination"})
_REMOTE_SHOWN = frozenset({"has_password", "kinds", "airgrabbers_own"})
_FOLDER = {"path": "download_dir", "films_path": "movie_download_dir"}
_FIELDS = frozenset({"mode", "remote", "folder"})
_SHOWN = frozenset({"modes"})

ADDRESS_TEXT = N_("That isn't a full address like http://192.168.1.10:8080, so check it.")
MODE_TEXT = N_("This AirGrabber can't download that way, so choose another one.")
NOT_THERE_TEXT = N_("AirGrabber can't find that folder, so choose another one.")
UNUSABLE_TEXT = N_("AirGrabber couldn't use that setting, so try another one.")
OWN_TEXT = N_(
    "AirGrabber set this qBittorrent up itself and looks after its settings. To use another one, "
    "choose another program or address."
)


class RemoteTest(Protocol):
    """`RemoteDownloads.test`."""

    async def test(self, settings: Settings | None = None) -> str: ...


class _Refused(Exception):
    def __init__(self, reply: Reply, kind: str) -> None:
        super().__init__(kind)
        self.reply = reply
        self.kind = kind


def _bad(kind: str, text: str | None = None) -> _Refused:
    reply = error_reply(400, "bad_request", t(text)) if text is not None else bad_request()
    return _Refused(reply, kind)


def _app_mode_here() -> bool:
    """"The torrent program on this PC" only on a Windows PC, never in the Docker image."""
    return sys.platform == "win32" and not in_image()


def _part(body: dict[str, Any], name: str, known: frozenset[str]) -> dict[str, Any]:
    part = body.get(name, {})
    if not isinstance(part, dict):
        raise _bad(f"{name} not an object")
    unknown = part.keys() - known
    if unknown:
        raise _bad(f"{len(unknown)} unknown field(s) in {name}")
    return part


def _keep_password_home(changes: dict[str, Any], current: Settings) -> dict[str, Any]:
    """`changes` with the stored password left behind ("") when they name another program or
    address and bring no password of their own: it goes only where it was stored for."""
    if "remote_password" in changes:
        return changes
    moved = "remote_kind" in changes and changes["remote_kind"] is not current.remote_kind
    if "remote_url" in changes:
        try:
            written = Settings.model_validate({"remote_url": changes["remote_url"]}).remote_url
        except ValidationError:
            written = None
        moved = moved or written != current.remote_url
    return {**changes, "remote_password": ""} if moved else changes


def _stays_own(changes: dict[str, Any], current: Settings) -> bool:
    """`changes` to the remote form leave it at qBittorrent on this PC (AirGrabber's own one):
    neither another program nor an address elsewhere."""
    kind = changes.get("remote_kind", current.remote_kind)
    url = changes.get("remote_url", current.remote_url)
    return kind is RemoteKind.QBITTORRENT and local_port(url) is not None


class PhoneDownloadProgram:
    def __init__(
        self,
        settings: SettingsService,
        remote: RemoteTest,
        *,
        app_mode: Callable[[], bool] = _app_mode_here,
        is_folder: Callable[[str], bool] = os.path.isdir,
    ) -> None:
        """`app_mode`: whether APP is offered here; `is_folder` (blocking, run in a thread):
        for tests."""
        self._settings = settings
        self._remote = remote
        self._app_mode = app_mode
        self._is_folder = is_folder

    def routes(self) -> dict[tuple[str, str], Handler]:
        return {
            ("GET", "/v1/download-program"): self._read,
            ("PATCH", "/v1/download-program"): manager_only(self._change),
            ("POST", "/v1/download-program/test"): manager_only(self._test),
        }

    def _modes(self) -> list[str]:
        modes = [DownloadMode.REMOTE.value, DownloadMode.FOLDER.value]
        return [DownloadMode.APP.value, *modes] if self._app_mode() else modes

    # -- the page --------------------------------------------------------------------------------

    def _page(self) -> Reply:
        current = self._settings.current
        films = current.movie_download_dir
        return Reply(
            200,
            {
                "mode": current.download_mode.value,
                "modes": self._modes(),
                "remote": {
                    "kind": current.remote_kind.value,
                    "kinds": [{"id": kind.value, "name": kind.program} for kind in RemoteKind],
                    "url": current.remote_url,
                    "username": current.remote_username,
                    "has_password": bool(current.remote_password.get_secret_value()),
                    "verify_tls": current.remote_verify_tls,
                    "destination": current.remote_destination,
                    "films_destination": current.movie_remote_destination,
                    # The qBittorrent on this PC that AirGrabber set up (its own sign-in).
                    "airgrabbers_own": set_up_by_airgrabber(current),
                },
                "folder": {
                    "path": str(current.download_dir),
                    "films_path": str(films) if films is not None else "",
                },
            },
        )

    async def _read(self, request: Request) -> Reply:
        return self._page()

    # -- changing --------------------------------------------------------------------------------

    async def _change(self, request: Request) -> Reply:
        device = request.phone.id if request.phone is not None else "?"
        try:
            changes = self._checked(request.body)
            await self._folders_there(changes)
        except _Refused as refused:
            log.info(
                "A device's download program change was refused (%s): device %s",
                refused.kind,
                device,
            )
            return refused.reply
        if changes:
            try:
                await self._settings.update(**changes)
            except ValidationError as exc:  # checked above; another change came in between
                log.info(
                    "A device's download program change didn't validate: device %s, %d error(s)",
                    device,
                    exc.error_count(),
                )
                return error_reply(400, "bad_request", t(UNUSABLE_TEXT))
            log.info(
                "Device %s changed the download program: %s", device, ", ".join(sorted(changes))
            )
        return self._page()

    def _remote_changes(self, remote: dict[str, Any]) -> dict[str, Any]:
        changes: dict[str, Any] = {}
        for field, name in _REMOTE.items():
            if field not in remote:
                continue
            value = remote[field]
            if field == "kind":
                if not isinstance(value, str) or value not in {k.value for k in RemoteKind}:
                    raise _bad("kind unknown")
                changes[name] = RemoteKind(value)
            elif field == "verify_tls":
                if not isinstance(value, bool):
                    raise _bad("verify_tls not true or false")
                changes[name] = value
            else:
                if not isinstance(value, str):
                    raise _bad(f"remote.{field} not a text")
                changes[name] = value if field == "password" else value.strip()
        return changes

    def _checked(self, body: dict[str, Any]) -> dict[str, Any]:
        unknown = body.keys() - _FIELDS - _SHOWN
        if unknown:
            raise _bad(f"{len(unknown)} unknown field(s)")
        current = self._settings.current
        changes: dict[str, Any] = {}
        if "mode" in body:
            mode = body["mode"]
            if not isinstance(mode, str) or mode not in self._modes():
                raise _bad("mode not offered", MODE_TEXT)
            changes["download_mode"] = DownloadMode(mode)
        remote = _part(body, "remote", frozenset(_REMOTE) | _REMOTE_SHOWN)
        remote_changes = self._remote_changes(remote)
        if (
            remote_changes
            and set_up_by_airgrabber(current)
            and _stays_own(remote_changes, current)
        ):
            raise _bad("airgrabber's own qbittorrent", OWN_TEXT)
        changes.update(_keep_password_home(remote_changes, current))
        folder = _part(body, "folder", frozenset(_FOLDER))
        for field, name in _FOLDER.items():
            if field in folder:
                if not isinstance(folder[field], str):
                    raise _bad(f"folder.{field} not a text")
                changes[name] = folder[field].strip()
        if not changes:
            return changes
        try:
            Settings.model_validate({**current.model_dump(), **changes})
        except ValidationError as exc:
            fields = {str(error["loc"][0]) for error in exc.errors() if error["loc"]}
            text = ADDRESS_TEXT if "remote_url" in fields else UNUSABLE_TEXT
            raise _bad(f"{exc.error_count()} invalid field(s)", text) from None
        return changes

    async def _folders_there(self, changes: dict[str, Any]) -> None:
        current = self._settings.current
        for name in _FOLDER.values():
            folder = changes.get(name)
            if not folder:
                continue
            stored = getattr(current, name)
            if stored is not None and Path(folder) == stored:
                continue
            try:
                there = await asyncio.wait_for(
                    asyncio.to_thread(self._is_folder, folder), FOLDER_TIMEOUT_S
                )
            except TimeoutError:
                raise _Refused(folder_timeout(), "a folder didn't answer") from None
            if not there:
                raise _bad("a folder isn't there", NOT_THERE_TEXT)

    # -- testing ---------------------------------------------------------------------------------

    async def _test(self, request: Request) -> Reply:
        """The remote form's Test connection: the fields sent over the stored ones, nothing
        stored."""
        try:
            changes = self._remote_changes(_part(request.body, "remote", frozenset(_REMOTE)))
            unknown = request.body.keys() - {"remote"}
            if unknown:
                raise _bad(f"{len(unknown)} unknown field(s)")
        except _Refused as refused:
            return refused.reply
        current = self._settings.current
        try:
            form = Settings.model_validate(
                {**current.model_dump(), **_keep_password_home(changes, current)}
            )
        except ValidationError:
            return Reply(200, {"ok": False, "message": t(ADDRESS_TEXT)})
        try:
            answer = await self._remote.test(form)
        except RemoteError as exc:
            log.info("A device's download program test failed (%s)", type(exc).__name__)
            return Reply(200, {"ok": False, "message": str(exc)})
        return Reply(200, {"ok": True, "message": answer})
