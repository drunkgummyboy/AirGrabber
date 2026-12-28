"""Phone-sized copies (the owner, 2026-11-09; contract: the Companion's
docs/2026-11-09-phone-sized-copies.md).

A film Plex has only in 4K takes ~18 GB on a phone. The NAS can't shrink it in time, but this PC
can (its graphics card, else its processor): the phone asks for a copy (`POST /v1/phone-copies`),
AirGrabber fetches the film's tallest version from Plex over the home network and converts it to a
~5 GB 1080p HEVC copy, which the phone then copies from here (`GET /v1/phone-copies/<key>/file`, resumable) and drops
(`DELETE`). Send to phone's Phone-sized tick (sends.py) starts one from the PC (`make`), so it is
ready by the time the phone comes home; cancelling that order drops it (`drop`). One job at a time; the files live in AirGrabber's local data folder (`phone-copies`),
never on a synced drive. A copy nobody touched for STALE_DAYS goes.

The desktop app lists them (`GET /v1/phone-copies`, managers: key, title, `poster_url` (TMDB's,
public; null when not known: `poster_finder`, looked up once, never holding the list for more than
POSTER_WAIT_S), the phones that asked or were sent it, state, progress, size, message, seconds left
while converting) and a manager cancels
one (`DELETE /v1/phone-copies/<key>?cancel=1`): stopped, its files gone, its Send to phone orders
withdrawn (`use_sends`). The phone's worker keeps asking, so the cancel stays as a failed job
("Cancelled on the PC."), kept over a restart by an empty `<key>.cancelled` file and not listed.
Each phone hears it once; asking again (taken along once more) or being sent it again starts anew.

A folder library film (docs/folder-library/2026-11-16-companion-contract.md) has a video key
("movie:603", playing.py's `film_item`) instead of a ratingKey: nothing is fetched, the copy is
converted straight from the PC's own file that is there now (`local_source`, a stat in a worker
thread under a time limit), its progress starting at FETCH_SHARE. A copy's file is its key with
`:` as `-` ("movie-603.mkv").

The encoder: the first of ENCODERS that makes a tiny real picture (`_probe`, once at the start and
once more when the video tools arrive later): NVIDIA's NVENC, Intel's Quick Sync, AMD's AMF, else
the processor. Away from Windows (the Docker image on a NAS) AMF is not tried; VAAPI (Intel and
AMD graphics through DRI_DEVICE, `devices: /dev/dri` in compose.yaml) is, after Quick Sync, which
is pointed at the same device there. Then (libx265, `-preset fast`: slower, often about the film's length or more, but it needs
only ffmpeg). Each is also tried at 10 bits; a 10-bit film goes to the first that does them (the
processor always does), so HDR10 stays HDR10.

The recipe, the same for each but the encoder: fit 1920 × 1080 (a 10-bit picture stays 10-bit, its
colour tags (HDR10) are kept), HEVC at ~6 Mbit/s (10 at the peaks, ~5 GB for a 2 h film); sound
copied when it's AAC / AC-3 / E-AC-3 (and other kinds a phone plays), TrueHD / DTS / FLAC / PCM to
E-AC-3 640k; subtitles and fonts copied; Matroska out. NVIDIA's decodes and scales on the card
(CUDA, `scale_cuda`); should it refuse the picture, the same again with the processor decoding.
The others decode and scale (`scale`) on the processor. A card that fails a film falls back to
the processor's encoder once. A film in Dolby Vision only (no HDR10 picture under it) fails with a
plain sentence rather than wrong colours.

On a laptop running on its battery a copy not yet started waits for the charger (app/power.py);
one already being made finishes. Its status then says `waits_for_charger: true` with a plain
`message`.

ffmpeg and ffprobe come with AirGrabber (app/services/media_tools.py, `AppPaths.forge / "tools" /
"ffmpeg" / "bin"`): without them, or when nothing encodes, `available` is False and
`GET /v1/hello` says so (`phone_copies`); while they're missing the phone hears they're on their
way (`missing_text`). Logs give Plex's keys, sizes and durations (a folder
film's key only as its kind, `_logged`: its TMDB id would name it): never a title, a path, an
address or ffmpeg's own words (they hold paths).
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import os
import re
import shutil
import subprocess
import sys
import time
from collections.abc import Awaitable, Callable, Collection, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal, Protocol

from app import power
from app.i18n import N_, t
from app.models import Movie
from app.models.plex import PlexFilmFile
from app.services.folder_library.playing import canonical_item, parse_item
from app.services.media_tools import (
    FFMPEG,
    FFPROBE,
    TOOLS_COMING_TEXT,
    blocked,
    note_exit,
    note_start_error,
)
from app.services.phone.server import (
    FileReply,
    Reply,
    Request,
    Route,
    bad_request,
    error_reply,
    file_range,
    manager_only,
    not_manager,
)

if TYPE_CHECKING:
    from app.services.plex import PlexService

log = logging.getLogger(__name__)

FOLDER = "phone-copies"  # in the data folder
STALE_DAYS = 3
Encoder = Literal["nvenc", "qsv", "amf", "vaapi", "x265"]
WINDOWS_ENCODERS: tuple[Encoder, ...] = ("nvenc", "qsv", "amf", "x265")  # tried in this order
LINUX_ENCODERS: tuple[Encoder, ...] = ("nvenc", "qsv", "vaapi", "x265")  # the Docker image's
ENCODERS = WINDOWS_ENCODERS if sys.platform == "win32" else LINUX_ENCODERS
DRI_DEVICE = "/dev/dri/renderD128"  # the graphics' render device on Linux (VAAPI, Quick Sync)
PROCESSOR: Encoder = "x265"
X265_PRESET = "fast"
CLEAN_EVERY_S = 3600.0
FETCH_SHARE = 25  # of the job's 100: fetching from Plex; converting is the rest
MAX_WIDTH, MAX_HEIGHT = 1920, 1080
VIDEO_RATE, VIDEO_PEAK, VIDEO_BUFFER = "6M", "10M", "20M"
SOUND_RATE = "640k"
OUT_BYTES_PER_S = 10_000_000 / 8  # the peak rate: room kept on the disk for the copy
DISK_MARGIN = 2 * 1024**3
PROBE_TIMEOUT_S = 30.0
LEFT_AFTER_S, LEFT_AFTER_SHARE = 5.0, 0.01  # converting this long and far: seconds left are said
MAX_TITLE = 200  # characters of a title kept for the list
POSTER_SIZE = "w185"
POSTER_WAIT_S = 2.0  # the list waits this long for posters still being looked up
POSTER_AGAIN_S = 600.0  # a poster not found is asked for again after this
COPY_TYPE = "video/x-matroska"
# Send to phone's key rule: a Plex ratingKey or a folder video's key (the copies narrow it to
# a film's, `_film_key`).
_PHONE_KEY = re.compile(r"[A-Za-z0-9:]{1,40}")
_PLEX_FILM_KEY = re.compile(r"[0-9]{1,12}")  # a Plex ratingKey
_KEPT_SOUND = frozenset({"aac", "ac3", "eac3", "mp3", "opus", "vorbis", "mp2"})
_TEXT_SUBTITLES_TO_SRT = frozenset({"mov_text"})  # MP4's text: Matroska takes it as SRT
# The picture each encoder takes from the processor: (8-bit, 10-bit).
_PIXELS: dict[Encoder, tuple[str, str]] = {
    "nvenc": ("yuv420p", "p010le"),
    "qsv": ("nv12", "p010le"),
    "amf": ("nv12", "p010le"),
    "vaapi": ("nv12", "p010le"),  # then uploaded to the card (`_upload`)
    "x265": ("yuv420p", "yuv420p10le"),
}


def device_args(encoder: Encoder, *, windows: bool = sys.platform == "win32") -> list[str]:
    """What goes before the input for `encoder`'s card: VAAPI's device, and on Linux Quick
    Sync's (the same render device); nothing for the others."""
    if encoder == "vaapi":
        return ["-vaapi_device", DRI_DEVICE]
    if encoder == "qsv" and not windows:
        return ["-qsv_device", DRI_DEVICE]
    return []


