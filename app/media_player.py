"""AirGrabber's own video player, in a process of its own: `python -m app.media_player [look]`.

The app (app/ui/media_player.py) starts it on ▶ Play and keeps it for later videos. The player
is a view only: it reads JSON lines on stdin (app/media_protocol.py: `Play`, `LoadSubtitle`,
`Notice`) and writes event lines on stdout (`Ready` once the window and the engine are up, then
`Position`, `Stopped`, `Ended`, `WantNext`, `WantPrevious`, `FindSubtitles`, `Tracks`,
`AlwaysPick`, `OpenFile`, `Happened`). Plex, the
network and AirGrabber's settings stay in the app; nothing secret ever reaches this process.
When stdin ends (the app closing it, or the app ending) the window closes.

The look comes on the command line, as for the trailer player (`parse_options`): the colours
as #rrggbb (theme.py's dark halves; anything else keeps the default), every text already in the
app's language (`TEXTS`' names as options: `text_arguments(t)` builds them), and `--engine`,
the VLC folder holding libvlc.dll (app/services/vlc_engine.py's `Engine.folder`).

The window (app/media_player_window.py, customtkinter) shows the video through libVLC
(`VlcEngine`, python-vlc, imported in `main` only) behind `EngineSeam`, which the tests fake.
This process may use threads, and does: the stdin reader (`read_input`) and the engine's own
thread (`EngineWorker`: every libVLC call, so a call that hangs on a stalled share never blocks
Tk) hand their news to Tk only through one `queue.Queue` the window polls; libVLC's end event
does the same. Automatic garbage collection is off, Tk's thread collects on a timer
(app/ui/gc_guard.py, CLAUDE.md's D6), so a cycle holding a Tk object is never freed on the
other threads. Stdlib only at import time (the app and the tests import this module).
Never printed or logged: a path, a file name, a title.
"""

from __future__ import annotations

import argparse
import ctypes
import dataclasses
import json
import os
import queue
import re
import sys
import threading
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from types import MappingProxyType
from typing import Any, Protocol, TypeAlias

from app.i18n import N_, number
from app.identity import PLAYER_NAME
from app.media_player_logic import (
    BRIGHTNESS,
    NORMAL_SIZE,
    SUBTITLE_SIZES,
    VOICE_BANDS,
    VOLUME_MAX,
    VOICE_PREAMP,
    Chapter,
    Track,
    fill_aspect,
)
from app.media_preview import PreviewFrame
from app.media_protocol import Message, decode

EXIT_CLOSED = 0  # shown, then closed
EXIT_NO_ENGINE = 2  # libVLC (python-vlc, libvlc.dll) didn't start
EXIT_USAGE = 3  # bad arguments
EXIT_FAILED = 4  # the window failed otherwise
EXIT_CODES = {
    EXIT_CLOSED: "closed",
    EXIT_NO_ENGINE: "the engine didn't start",
    EXIT_USAGE: "bad arguments",
    EXIT_FAILED: "failed",
}

SETTINGS_FILE = "media-player.json"  # in the data folder: {"geometry": [x, y, w, h], "on_top": …}
POLL_S = 0.25  # how often the engine thread asks libVLC where it is
QUICK_POLL_S = 0.05  # ... while a new video's sound tracks aren't in yet: the start sound is chosen as soon as they are
QUICK_POLLS = 60  # the most quick polls (3 s) of one video
SIZE_WAIT_POLLS = 12  # polls without a picture size before it is called sound alone (the mini player's shape)
OUTPUT_TRIES = 4  # polls (≈1 s) the chosen sound output is said again once a video plays
OUTPUT_CHECK_POLLS = 20  # every this many polls (≈5 s) a chosen sound output is checked to be still there
RELEASE_WAIT_S = 0.5  # how long a closed window waits for libVLC to let go (then the exit)

_HEX = re.compile(r"#[0-9A-Fa-f]{6}")
_PLACEHOLDER = re.compile(r"\{(\w+)\}")

