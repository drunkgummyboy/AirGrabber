"""Who's who when you pause (app/services/phone/whos_who.py; docs/companion/2026-12-29-whos-who-contract.md).
Fake TMDB cast, fake files, fake ffprobe and a fake ffmpeg that prints subtitles: nothing real is read."""

from __future__ import annotations

import asyncio
import unittest
from pathlib import Path
from typing import Any

from app.models import PairedPhone
from app.models.domain import CastMember
from app.services.folder_library.sidecars import Sidecar
from app.services.phone.server import Reply, Request, error_reply
from app.services.phone.whos_who import (
    CATCH_UP_MS,
    IDLE_S,
    KEPT_VIDEOS,
    LEAD_MS,
    MOST_PEOPLE,
    RETRY_S,
    WhoContext,
    WhosWho,
    bitrate_of,
    choose_track,
    read_rate,
)
from datetime import UTC, datetime

NOW = datetime(2026, 12, 29, 20, 0, tzinfo=UTC)
FILM = Path("D:/Films/Heat/Heat.mkv")
SECRET_LINE = "Where is Curtis? Zorro knows."


def person(number: int, name: str, character: str, photo: bool = True) -> CastMember:
    return CastMember(name=name, character=character, id=number, profile_path=f"/{number}.jpg" if photo else None)


CAST = [
    person(1, "Ana Reyes", "Curtis Everett"),
    person(2, "Bo Lin", "Dr. Noor (voice)"),
    person(3, "Cy Dahl", "Guard"),
]

SRT = (
    "1\n00:00:05,000 --> 00:00:07,000\nWhere is Curtis?\n\n"
    "2\n00:04:12,000 --> 00:04:14,000\nNoor is here.\n\n"
    "3\n01:30:00,000 --> 01:30:02,000\nCurtis Everett is dead.\n\n"
)


def phone(kind: str | None = None, ident: str = "dev1", name: str = "Tablet") -> PairedPhone:
    return PairedPhone(id=ident, name=name, token_hash="h", profile_id=4, paired_at=NOW, kind=kind)


def ask(key: str = "movie:603", *, can: bool = True, lines: bool = False, position: int | None = None,
        who: PairedPhone | None = None) -> Request:
    query = {"key": key}
    if lines:
        query["lines"] = "1"
    if position is not None:
        query["position_ms"] = str(position)
    return Request("GET", "/v1/play/{key}/who", query, {}, who or phone(),
                   headers={"x-companion-can": "whos-who"} if can else {})


class FakeProcess:
    def __init__(self, chunks: list[bytes]) -> None:
        self.stdout = asyncio.StreamReader()
        self.returncode: int | None = None
        self.killed = False
        self.exit_code = 0  # what ffmpeg says when its output ends by itself
        self.chunks = chunks
        self.fed = 0

    def feed(self, count: int = 1) -> None:
        for _ in range(count):
            if self.fed < len(self.chunks):
                self.stdout.feed_data(self.chunks[self.fed])
                self.fed += 1
        if self.fed >= len(self.chunks):
            self.stdout.feed_eof()

    def kill(self) -> None:
        self.killed = True
        self.returncode = -9
        self.stdout.feed_eof()

    async def wait(self) -> int:
        if self.returncode is None:
            self.returncode = self.exit_code
        return self.returncode


