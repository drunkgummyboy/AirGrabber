"""ImageCache: memory LRU over disk over HTTP, exercised against httpx.MockTransport."""

from __future__ import annotations

import asyncio
import hashlib
import io
import os
import sys
import tempfile
import unittest
import warnings
from collections.abc import AsyncIterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from unittest import mock

import httpx
from PIL import Image

from app.health import Health
from app.services.images import LIBRARY_FOLDER, MAX_DOWNLOAD_BYTES, ImageCache

POSTER = "https://static.tvmaze.com/uploads/images/medium_portrait/1/1.jpg"
SIZE = (102, 150)


def encode(
    mode: str = "RGB", size: tuple[int, int] = (210, 295), fmt: str = "JPEG", **params: Any
) -> bytes:
    if mode == "P":
        rgb = Image.new("RGB", size, (200, 30, 30))
        image = rgb.convert("P", palette=Image.Palette.ADAPTIVE, colors=16)
    else:
        image = Image.new(mode, size)
    buffer = io.BytesIO()
    image.save(buffer, fmt, **params)
    return buffer.getvalue()


def url_for(n: int, suffix: str = ".jpg") -> str:
    return f"https://image.tmdb.org/t/p/w342/poster{n}{suffix}"


@dataclass(frozen=True)
class Tint:
    """A finish step: the crop's size, all in one colour."""

    color: tuple[int, int, int]

    def __call__(self, image: Image.Image) -> Image.Image:
        return Image.new("RGB", image.size, self.color)


@dataclass(frozen=True)
class Broken:
    def __call__(self, image: Image.Image) -> Image.Image:
        raise RuntimeError("bug in a finish step")


