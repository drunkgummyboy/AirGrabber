"""The phone connection as a whole: pairing, the finder, turning it on and off (for real, on free
ports with a raw TLS client). Its Settings page: tests/test_phone_settings_page.py (the window's
packages stay out of this file: the Linux leg runs it, tools/server_tests.py)."""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import json
import logging
import os
import socket
import ssl
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast
from unittest import mock

import httpx

from app import __version__
from app.config import AppPaths
from app.database import Database
from app.i18n import t
from app.models import FAMILY, MANAGER, VIEWER_BEFORE, ProfileColour
from app.player_host.client import PlayServer
from app.services import SettingsService
from app.services.backup import settings_for_backup
from app.services.phone.certificate import ensure_certificate
from app.services.phone.firewall import NetworkCheck, NetworkFacts
from app.services.phone.companion_app import PHONE_APP_URL
from app.services.phone.server import PORTS, Handler, Reply, Request, is_home_address
from app.services.phone.phone_app import PhoneAppRoutes
from app.services.phone.service import (
    server_details,
    CERTIFICATE_REMADE_TEXT,
    FINDER_BUSY_TEXT,
    FINDER_PORTS,
    FIREWALL_BLOCKS_TEXT,
    PUBLIC_NETWORK_TEXT,
    ENABLED_MARKER,
    MAX_PHONE_NAME,
    NEEDS_LIBRARY_TEXT,
    NO_LIBRARY_TEXT,
    NO_PLEX_TEXT,
    PACKAGES_MISSING_TEXT,
    PORT_BUSY_TEXT,
    START_FAILED_TEXT,
    PairingUnavailable,
    PhoneService,
    home_only,
    ranked_addresses,
)
from app.services.phone_app import PhoneApp
from app.services.profiles import ProfileService
from tests import HAS_WINDOW

HOME = "192.168.1.20"
RUN_WAIT_S = 10.0  # the longest `run_a_moment(until_running=True)` waits for the start
PLEX_TOKEN = "made-up-plex-token"
PLEX = {
    "plex_token": PLEX_TOKEN,
    "plex_server_uri": "https://192-168-1-5.abc.plex.direct:32400",
    "plex_server_id": "a1b2",
    "plex_server_name": "Alex-NAS",
}


def _free_port(kind: socket.SocketKind = socket.SOCK_STREAM) -> int:
    with socket.socket(socket.AF_INET, kind) as probe:
        probe.bind(("127.0.0.1", 0))
        return int(probe.getsockname()[1])


