"""The desktop app comes with AirGrabber (app/services/desktop_app.py, stage 5): which version, fetched with its
size and checksum checked, put in place only while it is closed, its Restart, two failed starts sending it back,
hello's `desktop_update` and the registry's two values. GitHub is a MockTransport; nothing is started."""

from __future__ import annotations

import hashlib
import io
import json
import tempfile
import unittest
import zipfile
from pathlib import Path
from typing import Any
from unittest import mock

import httpx

from app import desktop_install as files
from app.services import desktop_app
from app.services.desktop_app import (
    DesktopAppService,
    DesktopFetchError,
    DesktopRelease,
    installed_release,
    parse_release,
    release_in_archive,
)
from tests.test_desktop_install import put_app

START = {"program": r"C:\Python313\pythonw.exe", "arguments": [r"C:\AG\main.py", "--server"], "folder": r"C:\AG"}


def app_zip(version: str, *, top: str | None = "AirGrabber", extra: dict[str, bytes] | None = None) -> bytes:
    buffer = io.BytesIO()
    prefix = f"{top}/" if top else ""
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr(f"{prefix}{files.EXE_NAME}", b"MZ" + version.encode())
        archive.writestr(f"{prefix}runtime/bin/java.dll", b"dll")
        for name, data in (extra or {}).items():
            archive.writestr(name, data)
    return buffer.getvalue()


def release_for(data: bytes, version: str = "0.22.0", **changes: Any) -> DesktopRelease:
    fields: dict[str, Any] = {
        "version": version,
        "file": f"AirGrabber-desktop-{version}.zip",
        "size": len(data),
        "sha256": hashlib.sha256(data).hexdigest(),
    } | changes
    return DesktopRelease(**fields)


def release_json(release: DesktopRelease) -> str:
    return json.dumps({"version": release.version, "file": release.file, "size": release.size,
                       "sha256": release.sha256})


def write_release(install: Path, release: DesktopRelease) -> None:
    target = install / "app" / "desktop_release.json"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(release_json(release), encoding="utf-8")


class ParseTests(unittest.TestCase):
    def test_a_good_one(self) -> None:
        sha = "ab" * 32
        self.assertEqual(
            parse_release(json.dumps({"version": "0.22.0", "file": "a.zip", "size": 9, "sha256": sha.upper()})),
            DesktopRelease("0.22.0", "a.zip", 9, sha),
        )

    def test_anything_else_is_none(self) -> None:
        good = {"version": "0.22.0", "file": "a.zip", "size": 9, "sha256": "ab" * 32}
        for change in ({"version": "x"}, {"file": "../a.zip"}, {"file": "a.exe"}, {"file": "a/b.zip"},
                       {"size": 0}, {"size": True}, {"size": 10**10}, {"sha256": "zz"}):
            with self.subTest(change=change):
                self.assertIsNone(parse_release(json.dumps(good | change)))
        self.assertIsNone(parse_release("not json"))
        self.assertIsNone(parse_release("[]"))

    def test_in_an_updates_archive(self) -> None:
        buffer = io.BytesIO()
        named = {"version": "0.22.0", "file": "a.zip", "size": 9, "sha256": "ab" * 32}
        with zipfile.ZipFile(buffer, "w") as archive:
            archive.writestr("AirGrabber-main/main.py", "")
            archive.writestr("AirGrabber-main/app/desktop_release.json", json.dumps(named))
        self.assertEqual(release_in_archive(buffer.getvalue()), parse_release(json.dumps(named)))
        self.assertIsNone(release_in_archive(b"not a zip"))


