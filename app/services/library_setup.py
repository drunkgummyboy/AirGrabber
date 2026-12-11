"""Set up my library (the owner, 2026-12-01, after helping a friend set up: "setting up his
library is a bit tedious and hard if you know nothing about it").

One place for everything, `<base>` (suggested: a folder named t("Media") on the local fixed
drive with the most free space, e.g. D:\\Media; any folder, a NAS share too):

- `<base>\\Downloads`, `<base>\\Series` and `<base>\\Movies` (their names through t(), so Dutch
  gets "Films"), made where missing; a folder there already is used as it is, never emptied
  or overwritten;
- Settings › Folders: Series and Movies in their lists, "Count what's in them" on
  (FolderLibraryService.switch_on, as the Folders page does it);
- "Finished downloads" (`subtitles_folder`, which MediaForge watches through AirGrabber's rule)
  = Downloads;
- MediaForge: its library folders (the Series / Movies marks) = Series and Movies, AirGrabber's
  rule on and Automatic (Series (Folder) / Movie (Folder) to the library), and watching on
  (the owner: "Yes, sort automatically"). What sits in Downloads already waits as Manual once:
  nothing moves unseen (MediaForge's `manual_once`);
- the torrent program's download folder: qBittorrent on this PC through its Web UI while it runs
  (AirGrabber's own), else in its settings file while it is closed (WAITING: "close it", the
  dialog tries again); another program, a NAS or a watch folder: a plain line how to set it
  there;
- in "Save to a folder" mode AirGrabber's own download folder (`download_dir`) = Downloads.
Plex is left alone (the owner: "No, leave Plex alone").

Each step answers with a StepResult (done, waiting, failed, or a note for the user) in plain,
translated words. Logs give steps and counts only, never a path. Blocking file work runs in a
thread within FOLDER_TIMEOUT_S (a NAS asleep never holds the window).
"""

from __future__ import annotations

import asyncio
import logging
import os
import shutil
import string
import sys
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path
from typing import TYPE_CHECKING, Protocol

from app.i18n import N_, t
from app.models import DownloadMode, QBittorrentSetupResult, TorrentApp
from app.services.qbittorrent_local import set_up_by_airgrabber
from app.services.qbittorrent_setup import qbittorrent_running
from app.services.remote import RemoteError
from app.services.settings import SettingsService

if TYPE_CHECKING:
    from app.forge.runtime import ForgeRuntime

log = logging.getLogger(__name__)

QBITTORRENT = "qBittorrent"
FOLDER_TIMEOUT_S = 20.0  # making / checking the folders (a NAS may need to wake up)
DRIVE_FIXED = 3  # GetDriveTypeW

# The folders' names (shown through t(): Dutch makes "Films").
MEDIA_NAME = N_("Media")
DOWNLOADS_NAME = N_("Downloads")
SERIES_NAME = N_("Series")
MOVIES_NAME = N_("Movies")

FOLDERS_DONE = N_("The Downloads, Series and Movies folders are there.")
FOLDERS_FAILED = N_("AirGrabber couldn't make the folders there, so choose another place.")
FINISHED_DONE = N_("Finished downloads: the Downloads folder.")
LIBRARY_DONE = N_("Settings › Folders counts what's in Series and Movies.")
LIBRARY_FAILED = N_("Series and Movies couldn't be read yet, so they aren't counted yet.")
FORGE_DONE = N_(
    "MediaForge sorts what lands in Downloads: series into Series, films into Movies. What's "
    "there already waits for you on MediaForge's page."
)
FORGE_OFF = N_("MediaForge can't run ({reason}), so nothing is sorted automatically.")
QB_DONE = N_("qBittorrent saves its downloads in the Downloads folder.")
QB_WAITING = N_(
    "Close qBittorrent to finish: AirGrabber sets its download folder as soon as it's closed."
)
QB_FAILED = N_(
    "qBittorrent's download folder couldn't be changed: set it to {folder} in qBittorrent, "
    "Tools › Options › Downloads."
)
OTHER_PROGRAM = N_(
    "Set {program}'s download folder to {folder} in {program} itself (its Options or "
    "Preferences, under Downloads)."
)
REMOTE_PROGRAM = N_(
    "{program} runs on another device: set its download folder there to {folder} (as that "
    "device sees it)."
)
FOLDER_MODE = N_(
    "AirGrabber saves the .torrent files in Downloads. Set your torrent program's download "
    "folder to {folder} too."
)
YOUR_PROGRAM = N_("your torrent program")


