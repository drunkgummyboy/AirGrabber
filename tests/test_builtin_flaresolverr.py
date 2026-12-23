"""AirGrabber's own FlareSolverr (app/services/builtin_flaresolverr.py): which build is pinned, how it is
fetched (never for real: a fake release over httpx.MockTransport), and when it runs, with a fake process,
fake port checks and a fake clock. Nothing here downloads FlareSolverr or starts a program."""

from __future__ import annotations

import asyncio
import hashlib
import logging
import os
import re
import tempfile
import unittest
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Any
from unittest import mock

import httpx

from app.config import AppPaths
from app.database import SettingsRepository
from app.models import Settings
from app.services import builtin_flaresolverr as module
from app.services.builtin_flaresolverr import (
    ASSETS,
    FLARESOLVERR_VERSION,
    BuiltInFlareSolverr,
    FlareStatus,
    flaresolverr_files,
    flaresolverr_folder,
    system_key,
)
from app.services.builtin_prowlarr import Asset, ProwlarrError, ProwlarrFiles
from app.services.settings import SettingsService
from tests.test_builtin_prowlarr import FakeClock, FakeJob, FakeProcess, refused_by_windows, zip_bytes

LOGGER = "app.services.builtin_flaresolverr"
PROGRAM = "flaresolverr.exe"
BASE_URL = "https://downloads.example.test/release/"
ASSET_NAME = "flaresolverr_windows_x64.zip"
READY_BODY = {"msg": "FlareSolverr is ready!", "version": "3.5.2", "userAgent": "Mozilla/5.0"}


def fake_release() -> tuple[bytes, Asset]:
    data = zip_bytes({PROGRAM: b"exe", "_internal/lib.dll": b"dll"}, top="flaresolverr")
    return data, Asset(ASSET_NAME, hashlib.sha256(data).hexdigest(), 1, PROGRAM, size=len(data))


