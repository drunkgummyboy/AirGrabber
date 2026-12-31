"""`main.py --fetch-update` (app/services/update_fetch.py; docs/companion/2026-12-31-one-windows-app-contract.md §3): check, stage
(the desktop app's zip too), never apply; one line of result and an exit code. Fake updates, fake lock: no network."""

from __future__ import annotations

import asyncio
import io
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from typing import Any
from unittest import mock

from app.config import AppPaths
from app.models import UpdateInfo
from app.services import update_fetch
from app.services.update_fetch import Outcome
from app.services.updates import UpdateError

SECRET = "https://example.invalid/token=abc"


class FakeUpdates:
    def __init__(self, *, installable: bool = True, latest: str = "9.0.0", available: bool = True, skipped: bool = False) -> None:
        self.installable = installable
        self.info = UpdateInfo(current="4.3.1", latest=latest, available=available, installable=installable, skipped=skipped)
        self.checks = 0
        self.stages = 0
        self.check_error: Exception | None = None
        self.stage_error: Exception | None = None
        self.staged = latest

    async def check(self) -> UpdateInfo:
        self.checks += 1
        if self.check_error:
            raise self.check_error
        return self.info

    async def stage(self) -> str:
        self.stages += 1
        if self.stage_error:
            raise self.stage_error
        return self.staged


class FakeLock:
    instances: list[FakeLock] = []

    def __init__(self, *, data_dir: Path, free: bool = True) -> None:
        self.free = free
        self.released = False
        FakeLock.instances.append(self)

    def acquire(self) -> bool:
        return self.free

    def release(self) -> None:
        self.released = True


class FetchTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.install = Path(tmp.name)

    async def fetch(self, updates: FakeUpdates) -> Outcome:
        return await update_fetch.fetch(updates, self.install)

    async def test_a_newer_version_is_staged_and_never_applied(self) -> None:
        updates = FakeUpdates()
        with mock.patch("app.services.updates.apply_staged") as apply:
            outcome = await self.fetch(updates)
        self.assertEqual((outcome.word, outcome.version, outcome.code), ("ready", "9.0.0", 0))
        self.assertEqual(updates.stages, 1)
        apply.assert_not_called()

    async def test_the_line(self) -> None:
        self.assertEqual(Outcome("ready", "9.0.0", 0).line, "fetch-update: ready 9.0.0")
        self.assertEqual(Outcome("current", None, 0).line, "fetch-update: current")
        self.assertEqual(Outcome("failed", "network", 1).line, "fetch-update: failed network")

    async def test_nothing_newer(self) -> None:
        updates = FakeUpdates(available=False)
        outcome = await self.fetch(updates)
        self.assertEqual((outcome.word, outcome.code), ("current", 0))
        self.assertEqual(updates.stages, 0)

    async def test_a_version_this_install_went_back_from_is_skipped(self) -> None:
        outcome = await self.fetch(FakeUpdates(available=False, skipped=True))
        self.assertEqual((outcome.word, outcome.version, outcome.code), ("skipped", "9.0.0", 0))

    async def test_a_copy_that_cannot_update_itself_does_nothing(self) -> None:
        updates = FakeUpdates(installable=False)
        outcome = await self.fetch(updates)
        self.assertEqual((outcome.word, outcome.code), ("not_here", 3))
        self.assertEqual((updates.checks, updates.stages), (0, 0))  # not even a look at GitHub

    async def test_an_update_already_waiting_is_not_fetched_again(self) -> None:
        staging = self.install / ".update"
        staging.mkdir()
        (staging / "ready").write_text("9.0.0", encoding="utf-8")
        updates = FakeUpdates(latest="9.0.0")
        outcome = await self.fetch(updates)
        self.assertEqual((outcome.word, outcome.version), ("ready", "9.0.0"))
        self.assertEqual(updates.stages, 0)

    async def test_an_older_one_waiting_is_replaced(self) -> None:
        staging = self.install / ".update"
        staging.mkdir()
        (staging / "ready").write_text("8.0.0", encoding="utf-8")
        updates = FakeUpdates(latest="9.0.0")
        outcome = await self.fetch(updates)
        self.assertEqual((outcome.word, outcome.version), ("ready", "9.0.0"))
        self.assertEqual(updates.stages, 1)

    async def test_what_went_wrong_is_one_word(self) -> None:
        for kind in ("download", "desktop", "unpack", "other"):
            with self.subTest(kind=kind):
                updates = FakeUpdates()
                updates.stage_error = UpdateError(f"words about {SECRET}", kind=kind)
                outcome = await self.fetch(updates)
                self.assertEqual((outcome.word, outcome.version, outcome.code), ("failed", kind, 1))
        updates = FakeUpdates()
        updates.check_error = UpdateError(f"Could not reach {SECRET}", kind="network")
        self.assertEqual((await self.fetch(updates)).version, "network")

    async def test_an_error_nobody_expected_is_other_and_never_raises(self) -> None:
        updates = FakeUpdates()
        updates.stage_error = RuntimeError(SECRET)
        with self.assertLogs("app.services.update_fetch", "WARNING") as logs:
            outcome = await self.fetch(updates)
        self.assertEqual((outcome.word, outcome.version, outcome.code), ("failed", "other", 1))
        self.assertNotIn("invalid", "\n".join(logs.output))  # the type only, never the message

    async def test_an_error_text_never_reaches_the_logs(self) -> None:
        updates = FakeUpdates()
        updates.stage_error = UpdateError(f"Download failed {SECRET}", kind="download")
        with self.assertNoLogs("app.services.update_fetch", "DEBUG"):
            await self.fetch(updates)


