"""The standalone player's host (design §4): today's player process and its messages, with the AirGrabber
server in place of Plex, the folder library and Settings.

- `play(key)` asks the server (`GET /v1/play/{key}`) where the video is and where the person left it, then sends
  it to the player's window: the process is started once (`python -m app.media_player <look> --engine <VLC
  folder>`, the interpreter running this host, without a console, from the folder holding `app/`) and kept for
  later videos; it must say `Ready` within READY_TIMEOUT_S. A window that isn't open yet starts while the server is
  asked (it shows "Finding the file…") and closes again when nothing can be played. The file: the answer's `path`
  when it is there from this PC (looked at in a thread within PATH_TIMEOUT_S), else its play `link`.
- The `Play` keeps today's protocol: Resume / Start over asked when the person has a place (not for a next episode
  or `ask_resume=False`), the markers, `next_label` / `previous_label` and the Episodes panel (`episodes`,
  `episode_seasons`, `episodes_watched`, `episode_index`) from the answer's `episodes`; `Tracks` picked by hand
  carry on within the same show in the same window.
- Progress (`POST /v1/play/{key}/progress`): on a new state, a seek (SEEK_SLACK_MS) and otherwise once per
  REPORT_EVERY_S; `Stopped` / `Ended` report "stopped"; a player that ends without a `Stopped` (a crash) reports
  "stopped" where it was last seen. One call at a time, in order; a report still waiting for its turn is replaced
  by a newer one. The server marks watched at 90 %; `WantNext` from the countdown (not `by_hand`) sends `watched`
  once, as the PC window marks it then. Plex that didn't take a report: a Notice once per video, it plays on.
- `WantNext` / `WantPrevious` / `WantEpisode(index)` play that episode of the list in the same window (Resume asked
  only for a pick); nothing after the last.
- A file (`play_file`: Explorer's "Open with", or one dropped on the window) plays without the server, as the PC
  window plays one: its place kept on this PC by a hash of its path (`LocalPlaces`, app/local_files.py; Resume asked),
  the next file of its folder for the countdown and N / ⏭ (`next_file`); something dropped that isn't a video gets a
  Notice. Find subtitles for it goes to the AirGrabber server on this PC when there is one that takes it
  (`file_subtitles`, app/player_host/file_subtitles.py: loopback, its secret from this-pc.json; MediaForge saves the
  subtitle beside the file and the window loads that file); without one the menu has no Find subtitles.
- Always pick (a track menu's): kept for this run's later videos and stored in AirGrabber's own Settings through
  `PATCH /v1/settings`; a member device (403 not_manager) or an older server keeps it for this run only, silently.
- Subtitles: a video played from its link has no files beside it for libVLC to see, so the answer's `subtitles`
  stand in: the one in the language that applies (carried within the show, else Always pick) is loaded right after
  the Play, and Find subtitles takes one of them first. Otherwise Find subtitles asks the server (`POST …/subtitles`,
  MediaForge's there) and loads what it saved (its path when the video plays from its path, else its link), or says
  the outcome in plain words.
- What a window would have said goes over the video as a Notice while one is open, else to the desktop app
  (`emit("problem", text=…)`). `idle` is set once no window is open and no play is on its way (the host then ends).

The process may use threads (the player program's own rule): only `__main__`'s stdin reader does. Logs give counts,
kinds and outcome names, never a key's title, a path, a link or a token.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import ntpath
import os
import subprocess
import sys
import time
from collections.abc import Awaitable, Callable, Coroutine, Sequence
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any, Protocol

from app.identity import PLAYER_NAME
from app.i18n import N_, t
from app.local_files import (
    SUBTITLE_SUFFIXES,
    VIDEO_SUFFIXES,
    LocalPlaces,
    next_file,
    subtitle_names,
    video_names,
)
from app.local_files import episode_code as file_code
from app.media_player import EXIT_CODES, is_link, text_arguments
from app.media_player_logic import language_key
from app.media_protocol import (
    HAPPENED_KINDS,
    AlwaysPick,
    Ended,
    FindSubtitles,
    Happened,
    LoadSubtitle,
    Message,
    Notice,
    OpenFile,
    Play,
    Position,
    Ready,
    Stopped,
    Tracks,
    WantEpisode,
    WantNext,
    WantPrevious,
    decode,
    encode,
    happened_text,
)
from app.player_host.fallback import Opened, open_elsewhere, open_in_vlc
from app.player_host.file_subtitles import FileSubtitlesApi
from app.player_host.client import (
    EpisodeItem,
    FoundSubtitle,
    PlayApi,
    PlayInfo,
    PlayState,
    ServerProblem,
    SubtitleItem,
)

log = logging.getLogger(__name__)

PLAYER_MODULE = "app.media_player"
APP_ROOT = Path(__file__).resolve().parents[2]  # the folder holding app/ (`-m` runs from there)
ACCENT_TIMEOUT_S = 2.0  # the accent colour is asked of the server this long, else Beam's own colours
READY_TIMEOUT_S = 10.0
END_TIMEOUT_S = 5.0
PATH_TIMEOUT_S = 5.0  # the answer's path looked at by then (a share asleep), else the link
QUIT_REPORT_TIMEOUT_S = 4.0
QUIT_EXIT_TIMEOUT_S = 3.0
REPORT_EVERY_S = 10.0
REPORT_SLACK_S = 0.5
SEEK_SLACK_MS = 3000
_NO_WINDOW: int = getattr(subprocess, "CREATE_NO_WINDOW", 0)

FINDING_FILE_TEXT = N_("Finding the file…")
FILE_GONE_TEXT = N_("That video isn't there any more.")
PLEX_AWAY_TEXT = N_("Plex didn't answer, so your place isn't saved there right now.")
NOT_STARTED_TEXT = N_("{player} couldn't be started.")  # {player}: PLAYER_NAME, "Beam"
# Beam couldn't run, so the video opened in another player (app/player_host/fallback.py); {player}: "Beam".
NOT_STARTED_VLC_TEXT = N_("{player} couldn't be started, so this opens in VLC.")
OPENED_IN_VLC_TEXT = N_("Opened in VLC.")
VLC_MISSING_TEXT = N_("VLC isn't installed, so this plays in {player}.")  # {player}: PLAYER_NAME, "Beam"
VLC_ONLY_LINK_TEXT = N_("This video isn't on this PC, so it plays in {player}.")
NOT_STARTED_WINDOWS_TEXT = N_("{player} couldn't be started, so this opens in your video player.")
OPENED_TEXTS: dict[str, str] = {"vlc": NOT_STARTED_VLC_TEXT, "windows": NOT_STARTED_WINDOWS_TEXT}
FOLDER_ASLEEP_TEXT = N_("The folder with this video didn't answer in time. Try again in a moment.")
NO_LIBRARY_TEXT = N_("AirGrabber has no library to play from: connect Plex or count your own folders.")
NOT_PAIRED_TEXT = N_("AirGrabber doesn't know this PC any more. Connect it again in the AirGrabber app.")
WRONG_SERVER_TEXT = N_("This isn't the AirGrabber you connected to, so nothing was sent to it.")
SERVER_AWAY_TEXT = N_("AirGrabber didn't answer. Is it running?")
SERVER_ODD_TEXT = N_("AirGrabber's answer couldn't be read. Update AirGrabber and the player together.")
NOT_YET_TEXT = N_("This player can't do that yet.")
NOT_A_VIDEO_TEXT = N_("That isn't a video file.")
SUBTITLE_FILE_TEXT = N_("Subtitles added from the file.")
FORCED_NAME_TEXT = N_("{label} · foreign speech only")  # a forced file's name in the Subtitles list: never "forced"
PLEX_NOT_ANSWERING_TEXT = N_("Plex didn't answer, so this can't play right now. Try again in a moment.")
# Find subtitles' outcomes, as the PC window says them (app/ui/media_player.py, app/forge/core/subtitles.py).
FORGE_OFF_TEXT = N_("MediaForge is off, so subtitles can't be found.")
SUBTITLES_NOT_FOUND_TEXT = N_("OpenSubtitles has no subtitles in that language for this video.")
SUBTITLES_NO_VIDEO_TEXT = N_("The video isn't there any more, so no subtitles were saved.")
SUBTITLES_UNAVAILABLE_TEXT = N_("Finding subtitles isn't available in this version.")
SUBTITLES_FAILED_TEXT = N_("The subtitles couldn't be fetched.")
NO_MORE_TEXT = N_("There are no other subtitles in that language.")
QUOTA_TEXT = N_("Today's subtitle downloads are used up; more tomorrow")
TOO_MANY_TEXT = N_("That's a lot of subtitle searches at once. Try again in a minute.")
QUOTA_AT_TEXT = N_("Today's subtitle downloads are used up; more after {time}")

SUBTITLE_TEXTS: dict[str, str] = {
    "not_found": SUBTITLES_NOT_FOUND_TEXT,
    "no_video": SUBTITLES_NO_VIDEO_TEXT,
    "unavailable": SUBTITLES_UNAVAILABLE_TEXT,
    "forge_off": FORGE_OFF_TEXT,
    "no_more": NO_MORE_TEXT,
}

PROBLEM_TEXTS: dict[str, str] = {
    "no_longer_there": FILE_GONE_TEXT,
    "folder_timeout": FOLDER_ASLEEP_TEXT,
    "no_library": NO_LIBRARY_TEXT,
    "plex_unreachable": PLEX_AWAY_TEXT,
    "not_paired": NOT_PAIRED_TEXT,
    "wrong_server": WRONG_SERVER_TEXT,
    "unreachable": SERVER_AWAY_TEXT,
    "bad_answer": SERVER_ODD_TEXT,
    "unsupported": SERVER_ODD_TEXT,
    "refused": SERVER_ODD_TEXT,
    "not_manager": SERVER_ODD_TEXT,  # only Always pick meets it, and that says nothing
    "not_local": SUBTITLES_FAILED_TEXT,  # only a file's Find subtitles meets these three
    "unavailable": FORGE_OFF_TEXT,
    "busy": TOO_MANY_TEXT,
}


def problem_text(problem: ServerProblem) -> str:
    """A ServerProblem in plain words, in the user's language."""
    return t(PROBLEM_TEXTS[problem.kind])