class FakeServer:
    """MockTransport handler serving fixed bodies (404 otherwise) and recording every request."""

    def __init__(self) -> None:
        self.routes: dict[str, tuple[int, bytes]] = {}
        self.requests: list[str] = []
        self.started = asyncio.Event()
        self.release = asyncio.Event()
        self.release.set()

    def serve(self, url: str, body: bytes, status: int = 200) -> None:
        self.routes[url] = (status, body)

    async def handle(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(str(request.url))
        self.started.set()
        await self.release.wait()
        status, body = self.routes.get(str(request.url), (404, b"not found"))
        return httpx.Response(status, content=body)


class CacheCase(unittest.IsolatedAsyncioTestCase):
    """A cache directory in a temporary folder and a FakeServer behind MockTransport."""

    async def asyncSetUp(self) -> None:
        temp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(temp.cleanup)
        self.directory = Path(temp.name) / "data" / "posters"
        self.server = FakeServer()
        self.http = httpx.AsyncClient(transport=httpx.MockTransport(self.server.handle))
        self.addAsyncCleanup(self.http.aclose)

    def make_cache(self, memory_items: int = 300) -> ImageCache:
        return ImageCache(self.http, self.directory, memory_items=memory_items)

    def cache_file(self, url: str, suffix: str = ".jpg") -> Path:
        return self.directory / (hashlib.sha1(url.encode()).hexdigest() + suffix)

    def stored_files(self) -> list[str]:
        return sorted(os.listdir(self.directory))


class ImageCacheTests(CacheCase):
    async def test_returns_exact_size_in_rgb(self) -> None:
        self.server.serve(POSTER, encode(size=(400, 120)))  # far wider than the target
        image = await self.make_cache().get(POSTER, SIZE)
        assert image is not None
        self.assertEqual(image.size, SIZE)
        self.assertEqual(image.mode, "RGB")
        self.assertEqual(self.stored_files(), [self.cache_file(POSTER).name])

    async def test_second_get_is_served_from_memory(self) -> None:
        self.server.serve(POSTER, encode())
        cache = self.make_cache()
        first = await cache.get(POSTER, SIZE)
        second = await cache.get(POSTER, SIZE)
        self.assertIsNotNone(first)
        self.assertIs(second, first)
        self.assertEqual(len(self.server.requests), 1)

    async def test_other_size_reuses_the_download(self) -> None:
        self.server.serve(POSTER, encode())
        cache = self.make_cache()
        large = await cache.get(POSTER, SIZE)
        small = await cache.get(POSTER, (51, 75))
        assert large is not None and small is not None
        self.assertEqual((large.size, small.size), (SIZE, (51, 75)))
        self.assertEqual(len(self.server.requests), 1)

    async def test_new_instance_is_served_from_disk(self) -> None:
        self.server.serve(POSTER, encode())
        self.assertIsNotNone(await self.make_cache().get(POSTER, SIZE))
        self.server.requests.clear()
        image = await self.make_cache().get(POSTER, SIZE)
        assert image is not None
        self.assertEqual(image.size, SIZE)
        self.assertEqual(self.server.requests, [])

    async def test_disk_hit_refreshes_mtime(self) -> None:
        self.server.serve(POSTER, encode())
        await self.make_cache().get(POSTER, SIZE)
        path = self.cache_file(POSTER)
        os.utime(path, (1_000_000, 1_000_000))
        await self.make_cache().get(POSTER, SIZE)
        self.assertGreater(path.stat().st_mtime, 1_000_000)

    async def test_concurrent_gets_share_one_download(self) -> None:
        self.server.serve(POSTER, encode())
        self.server.release.clear()
        cache = self.make_cache()
        sizes = [SIZE, SIZE, (51, 75), SIZE, (34, 50)]
        gathered = asyncio.gather(*(cache.get(POSTER, size) for size in sizes))
        await self.server.started.wait()
        await asyncio.sleep(0.1)  # time for any duplicate request to reach the server too
        self.server.release.set()
        images = await gathered
        self.assertEqual([image.size if image else None for image in images], sizes)
        self.assertIs(images[0], images[1])
        self.assertEqual(len(self.server.requests), 1)

    async def test_cancelled_waiter_does_not_break_the_other(self) -> None:
        self.server.serve(POSTER, encode())
        self.server.release.clear()
        cache = self.make_cache()
        cancelled = asyncio.create_task(cache.get(POSTER, SIZE))
        survivor = asyncio.create_task(cache.get(POSTER, (51, 75)))
        await self.server.started.wait()
        cancelled.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await cancelled
        self.server.release.set()
        image = await survivor
        assert image is not None
        self.assertEqual(image.size, (51, 75))
        self.assertEqual(len(self.server.requests), 1)
        self.assertTrue(self.cache_file(POSTER).exists())

    async def test_download_outlives_its_only_cancelled_waiter(self) -> None:
        self.server.serve(POSTER, encode())
        self.server.release.clear()
        cache = self.make_cache()
        waiter = asyncio.create_task(cache.get(POSTER, SIZE))
        await self.server.started.wait()
        waiter.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await waiter
        self.server.release.set()
        self.assertIsNotNone(await cache.get(POSTER, SIZE))
        self.assertEqual(len(self.server.requests), 1)

    async def test_http_error_returns_none(self) -> None:
        self.server.serve(POSTER, encode(), status=404)
        self.assertIsNone(await self.make_cache().get(POSTER, SIZE))
        self.assertEqual(self.stored_files(), [])

    async def test_transport_error_returns_none(self) -> None:
        def refuse(request: httpx.Request) -> httpx.Response:
            raise httpx.ConnectError("connection refused", request=request)

        async with httpx.AsyncClient(transport=httpx.MockTransport(refuse)) as http:
            self.assertIsNone(await ImageCache(http, self.directory).get(POSTER, SIZE))

    async def test_non_image_body_returns_none_and_stores_nothing(self) -> None:
        self.server.serve(POSTER, b"<html>definitely not a poster</html>")
        self.assertIsNone(await self.make_cache().get(POSTER, SIZE))
        self.assertEqual(self.stored_files(), [])

    async def test_oversized_body_is_rejected(self) -> None:
        too_big = b"\0" * (MAX_DOWNLOAD_BYTES + 1)

        async def chunks() -> AsyncIterator[bytes]:  # no Content-Length: caught while reading
            for start in range(0, len(too_big), 1024 * 1024):
                yield too_big[start : start + 1024 * 1024]

        def respond(request: httpx.Request) -> httpx.Response:
            if request.url.path.endswith("streamed.jpg"):
                return httpx.Response(200, content=chunks())
            return httpx.Response(200, content=too_big)

        async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as http:
            cache = ImageCache(http, self.directory)
            for name in ("declared.jpg", "streamed.jpg"):
                with self.subTest(name):
                    self.assertIsNone(await cache.get(f"https://example.test/{name}", SIZE))
        self.assertEqual(self.stored_files(), [])

    async def test_missing_url_returns_none_without_request(self) -> None:
        cache = self.make_cache()
        self.assertIsNone(await cache.get(None, SIZE))
        self.assertIsNone(await cache.get("", SIZE))
        self.assertEqual(self.server.requests, [])

    async def test_memory_is_lru_bounded(self) -> None:
        a, b, c = url_for(1), url_for(2), url_for(3)
        for url in (a, b, c):
            self.server.serve(url, encode())
        cache = self.make_cache(memory_items=2)
        first_a = await cache.get(a, SIZE)
        first_b = await cache.get(b, SIZE)
        self.assertIs(await cache.get(a, SIZE), first_a)  # hit: a becomes most recent
        await cache.get(c, SIZE)  # evicts b, the least recently used
        self.assertIs(await cache.get(a, SIZE), first_a)
        second_b = await cache.get(b, SIZE)
        self.assertIsNotNone(second_b)
        self.assertIsNot(second_b, first_b)
        self.assertEqual(len(self.server.requests), 3)  # b came back from disk

    async def test_finish_runs_on_the_crop(self) -> None:
        self.server.serve(POSTER, encode(size=(400, 120)))
        image = await self.make_cache().get(POSTER, SIZE, finish=Tint((10, 20, 30)))
        assert image is not None
        self.assertEqual(image.size, SIZE)
        self.assertEqual(image.getpixel((0, 0)), (10, 20, 30))

    async def test_finished_images_are_cached_per_finish(self) -> None:
        self.server.serve(POSTER, encode())
        cache = self.make_cache()
        tinted = await cache.get(POSTER, SIZE, finish=Tint((1, 2, 3)))
        # An equal finish step is the same cache entry; another one or none is not.
        self.assertIs(await cache.get(POSTER, SIZE, finish=Tint((1, 2, 3))), tinted)
        other = await cache.get(POSTER, SIZE, finish=Tint((4, 5, 6)))
        plain = await cache.get(POSTER, SIZE)
        assert other is not None and plain is not None
        self.assertEqual(other.getpixel((0, 0)), (4, 5, 6))
        self.assertEqual(plain.getpixel((0, 0)), (0, 0, 0))  # encode() is black
        self.assertEqual(len(self.server.requests), 1)

    async def test_failing_finish_returns_none(self) -> None:
        self.server.serve(POSTER, encode())
        self.assertIsNone(await self.make_cache().get(POSTER, SIZE, finish=Broken()))

    async def test_corrupt_disk_file_is_downloaded_again(self) -> None:
        body = encode()
        self.server.serve(POSTER, body)
        self.directory.mkdir(parents=True)
        path = self.cache_file(POSTER)
        path.write_bytes(b"\xff\xd8\xff garbage")
        image = await self.make_cache().get(POSTER, SIZE)
        assert image is not None
        self.assertEqual(image.size, SIZE)
        self.assertEqual(len(self.server.requests), 1)
        self.assertEqual(path.read_bytes(), body)

    async def test_other_source_modes_are_converted(self) -> None:
        sources = {
            "P": encode("P", fmt="PNG"),
            "L": encode("L"),
            "CMYK": encode("CMYK"),
        }
        cache = self.make_cache()
        for n, (mode, body) in enumerate(sources.items()):
            with self.subTest(mode):
                url = url_for(n, ".png")
                self.server.serve(url, body)
                image = await cache.get(url, SIZE)
                assert image is not None
                self.assertEqual((image.size, image.mode), (SIZE, "RGB"))

    async def test_transparency_is_kept_as_rgba(self) -> None:
        palette_alpha = encode("P", fmt="PNG", transparency=bytes(range(0, 256, 16)))
        rgba = encode("RGBA", fmt="PNG")
        cache = self.make_cache()
        for n, body in enumerate((palette_alpha, rgba)):
            url = url_for(n, ".png")
            self.server.serve(url, body)
            with warnings.catch_warnings():
                warnings.simplefilter("error")
                image = await cache.get(url, SIZE)
            assert image is not None
            self.assertEqual((image.size, image.mode), (SIZE, "RGBA"))

    async def test_file_suffix_follows_the_url(self) -> None:
        cases = {url_for(1, ".png"): ".png", url_for(2, ".WEBP"): ".webp", url_for(3, ""): ".jpg"}
        cache = self.make_cache()
        for url in cases:
            self.server.serve(url, encode())
            await cache.get(url, SIZE)
        expected = sorted(self.cache_file(url, suffix).name for url, suffix in cases.items())
        self.assertEqual(self.stored_files(), expected)


DAY = 24 * 60 * 60
NOW = 2_000_000_000.0  # the fake clock's start


def cache_name(n: int, suffix: str = ".jpg") -> str:
    return hashlib.sha1(str(n).encode()).hexdigest() + suffix


class Clock:
    def __init__(self) -> None:
        self.now = NOW

    def __call__(self) -> float:
        return self.now


def put(path: Path, days_unused: float) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"x")
    when = NOW - days_unused * DAY
    os.utime(path, (when, when))
    return path


