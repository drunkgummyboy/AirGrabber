"""Phone-sized copies (app/services/phone/copies.py): the recipe, and the jobs with a fake Plex and
fake programs (nothing real is fetched or converted)."""

from __future__ import annotations

import asyncio
import json
import logging
import tempfile
import unittest
from unittest import mock
from unittest.mock import patch
from collections.abc import Awaitable, Callable, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from app import power
from app.i18n import t
from app.models import Movie, PairedPhone
from app.models.plex import PlexFilmFile
from app.services.phone.copies import (
    CONVERT_FAILED_TEXT,
    DOLBY_VISION_TEXT,
    DRI_DEVICE,
    ENCODERS,
    LINUX_ENCODERS,
    NOT_POSSIBLE_TEXT,
    POSTER_AGAIN_S,
    WINDOWS_ENCODERS,
    FETCH_SHARE,
    NO_ROOM_TEXT,
    NOT_THERE_TEXT_FOLDERS,
    SMALL_ALREADY_TEXT,
    STALE_DAYS,
    PhoneCopies,
    SourceInfo,
    _Job,
    _logged,
    device_args,
    ffmpeg_args,
    fit,
    progress_seconds,
    read_probe,
)
from app.services import media_tools
from app.services.media_tools import TOOLS_COMING_TEXT
from app.services.phone import copies as phone_copies
from app.services.phone.server import FileReply, Reply, Request
from app.services.plex import PlexUnreachable

FFMPEG = Path("tools") / media_tools.FFMPEG  # "ffmpeg.exe" on Windows, "ffmpeg" in the image
FILM_BYTES = b"x" * 5000


def probe_json(**video: Any) -> dict[str, Any]:
    stream = {
        "codec_type": "video", "codec_name": "hevc", "width": 3840, "height": 2160,
        "pix_fmt": "yuv420p10le", "color_primaries": "bt2020", "color_transfer": "smpte2084",
        "color_space": "bt2020nc", **video,
    }  # fmt: skip
    return {
        "streams": [
            stream,
            {"codec_type": "audio", "codec_name": "truehd", "channels": 8},
            {"codec_type": "audio", "codec_name": "ac3", "channels": 6},
            {"codec_type": "subtitle", "codec_name": "hdmv_pgs_subtitle"},
            {"codec_type": "subtitle", "codec_name": "mov_text"},
        ],
        "format": {"duration": "7200.5"},
    }


class RecipeTests(unittest.TestCase):
    def test_fit(self) -> None:
        self.assertEqual(fit(3840, 2160), (1920, 1080))
        self.assertEqual(fit(3840, 1600), (1920, 800))  # a wide film keeps its shape
        self.assertEqual(fit(4096, 2160), (1920, 1012))
        self.assertEqual(fit(2880, 2160), (1440, 1080))
        self.assertEqual(fit(1280, 720), (1280, 720))  # smaller stays

    def test_read_probe(self) -> None:
        info = read_probe(probe_json())
        assert info is not None
        self.assertEqual((info.width, info.height, info.ten_bit), (3840, 2160, True))
        self.assertEqual((info.primaries, info.transfer, info.matrix), ("bt2020", "smpte2084", "bt2020nc"))
        self.assertEqual(info.duration_s, 7200.5)
        self.assertEqual(info.sounds, (("truehd", 8), ("ac3", 6)))
        self.assertEqual(info.subtitles, ("hdmv_pgs_subtitle", "mov_text"))
        self.assertFalse(info.dolby_vision_only)
        self.assertIsNone(read_probe({"streams": [{"codec_type": "audio"}]}))

    def test_dolby_vision(self) -> None:
        only = [{"side_data_type": "DOVI configuration record", "dv_profile": 5,
                 "dv_bl_signal_compatibility_id": 0}]  # fmt: skip
        under = [{"side_data_type": "DOVI configuration record", "dv_profile": 8,
                  "dv_bl_signal_compatibility_id": 1}]  # fmt: skip
        dv5 = read_probe(probe_json(side_data_list=only))
        dv8 = read_probe(probe_json(side_data_list=under))
        assert dv5 is not None and dv8 is not None
        self.assertTrue(dv5.dolby_vision_only)
        self.assertFalse(dv8.dolby_vision_only)  # HDR10 under it: that's what the copy gets

    def test_the_card_does_the_picture(self) -> None:
        info = read_probe(probe_json())
        assert info is not None
        args = ffmpeg_args(FFMPEG, Path("in.mkv"), Path("out.mkv.part"), info)
        self.assertEqual(args[0], str(FFMPEG))
        joined = " ".join(args)
        self.assertIn("-hwaccel cuda -hwaccel_output_format cuda", joined)
        self.assertIn("scale_cuda=w=1920:h=1080", joined)
        self.assertIn("-c:v hevc_nvenc", joined)
        self.assertIn("-b:v 6M -maxrate 10M", joined)
        self.assertIn("-profile:v main10", joined)
        self.assertIn("-color_primaries bt2020 -color_trc smpte2084 -colorspace bt2020nc", joined)
        self.assertIn("-c:a copy -c:a:0 eac3 -b:a:0 640k -ac:a:0 6", joined)  # TrueHD 7.1
        self.assertNotIn("-c:a:1", joined)  # AC-3 copied
        self.assertIn("-c:s copy -c:s:1 srt", joined)  # PGS copied, MP4 text as SRT
        self.assertEqual(args[-3:], ["-f", "matroska", "out.mkv.part"])
        self.assertIn("-progress pipe:1", joined)

    def test_the_processor_decodes_when_the_card_wont(self) -> None:
        info = SourceInfo(width=3840, height=2160, ten_bit=False, duration_s=60)
        joined = " ".join(ffmpeg_args(FFMPEG, Path("in"), Path("out"), info, card_decodes=False))
        self.assertNotIn("-hwaccel", joined)
        self.assertIn("scale=w=1920:h=1080:flags=lanczos,format=yuv420p", joined)
        self.assertIn("-profile:v main ", joined)
        self.assertNotIn("-color_primaries", joined)  # none known: none written

    def test_the_command_per_encoder(self) -> None:
        info = read_probe(probe_json())
        assert info is not None
        cases = {
            "qsv": ("-c:v hevc_qsv -preset slow -b:v 6M -maxrate 10M -bufsize 20M -profile:v main10", "p010le"),
            "amf": ("-c:v hevc_amf -usage transcoding -quality quality -rc vbr_peak -b:v 6M -maxrate 10M -bufsize 20M -profile:v main10", "p010le"),
            "x265": ("-c:v libx265 -preset fast -b:v 6M -maxrate 10M -bufsize 20M -profile:v main10 -x265-params log-level=error", "yuv420p10le"),
        }  # fmt: skip
        for encoder, (settings, pixels) in cases.items():
            with self.subTest(encoder=encoder):
                args = ffmpeg_args(FFMPEG, Path("in"), Path("out"), info, encoder=encoder)  # type: ignore[arg-type]
                joined = " ".join(args)
                self.assertNotIn("-hwaccel", joined)  # the processor decodes and scales
                self.assertIn(f"scale=w=1920:h=1080:flags=lanczos,format={pixels}", joined)
                self.assertIn(settings, joined)
                self.assertIn("-color_primaries bt2020 -color_trc smpte2084 -colorspace bt2020nc", joined)
                self.assertIn("-c:a copy -c:a:0 eac3 -b:a:0 640k -ac:a:0 6", joined)  # sound as before
                self.assertIn("-c:s copy -c:s:1 srt", joined)
                self.assertEqual(args[-3:], ["-f", "matroska", "out"])
        eight = SourceInfo(width=3840, height=2160, ten_bit=False, duration_s=60)
        for encoder, pixels in (("qsv", "nv12"), ("amf", "nv12"), ("x265", "yuv420p")):
            joined = " ".join(ffmpeg_args(FFMPEG, Path("in"), Path("out"), eight, encoder=encoder))  # type: ignore[arg-type]
            self.assertIn(f"format={pixels} ", joined)
            self.assertIn("-profile:v main ", joined)

    def test_a_ten_bit_film_on_an_eight_bit_encoder(self) -> None:
        info = read_probe(probe_json())
        assert info is not None
        joined = " ".join(ffmpeg_args(FFMPEG, Path("in"), Path("out"), info, ten_bit=False))
        self.assertNotIn("-hwaccel", joined)  # the card's scaler would keep 10 bits
        self.assertIn("format=yuv420p ", joined)
        self.assertIn("-profile:v main ", joined)
        self.assertIn("-color_trc smpte2084", joined)  # its colour tags kept

    def test_progress(self) -> None:
        self.assertEqual(progress_seconds("out_time_us=1500000\n"), 1.5)
        self.assertEqual(progress_seconds("out_time_ms=3000000"), 3.0)  # microseconds too
        self.assertIsNone(progress_seconds("out_time_us=N/A"))
        self.assertIsNone(progress_seconds("frame=12"))