def subtitle_text(found: FoundSubtitle) -> str:
    """A Find subtitles that loaded nothing, in plain words (the quota's time in this PC's own time)."""
    if found.outcome == "quota":
        if found.reset_at is None:
            return t(QUOTA_TEXT)
        return t(QUOTA_AT_TEXT, time=f"{found.reset_at.astimezone():%H:%M}")
    return t(SUBTITLE_TEXTS.get(found.outcome, SUBTITLES_FAILED_TEXT))


def subtitle_in(
    language: str, subtitles: Sequence[SubtitleItem], *, forced_too: bool = True
) -> SubtitleItem | None:
    """The first plain one of `subtitles` in `language` (a code, "nl"; their own may be "dut", "nl-NL"). A forced
    file ("Film.nl.forced.srt": foreign speech only) never beats a plain one, whatever their order; with no plain
    one it is taken when `forced_too` (something beats nothing, as for a track inside the file and the PC window's
    own lookup), else None."""
    key = language_key(language)
    if not key:
        return None
    mine = [one for one in subtitles if language_key(one.language) == key]
    plain = next((one for one in mine if not one.forced), None)
    if plain is not None or not forced_too:
        return plain
    return mine[0] if mine else None


def full_languages(video: str, names: Sequence[str]) -> tuple[str, ...]:
    """The languages (codes, sorted) of the full subtitle files among `names` beside the video named `video`
    ("<stem>.<lang>[.2].srt"); a forced one ("<stem>.<lang>.forced.srt") alone doesn't make its language full."""
    stem = ntpath.splitext(ntpath.basename(video))[0].casefold()
    found: set[str] = set()
    for name in names:
        parts = ntpath.splitext(name)[0].casefold().split(".")
        head = stem.split(".")
        if parts[: len(head)] != head or len(parts) <= len(head):
            continue
        rest = parts[len(head):]
        key = language_key(rest[0])
        if key and "forced" not in rest:
            found.add(key)
    return tuple(sorted(found))