def link_folder(link: Path, target: Path) -> None:
    if sys.platform == "win32":
        import _winapi

        _winapi.CreateJunction(str(target), str(link))
    else:
        os.symlink(target, link, target_is_directory=True)


class PruneTests(CacheCase):
    """Posters not used for six months go; everything else stays."""

    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        self.clock = Clock()
        self.cache = ImageCache(self.http, self.directory, clock=self.clock)

    async def test_only_posters_unused_for_six_months_go(self) -> None:
        recent = put(self.directory / cache_name(1), 1)
        almost = put(self.directory / cache_name(2, ".png"), 182)
        old = put(self.directory / cache_name(3), 184)
        ancient = put(self.directory / cache_name(4, ".webp"), 900)
        self.assertEqual(await self.cache.prune(), 2)
        self.assertEqual(
            [path.exists() for path in (recent, almost, old, ancient)], [True, True, False, False]
        )

    async def test_the_library_pages_posters_are_tidied_too(self) -> None:
        old = put(self.directory / LIBRARY_FOLDER / cache_name(1), 200)
        recent = put(self.directory / LIBRARY_FOLDER / cache_name(2), 3)
        self.assertEqual(await self.cache.prune(), 1)
        self.assertEqual((old.exists(), recent.exists()), (False, True))

    async def test_nothing_but_the_caches_own_files_goes(self) -> None:
        stay = [
            put(self.directory / "my-notes.txt", 900),
            put(self.directory / "holiday.jpg", 900),
            put(self.directory / "other" / cache_name(1), 900),  # not a folder of the cache's
            put(self.directory.parent / cache_name(2), 900),  # beside the poster folder
        ]
        self.assertEqual(await self.cache.prune(), 0)
        self.assertTrue(all(path.exists() for path in stay))

    async def test_a_linked_folder_is_not_followed(self) -> None:
        outside = put(self.directory.parent / "elsewhere" / cache_name(1), 900)
        link_folder(self.directory / LIBRARY_FOLDER, outside.parent)
        self.assertEqual(await self.cache.prune(), 0)
        self.assertTrue(outside.exists())

    async def test_a_file_being_written_stays_and_an_old_leftover_goes(self) -> None:
        stem = cache_name(1).removesuffix(".jpg")
        writing = put(self.directory / f".{stem}-abc123.tmp", 0)
        leftover = put(self.directory / f".{stem}-zzz999.tmp", 400)
        self.assertEqual(await self.cache.prune(), 1)
        self.assertEqual((writing.exists(), leftover.exists()), (True, False))

    async def test_a_file_that_cannot_go_does_not_stop_the_others(self) -> None:
        held = put(self.directory / cache_name(1), 200)
        other = put(self.directory / cache_name(2), 200)
        real = os.unlink

        def refuse_held(path: str) -> None:
            if os.path.basename(path) == held.name:
                raise PermissionError("in use")
            real(path)

        with mock.patch("app.services.images.os.unlink", refuse_held):
            self.assertEqual(await self.cache.prune(), 1)
        self.assertEqual((held.exists(), other.exists()), (True, False))

    async def test_a_missing_folder_is_nothing_to_do(self) -> None:
        self.directory.rmdir()
        self.assertEqual(await self.cache.prune(), 0)


