"""The standalone player's host (app/player_host, docs/player/2026-11-29-standalone-player-design.md): the server's
play routes (a fake server behind httpx.MockTransport), the pinned certificate, the player's process (the fake
one of tests/test_media_player_host.py: scripted stdout, recorded stdin), the protocol it keeps (episodes, next,
previous, a pick in the Episodes panel), progress throttled as the PC window's, the lines with the desktop app, the
host's imports and the install's file list. No server, player or VLC is ever reached."""

from __future__ import annotations

import asyncio
import io
import json
import logging
import os
import subprocess
import sys
import tempfile
from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest import IsolatedAsyncioTestCase, TestCase, mock

import httpx

from app.local_files import LocalPlaces
from app.media_player import VlcEngine, is_link
from app.media_protocol import (
    AlwaysPick,
    Ended,
    FindSubtitles,
    Happened,
    LoadSubtitle,
    Notice,
    OpenFile,
    Play,
    Position,
    Stopped,
    Tracks,
    WantEpisode,
    WantNext,
    WantPrevious,
)
from app.player_host import __main__ as entry
from app.player_host import host as host_module
from app.player_host.client import (
    EpisodeItem,
    PlayServer,
    ServerProblem,
    fingerprint_of,
    pinned_context,
)
from app.player_host import running
from app.player_host.fallback import Opened
from app.player_host.control import CloseLine, PlayLine, TokenLine, read_control
from app.player_host.host import (
    APP_ROOT,
    StandaloneHost,
    next_item,
    previous_item,
)
from app.player_host.install import PLAYER_ENTRIES, covers
from app.vlc_lookup import Engine
from tests.test_media_player_host import FakeProcess, FakeStarter

BASE = "https://127.0.0.1:58760"
TOKEN = "device-token-abc"
FOLDER = r"C:\Program Files\VideoLAN\VLC"
SHARE = r"\\nas\video\TV\The Ark (2023)\Season 02\The Ark - S02E0{}.mkv"
LINK = "http://192.168.1.10:58762/p/secret-link/video.mkv"
PRIVATE = ("Ark", "Dune", "nas", ".mkv", ".srt", "secret-link", TOKEN)  # never in a log line


def episodes_json() -> list[dict[str, Any]]:
    return [
        {"key": "41", "season": 2, "episode": 1, "code": "S02E01", "name": "Part 1", "watched": True},
        {"key": "42", "season": 2, "episode": 2, "name": "Part 2", "watched": False},
        {"key": "43", "season": 2, "episode": 3, "name": "Part 3", "watched": False},
        {"key": "49", "season": 0, "episode": 1, "name": "Special", "watched": False},
    ]


def episode_answer(key: str, number: int, *, position: int = 0, path: bool = True) -> dict[str, Any]:
    source = {"path": SHARE.format(number), "url": LINK} if path else {"url": LINK}
    return {
        "key": key,
        "kind": "episode",
        "title": "The Ark",
        "year": None,
        "season": 2,
        "episode": number,
        "name": f"Part {number}",
        "source": source,
        "position_ms": position,
        "watched": False,
        "progress_to": "plex",
        "index": number - 1,
        "duration_ms": 2_700_000,
        "intro": [60_000, 150_000],
        "credits_ms": 2_600_000,
        "always_audio": "en",
        "always_subtitles": "",
        "episodes": episodes_json(),
    }


DUNE_PATH = r"\\nas\video\Movies\Dune Part Two (2024)\Dune Part Two (2024).mkv"
DUNE: dict[str, Any] = {
    "kind": "movie",
    "title": "Dune: Part Two",
    "year": 2024,
    "source": {"path": DUNE_PATH},
    "position_ms": 4_360_000,
    "season": None,
    "episode": None,
    "name": None,
    "index": None,
    "subtitles": [{"id": "0", "language": "nl", "label": "Dutch", "url": LINK + ".srt"}],
    "duration_ms": 9_000_000,
    "intro": None,
    "credits_ms": None,
    "always_audio": "",
    "always_subtitles": "off",
    "episodes": [],
}


class FakeServer:
    """The AirGrabber server's play routes: `answers` by key (a dict, or (status, error)), progress recorded."""

    def __init__(self) -> None:
        self.answers: dict[str, Any] = {
            "41": episode_answer("41", 1),
            "42": episode_answer("42", 2),
            "43": episode_answer("43", 3, position=30_000),
            "3001": DUNE,
        }
        self.progress: list[tuple[str, dict[str, Any]]] = []
        self.progress_status = 204
        self.subtitle_answers: dict[str, Any] = {}  # by key; none: a server without the route
        self.subtitle_asks: list[tuple[str, dict[str, Any]]] = []
        self.subtitle_delay = 0.0
        self.settings: list[tuple[str, dict[str, Any]]] = []
        self.settings_error: tuple[int, str] | None = None
        self.asked: list[str] = []
        self.looks: dict[str, Any] | None = None  # GET /v1/looks' answer; none: a server without it
        self.looks_delay = 0.0
        self.headers: list[httpx.Headers] = []
        self.paths: list[str] = []
        self.delay = 0.02

    async def __call__(self, request: httpx.Request) -> httpx.Response:
        if request.url.path == "/v1/looks":  # a plain setting: no Plex or share to wait for
            await asyncio.sleep(self.looks_delay)
            self.paths.append("/v1/looks")
            if self.looks is None:
                return httpx.Response(404, json={"error": "not_found"})
            return httpx.Response(200, json=self.looks)
        if request.method == "GET":
            await asyncio.sleep(self.delay)  # the window's start goes first, as a real one does
        self.headers.append(request.headers)
        self.paths.append(request.url.raw_path.decode("ascii"))
        if request.url.path == "/v1/settings":
            self.settings.append((request.method, json.loads(request.content)))
            if self.settings_error is not None:
                return httpx.Response(self.settings_error[0], json={"error": self.settings_error[1]})
            return httpx.Response(200, json={"shared": {}, "phone": {}})
        parts = request.url.path.split("/")  # "", "v1", "play", key[, "progress"]
        key = parts[3]
        if request.method == "POST" and parts[4:] == ["progress"]:
            self.progress.append((key, json.loads(request.content)))
            if self.progress_status != 204:
                return httpx.Response(self.progress_status, json={"error": "plex_unreachable"})
            return httpx.Response(204)
        if request.method == "POST" and parts[4:] == ["subtitles"]:
            self.subtitle_asks.append((key, json.loads(request.content)))
            await asyncio.sleep(self.subtitle_delay)
            if key not in self.subtitle_answers:
                return httpx.Response(404, json={"error": "not_found"})
            return httpx.Response(200, json=self.subtitle_answers[key])
        self.asked.append(key)
        answer = self.answers.get(key)
        if answer is None:
            return httpx.Response(404, json={"error": "no_longer_there"})
        if isinstance(answer, tuple):
            return httpx.Response(answer[0], json={"error": answer[1]})
        return httpx.Response(200, json=answer)

    def states(self) -> list[tuple[str, str, int, bool]]:
        return [(key, body["state"], body["position_ms"], body["watched"]) for key, body in self.progress]


class Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


async def until(check: Callable[[], bool], *, tries: int = 2000) -> None:
    for _ in range(tries):
        if check():
            return
        await asyncio.sleep(0.001)
    raise AssertionError("never came")


