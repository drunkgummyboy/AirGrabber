"""Who's who when you pause (`GET /v1/play/{key}/who`, hello's `whos_who`; contract docs/companion/
2026-12-29-whos-who-contract.md, owner 2026-12-29 "Who's who and on your phone").

Nobody shares who is on screen, so the answer is who was *mentioned*: a film's cast (an episode's own regulars
and guests, at most MOST_PEOPLE, billing order) and the times each character's name is said in the subtitles
(`whos_names.py`; the apps put the people in order by their own position, so one answer serves the whole film
and a mention after the position is never used). Where the lines come from, in this order: a full text
subtitle beside the video (any language, `sidecars`, never one with only the foreign lines), else a text track
inside it (never one flagged forced, never a picture one).

Inside: the video tools' ffmpeg reads that one track in the background, in *stretches*: a stretch starts LEAD_MS
before a position and runs on (`-readrate` limited, `read_rate`: a film's own bitrate times a few, so a NAS's line is
never filled and playing never suffers), one at a time, a subprocess of the loop (no thread). Whenever an app that
says `whos-who` starts a video (`/v1/play/{key}`, from `PhonePlay`), reports on it (progress) or asks about it
(`/who`), and the position isn't covered (`_covered`) by a stretch, the old reading ends and a new stretch starts
from LEAD_MS before the position; what was read before is kept (cues sorted, no doubles). Covered means: inside a
stretch that stopped, anywhere after the start of one that was read to the end of the file (the credits start no
loop), or no more than LEAD_MS + CATCH_UP_MS past the edge of one still reading (its edge: the last line heard, or
where the clock says it has got to at its rate). A reading ends with a `stopped` progress, IDLE_S of nobody asking,
another video, or quitting (`aclose`). A file with no text track is looked at once; a reading that fails (ffmpeg's
exit, or not starting) is tried again only after RETRY_S; a missing ffmpeg is looked for again at the next start.
`heard_to_ms` is the end of the stretch the position is in, `ready: false` while that one is still reading. Nothing
is ever read unless the request says `X-Companion-Can: whos-who` (`knows_whos_who`); a request that doesn't gets what
is beside the video or already read, or nothing, and never uses up the chance of an app that does ask.

Kept: the people, mentions and lines of the last KEPT_VIDEOS videos, in memory only (no file, no migration).
The cast of a title is kept an hour (a failure one minute). The TV app's own playing is noted too
(`now_playing.py`'s app notes, from its progress reports) so a phone can offer its page.

Logs give counts and kinds: never a title, name, line, key, path or ffmpeg's own words.
"""

from __future__ import annotations

import asyncio
import bisect
import contextlib
import logging
import time
from collections import OrderedDict
from collections.abc import Awaitable, Callable, Hashable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, NamedTuple, Protocol

from app.language_codes import base_language
from app.models.domain import CastMember
from app.services.folder_library.sidecars import Sidecar, subtitle_text
from app.services.phone.coming_up import safe_poster
from app.services.phone.server import Handler, Reply, Request, bad_request, knows_whos_who
from app.services.phone.whos_names import Character, Cue, find_mentions, parse_cues

log = logging.getLogger(__name__)

LEAD_MS = 5 * 60_000  # the reading starts this long before the position ("a few minutes before")
IDLE_S = 15 * 60.0  # nobody asked or reported for this long: the reading ends
CATCH_UP_MS = 60_000  # a skip this far past what a reading will have caught up with is left to it
BEHIND_MS = 30_000  # a position this far before a stretch's start is still in it
RETRY_S = 10 * 60.0  # a reading that failed isn't tried again sooner
KEPT_VIDEOS = 4
MOST_PEOPLE = 20
MOST_LINES = 6000
LINE_LONGEST = 240
MOST_FILE_BYTES = 2_000_000  # a subtitle file's size cap
FILE_TIMEOUT_S = 6.0
CAST_KEPT_S = 3600.0
CAST_FAILED_S = 60.0
# What the reading may take from the NAS's line, in bits a second: the rate is this over the film's own bitrate.
READ_BUDGET_BIT_S = 48_000_000.0  # about 6 MB/s: see the measurement noted in the report (2026-12-29)
MIN_RATE = 1.25
MAX_RATE = 8.0
_TEXT = frozenset({"subrip", "srt", "ass", "ssa", "webvtt", "mov_text", "text"})
_NOT_ALL = frozenset({"forced", "signs", "songs", "commentary"})

