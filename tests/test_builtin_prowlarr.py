"""AirGrabber's own Prowlarr: its release (fetch, checksum, unpacking), its config.xml, and the
service that starts and stops it, over fakes (a fake process, MockTransport). Never the real
Prowlarr, GitHub or a real download."""

from __future__ import annotations

import asyncio
import hashlib
import io
import logging
import os
import socket
import struct
import subprocess
import sys
import tarfile
import tempfile
import unittest
import zipfile
from types import SimpleNamespace
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Any
from unittest import mock

import httpx

from app.config import AppPaths
from app.database import SettingsRepository
from app.models import Settings
from app.services import builtin_prowlarr as module
from app.services.builtin_prowlarr import (
    Asset,
    BuiltInProwlarr,
    ProwlarrError,
    ProwlarrFiles,
    extract,
    prepare_config,
    reap_leftover,
    system_key,
)
from app.services.process_job import EndWithUs
from app.services.prowlarr_setup import read_local_config
from app.services.settings import SettingsService
from tests.on_windows import WINDOWS_ONLY

LOGGER = "app.services.builtin_prowlarr"
PROGRAM = "Prowlarr.Console.exe"
BASE_URL = "https://downloads.example.test/release/"
OTHER_KEY = "0123456789abcdef0123456789abcdef"


def zip_bytes(files: Mapping[str, bytes], top: str = "Prowlarr") -> bytes:
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as bundle:
        for name, data in files.items():
            bundle.writestr(f"{top}/{name}" if top else name, data)
    return out.getvalue()


def tar_bytes(files: Mapping[str, tuple[bytes, int]], links: Mapping[str, str] | None = None) -> bytes:
    out = io.BytesIO()
    with tarfile.open(fileobj=out, mode="w:gz") as bundle:
        for name, (data, mode) in files.items():
            info = tarfile.TarInfo(f"Prowlarr/{name}")
            info.size = len(data)
            info.mode = mode
            bundle.addfile(info, io.BytesIO(data))
        for name, target in (links or {}).items():
            info = tarfile.TarInfo(f"Prowlarr/{name}")
            info.type = tarfile.SYMTYPE
            info.linkname = target
            bundle.addfile(info)
    return out.getvalue()


def release(data: bytes, *, name: str = "Prowlarr.test.zip", program: str = PROGRAM) -> Asset:
    return Asset(name, hashlib.sha256(data).hexdigest(), 1, program)


class FakeGitHub:
    """Serves the release file for one asset name; anything else is a 404. Counts the requests."""

    def __init__(self, name: str, data: bytes) -> None:
        self.name = name
        self.data = data
        self.requests: list[httpx.Request] = []
        self.ping_ok = True
        # What /ping does on one port (overrides `ping_ok` there): "refused", "error" (an error
        # page), "slow" (connected, then no answer in time), "ok".
        self.ping_on: dict[int, str] = {}
        # Answers the Prowlarr API of a fake (by request) before anything else: None = not its request.
        self.api: Callable[[httpx.Request], httpx.Response | None] | None = None

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        if request.url.path == "/ping":
            mode = self.ping_on.get(request.url.port or 0, "ok" if self.ping_ok else "refused")
            if mode == "refused":
                raise httpx.ConnectError("refused")
            if mode == "slow":
                raise httpx.ReadTimeout("slow")
            if mode == "error":
                return httpx.Response(503, text="<html>Service Unavailable</html>")
            return httpx.Response(200, json={"status": "OK"})
        if self.api is not None and (answer := self.api(request)) is not None:
            return answer
        if request.url.path.endswith("/" + self.name):
            return httpx.Response(200, content=self.data)
        return httpx.Response(404)

    @property
    def downloads(self) -> int:
        return sum(1 for request in self.requests if request.url.path != "/ping")


class ExtractTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)

    def test_the_top_folder_is_left_off(self) -> None:
        archive = self.root / "a.zip"
        archive.write_bytes(zip_bytes({PROGRAM: b"exe", "bin/lib.dll": b"dll"}))
        extract(archive, self.root / "app")
        self.assertEqual((self.root / "app" / PROGRAM).read_bytes(), b"exe")
        self.assertEqual((self.root / "app" / "bin" / "lib.dll").read_bytes(), b"dll")

    def test_a_member_that_would_land_outside_is_refused(self) -> None:
        archive = self.root / "a.zip"
        archive.write_bytes(zip_bytes({"../../evil.txt": b"x"}))
        with self.assertRaises(ProwlarrError):
            extract(archive, self.root / "app")
        self.assertFalse((self.root / "evil.txt").exists())

    def test_a_drive_or_absolute_member_is_refused(self) -> None:
        for name in ("C:/Windows/x.dll", "/etc/x"):
            with self.subTest(name=name):
                archive = self.root / "b.zip"
                with zipfile.ZipFile(archive, "w") as bundle:
                    bundle.writestr(name, b"x")
                with self.assertRaises(ProwlarrError):
                    extract(archive, self.root / "app2")

    def test_a_tar_keeps_the_program_runnable_and_leaves_links_out(self) -> None:
        archive = self.root / "a.tar.gz"
        archive.write_bytes(
            tar_bytes({"Prowlarr": (b"exe", 0o755), "x.dll": (b"dll", 0o644)}, {"link": "/etc/passwd"})
        )
        extract(archive, self.root / "app")
        self.assertEqual((self.root / "app" / "Prowlarr").read_bytes(), b"exe")
        self.assertFalse((self.root / "app" / "link").exists())
        if sys.platform != "win32":
            self.assertTrue((self.root / "app" / "Prowlarr").stat().st_mode & 0o100)
            self.assertFalse((self.root / "app" / "x.dll").stat().st_mode & 0o100)

    def test_an_archive_that_unpacks_to_too_much_is_refused(self) -> None:
        archive = self.root / "a.zip"
        archive.write_bytes(zip_bytes({PROGRAM: b"x" * 5000}))
        with mock.patch.object(module, "MAX_UNPACKED", 1000), self.assertRaises(ProwlarrError):
            extract(archive, self.root / "app")

    def test_a_file_that_is_no_archive_is_refused(self) -> None:
        archive = self.root / "a.zip"
        archive.write_bytes(b"not a zip")
        with self.assertRaises(ProwlarrError):
            extract(archive, self.root / "app")