def _pixels_filter(encoder: Encoder, ten_bit: bool) -> str:
    """The picture's format for `encoder`, uploaded to the card for VAAPI."""
    pixels = _PIXELS[encoder][1 if ten_bit else 0]
    return f"format={pixels},hwupload" if encoder == "vaapi" else f"format={pixels}"

State = Literal["waiting", "fetching", "converting", "ready", "failed"]

WAITS_FOR_CHARGER_TEXT = N_("Waits for the charger.")
CANCELLED_TEXT = N_("Cancelled on the PC.")
NOT_POSSIBLE_TEXT = N_("This PC can't make phone-sized copies.")
NOT_THERE_TEXT = N_("Plex doesn't have this film any more.")
NOT_THERE_TEXT_FOLDERS = N_("This film isn't in your folders any more.")
SMALL_ALREADY_TEXT = N_("This film is already small enough for the phone.")
NO_ROOM_TEXT = N_("There isn't enough free space on this PC to make the copy.")
FETCH_FAILED_TEXT = N_("Your PC couldn't get the film from Plex.")
DOLBY_VISION_TEXT = N_(
    "This film is in Dolby Vision only, and a phone-sized copy would get its colours wrong."
)
CONVERT_FAILED_TEXT = N_("Your PC couldn't convert this film.")


# -- what ffmpeg is asked ------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class SourceInfo:
    """What ffprobe says of the fetched file, as far as the recipe needs."""

    width: int
    height: int
    ten_bit: bool
    duration_s: float
    primaries: str = ""
    transfer: str = ""
    matrix: str = ""
    dolby_vision_only: bool = False
    sounds: tuple[tuple[str, int], ...] = ()  # (codec, channels) per sound track
    subtitles: tuple[str, ...] = ()  # codec per subtitle track


def fit(width: int, height: int) -> tuple[int, int]:
    """The size within MAX_WIDTH × MAX_HEIGHT keeping the shape, even numbers; a smaller
    picture keeps its own."""
    if width <= MAX_WIDTH and height <= MAX_HEIGHT:
        return width - width % 2, height - height % 2
    scale = min(MAX_WIDTH / width, MAX_HEIGHT / height)
    return max(2, round(width * scale / 2) * 2), max(2, round(height * scale / 2) * 2)


def read_probe(data: dict[str, Any]) -> SourceInfo | None:
    """ffprobe's JSON (`-show_streams -show_format`) → SourceInfo; None without a picture."""
    streams = [s for s in data.get("streams", []) if isinstance(s, dict)]
    video = next(
        (
            s
            for s in streams
            if s.get("codec_type") == "video"
            and not (s.get("disposition") or {}).get("attached_pic")
        ),
        None,
    )
    if video is None:
        return None
    pix_fmt = str(video.get("pix_fmt", ""))
    dolby = next(
        (side for side in video.get("side_data_list", []) or [] if _is_dolby_vision(side)), None
    )
    # A Dolby Vision file without a picture of its own under it (profile 5: compatibility 0).
    dolby_only = dolby is not None and int(dolby.get("dv_bl_signal_compatibility_id", 0) or 0) == 0
    duration = _seconds(data.get("format", {}).get("duration")) or _seconds(video.get("duration"))
    return SourceInfo(
        width=int(video.get("width") or 0),
        height=int(video.get("height") or 0),
        ten_bit="10" in pix_fmt or "p010" in pix_fmt,
        duration_s=duration,
        primaries=_tag(video.get("color_primaries")),
        transfer=_tag(video.get("color_transfer")),
        matrix=_tag(video.get("color_space")),
        dolby_vision_only=dolby_only,
        sounds=tuple(
            (str(s.get("codec_name", "")), int(s.get("channels") or 0))
            for s in streams
            if s.get("codec_type") == "audio"
        ),
        subtitles=tuple(
            str(s.get("codec_name", "")) for s in streams if s.get("codec_type") == "subtitle"
        ),
    )