class DesktopCase(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        folder = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(folder.cleanup)
        self.dir = Path(folder.name) / "AirGrabber"
        self.dir.mkdir()
        (self.dir / "main.py").write_text("", encoding="utf-8")
        self.data = Path(folder.name) / "data"
        self.data.mkdir()
        self.served: dict[str, bytes] = {}
        self.asked: list[str] = []
        self.http = httpx.AsyncClient(transport=httpx.MockTransport(self.serve))
        self.addAsyncCleanup(self.http.aclose)
        self.running = False
        self.started: list[tuple[list[str], Path]] = []
        self.registry: dict[str, str] = {}
        self.service = self.make()

    def make(self, **options: Any) -> DesktopAppService:
        settings: dict[str, Any] = {
            "server_start": lambda: START,
            "running": lambda _dir: self.running,
            "start": lambda command, folder: self.started.append((command, folder)),
            "write_registry": self.registry.__setitem__,
            "read_registry": self.registry.get,
            "enabled": True,
        } | options
        return DesktopAppService(self.http, self.dir, self.data, **settings)

    def serve(self, request: httpx.Request) -> httpx.Response:
        self.asked.append(str(request.url))
        name = request.url.path.rsplit("/", 1)[-1]
        if name in self.served:
            return httpx.Response(200, content=self.served[name])
        return httpx.Response(404)

    def offer(self, version: str = "0.22.0", **kwargs: Any) -> DesktopRelease:
        data = app_zip(version, **kwargs)
        release = release_for(data, version)
        self.served[release.file] = data
        return release


class FetchTests(DesktopCase):
    async def test_fetched_checked_and_waiting(self) -> None:
        release = self.offer()
        with self.assertLogs(desktop_app.log, "INFO"):
            await self.service.ensure(release)
        self.assertEqual(self.asked, [desktop_app.RELEASE_URL + release.file])
        self.assertEqual(files.staged_version(self.dir), "0.22.0")
        new = self.dir / files.STAGING_DIR / files.NEW_DIR
        self.assertTrue((new / "runtime" / "bin" / "java.dll").is_file())  # its top folder dropped
        self.assertFalse((self.dir / files.STAGING_DIR / "download.part").exists())

    async def test_without_a_top_folder(self) -> None:
        release = self.offer(top=None)
        with self.assertLogs(desktop_app.log, "INFO"):
            await self.service.ensure(release)
        self.assertEqual(files.staged_version(self.dir), "0.22.0")

    async def test_not_again_when_it_is_here(self) -> None:
        put_app(self.dir / files.DESKTOP_DIR, "0.22.0")
        await self.service.ensure(self.offer())
        self.assertEqual(self.asked, [])

    async def test_a_wrong_checksum_size_or_answer_leaves_nothing(self) -> None:
        good = self.offer()
        cases = {
            "checksum": DesktopRelease(good.version, good.file, good.size, "00" * 32),
            "shorter": DesktopRelease(good.version, good.file, good.size + 5, good.sha256),
            "longer": DesktopRelease(good.version, good.file, good.size - 5, good.sha256),
            "missing": DesktopRelease(good.version, "gone.zip", good.size, good.sha256),
        }
        for name, release in cases.items():
            with self.subTest(name), self.assertLogs(desktop_app.log, "INFO") as logs:
                with self.assertRaises(DesktopFetchError):
                    await self.service.ensure(release)
                desktop_app.log.info("-")
                self.assertFalse((self.dir / files.STAGING_DIR).exists())
                self.assertNotIn("github", " ".join(logs.output).lower())  # never the address

    async def test_unsafe_paths_are_refused(self) -> None:
        release = self.offer(top=None, extra={"../evil.dll": b"x"})
        with self.assertRaises(DesktopFetchError):
            await self.service.ensure(release)
        self.assertFalse((self.dir.parent / "evil.dll").exists())
        self.assertFalse((self.dir / files.STAGING_DIR).exists())

    async def test_an_unexpected_layout(self) -> None:
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, "w") as archive:
            archive.writestr("a/readme.txt", "")
            archive.writestr("b/readme.txt", "")
        data = buffer.getvalue()
        release = release_for(data)
        self.served[release.file] = data
        with self.assertRaises(DesktopFetchError):
            await self.service.ensure(release)

    async def test_an_update_fetches_the_version_it_names_first(self) -> None:
        release = self.offer()
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, "w") as archive:
            archive.writestr("AirGrabber-main/app/desktop_release.json", release_json(release))
        with self.assertLogs(desktop_app.log, "INFO"):
            await self.service.fetch_for_update(buffer.getvalue())
        self.assertEqual(files.staged_version(self.dir), "0.22.0")
        self.served.clear()
        broken = io.BytesIO()
        with zipfile.ZipFile(broken, "w") as archive:
            other = release_for(b"x", "0.23.0")
            archive.writestr("AirGrabber-main/app/desktop_release.json", release_json(other))
        with self.assertRaises(DesktopFetchError), self.assertLogs(desktop_app.log, "WARNING"):
            await self.service.fetch_for_update(broken.getvalue())

    async def test_off_windows_nothing(self) -> None:
        service = self.make(enabled=False)
        release = self.offer()
        write_release(self.dir, release)
        await service.fetch_for_update(b"")
        self.assertEqual(await service.install_now(), 0)
        self.assertIsNone(service.hello())
        await service.run()  # returns at once
        self.assertEqual(self.asked, [])