def codec_of(args: Sequence[str]) -> tuple[str, bool]:
    """(the picture's encoder, 10-bit) of an ffmpeg command."""
    return args[list(args).index("-c:v") + 1], "main10" in args


class FakePlex:
    def __init__(self) -> None:
        self.film: PlexFilmFile | None = PlexFilmFile(
            part_key="/library/parts/9/1/file.mkv", size=len(FILM_BYTES), height=2160,
            duration_s=7200,
        )  # fmt: skip
        self.broken = False
        self.asked: list[str] = []

    async def film_file(self, key: str) -> PlexFilmFile | None:
        self.asked.append(key)
        return self.film

    async def fetch_film(self, film: PlexFilmFile, write: Callable[[bytes], Awaitable[None]]) -> None:
        if self.broken:
            raise PlexUnreachable("broke off")
        for start in range(0, len(FILM_BYTES), 1000):
            await write(FILM_BYTES[start : start + 1000])


class CopiesCase(unittest.IsolatedAsyncioTestCase):
    """The copies with a fake Plex and fake programs."""

    async def asyncSetUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.tools = self.root / "tools"
        self.tools.mkdir()
        for name in (media_tools.FFMPEG, media_tools.FFPROBE):
            (self.tools / name).write_bytes(b"")
        self.folder = self.root / "phone-copies"
        self.plex = FakePlex()
        self.probe = probe_json()
        self.card_encodes = True
        self.card_decodes = True
        # (codec, 10-bit) the fake ffmpeg encodes; None: every one (as `card_encodes` says)
        self.working: set[tuple[str, bool]] | None = None
        self.tried: list[tuple[str, bool]] = []
        self.conversions: list[list[str]] = []
        self.now = 1_000_000.0
        self.free = 10**12

    def copies(self, **extra: Any) -> PhoneCopies:
        copies = PhoneCopies(
            self.plex,  # type: ignore[arg-type]
            self.folder,
            self.tools,
            **extra,
            run=self.fake_run,
            convert=self.fake_convert,
            clock=lambda: self.now,
            free_space=lambda _path: self.free,
        )
        self.addAsyncCleanup(copies.aclose)
        return copies

    async def fake_run(self, args: Sequence[str], _timeout: float) -> tuple[int, bytes]:
        if Path(args[0]).name == media_tools.FFPROBE:
            return 0, json.dumps(self.probe).encode()
        tried = codec_of(args)
        self.tried.append(tried)
        if self.working is not None:
            return (0 if tried in self.working else 1), b""
        return (0 if self.card_encodes else 1), b""  # the card's try

    async def fake_convert(
        self, args: Sequence[str], duration: float, progress: Callable[[float], None]
    ) -> int:
        self.conversions.append(list(args))
        if "-hwaccel" in args and not self.card_decodes:
            return 1
        if self.working is not None and codec_of(args) not in self.working:
            return 1  # the probe's tiny picture went, the film doesn't
        progress(0.5)
        Path(args[-1]).write_bytes(b"small copy")
        progress(1.0)
        return 0

    async def ask(self, copies: PhoneCopies, method: str, path: str, **body: Any) -> Any:
        routes = copies.routes()
        key = path.split("/")[3] if path.count("/") >= 3 else ""
        pattern = path.replace(key, "{key}") if key else path
        headers = body.pop("headers", {})
        request = Request(method, path, {"key": key} if key else {}, body, None, headers)
        return await routes[method, pattern](request)

    async def made(self, copies: PhoneCopies, key: str = "501") -> dict[str, Any]:
        for _ in range(200):
            reply = await self.ask(copies, "GET", f"/v1/phone-copies/{key}")
            if reply.body.get("state") in ("ready", "failed"):
                return dict(reply.body)
            await asyncio.sleep(0.01)
        self.fail("the copy never finished")