# What PhonePlay says of the video asked about (`PhonePlay.who_context`).
Resolve = Callable[[Request], Awaitable["WhoContext | Reply"]]
CastOf = Callable[[str, int, int | None, int | None], Awaitable[Sequence[CastMember]]]
SidecarsOf = Callable[[Path], Awaitable[list[Sidecar]]]
Probe = Callable[[Path], Awaitable[dict[str, Any] | None]]
ReadFile = Callable[[Path], Awaitable[bytes | None]]


class WhoContext(NamedTuple):
    key: str  # the video's key as the apps know it
    kind: str  # "movie" | "episode"
    title: str
    tmdb_id: int | None  # a film's, or an episode's show's
    season: int | None
    episode: int | None
    path: Path | None  # the file on this PC, when there is one
    duration_ms: int | None


class Process(Protocol):
    @property
    def stdout(self) -> asyncio.StreamReader | None: ...

    @property
    def returncode(self) -> int | None: ...

    def kill(self) -> None: ...

    async def wait(self) -> int: ...


Start = Callable[[Sequence[str]], Awaitable[Process]]


async def _start(args: Sequence[str]) -> Process:
    import subprocess
    import sys

    flags = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0
    return await asyncio.create_subprocess_exec(
        *args,
        stdin=asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.DEVNULL,
        creationflags=flags,
    )


async def _read_file(path: Path) -> bytes | None:
    def read() -> bytes | None:
        if path.stat().st_size > MOST_FILE_BYTES:
            return None
        return path.read_bytes()

    try:
        async with asyncio.timeout(FILE_TIMEOUT_S):
            return await asyncio.to_thread(read)
    except (OSError, TimeoutError):
        return None


def read_rate(bitrate_bps: float | None) -> float:
    """How many times faster than playing the film is read: its own rate times this stays under
    READ_BUDGET_BIT_S, between MIN_RATE and MAX_RATE (an unknown bitrate: MIN_RATE times two)."""
    if not bitrate_bps or bitrate_bps <= 0:
        return MIN_RATE * 2
    return max(MIN_RATE, min(MAX_RATE, READ_BUDGET_BIT_S / bitrate_bps))


def choose_track(
    streams: Sequence[dict[str, Any]], languages: Sequence[str]
) -> int | None:
    """The stream index of the text subtitle track to read: not a picture, not forced (a flag or its name), the
    first of `languages` the file has, else the first. None when there is none."""
    found: list[tuple[int, str]] = []
    for stream in streams:
        if stream.get("codec_type") != "subtitle" or str(stream.get("codec_name", "")).lower() not in _TEXT:
            continue
        index = stream.get("index")
        if not isinstance(index, int) or isinstance(index, bool):
            continue
        raw_tags, raw_disposition = stream.get("tags"), stream.get("disposition")
        tags: dict[str, Any] = raw_tags if isinstance(raw_tags, dict) else {}
        disposition: dict[str, Any] = raw_disposition if isinstance(raw_disposition, dict) else {}
        title = str(tags.get("title", "")).casefold()
        if disposition.get("forced") == 1 or any(word in title for word in _NOT_ALL):
            continue
        found.append((index, base_language(str(tags.get("language", "")))))
    for wanted in languages:
        for index, language in found:
            if language == wanted:
                return index
    return found[0][0] if found else None


def bitrate_of(data: dict[str, Any]) -> float | None:
    """The file's average bits per second from ffprobe's `format` (size over duration)."""
    form = data.get("format")
    if not isinstance(form, dict):
        return None
    try:
        size = float(form["size"])
        seconds = float(form["duration"])
    except (KeyError, TypeError, ValueError):
        return None
    return size * 8 / seconds if seconds > 0 and size > 0 else None