def _is_dolby_vision(side: Any) -> bool:
    kind = str(side.get("side_data_type", "")).lower() if isinstance(side, dict) else ""
    return "dovi" in kind or "dolby vision" in kind


def _seconds(value: Any) -> float:
    try:
        return max(0.0, float(value))
    except (TypeError, ValueError):
        return 0.0


def _tag(value: Any) -> str:
    text = str(value or "")
    return "" if text in ("unknown", "reserved", "unspecified") else text


def converted_sound(codec: str) -> bool:
    """Whether a sound track becomes E-AC-3 (TrueHD, DTS, FLAC, PCM and whatever else a phone
    may not play); AAC, AC-3, E-AC-3 and the like are copied."""
    return codec not in _KEPT_SOUND


def encoder_args(encoder: Encoder, ten_bit: bool) -> list[str]:
    """The picture's encoder and its settings (~6 Mbit/s, 10 at the peaks)."""
    rate = ["-b:v", VIDEO_RATE, "-maxrate", VIDEO_PEAK, "-bufsize", VIDEO_BUFFER]
    profile = ["-profile:v", "main10" if ten_bit else "main"]
    if encoder == "nvenc":
        return ["-c:v", "hevc_nvenc", "-preset", "p5", "-tune", "hq", "-rc", "vbr", *rate, *profile]
    if encoder == "qsv":  # a peak above the rate: Quick Sync's VBR
        return ["-c:v", "hevc_qsv", "-preset", "slow", *rate, *profile]
    if encoder == "vaapi":
        return ["-c:v", "hevc_vaapi", "-rc_mode", "VBR", *rate, *profile]
    if encoder == "amf":
        return [
            "-c:v", "hevc_amf", "-usage", "transcoding", "-quality", "quality",
            "-rc", "vbr_peak", *rate, *profile,
        ]  # fmt: skip
    return [
        "-c:v", "libx265", "-preset", X265_PRESET, *rate, *profile,
        "-x265-params", "log-level=error",
    ]  # fmt: skip


def ffmpeg_args(
    ffmpeg: Path,
    source: Path,
    target: Path,
    info: SourceInfo,
    *,
    card_decodes: bool = True,
    encoder: Encoder = "nvenc",
    ten_bit: bool | None = None,
) -> list[str]:
    """The conversion (see the module docstring). `card_decodes` False: the processor decodes,
    the card still encodes (only NVIDIA's decodes on the card; the others always on the
    processor). `ten_bit`: the copy's bits (None: the film's own)."""
    ten = info.ten_bit if ten_bit is None else ten_bit
    on_card = card_decodes and encoder == "nvenc" and ten == info.ten_bit
    width, height = fit(info.width, info.height)
    args = [str(ffmpeg), "-hide_banner", "-nostdin", "-y", "-nostats", "-progress", "pipe:1"]
    if on_card:
        args += ["-hwaccel", "cuda", "-hwaccel_output_format", "cuda"]
    args += device_args(encoder)
    args += ["-i", str(source)]
    args += ["-map", "0:v:0", "-map", "0:a?", "-map", "0:s?", "-map", "0:t?"]
    args += ["-map_metadata", "0", "-map_chapters", "0"]
    if on_card:
        args += ["-vf", f"scale_cuda=w={width}:h={height}"]
    else:
        args += ["-vf", f"scale=w={width}:h={height}:flags=lanczos,{_pixels_filter(encoder, ten)}"]
    args += encoder_args(encoder, ten)
    for option, value in (
        ("-color_primaries", info.primaries),
        ("-color_trc", info.transfer),
        ("-colorspace", info.matrix),
    ):
        if value:
            args += [option, value]
    args += ["-c:a", "copy"]
    for index, (codec, channels) in enumerate(info.sounds):
        if converted_sound(codec):
            args += [f"-c:a:{index}", "eac3", f"-b:a:{index}", SOUND_RATE]
            if channels > 6:
                args += [f"-ac:a:{index}", "6"]  # E-AC-3's encoder goes to 5.1
    args += ["-c:s", "copy"]
    for index, codec in enumerate(info.subtitles):
        if codec in _TEXT_SUBTITLES_TO_SRT:
            args += [f"-c:s:{index}", "srt"]
    args += ["-c:t", "copy", "-max_muxing_queue_size", "9999", "-f", "matroska", str(target)]
    return args


def progress_seconds(line: str) -> float | None:
    """How far ffmpeg's `-progress` says it is (an `out_time_us=` line), in seconds."""
    name, _, value = line.strip().partition("=")
    if name not in ("out_time_us", "out_time_ms") or not value.isdigit():
        return None
    return int(value) / 1_000_000  # both are microseconds, whatever the name says


# -- running programs ----------------------------------------------------------------------------

_QUIET = (
    subprocess.CREATE_NO_WINDOW | subprocess.BELOW_NORMAL_PRIORITY_CLASS
    if sys.platform == "win32"
    else 0
)


async def _start(args: Sequence[str]) -> asyncio.subprocess.Process:
    try:
        return await asyncio.create_subprocess_exec(
            *args,
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            creationflags=_QUIET,
        )
    except OSError as exc:
        note_start_error(exc)  # Windows blocking the video tools: not tried again this run
        raise


