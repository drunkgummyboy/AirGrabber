"""Self-update from GitHub: compare versions, download the branch archive, swap in the new app files.

An installed copy (made by install.ps1) consists of exactly APP_ENTRIES; an update replaces exactly
those, so nothing else in the folder is touched. User data lives in the data directory
(`app.config.AppPaths`), never next to the code.

Two ways in:
- `UpdateService.install` (Settings' "Update to X") swaps the new files in at once; the app then
  restarts itself (see main.py).
- `UpdateService.stage` (automatic updates) only unpacks and validates the new files into
  `<install>/.update/new`; main.py swaps them in with `apply_staged` once AirGrabber has closed.

Neither ever swaps while a standalone player runs from the install folder (its mutex,
app/player_host/running.py, through `update_guard.player_open`): a player still running against
changed files could later import a mix of versions. `install` then says so; a staged update waits.

A release that names a desktop app (`app/desktop_release.json`, stage 5) fetches it first
(`before_staging`: app/services/desktop_app.py's `fetch_for_update`), so the update never lands
without its app; that failing leaves the update for the next try.

Either way the launch-time package check installs whatever new requirements the update brought, and
what was replaced is kept as the way back (app/update_guard.py). `apply_staged` and the file-system
helpers below use the standard library only.
"""

from __future__ import annotations

import asyncio
import contextlib
import io
import logging
import shutil
import threading
import zipfile
from collections.abc import Awaitable, Callable, Sequence
from pathlib import Path, PurePosixPath

import httpx

from app import __version__, desktop_install, identity, update_channel
from app.bootstrap import version_tuple
from app.config import in_image
from app.i18n import t
from app.identity import PLAYER_FULL_NAME
from app.models import UpdateInfo
from app.services.install_info import Registry, ensure_uninstall_entry
from app import update_guard
from app.update_guard import (
    APP_ENTRIES as APP_ENTRIES,
    STAGING_DIR as STAGING_DIR,
    WentBack,
    ask_to_go_back,
    clear_read_only,
    going_back,
    is_development_copy as is_development_copy,
    keep_previous,
    parse_version as parse_version,
    previous_has,
    previous_version,
    read_version,
    remove_tree,
    rename as rename,
    skipped_version,
    take_went_back,
)

log = logging.getLogger(__name__)

GITHUB_REPO = "drunkgummyboy/AirGrabber"
BRANCH = "main"
BETA_BRANCH = update_channel.BETA_BRANCH  # the Beta choice also reads this one (docs/companion/2026-12-31-release-and-beta-contract.md)
VERSION_URL = f"https://raw.githubusercontent.com/{GITHUB_REPO}/{BRANCH}/app/__init__.py"
ARCHIVE_URL = f"https://codeload.github.com/{GITHUB_REPO}/zip/refs/heads/{BRANCH}"
BETA_VERSION_URL = f"https://raw.githubusercontent.com/{GITHUB_REPO}/{BETA_BRANCH}/app/__init__.py"
BETA_ARCHIVE_URL = f"https://codeload.github.com/{GITHUB_REPO}/zip/refs/heads/{BETA_BRANCH}"

INSTALL_DIR = Path(__file__).resolve().parents[2]
MAX_ARCHIVE_BYTES = 100 * 1024 * 1024
READY_FILE = "ready"  # in STAGING_DIR: written last by stage_archive (holds the staged version)

# Staging, installing and applying run in worker threads, and apply_staged at exit: one at a time.
# A staging thread can outlive the event loop (closing the app cancels the task, not the thread).
_STAGING_LOCK = threading.Lock()
_STAGING_WAIT_S = 120.0


class UpdateError(Exception):
    """An update check or install that failed; the message is shown in the UI. `kind` says what failed in one word
    (`--fetch-update`'s result line, app/services/update_fetch.py): network, download, desktop, unpack or other."""

    def __init__(self, message: str = "", kind: str = "other") -> None:
        super().__init__(message)
        self.kind = kind


def is_newer(latest: str, current: str) -> bool:
    new, old = version_tuple(latest), version_tuple(current)
    return new is not None and old is not None and new > old


