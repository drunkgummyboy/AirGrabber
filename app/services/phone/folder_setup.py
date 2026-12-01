"""Settings in the app, page 3: the folders (docs/companion/2026-11-29-folders-contract.md;
`/v1/hello` says `"folder_setup": true`).

What the PC's Settings → Folders holds, for a device: the Series and Movies lists (the folder
library's, `Settings.series_folders` / `film_folders`), "Count what's in them"
(`folder_library_on`), the "Finished downloads" folder (`subtitles_folder`) and the last check's
counts. On a NAS the folders are the server's own, so a manager's device picks them by looking
through the server's folders (`/v1/folders/browse`: folder names only, never a file).

A list change follows the PC's rule: while the folders count, the new lists are read first
(`FolderLibraryService.switch_on`, refused with nothing stored when none could be read or none in
time); otherwise they are stored as they are. While they count, the last folder of both lists
isn't taken out here (switch counting off instead). A folder added must be there (asked in a
thread under ADD_TIMEOUT_S: a share asleep says so instead of holding the request).

Where sorted files go (MediaForge's Series / Movies folder, marked in the PC's lists: `sorted`)
comes from MediaForge once it runs (`ForgeDestinations`, app/forge/destinations.py; null while
it starts). `PUT /v1/folders/sorted` makes one of a kind's folders the destination (or "" none),
refused with the PC's own sentence when a rule on Sorting would be (409 `rule_refused`).

Reading is for every paired device; changing and browsing for library managers (403
`not_manager`). It answers with a library or without one (choosing the folders is how a server
without Plex gets one). Logs give counts and the device's id, never a path or a folder's name.
"""

from __future__ import annotations

import asyncio
import logging
import os
import string
import sys
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any, Literal, Protocol

from app.i18n import N_, t
from app.models.folder_library import FolderLibraryStatus
from app.services.phone.server import (
    ErrorCode,
    Handler,
    Reply,
    Request,
    bad_request,
    error_reply,
    folder_timeout,
    manager_only,
)
from app.services.settings import SettingsService

log = logging.getLogger(__name__)

SwitchOutcome = Literal["on", "unreachable", "slow", "overtaken", "off"]
Kind = Literal["series", "films"]
_FIELDS: dict[str, str] = {"series": "series_folders", "films": "film_folders"}
ADD_TIMEOUT_S = 10.0  # the longest a new folder's "is it there?" may take
BROWSE_TIMEOUT_S = 10.0
BROWSE_MAX = 1000  # folder names listed at most

# The same sentences as the PC's Settings (app/ui/folder_library_settings.py).
UNREACHABLE_ALL_TEXT = N_(
    "None of these folders could be reached, so nothing was switched on. Check that they're "
    "there, then try again."
)
UNREACHABLE_CHANGE_TEXT = N_(
    "None of these folders could be reached, so the change wasn't saved: the folders below are "
    "the ones still in use."
)
SLOW_ALL_TEXT = N_(
    "These folders answered, but reading them takes longer than usual, so nothing was switched "
    "on yet. AirGrabber goes on reading: try again in a minute."
)
SLOW_CHANGE_TEXT = N_(
    "These folders answered, but reading them takes longer than usual, so the change wasn't "
    "saved yet. AirGrabber goes on reading: try again in a minute."
)
NOT_THERE_TEXT = N_("AirGrabber can't find that folder, so choose another one.")
LAST_FOLDER_TEXT = N_(
    "AirGrabber counts what's in these folders, so it keeps one: switch counting off first."
)
NOT_LISTED_TEXT = N_("Add that folder to the list first, then sort into it.")
NO_FOLDERS_TEXT = N_("Add a Series or Movies folder first, then switch counting on.")


class FolderLibrary(Protocol):
    """FolderLibraryService as this page uses it."""

    @property
    def status(self) -> FolderLibraryStatus: ...

    async def switch_on(self, films: Sequence[str], series: Sequence[str]) -> SwitchOutcome: ...

    async def switch_off(self) -> None: ...

    def check_soon(self, delay_s: float = 0) -> None: ...


class Destinations(Protocol):
    """ForgeDestinations as this page uses it (MediaForge's Series / Movies folders)."""

    def folder(self, kind: Literal["series", "film"]) -> str: ...

    async def store(self, folders: dict[Literal["series", "film"], str]) -> bool: ...


_FORGE_KIND: dict[str, Literal["series", "film"]] = {"series": "series", "films": "film"}


class _Refused(Exception):
    def __init__(self, reply: Reply, kind: str) -> None:
        super().__init__(kind)
        self.reply = reply
        self.kind = kind