async def _run(args: Sequence[str], timeout_s: float) -> tuple[int, bytes]:
    """A short run: (exit code, what it printed). -1 when it didn't end in time."""
    process = await _start(args)
    try:
        async with asyncio.timeout(timeout_s):
            out, _ = await process.communicate()
    except TimeoutError:
        with contextlib.suppress(ProcessLookupError):
            process.kill()
        await process.wait()
        return -1, b""
    note_exit(process.returncode)
    return process.returncode or 0, out


async def _convert(
    args: Sequence[str], duration_s: float, on_progress: Callable[[float], None]
) -> int:
    """ffmpeg converting, its `-progress` read as it goes (0..1 to `on_progress`); its exit
    code. Killed when cancelled."""
    process = await _start(args)

    async def drain() -> None:  # what it writes to stderr (paths: never logged)
        assert process.stderr is not None
        while await process.stderr.read(65536):
            pass

    drainer = asyncio.create_task(drain())
    try:
        assert process.stdout is not None
        while line := await process.stdout.readline():
            done = progress_seconds(line.decode("ascii", "replace"))
            if done is not None and duration_s > 0:
                on_progress(min(1.0, done / duration_s))
        await process.wait()
        await drainer
        return process.returncode or 0
    except BaseException:
        with contextlib.suppress(ProcessLookupError):
            process.kill()
        await process.wait()
        drainer.cancel()
        raise


# -- the jobs ------------------------------------------------------------------------------------


class _Failed(Exception):
    def __init__(self, message: str) -> None:
        super().__init__(message)
        self.message = message


@dataclass
class _Job:
    key: str
    state: State = "waiting"
    progress: int = 0
    size: int | None = None
    message: str | None = None
    touched: float = field(default_factory=time.time)
    title: str | None = None  # as a phone named it; never logged
    askers: dict[str, None] = field(default_factory=dict)  # phone ids, in the order they asked
    cancelled: bool = False  # a manager's Cancel: failed, and not listed
    told: set[str] = field(default_factory=set)  # the phones that heard of the cancel
    converting_since: float | None = None
    poster_url: str | None = None  # TMDB's (`poster_finder`)
    poster_asked: float | None = None

    def answer(self) -> dict[str, Any]:
        answer: dict[str, Any] = {"key": self.key, "state": self.state, "progress": self.progress}
        if self.state == "ready" and self.size is not None:
            answer["size"] = self.size
        if self.state == "failed" and self.message:
            answer["message"] = self.message
        if self.state == "waiting" and power.on_battery():
            answer["waits_for_charger"] = True
            answer["message"] = t(WAITS_FOR_CHARGER_TEXT)
        return answer


Run = Callable[[Sequence[str], float], Awaitable[tuple[int, bytes]]]
Convert = Callable[[Sequence[str], float, Callable[[float], None]], Awaitable[int]]
LocalSource = Callable[[str], Awaitable[Path | None]]
Poster = Callable[[str], Awaitable[str | None]]


class Sends(Protocol):
    """Send to phone as the list and Cancel see it (sends.py)."""

    def phone_names(self) -> dict[str, str]: ...

    def copy_orders(self, key: str) -> list[tuple[str, str]]: ...

    async def withdraw_copy(self, key: str) -> None: ...


def _stem(key: str) -> str:
    """A copy's file name without its extension: the key, `:` as `-` (Windows has no `:`)."""
    return key.replace(":", "-")


def poster_finder(
    movie: Callable[[int], Awaitable[Movie]], plex_film: Callable[[str], Awaitable[int | None]]
) -> Poster:
    """A copy's poster by its key: TMDB's for the film's id, which a folder film's key holds and
    Plex's last check stored for a ratingKey (`plex_film`); None when there is none."""

    async def poster(key: str) -> str | None:
        item = parse_item(key)
        tmdb_id = item[1] if item is not None else await plex_film(key)
        if tmdb_id is None:
            return None
        return (await movie(tmdb_id)).poster_url(POSTER_SIZE)

    return poster


def _film_key(key: str) -> str | None:
    """The key a copy of this film is kept under: a Plex ratingKey (digits) as it is, a folder
    library film's video key as the library has it ("movie:0603" is "movie:603"); None for any
    other key (an episode's, a title's, letters)."""
    if _PLEX_FILM_KEY.fullmatch(key):
        return key
    item = canonical_item(key)
    return item if item is not None and item.startswith("movie:") else None


def _logged(key: str) -> str:
    """A key as the log may hold it: a Plex ratingKey (digits) as it is, any other only as the
    text before its first `:` ("movie": a folder film's TMDB id would name it)."""
    return key if _PLEX_FILM_KEY.fullmatch(key) else key.split(":", 1)[0]


def _key_of(stem: str) -> str:
    """The key of a copy's file name (keys never hold `-`)."""
    return stem.replace("-", ":")