class UpdateService:
    def __init__(
        self,
        http: httpx.AsyncClient,
        install_dir: Path = INSTALL_DIR,
        *,
        current: str = __version__,
        registry: Registry | None = None,
        databases: Sequence[Path] = (),
        data_dir: Path | None = None,
    ) -> None:
        """`data_dir`: where the Release / Beta choice's file is (`app/update_channel.py`); none: always release."""
        self._http = http
        self._data_dir = data_dir
        self._won: str | None = None  # the branch whose version won the last Beta check (None: not decided this run)
        self._release_version: str | None = None  # `main`'s version at the last check
        self._dir = install_dir
        self._current = current
        self._registry = registry  # None: the real Windows registry
        self._databases = databases  # copied with each update, for the way back
        # The desktop app this download names, fetched before it is staged or installed (stage 5;
        # set by the wiring). Raises when it can't be: then nothing is staged.
        self.before_staging: Callable[[bytes], Awaitable[None]] | None = None
        # This run's last answer from GitHub and the version made ready to install, for the
        # desktop app's "⬆ Update to v…" / "⬆ Restart to update" badge (phone/frame.py).
        self.last_check: UpdateInfo | None = None
        self.ready_version: str | None = None

    @property
    def current(self) -> str:
        return self._current

    @property
    def installable(self) -> bool:
        """It can update itself: not a development copy, not the owner's test copy, and not the
        Docker image (a new image is pulled instead: the server tells the phones,
        app/server_mode.py)."""
        return not identity.TEST_COPY and not in_image() and not is_development_copy(self._dir)

    @property
    def channel(self) -> str:
        """"release" or "beta": which versions this copy gets (the choice's file, read each time)."""
        return update_channel.read(self._data_dir)

    @property
    def channel_offered(self) -> bool:
        """The choice is offered where the copy can update itself, and has a place to keep it."""
        return self.installable and self._data_dir is not None

    @property
    def release_version(self) -> str | None:
        """`main`'s version as the last check saw it (also while a beta won)."""
        return self._release_version

    @property
    def keeps(self) -> str | None:
        """Back on Release while running a version above the newest release: that version ("You keep version X until a newer
        release comes out"); None otherwise, and before a check has seen the release."""
        released = self._release_version
        if self.channel != update_channel.RELEASE or released is None or not is_newer(self._current, released):
            return None
        return self._current

    async def set_channel(self, word: str) -> bool:
        """Store the choice. Release drops a downloaded beta that waits (and the badge for it); a changed choice forgets which
        branch won. False for another word, a copy that can't update itself, or a file that can't be written."""
        if not self.channel_offered or self._data_dir is None:
            return False
        if not await asyncio.to_thread(update_channel.write, self._data_dir, word):
            return False
        self._won = None
        if word == update_channel.RELEASE:
            dropped = await asyncio.to_thread(self._drop_staged_beta)
            if dropped:
                self.ready_version = None
        return True

    def _drop_staged_beta(self) -> bool:
        with _STAGING_LOCK:  # a download being unpacked finishes first
            return update_channel.drop_staged_beta(self._dir)

    @property
    def previous_version(self) -> str | None:
        """The version this copy can go back to (app/update_guard.py)."""
        return previous_version(self._dir)

    @property
    def returns_to_window(self) -> bool:
        """Going back lands on a version without the desktop app: its window comes back."""
        return desktop_install.present(self._dir) and not previous_has(self._dir, desktop_install.RELEASE_FILE)

    def take_went_back(self) -> WentBack | None:
        """What this start's check did, once."""
        return take_went_back(self._dir)

    async def go_back(self) -> bool:
        """Go back at the next start: the caller restarts. False when that can't be noted."""
        return await asyncio.to_thread(_ask_to_go_back, self._dir)

    async def _version_at(self, url: str) -> str:
        """The version a branch's app/__init__.py names. Raises UpdateError when GitHub can't tell."""
        try:
            response = await self._http.get(url, headers={"Cache-Control": "no-cache"})
        except httpx.HTTPError as exc:
            raise UpdateError(t("Could not reach GitHub."), kind="network") from exc
        if response.status_code == 404:
            raise UpdateError(t("GitHub doesn't have an AirGrabber 2 version yet."), kind="network")
        if response.status_code != 200:
            raise UpdateError(t("GitHub answered HTTP {status}.", status=response.status_code), kind="network")
        latest = parse_version(response.text)
        if latest is None:
            raise UpdateError(t("GitHub doesn't have an AirGrabber 2 version yet."), kind="network")
        return latest

    async def _decide(self) -> str:
        """The newest version to offer, and which branch it comes from (`self._won`). Release: `main`'s. Beta: both branches', the
        higher wins, equal: main; a beta branch that isn't there (or doesn't answer) is main only. An error of `main` is the
        check's error, even if beta answered."""
        if self.channel != update_channel.BETA:
            self._won = None
            latest = await self._version_at(VERSION_URL)
            self._release_version = latest
            return latest
        main, beta = await asyncio.gather(
            self._version_at(VERSION_URL), self._version_at(BETA_VERSION_URL), return_exceptions=True
        )
        if isinstance(main, BaseException):
            raise main
        self._release_version = main
        if isinstance(beta, str) and is_newer(beta, main):
            self._won = update_channel.BETA_BRANCH
            return beta
        if isinstance(beta, BaseException) and not isinstance(beta, UpdateError):
            raise beta  # not an answer problem: a bug or a cancelled run
        self._won = update_channel.MAIN_BRANCH
        return main

    async def check(self) -> UpdateInfo:
        """The newest version on GitHub (with the Beta choice: on either branch). Raises UpdateError when GitHub can't tell."""
        latest = await self._decide()
        newer = is_newer(latest, self._current)
        skipped = newer and skipped_version(self._dir) == latest
        self.last_check = UpdateInfo(
            current=self._current,
            latest=latest,
            available=newer and not skipped,
            installable=self.installable,
            skipped=skipped,
        )
        return self.last_check

    async def install(self, progress: Callable[[str], None] | None = None) -> str:
        """Download the latest version and swap it in. Returns the version now installed.

        The running process keeps the old code in memory: restart right after this returns.
        """
        if identity.TEST_COPY:
            raise UpdateError(t("This is the test copy; it doesn't update itself."))
        if not self.installable:
            raise UpdateError(t("This is a development copy; it is never overwritten by an update."))
        report = progress or (lambda _text: None)
        report(t("Downloading update…"))
        data, _branch = await self._download()
        await self._with_desktop_app(data)
        report(t("Installing update…"))
        version = await asyncio.to_thread(
            install_archive, data, self._dir, databases=self._databases
        )
        log.info("Updated from %s to %s", self._current, version)
        return version

    async def stage(self) -> str:
        """Download the latest version and unpack it, ready to be swapped in once AirGrabber has
        closed (main.py calls `apply_staged`). Returns the staged version.

        Raises UpdateError, also when the download is not newer than the running version.
        """
        if not self.installable:
            raise UpdateError(t("This is a development copy; it is never overwritten by an update."))
        data, branch = await self._download()
        await self._with_desktop_app(data)
        try:
            version = await asyncio.to_thread(
                stage_archive, data, self._dir, newer_than=self._current, branch=branch
            )
        except OSError as exc:
            log.warning("Could not unpack the update: %r", exc)
            raise UpdateError(t("Could not unpack the update."), kind="unpack") from exc
        except UpdateError as exc:
            exc.kind = "unpack"  # a download that isn't a good archive, or isn't newer
            raise
        log.info("Update %s is ready; it is installed when AirGrabber closes", version)
        self.ready_version = version
        return version

    async def _with_desktop_app(self, data: bytes) -> None:
        if self.before_staging is None:
            return
        try:
            await self.before_staging(data)
        except Exception as exc:  # DesktopFetchError's message is a plain sentence
            log.warning("The update's desktop app couldn't be fetched (%s)", type(exc).__name__)
            raise UpdateError(
                t("The update's AirGrabber app couldn't be downloaded, so it is tried again later."),
                kind="desktop",
            ) from exc

    async def register_install(self) -> None:
        """Create or refresh this copy's entry in Windows' "Installed apps" (installed copies only)."""
        if self.installable:
            await asyncio.to_thread(
                ensure_uninstall_entry, self._dir, self._current, registry=self._registry
            )

    async def _branch_to_fetch(self) -> str:
        """The branch the archive comes from: `main` for Release; for Beta the one that won the last check, decided now when
        none was made this run (a restart, `--fetch-update`)."""
        if self.channel != update_channel.BETA:
            return update_channel.MAIN_BRANCH
        if self._won is None:
            await self._decide()
        return self._won or update_channel.MAIN_BRANCH

    async def _download(self) -> tuple[bytes, str]:
        branch = await self._branch_to_fetch()
        url = BETA_ARCHIVE_URL if branch == update_channel.BETA_BRANCH else ARCHIVE_URL
        return await self._fetch_archive(url), branch

    async def _fetch_archive(self, url: str) -> bytes:
        try:
            async with self._http.stream("GET", url, timeout=httpx.Timeout(30.0)) as response:
                if response.status_code != 200:
                    raise UpdateError(
                        t("Download failed: GitHub answered HTTP {status}.", status=response.status_code),
                        kind="download",
                    )
                body = bytearray()
                async for chunk in response.aiter_bytes():
                    body += chunk
                    if len(body) > MAX_ARCHIVE_BYTES:
                        raise UpdateError(t("Download failed: the archive is unexpectedly large."), kind="download")
                return bytes(body)
        except httpx.HTTPError as exc:
            raise UpdateError(t("Download failed: could not reach GitHub."), kind="download") from exc