def _sentence(status: int, text: str, kind: str) -> _Refused:
    code: ErrorCode = "bad_request" if status == 400 else "folders_unreachable"
    return _Refused(error_reply(status, code, t(text)), kind)


def _is_folder(path: str) -> bool:
    return os.path.isdir(path)


def _roots() -> list[str]:
    """Where looking starts: the drives on Windows, "/" elsewhere (in the image: the volumes
    mounted there)."""
    if sys.platform == "win32":
        drives = (f"{letter}:\\" for letter in string.ascii_uppercase)
        return [drive for drive in drives if os.path.isdir(drive)]
    return ["/"]


def _subfolders(path: str) -> list[str] | None:
    """The folders in `path` (names, sorted as Explorer does, hidden ones left out), at most
    BROWSE_MAX; None when it isn't a folder there."""
    try:
        with os.scandir(path) as entries:
            names = [
                entry.name
                for entry in entries
                if not entry.name.startswith(".") and entry.is_dir(follow_symlinks=True)
            ]
    except OSError:
        return None
    return sorted(names, key=str.casefold)[:BROWSE_MAX]


def _device_of(request: Request) -> str:
    return request.phone.id if request.phone is not None else "?"


class PhoneFolders:
    def __init__(
        self,
        settings: SettingsService,
        folders: FolderLibrary,
        *,
        is_folder: Callable[[str], bool] = _is_folder,
        roots: Callable[[], list[str]] = _roots,
        subfolders: Callable[[str], list[str] | None] = _subfolders,
        destinations: Callable[[], Destinations | None] = lambda: None,
    ) -> None:
        """`destinations`: MediaForge's, once it runs (None: not yet). `is_folder`, `roots`,
        `subfolders`: blocking, run in a thread; for tests."""
        self._destinations = destinations
        self._settings = settings
        self._folders = folders
        self._is_folder = is_folder
        self._roots = roots
        self._subfolders = subfolders
        self._lock = asyncio.Lock()  # one change at a time, as the PC's FoldersBusy

    def routes(self) -> dict[tuple[str, str], Handler]:
        return {
            ("GET", "/v1/folders"): self._read,
            ("PUT", "/v1/folders/counting"): manager_only(self._counting),
            ("PUT", "/v1/folders/finished"): manager_only(self._finished),
            ("PUT", "/v1/folders/sorted"): manager_only(self._sorted),
            ("POST", "/v1/folders/check"): manager_only(self._check),
            ("GET", "/v1/folders/browse"): manager_only(self._browse),
            ("PUT", "/v1/folders/{kind}"): manager_only(self._set_list),
        }

    # -- the page --------------------------------------------------------------------------------

    def _page(self) -> Reply:
        current = self._settings.current
        status = self._folders.status
        checked = status.checked_at
        return Reply(
            200,
            {
                "series": list(current.series_folders),
                "films": list(current.film_folders),
                "counting": current.folder_library_on,
                "finished": current.subtitles_folder,
                "sorted": self._sorted_now(),
                "status": {
                    "checking": status.checking,
                    "films": status.films,
                    "shows": status.shows,
                    "episodes": status.episodes,
                    "unrecognised": len(status.unrecognised),
                    "unreachable": list(status.unreachable),
                    "slow": list(status.slow),
                    "checked_at": (
                        checked.astimezone().isoformat(timespec="seconds") if checked else None
                    ),
                },
            },
        )

    async def _read(self, request: Request) -> Reply:
        return self._page()

    # -- changing --------------------------------------------------------------------------------

    async def _run(self, request: Request, change: Callable[[], Any], what: str) -> Reply:
        device = request.phone.id if request.phone is not None else "?"
        async with self._lock:
            try:
                await change()
            except _Refused as refused:
                log.info(
                    "A device's folders change was refused (%s): device %s", refused.kind, device
                )
                return refused.reply
        log.info("Device %s changed the folders: %s", device, what)
        return self._page()

    async def _set_list(self, request: Request) -> Reply:
        kind = request.query.get("kind", "")
        folders = request.body.get("folders")
        if kind not in _FIELDS:
            return error_reply(404, "not_found", t(NOT_THERE_TEXT))
        if not isinstance(folders, list) or not all(
            isinstance(folder, str) and folder.strip() for folder in folders
        ):
            return bad_request()
        wanted = tuple(dict.fromkeys(folder.strip() for folder in folders))  # each once, in order

        async def change() -> None:
            current = self._settings.current
            field = _FIELDS[kind]
            if tuple(getattr(current, field)) == wanted:
                return
            await self._all_there(set(wanted) - set(getattr(current, field)))
            films = wanted if kind == "films" else current.film_folders
            series = wanted if kind == "series" else current.series_folders
            if current.folder_library_on:
                if not films and not series:
                    raise _sentence(400, LAST_FOLDER_TEXT, "last folder")
                await self._switch_on(films, series, change=True)
            else:
                await self._settings.update(**{field: wanted})

        return await self._run(request, change, f"{kind} list ({len(wanted)} folder(s))")

    async def _all_there(self, folders: set[str]) -> None:
        for folder in folders:
            try:
                there = await asyncio.wait_for(
                    asyncio.to_thread(self._is_folder, folder), ADD_TIMEOUT_S
                )
            except TimeoutError:
                raise _Refused(folder_timeout(), "a folder didn't answer") from None
            if not there:
                raise _sentence(400, NOT_THERE_TEXT, "a folder isn't there")

    async def _switch_on(
        self, films: Sequence[str], series: Sequence[str], *, change: bool
    ) -> None:
        outcome = await self._folders.switch_on(films, series)
        if outcome == "unreachable":
            text = UNREACHABLE_CHANGE_TEXT if change else UNREACHABLE_ALL_TEXT
            raise _sentence(409, text, "unreachable")
        if outcome == "slow":
            raise _sentence(409, SLOW_CHANGE_TEXT if change else SLOW_ALL_TEXT, "slow")

    async def _counting(self, request: Request) -> Reply:
        on = request.body.get("on")
        if not isinstance(on, bool):
            return bad_request()

        async def change() -> None:
            current = self._settings.current
            if on == current.folder_library_on:
                return
            if not on:
                await self._folders.switch_off()
                return
            if not current.film_folders and not current.series_folders:
                raise _sentence(400, NO_FOLDERS_TEXT, "no folders")
            await self._switch_on(current.film_folders, current.series_folders, change=False)

        return await self._run(request, change, f"counting {'on' if on else 'off'}")

    async def _finished(self, request: Request) -> Reply:
        folder = request.body.get("folder")
        if not isinstance(folder, str):
            return bad_request()
        folder = folder.strip()

        async def change() -> None:
            if folder == self._settings.current.subtitles_folder:
                return
            if folder:
                await self._all_there({folder})
            await self._settings.update(subtitles_folder=folder)

        return await self._run(request, change, "finished downloads")

    def _sorted_now(self) -> dict[str, str] | None:
        destinations = self._destinations()
        if destinations is None:
            return None
        return {kind: destinations.folder(forge) for kind, forge in _FORGE_KIND.items()}

    async def _sorted(self, request: Request) -> Reply:
        """One of a kind's folders as where sorted files of that kind go ("": none)."""
        from app.forge.destinations import DestinationRefused

        kind, folder = request.body.get("kind"), request.body.get("folder")
        if kind not in _FORGE_KIND or not isinstance(folder, str):
            return bad_request()
        destinations = self._destinations()
        if destinations is None:
            return error_reply(
                503, "forge_starting", t("The Forge is still starting, so try again in a moment.")
            )
        folder = folder.strip()
        if folder and folder not in getattr(self._settings.current, _FIELDS[str(kind)]):
            return error_reply(400, "bad_request", t(NOT_LISTED_TEXT))
        async with self._lock:
            try:
                await destinations.store({_FORGE_KIND[str(kind)]: folder})
            except DestinationRefused as refused:
                log.info("A device's sorted folder was refused")
                return error_reply(409, "rule_refused", str(refused))
        log.info("Device %s chose where sorted %s go", _device_of(request), kind)
        return self._page()

    async def _check(self, request: Request) -> Reply:
        if not self._settings.current.folder_library_on:
            return error_reply(409, "no_library", t(NO_FOLDERS_TEXT))
        self._folders.check_soon(0)
        return self._page()

    # -- looking through the server's folders ----------------------------------------------------

    async def _browse(self, request: Request) -> Reply:
        path = request.query.get("path", "").strip()
        if not path:
            roots = await asyncio.to_thread(self._roots)
            return Reply(200, {"path": "", "parent": None, "folders": [], "roots": roots})
        try:
            names = await asyncio.wait_for(
                asyncio.to_thread(self._subfolders, path), BROWSE_TIMEOUT_S
            )
        except TimeoutError:
            return folder_timeout()
        if names is None:
            return error_reply(404, "no_longer_there", t(NOT_THERE_TEXT))
        here = Path(path)
        parent = str(here.parent) if here.parent != here else ""
        folders = [{"name": name, "path": str(here / name)} for name in names]
        log.info("A device looked through a folder (%d folder(s) in it)", len(folders))
        return Reply(200, {"path": str(here), "parent": parent, "folders": folders, "roots": None})
