"""The phone app this PC hands its phones (docs/companion/2026-12-13-phone-app-from-pc-contract.md).

One folder, `<data>\\phone-app`: `version.json` (`versionCode`, `versionName`, `sha256`) and the
APK. What is offered is the `*.apk` there whose SHA-256 is the one version.json names
(`refresh`: read in a thread, a file hashed again only when it changed); hello and the routes
(app/services/phone/phone_app.py) use it.

- **The real edition** fetches it (`run`, in app/services/background.py's list) as `app/phone_release.json`
  names it (in the release only, as desktop_release.json): a versioned file of the `phone-app` GitHub
  release, streamed into the folder with its size capped and its checksum checked, version.json written
  last; tried again after RETRY_AFTER_S. Without that file, in a development folder and in the test
  copy nothing is fetched.
- **The test copy**'s folder is filled by hand (a new try of the phone app).

Logs give version names only: never a URL, a path or an exception's text.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import os
import re
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import httpx

from app import identity
from app.health import RECORD
from app.update_guard import is_development_copy

log = logging.getLogger(__name__)

VERSION_FILE = "version.json"
FETCHED_APK = "AirGrabber-Companion.apk"  # what the real edition's fetch writes
RELEASE_FILE = ("app", "phone_release.json")  # in the install folder
RELEASE_URL = "https://github.com/drunkgummyboy/AirGrabber/releases/download/phone-app/"
MAX_BYTES = 300 * 1024 * 1024
CHUNK = 1024 * 1024
TIMEOUT = httpx.Timeout(10.0, connect=5.0, read=60.0)
FIRST_S = 30.0  # after a start, once it has settled
CHECK_EVERY_S = 60.0
RETRY_AFTER_S = 3600.0
_FILE_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,99}\.apk$")
_VERSION_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,39}$")
_SHA256 = re.compile(r"^[0-9a-f]{64}$")


@dataclass(frozen=True, slots=True)
class PhoneAppOffer:
    version_code: int
    version_name: str
    sha256: str
    path: Path
    size: int


@dataclass(frozen=True, slots=True)
class PhoneRelease:
    version_code: int
    version_name: str
    file: str
    size: int
    sha256: str


def _number(value: Any) -> int:
    """A whole number above 0, else 0."""
    return value if isinstance(value, int) and not isinstance(value, bool) and value > 0 else 0


def _described(text: str, code_key: str, name_key: str) -> tuple[dict[str, Any], int, str, str] | None:
    """What both files say: (the document, version code, version name, checksum); None when it
    doesn't hold all three."""
    try:
        data = json.loads(text)
    except ValueError:
        return None
    if not isinstance(data, dict):
        return None
    code, name, sha = _number(data.get(code_key)), data.get(name_key), data.get("sha256")
    if not (code and isinstance(name, str) and _VERSION_NAME.match(name)):
        return None
    if not (isinstance(sha, str) and _SHA256.match(sha.lower())):
        return None
    return data, code, name, sha.lower()


def parse_release(text: str) -> PhoneRelease | None:
    """`phone_release.json`'s content, checked; None when it isn't one."""
    said = _described(text, "version_code", "version_name")
    if said is None:
        return None
    data, code, name, sha = said
    file, size = data.get("file"), _number(data.get("size"))
    if not (isinstance(file, str) and _FILE_NAME.match(file) and 0 < size <= MAX_BYTES):
        return None
    return PhoneRelease(code, name, file, size, sha)


def _checksum(path: Path) -> str:
    with path.open("rb") as handle:
        return hashlib.file_digest(handle, "sha256").hexdigest()


