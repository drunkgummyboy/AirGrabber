"""Use it away from home: the service that runs the helper, its protocol and its fetch, over fakes
(a fake helper process, a fake fetch, MockTransport); never the real helper, Tailscale or a sign-in."""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import os
import sys
import tempfile
import unittest
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Any
from unittest import mock

import httpx

from app.config import AppPaths
from app.database import Database
from app.services import SettingsService
from app.services.away import helper as helper_module
from app.services.away import service as service_module
from app.services.away.helper import ASSETS, HelperError, HelperFetcher, system_key
from app.services.away.protocol import command, parse_event
from app.services.away.service import AwayService

URL = "https://login.example.test/a/SECRETLINK"
ADDRESS = "100.101.102.103"
NAME = "Sam Jansen"


class FakeWriter:
    def __init__(self, process: FakeProcess) -> None:
        self._process = process

    def write(self, data: bytes) -> None:
        sent = json.loads(data)["cmd"]
        self._process.sent.append(sent)
        if sent == "stop":
            asyncio.get_running_loop().call_soon(self._process.finish, 0)

    async def drain(self) -> None:
        pass

    def close(self) -> None:
        pass


class FakeProcess:
    """The helper as the service sees it: the test says what it says."""

    def __init__(self, args: Sequence[str], env: Mapping[str, str]) -> None:
        self.args = list(args)
        self.env = dict(env)
        self.stdout: Any = asyncio.StreamReader()
        self.stdin: Any = FakeWriter(self)
        self.sent: list[str] = []
        self._code: int | None = None
        self._done = asyncio.Event()

    @property
    def returncode(self) -> int | None:
        return self._code

    async def wait(self) -> int:
        await self._done.wait()
        assert self._code is not None
        return self._code

    def kill(self) -> None:
        self.finish(-9)

    def say(self, **event: Any) -> None:
        self.stdout.feed_data(json.dumps(event).encode() + b"\n")

    def finish(self, code: int = 0) -> None:
        if self._code is None:
            self._code = code
            self.stdout.feed_eof()
            self._done.set()


class FakeFetcher:
    def __init__(self) -> None:
        self.problem: str | None = None
        self.calls = 0

    async def ensure(self, on_progress: Callable[[float], None] = lambda _f: None) -> Path:
        self.calls += 1
        on_progress(0.5)
        if self.problem is not None:
            raise HelperError(self.problem)
        return Path("airgrab-away-test.exe")


class FakeApp:
    """Tailscale's own app, as the fallback sees it (never winget, never the firewall)."""

    def __init__(self) -> None:
        self.is_possible = True
        self.is_installed = False
        self.hosts: tuple[str, ...] = ()
        self.install_problem: str | None = None
        self.rule_problem: str | None = None
        self.installs = 0
        self.rules: list[list[int]] = []
        self.removals = 0
        self.remove_problem: str | None = None
        self.gate: asyncio.Event | None = None  # holds the install while a test looks

    def possible(self) -> bool:
        return self.is_possible

    def installed(self) -> bool:
        return self.is_installed

    async def addresses(self) -> tuple[str, ...]:
        return self.hosts if self.is_installed else ()

    async def install(self) -> str | None:
        self.installs += 1
        if self.gate is not None:
            await self.gate.wait()
        if self.install_problem is None:
            self.is_installed = True
        return self.install_problem

    async def allow_ports(self, ports: Any) -> str | None:
        self.rules.append(list(ports))
        return self.rule_problem

    async def remove_rule(self) -> str | None:
        self.removals += 1
        return self.remove_problem