class LastUsedTests(CacheCase):
    """The file's modified time says when a poster was last used, written at most once a day."""

    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        self.clock = Clock()
        self.server.serve(POSTER, encode())
        self.assertIsNotNone(await self.make_cache().get(POSTER, SIZE))
        self.path = self.cache_file(POSTER)

    def cache_at_now(self) -> ImageCache:
        return ImageCache(self.http, self.directory, clock=self.clock)

    def used(self, when: float) -> None:
        os.utime(self.path, (when, when))

    async def test_reading_marks_the_file_at_most_once_a_day(self) -> None:
        for read in ("get", "raw"):
            with self.subTest(read):
                self.used(NOW - DAY / 2)
                await self.read(read)
                self.assertAlmostEqual(self.path.stat().st_mtime, NOW - DAY / 2, delta=1)
                self.used(NOW - 2 * DAY)
                await self.read(read)
                self.assertAlmostEqual(self.path.stat().st_mtime, NOW, delta=1)

    async def read(self, how: str) -> None:
        cache = self.cache_at_now()
        if how == "get":
            self.assertIsNotNone(await cache.get(POSTER, SIZE))
        else:
            self.assertIsNotNone(await cache.raw(POSTER))

    async def test_use_from_memory_counts_too(self) -> None:
        # AirGrabber can stay open for months: a poster only ever read from memory must not look
        # unused.
        cache = self.cache_at_now()
        self.used(NOW)
        await cache.get(POSTER, SIZE)
        self.clock.now = NOW + 200 * DAY
        await cache.get(POSTER, SIZE)
        self.assertAlmostEqual(self.path.stat().st_mtime, NOW + 200 * DAY, delta=1)
        self.assertEqual(await cache.prune(), 0)
        self.used(NOW)  # already marked today: not written again
        await cache.get(POSTER, SIZE)
        self.assertAlmostEqual(self.path.stat().st_mtime, NOW, delta=1)

    async def test_a_removed_poster_downloads_again(self) -> None:
        self.used(NOW - 200 * DAY)
        cache = self.cache_at_now()
        self.assertEqual(await cache.prune(), 1)
        self.server.requests.clear()
        self.assertIsNotNone(await cache.get(POSTER, SIZE))
        self.assertEqual(len(self.server.requests), 1)
        self.assertTrue(self.path.exists())