# The texts the window shows, by option name: the English here, the app's language on the
# command line (`text_arguments`). Placeholders are filled by name (`Look.text`).
TEXTS: Mapping[str, str] = MappingProxyType(
    {
        "close_tip": N_("Close (Ctrl+W)"),
        "play_tip": N_("Play (Space)"),
        "pause_tip": N_("Pause (Space)"),
        "back_tip": N_("Back 10 seconds (←)"),
        "forward_tip": N_("Forward 30 seconds (→)"),
        "mute_tip": N_("Mute (M)"),
        "unmute_tip": N_("Sound on (M)"),
        "full_screen_tip": N_("Full screen (F)"),
        "window_tip": N_("Leave full screen (Esc)"),
        "on_top_tip": N_("Stay on top"),
        "mini_tip": N_("Mini player (Ctrl+H)"),
        "back_to_window_tip": N_("Back to the window (Ctrl+H)"),
        "close_mini_tip": N_("Close"),
        "previous_tip": N_("Previous episode (P)"),
        "next_tip": N_("Next episode (N)"),
        "subtitle_delay": N_("Subtitles {delay} ms"),
        "audio_delay": N_("Audio {delay} ms"),
        "speed": N_("Speed {speed}×"),
        "fill": N_("Fill the window"),
        "fit": N_("Show the whole picture"),
        "sync": N_("Sync… ({keys})"),
        "sync_earlier": N_("{ms} ms earlier ({key})"),
        "sync_later": N_("{ms} ms later ({key})"),
        "sync_reset": N_("Back to 0 ms"),
        "audio": N_("Audio"),
        "subtitles": N_("Subtitles"),
        "subtitles_off": N_("Off"),
        "find_subtitles": N_("Find subtitles…"),
        "find_others": N_("{language} (find others)"),
        "foreign_lines": N_("{label} · foreign speech only"),
        "only_foreign": N_("Foreign speech only"),
        "looking": N_("Looking for subtitles…"),
        "always_pick": N_("Always pick: {language}"),
        "video_default": N_("The video's own"),
        "track": N_("Track {number}"),
        "resume": N_("Resume from {time}"),
        "start_over": N_("Start over"),
        "skip_intro": N_("Skip intro"),
        "next_episode": N_("Next episode {label} in {n}…"),
        "play_now": N_("Play now"),
        "cancel": N_("Cancel"),
        "dutch": N_("Dutch"),
        "english": N_("English"),
        "german": N_("German"),
        "french": N_("French"),
        "spanish": N_("Spanish"),
        # Round 3 (owner, 2026-11-21): the More menu, clearer voices, the picture, the sleep
        # timer, chapters, the subtitles' size and the keys' list.
        "more_tip": N_("Settings"),
        "voices": N_("Clearer voices (D)"),
        "voices_on": N_("Clearer voices on"),
        "voices_off": N_("Clearer voices off"),
        "picture": N_("Picture: {level} (L)"),
        "picture_notice": N_("Picture: {level}"),
        "picture_normal": N_("Normal"),
        "picture_brighter": N_("Brighter"),
        "picture_brightest": N_("Brightest"),
        "fill_entry": N_("Fill the window (A)"),
        "chapters": N_("Chapters (PgUp / PgDn)"),
        "chapter": N_("Chapter {number}"),
        "sleep": N_("Sleep timer: {state} (T)"),
        "sleep_notice": N_("Sleep timer: {state}"),
        "sleep_off": N_("Off"),
        "sleep_end": N_("End of this video"),
        "sleep_minutes": N_("{n} min"),
        "sleep_left": N_("{n} min left"),
        "sleep_paused": N_("Sleep timer: paused"),
        "subtitle_size": N_("Size: {size}"),
        "subtitle_size_notice": N_("Subtitles: {size}"),
        "size_small": N_("Small"),
        "size_normal": N_("Normal"),
        "size_large": N_("Large"),
        "size_extra": N_("Extra large"),
        "subtitles_higher": N_("Higher on the screen"),
        "shortcuts_entry": N_("Keyboard shortcuts (?)"),
        "shortcuts_title": N_("Keyboard shortcuts"),
        "key_space": N_("Space"),
        "key_double": N_("F / double-click"),
        "key_hold_mouse": N_("Hold the mouse"),
        "key_pause": N_("Play / pause"),
        "key_jumps": N_("Back 10 s / forward 30 s"),
        "key_volume": N_("Louder / softer"),
        "key_mute": N_("Mute"),
        "key_full": N_("Full screen"),
        "key_mini": N_("Mini player"),
        "key_escape": N_("Leave full screen"),
        "key_episodes": N_("Next / previous episode"),
        "key_chapters": N_("Previous / next chapter"),
        "key_tracks": N_("Next subtitles / sound track"),
        "key_subtitle_sync": N_("Subtitles earlier / later"),
        "key_audio_sync": N_("Sound earlier / later"),
        "key_speed": N_("Slower / faster / normal speed"),
        "key_fill": N_("Fill the window / whole picture"),
        "key_voices": N_("Clearer voices"),
        "key_brighter": N_("Brighter picture"),
        "key_sleep": N_("Sleep timer"),
        "key_hold": N_("Faster while held"),
        "key_close": N_("Close"),
        "key_list": N_("This list"),
        # Round 4 (owner, 2026-11-21)
        "ends_at": N_("Ends at {time}"),
        "skip_credits": N_("Skip credits"),
        "episodes": N_("Episodes"),
        "season": N_("Season {n}"),
        "specials": N_("Specials"),
        "paused_locked": N_("Paused: this PC was locked"),
        "paused_sound": N_("Paused: the headphones or speakers went away"),
        # Round 5 (owner, 2026-12-22): the sound output, the picture's shape, repeat and screenshots.
        "sound_entry": N_("Sound output…"),
        "sound_default": N_("Windows' choice"),
        "sound_notice": N_("Sound: {output}"),
        "sound_lost": N_("That sound output went away: back to Windows' choice"),
        "shape_entry": N_("Picture shape: {shape}"),
        "shape_notice": N_("Picture shape: {shape}"),
        "loop_entry": N_("Repeat this video (R)"),
        "loop_on": N_("Repeating this video"),
        "loop_off": N_("Not repeating"),
        "screenshot_entry": N_("Screenshot (S)"),
        "screenshot_saved": N_("Screenshot saved in your Pictures folder"),
        "screenshot_failed": N_("The screenshot couldn't be saved"),
        "key_screenshot": N_("Screenshot"),
        "key_loop": N_("Repeat this video"),
        "read_failed": N_("The video stopped part-way: the network or the share may have dropped. Press play to carry on."),
    }
)

# Always pick's and Find subtitles' languages: (code, the TEXTS name of the language's name).
LANGUAGES: tuple[tuple[str, str], ...] = (
    ("nl", "dutch"),
    ("en", "english"),
    ("de", "german"),
    ("fr", "french"),
    ("es", "spanish"),
)