def subtitle_name(item: SubtitleItem) -> str:
    """What `item` is called in the Subtitles list: the server's label ("Dutch"), a forced file's "Dutch (only
    foreign lines)" (the word "forced" is never shown)."""
    name = item.label.strip() or item.language.strip().upper()
    return t(FORCED_NAME_TEXT, label=name) if item.forced and name else name


# -- the player's process (as app/ui/media_player.py's; tests pass fakes) ----------------------------------------


class PlayerInput(Protocol):
    def write(self, data: bytes) -> None: ...

    async def drain(self) -> None: ...

    def close(self) -> None: ...


class PlayerOutput(Protocol):
    async def readline(self) -> bytes: ...

    async def read(self, n: int = -1) -> bytes: ...


class PlayerProcess(Protocol):
    @property
    def stdin(self) -> PlayerInput | None: ...

    @property
    def stdout(self) -> PlayerOutput | None: ...

    @property
    def returncode(self) -> int | None: ...

    async def wait(self) -> int: ...

    def kill(self) -> None: ...


Starter = Callable[[Sequence[str], Path], Awaitable[PlayerProcess]]
Emit = Callable[..., None]  # emit(kind, **fields): a line for the desktop app


async def start_player_process(command: Sequence[str], cwd: Path) -> PlayerProcess:
    """The player's process: stdin and stdout piped, its stderr nowhere, no console window. The one real start
    (tests/__init__.py refuses it)."""
    return await asyncio.create_subprocess_exec(
        *command,
        cwd=cwd,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        creationflags=_NO_WINDOW,
    )


def player_look() -> list[str]:
    """The player's options: its title and every text in the user's language (its colours stay its own default,
    the dark theme's)."""
    return ["--title", PLAYER_NAME, *text_arguments(t)]


def exit_text(code: int | None) -> str:
    if code is None:
        return "no answer"
    meaning = EXIT_CODES.get(code)
    return f"exit code {code}: {meaning}" if meaning else f"exit code {code}"


def next_item(key: str, episodes: Sequence[EpisodeItem]) -> EpisodeItem | None:
    """The episode after `key` in the show's order: a regular one after a regular one, a special after a special
    (as the PC window's `next_in_show`); None after the last or when `key` isn't in the list."""
    return _step(key, episodes, 1)


def previous_item(key: str, episodes: Sequence[EpisodeItem]) -> EpisodeItem | None:
    """The episode before `key`, as `next_item`."""
    return _step(key, episodes, -1)


def _step(key: str, episodes: Sequence[EpisodeItem], by: int) -> EpisodeItem | None:
    current = next((one for one in episodes if one.key == key), None)
    if current is None:
        return None
    special = not current.season
    same = [one for one in episodes if (not one.season) == special]
    index = [one.key for one in same].index(key) + by
    return same[index] if 0 <= index < len(same) else None


def episode_list(info: PlayInfo) -> dict[str, Any]:
    """The Play's Episodes panel from the answer's `episodes`; nothing for a film."""
    if info.kind != "episode" or not info.episodes:
        return {}
    keys = [one.key for one in info.episodes]
    return {
        "episodes": tuple(" · ".join(part for part in (one.code, one.name) if part) for one in info.episodes),
        "episode_seasons": tuple(one.season for one in info.episodes),
        "episodes_watched": tuple(one.watched for one in info.episodes),
        "episode_index": keys.index(info.key) if info.key in keys else -1,
    }


# -- the host ----------------------------------------------------------------------------------------------------


@dataclass(eq=False)
class _Session:
    """One video sent to the player, as the server hears about it."""

    info: PlayInfo
    ms: int
    duration_ms: int
    from_link: bool = False  # played from its play link (not its path)
    local: bool = False  # a file from Explorer: no server, its place in `LocalPlaces`
    following: str | None = None  # a local file's next one in its folder
    state: PlayState | None = None  # last reported
    reported_at: float | None = None
    seen_at: float | None = None
    seen_state: str | None = None
    ended: bool = False
    watched: bool = False  # `watched` sent (the countdown moved on)
    said: bool = False  # the Plex-away line was shown for it
    done: bool = False  # its "stopped" was reported on closing: nothing more for it
    waiting: tuple[PlayState, int, int] | None = None  # a report waiting for its turn

    @property
    def key(self) -> str:
        return self.info.key

    @property
    def carry_key(self) -> str | None:
        if self.local:
            return "folder:" + ntpath.normcase(ntpath.dirname(self.info.path or ""))
        return "show:" + self.info.title if self.info.kind == "episode" else None


@dataclass(eq=False)
class _Window:
    process: PlayerProcess
    sessions: list[_Session] = field(default_factory=list)
    carry: tuple[str, str, str] | None = None  # (show, audio, subtitles) picked by hand
    reader: asyncio.Task[None] | None = None
    closing: bool = False