class PhoneCopies:
    def __init__(
        self,
        plex: PlexService,
        folder: Path,
        tools: Path,
        *,
        run: Run = _run,
        convert: Convert = _convert,
        clock: Callable[[], float] = time.time,
        free_space: Callable[[Path], int] = lambda path: shutil.disk_usage(path).free,
        local_source: LocalSource | None = None,
        missing_text: Callable[[], str] | None = None,
        poster: Poster | None = None,
    ) -> None:
        """`folder`: where the copies go (local data). `tools`: ffmpeg's bin folder.
        `local_source(key)`: the PC's own file of a folder library film (a video key) that is
        there now, None when there is none (None: no folder library). `missing_text()`: what
        the phone hears while the video tools aren't there (`MediaTools.missing_text`).
        `poster(key)`: the picture the list shows (`poster_finder`). The rest: for tests."""
        self._plex = plex
        self._folder = folder
        self._ffmpeg = tools / FFMPEG
        self._ffprobe = tools / FFPROBE
        self._run = run
        self._convert = convert
        self._clock = clock
        self._free_space = free_space
        self._local_source = local_source
        self._jobs: dict[str, _Job] = {}
        self._queue: asyncio.Queue[str] = asyncio.Queue()
        self._current: tuple[str, asyncio.Task[None]] | None = None
        self._worker: asyncio.Task[None] | None = None
        self._encoder: Encoder | None = None  # the first that works (None: none, or not tried)
        self._ten_bit_encoder: Encoder | None = None  # the first that does 10 bits
        self._missing_text = missing_text
        self._started = False
        self._sends: Sends | None = None
        self._poster = poster
        self._looking: set[asyncio.Task[None]] = set()  # posters being looked up

    def use_sends(self, sends: Sends) -> None:
        """Send to phone, for the list's phones and titles and what Cancel withdraws."""
        self._sends = sends

    @property
    def available(self) -> bool:
        """ffmpeg is there and something encodes (`start` tried it)."""
        return self._encoder is not None and self._tools_there()

    @property
    def encoder(self) -> Encoder | None:
        """The encoder the copies use (None: none works, or not tried yet)."""
        return self._encoder

    def _tools_there(self) -> bool:
        """ffmpeg and ffprobe are there, and Windows doesn't block them (then `missing_text`
        says so)."""
        return not blocked() and self._ffmpeg.is_file() and self._ffprobe.is_file()

    def routes(self) -> dict[tuple[str, str], Route]:
        return {
            ("GET", "/v1/phone-copies"): manager_only(self._list),
            ("POST", "/v1/phone-copies"): self._ask,
            ("GET", "/v1/phone-copies/{key}"): self._status,
            ("GET", "/v1/phone-copies/{key}/file"): self._file,
            ("DELETE", "/v1/phone-copies/{key}"): self._drop,
        }

    # -- starting and stopping -----------------------------------------------------------------

    async def start(self) -> None:
        """Once the phone connection runs: the copies left from before, the card tried, the
        worker started. Never raises."""
        if self._started:
            return
        self._started = True
        try:
            await asyncio.to_thread(self._folder.mkdir, parents=True, exist_ok=True)
            await self._pick_up()
            await self._probe()
        except Exception as exc:
            log.warning("Phone-sized copies can't start (%s)", type(exc).__name__)
            self._encoder = self._ten_bit_encoder = None
        self._say_what_works()
        self._worker = asyncio.create_task(self._work(), name="phone-copies")

    async def aclose(self) -> None:
        """AirGrabber closes: the job running stops (ffmpeg killed); its files go next time."""
        tasks = [task for task in (self._worker,) if task is not None]
        if self._current is not None:
            tasks.append(self._current[1])
        tasks.extend(self._looking)
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)

    async def tools_arrived(self) -> bool:
        """The video tools came after the start (app/services/media_tools.py): the encoders
        tried now. True when copies became possible."""
        if not self._started or self.available:
            return False
        try:
            await self._probe()
        except Exception as exc:
            log.warning("Phone-sized copies: trying the encoders failed (%s)", type(exc).__name__)
            return False
        self._say_what_works()
        return self.available

    def _say_what_works(self) -> None:
        if self.available:
            log.info(
                "Phone-sized copies: possible (%s; 10-bit: %s)",
                self._encoder,
                self._ten_bit_encoder or "none",
            )
        else:
            log.info("Phone-sized copies: not possible here")

    async def _probe(self) -> None:
        """The first of ENCODERS that makes a tiny black picture, and the first from it on that
        makes one at 10 bits."""
        self._encoder = self._ten_bit_encoder = None
        if not self._tools_there():
            return
        for encoder in ENCODERS:
            if self._encoder is None:
                if not await self._encodes(encoder, ten_bit=False):
                    continue
                self._encoder = encoder
            if await self._encodes(encoder, ten_bit=True):
                self._ten_bit_encoder = encoder
                return

    async def _encodes(self, encoder: Encoder, *, ten_bit: bool) -> bool:
        code, _ = await self._run(
            [
                str(self._ffmpeg), "-hide_banner", "-nostdin", *device_args(encoder), "-f", "lavfi",
                "-i", "color=c=black:s=256x144:d=0.2", "-vf", _pixels_filter(encoder, ten_bit),
                *encoder_args(encoder, ten_bit), "-f", "null", "-",
            ],
            PROBE_TIMEOUT_S,
        )  # fmt: skip
        return code == 0

    async def _pick_up(self) -> None:
        """Finished copies from before are ready again; half-made files go."""
        for path in await asyncio.to_thread(lambda: list(self._folder.iterdir())):
            name = path.name
            stem, _, rest = name.partition(".")
            key = _key_of(stem)
            if rest == "mkv" and _film_key(key) == key:
                stat = path.stat()
                self._jobs[key] = _Job(
                    key, "ready", 100, size=stat.st_size, touched=stat.st_mtime
                )
            elif rest == "cancelled" and _film_key(key) == key:
                self._jobs[key] = self._cancelled_job(key, path.stat().st_mtime)
            else:
                with contextlib.suppress(OSError):
                    await asyncio.to_thread(path.unlink)
        await self._clean()

    # -- the PC's side (Send to phone) -----------------------------------------------------------

    def make(self, key: str) -> bool:
        """Start a copy of this film (a Plex ratingKey or a folder film's video key) unless there
        is one: False when this PC can't (`available`) or the key is no film's. One cancelled
        before is started anew."""
        film = _film_key(key)
        old = self._jobs.get(film) if film is not None else None
        if old is not None and old.cancelled and self.available:
            self._uncancel(old.key)
        return self._want(key) is not None

    def state_of(self, key: str) -> tuple[State, int, str | None] | None:
        """A copy's state, its progress (0-100) and, failed, why; None when there's none."""
        film = _film_key(key)
        job = self._jobs.get(film) if film is not None else None
        return None if job is None else (job.state, job.progress, job.message)

    def working_on(self, keys: Collection[str]) -> bool:
        """A copy of one of these videos (a Plex ratingKey, `plex:<ratingKey>` or a folder film's item key) is
        being fetched or converted now, so its file is open: "Move to …" leaves it be."""
        films = {film for film in map(_film_key, (k.removeprefix("plex:") for k in keys)) if film is not None}
        return any(
            job.state in ("fetching", "converting") and job.key in films for job in self._jobs.values()
        )

    def waits_for_charger(self, key: str) -> bool:
        """This film's copy isn't started and won't be while the PC runs on its battery."""
        found = self.state_of(key)
        return found is not None and found[0] == "waiting" and power.on_battery()

    async def drop(self, key: str) -> None:
        """No longer wanted: stopped when it is being made, its files gone."""
        film = _film_key(key)
        if film is not None:
            await self._forget(film)

    async def cancel(self, key: str) -> None:
        """A manager's Cancel: stopped when it is being made, its files gone, and a failed job
        left that says so (see the module docstring). Nothing to cancel: nothing happens."""
        film = _film_key(key)
        job = self._jobs.get(film) if film is not None else None
        if film is None or job is None or job.cancelled:
            return
        # In place before anything is awaited, so the phone's next ask makes no new copy.
        left = self._jobs[film] = self._cancelled_job(film, self._clock())
        await self._stop(film)
        await asyncio.to_thread(self._remove_files, film)
        if self._jobs.get(film) is left:
            with contextlib.suppress(OSError):
                await asyncio.to_thread(self._marker(film).touch)
        log.info("Phone-sized copy %s cancelled on the PC", _logged(film))

    def _cancelled_job(self, key: str, touched: float) -> _Job:
        return _Job(
            key, "failed", message=t(CANCELLED_TEXT), cancelled=True, touched=touched
        )

    def _uncancel(self, key: str) -> None:
        del self._jobs[key]
        with contextlib.suppress(OSError):
            self._marker(key).unlink()

    def _want(self, wanted: str) -> _Job | None:
        key = _film_key(wanted)
        if key is None:
            return None
        job = self._jobs.get(key)
        if job is None:
            if not self.available:
                return None
            job = self._jobs[key] = _Job(key, touched=self._clock())
            self._queue.put_nowait(key)
            log.info(
                "Phone-sized copy %s asked for (%d waiting)", _logged(key), self._queue.qsize()
            )
        job.touched = self._clock()
        return job

    # -- the phone's requests ------------------------------------------------------------------

    async def _ask(self, request: Request) -> Reply:
        key, kind, title = (request.body.get(name) for name in ("key", "kind", "title"))
        if not isinstance(key, str) or _film_key(key) is None or kind != "movie":
            return bad_request()  # only a film's: a Plex ratingKey or "movie:<tmdb>"
        if title is not None and (not isinstance(title, str) or len(title) > 300):
            return bad_request()
        phone_id = request.phone.id if request.phone is not None else ""
        film = _film_key(key)
        old = self._jobs.get(film) if film is not None else None
        if old is not None and old.cancelled:
            if phone_id in old.told and self.available:  # heard it: taken along once more
                self._uncancel(old.key)
            else:
                old.told.add(phone_id)
        job = self._want(key)
        if job is None:
            if not self._tools_there():  # on their way (or tried again later)
                missing = self._missing_text
                text = missing() if missing is not None else t(TOOLS_COMING_TEXT)
                return error_reply(409, "failed", text)
            return error_reply(409, "failed", t(NOT_POSSIBLE_TEXT))
        if phone_id:
            job.askers[phone_id] = None
        if title:
            job.title = " ".join(title.split())[:MAX_TITLE] or job.title
        return Reply(200, job.answer())

    async def _list(self, request: Request) -> Reply:
        """The copies for the desktop app, the first asked first (a cancelled one isn't)."""
        names = self._sends.phone_names() if self._sends is not None else {}
        jobs = [job for job in self._jobs.values() if not job.cancelled]
        await self._find_posters(jobs)
        return Reply(200, {"copies": [self._row(job, names) for job in jobs]})

    def _row(self, job: _Job, names: dict[str, str]) -> dict[str, Any]:
        orders = self._sends.copy_orders(job.key) if self._sends is not None else []
        wanted = dict.fromkeys([*(phone for phone, _ in orders), *job.askers])
        answer = job.answer()
        row: dict[str, Any] = {
            "key": job.key,
            "title": job.title or next((title for _, title in orders if title), None),
            "poster_url": job.poster_url,
            "phones": [names[phone] for phone in wanted if phone in names],
            "state": job.state,
            "progress": job.progress,
            "size": answer.get("size"),
            "message": answer.get("message"),
            "seconds_left": self._seconds_left(job),
        }
        if answer.get("waits_for_charger"):
            row["waits_for_charger"] = True
        return row

    async def _find_posters(self, jobs: Sequence[_Job]) -> None:
        """The posters not known yet looked up, waited for at most POSTER_WAIT_S: a slow
        answer comes with a later list."""
        poster = self._poster
        if poster is None:
            return
        now = self._clock()
        for job in jobs:
            due = job.poster_asked is None or now - job.poster_asked >= POSTER_AGAIN_S
            if job.poster_url is None and due:
                job.poster_asked = now
                task = asyncio.create_task(
                    self._look_up_poster(poster, job), name="phone-copy-poster"
                )
                self._looking.add(task)
                task.add_done_callback(self._looking.discard)
        if self._looking:
            await asyncio.wait(self._looking, timeout=POSTER_WAIT_S)

    async def _look_up_poster(self, poster: Poster, job: _Job) -> None:
        try:
            job.poster_url = await poster(job.key)
        except Exception as exc:  # TMDB's words can name the film: its kind only
            log.info("Phone-sized copy %s: no poster (%s)", _logged(job.key), type(exc).__name__)

    def _seconds_left(self, job: _Job) -> int | None:
        """How long the converting still takes, going by how it went so far."""
        if job.state != "converting" or job.converting_since is None:
            return None
        share = (job.progress - FETCH_SHARE) / (100 - FETCH_SHARE)
        spent = self._clock() - job.converting_since
        if share < LEFT_AFTER_SHARE or spent < LEFT_AFTER_S:
            return None
        return round(spent * (1 - share) / share)

    async def _status(self, request: Request) -> Reply:
        job = self._job(request)
        if job is None:
            return _unknown()
        job.touched = self._clock()
        return Reply(200, job.answer())

    async def _file(self, request: Request) -> Reply | FileReply:
        job = self._job(request)
        if job is None:
            return _unknown()
        job.touched = self._clock()
        if job.state != "ready":
            return error_reply(
                409, "failed", t("The phone-sized copy isn't ready yet, so wait a moment.")
            )
        try:
            reply = await asyncio.to_thread(file_range, self._copy(job.key), COPY_TYPE, request.headers)
        except OSError:
            return _unknown()
        if reply is None:
            return error_reply(416, "bad_request", t("That part of the copy doesn't exist."))
        return reply

    async def _drop(self, request: Request) -> Reply:
        film = _film_key(request.query.get("key", ""))
        if request.query.get("cancel") == "1":  # the desktop app's Cancel, not the phone's own
            if request.phone is None or not request.phone.manager:
                return not_manager()
            if film is not None:
                await self.cancel(film)
                if self._sends is not None:
                    await self._sends.withdraw_copy(film)
        elif film is not None:
            await self._forget(film)
        return Reply(204, {})

    def _job(self, request: Request) -> _Job | None:
        film = _film_key(request.query.get("key", ""))
        return self._jobs.get(film) if film is not None else None

    async def _forget(self, key: str) -> None:
        """The job gone (stopped when it runs) and its files with it."""
        if self._jobs.pop(key, None) is None:
            return
        await self._stop(key)
        await asyncio.to_thread(self._remove_files, key)
        log.info("Phone-sized copy %s dropped", _logged(key))

    async def _stop(self, key: str) -> None:
        """The conversion running for `key`, if it is this one's, stopped."""
        current = self._current
        if current is not None and current[0] == key:
            current[1].cancel()
            await asyncio.gather(current[1], return_exceptions=True)

    # -- the work ------------------------------------------------------------------------------

    def _copy(self, key: str) -> Path:
        return self._folder / f"{_stem(key)}.mkv"

    def _marker(self, key: str) -> Path:
        """The empty file that keeps a cancel over a restart."""
        return self._folder / f"{_stem(key)}.cancelled"

    def _remove_files(self, key: str) -> None:
        stem = _stem(key)
        for name in (f"{stem}.mkv", f"{stem}.mkv.part", f"{stem}.source", f"{stem}.cancelled"):
            with contextlib.suppress(OSError):
                (self._folder / name).unlink()

    async def _work(self) -> None:
        cleaned = self._clock()
        while True:
            try:
                async with asyncio.timeout(CLEAN_EVERY_S):
                    key = await self._queue.get()
            except TimeoutError:
                await self._clean()
                cleaned = self._clock()
                continue
            if self._clock() - cleaned > CLEAN_EVERY_S:
                await self._clean()
                cleaned = self._clock()
            job = self._jobs.get(key)
            if job is None or job.state != "waiting":
                continue  # dropped meanwhile
            await power.wait_for_mains()  # encoding is heavy; one already running finishes
            if self._jobs.get(key) is not job or job.state != "waiting":
                continue  # dropped while it waited for the charger
            task = asyncio.create_task(self._make(job), name="phone-copy")
            self._current = (key, task)
            try:
                await asyncio.gather(task, return_exceptions=True)
            finally:
                self._current = None

    async def _make(self, job: _Job) -> None:
        started = time.monotonic()
        try:
            await self._fetch_and_convert(job)
        except _Failed as failed:
            await asyncio.to_thread(self._remove_files, job.key)  # gone before it says failed
            job.state, job.message = "failed", failed.message
            return
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            log.error("Phone-sized copy %s failed: %s", _logged(job.key), type(exc).__name__)
            await asyncio.to_thread(self._remove_files, job.key)
            job.state, job.message = "failed", t(CONVERT_FAILED_TEXT)
            return
        log.info(
            "Phone-sized copy %s ready: %.1f GB in %.0f min",
            _logged(job.key),
            (job.size or 0) / 1024**3,
            (time.monotonic() - started) / 60,
        )

    async def _fetch_and_convert(self, job: _Job) -> None:
        from app.services.plex import PlexError

        if parse_item(job.key) is not None:
            await self._convert_own(job)
            return
        job.state, job.progress, job.touched = "fetching", 0, self._clock()
        try:
            film = await self._plex.film_file(job.key)
        except PlexError as exc:
            log.info(
                "Phone-sized copy %s: Plex didn't say (%s)", _logged(job.key), type(exc).__name__
            )
            raise _Failed(t(FETCH_FAILED_TEXT)) from None
        if film is None:
            raise _Failed(t(NOT_THERE_TEXT))
        if 0 < film.height <= MAX_HEIGHT:
            raise _Failed(t(SMALL_ALREADY_TEXT))
        room = film.size + int(film.duration_s * OUT_BYTES_PER_S) + DISK_MARGIN
        if self._free_space(self._folder) < room:
            log.info("Phone-sized copy %s: not enough free space", _logged(job.key))
            raise _Failed(t(NO_ROOM_TEXT))
        source = self._folder / f"{_stem(job.key)}.source"
        await self._fetch(job, film, source)
        info = await self._read_source(source)
        if info is None:
            raise _Failed(t(CONVERT_FAILED_TEXT))
        if info.dolby_vision_only:
            raise _Failed(t(DOLBY_VISION_TEXT))
        await self._converted(job, source, info, info.duration_s or film.duration_s)
        await asyncio.to_thread(source.unlink)
        await self._ready(job)

    async def _convert_own(self, job: _Job) -> None:
        """A folder library film: converted straight from the PC's own file (left as it is)."""
        job.state, job.progress, job.touched = "converting", FETCH_SHARE, self._clock()
        source = await self._local_source(job.key) if self._local_source is not None else None
        if source is None:
            log.info("Phone-sized copy %s: no copy in the folders can be reached", _logged(job.key))
            raise _Failed(t(NOT_THERE_TEXT_FOLDERS))
        info = await self._read_source(source)
        if info is None:
            raise _Failed(t(CONVERT_FAILED_TEXT))
        if 0 < info.height <= MAX_HEIGHT:
            raise _Failed(t(SMALL_ALREADY_TEXT))
        if info.dolby_vision_only:
            raise _Failed(t(DOLBY_VISION_TEXT))
        room = int(info.duration_s * OUT_BYTES_PER_S) + DISK_MARGIN
        if self._free_space(self._folder) < room:
            log.info("Phone-sized copy %s: not enough free space", _logged(job.key))
            raise _Failed(t(NO_ROOM_TEXT))
        await self._converted(job, source, info, info.duration_s)
        await self._ready(job)

    def _attempts(self, source: Path, part: Path, info: SourceInfo) -> list[list[str]]:
        """The conversions to try in turn: NVIDIA's with the card decoding, then with the
        processor decoding; a card's encoder, then the processor's."""
        encoder = (self._ten_bit_encoder if info.ten_bit else None) or self._encoder or PROCESSOR
        ten_bit = info.ten_bit and self._ten_bit_encoder is not None
        attempts = [ffmpeg_args(self._ffmpeg, source, part, info, encoder=encoder, ten_bit=ten_bit)]
        if encoder == "nvenc" and ten_bit == info.ten_bit:
            attempts.append(
                ffmpeg_args(
                    self._ffmpeg, source, part, info, encoder=encoder, ten_bit=ten_bit,
                    card_decodes=False,
                )
            )  # fmt: skip
        if encoder != PROCESSOR:
            attempts.append(ffmpeg_args(self._ffmpeg, source, part, info, encoder=PROCESSOR))
        return attempts

    async def _converted(self, job: _Job, source: Path, info: SourceInfo, duration: float) -> None:
        """`source` converted into the job's copy, not ready yet (`_attempts` in turn)."""
        job.state, job.progress = "converting", FETCH_SHARE
        part = self._folder / f"{_stem(job.key)}.mkv.part"

        def converted(share: float) -> None:
            job.progress = FETCH_SHARE + round(share * (100 - FETCH_SHARE))

        code = 0
        for tried, args in enumerate(self._attempts(source, part, info)):
            if tried:
                log.info(
                    "Phone-sized copy %s: conversion %d failed (%d); again another way",
                    _logged(job.key),
                    tried,
                    code,
                )
                job.progress = FETCH_SHARE
            job.converting_since = self._clock()
            code = await self._convert(args, duration, converted)
            if code == 0:
                break
        if code != 0:
            log.warning("Phone-sized copy %s: ffmpeg ended with %d", _logged(job.key), code)
            raise _Failed(t(CONVERT_FAILED_TEXT))
        await asyncio.to_thread(os.replace, part, self._copy(job.key))

    async def _ready(self, job: _Job) -> None:
        job.size = (await asyncio.to_thread(self._copy(job.key).stat)).st_size
        job.state, job.progress, job.touched = "ready", 100, self._clock()

    async def _fetch(self, job: _Job, film: PlexFilmFile, source: Path) -> None:
        from app.services.plex import PlexError

        got = 0
        out = await asyncio.to_thread(source.open, "wb")
        try:

            async def write(piece: bytes) -> None:
                nonlocal got
                await asyncio.to_thread(out.write, piece)
                got += len(piece)
                job.progress = min(FETCH_SHARE, FETCH_SHARE * got // max(1, film.size))

            await self._plex.fetch_film(film, write)
        except PlexError as exc:
            log.info(
                "Phone-sized copy %s: fetching failed (%s)", _logged(job.key), type(exc).__name__
            )
            raise _Failed(t(FETCH_FAILED_TEXT)) from None
        finally:
            await asyncio.to_thread(out.close)
        if got < film.size:
            log.info("Phone-sized copy %s: the file came short", _logged(job.key))
            raise _Failed(t(FETCH_FAILED_TEXT))
        job.progress = FETCH_SHARE

    async def _read_source(self, source: Path) -> SourceInfo | None:
        code, out = await self._run(
            [
                str(self._ffprobe), "-v", "error", "-print_format", "json",
                "-show_streams", "-show_format", str(source),
            ],
            PROBE_TIMEOUT_S * 4,
        )  # fmt: skip
        if code != 0:
            return None
        try:
            data = json.loads(out)
        except ValueError:
            return None
        return read_probe(data) if isinstance(data, dict) else None

    async def _clean(self) -> None:
        """Copies untouched for STALE_DAYS go (not the one being made)."""
        limit = self._clock() - STALE_DAYS * 86400
        running = self._current[0] if self._current is not None else None
        for key, job in list(self._jobs.items()):
            if job.touched < limit and key != running:
                log.info(
                    "Phone-sized copy %s untouched for %d days: removed", _logged(key), STALE_DAYS
                )
                await self._forget(key)


def _unknown() -> Reply:
    return error_reply(
        404, "not_found", t("AirGrabber has no phone-sized copy of that film, so ask for it again.")
    )