# Everything below is plain, blocking file-system work on its arguments: it runs in a worker
# thread, or (apply_staged) in main.py after shutdown.


def _ask_to_go_back(install_dir: Path) -> bool:
    with _STAGING_LOCK:  # a download being unpacked finishes first; the way back removes it
        return ask_to_go_back(install_dir)


def install_archive(data: bytes, install_dir: Path, *, databases: Sequence[Path] = ()) -> str:
    """Unpack a GitHub branch archive and swap its APP_ENTRIES in. Returns the new version.

    The old files are moved aside first and put back if anything fails half-way; when all went
    well they stay as the way back, with a copy of `databases`.
    """
    if update_guard.player_open(install_dir):
        raise UpdateError(t("Close {player} first, then try again.", player=PLAYER_FULL_NAME))
    with _STAGING_LOCK:
        version = _unpack(data, install_dir)
        staging = install_dir / STAGING_DIR
        was = read_version(install_dir / "app" / "__init__.py")
        _swap(staging / "new", staging / "old", install_dir)
        keep_previous(install_dir, staging / "old", was=was, now=version, databases=databases)
        remove_tree(staging)  # best effort: a leftover is cleared by the next update
        return version


def stage_archive(
    data: bytes, install_dir: Path, *, newer_than: str | None = None, branch: str = update_channel.MAIN_BRANCH
) -> str:
    """Unpack and validate a GitHub branch archive into `<install>/.update/new` without swapping
    it in (that is `apply_staged`'s job). Returns the staged version.

    With `newer_than`, an archive that is not newer than that version is refused (UpdateError).
    The ready marker is written last, so an unpack that was cut short is never applied.
    """
    with _STAGING_LOCK:
        version = _unpack(data, install_dir)
        staging = install_dir / STAGING_DIR
        try:
            if newer_than is not None and not is_newer(version, newer_than):
                raise UpdateError(
                    t(
                        "The download is version {version}, which is not newer than {current}.",
                        version=version,
                        current=newer_than,
                    )
                )
            (staging / update_channel.BRANCH_FILE).write_text(branch, encoding="utf-8")
            (staging / READY_FILE).write_text(version, encoding="utf-8")
        except BaseException:
            remove_tree(staging)
            raise
        return version