class PruningLoopTests(CacheCase):
    async def test_it_tidies_at_the_start_and_then_every_day(self) -> None:
        clock = Clock()
        cache = ImageCache(self.http, self.directory, clock=clock)
        first = put(self.directory / cache_name(1), 200)
        second = put(self.directory / cache_name(2), 182.5)
        waits: list[float] = []

        class Enough(Exception):
            pass

        async def sleep(seconds: float) -> None:
            waits.append(seconds)
            if len(waits) == 1:
                self.assertEqual((first.exists(), second.exists()), (False, True))
                clock.now += seconds
                return
            raise Enough

        with self.assertLogs("app.services.images", "INFO") as logs:
            with self.assertRaises(Enough):
                await cache.run_pruning(sleep=sleep)
        self.assertFalse(second.exists())
        self.assertEqual(waits, [DAY, DAY])
        self.assertEqual(len(logs.output), 2)
        for line in logs.output:  # counts only
            self.assertNotIn(first.stem, line)
            self.assertNotIn(second.stem, line)
            self.assertNotIn(str(self.directory), line)

    async def test_a_failed_round_does_not_end_the_loop(self) -> None:
        cache = self.make_cache()
        rounds: list[float] = []

        class Enough(Exception):
            pass

        async def sleep(seconds: float) -> None:
            rounds.append(seconds)
            if len(rounds) == 2:
                raise Enough

        def broken(*_args: object) -> int:
            raise PermissionError(13, "denied", str(self.directory))

        record = Health()
        with mock.patch("app.services.images._prune", broken), mock.patch(
            "app.services.images.RECORD", record
        ):
            with self.assertLogs("app.services.images", "WARNING") as logs:
                with self.assertRaises(Enough):
                    await cache.run_pruning(sleep=sleep)
        self.assertEqual(len(rounds), 2)
        # Each round is in the health record, like every other background loop's.
        loop = record.as_dict()["loops"]["poster-prune"]
        self.assertEqual((loop["runs"], loop["failed"]), (2, 2))
        self.assertNotIn(str(self.directory), "\n".join(logs.output))