@dataclass(frozen=True, slots=True)
class Look:
    """The window's colours (#rrggbb: theme.py's dark halves, from the app) and texts (already
    in the app's language, by TEXTS' names)."""

    background: str = "#10161C"  # theme.BG: the frame around the video
    surface: str = "#1D242B"  # theme.SURFACE: the control bands and cards
    accent: str = "#4E6A85"  # theme.ACCENT: the seek bar, the main buttons
    accent_hover: str = "#427839"  # theme.ACCENT_HOVER
    foreground: str = "#FFFFFF"  # theme.TEXT
    muted: str = "#A4B2C6"  # theme.TEXT_MUTED
    title: str = PLAYER_NAME  # the player's name: the title before the first video, then "Beam — <video>"
    texts: Mapping[str, str] = field(default_factory=lambda: dict(TEXTS))
    decimal_mark: str = "."  # the app's language's (app.i18n.number): "1.25×", Dutch "1,25×"

    def text(self, name: str, **values: object) -> str:
        """The text `name` with its placeholders filled ("{time}" → values["time"]); braces
        that name no value stay as they are."""
        template = self.texts.get(name, TEXTS.get(name, name))

        def fill(match: re.Match[str]) -> str:
            key = match.group(1)
            return str(values[key]) if key in values else match.group(0)

        return _PLACEHOLDER.sub(fill, template)


_COLOUR_OPTIONS = ("background", "surface", "accent", "accent_hover", "foreground", "muted")


@dataclass(frozen=True, slots=True)
class Options:
    look: Look
    engine_folder: str | None
    accent: str = ""  # an accent colour's name (Settings › Looks) the colours follow, from the standalone host


def _option(name: str) -> str:
    return "--" + name.replace("_", "-")


def text_arguments(translate: Callable[[str], str]) -> list[str]:
    """The texts' options in the app's language (`translate`: the app's `t`), and its decimal
    mark (`--decimal-mark`, from app.i18n.number: the speed's notice)."""
    arguments: list[str] = []
    for name, english in TEXTS.items():
        arguments += [_option(name), translate(english)]
    return [*arguments, "--decimal-mark", number(0.5)[1]]


def parse_options(argv: Sequence[str]) -> Options | None:
    """The command line; None when it isn't usable."""
    parser = argparse.ArgumentParser(prog="media_player", add_help=False, exit_on_error=False)
    defaults = Look()
    for name in (*_COLOUR_OPTIONS, "title"):
        parser.add_argument(_option(name), dest=name, default=getattr(defaults, name))
    for name in TEXTS:
        parser.add_argument(_option(name), dest="text_" + name, default=None)
    parser.add_argument("--engine", dest="engine", default=None)
    parser.add_argument("--accent-name", dest="accent_name", default="")
    parser.add_argument("--decimal-mark", dest="decimal_mark", default=defaults.decimal_mark)
    try:
        namespace, _unknown = parser.parse_known_args(list(argv))
    except (argparse.ArgumentError, SystemExit):
        return None
    colours: dict[str, str] = {}
    for name in _COLOUR_OPTIONS:
        value = str(getattr(namespace, name))
        colours[name] = value if _HEX.fullmatch(value) else getattr(defaults, name)
    texts = dict(TEXTS)
    for name in TEXTS:
        value = getattr(namespace, "text_" + name)
        if isinstance(value, str) and value.strip():
            texts[name] = value
    mark = namespace.decimal_mark
    mark = mark if mark in (".", ",") else defaults.decimal_mark
    look = Look(**colours, title=str(namespace.title), texts=texts, decimal_mark=mark)
    engine = namespace.engine if isinstance(namespace.engine, str) and namespace.engine else None
    accent = namespace.accent_name if isinstance(namespace.accent_name, str) else ""
    return Options(look=look, engine_folder=engine, accent=accent)


def look_for_accent(look: Look, accent: str) -> Look:
    """`look` in the colours of accent colour `accent` (a name from Settings › Looks, as the server says it);
    `look` itself when the name isn't one. Imports the theme: only in the window's process."""
    if not accent:
        return look
    from app.models import Accent
    from app.ui import theme

    try:
        chosen = Accent(accent)
    except ValueError:
        return look
    options = theme.player_colour_options(chosen)
    worn = look
    for option, value in zip(options[::2], options[1::2], strict=True):
        name = option[2:].replace("-", "_")
        if name in _COLOUR_OPTIONS and _HEX.fullmatch(value):
            worn = dataclasses.replace(worn, **{name: value})  # type: ignore[arg-type]
    return worn


# -- the engine ----------------------------------------------------------------------------------


Output: TypeAlias = tuple[str, str]  # a sound output: (libVLC's id for it, its name)