class JobTests(CopiesCase):
    async def test_a_copy_from_asking_to_dropping(self) -> None:
        copies = self.copies()
        await copies.start()
        self.assertTrue(copies.available)
        first = await self.ask(copies, "POST", "/v1/phone-copies", key="501", kind="movie", title="Dune")
        self.assertEqual((first.status, first.body["key"]), (200, "501"))
        again = await self.ask(copies, "POST", "/v1/phone-copies", key="501", kind="movie", title="Dune")
        self.assertEqual(again.status, 200)  # the same job, not a second one
        body = await self.made(copies)
        self.assertEqual(body, {"key": "501", "state": "ready", "progress": 100, "size": 10})
        self.assertEqual(len(self.conversions), 1)
        self.assertFalse((self.folder / "501.source").exists())  # the 4K file went
        whole = await self.ask(copies, "GET", "/v1/phone-copies/501/file")
        self.assertIsInstance(whole, FileReply)
        self.assertEqual((whole.size, whole.start, whole.partial), (10, 0, False))
        part = await self.ask(copies, "GET", "/v1/phone-copies/501/file", headers={"range": "bytes=4-"})
        self.assertEqual((part.start, part.length, part.partial), (4, 6, True))
        past = await self.ask(copies, "GET", "/v1/phone-copies/501/file", headers={"range": "bytes=10-"})
        self.assertEqual(past.status, 416)
        dropped = await self.ask(copies, "DELETE", "/v1/phone-copies/501")
        self.assertEqual(dropped.status, 204)
        self.assertEqual(list(self.folder.iterdir()), [])
        gone = await self.ask(copies, "GET", "/v1/phone-copies/501")
        self.assertEqual(gone.status, 404)
        self.assertEqual((await self.ask(copies, "DELETE", "/v1/phone-copies/77")).status, 204)

    async def test_the_pc_starts_and_drops_one(self) -> None:
        copies = self.copies()
        self.assertFalse(copies.make("601"))  # not started: the card not tried yet
        await copies.start()
        self.assertFalse(copies.make("../x"))
        self.assertTrue(copies.make("601"))
        self.assertTrue(copies.make("601"))  # the same job
        body = await self.made(copies, "601")
        self.assertEqual(body["state"], "ready")
        self.assertEqual(copies.state_of("601"), ("ready", 100, None))
        asked = await self.ask(copies, "POST", "/v1/phone-copies", key="601", kind="movie")
        self.assertEqual(asked.body["state"], "ready")  # the phone finds it made
        self.assertEqual(len(self.conversions), 1)
        await copies.drop("601")
        self.assertIsNone(copies.state_of("601"))
        self.assertEqual(list(self.folder.iterdir()), [])

    async def test_on_battery_a_new_copy_waits_for_the_charger(self) -> None:
        battery = [True]
        with (
            patch.object(power, "on_battery", lambda: battery[0]),
            patch.object(power, "MAINS_LOOK_S", 0.01),
        ):
            copies = self.copies()
            await copies.start()
            await self.ask(copies, "POST", "/v1/phone-copies", key="501", kind="movie")
            await asyncio.sleep(0.1)
            waiting = await self.ask(copies, "GET", "/v1/phone-copies/501")
            self.assertEqual(
                waiting.body,
                {
                    "key": "501",
                    "state": "waiting",
                    "progress": 0,
                    "waits_for_charger": True,
                    "message": "Waits for the charger.",
                },
            )
            self.assertTrue(copies.waits_for_charger("501"))
            self.assertEqual(self.conversions, [])

            battery[0] = False
            body = await self.made(copies)

        self.assertEqual(body["state"], "ready")
        self.assertNotIn("waits_for_charger", body)
        self.assertFalse(copies.waits_for_charger("501"))

    async def test_a_copy_dropped_while_it_waits_for_the_charger_is_never_made(self) -> None:
        battery = [True]
        with (
            patch.object(power, "on_battery", lambda: battery[0]),
            patch.object(power, "MAINS_LOOK_S", 0.01),
        ):
            copies = self.copies()
            await copies.start()
            copies.make("501")
            await asyncio.sleep(0.05)
            await copies.drop("501")
            copies.make("601")
            battery[0] = False
            await self.made(copies, "601")

        self.assertEqual(len(self.conversions), 1)

    async def test_progress_fetching_then_converting(self) -> None:
        copies = self.copies()
        await copies.start()
        seen: list[int] = []
        real = self.fake_convert

        async def watched(args: Sequence[str], duration: float, progress: Callable[[float], None]) -> int:
            def told(share: float) -> None:
                progress(share)
                seen.append(copies._jobs["501"].progress)

            self.assertEqual(copies._jobs["501"].state, "converting")
            self.assertEqual(copies._jobs["501"].progress, FETCH_SHARE)
            return await real(args, duration, told)

        copies._convert = watched
        await self.ask(copies, "POST", "/v1/phone-copies", key="501", kind="movie")
        await self.made(copies)
        self.assertEqual(seen, [FETCH_SHARE + (100 - FETCH_SHARE) // 2 + 1, 100])

    async def test_without_a_card_nothing_is_offered(self) -> None:
        self.card_encodes = False
        copies = self.copies()
        await copies.start()
        self.assertFalse(copies.available)
        reply = await self.ask(copies, "POST", "/v1/phone-copies", key="501", kind="movie")
        self.assertEqual((reply.status, reply.body["error"]), (409, "failed"))

    async def test_without_ffmpeg_nothing_is_offered(self) -> None:
        (self.tools / media_tools.FFPROBE).unlink()
        copies = self.copies()
        await copies.start()
        self.assertFalse(copies.available)

    async def test_the_encoders_are_tried_in_order(self) -> None:
        self.enterContext(mock.patch("app.services.phone.copies.ENCODERS", WINDOWS_ENCODERS))
        self.assertEqual(WINDOWS_ENCODERS, ("nvenc", "qsv", "amf", "x265"))
        nv, qsv, amf, x265 = "hevc_nvenc", "hevc_qsv", "hevc_amf", "libx265"
        cases: list[tuple[str, set[tuple[str, bool]], list[tuple[str, bool]], str | None]] = [
            ("nvidia", {(nv, False), (nv, True)}, [(nv, False), (nv, True)], "nvenc"),
            ("intel", {(qsv, False), (qsv, True)}, [(nv, False), (qsv, False), (qsv, True)], "qsv"),
            ("amd", {(amf, False), (amf, True), (x265, False), (x265, True)},
             [(nv, False), (qsv, False), (amf, False), (amf, True)], "amf"),
            ("processor", {(x265, False), (x265, True)},
             [(nv, False), (qsv, False), (amf, False), (x265, False), (x265, True)], "x265"),
            ("nothing", set(), [(nv, False), (qsv, False), (amf, False), (x265, False)], None),
        ]  # fmt: skip
        for name, working, tried, chosen in cases:
            with self.subTest(name):
                await self.asyncSetUp()
                self.working = working
                copies = self.copies()
                await copies.start()
                self.assertEqual(self.tried, tried)  # each once, the first that works kept
                self.assertEqual(copies.encoder, chosen)
                self.assertEqual(copies.available, chosen is not None)
                reply = await self.ask(copies, "POST", "/v1/phone-copies", key="501", kind="movie")
                if chosen is None:
                    self.assertEqual((reply.status, reply.body["message"]), (409, NOT_POSSIBLE_TEXT))
                    continue
                self.assertEqual((await self.made(copies))["state"], "ready")
                self.assertEqual(codec_of(self.conversions[0]), (tried[-1][0], True))

    async def test_the_probe_is_a_tiny_real_picture(self) -> None:
        self.working = {("libx265", False), ("libx265", True)}
        seen: list[list[str]] = []
        real = self.fake_run

        async def run(args: Sequence[str], timeout: float) -> tuple[int, bytes]:
            seen.append(list(args))
            return await real(args, timeout)

        copies = self.copies()
        copies._run = run
        await copies.start()
        last = " ".join(seen[-1])
        self.assertIn("-f lavfi -i color=c=black:s=256x144:d=0.2 -vf format=yuv420p10le -c:v libx265", last)
        self.assertTrue(last.endswith("-f null -"))
        self.assertIn("-vf format=nv12 -c:v hevc_qsv", " ".join(seen[1]))

    async def test_a_ten_bit_film_goes_to_an_encoder_that_does_ten_bits(self) -> None:
        # The AMD card does 8 bits only: the 10-bit film goes to the processor, an 8-bit one stays.
        self.enterContext(mock.patch("app.services.phone.copies.ENCODERS", WINDOWS_ENCODERS))  # AMF is Windows'
        self.working = {("hevc_amf", False), ("libx265", True), ("libx265", False)}
        copies = self.copies()
        await copies.start()
        self.assertEqual(self.tried[-2:], [("hevc_amf", True), ("libx265", True)])
        self.assertEqual(copies.encoder, "amf")
        await self.ask(copies, "POST", "/v1/phone-copies", key="501", kind="movie")
        self.assertEqual((await self.made(copies))["state"], "ready")
        joined = " ".join(self.conversions[0])
        self.assertIn("-c:v libx265", joined)
        self.assertIn("format=yuv420p10le", joined)
        self.probe = probe_json(pix_fmt="yuv420p")
        await self.ask(copies, "POST", "/v1/phone-copies", key="502", kind="movie")
        self.assertEqual((await self.made(copies, "502"))["state"], "ready")
        self.assertIn("-c:v hevc_amf", " ".join(self.conversions[1]))

    async def test_a_card_that_fails_the_film_falls_back_to_the_processor(self) -> None:
        # Quick Sync made the tiny picture, not the film: the processor makes it.
        self.working = {("hevc_qsv", False), ("hevc_qsv", True), ("libx265", True)}
        copies = self.copies()
        await copies.start()
        self.assertEqual(copies.encoder, "qsv")
        self.working.discard(("hevc_qsv", True))
        await self.ask(copies, "POST", "/v1/phone-copies", key="501", kind="movie")
        self.assertEqual((await self.made(copies))["state"], "ready")
        self.assertEqual([codec_of(args) for args in self.conversions], [("hevc_qsv", True), ("libx265", True)])

    async def test_nvidia_falls_back_to_the_processor_last(self) -> None:
        copies = self.copies()

        async def only_the_processor(args: Sequence[str], duration: float, progress: Callable[[float], None]) -> int:
            self.conversions.append(list(args))
            if "libx265" not in args:
                return 1
            Path(args[-1]).write_bytes(b"small copy")
            return 0

        copies._convert = only_the_processor
        await copies.start()
        await self.ask(copies, "POST", "/v1/phone-copies", key="501", kind="movie")
        self.assertEqual((await self.made(copies))["state"], "ready")
        self.assertEqual(len(self.conversions), 3)  # the card decoding, the processor decoding, x265
        self.assertIn("-hwaccel", self.conversions[0])
        self.assertNotIn("-hwaccel", self.conversions[1])
        self.assertIn("hevc_nvenc", self.conversions[1])
        self.assertIn("libx265", self.conversions[2])

    async def test_without_the_tools_they_are_on_their_way_and_tried_when_they_come(self) -> None:
        (self.tools / media_tools.FFMPEG).unlink()
        copies = self.copies(missing_text=lambda: "on their way")
        await copies.start()
        self.assertFalse(copies.available)
        self.assertEqual(self.tried, [])
        reply = await self.ask(copies, "POST", "/v1/phone-copies", key="501", kind="movie")
        self.assertEqual((reply.status, reply.body["message"]), (409, "on their way"))
        plain = self.copies()
        await plain.start()
        reply = await self.ask(plain, "POST", "/v1/phone-copies", key="501", kind="movie")
        self.assertEqual(reply.body["message"], TOOLS_COMING_TEXT)
        self.assertFalse(await self.copies().tools_arrived())  # not started: nothing tried
        (self.tools / media_tools.FFMPEG).write_bytes(b"")
        self.assertTrue(await copies.tools_arrived())
        self.assertTrue(copies.available)
        self.assertEqual(copies.encoder, "nvenc")
        self.assertFalse(await copies.tools_arrived())  # once

    async def test_blocked_by_windows_it_says_so(self) -> None:
        from app.services import media_tools

        class Refused(OSError):
            winerror = 4551  # Smart App Control's refusal

        media_tools.clear_block()
        self.addCleanup(media_tools.clear_block)
        copies = self.copies(missing_text=lambda: "blocked by Windows")
        await copies.start()
        self.assertTrue(copies.available)
        with self.assertLogs("app.services.media_tools", logging.WARNING):
            media_tools.note_start_error(Refused("x"))
        self.assertFalse(copies.available)  # hello's `phone_copies`
        reply = await self.ask(copies, "POST", "/v1/phone-copies", key="501", kind="movie")
        self.assertEqual((reply.status, reply.body["message"]), (409, "blocked by Windows"))

    async def test_bad_requests(self) -> None:
        copies = self.copies()
        await copies.start()
        for body in ({"key": "5/1", "kind": "movie"}, {"key": "501", "kind": "episode"}, {}):
            reply = await self.ask(copies, "POST", "/v1/phone-copies", **body)
            self.assertEqual(reply.status, 400, body)

    async def test_failures_say_why(self) -> None:
        cases: list[tuple[str, Callable[[], None], str]] = [
            ("small", lambda: setattr(self.plex, "film", self.plex.film.model_copy(update={"height": 1080})), SMALL_ALREADY_TEXT),  # type: ignore[union-attr]
            ("room", lambda: setattr(self, "free", 1000), NO_ROOM_TEXT),
            ("dolby", lambda: setattr(self, "probe", probe_json(side_data_list=[{"side_data_type": "DOVI configuration record", "dv_bl_signal_compatibility_id": 0}])), DOLBY_VISION_TEXT),
        ]  # fmt: skip
        for name, make_it_fail, text in cases:
            with self.subTest(name):
                await self.asyncSetUp()
                make_it_fail()
                copies = self.copies()
                await copies.start()
                await self.ask(copies, "POST", "/v1/phone-copies", key="501", kind="movie")
                body = await self.made(copies)
                self.assertEqual((body["state"], body["message"]), ("failed", text))
                self.assertNotIn("size", body)
                self.assertEqual(list(self.folder.iterdir()), [])  # nothing half-made left
                file = await self.ask(copies, "GET", "/v1/phone-copies/501/file")
                self.assertEqual(file.status, 409)

    async def test_plex_breaking_off(self) -> None:
        self.plex.broken = True
        copies = self.copies()
        await copies.start()
        await self.ask(copies, "POST", "/v1/phone-copies", key="501", kind="movie")
        body = await self.made(copies)
        self.assertEqual(body["state"], "failed")
        self.assertTrue(body["message"])

    async def test_the_processor_decodes_when_the_card_wont(self) -> None:
        self.card_decodes = False
        copies = self.copies()
        await copies.start()
        await self.ask(copies, "POST", "/v1/phone-copies", key="501", kind="movie")
        self.assertEqual((await self.made(copies))["state"], "ready")
        self.assertEqual(len(self.conversions), 2)
        self.assertNotIn("-hwaccel", self.conversions[1])

    async def test_a_conversion_that_fails(self) -> None:
        copies = self.copies()

        async def broken(*_args: Any) -> int:
            return 1

        copies._convert = broken
        await copies.start()
        await self.ask(copies, "POST", "/v1/phone-copies", key="501", kind="movie")
        body = await self.made(copies)
        self.assertEqual((body["state"], body["message"]), ("failed", CONVERT_FAILED_TEXT))

    async def test_one_at_a_time_and_a_drop_while_it_runs(self) -> None:
        copies = self.copies()
        gate = asyncio.Event()
        real = self.fake_convert

        async def slow(args: Sequence[str], duration: float, progress: Callable[[float], None]) -> int:
            await gate.wait()
            return await real(args, duration, progress)

        copies._convert = slow
        await copies.start()
        await self.ask(copies, "POST", "/v1/phone-copies", key="501", kind="movie")
        await self.ask(copies, "POST", "/v1/phone-copies", key="502", kind="movie")
        for _ in range(50):
            await asyncio.sleep(0.01)
        states = {key: copies._jobs[key].state for key in ("501", "502")}
        self.assertEqual(states, {"501": "converting", "502": "waiting"})
        await self.ask(copies, "DELETE", "/v1/phone-copies/501")  # stops the one running
        self.assertNotIn("501", copies._jobs)
        gate.set()
        self.assertEqual((await self.made(copies, "502"))["state"], "ready")
        self.assertEqual(sorted(p.name for p in self.folder.iterdir()), ["502.mkv"])

    async def test_a_phone_sized_copy_from_a_folder_file(self) -> None:
        films = self.root / "Films" / "Nightfall (1999)"
        films.mkdir(parents=True)
        own = films / "Nightfall (1999) 2160p.mkv"
        own.write_bytes(FILM_BYTES)
        asked: list[str] = []

        async def where(key: str) -> Path | None:
            asked.append(key)
            return own if key == "movie:603" else None

        # The log names no film: a folder key is logged as its kind, never its TMDB id.
        with self.assertLogs("app.services.phone.copies", level="DEBUG") as logged:
            copies = self.copies(local_source=where)
            await copies.start()
            seen: list[tuple[str, int]] = []
            real = self.fake_convert

            async def watched(args: Sequence[str], duration: float, progress: Callable[[float], None]) -> int:
                job = copies._jobs["movie:603"]
                seen.append((job.state, job.progress))  # no fetch: converting from the start
                return await real(args, duration, progress)

            copies._convert = watched
            self.assertTrue(copies.make("movie:603"))
            body = await self.made(copies, "movie:603")
            self.assertEqual(body, {"key": "movie:603", "state": "ready", "progress": 100, "size": 10})
            self.assertEqual(self.plex.asked, [])  # Plex never asked
            self.assertEqual(asked, ["movie:603"])
            self.assertEqual(seen, [("converting", FETCH_SHARE)])
            [args] = self.conversions
            self.assertEqual(args[args.index("-i") + 1], str(own))  # straight from the PC's file
            self.assertEqual(sorted(p.name for p in self.folder.iterdir()), ["movie-603.mkv"])
            self.assertEqual(own.read_bytes(), FILM_BYTES)  # the film itself is left alone
            whole = await self.ask(copies, "GET", "/v1/phone-copies/movie:603/file")
            self.assertIsInstance(whole, FileReply)
            self.assertEqual(whole.size, 10)
            # The phone asks for one too, by the video key.
            asked_too = await self.ask(
                copies, "POST", "/v1/phone-copies", key="movie:603", kind="movie", title="Nightfall"
            )
            self.assertEqual((asked_too.status, asked_too.body["state"]), (200, "ready"))
            # Made before: found again by its file's name.
            again = self.copies(local_source=where)
            await again.start()
            self.assertEqual(again.state_of("movie:603"), ("ready", 100, None))
            await again.drop("movie:603")
            self.assertEqual(list(self.folder.iterdir()), [])
            self.assertTrue(own.is_file())
        self.assertTrue(logged.output)
        for line in logged.output:
            self.assertNotIn("603", line)
        self.assertTrue(any("movie" in line for line in logged.output))

    async def test_phone_sized_copy_from_a_folder_film_beside_plex(self) -> None:
        """Two shelves: with Plex connected and the folders on, a Downloaded film's copy is made
        from the PC's own file (the real `_own_file` over a real FolderPlaying), Plex never
        asked; with the folders switched off it says it can't find one."""
        import functools

        from app.database import Database
        from app.models import Settings
        from app.models.folder_library import LibraryFile
        from app.services import _own_file
        from app.services.folder_library.playing import FolderPlaying
        from app.services.settings import SettingsService
        from tests.plex_link import TOKEN

        own = self.root / "Films" / "Nightfall (1999) 2160p.mkv"
        own.parent.mkdir(parents=True)
        own.write_bytes(FILM_BYTES)
        db = await Database.open(self.root / "library.db")
        self.addAsyncCleanup(db.close)
        settings = SettingsService(
            db.settings,
            Settings(
                plex_token=TOKEN, folder_library_on=True, film_folders=(str(own.parent),)
            ),
        )
        await db.library_files.replace_folder(
            str(own.parent),
            [
                LibraryFile(
                    path=str(own), size=len(FILM_BYTES), mtime=1.0, kind="movie", tmdb_id=603,
                    quality="4K", recognised=True,
                )
            ],
        )  # fmt: skip
        playing = FolderPlaying(settings, db.library_files, db.watch_places, db.folders)
        copies = self.copies(local_source=functools.partial(_own_file, playing))
        await copies.start()
        self.assertTrue(copies.make("movie:603"))
        body = await self.made(copies, "movie:603")
        self.assertEqual(body["state"], "ready", body)
        self.assertEqual(self.plex.asked, [])  # Plex's shelf isn't where this film is
        [args] = self.conversions
        self.assertEqual(args[args.index("-i") + 1], str(own))
        await copies.drop("movie:603")
        # "Stop using folders" (Plex stays): the folders' list of files isn't read any more.
        await settings.update(folder_library_on=False)
        self.assertTrue(copies.make("movie:603"))
        body = await self.made(copies, "movie:603")
        self.assertEqual((body["state"], body["message"]), ("failed", t(NOT_THERE_TEXT_FOLDERS)))
        self.assertEqual(self.plex.asked, [])

    async def test_a_raw_colon_reaches_the_copy_routes(self) -> None:
        """A real request through the phone server (TLS on loopback): GET and DELETE
        /v1/phone-copies/movie:603[/file] with the key's ':' as it is."""
        import contextlib
        import socket
        import ssl

        from app.config import AppPaths
        from app.database import Database
        from app.models import Settings
        from app.services.phone.certificate import ensure_certificate
        from app.services.phone.devices import DeviceStore
        from app.services.phone.server import PhoneServer
        from app.services.settings import SettingsService

        own = self.root / "Nightfall.mkv"
        own.write_bytes(FILM_BYTES)

        async def where(key: str) -> Path | None:
            return own if key == "movie:603" else None

        copies = self.copies(local_source=where)
        await copies.start()
        self.assertTrue(copies.make("movie:603"))
        self.assertEqual((await self.made(copies, "movie:603"))["state"], "ready")
        db = await Database.open(self.root / "server.db")
        self.addAsyncCleanup(db.close)
        devices = DeviceStore(SettingsService(db.settings, Settings()))
        _, token = await devices.add("Pixel", 1)
        cert, key, _ = await asyncio.to_thread(ensure_certificate, AppPaths(root=self.root))
        with socket.socket() as probe:
            probe.bind(("127.0.0.1", 0))
            port = int(probe.getsockname()[1])
        server = PhoneServer(copies.routes(), devices, cert, key)
        await server.start(port)
        self.addAsyncCleanup(server.stop)
        client = ssl.create_default_context()
        client.check_hostname = False
        client.verify_mode = ssl.CERT_NONE

        async def send(method: str, path: str) -> tuple[str, bytes]:
            reader, writer = await asyncio.open_connection("127.0.0.1", port, ssl=client)
            try:
                writer.write(
                    f"{method} {path} HTTP/1.1\r\nHost: pc\r\n"
                    f"Authorization: Bearer {token}\r\n\r\n".encode()
                )
                await writer.drain()
                raw = await asyncio.wait_for(reader.read(-1), 10)
            finally:
                writer.close()
                with contextlib.suppress(OSError):
                    await writer.wait_closed()
            head, _, body = raw.partition(b"\r\n\r\n")
            return head.decode("latin-1").split("\r\n")[0], body

        line, body = await send("GET", "/v1/phone-copies/movie:603")
        self.assertEqual(line, "HTTP/1.1 200 OK")
        self.assertEqual(json.loads(body)["key"], "movie:603")
        line, body = await send("GET", "/v1/phone-copies/movie:603/file")
        self.assertEqual((line, body), ("HTTP/1.1 200 OK", b"small copy"))
        line, _ = await send("DELETE", "/v1/phone-copies/movie:603")
        self.assertEqual(line, "HTTP/1.1 204 No Content")
        line, _ = await send("GET", "/v1/phone-copies/movie:603")
        self.assertEqual(line, "HTTP/1.1 404 Not Found")
        self.assertEqual(list(self.folder.iterdir()), [])

    async def test_a_folder_film_that_isnt_there_says_so(self) -> None:
        async def nowhere(_key: str) -> Path | None:
            return None

        for extra in ({"local_source": nowhere}, {}):
            with self.subTest(resolver=bool(extra)):
                await self.asyncSetUp()
                copies = self.copies(**extra)
                await copies.start()
                self.assertTrue(copies.make("movie:603"))
                body = await self.made(copies, "movie:603")
                self.assertEqual(
                    (body["state"], body["message"]), ("failed", NOT_THERE_TEXT_FOLDERS)
                )
                self.assertEqual(self.plex.asked, [])
                self.assertEqual(self.conversions, [])

    async def test_a_folder_film_too_small_or_without_room(self) -> None:
        own = self.root / "Nightfall.mkv"
        own.write_bytes(FILM_BYTES)

        async def where(_key: str) -> Path | None:
            return own

        cases: list[tuple[str, Callable[[], None], str]] = [
            ("small", lambda: setattr(self, "probe", probe_json(height=1080, width=1920)), SMALL_ALREADY_TEXT),
            ("room", lambda: setattr(self, "free", 1000), NO_ROOM_TEXT),
        ]  # fmt: skip
        for name, make_it_fail, text in cases:
            with self.subTest(name):
                await self.asyncSetUp()
                make_it_fail()
                copies = self.copies(local_source=where)
                await copies.start()
                copies.make("movie:603")
                body = await self.made(copies, "movie:603")
                self.assertEqual((body["state"], body["message"]), ("failed", text))
                self.assertEqual(list(self.folder.iterdir()), [])
                self.assertTrue(own.is_file())

    async def test_keys(self) -> None:
        copies = self.copies()
        await copies.start()
        for key in ("movie/603", "a" * 41, "movie:6 3", "../x"):
            with self.subTest(key=key):
                self.assertFalse(copies.make(key))
                reply = await self.ask(copies, "POST", "/v1/phone-copies", key=key, kind="movie")
                self.assertEqual(reply.status, 400)

    async def test_only_a_films_key_is_taken(self) -> None:
        asked: list[str] = []

        async def where(key: str) -> Path | None:
            asked.append(key)
            return None

        copies = self.copies(local_source=where)
        await copies.start()
        for key in ("episode:1399:1:1", "folder:movie:603", "movie:603:1", "abc", "movie:", "0x1"):
            with self.subTest(key=key):
                self.assertFalse(copies.make(key))
                reply = await self.ask(copies, "POST", "/v1/phone-copies", key=key, kind="movie")
                self.assertEqual(reply.status, 400)
        self.assertEqual((self.plex.asked, asked, copies._jobs), ([], [], {}))
        # The log never holds more of a key that isn't Plex's than the text before its first ":".
        self.assertEqual(
            [_logged(key) for key in ("501", "movie:603", "folder:movie:603", "movie:603:1")],
            ["501", "movie", "folder", "movie"],
        )

    async def test_a_key_with_a_leading_zero_is_the_same_film(self) -> None:
        asked: list[str] = []

        async def where(key: str) -> Path | None:
            asked.append(key)
            return None

        copies = self.copies(local_source=where)
        await copies.start()
        reply = await self.ask(copies, "POST", "/v1/phone-copies", key="movie:0603", kind="movie")
        self.assertEqual((reply.status, reply.body["key"]), (200, "movie:603"))
        self.assertTrue(copies.make("movie:603"))  # the same job
        self.assertEqual(list(copies._jobs), ["movie:603"])
        await self.made(copies, "movie:603")
        self.assertEqual(asked, ["movie:603"])
        self.assertEqual(
            (await self.ask(copies, "GET", "/v1/phone-copies/movie:0603")).body["key"], "movie:603"
        )
        await copies.drop("movie:0603")
        self.assertEqual(copies._jobs, {})

    async def test_copies_from_before_and_stale_ones(self) -> None:
        self.folder.mkdir()
        (self.folder / "501.mkv").write_bytes(b"made before")
        (self.folder / "502.mkv.part").write_bytes(b"half")
        (self.folder / "502.source").write_bytes(b"4k")
        copies = self.copies()
        self.now = (self.folder / "501.mkv").stat().st_mtime + 60
        await copies.start()
        body = (await self.ask(copies, "GET", "/v1/phone-copies/501")).body
        self.assertEqual((body["state"], body["size"]), ("ready", 11))
        self.assertEqual([p.name for p in self.folder.iterdir()], ["501.mkv"])  # half-made gone
        self.now += STALE_DAYS * 86400 + 61
        await copies._clean()
        self.assertEqual(list(self.folder.iterdir()), [])
        self.assertEqual((await self.ask(copies, "GET", "/v1/phone-copies/501")).status, 404)


class WorkingOnTests(CopiesCase):
    """`working_on`: a copy being fetched or converted holds its film's file open ("Move to …" never moves it)."""

    async def test_only_a_job_at_work_on_that_film_counts(self) -> None:
        copies = self.copies()
        for state in ("fetching", "converting"):
            copies._jobs["501"] = _Job("501", state=state)
            self.assertTrue(copies.working_on(["plex:501", "501"]), state)
        copies._jobs["501"] = _Job("501", state="ready")
        self.assertFalse(copies.working_on(["501"]))
        copies._jobs["501"] = _Job("501", state="waiting")
        self.assertFalse(copies.working_on(["501"]))

    async def test_a_folder_film_by_its_item_key_and_other_films_not(self) -> None:
        copies = self.copies()
        copies._jobs["movie:603"] = _Job("movie:603", state="converting")
        self.assertTrue(copies.working_on(["movie:603"]))
        self.assertFalse(copies.working_on(["movie:604", "502", "episode:1:1:1"]))
        self.assertFalse(copies.working_on([]))


class OwnFileTests(unittest.IsolatedAsyncioTestCase):
    """app/services' `_own_file`, the copies' `local_source`: the PC's own file of a folder film."""

    async def test_only_while_the_folders_are_on(self) -> None:
        from app.services import _own_file

        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        own = Path(tmp.name) / "Nightfall.mkv"
        own.write_bytes(FILM_BYTES)

        class Playing:
            on = True

            async def copies_of(self, _item: str) -> list[str]:
                return [str(own)]

        playing = Playing()
        self.assertEqual(await _own_file(playing, "movie:603"), own)  # type: ignore[arg-type]
        playing.on = False  # the folders off: the old list of files isn't read
        self.assertIsNone(await _own_file(playing, "movie:603"))  # type: ignore[arg-type]


if __name__ == "__main__":
    unittest.main()


class NasGraphicsTests(unittest.TestCase):
    """The Docker image on a NAS: VAAPI (Intel / AMD graphics through /dev/dri) and Quick Sync's
    Linux form; whichever makes the probe's picture is used, as on Windows."""

    def test_the_order_on_each_system(self) -> None:
        self.assertEqual(LINUX_ENCODERS, ("nvenc", "qsv", "vaapi", "x265"))
        self.assertNotIn("vaapi", WINDOWS_ENCODERS)
        self.assertIn(ENCODERS, (WINDOWS_ENCODERS, LINUX_ENCODERS))

    def test_the_devices(self) -> None:
        self.assertEqual(device_args("vaapi"), ["-vaapi_device", DRI_DEVICE])
        self.assertEqual(device_args("qsv", windows=False), ["-qsv_device", DRI_DEVICE])
        self.assertEqual(device_args("qsv", windows=True), [])
        self.assertEqual(device_args("x265", windows=False), [])

    def test_a_vaapi_conversion(self) -> None:
        for ten_bit, pixels, profile in ((False, "nv12", "main"), (True, "p010le", "main10")):
            with self.subTest(ten_bit=ten_bit):
                info = SourceInfo(width=3840, height=2160, ten_bit=ten_bit, duration_s=60)
                args = ffmpeg_args(FFMPEG, Path("in"), Path("out"), info, encoder="vaapi")
                self.assertLess(args.index("-vaapi_device"), args.index("-i"))  # before the input
                self.assertIn(f"scale=w=1920:h=1080:flags=lanczos,format={pixels},hwupload", args)
                joined = " ".join(args)
                self.assertIn("-c:v hevc_vaapi -rc_mode VBR", joined)
                self.assertIn(f"-profile:v {profile}", joined)
                self.assertNotIn("-hwaccel", joined)  # the processor decodes


def phone(id: str = "m", name: str = "This PC", *, manager: bool = True) -> PairedPhone:
    return PairedPhone(
        id=id, name=name, token_hash="h" + id, profile_id=1,
        paired_at=datetime(2026, 12, 7, tzinfo=UTC), manager=manager,
    )  # fmt: skip


class FakeSends:
    """PhoneSends as the copies see it: who has an open phone-sized order for what."""

    def __init__(self) -> None:
        self.names = {"p": "Pixel", "k": "Kim's phone", "m": "This PC"}
        self.orders: dict[str, list[tuple[str, str]]] = {}
        self.withdrawn: list[str] = []

    def phone_names(self) -> dict[str, str]:
        return self.names

    def copy_orders(self, key: str) -> list[tuple[str, str]]:
        return list(self.orders.get(key, []))

    async def withdraw_copy(self, key: str) -> None:
        self.withdrawn.append(key)
        self.orders.pop(key, None)


class ListAndCancelTests(CopiesCase):
    """The desktop app's list of phone-sized copies, and a manager's Cancel (`?cancel=1`)."""

    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        self.sends = FakeSends()
        self.pixel = phone("p", "Pixel", manager=False)
        self.hold = asyncio.Event()  # set: conversions finish
        self.hold.set()
        self.started = asyncio.Event()

    async def fake_convert(
        self, args: Sequence[str], duration: float, progress: Callable[[float], None]
    ) -> int:
        self.started.set()
        if not self.hold.is_set():
            progress(0.2)
            self.now += 60
            progress(0.4)
            await self.hold.wait()
        return await super().fake_convert(args, duration, progress)

    async def running(self) -> PhoneCopies:
        copies = self.copies()
        copies.use_sends(self.sends)
        await copies.start()
        return copies

    async def post(self, copies: PhoneCopies, asker: PairedPhone, key: str = "501", **body: Any) -> Any:
        request = Request(
            "POST", "/v1/phone-copies", {}, {"key": key, "kind": "movie", **body}, asker
        )
        return await copies.routes()["POST", "/v1/phone-copies"](request)

    async def listed(self, copies: PhoneCopies, asker: PairedPhone | None = None) -> Any:
        request = Request("GET", "/v1/phone-copies", {}, {}, asker or phone())
        return await copies.routes()["GET", "/v1/phone-copies"](request)

    async def cancel(
        self, copies: PhoneCopies, key: str = "501", asker: PairedPhone | None = None
    ) -> Any:
        path = f"/v1/phone-copies/{key}"
        request = Request("DELETE", path, {"key": key, "cancel": "1"}, {}, asker or phone())
        return await copies.routes()["DELETE", "/v1/phone-copies/{key}"](request)

    async def posters(self, copies: PhoneCopies) -> dict[str, str | None]:
        rows = (await self.listed(copies)).body["copies"]
        return {row["key"]: row["poster_url"] for row in rows}

    async def with_posters(self, find: Callable[[str], Awaitable[str | None]]) -> PhoneCopies:
        copies = self.copies(poster=find)
        await copies.start()
        await self.post(copies, self.pixel, "501")
        return copies

    async def test_each_copy_has_its_poster_looked_up_once(self) -> None:
        asked: list[str] = []

        async def find(key: str) -> str | None:
            asked.append(key)
            return f"https://image.tmdb.org/t/p/w185/{key}.jpg"

        copies = await self.with_posters(find)
        wanted = {"501": "https://image.tmdb.org/t/p/w185/501.jpg"}
        self.assertEqual(await self.posters(copies), wanted)
        self.assertEqual(await self.posters(copies), wanted)
        self.assertEqual(asked, ["501"])

    async def test_no_poster_is_null_and_asked_again_later(self) -> None:
        asked: list[str] = []

        async def find(key: str) -> str | None:
            asked.append(key)
            if len(asked) == 1:
                raise RuntimeError("TMDB /movie/603: out of reach")
            return "https://image.tmdb.org/t/p/w185/late.jpg"

        copies = await self.with_posters(find)
        with self.assertLogs("app.services.phone.copies", logging.INFO) as logs:
            self.assertEqual(await self.posters(copies), {"501": None})
        self.assertNotIn("603", "".join(logs.output))
        self.assertEqual(await self.posters(copies), {"501": None})  # not at once
        self.now += POSTER_AGAIN_S
        self.assertEqual(
            await self.posters(copies), {"501": "https://image.tmdb.org/t/p/w185/late.jpg"}
        )
        self.assertEqual(len(asked), 2)

    async def test_a_slow_poster_never_holds_the_list(self) -> None:
        answer = asyncio.Event()

        async def find(_key: str) -> str | None:
            await answer.wait()
            return "https://image.tmdb.org/t/p/w185/slow.jpg"

        copies = await self.with_posters(find)
        with patch.object(phone_copies, "POSTER_WAIT_S", 0.01):
            self.assertEqual(await self.posters(copies), {"501": None})
        answer.set()
        self.assertEqual(
            await self.posters(copies), {"501": "https://image.tmdb.org/t/p/w185/slow.jpg"}
        )

    async def test_without_a_way_to_find_posters_they_are_null(self) -> None:
        copies = await self.running()
        await self.post(copies, self.pixel, "501")
        self.assertEqual(await self.posters(copies), {"501": None})

    async def test_the_list_says_what_is_made_for_whom(self) -> None:
        self.hold.clear()
        copies = await self.running()
        await self.post(copies, self.pixel, title="  Dune \n Part Two ")
        await self.started.wait()
        self.sends.orders["601"] = [("k", "Arrival")]
        copies.make("601")

        reply = await self.listed(copies)

        self.assertEqual(reply.status, 200)
        first, second = reply.body["copies"]
        progress = FETCH_SHARE + round(0.4 * (100 - FETCH_SHARE))
        self.assertEqual(
            first,
            {
                "key": "501", "title": "Dune Part Two", "poster_url": None, "phones": ["Pixel"],
                "state": "converting", "progress": progress, "size": None, "message": None,
                "seconds_left": 90,  # 40% of the converting took 60 s
            },
        )  # fmt: skip
        self.assertEqual(
            (second["key"], second["title"], second["phones"], second["state"]),
            ("601", "Arrival", ["Kim's phone"], "waiting"),
        )
        self.assertIsNone(second["seconds_left"])

        self.hold.set()
        await self.made(copies, "501")
        await self.made(copies, "601")
        ready = (await self.listed(copies)).body["copies"][0]
        self.assertEqual(
            (ready["state"], ready["progress"], ready["size"], ready["seconds_left"]),
            ("ready", 100, 10, None),
        )

    async def test_the_list_on_battery_says_it_waits_for_the_charger(self) -> None:
        with (
            patch.object(power, "on_battery", lambda: True),
            patch.object(power, "MAINS_LOOK_S", 0.01),
        ):
            copies = await self.running()
            await self.post(copies, self.pixel)
            [row] = (await self.listed(copies)).body["copies"]
        self.assertTrue(row["waits_for_charger"])
        self.assertEqual(row["message"], "Waits for the charger.")
        self.assertIsNone(row["title"])

    async def test_only_a_manager_lists_or_cancels(self) -> None:
        copies = await self.running()
        await self.post(copies, self.pixel)
        await self.made(copies)

        listed = await self.listed(copies, self.pixel)
        cancelled = await self.cancel(copies, asker=self.pixel)

        self.assertEqual((listed.status, listed.body["error"]), (403, "not_manager"))
        self.assertEqual((cancelled.status, cancelled.body["error"]), (403, "not_manager"))
        self.assertEqual(copies.state_of("501"), ("ready", 100, None))
        self.assertEqual(self.sends.withdrawn, [])

    async def test_cancel_stops_it_and_the_phones_next_ask_hears_so(self) -> None:
        self.hold.clear()
        copies = await self.running()
        self.sends.orders["501"] = [("p", "Dune")]
        await self.post(copies, self.pixel)
        await self.started.wait()

        reply = await self.cancel(copies)

        self.assertEqual(reply.status, 204)
        self.assertEqual(self.sends.withdrawn, ["501"])
        self.assertEqual((await self.listed(copies)).body, {"copies": []})
        self.assertEqual([p.name for p in self.folder.iterdir()], ["501.cancelled"])
        told = await self.post(copies, self.pixel)
        self.assertEqual(
            (told.status, told.body["state"], told.body["message"]),
            (200, "failed", "Cancelled on the PC."),
        )
        self.assertEqual(self.conversions, [])  # not made after all

    async def test_asked_again_after_hearing_it_starts_anew(self) -> None:
        copies = await self.running()
        await self.post(copies, self.pixel)
        await self.made(copies)
        await self.cancel(copies)

        first = await self.post(copies, self.pixel)
        other = await self.post(copies, phone("k", "Kim's phone"))
        again = await self.post(copies, self.pixel)  # taken along once more

        self.assertEqual((first.body["state"], other.body["state"]), ("failed", "failed"))
        self.assertEqual(again.body["state"], "waiting")
        self.assertEqual((await self.made(copies))["state"], "ready")
        self.assertEqual([p.name for p in self.folder.iterdir()], ["501.mkv"])

    async def test_the_pc_sending_it_again_starts_anew(self) -> None:
        copies = await self.running()
        copies.make("501")
        await self.made(copies)
        await self.cancel(copies)

        self.assertTrue(copies.make("501"))

        self.assertEqual((await self.made(copies))["state"], "ready")
        self.assertEqual(len(self.conversions), 2)

    async def test_a_cancel_outlasts_a_restart(self) -> None:
        copies = await self.running()
        copies.make("501")
        await self.made(copies)
        await self.cancel(copies)
        await copies.aclose()

        again = await self.running()
        told = await self.post(again, self.pixel)

        self.assertEqual(
            (told.body["state"], told.body["message"]), ("failed", "Cancelled on the PC.")
        )
        self.assertEqual((await self.listed(again)).body, {"copies": []})

    async def test_cancelling_what_isnt_there_only_drops_the_order(self) -> None:
        copies = await self.running()
        self.sends.orders["601"] = [("p", "Arrival")]

        reply = await self.cancel(copies, "601")

        self.assertEqual(reply.status, 204)
        self.assertEqual(self.sends.withdrawn, ["601"])
        self.assertIsNone(copies.state_of("601"))
        self.assertEqual((await self.cancel(copies, "..")).status, 204)

    async def test_the_phones_own_delete_still_just_drops_it(self) -> None:
        copies = await self.running()
        await self.post(copies, self.pixel)
        await self.made(copies)

        dropped = await self.ask(copies, "DELETE", "/v1/phone-copies/501")

        self.assertEqual(dropped.status, 204)
        self.assertEqual(list(self.folder.iterdir()), [])
        self.assertEqual(self.sends.withdrawn, [])
        self.assertIsNone(copies.state_of("501"))


class PosterFinderTests(unittest.IsolatedAsyncioTestCase):
    """A copy's poster: TMDB's, by the film's own id or the one Plex's last check stored."""

    async def asyncSetUp(self) -> None:
        self.films: list[int] = []

        async def movie(tmdb_id: int) -> Movie:
            self.films.append(tmdb_id)
            poster = None if tmdb_id == 7 else f"/{tmdb_id}.jpg"
            return Movie(id=tmdb_id, title="A film", poster_path=poster)

        async def plex_film(key: str) -> int | None:
            return {"501": 603}.get(key)

        self.find = phone_copies.poster_finder(movie, plex_film)

    async def test_a_folder_film_and_a_plex_film(self) -> None:
        self.assertEqual(await self.find("movie:42"), "https://image.tmdb.org/t/p/w185/42.jpg")
        self.assertEqual(await self.find("501"), "https://image.tmdb.org/t/p/w185/603.jpg")
        self.assertEqual(self.films, [42, 603])

    async def test_unknown_is_none(self) -> None:
        self.assertIsNone(await self.find("999"))  # Plex doesn't know its TMDB film
        self.assertIsNone(await self.find("movie:7"))  # TMDB has no poster
        self.assertEqual(self.films, [7])


if __name__ == "__main__":
    unittest.main()