class SystemTests(unittest.TestCase):
    def test_each_system_has_the_right_build(self) -> None:
        cases = [
            (True, "AMD64", "windows-x64"),
            (True, "ARM64", "windows-x64"),  # Windows runs the x64 build on ARM
            (True, "x86", "windows-x86"),
            (False, "x86_64", "linux-x64"),
            (False, "aarch64", "linux-arm64"),
            (False, "armv7l", None),
            (True, "riscv64", None),
        ]
        for windows, machine, key in cases:
            with self.subTest(machine=machine, windows=windows):
                self.assertEqual(system_key(windows=windows, machine=machine), key)

    def test_every_build_is_pinned_with_a_checksum(self) -> None:
        for key, asset in module.ASSETS.items():
            with self.subTest(key=key):
                self.assertIn(module.PROWLARR_VERSION, asset.name)
                self.assertRegex(asset.sha256, r"^[0-9a-f]{64}$")


class FilesCase(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.folder = Path(self.tmp.name) / "prowlarr"
        self.data = zip_bytes({PROGRAM: b"exe", "bin/lib.dll": b"dll"})
        self.asset = release(self.data)
        self.github = FakeGitHub(self.asset.name, self.data)
        self.http = httpx.AsyncClient(transport=httpx.MockTransport(self.github))
        self.addAsyncCleanup(self.http.aclose)

    def files(self, version: str = "1.0", asset: Asset | None = None) -> ProwlarrFiles:
        return ProwlarrFiles(
            self.folder,
            self.http,
            key="windows-x64",
            assets={"windows-x64": asset or self.asset},
            base_url=BASE_URL,
            version=version,
        )


class FilesTests(FilesCase):
    async def test_it_fetches_checks_and_unpacks(self) -> None:
        files = self.files()
        self.assertFalse(files.present())
        seen: list[float] = []
        self.assertTrue(await files.ensure(seen.append))
        self.assertTrue(files.present())
        self.assertEqual(files.executable(), files.app_dir / PROGRAM)
        self.assertEqual((files.app_dir / "bin" / "lib.dll").read_bytes(), b"dll")
        self.assertEqual(seen[-1], 1.0)
        self.assertEqual(sorted(seen), seen)
        self.assertEqual(
            sorted(path.name for path in self.folder.iterdir()), ["app"]
        )  # no .part, no app.new

    async def test_what_is_there_is_not_fetched_again(self) -> None:
        files = self.files()
        await files.ensure()
        self.assertFalse(await files.ensure())
        self.assertEqual(self.github.downloads, 1)

    async def test_a_file_with_another_checksum_is_refused_and_leaves_nothing(self) -> None:
        bad = Asset(self.asset.name, "0" * 64, 1, PROGRAM)
        files = self.files(asset=bad)
        with self.assertRaises(ProwlarrError):
            await files.ensure()
        self.assertFalse(files.present())
        self.assertEqual(list(self.folder.iterdir()), [])

    async def test_a_download_that_fails_is_an_error_without_the_address(self) -> None:
        missing = Asset("Prowlarr.gone.zip", self.asset.sha256, 1, PROGRAM)
        with self.assertRaises(ProwlarrError) as caught:
            await self.files(asset=missing).ensure()
        self.assertNotIn("example.test", str(caught.exception))
        self.assertEqual(list(self.folder.iterdir()), [])

    async def test_an_archive_without_the_program_is_refused(self) -> None:
        data = zip_bytes({"other.dll": b"x"})
        self.github.data = data
        with self.assertRaises(ProwlarrError):
            await self.files(asset=release(data, name=self.asset.name)).ensure()
        self.assertFalse((self.folder / "app").exists())

    async def test_another_version_replaces_the_one_there(self) -> None:
        await self.files("1.0").ensure()
        newer = zip_bytes({PROGRAM: b"new exe"})
        self.github.data = newer
        files = self.files("2.0", release(newer, name=self.asset.name))
        self.assertFalse(files.present())
        self.assertTrue(await files.ensure())
        self.assertEqual((files.app_dir / PROGRAM).read_bytes(), b"new exe")
        self.assertTrue(files.present())

    async def test_a_system_without_a_build_has_nothing_to_fetch(self) -> None:
        files = ProwlarrFiles(self.folder, self.http, key=None, assets={}, base_url=BASE_URL)
        self.assertFalse(files.available)
        with self.assertRaises(ProwlarrError):
            await files.ensure()
        self.assertEqual(self.github.requests, [])


class ConfigTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.data = Path(self.tmp.name) / "data"

    def values(self) -> dict[str, str]:
        import xml.etree.ElementTree as ET

        root = ET.fromstring((self.data / "config.xml").read_text(encoding="utf-8"))
        return {child.tag: child.text or "" for child in root}

    def test_a_new_config_is_made_as_this_app_needs_it(self) -> None:
        local = prepare_config(self.data)
        values = self.values()
        self.assertEqual(values["BindAddress"], "127.0.0.1")
        # Prowlarr's own page opens a window nobody can close while the method is "None": External
        # is its "someone else does the sign-in" (no sign-in of its own, as for None).
        self.assertEqual(values["AuthenticationMethod"], "External")
        self.assertEqual(values["AuthenticationRequired"], "DisabledForLocalAddresses")
        self.assertEqual(values["AllowedHosts"], "127.0.0.1")  # host names it answers to: this one
        self.assertEqual(values["UpdateMechanism"], "External")
        self.assertEqual(values["UpdateAutomatically"], "False")
        self.assertEqual(values["AnalyticsEnabled"], "False")
        self.assertEqual(values["LaunchBrowser"], "False")
        self.assertRegex(values["ApiKey"], r"^[0-9a-f]{32}$")
        self.assertEqual(local.base_url, f"http://127.0.0.1:{values['Port']}")
        self.assertEqual(local.api_key, values["ApiKey"])
        self.assertNotIn(local.api_key, repr(local))
        # What the automatic setup reads is the same thing.
        self.assertEqual(read_local_config(self.data / "config.xml"), local)

    def test_the_key_and_the_port_stay_from_one_start_to_the_next(self) -> None:
        first = prepare_config(self.data)
        self.assertEqual(prepare_config(self.data), first)

    def test_a_port_something_else_holds_is_replaced_and_the_key_stays(self) -> None:
        first = prepare_config(self.data)
        picks = iter([52001])
        second = prepare_config(self.data, free=lambda _port: False, pick=lambda: next(picks))
        self.assertEqual(second.base_url, "http://127.0.0.1:52001")
        self.assertEqual(second.api_key, first.api_key)

    def test_what_prowlarr_kept_is_left_and_what_must_be_is_set(self) -> None:
        self.data.mkdir(parents=True)
        (self.data / "config.xml").write_text(
            "<Config><Theme>dark</Theme><AuthenticationMethod>Forms</AuthenticationMethod>"
            "<UrlBase>/x</UrlBase><BindAddress>*</BindAddress><ApiKey>short</ApiKey></Config>",
            encoding="utf-8",
        )
        prepare_config(self.data)
        values = self.values()
        self.assertEqual(values["Theme"], "dark")
        self.assertEqual(values["AuthenticationMethod"], "External")
        self.assertEqual(values["UrlBase"], "")
        self.assertEqual(values["BindAddress"], "127.0.0.1")
        self.assertRegex(values["ApiKey"], r"^[0-9a-f]{32}$")

    def test_a_config_from_an_earlier_start_gets_a_valid_method(self) -> None:
        self.data.mkdir(parents=True)
        (self.data / "config.xml").write_text(
            "<Config><AuthenticationMethod>None</AuthenticationMethod>"
            "<AuthenticationRequired>DisabledForLocalAddresses</AuthenticationRequired></Config>",
            encoding="utf-8",
        )
        prepare_config(self.data)
        self.assertEqual(self.values()["AuthenticationMethod"], "External")

    def test_allowed_hosts_the_person_set_stay(self) -> None:
        self.data.mkdir(parents=True)
        (self.data / "config.xml").write_text(
            "<Config><AllowedHosts>nas.example.test</AllowedHosts></Config>", encoding="utf-8"
        )
        prepare_config(self.data)
        self.assertEqual(self.values()["AllowedHosts"], "nas.example.test")

    def test_a_config_that_cannot_be_read_is_made_again(self) -> None:
        self.data.mkdir(parents=True)
        for text in ("not xml", '<!DOCTYPE x [<!ENTITY a "b">]><Config/>', "<Other/>"):
            with self.subTest(text=text[:12]):
                (self.data / "config.xml").write_text(text, encoding="utf-8")
                local = prepare_config(self.data)
                self.assertRegex(local.api_key, r"^[0-9a-f]{32}$")


class ReapTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.pidfile = Path(self.tmp.name) / "prowlarr.pid"
        self.data = Path(self.tmp.name) / "data"
        patch = mock.patch("app.services.builtin_prowlarr.sys.platform", "linux")
        patch.start()
        self.addCleanup(patch.stop)

    def test_a_leftover_of_ours_is_ended(self) -> None:
        self.pidfile.write_text("4321", encoding="utf-8")
        alive = {4321: f"/app/Prowlarr -data={self.data} -nobrowser"}
        ended: list[int] = []

        def terminate(pid: int) -> None:
            ended.append(pid)
            alive.pop(pid, None)

        self.assertTrue(
            reap_leftover(self.pidfile, self.data, cmdline=alive.get, terminate=terminate, wait=lambda _s: None)
        )
        self.assertEqual(ended, [4321])
        self.assertFalse(self.pidfile.exists())

    def test_a_number_that_belongs_to_another_program_is_left_alone(self) -> None:
        self.pidfile.write_text("4321", encoding="utf-8")
        ended: list[int] = []
        self.assertFalse(
            reap_leftover(
                self.pidfile,
                self.data,
                cmdline={4321: "/usr/bin/python other.py"}.get,
                terminate=ended.append,
                wait=lambda _s: None,
            )
        )
        self.assertEqual(ended, [])

    def test_nothing_happens_without_a_pid_file_or_when_the_program_is_gone(self) -> None:
        self.assertFalse(reap_leftover(self.pidfile, self.data, cmdline=lambda _pid: None))
        self.pidfile.write_text("4321", encoding="utf-8")
        self.assertFalse(reap_leftover(self.pidfile, self.data, cmdline=lambda _pid: None))


def refused_by_windows() -> OSError:
    """What starting a program says when Smart App Control refuses it."""
    error = OSError(0, "blocked")
    setattr(error, "winerror", 4551)
    return error


class FakeProcess:
    def __init__(self, pid: int) -> None:
        self.pid = pid
        self.returncode: int | None = None
        self.terminated = False
        self.killed = False
        self._done = asyncio.Event()

    async def wait(self) -> int:
        await self._done.wait()
        assert self.returncode is not None
        return self.returncode

    def finish(self, code: int) -> None:
        self.returncode = code
        self._done.set()

    def terminate(self) -> None:
        self.terminated = True
        self.finish(0)

    def kill(self) -> None:
        self.killed = True
        self.finish(-9)


class FakeJob(EndWithUs):
    def __init__(self) -> None:
        super().__init__()
        self.pids: list[int] = []
        self.closed = False

    def add(self, pid: int) -> bool:
        self.pids.append(pid)
        return True

    def close(self) -> None:
        self.closed = True


class FakeClock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


class ServiceCase(FilesCase):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        self.paths = AppPaths(Path(self.tmp.name))
        self.installed = Path(self.tmp.name) / "ProgramData" / "config.xml"
        self.settings = SettingsService(mock.Mock(spec=SettingsRepository), Settings())
        self.clock = FakeClock()
        self.processes: list[FakeProcess] = []
        self.started: list[tuple[Sequence[str], Path, Mapping[str, str]]] = []
        self.spawn_error: OSError | None = None
        self.job = FakeJob()
        self.readied = 0
        self.ready_error: Exception | None = None
        self.ready_answers: list[bool | None] = []  # what each call says: False = unfinished, try again
        self.naps: list[float] = []
        self.hold_long = False  # a pause of a minute or more waits until the test lets it go
        self.let_go = asyncio.Event()
        self.owner_of: Callable[[int, int], bool | None] = lambda _pid, _port: True  # our process holds it
        self.checked: list[tuple[int, int]] = []
        self.taken: set[int] = set()  # ports something else holds
        self.next_ports: list[int] = []
        patch = mock.patch("app.power.on_battery", return_value=False)
        self.battery = patch.start()
        self.addCleanup(patch.stop)
        self.service = self.make()
        self.addAsyncCleanup(self.service.aclose)

    async def spawn(self, args: Sequence[str], cwd: Path, env: Mapping[str, str]) -> FakeProcess:
        self.started.append((args, cwd, env))
        if self.spawn_error is not None:
            raise self.spawn_error
        process = FakeProcess(5000 + len(self.processes))
        self.processes.append(process)
        return process

    async def ready(self) -> bool | None:
        self.readied += 1
        if self.ready_error is not None:
            raise self.ready_error
        return self.ready_answers.pop(0) if self.ready_answers else None

    async def nap(self, seconds: float) -> None:
        self.naps.append(seconds)
        if self.hold_long and seconds >= 60:
            await self.let_go.wait()
            self.let_go.clear()
            return
        await asyncio.sleep(0)

    def owns(self, pid: int, port: int) -> bool | None:
        self.checked.append((pid, port))
        return self.owner_of(pid, port)

    def pick(self) -> int:
        return self.next_ports.pop(0) if self.next_ports else 51234

    async def until(self, done: Callable[[], bool]) -> None:
        for _ in range(200):
            if done():
                return
            await asyncio.sleep(0.005)
        self.fail("it didn't come to that")

    def make(self, files: ProwlarrFiles | None = None, **settings: Any) -> BuiltInProwlarr:
        return BuiltInProwlarr(
            self.paths,
            self.settings,
            self.http,
            ready=self.ready,
            installed_config=self.installed,
            files=files or self.files_for_service(),
            spawn=self.spawn,
            job=self.job,
            sleep=self.nap,
            clock=self.clock,
            free=lambda port: port not in self.taken,
            pick=self.pick,
            owns=self.owns,
            reap=lambda _pidfile, _data: False,
        )

    def files_for_service(self) -> ProwlarrFiles:
        return ProwlarrFiles(
            module.prowlarr_folder(self.paths),
            self.http,
            key="windows-x64",
            assets={"windows-x64": self.asset},
            base_url=BASE_URL,
            version="1.0",
        )

    async def settle(self) -> None:
        for _ in range(20):
            await asyncio.sleep(0)

    async def configure(self, **values: Any) -> None:
        await self.settings.update(**values)


class ServiceTests(ServiceCase):
    async def test_it_is_fetched_started_and_the_setup_runs_once_it_answers(self) -> None:
        await self.service._reconcile()
        await self.settle()
        self.assertEqual(self.github.downloads, 1)
        self.assertEqual(self.service.status().state, "running")
        self.assertEqual(self.readied, 1)
        args, cwd, env = self.started[0]
        program = module.prowlarr_folder(self.paths) / "app" / PROGRAM
        data = module.prowlarr_folder(self.paths) / "data"
        self.assertEqual(list(args), [str(program), f"-data={data}", "-nobrowser"])
        self.assertEqual(cwd, program.parent)
        self.assertEqual(self.job.pids, [self.processes[0].pid])
        local = self.service.local()
        assert local is not None
        self.assertTrue(local.base_url.startswith("http://127.0.0.1:"))
        if sys.platform != "win32":
            self.assertEqual(env["DOTNET_SYSTEM_GLOBALIZATION_INVARIANT"], "1")

    async def test_while_it_runs_nothing_starts_again(self) -> None:
        await self.service._reconcile()
        await self.settle()
        await self.service._reconcile()
        await self.service._reconcile()
        self.assertEqual(len(self.started), 1)
        self.assertEqual(self.github.downloads, 1)

    async def test_it_waits_while_prowlarr_has_not_answered_yet(self) -> None:
        self.github.ping_ok = False
        await self.service._reconcile()
        await self.settle()
        self.assertEqual(self.service.status().state, "starting")
        self.assertEqual(self.readied, 0)
        self.github.ping_ok = True
        await self.settle()
        self.assertEqual(self.service.status().state, "running")
        self.assertEqual(self.readied, 1)

    async def test_a_setup_that_fails_does_not_stop_it(self) -> None:
        self.hold_long = True  # its next try is a minute away, not at once
        self.ready_error = RuntimeError("boom")
        await self.service._reconcile()
        await self.settle()
        self.assertEqual(self.service.status().state, "running")

    async def test_closing_ends_it(self) -> None:
        await self.service._reconcile()
        await self.settle()
        await self.service.aclose()
        self.assertTrue(self.processes[0].terminated)
        self.assertTrue(self.job.closed)
        self.assertFalse((module.prowlarr_folder(self.paths) / module.PID_FILE).exists())

    async def test_it_does_not_run_when_switched_off_or_when_this_pc_is_a_client(self) -> None:
        for values in ({"prowlarr_builtin": False}, {"client_only": True}):
            with self.subTest(values=values):
                await self.configure(**values)
                await self.service._reconcile()
                self.assertEqual(self.service.status().state, "off")
                self.assertEqual(self.github.requests, [])
                self.assertEqual(self.started, [])
                await self.configure(prowlarr_builtin=True, client_only=False)

    async def test_an_installed_prowlarr_wins(self) -> None:
        self.installed.parent.mkdir(parents=True)
        self.installed.write_text(
            f"<Config><ApiKey>{OTHER_KEY}</ApiKey><Port>9696</Port></Config>", encoding="utf-8"
        )
        await self.service._reconcile()
        self.assertEqual(self.service.status().state, "off")
        self.assertEqual(self.started, [])

    async def test_an_address_the_person_typed_wins(self) -> None:
        await self.configure(prowlarr_url="http://nas.local:9696", prowlarr_api_key=OTHER_KEY)
        await self.service._reconcile()
        self.assertEqual(self.service.status().state, "off")
        self.assertEqual(self.started, [])

    async def test_once_connected_to_it_an_installed_one_does_not_take_over(self) -> None:
        await self.service._reconcile()
        await self.settle()
        local = self.service.local()
        assert local is not None
        await self.configure(prowlarr_url=local.base_url, prowlarr_api_key=local.api_key)
        self.installed.parent.mkdir(parents=True)
        self.installed.write_text(f"<Config><ApiKey>{OTHER_KEY}</ApiKey></Config>", encoding="utf-8")
        await self.service._reconcile()
        self.assertEqual(self.service.status().state, "running")
        self.assertFalse(self.processes[0].terminated)

    async def test_a_port_taken_meanwhile_moves_the_connected_address_along(self) -> None:
        await self.service._reconcile()
        await self.settle()
        local = self.service.local()
        assert local is not None
        await self.configure(
            prowlarr_url=local.base_url, prowlarr_api_key=local.api_key, prowlarr_seeded_url=local.base_url
        )
        await self.service.aclose()
        port = int(local.base_url.rsplit(":", 1)[1])
        again = self.make()
        self.addAsyncCleanup(again.aclose)
        again._free = lambda taken: taken != port  # something else holds it now
        again._pick = lambda: 52000
        await again._reconcile()
        await self.settle()
        moved = again.local()
        assert moved is not None
        self.assertEqual(moved.base_url, "http://127.0.0.1:52000")
        current = self.settings.current
        self.assertEqual(current.prowlarr_url, moved.base_url)  # still ours, not "another Prowlarr"
        self.assertEqual(current.prowlarr_seeded_url, moved.base_url)  # its sites are still in it
        self.assertEqual(again.status().state, "running")
        self.assertFalse(again.foreign())

    async def test_a_system_without_a_build_says_so(self) -> None:
        files = ProwlarrFiles(module.prowlarr_folder(self.paths), self.http, key=None, assets={})
        service = self.make(files)
        await service._reconcile()
        self.assertEqual(service.status().state, "unavailable")
        self.assertFalse(service.available)


class RestartTests(ServiceCase):
    async def test_a_prowlarr_that_stops_is_started_again_after_growing_pauses(self) -> None:
        await self.service._reconcile()
        await self.settle()
        pauses: list[float] = []
        for index in range(5):
            before = self.clock.now
            self.processes[-1].finish(1)
            await self.settle()
            self.assertEqual(self.service.status().state, "failed")
            pauses.append(self.service._retry_at - before)
            await self.service._reconcile()  # too early: nothing
            self.assertEqual(len(self.processes), index + 1)
            self.clock.now = self.service._retry_at + 0.1
            await self.service._reconcile()
            await self.settle()
            self.assertEqual(len(self.processes), index + 2)
            self.assertEqual(self.service.status().state, "running")
        self.assertEqual(pauses, [5.0, 15.0, 60.0, 300.0, 300.0])

    async def test_a_long_run_starts_the_pauses_over(self) -> None:
        await self.service._reconcile()
        await self.settle()
        self.processes[0].finish(1)
        await self.settle()
        self.clock.now = self.service._retry_at + 0.1
        await self.service._reconcile()
        await self.settle()
        self.clock.now += module.STABLE_S + 1
        before = self.clock.now
        self.processes[1].finish(1)
        await self.settle()
        self.assertEqual(self.service._retry_at - before, 5.0)

    async def test_windows_refusing_the_program_is_not_tried_again_for_an_hour(self) -> None:
        self.spawn_error = refused_by_windows()
        await self.service._reconcile()
        self.assertEqual(self.service.status().state, "blocked")
        self.assertIn("Smart App Control", self.service.status().problem)
        self.spawn_error = None
        self.clock.now += 600
        await self.service._reconcile()
        self.assertEqual(len(self.processes), 0)
        self.clock.now += module.BLOCKED_RETRY_S
        await self.service._reconcile()
        await self.settle()
        self.assertEqual(self.service.status().state, "running")

    async def test_windows_refusing_one_of_its_files_ends_it_as_blocked(self) -> None:
        await self.service._reconcile()
        await self.settle()
        self.processes[0].finish(0xC0000428)
        await self.settle()
        self.assertEqual(self.service.status().state, "blocked")

    async def test_a_program_that_cannot_start_is_tried_again_later(self) -> None:
        self.spawn_error = OSError(2, "missing")
        await self.service._reconcile()
        self.assertEqual(self.service.status().state, "failed")
        self.spawn_error = None
        await self.service._reconcile()
        self.assertEqual(len(self.processes), 0)
        self.clock.now += 6
        await self.service._reconcile()
        await self.settle()
        self.assertEqual(self.service.status().state, "running")


class SomethingElseOnThePortTests(ServiceCase):
    """The API key only goes to our own Prowlarr: a program that took the port first (or later) never
    gets it, and nothing is sent to an address until our process is seen to hold it."""

    async def test_the_key_is_trusted_only_once_our_process_holds_the_port(self) -> None:
        self.assertTrue(self.service.trusts("http://127.0.0.1:51234"))  # nothing of ours yet
        self.owner_of = lambda _pid, _port: None
        await self.service._reconcile()
        await self.until(lambda: len(self.checked) > 1)
        local = self.service.local()
        assert local is not None
        self.assertFalse(self.service.trusts(local.base_url))  # can't tell: no
        self.assertFalse(self.service.trusts(local.base_url + "/"))
        self.assertTrue(self.service.trusts("http://192.168.1.9:9696"))  # a Prowlarr that isn't ours
        self.assertEqual(self.readied, 0)
        self.owner_of = lambda _pid, _port: True
        await self.until(lambda: self.service.status().state == "running")
        self.assertTrue(self.service.trusts(local.base_url))
        self.assertEqual(self.checked[-1], (self.processes[0].pid, 51234))
        self.assertEqual(self.readied, 1)

    async def test_the_key_goes_only_to_the_exact_address_prowlarr_was_given(self) -> None:
        self.owner_of = lambda _pid, _port: None
        await self.service._reconcile()
        await self.until(lambda: len(self.checked) > 1)
        local = self.service.local()
        assert local is not None
        port = int(local.base_url.rsplit(":", 1)[1])
        self.assertEqual(local.base_url, f"http://127.0.0.1:{port}")  # the one address we ever write
        this_pc = socket.gethostname()
        other_spellings = [
            f"http://localhost:{port}",
            f"HTTP://LOCALHOST.:{port}/",
            f"localhost:{port}",
            f"http://127.1:{port}",
            f"http://127.0.0.2:{port}",
            f"http://127.0.0.1.:{port}",
            f"http://2130706433:{port}",
            f"http://0x7f.0.0.1:{port}",
            f"http://0.0.0.0:{port}",
            f"http://[::1]:{port}",
            f"http://[::]:{port}",
            f"http://[::ffff:127.0.0.1]:{port}",
            f"http://{this_pc}:{port}",
            f"http://app.localhost:{port}",
            f"http://192.168.1.9:{port}",  # this PC's address on the network, or another PC's
            f"http://prowlarr.example.test:{port}",
        ]
        ours = [
            f"http://127.0.0.1:{port}",
            f"http://127.0.0.1:{port}/",
            f"http://127.0.0.1:{port}/prowlarr",
            f"https://user:pass@127.0.0.1:{port}",
            f"127.0.0.1:{port}",
        ]
        elsewhere = [
            f"http://localhost:{port + 1}",  # another port is another program
            "http://127.0.0.1:9696",
            "http://192.168.1.9:9696",
            "http://prowlarr.example.test:9696",
            "",
        ]
        for url in ours + other_spellings:
            self.assertFalse(self.service.trusts(url), url)  # not confirmed yet
        for url in elsewhere:
            self.assertTrue(self.service.trusts(url), url)
        self.owner_of = lambda _pid, _port: True
        await self.until(lambda: self.service.status().state == "running")
        for url in ours + elsewhere:
            self.assertTrue(self.service.trusts(url), url)
        for url in other_spellings:  # even confirmed: only that address is checked, none other gets it
            self.assertFalse(self.service.trusts(url), url)
        self.assertFalse(self.service.trusts(f"http://127.0.0.1:{port}x"))  # can't be read: no key
        self.assertFalse(self.service.trusts("http://[::1"))

    async def test_a_program_that_answers_in_its_place_is_left_and_another_port_used(self) -> None:
        self.next_ports = [51234, 52000]
        self.owner_of = lambda _pid, port: port != 51234  # a squatter holds the first one
        with self.assertLogs(LOGGER, level=logging.DEBUG) as logged:
            await self.service._reconcile()
            await self.until(lambda: self.processes[0].terminated)
            await self.settle()
            self.assertEqual((self.readied, self.service.status().state), (0, "failed"))
            self.assertFalse(self.service.trusts("http://127.0.0.1:51234"))
            self.taken.add(51234)  # what the system would say now
            self.clock.now = self.service._retry_at + 0.1
            await self.service._reconcile()
            await self.until(lambda: self.service.status().state == "running")
        local = self.service.local()
        assert local is not None
        self.assertEqual(local.base_url, "http://127.0.0.1:52000")
        self.assertTrue(self.service.trusts(local.base_url))
        self.assertEqual(self.readied, 1)
        text = "\n".join(record.getMessage() for record in logged.records)
        self.assertIn("another port", text)
        for secret in (local.api_key, "127.0.0.1", "51234", "52000", self.tmp.name):
            self.assertNotIn(secret, text)

    async def test_a_program_that_takes_the_port_later_ends_it_too(self) -> None:
        await self.service._reconcile()
        await self.until(lambda: self.service.status().state == "running")
        local = self.service.local()
        assert local is not None
        self.owner_of = lambda _pid, _port: False
        await self.service._reconcile()
        self.assertTrue(self.processes[0].terminated)
        self.assertEqual(self.service.status().state, "failed")
        self.assertFalse(self.service.trusts(local.base_url))
        self.assertEqual(self.readied, 1)  # not set up again with it

    async def test_a_check_that_cannot_be_made_later_keeps_what_was_known(self) -> None:
        await self.service._reconcile()
        await self.until(lambda: self.service.status().state == "running")
        local = self.service.local()
        assert local is not None
        self.owner_of = lambda _pid, _port: None
        await self.service._reconcile()
        self.assertEqual(self.service.status().state, "running")
        self.assertTrue(self.service.trusts(local.base_url))

    async def test_it_is_not_trusted_after_it_stopped_or_crashed(self) -> None:
        await self.service._reconcile()
        await self.until(lambda: self.service.status().state == "running")
        local = self.service.local()
        assert local is not None
        self.processes[0].finish(1)
        await self.settle()
        self.assertFalse(self.service.trusts(local.base_url))  # the port is anybody's now
        await self.service.aclose()
        self.assertFalse(self.service.trusts(local.base_url))

    async def test_searches_leave_its_own_prowlarr_out_until_it_is_confirmed(self) -> None:
        from app.services import Services

        await self.service._reconcile()
        await self.until(lambda: self.service.status().state == "running")
        local = self.service.local()
        assert local is not None
        away = SimpleNamespace(builtin_prowlarr=self.service, settings=self.settings)
        for url, expected in ((local.base_url, False), ("http://192.168.1.9:9696", False), ("", False)):
            await self.configure(prowlarr_url=url)
            self.assertIs(Services._builtin_prowlarr_starting(away), expected)  # type: ignore[arg-type]
        await self.configure(prowlarr_url=local.base_url)
        self.processes[0].finish(1)
        await self.settle()
        self.assertIs(Services._builtin_prowlarr_starting(away), True)  # type: ignore[arg-type]

    async def test_the_probe_never_carries_the_key(self) -> None:
        await self.service._reconcile()
        await self.until(lambda: self.service.status().state == "running")
        asked = [request for request in self.github.requests if request.url.path == "/ping"]
        self.assertTrue(asked)
        self.assertTrue(all("x-api-key" not in request.headers for request in asked))


class SetupRetryTests(ServiceCase):
    """A setup that isn't finished when Prowlarr first answers (its site list isn't downloaded yet) is
    tried again while Prowlarr runs: after 1 min, 5 min, then hourly; never by waiting for a launch."""

    def waits(self) -> list[float]:
        return [seconds for seconds in self.naps if seconds >= 60]

    async def test_an_unfinished_setup_is_tried_again_after_growing_pauses(self) -> None:
        self.ready_answers = [False, False, False, False, True]
        await self.service._reconcile()
        await self.until(lambda: self.readied == 5)
        await self.settle()
        self.assertEqual(self.waits(), [60.0, 300.0, 3600.0, 3600.0])
        self.assertEqual(self.readied, 5)  # done: no more
        self.assertEqual(self.service.status().state, "running")

    async def test_a_finished_setup_is_not_asked_again(self) -> None:
        await self.service._reconcile()
        await self.until(lambda: self.readied == 1)
        await self.settle()
        self.assertEqual((self.readied, self.waits()), (1, []))
        self.ready_answers = [None]  # "nothing to say" counts as done too
        self.assertEqual(self.readied, 1)

    async def test_a_setup_that_fails_is_tried_again_too(self) -> None:
        self.hold_long = True
        self.ready_error = RuntimeError("boom")
        await self.service._reconcile()
        await self.until(lambda: self.waits() == [60.0])
        self.assertEqual(self.readied, 1)
        self.let_go.set()
        await self.until(lambda: self.waits() == [60.0, 300.0])
        self.ready_error = None
        self.let_go.set()
        await self.until(lambda: self.readied == 3)
        await self.settle()
        self.assertEqual(self.waits(), [60.0, 300.0])  # done
        self.assertEqual(self.service.status().state, "running")

    async def test_it_stops_when_prowlarr_stops(self) -> None:
        self.hold_long = True
        self.ready_answers = [False] * 50
        await self.service._reconcile()
        await self.until(lambda: self.waits() == [60.0])
        self.processes[0].finish(1)
        await self.settle()
        self.let_go.set()
        await self.settle()
        self.assertEqual(self.readied, 1)  # not for a Prowlarr that is gone

    async def test_it_stops_when_closing(self) -> None:
        self.hold_long = True
        self.ready_answers = [False] * 50
        await self.service._reconcile()
        await self.until(lambda: self.waits() == [60.0])
        await self.service.aclose()
        self.let_go.set()
        await self.settle()
        self.assertEqual(self.readied, 1)

    async def test_a_restarted_prowlarr_runs_the_setup_again(self) -> None:
        await self.service._reconcile()
        await self.until(lambda: self.readied == 1)
        self.processes[0].finish(1)
        await self.settle()
        self.clock.now = self.service._retry_at + 0.1
        await self.service._reconcile()
        await self.until(lambda: self.readied == 2)


class ConfirmedLogTests(ServiceCase):
    async def test_the_log_says_when_its_own_address_is_confirmed_and_when_not(self) -> None:
        with self.assertLogs(LOGGER, level=logging.INFO) as logged:
            await self.service._reconcile()
            await self.until(lambda: self.service.status().state == "running")
            self.owner_of = lambda _pid, _port: False
            await self.service._reconcile()
        lines = [record.getMessage() for record in logged.records]
        confirmed = [line for line in lines if "confirmed" in line]
        self.assertEqual(
            confirmed,
            ["Prowlarr's own address is confirmed: the API key may go there",
             "Prowlarr's own address isn't confirmed any more: something else holds its port"],
        )
        local = self.service.local()
        assert local is not None
        text = "\n".join(lines)
        for secret in (local.api_key, "127.0.0.1", "51234", self.tmp.name):
            self.assertNotIn(secret, text)

    async def test_an_address_in_another_spelling_is_said_once(self) -> None:
        await self.service._reconcile()
        await self.until(lambda: self.service.status().state == "running")
        with self.assertLogs(LOGGER, level=logging.INFO) as logged:
            for _ in range(3):
                self.assertFalse(self.service.trusts("http://localhost:51234"))
        lines = [record.getMessage() for record in logged.records]
        self.assertEqual(lines, ["Prowlarr: only the address AirGrabber wrote gets the API key"])

    async def test_a_crash_is_said_too(self) -> None:
        await self.service._reconcile()
        await self.until(lambda: self.service.status().state == "running")
        with self.assertLogs(LOGGER, level=logging.INFO) as logged:
            self.processes[0].finish(1)
            await self.settle()
        text = "\n".join(record.getMessage() for record in logged.records)
        self.assertIn("isn't confirmed any more: Prowlarr stopped", text)


class ReadyHookTests(unittest.IsolatedAsyncioTestCase):
    async def test_the_setup_hook_says_whether_it_is_finished(self) -> None:
        from app.models import ProwlarrSetupResult
        from app.services import Services

        for result, expected in (
            (ProwlarrSetupResult(connected=True), True),
            (ProwlarrSetupResult(added=("Knaben",), unfinished=True), False),
            (ProwlarrSetupResult(unfinished=True), False),
        ):
            posted: list[ProwlarrSetupResult] = []

            async def run(result: ProwlarrSetupResult = result) -> ProwlarrSetupResult:
                return result

            away = SimpleNamespace(
                prowlarr_setup=SimpleNamespace(run=run),
                notices=SimpleNamespace(post_prowlarr_setup=posted.append),
            )
            self.assertIs(await Services._builtin_prowlarr_ready(away), expected)  # type: ignore[arg-type]
            self.assertEqual(posted, [result])


class FetchTests(ServiceCase):
    async def test_a_failed_fetch_is_tried_again_in_an_hour(self) -> None:
        self.github.data = b"something else"
        await self.service._reconcile()
        self.assertEqual(self.service.status().state, "failed")
        self.assertIn("couldn't get Prowlarr", self.service.status().problem)
        self.assertEqual(self.github.downloads, 1)
        await self.service._reconcile()
        self.clock.now += 600
        await self.service._reconcile()
        self.assertEqual(self.github.downloads, 1)  # not hammered
        self.github.data = self.data
        self.clock.now += module.FETCH_RETRY_S
        await self.service._reconcile()
        await self.until(lambda: self.service.status().state == "running")  # a check in a thread comes first
        self.assertEqual(self.github.downloads, 2)

    async def test_on_a_laptops_battery_the_fetch_waits_for_the_charger(self) -> None:
        self.battery.return_value = True
        await self.service._reconcile()
        self.assertEqual(self.service.status().state, "getting")
        self.assertIn("plugged in", self.service.status().problem)
        self.assertEqual(self.github.requests, [])
        self.battery.return_value = False
        await self.service._reconcile()
        await self.settle()
        self.assertEqual(self.service.status().state, "running")

    async def test_a_new_version_is_fetched_and_started_in_place_of_the_old(self) -> None:
        await self.service._reconcile()
        await self.settle()
        await self.service.aclose()
        newer = zip_bytes({PROGRAM: b"new exe"})
        self.github.data = newer
        asset = release(newer, name=self.asset.name)
        files = ProwlarrFiles(
            module.prowlarr_folder(self.paths),
            self.http,
            key="windows-x64",
            assets={"windows-x64": asset},
            base_url=BASE_URL,
            version="2.0",
        )
        service = self.make(files)
        self.addAsyncCleanup(service.aclose)
        await service._reconcile()
        await self.settle()
        self.assertEqual((files.app_dir / PROGRAM).read_bytes(), b"new exe")
        self.assertEqual(len(self.processes), 2)
        # Its own data stayed.
        self.assertTrue((files.data_dir / "config.xml").is_file())


class LogTests(ServiceCase):
    async def test_the_logs_name_no_key_address_port_or_path(self) -> None:
        with self.assertLogs(LOGGER, level=logging.DEBUG) as logged:
            await self.service._reconcile()
            await self.settle()
            self.processes[0].finish(1)
            await self.settle()
            self.spawn_error = refused_by_windows()
            self.clock.now += 10
            await self.service._reconcile()
        local = read_local_config(self.service.config_path)
        assert local is not None
        text = "\n".join(record.getMessage() for record in logged.records)
        for secret in (local.api_key, local.base_url, "127.0.0.1", self.tmp.name, "51234"):
            self.assertNotIn(secret, text)


def tcp_row(address: bytes, port: int, pid: int) -> bytes:
    """One MIB_TCPROW_OWNER_PID: state, local address, local port (network order), remote address, port, pid."""
    return struct.pack("<I4sIIII", 2, address, socket.htons(port), 0, 0, pid)


def tcp_table(*rows: bytes) -> bytes:
    return struct.pack("<I", len(rows)) + b"".join(rows)


LOOPBACK = bytes([127, 0, 0, 1])
EVERYWHERE = bytes(4)
OUTSIDE = bytes([192, 168, 1, 5])


class WhoHoldsThePortTests(unittest.TestCase):
    """Whether Prowlarr's own process holds the port its address names (and nothing else does)."""

    def test_the_windows_table_is_read(self) -> None:
        table = tcp_table(tcp_row(LOOPBACK, 51234, 4242), tcp_row(EVERYWHERE, 80, 4))
        self.assertEqual(module._parse_tcp_table(table), [("127.0.0.1", 51234, 4242), ("0.0.0.0", 80, 4)])
        self.assertEqual(module._parse_tcp_table(b""), [])
        self.assertEqual(module._parse_tcp_table(tcp_table(tcp_row(LOOPBACK, 1, 1))[:-3]), [])  # cut short

    def test_ours_alone_is_ours(self) -> None:
        rows = [("127.0.0.1", 51234, 4242), ("0.0.0.0", 80, 4)]
        self.assertIs(module._held_by(rows, 4242, 51234), True)
        self.assertIs(module._held_by(rows, 4243, 51234), False)  # someone else's
        self.assertIs(module._held_by(rows, 4242, 51235), False)  # nobody listens there
        # Anything else on the same port, even on every address, is a reason to say no.
        both = [*rows, ("0.0.0.0", 51234, 999)]
        self.assertIs(module._held_by(both, 4242, 51234), False)
        elsewhere = [*rows, ("192.168.1.5", 51234, 999)]  # another address can't take its connections
        self.assertIs(module._held_by(elsewhere, 4242, 51234), True)

    def test_linux_looks_at_the_socket_files(self) -> None:
        net = (
            "  sl  local_address rem_address   st tx_queue rx_queue tr tm->when retrnsmt   uid  timeout inode\n"
            "   0: 0100007F:C822 00000000:0000 0A 00000000:00000000 00:00000000 00000000  1000        0 7001 1 0\n"
            "   1: 00000000:0050 00000000:0000 0A 00000000:00000000 00:00000000 00000000     0        0 7002 1 0\n"
            "   2: 0100007F:C822 0100007F:9999 01 00000000:00000000 00:00000000 00000000  1000        0 7003 1 0\n"
        )
        mine = {"7001"}
        self.assertIs(module._socket_held_by(net, mine, 0xC822), True)
        self.assertIs(module._socket_held_by(net, {"7009"}, 0xC822), False)
        self.assertIs(module._socket_held_by(net, mine, 80), False)  # 7002 isn't in its files
        self.assertIs(module._socket_held_by(net, mine, 9999), False)  # nothing listens there

    def test_linux_says_no_for_a_process_that_is_gone(self) -> None:
        net = (
            "  sl  local_address rem_address   st tx_queue rx_queue tr tm->when retrnsmt   uid  timeout inode\n"
            "   0: 0100007F:C822 00000000:0000 0A 00000000:00000000 00:00000000 00000000  1000        0 7001 1 0\n"
        )
        gone = mock.patch.object(os, "listdir", side_effect=FileNotFoundError)
        with mock.patch.object(sys, "platform", "linux"):
            with gone, mock.patch.object(Path, "read_text", return_value=net):
                self.assertIs(module.owns_port(4242, 0xC822), False)  # as Windows' table says
            with gone, mock.patch.object(Path, "read_text", side_effect=FileNotFoundError):
                self.assertIs(module.owns_port(4242, 0xC822), None)  # no /proc: can't say
            refused = mock.patch.object(os, "listdir", side_effect=PermissionError)
            with refused, mock.patch.object(Path, "read_text", return_value=net):
                self.assertIs(module.owns_port(4242, 0xC822), None)  # not ours to look into

    def test_a_real_listener_is_found_through_the_system(self) -> None:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as listener:
            listener.bind(("127.0.0.1", 0))
            listener.listen()
            port = listener.getsockname()[1]
            self.assertIs(module.owns_port(os.getpid(), port), True)
            # Another running program of ours, then the same one after it ended: neither holds it.
            other = subprocess.Popen([sys.executable, "-I", "-c", "input()"], stdin=subprocess.PIPE)
            try:
                self.assertIs(module.owns_port(other.pid, port), False)
            finally:
                other.communicate(b"\n", timeout=30)
            self.assertIs(module.owns_port(other.pid, port), False)
        self.assertIs(module.owns_port(os.getpid(), port), False)  # closed again


class StoreChoiceTests(unittest.IsolatedAsyncioTestCase):
    async def test_install_ps1_stores_whether_this_pc_brings_its_own(self) -> None:
        from app.database import Database

        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            paths = AppPaths(Path(tmp))
            self.assertEqual(await module.store_choice(paths, False), 0)
            database = await Database.open(paths.database)
            try:
                settings = await SettingsService.load(database.settings)
                self.assertFalse(settings.current.prowlarr_builtin)
            finally:
                await database.close()
            self.assertEqual(await module.store_choice(paths, True), 0)
            database = await Database.open(paths.database)
            try:
                settings = await SettingsService.load(database.settings)
                self.assertTrue(settings.current.prowlarr_builtin)
            finally:
                await database.close()


class JobTests(unittest.TestCase):
    @WINDOWS_ONLY
    def test_a_program_in_the_job_ends_with_it(self) -> None:
        process = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
        self.addCleanup(process.kill)
        job = EndWithUs()
        self.assertTrue(job.add(process.pid))
        self.assertIsNone(process.poll())
        job.close()
        self.assertIsNotNone(process.wait(timeout=10))

    def test_away_from_windows_nothing_is_done(self) -> None:
        with mock.patch("app.services.process_job.sys.platform", "linux"):
            self.assertFalse(EndWithUs().add(1234))


if __name__ == "__main__":
    unittest.main()