class EngineSeam(Protocol):
    """What the window asks of libVLC (`VlcEngine`; the tests' FakeEngine). Called only on the
    engine's own thread (`EngineWorker`), except `on_end`, once, before the first video."""

    def load(self, path: str) -> None:
        """Make `path` the video (not playing yet; a `seek` before `play` is where it starts)."""
        ...

    def play(self) -> None: ...

    def pause(self) -> None: ...

    def seek(self, ms: int) -> None: ...

    def position_ms(self) -> int:
        """Where it is (may block on a stalled share)."""
        ...

    def duration_ms(self) -> int:
        """How long it is (0 while unknown)."""
        ...

    def audio_tracks(self) -> list[Track]: ...

    def audio_current(self) -> int:
        """The sound track libVLC plays (what the file asks for, else its first); -1 when it plays none yet."""
        ...

    def subtitle_tracks(self) -> list[Track]:
        """The subtitle tracks (not "off": that is SUBTITLES_OFF)."""
        ...

    def set_audio(self, track_id: int) -> None: ...

    def set_subtitle(self, track_id: int) -> None:
        """Show subtitle track `track_id` (SUBTITLES_OFF: none)."""
        ...

    def add_subtitle(self, path: str) -> None:
        """Load a subtitle file and show it."""
        ...

    def volume(self, level: int) -> None:
        """0–VOLUME_MAX (above 100 libVLC amplifies)."""
        ...

    def mute(self, on: bool) -> None: ...

    def set_spu_delay(self, us: int) -> None:
        """The subtitles' delay in microseconds (later when positive; 0 in sync). Only while
        a video plays (libVLC has no input otherwise); a new video starts at 0."""
        ...

    def set_audio_delay(self, us: int) -> None:
        """The sound's delay in microseconds, as `set_spu_delay`."""
        ...

    def set_rate(self, rate: float) -> None:
        """The speed (1.0 normal). libVLC keeps it for the next video."""
        ...

    def set_fill(self, on: bool, width: int, height: int) -> None:
        """Fill: the picture cropped to the video window's shape (`width` × `height`, its
        pixels) and scaled to fit it; off: Fit, the whole picture."""
        ...

    def attach(self, hwnd: int) -> None:
        """Draw the video into window `hwnd` (Tk's `winfo_id()`)."""
        ...

    def release(self) -> None: ...

    def on_end(self, callback: Callable[[], None]) -> None:
        """Call `callback` (on libVLC's own thread) when a video plays to its end."""
        ...

    def chapters(self) -> list[Chapter]:
        """The video's chapters (start, name), in order; [] without any (polled)."""
        ...

    def set_voices(self, on: bool) -> None:
        """Clearer voices (VOICE_BANDS) on or off; at once, kept for the next video."""
        ...

    def set_brightness(self, level: int) -> None:
        """BRIGHTNESS[level] (0: the picture as it is); at once, kept for the next video."""
        ...

    def restyle(self, size: int, raised: bool) -> None:
        """The subtitles at SUBTITLE_SIZES[size], `raised` RAISED_MARGIN higher. libVLC takes
        these only when it starts: a fresh one, drawing into the same window, with the sound
        and the picture as they were and no video (the window opens it again where it was)."""
        ...

    def sound_outputs(self) -> list[Output]:
        """The sound outputs libVLC knows (device id, name), without Windows' own choice (id "")."""
        ...

    def set_sound_output(self, device: str) -> None:
        """Play through output `device` (from `sound_outputs`); "" Windows' choice. Kept for the next video."""
        ...

    def output_lost(self) -> bool:
        """Whether the chosen output is no longer there: then it is back on Windows' choice (asked every
        few seconds while a video plays; False without a chosen output or when libVLC can't list them)."""
        ...

    def set_aspect(self, ratio: str) -> None:
        """The picture's shape ("16:9", "4:3"…; "" the video's own), unless Fill is on."""
        ...

    def snapshot(self, path: str) -> bool:
        """Save the picture as the PNG `path` (its folder made); whether libVLC took it."""
        ...

    def video_size(self) -> tuple[int, int]:
        """The picture's width and height in pixels as libVLC reads them ((0, 0) while unknown, and for
        sound alone). Polled."""
        ...


