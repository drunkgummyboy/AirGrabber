"""tools/image_check.py and what it runs in the container (tools/image_probe), as far as that goes
without Docker: pairing against the real phone server, the databases it makes against the real
image guard, what it shows, and one whole run over a pretended `docker`."""

from __future__ import annotations

import asyncio
import contextlib
import io
import json
import logging
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from typing import Any
from unittest import mock

from app import identity, image_guard
from app.database import MIGRATIONS, Database
from app.services.phone.service import PAIRING_FILE
from tests.test_phone_invites import DevicesCase, in_the_image
from tools import image_check
from tools.image_check import Device, Docker, Failed, Report, Secrets
from tools.image_probe import probe


class DeviceTests(DevicesCase):
    """The check's own device against the real server (its `ask` waits: in a thread)."""

    async def test_it_pairs_with_the_codes_proof_and_is_known_again(self) -> None:
        with in_the_image():
            await self.service.set_on(True)
            code = (self.root / PAIRING_FILE).read_text(encoding="utf-8").splitlines()[0]
            device = Device("127.0.0.1", self.port)
            said = await asyncio.to_thread(device.pair, code)
            self.assertIs(said["manager"], True)
            about = (await asyncio.to_thread(device.hello))["server"]
            self.assertIs(about["in_image"], True)
            self.assertEqual(set(about), {"kind", "platform", "in_image", "version"})
            with self.assertRaises(Failed):  # a code works once
                await asyncio.to_thread(Device("127.0.0.1", self.port).pair, code)
            device.fingerprint = "0" * 64
            with self.assertRaisesRegex(Failed, "certificate"):
                await asyncio.to_thread(device.hello)

    def test_it_knows_the_apps_ports_and_files(self) -> None:
        self.assertEqual((*image_check.PORTS, 0), identity.names(False).phone_ports)
        self.assertEqual(image_check.CODE_FILE, f"/data/{PAIRING_FILE}")


class DatabaseTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(folder.cleanup)
        self.data = Path(folder.name)
        self.database = self.data / "airgrabber.db"
        patcher = mock.patch.object(probe, "DATA", self.data)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_the_log_lines_it_waits_for_are_the_apps(self) -> None:
        root = Path(image_check.__file__).resolve().parents[1]
        said = (root / "app" / "forge" / "runtime.py").read_text(encoding="utf-8")
        self.assertIn(f'log.info("{image_check.FORGE_STARTED}")', said)
        self.assertIn(image_check.STOPPED, (root / "main.py").read_text(encoding="utf-8"))

    async def test_the_older_and_the_newer_database_are_what_the_guard_looks_for(self) -> None:
        logging.disable(logging.CRITICAL)
        self.addCleanup(logging.disable, logging.NOTSET)
        now = len(MIGRATIONS)
        with mock.patch("app.database.MIGRATIONS", MIGRATIONS):  # put back after `older`
            self.assertEqual(await asyncio.to_thread(probe.older), now - 1)
        self.assertEqual(image_guard.schema(self.database), now - 1)
        image_guard.guard(self.data, {self.database: now})
        await (await Database.open(self.database)).close()
        self.assertIn(f"airgrabber.db.v{now - 1}", probe.names()["previous"])
        self.assertEqual(probe.databases()["airgrabber.db"], {"whole": True, "schema": now})

        self.assertEqual(probe.newer(), now)
        image_guard.guard(self.data, {self.database: now})
        self.assertIn(f"airgrabber.db.v{now + 1}.newer", probe.names()["data"])
        self.assertEqual(image_guard.schema(self.database), now)


