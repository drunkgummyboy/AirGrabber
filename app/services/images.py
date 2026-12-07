"""Poster cache: decoded, resized images in memory over the raw downloaded bytes on disk.

A file's modified time says when the poster was last used (written at most once a day: Windows'
last-access time is often off). What wasn't used for six months goes (`prune`, once a day) and
is downloaded again when it is needed.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
import contextlib
import hashlib
import io
import logging
import os
import re
import stat
import tempfile
import time
from collections import OrderedDict
from pathlib import Path, PurePosixPath
from typing import Protocol
from urllib.parse import urlsplit

import httpx
from PIL import Image, ImageOps

from app.health import RECORD

log = logging.getLogger(__name__)

MAX_DOWNLOAD_BYTES = 10 * 1024 * 1024
_SUFFIXES = frozenset({".jpg", ".jpeg", ".png", ".webp", ".gif"})
_DEFAULT_SUFFIX = ".jpg"

LIBRARY_FOLDER = "plex"  # the Library page's own cache, inside the posters folder
_DAY_S = 24 * 60 * 60
UNUSED_AFTER_S = 183 * _DAY_S  # six months
_MARK_EVERY_S = _DAY_S
PRUNE_EVERY_S = _DAY_S
# What the cache writes (`_file_name`, `_write_atomic`'s temporary file): nothing else is removed.
_OWN_FILE = re.compile(r"[0-9a-f]{40}\.(?:jpe?g|png|webp|gif)|\.[0-9a-f]{40}-[^.]*\.tmp")


class Finish(Protocol):
    """A last step `ImageCache.get` runs on the cropped image, in the same worker thread.

    It is part of the memory key, so it must hash and compare by value (a frozen dataclass), and
    it must be pure: a new image out, its argument left alone.
    """

    def __call__(self, image: Image.Image, /) -> Image.Image: ...


_MemoryKey = tuple[str, tuple[int, int], Finish | None]


class ImageCache:
    """Two-level image cache: an LRU of decoded, resized images over a directory of raw bytes.

    `get` looks in memory (keyed by url, size and finish step), then on disk, then downloads.
    Concurrent calls for one url, whatever sizes they ask for, share a single disk read or
    download.

    Thread safety: all file I/O and Pillow work runs in worker threads via `asyncio.to_thread`,
    but those functions are pure (bytes/path in, result out) and never see the cache's state.
    The LRU `OrderedDict` and the in-flight table are only ever touched on the event-loop
    thread, so this confinement is what makes the LRU thread-safe without locks. Use one
    instance from one event loop only.

    Returned images are shared between callers and must be treated as read-only.

    `raw` gives a url's original file bytes (for saving a poster as it is), from the same disk
    cache, with the same de-duplication of concurrent calls, size limit and never-raise rule.
    """

    def __init__(
        self,
        http: httpx.AsyncClient,
        directory: Path,
        *,
        memory_items: int = 300,
        max_concurrent: int = 6,
        fetch: Callable[[str], Awaitable[bytes | None]] | None = None,
        clock: Callable[[], float] = time.time,
    ) -> None:
        """`fetch`: gets a "url"'s bytes instead of an HTTP GET (the Library page's Plex
        posters: PlexService.poster, the token in its header only)."""
        if max_concurrent < 1:
            raise ValueError("max_concurrent must be at least 1")
        self._fetcher = fetch
        self._clock = clock
        self._marked: dict[str, float] = {}  # url -> when `_used` last marked its file
        self._http = http
        self._directory = directory
        self._memory_items = max(0, memory_items)
        self._wide: set[str] = set()  # urls whose picture is wider than tall (`poster`)
        self._memory: OrderedDict[_MemoryKey, Image.Image] = OrderedDict()
        self._inflight: dict[str, asyncio.Task[Image.Image | None]] = {}
        self._raw_inflight: dict[str, asyncio.Task[bytes | None]] = {}
        self._downloads = asyncio.Semaphore(max_concurrent)
        directory.mkdir(parents=True, exist_ok=True)

    async def get(
        self,
        url: str | None,
        size: tuple[int, int],
        *,
        finish: Finish | None = None,
        keep: bool = True,
    ) -> Image.Image | None:
        """The image at `url`, cropped to fill exactly `size` pixels, in RGB or RGBA mode; with
        `finish`, whatever `finish` makes of that crop (cached per url, size and finish; with
        `keep=False` not in memory: for pictures too big for a memory that counts items).

        None without a url, or when the image cannot be downloaded or decoded (logged at DEBUG).
        Never raises for network or image problems; a non-positive size is a ValueError.
        """
        if not url:
            return None
        width, height = size
        if width < 1 or height < 1:
            raise ValueError(f"invalid image size {size!r}")
        key: _MemoryKey = (url, (width, height), finish)
        cached = self._memory.get(key)
        if cached is not None:
            self._memory.move_to_end(key)
            self._used(url)
            return cached

        source = await self._source(url)
        if source is None:
            return None
        try:
            fitted = await asyncio.to_thread(_fit, source, key[1], finish)
        except Exception as exc:
            log.debug("Could not resize image %s to %s: %r", url, key[1], exc)
            return None
        return self._remember(key, fitted) if keep else fitted

    async def poster(
        self, url: str | None, size: tuple[int, int], *, finish: Finish | None = None
    ) -> Image.Image | None:
        """`get` for a poster: None for a picture wider than tall (a video frame or a backdrop,
        as Plex holds for a film it got wrong; the owner, 2026-12-02), so the card shows its
        title tile instead of a cropped strip of it."""
        if not url:
            return None
        if url in self._wide:
            self._used(url)
            return None
        if (url, (size[0], size[1]), finish) not in self._memory:
            source = await self._source(url)
            if source is None:
                return None
            if source.width > source.height:
                self._wide.add(url)
                return None
        return await self.get(url, size, finish=finish)

    async def raw(self, url: str | None) -> bytes | None:
        """The original bytes of the image at `url`, from the disk cache or downloaded (and then
        stored there); concurrent calls for one url share one disk read or download.

        None without a url, or when the image cannot be downloaded, is over the size limit or
        does not decode (logged at DEBUG). Never raises for network or image problems.
        """
        if not url:
            return None
        task = self._raw_inflight.get(url)
        if task is None:
            task = asyncio.create_task(self._load_raw(url), name=f"image cache (raw): {url}")
            self._raw_inflight[url] = task
            task.add_done_callback(lambda done: self._raw_finished(url, done))
        # A cancelled caller must not cancel the load the other callers are still awaiting.
        return await asyncio.shield(task)

    async def prune(self) -> int:
        """Delete the cache's files not used for six months, here and in the Library page's folder.

        Returns the number of files deleted. In a worker thread: listing and checking thousands
        of files (a virus scanner looking on) takes long enough to hold up the window.
        """
        return await asyncio.to_thread(_prune, self._directory, self._clock() - UNUSED_AFTER_S)

    async def run_pruning(
        self, *, sleep: Callable[[float], Awaitable[object]] = asyncio.sleep
    ) -> None:
        """`prune` now and then once a day, until cancelled."""
        while True:
            try:
                with RECORD.loop_run("poster-prune"):
                    removed = await self.prune()
            except OSError as exc:  # the type only: the message holds a path
                log.warning("Could not tidy the poster cache: %s", type(exc).__name__)
            else:
                if removed:
                    log.info("Removed %d posters not used for six months", removed)
            await sleep(PRUNE_EVERY_S)

    def _used(self, url: str) -> None:
        """A use that didn't read the file (from memory): mark it too, once a day. A stat and
        at most one write of a local file, so on the loop."""
        now = self._clock()
        if now - self._marked.get(url, 0.0) >= _MARK_EVERY_S:
            self._marked[url] = now
            _mark_used(self._directory / _file_name(url), now)

    async def _source(self, url: str) -> Image.Image | None:
        """The full-size decoded image, loaded once for every concurrent caller of this url."""
        task = self._inflight.get(url)
        if task is None:
            task = asyncio.create_task(self._load(url), name=f"image cache: {url}")
            self._inflight[url] = task
            task.add_done_callback(lambda done: self._finished(url, done))
        # A cancelled caller must not cancel the load the other callers are still awaiting.
        return await asyncio.shield(task)

    def _finished(self, url: str, task: asyncio.Task[Image.Image | None]) -> None:
        if self._inflight.get(url) is task:
            del self._inflight[url]

    def _raw_finished(self, url: str, task: asyncio.Task[bytes | None]) -> None:
        if self._raw_inflight.get(url) is task:
            del self._raw_inflight[url]

    def _remember(self, key: _MemoryKey, image: Image.Image) -> Image.Image:
        existing = self._memory.get(key)
        if existing is not None:  # a concurrent caller for the same size finished first
            self._memory.move_to_end(key)
            return existing
        self._memory[key] = image
        while len(self._memory) > self._memory_items:
            self._memory.popitem(last=False)
        return image

    async def _load(self, url: str) -> Image.Image | None:
        """Disk, then network. Never raises (except when cancelled): all callers may have gone,
        and an exception nobody retrieves would only be reported at garbage collection."""
        path = self._directory / _file_name(url)
        try:
            image = await asyncio.to_thread(_read_cached, path, self._clock())
        except _CorruptFile as exc:
            log.debug("Deleted corrupt cached image for %s (%s); downloading it again", url, exc)
        except Exception as exc:
            log.debug("Could not read cached image for %s: %r", url, exc)
        else:
            if image is not None:
                return image
        return await self._download(url, path)

    async def _load_raw(self, url: str) -> bytes | None:
        """`_load` for `raw`: disk, then network, bytes checked to decode. Never raises (except
        when cancelled)."""
        path = self._directory / _file_name(url)
        try:
            data = await asyncio.to_thread(_read_cached_bytes, path, self._clock())
        except _CorruptFile as exc:
            log.debug("Deleted corrupt cached image for %s (%s); downloading it again", url, exc)
        except Exception as exc:
            log.debug("Could not read cached image for %s: %r", url, exc)
        else:
            if data is not None:
                return data
        try:
            data = await self._fetch(url)
        except Exception as exc:
            log.debug("Could not download image %s: %r", url, exc)
            return None
        if data is None:
            return None
        try:
            await asyncio.to_thread(_decode, data)
        except Exception as exc:
            log.debug("Downloaded data for %s is not a usable image: %r", url, exc)
            return None
        try:
            await asyncio.to_thread(_write_atomic, path, data)
        except Exception as exc:
            log.debug("Could not store image %s in the cache: %r", url, exc)
        return data

    async def _download(self, url: str, path: Path) -> Image.Image | None:
        try:
            data = await self._fetch(url)
        except Exception as exc:
            log.debug("Could not download image %s: %r", url, exc)
            return None
        if data is None:
            return None
        try:
            image = await asyncio.to_thread(_decode, data)
        except Exception as exc:
            log.debug("Downloaded data for %s is not a usable image: %r", url, exc)
            return None
        try:
            await asyncio.to_thread(_write_atomic, path, data)
        except Exception as exc:
            log.debug("Could not store image %s in the cache: %r", url, exc)
        return image

    async def _fetch(self, url: str) -> bytes | None:
        """The response body, or None for a non-200 status or a body over the size limit."""
        if self._fetcher is not None:
            async with self._downloads:
                data = await self._fetcher(url)
            return data if data is not None and len(data) <= MAX_DOWNLOAD_BYTES else None
        async with (
            self._downloads,
            self._http.stream("GET", url, follow_redirects=True) as response,
        ):
            if response.status_code != 200:
                log.debug("Could not download image %s: HTTP %d", url, response.status_code)
                return None
            declared = response.headers.get("Content-Length", "")
            if declared.isdigit() and int(declared) > MAX_DOWNLOAD_BYTES:
                log.debug("Image %s is too large (%s bytes)", url, declared)
                return None
            body = bytearray()
            async for chunk in response.aiter_bytes():
                body += chunk
                if len(body) > MAX_DOWNLOAD_BYTES:
                    log.debug("Image %s is too large (over %d bytes)", url, MAX_DOWNLOAD_BYTES)
                    return None
            return bytes(body)


class _CorruptFile(Exception):
    """A cache file that failed to decode. It has already been deleted."""


def _file_name(url: str) -> str:
    try:
        suffix = PurePosixPath(urlsplit(url).path).suffix.lower()
    except ValueError:
        suffix = ""
    if suffix not in _SUFFIXES:
        suffix = _DEFAULT_SUFFIX
    digest = hashlib.sha1(url.encode("utf-8", "surrogatepass"), usedforsecurity=False)
    return digest.hexdigest() + suffix


# Everything below runs in worker threads: pure functions of their arguments.


def _decode(data: bytes) -> Image.Image:
    """Fully decode image bytes into a detached RGB (or, with transparency, RGBA) image.

    Raises on anything Pillow cannot decode.
    """
    with Image.open(io.BytesIO(data)) as opened:
        opened.load()
        # convert() always returns a new, fully loaded image that outlives `opened`.
        return opened.convert("RGBA" if opened.has_transparency_data else "RGB")


def _fit(source: Image.Image, size: tuple[int, int], finish: Finish | None) -> Image.Image:
    fitted = ImageOps.fit(source, size, Image.Resampling.LANCZOS)
    return fitted if finish is None else finish(fitted)


def _mark_used(path: Path, now: float) -> None:
    """Set the file's modified time to `now`, unless it was set less than a day ago."""
    with contextlib.suppress(OSError):
        if now - os.stat(path).st_mtime >= _MARK_EVERY_S:
            os.utime(path, (now, now))