class ServiceCase(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.paths = AppPaths(root=self.root)
        (self.root / ENABLED_MARKER).touch()
        self.db = await Database.open(self.root / "library.db")
        self.addAsyncCleanup(self.db.close)
        self.settings = await SettingsService.load(self.db.settings)
        await self.settings.update(plex_token=PLEX_TOKEN)  # no Plex, no phone app
        self.profiles = ProfileService(self.db.profiles, self.settings, mock.AsyncMock())
        await self.profiles.load()
        self.port = _free_port()
        self.finder_port = _free_port(socket.SOCK_DGRAM)
        self.tls = ssl.create_default_context()
        self.tls.check_hostname = False
        self.tls.verify_mode = ssl.CERT_NONE
        self.network: NetworkFacts | None = None  # what the fake network check says
        self.network_checks = 0
        self.service = self.make_service()

    async def fake_network_check(self) -> NetworkFacts | None:
        self.network_checks += 1
        return self.network

    def make_service(
        self, routes: dict[tuple[str, str], Handler] | None = None
    ) -> PhoneService:
        service = PhoneService(
            self.settings,
            self.paths,
            self.profiles,
            routes_factory=lambda: routes or {},
            port=self.port,
            finder_port=self.finder_port,
            addresses=lambda: [HOME],
            network_check=self.fake_network_check,
        )
        self.addAsyncCleanup(service.aclose)
        return service

    async def ask(
        self,
        method: str,
        path: str,
        body: dict[str, Any] | None = None,
        token: str | None = None,
        headers: dict[str, str] | None = None,
    ) -> tuple[int, dict[str, Any]]:
        reader, writer = await asyncio.open_connection("127.0.0.1", self.port, ssl=self.tls)
        data = b"" if body is None else json.dumps(body).encode()
        head = f"{method} {path} HTTP/1.1\r\nContent-Length: {len(data)}\r\n"
        if token is not None:
            head += f"Authorization: Bearer {token}\r\n"
        for name, value in (headers or {}).items():
            head += f"{name}: {value}\r\n"
        writer.write(head.encode() + b"\r\n" + data)
        await writer.drain()
        raw = await asyncio.wait_for(reader.read(), 5)
        writer.close()
        with contextlib.suppress(OSError):
            await writer.wait_closed()
        first, _, rest = raw.partition(b"\r\n\r\n")
        return int(first.split(b" ")[1]), json.loads(rest)

    async def viewer_person(self) -> int:
        """A second person with what a viewer's phone could do (rights are per person)."""
        person = next((one for one in self.profiles.people if one.name == "Viewer"), None)
        if person is None:
            person = await self.profiles.add("Viewer", ProfileColour.GREEN)
            await self.profiles.set_rights(person.id, VIEWER_BEFORE)
        return person.id

    async def pair(
        self, name: Any = "Living room phone", person: int | None = None
    ) -> tuple[int, dict[str, Any]]:
        code = json.loads(self.service.new_pairing_payload(person))["code"]
        return await self.ask("POST", "/v1/pair", {"code": code, "name": name})

    async def port_is_open(self) -> bool:
        try:
            _, writer = await asyncio.open_connection("127.0.0.1", self.port)
        except OSError:
            return False
        writer.close()
        with contextlib.suppress(OSError):
            await writer.wait_closed()
        return True

    async def run_a_moment(self, service: PhoneService, *, until_running: bool = False) -> None:
        """Run `service` a moment, then stop the run. `until_running`: wait for it to be running
        (at most RUN_WAIT_S): a busy PC makes the certificate slowly, past a fixed 0.2 s.
        Otherwise 0.2 s, for the tests that nothing starts in."""
        task = asyncio.create_task(service.run())
        if until_running:
            deadline = asyncio.get_running_loop().time() + RUN_WAIT_S
            while not service.running and asyncio.get_running_loop().time() < deadline:
                await asyncio.sleep(0.02)
        else:
            await asyncio.sleep(0.2)
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task

    async def find(self, question: bytes) -> bytes | None:
        """What the finder answers to `question`, or None when it stays quiet."""
        loop = asyncio.get_running_loop()
        answered: asyncio.Future[bytes] = loop.create_future()

        class Asking(asyncio.DatagramProtocol):
            def datagram_received(self, data: bytes, addr: tuple[str | Any, int]) -> None:
                if not answered.done():
                    answered.set_result(data)

        transport, _ = await loop.create_datagram_endpoint(
            Asking, remote_addr=("127.0.0.1", self.finder_port)
        )
        try:
            transport.sendto(question)
            return await asyncio.wait_for(answered, 0.5)
        except TimeoutError:
            return None
        finally:
            transport.close()


class PairingTests(ServiceCase):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        await self.settings.update(**PLEX)
        await self.service.set_on(True)

    async def test_pair_with_good_code_returns_token_and_plex(self) -> None:
        status, body = await self.pair()
        self.assertEqual(status, 200)
        phone = self.service.phones()[0]
        self.assertEqual(phone.name, "Living room phone")
        self.assertEqual(
            body,
            {
                "token": body["token"],
                "phone_id": phone.id,
                "manager": True,
                "rights": MANAGER.model_dump(mode="json"),
                "api_version": 1,
                "app_version": __version__,
                "plex": {
                    # What the PC itself uses, and beside it the LAN address its plex.direct
                    # name spells, plain (plex_address.py).
                    "uri": PLEX["plex_server_uri"],
                    "lan_uri": "http://192.168.1.5:32400",
                    "token": PLEX_TOKEN,
                    "server_id": "a1b2",
                    "server_name": "Alex-NAS",
                },
                "library": "plex",
                "folders": False,  # the folders aren't on: no Downloaded shelf
                "library_view": None,  # one source: no "two parts or one list" choice
                "library_view_device": "pc",  # no choice of its own yet
                "phone_copies": False,  # no copy maker here
                "find": True,  # this PC can search (`/v1/find`)
                "search_all": True,  # `/v1/search` (search_all.py)
                "person": True,  # and has the actor page (`/v1/person`) and `progress`
                "title": True,  # and the title page (`/v1/title`)
                "settings": True,  # and the phone's Settings screen (`/v1/settings`)
                "cast_sound": False,  # no Cast sound streams here
                "cast_link": False,  # no cast links here either
                # Where the phone checks for, and fetches, a newer Companion.
                "app_update": {
                    "version_url": (
                        "https://github.com/drunkgummyboy/AirGrabber/releases/download/"
                        "phone-app/version.json"
                    ),
                    "apk_url": PHONE_APP_URL,
                },
                "events": True,  # `GET /v1/events` (app/services/notices.py)
                "requests": True,
                "devices": True,  # `/v1/devices…` (manage.py)
                "invites": True,  # typed invite codes (invites.py)
                "device_facts": True,  # kind, app_version, last_seen, update_waiting (devices.py)
                "tv_people": True,  # X-Companion-Person, tv_person (tv_people.py, 2026-12-27)
                "tv_orders": True,  # Send to the TV app (tv_orders.py, 2026-12-30)
                "update_channel": False,  # Release or Beta (docs/companion/2026-12-31-release-and-beta-contract.md): not offered here
                "card_details": True,  # `details=1` on the cards (card_details.py)
                "age_mark": True,  # `age` / `age_country` on /v1/title
                "play_tracks": True,  # GET /v1/play/{key}/tracks
                "remove_ready_films": True,  # phone.remove_ready_films on /v1/settings (2026-12-28)
                "move_to": True,  # "Move to …": /v1/move-places, /v1/move-to… (2026-12-28)
                "add_magnet": False,  # POST /v1/downloads/magnet: only where a magnet can go somewhere (add_magnet.py)
                "finder_any": True,  # the finder answers `AGC? *` while an invite works
                "shortlist_keys": True,  # one row per film, `keys` per item (shortlist.py)
                "report_send": True,  # "Send to the developer…" (report_send.py)
                "report_note": True,  # …with the sender's own words (the optional `note`)
                "phone_copy_list": False,  # no copy maker here
                "report_health": True,  # …and the app's own numbers (the optional `app_health`)
                "releases_hidden": True,  # /v1/releases' `hidden` and sites' `web_url` (downloads.py)
                "missing_runs": True,  # how far Download missing is, and Stop (shows.py)
                "fix_show_match": True,  # a show matched to the wrong one (find.py)
                "now_playing": True,  # what plays on a TV (`/v1/now-playing`, now_playing.py)
                "whos_who": True,  # `GET /v1/play/{key}/who` (whos_who.py)
                "tracking": True,  # the tablet's My shows (`/v1/shows`, shows.py)
                "browse_without_library": True,  # the calendar, search and Download without one
                "plex_setup": True,  # Settings in the app: Plex (`/v1/plex…`, plex_setup.py)
                "search_sites": True,  # page 2: the search sites (search_sites.py)
                "folder_setup": True,  # page 3: the folders (folder_setup.py)
                "download_program": True,  # page 4: the download program (download_program.py)
                "play": True,  # stage 4: the standalone player's routes (play.py)
                "forge_pages": True,  # MediaForge's pages (forge_pages.py)
                "forge_naming": True,  # its naming page and library tools (forge_pages.py)
                "calendar_parity": True,  # Coming up's notes and suggestions (coming_up.py)
                "calendar_films": True,  # the calendar's films (calendar_films.py)
                "calendar_on_its_way": True,  # `on_its_way` beside `note: "downloaded"` (coming_up.py)
                "journey": True,  # `/v1/downloads/journey` (journey.py)
                "journey_release": True,  # `release` on a journey title and its downloads
                "releases_early": True,  # `/v1/releases` `early` / `search_id`, answers' `searching`
                "release_facts": True,  # releases' `site`, `version`, `speed`, `tags`, `warnings`
                "release_had": True,  # releases' `had`, `replaces` on `/v1/releases`
                "stop_looking": True,  # `DELETE /v1/downloads/looking/{key}`, titles' `stop_looking`
                "other_audio": True,  # titles' `other_audio`, `DELETE /v1/downloads/audio/{row}`
                "replace_download": True,  # `/v1/grab`'s `replaces`, titles' `downloads`, DELETE /v1/downloads/{row}
                "bell": True,  # `/v1/bell…` (bell.py)
                "downloads_page": True,  # the PC's Downloads page (downloads_page.py)
                "downloads_count": True,  # the ⬇ badge's count (downloads_page.py)
                "live": True,  # `POST /v1/downloads/watching`, notice `downloads_changed` (downloads_live.py)
                "shows_undo": True,  # Undo after "Remove show" (shows.py)
                "library_page": True,  # the window's Library page (library_page.py)
                "library_check": True,  # Check now: POST /v1/library/check, `checking` (library_check.py)
                "continue_actions": True,  # Continue watching's Mark as watched / Remove
                "plex_fix_match": True,  # Plex films Plex got wrong: their look and Fix match
                "downloads_more": True,  # the Downloads page's meta line, Choose…, the folder
                "spotlight": True,  # the window's band (frame.py)
                "status_line": True,  # the window's status bar and badges (frame.py)
                "news": True,  # `GET /v1/news` (news.py)
                "looks": True,  # the window's look and page choices (looks.py)
                "watchlist_words": True,  # the window's film card words (watchlist.py)
                "settings_overview": True,  # Settings → Overview's cards (overview.py)
                "prowlarr_panel": True,  # Quality & sources' Prowlarr panel (search_sites.py)
                "prowlarr_use_own": True,  # `use_own` and POST …/prowlarr-use-own (search_sites.py)
                "prowlarr_use_old": True,  # `use_old` and POST …/prowlarr-use-old (search_sites.py)
                "forge_rows": True,  # MediaForge's queue as the window's bands (forge_rows.py)
                "sorting_page": True,  # the rules' rows and the watch status (forge_pages.py)
                "sorting_boxes": True,  # Sorting's Ignored and AirGrabber's downloads (forge_sorting.py)
                "forge_scan": True,  # Look for new downloads now (forge_extras.py)
                "forge_rule_preview": True,  # the rule editor's preview
                "forge_top": True,  # "Use top results"
                "video_tools": True,  # `/v1/video-tools…`
                "title_more": True,  # the info windows' keys, dates, sites and ★ (title, releases)
                "title_similar": True,  # `similar` in `GET /v1/title` (title.py)
                "library_genres": True,  # `genre` / `genres` on `GET /v1/library-page`
                "library_filters": True,  # `quality`, `watched`, `years`, … and `count` on it
                "find_by_id": True,  # a title the run forgot is asked of TMDB by its id (find.py)
                "episode_have": True,  # `have`, `counts`, `summary` on a series' episodes (find.py)
                "episode_watch": True,  # `seen`, `position_ms`, `still_url` … and `specials` (find.py)
                "calendar_needs_you": True,  # `needs_you` on a Coming up episode (coming_up.py)
                "upgrade_folders": True,  # Upgrade for a folder-only film (upgrade.py)
                "forge_page_choices": True,  # MediaForge's page choices (forge_rows.py)
                "forge_activity": True,  # MediaForge's History › Activity (forge_activity.py)
                "library_setup": True,  # Set up my library on this PC (pc_library.py)
                "setup_shows": True,  # the first start's shows without a TMDB key (setup_shows.py)
                "use_instead": True,  # Use qBittorrent instead / Use <program> again (pc_settings.py)
                "people": True,  # the people sharing AirGrabber (people.py)
                "watchlist": True,  # the person's film watchlist (watchlist.py)
                "discover_shelves": True,  # the window's Discover / Movies shelves (discover.py)
                "for_you_waiting": True,  # the "For you" rows on the home (for_you.py)
                "for_you_finish": True,
                "for_you_coming_back": True,
                "for_you_hidden_gems": True,
                "store_python_move": True,  # "Try moving again" off the Store's Python (store_move.py)
                "notice_ids": True,  # the pop-up cards: ids and a poster on the automatic / stuck notices
                "reinstall": False,  # "Install AirGrabber again" (reinstall.py): off without the service
                "self_check": False,  # the check after an update (self_check.py): off without the service
                "delete_files": False,  # Delete files (delete_files.py): off without MediaForge's side
                "discover_hide": True,  # `/v1/settings`' hidden languages and genres
                "pc_settings": True,  # the rest of the PC's Settings (pc_settings.py)
                "upgrade": True,  # Library's Upgrade through /v1/releases (upgrade.py)
                "forge_more": True,  # CC, Leave it alone, the preset card (forge_more.py)
                "forge_run": True,  # MediaForge's progress dock (forge_run.py)
                "pc_status": True,  # the PC's version and updates (pc_status.py)
                "accounts": True,  # the keys and accounts (accounts.py)
                "backup": True,  # backups saved and loaded from the app (backup_page.py)
                "send_to": True,  # Send to phone for another phone (send_to.py)
                "shows_tools": True,  # check now, gaps, import (shows_tools.py)
                "report": True,  # the problem report (report_page.py)
                "server": server_details("window"),  # a start with the window
                # No "play_port": no play link server here (an older PC's answer: 58762).
            },
        )
        self.assertTrue(body["token"])

    async def test_pair_with_used_code_refused(self) -> None:
        code = json.loads(self.service.new_pairing_payload())["code"]
        first, _ = await self.ask("POST", "/v1/pair", {"code": code, "name": "One"})
        second, body = await self.ask("POST", "/v1/pair", {"code": code, "name": "Two"})
        self.assertEqual(first, 200)
        self.assertEqual(second, 401)
        self.assertEqual(body["error"], "not_paired")
        self.assertIn("new code", body["message"])
        self.assertEqual([phone.name for phone in self.service.phones()], ["One"])

    async def test_pair_with_a_made_up_code_refused(self) -> None:
        self.service.new_pairing_payload()
        status, _ = await self.ask("POST", "/v1/pair", {"code": "guess", "name": "Thief"})
        self.assertEqual(status, 401)
        self.assertEqual(self.service.phones(), ())

    async def test_pair_without_plex_says_null(self) -> None:
        # The code was made while Plex was connected; Plex went before the phone scanned it.
        code = json.loads(self.service.new_pairing_payload())["code"]
        await self.settings.update(plex_token="")
        status, body = await self.ask("POST", "/v1/pair", {"code": code, "name": "Phone"})
        self.assertEqual(status, 200)
        self.assertIsNone(body["plex"])

    async def test_no_code_without_plex(self) -> None:
        await self.settings.update(plex_token="")
        with self.assertRaises(PairingUnavailable) as caught:
            self.service.new_pairing_payload()
        self.assertEqual(str(caught.exception), NEEDS_LIBRARY_TEXT)

    async def test_pair_before_plex_found_its_server_says_null(self) -> None:
        await self.settings.update(plex_server_uri="")
        _, body = await self.pair()
        self.assertIsNone(body["plex"])

    async def test_pair_with_anything_but_text_is_a_bad_request(self) -> None:
        code = json.loads(self.service.new_pairing_payload())["code"]
        bodies: tuple[dict[str, Any], ...] = (
            {"code": 1, "name": "Phone"},
            {"code": code, "name": 1},
            {"code": [code], "name": "Phone"},
            {"code": code, "name": None},
            {"code": code},
            {"name": "Phone"},
            {},
        )
        for body in bodies:
            with self.subTest(body=body):
                status, answer = await self.ask("POST", "/v1/pair", body)
                self.assertEqual(status, 400)
                self.assertEqual(answer["error"], "bad_request")
        self.assertEqual(self.service.phones(), ())
        status, _ = await self.ask("POST", "/v1/pair", {"code": code, "name": "Phone"})
        self.assertEqual(status, 200)  # none of them used the code up

    async def test_a_phones_name_is_kept_to_a_sensible_size(self) -> None:
        await self.pair("  A\tvery\n" + "long " * 200)
        name = self.service.phones()[0].name
        self.assertLessEqual(len(name), MAX_PHONE_NAME)
        self.assertTrue(name.startswith("A very long"))
        self.assertEqual(name, name.strip())
        self.assertTrue(name.isprintable())

    async def test_a_phone_without_a_name_gets_one(self) -> None:
        await self.pair("  \n ")
        self.assertEqual(self.service.phones()[0].name, "Phone")

    async def test_phone_follows_the_current_profile(self) -> None:
        other = await self.profiles.add("Sam", ProfileColour.GREEN)
        first = self.profiles.current_id
        await self.pair("First phone")
        await self.profiles.switch(other.id)
        await self.pair()
        self.assertEqual(self.service.phones()[1].profile_id, other.id)
        await self.profiles.switch(first)  # the PC moves on; the phone stays with its person
        self.assertEqual(self.service.phones()[1].profile_id, other.id)

    async def test_the_very_first_device_is_the_first_managers(self) -> None:
        other = await self.profiles.add("Sam", ProfileColour.GREEN)
        first = self.profiles.current_id
        await self.profiles.switch(other.id)  # a Family person is selected on the PC
        _, body = await self.pair("First phone")
        self.assertEqual(self.service.phones()[0].profile_id, first)
        self.assertIs(body["manager"], True)

    async def test_a_code_made_for_a_person(self) -> None:
        other = await self.profiles.add("Sam", ProfileColour.GREEN)
        _, body = await self.pair("Sam's phone", other.id)
        self.assertEqual(self.service.phones()[0].profile_id, other.id)
        self.assertEqual(body["rights"], FAMILY.model_dump(mode="json"))
        self.assertIs(body["manager"], False)

    async def test_hello_is_pairs_answer_without_the_token(self) -> None:
        _, paired = await self.pair()
        status, hello = await self.ask("GET", "/v1/hello", token=paired["token"])
        self.assertEqual(status, 200)
        self.assertEqual(hello, {k: v for k, v in paired.items() if k != "token"})

    async def test_hello_brings_the_current_plex_details(self) -> None:
        _, paired = await self.pair()
        await self.settings.update(plex_server_uri="https://new.plex.direct:32400")
        _, hello = await self.ask("GET", "/v1/hello", token=paired["token"])
        self.assertEqual(hello["plex"]["uri"], "https://new.plex.direct:32400")

    async def test_a_shared_servers_own_token_goes_to_the_phone(self) -> None:
        # A Plex Home or shared server takes its own token: the phone gets that one.
        await self.settings.update(plex_server_token="fake-shared-server-token")
        status, paired = await self.pair()
        self.assertEqual(status, 200)
        self.assertEqual(paired["plex"]["token"], "fake-shared-server-token")
        _, hello = await self.ask("GET", "/v1/hello", token=paired["token"])
        self.assertEqual(hello["plex"]["token"], "fake-shared-server-token")

    async def test_hello_says_retire_is_offered_where_stopping_is(self) -> None:
        from app.services.phone import server_control
        from app.services.phone.server_control import ServerControl

        _, paired = await self.pair()
        self.assertNotIn("retire", paired)  # no hidden server here: nothing to retire
        control = ServerControl()
        self.service.server_control = control
        with (
            mock.patch.object(sys, "platform", "win32"),
            mock.patch.object(server_control, "in_image", return_value=False),
        ):
            control.attach(lambda _restart: None)
        _, hello = await self.ask("GET", "/v1/hello", token=paired["token"])
        self.assertEqual((hello["server_control"], hello["retire"]), ({}, {}))
        control.detach()
        _, hello = await self.ask("GET", "/v1/hello", token=paired["token"])
        self.assertNotIn("retire", hello)

    async def test_hello_says_the_release_or_beta_choice_is_offered(self) -> None:
        _, paired = await self.pair()
        self.assertIs(paired["update_channel"], False)  # nothing wired: not offered
        self.service.update_channel = lambda: True
        _, hello = await self.ask("GET", "/v1/hello", token=paired["token"])
        self.assertIs(hello["update_channel"], True)
        self.service.update_channel = lambda: False
        _, hello = await self.ask("GET", "/v1/hello", token=paired["token"])
        self.assertIs(hello["update_channel"], False)

    async def test_hello_needs_a_paired_phone(self) -> None:
        status, _ = await self.ask("GET", "/v1/hello")
        self.assertEqual(status, 401)

    async def test_disconnect_stops_the_phone_at_once(self) -> None:
        _, paired = await self.pair()
        await self.service.disconnect(paired["phone_id"])
        self.assertEqual(self.service.phones(), ())
        status, body = await self.ask("GET", "/v1/hello", token=paired["token"])
        self.assertEqual(status, 401)
        self.assertEqual(body["error"], "not_paired")

    async def test_the_code_holds_what_the_phone_needs_and_no_secret(self) -> None:
        text = self.service.new_pairing_payload()
        payload = json.loads(text)
        fingerprint = ensure_certificate(self.paths)[2]
        self.assertEqual(
            payload,
            {
                "v": 1,
                "id": self.settings.current.phone_pc_id,
                "hosts": [HOME],
                "port": self.port,
                "fp": fingerprint,
                "code": payload["code"],
            },
        )
        self.assertNotIn(PLEX_TOKEN, text)

    async def test_a_new_code_cancels_the_one_before(self) -> None:
        old = json.loads(self.service.new_pairing_payload())["code"]
        self.service.new_pairing_payload()
        status, _ = await self.ask("POST", "/v1/pair", {"code": old, "name": "Phone"})
        self.assertEqual(status, 401)

    async def test_nothing_secret_reaches_the_log(self) -> None:
        with self.assertLogs("app.services.phone", logging.DEBUG) as logs:
            logging.getLogger("app.services.phone").debug("start")
            code = json.loads(self.service.new_pairing_payload())["code"]
            _, body = await self.ask("POST", "/v1/pair", {"code": code, "name": "Phone"})
            await self.ask("GET", "/v1/hello", token=body["token"])
        everything = "\n".join(logs.output)
        for secret in (code, body["token"], PLEX_TOKEN):
            self.assertNotIn(secret, everything)

    async def test_later_tasks_routes_are_served(self) -> None:
        seen: list[Request] = []

        async def handler(request: Request) -> Reply:
            seen.append(request)
            return Reply(200, {"ok": True})

        await self.service.set_on(False)
        service = self.make_service({("GET", "/v1/thing"): handler})
        await service.set_on(True)
        self.service = service
        _, paired = await self.pair()
        status, _ = await self.ask("GET", "/v1/thing", token=paired["token"])
        self.assertEqual(status, 200)
        self.assertEqual(seen[0].phone, service.phones()[0])

    async def test_without_plex_every_route_but_hello_says_so(self) -> None:
        async def handler(request: Request) -> Reply:
            return Reply(200, {"ok": True})

        await self.service.set_on(False)
        service = self.make_service({("GET", "/v1/thing"): handler})
        await service.set_on(True)
        self.service = service
        _, paired = await self.pair()
        await self.settings.update(plex_token="")
        status, body = await self.ask("GET", "/v1/thing", token=paired["token"])
        self.assertEqual(
            (status, body), (409, {"error": "no_plex", "message": NO_PLEX_TEXT})
        )
        status, hello = await self.ask("GET", "/v1/hello", token=paired["token"])
        self.assertEqual(status, 200)
        self.assertIsNone(hello["plex"])
        await self.settings.update(plex_token=PLEX_TOKEN)
        status, _ = await self.ask("GET", "/v1/thing", token=paired["token"])
        self.assertEqual(status, 200)

    async def test_library_free_routes_answer_without_a_library_too(self) -> None:
        """My shows' list, switch and unfollowing (shows.py): paired devices only, as ever."""

        async def handler(request: Request) -> Reply:
            return Reply(200, {"ok": True})

        await self.service.set_on(False)
        service = PhoneService(
            self.settings,
            self.paths,
            self.profiles,
            routes_factory=lambda: {("GET", "/v1/thing"): handler},
            library_free_routes=lambda: {("GET", "/v1/shows"): handler},
            port=self.port,
            finder_port=self.finder_port,
            addresses=lambda: [HOME],
            network_check=self.fake_network_check,
        )
        self.addAsyncCleanup(service.aclose)
        await service.set_on(True)
        self.service = service
        _, paired = await self.pair()
        await self.settings.update(plex_token="")
        self.assertEqual(
            await self.ask("GET", "/v1/shows", token=paired["token"]), (200, {"ok": True})
        )
        status, _ = await self.ask("GET", "/v1/thing", token=paired["token"])
        self.assertEqual(status, 409)
        status, _ = await self.ask("GET", "/v1/shows")  # not paired
        self.assertEqual(status, 401)


CAN_FOLDERS = {"X-Companion-Can": "folder-library"}


class PhoneAppHelloTests(ServiceCase):
    async def test_hello_and_pair_say_which_phone_app_the_pc_has(self) -> None:
        await self.settings.update(**PLEX)
        await self.service.set_on(True)
        app = SimpleNamespace(refresh=mock.AsyncMock(), version_code=1081)
        self.service.phone_app = cast(PhoneApp, app)
        _, paired = await self.pair()
        self.assertEqual(paired["app_from_pc"], 1081)
        _, hello = await self.ask("GET", "/v1/hello", token=paired["token"])
        self.assertEqual(hello["app_from_pc"], 1081)
        self.assertGreaterEqual(app.refresh.await_count, 2)  # the folder is looked at each time
        app.version_code = None  # nothing to hand out: no key, the phone does as before
        _, hello = await self.ask("GET", "/v1/hello", token=paired["token"])
        self.assertNotIn("app_from_pc", hello)
        self.assertIn("app_update", hello)

    async def test_hello_says_where_flaresolverr_stands_where_the_pc_offers_it(self) -> None:
        await self.settings.update(**PLEX)
        await self.service.set_on(True)
        _, paired = await self.pair()
        _, hello = await self.ask("GET", "/v1/hello", token=paired["token"])
        self.assertNotIn("flaresolverr", hello)  # a PC without it says nothing
        self.service.flaresolverr = lambda: {"state": "off", "on": False, "can_switch": True}
        _, hello = await self.ask("GET", "/v1/hello", token=paired["token"])
        self.assertEqual(hello["flaresolverr"], {"state": "off", "on": False, "can_switch": True})

    async def test_hello_says_whether_install_again_is_offered(self) -> None:
        await self.settings.update(**PLEX)
        await self.service.set_on(True)
        _, paired = await self.pair()
        self.service.reinstall = SimpleNamespace(available=False)  # type: ignore[assignment]
        _, hello = await self.ask("GET", "/v1/hello", token=paired["token"])
        self.assertIs(hello["reinstall"], False)
        self.service.reinstall = SimpleNamespace(available=True)  # type: ignore[assignment]
        _, hello = await self.ask("GET", "/v1/hello", token=paired["token"])
        self.assertIs(hello["reinstall"], True)

    async def test_hello_says_whether_this_copy_checks_itself_after_an_update(self) -> None:
        await self.settings.update(**PLEX)
        await self.service.set_on(True)
        _, paired = await self.pair()
        self.service.self_check = SimpleNamespace(available=False)  # type: ignore[assignment]
        _, hello = await self.ask("GET", "/v1/hello", token=paired["token"])
        self.assertIs(hello["self_check"], False)
        self.service.self_check = SimpleNamespace(available=True)  # type: ignore[assignment]
        _, hello = await self.ask("GET", "/v1/hello", token=paired["token"])
        self.assertIs(hello["self_check"], True)

    async def test_hello_offers_delete_files_to_the_settings_right_while_mediaforge_runs(self) -> None:
        await self.settings.update(**PLEX)
        await self.service.set_on(True)
        _, paired = await self.pair()  # the first device is a manager
        self.service.delete_available = lambda: False
        _, hello = await self.ask("GET", "/v1/hello", token=paired["token"])
        self.assertIs(hello["delete_files"], False)
        self.service.delete_available = lambda: True
        _, hello = await self.ask("GET", "/v1/hello", token=paired["token"])
        self.assertIs(hello["delete_files"], True)
        other = await self.profiles.add("Sam", ProfileColour.GREEN)
        _, family = await self.pair("Sam's phone", other.id)  # no Settings right
        _, hello = await self.ask("GET", "/v1/hello", token=family["token"])
        self.assertIs(hello["delete_files"], False)

    async def test_the_route_answers_over_the_connection_with_no_library(self) -> None:
        folder = self.paths.phone_app
        folder.mkdir()
        (folder / "a.apk").write_bytes(b"apk")
        sha = hashlib.sha256(b"apk").hexdigest()
        (folder / "version.json").write_text(
            json.dumps({"versionCode": 7, "versionName": "4.1.0", "sha256": sha}), encoding="utf-8"
        )
        app = PhoneApp(mock.MagicMock(), folder, self.root)
        await self.settings.update(**PLEX)
        self.service = PhoneService(
            self.settings, self.paths, self.profiles,
            routes_factory=lambda: {},
            library_free_routes=PhoneAppRoutes(app).routes,
            port=self.port, finder_port=self.finder_port, addresses=lambda: [HOME],
            network_check=self.fake_network_check,
        )
        self.addAsyncCleanup(self.service.aclose)
        await self.service.set_on(True)
        _, paired = await self.pair()
        await self.settings.update(plex_token="")
        status, body = await self.ask("GET", "/v1/phone-app/version.json", token=paired["token"])
        self.assertEqual((status, body), (200, {"versionCode": 7, "versionName": "4.1.0", "sha256": sha}))
        status, _ = await self.ask("GET", "/v1/phone-app/version.json")
        self.assertEqual(status, 401)


class LibraryGateTests(ServiceCase):
    """A library (Plex or the folders) lets the phone in; an old Companion sees "no Plex"."""

    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        await self.settings.update(**PLEX)

        async def handler(request: Request) -> Reply:
            return Reply(200, {"ok": True})

        self.service = self.make_service({("GET", "/v1/thing"): handler})
        await self.service.set_on(True)
        _, paired = await self.pair()
        self.token = paired["token"]

    async def use_folders(self) -> None:
        await self.settings.update(
            plex_token="", folder_library_on=True, film_folders=(str(self.root / "Films"),)
        )

    async def thing(self, headers: dict[str, str] | None = None) -> tuple[int, dict[str, Any]]:
        return await self.ask("GET", "/v1/thing", token=self.token, headers=headers)

    async def test_an_old_companion_still_sees_no_plex(self) -> None:
        await self.use_folders()
        status, hello = await self.ask("GET", "/v1/hello", token=self.token)
        self.assertEqual(status, 200)
        self.assertIsNone(hello["plex"])
        self.assertEqual(hello["library"], "folders")
        self.assertEqual(hello["api_version"], 1)
        self.assertEqual(
            await self.thing(), (409, {"error": "no_plex", "message": t(NO_PLEX_TEXT)})
        )

    async def test_a_new_companion_reaches_the_folder_library(self) -> None:
        await self.use_folders()
        self.assertEqual(await self.thing(CAN_FOLDERS), (200, {"ok": True}))
        # Any case, among other capabilities.
        status, _ = await self.thing({"X-Companion-Can": "later-thing, Folder-Library"})
        self.assertEqual(status, 200)

    async def test_the_players_own_requests_reach_the_folder_library(self) -> None:
        # Beam's host with folders and no Plex (a friend's PC, 2026-12-27): it never said it knows the
        # folders, so every Play was refused as if Plex were needed. What it really sends, asked here.
        sent: list[dict[str, str]] = []

        def keep(request: httpx.Request) -> httpx.Response:
            sent.append(dict(request.headers))
            return httpx.Response(204)

        player = PlayServer("https://127.0.0.1", self.token, transport=httpx.MockTransport(keep))
        await player.progress("episode:1399:1:2", "playing", 0, 100)
        await player.aclose()
        said = {name: value for name, value in sent[0].items() if name.startswith("x-companion-")}
        await self.use_folders()
        self.assertEqual(await self.thing(said), (200, {"ok": True}))

    async def test_no_library_at_all(self) -> None:
        await self.settings.update(plex_token="", folder_library_on=False)
        _, hello = await self.ask("GET", "/v1/hello", token=self.token, headers=CAN_FOLDERS)
        self.assertIsNone(hello["library"])
        self.assertEqual(
            await self.thing(CAN_FOLDERS),
            (409, {"error": "no_library", "message": t(NO_LIBRARY_TEXT)}),
        )
        self.assertEqual(
            await self.thing(), (409, {"error": "no_plex", "message": t(NO_PLEX_TEXT)})
        )

    async def test_hello_says_folders(self) -> None:
        # Plex alone: "folders" false.
        _, hello = await self.ask("GET", "/v1/hello", token=self.token, headers=CAN_FOLDERS)
        self.assertEqual((hello["library"], hello["folders"]), ("plex", False))
        # The folders on beside Plex: the main source stays Plex, and "folders" says so.
        await self.settings.update(folder_library_on=True, film_folders=(str(self.root),))
        _, hello = await self.ask("GET", "/v1/hello", token=self.token, headers=CAN_FOLDERS)
        self.assertEqual((hello["library"], hello["folders"]), ("plex", True))
        self.assertEqual(hello["library_view"], "two")  # both: the owner's choice
        self.assertEqual(hello["plex"]["token"], PLEX_TOKEN)
        # An old Companion gets the same answer (an extra key it doesn't read).
        _, old = await self.ask("GET", "/v1/hello", token=self.token)
        self.assertEqual(old, hello)
        # The folders only, and none at all.
        await self.use_folders()
        _, hello = await self.ask("GET", "/v1/hello", token=self.token, headers=CAN_FOLDERS)
        self.assertEqual((hello["library"], hello["folders"]), ("folders", True))
        await self.settings.update(folder_library_on=False)
        _, hello = await self.ask("GET", "/v1/hello", token=self.token, headers=CAN_FOLDERS)
        self.assertEqual((hello["library"], hello["folders"]), (None, False))
        # Switched on with no folder set counts as off.
        await self.settings.update(folder_library_on=True, film_folders=(), series_folders=())
        _, hello = await self.ask("GET", "/v1/hello", token=self.token, headers=CAN_FOLDERS)
        self.assertFalse(hello["folders"])

    async def test_with_plex_nothing_changes(self) -> None:
        await self.settings.update(folder_library_on=True, film_folders=(str(self.root),))
        _, hello = await self.ask("GET", "/v1/hello", token=self.token)
        self.assertEqual(hello["library"], "plex")
        self.assertEqual(hello["plex"]["token"], PLEX_TOKEN)
        self.assertEqual(await self.thing(), (200, {"ok": True}))
        self.assertEqual(await self.thing(CAN_FOLDERS), (200, {"ok": True}))

    async def test_pairing_works_with_the_folder_library(self) -> None:
        await self.use_folders()
        self.assertTrue(self.service.has_library)
        self.assertEqual(self.service.library_source, "folders")
        status, body = await self.pair("Second phone")
        self.assertEqual(status, 200)
        self.assertEqual(body["library"], "folders")
        self.assertIsNone(body["plex"])
        await self.settings.update(folder_library_on=False)
        self.assertFalse(self.service.has_library)
        self.assertIsNone(self.service.library_source)
        with self.assertRaises(PairingUnavailable) as caught:
            self.service.new_pairing_payload()
        self.assertEqual(str(caught.exception), t(NEEDS_LIBRARY_TEXT))

    async def test_the_page_follows_the_library(self) -> None:
        await self.settings.update(plex_token="")
        heard: list[None] = []
        self.service.subscribe(lambda: heard.append(None))
        await self.settings.update(film_folders=(str(self.root / "Films"),))
        self.assertEqual(heard, [])  # still no library: switched off
        await self.settings.update(folder_library_on=True)
        self.assertEqual(len(heard), 1)  # None -> "folders"
        await self.settings.update(series_folders=(str(self.root / "Series"),))
        self.assertEqual(len(heard), 1)  # still "folders"
        await self.settings.update(plex_token=PLEX_TOKEN)
        self.assertEqual(len(heard), 2)  # "folders" -> "plex"


class HomeOnlyTests(unittest.TestCase):
    def test_only_addresses_a_phone_at_home_can_reach(self) -> None:
        self.assertEqual(
            home_only(
                [
                    "192.168.1.5",
                    "127.0.0.1",
                    "8.8.8.8",
                    "169.254.10.10",
                    "10.0.0.2",
                    "172.16.3.4",
                    "172.32.0.1",
                    "192.168.1.5",
                    "not an address",
                ]
            ),
            ["192.168.1.5", "10.0.0.2", "172.16.3.4"],
        )

    def test_home_ranges_include_tailscale_and_ipv6_unique_local(self) -> None:
        for address in ("100.64.0.1", "100.101.102.103", "100.127.255.254", "fd12:3456::1",
                        "fc00::1", "::ffff:100.64.0.7"):
            with self.subTest(address):
                self.assertTrue(is_home_address(address))
        for address in ("100.63.255.255", "100.128.0.1", "2001:db8::1", "2a02:a46::1", "fe00::1"):
            with self.subTest(address):
                self.assertFalse(is_home_address(address))

    def test_the_codes_hosts_put_the_home_network_first(self) -> None:
        # A full-tunnel VPN (CGNAT address) holds the default route: the Wi-Fi's address first,
        # every one kept, IPv6 unique local ones after the IPv4 ones.
        self.assertEqual(
            ranked_addresses(
                "100.96.0.5",
                ["fd00:1::20", "100.96.0.5", "192.168.1.20", "fe80::1", "2a02:a46::20",
                 "10.8.0.2", "8.8.8.8"],
            ),
            ["192.168.1.20", "10.8.0.2", "100.96.0.5", "fd00:1::20"],
        )  # fmt: skip
        # A private default route stays first; without one, the PC's own order.
        self.assertEqual(
            ranked_addresses("10.0.0.7", ["192.168.56.1", "10.0.0.7", "fd00::7"]),
            ["10.0.0.7", "192.168.56.1", "fd00::7"],
        )
        self.assertEqual(
            ranked_addresses(None, ["fd00::7", "172.20.1.2"]), ["172.20.1.2", "fd00::7"]
        )
        self.assertEqual(ranked_addresses(None, []), [])


class FinderTests(ServiceCase):
    async def test_finder_answers_only_its_own_id(self) -> None:
        await self.service.set_on(True)
        pc_id = self.settings.current.phone_pc_id
        self.assertTrue(pc_id)
        self.assertEqual(
            await self.find(f"AGC? {pc_id}".encode()),
            f"AGC! {pc_id} {self.port}".encode(),
        )
        self.assertIsNone(await self.find(b"AGC? another-pc"))
        self.assertIsNone(await self.find(f"AGC? {pc_id} ".encode()))
        self.assertIsNone(await self.find(b"\xff\xfe"))

    async def test_any_pc_is_answered_only_while_a_typed_invite_works(self) -> None:
        await self.service.set_on(True)
        pc_id = self.settings.current.phone_pc_id
        self.assertIsNone(await self.find(b"AGC? *"))  # no invite: quiet
        self.service._new_invite()
        self.assertEqual(await self.find(b"AGC? *"), f"AGC! {pc_id} {self.port}".encode())
        self.assertIsNone(await self.find(b"AGC? * "))
        self.assertIsNone(await self.find(b"AGC? **"))
        self.service._invites.cancel()
        self.assertIsNone(await self.find(b"AGC? *"))
        # Its own id is answered as before, invite or not.
        self.assertEqual(await self.find(f"AGC? {pc_id}".encode()), f"AGC! {pc_id} {self.port}".encode())

    async def test_the_finder_stops_with_the_connection(self) -> None:
        await self.service.set_on(True)
        pc_id = self.settings.current.phone_pc_id
        await self.service.set_on(False)
        with contextlib.suppress(ConnectionError):
            self.assertIsNone(await self.find(f"AGC? {pc_id}".encode()))

    async def test_pc_id_is_kept_over_a_restart(self) -> None:
        await self.service.set_on(True)
        pc_id = self.settings.current.phone_pc_id
        await self.service.set_on(False)
        await self.service.set_on(True)
        self.assertEqual(self.settings.current.phone_pc_id, pc_id)

    async def test_a_finder_port_in_use_is_said_and_the_connection_still_works(self) -> None:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as taken:
            taken.bind(("0.0.0.0", self.finder_port))
            await self.service.set_on(True)
            self.assertTrue(self.service.running)
            self.assertEqual(self.service.problem, FINDER_BUSY_TEXT)
        self.assertTrue(await self.port_is_open())


class PortTests(ServiceCase):
    """58760 / 58761 / 58762 sit in Windows' dynamic range, which Hyper-V, WSL2 and Docker keep
    pieces of (the bind fails with "access denied"): each has fallbacks."""

    def taken(self, kind: socket.SocketKind = socket.SOCK_STREAM) -> int:
        """A port in use for the whole test (as one Windows keeps)."""
        holder = socket.socket(socket.AF_INET, kind)
        self.addCleanup(holder.close)
        holder.bind(("0.0.0.0", 0))
        if kind == socket.SOCK_STREAM:
            holder.listen()
        return int(holder.getsockname()[1])

    def service_on(
        self, ports: tuple[int, ...], finder_ports: tuple[int, ...] | None = None
    ) -> PhoneService:
        service = PhoneService(
            self.settings,
            self.paths,
            self.profiles,
            routes_factory=dict,
            port=ports,
            finder_port=finder_ports or (self.finder_port,),
            addresses=lambda: [HOME],
        )
        self.addAsyncCleanup(service.aclose)
        return service

    async def finder_says(self) -> bytes | None:
        pc_id = self.settings.current.phone_pc_id
        return await self.find(f"AGC? {pc_id}".encode())

    def finder_answer(self, port: int) -> bytes:
        return f"AGC! {self.settings.current.phone_pc_id} {port}".encode()

    def test_the_ports_tried(self) -> None:
        self.assertEqual(PORTS, (58760, 47760, 0))  # 58760 first: what older phones know
        self.assertEqual(FINDER_PORTS, (58761, 47761))

    async def test_a_kept_port_falls_back_and_is_remembered(self) -> None:
        await self.settings.update(**PLEX)
        kept = self.taken()
        service = self.service_on((kept, self.port, 0))
        await service.set_on(True)
        self.assertIsNone(service.problem)
        self.assertEqual(service.port, self.port)
        self.assertEqual(self.settings.current.phone_port, self.port)
        payload = json.loads(service.new_pairing_payload())
        self.assertEqual(payload["port"], self.port)  # the code names the port it got
        self.assertEqual(await self.finder_says(), self.finder_answer(self.port))
        await service.aclose()
        # Next start: the one it got last time first, also when the list's first is free.
        again = self.service_on((_free_port(), self.port, 0))
        await again.set_on(True)
        self.assertEqual(again.port, self.port)

    async def test_the_last_resort_is_a_free_port_windows_picks(self) -> None:
        service = self.service_on((self.taken(), self.taken(), 0))
        await service.set_on(True)
        self.assertIsNone(service.problem)
        port = service.port
        assert port is not None
        self.assertNotEqual(port, 0)
        self.assertEqual(self.settings.current.phone_port, port)
        _, writer = await asyncio.open_connection("127.0.0.1", port)
        writer.close()
        with contextlib.suppress(OSError):
            await writer.wait_closed()
        self.assertEqual(await self.finder_says(), self.finder_answer(port))

    async def test_the_port_problem_is_said_only_when_nothing_could_be_bound(self) -> None:
        service = self.service_on((self.taken(), self.taken()))
        await service.set_on(True)
        self.assertEqual(service.problem, PORT_BUSY_TEXT)
        self.assertIsNone(service.port)

    async def test_the_finder_listens_on_each_port_it_can(self) -> None:
        kept = self.taken(socket.SOCK_DGRAM)
        service = self.service_on((self.port,), (kept, self.finder_port))
        await service.set_on(True)
        self.assertIsNone(service.problem)  # one is enough
        self.assertEqual(await self.finder_says(), self.finder_answer(self.port))
        await service.set_on(False)
        both = self.service_on((self.port,), (self.finder_port, _free_port(socket.SOCK_DGRAM)))
        await both.set_on(True)
        self.assertEqual(len(both._finders), 2)


class NetworkHintTests(ServiceCase):
    def service_checking(self, check: NetworkCheck | None) -> PhoneService:
        service = PhoneService(
            self.settings, self.paths, self.profiles, routes_factory=dict, port=self.port,
            finder_port=self.finder_port, network_check=check,
        )  # fmt: skip
        self.addAsyncCleanup(service.aclose)
        return service

    async def test_the_hint_says_what_windows_keeps_out(self) -> None:
        await self.service.check_network()
        self.assertIsNone(self.service.network_hint)  # can't tell: nothing said
        heard: list[None] = []
        self.service.subscribe(lambda: heard.append(None))
        self.network = NetworkFacts(public=True, blocked=False)
        await self.service.check_network()
        self.assertEqual(self.service.network_hint, PUBLIC_NETWORK_TEXT)
        self.assertEqual(len(heard), 1)
        self.network = NetworkFacts(public=False, blocked=True)
        await self.service.check_network()
        self.assertEqual(self.service.network_hint, FIREWALL_BLOCKS_TEXT)
        self.network = NetworkFacts(public=True, blocked=True)
        await self.service.check_network()
        self.assertEqual(
            self.service.network_hint, PUBLIC_NETWORK_TEXT + "\n" + FIREWALL_BLOCKS_TEXT
        )
        self.network = NetworkFacts(public=False, blocked=False)
        await self.service.check_network()
        self.assertIsNone(self.service.network_hint)
        # Windows' own question calls AirGrabber "Python": the hint and the first line say so.
        from app.ui.phone_settings import FIREWALL_TEXT  # the window's (skipped without it)

        for text in (FIREWALL_BLOCKS_TEXT, FIREWALL_TEXT):
            self.assertIn("\u201cPython\u201d", text)
        self.assertIn("Private network", PUBLIC_NETWORK_TEXT)

    async def test_one_question_at_a_time(self) -> None:
        asked = asyncio.Event()
        answer: asyncio.Future[NetworkFacts | None] = asyncio.get_running_loop().create_future()

        async def slow() -> NetworkFacts | None:
            self.network_checks += 1
            asked.set()
            return await answer

        service = self.service_checking(slow)
        first = asyncio.create_task(service.check_network())
        await asyncio.wait_for(asked.wait(), 5)
        second = asyncio.create_task(service.check_network())
        answer.set_result(NetworkFacts(public=True, blocked=False))
        await asyncio.gather(first, second)
        self.assertEqual(self.network_checks, 1)
        self.assertEqual(service.network_hint, PUBLIC_NETWORK_TEXT)

    async def test_a_failing_check_says_nothing(self) -> None:
        async def broken() -> NetworkFacts | None:
            raise RuntimeError("C:\\secret\\python.exe")

        service = self.service_checking(broken)
        with self.assertLogs("app.services.phone.service", "WARNING") as logs:
            await service.check_network()
        self.assertIsNone(service.network_hint)
        self.assertNotIn("secret", "\n".join(logs.output))

    async def test_without_a_check_nothing_is_asked(self) -> None:
        service = self.service_checking(None)
        await service.check_network()
        self.assertIsNone(service.network_hint)


class OnOffTests(ServiceCase):
    async def test_off_means_port_closed(self) -> None:
        await self.run_a_moment(self.service)
        self.assertFalse(self.service.running)
        self.assertFalse(await self.port_is_open())
        await self.service.set_on(True)
        self.assertTrue(await self.port_is_open())
        await self.service.set_on(False)
        self.assertFalse(await self.port_is_open())
        self.assertFalse(self.settings.current.phone_connection_on)

    async def test_off_makes_nothing(self) -> None:
        await self.run_a_moment(self.service)
        self.assertFalse((self.root / "phone").exists())
        self.assertEqual(self.settings.current.phone_pc_id, "")

    async def test_port_in_use_sets_a_plain_problem_and_keeps_the_app_running(self) -> None:
        with socket.socket() as taken:
            taken.bind(("0.0.0.0", self.port))
            taken.listen()
            await self.service.set_on(True)  # doesn't raise
            self.assertEqual(self.service.problem, PORT_BUSY_TEXT)
            self.assertFalse(self.service.running)
            self.assertTrue(self.settings.current.phone_connection_on)
            with self.assertRaises(PairingUnavailable):
                self.service.new_pairing_payload()

    async def test_a_freed_port_is_taken_up_by_itself(self) -> None:
        with socket.socket() as taken:
            taken.bind(("0.0.0.0", self.port))
            taken.listen()
            await self.service.set_on(True)
            task = asyncio.create_task(self.service.run(retry_s=0.01))
            self.addCleanup(task.cancel)
            await asyncio.sleep(0.2)
            self.assertFalse(self.service.running)
        for _ in range(300):
            if self.service.problem is None:  # set once the finder is up too
                break
            await asyncio.sleep(0.01)
        self.assertTrue(self.service.running)
        self.assertIsNone(self.service.problem)

    async def test_a_certificate_that_cant_be_made_is_said(self) -> None:
        (self.root / "phone").write_text("a file where the folder goes")
        await self.service.set_on(True)
        self.assertEqual(self.service.problem, START_FAILED_TEXT)
        self.assertFalse(self.service.running)

    async def test_turning_off_clears_the_problem_and_the_code(self) -> None:
        with socket.socket() as taken:
            taken.bind(("0.0.0.0", self.port))
            taken.listen()
            await self.service.set_on(True)
            self.assertIsNotNone(self.service.problem)
            await self.service.set_on(False)
            self.assertIsNone(self.service.problem)
        await self.service.set_on(True)
        code = json.loads(self.service.new_pairing_payload())["code"]
        await self.service.set_on(False)
        with self.assertRaises(PairingUnavailable):
            self.service.new_pairing_payload()
        await self.service.set_on(True)
        status, _ = await self.ask("POST", "/v1/pair", {"code": code, "name": "Phone"})
        self.assertEqual(status, 401)  # a code shown before doesn't outlive the connection

    async def test_settings_off_stays_off_after_restart(self) -> None:
        await self.service.set_on(True)
        await self.service.set_on(False)
        await self.service.aclose()
        self.settings = await SettingsService.load(self.db.settings)
        self.assertFalse(self.settings.current.phone_connection_on)
        again = self.make_service()
        await self.run_a_moment(again)
        self.assertFalse(again.running)
        self.assertFalse(await self.port_is_open())

    async def test_settings_on_comes_back_on_after_restart(self) -> None:
        await self.service.set_on(True)
        await self.service.aclose()
        self.settings = await SettingsService.load(self.db.settings)
        again = self.make_service()
        await self.run_a_moment(again, until_running=True)
        self.assertTrue(again.running)
        self.assertTrue(await self.port_is_open())

    async def test_a_key_gone_bad_heals_on_the_next_try(self) -> None:
        await self.service.set_on(True)
        await self.pair_a_phone()
        await self.service.set_on(False)
        (self.root / "phone" / "key.pem").write_text("damaged")
        await self.service.set_on(True)
        self.assertEqual(self.service.problem, START_FAILED_TEXT)
        self.assertFalse(self.service.running)
        await self.service.set_on(True)  # what `run` does by itself
        self.assertIsNone(self.service.problem)
        self.assertTrue(self.service.running)
        self.assertEqual(self.service.notice, CERTIFICATE_REMADE_TEXT)

    async def pair_a_phone(self) -> None:
        status, _ = await self.pair()
        self.assertEqual(status, 200)

    async def test_identity_stays_out_of_a_backup(self) -> None:
        await self.service.set_on(True)
        saved = settings_for_backup(self.settings.current, include_secrets=True)
        self.assertNotIn("phone_pc_id", saved)
        self.assertNotIn("phone_fingerprint", saved)

    async def test_nothing_starts_after_closing(self) -> None:
        await self.service.aclose()
        await self.service.set_on(True)
        self.assertFalse(self.service.running)
        self.assertFalse(await self.port_is_open())

    async def test_no_home_network_says_so(self) -> None:
        service = PhoneService(
            self.settings,
            self.paths,
            self.profiles,
            routes_factory=dict,
            port=self.port,
            finder_port=self.finder_port,
            addresses=lambda: [],
        )
        self.addAsyncCleanup(service.aclose)
        await service.set_on(True)
        with self.assertRaises(PairingUnavailable) as caught:
            service.new_pairing_payload()
        self.assertIn("home network", str(caught.exception))


class ForTheOwnerOnlyTests(ServiceCase):
    """With OPEN_TO_EVERYONE off (as before 3.23.0), the connection exists only with the marker."""

    async def asyncSetUp(self) -> None:
        closed = mock.patch("app.services.phone.service.OPEN_TO_EVERYONE", False)
        closed.start()
        self.addCleanup(closed.stop)
        await super().asyncSetUp()

    def without_the_marker(self) -> PhoneService:
        (self.root / ENABLED_MARKER).unlink()
        return self.make_service()

    async def test_without_the_marker_nothing_listens_even_when_switched_on(self) -> None:
        await self.settings.update(phone_connection_on=True)
        service = self.without_the_marker()
        self.assertFalse(service.available)
        await asyncio.wait_for(service.run(), 1)  # it doesn't stay around either
        self.assertFalse(service.running)
        self.assertFalse(await self.port_is_open())
        self.assertIsNone(await self.find(b"AGC? anything"))
        self.assertFalse((self.root / "phone").exists())  # no certificate made
        self.assertEqual(self.settings.current.phone_pc_id, "")

    async def test_without_the_marker_switching_on_starts_nothing(self) -> None:
        service = self.without_the_marker()
        await service.set_on(True)
        self.assertFalse(service.running)
        self.assertFalse(await self.port_is_open())
        self.assertIsNone(service.problem)

    async def test_with_the_marker_it_starts_when_switched_on(self) -> None:
        await self.settings.update(phone_connection_on=True)
        self.assertTrue(self.service.available)
        await self.run_a_moment(self.service, until_running=True)
        self.assertTrue(self.service.running)
        self.assertTrue(await self.port_is_open())

    async def test_a_slow_start_still_counts(self) -> None:
        """A busy PC makes the certificate slowly: the run is waited for, not a fixed moment
        (0.2 s made this class fail in a group run)."""
        from app.services.phone.certificate import ensure_certificate as real

        def slowly(paths: Any) -> Any:
            time.sleep(0.4)
            return real(paths)

        await self.settings.update(phone_connection_on=True)
        with mock.patch("app.services.phone.service.ensure_certificate", slowly):
            await self.run_a_moment(self.service, until_running=True)
        self.assertTrue(self.service.running)

    async def test_a_folder_of_that_name_is_no_marker(self) -> None:
        (self.root / ENABLED_MARKER).unlink()
        (self.root / ENABLED_MARKER).mkdir()
        self.assertFalse(self.make_service().available)

    async def test_one_constant_opens_it_to_everyone(self) -> None:
        (self.root / ENABLED_MARKER).unlink()
        with mock.patch("app.services.phone.service.OPEN_TO_EVERYONE", True):
            service = self.make_service()
        self.assertTrue(service.available)
        await service.set_on(True)
        self.assertTrue(service.running)


class WithoutItsPackagesTests(ServiceCase):
    """cryptography and segno are optional: the rest of AirGrabber never needs them."""

    @unittest.skipUnless(HAS_WINDOW, "it loads the window too")
    async def test_airgrabber_loads_without_them(self) -> None:
        code = (
            "import sys; sys.modules['cryptography'] = None; sys.modules['segno'] = None; "
            "import app.services, app.ui.phone_settings, app.ui.settings_dialog, "
            "app.ui.main_window"
        )
        done = await asyncio.to_thread(
            subprocess.run,
            [sys.executable, "-c", code],
            cwd=Path(__file__).resolve().parent.parent,
            env={**os.environ, "AIRGRABBER_DATA_DIR": str(self.root)},
            capture_output=True,
            text=True,
            timeout=120,
        )
        self.assertEqual(done.returncode, 0, done.stderr)

    async def test_without_cryptography_it_says_so(self) -> None:
        with mock.patch.dict(sys.modules, {"cryptography": None}):
            await self.service.set_on(True)
        self.assertFalse(self.service.running)
        self.assertFalse(await self.port_is_open())
        self.assertEqual(self.service.problem, t(PACKAGES_MISSING_TEXT))


class CertificateRemadeTests(ServiceCase):
    def remake(self) -> None:
        for name in ("certificate.pem", "key.pem"):
            (self.root / "phone" / name).unlink()

    async def test_no_notice_for_a_first_start_or_a_kept_certificate(self) -> None:
        await self.service.set_on(True)
        self.assertIsNone(self.service.notice)
        await self.pair()
        await self.service.set_on(False)
        await self.service.set_on(True)
        self.assertIsNone(self.service.notice)

    async def test_a_remade_certificate_is_said_until_a_phone_connects_again(self) -> None:
        await self.service.set_on(True)
        await self.pair("Old phone")
        await self.service.set_on(False)
        self.remake()
        await self.service.set_on(True)
        self.assertEqual(self.service.notice, CERTIFICATE_REMADE_TEXT)
        status, _ = await self.pair("Same phone again")
        self.assertEqual(status, 200)
        self.assertIsNone(self.service.notice)

    async def test_the_notice_survives_a_restart(self) -> None:
        await self.service.set_on(True)
        await self.pair()
        await self.service.set_on(False)
        self.remake()
        await self.service.set_on(True)
        await self.service.set_on(False)
        await self.service.set_on(True)
        self.assertEqual(self.service.notice, CERTIFICATE_REMADE_TEXT)

    async def test_disconnecting_the_old_phones_ends_the_notice(self) -> None:
        await self.service.set_on(True)
        _, paired = await self.pair()
        await self.service.set_on(False)
        self.remake()
        await self.service.set_on(True)
        await self.service.disconnect(paired["phone_id"])
        self.assertIsNone(self.service.notice)

    async def test_without_phones_a_new_certificate_needs_no_notice(self) -> None:
        await self.service.set_on(True)
        await self.service.set_on(False)
        self.remake()
        await self.service.set_on(True)
        self.assertIsNone(self.service.notice)


# -- the page -----------------------------------------------------------------------------------


if __name__ == "__main__":
    unittest.main()