class VlcEngine:
    """EngineSeam on python-vlc. A thin adapter: everything the player decides lives in the
    window. `start` raises when the binding or libvlc.dll can't be loaded."""

    def __init__(self, vlc: Any, instance: Any, arguments: Sequence[str] = ()) -> None:
        self._vlc = vlc
        self._instance = instance
        self._arguments = list(arguments)  # libVLC's start (`restyle` adds the subtitles' look)
        self._player = instance.media_player_new()
        self._media: Any = None
        self._path = ""
        self._started = False
        self._hwnd = 0
        self._on_end: list[Callable[[], None]] = []
        self._voices = False
        self._brightness = 0
        self._chapters: tuple[Any, int, list[Chapter]] | None = None  # (media, count, chapters)
        self._output = ""  # the chosen sound output's id ("": Windows' choice)
        self._output_tries = 0  # polls left to say it again (libVLC has no sound output until a video plays)
        self._aspect: str | None = None  # the picture's shape (None: the video's own)
        self._filled = False  # Fill is on (its crop wants the video's own shape)

    @classmethod
    def start(cls, folder: str | None) -> VlcEngine:
        """libVLC from `folder` (the VLC folder holding libvlc.dll; None: python-vlc looks)."""
        arguments = ["--no-video-title-show", "--quiet"]
        if folder:
            os.environ["PYTHON_VLC_LIB_PATH"] = str(Path(folder) / "libvlc.dll")
            os.environ["PYTHON_VLC_MODULE_PATH"] = str(Path(folder) / "plugins")
            if hasattr(os, "add_dll_directory"):
                os.add_dll_directory(folder)
            arguments.append("--plugin-path=" + str(Path(folder) / "plugins"))
        try:
            import vlc  # optional (requirements.txt), in this process only

            instance = vlc.Instance(*arguments)
        except BaseException as exc:  # python-vlc's find_lib may sys.exit(1) without a libvlc
            raise OSError("libVLC didn't start") from exc
        if instance is None:
            raise OSError("libVLC didn't start")
        return cls(vlc, instance, arguments)

    def load(self, path: str) -> None:
        self._path = path
        self._set_media(path)
        self._started = False
        self._output_tries = OUTPUT_TRIES if self._output else 0

    def _set_media(self, path: str) -> None:
        """A fresh media for `path` (no start time on it), the one before released."""
        previous = self._media
        # A play link (only from the standalone player's host, app/player_host) is a location.
        if is_link(path):
            self._media = self._instance.media_new_location(path)
        else:
            self._media = self._instance.media_new_path(path)
        self._player.set_media(self._media)
        if previous is not None:
            previous.release()

    def play(self) -> None:
        if self._player.get_state() == self._vlc.State.Ended and self._path:
            # Played to the end: again from the beginning, so a fresh media without the
            # `:start-time` the first start may have had (libVLC plays an ended one only anew).
            self._player.stop()
            self._set_media(self._path)
        self._player.play()
        self._started = True

    def pause(self) -> None:
        self._player.set_pause(1)

    def seek(self, ms: int) -> None:
        if not self._started and self._media is not None:
            # Not playing yet: libVLC can't seek, so the video starts there instead.
            self._media.add_option(f":start-time={max(0, ms) / 1000:.3f}")
            return
        self._player.set_time(max(0, ms))

    def position_ms(self) -> int:
        self._say_output_again()
        return max(0, int(self._player.get_time()))

    def _say_output_again(self) -> None:
        """The chosen sound output, said to libVLC again for a few polls once a video plays (it has no
        sound output before then, and a new video may open a fresh one)."""
        if self._output_tries <= 0 or not self._output:
            return
        if self._player.get_state() not in (self._vlc.State.Playing, self._vlc.State.Paused):
            return
        self._output_tries -= 1
        self._player.audio_output_device_set(None, self._output)

    def duration_ms(self) -> int:
        return max(0, int(self._player.get_length()))

    def audio_tracks(self) -> list[Track]:
        return self._tracks(self._player.audio_get_track_description())

    def audio_current(self) -> int:
        return int(self._player.audio_get_track())

    def subtitle_tracks(self) -> list[Track]:
        return self._tracks(self._player.video_get_spu_description())

    def set_audio(self, track_id: int) -> None:
        self._player.audio_set_track(track_id)

    def set_subtitle(self, track_id: int) -> None:
        self._player.video_set_spu(track_id)

    def add_subtitle(self, path: str) -> None:
        uri = path if is_link(path) else Path(path).as_uri()  # a link: the standalone host's
        self._player.add_slave(self._vlc.MediaSlaveType.subtitle, uri, True)

    def volume(self, level: int) -> None:
        self._player.audio_set_volume(max(0, min(VOLUME_MAX, level)))

    def mute(self, on: bool) -> None:
        self._player.audio_set_mute(on)

    def set_spu_delay(self, us: int) -> None:
        self._player.video_set_spu_delay(us)

    def set_audio_delay(self, us: int) -> None:
        self._player.audio_set_delay(us)

    def set_rate(self, rate: float) -> None:
        self._player.set_rate(rate)

    def set_fill(self, on: bool, width: int, height: int) -> None:
        # Cropped to the window's shape, then fitted (scale 0): the window filled, nothing
        # stretched. Fit: no crop, scale 0. The aspect stays the video's own.
        crop = fill_aspect(width, height) if on else None
        self._filled = on
        self._player.video_set_aspect_ratio(None if on else self._aspect)  # a chosen shape only in Fit
        self._player.video_set_crop_geometry(crop)
        self._player.video_set_scale(0)

    def set_aspect(self, ratio: str) -> None:
        self._aspect = ratio or None
        if not self._filled:
            self._player.video_set_aspect_ratio(self._aspect)

    def video_size(self) -> tuple[int, int]:
        size = self._player.video_get_size(0)
        width, height = int(size[0]), int(size[1])
        return (width, height) if width > 0 and height > 0 else (0, 0)

    def sound_outputs(self) -> list[Output]:
        first = self._player.audio_output_device_enum()
        found: list[Output] = []
        try:
            node = first
            while node:
                device = node.contents
                found.append((_text_of(device.device), _text_of(device.description)))
                node = device.next
        finally:
            if first:
                self._vlc.libvlc_audio_output_device_list_release(first)
        return [(device, name) for device, name in found if device]

    def set_sound_output(self, device: str) -> None:
        self._output = device
        self._output_tries = OUTPUT_TRIES if device else 0
        self._player.audio_output_device_set(None, device)  # "": back to Windows' choice

    def output_lost(self) -> bool:
        if not self._output:
            return False
        outputs = self.sound_outputs()
        if not outputs or any(device == self._output for device, _name in outputs):
            return False  # still there (or libVLC can't say: no news)
        self.set_sound_output("")
        return True

    def snapshot(self, path: str) -> bool:
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        return int(self._player.video_take_snapshot(0, path, 0, 0)) == 0

    def attach(self, hwnd: int) -> None:
        self._hwnd = hwnd
        self._player.set_hwnd(hwnd)
        # The window gets the mouse (double-click, the pointer that shows the controls) and
        # the keys, not libVLC's own handling.
        self._player.video_set_mouse_input(False)
        self._player.video_set_key_input(False)

    def preview(self) -> Any:
        """The seek bar's pictures (app/media_preview.py's VlcPreview) from this instance."""
        from app.media_preview import VlcPreview

        return VlcPreview(self._vlc, self._instance)

    def release(self) -> None:
        self._player.stop()
        self._player.release()
        self._instance.release()

    def on_end(self, callback: Callable[[], None]) -> None:
        self._on_end.append(callback)
        self._listen(callback)

    def _listen(self, callback: Callable[[], None]) -> None:
        events = self._player.event_manager()
        events.event_attach(self._vlc.EventType.MediaPlayerEndReached, lambda _event: callback())

    def chapters(self) -> list[Chapter]:
        # libVLC's count first (cheap); the descriptions only when it changes, and given back
        # (python-vlc's own call never frees them).
        count = int(self._player.get_chapter_count())
        kept = self._chapters
        if kept is not None and kept[0] is self._media and kept[1] == count:
            return kept[2]
        found: list[Chapter] = []
        if count > 1:
            vlc = self._vlc
            # libVLC fills in an array of pointers; python-vlc types it one level short.
            first = ctypes.POINTER(vlc.ChapterDescription)()
            n = int(
                vlc.libvlc_media_player_get_full_chapter_descriptions(
                    self._player, -1, ctypes.byref(first)
                )
            )
            described = ctypes.cast(first, ctypes.POINTER(ctypes.POINTER(vlc.ChapterDescription)))
            try:
                for index in range(max(0, n)):
                    chapter = described[index].contents
                    name = chapter.name or b""
                    text = name.decode("utf-8", "replace") if isinstance(name, bytes) else str(name)
                    found.append((max(0, int(chapter.time_offset)), text.strip()))
            finally:
                if n > 0:
                    vlc.libvlc_chapter_descriptions_release(described, n)
        found.sort()
        self._chapters = (self._media, count, found)
        return found

    def set_voices(self, on: bool) -> None:
        self._voices = on
        self._apply_voices()

    def _apply_voices(self) -> None:
        if not self._voices:
            self._player.set_equalizer(None)
            return
        equalizer = self._vlc.AudioEqualizer()
        equalizer.set_preamp(VOICE_PREAMP)
        for band, amp in enumerate(VOICE_BANDS):
            equalizer.set_amp_at_index(amp, band)
        self._player.set_equalizer(equalizer)  # libVLC copies it
        equalizer.release()

    def set_brightness(self, level: int) -> None:
        self._brightness = max(0, min(len(BRIGHTNESS) - 1, level))
        self._apply_brightness()

    def _apply_brightness(self) -> None:
        option = self._vlc.VideoAdjustOption
        if not self._brightness:
            self._player.video_set_adjust_int(option.Enable, 0)
            return
        brightness, gamma = BRIGHTNESS[self._brightness]
        self._player.video_set_adjust_int(option.Enable, 1)
        self._player.video_set_adjust_float(option.Brightness, brightness)
        self._player.video_set_adjust_float(option.Gamma, gamma)

    def restyle(self, size: int, raised: bool) -> None:
        from app.media_player_logic import RAISED_MARGIN

        scale = SUBTITLE_SIZES[max(0, min(len(SUBTITLE_SIZES) - 1, size))]
        look = [f"--sub-text-scale={scale}"] if size != NORMAL_SIZE else []
        if raised:
            look.append(f"--sub-margin={RAISED_MARGIN}")
        instance = self._vlc.Instance(*self._arguments, *look)
        if instance is None:
            raise OSError("libVLC didn't start")
        old_player, old_instance, old_media = self._player, self._instance, self._media
        old_player.stop()
        old_player.release()
        if old_media is not None:
            old_media.release()
        old_instance.release()  # the seek bar's pictures keep theirs until they let go
        self._instance = instance
        self._player = instance.media_player_new()
        self._media = None
        self._path = ""
        self._started = False
        self._chapters = None
        if self._hwnd:
            self.attach(self._hwnd)
        for callback in self._on_end:
            self._listen(callback)
        if self._voices:
            self._apply_voices()
        if self._brightness:
            self._apply_brightness()
        if self._output:
            self.set_sound_output(self._output)

    @staticmethod
    def _tracks(described: Any) -> list[Track]:
        """libVLC's (id, name) list without its "Disable" entry (id -1)."""
        tracks: list[Track] = []
        for track_id, name in described or ():
            if int(track_id) < 0:
                continue
            text = name.decode("utf-8", "replace") if isinstance(name, bytes) else str(name)
            tracks.append(Track(int(track_id), _language_in(text), text))
        return tracks