class StepState(StrEnum):
    DONE = "done"
    WAITING = "waiting"  # qBittorrent runs: tried again once it is closed (`program_step`)
    FAILED = "failed"
    NOTE = "note"  # the user does this in another program


class Step(StrEnum):
    FOLDERS = "folders"
    FINISHED = "finished"
    LIBRARY = "library"
    FORGE = "forge"
    PROGRAM = "program"


@dataclass(frozen=True, slots=True)
class StepResult:
    step: Step
    state: StepState
    text: str  # translated, for the user (may name the folders: never logged)


@dataclass(frozen=True, slots=True)
class LibraryPlan:
    """The three folders under `base`."""

    base: Path
    downloads: Path
    series: Path
    movies: Path


@dataclass(frozen=True, slots=True)
class Suggestion:
    base: Path
    free: int | None  # bytes free on its drive; None when unknown


def plan_for(base: Path) -> LibraryPlan:
    """The folders Set up my library makes under `base` (named in the current language)."""
    return LibraryPlan(
        base, base / t(DOWNLOADS_NAME), base / t(SERIES_NAME), base / t(MOVIES_NAME)
    )


def fixed_drives() -> list[tuple[Path, int]]:
    """This PC's local fixed drives with their free bytes (Windows; elsewhere none). Blocking."""
    if sys.platform != "win32":
        return []
    import ctypes

    kernel32 = ctypes.windll.kernel32
    mask = kernel32.GetLogicalDrives()
    found: list[tuple[Path, int]] = []
    for index, letter in enumerate(string.ascii_uppercase):
        if not mask & (1 << index):
            continue
        root = f"{letter}:\\"
        if kernel32.GetDriveTypeW(root) != DRIVE_FIXED:
            continue
        try:
            found.append((Path(root), shutil.disk_usage(root).free))
        except OSError:
            continue
    return found


def free_bytes(path: Path) -> int | None:
    """Free bytes on `path`'s drive (its nearest existing folder); None when unknown. Blocking."""
    for candidate in (path, *path.parents):
        try:
            if candidate.exists():
                return shutil.disk_usage(candidate).free
        except OSError:
            return None
    return None


def _same(a: str, b: str) -> bool:
    return os.path.normcase(os.path.normpath(a.strip())) == os.path.normcase(
        os.path.normpath(b.strip())
    )


def _with(folders: Sequence[str], folder: str) -> tuple[str, ...]:
    """`folders` with `folder` added at the end, unless it is there already."""
    if any(_same(existing, folder) for existing in folders):
        return tuple(folders)
    return (*folders, folder)


def _make(plan: LibraryPlan) -> None:
    """The three folders made where missing (an existing one is used as it is). Raises OSError."""
    for folder in (plan.downloads, plan.series, plan.movies):
        folder.mkdir(parents=True, exist_ok=True)
        if not folder.is_dir():
            raise NotADirectoryError(folder.name)


class _FolderLibrary(Protocol):
    async def switch_on(self, films: Sequence[str], series: Sequence[str]) -> str: ...


class _TorrentApp(Protocol):
    async def find(self) -> TorrentApp | None: ...

    async def set_qbittorrent_save_path(self, folder: str) -> QBittorrentSetupResult: ...

    def blocked_reason(self) -> str | None: ...


class _Remote(Protocol):
    def client(self) -> object: ...