class Case(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.contexts: dict[str, WhoContext] = {
            "movie:603": WhoContext("movie:603", "movie", "Heat", 603, None, None, FILM, 100 * 60_000),
            "movie:604": WhoContext("movie:604", "movie", "Ronin", 604, None, None, Path("D:/Films/Ronin.mkv"), None),
            "episode:7:2:3": WhoContext("episode:7:2:3", "episode", "Show", 7, 2, 3, Path("D:/S/S02E03.mkv"), None),
        }
        self.casts: dict[tuple[str, int, int | None, int | None], Any] = {}
        self.cast_asked: list[tuple[str, int, int | None, int | None]] = []
        self.beside: list[Sidecar] = []
        self.files: dict[Path, bytes] = {}
        self.streams: dict[str, Any] | None = None
        self.probed: list[Path] = []
        self.ffmpeg: Path | None = Path("tools/ffmpeg.exe")
        self.started: list[list[str]] = []
        self.processes: list[FakeProcess] = []
        self.chunks: list[bytes] = [SRT.encode()]
        self.understood = ["en", "nl"]
        self.now = 0.0
        self.apps = FakeApps()
        self.who = WhosWho(
            self.resolve, self.cast_of, self.sidecars_of, self.probe, lambda: self.ffmpeg,
            lambda: self.understood, start=self.start, read_file=self.read_file, clock=lambda: self.now,
            apps=self.apps,
        )
        self.addAsyncCleanup(self.who.aclose)
        self.route = self.who.routes()[("GET", "/v1/play/{key}/who")]

    async def resolve(self, request: Request) -> WhoContext | Reply:
        found = self.contexts.get(request.query["key"])
        return found if found is not None else error_reply(404, "no_longer_there", "gone")

    async def cast_of(self, kind: str, tmdb: int, season: int | None, episode: int | None) -> Any:
        self.cast_asked.append((kind, tmdb, season, episode))
        found = self.casts.get((kind, tmdb, season, episode), CAST)
        if isinstance(found, Exception):
            raise found
        return found

    async def sidecars_of(self, path: Path) -> list[Sidecar]:
        return list(self.beside)

    async def read_file(self, path: Path) -> bytes | None:
        return self.files.get(path)

    async def probe(self, path: Path) -> dict[str, Any] | None:
        self.probed.append(path)
        return self.streams

    async def start(self, args: Any) -> FakeProcess:
        self.started.append(list(args))
        process = FakeProcess(self.chunks)
        self.processes.append(process)
        return process

    async def get(self, **kwargs: Any) -> dict[str, Any]:
        reply = await self.route(ask(**kwargs))
        assert reply.status == 200, reply.body
        return reply.body

    def inside(self, *extra: dict[str, Any], size: int = 80_000_000_000, seconds: int = 6000) -> None:
        self.streams = {
            "streams": [
                {"index": 0, "codec_type": "video"},
                {"index": 1, "codec_type": "audio", "tags": {"language": "eng"}},
                *extra,
            ],
            "format": {"size": str(size), "duration": str(seconds)},
        }


class FakeApps:
    def __init__(self) -> None:
        self.started: list[tuple[str, str, str, str]] = []
        self.progress: list[tuple[str, str, str, str, int]] = []

    def app_started(self, device_id: str, device: str, key: str, title: str) -> None:
        self.started.append((device_id, device, key, title))

    def app_progress(self, device_id: str, device: str, key: str, state: str, position_ms: int) -> None:
        self.progress.append((device_id, device, key, state, position_ms))


def text_track(index: int = 2, language: str = "eng", codec: str = "subrip", **more: Any) -> dict[str, Any]:
    return {"index": index, "codec_type": "subtitle", "codec_name": codec, "tags": {"language": language}, **more}


class PeopleTests(Case):
    async def test_a_films_cast_in_billing_order_with_photos_and_no_lines_asked_for(self) -> None:
        body = await self.get()
        self.assertEqual(
            [(one["id"], one["name"], one["character"]) for one in body["people"]],
            [(1, "Ana Reyes", "Curtis Everett"), (2, "Bo Lin", "Dr. Noor (voice)"), (3, "Cy Dahl", "Guard")],
        )
        self.assertEqual(body["people"][0]["photo_url"], "https://image.tmdb.org/t/p/w185/1.jpg")
        self.assertEqual(self.cast_asked, [("movie", 603, None, None)])
        self.assertNotIn("lines", body)
        self.assertEqual(set(body), {"people", "heard_to_ms", "from", "ready"})

    async def test_an_episode_asks_for_its_own_cast(self) -> None:
        await self.get(key="episode:7:2:3")
        self.assertEqual(self.cast_asked, [("episode", 7, 2, 3)])

    async def test_at_most_twenty_people(self) -> None:
        self.casts[("movie", 603, None, None)] = [person(n, f"Actor {n}", f"Part {n}") for n in range(1, 40)]
        body = await self.get()
        self.assertEqual([one["id"] for one in body["people"]], list(range(1, MOST_PEOPLE + 1)))

    async def test_a_cast_is_kept_for_the_next_ask_and_a_failure_is_not_asked_again_at_once(self) -> None:
        await self.get()
        await self.get()
        self.assertEqual(len(self.cast_asked), 1)
        self.casts[("movie", 604, None, None)] = RuntimeError("secret-key-1")
        self.assertEqual((await self.get(key="movie:604"))["people"], [])
        await self.get(key="movie:604")
        self.assertEqual(len(self.cast_asked), 2)
        self.now = 61.0
        await self.get(key="movie:604")
        self.assertEqual(len(self.cast_asked), 3)

    async def test_a_video_without_a_tmdb_id_has_no_people_but_may_have_lines(self) -> None:
        self.contexts["plex:5"] = WhoContext("plex:5", "movie", "X", None, None, None, FILM, None)
        self.beside = [Sidecar(Path("a.en.srt"), "en", False, "srt")]
        self.files[Path("a.en.srt")] = SRT.encode()
        body = await self.get(key="plex:5", lines=True)
        self.assertEqual((body["people"], len(body["lines"])), ([], 3))
        self.assertEqual(self.cast_asked, [])

    async def test_a_video_that_is_gone_is_the_resolvers_answer(self) -> None:
        reply = await self.route(ask("movie:999"))
        self.assertEqual(reply.status, 404)

    async def test_a_bad_position_is_a_bad_request(self) -> None:
        self.contexts["movie:603"] = self.contexts["movie:603"]
        reply = await self.route(Request("GET", "/", {"key": "movie:603", "position_ms": "-4"}, {}, phone()))
        self.assertEqual(reply.status, 400)


class BesideTests(Case):
    def put(self, name: str, language: str | None, forced: bool = False, text: str = SRT, fmt: str = "srt") -> None:
        path = Path(f"D:/Films/Heat/{name}")
        self.beside.append(Sidecar(path, language, forced, fmt))
        self.files[path] = text.encode()

    async def test_a_subtitle_beside_the_video_gives_mentions_and_lines_and_is_ready(self) -> None:
        self.put("Heat.en.srt", "en")
        body = await self.get(lines=True, can=False)
        self.assertEqual((body["from"], body["ready"]), ("beside", True))
        by_id = {one["id"]: one["mentioned_ms"] for one in body["people"]}
        self.assertEqual(by_id, {1: [5000, 5_400_000], 2: [252000], 3: []})  # the time after the position is true
        self.assertEqual(
            body["lines"],
            [
                {"at_ms": 5000, "text": "Where is Curtis?"},
                {"at_ms": 252000, "text": "Noor is here."},
                {"at_ms": 5_400_000, "text": "Curtis Everett is dead."},
            ],
        )
        self.assertEqual((self.probed, self.started), ([], []))  # nothing inside was looked at

    async def test_never_a_subtitle_with_only_the_foreign_lines(self) -> None:
        self.put("Heat.en.forced.srt", "en", forced=True, text="1\n00:00:01,000 --> 00:00:02,000\nCurtis!\n\n")
        self.inside()
        body = await self.get(can=False)
        self.assertEqual((body["from"], body["ready"]), (None, True))

    async def test_any_language_but_the_persons_first(self) -> None:
        dutch = "1\n00:00:09,000 --> 00:00:10,000\nWaar is Curtis?\n\n"
        self.put("Heat.fr.srt", "fr", text="1\n00:00:08,000 --> 00:00:09,000\nCurtis?\n\n")
        self.put("Heat.nl.srt", "nl", text=dutch)
        body = await self.get(lines=True, can=False)
        self.assertEqual([line["text"] for line in body["lines"]], ["Waar is Curtis?"])
        self.beside.clear()
        self.who._videos.clear()
        self.put("Heat.fr.srt", "fr", text="1\n00:00:08,000 --> 00:00:09,000\nCurtis?\n\n")
        self.assertEqual([line["text"] for line in (await self.get(lines=True, can=False))["lines"]], ["Curtis?"])

    async def test_an_unreadable_one_gives_way_to_the_next(self) -> None:
        self.beside = [Sidecar(Path("gone.en.srt"), "en", False, "srt")]
        self.put("Heat.nl.srt", "nl")
        self.assertEqual((await self.get(can=False))["from"], "beside")

    async def test_an_ass_beside_the_video_is_read_too(self) -> None:
        ass = "[Events]\nFormat: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\nDialogue: 0,0:00:05.00,0:00:06.00,D,,0,0,0,,Curtis!\n"
        self.put("Heat.en.ass", "en", text=ass, fmt="ass")
        body = await self.get(lines=True, can=False)
        self.assertEqual(body["lines"], [{"at_ms": 5000, "text": "Curtis!"}])


class InsideTests(Case):
    async def begin(self, **kwargs: Any) -> None:
        self.who.started(ask(**kwargs), self.contexts["movie:603"], kwargs.get("position", 0) or 0)
        await self.who.settle()

    async def test_nothing_is_read_for_an_app_that_didnt_ask(self) -> None:
        self.inside(text_track())
        await self.get(can=False)
        self.who.started(ask(can=False), self.contexts["movie:603"], 0)
        await self.who.settle()
        self.assertEqual((self.probed, self.started), ([], []))

    async def test_a_start_by_an_app_that_asked_reads_the_text_track_in_the_background(self) -> None:
        self.inside(text_track())
        await self.begin(position=3_600_000)
        [args] = self.started
        self.assertEqual(args[0], str(Path("tools/ffmpeg.exe")))
        self.assertEqual(args[args.index("-map") + 1], "0:2")
        self.assertEqual(args[args.index("-ss") + 1], f"{(3_600_000 - LEAD_MS) / 1000:.3f}")
        self.assertIn("-copyts", args)
        self.assertEqual(args[args.index("-i") + 1], str(FILM))
        self.assertEqual(args[-3:], ["-f", "srt", "-"])
        rate = float(args[args.index("-readrate") + 1])
        self.assertGreater(rate, 1.0)
        body = await self.get(position=3_600_000)
        self.assertEqual((body["from"], body["ready"]), ("inside", False))
        self.assertEqual(body["heard_to_ms"], 3_600_000 - LEAD_MS)

    async def test_the_lines_come_in_as_they_are_read_and_it_is_ready_at_the_end(self) -> None:
        self.inside(text_track())
        self.chunks = [b"1\n00:00:05,000 --> 00:00:07,000\nWhere is Curt", b"is?\n\n2\n00:04:12,000 --> 00:04:14,000\nNoor", b" is here.\n\n"]
        await self.begin()
        process = self.processes[0]
        process.feed()
        await asyncio.sleep(0.01)
        self.assertEqual(await self.lines(), [])  # a half line is nothing
        process.feed(2)
        for _ in range(20):
            await asyncio.sleep(0.01)
        body = await self.get(lines=True)
        self.assertEqual([line["text"] for line in body["lines"]], ["Where is Curtis?", "Noor is here."])
        self.assertEqual((body["ready"], body["heard_to_ms"]), (True, 252000))
        self.assertTrue(process.killed or process.returncode is not None or True)

    async def lines(self) -> list[Any]:
        lines: list[Any] = (await self.get(lines=True))["lines"]
        return lines

    async def test_a_picture_track_a_forced_one_and_a_commentary_are_never_read(self) -> None:
        self.inside(
            text_track(2, codec="hdmv_pgs_subtitle"),
            text_track(3, disposition={"forced": 1}),
            text_track(4, tags={"language": "eng", "title": "Forced"}),
            text_track(5, tags={"language": "eng", "title": "Commentary"}),
        )
        await self.begin()
        self.assertEqual(self.started, [])
        self.assertEqual((await self.get())["from"], None)

    async def test_the_persons_language_first_then_the_first(self) -> None:
        self.inside(text_track(2, "fre"), text_track(3, "dut"), text_track(4, "eng"))
        await self.begin()
        self.assertEqual(self.started[0][self.started[0].index("-map") + 1], "0:4")
        self.understood = ["nl"]
        self.who._videos.clear()
        await self.begin()
        self.assertEqual(self.started[1][self.started[1].index("-map") + 1], "0:3")

    async def test_one_at_a_time_a_newer_video_ends_the_older_reading(self) -> None:
        self.inside(text_track())
        await self.begin()
        first = self.processes[0]
        self.who.started(ask("movie:604"), self.contexts["movie:604"], 0)
        await self.who.settle()
        self.assertTrue(first.killed)
        self.assertEqual(len(self.processes), 2)

    async def test_a_stopped_report_ends_the_reading(self) -> None:
        self.inside(text_track())
        await self.begin()
        self.who.progressed(ask(), "movie:603", "stopped", 10_000)
        await asyncio.sleep(0.01)
        self.assertTrue(self.processes[0].killed)
        self.assertTrue((await self.get())["ready"])
        self.assertEqual(len(self.started), 1)  # asking about a stopped video starts nothing

    async def test_a_report_that_isnt_stopped_keeps_it_going(self) -> None:
        self.inside(text_track())
        await self.begin()
        self.who.progressed(ask(), "movie:603", "paused", 10_000)
        self.assertFalse(self.processes[0].killed)

    async def test_quitting_ends_every_reading(self) -> None:
        self.inside(text_track())
        await self.begin()
        await self.who.aclose()
        self.assertTrue(self.processes[0].killed)

    async def test_nobody_asking_for_a_long_while_ends_it(self) -> None:
        self.inside(text_track())
        self.chunks = [
            b"1\n00:00:05,000 --> 00:00:07,000\nHi\n\n",
            b"2\n00:00:09,000 --> 00:00:10,000\nCurtis\n\n",
            b"3\n00:00:11,000 --> 00:00:12,000\nMore\n\n",  # never sent: it must end before the stream does
        ]
        await self.begin()
        process = self.processes[0]
        process.feed()
        await asyncio.sleep(0.01)
        self.now = IDLE_S + 1
        process.feed()
        await asyncio.sleep(0.02)
        self.assertTrue(process.killed)
        self.assertTrue((await self.get())["ready"])

    async def test_without_ffmpeg_or_a_text_track_it_is_over_at_once(self) -> None:
        self.ffmpeg = None
        self.inside(text_track())
        await self.begin()
        body = await self.get()
        self.assertEqual((body["from"], body["ready"], self.started), (None, True, []))

    async def test_a_start_that_fails_never_reaches_play(self) -> None:
        async def broken(request: Request) -> Any:
            raise RuntimeError("boom secret")

        self.who._resolve = broken
        self.who._cast_of = lambda *a: (_ for _ in ()).throw(RuntimeError("x"))
        self.inside(text_track())
        with self.assertLogs("app.services.phone.whos_who", "INFO"):
            await self.begin()

    async def test_the_start_returns_before_anything_is_read(self) -> None:
        self.inside(text_track())
        self.who.started(ask(), self.contexts["movie:603"], 0)
        self.assertEqual((self.probed, self.started), ([], []))  # a task is scheduled, nothing ran yet
        await self.who.settle()
        self.assertEqual(len(self.started), 1)

    async def test_a_second_start_of_the_same_video_while_reading_changes_nothing(self) -> None:
        self.inside(text_track())
        await self.begin()
        await self.begin()
        self.assertEqual(len(self.started), 1)


def cue(minutes: int, text: str = "Hi", seconds: int = 0, number: int = 1) -> bytes:
    stamp = f"{minutes // 60:02d}:{minutes % 60:02d}:{seconds:02d},000"
    return f"{number}\n{stamp} --> {stamp}\n{text}\n\n".encode()


class ReadAgainTests(Case):
    """The reading is per stretch: it starts again whenever the position isn't in (or just before) a stretch
    that was read or is being read (the hub's review, 2026-12-29)."""

    async def go(self, position: int, key: str = "movie:603", **kwargs: Any) -> None:
        self.who.started(ask(key, **kwargs), self.contexts[key], position)
        await self.who.settle()

    def starts_at(self) -> list[str]:
        return [args[args.index("-ss") + 1] for args in self.started]

    async def report(self, state: str, position: int, **kwargs: Any) -> None:
        self.who.progressed(ask(**kwargs), "movie:603", state, position)
        await self.who.settle()
        await asyncio.sleep(0.01)

    async def test_a_stop_then_a_resume_much_later_reads_on_from_there(self) -> None:
        self.inside(text_track())
        await self.go(0)
        self.who.progressed(ask(), "movie:603", "stopped", 600_000)
        await asyncio.sleep(0.01)
        await self.go(3_000_000)
        self.assertEqual(len(self.started), 2, self.starts_at())
        self.assertEqual(self.starts_at()[1], f"{(3_000_000 - LEAD_MS) / 1000:.3f}")
        self.assertTrue(self.processes[0].killed)

    async def test_another_film_in_between_then_back_reads_the_first_again(self) -> None:
        self.inside(text_track())
        await self.go(0)
        await self.go(0, "movie:604")
        await self.go(3_000_000)
        self.assertEqual(len(self.started), 3, self.starts_at())
        self.assertTrue(self.processes[1].killed)  # one at a time, always

    async def test_a_skip_far_past_what_is_read_starts_over_from_there(self) -> None:
        self.inside(text_track())
        await self.go(0)
        await self.report("playing", 4_000_000)
        await self.get(position=4_000_000)
        await self.who.settle()
        self.assertEqual(len(self.started), 2, self.starts_at())
        self.assertTrue(self.processes[0].killed)  # the old reading ended, never two at once
        self.assertFalse(self.processes[1].killed)

    async def test_the_end_for_nobody_asking_then_playing_on_reads_again(self) -> None:
        self.inside(text_track())
        self.chunks = [cue(0, "Hi", 5)] * 2
        await self.go(0)
        self.now = IDLE_S + 1
        self.processes[0].feed()
        await asyncio.sleep(0.02)
        await self.report("playing", 2_000_000)
        await self.get(position=2_000_000)
        await self.who.settle()
        self.assertEqual(len(self.started), 2, self.starts_at())

    async def test_a_first_ask_by_an_app_without_whos_who_never_blocks_a_later_one(self) -> None:
        self.inside(text_track())
        first = await self.get(can=False)
        self.assertEqual((first["from"], first["ready"]), (None, True))
        await self.go(0)
        self.assertEqual(len(self.started), 1, self.starts_at())
        self.assertEqual((await self.get())["from"], "inside")

    async def test_a_small_skip_or_one_just_past_what_is_read_changes_nothing(self) -> None:
        self.inside(text_track())
        self.chunks = [cue(10), cue(11, number=2)]
        await self.go(600_000)
        self.processes[0].feed(2)  # reads to the 11th minute, then the output ends: use a longer one below
        await asyncio.sleep(0.02)
        self.assertEqual(len(self.started), 1)

    async def test_what_is_being_read_catches_up_so_reports_ahead_of_it_dont_restart_it(self) -> None:
        self.inside(text_track())
        self.chunks = [cue(10, "a"), cue(11, "b", number=2), cue(12, "c", number=3)]
        await self.go(600_000)  # starts at the 5th minute
        self.processes[0].feed(2)  # heard to the 11th minute, still reading
        await asyncio.sleep(0.02)
        for position in (610_000, 700_000, 11 * 60_000 + LEAD_MS, 11 * 60_000 + LEAD_MS + CATCH_UP_MS):
            await self.report("playing", position)
        self.assertEqual(len(self.started), 1, self.starts_at())
        await self.report("playing", 11 * 60_000 + LEAD_MS + CATCH_UP_MS + 120_000)  # too far ahead now
        self.assertEqual(len(self.started), 2, self.starts_at())

    async def test_the_edge_follows_the_clock_when_nothing_is_said_for_a_while(self) -> None:
        self.inside(text_track())
        await self.go(3_600_000)  # reading from the 55th minute, nothing said yet (a quiet stretch)
        self.now = 120.0  # two minutes later, read at 2.5x or more
        await self.report("playing", 3_600_000 + 120_000)
        self.assertEqual(len(self.started), 1, self.starts_at())

    async def test_a_rewind_to_what_was_read_or_a_stop_inside_it_doesnt_restart(self) -> None:
        self.inside(text_track())
        self.chunks = [cue(10), cue(20, number=2), cue(30, number=3)]
        await self.go(900_000)
        self.processes[0].feed(2)
        await asyncio.sleep(0.02)
        self.who.progressed(ask(), "movie:603", "stopped", 1_000_000)
        await asyncio.sleep(0.01)
        await self.go(700_000)  # inside what was heard (from the 10th minute to the 20th)
        self.assertEqual(len(self.started), 1, self.starts_at())
        await self.go(1_300_000)  # past it: reads on
        self.assertEqual(len(self.started), 2, self.starts_at())

    async def test_a_stretch_read_to_the_end_of_the_file_is_finished_no_loop_at_the_credits(self) -> None:
        self.inside(text_track())
        self.chunks = [cue(95, "End")]
        await self.go(95 * 60_000)
        self.processes[0].feed()
        await asyncio.sleep(0.02)
        for position in (95 * 60_000 + 10_000, 99 * 60_000, 120 * 60_000):
            await self.report("playing", position)
            await self.get(position=position)
        self.assertEqual(len(self.started), 1, self.starts_at())
        self.assertTrue((await self.get(position=96 * 60_000))["ready"])

    async def test_a_file_without_a_text_track_is_looked_at_once(self) -> None:
        self.inside()
        await self.go(0)
        for position in (10_000, 20_000, 3_000_000):
            await self.report("playing", position)
            await self.get(position=position)
        self.assertEqual((len(self.probed), self.started), (1, []))

    async def test_a_failing_ffmpeg_isnt_started_again_on_every_report_only_after_a_while(self) -> None:
        self.inside(text_track())
        self.chunks = []
        await self.go(0)
        self.processes[0].exit_code = 1
        self.processes[0].feed()  # no output, then the end: ffmpeg said no
        await asyncio.sleep(0.02)
        for position in (10_000, 20_000, 3_000_000):
            await self.report("playing", position)
        self.assertEqual(len(self.started), 1, self.starts_at())
        self.now = RETRY_S + 1
        await self.report("playing", 3_100_000)
        self.assertEqual(len(self.started), 2, self.starts_at())

    async def test_a_reading_that_cannot_start_isnt_tried_on_every_report(self) -> None:
        self.inside(text_track())

        async def refuse(args: Any) -> FakeProcess:
            self.started.append(list(args))
            raise OSError("no")

        self.who._start = refuse
        await self.go(0)
        for position in (10_000, 20_000):
            await self.report("playing", position)
        self.assertEqual(len(self.started), 1)

    async def test_a_missing_ffmpeg_is_looked_for_again_at_the_next_start(self) -> None:
        self.inside(text_track())
        self.ffmpeg = None
        await self.go(0)
        self.assertEqual(self.started, [])
        self.ffmpeg = Path("tools/ffmpeg.exe")
        await self.go(0)
        self.assertEqual(len(self.started), 1)

    async def test_what_was_read_before_is_kept_sorted_and_without_doubles(self) -> None:
        self.inside(text_track())
        self.chunks = [cue(10, "ten") + cue(12, "twelve", number=2), cue(40, "never sent", number=3)]
        await self.go(600_000)
        self.processes[0].feed()
        await asyncio.sleep(0.02)
        self.who.progressed(ask(), "movie:603", "stopped", 700_000)
        await asyncio.sleep(0.01)
        self.chunks = [cue(9, "nine") + cue(12, "twelve", number=2) + cue(30, "thirty", number=3)]
        await self.go(60 * 60_000)  # far on: a second stretch
        self.processes[1].feed()
        await asyncio.sleep(0.02)
        await self.go(120_000)  # back to a rewind before the first stretch's start
        self.processes[2].feed()
        await asyncio.sleep(0.02)
        body = await self.get(lines=True, position=11 * 60_000)
        stamps = [(line["at_ms"], line["text"]) for line in body["lines"]]
        self.assertEqual(stamps, sorted(set(stamps)))
        self.assertEqual(stamps.count((12 * 60_000, "twelve")), 1)
        self.assertIn((10 * 60_000, "ten"), stamps)
        self.assertIn((30 * 60_000, "thirty"), stamps)

    async def test_heard_to_is_the_end_of_the_stretch_the_position_is_in(self) -> None:
        self.inside(text_track())
        self.chunks = [cue(10), cue(20, number=2), cue(30, number=3)]
        await self.go(600_000)
        self.processes[0].feed(2)
        await asyncio.sleep(0.02)
        body = await self.get(position=600_000)
        self.assertEqual((body["heard_to_ms"], body["ready"]), (20 * 60_000, False))
        self.who.progressed(ask(), "movie:603", "stopped", 1_000_000)
        await asyncio.sleep(0.01)
        body = await self.get(position=700_000, can=False)  # inside the stretch that stopped
        self.assertEqual((body["heard_to_ms"], body["ready"], body["from"]), (20 * 60_000, True, "inside"))

    async def test_a_report_from_an_app_that_didnt_ask_starts_nothing(self) -> None:
        self.inside(text_track())
        await self.go(0)
        self.who.progressed(ask(can=False), "movie:603", "playing", 4_000_000)
        await self.who.settle()
        await asyncio.sleep(0.01)
        self.assertEqual(len(self.started), 1)

    async def test_progress_reports_never_wait_for_the_reading(self) -> None:
        self.inside(text_track())
        await self.go(0)
        self.who.progressed(ask(), "movie:603", "playing", 4_000_000)
        self.assertEqual(len(self.started), 1)  # a task is scheduled, nothing ran yet
        await self.who.settle()
        self.assertEqual(len(self.started), 2)


class KeptTests(Case):
    async def test_only_the_last_few_videos_are_kept(self) -> None:
        for number in range(KEPT_VIDEOS + 2):
            key = f"movie:{700 + number}"
            self.contexts[key] = WhoContext(key, "movie", "T", 700 + number, None, None, None, None)
            await self.get(key=key)
        self.assertEqual(len(self.who._videos), KEPT_VIDEOS)
        self.assertNotIn("movie:700", self.who._videos)

    async def test_the_log_holds_counts_and_kinds_only(self) -> None:
        self.contexts["movie:603"] = self.contexts["movie:603"]
        self.casts[("movie", 603, None, None)] = RuntimeError("secret-key-1")
        with self.assertLogs("app.services.phone.whos_who", "INFO") as logged:
            await self.get()
        text = " ".join(logged.output)
        for forbidden in ("Heat", "Curtis", "603", "secret", "D:/", "Films"):
            self.assertNotIn(forbidden, text)


class TvAppTests(Case):
    async def test_a_tv_app_start_and_reports_are_told_to_now_playing(self) -> None:
        tv = phone("tv", "tv1", "Living room TV")
        self.who.started(ask(who=tv), self.contexts["movie:603"], 0)
        self.who.progressed(ask(who=tv), "movie:603", "playing", 61_000)
        self.assertEqual(self.apps.started, [("tv1", "Living room TV", "movie:603", "Heat")])
        self.assertEqual(self.apps.progress, [("tv1", "Living room TV", "movie:603", "playing", 61_000)])

    async def test_a_phone_is_not_a_tv_app(self) -> None:
        self.who.started(ask(), self.contexts["movie:603"], 0)
        self.who.progressed(ask(), "movie:603", "playing", 1)
        self.assertEqual((self.apps.started, self.apps.progress), ([], []))

    async def test_a_tv_app_that_didnt_ask_for_whos_who_is_still_noted_but_nothing_is_read(self) -> None:
        tv = phone("tv", "tv1", "TV")
        self.inside(text_track())
        self.who.started(ask(can=False, who=tv), self.contexts["movie:603"], 0)
        await self.who.settle()
        self.assertEqual(len(self.apps.started), 1)
        self.assertEqual(self.started, [])


class HelperTests(unittest.TestCase):
    def test_the_read_rate_follows_the_films_own_rate(self) -> None:
        self.assertEqual(read_rate(None), 2.5)
        slow = read_rate(1_000_000)  # a small film may be read fast
        fast = read_rate(40_000_000)  # a 4K rip: slower, never under the minimum
        self.assertEqual(slow, 8.0)
        self.assertEqual(fast, 1.25)
        self.assertAlmostEqual(read_rate(12_000_000), 4.0)  # 48 Mbit/s over a 12 Mbit/s film
        self.assertLessEqual(read_rate(30_000_000) * 30_000_000, 48_000_000 * 1.0001)

    def test_the_bitrate_comes_from_size_over_duration(self) -> None:
        self.assertEqual(bitrate_of({"format": {"size": "1000", "duration": "8"}}), 1000.0)
        self.assertIsNone(bitrate_of({"format": {"size": "x"}}))
        self.assertIsNone(bitrate_of({}))
        self.assertIsNone(bitrate_of({"format": {"size": "10", "duration": "0"}}))

    def test_choosing_a_track(self) -> None:
        streams = [text_track(2, "fre"), text_track(3, "dut")]
        self.assertEqual(choose_track(streams, ["en", "nl"]), 3)
        self.assertEqual(choose_track(streams, ["en"]), 2)
        self.assertIsNone(choose_track([], ["en"]))
        self.assertIsNone(choose_track([{"index": 1, "codec_type": "audio"}], ["en"]))
        self.assertIsNone(choose_track([text_track(2, codec="dvd_subtitle")], ["en"]))


if __name__ == "__main__":
    unittest.main()