class AwayCase(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.paths = AppPaths(root=Path(self.tmp.name))
        self.db = await Database.open(self.paths.database)
        self.addAsyncCleanup(self.db.close)
        self.settings = await SettingsService.load(self.db.settings)
        await self.settings.update(phone_pc_id="abcdef0123456789")
        self.http = httpx.AsyncClient()
        self.addAsyncCleanup(self.http.aclose)
        self.ports: dict[int, int] | None = {58760: 41001}
        self.processes: list[FakeProcess] = []
        self.spawn_error: OSError | None = None
        self.changes = 0
        self.now = 1000.0
        self.fetcher = FakeFetcher()
        self.app = FakeApp()
        patch = mock.patch.object(service_module, "available", return_value=True)
        patch.start()
        self.addCleanup(patch.stop)
        self.away = AwayService(
            self.settings,
            self.paths,
            self.http,
            ingress=self.ingress,
            changed=self._changed,
            spawn=self.spawn,
            fetcher=self.fetcher,  # type: ignore[arg-type]
            app=self.app,  # type: ignore[arg-type]
            key="windows-amd64",
            poll_s=0.02,
            clock=lambda: self.now,
        )
        self.task = asyncio.create_task(self.away.run())
        self.addAsyncCleanup(self._stop)

    async def _stop(self) -> None:
        await self.away.aclose()
        await asyncio.gather(self.task, return_exceptions=True)

    def _changed(self) -> None:
        self.changes += 1

    async def ingress(self) -> dict[int, int] | None:
        return self.ports

    async def spawn(self, args: Sequence[str], env: Mapping[str, str]) -> FakeProcess:
        if self.spawn_error is not None:
            raise self.spawn_error
        process = FakeProcess(args, env)
        self.processes.append(process)
        return process

    async def until(self, check: Callable[[], bool], what: str = "") -> None:
        for _ in range(300):
            if check():
                return
            await asyncio.sleep(0.01)
        self.fail(f"never happened: {what}")

    async def state_is(self, state: str) -> None:
        await self.until(lambda: self.away.status().state == state, state)

    async def switch_on(self) -> FakeProcess:
        await self.away.switch(True)
        await self.until(lambda: bool(self.processes), "the helper was started")
        return self.processes[-1]

    async def running(self) -> FakeProcess:
        process = await self.switch_on()
        process.say(event="ready")
        process.say(event="running", ips=["fd7a:115c:a1e0::1", ADDRESS], name=NAME, expires=1_800_000_000)
        await self.state_is("running")
        await self.until(lambda: self.settings.current.away_signed_in, "signed in")
        await asyncio.sleep(0.05)  # what it told is told
        return process


class StateTests(AwayCase):
    async def test_it_is_off_until_switched_on(self) -> None:
        await asyncio.sleep(0.1)
        self.assertEqual(self.away.status().state, "off")
        self.assertEqual(self.processes, [])
        self.assertEqual(self.fetcher.calls, 0)

    async def test_without_the_phone_connection_it_waits_and_says_so(self) -> None:
        self.ports = None
        await self.away.switch(True)
        await self.state_is("needs_phone_connection")
        self.assertTrue(self.away.status().problem)
        self.assertEqual(self.processes, [])
        self.ports = {58760: 41001}  # the phone connection comes on: it goes on by itself
        self.away.kick()
        await self.until(lambda: bool(self.processes), "started")

    async def test_nothing_is_offered_where_there_is_no_helper(self) -> None:
        with mock.patch.object(service_module, "available", return_value=False):
            await self.away.switch(True)
            await self.state_is("unavailable")
            self.assertTrue(self.away.status().problem)
            self.assertEqual(self.processes, [])

    async def test_a_server_that_moved_to_another_pc_does_nothing(self) -> None:
        await self.settings.update(client_only=True)
        await self.away.switch(True)
        await asyncio.sleep(0.1)
        self.assertEqual((self.away.status().state, self.processes), ("off", []))

    async def test_the_helper_is_fetched_then_started_with_its_doors_and_no_logs(self) -> None:
        process = await self.switch_on()
        self.assertEqual(self.fetcher.calls, 1)
        self.assertEqual(process.args[0], "airgrab-away-test.exe")
        self.assertEqual(process.args[process.args.index("--hostname") + 1], "airgrabber-abcdef")
        self.assertEqual(process.args[process.args.index("--forward") + 1], "58760=127.0.0.1:41001")
        self.assertTrue(process.args[process.args.index("--dir") + 1].endswith("state"))
        self.assertEqual(process.env["TS_NO_LOGS_NO_SUPPORT"], "1")

    async def test_a_fetch_that_fails_says_so_and_tries_again_later(self) -> None:
        self.fetcher.problem = "Couldn't get it."
        await self.away.switch(True)
        await self.state_is("failed")
        self.assertEqual(self.away.status().problem, "Couldn't get it.")
        self.assertEqual(self.processes, [])
        self.fetcher.problem = None
        self.now += 10  # the pause is over
        self.away.kick()
        await self.until(lambda: bool(self.processes), "started on the second try")

    async def test_windows_refusing_the_helper_is_blocked_and_not_retried_at_once(self) -> None:
        error = OSError("blocked")
        setattr(error, "winerror", 4551)
        self.spawn_error = error
        await self.away.switch(True)
        await self.state_is("blocked")
        self.assertTrue(self.away.status().problem)
        self.spawn_error = None
        self.now += 60
        self.away.kick()
        await asyncio.sleep(0.1)
        self.assertEqual(self.processes, [])
        self.now += 3600
        self.away.kick()
        await self.until(lambda: bool(self.processes), "tried again after an hour")


class SignInTests(AwayCase):
    async def test_a_first_sign_in_shows_the_link_then_runs(self) -> None:
        process = await self.switch_on()
        process.say(event="ready")
        process.say(event="state", state="needs_login")
        process.say(event="login_url", url=URL)
        await self.state_is("needs_login")
        await self.until(lambda: self.away.status().login_url == URL, "link")
        self.assertIn("login", process.sent)  # the helper was asked for the link
        self.assertFalse(self.away.status().signed_in)
        process.say(event="running", ips=[ADDRESS], name=NAME, expires=1_800_000_000)
        await self.state_is("running")
        status = self.away.status()
        self.assertEqual((status.hosts, status.account, status.expires), ((ADDRESS,), NAME, 1_800_000_000))
        self.assertEqual(status.login_url, "")
        await self.until(lambda: self.settings.current.away_signed_in, "signed in")
        self.assertTrue(self.away.status().signed_in)

    async def test_addresses_come_ipv4_first(self) -> None:
        await self.running()
        self.assertEqual(self.away.hosts(), (ADDRESS, "fd7a:115c:a1e0::1"))

    async def test_a_lapsed_sign_in_is_expired_and_asks_again(self) -> None:
        process = await self.running()
        process.say(event="state", state="needs_login")
        process.say(event="login_url", url=URL + "2")
        await self.state_is("expired")
        await self.until(lambda: self.away.status().login_url == URL + "2", "new link")
        self.assertEqual(self.away.hosts(), ())  # not reachable now: no address in the codes
        self.assertTrue(self.settings.current.away_signed_in)

    async def test_a_phone_coming_through_is_remembered_once(self) -> None:
        process = await self.running()
        before = self.changes
        process.say(event="connected")
        await self.until(lambda: self.settings.current.away_connected, "remembered")
        await self.until(lambda: self.changes > before, "told")
        after = self.changes
        process.say(event="connected")
        await asyncio.sleep(0.1)
        self.assertEqual(self.changes, after)

    async def test_signing_out_leaves_the_account_and_switches_off(self) -> None:
        process = await self.running()
        await self.away.sign_out()
        self.assertIn("logout", process.sent)
        self.assertFalse(self.settings.current.away_on)
        self.assertFalse(self.settings.current.away_signed_in)
        await self.state_is("off")
        await self.until(lambda: process.returncode is not None, "stopped")

    async def test_a_new_link_can_be_asked_for(self) -> None:
        process = await self.switch_on()
        process.say(event="state", state="needs_login")
        await self.state_is("needs_login")
        process.sent.clear()
        await self.away.sign_in()
        self.assertEqual(process.sent, ["login"])

    async def test_sign_in_starts_it_when_it_is_off(self) -> None:
        await self.away.sign_in()
        self.assertTrue(self.settings.current.away_on)
        await self.until(lambda: bool(self.processes), "started")


class RunningTests(AwayCase):
    async def test_switching_off_stops_the_helper_and_keeps_the_sign_in(self) -> None:
        process = await self.running()
        await self.away.switch(False)
        await self.state_is("off")
        await self.until(lambda: process.returncode == 0, "stopped by its own command")
        self.assertIn("stop", process.sent)
        self.assertTrue(self.settings.current.away_signed_in)
        self.assertEqual(self.away.hosts(), ())

    async def test_a_helper_that_stops_is_started_again_after_a_pause(self) -> None:
        process = await self.running()
        process.finish(1)
        await self.state_is("failed")
        self.assertTrue(self.away.status().problem)
        self.assertEqual(len(self.processes), 1)
        self.now += 10
        self.away.kick()
        await self.until(lambda: len(self.processes) == 2, "started again")

    async def test_the_pauses_grow_and_a_good_start_resets_them(self) -> None:
        for failures, expected in enumerate((5.0, 15.0, 60.0, 300.0, 300.0), start=1):
            process = await self.switch_on() if not self.processes else self.processes[-1]
            before = len(self.processes)
            process.finish(1)
            await self.until(lambda: self.away._failures == failures, "counted")
            self.assertAlmostEqual(self.away._retry_at - self.now, expected)
            self.now += expected
            self.away.kick()
            await self.until(lambda: len(self.processes) == before + 1, "started again")

    async def test_other_ports_restart_the_helper_with_them(self) -> None:
        first = await self.running()
        self.ports = {47760: 41002}
        self.away.kick()
        await self.until(lambda: len(self.processes) == 2, "restarted")
        self.assertEqual(first.returncode, 0)
        second = self.processes[1]
        self.assertEqual(second.args[second.args.index("--forward") + 1], "47760=127.0.0.1:41002")

    async def test_the_phone_connection_going_off_stops_it(self) -> None:
        process = await self.running()
        self.ports = None
        self.away.kick()
        await self.state_is("needs_phone_connection")
        await self.until(lambda: process.returncode is not None, "stopped")

    async def test_closing_stops_the_helper(self) -> None:
        process = await self.running()
        await self.away.aclose()
        self.assertIsNotNone(process.returncode)

    async def test_closing_everything_still_stops_the_helper(self) -> None:
        """AirGrabber closing (tasks.cancel_all, then aclose): the cancelled reader must not wait
        for a helper nobody has told to end yet (Quit hung for a minute, 2026-12-13)."""
        process = await self.running()
        reader = next(task for task in asyncio.all_tasks() if task.get_name() == "away-helper")
        self.task.cancel()
        reader.cancel()
        _, waiting = await asyncio.wait({self.task, reader}, timeout=2.0)
        if waiting:
            process.finish()  # so the test itself can end
        self.assertEqual(waiting, set(), "closing waited for the helper to end by itself")
        await self.away.aclose()
        self.assertIn("stop", process.sent)
        self.assertEqual(process.returncode, 0)

    async def test_a_helper_that_ignores_stop_is_killed(self) -> None:
        process = await self.running()
        process.stdin.write = lambda data: None  # never hears it
        with mock.patch.object(service_module, "STOP_WAIT_S", 0.05):
            await self.away.switch(False)
            await self.until(lambda: process.returncode == -9, "killed")

    async def test_garbage_lines_are_dropped(self) -> None:
        process = await self.switch_on()
        process.stdout.feed_data(b"not json\n{\"event\": \"nonsense\"}\n[1]\n")
        process.say(event="running", ips=[ADDRESS], name="", expires=0)
        await self.state_is("running")

    async def test_the_changes_are_told_once_each(self) -> None:
        await self.running()
        told = self.changes
        await asyncio.sleep(0.15)  # polling alone changes nothing
        self.assertEqual(self.changes, told)

    async def test_the_log_never_holds_a_link_an_address_a_name_or_a_path(self) -> None:
        with self.assertLogs("app.services.away", level="DEBUG") as logged:
            process = await self.switch_on()
            process.say(event="state", state="needs_login")
            process.say(event="login_url", url=URL)
            process.say(event="running", ips=[ADDRESS], name=NAME, expires=5)
            process.say(event="error", code="listen")
            await self.state_is("running")
            await asyncio.sleep(0.05)
            await self.away.switch(False)
            await self.state_is("off")
            logging.getLogger("app.services.away").debug("end")
        said = "\n".join(logged.output)
        for secret in (URL, "SECRETLINK", ADDRESS, NAME, self.tmp.name, "abcdef"):
            self.assertNotIn(secret, said)


class RealProcessTests(unittest.IsolatedAsyncioTestCase):
    async def test_the_default_spawn_talks_in_lines_over_real_pipes(self) -> None:
        script = (
            "import json,sys\n"
            "print(json.dumps({'event':'ready'}),flush=True)\n"
            "for line in sys.stdin:\n"
            "    if json.loads(line)['cmd']=='stop':\n"
            "        print(json.dumps({'event':'stopped'}),flush=True);break\n"
        )
        process = await service_module.spawn_process([sys.executable, "-c", script], dict(os.environ))
        assert process.stdout is not None and process.stdin is not None
        event = parse_event(await asyncio.wait_for(process.stdout.readline(), 10))
        assert event is not None
        self.assertEqual(event.kind, "ready")
        process.stdin.write(command("stop"))
        await process.stdin.drain()
        event = parse_event(await asyncio.wait_for(process.stdout.readline(), 10))
        assert event is not None
        self.assertEqual(event.kind, "stopped")
        self.assertEqual(await asyncio.wait_for(process.wait(), 10), 0)


class ProtocolTests(unittest.TestCase):
    def test_commands(self) -> None:
        self.assertEqual(json.loads(command("login")), {"cmd": "login"})
        with self.assertRaises(ValueError):
            command("format-disk")

    def test_events(self) -> None:
        running = parse_event(
            b'{"event":"running","ips":["100.64.0.1",5],"name":"A","expires":9}\n'
        )
        assert running is not None
        self.assertEqual((running.ips, running.name, running.expires), (("100.64.0.1",), "A", 9))
        url = parse_event(b'{"event":"login_url","url":"https://x.test/a"}')
        assert url is not None
        self.assertEqual(url.url, "https://x.test/a")

    def test_a_link_must_be_https_and_the_rest_must_be_known(self) -> None:
        for line in (
            b'{"event":"login_url","url":"http://x.test/a"}',
            b'{"event":"login_url","url":"javascript:alert(1)"}',
            b'{"event":"login_url","url":5}',
            b'{"event":"state","state":"exploding"}',
            b'{"event":"nope"}',
            b'{"event":5}',
            b"[]",
            b"",
            b"x" * 20000,
        ):
            with self.subTest(line=line[:40]):
                self.assertIsNone(parse_event(line))

    def test_odd_values_in_a_running_line_become_nothing(self) -> None:
        event = parse_event(b'{"event":"running","ips":"x","name":5,"expires":true}')
        assert event is not None
        self.assertEqual((event.ips, event.name, event.expires), ((), "", 0))


class FetchTests(unittest.IsolatedAsyncioTestCase):
    BODY = b"MZ" + b"helper" * 1000

    async def asyncSetUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.paths = AppPaths(root=Path(self.tmp.name))
        self.key = "windows-amd64"
        self.asked: list[str] = []
        self.status = 200
        self.body = self.BODY
        sha = hashlib.sha256(self.BODY).hexdigest()
        patch = mock.patch.dict(
            ASSETS, {self.key: helper_module.Asset("airgrab-away-windows-amd64.exe", sha)}
        )
        patch.start()
        self.addCleanup(patch.stop)

        def handler(request: httpx.Request) -> httpx.Response:
            self.asked.append(str(request.url))
            return httpx.Response(self.status, content=self.body)

        self.http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
        self.addAsyncCleanup(self.http.aclose)
        self.fetcher = HelperFetcher(self.paths, self.http, base_url="https://assets.test/", key=self.key)

    def target(self) -> Path:
        found = helper_module.helper_file(self.paths, key=self.key)
        assert found is not None
        return found

    async def test_it_is_fetched_checked_and_put_in_place_once(self) -> None:
        steps: list[float] = []
        path = await self.fetcher.ensure(steps.append)
        self.assertEqual(path.read_bytes(), self.BODY)
        self.assertEqual(steps[-1], 1.0)
        self.assertTrue(helper_module.in_place(self.paths, key=self.key))
        await self.fetcher.ensure()
        self.assertEqual(self.asked, ["https://assets.test/airgrab-away-windows-amd64.exe"])
        self.assertEqual([p.name for p in path.parent.iterdir()], [path.name])  # no .part left

    async def test_a_file_that_isnt_the_published_one_is_refused_and_not_kept(self) -> None:
        self.body = b"something else"
        with self.assertRaises(HelperError):
            await self.fetcher.ensure()
        self.assertFalse(self.target().exists())
        self.assertEqual(list(self.target().parent.iterdir()), [])

    async def test_a_download_that_fails_says_it_in_plain_words(self) -> None:
        self.status = 404
        with self.assertRaises(HelperError) as caught:
            await self.fetcher.ensure()
        self.assertNotIn("assets.test", str(caught.exception))
        self.assertFalse(self.target().exists())

    async def test_another_file_in_its_place_is_replaced(self) -> None:
        self.target().parent.mkdir(parents=True)
        self.target().write_bytes(b"old build")
        self.assertFalse(helper_module.in_place(self.paths, key=self.key))
        await self.fetcher.ensure()
        self.assertEqual(self.target().read_bytes(), self.BODY)

    async def test_a_ready_made_helper_is_used_as_it_is(self) -> None:
        made = Path(self.tmp.name) / "ready-made"
        made.write_bytes(b"whatever the image built")
        with mock.patch.dict(os.environ, {helper_module.HELPER_ENV: str(made)}):
            self.assertEqual(await self.fetcher.ensure(), Path(os.path.realpath(made)))
            self.assertEqual(self.asked, [])
            self.assertTrue(helper_module.available(self.paths, key=self.key))
        missing = Path(self.tmp.name) / "not-there"
        with mock.patch.dict(os.environ, {helper_module.HELPER_ENV: str(missing)}):
            with self.assertRaises(HelperError):
                await self.fetcher.ensure()
            self.assertEqual(self.asked, [])

    async def test_nothing_is_offered_before_publishing_unless_a_helper_is_there(self) -> None:
        with mock.patch.object(helper_module, "ASSETS_PUBLISHED", False):
            self.assertFalse(helper_module.available(self.paths, key=self.key))
            await self.fetcher.ensure()
            self.assertTrue(helper_module.available(self.paths, key=self.key))

    async def test_the_system_picks_its_file(self) -> None:
        self.assertEqual(system_key(windows=True, machine="AMD64"), "windows-amd64")
        self.assertEqual(system_key(windows=True, machine="ARM64"), "windows-arm64")
        self.assertEqual(system_key(windows=False, machine="x86_64"), "linux-amd64")
        self.assertEqual(system_key(windows=False, machine="aarch64"), "linux-arm64")
        self.assertIsNone(system_key(windows=False, machine="armv7l"))
        self.assertEqual(len(ASSETS), 4)

    async def test_the_published_files_are_named_and_checked_one_each(self) -> None:
        """The names and hashes the release `away-helper-1` is made of (2026-12-19, built with
        `-trimpath -buildvcs=false`): one file per system, a SHA-256 each, none twice."""
        for key, asset in ASSETS.items():
            with self.subTest(key=key):
                ending = ".exe" if key.startswith("windows") else ""
                self.assertEqual(asset.name, f"airgrab-away-{key}{ending}")
                self.assertRegex(asset.sha256, r"^[0-9a-f]{64}$")
        self.assertEqual(len({asset.sha256 for asset in ASSETS.values()}), 4)
        self.assertTrue(helper_module.ASSETS_PUBLISHED)
        self.assertTrue(helper_module.ASSET_URL.endswith("/releases/download/away-helper-1/"))


if __name__ == "__main__":
    unittest.main()