class LibrarySetup:
    """Set up my library (module docstring). The window's dialog and, later, the server use it.
    Everything it touches is passed in, so tests use fakes."""

    def __init__(
        self,
        settings: SettingsService,
        folder_library: _FolderLibrary,
        forge: ForgeRuntime | None,
        torrent_app: _TorrentApp,
        remote: _Remote,
        *,
        drives: Callable[[], list[tuple[Path, int]]] = fixed_drives,
        free: Callable[[Path], int | None] = free_bytes,
        qbittorrent_runs: Callable[[], bool] = qbittorrent_running,
        timeout: float = FOLDER_TIMEOUT_S,
    ) -> None:
        self._settings = settings
        self._folder_library = folder_library
        self._forge = forge
        self._torrent_app = torrent_app
        self._remote = remote
        self._drives = drives
        self._free = free
        self._qbittorrent_runs = qbittorrent_runs
        self._timeout = timeout

    async def suggestion(self) -> Suggestion | None:
        """A folder named "Media" on the local fixed drive with the most free space; None when
        no drive is known (then the user chooses)."""
        try:
            drives = await asyncio.wait_for(asyncio.to_thread(self._drives), self._timeout)
        except (OSError, TimeoutError) as exc:
            log.info("Set up my library: the drives couldn't be listed (%s)", type(exc).__name__)
            return None
        if not drives:
            return None
        root, free = max(drives, key=lambda drive: drive[1])
        return Suggestion(root / t(MEDIA_NAME), free)

    async def free_space(self, base: Path) -> int | None:
        """Free bytes where `base` would be; None when unknown (or slow)."""
        try:
            return await asyncio.wait_for(asyncio.to_thread(self._free, base), self._timeout)
        except (OSError, TimeoutError):
            return None

    async def run(
        self, base: Path, on_step: Callable[[StepResult], object] = lambda _result: None
    ) -> list[StepResult]:
        """Every step for `base`, in order; the folders first (when they can't be made, nothing
        else is changed). Never raises for a step: each says how it went, to `on_step` as soon
        as it is done, and to the log with the time it took."""
        plan = plan_for(base)
        results: list[StepResult] = []
        for step in (
            self._folders,
            self._finished,
            self._library,
            self._sorting,
            self.program_step,
        ):
            began = time.monotonic()
            result = await step(plan)
            log.info(
                "Set up my library: %s %s in %.1f s",
                result.step.value,
                result.state.value,
                time.monotonic() - began,
            )
            results.append(result)
            on_step(result)
            if result.step is Step.FOLDERS and result.state is StepState.FAILED:
                return results
        done = sum(result.state is StepState.DONE for result in results)
        log.info("Set up my library: %d of %d steps done", done, len(results))
        return results

    async def _folders(self, plan: LibraryPlan) -> StepResult:
        try:
            await asyncio.wait_for(asyncio.to_thread(_make, plan), self._timeout)
        except (OSError, TimeoutError) as exc:
            log.warning("Set up my library: the folders couldn't be made (%s)", type(exc).__name__)
            return StepResult(Step.FOLDERS, StepState.FAILED, t(FOLDERS_FAILED))
        return StepResult(Step.FOLDERS, StepState.DONE, t(FOLDERS_DONE))

    async def _finished(self, plan: LibraryPlan) -> StepResult:
        changes: dict[str, object] = {"subtitles_folder": str(plan.downloads)}
        if self._settings.current.download_mode is DownloadMode.FOLDER:
            changes["download_dir"] = plan.downloads  # the .torrent files go there
        await self._settings.update(**changes)
        return StepResult(Step.FINISHED, StepState.DONE, t(FINISHED_DONE))

    async def _library(self, plan: LibraryPlan) -> StepResult:
        current = self._settings.current
        films = _with(current.film_folders, str(plan.movies))
        series = _with(current.series_folders, str(plan.series))
        try:
            outcome = await self._folder_library.switch_on(films=films, series=series)
        except Exception as exc:  # the type only: its text could hold a path
            log.warning("Set up my library: counting couldn't start (%s)", type(exc).__name__)
            outcome = "failed"
        if outcome != "on":
            log.info("Set up my library: the folders aren't counted (%s)", outcome)
            return StepResult(Step.LIBRARY, StepState.FAILED, t(LIBRARY_FAILED))
        return StepResult(Step.LIBRARY, StepState.DONE, t(LIBRARY_DONE))

    async def _sorting(self, plan: LibraryPlan) -> StepResult:
        """MediaForge: the library marks, AirGrabber's rule on and Automatic, watching on."""
        from app.forge.destinations import DestinationRefused  # Forge only when it is used

        runtime = self._forge
        forge = None
        if runtime is not None:
            try:
                forge = runtime.services or await runtime.start()
            except Exception as exc:
                log.warning("Set up my library: MediaForge didn't start (%s)", type(exc).__name__)
        if forge is None:
            reason = runtime.reason if runtime is not None else ""
            return StepResult(
                Step.FORGE, StepState.FAILED, t(FORGE_OFF, reason=reason or t("not available"))
            )
        try:
            await forge.destinations.store({"series": str(plan.series), "film": str(plan.movies)})
        except DestinationRefused as refused:
            log.info("Set up my library: MediaForge refused the library folders")
            return StepResult(Step.FORGE, StepState.FAILED, str(refused))
        page = forge.rules_page
        airgrabbers = next((rule for rule in forge.rules.current if rule.airgrabber), None)
        problems: list[str] = []
        if airgrabbers is not None:
            if not airgrabbers.on:
                saved = await page.set_on(airgrabbers.id, True)
                problems += [saved.problem] if not saved.saved and saved.problem else []
            if airgrabbers.mode != "auto":
                saved = await page.set_mode(airgrabbers.id, "auto")
                problems += [saved.problem] if not saved.saved and saved.problem else []
        if forge.settings.current.automatic != "on":
            saved = await page.save(None, {"automatic": "on"})
            problems += [saved.problem] if not saved.saved and saved.problem else []
        if problems:
            log.info("Set up my library: MediaForge refused %d change(s)", len(problems))
            return StepResult(Step.FORGE, StepState.FAILED, problems[0])
        return StepResult(Step.FORGE, StepState.DONE, t(FORGE_DONE))

    async def program_step(self, plan: LibraryPlan) -> StepResult:
        """The torrent program's download folder (again after WAITING: qBittorrent closed)."""
        folder = str(plan.downloads)
        current = self._settings.current
        own = current.download_mode is DownloadMode.REMOTE and set_up_by_airgrabber(current)
        if current.download_mode is DownloadMode.FOLDER:
            return StepResult(Step.PROGRAM, StepState.NOTE, t(FOLDER_MODE, folder=folder))
        if current.download_mode is DownloadMode.REMOTE and not own:
            program = current.remote_kind.program
            return StepResult(
                Step.PROGRAM, StepState.NOTE, t(REMOTE_PROGRAM, program=program, folder=folder)
            )
        if not own:  # APP: Windows' torrent program
            app = await self._torrent_app.find()
            if app is None or app.name != QBITTORRENT:
                program = app.name if app is not None else t(YOUR_PROGRAM)
                return StepResult(
                    Step.PROGRAM, StepState.NOTE, t(OTHER_PROGRAM, program=program, folder=folder)
                )
        refused = self._torrent_app.blocked_reason()
        if refused is not None:  # the Microsoft Store's Python: never "done" for its own copy
            return StepResult(Step.PROGRAM, StepState.FAILED, refused)
        if own and await asyncio.to_thread(self._qbittorrent_runs):
            setter = getattr(self._remote.client(), "set_save_path", None)
            if setter is not None:
                try:
                    await setter(folder)
                except RemoteError as exc:
                    log.info("Set up my library: qBittorrent's Web UI said no (%s)", type(exc).__name__)
                else:
                    return StepResult(Step.PROGRAM, StepState.DONE, t(QB_DONE))
        result = await self._torrent_app.set_qbittorrent_save_path(folder)
        if result in (QBittorrentSetupResult.DONE, QBittorrentSetupResult.ALREADY):
            return StepResult(Step.PROGRAM, StepState.DONE, t(QB_DONE))
        if result is QBittorrentSetupResult.RUNNING:
            return StepResult(Step.PROGRAM, StepState.WAITING, t(QB_WAITING))
        return StepResult(Step.PROGRAM, StepState.FAILED, t(QB_FAILED, folder=folder))
