"""Settings in the app, page 4: the download program (`/v1/download-program…`,
app/services/phone/download_program.py), with the real settings store and a fake remote test."""

from __future__ import annotations

import logging
import tempfile
import unittest
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from app.database import Database
from app.models import DownloadMode, PairedPhone, RemoteKind, Settings
from app.services.phone.download_program import OWN_TEXT, PhoneDownloadProgram
from app.services.phone.server import Reply, Request
from app.services.qbittorrent_local import may_point_here, set_up_by_airgrabber
from app.services.qbittorrent_webui import USERNAME
from app.services.remote import RemoteError
from app.services.settings import SettingsService

NOW = datetime(2026, 11, 29, 13, 0, tzinfo=UTC)
URL = "http://192.168.1.10:8080"
PASSWORD = "nas-password-secret"


def phone(manager: bool) -> PairedPhone:
    return PairedPhone(
        id="dev1", name="Tablet", token_hash="h", profile_id=1, paired_at=NOW, manager=manager
    )


class FakeRemote:
    def __init__(self) -> None:
        self.tested: list[Settings | None] = []
        self.error: RemoteError | None = None

    async def test(self, settings: Settings | None = None) -> str:
        self.tested.append(settings)
        if self.error is not None:
            raise self.error
        return "qBittorrent v5.0.2"


class ProgramCase(unittest.IsolatedAsyncioTestCase):
    app_mode = False

    async def asyncSetUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.tmp = Path(folder.name)
        self.db = await Database.open(self.tmp / "library.db")
        self.addAsyncCleanup(self.db.close)
        self.settings = await SettingsService.load(self.db.settings)
        await self.settings.update(download_dir=str(self.tmp))
        self.remote = FakeRemote()
        self.routes = PhoneDownloadProgram(
            self.settings, self.remote, app_mode=lambda: self.app_mode
        ).routes()

    async def ask(
        self, method: str, path: str, body: dict[str, Any] | None = None, *, manager: bool = True
    ) -> Reply:
        handler = self.routes[(method, path)]
        return await handler(Request(method, path, {}, body or {}, phone(manager)))

    async def change(self, body: dict[str, Any]) -> Reply:
        return await self.ask("PATCH", "/v1/download-program", body)


class ReadTests(ProgramCase):
    async def test_the_page(self) -> None:
        await self.settings.update(
            download_mode=DownloadMode.REMOTE,
            remote_url=URL,
            remote_username="beau",
            remote_password=PASSWORD,
            remote_destination="/downloads/tv",
        )
        reply = await self.ask("GET", "/v1/download-program", manager=False)
        self.assertEqual(reply.status, 200)
        body = reply.body
        self.assertEqual(body["mode"], "remote")
        self.assertEqual(body["modes"], ["remote", "folder"])  # no APP here
        remote = body["remote"]
        self.assertEqual(remote["kind"], "qbittorrent")
        self.assertEqual(
            remote["kinds"],
            [
                {"id": "synology", "name": "Download Station"},
                {"id": "qbittorrent", "name": "qBittorrent"},
                {"id": "transmission", "name": "Transmission"},
            ],
        )
        self.assertEqual((remote["url"], remote["username"]), (URL, "beau"))
        self.assertIs(remote["has_password"], True)
        self.assertEqual(remote["destination"], "/downloads/tv")
        self.assertIs(remote["airgrabbers_own"], False)
        self.assertEqual(body["folder"], {"path": str(self.tmp), "films_path": ""})
        self.assertNotIn(PASSWORD, repr(body))


class AppModeTests(ProgramCase):
    app_mode = True

    async def test_offered_on_a_windows_pc(self) -> None:
        body = (await self.ask("GET", "/v1/download-program")).body
        self.assertEqual(body["modes"], ["app", "remote", "folder"])
        reply = await self.change({"mode": "app"})
        self.assertEqual(reply.status, 200)
        self.assertIs(self.settings.current.download_mode, DownloadMode.APP)