class LoopTests(DesktopCase):
    async def test_no_release_file_nothing(self) -> None:
        await self.service.check()
        self.assertEqual((self.asked, self.registry), ([], {}))
        self.assertIsNone(installed_release(self.dir))

    async def test_fetched_and_in_place_while_closed(self) -> None:
        write_release(self.dir, self.offer())
        with self.assertLogs(desktop_app.log, "INFO"):
            await self.service.check()
        self.assertEqual(files.installed_version(self.dir), "0.22.0")
        self.assertEqual(
            self.registry,
            {
                "DesktopApp": str(files.exe(self.dir)),
                "ServerStart": r'C:\Python313\pythonw.exe C:\AG\main.py --server',
            },
        )

    async def test_waits_while_it_runs_then_hello_says_so(self) -> None:
        put_app(self.dir / files.DESKTOP_DIR, "0.21.0")
        write_release(self.dir, self.offer())
        self.running = True
        with self.assertLogs(desktop_app.log, "INFO"):
            await self.service.check()
        self.assertEqual(files.installed_version(self.dir), "0.21.0")  # never under it
        self.assertEqual(self.service.hello(), {"version": "0.22.0", "ready": True})
        self.running = False
        with self.assertLogs(files.log, "INFO"):
            await self.service.check()
        self.assertEqual(files.installed_version(self.dir), "0.22.0")
        self.assertIsNone(self.service.hello())

    async def test_a_failed_fetch_waits_an_hour(self) -> None:
        now = [0.0]
        service = self.make(clock=lambda: now[0])
        release = self.offer()
        self.served.clear()
        write_release(self.dir, release)
        with self.assertLogs(desktop_app.log, "WARNING"):
            await service.check()
        await service.check()
        self.assertEqual(len(self.asked), 1)
        now[0] = desktop_app.RETRY_AFTER_S
        with self.assertLogs(desktop_app.log, "WARNING"):
            await service.check()
        self.assertEqual(len(self.asked), 2)

    async def test_two_starts_that_never_got_going_go_back(self) -> None:
        put_app(self.dir / files.PREVIOUS_DIR / files.DESKTOP_DIR, "0.21.0")
        put_app(self.dir / files.DESKTOP_DIR, "0.22.0")
        write_release(self.dir, self.offer())
        (self.data / files.STARTS_FILE).write_text(json.dumps({"version": "0.22.0", "count": 2}), encoding="utf-8")
        with self.assertLogs(desktop_app.log, "WARNING"):
            await self.service.check()
        self.assertEqual(files.installed_version(self.dir), "0.21.0")
        self.assertEqual(files.skipped_version(self.dir), "0.22.0")
        self.assertEqual(self.asked, [])  # a skipped version isn't fetched again
        await self.service.check()
        self.assertEqual(files.installed_version(self.dir), "0.21.0")  # nor swapped back in

    async def test_the_first_app_that_never_got_going_leaves_the_window(self) -> None:
        put_app(self.dir / files.DESKTOP_DIR, "0.22.0")
        write_release(self.dir, self.offer())
        (self.data / files.STARTS_FILE).write_text(json.dumps({"version": "0.22.0", "count": 2}), encoding="utf-8")
        with mock.patch.object(files, "forget_app_mark"), self.assertLogs(desktop_app.log, "WARNING"):
            await self.service.check()
        self.assertTrue(files.window_chosen(self.dir))
        self.assertEqual(self.asked, [])

    async def test_after_the_server_went_back_its_version_comes_back(self) -> None:
        older = self.offer("0.21.0")
        put_app(self.dir / files.PREVIOUS_DIR / files.DESKTOP_DIR, "0.21.0")
        put_app(self.dir / files.DESKTOP_DIR, "0.22.0")
        write_release(self.dir, older)  # the older server's file
        with self.assertLogs(files.log, "INFO"):
            await self.service.check()
        self.assertEqual(files.installed_version(self.dir), "0.21.0")
        self.assertEqual(files.previous_version(self.dir), "0.22.0")
        self.assertEqual(self.asked, [])

    async def test_install_now(self) -> None:
        write_release(self.dir, self.offer())
        with self.assertLogs(desktop_app.log, "INFO"):
            self.assertEqual(await self.service.install_now(), 0)
        self.assertEqual(files.installed_version(self.dir), "0.22.0")
        self.served.clear()
        write_release(self.dir, release_for(b"x", "0.23.0"))
        with self.assertLogs(desktop_app.log, "WARNING"):
            self.assertEqual(await self.service.install_now(), 1)