class RawTests(CacheCase):
    """ImageCache.raw: the original bytes, through the same disk cache as `get`."""

    async def test_raw_gives_the_original_bytes_and_stores_them(self) -> None:
        body = encode(size=(400, 600))
        self.server.serve(POSTER, body)
        self.assertEqual(await self.make_cache().raw(POSTER), body)
        self.assertEqual(self.cache_file(POSTER).read_bytes(), body)

    async def test_raw_is_served_from_disk_and_refreshes_mtime(self) -> None:
        body = encode()
        self.server.serve(POSTER, body)
        await self.make_cache().raw(POSTER)
        os.utime(self.cache_file(POSTER), (1_000_000, 1_000_000))
        self.server.requests.clear()
        self.assertEqual(await self.make_cache().raw(POSTER), body)
        self.assertEqual(self.server.requests, [])
        self.assertGreater(self.cache_file(POSTER).stat().st_mtime, 1_000_000)

    async def test_raw_and_get_share_the_disk_cache(self) -> None:
        body = encode()
        self.server.serve(POSTER, body)
        cache = self.make_cache()
        self.assertIsNotNone(await cache.get(POSTER, SIZE))
        self.assertEqual(await cache.raw(POSTER), body)
        self.assertEqual(len(self.server.requests), 1)
        other = url_for(7)
        self.server.serve(other, body)
        self.assertEqual(await cache.raw(other), body)
        self.assertIsNotNone(await self.make_cache().get(other, SIZE))
        self.assertEqual(len(self.server.requests), 2)

    async def test_concurrent_raws_share_one_download(self) -> None:
        body = encode()
        self.server.serve(POSTER, body)
        self.server.release.clear()
        cache = self.make_cache()
        gathered = asyncio.gather(*(cache.raw(POSTER) for _ in range(4)))
        await self.server.started.wait()
        await asyncio.sleep(0.1)  # time for any duplicate request to reach the server too
        self.server.release.set()
        self.assertEqual(await gathered, [body] * 4)
        self.assertEqual(len(self.server.requests), 1)

    async def test_raw_outlives_a_cancelled_waiter(self) -> None:
        body = encode()
        self.server.serve(POSTER, body)
        self.server.release.clear()
        cache = self.make_cache()
        cancelled = asyncio.create_task(cache.raw(POSTER))
        survivor = asyncio.create_task(cache.raw(POSTER))
        await self.server.started.wait()
        cancelled.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await cancelled
        self.server.release.set()
        self.assertEqual(await survivor, body)
        self.assertEqual(len(self.server.requests), 1)

    async def test_raw_gives_none_and_never_raises(self) -> None:
        cache = self.make_cache()
        self.server.serve(url_for(1), encode(), status=404)
        self.server.serve(url_for(2), b"<html>definitely not a poster</html>")
        for url in (None, "", url_for(1), url_for(2)):
            with self.subTest(url):
                self.assertIsNone(await cache.raw(url))
        self.assertEqual(self.stored_files(), [])

        def refuse(request: httpx.Request) -> httpx.Response:
            raise httpx.ConnectError("connection refused", request=request)

        async with httpx.AsyncClient(transport=httpx.MockTransport(refuse)) as http:
            self.assertIsNone(await ImageCache(http, self.directory).raw(POSTER))

    async def test_raw_rejects_oversized_bodies(self) -> None:
        too_big = b"\0" * (MAX_DOWNLOAD_BYTES + 1)
        self.server.serve(POSTER, too_big)
        self.assertIsNone(await self.make_cache().raw(POSTER))
        self.assertEqual(self.stored_files(), [])

    async def test_raw_downloads_a_corrupt_disk_file_again(self) -> None:
        body = encode()
        self.server.serve(POSTER, body)
        self.directory.mkdir(parents=True)
        path = self.cache_file(POSTER)
        path.write_bytes(b"\xff\xd8\xff garbage")
        self.assertEqual(await self.make_cache().raw(POSTER), body)
        self.assertEqual(len(self.server.requests), 1)
        self.assertEqual(path.read_bytes(), body)


if __name__ == "__main__":
    unittest.main()