class PhoneApp:
    def __init__(
        self,
        http: httpx.AsyncClient,
        folder: Path,
        install_dir: Path,
        *,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._http = http
        self._folder = folder
        self._install = install_dir
        self._clock = clock
        self._hashes: dict[tuple[str, int, int], str] = {}  # (name, size, mtime) -> checksum
        self._failed_at: float | None = None
        self.current: PhoneAppOffer | None = None  # as of the last `refresh`

    @property
    def version_code(self) -> int | None:
        """Hello's `app_from_pc`."""
        return self.current.version_code if self.current is not None else None

    @property
    def version_name(self) -> str | None:
        """The offered app's versionName (`GET /v1/devices`' `update_waiting`)."""
        return self.current.version_name if self.current is not None else None

    async def refresh(self) -> PhoneAppOffer | None:
        """The folder looked at again."""
        self.current = await asyncio.to_thread(self._look)
        return self.current

    def _look(self) -> PhoneAppOffer | None:
        """Blocking."""
        try:
            text = (self._folder / VERSION_FILE).read_text(encoding="utf-8-sig")
            said = _described(text, "versionCode", "versionName")
            if said is None:
                return None
            _data, code, name, sha = said
            files = [(path, path.stat()) for path in self._folder.glob("*.apk") if path.is_file()]
            for path, stat in sorted(files, key=lambda one: one[1].st_mtime_ns, reverse=True):
                if not 0 < stat.st_size <= MAX_BYTES:
                    continue
                key = (path.name, stat.st_size, stat.st_mtime_ns)
                digest = self._hashes.get(key)
                if digest is None:
                    digest = self._hashes[key] = _checksum(path)
                if digest == sha:
                    return PhoneAppOffer(code, name, sha, path, stat.st_size)
        except (OSError, UnicodeDecodeError):
            return None
        return None

    # -- the real edition's fetch -----------------------------------------------------------------

    def _release(self) -> PhoneRelease | None:
        """What this release names; never for the test copy or a development folder. Blocking."""
        if identity.TEST_COPY or is_development_copy(self._install):
            return None
        try:
            text = self._install.joinpath(*RELEASE_FILE).read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            return None
        return parse_release(text)

    async def run(self) -> None:
        """While AirGrabber runs (app/services/background.py)."""
        await asyncio.sleep(FIRST_S)
        while True:
            try:
                with RECORD.loop_run("phone-app"):
                    await self.check()
            except Exception as exc:  # the type only: a message could hold a path
                log.warning("The phone app's check failed (%s)", type(exc).__name__)
            await asyncio.sleep(CHECK_EVERY_S)

    async def check(self) -> None:
        """One pass: the release's phone app fetched when the folder doesn't hold it."""
        release = await asyncio.to_thread(self._release)
        if release is None:
            return
        offer = await self.refresh()
        if offer is not None and (offer.version_code, offer.sha256) == (
            release.version_code,
            release.sha256,
        ):
            return
        if self._failed_at is not None and self._clock() - self._failed_at < RETRY_AFTER_S:
            return
        if await self._fetch(release):
            self._failed_at = None
            log.info("The phone app %s was fetched", release.version_name)
            await self.refresh()
        else:
            self._failed_at = self._clock()

    async def _fetch(self, release: PhoneRelease) -> bool:
        part = self._folder / "download.part"
        try:
            await asyncio.to_thread(self._folder.mkdir, parents=True, exist_ok=True)
            digest = hashlib.sha256()
            done = 0
            url = RELEASE_URL + release.file
            async with self._http.stream("GET", url, timeout=TIMEOUT) as response:
                if response.status_code != 200:
                    log.warning("The phone app's download: HTTP %s", response.status_code)
                    return False
                with part.open("wb") as out:
                    async for chunk in response.aiter_bytes(CHUNK):
                        done += len(chunk)
                        if done > release.size:
                            break
                        digest.update(chunk)
                        out.write(chunk)
            if done != release.size or digest.hexdigest() != release.sha256:
                log.warning("The phone app's download isn't the file the release names")
                return False
            await asyncio.to_thread(self._put, part, release)
            return True
        except (httpx.HTTPError, OSError) as exc:
            log.warning("The phone app couldn't be fetched (%s)", type(exc).__name__)
            return False
        finally:
            part.unlink(missing_ok=True)

    def _put(self, part: Path, release: PhoneRelease) -> None:
        """The checked download in place, version.json last. Blocking."""
        os.replace(part, self._folder / FETCHED_APK)
        described = self._folder / (VERSION_FILE + ".part")
        described.write_text(
            json.dumps(
                {
                    "versionCode": release.version_code,
                    "versionName": release.version_name,
                    "sha256": release.sha256,
                }
            ),
            encoding="utf-8",
        )
        os.replace(described, self._folder / VERSION_FILE)