def _text_of(value: object) -> str:
    """libVLC's C string (bytes, or None) as text."""
    if isinstance(value, bytes):
        return value.decode("utf-8", "replace")
    return "" if value is None else str(value)


_BRACKET = re.compile(r"\[([^\[\]]+)\]\s*$")


def is_link(place: str) -> bool:
    """`place` is an http(s) play link from the AirGrabber server (the standalone host's), not a
    file."""
    return place[:8].casefold().startswith(("http://", "https://"))


def _language_in(name: str) -> str:
    """libVLC's track names end in "[English]": that part, else ""."""
    match = _BRACKET.search(name)
    return match.group(1) if match else ""


# -- what reaches Tk's thread -------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Incoming:
    """A message from the app."""

    message: Message


@dataclass(frozen=True, slots=True)
class InputEnded:
    """Stdin reached its end: the app closed this player, or ended."""


@dataclass(frozen=True, slots=True)
class Tick:
    """Where video `generation` is; `done`: how many engine jobs had run by then."""

    generation: int
    ms: int
    duration_ms: int
    done: int


@dataclass(frozen=True, slots=True)
class TrackLists:
    generation: int
    audio: tuple[Track, ...]
    subtitles: tuple[Track, ...]
    chapters: tuple[Chapter, ...] = ()
    audio_playing: int = -1  # the sound track libVLC started with (the file's own choice); -1: not known


@dataclass(frozen=True, slots=True)
class VideoSize:
    """The picture's size, once libVLC knows it (and again when it changes): the mini player's shape."""

    generation: int
    width: int
    height: int


@dataclass(frozen=True, slots=True)
class VideoEnded:
    generation: int


@dataclass(frozen=True, slots=True)
class Dropped:
    """Files dropped from Explorer on the window (queued by its window procedure, no Tk there)."""

    paths: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class MediaKey:
    """A media key (the keyboard's ▶⏸ / ⏭ / ⏮ / ⏹, a headset's button): "play_pause", "next",
    "previous" or "stop" (app/media_keys.py, queued by its window procedure, no Tk there)."""

    name: str