class FirstStartTests(DesktopCase):
    """A first start (or a development copy, the owner's first try, 2026-11-30): the registry is set
    at once, before the phone server would wait for it, and the phone server is told."""

    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        self.told = 0

        async def marked() -> None:
            self.told += 1

        self.marked = marked

    async def test_a_development_copy_marks_at_once_and_tells(self) -> None:
        put_app(self.dir / files.DESKTOP_DIR, "0.21.0")
        self.service = self.make(enabled=False, marks=True)  # no fetching here, but the marker
        self.service.on_marked = self.marked
        with self.assertLogs(desktop_app.log, "INFO"):
            await self.service.run()  # returns: nothing else to do in a development copy
        self.assertEqual(self.registry["DesktopApp"], str(files.exe(self.dir)))
        self.assertIn("ServerStart", self.registry)
        self.assertEqual(self.told, 1)
        await self.service.mark_now()  # already set: nothing written, nobody told
        self.assertEqual(self.told, 1)

    async def test_no_exe_no_marker(self) -> None:
        self.service = self.make(enabled=False, marks=True)
        self.service.on_marked = self.marked
        await self.service.run()
        self.assertEqual((self.registry, self.told), ({}, 0))

    async def test_not_where_it_doesnt_mark(self) -> None:
        put_app(self.dir / files.DESKTOP_DIR, "0.21.0")
        self.service = self.make(enabled=False, marks=False)  # off Windows, or the image
        await self.service.run()
        self.assertEqual(self.registry, {})

    async def test_a_check_without_a_release_still_marks_an_app_put_there(self) -> None:
        put_app(self.dir / files.DESKTOP_DIR, "0.21.0")
        with self.assertLogs(desktop_app.log, "INFO"):
            await self.service.check()
        self.assertIn("DesktopApp", self.registry)


class RestartTests(DesktopCase):
    async def test_the_apps_restart(self) -> None:
        put_app(self.dir / files.DESKTOP_DIR, "0.21.0")
        self.stage_waiting("0.22.0")
        (self.data / files.RESTART_FILE).write_text('{"window": true}', encoding="utf-8")
        self.running = True
        self.assertFalse(await self.service.restart_if_asked())  # not yet closed
        self.running = False
        with self.assertLogs(desktop_app.log, "INFO"):
            self.assertTrue(await self.service.restart_if_asked())
        self.assertEqual(files.installed_version(self.dir), "0.22.0")
        self.assertEqual(self.started, [([str(files.exe(self.dir))], self.dir / files.DESKTOP_DIR)])
        self.assertIsNone(files.restart_asked(self.data))

    async def test_in_the_background_when_its_window_was_closed(self) -> None:
        put_app(self.dir / files.DESKTOP_DIR, "0.21.0")
        (self.data / files.RESTART_FILE).write_text('{"window": false}', encoding="utf-8")
        with self.assertLogs(desktop_app.log, "INFO"):
            self.assertTrue(await self.service.restart_if_asked())
        self.assertEqual(self.started, [([str(files.exe(self.dir)), "--background"], self.dir / files.DESKTOP_DIR)])

    async def test_nothing_asked_nothing_started(self) -> None:
        put_app(self.dir / files.DESKTOP_DIR, "0.21.0")
        self.assertFalse(await self.service.restart_if_asked())
        self.assertEqual(self.started, [])

    def stage_waiting(self, version: str) -> None:
        staging = self.dir / files.STAGING_DIR
        put_app(staging / files.NEW_DIR, version)
        (staging / files.READY_FILE).write_text(version, encoding="utf-8")


if __name__ == "__main__":
    unittest.main()