class HostCase(IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.fake = FakeServer()
        self.server = PlayServer(BASE, TOKEN, transport=httpx.MockTransport(self.fake))
        self.starter = FakeStarter()
        self.clock = Clock()
        self.events: list[tuple[str, dict[str, Any]]] = []
        self.files = {SHARE.format(1), SHARE.format(2), SHARE.format(3), DUNE_PATH}
        self.data = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.places = LocalPlaces(self.data / "played-files.json")
        self.names: dict[str, list[str]] = {}
        self.sub_names: dict[str, list[str]] = {}  # the subtitle files beside a file from Explorer
        self.opened: list[str] = []  # what the fallback opened in another player (never a real one)
        self.opener_error: OSError | None = None
        self.host = StandaloneHost(
            self.server,
            FOLDER,
            emit=lambda kind, **fields: self.events.append((kind, fields)),
            starter=self.starter,
            look=lambda: ["--title", "AirGrabber"],
            python="python.exe",
            clock=self.clock,
            is_file=lambda path: path in self.files,
            places=self.places,
            names_in=lambda folder: self.names.get(folder, []),
            subtitle_names_in=lambda folder: self.sub_names.get(folder, []),
            opener=self.open_elsewhere,
        )
        self.logs = self.enterContext(self.assertLogs("app.player_host", logging.DEBUG))
        logging.getLogger("app.player_host").info("start")

    async def asyncTearDown(self) -> None:
        await self.host.aclose()
        await self.host.settled()
        await self.server.aclose()
        for line in self.logs.output:
            for private in PRIVATE:
                self.assertNotIn(private, line)

    def open_elsewhere(self, path: str) -> Opened:
        if self.opener_error is not None:
            raise self.opener_error
        self.opened.append(path)
        return "windows"

    async def play(self, key: str, **options: Any) -> FakeProcess:
        self.host.play(key, **options)
        await self.host.settled()
        return self.starter.processes[-1]

    def kinds(self) -> list[str]:
        return [kind for kind, _ in self.events]


class PlayTests(HostCase):
    async def test_an_episode_from_the_share(self) -> None:
        process = await self.play("42")
        self.assertEqual(
            self.starter.commands,
            [["python.exe", "-m", "app.media_player", "--title", "AirGrabber", "--engine", FOLDER]],
        )
        self.assertEqual(self.starter.cwds, [APP_ROOT])
        play = process.plays()[0]
        self.assertEqual(play.file, SHARE.format(2))
        self.assertEqual((play.title, play.line), ("The Ark", "S02E02 · Part 2"))
        self.assertEqual((play.start_ms, play.ask_resume), (0, False))
        self.assertEqual((play.intro, play.credits_ms), ((60_000, 150_000), 2_600_000))
        self.assertEqual((play.next_label, play.previous_label), ("S02E03", "S02E01"))
        self.assertEqual(play.always_audio, "en")
        self.assertTrue(play.find_subtitles)
        self.assertEqual(
            play.episodes, ("S02E01 · Part 1", "S02E02 · Part 2", "S02E03 · Part 3", "S00E01 · Special")
        )
        self.assertEqual(play.episode_seasons, (2, 2, 2, 0))
        self.assertEqual(play.episodes_watched, (True, False, False, False))
        self.assertEqual(play.episode_index, 1)
        self.assertEqual(self.events, [("playing", {"key": "42"})])

    async def test_the_finding_notice_comes_first(self) -> None:
        process = await self.play("42")
        sent = process.sent()
        self.assertIsInstance(sent[0], Notice)
        self.assertIsInstance(sent[1], Play)

    async def test_a_film_with_its_place_asks_resume(self) -> None:
        play = (await self.play("3001")).plays()[0]
        self.assertEqual((play.start_ms, play.ask_resume), (4_360_000, True))
        self.assertEqual((play.episodes, play.episode_index), ((), -1))
        self.assertEqual((play.next_label, play.previous_label), (None, None))

    async def test_no_resume_asked_when_the_app_says_where(self) -> None:
        play = (await self.play("3001", ask_resume=False)).plays()[0]
        self.assertEqual((play.start_ms, play.ask_resume), (4_360_000, False))

    async def test_the_link_when_the_path_isnt_there(self) -> None:
        self.files.clear()
        self.assertEqual((await self.play("42")).plays()[0].file, LINK)

    async def test_the_link_when_there_is_no_path(self) -> None:
        self.fake.answers["42"] = episode_answer("42", 2, path=False)
        self.assertEqual((await self.play("42")).plays()[0].file, LINK)

    async def test_neither_closes_the_window_and_says_so(self) -> None:
        self.files.clear()
        process = await self.play("3001")  # a film without a link
        self.assertEqual(process.plays(), [])
        self.assertTrue(process.stdin.closed)
        self.assertEqual(self.events[-1][0], "problem")
        self.assertTrue(self.host.idle.is_set())

    async def test_a_video_the_server_lost(self) -> None:
        process = await self.play("77")
        self.assertEqual(process.plays(), [])
        self.assertTrue(process.stdin.closed)
        self.assertEqual(self.events, [("problem", {"text": "That video isn't there any more.", "why": "no_longer_there"})])
        self.assertTrue(self.host.idle.is_set())

    async def test_plex_away_while_asking(self) -> None:
        self.fake.answers["42"] = (502, "plex_unreachable")
        await self.play("42")
        self.assertIn("can't play right now", self.events[-1][1]["text"])

    async def test_a_share_asleep(self) -> None:
        self.fake.answers["42"] = (504, "folder_timeout")
        await self.play("42")
        self.assertIn("didn't answer in time", self.events[-1][1]["text"])

    async def test_one_window_for_later_videos(self) -> None:
        await self.play("42")
        process = await self.play("3001")
        self.assertEqual(len(self.starter.processes), 1)
        self.assertEqual([play.file for play in process.plays()], [SHARE.format(2), DUNE_PATH])

    async def test_a_player_that_doesnt_come_up(self) -> None:
        self.starter.ready = False
        self.host._ready_timeout = 0.01
        process = await self.play("42")
        self.assertTrue(process.killed)
        self.assertEqual(self.events[-1][0], "playing")  # the video opened in another player instead
        self.assertEqual(self.opened, [SHARE.format(2)])
        self.assertEqual(self.events[-2][0], "problem")
        self.assertEqual(self.events[-2][1]["why"], "opened_windows")
        self.assertEqual(self.events[-2][1]["text"], "Beam couldn't be started, so this opens in your video player.")
        self.assertTrue(any("opened in windows instead" in line for line in self.logs.output))

    async def test_a_player_that_doesnt_come_up_and_a_file_that_cant_open_elsewhere(self) -> None:
        self.starter.ready = False
        self.host._ready_timeout = 0.01
        self.opener_error = OSError("no")
        await self.play("42")
        self.assertEqual(self.events[-1][0], "problem")
        self.assertEqual(self.events[-1][1]["why"], "not_started")
        self.assertEqual(self.events[-1][1]["text"], "Beam couldn't be started.")

    async def test_a_player_that_doesnt_come_up_and_only_a_link_to_play(self) -> None:
        self.starter.ready = False
        self.host._ready_timeout = 0.01
        self.files.clear()  # the path isn't there from this PC: only the link, which is never opened elsewhere
        await self.play("42")
        self.assertEqual(self.opened, [])
        self.assertEqual(self.events[-1][1]["why"], "not_started")

    async def test_play_in_vlc_opens_it_in_vlc_and_starts_no_window(self) -> None:
        opened: list[str] = []
        self.host._vlc_opener = opened.append
        self.host.play("42", play_in="vlc")
        await self.host.settled()
        self.assertEqual(opened, [SHARE.format(2)])
        self.assertEqual(self.starter.processes, [])
        self.assertEqual(self.events, [("status", {"text": "Opened in VLC.", "why": "opened_vlc"})])

    async def test_play_in_vlc_without_vlc_plays_in_beam_and_says_so(self) -> None:
        def missing(_path: str) -> None:
            raise OSError("no vlc")

        self.host._vlc_opener = missing
        process = await self.play("42", play_in="vlc")
        self.assertEqual([play.file for play in process.plays()], [SHARE.format(2)])
        self.assertEqual(self.events[0][0], "problem")
        self.assertEqual(self.events[0][1]["why"], "play_in_vlc_missing")
        self.assertEqual(self.events[0][1]["text"], "VLC isn't installed, so this plays in Beam.")

    async def test_play_in_vlc_with_only_a_link_plays_in_beam(self) -> None:
        self.files.clear()
        opened: list[str] = []
        self.host._vlc_opener = opened.append
        process = await self.play("42", play_in="vlc")
        self.assertEqual(opened, [])
        self.assertEqual([play.file for play in process.plays()], [LINK])
        self.assertEqual(self.events[0][1]["why"], "play_in_vlc_link")

    async def test_play_in_beam_is_as_before(self) -> None:
        opened: list[str] = []
        self.host._vlc_opener = opened.append
        await self.play("42", play_in="")
        self.assertEqual(opened, [])
        self.assertEqual(len(self.starter.processes), 1)

    async def test_problems_carry_their_kind(self) -> None:
        self.fake.answers["42"] = (504, "folder_timeout")
        await self.play("42")
        self.assertEqual(self.events[-1][1]["why"], "folder_timeout")

    async def test_the_token_only_in_the_header(self) -> None:
        await self.play("42")
        self.assertEqual(self.fake.headers[0]["authorization"], f"Bearer {TOKEN}")
        for process in self.starter.processes:
            self.assertNotIn(TOKEN, process.stdin.data.decode("ascii"))
            self.assertNotIn(TOKEN, " ".join(self.starter.commands[0]))


class EpisodeTests(HostCase):
    async def test_next_after_the_countdown_is_watched(self) -> None:
        process = await self.play("42")
        process.say(WantNext())
        await until(lambda: len(process.plays()) == 2)
        await self.host.settled()
        self.assertEqual(self.fake.states(), [("42", "playing", 0, True)])
        play = process.plays()[1]
        self.assertEqual(play.file, SHARE.format(3))
        self.assertFalse(play.ask_resume)  # a next episode: where it was left, without asking
        self.assertEqual(play.start_ms, 30_000)

    async def test_next_by_hand_is_not_watched(self) -> None:
        process = await self.play("42")
        process.say(WantNext(by_hand=True))
        await until(lambda: len(process.plays()) == 2)
        await self.host.settled()
        self.assertEqual(self.fake.progress, [])

    async def test_nothing_after_the_last(self) -> None:
        process = await self.play("43")
        process.say(WantNext())
        await asyncio.sleep(0.01)
        await self.host.settled()
        self.assertEqual(len(process.plays()), 1)

    async def test_previous(self) -> None:
        process = await self.play("42")
        process.say(WantPrevious())
        await until(lambda: len(process.plays()) == 2)
        self.assertEqual(process.plays()[1].file, SHARE.format(1))
        self.assertEqual(self.fake.progress, [])

    async def test_a_pick_in_the_episodes_panel_asks_resume(self) -> None:
        process = await self.play("42")
        process.say(WantEpisode(2))
        await until(lambda: len(process.plays()) == 2)
        play = process.plays()[1]
        self.assertEqual((play.file, play.ask_resume), (SHARE.format(3), True))

    async def test_a_pick_of_this_one_or_outside_the_list(self) -> None:
        process = await self.play("42")
        process.say(WantEpisode(1))
        process.say(WantEpisode(9))
        await asyncio.sleep(0.01)
        await self.host.settled()
        self.assertEqual(len(process.plays()), 1)

    async def test_languages_carry_on_within_the_show(self) -> None:
        process = await self.play("42")
        process.say(Tracks(audio="nl", subtitles="off"))
        process.say(WantNext(by_hand=True))
        await until(lambda: len(process.plays()) == 2)
        play = process.plays()[1]
        self.assertEqual((play.carry_audio, play.carry_subtitles), ("nl", "off"))
        film = await self.play("3001")
        self.assertEqual(film.plays()[-1].carry_audio, "")

    def test_next_and_previous_keep_specials_apart(self) -> None:
        items = tuple(
            EpisodeItem(one["key"], f"S{one['season']:02d}E{one['episode']:02d}", one["name"], one["season"], one["watched"])
            for one in episodes_json()
        )
        self.assertEqual(next_item("43", items), None)
        self.assertEqual(next_item("41", items), items[1])
        self.assertEqual(previous_item("41", items), None)
        self.assertEqual(next_item("49", items), None)
        self.assertEqual(previous_item("49", items), None)
        self.assertEqual(next_item("99", items), None)


class ProgressTests(HostCase):
    async def test_throttled_as_the_pc_window(self) -> None:
        process = await self.play("42")
        process.say(Position(ms=1000, duration_ms=2_700_000, state="playing"))
        await until(lambda: len(self.fake.progress) == 1)
        self.clock.now += 2
        process.say(Position(ms=3000, duration_ms=2_700_000, state="playing"))  # not due
        self.clock.now += 1
        process.say(Position(ms=4000, duration_ms=2_700_000, state="paused"))  # a new state
        await until(lambda: len(self.fake.progress) == 2)
        self.clock.now += 1
        process.say(Position(ms=600_000, duration_ms=2_700_000, state="paused"))  # a seek
        await until(lambda: len(self.fake.progress) == 3)
        self.clock.now += 10
        process.say(Position(ms=600_000, duration_ms=2_700_000, state="paused"))  # every 10 s
        await until(lambda: len(self.fake.progress) == 4)
        process.say(Stopped(ms=600_500, duration_ms=2_700_000))
        await until(lambda: len(self.fake.progress) == 5)
        await self.host.settled()
        self.assertEqual(
            self.fake.states(),
            [
                ("42", "playing", 1000, False),
                ("42", "paused", 4000, False),
                ("42", "paused", 600_000, False),
                ("42", "paused", 600_000, False),
                ("42", "stopped", 600_500, False),
            ],
        )
        self.assertEqual(self.fake.progress[-1][1]["duration_ms"], 2_700_000)
        self.assertIn(("stopped", {"key": "42"}), self.events)

    async def test_ended_reports_stopped_at_its_length(self) -> None:
        process = await self.play("42")
        process.say(Position(ms=2_690_000, duration_ms=2_700_000, state="playing"))
        await until(lambda: len(self.fake.progress) == 1)
        process.say(Ended(duration_ms=2_700_000))
        await until(lambda: len(self.fake.progress) == 2)
        await self.host.settled()
        self.assertEqual(self.fake.states()[-1], ("42", "stopped", 2_700_000, False))

    async def test_plex_away_is_said_once_over_the_video(self) -> None:
        self.fake.progress_status = 502
        process = await self.play("42")
        process.say(Position(ms=1000, duration_ms=2_700_000, state="playing"))
        await until(lambda: len(self.fake.progress) == 1)
        process.say(Position(ms=2000, duration_ms=2_700_000, state="paused"))
        await until(lambda: len(self.fake.progress) == 2)
        await self.host.settled()
        notices = [one for one in process.sent() if isinstance(one, Notice)]
        self.assertEqual([one.text for one in notices][1:], [
            "Plex didn't answer, so your place isn't saved there right now."
        ])

    async def test_a_crash_reports_stopped_where_it_was(self) -> None:
        process = await self.play("42")
        process.say(Position(ms=5000, duration_ms=2_700_000, state="playing"))
        await until(lambda: len(self.fake.progress) == 1)
        process.end(1)
        await until(lambda: len(self.fake.progress) == 2)
        await self.host.settled()
        self.assertEqual(self.fake.states()[-1], ("42", "stopped", 5000, False))
        await until(self.host.idle.is_set)

    async def test_closing_reports_and_ends_the_player(self) -> None:
        process = await self.play("42")
        process.say(Position(ms=7000, duration_ms=2_700_000, state="playing"))
        await until(lambda: len(self.fake.progress) == 1)
        await self.host.settled()
        await self.host.aclose()
        self.assertEqual(self.fake.states()[-1], ("42", "stopped", 7000, False))
        self.assertTrue(process.stdin.closed)
        self.assertTrue(self.host.idle.is_set())



FILES = r"C:\Videos\Ark Season 1"
FILE_1 = FILES + r"\The.Ark.S01E01.mkv"
FILE_2 = FILES + r"\The.Ark.S01E02.mkv"


class FileTests(HostCase):
    """A file from Explorer's "Open with" (or dropped on the window): no server, its place on this PC."""

    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        self.files |= {FILE_1, FILE_2}
        self.names[FILES] = ["The.Ark.S01E01.mkv", "The.Ark.S01E02.mkv", "notes.txt"]

    async def play_file(self, path: str) -> FakeProcess:
        self.host.play_file(path)
        await self.host.settled()
        return self.starter.processes[-1]

    async def test_a_file_plays_from_its_place_without_the_server(self) -> None:
        self.places.remember(FILE_1, 600_000, 2_700_000)
        process = await self.play_file(FILE_1)
        play = process.plays()[0]
        self.assertEqual((play.file, play.title, play.line), (FILE_1, "The.Ark.S01E01", ""))
        self.assertEqual((play.start_ms, play.ask_resume), (600_000, True))
        self.assertEqual((play.next_label, play.previous_label, play.episodes), ("S01E02", None, ()))
        self.assertFalse(play.find_subtitles)
        process.say(Position(ms=700_000, duration_ms=2_700_000, state="playing"))
        process.say(Stopped(ms=720_000, duration_ms=2_700_000))
        await until(lambda: self.places.place(FILE_1) == 720_000)
        self.assertEqual((self.fake.asked, self.fake.progress), ([], []))  # the server never heard of it
        self.assertEqual(self.events, [])

    async def test_the_next_file_of_its_folder(self) -> None:
        process = await self.play_file(FILE_1)
        process.say(WantNext(by_hand=False))
        await until(lambda: len(process.plays()) == 2)
        play = process.plays()[1]
        self.assertEqual((play.file, play.ask_resume, play.next_label), (FILE_2, False, None))
        self.assertEqual(self.fake.progress, [])  # no watched mark to send

    async def test_a_file_that_isnt_there(self) -> None:
        self.host.play_file(FILES + r"\gone.mkv")
        await self.host.settled()
        self.assertEqual(self.starter.processes, [])
        self.assertEqual(self.events, [("problem", {"text": "That video isn't there any more."})])
        self.assertTrue(self.host.idle.is_set())

    async def test_closing_keeps_the_place(self) -> None:
        process = await self.play_file(FILE_1)
        process.say(Position(ms=500_000, duration_ms=2_700_000, state="playing"))
        await until(lambda: self.places.place(FILE_1) == 500_000)
        await self.host.aclose()
        self.assertEqual(self.places.place(FILE_1), 500_000)

    async def test_a_dropped_video_plays_and_anything_else_is_said(self) -> None:
        process = await self.play("42")
        process.say(OpenFile(file=FILES + r"\cover.jpg"))
        await until(lambda: any(isinstance(one, Notice) for one in process.sent()[1:]))
        self.assertEqual(process.sent()[-1], Notice(text="That isn't a video file."))
        process.say(OpenFile(file=FILE_2))
        await until(lambda: len(process.plays()) == 2)
        await self.host.settled()
        self.assertEqual(process.plays()[1].file, FILE_2)
        process.say(FindSubtitles(language="nl"))
        await until(lambda: process.sent()[-1] == Notice(text="Finding subtitles isn't available in this version."))

    async def test_beam_is_told_the_apps_accent_colour_by_name(self) -> None:
        self.fake.looks = {"looks": {"accent": "ocean", "theme_mode": "dark"}, "choices": {}}
        await self.play("42")
        command = self.starter.commands[0]
        self.assertEqual(command[command.index("--accent-name") + 1], "ocean")
        self.assertEqual(command[-2:], ["--engine", FOLDER])
        self.assertEqual([path for path in self.fake.paths if "looks" in path], ["/v1/looks"])

    async def test_beam_keeps_its_own_colours_when_the_server_cant_say(self) -> None:
        await self.play("42")  # no /v1/looks on this server
        self.assertNotIn("--accent-name", self.starter.commands[0])

    async def test_beam_does_not_wait_long_for_the_accent(self) -> None:
        self.fake.looks = {"looks": {"accent": "ocean"}}
        self.fake.looks_delay = 0.5
        with mock.patch.object(host_module, "ACCENT_TIMEOUT_S", 0.05):
            await self.play("42")
        self.assertNotIn("--accent-name", self.starter.commands[0])

    async def test_a_subtitle_file_dropped_is_loaded_not_refused(self) -> None:
        process = await self.play("42")
        sub = FILES + r"\Dune.en.srt"
        with self.assertLogs("app.player_host.host", "INFO") as logs:
            process.say(OpenFile(file=sub))
            await until(lambda: Notice(text="Subtitles added from the file.") in process.sent())
        self.assertIn(LoadSubtitle(path=sub), process.sent())
        self.assertEqual(len(process.plays()), 1)
        self.assertFalse([line for line in logs.output if "Dune" in line or ".srt" in line])

    async def test_what_the_player_says_happened_is_logged_by_kind_and_count(self) -> None:
        process = await self.play("42")
        with self.assertLogs("app.player_host.host", "INFO") as logs:
            process.say(Happened(kind="engine_restarted"))
            process.say(Happened(kind=FILES + r"\Dune.mkv"))  # not a kind
            await until(lambda: len([line for line in logs.output if "so far" in line]) == 2)
        text = "\n".join(logs.output)
        self.assertIn("started afresh", text)
        self.assertIn("something else (1 so far)", text)
        self.assertNotIn("Dune", text)

    async def test_a_file_takes_the_servers_last_always_pick(self) -> None:
        process = await self.play("3001")  # always_subtitles "off"
        process.say(AlwaysPick(kind="audio", language="ja"))
        await until(lambda: bool(self.fake.settings))
        process.say(OpenFile(file=FILE_1))
        await until(lambda: len(process.plays()) == 2)
        play = process.plays()[1]
        self.assertEqual((play.always_audio, play.always_subtitles), ("ja", "off"))


NL_SRT = SHARE.format(2).replace(".mkv", ".nl.srt")
SUB_LINK = "http://192.168.1.10:58762/p/secret-link2/sub/0.vtt"
SAVED: dict[str, Any] = {
    "outcome": "saved",
    "subtitle": {"id": "0", "language": "nl", "label": "Dutch", "url": SUB_LINK},
    "path": NL_SRT,
    "reset_at": None,
}


class SubtitleTests(HostCase):
    def loaded(self, process: FakeProcess) -> list[LoadSubtitle]:
        return [one for one in process.sent() if isinstance(one, LoadSubtitle)]

    def notices(self, process: FakeProcess) -> list[str]:
        return [one.text for one in process.sent() if isinstance(one, Notice)]

    async def find(self, process: FakeProcess, language: str = "nl") -> None:
        before = len(process.sent())
        process.say(FindSubtitles(language=language))
        await until(lambda: len(process.sent()) > before)
        await self.host.settled()

    async def test_saved_beside_a_video_played_from_its_path(self) -> None:
        self.fake.subtitle_answers["42"] = SAVED
        process = await self.play("42")
        self.assertEqual(self.loaded(process), [])  # a path: libVLC sees the files beside it
        await self.find(process)
        self.assertEqual(self.fake.subtitle_asks, [("42", {"language": "nl"})])
        self.assertEqual(self.fake.paths[-1], "/v1/play/42/subtitles")
        self.assertEqual(self.loaded(process), [LoadSubtitle(path=NL_SRT)])

    async def test_saved_for_a_video_played_from_its_link(self) -> None:
        self.files.clear()
        self.fake.subtitle_answers["42"] = SAVED
        process = await self.play("42")
        self.assertEqual(process.plays()[0].file, LINK)
        await self.find(process)
        self.assertEqual(self.loaded(process), [LoadSubtitle(path=SUB_LINK, name="Dutch")])

    async def test_a_path_only_answer_for_a_linked_video_says_so(self) -> None:
        self.files.clear()
        self.fake.subtitle_answers["42"] = {"outcome": "already", "path": NL_SRT}
        process = await self.play("42")
        await self.find(process)
        self.assertEqual(self.loaded(process), [])
        self.assertEqual(self.notices(process)[-1], "The subtitles couldn't be fetched.")

    async def test_a_linked_video_loads_the_servers_file_in_its_language(self) -> None:
        self.fake.answers["3001"] = {**DUNE, "source": {"url": LINK}, "always_subtitles": "nld"}
        process = await self.play("3001")
        self.assertEqual(self.loaded(process), [LoadSubtitle(path=LINK + ".srt", language="nl", name="Dutch")])
        await self.find(process, "nl")  # Find subtitles takes it too, without asking the server
        self.assertEqual(self.fake.subtitle_asks, [])
        self.assertEqual(self.loaded(process)[-1], LoadSubtitle(path=LINK + ".srt", name="Dutch"))

    def dune_with(self, *subtitles: dict[str, Any]) -> None:
        self.fake.answers["3001"] = {
            **DUNE, "source": {"url": LINK}, "always_subtitles": "nl", "subtitles": list(subtitles)
        }

    FORCED = {"id": "0", "language": "nl", "label": "Dutch", "forced": True, "url": LINK + ".forced.vtt"}
    PLAIN = {"id": "1", "language": "nl", "label": "Dutch", "forced": False, "url": LINK + ".plain.vtt"}

    async def test_the_plain_subtitle_wins_over_the_forced_one_in_any_order(self) -> None:
        for order in ((self.FORCED, self.PLAIN), (self.PLAIN, self.FORCED)):
            with self.subTest(order[0]["id"]):
                self.dune_with(*order)
                process = await self.play("3001")
                self.assertEqual(  # the process is the same one each time: its last load is this video's
                    self.loaded(process)[-1], LoadSubtitle(path=LINK + ".plain.vtt", language="nl", name="Dutch")
                )

    async def test_a_forced_subtitle_alone_is_loaded_and_named_so(self) -> None:
        self.dune_with(self.FORCED)  # the PC window's rule: something beats nothing
        process = await self.play("3001")
        self.assertEqual(
            self.loaded(process),
            [LoadSubtitle(path=LINK + ".forced.vtt", language="nl", name="Dutch · foreign speech only", forced=True)],
        )

    OTHER_SAVED = {
        "outcome": "saved",
        "path": None,
        "subtitle": {"id": "2", "language": "nl", "label": "Dutch", "forced": False, "url": LINK + ".2.vtt"},
    }

    def other_dune(self, *subtitles: dict[str, Any], other: bool = True) -> None:
        self.dune_with(*subtitles)
        self.fake.answers["3001"] = {**self.fake.answers["3001"], **({"other_subtitles": True} if other else {})}

    async def test_the_play_line_says_where_find_looks_for_others(self) -> None:
        self.other_dune(self.FORCED, self.PLAIN)
        process = await self.play("3001")
        play = process.plays()[-1]
        self.assertTrue(play.others_ok)
        self.assertEqual(play.have_full, ("nl",))  # the forced file alone doesn't make a language full

    async def test_the_start_sound_goes_into_the_play_line(self) -> None:
        self.other_dune(self.PLAIN)
        self.fake.answers["3001"] = {
            **self.fake.answers["3001"], "start_audio": {"prefer": ["ko", "EN"], "fine": ["en", "nl"]}
        }
        process = await self.play("3001")
        play = process.plays()[-1]
        self.assertEqual((play.start_prefer, play.start_fine), (("ko", "en"), ("en", "nl")))
        self.assertEqual(play.always_audio, "")  # never the person's own rule

    async def test_an_older_server_or_a_odd_start_sound_means_none(self) -> None:
        odd: list[Any] = [None, "en", {"prefer": "en"}, {"prefer": [1, None, ""], "fine": {"x": 1}}, [], {}]
        for answer in odd:
            with self.subTest(answer):
                self.other_dune(self.PLAIN)
                if answer is not None:
                    self.fake.answers["3001"] = {**self.fake.answers["3001"], "start_audio": answer}
                process = await self.play("3001")
                play = process.plays()[-1]
                self.assertEqual((play.start_prefer, play.start_fine), ((), ()))

    async def test_an_older_server_says_nothing_about_others(self) -> None:
        self.other_dune(self.PLAIN, other=False)
        process = await self.play("3001")
        self.assertFalse(process.plays()[-1].others_ok)

    async def test_find_others_asks_the_server_for_other_ones(self) -> None:
        self.other_dune(self.PLAIN)
        self.fake.subtitle_answers["3001"] = self.OTHER_SAVED
        process = await self.play("3001")
        process.say(FindSubtitles(language="nl", other=True))
        await until(lambda: bool(self.fake.subtitle_asks))
        await self.host.settled()
        self.assertEqual(self.fake.subtitle_asks, [("3001", {"language": "nl", "other": True})])
        self.assertEqual(
            self.loaded(process)[-1], LoadSubtitle(path=LINK + ".2.vtt", name="Dutch", forced=False)
        )

    async def test_other_is_never_sent_to_a_server_that_didnt_say_it_can(self) -> None:
        self.other_dune(self.PLAIN, other=False)
        process = await self.play("3001")
        process.say(FindSubtitles(language="nl", other=True))  # a window that was told otherwise
        await self.host.settled()
        await until(lambda: self.loaded(process)[-1].path == LINK + ".plain.vtt")
        self.assertEqual(self.fake.subtitle_asks, [])  # the file beside, as before

    async def test_no_more_other_subtitles_in_words(self) -> None:
        self.other_dune(self.PLAIN)
        self.fake.subtitle_answers["3001"] = {"outcome": "no_more", "path": None, "subtitle": None}
        process = await self.play("3001")
        process.say(FindSubtitles(language="nl", other=True))
        await until(lambda: "There are no other subtitles in that language." in self.notices(process))

    async def test_a_found_forced_file_is_named_in_new_words(self) -> None:
        self.other_dune(self.PLAIN)
        self.fake.subtitle_answers["3001"] = {
            "outcome": "saved", "path": None,
            "subtitle": {"id": "3", "language": "nl", "label": "Dutch", "forced": True, "url": LINK + ".3.vtt"},
        }
        process = await self.play("3001")
        process.say(FindSubtitles(language="nl", other=True))
        await until(lambda: self.loaded(process)[-1].path == LINK + ".3.vtt")
        self.assertEqual(self.loaded(process)[-1].name, "Dutch · foreign speech only")
        self.assertTrue(self.loaded(process)[-1].forced)

    async def test_a_subtitle_without_the_flag_is_a_plain_one(self) -> None:
        older = {"id": "0", "language": "nl", "label": "Dutch", "url": LINK + ".old.vtt"}
        self.dune_with(self.FORCED, older)  # an older server: missing = false
        process = await self.play("3001")
        self.assertEqual(self.loaded(process)[0].path, LINK + ".old.vtt")

    async def test_find_subtitles_takes_a_plain_file_beside_the_video(self) -> None:
        self.dune_with(self.FORCED, self.PLAIN)
        process = await self.play("3001")
        await self.find(process, "nl")
        self.assertEqual(self.fake.subtitle_asks, [])
        self.assertEqual(self.loaded(process)[-1].path, LINK + ".plain.vtt")

    async def test_find_subtitles_isnt_answered_by_a_forced_file_alone(self) -> None:
        self.dune_with(self.FORCED)
        self.fake.subtitle_answers["3001"] = SAVED
        process = await self.play("3001")
        await self.find(process, "nl")
        self.assertEqual(self.fake.subtitle_asks, [("3001", {"language": "nl"})])  # the server is asked

    async def test_subtitles_off_or_another_language_loads_none(self) -> None:
        for always in ("off", "", "de"):
            with self.subTest(always):
                self.fake.answers["3001"] = {**DUNE, "source": {"url": LINK}, "always_subtitles": always}
                process = await self.play("3001")
                self.assertEqual(self.loaded(process), [])

    async def test_the_carried_language_wins_over_always_pick(self) -> None:
        self.files.clear()
        dutch = [{"id": "0", "language": "nl", "label": "Dutch", "url": SUB_LINK}]
        for key, number in (("42", 2), ("43", 3)):
            self.fake.answers[key] = {
                **episode_answer(key, number), "subtitles": dutch, "always_subtitles": "en"
            }
        process = await self.play("42")
        self.assertEqual(self.loaded(process), [])
        process.say(Tracks(audio="", subtitles="nl"))
        process.say(WantNext(by_hand=True))
        await until(lambda: len(process.plays()) == 2)
        await self.host.settled()
        self.assertEqual(self.loaded(process), [LoadSubtitle(path=SUB_LINK, language="nl", name="Dutch")])

    async def test_outcomes_in_plain_words(self) -> None:
        cases: dict[str, dict[str, Any]] = {
            "OpenSubtitles has no subtitles in that language for this video.": {"outcome": "not_found"},
            "MediaForge is off, so subtitles can't be found.": {"outcome": "forge_off"},
            "Today's subtitle downloads are used up; more tomorrow": {"outcome": "quota"},
            "The subtitles couldn't be fetched.": {"outcome": "something_new"},
        }
        process = await self.play("42")
        for text, answer in cases.items():
            with self.subTest(text):
                self.fake.subtitle_answers["42"] = {**answer, "path": NL_SRT}
                await self.find(process)
                self.assertEqual(self.notices(process)[-1], text)
        self.fake.subtitle_answers["42"] = {"outcome": "quota", "reset_at": "2026-11-30T01:00:00+00:00"}
        await self.find(process)
        self.assertIn("used up; more after ", self.notices(process)[-1])
        self.assertEqual(self.loaded(process), [])

    async def test_a_server_without_the_route(self) -> None:
        process = await self.play("42")
        await self.find(process)
        self.assertEqual(self.notices(process)[-1], "This player can't do that yet.")

    async def test_always_pick_is_stored_and_kept_for_the_next_video(self) -> None:
        process = await self.play("42")
        process.say(AlwaysPick(kind="subtitles", language="nl"))
        await until(lambda: bool(self.fake.settings))
        await self.host.settled()
        self.assertEqual(self.fake.settings, [("PATCH", {"shared": {"always_subtitles": "nl"}})])
        process.say(AlwaysPick(kind="audio", language=""))
        await until(lambda: len(self.fake.settings) == 2)
        self.assertEqual(self.fake.settings[1][1], {"shared": {"always_audio": ""}})
        process.say(WantNext(by_hand=True))
        await until(lambda: len(process.plays()) == 2)
        play = process.plays()[1]
        self.assertEqual((play.always_audio, play.always_subtitles), ("", "nl"))  # the answer said "en", ""

    async def test_always_pick_on_a_member_device_stays_for_this_run(self) -> None:
        for error in ((403, "not_manager"), (400, "bad_request")):
            with self.subTest(error):
                self.fake.settings_error = error
                process = await self.play("42")
                before = len(process.sent())
                process.say(AlwaysPick(kind="subtitles", language="off"))
                await until(lambda: bool(self.fake.settings))
                await self.host.settled()
                self.assertEqual(len(process.sent()), before)  # nothing said
                self.assertTrue(any("kept for this run" in line for line in self.logs.output))
                self.fake.settings.clear()
        self.host.play("43")
        await self.host.settled()
        self.assertEqual(self.starter.processes[-1].plays()[-1].always_subtitles, "off")

    async def test_an_answer_for_a_video_no_longer_on_screen_is_dropped(self) -> None:
        self.fake.subtitle_answers["42"] = SAVED
        self.fake.subtitle_delay = 0.2  # answers after the next episode is on screen
        process = await self.play("42")
        process.say(FindSubtitles(language="nl"))
        process.say(WantNext(by_hand=True))
        await until(lambda: len(process.plays()) == 2)
        await self.host.settled()
        self.assertEqual(self.loaded(process), [])


class ClientTests(IsolatedAsyncioTestCase):
    async def answer(self, response: httpx.Response) -> ServerProblem:
        server = PlayServer(BASE, TOKEN, transport=httpx.MockTransport(lambda _request: response))
        try:
            with self.assertRaises(ServerProblem) as caught:
                await server.play("42")
        finally:
            await server.aclose()
        return caught.exception

    async def test_problems_by_their_kind(self) -> None:
        cases = {
            "no_longer_there": httpx.Response(404, json={"error": "no_longer_there"}),
            "folder_timeout": httpx.Response(504, json={"error": "folder_timeout"}),
            "no_library": httpx.Response(409, json={"error": "no_library"}),
            "not_paired": httpx.Response(401),
            "bad_answer": httpx.Response(200, json={"kind": "film"}),
            "refused": httpx.Response(400, json={"error": "bad_request"}),
            "unsupported": httpx.Response(404, json={"error": "not_found"}),
            "not_manager": httpx.Response(403, json={"error": "not_manager"}),
            "plex_unreachable": httpx.Response(502, json={"error": "plex_unreachable"}),
        }
        for kind, response in cases.items():
            with self.subTest(kind):
                self.assertEqual((await self.answer(response)).kind, kind)

    async def test_no_answer(self) -> None:
        def refuse(request: httpx.Request) -> httpx.Response:
            raise httpx.ConnectError("no route to 127.0.0.1", request=request)

        server = PlayServer(BASE, TOKEN, transport=httpx.MockTransport(refuse))
        with self.assertRaises(ServerProblem) as caught:
            await server.play("42")
        await server.aclose()
        self.assertEqual(caught.exception.kind, "unreachable")
        self.assertNotIn("127.0.0.1", str(caught.exception))

    async def test_a_folder_key_keeps_its_colons(self) -> None:
        fake = FakeServer()
        fake.answers["episode:1399:1:2"] = DUNE
        server = PlayServer(BASE, TOKEN, transport=httpx.MockTransport(fake))
        info = await server.play("episode:1399:1:2")
        await server.progress("episode:1399:1:2", "paused", -5, 100, watched=True)
        await server.aclose()
        self.assertEqual(info.key, "episode:1399:1:2")  # the key asked for
        self.assertEqual((info.title, info.line, info.link), ("Dune: Part Two", "2024", None))
        self.assertEqual([one.language for one in info.subtitles], ["nl"])
        self.assertEqual([one.forced for one in info.subtitles], [False])  # missing: an older PC
        self.assertEqual(fake.paths[0], "/v1/play/episode:1399:1:2")
        self.assertEqual(
            fake.progress[0][1], {"state": "paused", "position_ms": 0, "duration_ms": 100, "watched": True}
        )

    async def test_a_found_subtitle_is_read_strictly(self) -> None:
        async def ask(answer: object) -> Any:
            def reply(_request: httpx.Request) -> httpx.Response:
                return httpx.Response(200, json=answer)

            server = PlayServer(BASE, TOKEN, transport=httpx.MockTransport(reply))
            try:
                return await server.subtitles("42", "nl")
            finally:
                await server.aclose()

        found = await ask({"outcome": "not_found", "path": NL_SRT, "subtitle": SAVED["subtitle"]})
        self.assertEqual((found.outcome, found.path, found.subtitle), ("not_found", None, None))
        found = await ask({"outcome": "quota", "reset_at": "tomorrow"})
        self.assertEqual((found.outcome, found.reset_at), ("quota", None))
        wrongs: list[object] = [
            {"outcome": 3},
            [],
            {"outcome": "saved", "subtitle": {"id": "0", "url": "file:///x.srt"}},
        ]
        for wrong in wrongs:
            with self.subTest(wrong), self.assertRaises(ServerProblem) as caught:
                await ask(wrong)
            self.assertEqual(caught.exception.kind, "bad_answer")

    async def test_a_link_must_be_http(self) -> None:
        problem = await self.answer(httpx.Response(200, json={**DUNE, "source": {"url": "file:///C:/x.mkv"}}))
        self.assertEqual(problem.kind, "bad_answer")


class PinTests(IsolatedAsyncioTestCase):
    def certificate(self) -> str:
        try:
            from cryptography.hazmat.primitives import serialization
        except ImportError:
            self.skipTest("cryptography isn't installed")
        import tempfile

        from app.services.phone.certificate import _make

        with tempfile.TemporaryDirectory() as folder:
            made = _make(Path(folder) / "key.pem")
        return made.public_bytes(serialization.Encoding.PEM).decode("ascii")

    async def test_the_pinned_certificate(self) -> None:
        pem = self.certificate()
        asked: list[tuple[str, int]] = []

        def read(address: tuple[str, int]) -> str:
            asked.append(address)
            return pem

        context = await pinned_context(BASE, fingerprint_of(pem).upper(), read=read)
        self.assertEqual(asked, [("127.0.0.1", 58760)])
        self.assertFalse(context.check_hostname)

    async def test_another_certificate_is_refused(self) -> None:
        pem, other = self.certificate(), self.certificate()
        with self.assertRaises(ServerProblem) as caught:
            await pinned_context(BASE, fingerprint_of(other), read=lambda _address: pem)
        self.assertEqual(caught.exception.kind, "wrong_server")

    async def test_no_certificate_or_no_https(self) -> None:
        def fail(_address: tuple[str, int]) -> str:
            raise ConnectionRefusedError

        for url, read in ((BASE, fail), ("http://127.0.0.1:58760", lambda _address: "")):
            with self.subTest(url), self.assertRaises(ServerProblem) as caught:
                await pinned_context(url, "00", read=read)
            self.assertEqual(caught.exception.kind, "unreachable")


class ControlTests(TestCase):
    def test_lines(self) -> None:
        self.assertEqual(read_control('{"type": "token", "token": "abc"}'), TokenLine("abc"))
        self.assertEqual(read_control('{"type": "play", "key": "42"}'), PlayLine("42", True))
        self.assertEqual(
            read_control('{"type": "play", "key": "42", "ask_resume": false}'), PlayLine("42", False)
        )
        self.assertEqual(
            read_control('{"type": "play", "key": "plex:5", "ask_resume": true, "play_in": "vlc"}'),
            PlayLine("plex:5", True, "vlc"),
        )
        for other in ('"airgrabber"', '"x"', "5", "null"):  # anything but vlc: Beam, as before
            self.assertEqual(read_control('{"type": "play", "key": "42", "play_in": ' + other + "}"), PlayLine("42", True))
        self.assertEqual(read_control('{"type": "close"}'), CloseLine())
        for bad in ("", "[]", "{", '{"type": "play"}', '{"type": "token", "token": ""}', '{"type": "x"}'):
            self.assertIsNone(read_control(bad), bad)


class RunTests(IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.enterContext(self.assertLogs("app.player_host", logging.DEBUG))
        logging.getLogger("app.player_host").info("start")

    async def run_with(
        self,
        lines: list[str | None],
        *,
        engine: Engine | None = Engine(FOLDER),
        pin_problem: str = "",
        why: str | None = "no_vlc",
        plain: dict[str, Any] | None = None,
    ) -> tuple[int, list[tuple[str, dict[str, Any]]], FakeServer, FakeStarter]:
        fake, starter = FakeServer(), FakeStarter()
        events: list[tuple[str, dict[str, Any]]] = []
        queue: asyncio.Queue[str | None] = asyncio.Queue()
        for line in lines:
            queue.put_nowait(line)

        async def pin(_url: str, _fingerprint: str) -> Any:
            if pin_problem:
                raise ServerProblem(pin_problem)  # type: ignore[arg-type]
            return True

        def make_server(url: str, token: str, *, verify: Any) -> PlayServer:
            self.assertEqual(token, TOKEN)
            return PlayServer(url, token, transport=httpx.MockTransport(fake))

        options = entry.parse(["--server", BASE, "--fingerprint", "ab"])
        assert options is not None
        def emit(kind: str, **fields: Any) -> None:
            events.append((kind, fields))
            if kind == "playing" or (engine is None and kind == "problem" and "why" in fields and fields["why"] != "opened"):
                queue.put_nowait(None)  # then stdin ends

        code = await entry.run(
            options,
            queue,
            emit,
            find=lambda: engine,
            why_not=lambda: why,
            make_server=make_server,
            pin=pin,
            host_options={"starter": starter, "look": lambda: [], "is_file": lambda _path: True},
            plain_options=plain,
        )
        return code, events, fake, starter

    async def test_plays_then_closes_when_stdin_ends(self) -> None:
        token = json.dumps({"type": "token", "token": TOKEN})
        code, events, fake, starter = await self.run_with([token, '{"type": "play", "key": "42"}'])
        self.assertEqual(fake.asked, ["42"])
        self.assertEqual(code, entry.EXIT_DONE)
        self.assertEqual([kind for kind, _ in events][:2], ["ready", "playing"])
        self.assertEqual(events[-1][0], "closed")
        self.assertTrue(starter.processes[0].stdin.closed)  # stdin's end closed the window

    async def test_a_file_from_explorer(self) -> None:
        starter = FakeStarter()
        told: list[str] = []
        with tempfile.TemporaryDirectory() as folder:
            places = LocalPlaces(Path(folder) / "played-files.json")
            running = asyncio.create_task(
                entry.run_file(
                    FILE_1,
                    find=lambda: Engine(FOLDER),
                    tell=told.append,
                    host_options={
                        "starter": starter, "look": lambda: [], "is_file": lambda _path: True,
                        "places": places, "names_in": lambda _folder: [],
                    },
                )
            )
            await until(lambda: bool(starter.processes) and bool(starter.processes[0].plays()))
            process = starter.processes[0]
            self.assertEqual(process.plays()[0].file, FILE_1)
            process.say(Stopped(ms=400_000, duration_ms=2_700_000))
            await until(lambda: places.place(FILE_1) == 400_000)
            process.end()  # the window closed
            self.assertEqual(await running, entry.EXIT_DONE)
        self.assertEqual(told, [])

    async def test_a_file_without_vlc_or_that_isnt_there_says_so(self) -> None:
        told: list[str] = []
        code = await entry.run_file(FILE_1, find=lambda: None, tell=told.append)
        self.assertEqual((code, told), (entry.EXIT_NOT_READY, ["Beam needs VLC installed (64-bit)."]))
        told.clear()
        starter = FakeStarter()
        code = await entry.run_file(
            FILE_1, find=lambda: Engine(FOLDER), tell=told.append,
            host_options={"starter": starter, "is_file": lambda _path: False},
        )
        self.assertEqual((code, told, starter.processes), (entry.EXIT_DONE, ["That video isn't there any more."], []))

    def test_options(self) -> None:
        self.assertIsNotNone(entry.parse(["--file", FILE_1]))
        self.assertIsNotNone(entry.parse(["--server", BASE, "--fingerprint", "ab", "--language", "nl"]))
        self.assertIsNone(entry.parse(["--server", BASE]))
        self.assertIsNone(entry.parse([]))

    async def test_no_token(self) -> None:
        code, events, _fake, _starter = await self.run_with(['{"type": "play", "key": "42"}'])
        self.assertEqual((code, events), (entry.EXIT_NOT_READY, [("closed", {})]))

    async def test_the_wrong_server(self) -> None:
        token = json.dumps({"type": "token", "token": TOKEN})
        code, events, fake, _starter = await self.run_with([token], pin_problem="wrong_server")
        self.assertEqual(code, entry.EXIT_NOT_READY)
        self.assertEqual([kind for kind, _ in events], ["problem", "closed"])
        self.assertEqual(fake.headers, [])  # the token never went out

    async def test_no_vlc_still_opens_the_video(self) -> None:
        token = json.dumps({"type": "token", "token": TOKEN})
        opened: list[str] = []

        def opener(path: str) -> str:
            opened.append(path)
            return "vlc"

        code, events, fake, starter = await self.run_with(
            [token, '{"type": "play", "key": "42"}'],
            engine=None,
            why="no_binding",
            plain={"opener": opener, "is_file": lambda _path: True},
        )
        self.assertEqual((code, fake.asked, starter.processes), (entry.EXIT_DONE, ["42"], []))
        self.assertEqual(opened, [SHARE.format(2)])
        self.assertEqual([kind for kind, _ in events], ["ready", "problem", "playing", "closed"])
        problem = events[1][1]
        self.assertEqual(problem["why"], "no_engine_no_binding")
        self.assertEqual(problem["text"], "Beam needs VLC installed (64-bit), so this opens in VLC.")

    async def test_no_vlc_and_a_video_that_isnt_on_this_pc(self) -> None:
        token = json.dumps({"type": "token", "token": TOKEN})
        opened: list[str] = []

        def record(path: str) -> str:
            opened.append(path)
            return "vlc"

        code, events, _fake, _starter = await self.run_with(
            [token, '{"type": "play", "key": "42"}'],
            engine=None,
            plain={"opener": record, "is_file": lambda _path: False},
        )
        self.assertEqual((code, opened), (entry.EXIT_DONE, []))
        self.assertEqual([kind for kind, _ in events], ["ready", "problem", "closed"])
        self.assertEqual(events[1][1]["why"], "no_engine_no_vlc")
        self.assertIn("isn't on this PC", events[1][1]["text"])

    async def test_no_vlc_and_nothing_to_open_it_with(self) -> None:
        token = json.dumps({"type": "token", "token": TOKEN})

        def opener(_path: str) -> str:
            raise OSError("none")

        _code, events, _fake, _starter = await self.run_with(
            [token, '{"type": "play", "key": "42"}'],
            engine=None,
            plain={"opener": opener, "is_file": lambda _path: True},
        )
        self.assertEqual([kind for kind, _ in events], ["ready", "problem", "closed"])
        self.assertEqual(events[1][1]["text"], "Beam needs VLC installed (64-bit).")

    async def test_no_vlc_and_the_server_says_no(self) -> None:
        token = json.dumps({"type": "token", "token": TOKEN})
        _code, events, fake, _starter = await self.run_with(
            [token, '{"type": "play", "key": "99"}'], engine=None, plain={"opener": lambda path: "vlc"}
        )
        self.assertEqual(fake.asked, ["99"])
        self.assertEqual(events[1][0], "problem")
        self.assertEqual(events[1][1]["why"], "no_longer_there")


class CrashTests(TestCase):
    def test_an_error_nobody_expected_is_logged_and_said(self) -> None:
        said: list[tuple[str, dict[str, Any]]] = []
        boom = RuntimeError("C:/Users/Someone/secret.mkv")
        options = entry.parse(["--server", BASE, "--fingerprint", "ab"])
        with (
            mock.patch.object(entry, "data_folder", return_value=Path(tempfile.gettempdir())),
            mock.patch.object(entry, "start_logging"),
            mock.patch.object(running, "hold"),
            mock.patch.object(entry, "output", return_value=lambda kind, **fields: said.append((kind, fields))),
            mock.patch.object(entry, "run", side_effect=boom),
            mock.patch.object(sys, "stdin", SimpleNamespace(buffer=io.BytesIO(b""))),
            self.assertLogs("app.player_host", logging.ERROR) as logs,
        ):
            assert options is not None
            code = entry.main(["--server", BASE, "--fingerprint", "ab"])
        self.assertEqual(code, entry.EXIT_CRASHED)
        self.assertEqual([kind for kind, _ in said], ["problem", "closed"])
        self.assertEqual(said[0][1]["why"], "crashed")
        self.assertEqual(said[0][1]["text"], "Beam couldn't be started.")
        self.assertIn("RuntimeError", logs.output[0])
        self.assertNotIn("secret", logs.output[0])  # its message may hold a path: only its kind and place


class LinkTests(TestCase):
    def test_is_link(self) -> None:
        self.assertTrue(is_link(LINK))
        self.assertTrue(is_link("HTTPS://host/x"))
        self.assertFalse(is_link(r"\\nas\video\x.mkv"))
        self.assertFalse(is_link(r"C:\Videos\http.mkv"))

    def test_a_link_opens_as_a_location(self) -> None:
        instance = mock.MagicMock()
        engine = VlcEngine(mock.MagicMock(), instance)
        engine.load(LINK)
        instance.media_new_location.assert_called_once_with(LINK)
        instance.media_new_path.assert_not_called()
        engine.load(r"C:\Videos\film.mkv")
        instance.media_new_path.assert_called_once_with(r"C:\Videos\film.mkv")

    def test_a_subtitle_link_is_added_as_it_is(self) -> None:
        vlc = mock.MagicMock()
        player = mock.MagicMock()
        engine = VlcEngine(vlc, mock.MagicMock())
        engine._player = player
        engine.add_subtitle(LINK + ".vtt")
        engine.add_subtitle(r"C:\Videos\film.nl.srt")
        self.assertEqual(
            [one.args[1] for one in player.add_slave.call_args_list],
            [LINK + ".vtt", "file:///C:/Videos/film.nl.srt"],
        )


_IMPORTS = """
import sys
import app.player_host.__main__
import app.media_player, app.media_player_window, app.identity, app.ui.branding, app.ui.gc_guard
import app.forge.ui.file_drops, app.media_keys, app.sound_device, app.taskbar_buttons, app.media_preview
import app.trailer_player, app.models, app.ui.theme, app.config, app.i18n_nl, app.i18n_nl_forge
for name, module in sorted(sys.modules.items()):
    if name == "app" or name.startswith("app."):
        print(getattr(module, "__file__", "") or "")
"""


class ImportTests(TestCase):
    def test_the_host_opens_no_window_and_no_services(self) -> None:
        script = (
            "import sys, app.player_host.__main__\n"
            "print(' '.join(sorted(name for name in sys.modules)))\n"
        )
        result = subprocess.run(
            [sys.executable, "-c", script], cwd=APP_ROOT, capture_output=True, text=True, check=True
        )
        loaded = result.stdout.split()
        for name in loaded:
            for refused in ("app.services", "app.database", "app.ui", "tkinter", "customtkinter"):
                self.assertFalse(name == refused or name.startswith(refused + "."), name)

    def test_the_install_holds_what_both_processes_import(self) -> None:
        result = subprocess.run(
            [sys.executable, "-c", _IMPORTS], cwd=APP_ROOT, capture_output=True, text=True, check=True
        )
        for file in filter(None, result.stdout.splitlines()):
            relative = Path(file).resolve().relative_to(APP_ROOT).as_posix()
            self.assertTrue(covers(PLAYER_ENTRIES, relative), relative)

    def test_every_entry_is_there(self) -> None:
        for entry_path in PLAYER_ENTRIES:
            self.assertTrue((APP_ROOT / entry_path).exists(), entry_path)


class RunningTests(TestCase):
    """The mutex an update waits on (app/player_host/running.py): one per install folder."""

    def test_one_name_per_install_folder(self) -> None:
        from app.player_host import running

        one = running.mutex_name(Path(r"C:\Users\x\AppData\Local\Programs\AirGrabber"))
        self.assertEqual(one, running.mutex_name(Path(r"c:\users\X\appdata\local\programs\airgrabber")))
        self.assertNotEqual(one, running.mutex_name(Path(r"D:\AirGrabber")))
        self.assertTrue(one.startswith(running.PREFIX))
        self.assertEqual(running.PREFIX, r"Local\AirGrabberPlayer-")
        self.assertNotIn("Users", one)  # no path in it

    @mock.patch.object(sys, "platform", "win32")
    def test_held_while_it_runs(self) -> None:
        if os.name != "nt":
            self.skipTest("Windows only")
        from app.player_host import running

        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            self.assertFalse(running.is_running(root))
            handle = running.hold(root)
            try:
                self.assertIsNotNone(handle)
                self.assertTrue(running.is_running(root))
            finally:
                running.release(handle)
            self.assertFalse(running.is_running(root))


class FakeFileSubtitles:
    """The server's Find subtitles for a file (app/player_host/file_subtitles.py), faked."""

    def __init__(self, *, there: bool = True) -> None:
        self.there = there
        self.asked: list[tuple[str, str]] = []
        self.others: list[bool] = []
        self.answer: Any = None  # a FoundSubtitle, or a ServerProblem to raise

    def available(self) -> bool:
        return self.there

    async def fetch(self, path: str, language: str, *, other: bool = False) -> Any:
        self.asked.append((path, language))
        self.others.append(other)
        if isinstance(self.answer, ServerProblem):
            raise self.answer
        return self.answer


class FileSubtitleHostTests(HostCase):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        self.finder = FakeFileSubtitles()
        self.host._file_subtitles = self.finder
        self.files |= {FILE_1}
        self.names[FILES] = ["The.Ark.S01E01.mkv"]

    async def open(self) -> FakeProcess:
        self.host.play_file(FILE_1)
        await self.host.settled()
        return self.starter.processes[-1]

    async def find(self, process: FakeProcess) -> None:
        before = len(process.sent())
        process.say(FindSubtitles(language="nl"))
        await until(lambda: len(process.sent()) > before)
        await self.host.settled()

    async def test_found_beside_the_file_and_loaded(self) -> None:
        from app.player_host.client import FoundSubtitle

        srt = FILE_1.replace(".mkv", ".nl.srt")
        self.finder.answer = FoundSubtitle(outcome="saved", path=srt)
        process = await self.open()
        self.assertTrue(process.plays()[0].find_subtitles)
        await self.find(process)
        self.assertEqual(self.finder.asked, [(FILE_1, "nl")])
        self.assertEqual(process.sent()[-1], LoadSubtitle(path=srt))
        self.assertEqual(self.fake.asked, [])  # never the device's own routes

    async def test_the_play_line_names_the_full_languages_beside_the_file(self) -> None:
        self.sub_names[FILES] = [
            "The.Ark.S01E01.nl.srt", "The.Ark.S01E01.en.forced.srt", "The.Ark.S01E01.fr.2.srt", "The.Ark.S01E02.de.srt",
        ]
        process = await self.open()
        play = process.plays()[0]
        self.assertTrue(play.others_ok)
        self.assertEqual(play.have_full, ("fr", "nl"))  # another video's, and a forced one alone, don't count

    async def test_find_others_for_a_file_sends_other_and_loads_the_new_file(self) -> None:
        from app.player_host.client import FoundSubtitle

        srt = FILE_1.replace(".mkv", ".nl.2.srt")
        self.finder.answer = FoundSubtitle(outcome="saved", path=srt)
        process = await self.open()
        process.say(FindSubtitles(language="nl", other=True))
        await until(lambda: bool(self.finder.asked))
        await self.host.settled()
        self.assertEqual(self.finder.others, [True])
        self.assertEqual(process.sent()[-1], LoadSubtitle(path=srt))

    async def test_an_older_server_answering_already_to_other_says_no_more(self) -> None:
        from app.player_host.client import FoundSubtitle

        self.finder.answer = FoundSubtitle(outcome="already", path=FILE_1.replace(".mkv", ".nl.srt"))
        process = await self.open()
        process.say(FindSubtitles(language="nl", other=True))
        await until(lambda: bool(self.finder.asked))
        await self.host.settled()
        self.assertEqual(process.sent()[-1], Notice(text="There are no other subtitles in that language."))

    async def test_no_server_here_no_find_subtitles(self) -> None:
        self.finder.there = False
        process = await self.open()
        self.assertFalse(process.plays()[0].find_subtitles)

    async def test_what_went_wrong_in_words(self) -> None:
        from app.player_host.client import FoundSubtitle

        off = ServerProblem("unavailable")
        off.message = "MediaForge is off, so subtitles can't be found."
        cases: list[tuple[Any, str]] = [
            (off, "MediaForge is off, so subtitles can't be found."),
            (ServerProblem("busy"), "That's a lot of subtitle searches at once. Try again in a minute."),
            (ServerProblem("no_longer_there"), "That video isn't there any more."),
            (FoundSubtitle(outcome="not_found"), "OpenSubtitles has no subtitles in that language for this video."),
        ]
        process = await self.open()
        for answer, text in cases:
            with self.subTest(text):
                self.finder.answer = answer
                await self.find(process)
                self.assertEqual(process.sent()[-1], Notice(text=text))


class FileSubtitlesClientTests(IsolatedAsyncioTestCase):
    async def test_the_route_and_its_secret(self) -> None:
        from app.player_host.file_subtitles import SECRET_HEADER, FileSubtitles, ThisPc

        seen: list[httpx.Request] = []
        secrets = iter(["old-secret", "new-secret", "new-secret"])

        def reply(request: httpx.Request) -> httpx.Response:
            seen.append(request)
            if request.headers[SECRET_HEADER] == "old-secret":
                return httpx.Response(403, json={"error": "not_local"})
            return httpx.Response(200, json={"outcome": "saved", "path": FILE_1 + ".nl.srt", "subtitle": None})

        async def pin(url: str, fingerprint: str) -> Any:
            self.assertEqual((url, fingerprint), ("https://127.0.0.1:58760", "ab12"))
            return True

        finder = FileSubtitles(
            read=lambda: ThisPc(port=58760, fingerprint="ab12", secret=next(secrets)),
            pin=pin,
            transport=httpx.MockTransport(reply),
        )
        found = await finder.fetch(FILE_1, "nl")
        self.assertEqual((found.outcome, found.path), ("saved", FILE_1 + ".nl.srt"))
        self.assertEqual(len(seen), 2)  # a server that restarted: its new secret read and tried again
        last = seen[-1]
        self.assertEqual(last.url.path, "/v1/play/file/subtitles")
        self.assertNotIn("authorization", last.headers)
        self.assertEqual(json.loads(last.content), {"path": FILE_1, "language": "nl"})

    async def test_other_goes_in_the_body_only_when_asked(self) -> None:
        from app.player_host.file_subtitles import FileSubtitles, ThisPc

        bodies: list[Any] = []

        def reply(request: httpx.Request) -> httpx.Response:
            bodies.append(json.loads(request.content))
            return httpx.Response(200, json={"outcome": "no_more", "path": None, "subtitle": None})

        async def pin(_url: str, _fingerprint: str) -> Any:
            return True

        finder = FileSubtitles(
            read=lambda: ThisPc(port=1, fingerprint="ab", secret="s"), pin=pin, transport=httpx.MockTransport(reply)
        )
        found = await finder.fetch(FILE_1, "nl", other=True)
        await finder.fetch(FILE_1, "nl")
        self.assertEqual(found.outcome, "no_more")
        self.assertEqual(bodies, [{"path": FILE_1, "language": "nl", "other": True}, {"path": FILE_1, "language": "nl"}])

    async def test_problems_by_kind(self) -> None:
        from app.player_host.file_subtitles import FileSubtitles, ThisPc

        async def pin(_url: str, _fingerprint: str) -> Any:
            return True

        cases = {
            "refused": httpx.Response(400, json={"error": "bad_request"}),
            "no_longer_there": httpx.Response(404, json={"error": "no_longer_there"}),
            "unavailable": httpx.Response(409, json={"error": "failed", "message": "MediaForge isn't running."}),
            "busy": httpx.Response(429, json={"error": "failed"}),
        }
        for kind, response in cases.items():
            with self.subTest(kind):
                finder = FileSubtitles(
                    read=lambda: ThisPc(port=1, fingerprint="ab", secret="s"),
                    pin=pin,
                    transport=httpx.MockTransport(lambda _request, response=response: response),
                )
                with self.assertRaises(ServerProblem) as caught:
                    await finder.fetch(FILE_1, "nl")
                self.assertEqual(caught.exception.kind, kind)
                if kind == "unavailable":
                    self.assertEqual(caught.exception.message, "MediaForge isn't running.")
        with self.assertRaises(ServerProblem) as caught:
            await FileSubtitles(read=lambda: None, pin=pin).fetch(FILE_1, "nl")
        self.assertEqual(caught.exception.kind, "unsupported")

    def test_this_pc_file(self) -> None:
        from app.player_host.file_subtitles import ThisPc, read_this_pc

        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            self.assertIsNone(read_this_pc(lambda: root))  # no file
            (root / "AirGrabber").mkdir()
            place = root / "AirGrabber" / "this-pc.json"
            place.write_text(json.dumps({"v": 1, "port": 58760, "fp": "ab", "code": "x"}), encoding="utf-8")
            self.assertIsNone(read_this_pc(lambda: root))  # a server from before: no file secret
            place.write_text(
                json.dumps({"v": 1, "port": 58760, "fp": "ab", "code": "x", "file_secret": "s3"}), encoding="utf-8"
            )
            self.assertEqual(read_this_pc(lambda: root), ThisPc(port=58760, fingerprint="ab", secret="s3"))