class ProbeTests(unittest.TestCase):
    def test_only_the_containers_own_processes(self) -> None:
        found = {
            1: {"parent": 0}, 7: {"parent": 1}, 9: {"parent": 7},
            20: {"parent": 0}, 21: {"parent": 20},  # a `docker exec`
        }
        self.assertEqual(probe.own(found), [found[1], found[7], found[9]])

    def test_an_import_of_the_windows_packages_is_said(self) -> None:
        env = {**os.environ, "PYTHONPATH": str(image_check.PROBE)}
        for name, asked in (("tkinter.nothing_of_that_name", True), ("json", False)):
            code = f"try:\n import {name}\nexcept ImportError: pass"
            done = subprocess.run([sys.executable, "-c", code], env=env, capture_output=True, text=True, check=True)
            self.assertEqual(image_check.SAID in done.stderr, asked, name)

    def test_a_look_that_breaks_says_only_its_kind(self) -> None:
        def broken() -> None:
            raise OSError("/data/secret")

        out = io.StringIO()
        with (
            mock.patch.dict(probe.LOOKS, {"names": broken}),
            mock.patch.object(sys, "path", list(sys.path)),
            contextlib.redirect_stdout(out),
        ):
            self.assertEqual(probe.main(["names"]), 1)
        self.assertEqual(json.loads(out.getvalue()), {"error": "OSError"})


class ShownTests(unittest.TestCase):
    def test_nothing_secret_is_shown(self) -> None:
        secrets = Secrets()
        secrets.add("a-device-token")
        said = secrets.clean(
            "AG7K-Q2MX a-device-token 172.18.0.2:58760 https://x.example/y " + "ab" * 32 + " v18 kept"
        )
        self.assertEqual(said, "*** *** *** *** *** v18 kept")
        report = Report(secrets)
        with contextlib.redirect_stdout(io.StringIO()):
            report.add("FAILED", "a check", "a-device-token\n100% gone")
        self.assertEqual(list(image_check.annotated(report)), ["::error::a check: *** 100%25 gone"])

    def test_a_logs_traceback_is_told_by_kind_and_place(self) -> None:
        self.assertIsNone(image_check.log_trouble("all is well"))
        log = 'Traceback (most recent call last):\n  File "/app/app/x.py", line 7, in y\nOSError: /data/secret'
        said = image_check.log_trouble(log)
        self.assertEqual(said, "1 traceback(s), OSError near app/x.py:7")

    def test_a_root_process_fails(self) -> None:
        server = {"server": True, "tini": False, "uid": 1000, "program": "python"}
        self.assertIs(image_check.server_process([server]), server)
        for found in ([], [{**server, "uid": 0}], [server, {**server, "server": False, "uid": 0}]):
            with self.assertRaises(Failed):
                image_check.server_process(found)


class NoContainer(Docker):
    """A `docker` whose containers all stop at once."""

    def __init__(self) -> None:
        self.asked: list[tuple[str, ...]] = []

    def run(self, *args: str, timeout: float = 120.0, check: bool = True) -> subprocess.CompletedProcess[str]:
        self.asked.append(args)
        out = {"image": '[{"Architecture": "amd64", "Size": 7e8}]', "inspect": "false"}.get(args[0], "")
        return subprocess.CompletedProcess(args, 0, out, "")


class WholeRunTests(unittest.TestCase):
    def test_a_server_that_never_comes_up_fails_the_run_and_everything_is_removed(self) -> None:
        docker = NoContainer()
        out = io.StringIO()
        env: dict[str, Any] = {"GITHUB_ACTIONS": "true", "GITHUB_STEP_SUMMARY": ""}
        with (
            mock.patch.object(image_check, "Docker", return_value=docker),
            mock.patch.dict(os.environ, env),
            contextlib.redirect_stdout(out),
        ):
            self.assertEqual(image_check.main(["airgrabber:try", "--offline"]), 1)
        said = out.getvalue()
        self.assertIn("FAILED  the server comes up", said)
        self.assertIn(f"skipped a device pairs with that code: {image_check.NO_SERVER}", said)
        self.assertIn("skipped yt-dlp's Linux build: --offline", said)
        self.assertIn("::error::", said)
        made = {args[args.index("--name") + 1] for args in docker.asked if "--name" in args}
        self.assertEqual(made, {args[-1] for args in docker.asked if args[0] == "rm"} & made)
        self.assertIn(("network", "rm"), {args[:2] for args in docker.asked})


if __name__ == "__main__":
    unittest.main()