class RunTests(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name) / "data"
        self.root.mkdir()
        self.install = Path(tmp.name) / "install"
        self.install.mkdir()
        self.paths = AppPaths(self.root)
        FakeLock.instances.clear()

    def run_it(self, outcome: Outcome | Exception, *, free: bool = True, timeout: float | None = None) -> tuple[int, str]:
        async def fake_fetch(*_args: Any, **_kwargs: Any) -> Outcome:
            if isinstance(outcome, Exception):
                raise outcome
            return outcome

        def lock(*, data_dir: Path) -> FakeLock:
            return FakeLock(data_dir=data_dir, free=free)

        out = io.StringIO()
        extra: dict[str, Any] = {} if timeout is None else {"timeout_s": timeout}
        with (
            mock.patch.object(update_fetch, "fetch", fake_fetch),
            mock.patch.object(update_fetch, "_real_updates", return_value=(FakeUpdates(), mock.AsyncMock())),
            redirect_stdout(out),
        ):
            code = update_fetch.run(self.paths, self.install, lock_factory=lock, **extra)
        return code, out.getvalue()

    def result_file(self) -> str:
        return (self.root / "update-fetch.txt").read_text(encoding="utf-8")

    def test_the_line_is_on_stdout_and_in_the_file_and_the_code_is_the_outcomes(self) -> None:
        code, out = self.run_it(Outcome("ready", "9.0.0", 0))
        self.assertEqual((code, out), (0, "fetch-update: ready 9.0.0\n"))
        self.assertEqual(self.result_file(), "fetch-update: ready 9.0.0\n")
        self.assertTrue(FakeLock.instances[0].released)

    def test_a_server_or_another_fetch_means_busy_and_nothing_is_fetched(self) -> None:
        with mock.patch.object(update_fetch, "fetch", side_effect=AssertionError("no fetch")):
            out = io.StringIO()
            with redirect_stdout(out):
                code = update_fetch.run(
                    self.paths, self.install, lock_factory=lambda *, data_dir: FakeLock(data_dir=data_dir, free=False)
                )
        self.assertEqual((code, out.getvalue()), (2, "fetch-update: busy\n"))
        self.assertEqual(self.result_file(), "fetch-update: busy\n")

    def test_the_lock_is_let_go_also_after_a_crash(self) -> None:
        code, out = self.run_it(RuntimeError(SECRET))
        self.assertEqual((code, out), (1, "fetch-update: failed other\n"))
        self.assertTrue(FakeLock.instances[0].released)

    def test_a_fetch_that_hangs_ends_by_itself(self) -> None:
        async def never(*_a: Any, **_k: Any) -> Outcome:
            await asyncio.sleep(30)
            return Outcome("current", None, 0)

        out = io.StringIO()
        with (
            mock.patch.object(update_fetch, "fetch", never),
            mock.patch.object(update_fetch, "_real_updates", return_value=(FakeUpdates(), mock.AsyncMock())),
            redirect_stdout(out),
        ):
            code = update_fetch.run(
                self.paths, self.install, lock_factory=lambda *, data_dir: FakeLock(data_dir=data_dir), timeout_s=0.05
            )
        self.assertEqual((code, out.getvalue()), (1, "fetch-update: failed other\n"))

    def test_without_a_console_only_the_file_speaks(self) -> None:
        with mock.patch.object(sys, "stdout", None):
            code, _out = self.run_it(Outcome("current", None, 0))
        self.assertEqual(code, 0)
        self.assertEqual(self.result_file(), "fetch-update: current\n")

    def test_a_file_that_cannot_be_written_is_no_failure(self) -> None:
        self.paths = AppPaths(self.root / "gone")  # no such folder
        code, out = self.run_it(Outcome("current", None, 0))
        self.assertEqual((code, out), (0, "fetch-update: current\n"))


class RealUpdatesTests(unittest.IsolatedAsyncioTestCase):
    """`--fetch-update` follows the same Release / Beta file as the server (contract 2026-12-31 §3)."""

    async def test_it_reads_the_choice_in_the_data_folder(self) -> None:
        from app import update_channel

        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            paths = AppPaths(root / "data")
            paths.root.mkdir()
            service, client = update_fetch._real_updates(paths, root / "install")
            try:
                self.assertEqual(service.channel, "release")
                update_channel.write(paths.root, "beta")
                self.assertEqual(service.channel, "beta")
            finally:
                await client.aclose()
