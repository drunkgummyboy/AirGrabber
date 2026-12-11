"""The video tools come with AirGrabber (app/services/media_tools.py): fetched and checked against
their published sums, once in the background when they're missing (tried again after a while), and
by `main.py --fetch-tools`. httpx.MockTransport only: never a real download."""

from __future__ import annotations

import asyncio
import hashlib
import io
import logging
import tempfile
import unittest
import zipfile
from pathlib import Path
from typing import Any
from unittest import mock

import httpx

from app.config import AppPaths
from app.i18n import t
from app.services import media_tools
from app.services.media_tools import (
    BLOCKED_TEXT,
    FFMPEG_BUILD,
    FFMPEG_SHA256,
    FFMPEG_URL,
    TOOLS_COMING_TEXT,
    TOOLS_NOT_YET_TEXT,
    YTDLP_SUMS_URL,
    YTDLP_URL,
    MediaTools,
    ToolInstallError,
    blocked,
    clear_block,
    fetch_once,
    ffmpeg_bin,
    note_exit,
    note_start_error,
    tools_folder,
    when_blocked,
    ytdlp_asset,
)

WEB = "https://tools.example"
EXE = b"MZ fake yt-dlp"


def _zip(members: dict[str, bytes]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        for name, data in members.items():
            z.writestr(name, data)
    return buf.getvalue()


def _sums(name: str, data: bytes) -> bytes:
    return f"{hashlib.sha256(data).hexdigest()}  {name}\n".encode()


ZIPPED = _zip(
    {
        "ff/bin/ffmpeg.exe": b"ff",
        "ff/bin/ffprobe.exe": b"fp",
        "ff/bin/ffplay.exe": b"play",  # nothing here uses it: left out
        "ff/doc/x.txt": b"d",
    }
)
BUILD = "test-1.0"
# ffmpeg is one pinned build: its address, its SHA-256 and its name, written in the code.
URLS: dict[str, Any] = {
    "ytdlp_url": f"{WEB}/y/yt-dlp.exe",
    "ytdlp_sums_url": f"{WEB}/y/SHA2-256SUMS",
    "ffmpeg_url": f"{WEB}/f/ff.zip",
    "ffmpeg_sha256": hashlib.sha256(ZIPPED).hexdigest(),
    "ffmpeg_build": BUILD,
}


class Refused(OSError):
    """What Windows' Smart App Control makes of a program's start (ERROR_SYSTEM_INTEGRITY_POLICY_
    VIOLATION), whatever system the tests run on."""

    winerror = 4551


class FakeWeb:
    def __init__(self) -> None:
        self.routes: dict[str, tuple[int, bytes]] = {}
        self.paths: list[str] = []
        self.add_good()

    def add_good(self) -> None:
        self.routes.update(
            {
                "/y/yt-dlp.exe": (200, EXE),
                "/y/SHA2-256SUMS": (200, _sums("yt-dlp.exe", EXE)),
                "/f/ff.zip": (200, ZIPPED),
            }
        )

    def handle(self, request: httpx.Request) -> httpx.Response:
        self.paths.append(request.url.path)
        status, body = self.routes.get(request.url.path, (404, b""))
        return httpx.Response(status, content=body)


def windows_layout(test: unittest.TestCase) -> None:
    """The Windows build's tools for this test, whatever system runs it: media_tools picks its
    programs' names (".exe") and whether ffmpeg is fetched at import, from `sys.platform`. On the
    CI's Linux leg these tests otherwise wait for files that never come (`run` tried again for
    ever, 2026-12-01)."""
    for name, value in (
        ("WINDOWS", True),
        ("_SUFFIX", ".exe"),
        ("FFMPEG", "ffmpeg.exe"),
        ("FFPROBE", "ffprobe.exe"),
        ("YTDLP", "yt-dlp.exe"),
    ):
        patcher = mock.patch.object(media_tools, name, value)
        patcher.start()
        test.addCleanup(patcher.stop)


class MediaToolsTests(unittest.IsolatedAsyncioTestCase):
    """Windows' tools: yt-dlp.exe and the pinned ffmpeg build (`windows_layout`)."""

    async def asyncSetUp(self) -> None:
        windows_layout(self)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tools = Path(tmp.name) / "forge" / "tools"
        self.web = FakeWeb()
        self.http = httpx.AsyncClient(transport=httpx.MockTransport(self.web.handle))
        self.addAsyncCleanup(self.http.aclose)
        self.slept: list[float] = []

    def media(self, **extra: Any) -> MediaTools:
        async def sleep(seconds: float) -> None:
            self.slept.append(seconds)
            self.web.add_good()  # GitHub back again

        return MediaTools(self.tools, self.http, **URLS, sleep=sleep, **extra)

    async def test_fetched_checked_and_kept(self) -> None:
        media = self.media()
        self.assertFalse(media.present())
        self.assertTrue(await media.ensure())
        self.assertEqual((self.tools / "yt-dlp.exe").read_bytes(), EXE)
        bin_dir = self.tools / "ffmpeg" / "bin"
        self.assertEqual(sorted(p.name for p in bin_dir.iterdir()), ["ffmpeg.exe", "ffprobe.exe"])
        self.assertFalse((self.tools / "ffmpeg" / "doc").exists())  # only bin/
        self.assertEqual((self.tools / "ffmpeg" / "build.txt").read_text().strip(), BUILD)
        self.assertEqual(sorted(p.name for p in self.tools.iterdir()), ["ffmpeg", "yt-dlp.exe"])
        self.assertTrue(media.present())
        self.assertTrue(media.complete())
        asked = len(self.web.paths)
        self.assertFalse(await media.ensure())  # there: nothing happens
        self.assertEqual(len(self.web.paths), asked)

    async def test_a_bad_checksum_keeps_nothing_and_logs_no_address(self) -> None:
        self.web.routes["/f/ff.zip"] = (200, b"tampered")
        with self.assertLogs("app.services.media_tools", logging.INFO) as logs:
            with self.assertRaises(ToolInstallError):
                await self.media().ensure()
        self.assertEqual(list(self.tools.iterdir()), [])
        joined = "\n".join(logs.output)
        self.assertNotIn(WEB, joined)
        self.assertNotIn(str(self.tools), joined)

    async def test_a_fetch_is_told_as_it_moves_and_why_it_failed(self) -> None:
        media, other = self.media(), self.media()  # one folder: one fetch, whoever asks
        told: list[tuple[float | None, bool]] = []
        stop = other.when_changed(lambda: told.append((other.fraction, other.busy)))
        self.addCleanup(stop)
        self.web.routes["/y/SHA2-256SUMS"] = (500, b"")
        with self.assertLogs("app.services.media_tools", logging.INFO), self.assertRaises(ToolInstallError):
            await media.ensure()
        await asyncio.sleep(0)
        self.assertEqual(told, [(None, True), (None, False)])
        self.assertIn("500", other.problem or "")
        self.web.add_good()
        told.clear()
        await media.ensure()
        await asyncio.sleep(0)
        self.assertTrue(any(fraction is not None for fraction, _busy in told))
        self.assertEqual(told[-1], (None, False))
        self.assertIsNone(other.problem)

    async def test_the_background_fetch_tries_again_after_a_while(self) -> None:
        self.web.routes["/y/SHA2-256SUMS"] = (500, b"")
        media = self.media(retry_after_s=1800)
        told: list[str] = []

        async def arrived() -> None:
            told.append("there")

        media.when_fetched(arrived)
        self.assertEqual(media.missing_text(), t(TOOLS_COMING_TEXT))
        seen: list[str] = []
        real = media.ensure

        async def ensure(*args: Any) -> bool:
            seen.append(media.missing_text())  # before each try
            return await real(*args)

        media.ensure = ensure  # type: ignore[method-assign, assignment]
        with self.assertLogs("app.services.media_tools", logging.INFO) as logs:
            await media.run()
        self.assertEqual(self.slept, [1800])  # one failure, then a while, then again
        self.assertTrue(media.present())
        self.assertEqual(told, ["there"])
        # On their way at first; after a failure: couldn't yet, tried again by itself.
        self.assertEqual(seen, [t(TOOLS_COMING_TEXT), t(TOOLS_NOT_YET_TEXT)])
        self.assertNotIn(WEB, "\n".join(logs.output))

    async def test_nothing_happens_when_they_are_there(self) -> None:
        await self.media().ensure()
        asked = len(self.web.paths)
        told: list[str] = []

        async def arrived() -> None:
            told.append("there")

        media = self.media()
        media.when_fetched(arrived)
        await media.run()
        self.assertEqual((len(self.web.paths), told, self.slept), (asked, [], []))

    async def test_one_fetch_at_a_time_per_folder(self) -> None:
        # The trailers' fetch and the background one (two MediaTools) share the folder's lock.
        first, second = self.media(), self.media()
        started = asyncio.Event()
        real = first._install

        async def slow(on_progress: Any) -> None:
            started.set()
            await asyncio.sleep(0.05)
            await real(on_progress)

        first._install = slow  # type: ignore[method-assign]
        task = asyncio.create_task(first.ensure())
        await started.wait()
        self.assertTrue(second.busy)
        self.assertEqual(second.missing_text(), t(TOOLS_COMING_TEXT))
        self.assertEqual(await asyncio.gather(task, second.ensure()), [True, False])
        self.assertEqual(self.web.paths.count("/y/yt-dlp.exe"), 1)
        self.assertFalse(second.busy)

    async def test_a_listener_failing_never_stops_the_run(self) -> None:
        media = self.media()

        async def broken() -> None:
            raise RuntimeError(r"C:\Users\Alex")

        media.when_fetched(broken)
        with self.assertLogs("app.services.media_tools", logging.WARNING) as logs:
            await media.run()
        self.assertNotIn("Alex", "\n".join(logs.output))

    def test_only_the_published_https_sources(self) -> None:
        for url in (YTDLP_URL, YTDLP_SUMS_URL):
            self.assertTrue(url.startswith("https://github.com/yt-dlp/"))
        # ffmpeg: one numbered release build (a file that never changes), never a nightly.
        self.assertTrue(
            FFMPEG_URL.startswith("https://github.com/GyanD/codexffmpeg/releases/download/")
        )
        self.assertNotIn("latest", FFMPEG_URL)
        self.assertNotIn("master", FFMPEG_URL)
        self.assertIn(FFMPEG_BUILD.split("-")[0], FFMPEG_URL)
        self.assertRegex(FFMPEG_SHA256, "^[0-9a-f]{64}$")

    def old_build(self) -> None:
        """What 3.30 fetched: the nightly's DLLs beside the programs, and no build named."""
        bin_dir = self.tools / "ffmpeg" / "bin"
        bin_dir.mkdir(parents=True)
        for name in ("ffmpeg.exe", "ffprobe.exe", "avcodec-62.dll"):
            (bin_dir / name).write_bytes(b"nightly")
        (self.tools / "yt-dlp.exe").write_bytes(b"MZ old yt-dlp")

    async def test_another_build_is_replaced_and_ytdlp_kept(self) -> None:
        self.old_build()
        media = self.media()
        self.assertTrue(media.present())  # usable until the new one is there
        self.assertFalse(media.complete())
        with self.assertLogs("app.services.media_tools", logging.INFO) as logs:
            await media.run()
        bin_dir = self.tools / "ffmpeg" / "bin"
        self.assertEqual(sorted(p.name for p in bin_dir.iterdir()), ["ffmpeg.exe", "ffprobe.exe"])
        self.assertEqual((bin_dir / "ffmpeg.exe").read_bytes(), b"ff")
        self.assertEqual((self.tools / "yt-dlp.exe").read_bytes(), b"MZ old yt-dlp")
        self.assertNotIn("/y/yt-dlp.exe", self.web.paths)
        self.assertEqual(sorted(p.name for p in self.tools.iterdir()), ["ffmpeg", "yt-dlp.exe"])
        self.assertTrue(media.complete())
        self.assertNotIn(str(self.tools), "\n".join(logs.output))
        asked = len(self.web.paths)
        await self.media().run()  # this build there: nothing asked
        self.assertEqual(len(self.web.paths), asked)

    async def test_the_old_build_stays_when_the_new_one_fails(self) -> None:
        self.old_build()
        self.web.routes["/f/ff.zip"] = (200, b"tampered")
        media = self.media()
        with self.assertLogs("app.services.media_tools", logging.INFO):
            with self.assertRaises(ToolInstallError):
                await media.ensure()
        bin_dir = self.tools / "ffmpeg" / "bin"
        self.assertEqual((bin_dir / "ffmpeg.exe").read_bytes(), b"nightly")
        self.assertTrue(media.present())
        self.assertFalse(media.complete())
        self.assertEqual(sorted(p.name for p in self.tools.iterdir()), ["ffmpeg", "yt-dlp.exe"])

    async def test_an_old_build_in_use_stays_until_later(self) -> None:
        self.old_build()
        media = self.media()

        def in_use(_new: Path, _folder: Path) -> None:
            raise PermissionError(13, "in use", str(self.tools))

        with mock.patch.object(media_tools, "_put_in_place", in_use):
            with self.assertLogs("app.services.media_tools", logging.INFO) as logs:
                with self.assertRaises(ToolInstallError):
                    await media.ensure()
        self.assertEqual((self.tools / "ffmpeg" / "bin" / "ffmpeg.exe").read_bytes(), b"nightly")
        self.assertFalse((self.tools / "ffmpeg.new").exists())
        self.assertNotIn(str(self.tools), "\n".join(logs.output))
        self.assertTrue(await media.ensure())  # free again: replaced
        self.assertTrue(media.complete())


class BlockedTests(unittest.TestCase):
    """Windows' Smart App Control refusing the tools: noticed once, not tried again this run."""

    def setUp(self) -> None:
        windows_layout(self)
        clear_block()
        self.addCleanup(clear_block)
        self.told: list[str] = []
        self.addCleanup(when_blocked(lambda: self.told.append("blocked")))

    def test_a_refused_start_blocks_them_once(self) -> None:
        self.assertFalse(note_start_error(FileNotFoundError(2, "gone", r"C:\Users\Alex\ffmpeg.exe")))
        self.assertFalse(blocked())
        with self.assertLogs("app.services.media_tools", logging.WARNING) as logs:
            self.assertTrue(note_start_error(Refused(r"C:\Users\Alex\ffprobe.exe")))
        self.assertTrue(blocked())
        self.assertTrue(note_start_error(Refused("again")))
        self.assertEqual(self.told, ["blocked"])  # said once
        self.assertEqual(len(logs.output), 1)
        self.assertIn("4551", logs.output[0])
        self.assertNotIn("Alex", logs.output[0])

    def test_a_refused_dll_is_its_exit_status(self) -> None:
        for code in (0, 1, -1, None, 0xC0000005):  # ordinary failures and crashes
            self.assertFalse(note_exit(code))
        self.assertFalse(blocked())
        with self.assertLogs("app.services.media_tools", logging.WARNING):
            self.assertTrue(note_exit(0xC0000428))  # STATUS_INVALID_IMAGE_HASH
        self.assertTrue(blocked())
        clear_block()
        with self.assertLogs("app.services.media_tools", logging.WARNING):
            self.assertTrue(note_exit(0xC0E90002 - 2**32))  # the same status, signed
        self.assertEqual(self.told, ["blocked", "blocked"])

    def test_listeners_and_what_the_features_say(self) -> None:
        media = MediaTools(Path("unused"), mock.Mock())
        self.assertEqual(media.missing_text(), t(TOOLS_COMING_TEXT))
        with self.assertLogs("app.services.media_tools", logging.WARNING):
            note_start_error(Refused("x"))
        self.assertEqual(media.missing_text(), t(BLOCKED_TEXT))
        late: list[str] = []
        stop = media.when_blocked(lambda: late.append("now"))
        self.assertEqual(late, ["now"])  # already blocked: at once
        stop()

        def broken() -> None:
            raise RuntimeError(r"C:\Users\Alex")

        clear_block()
        self.addCleanup(when_blocked(broken))
        with self.assertLogs("app.services.media_tools", logging.WARNING) as logs:
            note_start_error(Refused("x"))
        self.assertEqual(late, ["now"])  # stopped
        self.assertNotIn("Alex", "\n".join(logs.output))

    def test_a_new_build_tries_again(self) -> None:
        async def run() -> None:
            tmp = tempfile.TemporaryDirectory()
            self.addCleanup(tmp.cleanup)
            tools = Path(tmp.name) / "tools"
            web = FakeWeb()
            http = httpx.AsyncClient(transport=httpx.MockTransport(web.handle))
            try:
                with self.assertLogs("app.services.media_tools", logging.INFO):
                    note_start_error(Refused("x"))
                    self.assertTrue(blocked())
                    await MediaTools(tools, http, **URLS).ensure()
            finally:
                await http.aclose()

        asyncio.run(run())
        self.assertFalse(blocked())


class AwayFromWindowsTests(unittest.IsolatedAsyncioTestCase):
    """The Docker image: ffmpeg is the system's, only yt-dlp (its Linux build) is fetched."""

    async def asyncSetUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.tools = self.root / "forge" / "tools"
        self.system_bin = self.root / "usr-bin"
        self.web = FakeWeb()
        self.http = httpx.AsyncClient(transport=httpx.MockTransport(self.web.handle))
        self.addAsyncCleanup(self.http.aclose)
        for patcher in (mock.patch.object(media_tools, "WINDOWS", False),):
            patcher.start()
            self.addCleanup(patcher.stop)

    def system_ffmpeg(self) -> None:
        self.system_bin.mkdir()
        for name in (media_tools.FFMPEG, media_tools.FFPROBE):
            (self.system_bin / name).write_bytes(b"system")

    def which(self, name: str) -> str | None:
        found = self.system_bin / name
        return str(found) if found.exists() else None

    def test_the_release_file_for_each_system(self) -> None:
        self.assertEqual(ytdlp_asset(windows=True, machine="AMD64"), "yt-dlp.exe")
        self.assertEqual(ytdlp_asset(windows=False, machine="x86_64"), "yt-dlp_linux")
        self.assertEqual(ytdlp_asset(windows=False, machine="aarch64"), "yt-dlp_linux_aarch64")
        self.assertEqual(ytdlp_asset(windows=False, machine="arm64"), "yt-dlp_linux_aarch64")

    def test_ffmpeg_is_the_systems(self) -> None:
        self.system_ffmpeg()
        with mock.patch("shutil.which", self.which):
            self.assertEqual(ffmpeg_bin(self.tools), self.system_bin)
        with mock.patch("shutil.which", lambda _name: None):
            self.assertEqual(ffmpeg_bin(self.tools), media_tools.SYSTEM_BIN)

    async def test_only_ytdlp_is_fetched_and_made_runnable(self) -> None:
        self.system_ffmpeg()
        with mock.patch("shutil.which", self.which):
            media = MediaTools(self.tools, self.http, **URLS)
            self.assertFalse(media.present())  # no yt-dlp yet
            self.assertTrue(await media.ensure())
            self.assertTrue(media.present())
        self.assertNotIn("/f/ff.zip", self.web.paths)  # ffmpeg never fetched
        self.assertEqual(media.ytdlp.read_bytes(), EXE)
        self.assertFalse((self.tools / "ffmpeg").exists())

    async def test_without_a_system_ffmpeg_it_says_so_and_keeps_nothing(self) -> None:
        with mock.patch("shutil.which", self.which):
            media = MediaTools(self.tools, self.http, **URLS)
            with self.assertRaises(ToolInstallError):
                await media.ensure()
        self.assertFalse(media.ytdlp.exists())


class WiringTests(unittest.IsolatedAsyncioTestCase):
    async def test_tools_that_came_later_make_the_waiting_copies(self) -> None:
        from app.services import _tools_arrived

        class Copies:
            def __init__(self, possible: bool) -> None:
                self.possible = possible

            async def tools_arrived(self) -> bool:
                return self.possible

        class Sends:
            resumed = 0

            def resume_copies(self) -> None:
                self.resumed += 1

        sends = Sends()
        await _tools_arrived(Copies(False), sends)  # type: ignore[arg-type]
        self.assertEqual(sends.resumed, 0)
        await _tools_arrived(Copies(True), sends)  # type: ignore[arg-type]
        self.assertEqual(sends.resumed, 1)

    def test_the_main_window_starts_the_background_fetch(self) -> None:
        import inspect

        from app.services import Services
        from app.ui.main_window import MainWindow

        from app.services.background import TASK_NAMES, background_work

        self.assertIn("media_tools", Services.__slots__)
        # Spawned with the start's other background work, once the loop runs: the work every
        # start runs, the window's and the server's (app/services/background.py).
        self.assertIn("start_background(", inspect.getsource(MainWindow._start))
        self.assertIn("media-tools", TASK_NAMES)
        self.assertIn("services.media_tools.run()", inspect.getsource(background_work))


class FetchOnceTests(unittest.IsolatedAsyncioTestCase):
    """`main.py --fetch-tools`: 0 when they're there now, 1 when not; never raises."""

    async def test_exit_codes(self) -> None:
        windows_layout(self)  # Windows' file names below
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        paths = AppPaths(Path(tmp.name))
        web = FakeWeb()
        web.routes = {}  # GitHub can't be reached
        http = httpx.AsyncClient(transport=httpx.MockTransport(web.handle))
        self.addAsyncCleanup(http.aclose)
        self.assertEqual(await fetch_once(paths, http=http), 1)

        def refuse(request: httpx.Request) -> httpx.Response:
            raise httpx.ConnectError(f"cannot reach {request.url}", request=request)

        offline = httpx.AsyncClient(transport=httpx.MockTransport(refuse))
        self.addAsyncCleanup(offline.aclose)
        self.assertEqual(await fetch_once(paths, http=offline), 1)
        tools = tools_folder(paths)
        self.assertEqual(tools, Path(tmp.name) / "forge" / "tools")
        (tools / "ffmpeg" / "bin").mkdir(parents=True)
        for name in ("yt-dlp.exe", "ffmpeg/bin/ffmpeg.exe", "ffmpeg/bin/ffprobe.exe"):
            (tools / name).write_bytes(b"")
        # Another build (3.30's nightly): this release's is fetched, here it can't be.
        self.assertEqual(await fetch_once(paths, http=offline), 1)
        (tools / "ffmpeg" / "build.txt").write_text(FFMPEG_BUILD + "\n", encoding="utf-8")
        self.assertEqual(await fetch_once(paths, http=offline), 0)  # there: nothing asked


if __name__ == "__main__":
    unittest.main()