class PinTests(unittest.TestCase):
    def test_every_build_is_pinned_with_a_checksum_and_a_size(self) -> None:
        self.assertEqual(set(ASSETS), {"windows-x64", "linux-x64"})  # the project has no arm64 build
        for key, asset in ASSETS.items():
            with self.subTest(key):
                self.assertRegex(asset.sha256, r"^[0-9a-f]{64}$")
                self.assertGreater(asset.size, 100 * 1024 * 1024)
                self.assertTrue(asset.name.startswith("flaresolverr_"))
        self.assertEqual(ASSETS["windows-x64"].executable, "flaresolverr.exe")
        self.assertEqual(ASSETS["linux-x64"].executable, "flaresolverr")
        self.assertEqual(ASSETS["windows-x64"].size, 378_135_875)
        self.assertEqual(ASSETS["linux-x64"].size, 262_840_948)

    def test_the_release_is_fetched_from_the_projects_own_github_release(self) -> None:
        self.assertEqual(FLARESOLVERR_VERSION, "3.5.2")
        self.assertTrue(
            module.RELEASE_URL.startswith("https://github.com/FlareSolverr/FlareSolverr/releases/download/v3.5.2/")
        )

    def test_only_x64_has_a_build(self) -> None:
        self.assertEqual(system_key(windows=True, machine="AMD64"), "windows-x64")
        self.assertEqual(system_key(windows=False, machine="x86_64"), "linux-x64")
        for windows, machine in ((True, "ARM64"), (True, "x86"), (False, "aarch64"), (False, "armv7l")):
            with self.subTest(windows=windows, machine=machine):
                self.assertIsNone(system_key(windows=windows, machine=machine))

    def test_the_folder_is_under_the_data_folder(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            paths = AppPaths(Path(tmp))
            self.assertEqual(paths.flaresolverr, Path(tmp) / "flaresolverr")
            self.assertEqual(flaresolverr_folder(paths).name, "flaresolverr")


class FilesCase(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.data, self.asset = fake_release()
        self.requests: list[httpx.Request] = []
        self.served = self.data
        self.http = httpx.AsyncClient(transport=httpx.MockTransport(self.serve))
        self.addAsyncCleanup(self.http.aclose)
        self.paths = AppPaths(Path(self.tmp.name))
        self.answering = True
        self.fail_download = False
        self.hold_download: asyncio.Event | None = None  # a download waits until the test lets it go

    async def serve(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        if request.url.path == "/":  # FlareSolverr's own "ready" answer
            if not self.answering:
                raise httpx.ConnectError("refused")
            return httpx.Response(200, json=READY_BODY)
        if request.url.path.endswith("/" + ASSET_NAME):
            if self.hold_download is not None:
                await self.hold_download.wait()
            if self.fail_download:
                return httpx.Response(500)
            return httpx.Response(200, content=self.served)
        return httpx.Response(404)

    @property
    def downloads(self) -> int:
        return sum(1 for request in self.requests if request.url.path.endswith(ASSET_NAME))

    def files(self, asset: Asset | None = None) -> ProwlarrFiles:
        return flaresolverr_files(
            flaresolverr_folder(self.paths),
            self.http,
            key="windows-x64",
            assets={"windows-x64": asset or self.asset},
            base_url=BASE_URL,
        )


class FilesTests(FilesCase):
    async def test_it_is_fetched_checked_unpacked_and_counted_in_bytes(self) -> None:
        files = self.files()
        seen: list[tuple[int, int]] = []
        files.on_bytes = lambda done, total: seen.append((done, total))
        self.assertTrue(await files.ensure())
        self.assertTrue(files.present())
        executable = files.executable()
        assert executable is not None
        self.assertEqual(executable.read_bytes(), b"exe")
        self.assertEqual(seen[-1], (len(self.data), len(self.data)))
        self.assertFalse(await files.ensure())  # there already: not fetched again
        self.assertEqual(self.downloads, 1)

    async def test_a_download_bigger_than_the_pinned_size_is_cut_off(self) -> None:
        self.served = self.data + b"x" * 1000
        files = self.files()
        with self.assertRaises(ProwlarrError):
            await files.ensure()
        self.assertFalse(files.present())
        self.assertEqual([p.name for p in flaresolverr_folder(self.paths).iterdir()], [])

    async def test_a_file_with_another_checksum_is_refused_and_leaves_nothing(self) -> None:
        other = Asset(ASSET_NAME, "0" * 64, 1, PROGRAM, size=len(self.data))
        files = self.files(other)
        with self.assertRaises(ProwlarrError):
            await files.ensure()
        self.assertFalse(files.present())

    async def test_the_log_names_the_program_it_is_about(self) -> None:
        with self.assertLogs("app.services.builtin_prowlarr", logging.INFO) as logs:
            await self.files().ensure()
        self.assertTrue(any("FlareSolverr fetched" in line for line in logs.output))
        self.assertFalse(any("Prowlarr" in line for line in logs.output))


class ServiceCase(FilesCase):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        self.settings = SettingsService(mock.Mock(spec=SettingsRepository), Settings())
        self.clock = FakeClock()
        self.processes: list[FakeProcess] = []
        self.started: list[tuple[Sequence[str], Path, Mapping[str, str]]] = []
        self.spawn_error: OSError | None = None
        self.job = FakeJob()
        self.readied: list[str] = []
        self.ready_answers: list[bool | None] = []
        self.removals = 0
        self.removal_answers: list[bool] = []
        self.own_prowlarr = True
        self.naps: list[float] = []
        self.owner_of: Callable[[int, int], bool | None] = lambda _pid, _port: True
        self.taken: set[int] = set()
        self.next_ports: list[int] = []
        self.tree_kills: list[int] = []
        self.reaped: list[tuple[Path, Path]] = []
        patch = mock.patch("app.power.on_battery", return_value=False)
        self.battery = patch.start()
        self.addCleanup(patch.stop)
        self.service = self.make()
        self.addAsyncCleanup(self.service.aclose)

    async def spawn(self, args: Sequence[str], cwd: Path, env: Mapping[str, str]) -> FakeProcess:
        self.started.append((args, cwd, env))
        if self.spawn_error is not None:
            raise self.spawn_error
        process = FakeProcess(7000 + len(self.processes))
        self.processes.append(process)
        return process

    async def ready(self, url: str) -> bool | None:
        self.readied.append(url)
        return self.ready_answers.pop(0) if self.ready_answers else None

    async def removed(self) -> bool:
        self.removals += 1
        return self.removal_answers.pop(0) if self.removal_answers else True

    async def nap(self, seconds: float) -> None:
        self.naps.append(seconds)
        await asyncio.sleep(0)

    async def end_tree(self, pid: int) -> None:
        self.tree_kills.append(pid)

    def reap(self, pidfile: Path, program_dir: Path) -> bool:
        self.reaped.append((pidfile, program_dir))
        return False

    def pick(self) -> int:
        return self.next_ports.pop(0) if self.next_ports else 51888

    def make(self, files: ProwlarrFiles | None = None) -> BuiltInFlareSolverr:
        return BuiltInFlareSolverr(
            self.paths,
            self.settings,
            self.http,
            ready=self.ready,
            removed=self.removed,
            own_prowlarr=lambda: self.own_prowlarr,
            files=files or self.files(),
            spawn=self.spawn,
            job=self.job,
            sleep=self.nap,
            clock=self.clock,
            free=lambda port: port not in self.taken,
            pick=self.pick,
            owns=lambda pid, port: self.owner_of(pid, port),
            reap=self.reap,
            kill_tree=self.end_tree,
        )

    async def settle(self) -> None:
        for _ in range(40):
            await asyncio.sleep(0)

    async def switch_on(self, **more: Any) -> None:
        await self.settings.update(flaresolverr_on=True, **more)

    async def run_until(self, state: str) -> None:
        for _ in range(100):
            await self.service._reconcile()
            await self.settle()
            if self.service.status().state == state:
                return
            await asyncio.sleep(0.005)
        self.fail(f"never {state}: {self.service.status()}")


class ServiceTests(ServiceCase):
    async def test_it_is_off_until_switched_on_and_fetches_nothing(self) -> None:
        await self.service._reconcile()
        self.assertEqual(self.service.status(), FlareStatus("off", megabytes=1))
        self.assertEqual(self.downloads, 0)
        self.assertEqual(self.started, [])

    async def test_switched_on_it_is_fetched_started_on_loopback_and_the_setup_runs_once_it_answers(self) -> None:
        await self.switch_on()
        await self.run_until("running")
        self.assertEqual(self.downloads, 1)
        args, cwd, env = self.started[0]
        program = flaresolverr_folder(self.paths) / "app" / PROGRAM
        self.assertEqual(list(args), [str(program)])
        self.assertEqual(cwd, program.parent)
        self.assertEqual(env["HOST"], "127.0.0.1")
        self.assertEqual(env["PORT"], "51888")
        self.assertEqual(env["HEADLESS"], "true")
        self.assertEqual(env["LANG"], "en_US")  # Cloudflare's check in English: FlareSolverr only knows those titles
        self.assertEqual(self.job.pids, [self.processes[0].pid])
        self.assertEqual(self.readied, ["http://127.0.0.1:51888"])
        self.assertEqual(self.service.url, "http://127.0.0.1:51888")
        self.assertEqual(self.reaped, [(flaresolverr_folder(self.paths) / "flaresolverr.pid", program.parent)])

    async def test_its_browser_speaks_english_whatever_windows_speaks(self) -> None:
        with mock.patch.dict(os.environ, {"LANG": "nl_NL"}):
            await self.switch_on()
            await self.run_until("running")
        self.assertEqual(self.started[0][2]["LANG"], "en_US")

    async def test_the_setup_looks_again_each_day_while_it_runs_and_not_in_between(self) -> None:
        self.assertEqual(module.RECHECK_S, 24 * 3600)
        await self.switch_on()
        await self.run_until("running")
        await self.settle()
        self.assertEqual(len(self.readied), 1)
        self.service._recheck.set()  # a day has passed
        await self.settle()
        self.assertEqual(self.readied, ["http://127.0.0.1:51888"] * 2)
        await self.settle()
        self.assertEqual(len(self.readied), 2)

    async def test_the_daily_look_ends_with_the_program(self) -> None:
        await self.switch_on()
        await self.run_until("running")
        await self.service._stop_process()
        self.service._recheck.set()
        await self.settle()
        self.assertEqual(len(self.readied), 1)

    async def test_while_it_runs_nothing_starts_again(self) -> None:
        await self.switch_on()
        await self.run_until("running")
        await self.service._reconcile()
        await self.service._reconcile()
        self.assertEqual(len(self.started), 1)
        self.assertEqual(self.downloads, 1)

    async def test_the_download_is_told_in_bytes(self) -> None:
        await self.switch_on()
        states: list[FlareStatus] = []
        self.service.subscribe(lambda: states.append(self.service.status()))
        await self.run_until("running")
        downloading = [s for s in states if s.state == "downloading"]
        self.assertTrue(downloading)
        self.assertEqual(downloading[-1].total, len(self.data))
        self.assertLessEqual(downloading[-1].done, downloading[-1].total)
        self.assertEqual(self.service.status().done, 0)

    async def test_it_waits_while_the_port_check_cannot_be_made(self) -> None:
        self.owner_of = lambda _pid, _port: None
        await self.switch_on()
        for _ in range(5):
            await self.service._reconcile()
            await self.settle()
        self.assertEqual(self.service.status().state, "starting")
        self.assertEqual(self.readied, [])
        self.assertIsNone(self.service.url)

    async def test_a_program_that_took_the_port_first_is_not_trusted(self) -> None:
        self.owner_of = lambda pid, _port: pid != 7000  # the first start's port is held by something else
        self.next_ports = [51001, 51002]
        await self.switch_on()
        await self.run_until("running")
        self.assertTrue(self.processes[0].terminated)
        self.assertIn(7000, self.tree_kills)
        self.assertEqual(self.started[1][2]["PORT"], "51002")  # not the same port again
        self.assertEqual(self.readied, ["http://127.0.0.1:51002"])

    async def test_a_fetch_that_fails_says_so_and_is_tried_again_later(self) -> None:
        self.fail_download = True
        await self.switch_on()
        await self.service._reconcile()
        status = self.service.status()
        self.assertEqual(status.state, "failed")
        self.assertTrue(status.problem)
        self.assertNotIn("example.test", status.problem)
        await self.service._reconcile()  # not at once
        self.assertEqual(self.downloads, 1)
        self.clock.now += module.FETCH_RETRY_S + 1
        self.fail_download = False
        await self.run_until("running")
        self.assertEqual(self.downloads, 2)

    async def test_a_program_that_stops_is_started_again_after_a_pause(self) -> None:
        await self.switch_on()
        await self.run_until("running")
        self.processes[0].finish(1)
        await self.settle()
        self.assertEqual(self.service.status().state, "failed")
        self.assertIsNone(self.service.url)
        await self.service._reconcile()
        self.assertEqual(len(self.started), 1)  # the pause isn't over
        self.clock.now += module.RETRY_S[0] + 1
        await self.run_until("running")
        self.assertEqual(len(self.started), 2)

    async def test_windows_application_control_is_a_plain_failure(self) -> None:
        self.spawn_error = refused_by_windows()
        await self.switch_on()
        await self.run_until("failed")
        self.assertIn("Smart App Control", self.service.status().problem)

    async def test_the_battery_waits_for_the_charger(self) -> None:
        self.battery.return_value = True
        await self.switch_on()
        await self.service._reconcile()
        self.assertEqual(self.downloads, 0)
        status = self.service.status()
        self.assertEqual(status.state, "downloading")
        self.assertIn("plugged in", status.problem)

    async def test_the_setup_that_is_not_finished_is_asked_again(self) -> None:
        self.ready_answers = [False, True]
        await self.switch_on()
        await self.run_until("running")
        await self.settle()
        self.assertEqual(len(self.readied), 2)
        self.assertTrue(self.naps)

    async def test_a_setup_that_fails_does_not_stop_it(self) -> None:
        async def broken(url: str) -> bool | None:
            raise RuntimeError("boom")

        service = BuiltInFlareSolverr(
            self.paths,
            self.settings,
            self.http,
            ready=broken,
            files=self.files(),
            spawn=self.spawn,
            job=self.job,
            sleep=self.nap,
            clock=self.clock,
            free=lambda _port: True,
            pick=self.pick,
            owns=lambda _pid, _port: True,
            reap=self.reap,
            kill_tree=self.end_tree,
        )
        self.addAsyncCleanup(service.aclose)
        await self.switch_on()
        for _ in range(10):
            await service._reconcile()
            await self.settle()
        self.assertEqual(service.status().state, "running")

    async def test_closing_ends_it_with_its_browser(self) -> None:
        await self.switch_on()
        await self.run_until("running")
        await self.service.aclose()
        self.assertTrue(self.processes[0].terminated)
        self.assertEqual(self.tree_kills, [7000])
        self.assertTrue(self.job.closed)
        self.assertFalse((flaresolverr_folder(self.paths) / "flaresolverr.pid").exists())


class AvailabilityTests(ServiceCase):
    async def test_a_system_without_a_build_says_why_even_when_off(self) -> None:
        service = BuiltInFlareSolverr(
            self.paths,
            self.settings,
            self.http,
            files=flaresolverr_files(flaresolverr_folder(self.paths), self.http, key=None),
            spawn=self.spawn,
        )
        await service._reconcile()
        status = service.status()
        self.assertEqual(status.state, "not_available")
        self.assertTrue(status.problem)
        self.assertFalse(await service.switch(True))
        self.assertFalse(self.settings.current.flaresolverr_on)

    async def test_in_the_docker_image_it_is_never_offered(self) -> None:
        with mock.patch("app.services.builtin_flaresolverr.in_image", return_value=True):
            await self.service._reconcile()
            status = self.service.status()
            self.assertEqual(status.state, "not_available")
            self.assertIn("Docker image", status.problem)
            self.assertFalse(await self.service.switch(True))
            self.assertFalse(self.settings.current.flaresolverr_on)
            await self.settings.update(flaresolverr_on=True)  # a stored choice from another system
            await self.service._reconcile()
            self.assertEqual(self.downloads, 0)
            self.assertEqual(self.started, [])

    async def test_another_prowlarr_than_ours_leaves_it_greyed_out_with_the_reason(self) -> None:
        self.own_prowlarr = False
        await self.switch_on()
        await self.service._reconcile()
        status = self.service.status()
        self.assertEqual(status.state, "not_available")
        self.assertIn("own Prowlarr", status.problem)
        self.assertEqual(self.downloads, 0)
        self.assertEqual(self.started, [])
        self.assertFalse(await self.service.switch(True))

    async def test_a_pc_that_only_passes_the_work_on_runs_nothing(self) -> None:
        await self.switch_on(client_only=True)
        await self.service._reconcile()
        self.assertEqual(self.service.status().state, "not_available")
        self.assertEqual(self.downloads, 0)

    async def test_the_prowlarr_turning_foreign_stops_it_but_keeps_the_choice(self) -> None:
        await self.switch_on()
        await self.run_until("running")
        self.own_prowlarr = False
        await self.service._reconcile()
        self.assertEqual(self.service.status().state, "not_available")
        self.assertTrue(self.processes[0].terminated)
        self.assertTrue(self.settings.current.flaresolverr_on)
        self.assertTrue(flaresolverr_folder(self.paths).exists())  # nothing deleted: it may come back


class SwitchingOffTests(ServiceCase):
    async def test_switch_stores_the_choice_and_wakes_the_loop(self) -> None:
        self.assertTrue(await self.service.switch(True))
        self.assertTrue(self.settings.current.flaresolverr_on)
        self.assertTrue(self.service._wake.is_set())

    async def test_off_ends_it_takes_out_what_is_in_prowlarr_and_deletes_the_download(self) -> None:
        await self.switch_on()
        await self.run_until("running")
        await self.settings.update(flaresolverr_seeded_set=1)  # the Prowlarr holds our proxy and sites
        self.assertTrue(await self.service.switch(False))
        await self.service._reconcile()
        self.assertTrue(self.processes[0].terminated)
        self.assertEqual(self.tree_kills, [7000])
        self.assertEqual(self.removals, 1)
        self.assertEqual(self.settings.current.flaresolverr_seeded_set, 0)
        self.assertFalse(flaresolverr_folder(self.paths).exists())
        self.assertEqual(self.service.status().state, "off")
        await self.service._reconcile()
        self.assertEqual(self.removals, 1)  # once done, never again

    async def test_off_without_anything_in_prowlarr_asks_it_nothing(self) -> None:
        await self.switch_on()
        await self.run_until("running")
        await self.service.switch(False)
        await self.service._reconcile()
        self.assertEqual(self.removals, 0)
        self.assertFalse(flaresolverr_folder(self.paths).exists())

    async def test_a_prowlarr_that_cannot_be_reached_is_asked_again_later_but_the_files_go(self) -> None:
        await self.switch_on()
        await self.run_until("running")
        await self.settings.update(flaresolverr_seeded_set=1)
        self.removal_answers = [False, True]
        await self.service.switch(False)
        await self.service._reconcile()
        self.assertEqual(self.removals, 1)
        self.assertEqual(self.settings.current.flaresolverr_seeded_set, 1)  # still to do
        self.assertFalse(flaresolverr_folder(self.paths).exists())  # the 380 MB went all the same
        await self.service._reconcile()
        self.assertEqual(self.removals, 1)  # not on every poll
        self.clock.now += module.CLEAN_RETRY_S + 1
        await self.service._reconcile()
        self.assertEqual(self.removals, 2)
        self.assertEqual(self.settings.current.flaresolverr_seeded_set, 0)

    async def test_off_while_prowlarr_is_foreign_leaves_nothing_to_take_out(self) -> None:
        await self.settings.update(flaresolverr_seeded_set=1)
        self.own_prowlarr = False
        self.removal_answers = [True]
        await self.service._reconcile()
        self.assertEqual(self.removals, 1)  # the hook says there is nothing of ours to remove: done
        self.assertEqual(self.settings.current.flaresolverr_seeded_set, 0)

    async def test_switching_off_during_the_download_stops_it_and_leaves_nothing(self) -> None:
        self.hold_download = asyncio.Event()
        await self.switch_on()
        loop = asyncio.ensure_future(self.service._reconcile())
        for _ in range(50):
            await asyncio.sleep(0.005)
            if self.service.status().state == "downloading":
                break
        self.assertEqual(self.service.status().state, "downloading")
        await self.service.switch(False)
        await asyncio.wait_for(loop, 5)
        await self.service._reconcile()
        self.assertEqual(self.service.status().state, "off")
        self.assertFalse(flaresolverr_folder(self.paths).exists())
        self.assertEqual(self.started, [])

    async def test_switching_on_again_fetches_it_again(self) -> None:
        await self.switch_on()
        await self.run_until("running")
        await self.service.switch(False)
        await self.service._reconcile()
        await self.service.switch(True)
        await self.run_until("running")
        self.assertEqual(self.downloads, 2)


class LogTests(ServiceCase):
    async def test_logs_name_states_never_a_port_a_path_or_an_address(self) -> None:
        with self.assertLogs(LOGGER, logging.DEBUG) as logs:
            await self.switch_on()
            await self.run_until("running")
            self.processes[0].finish(3)
            await self.settle()
            await self.service.switch(False)
            await self.service._reconcile()
            logging.getLogger(LOGGER).info("end")  # assertLogs needs one line at least
        text = "\n".join(logs.output)
        self.assertNotIn("51888", text)
        self.assertNotIn(self.tmp.name, text)
        self.assertNotIn("127.0.0.1", text)
        self.assertNotIn("example.test", text)
        self.assertFalse(re.search(r"https?://", text))