class ChangeTests(ProgramCase):
    async def test_the_remote_form(self) -> None:
        reply = await self.change(
            {
                "mode": "remote",
                "remote": {
                    "kind": "transmission",
                    "url": f" {URL}/ ",
                    "username": " beau ",
                    "password": PASSWORD,
                    "verify_tls": False,
                    "destination": "/downloads/tv",
                    "films_destination": "/downloads/films",
                },
            }
        )
        self.assertEqual(reply.status, 200)
        current = self.settings.current
        self.assertIs(current.download_mode, DownloadMode.REMOTE)
        self.assertIs(current.remote_kind, RemoteKind.TRANSMISSION)
        self.assertEqual(current.remote_url, URL)
        self.assertEqual(current.remote_username, "beau")
        self.assertEqual(current.remote_password.get_secret_value(), PASSWORD)
        self.assertIs(current.remote_verify_tls, False)
        self.assertEqual(current.movie_remote_destination, "/downloads/films")
        reply = await self.change({"remote": {"password": ""}})
        self.assertIs(reply.body["remote"]["has_password"], False)

    async def test_the_folder_mode(self) -> None:
        films = self.tmp / "films"
        films.mkdir()
        reply = await self.change({"mode": "folder", "folder": {"films_path": str(films)}})
        self.assertEqual(reply.status, 200)
        self.assertEqual(self.settings.current.movie_download_dir, films)
        reply = await self.change({"folder": {"films_path": ""}})
        self.assertIsNone(self.settings.current.movie_download_dir)

    async def test_a_folder_that_isnt_there(self) -> None:
        reply = await self.change({"folder": {"path": str(self.tmp / "nowhere")}})
        self.assertEqual(reply.status, 400)
        self.assertIn("can't find that folder", reply.body["message"])
        self.assertEqual(self.settings.current.download_dir, self.tmp)

    async def test_what_is_only_shown_may_come_back(self) -> None:
        reply = await self.change(
            {"modes": ["x"], "remote": {"has_password": True, "kinds": [], "airgrabbers_own": True}}
        )
        self.assertEqual(reply.status, 200)

    async def test_all_or_nothing(self) -> None:
        bad: list[dict[str, Any]] = [
            {"mode": "app"},  # not offered here
            {"mode": "ftp"},
            {"remote": {"kind": "utorrent"}},
            {"remote": {"verify_tls": "no"}},
            {"remote": {"url": 8080}},
            {"remote": {"port": 8080}},
            {"remote": []},
            {"folder": {"path": ""}},
            {"colour": "red"},
            {"mode": "remote", "remote": {"url": "nas:8080"}},
        ]
        for body in bad:
            with self.subTest(body=body):
                reply = await self.change(body)
                self.assertEqual(reply.status, 400)
                self.assertEqual(reply.body["error"], "bad_request")
        self.assertIs(self.settings.current.download_mode, DownloadMode.FOLDER)
        self.assertEqual(self.settings.current.remote_url, "")

    async def test_a_bad_address_says_so(self) -> None:
        reply = await self.change({"remote": {"url": "nas"}})
        self.assertIn("http://192.168.1.10:8080", reply.body["message"])

    async def test_for_a_manager(self) -> None:
        for method, path in (
            ("PATCH", "/v1/download-program"),
            ("POST", "/v1/download-program/test"),
        ):
            with self.subTest(path=path):
                reply = await self.ask(method, path, {"mode": "remote"}, manager=False)
                self.assertEqual(reply.status, 403)
        self.assertIs(self.settings.current.download_mode, DownloadMode.FOLDER)
        self.assertEqual(self.remote.tested, [])

    async def test_logs_never_hold_values(self) -> None:
        with self.assertLogs("app.services.phone.download_program", logging.INFO) as logs:
            await self.change({"remote": {"url": URL, "password": PASSWORD, "username": "beau"}})
        text = "\n".join(logs.output)
        for secret in (PASSWORD, "192.168", "beau"):
            self.assertNotIn(secret, text)