def apply_staged(install_dir: Path, *, databases: Sequence[Path] = ()) -> str | None:
    """Swap in the update `stage_archive` left in `<install>/.update`. Returns the version
    installed, or None when nothing was installed.

    main.py calls this once AirGrabber has shut down. It never raises: a failed swap is rolled
    back and logged. A staged update that is incomplete, or not newer than the version on disk
    (the installer ran in between), is deleted instead. A development copy is never touched. The
    replaced files stay as the way back, with a copy of `databases`.
    """
    try:
        if is_development_copy(install_dir):
            return None
        if not _STAGING_LOCK.acquire(timeout=_STAGING_WAIT_S):
            log.warning("The update was still being unpacked; it is installed next time")
            return None
        try:
            return _apply_staged(install_dir, databases)
        finally:
            _STAGING_LOCK.release()
    except Exception:
        log.exception("Installing the downloaded update failed")
        return None


def _apply_staged(install_dir: Path, databases: Sequence[Path]) -> str | None:
    staging = install_dir / STAGING_DIR
    if not staging.exists():
        return None
    if going_back(install_dir):  # asked for just now: what is on disk leaves at the next start
        remove_tree(staging)
        return None
    staged = _staged_version(staging)
    if staged is None:
        log.info("Removing an incomplete downloaded update")
        remove_tree(staging)
        return None
    installed = read_version(install_dir / "app" / "__init__.py")
    if installed is None or not is_newer(staged, installed):
        log.info("Removing the downloaded update %s: %s is installed", staged, installed or "?")
        remove_tree(staging)
        return None
    if update_guard.player_open(install_dir):
        log.info("A player is open: the downloaded update %s waits", staged)
        return None
    old = staging / "old"
    try:
        _swap(staging / "new", old, install_dir)
    except UpdateError as exc:
        log.warning("Could not install the downloaded update %s: %s", staged, exc)
        (staging / READY_FILE).unlink(missing_ok=True)  # never tried again
        if not old.exists() or not any(old.iterdir()):  # rolled back: no old file is left there
            remove_tree(staging)
        return None
    keep_previous(install_dir, old, was=installed, now=staged, databases=databases)
    remove_tree(staging)  # best effort: a leftover is cleared by the next update
    log.info("Installed the downloaded update: %s -> %s", installed, staged)
    return staged