def _read_cached(path: Path, now: float) -> Image.Image | None:
    """Decode a cache file and mark it recently used; None when there is no such file.

    A file that fails to decode is deleted and reported as `_CorruptFile`.
    """
    try:
        data = path.read_bytes()
    except FileNotFoundError:
        return None
    try:
        image = _decode(data)
    except Exception as exc:
        with contextlib.suppress(OSError):
            path.unlink()
        raise _CorruptFile(repr(exc)) from exc
    _mark_used(path, now)
    return image


def _read_cached_bytes(path: Path, now: float) -> bytes | None:
    """A cache file's bytes, checked to decode, and the file marked recently used; None when
    there is no such file. A file that fails to decode is deleted and reported as `_CorruptFile`.
    """
    try:
        data = path.read_bytes()
    except FileNotFoundError:
        return None
    try:
        _decode(data)
    except Exception as exc:
        with contextlib.suppress(OSError):
            path.unlink()
        raise _CorruptFile(repr(exc)) from exc
    _mark_used(path, now)
    return data


def _write_atomic(path: Path, data: bytes) -> None:
    fd, temp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.stem}-", suffix=".tmp")
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
        os.replace(temp, path)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(temp)
        raise


def _prune(directory: Path, before: float) -> int:
    """Delete the cache's own files last used before `before`, in `directory` and its
    `LIBRARY_FOLDER` (never through a link or junction: that could lead anywhere)."""
    folders = [directory]
    library = directory / LIBRARY_FOLDER
    if not (os.path.islink(library) or os.path.isjunction(library)):
        folders.append(library)
    deleted = 0
    for folder in folders:
        try:
            with os.scandir(folder) as entries:
                names = [entry.name for entry in entries if _OWN_FILE.fullmatch(entry.name)]
        except FileNotFoundError:
            continue
        for name in names:
            file = os.path.join(folder, name)
            try:
                # Asked right before deleting (not entry.stat(): Windows' directory listing can
                # lag behind a recent os.utime).
                status = os.stat(file, follow_symlinks=False)
                if stat.S_ISREG(status.st_mode) and status.st_mtime < before:
                    os.unlink(file)
                    deleted += 1
            except OSError:
                continue  # vanished meanwhile, or in use (Windows)
    return deleted