class TestTests(ProgramCase):
    async def test_the_fields_sent_over_the_stored_ones(self) -> None:
        await self.settings.update(remote_url=URL, remote_password=PASSWORD)
        reply = await self.ask(
            "POST", "/v1/download-program/test", {"remote": {"username": "beau"}}
        )
        self.assertEqual(reply.body, {"ok": True, "message": "qBittorrent v5.0.2"})
        (form,) = self.remote.tested
        assert form is not None
        self.assertEqual(form.remote_username, "beau")
        self.assertEqual(form.remote_password.get_secret_value(), PASSWORD)
        self.assertEqual(self.settings.current.remote_username, "")  # nothing stored

    async def test_the_stored_password_never_goes_elsewhere(self) -> None:
        await self.settings.update(remote_url=URL, remote_password=PASSWORD)
        for remote in ({"url": "http://evil.example:8080"}, {"kind": "transmission"}):
            with self.subTest(remote=remote):
                await self.ask("POST", "/v1/download-program/test", {"remote": remote})
                form = self.remote.tested[-1]
                assert form is not None
                self.assertEqual(form.remote_password.get_secret_value(), "")
        await self.ask("POST", "/v1/download-program/test", {"remote": {"url": URL + "/"}})
        form = self.remote.tested[-1]
        assert form is not None
        self.assertEqual(form.remote_password.get_secret_value(), PASSWORD)  # the same address

    async def test_a_new_address_without_a_password_clears_it(self) -> None:
        await self.settings.update(remote_url=URL, remote_password=PASSWORD)
        reply = await self.change({"remote": {"url": "http://192.168.1.99:8080"}})
        self.assertIs(reply.body["remote"]["has_password"], False)

    async def test_a_failure_is_its_sentence(self) -> None:
        self.remote.error = RemoteError("qBittorrent didn't answer")
        reply = await self.ask("POST", "/v1/download-program/test", {"remote": {"url": URL}})
        self.assertEqual(reply.body, {"ok": False, "message": "qBittorrent didn't answer"})

    async def test_a_bad_address_is_not_tried(self) -> None:
        reply = await self.ask("POST", "/v1/download-program/test", {"remote": {"url": "nas"}})
        self.assertIs(reply.body["ok"], False)
        self.assertEqual(self.remote.tested, [])


class OwnQBittorrentTests(ProgramCase):
    """The qBittorrent AirGrabber set up on this PC: its settings are AirGrabber's, but a device
    may always switch to another program (4.0.0: a new user with a NAS couldn't)."""

    OWN_URL = "http://127.0.0.1:8090"

    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        await self.settings.update(
            download_mode=DownloadMode.REMOTE,
            remote_kind=RemoteKind.QBITTORRENT,
            remote_url=self.OWN_URL,
            remote_username=USERNAME,
            remote_password=PASSWORD,
        )

    def assert_left_it(self, reply: Reply) -> None:
        self.assertEqual(reply.status, 200, reply.body)
        self.assertIs(reply.body["remote"]["airgrabbers_own"], False)
        current = self.settings.current
        self.assertFalse(set_up_by_airgrabber(current))
        # The setup never points AirGrabber back at it (qbittorrent_local).
        self.assertFalse(may_point_here(current, fresh=False))
        self.assertFalse(may_point_here(current, fresh=True))

    async def test_to_download_station_on_a_nas(self) -> None:
        reply = await self.change(
            {"remote": {"kind": "synology", "url": "http://192.168.1.20:5000",
                        "username": "beau", "password": "nas-password"}}
        )
        self.assert_left_it(reply)
        current = self.settings.current
        self.assertIs(current.remote_kind, RemoteKind.SYNOLOGY)
        self.assertEqual(current.remote_url, "http://192.168.1.20:5000")
        self.assertEqual(current.remote_password.get_secret_value(), "nas-password")

    async def test_another_program_alone_leaves_the_password_behind(self) -> None:
        reply = await self.change({"remote": {"kind": "transmission"}})
        self.assert_left_it(reply)
        self.assertIs(reply.body["remote"]["has_password"], False)

    async def test_another_address_alone_leaves_the_password_behind(self) -> None:
        reply = await self.change({"remote": {"url": "http://192.168.1.20:8080"}})
        self.assert_left_it(reply)
        self.assertIs(reply.body["remote"]["has_password"], False)

    async def test_what_keeps_pointing_at_it_is_refused(self) -> None:
        for change in (
            {"url": "http://127.0.0.1:9999"},  # its port
            {"url": "http://localhost:8090/"},  # still this PC
            {"username": "someone"},
            {"password": "another"},
            {"password": ""},
            {"destination": "/x"},
            {"verify_tls": False},
            {"kind": "qbittorrent", "username": "someone"},
        ):
            with self.subTest(fields=sorted(change)):
                reply = await self.change({"remote": change})
                self.assertEqual(reply.status, 400)
                self.assertEqual(reply.body["message"], OWN_TEXT)
                self.assertNotIn("on the PC", reply.body["message"])
        current = self.settings.current
        self.assertEqual(
            (current.remote_url, current.remote_username), (self.OWN_URL, USERNAME)
        )
        self.assertEqual(current.remote_password.get_secret_value(), PASSWORD)

    async def test_the_way_of_downloading_still_changes(self) -> None:
        self.assertEqual((await self.change({"mode": "folder"})).status, 200)


if __name__ == "__main__":
    unittest.main()