def _unpack(data: bytes, install_dir: Path) -> str:
    """Extract and validate an archive into `<install>/.update/new` (cleared first). Returns its
    version. On failure the staging folder is removed again and nothing else was changed."""
    staging = install_dir / STAGING_DIR
    remove_tree(staging)
    if staging.exists():
        raise UpdateError(
            t("Could not clear the folder {folder}; delete it and try again.", folder=staging)
        )
    new = staging / "new"
    try:
        try:
            with zipfile.ZipFile(io.BytesIO(data)) as archive:
                _extract(archive, new)
        except zipfile.BadZipFile as exc:
            raise UpdateError(t("The download is not a valid archive.")) from exc
        for entry in APP_ENTRIES:
            if not (new / entry).exists():
                raise UpdateError(t("The download has no {entry}; nothing was changed.", entry=entry))
        version = read_version(new / "app" / "__init__.py")
        if version is None:
            raise UpdateError(t("The download has no version number; nothing was changed."))
    except BaseException:
        remove_tree(staging)
        raise
    return version


def _staged_version(staging: Path) -> str | None:
    """The version of a complete staged update (ready marker written, every entry there, the
    marker's version is the files' version), else None."""
    try:
        marker = (staging / READY_FILE).read_text(encoding="utf-8").strip()
    except OSError:
        return None
    new = staging / "new"
    if not all((new / entry).exists() for entry in APP_ENTRIES):
        return None
    version = read_version(new / "app" / "__init__.py")
    return version if version is not None and version == marker else None


def _extract(archive: zipfile.ZipFile, target: Path) -> None:
    """The APP_ENTRIES part of the archive, without its top folder ("AirGrabber-main/")."""
    names = [info.filename for info in archive.infolist()]
    tops = {name.split("/", 1)[0] for name in names}
    if len(tops) != 1:
        raise UpdateError(t("The download has an unexpected layout; nothing was changed."))
    root = target.resolve()
    for info in archive.infolist():
        parts = PurePosixPath(info.filename).parts[1:]
        if not parts or parts[0] not in APP_ENTRIES or "__pycache__" in parts:
            continue
        destination = root.joinpath(*parts).resolve()
        if not destination.is_relative_to(root) or ".." in parts:
            raise UpdateError(t("The download contains unsafe paths; nothing was changed."))
        if info.is_dir():
            destination.mkdir(parents=True, exist_ok=True)
            continue
        destination.parent.mkdir(parents=True, exist_ok=True)
        with archive.open(info) as source, destination.open("wb") as out:
            shutil.copyfileobj(source, out)


def _swap(new: Path, old: Path, install_dir: Path) -> None:
    old.mkdir(parents=True, exist_ok=True)
    started: list[str] = []
    try:
        for entry in APP_ENTRIES:
            target = install_dir / entry
            started.append(entry)
            if target.exists():
                rename(target, old / entry)
            rename(new / entry, target)
    except OSError as exc:
        log.warning("Update could not replace the app files; rolling back: %r", exc)
        try:
            for entry in reversed(started):
                target = install_dir / entry
                if not (new / entry).exists() and target.exists():  # the new copy made it in
                    _remove(target)
                if (old / entry).exists():
                    rename(old / entry, target)
        except OSError as rollback:
            log.error("Rolling back the update failed: %r", rollback)
            raise UpdateError(
                t(
                    "The update failed half-way and could not be undone. "
                    "Reinstall AirGrabber with the install command."
                )
            ) from exc
        raise UpdateError(
            t(
                "Could not replace the app files (is another program using them?). "
                "Nothing was changed."
            )
        ) from exc


def _remove(path: Path) -> None:
    if path.is_dir():
        shutil.rmtree(path, onexc=clear_read_only)
    else:
        with contextlib.suppress(FileNotFoundError):
            path.unlink()