@dataclass(frozen=True, slots=True)
class Outputs:
    """The sound outputs libVLC listed (asked for by the Sound output menu): (id, name) each."""

    devices: tuple[Output, ...]


@dataclass(frozen=True, slots=True)
class OutputLost:
    """The chosen sound output went away; the engine is back on Windows' choice."""


@dataclass(frozen=True, slots=True)
class SnapshotDone:
    """A screenshot was asked of libVLC: whether it took it."""

    ok: bool


Event: TypeAlias = (
    Incoming
    | InputEnded
    | Tick
    | TrackLists
    | VideoSize
    | VideoEnded
    | Dropped
    | PreviewFrame
    | MediaKey
    | Outputs
    | OutputLost
    | SnapshotDone
)


def read_input(stdin: Any, events: queue.Queue[Event]) -> None:
    """The stdin reader (a thread of its own): each message to Tk, then InputEnded."""
    try:
        while True:
            raw = stdin.readline()
            if not raw:
                break
            text = raw.decode("utf-8", "replace") if isinstance(raw, bytes) else str(raw)
            message = decode(text)
            if message is not None:
                events.put(Incoming(message))
    except (OSError, ValueError):
        pass  # the pipe broke: as good as its end
    events.put(InputEnded())


Job = Callable[["EngineSeam"], None]


class EngineWorker:
    """The engine's own thread: runs the window's jobs in order, and every POLL_S while a
    video is on asks where it is (`Tick`) and which tracks it has (`TrackLists`, on a change).
    A libVLC call that hangs holds up only this thread; the window stays responsive."""

    def __init__(
        self, engine: EngineSeam, events: queue.Queue[Event], *, poll_s: float = POLL_S
    ) -> None:
        self.engine = engine
        self._events = events
        self._poll_s = poll_s
        self._jobs: queue.Queue[Job | None] = queue.Queue()
        self._submitted = 0
        self._done = 0
        self._polls = 0
        self._quick = 0  # quick polls left for this video (until its sound tracks are in)
        self._generation = 0  # the video being watched; 0: none
        self._lists: (
            tuple[tuple[Track, ...], tuple[Track, ...], tuple[Chapter, ...]] | None
        ) = None
        self._playing = -1  # the sound track told last
        self._size = (0, 0)  # the picture's size last told
        self._unknown = 0  # polls of this video that found no picture
        self._thread = threading.Thread(target=self._run, name="media-engine", daemon=True)

    def start(self) -> None:
        self._thread.start()

    def submit(self, job: Job) -> int:
        """Run `job(engine)` on the engine's thread; its number (Tick.done reaches it once run)."""
        self._submitted += 1
        self._jobs.put(job)
        return self._submitted

    def post(self, event: Event) -> None:
        """An answer for the window (from a job, on the engine's thread)."""
        self._events.put(event)

    def watch(self, generation: int) -> None:
        """From the next poll on, report video `generation` (0: nothing)."""

        def job(_engine: EngineSeam) -> None:
            self._generation = generation
            self._lists = None
            self._playing = -1
            self._size = (0, 0)
            self._unknown = 0
            self._quick = QUICK_POLLS if generation else 0

        self.submit(job)

    def poll_after(self) -> float:
        """Seconds between polls now: quick while a watched video's sound tracks aren't known yet."""
        if self._generation and self._quick > 0:
            return min(self._poll_s, QUICK_POLL_S)
        return self._poll_s

    @property
    def generation(self) -> int:
        return self._generation

    def stop(self) -> None:
        """Release the engine (after the jobs before) and end the thread."""
        self._jobs.put(_RELEASE)
        self._jobs.put(None)

    def join(self, timeout: float) -> bool:
        """Wait at most `timeout` for the thread to end; whether it did."""
        if not self._thread.is_alive():
            return True
        self._thread.join(timeout)
        return not self._thread.is_alive()

    def _run(self) -> None:
        last = 0.0
        while True:
            wait = max(0.0, last + self.poll_after() - time.monotonic())
            try:
                job = self._jobs.get(timeout=wait)
            except queue.Empty:
                job = _POLL
            if job is None:
                return
            if job is not _POLL:
                try:
                    job(self.engine)
                except Exception:
                    pass  # libVLC refused: the window carries on
                if job is not _RELEASE:
                    self._done += 1
            if time.monotonic() - last >= self.poll_after():
                last = time.monotonic()
                self._poll()

    def _poll(self) -> None:
        generation = self._generation
        if not generation:
            return
        self._polls += 1
        if self._polls % OUTPUT_CHECK_POLLS == 0:
            try:
                if self.engine.output_lost():
                    self._events.put(OutputLost())
            except Exception:
                pass  # no news is no change
        try:
            ms = self.engine.position_ms()
            duration = self.engine.duration_ms()
            audio, subtitles = tuple(self.engine.audio_tracks()), tuple(self.engine.subtitle_tracks())
        except Exception:
            return
        try:
            chapters = tuple(self.engine.chapters())
        except Exception:
            chapters = ()  # no chapters, never no position
        lists = (audio, subtitles, chapters)
        try:
            playing = self.engine.audio_current() if audio else -1
        except Exception:
            playing = -1  # the file's own choice isn't known: the window takes the first sound
        if self._quick > 0:
            self._quick = 0 if audio else self._quick - 1
        self._events.put(Tick(generation, ms, duration, self._done))
        if (lists, playing) != (self._lists, self._playing):
            self._lists, self._playing = lists, playing
            self._events.put(TrackLists(generation, *lists, audio_playing=playing))
        try:
            size = self.engine.video_size()
        except Exception:
            size = (0, 0)  # no picture news is no change
        if size == (0, 0):
            self._unknown += 1
            if self._unknown == SIZE_WAIT_POLLS:
                self._events.put(VideoSize(generation, 0, 0))  # still no picture: sound alone
        elif size != self._size:
            self._size = size
            self._events.put(VideoSize(generation, *size))


