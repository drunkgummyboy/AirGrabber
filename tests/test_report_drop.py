"""The report drop (app/services/report_drop.py): the user name out of the paths, sealing that
only the developer's private key opens, the upload, and on the developer's PC the poll that keeps
only what opens and remembers where it was. Throwaway keys; httpx.MockTransport; nothing reaches
ntfy.sh."""

from __future__ import annotations

import base64
import contextlib
import importlib
import io
import json
import logging
import tempfile
import unittest
import zipfile
from datetime import datetime
from pathlib import Path
from typing import Any
from unittest.mock import patch

import httpx

from app.services import report_drop
from app.services.report_drop import (
    KEY_FILE,
    NO_CRYPTO_TEXT,
    NOT_SET_UP_TEXT,
    SEND_FAILED_TEXT,
    ReportDrop,
    ReportDropError,
    load_private_key,
    open_sealed,
    scrub,
    seal,
)

report_key: Any = importlib.import_module("tools.report_key")  # as the other tools' tests
make_key = report_key.main
make_pair = report_key.make_pair
write_private = report_key.write_private

BASE = "https://drop.example"
TOPIC = "test-topic"
NOW = datetime(2026, 12, 1, 21, 30, 5)


class ScrubTests(unittest.TestCase):
    def test_the_user_name_leaves_every_path(self) -> None:
        log = (
            r"Opened C:\Users\Alex Smith\Videos\film.mkv and d:/users/alex/Downloads/x"
            "\nfolder \\\\?\\C:\\Users\\Alex\\AppData\\Local\\AirGrabber\n"
            r"Saw E:\Media\Alex\Series (a folder named like the user)"
        )
        scrubbed = scrub(log, "Alex")
        self.assertNotIn("Alex Smith", scrubbed)
        self.assertIn(r"C:\Users\…\Videos\film.mkv", scrubbed)
        self.assertIn("d:/users/…/Downloads/x", scrubbed)
        self.assertIn(r"C:\Users\…\AppData", scrubbed)
        self.assertIn(r"E:\Media\…\Series", scrubbed)
        self.assertEqual(scrub("Nothing here: 3 episodes", "Alex"), "Nothing here: 3 episodes")

    def test_the_report_holds_the_scrubbed_logs(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            logs = Path(folder)
            (logs / "airgrabber.log").write_text(r"x C:\Users\Alex\y", encoding="utf-8")
            data = report_drop.build(logs, version="3.33.0", now=NOW, user="Alex")
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            self.assertEqual(sorted(archive.namelist()), ["about.txt", "airgrabber.log"])
            self.assertEqual(archive.read("airgrabber.log").decode(), r"x C:\Users\…\y")
            self.assertIn("AirGrabber 3.33.0", archive.read("about.txt").decode())


    def test_the_sent_report_says_release_or_beta_too(self) -> None:
        from app import update_channel

        with tempfile.TemporaryDirectory() as folder:
            data_dir = Path(folder)
            logs = data_dir / "logs"
            logs.mkdir()
            update_channel.write(data_dir, "beta")
            data = report_drop.build(logs, version="4.4.0", now=NOW)
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            self.assertIn("Versions: beta\n", archive.read("about.txt").decode())

    def test_the_note_is_scrubbed_trimmed_and_cut(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            logs = Path(folder)
            note = r"  Play fails for C:\Users\Alex\Videos\x.mkv  "
            data = report_drop.build(logs, version="3.33.0", now=NOW, user="Alex", note=note)
            long = report_drop.build(
                logs, version="3.33.0", now=NOW, user="Alex", note="a" * (report_drop.NOTE_MAX + 50)
            )
            blank = report_drop.build(logs, version="3.33.0", now=NOW, user="Alex", note=" \n ")
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            self.assertEqual(sorted(archive.namelist()), ["about.txt", "note.txt"])
            self.assertEqual(archive.read("note.txt").decode(), r"Play fails for C:\Users\…\Videos\x.mkv")
        with zipfile.ZipFile(io.BytesIO(long)) as archive:
            self.assertEqual(len(archive.read("note.txt").decode()), report_drop.NOTE_MAX)
        with zipfile.ZipFile(io.BytesIO(blank)) as archive:
            self.assertNotIn("note.txt", archive.namelist())  # no words: no file


    def test_the_health_numbers_go_in_as_their_own_files(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            logs = Path(folder)
            data = report_drop.build(
                logs, version="3.34.0", now=NOW, user="Alex",
                health={"up_s": 5}, from_app={"app": "windows", "memory_mb": 200},
            )
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            self.assertEqual(
                sorted(archive.namelist()), ["about.txt", "app-health.json", "health.json"]
            )
            self.assertEqual(json.loads(archive.read("health.json")), {"up_s": 5})
            self.assertEqual(
                json.loads(archive.read("app-health.json")), {"app": "windows", "memory_mb": 200}
            )


class SealTests(unittest.TestCase):
    def test_only_the_private_key_opens_it(self) -> None:
        from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey

        private, public = make_pair()
        key = X25519PrivateKey.from_private_bytes(private)
        sealed = seal(b"the report", public)
        self.assertNotIn(b"the report", sealed)
        self.assertEqual(open_sealed(sealed, key), b"the report")
        self.assertNotEqual(seal(b"the report", public), sealed)  # a new key each time
        other = X25519PrivateKey.generate()
        self.assertIsNone(open_sealed(sealed, other))  # someone else's key
        tampered = sealed[:-1] + bytes([sealed[-1] ^ 1])
        self.assertIsNone(open_sealed(tampered, key))
        self.assertIsNone(open_sealed(b"spam on the public topic", key))


class FakeNtfy:
    """ntfy.sh as far as the drop uses it: a PUT stores an attachment; the topic's JSON poll
    lists the messages after `since`; files are fetched from /file/."""

    def __init__(self) -> None:
        self.messages: list[dict[str, Any]] = []
        self.files: dict[str, bytes] = {}
        self.requests: list[httpx.Request] = []
        self.fail = False

    def handle(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        path = request.url.path
        if self.fail:
            return httpx.Response(500)
        if request.method == "PUT" and path == f"/{TOPIC}":
            name = f"f{len(self.files)}.bin"
            self.files[name] = request.content
            self.add(name, request.headers.get("Filename", ""))
            return httpx.Response(200, json={"id": "x"})
        if request.method == "GET" and path == f"/{TOPIC}/json":
            since = request.url.params.get("since")
            ids = [m["id"] for m in self.messages]
            start = ids.index(since) + 1 if since in ids else 0
            lines = [json.dumps(m) for m in self.messages[start:]]
            return httpx.Response(200, text="\n".join(lines))
        if request.method == "GET" and path.startswith("/file/"):
            return httpx.Response(200, content=self.files[path.rsplit("/", 1)[1]])
        return httpx.Response(404)

    def add(self, file: str, name: str = "x.bin", *, url: str | None = None) -> None:
        number = len(self.messages) + 1
        self.messages.append(
            {
                "id": f"m{number}",
                "time": 1764621000 + number,
                "event": "message",
                "attachment": {"name": name, "url": url or f"{BASE}/file/{file}", "size": 10},
            }
        )


class DropTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.logs = self.root / "logs"
        self.logs.mkdir()
        (self.logs / "airgrabber.log").write_text(r"Saved C:\Users\Alex\x.mkv", encoding="utf-8")
        self.data = self.root / "data"
        self.data.mkdir()
        self.ntfy = FakeNtfy()
        self.http = httpx.AsyncClient(transport=httpx.MockTransport(self.ntfy.handle))
        self.addAsyncCleanup(self.http.aclose)
        private, public = make_pair()
        self.private = private
        self.public = base64.b64encode(public).decode()

    def drop(self, **extra: Any) -> ReportDrop:
        extra.setdefault("public_key", self.public)
        return ReportDrop(
            self.http, self.logs, self.data, "3.33.0", topic=TOPIC, base=BASE,
            now=lambda: NOW, user=lambda: "Alex", **extra,
        )

    async def test_the_engines_health_goes_with_what_is_sent(self) -> None:
        seen: list[bytes] = []
        drop = self.drop(health=lambda: {"up_s": 7})
        def keep(plain: bytes, _key: bytes) -> bytes:
            seen.append(plain)
            return b"x"

        with patch.object(report_drop, "seal", keep):
            await drop.send("words", from_app={"app": "windows"})
        with zipfile.ZipFile(io.BytesIO(seen[0])) as archive:
            self.assertEqual(json.loads(archive.read("health.json")), {"up_s": 7})
            self.assertEqual(json.loads(archive.read("app-health.json")), {"app": "windows"})

    async def test_a_health_record_that_fails_never_stops_the_report(self) -> None:
        def broken() -> dict[str, Any]:
            raise RuntimeError("no")

        await self.drop(health=broken).send()

        self.assertEqual(self.ntfy.requests[0].method, "PUT")

    async def test_sent_sealed_and_received_once(self) -> None:
        with self.assertLogs("app.services.report_drop", logging.INFO) as sent_logs:
            await self.drop().send()
        put = self.ntfy.requests[0]
        self.assertEqual((put.method, put.url.path), ("PUT", f"/{TOPIC}"))
        self.assertEqual(put.headers["Filename"], "report-20261201-213005.bin")
        self.assertNotIn(b"Alex", put.content)  # sealed: nothing readable
        joined = "\n".join(sent_logs.output)
        self.assertNotIn(TOPIC, joined)
        self.assertNotIn(BASE, joined)
        # Spam on the public topic, and a line naming another address (never fetched).
        self.ntfy.files["spam.bin"] = b"not a report"
        self.ntfy.add("spam.bin")
        self.ntfy.add("other", url="https://elsewhere.example/file/x.bin")
        write_private(self.data / KEY_FILE, self.private)
        receiver = self.drop()
        heard: list[tuple[int, Path]] = []
        receiver.when_received(lambda count, folder: heard.append((count, folder)))
        self.assertTrue(receiver.receiving)
        with self.assertLogs("app.services.report_drop", logging.INFO):
            self.assertEqual(await receiver.poll_once(), 1)
        saved = list((self.data / "reports").iterdir())
        self.assertEqual(len(saved), 1)
        with zipfile.ZipFile(saved[0]) as archive:
            self.assertIn(r"C:\Users\…\x.mkv", archive.read("airgrabber.log").decode())
        self.assertEqual(heard, [(1, self.data / "reports")])
        self.assertFalse(any(r.url.host == "elsewhere.example" for r in self.ntfy.requests))
        # Where it was is remembered: the next poll (a new start too) asks after it.
        self.assertEqual(await self.drop().poll_once(), 0)
        last = self.ntfy.requests[-1]
        self.assertEqual(last.url.params["since"], "m3")
        self.assertEqual(len(list((self.data / "reports").iterdir())), 1)

    async def test_a_note_travels_sealed_and_never_in_the_log(self) -> None:
        words = "The player stops after ten minutes, Alex"
        with self.assertLogs("app.services.report_drop", logging.INFO) as sent_logs:
            await self.drop().send(words)
        self.assertNotIn(b"ten minutes", self.ntfy.requests[0].content)  # sealed
        self.assertNotIn("ten minutes", "\n".join(sent_logs.output))
        write_private(self.data / KEY_FILE, self.private)
        with self.assertLogs("app.services.report_drop", logging.INFO):
            self.assertEqual(await self.drop().poll_once(), 1)
        [saved] = list((self.data / "reports").iterdir())
        with zipfile.ZipFile(saved) as archive:
            self.assertEqual(archive.read("note.txt").decode(), words)

    async def test_what_stops_sending_says_why(self) -> None:
        self.assertEqual(self.drop(public_key="").cannot_send(), NOT_SET_UP_TEXT)
        self.assertEqual(self.drop(crypto=lambda: False).cannot_send(), NO_CRYPTO_TEXT)
        with self.assertRaises(ReportDropError) as refused:
            await self.drop(public_key="").send()
        self.assertEqual(str(refused.exception), NOT_SET_UP_TEXT)
        self.ntfy.fail = True
        with self.assertRaises(ReportDropError) as failed, self.assertLogs("app.services.report_drop", logging.WARNING):
            await self.drop().send()
        self.assertEqual(str(failed.exception), SEND_FAILED_TEXT)

    async def test_nothing_is_polled_without_the_private_key(self) -> None:
        drop = self.drop()
        self.assertFalse(drop.receiving)
        await drop.run()  # returns at once: not the developer's PC
        self.assertEqual(self.ntfy.requests, [])


class KeyToolTests(unittest.TestCase):
    def test_makes_a_pair_and_never_replaces_one(self) -> None:
        # Always --data at a temporary folder: never the real data folder's key. Its lines are
        # kept out of the test output.
        with tempfile.TemporaryDirectory() as folder, contextlib.redirect_stdout(
            io.StringIO()
        ), contextlib.redirect_stderr(io.StringIO()):
            data = Path(folder)
            self.assertEqual(make_key(["--data", str(data)]), 0)
            key = load_private_key(data / KEY_FILE)
            self.assertIsNotNone(key)
            self.assertEqual(make_key(["--data", str(data)]), 1)  # there already
            self.assertEqual(make_key(["--data", str(data), "--force"]), 0)


if __name__ == "__main__":
    unittest.main()