@dataclass(slots=True)
class _Stretch:
    """One reading of the text track: from `start_ms` on, up to the last line heard (`heard_to`)."""

    start_ms: int
    rate: float
    started_at: float  # the clock when it began
    heard_to: int = 0
    state: str = "reading"  # "reading" | "stopped" (ended before the file did) | "done" (to the end) | "failed"


@dataclass(slots=True)
class _Video:
    context: WhoContext
    people: list[CastMember] | None = None
    cues: list[Cue] = field(default_factory=list)
    cue_set: set[Cue] = field(default_factory=set)
    beside: bool = False  # the lines come from a file beside the video
    beside_looked: bool = False
    stretches: list[_Stretch] = field(default_factory=list)
    active: _Stretch | None = None
    plan: tuple[int, float] | None = None  # the text track to read and the rate to read it at
    no_track: bool = False  # the file has no text track worth reading: never asked again
    retry_at: float = 0.0  # a failed reading is tried again after this
    position_ms: int = 0
    stopped: bool = False  # the app said it stopped: nobody is watching until it starts or reports again
    seen: float = 0.0  # when anybody last asked about it or reported it
    task: asyncio.Task[None] | None = None
    process: Process | None = None
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)


class WhosWho:
    def __init__(
        self,
        resolve: Resolve,
        cast_of: CastOf,
        sidecars_of: SidecarsOf,
        probe: Probe,
        ffmpeg: Callable[[], Path | None],
        languages: Callable[[], Sequence[str]],
        *,
        start: Start = _start,
        read_file: ReadFile = _read_file,
        clock: Callable[[], float] = time.monotonic,
        apps: Any = None,
    ) -> None:
        """`resolve`: PhonePlay's `who_context`. `cast_of(kind, tmdb_id, season, episode)`: TMDB's cast.
        `sidecars_of(path)`: the subtitle files beside a video (judged). `probe(path)`: ffprobe's JSON.
        `ffmpeg()`: the video tools' ffmpeg, None while it isn't there. `languages()`: what the person
        understands, English first. `apps`: now_playing.py's `NowPlaying`, told what a TV app plays."""
        self._resolve = resolve
        self._cast_of = cast_of
        self._sidecars_of = sidecars_of
        self._probe = probe
        self._ffmpeg = ffmpeg
        self._languages = languages
        self._start = start
        self._read_file = read_file
        self._clock = clock
        self._apps = apps
        self._videos: OrderedDict[str, _Video] = OrderedDict()
        self._casts: dict[tuple[str, int, int | None, int | None], tuple[float, list[CastMember] | None]] = {}
        self._starting: set[asyncio.Task[None]] = set()  # the starts on their way (never waited for)

    def routes(self) -> dict[tuple[str, str], Handler]:
        return {("GET", "/v1/play/{key}/who"): self._who}

    # -- the route ---------------------------------------------------------------------------------

    async def _who(self, request: Request) -> Reply:
        found = await self._resolve(request)
        if isinstance(found, Reply):
            return found
        video = self._video(found)
        asked = request.query.get("position_ms")
        if asked:
            position = _position(asked)
            if position is None:
                return bad_request()
            video.position_ms = position
        video.seen = self._clock()
        await self._prepare(video, knows_whos_who(request) and not video.stopped)
        lines = request.query.get("lines") == "1"
        # Off the loop: a long subtitle with a big cast takes a while. The lines may grow meanwhile: a copy.
        mentions = await asyncio.to_thread(find_mentions, tuple(video.cues), self._characters(video))
        body = self._answer(video, lines, mentions)
        log.info(
            "Who's who: %d people, %d mentioned, %d lines (%s)",
            len(body["people"]),
            sum(1 for one in body["people"] if one["mentioned_ms"]),
            len(video.cues),
            body["from"] or "none",
        )
        return Reply(200, body)

    def _where(self, video: _Video) -> tuple[str | None, int, bool]:
        """Where the lines come from, how far they reach at the position, and whether more will come for it."""
        if video.beside:
            return "beside", max((cue.at_ms for cue in video.cues), default=0), True
        if not video.stretches:
            return None, 0, True
        now = self._clock()
        position = video.position_ms
        inside = [one for one in video.stretches if self._covers(one, position, now)]
        if not inside:
            return "inside", 0, True
        best = max(inside, key=lambda one: one.heard_to)
        reading = any(one.state == "reading" for one in inside)
        return "inside", max(best.heard_to, best.start_ms), not reading

    @staticmethod
    def _characters(video: _Video) -> list[Character]:
        return [Character(member.id if member.id is not None else index, member.character)
                for index, member in enumerate(video.people or [])]

    def _answer(self, video: _Video, lines: bool, mentions: Mapping[Hashable, list[int]]) -> dict[str, Any]:
        people = video.people or []
        source, heard_to, ready = self._where(video)
        body: dict[str, Any] = {
            "people": [
                {
                    "id": member.id,
                    "name": member.name,
                    "character": member.character,
                    "photo_url": safe_poster(member.photo_url()),
                    "mentioned_ms": mentions.get(member.id if member.id is not None else index, []),
                }
                for index, member in enumerate(people)
            ],
            "heard_to_ms": heard_to,
            "from": source,
            "ready": ready,
        }
        if lines:
            body["lines"] = [
                {"at_ms": cue.at_ms, "text": cue.text[:LINE_LONGEST]} for cue in video.cues[:MOST_LINES]
            ]
        return body

    # -- the videos kept ---------------------------------------------------------------------------

    def _video(self, context: WhoContext) -> _Video:
        video = self._videos.get(context.key)
        if video is None:
            video = _Video(context, seen=self._clock())
            self._videos[context.key] = video
        else:
            video.context = context
            self._videos.move_to_end(context.key)
        while len(self._videos) > KEPT_VIDEOS:
            oldest_key = next(iter(self._videos))
            if oldest_key == context.key:
                break
            self._drop(oldest_key)
        return video

    def _drop(self, key: str) -> None:
        video = self._videos.pop(key, None)
        if video is not None:
            self._end(video)

    async def _prepare(self, video: _Video, may_read: bool) -> None:
        """The people, the lines beside the video, and (when `may_read`) the reading, if the position needs one."""
        async with video.lock:
            if video.people is None:
                video.people = await self._people(video.context)  # None: asked again next time
            if not video.beside_looked:
                await self._look_beside(video)
            if may_read and not video.beside:
                await self._read_ahead(video)

    async def _people(self, context: WhoContext) -> list[CastMember] | None:
        """The cast; [] for a video with none to ask for, None while TMDB doesn't answer (asked again later)."""
        if context.tmdb_id is None:
            return []
        key = (context.kind, context.tmdb_id, context.season, context.episode)
        now = self._clock()
        kept = self._casts.get(key)
        if kept is not None:
            at, cast = kept
            if now - at < (CAST_KEPT_S if cast is not None else CAST_FAILED_S):
                return None if cast is None else cast[:MOST_PEOPLE]
        try:
            cast = list(await self._cast_of(*key))
        except Exception as exc:  # noqa: BLE001 - no cast is no people, never an error
            log.info("Who's who: a cast wasn't read (%s)", type(exc).__name__)
            self._casts[key] = (now, None)
            return None
        self._casts[key] = (now, cast)
        return cast[:MOST_PEOPLE]

    async def _look_beside(self, video: _Video) -> None:
        path = video.context.path
        beside = await self._beside(path) if path is not None else None
        video.beside_looked = True
        if beside is not None:
            video.beside = True
            for one in beside:
                self._keep(video, one)

    # -- beside the video --------------------------------------------------------------------------

    async def _beside(self, path: Path) -> list[Cue] | None:
        files = [one for one in await self._sidecars_of(path) if not one.forced]
        wanted = [base_language(code) for code in self._languages()]

        def rank(one: Sidecar) -> int:
            language = base_language(one.language or "")
            return wanted.index(language) if language in wanted else len(wanted) + (0 if language else 1)

        for one in sorted(files, key=rank):
            data = await self._read_file(one.path)
            if data is None:
                continue
            cues = await asyncio.to_thread(parse_cues, subtitle_text(data), one.format)
            if cues:
                return cues
        return None

    # -- inside the video --------------------------------------------------------------------------

    def _covers(self, stretch: _Stretch, position: int, now: float) -> bool:
        """The position is in a stretch, or a reading will soon get to it (no restart for a small skip)."""
        if position < stretch.start_ms - BEHIND_MS:
            return False
        if stretch.state == "done":
            return True
        if stretch.state == "reading":
            clock_edge = stretch.start_ms + int((now - stretch.started_at) * 1000 * stretch.rate)
            return position <= max(stretch.heard_to, clock_edge) + LEAD_MS + CATCH_UP_MS
        return position <= stretch.heard_to

    def _covered(self, video: _Video, position: int) -> bool:
        now = self._clock()
        return any(self._covers(one, position, now) for one in video.stretches)

    async def _read_ahead(self, video: _Video) -> None:
        """Start a stretch at LEAD_MS before the position unless a stretch has it (called under the video's lock)."""
        ffmpeg = self._ffmpeg()
        path = video.context.path
        if ffmpeg is None or path is None or video.no_track or self._clock() < video.retry_at:
            return
        position = video.position_ms
        if self._covered(video, position):
            return
        self._stop_others(video.context.key)  # one at a time: the newest video is the one watched
        self._end(video)  # and one reading of this one
        if video.plan is None:
            data = await self._probe(path)
            streams = data.get("streams") if isinstance(data, dict) else None
            if data is None or not isinstance(streams, list):
                video.retry_at = self._clock() + RETRY_S  # ffprobe didn't answer: later
                return
            index = choose_track(streams, [base_language(code) for code in self._languages()])
            if index is None:
                video.no_track = True
                return
            video.plan = (index, read_rate(bitrate_of(data)))
        index, rate = video.plan
        start_ms = max(0, position - LEAD_MS)
        args = [
            str(ffmpeg), "-v", "error", "-nostdin",
            "-ss", f"{start_ms / 1000:.3f}", "-readrate", f"{rate:.2f}", "-copyts",
            "-i", str(path), "-map", f"0:{index}", "-f", "srt", "-",
        ]  # fmt: skip
        try:
            process = await self._start(args)
        except OSError as exc:
            log.info("Who's who: the reading didn't start (%s)", type(exc).__name__)
            video.retry_at = self._clock() + RETRY_S
            return
        stretch = _Stretch(start_ms, rate, self._clock(), heard_to=start_ms)
        video.stretches.append(stretch)
        video.active = stretch
        video.process = process
        video.task = asyncio.get_running_loop().create_task(self._read(video, stretch, process))
        log.info("Who's who: reading a text track from the %d. minute at %.1fx", start_ms // 60000, rate)

    async def _read(self, video: _Video, stretch: _Stretch, process: Process) -> None:
        buffer = ""
        ended = "stopped"
        try:
            stream = process.stdout
            while stream is not None:
                chunk = await stream.read(65536)
                if not chunk:
                    ended = "done" if await process.wait() == 0 else "failed"
                    break
                if self._clock() - video.seen > IDLE_S:
                    log.info("Who's who: the reading ended, nobody asked for a while")
                    break
                buffer += chunk.decode("utf-8", "replace").replace("\r\n", "\n")
                *blocks, buffer = buffer.split("\n\n")
                self._add(video, stretch, "\n\n".join(blocks))
            if ended != "stopped":
                self._add(video, stretch, buffer)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - the reading ends, the video plays on
            log.info("Who's who: the reading stopped (%s)", type(exc).__name__)
            ended = "failed"
        finally:
            if stretch.state == "reading":
                stretch.state = ended
            if ended == "failed" and stretch.state == "failed":
                video.retry_at = self._clock() + RETRY_S
            if video.active is stretch:
                video.active = None
            if video.process is process:
                video.process = None
            self._kill(process)
            log.info("Who's who: a reading ended (%s) with %d lines", stretch.state, len(video.cues))

    def _add(self, video: _Video, stretch: _Stretch, text: str) -> None:
        if not text.strip():
            return
        for one in parse_cues(text, "srt"):
            self._keep(video, one)
            stretch.heard_to = max(stretch.heard_to, one.at_ms)

    @staticmethod
    def _keep(video: _Video, one: Cue) -> None:
        """A line into the video's lines: in order of time, each once, at most MOST_LINES."""
        if one in video.cue_set or len(video.cues) >= MOST_LINES:
            return
        video.cue_set.add(one)
        bisect.insort(video.cues, one)

    @staticmethod
    def _kill(process: Process) -> None:
        with contextlib.suppress(ProcessLookupError, OSError):
            if process.returncode is None:
                process.kill()

    def _stop_others(self, key: str) -> None:
        for other_key, other in self._videos.items():
            if other_key != key and (other.process is not None or other.task is not None):
                self._end(other)

    def _end(self, video: _Video) -> None:
        """The reading of `video` ends now (the process killed, its task cancelled); what it heard stays."""
        if video.active is not None and video.active.state == "reading":
            video.active.state = "stopped"
        video.active = None
        if video.process is not None:
            self._kill(video.process)
            video.process = None
        if video.task is not None and not video.task.done():
            video.task.cancel()
        video.task = None

    # -- what PhonePlay tells ----------------------------------------------------------------------

    def started(self, request: Request, context: WhoContext, position_ms: int) -> None:
        """A video starts playing (`GET /v1/play/{key}`): the people are asked for, the lines looked for, and
        the reading begun where the position needs it, but only for an app that asks for who's who. Returns at
        once (Play never waits)."""
        self._apps_started(request, context)
        if not knows_whos_who(request):
            return
        self._stop_others(context.key)  # the film before is over
        video = self._video(context)
        video.position_ms = position_ms
        video.seen = self._clock()
        video.stopped = False
        self._schedule(video)

    def _schedule(self, video: _Video) -> None:
        task = asyncio.get_running_loop().create_task(self._begin(video))
        self._starting.add(task)
        task.add_done_callback(self._starting.discard)

    async def _begin(self, video: _Video) -> None:
        try:
            await self._prepare(video, True)
        except Exception as exc:  # noqa: BLE001 - nothing a video's start does may reach Play
            log.info("Who's who: a start failed (%s)", type(exc).__name__)

    async def settle(self) -> None:
        """Wait until the starts on their way are over (tests)."""
        while self._starting:
            await asyncio.gather(*list(self._starting), return_exceptions=True)

    def progressed(self, request: Request, key: str, state: str, position_ms: int) -> None:
        """A progress report: `stopped` ends the reading (and the TV app's note); any other keeps it alive and,
        from an app that asks for who's who, makes sure the position has a reading (returns at once)."""
        self._apps_progress(request, key, state, position_ms)
        video = self._videos.get(key)
        if video is None:
            return
        video.seen = self._clock()
        video.position_ms = position_ms
        video.stopped = state == "stopped"
        if video.stopped:
            self._end(video)
        elif knows_whos_who(request):
            self._schedule(video)

    async def aclose(self) -> None:
        """The PC quits: every reading ends."""
        running = list(self._starting)
        for task in running:
            task.cancel()
        for video in self._videos.values():
            self._end(video)
            if video.task is not None:
                running.append(video.task)
        await asyncio.gather(*running, return_exceptions=True)

    # -- the TV app's own playing (now_playing.py) -------------------------------------------------

    def _apps_started(self, request: Request, context: WhoContext) -> None:
        phone = request.phone
        if self._apps is not None and phone is not None and phone.kind == "tv":
            self._apps.app_started(phone.id, phone.name, context.key, context.title)

    def _apps_progress(self, request: Request, key: str, state: str, position_ms: int) -> None:
        phone = request.phone
        if self._apps is not None and phone is not None and phone.kind == "tv":
            self._apps.app_progress(phone.id, phone.name, key, state, position_ms)


def _position(raw: str) -> int | None:
    if not (raw.isascii() and raw.isdigit() and len(raw) <= 10):
        return None
    return int(raw)