def _poll_marker(_engine: EngineSeam) -> None:
    pass


def _release(engine: EngineSeam) -> None:
    engine.release()


_POLL: Job = _poll_marker
_RELEASE: Job = _release


# -- the process --------------------------------------------------------------------------------


Rect = tuple[int, int, int, int]  # x, y, width, height (physical pixels)


def work_area_under_pointer() -> Rect:
    """The work area of the monitor under the pointer (x, y, width, height)."""
    from app.trailer_player import _work_area_under_pointer

    (left, top, right, bottom), _scale = _work_area_under_pointer()
    return left, top, right - left, bottom - top


def on_screen(rect: Rect) -> bool:
    """Whether the middle of `rect` is on a monitor (a remembered place on one that's gone isn't)."""
    if sys.platform != "win32":
        return True
    try:
        from ctypes import wintypes

        user32 = ctypes.WinDLL("user32")
        user32.MonitorFromPoint.argtypes = (wintypes.POINT, wintypes.DWORD)
        user32.MonitorFromPoint.restype = wintypes.HMONITOR
        x, y, width, height = rect
        point = wintypes.POINT(x + width // 2, y + height // 2)
        return bool(user32.MonitorFromPoint(point, 0))  # MONITOR_DEFAULTTONULL
    except (OSError, AttributeError):
        return True


def settings_path() -> Path:
    from app.config import AppPaths

    return AppPaths.default().root / SETTINGS_FILE


def dpi_aware() -> None:
    """Windows' scaling known before Tk starts: Tk keeps the screen's size from its start, and
    customtkinter asks for this only after Tk has started. Without it Tk's screen is the scaled-down
    one (1707×1067 for 2560×1600 at 150 %) and full screen covers only that much of it."""
    if sys.platform == "win32":
        try:
            ctypes.windll.shcore.SetProcessDpiAwareness(2)  # per monitor, as customtkinter's
        except (AttributeError, OSError):
            pass


def _quiet_output() -> Callable[[str], None]:
    """Keep stdout's pipe for the event lines only (libVLC's and Tk's prints go nowhere); the
    function that writes one line there."""
    try:
        fd: int | None = os.dup(1)
    except OSError:
        fd = None
    try:
        devnull = os.open(os.devnull, os.O_RDWR)
        os.dup2(devnull, 1)
        os.dup2(devnull, 2)
    except OSError:
        pass
    sys.stdout = sys.stderr = open(os.devnull, "w", encoding="utf-8")  # noqa: SIM115
    lock = threading.Lock()

    def send(line: str) -> None:
        nonlocal fd
        with lock:
            if fd is None:
                return
            try:
                os.write(fd, line.encode("ascii", "replace") + b"\n")
            except OSError:
                fd = None

    return send


def main(argv: Sequence[str] | None = None) -> int:
    options = parse_options(sys.argv[1:] if argv is None else argv)
    if options is None:
        return EXIT_USAGE
    send = _quiet_output()
    try:
        engine = VlcEngine.start(options.engine_folder)
    except Exception:
        return EXIT_NO_ENGINE
    from app.identity import PLAYER_APP_USER_MODEL_ID, set_process_app_id

    set_process_app_id(PLAYER_APP_USER_MODEL_ID)  # its own taskbar button, not AirGrabber's
    try:
        import customtkinter as ctk

        from app.media_player_window import run_player
        from app.models import ThemeMode
        from app.ui import theme
        from app.ui.branding import set_window_icon

        theme.apply_appearance(ThemeMode.DARK)  # the player is always dark
        dpi_aware()
        root = ctk.CTk()
        root.withdraw()
        # D6 (app/ui/gc_guard.py): the stdin reader's and the engine's threads must never run
        # the cycle collector and free a Tk object there; Tk's thread collects on a timer.
        from app.ui import gc_guard

        gc_guard.start(root)
        set_window_icon(root)
        from app.forge.ui.file_drops import windows_native  # stdlib + ctypes: Explorer drops
        from app.media_keys import windows_media_keys
        from app.sound_device import sound_watch
        from app.taskbar_buttons import thumb_buttons

        code = run_player(
            root,
            engine,
            look_for_accent(options.look, options.accent),
            stdin=sys.stdin.buffer,
            send=send,
            settings_path=settings_path(),
            work_area=work_area_under_pointer,
            on_screen=on_screen,
            drops=windows_native(),
            preview=_preview_of(engine),
            media_keys=windows_media_keys(),
            sound=sound_watch(),
            thumbs=thumb_buttons(),
        )
    except Exception:
        return EXIT_FAILED
    return code


def _preview_of(engine: VlcEngine) -> Any:
    """The seek bar's pictures, or None when libVLC can't make a second player."""
    try:
        return engine.preview()
    except Exception:
        return None


def load_settings(path: Path) -> dict[str, Any]:
    """The remembered settings ({} when missing or unreadable). Never raises."""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def save_settings(path: Path, data: Mapping[str, Any]) -> None:
    """Write the settings (beside, then over the old file). Never raises."""
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        spare = path.with_name(path.name + ".tmp")
        spare.write_text(json.dumps(dict(data)), encoding="utf-8")
        os.replace(spare, path)
    except OSError:
        pass


if __name__ == "__main__":
    # Straight out once the window is gone: a libVLC stuck on a stalled share would otherwise
    # keep the process (its threads) alive.
    os._exit(main())