class StandaloneHost:
    """The standalone player's host (see the module docstring). One per run."""

    def __init__(
        self,
        server: PlayApi,
        engine_folder: str,
        *,
        emit: Emit,
        starter: Starter | None = None,
        look: Callable[[], Sequence[str]] = player_look,
        python: str | None = None,
        cwd: Path = APP_ROOT,
        ready_timeout: float = READY_TIMEOUT_S,
        clock: Callable[[], float] = time.monotonic,
        is_file: Callable[[str], bool] = os.path.isfile,
        places: LocalPlaces | None = None,
        names_in: Callable[[str], list[str]] = video_names,
        subtitle_names_in: Callable[[str], list[str]] = subtitle_names,
        file_subtitles: FileSubtitlesApi | None = None,
        opener: Callable[[str], Opened] = open_elsewhere,
        vlc_opener: Callable[[str], None] = open_in_vlc,
    ) -> None:
        self._server = server
        self._vlc_opener = vlc_opener
        self._engine_folder = engine_folder
        self._opener = opener
        self._emit = emit
        self._starter = starter
        self._look = look
        self._python = python or sys.executable
        self._cwd = cwd
        self._ready_timeout = ready_timeout
        self._clock = clock
        self._is_file = is_file
        self._places = places
        self._names_in = names_in
        self._subtitle_names_in = subtitle_names_in
        self._file_subtitles = file_subtitles
        self._window: _Window | None = None
        self._play_task: asyncio.Task[None] | None = None
        self._next_for: _Window | None = None
        self._jobs: set[asyncio.Task[Any]] = set()
        self._happenings: dict[str, int] = {}  # what the player said happened, by kind: counts for the log
        self._lock = asyncio.Lock()
        self._closed = False
        self._always: dict[str, str] = {}  # Always pick chosen in this run, by kind
        self._last_always = ("", "")  # the server's last Always pick (audio, subtitles), for files
        self.idle = asyncio.Event()  # no window open and no play on its way (the host then ends)

    # -- what the desktop app asks ---------------------------------------------------------------------------------

    def play(self, key: str, *, ask_resume: bool = True, play_in: str = "") -> None:
        """Play the video `key` (in the open window when there is one); a play still on its way is dropped.
        `play_in` "vlc" (Settings' Play in): in VLC when the file is on this PC and VLC is there, else here."""
        self._start_play(key, from_next=False, ask=ask_resume, play_in=play_in)

    def play_file(self, path: str) -> None:
        """Play a file from this PC (Explorer's "Open with"), without the server."""
        self._start_local(path, from_next=False)

    @property
    def open(self) -> bool:
        window = self._window
        running = window is not None and not window.closing
        return running or (self._play_task is not None and not self._play_task.done())

    def close(self) -> None:
        """Close the player's window (its own Stopped reports the place)."""
        self._cancel_play()
        window, self._window = self._window, None
        if window is not None:
            window.closing = True
            _close_input(window.process)
        self._idle_check()

    async def aclose(self) -> None:
        """The desktop app went away: the server hears "stopped" at the last known place, then the window closes
        and the player ends (ended after QUIT_EXIT_TIMEOUT_S)."""
        if self._closed:
            return
        self._closed = True
        self._cancel_play()
        window, self._window = self._window, None
        if window is not None:
            window.closing = True
            for session in window.sessions:
                session.done = True
            head = window.sessions[0] if window.sessions else None
            if head is not None and head.local and not head.ended and head.seen_at is not None:
                self._keep_place(head, head.ms)
            elif head is not None and not head.ended and head.seen_at is not None:
                try:
                    async with asyncio.timeout(QUIT_REPORT_TIMEOUT_S), self._lock:
                        await self._server.progress(head.key, "stopped", head.ms, head.duration_ms)
                    log.info("Player: stopped on closing")
                except (ServerProblem, TimeoutError) as exc:
                    log.info("Player: the last report didn't reach AirGrabber (%s)", _why(exc))
            _close_input(window.process)
            try:
                code = await asyncio.wait_for(window.process.wait(), QUIT_EXIT_TIMEOUT_S)
            except TimeoutError:
                log.warning("The player didn't end within %.0f s: ending it", QUIT_EXIT_TIMEOUT_S)
                _kill(window.process)
            else:
                log.info("The player ended on closing (%s)", exit_text(code))
        self.idle.set()

    async def settled(self) -> None:
        """Wait for the play under way and the report jobs (tests)."""
        while True:
            pending = [task for task in (self._play_task, *self._jobs) if task and not task.done()]
            if not pending:
                return
            await asyncio.wait(pending)

    # -- playing -----------------------------------------------------------------------------------------------------

    def _start_play(
        self, key: str, *, from_next: bool, window: _Window | None = None, ask: bool = True, play_in: str = ""
    ) -> None:
        if self._closed:
            return
        self._cancel_play()
        self.idle.clear()
        self._next_for = window if from_next else None
        self._play_task = self._job(self._play(key, from_next=from_next, ask=ask, play_in=play_in), "player play")

    def _cancel_play(self) -> None:
        task, self._play_task = self._play_task, None
        self._next_for = None
        if task is not None and not task.done():
            task.cancel()

    async def _play(self, key: str, *, from_next: bool, ask: bool, play_in: str = "") -> None:
        try:
            await self._play_now(key, from_next=from_next, ask=ask, play_in=play_in)
        finally:
            if asyncio.current_task() is self._play_task:
                self._play_task = None
            self._idle_check()

    async def _play_now(self, key: str, *, from_next: bool, ask: bool, play_in: str = "") -> None:
        vlc = play_in == "vlc" and not from_next
        early = not from_next and not self._running() and not vlc  # for VLC no window is started before the answer
        starting = self._job(self._window_for(), "player start") if early else None
        finding = True
        if starting is not None:

            def finding_notice(task: asyncio.Task[_Window | None]) -> None:
                if finding and not task.cancelled() and task.exception() is None:
                    started = task.result()
                    if started is not None:
                        _send_now(started.process, Notice(text=t(FINDING_FILE_TEXT)))

            starting.add_done_callback(finding_notice)
        try:
            try:
                info = await self._server.play(key)
            except ServerProblem as problem:
                finding = False
                log.info("Player: AirGrabber gave no video (%s)", problem.kind)
                self._close_unused(starting)
                away = problem.kind == "plex_unreachable"  # asking, not reporting: nothing to save
                self._say(t(PLEX_NOT_ANSWERING_TEXT) if away else problem_text(problem), kind=problem.kind)
                return
            place = await self._place(info)
            finding = False
            if place is None:
                log.info("Player: neither the file nor a link can be played from here")
                self._close_unused(starting)
                self._say(t(FILE_GONE_TEXT), kind="file_gone")
                return
            if vlc and await self._in_vlc(info, place):
                return
            window = await starting if starting is not None else await self._window_for()
            if window is None:
                await self._open_elsewhere(info, place)
                return
        except BaseException:
            finding = False
            self._close_unused(starting)
            raise
        finally:
            finding = False
        self._last_always = (info.always_audio, info.always_subtitles)
        following = next_item(info.key, info.episodes) if info.kind == "episode" else None
        before = previous_item(info.key, info.episodes) if info.kind == "episode" else None
        session = _Session(
            info=info, ms=info.position_ms, duration_ms=info.duration_ms, from_link=place != info.path
        )
        carry = window.carry if window.carry and window.carry[0] == session.carry_key else None
        message = Play(
            file=place,
            title=info.title,
            line=info.line,
            start_ms=info.position_ms,
            ask_resume=info.position_ms > 0 and not from_next and ask,
            intro=info.intro,
            credits_ms=info.credits_ms,
            next_label=following.code if following is not None else None,
            always_audio=self._always.get("audio", info.always_audio),
            always_subtitles=self._always.get("subtitles", info.always_subtitles),
            carry_audio=carry[1] if carry else "",
            carry_subtitles=carry[2] if carry else "",
            previous_label=before.code if before is not None else None,
            others_ok=info.other_subtitles,
            start_prefer=info.start_prefer,
            start_fine=info.start_fine,
            have_full=tuple(sorted({language_key(one.language) for one in info.subtitles if not one.forced} - {""})),
            **episode_list(info),
        )
        if window.sessions and window.sessions[-1].ended:
            window.sessions.pop()  # played to its end: the player says no Stopped for it
        window.sessions.append(session)
        if not await _send(window.process, message):
            window.sessions.remove(session)
            log.warning("Player: the player's window went away")
            self._drop(window)
            await self._open_elsewhere(info, place)
            return
        log.info(
            "Player: a %s sent (from a link: %s, resume asked: %s, intro: %s, next: %s)",
            info.kind, is_link(place), message.ask_resume, info.intro is not None, following is not None,
        )
        if session.from_link:
            wanted = message.carry_subtitles or message.always_subtitles  # "off" matches none
            beside = subtitle_in(wanted, info.subtitles)
            if beside is not None:
                log.info("Player: the server's subtitle in the language that applies loaded")
                await _send(
                    window.process,
                    LoadSubtitle(
                        path=beside.url, language=language_key(wanted), name=subtitle_name(beside), forced=beside.forced
                    ),
                )
        self._emit("playing", key=info.key)

    async def _in_vlc(self, info: PlayInfo, place: str) -> bool:
        """Play in = VLC: the file opens in VLC (a `status` line says so, no failure look); True when it did. A link
        only, or no VLC: False, with a `problem` line, and the video plays in Beam as usual."""
        if not info.path or place != info.path:
            log.info("Player: Play in VLC, but no file on this PC: plays here")
            self._say(t(VLC_ONLY_LINK_TEXT, player=PLAYER_NAME), kind="play_in_vlc_link")
            return False
        try:
            await asyncio.to_thread(self._vlc_opener, info.path)
        except OSError as exc:
            log.info("Player: Play in VLC, but VLC didn't open it (%s): plays here", type(exc).__name__)
            self._say(t(VLC_MISSING_TEXT, player=PLAYER_NAME), kind="play_in_vlc_missing")
            return False
        log.info("Player: the video opened in VLC (Play in)")
        self._emit("status", text=t(OPENED_IN_VLC_TEXT), why="opened_vlc")
        return True

    async def _open_elsewhere(self, info: PlayInfo, place: str) -> None:
        """Beam's window didn't come up: the file opens in VLC / Windows' player when it is on this PC (the server's
        path, there), else only the line says so. Logs the way it went, never the path."""
        if place == info.path and info.path:
            try:
                opened = await asyncio.to_thread(self._opener, info.path)
            except OSError as exc:
                log.warning("Player: the video couldn't open elsewhere either (%s)", type(exc).__name__)
            else:
                log.info("Player: the video opened in %s instead", opened)
                self._say(t(OPENED_TEXTS[opened], player=PLAYER_NAME), kind=f"opened_{opened}")
                self._emit("playing", key=info.key)
                return
        else:
            log.info("Player: no file on this PC to open elsewhere")
        self._say(t(NOT_STARTED_TEXT, player=PLAYER_NAME), kind="not_started")

    # -- a file from Explorer ("Open with") ----------------------------------------------------------------------

    def _start_local(self, path: str, *, from_next: bool, window: _Window | None = None) -> None:
        if self._closed:
            return
        self._cancel_play()
        self.idle.clear()
        self._next_for = window if from_next else None
        self._play_task = self._job(self._play_file(path, from_next=from_next), "player file")

    async def _play_file(self, path: str, *, from_next: bool) -> None:
        try:
            await self._play_file_now(path, from_next=from_next)
        finally:
            if asyncio.current_task() is self._play_task:
                self._play_task = None
            self._idle_check()

    async def _play_file_now(self, path: str, *, from_next: bool) -> None:
        try:
            there = await asyncio.wait_for(asyncio.to_thread(self._is_file, path), PATH_TIMEOUT_S)
        except (TimeoutError, OSError):
            there = False
        if not there:
            log.info("Player: a file from Explorer isn't there")
            self._say(t(FILE_GONE_TEXT))
            return
        folder = ntpath.dirname(path)
        listing = self._job(self._names(folder), "player folder")
        try:
            window = await self._window_for()
            names: list[str] = await listing
        finally:
            listing.cancel()
        if window is None:
            self._say(t(NOT_STARTED_TEXT, player=PLAYER_NAME))
            return
        following = next_file(path, names)
        start = self._places.place(path) if self._places is not None else 0
        finder = self._file_subtitles
        can_find = finder is not None and await asyncio.to_thread(finder.available)
        beside = await self._subtitles_beside(folder, path) if can_find else ()
        name = ntpath.splitext(ntpath.basename(path))[0]
        info = PlayInfo(
            key="",
            kind="movie",
            title=name,
            line="",
            path=path,
            link=None,
            position_ms=start,
            duration_ms=0,
            intro=None,
            credits_ms=None,
            always_audio=self._last_always[0],
            always_subtitles=self._last_always[1],
        )
        session = _Session(info=info, ms=start, duration_ms=0, local=True, following=following)
        carry = window.carry if window.carry and window.carry[0] == session.carry_key else None
        message = Play(
            file=path,
            title=name,
            line="",
            start_ms=start,
            ask_resume=start > 0 and not from_next,
            intro=None,
            credits_ms=None,
            next_label=file_code(following) if following is not None else None,
            always_audio=self._always.get("audio", info.always_audio),
            always_subtitles=self._always.get("subtitles", info.always_subtitles),
            carry_audio=carry[1] if carry else "",
            carry_subtitles=carry[2] if carry else "",
            find_subtitles=can_find,
            others_ok=can_find,
            have_full=beside,
        )
        if window.sessions and window.sessions[-1].ended:
            window.sessions.pop()
        window.sessions.append(session)
        if not await _send(window.process, message):
            window.sessions.remove(session)
            log.warning("Player: the player's window went away")
            self._drop(window)
            self._say(t(NOT_STARTED_TEXT, player=PLAYER_NAME))
            return
        log.info(
            "Player: a file from Explorer sent (resume asked: %s, next: %s)",
            message.ask_resume, following is not None,
        )

    async def _names(self, folder: str) -> list[str]:
        """The videos in `folder` by name (none when it doesn't answer within PATH_TIMEOUT_S)."""
        try:
            return await asyncio.wait_for(asyncio.to_thread(self._names_in, folder), PATH_TIMEOUT_S)
        except (TimeoutError, OSError):
            return []

    def _keep_place(self, session: _Session, ms: int) -> None:
        if self._places is not None and session.info.path:
            self._places.remember(session.info.path, ms, session.duration_ms)

    # -- where a video from the server plays from ------------------------------------------------------------------

    async def _place(self, info: PlayInfo) -> str | None:
        """The answer's path when it is there from this PC (within PATH_TIMEOUT_S), else its link."""
        if info.path:
            try:
                there = await asyncio.wait_for(asyncio.to_thread(self._is_file, info.path), PATH_TIMEOUT_S)
            except (TimeoutError, OSError):
                there = False
            if there:
                return info.path
        return info.link

    def _running(self) -> bool:
        window = self._window
        return not (window is None or window.closing or window.process.returncode is not None)

    async def _window_for(self) -> _Window | None:
        if self._running():
            return self._window
        window = await self._start()
        if window is not None:
            self._window = window
        return window

    def _close_unused(self, starting: asyncio.Task[_Window | None] | None) -> None:
        if starting is None:
            return
        if not starting.done():
            starting.cancel()
            return
        if starting.cancelled() or starting.exception() is not None:
            return
        window = starting.result()
        if window is not None and not window.sessions:
            window.closing = True
            if self._window is window:
                self._window = None
            _close_input(window.process)

    async def _accent(self) -> list[str]:
        """Beam in the app's accent colour: its name from the server (the player's own process makes the colours
        of it); nothing without a server, or one that doesn't answer in time: Beam's own."""
        try:
            name = await asyncio.wait_for(self._server.accent(), ACCENT_TIMEOUT_S)
        except (ServerProblem, TimeoutError):
            return []
        return ["--accent-name", name] if name else []

    async def _start(self) -> _Window | None:
        accent = await self._accent()
        command = [self._python, "-m", PLAYER_MODULE, *self._look(), *accent, "--engine", self._engine_folder]
        starter = self._starter or start_player_process
        try:
            process = await starter(command, self._cwd)
        except (OSError, ValueError) as exc:
            log.warning("The player didn't start (%s)", type(exc).__name__)
            return None
        try:
            ready = await self._ready(process)
        except asyncio.CancelledError:
            _close_input(process)
            _kill(process)
            raise
        if not ready:
            code = await _exit_code(process)
            log.warning("The player didn't come up (%s)", exit_text(code))
            return None
        log.info("The player is up")
        window = _Window(process)
        # Not one of `_jobs`: it runs as long as the window does (`settled` doesn't wait for it).
        window.reader = asyncio.get_running_loop().create_task(self._read(window), name="player events")
        window.reader.add_done_callback(self._failed)
        return window

    async def _ready(self, process: PlayerProcess) -> bool:
        stdout = process.stdout
        if stdout is None:
            _kill(process)
            return False
        try:
            async with asyncio.timeout(self._ready_timeout):
                while line := await stdout.readline():
                    if isinstance(decode(line.decode("ascii", "replace")), Ready):
                        return True
        except (TimeoutError, ValueError):
            pass
        _kill(process)
        return False

    def _drop(self, window: _Window) -> None:
        window.closing = True
        if self._window is window:
            self._window = None
        _close_input(window.process)
        _kill(window.process)

    def _idle_check(self) -> None:
        if not self._running() and (self._play_task is None or self._play_task.done()):
            self.idle.set()

    # -- what the player says ----------------------------------------------------------------------------------------

    async def _read(self, window: _Window) -> None:
        process = window.process
        stdout = process.stdout
        try:
            if stdout is not None:
                with contextlib.suppress(ValueError):
                    while line := await stdout.readline():
                        message = decode(line.decode("ascii", "replace"))
                        if message is not None:
                            self._heard(window, message)
                while await stdout.read(4096):
                    pass
            code = await process.wait()
            log.info("The player closed (%s)", exit_text(code))
            self._lost(window)
        finally:
            window.closing = True
            window.sessions.clear()
            if self._window is window:
                self._window = None
            if self._next_for is window:
                self._cancel_play()
            self._idle_check()

    def _lost(self, window: _Window) -> None:
        head = window.sessions[0] if window.sessions else None
        if head is None or head.ended or head.done or head.seen_at is None:
            return
        log.info("Player: no Stopped before the player ended")
        if head.local:
            self._keep_place(head, head.ms)
            return
        self._report(head, "stopped", head.ms)

    def _heard(self, window: _Window, message: Message) -> None:
        head = window.sessions[0] if window.sessions else None
        if isinstance(message, AlwaysPick):
            self._always[message.kind] = message.language
            self._job(self._store_always(message), "player always pick")
            return
        if isinstance(message, OpenFile):
            self._dropped(window, message.file)
            return
        if isinstance(message, Happened):
            self._happened(message)
            return
        if head is None:
            return
        if isinstance(message, Position):
            self._position(head, message)
        elif isinstance(message, Stopped):
            window.sessions.pop(0)
            if message.duration_ms > 0:
                head.duration_ms = message.duration_ms
            head.ms = message.ms
            self._report(head, "stopped", message.ms)
        elif isinstance(message, Ended):
            head.ended = True
            if message.duration_ms > 0:
                head.duration_ms = head.ms = message.duration_ms
            self._report(head, "stopped", head.ms)
            if len(window.sessions) > 1:
                window.sessions.pop(0)
        elif isinstance(message, WantNext):
            self._want_next(window, head, by_hand=message.by_hand)
        elif isinstance(message, WantPrevious):
            self._want_previous(window, head)
        elif isinstance(message, WantEpisode):
            self._want_episode(window, head, message.index)
        elif isinstance(message, FindSubtitles):
            current = window.sessions[-1]
            if current.local:
                self._job(
                    self._find_file_subtitles(window, current, message.language, message.other), "player subtitles"
                )
                return
            other = message.other and current.info.other_subtitles  # an older server never hears of it
            self._job(self._find_subtitles(window, current, message.language, other), "player subtitles")
        elif isinstance(message, Tracks):
            if head.carry_key is not None:
                window.carry = (head.carry_key, message.audio, message.subtitles)

    def _position(self, session: _Session, message: Position) -> None:
        if session.done:
            return
        now = self._clock()
        if message.duration_ms > 0:
            session.duration_ms = message.duration_ms
        jumped = False
        if session.seen_at is not None:
            moved = round((now - session.seen_at) * 1000) if session.seen_state == "playing" else 0
            jumped = abs(message.ms - (session.ms + moved)) > SEEK_SLACK_MS
        session.ended = False
        session.ms, session.seen_at, session.seen_state = message.ms, now, message.state
        due = session.reported_at is None or now - session.reported_at >= REPORT_EVERY_S - REPORT_SLACK_S
        if message.state != session.state or jumped or due:
            self._report(session, message.state, message.ms)

    def _report(self, session: _Session, state: PlayState, ms: int) -> None:
        """The server hears where `session` is; a report of it still waiting for its turn is replaced."""
        if session.done:
            return
        session.state, session.reported_at = state, self._clock()
        if session.local:
            self._keep_place(session, ms)  # no server: where it was left, on this PC
            return
        waiting, session.waiting = session.waiting, (state, ms, session.duration_ms)
        if waiting is not None:
            return

        async def call() -> None:
            report, session.waiting = session.waiting, None
            if report is not None:
                await self._server.progress(session.key, *report)
                if report[0] == "stopped":
                    self._emit("stopped", key=session.key)

        self._to_server(session, "report", call)

    def _mark_watched(self, session: _Session) -> None:
        """The countdown moved on: watched, whatever share was seen (once)."""
        if session.watched or session.done or session.local:
            return
        session.watched = True
        state: PlayState = session.state if session.state in ("playing", "paused") else "playing"

        async def call() -> None:
            await self._server.progress(
                session.key, state, session.ms, session.duration_ms, watched=True
            )

        self._to_server(session, "watched mark", call)

    def _to_server(
        self, session: _Session, what: str, call: Callable[[], Coroutine[Any, Any, None]]
    ) -> None:
        async def send() -> None:
            async with self._lock:  # one at a time, in order
                try:
                    await call()
                except ServerProblem as problem:
                    log.info("Player: the %s didn't reach AirGrabber (%s)", what, problem.kind)
                    if problem.kind in ("plex_unreachable", "not_paired") and not session.said:
                        session.said = True
                        self._say(problem_text(problem))

        self._job(send(), "player report")

    def _want_next(self, window: _Window, session: _Session, *, by_hand: bool) -> None:
        if session is not window.sessions[-1]:
            return
        if session.local:
            if session.following is None:
                log.info("Player: no file after this one in its folder")
            else:
                log.info("Player: the next file of the folder")
                self._start_local(session.following, from_next=True, window=window)
            return
        following = next_item(session.key, session.info.episodes)
        if following is None:
            log.info("Player: no episode after this one")
            return
        log.info("Player: the next episode")
        if not by_hand:
            self._mark_watched(session)
        self._start_play(following.key, from_next=True, window=window)

    def _want_previous(self, window: _Window, session: _Session) -> None:
        if session is not window.sessions[-1]:
            return
        before = previous_item(session.key, session.info.episodes)
        if before is None:
            log.info("Player: no episode before this one")
            return
        log.info("Player: the episode before")
        self._start_play(before.key, from_next=True, window=window)

    def _want_episode(self, window: _Window, session: _Session, index: int) -> None:
        if session is not window.sessions[-1]:
            return
        episodes = session.info.episodes
        if not 0 <= index < len(episodes) or episodes[index].key == session.key:
            return
        log.info("Player: an episode picked in the player")
        self._start_play(episodes[index].key, from_next=False, window=window)

    def _happened(self, message: Happened) -> None:
        """Something the player wants written down: its kind's words and how often this run, nothing else."""
        kind = message.kind if message.kind in HAPPENED_KINDS else ""
        self._happenings[kind] = self._happenings.get(kind, 0) + 1
        log.info("Player: %s (%d so far)", happened_text(message.kind), self._happenings[kind])

    def _dropped(self, window: _Window, path: str) -> None:
        """A file dropped on the player: played as one from "Open with", or a Notice when it isn't a video."""
        suffix = ntpath.splitext(path)[1].casefold()
        if suffix in SUBTITLE_SUFFIXES:
            log.info("Player: a subtitle file was dropped on it")
            _send_now(window.process, LoadSubtitle(path=path))
            _send_now(window.process, Notice(text=t(SUBTITLE_FILE_TEXT)))
            return
        if suffix not in VIDEO_SUFFIXES:
            log.info("Player: something that isn't a video was dropped on it")
            _send_now(window.process, Notice(text=t(NOT_A_VIDEO_TEXT)))
            return
        log.info("Player: a file was dropped on it")
        self._start_local(path, from_next=False)

    async def _subtitles_beside(self, folder: str, path: str) -> tuple[str, ...]:
        """The languages that have a full subtitle file beside `path` (none when the folder doesn't answer)."""
        try:
            names = await asyncio.wait_for(asyncio.to_thread(self._subtitle_names_in, folder), PATH_TIMEOUT_S)
        except (TimeoutError, OSError):
            return ()
        return full_languages(path, names)

    async def _store_always(self, message: AlwaysPick) -> None:
        try:
            await self._server.always(message.kind, message.language)
        except ServerProblem as problem:
            log.info("Player: Always pick for %s kept for this run (%s)", message.kind, problem.kind)
        else:
            log.info("Player: Always pick for %s changed", message.kind)

    async def _find_file_subtitles(
        self, window: _Window, session: _Session, language: str, other: bool = False
    ) -> None:
        """Find subtitles for a file: the AirGrabber server on this PC (MediaForge saves it beside the file), loaded
        by its path; else the outcome in words."""
        finder, path = self._file_subtitles, session.info.path
        found: str | None = None
        text: str | None = None
        if finder is None or not path:  # its menu has no Find subtitles: a window from before asked
            text = t(SUBTITLES_UNAVAILABLE_TEXT)
        else:
            try:
                answer = await finder.fetch(path, language, other=other)
            except ServerProblem as problem:
                log.info("Player: subtitles for a file weren't found (%s)", problem.kind)
                if problem.kind == "unsupported":
                    text = t(SUBTITLES_UNAVAILABLE_TEXT)
                elif problem.kind == "unavailable" and problem.message:
                    text = problem.message  # the server's own words, already translated
                else:
                    text = problem_text(problem)
            else:
                log.info("Player: subtitles for a file: %s", answer.outcome)
                if other and answer.outcome == "already":
                    answer = replace(answer, outcome="no_more")  # a server that doesn't know "other" says "already"
                if answer.outcome in ("saved", "already") and answer.path:
                    found = answer.path
                text = None if found else subtitle_text(answer)
        if window.closing or not window.sessions or window.sessions[-1] is not session:
            return  # another video by now
        if found is not None:
            await _send(window.process, LoadSubtitle(path=found))
        elif text:
            await _send(window.process, Notice(text=text))

    async def _find_subtitles(
        self, window: _Window, session: _Session, language: str, other: bool = False
    ) -> None:
        """Find subtitles: the server's file beside a linked video first, else MediaForge's on the server."""
        found: str | None = None
        name = ""
        text: str | None = None
        # Only a plain file answers: a forced one alone is what the video started with, a person asking again wants more.
        beside = None
        if session.from_link and not other:  # asking for others goes to the server: the files beside are what is there
            beside = subtitle_in(language, session.info.subtitles, forced_too=False)
        forced = False
        if beside is not None:
            log.info("Player: subtitles from the server's files beside the video")
            found = beside.url
            name, forced = subtitle_name(beside), beside.forced
        else:
            try:
                answer = await self._server.subtitles(session.key, language, other=other)
            except ServerProblem as problem:
                log.info("Player: subtitles weren't found (%s)", problem.kind)
                text = t(NOT_YET_TEXT) if problem.kind == "unsupported" else problem_text(problem)
            else:
                log.info("Player: subtitles: %s", answer.outcome)
                if answer.outcome in ("saved", "already"):
                    if not session.from_link and answer.path:
                        found = answer.path
                    elif answer.subtitle is not None:
                        found = answer.subtitle.url
                        name, forced = subtitle_name(answer.subtitle), answer.subtitle.forced
                text = None if found else subtitle_text(answer)
        if window.closing or not window.sessions or window.sessions[-1] is not session:
            return  # another video by now
        if found is not None:
            await _send(window.process, LoadSubtitle(path=found, name=name, forced=forced))
        elif text:
            await _send(window.process, Notice(text=text))

    # -- helpers -----------------------------------------------------------------------------------------------------

    def _job(self, coro: Coroutine[Any, Any, Any], name: str) -> asyncio.Task[Any]:
        task = asyncio.get_running_loop().create_task(coro, name=name)
        self._jobs.add(task)
        task.add_done_callback(self._done)
        return task

    def _done(self, task: asyncio.Task[Any]) -> None:
        self._jobs.discard(task)
        self._failed(task)

    @staticmethod
    def _failed(task: asyncio.Task[Any]) -> None:
        if not task.cancelled() and task.exception() is not None:
            exc = task.exception()
            log.error("The player's %s failed (%s)", task.get_name(), type(exc).__name__, exc_info=exc)

    def _say(self, text: str, *, kind: str = "") -> None:
        """Over the video while a window is open, else to the desktop app. `kind`: the reason in a word (the app's
        own log keeps it, never the words): a `problem` line's `why`."""
        window = self._window
        if window is not None and not window.closing and _send_now(window.process, Notice(text=text)):
            return
        if kind:
            self._emit("problem", text=text, why=kind)
        else:
            self._emit("problem", text=text)


def _why(exc: BaseException) -> str:
    return exc.kind if isinstance(exc, ServerProblem) else type(exc).__name__


async def _send(process: PlayerProcess, message: Message) -> bool:
    stdin = process.stdin
    if stdin is None:
        return False
    try:
        stdin.write((encode(message) + "\n").encode("ascii"))
        await stdin.drain()
    except (OSError, RuntimeError):
        return False
    return True


def _send_now(process: PlayerProcess, message: Message) -> bool:
    stdin = process.stdin
    if stdin is None:
        return False
    try:
        stdin.write((encode(message) + "\n").encode("ascii"))
    except (OSError, RuntimeError):
        return False
    return True


async def _exit_code(process: PlayerProcess) -> int | None:
    try:
        return await asyncio.wait_for(process.wait(), END_TIMEOUT_S)
    except TimeoutError:
        _kill(process)
        return None


def _close_input(process: PlayerProcess) -> None:
    stdin = process.stdin
    if stdin is not None:
        with contextlib.suppress(OSError, RuntimeError):
            stdin.close()


def _kill(process: PlayerProcess) -> None:
    if process.returncode is None:
        with contextlib.suppress(OSError):
            process.kill()
