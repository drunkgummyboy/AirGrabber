"""AirGrabber's own video player (app/media_player.py, app/media_player_window.py) on a hidden
Tk root with a FakeEngine (no libVLC) and fake stdin / stdout: what the stdin messages do, the
event lines it writes, the keys, the controls' fading, the resume prompt, Skip intro, the next
episode countdown, Find subtitles and Always pick, what it remembers, and closing while the
engine hangs. No real player process, VLC or video is ever started."""

from __future__ import annotations

import ctypes
import dataclasses
import json
import queue
import re
import sys
import tempfile
import threading
import time
import tkinter as tk
import unittest
from unittest import mock
from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import customtkinter as ctk

from app import media_player
from app.media_player import (
    EXIT_CLOSED,
    EXIT_CODES,
    EXIT_NO_ENGINE,
    TEXTS,
    EngineWorker,
    Event,
    Incoming,
    Look,
    OutputLost,
    VideoSize,
    parse_options,
    text_arguments,
)
from app.media_player_logic import (
    JUMP_BACK_MS,
    JUMP_FORWARD_MS,
    KEYS,
    MINI_GAP,
    Track,
    first_geometry,
    first_mini,
    mini_limits,
    mini_most,
)
from app.media_protocol import (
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
)
from app.ui import theme

FAR_AWAY = (-30_000, -30_000)  # the pointer, nowhere near the window
WORK = (0, 0, 1920, 1040)


class FakeEngine:
    """EngineSeam without libVLC: records each call; the position, duration and tracks are what
    the test sets. `hang` makes position_ms block until it is set (a stalled network share)."""

    def __init__(self) -> None:
        self.calls: list[tuple[Any, ...]] = []
        self.position = 0
        self.duration = 0
        self.audio: list[Track] = []
        self.audio_playing = -1  # the sound libVLC chose itself (the file's default); -1: none yet
        self.subtitles: list[Track] = []
        self.chapter_list: list[tuple[int, str]] = []
        self.outputs: list[tuple[str, str]] = [("{0.1}", "Speakers"), ("{0.2}", "Headphones")]
        self.snapshot_ok = True
        self.size = (0, 0)  # the picture's size, once "known"
        self.hang: threading.Event | None = None
        self.hanging = threading.Event()
        # False: a seek is recorded but the position stays (libVLC that hasn't applied it yet).
        self.seek_moves = True
        self._ended: Callable[[], None] | None = None

    def load(self, path: str) -> None:
        self.calls.append(("load", path))

    def play(self) -> None:
        self.calls.append(("play",))

    def pause(self) -> None:
        self.calls.append(("pause",))

    def seek(self, ms: int) -> None:
        self.calls.append(("seek", ms))
        if self.seek_moves:
            self.position = ms

    def position_ms(self) -> int:
        if self.hang is not None:
            self.hanging.set()
            self.hang.wait()
        return self.position

    def duration_ms(self) -> int:
        return self.duration

    def audio_tracks(self) -> list[Track]:
        return list(self.audio)

    def audio_current(self) -> int:
        return self.audio_playing

    def subtitle_tracks(self) -> list[Track]:
        return list(self.subtitles)

    def set_audio(self, track_id: int) -> None:
        self.calls.append(("set_audio", track_id))

    def set_subtitle(self, track_id: int) -> None:
        self.calls.append(("set_subtitle", track_id))

    def add_subtitle(self, path: str) -> None:
        self.calls.append(("add_subtitle", path))

    def volume(self, level: int) -> None:
        self.calls.append(("volume", level))

    def mute(self, on: bool) -> None:
        self.calls.append(("mute", on))

    def set_spu_delay(self, us: int) -> None:
        self.calls.append(("set_spu_delay", us))

    def set_audio_delay(self, us: int) -> None:
        self.calls.append(("set_audio_delay", us))

    def set_rate(self, rate: float) -> None:
        self.calls.append(("set_rate", rate))

    def set_fill(self, on: bool, width: int, height: int) -> None:
        self.calls.append(("set_fill", on, width, height))

    def attach(self, hwnd: int) -> None:
        self.calls.append(("attach", hwnd))

    def release(self) -> None:
        self.calls.append(("release",))

    def on_end(self, callback: Callable[[], None]) -> None:
        self._ended = callback

    def end(self) -> None:
        """libVLC's end-of-video event (on a thread of its own)."""
        assert self._ended is not None
        threading.Thread(target=self._ended, daemon=True).start()

    def chapters(self) -> list[tuple[int, str]]:
        return list(self.chapter_list)

    def set_voices(self, on: bool) -> None:
        self.calls.append(("set_voices", on))

    def set_brightness(self, level: int) -> None:
        self.calls.append(("set_brightness", level))

    def restyle(self, size: int, raised: bool) -> None:
        self.calls.append(("restyle", size, raised))

    def sound_outputs(self) -> list[tuple[str, str]]:
        self.calls.append(("sound_outputs",))
        return list(self.outputs)

    def set_sound_output(self, device: str) -> None:
        self.calls.append(("set_sound_output", device))

    def output_lost(self) -> bool:
        return False

    def set_aspect(self, ratio: str) -> None:
        self.calls.append(("set_aspect", ratio))

    def snapshot(self, path: str) -> bool:
        self.calls.append(("snapshot", path))
        return self.snapshot_ok

    def video_size(self) -> tuple[int, int]:
        return self.size


class FakeStdin:
    """The app's end of the pipe: lines fed one by one; `close` is its end."""

    def __init__(self) -> None:
        self._lines: queue.Queue[bytes] = queue.Queue()

    def feed(self, message: Message) -> None:
        self._lines.put((encode(message) + "\n").encode("ascii"))

    def close(self) -> None:
        self._lines.put(b"")

    def readline(self) -> bytes:
        return self._lines.get()


class FakeClock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


def play(**changes: Any) -> Play:
    message = Play(
        file="C:\\Videos\\Lantern Hill\\Lantern.Hill.S01E03.mkv",
        title="Lantern Hill",
        line="S01E03 · The Night Watch",
        start_ms=0,
        ask_resume=False,
        intro=None,
        credits_ms=None,
        next_label=None,
        always_audio="",
        always_subtitles="",
        carry_audio="",
        carry_subtitles="",
    )
    return dataclasses.replace(message, **changes)


class PlayerTestCase(unittest.TestCase):
    def setUp(self) -> None:
        try:
            self.root = ctk.CTk()
        except tk.TclError as exc:  # no display
            self.skipTest(f"no display: {exc}")
        self.root.withdraw()
        self.born = time.monotonic()
        self.folder = Path(tempfile.mkdtemp())
        self.settings = self.folder / "media-player.json"
        self.engine = FakeEngine()
        self.stdin = FakeStdin()
        self.lines: list[str] = []
        self.clock = FakeClock()
        self.pointer = FAR_AWAY
        self.addCleanup(self._end)

    def _end(self) -> None:
        """After each window's own cleanup (`start`): the engine and stdin let go, the root."""
        if self.engine.hang is not None:
            self.engine.hang.set()
        self.stdin.close()
        try:
            # customtkinter sets a new root's icon 200 ms after it opens: not on a dead root.
            while time.monotonic() - self.born < 0.25:
                self.root.update()
                time.sleep(0.01)
            self.root.destroy()
        except tk.TclError:
            pass

    def start(self, **options: Any) -> Any:
        from app.media_player_window import start_player

        window = start_player(
            self.root,
            self.engine,
            Look(),
            stdin=self.stdin,
            send=self.lines.append,
            settings_path=self.settings,
            work_area=lambda: WORK,
            pointer=lambda: self.pointer,
            now=self.clock,
            **{"glass": False, **options},  # Beam's glass only where a test asks for it
        )
        self.addCleanup(self._close, window)
        return window

    def _close(self, window: Any) -> None:
        try:
            if window.winfo_exists():
                window.close()
        except tk.TclError:
            pass

    def pump(self, until: Callable[[], bool], what: str = "", timeout: float = 3.0) -> None:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            self.root.update()
            if until():
                return
            time.sleep(0.01)
        self.fail(f"timed out waiting for {what or until}")

    def wait(self, seconds: float) -> None:
        """Keep Tk running `seconds` (the engine's polls arrive meanwhile)."""
        deadline = time.monotonic() + seconds
        while time.monotonic() < deadline:
            self.root.update()
            time.sleep(0.01)

    def sent(self) -> list[Message | None]:
        return [decode(line) for line in self.lines]

    def called(self, *call: Any) -> Callable[[], bool]:
        return lambda: call in self.engine.calls

    def playing(self, window: Any, message: Play | None = None, *, at: int = 0) -> None:
        """Feed `message` and wait until it plays, the window knowing position `at`."""
        self.engine.calls.clear()
        self.engine.position = at
        self.stdin.feed(message or play())
        self.pump(lambda: ("play",) in self.engine.calls and window.position_ms == at, "playing")


class StartTests(PlayerTestCase):
    def test_play_message_loads_and_reports_ready(self) -> None:
        window = self.start()
        self.assertEqual(self.lines[:1], [encode(Ready())])
        message = play()
        self.stdin.feed(message)
        self.pump(self.called("play"), "play")
        calls = self.engine.calls
        self.assertIn(("attach", window.video.winfo_id()), calls)
        self.assertLess(calls.index(("load", message.file)), calls.index(("play",)))
        self.assertLess(calls.index(("attach", window.video.winfo_id())), calls.index(("play",)))
        self.assertEqual(window.title_label.cget("text"), "Lantern Hill")
        self.assertEqual(window.line_label.cget("text"), "S01E03 · The Night Watch")
        self.assertEqual(self.sent().count(Ready()), 1)

    def test_start_position_without_asking(self) -> None:
        window = self.start()
        self.stdin.feed(play(start_ms=95_000))
        self.pump(self.called("play"), "play")
        calls = self.engine.calls
        self.assertLess(calls.index(("seek", 95_000)), calls.index(("play",)))
        self.assertFalse(window.prompt_shown)

    def test_resume_prompt_then_start_over_seeks_zero(self) -> None:
        window = self.start()
        self.stdin.feed(play(start_ms=4_360_000, ask_resume=True))
        self.pump(lambda: window.prompt_shown, "the prompt")
        self.assertEqual(window.resume_button.cget("text"), "Resume from 1:12:40")
        self.assertEqual(window.start_over_button.cget("text"), "Start over")
        self.root.update()
        self.assertNotIn(("play",), self.engine.calls)  # nothing plays before the answer
        window.start_over_button.invoke()
        self.pump(self.called("play"), "play")
        calls = self.engine.calls
        self.assertLess(calls.index(("seek", 0)), calls.index(("play",)))
        self.assertNotIn(("seek", 4_360_000), calls)
        self.assertFalse(window.prompt_shown)

    def test_resume_seeks_to_the_position(self) -> None:
        window = self.start()
        self.stdin.feed(play(start_ms=4_360_000, ask_resume=True))
        self.pump(lambda: window.prompt_shown, "the prompt")
        window.resume_button.invoke()
        self.pump(self.called("play"), "play")
        calls = self.engine.calls
        self.assertLess(calls.index(("seek", 4_360_000)), calls.index(("play",)))

    def test_close_at_the_prompt_keeps_the_place(self) -> None:
        window = self.start()
        self.engine.duration = 5_520_000
        self.engine.position = 0  # libVLC before play: no position
        self.stdin.feed(play(start_ms=4_360_000, ask_resume=True))
        self.pump(lambda: window.prompt_shown, "the prompt")
        polls = len(self.engine.calls)
        deadline = time.monotonic() + 0.8  # several polls of position 0 meanwhile
        while time.monotonic() < deadline:
            self.root.update()
            time.sleep(0.01)
        self.assertEqual(window.position_ms, 4_360_000)
        self.assertGreaterEqual(len(self.engine.calls), polls)
        window.close()
        self.assertEqual(self.sent()[-1], Stopped(ms=4_360_000, duration_ms=5_520_000))
        self.assertFalse(any(isinstance(m, Position) for m in self.sent()))

    def test_new_play_at_the_prompt_keeps_the_place(self) -> None:
        window = self.start()
        self.engine.duration = 5_520_000
        self.engine.position = 0
        self.stdin.feed(play(start_ms=4_360_000, ask_resume=True))
        self.pump(lambda: window.prompt_shown, "the prompt")
        self.pump(lambda: window.remaining_label.cget("text") != "", "the duration")
        second = play(file="C:\\Videos\\Other.mkv", title="Other")
        self.stdin.feed(second)
        self.pump(self.called("load", second.file), "the second video")
        self.assertIn(Stopped(ms=4_360_000, duration_ms=5_520_000), self.sent())
        self.assertNotIn(Stopped(ms=0, duration_ms=5_520_000), self.sent())

    def test_zero_right_after_a_later_start_is_passed_over(self) -> None:
        window = self.start()
        self.engine.duration = 5_520_000
        self.engine.seek_moves = False  # not even for a poll before the test's 0
        self.stdin.feed(play(start_ms=95_000))
        self.pump(self.called("play"), "play")
        self.engine.position = 0  # libVLC hasn't applied the start time yet
        deadline = time.monotonic() + 0.8
        while time.monotonic() < deadline:
            self.root.update()
            time.sleep(0.01)
        self.assertEqual(window.position_ms, 95_000)
        self.assertFalse(any(isinstance(m, Position) and m.ms == 0 for m in self.sent()))
        self.engine.position = 96_000
        self.pump(lambda: window.position_ms == 96_000, "the real position")
        self.assertIn(Position(ms=96_000, duration_ms=5_520_000, state="playing"), self.sent())

    def test_zero_is_never_believed_after_a_later_start(self) -> None:
        # A slow open (4K on a sleeping NAS) says 0 for long: never Plex's place.
        window = self.start()
        self.engine.duration = 5_520_000
        self.engine.seek_moves = False  # not even for a poll before the test's 0
        self.stdin.feed(play(start_ms=95_000))
        self.pump(self.called("play"), "play")
        self.engine.position = 0
        self.clock.now += 60
        self.wait(0.6)
        self.assertEqual(window.position_ms, 95_000)
        self.clock.now += 600
        self.wait(0.6)
        self.assertEqual(window.position_ms, 95_000)
        self.assertFalse(any(isinstance(m, Position) and m.ms == 0 for m in self.sent()))

    def test_a_failed_open_closes_where_it_would_start(self) -> None:
        window = self.start()
        self.engine.seek_moves = False  # not even for a poll before the test's 0
        self.stdin.feed(play(start_ms=95_000))
        self.pump(self.called("play"), "play")
        self.engine.position = 0  # libVLC never opened it: always 0, no length
        self.clock.now += 60
        self.wait(0.6)
        window.close()
        self.assertEqual(self.sent()[-1], Stopped(ms=95_000, duration_ms=0))

    def test_seeking_to_the_start_is_believed(self) -> None:
        window = self.start()
        self.engine.duration = 5_520_000
        self.stdin.feed(play(start_ms=95_000))
        self.pump(self.called("play"), "play")
        self.pump(lambda: window.remaining_label.cget("text") != "", "the duration")
        window.seek_to_fraction(0.0)
        self.pump(self.called("seek", 0), "the seek to the start")
        self.wait(0.6)
        self.assertEqual(window.position_ms, 0)
        self.assertIn(Position(ms=0, duration_ms=5_520_000, state="playing"), self.sent())

    def test_no_prompt_from_the_start(self) -> None:
        window = self.start()
        self.stdin.feed(play(start_ms=0, ask_resume=True))
        self.pump(self.called("play"), "play")
        self.assertFalse(window.prompt_shown)

    def test_always_pick_and_carry_choose_the_tracks(self) -> None:
        window = self.start()
        self.engine.audio = [Track(1, "eng", "English"), Track(2, "dut", "Nederlands")]
        self.engine.subtitles = [Track(3, "eng", "English"), Track(4, "dut", "Dutch")]
        self.stdin.feed(play(always_audio="nl", always_subtitles="off", carry_subtitles="en"))
        self.pump(self.called("set_subtitle", 3), "the carried subtitles")
        self.pump(self.called("set_audio", 2), "Always pick's audio")
        self.assertNotIn(("set_subtitle", -1), self.engine.calls)  # the carry beats "off"
        # Nothing picked by hand: no Tracks line (Always pick isn't a hand pick).
        self.assertFalse(any(isinstance(m, Tracks) for m in self.sent()))
        self.assertTrue(window.winfo_exists())

    def test_sound_given_again_once_it_plays(self) -> None:
        window = self.start()
        self.engine.duration = 60_000
        self.playing(window, at=0)
        self.engine.calls.clear()
        self.engine.position = 1_500
        self.pump(self.called("mute", False), "the sound set again")
        self.assertIn(("volume", 100), self.engine.calls)

    def test_hand_pick_keeps_the_other_carry(self) -> None:
        window = self.start()
        self.engine.audio = [Track(1, "eng", "English"), Track(2, "dut", "Dutch")]
        self.playing(window, play(carry_subtitles="nl"), at=1_000)
        self.pump(lambda: window.audio_tracks != (), "the tracks")
        window.choose_audio(1)
        self.assertEqual(self.sent()[-1], Tracks(audio="en", subtitles="nl"))

    def test_always_pick_off_turns_subtitles_off(self) -> None:
        self.start()
        self.engine.subtitles = [Track(3, "eng", "English")]
        self.stdin.feed(play(always_subtitles="off"))
        self.pump(self.called("set_subtitle", -1), "subtitles off")


class KeyTests(PlayerTestCase):
    def test_keys_drive_the_engine(self) -> None:
        window = self.start()
        self.engine.duration = 3_600_000
        self.engine.audio = [Track(1, "eng", "English"), Track(2, "dut", "Dutch")]
        self.engine.subtitles = [Track(3, "eng", "English"), Track(4, "dut", "Dutch")]
        self.playing(window, at=600_000)
        self.pump(lambda: window.audio_tracks != (), "the tracks")
        seen: set[str] = set()

        def press(keysym: str, *call: Any) -> None:
            seen.add(KEYS[keysym])
            window.press(keysym)
            if call:
                self.pump(self.called(*call), f"{keysym} → {call}")

        press("space", "pause")
        self.assertIn(Position(ms=600_000, duration_ms=3_600_000, state="paused"), self.sent())
        self.engine.calls.clear()
        press("space", "play")
        press("Right", "seek", 600_000 + JUMP_FORWARD_MS)
        press("Left", "seek", 600_000 + JUMP_FORWARD_MS - JUMP_BACK_MS)
        self.assertIn(
            Position(ms=620_000, duration_ms=3_600_000, state="playing"), self.sent()
        )
        press("Down", "volume", 95)
        press("Up", "volume", 100)
        press("m", "mute", True)
        press("M", "mute", False)
        press("v", "set_subtitle", 3)  # from the file's default (off) to the first track
        press("V", "set_subtitle", 4)
        press("b", "set_audio", 2)  # from the file's default (the first) to the next
        self.assertIn(Tracks(audio="nl", subtitles="nl"), self.sent())
        press("v", "set_subtitle", -1)  # past the last: off
        self.assertEqual(
            [m for m in self.sent() if isinstance(m, Tracks)][-1], Tracks(audio="nl", subtitles="off")
        )
        press("f")
        self.assertTrue(window.full_screen)
        press("Escape")  # leaves full screen first
        self.assertFalse(window.full_screen)
        self.assertTrue(window.winfo_exists())
        press("F")
        self.assertTrue(window.full_screen)
        press("F")
        self.assertFalse(window.full_screen)
        press("g", "set_spu_delay", -50_000)
        press("H", "set_spu_delay", 0)
        press("j", "set_audio_delay", -50_000)
        press("K", "set_audio_delay", 0)
        press("bracketright", "set_rate", 1.25)
        press("bracketleft", "set_rate", 1.0)
        press("equal")
        press("a", "set_fill", True, window.video.winfo_width(), window.video.winfo_height())
        press("A")
        press("n")  # no episode list: nothing
        press("p")
        self.assertFalse(any(isinstance(m, (WantNext, WantPrevious)) for m in self.sent()))
        press("d", "set_voices", True)  # round 3
        press("l", "set_brightness", 1)
        press("t")
        self.assertEqual(window.sleep, 15)
        press("s")  # round 5: a screenshot (the engine's call, its path the Pictures folder's)
        self.pump(lambda: any(call[0] == "snapshot" for call in self.engine.calls), "the screenshot")
        press("r")
        self.assertEqual(window.notice_text, "Repeating this video")
        press("R")
        self.assertEqual(window.notice_text, "Not repeating")
        press("Next")  # no chapters: nothing
        press("Prior")
        press("question")
        press("F1")
        self.assertEqual(seen, set(KEYS.values()))
        press("Escape")  # in a window: nothing, as in VLC
        self.root.update()
        self.assertTrue(window.winfo_exists())
        self.assertEqual(window._on_key(SimpleNamespace(keysym="w", state=0x4)), "break")
        self.root.update()  # Ctrl+W closes
        self.assertFalse(window.winfo_exists())
        self.assertEqual(self.sent()[-1], Stopped(ms=620_000, duration_ms=3_600_000))

    def test_jumps_stay_inside_the_video(self) -> None:
        window = self.start()
        self.engine.duration = 100_000
        self.playing(window, at=5_000)
        window.press("Left")
        self.pump(self.called("seek", 0), "seek to 0")
        window.press("Right")
        self.pump(self.called("seek", 30_000), "seek 30 s")
        self.engine.position = 90_000
        self.pump(lambda: window.position_ms == 90_000)
        window.press("Right")
        self.pump(self.called("seek", 99_000), "seek to just before the end")

    def test_keys_are_bound_and_double_click_toggles_full_screen(self) -> None:
        window = self.start()
        self.assertTrue(window.bind("<KeyPress>"))
        self.assertTrue(window.overlay.bind("<KeyPress>"))
        self.assertTrue(window.video.bind("<Double-Button-1>"))
        self.root.update()
        for _ in range(2):  # Tk makes the two presses a double click
            window.video.event_generate("<ButtonPress-1>", x=10, y=10)
            window.video.event_generate("<ButtonRelease-1>", x=10, y=10)
        self.root.update()
        self.assertTrue(window.full_screen)
        window.toggle_full_screen()
        self.assertFalse(window.full_screen)


class SyncSpeedEpisodeTests(PlayerTestCase):
    """VLC's sync and speed keys, next / previous episode, Fit / Fill and Esc (round 2, items 20
    and 21)."""

    def test_g_and_h_change_the_subtitle_delay(self) -> None:
        window = self.start()
        self.engine.duration = 3_600_000
        self.playing(window, at=1_000)
        window.press("h")
        self.pump(self.called("set_spu_delay", 50_000), "+50 ms")
        self.assertEqual(window.notice_text, "Subtitles +50 ms")
        for _ in range(3):
            window.press("h")
        self.pump(self.called("set_spu_delay", 200_000), "+200 ms")
        self.assertEqual(window.notice_text, "Subtitles +200 ms")
        for _ in range(5):
            window.press("g")
        self.pump(self.called("set_spu_delay", -50_000), "-50 ms")
        self.assertEqual(window.notice_text, "Subtitles \u221250 ms")
        window.press("k")
        self.pump(self.called("set_audio_delay", 50_000), "the sound +50 ms")
        self.assertEqual(window.notice_text, "Audio +50 ms")
        window.press("J")
        self.pump(self.called("set_audio_delay", 0), "the sound back to 0")
        self.assertEqual(window.notice_text, "Audio 0 ms")
        # A short notice: gone after 1.5 s.
        self.clock.now += 1.6
        window.refresh_controls()
        self.assertEqual(window.notice_text, "")
        self.assertFalse(any(isinstance(m, Notice) for m in self.sent()))  # nothing for the app

    def test_ctrl_h_is_the_mini_player_not_a_delay(self) -> None:
        window = self.start()
        self.playing(window, at=1_000)
        self.assertEqual(window._on_key(SimpleNamespace(keysym="h", state=0x4)), "break")
        self.root.update()
        self.assertTrue(window.mini)
        self.wait(0.3)
        self.assertFalse(any(call[0] == "set_spu_delay" for call in self.engine.calls))

    def test_brackets_change_the_speed_and_equals_resets(self) -> None:
        window = self.start()
        self.playing(window, at=1_000)
        window.press("bracketright")
        self.pump(self.called("set_rate", 1.25), "1.25x")
        self.assertEqual(window.notice_text, "Speed 1.25\u00d7")
        for _ in range(5):
            window.press("bracketright")
        self.pump(self.called("set_rate", 2.0), "2x")
        self.assertEqual(window.notice_text, "Speed 2\u00d7")  # the fastest stays
        self.engine.calls.clear()
        window.press("equal")
        self.pump(self.called("set_rate", 1.0), "back to 1x")
        self.assertEqual(window.notice_text, "Speed 1\u00d7")
        for _ in range(4):
            window.press("bracketleft")
        self.pump(self.called("set_rate", 0.5), "0.5x")
        self.assertEqual(window.notice_text, "Speed 0.5\u00d7")

    def test_speed_in_dutch_has_a_decimal_comma(self) -> None:
        texts = dict(TEXTS, speed="Snelheid {speed}\u00d7")
        from app.media_player_window import start_player

        look = Look(texts=texts, decimal_mark=",")
        window = start_player(
            self.root, self.engine, look, stdin=self.stdin, send=self.lines.append,
            settings_path=self.settings, work_area=lambda: WORK, pointer=lambda: self.pointer,
            now=self.clock,
        )
        self.addCleanup(self._close, window)
        self.playing(window, at=1_000)
        window.press("bracketright")
        self.assertEqual(window.notice_text, "Snelheid 1,25\u00d7")

    def test_n_asks_for_the_next_episode(self) -> None:
        window = self.start()
        self.playing(window, play(next_label="S01E04", previous_label="S01E02"), at=1_000)
        self.assertEqual(window.next_button.winfo_manager(), "pack")
        self.assertEqual(window.previous_button.winfo_manager(), "pack")
        window.press("n")
        self.assertEqual(self.sent()[-1], WantNext(by_hand=True))
        window.press("N")  # once per video
        window.press("p")  # one ask per video: the next one is on its way
        self.assertEqual(
            [m for m in self.sent() if isinstance(m, (WantNext, WantPrevious))], [WantNext(True)]
        )
        self.playing(window, play(next_label="S01E04", previous_label="S01E02"), at=1_000)
        window.press("p")
        self.assertEqual(self.sent()[-1], WantPrevious())
        window.press("P")
        window.press("n")
        self.assertEqual(
            [m for m in self.sent() if isinstance(m, (WantNext, WantPrevious))],
            [WantNext(True), WantPrevious()],
        )

    def test_the_buttons_only_for_episodes(self) -> None:
        window = self.start()
        self.playing(window, at=1_000)  # a film: no episode list
        self.assertEqual(window.next_button.winfo_manager(), "")
        self.assertEqual(window.previous_button.winfo_manager(), "")
        window.press("n")
        window.press("p")
        self.assertFalse(any(isinstance(m, (WantNext, WantPrevious)) for m in self.sent()))
        # The first episode: both buttons, the previous one greyed out and P doing nothing.
        self.playing(window, play(next_label="S01E02"), at=1_000)
        self.assertEqual(window.previous_button.winfo_manager(), "pack")
        self.assertEqual(window.next_button.winfo_manager(), "pack")
        self.assertEqual(window.previous_button.cget("state"), "disabled")
        self.assertEqual(window.next_button.cget("state"), "normal")
        window.press("p")
        self.assertFalse(any(isinstance(m, WantPrevious) for m in self.sent()))
        window.previous_button.invoke()
        self.assertFalse(any(isinstance(m, WantPrevious) for m in self.sent()))
        window.next_button.invoke()
        self.assertEqual(self.sent()[-1], WantNext(by_hand=True))
        # Back to a film: gone again.
        self.playing(window, play(), at=1_000)
        self.assertEqual(window.next_button.winfo_manager(), "")

    def test_the_countdown_still_says_want_next_not_by_hand(self) -> None:
        window = self.start()
        self.playing(window, play(next_label="S01E04"), at=0)
        window.want_next()  # the countdown's end or Play now
        self.assertEqual(self.sent()[-1], WantNext(by_hand=False))

    def test_p_during_the_countdown_keeps_the_next_one_away(self) -> None:
        window = self.start()
        self.engine.duration = 1_800_000
        message = play(next_label="S01E04", previous_label="S01E02")
        self.playing(window, message, at=1_700_000)
        self.engine.position = 1_780_000  # 20 s before the end: the countdown
        self.pump(lambda: window.countdown_shown, "the countdown")
        window.press("p")
        self.assertEqual(self.sent()[-1], WantPrevious())
        self.assertFalse(window.countdown_shown)
        self.engine.position = 1_785_000
        self.pump(lambda: window.position_ms == 1_785_000)
        self.engine.position = 1_795_000  # past the countdown's 10 s
        self.pump(lambda: window.position_ms == 1_795_000)
        self.wait(0.3)
        self.assertFalse(window.countdown_shown)
        window.want_next()  # Play now's path too
        self.assertFalse(any(isinstance(m, WantNext) for m in self.sent()))

    def test_n_during_the_countdown_counts_as_watched(self) -> None:
        window = self.start()
        self.engine.duration = 1_800_000
        message = play(next_label="S01E04")
        self.playing(window, message, at=900_000)
        self.pump(lambda: window.remaining_label.cget("text") != "", "the length")
        window.press("n")  # halfway: skipped
        self.assertEqual(self.sent()[-1], WantNext(by_hand=True))
        self.lines.clear()
        self.playing(window, message, at=1_700_000)
        self.engine.position = 1_780_000
        self.pump(lambda: window.countdown_shown, "the countdown")
        window.press("n")  # in the credits: as Play now
        self.assertEqual(self.sent()[-1], WantNext(by_hand=False))

    def test_esc_in_a_window_doesnt_close(self) -> None:
        window = self.start()
        self.playing(window, at=5_000)
        window.press("Escape")
        self.root.update()
        self.assertTrue(window.winfo_exists())
        self.assertFalse(any(isinstance(m, Stopped) for m in self.sent()))
        window.press("f")
        window.press("Escape")  # leaves full screen
        self.assertFalse(window.full_screen)
        self.assertTrue(window.winfo_exists())
        self.assertEqual(window._on_key(SimpleNamespace(keysym="W", state=0x4 | 0x1)), "break")
        self.root.update()
        self.assertFalse(window.winfo_exists())
        self.assertEqual(self.sent()[-1], Stopped(ms=5_000, duration_ms=0))

    def test_a_cycles_fit_and_fill(self) -> None:
        window = self.start()
        self.playing(window, at=1_000)
        self.root.update()
        size = (window.video.winfo_width(), window.video.winfo_height())
        window.press("a")
        self.pump(self.called("set_fill", True, *size), "fill")
        self.assertEqual(window.notice_text, "Fill the window")
        # Resized while filling: filled again to the new shape.
        window.geometry("700x300")
        self.pump(
            lambda: any(
                call[0] == "set_fill" and call[1] and (call[2], call[3]) != size
                for call in self.engine.calls
            ),
            "fill again after a resize",
        )
        self.root.update()
        self.assertEqual(
            [c for c in self.engine.calls if c[0] == "set_fill"][-1],
            ("set_fill", True, window.video.winfo_width(), window.video.winfo_height()),
        )
        window.press("a")
        self.pump(lambda: self.engine.calls[-1][:2] == ("set_fill", False), "fit")
        self.assertEqual(window.notice_text, "Show the whole picture")
        self.engine.calls.clear()
        window.geometry("800x450")  # fitting: nothing to do on a resize
        self.wait(0.4)
        self.assertFalse(any(call[0] == "set_fill" for call in self.engine.calls))

    def test_delays_reset_on_the_next_video(self) -> None:
        window = self.start()
        self.playing(window, at=1_000)
        window.press("h")
        window.press("k")
        window.press("k")
        window.press("bracketright")
        self.pump(self.called("set_rate", 1.25), "1.25x")
        second = play(file="C:\\Videos\\Lantern Hill\\Lantern.Hill.S01E04.mkv")
        self.playing(window, second, at=0)
        self.pump(self.called("set_rate", 1.0), "the speed back to 1x")
        calls = self.engine.calls
        self.assertLess(calls.index(("load", second.file)), calls.index(("set_rate", 1.0)))
        window.press("h")  # from 0 again, not from +50
        self.pump(self.called("set_spu_delay", 50_000), "+50 ms on the new video")
        self.assertEqual(window.notice_text, "Subtitles +50 ms")
        window.press("bracketright")
        self.pump(self.called("set_rate", 1.25), "1.25x from 1x")

    def test_a_video_opened_again_keeps_its_delays(self) -> None:
        # A read that failed part-way: Play opens the file again; the delays stay for it.
        window = self.start()
        self.engine.duration = 3_600_000
        self.playing(window, at=600_000)
        window.press("h")
        window.press("j")
        self.pump(self.called("set_audio_delay", -50_000), "the sound delay")
        self.engine.end()
        self.pump(lambda: any(isinstance(m, Position) and m.state == "paused" for m in self.sent()))
        self.engine.calls.clear()
        window.press("space")
        self.pump(self.called("play"), "opened again")
        self.pump(self.called("set_spu_delay", 50_000), "the subtitle delay again")
        self.pump(self.called("set_audio_delay", -50_000), "the sound delay again")
        calls = self.engine.calls
        self.assertLess(calls.index(("play",)), calls.index(("set_spu_delay", 50_000)))

    def test_the_menus_have_a_sync_line(self) -> None:
        window = self.start()
        self.playing(window, at=1_000)
        self.assertIn("Sync\u2026 (J / K)", window.audio_menu_labels())
        self.assertIn("Sync\u2026 (G / H)", window.subtitle_menu_labels())
        labels = [entry.label for entry in window.sync_menu_entries("subtitles")]
        self.assertEqual(labels, ["50 ms earlier (G)", "50 ms later (H)", "Back to 0 ms"])
        window.sync_menu_entries("audio")[1].action()
        self.pump(self.called("set_audio_delay", 50_000), "the menu's later")
        self.assertEqual(window.notice_text, "Audio +50 ms")
        window.sync_menu_entries("audio")[2].action()
        self.pump(self.called("set_audio_delay", 0), "the menu's back to 0")


class FlashTests(PlayerTestCase):
    """The sign in the middle for play / pause, a jump and the sound."""

    def test_pause_and_play_show_their_sign_then_it_goes(self) -> None:
        from app.media_player_window import PAUSE_GLYPH, PLAY_GLYPH

        window = self.start()
        self.engine.duration = 3_600_000
        self.playing(window, at=60_000)
        window.press("space")
        self.assertEqual(window.flashed, PAUSE_GLYPH)
        self.assertEqual(window.flash_card.winfo_manager(), "pack")  # in its own small window
        self.pump(lambda: window.flashed == "", "the sign gone")
        self.assertEqual(window.sign.state(), "withdrawn")
        window.press("space")
        self.assertEqual(window.flashed, PLAY_GLYPH)

    def test_the_sign_stays_a_while_then_fades_away(self) -> None:
        """Owner, 2026-12-06: it went too quickly. It holds still FLASH_MS, then its window's level steps down to
        nothing; a new sign meanwhile brings it back at full strength. No border on it."""
        from app.media_player_window import FLASH_MS, SIGN_ALPHA

        window = self.start()
        self.engine.duration = 3_600_000
        self.playing(window, at=60_000)
        self.assertGreaterEqual(FLASH_MS, 1200)
        self.assertEqual(int(window.flash_card.cget("border_width")), 0)
        window.press("space")
        self.root.update()
        self.wait(FLASH_MS / 1000 * 0.8)
        self.assertAlmostEqual(float(tk.Toplevel.wm_attributes(window.sign, "-alpha")), SIGN_ALPHA, 2)  # still whole
        self.pump(lambda: float(tk.Toplevel.wm_attributes(window.sign, "-alpha")) < SIGN_ALPHA - 0.1, "the fade begun")
        self.assertNotEqual(window.flashed, "")  # still there while it fades
        window.press("space")  # another sign: whole again
        self.root.update()
        self.assertAlmostEqual(float(tk.Toplevel.wm_attributes(window.sign, "-alpha")), SIGN_ALPHA, 2)
        self.pump(lambda: window.flashed == "", "the sign gone", timeout=FLASH_MS / 1000 + 2)

    def test_pause_sign_with_the_controls_hidden(self) -> None:
        """The sign goes on screen before the controls come back, and its time starts once it
        is drawn (owner, 2026-11-29: drawing them took most of it)."""
        from app.media_player_window import FLASH_MS, PAUSE_GLYPH

        window = self.start()
        self.engine.duration = 3_600_000
        self.playing(window, at=60_000)
        self.clock.now += 60.0
        window.refresh_controls()
        self.assertFalse(window._controls_visible)
        signs: list[str] = []
        show = window._show_controls

        def showing(on: bool) -> None:
            signs.append(window.flashed)
            show(on)

        window._show_controls = showing
        window._on_key(SimpleNamespace(keysym="space", state=0))
        self.assertEqual(signs[:1], [PAUSE_GLYPH])  # the sign first, then the controls
        self.assertTrue(window._controls_visible)
        self.assertEqual(window.flashed, PAUSE_GLYPH)
        self.root.update()
        self.assertTrue(window.flash_card.winfo_ismapped())
        self.wait(FLASH_MS / 1000 * 0.6)
        self.assertEqual(window.flashed, PAUSE_GLYPH)
        self.pump(lambda: window.flashed == "", "the sign gone")

    def test_the_sign_counts_from_when_it_is_drawn(self) -> None:
        from app.media_player_window import FLASH_MS, PAUSE_GLYPH

        window = self.start()
        self.engine.duration = 3_600_000
        self.playing(window, at=60_000)
        window.press("space")
        time.sleep(FLASH_MS / 1000 + 0.1)  # Tk busy drawing meanwhile: the time not yet running
        self.root.update()
        self.assertEqual(window.flashed, PAUSE_GLYPH)
        self.pump(lambda: window.flashed == "", "the sign gone")

    def test_a_jump_shows_where_it_went(self) -> None:
        from app.media_player_window import BACK_GLYPH, FORWARD_GLYPH

        window = self.start()
        self.engine.duration = 3_600_000
        self.playing(window, at=60_000)
        window.press("Right")
        self.assertEqual(window.flashed, FORWARD_GLYPH)
        self.assertEqual(window.flash_text.cget("text"), "1:30")
        window.press("Left")
        self.assertEqual(window.flashed, BACK_GLYPH)
        self.assertEqual(window.flash_text.cget("text"), "1:20")

    def test_the_sound_shows_its_level_but_not_from_the_slider(self) -> None:
        from app.media_player_window import MUTED_GLYPH, VOLUME_GLYPH

        window = self.start()
        self.playing(window, at=1_000)
        window.set_volume(50, flash=False)
        self.assertEqual(window.flashed, "")
        window.press("Up")
        self.assertEqual(window.flashed, VOLUME_GLYPH)
        self.assertEqual(window.flash_text.cget("text"), "55%")
        window.press("m")
        self.assertEqual(window.flashed, MUTED_GLYPH)
        self.assertFalse(window.flash_text.winfo_manager())  # no level while muted

    def test_not_over_the_resume_prompt(self) -> None:
        window = self.start()
        self.engine.duration = 3_600_000
        self.stdin.feed(play(start_ms=600_000, ask_resume=True))
        self.pump(lambda: window._prompt, "the prompt")
        window.press("Up")
        self.assertEqual(window.flashed, "")


class FakeMediaKeys:
    """The media keys' seam: the window they went to, a key pressed at will."""

    def __init__(self) -> None:
        self.window = 0
        self.deliver: Callable[[str], None] | None = None
        self.detached = False

    def attach(self, window_id: int, deliver: Callable[[str], None]) -> bool:
        self.window, self.deliver = window_id, deliver
        return True

    def detach(self) -> None:
        self.detached = True

    def press(self, name: str) -> None:
        assert self.deliver is not None
        self.deliver(name)


class RoundThreeTests(PlayerTestCase):
    """Round 3 (owner, 2026-11-21): clearer voices, the picture, the sleep timer, chapters, the
    subtitles' look, a held press, the keys' list, the media keys and the More menu."""

    def test_d_switches_clearer_voices_and_it_is_remembered(self) -> None:
        window = self.start()
        self.playing(window, at=1_000)
        window.press("d")
        self.pump(self.called("set_voices", True), "voices on")
        self.assertEqual(window.notice_text, "Clearer voices on")
        self.assertIn("Clearer voices (D)", window.audio_menu_labels())
        window.close()
        self.assertTrue(json.loads(self.settings.read_text(encoding="utf-8"))["voices"])
        self.engine.calls.clear()
        again = self.start()
        self.pump(self.called("set_voices", True), "voices on at the start")
        self.assertTrue(again.voices)

    def test_l_steps_through_the_picture(self) -> None:
        window = self.start()
        self.playing(window, at=1_000)
        for level in (1, 2, 0):
            window.press("l")
            self.pump(self.called("set_brightness", level), f"picture {level}")
        self.assertEqual(window.notice_text, "Picture: Normal")

    def test_the_sleep_timer_fades_then_pauses(self) -> None:
        window = self.start()
        self.engine.duration = 3_600_000
        self.playing(window, at=1_000)
        window.press("t")
        self.assertEqual(window.sleep, 15)
        self.assertEqual(window.notice_text, "Sleep timer: 15 min")
        self.assertIn("Sleep timer: 15 min left (T)", window.more_menu_labels())
        window._sleep_tick()
        self.clock.now += 890  # 10 s left: the sound fades
        window._sleep_tick()
        self.pump(self.called("volume", 67), "faded")
        self.assertFalse(window.paused)
        self.clock.now += 11
        window._sleep_tick()
        self.assertTrue(window.paused)
        self.assertEqual(window.sleep, 0)
        self.assertEqual(window.notice_text, "Sleep timer: paused")
        self.pump(lambda: self.engine.calls[-1] == ("volume", 100), "the sound back")

    def test_the_sleep_timer_counts_only_playing_time(self) -> None:
        window = self.start()
        self.engine.duration = 3_600_000
        self.playing(window, at=1_000)
        window.set_sleep(30)
        window._sleep_tick()
        window.press("space")  # paused
        self.clock.now += 600
        window._sleep_tick()
        self.assertEqual(window.sleep_left, 1_800.0)

    def test_t_goes_round_to_off(self) -> None:
        window = self.start()
        self.playing(window, at=1_000)
        for expected in (15, 30, 45, 60, 90, -1, 0):
            window.press("t")
            self.assertEqual(window.sleep, expected)
        self.assertEqual(window.notice_text, "Sleep timer: Off")

    def test_sleep_at_the_end_of_this_video_asks_for_no_next_episode(self) -> None:
        from app.media_player_logic import SLEEP_END

        window = self.start()
        self.engine.duration = 3_600_000
        self.playing(window, play(next_label="S01E04"), at=3_590_000)
        window.set_sleep(SLEEP_END)
        self.wait(0.6)
        self.assertFalse(window.countdown_shown)
        self.engine.end()
        self.pump(lambda: any(isinstance(m, Ended) for m in self.sent()), "Ended")
        self.assertFalse(any(isinstance(m, WantNext) for m in self.sent()))
        self.assertEqual(window.sleep, 0)
        self.assertEqual(window.notice_text, "Sleep timer: paused")

    def test_page_keys_jump_between_chapters(self) -> None:
        window = self.start()
        self.engine.duration = 3_600_000
        self.engine.chapter_list = [(0, "Opening"), (600_000, ""), (1_200_000, "Finale")]
        self.playing(window, at=700_000)
        self.pump(lambda: len(window.chapters) == 3, "the chapters")
        window.press("Next")
        self.pump(self.called("seek", 1_200_000), "the next chapter")
        self.assertEqual(window.notice_text, "Finale")
        window.press("Prior")  # just into it: the one before
        self.pump(self.called("seek", 600_000), "the chapter before")
        self.assertEqual(window.notice_text, "Chapter 2")
        self.assertIn("Chapters (PgUp / PgDn)", window.more_menu_labels())
        self.assertTrue(window.seek_bar.find_withtag("chapter"))

    def test_no_chapters_no_chapters_line(self) -> None:
        window = self.start()
        self.playing(window, at=1_000)
        self.assertEqual(
            window.more_menu_labels(),
            [
                "Picture: Normal (L)",
                "Fill the window (A)",
                "Picture shape: The video's own",
                "Repeat this video (R)",
                "Sound output…",
                "Stay on top",
                "Sleep timer: Off (T)",
                "Screenshot (S)",
                "Keyboard shortcuts (?)",
            ],
        )

    def test_a_bigger_subtitle_opens_the_video_again_where_it_was(self) -> None:
        window = self.start()
        self.engine.duration = 3_600_000
        self.playing(window, at=60_000)
        window.set_subtitle_size(2)
        self.pump(self.called("play",), "played again")
        calls = self.engine.calls
        self.assertLess(calls.index(("restyle", 2, False)), calls.index(("seek", 60_000)))
        self.assertIn(("load", play().file), calls)
        self.assertEqual(window.notice_text, "Subtitles: Large")
        self.assertIn(Happened(kind="engine_restarted"), self.sent())
        self.assertIn("Size: Large", window.subtitle_menu_labels())
        window.close()
        saved = json.loads(self.settings.read_text(encoding="utf-8"))
        self.assertEqual(saved["subtitle_size"], 2)
        self.engine.calls.clear()
        self.start()
        self.pump(self.called("restyle", 2, False), "restyled at the start")
        calls = self.engine.calls
        self.pump(lambda: any(call[0] == "attach" for call in calls), "attached")
        attach = next(i for i, call in enumerate(calls) if call[0] == "attach")
        self.assertLess(calls.index(("restyle", 2, False)), attach)

    def test_higher_subtitles_keep_a_pause(self) -> None:
        window = self.start()
        self.engine.duration = 3_600_000
        self.playing(window, at=60_000)
        window.press("space")
        self.engine.calls.clear()
        window.toggle_subtitles_higher()
        self.pump(self.called("pause",), "paused again")
        self.assertIn(("restyle", 1, True), self.engine.calls)
        self.assertTrue(window.paused)

    def test_a_held_press_plays_faster_until_let_go(self) -> None:
        window = self.start()
        self.engine.duration = 3_600_000
        self.playing(window, at=1_000)
        self.root.update()
        at = int(time.monotonic() * 1000) & 0x7FFFFFFF
        window.video.event_generate("<ButtonPress-1>", x=10, y=10, time=at)
        self.pump(lambda: window.held, "held")
        self.pump(self.called("set_rate", 2.0), "faster")
        window.video.event_generate("<ButtonRelease-1>", x=10, y=10, time=at + 900)
        self.pump(self.called("set_rate", 1.0), "back to normal")
        self.assertFalse(window.held)
        self.wait(0.4)
        self.assertFalse(window.paused)  # no click

    def test_question_mark_shows_the_keys_and_esc_hides_them(self) -> None:
        window = self.start()
        self.playing(window, at=1_000)
        window.press("question")
        self.root.update()
        self.assertTrue(window.shortcuts_shown)
        window.press("Escape")
        self.root.update()
        self.assertFalse(window.shortcuts_shown)
        window.press("F1")
        self.root.update()
        self.assertTrue(window.shortcuts_shown)

    def test_media_keys(self) -> None:
        keys = FakeMediaKeys()
        window = self.start(media_keys=keys)
        self.assertEqual(keys.window, window.video.winfo_id())
        self.engine.duration = 3_600_000
        self.playing(window, at=60_000)
        keys.press("play_pause")
        self.pump(lambda: window.paused, "paused by the key")
        keys.press("play_pause")
        self.pump(lambda: not window.paused, "playing by the key")
        keys.press("next")  # a film: a jump
        self.pump(self.called("seek", 90_000), "forward")
        keys.press("stop")
        self.pump(lambda: window.paused, "stopped: paused")
        window.close()
        self.assertTrue(keys.detached)

    def test_the_next_media_key_asks_for_the_next_episode(self) -> None:
        keys = FakeMediaKeys()
        window = self.start(media_keys=keys)
        self.playing(window, play(next_label="S01E04"), at=60_000)
        keys.press("next")
        self.pump(lambda: WantNext(by_hand=True) in self.sent(), "WantNext")


class FakeSound:
    def __init__(self) -> None:
        self.deliver: Callable[[str], None] | None = None
        self.stopped = False

    def start(self, deliver: Callable[[str], None]) -> None:
        self.deliver = deliver

    def stop(self) -> None:
        self.stopped = True


class FakeThumbs:
    def __init__(self) -> None:
        self.window = 0
        self.deliver: Callable[[str], None] | None = None
        self.looks: list[tuple[bool, tuple[str, ...], tuple[bool, ...]]] = []
        self.detached = False

    def attach(self, window: int, deliver: Callable[[str], None]) -> bool:
        self.window, self.deliver = window, deliver
        return True

    def update(self, playing: bool, tips: Any, enabled: Any) -> None:
        self.looks.append((playing, tuple(tips), tuple(enabled)))

    def detach(self) -> None:
        self.detached = True


def show_play(**changes: Any) -> Play:
    return play(
        episodes=("S01E01 · Pilot", "S01E02", "S01E03 · The Night Watch", "S02E01 · Back"),
        episode_seasons=(1, 1, 1, 2),
        episodes_watched=(True, True, False, False),
        episode_index=2,
        previous_label="S01E02",
        next_label="S02E01",
        **changes,
    )


class RoundFourTests(PlayerTestCase):
    """Round 4 (owner, 2026-11-21): Ends at, the sound up to 150 %, a pause on a lock or the
    sound gone, the Episodes panel, the taskbar preview's buttons, Skip credits."""

    def test_ends_at_says_when_it_ends(self) -> None:
        import time as clock_module

        window = self.start(wall=lambda: 0.0)
        self.engine.duration = 3_600_000
        self.playing(window, at=600_000)
        self.pump(lambda: window.ends_label.cget("text") != "", "Ends at")
        expected = clock_module.strftime("%H:%M", clock_module.localtime(3_000.0))
        self.assertEqual(window.ends_label.cget("text"), f"Ends at {expected}")

    def test_the_sound_goes_up_to_150(self) -> None:
        window = self.start()
        self.playing(window, at=1_000)
        window.set_volume(148)
        window.press("Up")
        self.pump(self.called("volume", 150), "150 %")
        self.assertEqual(window.volume, 150)
        window.close()
        self.assertEqual(json.loads(self.settings.read_text(encoding="utf-8"))["volume"], 150)

    def test_a_lock_or_the_sound_gone_pauses(self) -> None:
        keys, sound = FakeMediaKeys(), FakeSound()
        window = self.start(media_keys=keys, sound=sound)
        self.engine.duration = 3_600_000
        self.playing(window, at=60_000)
        keys.press("lock")
        self.pump(lambda: window.paused, "paused by the lock")
        self.assertEqual(window.notice_text, "Paused: this PC was locked")
        keys.press("lock")  # paused already: stays paused
        self.wait(0.2)
        self.assertTrue(window.paused)
        window.press("space")
        assert sound.deliver is not None
        sound.deliver("sound_gone")
        self.pump(lambda: window.paused, "paused by the sound gone")
        self.assertEqual(window.notice_text, "Paused: the headphones or speakers went away")
        window.close()
        self.assertTrue(sound.stopped)

    def test_the_episodes_panel_lists_the_season_and_a_pick_asks_for_it(self) -> None:
        window = self.start()
        self.playing(window, show_play(), at=1_000)
        self.root.update()
        self.assertTrue(window.episodes_button.winfo_manager())
        window.toggle_episodes()
        self.root.update()
        self.assertTrue(window.episodes_shown)
        self.assertEqual(
            window.episode_rows(),
            ["S01E01 · Pilot  ✓", "S01E02  ✓", "S01E03 · The Night Watch"],
        )
        window._step_season(1)
        self.assertEqual(window.episode_rows(), ["S02E01 · Back"])
        window.want_episode(3)
        self.pump(lambda: WantEpisode(index=3) in self.sent(), "WantEpisode")
        self.assertFalse(window.episodes_shown)
        window.toggle_episodes()
        self.root.update()
        window.press("Escape")
        self.root.update()
        self.assertFalse(window.episodes_shown)
        window.want_episode(2)  # this one: nothing asked
        self.assertEqual([m for m in self.sent() if isinstance(m, WantEpisode)], [
            WantEpisode(index=3)
        ])

    def test_the_wheel_scrolls_the_episodes_not_the_sound(self) -> None:
        window = self.start()
        self.playing(window, show_play(), at=1_000)
        window.toggle_episodes()
        self.root.update()
        card = window._episodes_card
        inside = SimpleNamespace(
            delta=120, x_root=card.winfo_rootx() + 10, y_root=card.winfo_rooty() + 10
        )
        self.assertIsNone(window._on_wheel(inside))
        self.assertEqual(window.volume, 100)
        outside = SimpleNamespace(delta=-120, x_root=-5_000, y_root=-5_000)
        self.assertEqual(window._on_wheel(outside), "break")
        self.assertEqual(window.volume, 95)

    def test_a_film_has_no_episodes_button(self) -> None:
        window = self.start()
        self.playing(window, at=1_000)
        self.root.update()
        self.assertFalse(window.episodes_button.winfo_manager())
        window.toggle_episodes()
        self.assertFalse(window.episodes_shown)

    def test_the_taskbar_buttons(self) -> None:
        thumbs = FakeThumbs()
        window = self.start(thumbs=thumbs)
        self.engine.duration = 3_600_000
        self.playing(window, show_play(), at=60_000)
        self.root.update()
        self.pump(lambda: thumbs.window != 0, "attached")
        playing, tips, enabled = thumbs.looks[-1]
        self.assertTrue(playing)
        self.assertEqual(tips, ("Previous episode (P)", "Pause (Space)", "Next episode (N)"))
        self.assertEqual(enabled, (True, True, True))
        assert thumbs.deliver is not None
        thumbs.deliver("play_pause")
        self.pump(lambda: window.paused, "paused from the taskbar")
        self.assertFalse(thumbs.looks[-1][0])
        thumbs.deliver("next")
        self.pump(lambda: WantNext(by_hand=True) in self.sent(), "next from the taskbar")
        window.close()
        self.assertTrue(thumbs.detached)

    def test_skip_credits_for_a_film(self) -> None:
        window = self.start()
        self.engine.duration = 6_000_000
        self.playing(window, play(credits_ms=5_400_000), at=5_000_000)
        self.wait(0.4)
        self.assertFalse(window.credits_shown)
        self.engine.position = 5_500_000
        self.pump(lambda: window.credits_shown, "Skip credits")
        window.skip_credits()
        self.pump(self.called("seek", 6_000_000 - 1_000), "to the end")
        self.assertFalse(window.credits_shown)

    def test_no_skip_credits_with_a_next_episode(self) -> None:
        window = self.start()
        self.engine.duration = 6_000_000
        self.playing(window, play(credits_ms=5_400_000, next_label="S01E04"), at=5_500_000)
        self.wait(0.4)
        self.assertFalse(window.credits_shown)
        self.assertTrue(window.countdown_shown)


class FakePreview:
    """The seek bar's pictures: a grey picture per wish, the wishes kept."""

    def __init__(self) -> None:
        self.asked: list[tuple[str, int, int]] = []

    def picture(self, path: str, ms: int, width: int) -> Any:
        from PIL import Image

        self.asked.append((path, ms, width))
        return Image.new("RGB", (width, width * 9 // 16), (90, 90, 90))

    def release(self) -> None:
        pass


class PreviewTests(PlayerTestCase):
    def hover(self, window: Any, fraction: float) -> None:
        self.root.update()
        bar = window.seek_bar
        window._seek_hover(SimpleNamespace(widget=bar, x=round(bar.winfo_width() * fraction)))

    def test_hovering_the_seek_bar_shows_the_picture_above_the_time(self) -> None:
        preview = FakePreview()
        window = self.start(preview=preview)
        self.engine.duration = 7_200_000
        self.playing(window, at=1_000)
        self.pump(lambda: window._duration == 7_200_000, "the length")
        self.hover(window, 0.5)
        tip = window._time_tip
        self.pump(lambda: bool(str(tip.cget("image"))), "the picture")
        self.assertEqual(str(tip.cget("compound")), "top")
        path, place, width = preview.asked[0]
        self.assertEqual(path, play().file)
        self.assertEqual(place % 24_000, 12_000)  # the middle of its place
        self.assertEqual(width, window._px(240))
        # The same place again: kept, not asked for again.
        self.hover(window, 0.5)
        self.root.update()
        self.assertEqual(len(preview.asked), 1)

    def test_the_mini_players_bar_has_no_picture(self) -> None:
        preview = FakePreview()
        window = self.start(preview=preview)
        self.engine.duration = 3_600_000
        self.playing(window, at=1_000)
        self.pump(lambda: window._duration == 3_600_000, "the length")
        window._on_key(SimpleNamespace(keysym="h", state=0x4))
        self.root.update()
        bar = window.mini_seek_bar
        window._seek_hover(SimpleNamespace(widget=bar, x=10))
        self.root.update()
        self.assertEqual(preview.asked, [])
        self.assertEqual(str(window._time_tip.cget("image")), "")

    def test_a_new_video_forgets_the_pictures(self) -> None:
        preview = FakePreview()
        window = self.start(preview=preview)
        self.engine.duration = 3_600_000
        self.playing(window, at=1_000)
        self.pump(lambda: window._duration == 3_600_000, "the length")
        self.hover(window, 0.25)
        self.pump(lambda: len(window._pictures) == 1, "a picture kept")
        self.playing(window, play(file="C:\\Videos\\Other.mkv"), at=1_000)
        self.assertEqual(window._pictures, {})


class FakeDrops:
    """Explorer drops' seam: the windows accepting them, and a drop handed over at will."""

    def __init__(self) -> None:
        self.attached: dict[int, Callable[[list[str]], None]] = {}
        self.detached: list[int] = []

    def attach(self, window_id: int, deliver: Callable[[list[str]], None]) -> bool:
        self.attached[window_id] = deliver
        return True

    def detach(self, window_id: int) -> None:
        self.detached.append(window_id)


class ClickAndDropTests(PlayerTestCase):
    def click(self, widget: Any) -> None:
        # Real times: Tk tells a double click by them (generated events otherwise all say 0).
        at = int(time.monotonic() * 1000) & 0x7FFFFFFF
        widget.event_generate("<ButtonPress-1>", x=10, y=10, time=at)
        widget.event_generate("<ButtonRelease-1>", x=10, y=10, time=at + 1)

    def wait(self, seconds: float) -> None:
        deadline = time.monotonic() + seconds
        while time.monotonic() < deadline:
            self.root.update()
            time.sleep(0.01)

    def test_a_click_on_the_picture_pauses_and_plays(self) -> None:
        window = self.start()
        self.engine.duration = 3_600_000
        self.playing(window, at=1_000)
        self.root.update()
        self.click(window.video)
        self.assertFalse(window.paused)  # not yet: a second click may come (full screen)
        self.pump(lambda: window.paused, "paused by a click")
        self.wait(0.6)  # past Windows' double-click time: a click of its own
        self.click(window.video)
        self.pump(lambda: not window.paused, "playing again by a click")
        self.assertFalse(window.full_screen)

    def test_a_double_click_goes_full_screen_without_pausing(self) -> None:
        window = self.start()
        self.engine.duration = 3_600_000
        self.playing(window, at=1_000)
        self.root.update()
        for _ in range(2):
            self.click(window.video)
        self.root.update()
        self.assertTrue(window.full_screen)
        self.wait(0.4)
        self.assertFalse(window.paused)

    def test_a_dropped_file_goes_to_the_app(self) -> None:
        drops = FakeDrops()
        window = self.start(drops=drops)
        ids = {window.winfo_id(), *(layer.winfo_id() for layer in window._layers())}  # the glass too
        self.assertEqual(set(drops.attached), ids)
        drops.attached[window.winfo_id()](["C:\\Downloads\\Holiday.mp4", "C:\\other.mkv"])
        self.pump(
            lambda: OpenFile(file="C:\\Downloads\\Holiday.mp4") in self.sent(), "OpenFile"
        )
        self.assertEqual([m for m in self.sent() if isinstance(m, OpenFile)], [
            OpenFile(file="C:\\Downloads\\Holiday.mp4")
        ])  # the first of a drop
        window.close()
        self.assertEqual(set(drops.detached), ids)


class ControlTests(PlayerTestCase):
    def test_controls_fade_after_idle(self) -> None:
        window = self.start()
        self.engine.duration = 3_600_000
        self.playing(window, at=1_000)
        self.root.update()
        video = window.video  # the pointer resting on the picture
        self.pointer = (
            video.winfo_rootx() + video.winfo_width() // 2,
            video.winfo_rooty() + video.winfo_height() // 2,
        )
        window.activity()
        window.refresh_controls()
        self.assertTrue(window.controls_visible)
        self.clock.now += 1.4
        window.refresh_controls()
        self.assertTrue(window.controls_visible)
        self.clock.now += 0.2  # 1.6 s idle
        window.refresh_controls()
        self.assertFalse(window.controls_visible)
        # Off the player, they go after half a second.
        self.pointer = FAR_AWAY
        window.activity()
        self.clock.now += 0.4
        window.refresh_controls()
        self.assertTrue(window.controls_visible)
        self.clock.now += 0.2
        window.refresh_controls()
        self.assertFalse(window.controls_visible)
        window.activity()  # the pointer moves
        window.refresh_controls()
        self.assertTrue(window.controls_visible)
        # The pointer resting on the controls keeps them.
        self.root.update()
        band = window.bottom_band
        self.pointer = (
            band.winfo_rootx() + band.winfo_width() // 2,
            band.winfo_rooty() + band.winfo_height() // 2,
        )
        self.clock.now += 10
        window.refresh_controls()
        self.assertTrue(window.controls_visible)
        self.pointer = FAR_AWAY
        window.refresh_controls()
        self.assertFalse(window.controls_visible)
        # Paused: they stay.
        window.press("space")
        self.clock.now += 10
        window.refresh_controls()
        self.assertTrue(window.controls_visible)

    def test_seek_bar_shows_elapsed_and_remaining(self) -> None:
        window = self.start()
        self.engine.duration = 3_600_000
        self.playing(window, at=754_000)
        self.assertEqual(window.elapsed_label.cget("text"), "12:34")
        self.assertEqual(window.remaining_label.cget("text"), "−47:26")
        window.seek_to_fraction(0.5)
        self.pump(self.called("seek", 1_800_000), "seek to the middle")

    def test_stay_on_top_in_settings_and_the_full_screen_button(self) -> None:
        window = self.start()
        self.assertFalse(window.on_top)
        [on_top] = [e for e in window.more_menu_entries() if e.label == "Stay on top"]
        assert on_top.action is not None
        on_top.action()
        self.assertTrue(window.on_top)
        self.assertTrue(bool(window.attributes("-topmost")))
        window.full_screen_button.invoke()
        self.assertTrue(window.full_screen)
        self.assertNotIn("Stay on top", window.more_menu_labels())  # window mode only
        window.full_screen_button.invoke()
        self.assertFalse(window.full_screen)

    def test_notice_shows_then_goes(self) -> None:
        window = self.start()
        self.stdin.feed(Notice(text="Plex didn't answer"))
        self.pump(lambda: window.notice_text == "Plex didn't answer", "the notice")
        self.clock.now += 10
        window.refresh_controls()
        self.assertEqual(window.notice_text, "")


class MarkerTests(PlayerTestCase):
    def test_skip_intro_shows_inside_intro_and_seeks_to_its_end(self) -> None:
        window = self.start()
        self.engine.duration = 2_700_000
        self.playing(window, play(intro=(30_000, 95_000)), at=10_000)
        self.assertFalse(window.skip_shown)
        self.engine.position = 30_000
        self.pump(lambda: window.skip_shown, "Skip intro")
        self.assertEqual(window.skip_button.cget("text"), "Skip intro")
        window.skip_button.invoke()
        self.pump(self.called("seek", 95_000), "the seek to the intro's end")
        self.pump(lambda: not window.skip_shown, "Skip intro gone")
        self.assertIn(Position(ms=95_000, duration_ms=2_700_000, state="playing"), self.sent())

    def test_no_skip_intro_without_a_marker(self) -> None:
        window = self.start()
        self.engine.duration = 2_700_000
        self.playing(window, at=40_000)
        self.assertFalse(window.skip_shown)

    def test_countdown_sends_want_next_at_zero_and_cancel_stops_it(self) -> None:
        window = self.start()
        self.engine.duration = 1_800_000
        message = play(next_label="S01E04")
        self.playing(window, message, at=1_700_000)
        self.assertFalse(window.countdown_shown)
        self.engine.position = 1_780_000  # 20 s before the end: no credits marker
        self.pump(lambda: window.countdown_shown, "the countdown")
        self.assertEqual(window.countdown_text, "Next episode S01E04 in 10…")
        self.engine.position = 1_785_000
        self.pump(lambda: window.countdown_text.endswith("in 5…"), "5 left")
        self.assertNotIn(WantNext(), self.sent())
        self.engine.position = 1_790_000
        self.pump(lambda: WantNext() in self.sent(), "WantNext")
        self.engine.position = 1_791_000
        self.pump(lambda: window.position_ms == 1_791_000)
        self.assertEqual(self.sent().count(WantNext()), 1)

        # The same with Cancel: no WantNext, not even at the end.
        self.lines.clear()
        self.playing(window, dataclasses.replace(message, credits_ms=1_700_000), at=1_000)
        self.engine.position = 1_700_000  # the credits marker
        self.pump(lambda: window.countdown_shown, "the countdown at the credits")
        window.cancel_button.invoke()
        self.assertFalse(window.countdown_shown)
        self.engine.position = 1_799_000
        self.pump(lambda: window.position_ms == 1_799_000)
        self.engine.end()
        self.pump(lambda: Ended(duration_ms=1_800_000) in self.sent(), "Ended")
        self.assertNotIn(WantNext(), self.sent())
        self.assertFalse(window.countdown_shown)

    def test_play_now_and_the_end_ask_for_the_next(self) -> None:
        window = self.start()
        self.engine.duration = 1_800_000
        self.playing(window, play(next_label="S01E04", credits_ms=1_795_000), at=1_795_000)
        self.pump(lambda: window.countdown_shown, "the countdown")
        window.play_now_button.invoke()
        self.assertEqual(self.sent().count(WantNext()), 1)
        # A countdown still running when the video ends: the next one now.
        self.lines.clear()
        self.playing(window, play(next_label="S01E05", credits_ms=1_795_000), at=1_795_000)
        self.pump(lambda: window.countdown_shown, "the second countdown")
        self.engine.end()
        self.pump(lambda: WantNext() in self.sent(), "WantNext at the end")

    def test_no_countdown_without_a_next_episode(self) -> None:
        window = self.start()
        self.engine.duration = 1_800_000
        self.playing(window, at=1_790_000)
        self.assertFalse(window.countdown_shown)


class SubtitleTests(PlayerTestCase):
    def test_find_subtitles_sends_request_and_loads_reply(self) -> None:
        window = self.start()
        self.engine.duration = 1_800_000
        self.playing(window, at=1_000)
        labels = window.subtitle_menu_labels()
        self.assertIn("Find subtitles…", labels)
        self.assertIn("Always pick: The video's own", labels)
        window.find_subtitles("nl")
        self.assertIn(FindSubtitles(language="nl"), self.sent())
        self.assertEqual(window.notice_text, "Looking for subtitles…")
        self.stdin.feed(LoadSubtitle(path="C:\\Videos\\Lantern Hill\\Lantern.Hill.S01E03.nl.srt"))
        self.pump(
            self.called("add_subtitle", "C:\\Videos\\Lantern Hill\\Lantern.Hill.S01E03.nl.srt"),
            "the subtitle loaded",
        )
        self.pump(lambda: Tracks(audio="", subtitles="nl") in self.sent(), "the hand pick")
        self.assertEqual(window.notice_text, "")
        self.stdin.feed(Notice(text="No Dutch subtitles found."))
        self.pump(lambda: window.notice_text == "No Dutch subtitles found.", "the notice")

    def test_a_subtitle_link_with_its_language(self) -> None:
        """The standalone host's: a play link's subtitle, loaded at the start in the language that applies."""
        window = self.start()
        self.playing(window, at=1_000)
        link = "http://192.168.1.20:58762/p/token/sub/0.vtt"
        self.stdin.feed(LoadSubtitle(path=link, language="nl"))
        self.pump(self.called("add_subtitle", link), "the subtitle loaded")
        self.pump(lambda: Tracks(audio="", subtitles="nl") in self.sent(), "its language")

    def test_a_loaded_subtitle_wears_the_name_it_came_with(self) -> None:
        """A forced file is told from a plain one in the list: its own name, not "Track 2"."""
        window = self.start()
        self.engine.subtitles = [Track(3, "eng", "English")]
        self.playing(window, at=1_000)
        link = "http://192.168.1.20:58762/p/token/sub/0.vtt"
        self.stdin.feed(LoadSubtitle(path=link, language="nl", name="Dutch · foreign speech only", forced=True))
        self.pump(self.called("add_subtitle", link), "the subtitle loaded")
        self.engine.subtitles = [Track(3, "eng", "English"), Track(7, "", "")]
        self.pump(lambda: len(window.subtitle_tracks) == 2, "the new track")
        self.assertEqual(window.subtitle_menu_labels()[:3], ["Off", "English", "Dutch · foreign speech only"])

    def test_the_find_menu_says_which_it_will_do(self) -> None:
        window = self.start()
        self.playing(window, play(others_ok=True, have_full=("nl",)), at=1_000)
        labels = window.find_menu_labels()
        self.assertIn("Dutch (find others)", labels)
        self.assertIn("English", labels)  # no full English one: it finds one
        self.assertNotIn("Dutch", labels)

    def test_an_older_server_finds_as_before(self) -> None:
        window = self.start()
        self.playing(window, play(others_ok=False, have_full=("nl",)), at=1_000)
        self.assertNotIn("Dutch (find others)", window.find_menu_labels())
        window.find_subtitles("nl")
        self.assertIn(FindSubtitles(language="nl"), self.sent())  # no `other`

    def test_find_asks_for_others_only_where_a_full_one_is_there(self) -> None:
        window = self.start()
        self.playing(window, play(others_ok=True, have_full=("nl",)), at=1_000)
        window.find_subtitles("nl")
        window.find_subtitles("en")
        self.assertIn(FindSubtitles(language="nl", other=True), self.sent())
        self.assertIn(FindSubtitles(language="en"), self.sent())

    def test_a_found_full_subtitle_makes_the_next_find_one_for_others(self) -> None:
        window = self.start()
        self.playing(window, play(others_ok=True), at=1_000)
        window.find_subtitles("en")
        self.stdin.feed(LoadSubtitle(path="C:\\Videos\\Lantern.en.srt", name="English"))
        self.pump(lambda: "English (find others)" in window.find_menu_labels(), "the label")
        window.find_subtitles("fr")
        self.stdin.feed(LoadSubtitle(path="C:\\Videos\\Lantern.fr.srt", name="French · foreign speech only", forced=True))
        self.wait(0.2)
        self.assertNotIn("French (find others)", window.find_menu_labels())  # foreign speech only: not a full one

    def test_two_subtitles_of_one_name_are_numbered(self) -> None:
        window = self.start()
        self.engine.subtitles = [Track(3, "eng", "English"), Track(4, "eng", "English"), Track(5, "dut", "Dutch")]
        self.playing(window, at=1_000)
        self.pump(lambda: len(window.subtitle_tracks) == 3, "the tracks")
        self.assertEqual(window.subtitle_menu_labels()[:4], ["Off", "English", "English 2", "Dutch"])

    def test_forced_never_shows_as_a_word(self) -> None:
        window = self.start()
        self.engine.subtitles = [
            Track(3, "eng", "English [Forced]"),
            Track(4, "dut", "Forced"),
            Track(5, "", "Forced"),
            Track(6, "fre", "French"),
        ]
        self.playing(window, at=1_000)
        self.pump(lambda: len(window.subtitle_tracks) == 4, "the tracks")
        self.assertEqual(
            window.subtitle_menu_labels()[1:5],
            ["English · foreign speech only", "Dutch · foreign speech only", "Foreign speech only", "French"],
        )

    def test_a_loaded_subtitle_without_a_name_is_numbered_as_before(self) -> None:
        window = self.start()
        self.engine.subtitles = [Track(3, "eng", "English")]
        self.playing(window, at=1_000)
        self.stdin.feed(LoadSubtitle(path="C:\\Videos\\Lantern.nl.srt"))
        self.engine.subtitles = [Track(3, "eng", "English"), Track(7, "", "")]
        self.pump(lambda: len(window.subtitle_tracks) == 2, "the new track")
        self.assertEqual(window.subtitle_menu_labels()[:3], ["Off", "English", "Track 2"])

    def test_no_find_subtitles_for_a_file_from_explorer(self) -> None:
        window = self.start()
        self.playing(window, play(find_subtitles=False), at=1_000)
        labels = window.subtitle_menu_labels()
        self.assertNotIn("Find subtitles…", labels)
        self.assertIn("Always pick: The video's own", labels)

    ITALIAN = Track(1, "Italian", "Track 1 - [Italian]")
    ENGLISH = Track(2, "English", "Track 2 - [English]")

    def start_in_english(self, window: Any, **changes: Any) -> None:
        self.engine.audio = [self.ITALIAN, self.ENGLISH]
        self.engine.audio_playing = 1
        self.playing(window, play(start_prefer=("en",), start_fine=("en", "nl"), **changes), at=1_000)

    def test_a_video_starting_in_another_language_starts_in_english(self) -> None:
        window = self.start()
        self.start_in_english(window)
        self.pump(self.called("set_audio", 2), "English sound")
        entries = window.audio_menu_entries()
        self.assertEqual([e.label for e in entries if e.checked], ["Track 2 - [English]"])  # the one playing

    def test_it_is_not_kept_as_the_persons_choice(self) -> None:
        window = self.start()
        self.start_in_english(window)
        self.pump(self.called("set_audio", 2), "English sound")
        self.wait(0.3)
        self.assertFalse(any(isinstance(m, Tracks) for m in self.sent()))  # nothing carried to the next episode
        self.assertIn("Always pick: The video's own", window.audio_menu_labels())  # and Always pick stays unticked

    def own_choice_stands(self, **changes: Any) -> None:
        window = self.start()
        self.start_in_english(window, **changes)
        self.wait(0.4)
        self.assertNotIn(("set_audio", 2), self.engine.calls)

    def test_the_persons_always_pick_comes_first(self) -> None:
        self.own_choice_stands(always_audio="it")

    def test_a_carried_pick_comes_first(self) -> None:
        self.own_choice_stands(carry_audio="it")

    def test_a_rule_the_file_cant_follow_still_stands(self) -> None:
        self.own_choice_stands(always_audio="fr")  # the file's own sound, not the start sound

    def test_a_sound_picked_by_hand_is_not_overruled(self) -> None:
        window = self.start()
        self.engine.audio_playing = 1
        self.playing(window, play(start_prefer=("en",), start_fine=("en",)), at=1_000)  # no sounds listed yet
        window.choose_audio(1)  # before the list arrives: the person's own
        self.engine.audio = [self.ITALIAN, self.ENGLISH]
        self.wait(0.4)
        self.assertNotIn(("set_audio", 2), self.engine.calls)

    def test_a_player_told_nothing_keeps_the_files_own_sound(self) -> None:
        window = self.start()  # a PC or an app that sends no start_audio
        self.engine.audio = [self.ITALIAN, self.ENGLISH]
        self.engine.audio_playing = 1
        self.playing(window, play(), at=1_000)
        self.wait(0.4)
        self.assertFalse(any(call[0] == "set_audio" for call in self.engine.calls))

    def test_the_file_own_english_is_left_alone(self) -> None:
        window = self.start()
        self.engine.audio = [self.ENGLISH, self.ITALIAN]
        self.engine.audio_playing = 2
        self.playing(window, play(start_prefer=("en",), start_fine=("en",)), at=1_000)
        self.wait(0.4)
        self.assertFalse(any(call[0] == "set_audio" for call in self.engine.calls))

    def test_the_worker_asks_quickly_until_the_sound_is_known(self) -> None:
        engine = FakeEngine()
        events: queue.Queue[Event] = queue.Queue()
        worker = EngineWorker(engine, events)
        self.assertEqual(worker.poll_after(), media_player.POLL_S)  # nothing watched: the quiet pace
        worker._generation = 1
        worker._quick = media_player.QUICK_POLLS
        self.assertEqual(worker.poll_after(), media_player.QUICK_POLL_S)
        engine.audio = [self.ITALIAN, self.ENGLISH]
        worker._poll()
        self.assertEqual(worker.poll_after(), media_player.POLL_S)  # the sounds are in: back to the quiet pace

    def test_always_pick_sends_the_choice(self) -> None:
        window = self.start()
        self.engine.audio = [Track(1, "eng", "English"), Track(2, "dut", "Dutch")]
        self.engine.subtitles = [Track(3, "eng", "English"), Track(4, "dut", "Dutch")]
        self.playing(window, at=1_000)
        self.pump(lambda: window.subtitle_tracks != (), "the tracks")
        window.always_pick("subtitles", "nl")
        self.assertIn(AlwaysPick(kind="subtitles", language="nl"), self.sent())
        self.pump(self.called("set_subtitle", 4), "Dutch subtitles now")
        self.assertIn("Always pick: Dutch", window.subtitle_menu_labels())
        window.always_pick("audio", "")
        self.assertIn(AlwaysPick(kind="audio", language=""), self.sent())
        self.assertIn("Always pick: The video's own", window.audio_menu_labels())
        # Always pick is no hand pick: nothing to carry.
        self.assertFalse(any(isinstance(m, Tracks) for m in self.sent()))

    def test_track_menus_list_the_tracks(self) -> None:
        window = self.start()
        self.engine.audio = [Track(1, "eng", "English"), Track(2, "", "")]
        self.engine.subtitles = [Track(3, "dut", "Dutch")]
        self.playing(window, at=1_000)
        self.pump(lambda: window.audio_tracks != (), "the tracks")
        audio = window.audio_menu_labels()
        self.assertIn("English", audio)
        self.assertIn("Track 2", audio)
        subtitles = window.subtitle_menu_labels()
        self.assertEqual(subtitles[:2], ["Off", "Dutch"])
        window.choose_subtitle(-1)
        self.pump(self.called("set_subtitle", -1), "subtitles off")
        self.assertIn(Tracks(audio="", subtitles="off"), self.sent())

    def test_a_long_subtitle_menu_opens_upwards_on_the_screen(self) -> None:
        window = self.start()
        # 11 tracks: with the menu's own lines (round 3 added Size) as tall as fits above it here
        self.engine.subtitles = [Track(n, "eng", f"English {n}") for n in range(1, 12)]
        self.playing(window, at=1_000)
        self.pump(lambda: window.subtitle_tracks != (), "the tracks")
        window.update_idletasks()
        window.open_subtitle_menu()
        self.assertTrue(window._menu_open())
        top = window._menu._top
        top.update_idletasks()
        button = window.subtitles_button
        menu_top, menu_bottom = top.winfo_rooty(), top.winfo_rooty() + top.winfo_reqheight()
        self.assertLessEqual(menu_bottom, button.winfo_rooty())  # above the button
        self.assertGreaterEqual(menu_top, WORK[1])  # and on the screen
        self.assertLessEqual(menu_bottom, WORK[1] + WORK[3])


class LifeTests(PlayerTestCase):
    def test_new_play_reports_stopped_for_the_old(self) -> None:
        window = self.start()
        self.engine.duration = 1_800_000
        self.playing(window, at=120_000)
        second = play(file="C:\\Videos\\Lantern Hill\\Lantern.Hill.S01E04.mkv", title="Next")
        self.stdin.feed(second)
        self.pump(self.called("load", second.file), "the second video")
        sent = self.sent()
        self.assertIn(Stopped(ms=120_000, duration_ms=1_800_000), sent)
        self.assertEqual(sent.count(Ready()), 1)
        self.assertEqual(window.title_label.cget("text"), "Next")

    def test_position_every_ten_seconds_while_playing(self) -> None:
        window = self.start()
        self.engine.duration = 1_800_000
        self.playing(window, at=1_000)

        def reported() -> list[Position]:
            return [m for m in self.sent() if isinstance(m, Position)]

        before = len(reported())
        self.clock.now += 4
        self.engine.position = 5_000
        self.pump(lambda: window.position_ms == 5_000)
        self.assertEqual(len(reported()), before)
        self.clock.now += 6.5
        self.engine.position = 11_500
        self.pump(lambda: len(reported()) == before + 1, "a position after 10 s")
        self.assertEqual(
            reported()[-1], Position(ms=11_500, duration_ms=1_800_000, state="playing")
        )

    def test_stdin_end_closes(self) -> None:
        window = self.start()
        self.engine.duration = 1_800_000
        self.playing(window, at=42_000)
        self.stdin.close()
        self.pump(lambda: not window.winfo_exists(), "the window closed")
        self.assertEqual(self.sent()[-1], Stopped(ms=42_000, duration_ms=1_800_000))
        self.pump(self.called("release"), "the engine released")

    def test_an_early_end_is_a_pause_where_it_stopped(self) -> None:
        # libVLC's end event part-way (the share or Wi-Fi gone, a cut-off file): not watched.
        window = self.start()
        self.engine.duration = 2_700_000
        message = play(next_label="S01E04")
        self.playing(window, message, at=1_200_000)
        self.engine.end()
        paused = Position(ms=1_200_000, duration_ms=2_700_000, state="paused")
        self.pump(lambda: paused in self.sent(), "a pause where it stopped")
        self.assertFalse(any(isinstance(m, (Ended, WantNext)) for m in self.sent()))
        self.assertTrue(window.paused)
        self.assertIn(Happened(kind="read_failed"), self.sent())  # written down, kind only
        self.assertIn("stopped part-way", window.notice_text)  # and told in plain words
        self.engine.position = 0  # libVLC after its end: nothing it says counts
        self.wait(0.6)
        self.assertEqual(window.position_ms, 1_200_000)
        # Play opens the file again there.
        self.engine.calls.clear()
        window.toggle_pause()
        self.pump(self.called("play"), "playing again")
        calls = self.engine.calls
        self.assertLess(calls.index(("load", message.file)), calls.index(("seek", 1_200_000)))
        self.assertLess(calls.index(("seek", 1_200_000)), calls.index(("play",)))
        self.assertFalse(window.paused)
        self.engine.position = 1_210_000
        self.pump(lambda: window.position_ms == 1_210_000, "playing on")
        window.close()
        self.assertEqual(self.sent()[-1], Stopped(ms=1_210_000, duration_ms=2_700_000))

    def test_an_early_end_played_again_keeps_the_tracks_picked_by_hand(self) -> None:
        # The file opened again has no tracks until libVLC has opened it: a pick sent before then
        # is lost. The hand pick goes again once its fresh track lists come.
        window = self.start()
        self.engine.duration = 2_700_000
        self.engine.audio = [Track(1, "eng", "English"), Track(2, "dut", "Dutch")]
        self.engine.subtitles = [Track(3, "eng", "English"), Track(4, "dut", "Dutch")]
        self.playing(window, at=1_200_000)
        self.pump(lambda: window.subtitle_tracks != (), "the tracks")
        window.choose_subtitle(4)
        window.choose_audio(2)
        self.engine.end()
        self.pump(lambda: window.paused, "paused")
        self.engine.audio, self.engine.subtitles = [], []  # the file being opened again
        self.engine.calls.clear()
        window.toggle_pause()
        self.pump(self.called("play"), "playing again")
        self.wait(0.6)
        self.assertNotIn(("set_subtitle", 4), self.engine.calls)
        self.assertNotIn(("set_audio", 2), self.engine.calls)
        self.assertEqual(window.subtitle_tracks, ())
        self.engine.audio = [Track(1, "eng", "English"), Track(2, "dut", "Dutch")]
        self.engine.subtitles = [Track(3, "eng", "English"), Track(4, "dut", "Dutch")]
        self.pump(self.called("set_subtitle", 4), "Dutch subtitles again")
        self.pump(self.called("set_audio", 2), "Dutch audio again")
        self.assertEqual(len(window.subtitle_tracks), 2)

    def test_an_early_end_closed_is_stopped_where_it_stopped(self) -> None:
        window = self.start()
        self.engine.duration = 2_700_000
        self.playing(window, at=1_200_000)
        self.engine.end()
        self.pump(lambda: window.paused, "paused")
        window.close()
        self.assertEqual(self.sent()[-1], Stopped(ms=1_200_000, duration_ms=2_700_000))
        self.assertFalse(any(isinstance(m, Ended) for m in self.sent()))

    def test_an_end_near_the_end_or_past_the_credits_is_the_end(self) -> None:
        window = self.start()
        self.engine.duration = 2_700_000
        self.playing(window, at=2_600_000)  # within 5 % (135 s) of the end
        self.engine.end()
        self.pump(lambda: Ended(duration_ms=2_700_000) in self.sent(), "Ended")
        self.lines.clear()
        self.playing(window, play(credits_ms=2_300_000), at=2_350_000)  # past the credits
        self.engine.end()
        self.pump(lambda: Ended(duration_ms=2_700_000) in self.sent(), "Ended after the credits")

    def test_ended_is_reported_once_and_no_stopped_after_it(self) -> None:
        window = self.start()
        self.engine.duration = 60_000
        self.playing(window, at=59_000)
        self.engine.end()
        self.pump(lambda: Ended(duration_ms=60_000) in self.sent(), "Ended")
        self.assertTrue(window.paused)
        window.close()
        self.assertFalse(any(isinstance(m, Stopped) for m in self.sent()))

    def test_geometry_and_stay_on_top_are_remembered(self) -> None:
        window = self.start()
        x, y, width, height = first_geometry(WORK)
        scale = ctk.ScalingTracker.get_window_scaling(window)
        self.root.update()
        self.assertEqual(window.winfo_width(), width)
        self.assertEqual(window.winfo_height(), height)
        window.toggle_on_top()
        window.geometry(f"{round(800 / scale)}x{round(450 / scale)}+120+80")
        self.root.update()
        window.close()
        saved = json.loads(self.settings.read_text(encoding="utf-8"))
        self.assertTrue(saved["on_top"])
        self.assertEqual(saved["geometry"], [120, 80, round(800 / scale), round(450 / scale)])
        again = self.start()
        self.root.update()
        self.assertTrue(again.on_top)
        self.assertEqual((again.winfo_width(), again.winfo_height()), (800, 450))
        self.assertTrue(again.geometry().endswith("+120+80"))
        del x, y

    def test_closing_the_controls_window_closes_the_player(self) -> None:
        window = self.start()
        self.engine.duration = 1_800_000
        self.playing(window, at=42_000)
        handler = str(window.overlay.protocol("WM_DELETE_WINDOW"))
        self.assertTrue(handler)
        window.overlay.tk.eval(handler)  # Alt+F4 on the controls
        self.root.update()
        self.assertFalse(window.winfo_exists())
        self.assertEqual(self.sent()[-1], Stopped(ms=42_000, duration_ms=1_800_000))

    def test_controls_window_gone_closes_the_player(self) -> None:
        window = self.start()
        self.engine.duration = 1_800_000
        self.playing(window, at=42_000)
        window.overlay.destroy()
        self.pump(lambda: not window.winfo_exists(), "the player closed")
        self.assertEqual(self.sent()[-1], Stopped(ms=42_000, duration_ms=1_800_000))
        self.pump(self.called("release"), "the engine released")

    def test_a_broken_settings_file_starts_afresh(self) -> None:
        self.settings.write_text("{not json", encoding="utf-8")
        window = self.start()
        self.assertFalse(window.on_top)

    def test_close_while_engine_blocks(self) -> None:
        from app.media_player_window import PlayerWindow, run_player

        self.engine.duration = 1_800_000
        self.engine.hang = threading.Event()
        self.stdin.feed(play())
        timing: dict[str, float] = {}

        def close_when_hanging() -> None:
            if not self.engine.hanging.is_set():
                self.root.after(20, close_when_hanging)
                return
            window = next(w for w in self.root.winfo_children() if isinstance(w, PlayerWindow))
            timing["clicked"] = time.monotonic()
            window.close_button.invoke()

        self.root.after(50, close_when_hanging)
        code = run_player(
            self.root,
            self.engine,
            Look(),
            stdin=self.stdin,
            send=self.lines.append,
            settings_path=self.settings,
            work_area=lambda: WORK,
            pointer=lambda: FAR_AWAY,
        )
        self.assertLess(time.monotonic() - timing["clicked"], 1.0)
        self.assertEqual(code, EXIT_CLOSED)
        self.assertEqual(self.sent()[-1], Stopped(ms=0, duration_ms=0))


class MiniTests(PlayerTestCase):
    """The mini player: a small always-on-top window in a corner (Ctrl+H)."""

    def ctrl_h(self, window: Any) -> None:
        self.assertEqual(window._on_key(SimpleNamespace(keysym="h", state=0x4)), "break")
        self.root.update()

    def place(self, window: Any) -> tuple[int, int, int, int]:
        """The window's x, y (physical) and its width, height (physical)."""
        self.root.update()
        match = re.fullmatch(r"(\d+)x(\d+)\+(-?\d+)\+(-?\d+)", window.geometry())
        assert match is not None
        return (int(match[3]), int(match[4]), window.winfo_width(), window.winfo_height())

    def assertNear(self, got: tuple[int, ...], wanted: tuple[int, ...]) -> None:
        """Equal within a pixel (customtkinter rounds sizes through its units)."""
        self.assertEqual(len(got), len(wanted))
        for a, b in zip(got, wanted, strict=True):
            self.assertLessEqual(abs(a - b), 1, f"{got} != {wanted}")

    def scale(self, window: Any) -> float:
        return float(ctk.ScalingTracker.get_window_scaling(window))

    def test_ctrl_h_toggles_mini(self) -> None:
        window = self.start()
        normal = self.place(window)
        self.assertFalse(window.mini)
        self.ctrl_h(window)
        self.assertTrue(window.mini)
        self.assertNear(self.place(window), first_mini(WORK, self.scale(window)))
        self.assertTrue(bool(window.attributes("-topmost")))
        self.assertTrue(bool(window.overlay.attributes("-topmost")))
        self.ctrl_h(window)
        self.assertFalse(window.mini)
        self.assertNear(self.place(window), normal)
        self.assertFalse(bool(window.attributes("-topmost")))  # the pin is off

    def test_leaving_mini_keeps_the_pin(self) -> None:
        window = self.start()
        window.toggle_on_top()
        self.ctrl_h(window)
        self.ctrl_h(window)
        self.assertTrue(bool(window.attributes("-topmost")))

    def test_mini_button_shows_picture_in_picture(self) -> None:
        from app.media_player_window import MINI_ICON, mini_icon

        window = self.start()
        self.assertEqual(window.mini_button.cget("text"), "")
        image = window.mini_button.cget("image")
        self.assertIsNotNone(image)
        wanted = round(MINI_ICON * self.scale(window))
        self.assertEqual(image.cget("light_image").size, (wanted, wanted))  # the screen's pixels
        alpha = mini_icon(40, "#ffffff").getchannel("A").tobytes()
        self.assertGreater(alpha[24 * 40 + 26], 200)  # the small picture, filled
        self.assertLess(alpha[18 * 40 + 12], 40)  # the screen's inside, empty

    def test_mini_button_and_escape(self) -> None:
        window = self.start()
        window.mini_button.invoke()
        self.assertTrue(window.mini)
        window.press("Escape")  # back to the window, not closed
        self.root.update()
        self.assertFalse(window.mini)
        self.assertTrue(window.winfo_exists())

    def test_ctrl_h_in_full_screen_goes_mini(self) -> None:
        window = self.start()
        window.toggle_full_screen()
        self.ctrl_h(window)
        self.assertFalse(window.full_screen)
        self.assertTrue(window.mini)

    def test_f_in_mini_goes_full_screen_and_back_to_the_mini_player(self) -> None:
        window = self.start()
        normal = self.place(window)
        self.ctrl_h(window)
        mini = self.place(window)
        window.press("f")
        self.root.update()
        self.assertTrue(window.full_screen)
        self.assertFalse(window.mini)
        window.press("Escape")
        self.root.update()
        self.assertFalse(window.full_screen)
        self.assertTrue(window.mini)  # the way it was watched before
        self.assertNear(self.place(window), mini)
        self.ctrl_h(window)  # and the window after it where it was
        self.assertNear(self.place(window), normal)

    def test_full_screen_from_the_window_goes_back_to_the_window(self) -> None:
        window = self.start()
        normal = self.place(window)
        window.press("f")
        window.press("Escape")
        self.root.update()
        self.assertFalse(window.mini)
        self.assertNear(self.place(window), normal)

    def test_ctrl_h_in_full_screen_from_mini_stays_mini(self) -> None:
        window = self.start()
        self.ctrl_h(window)
        window.press("f")
        self.ctrl_h(window)
        self.assertFalse(window.full_screen)
        self.assertTrue(window.mini)

    def test_mini_place_is_remembered_apart(self) -> None:
        window = self.start()
        normal = self.place(window)
        self.ctrl_h(window)
        scale = self.scale(window)
        width, height = round(600 / scale), round(338 / scale)
        window.geometry(f"{width}x{height}+300+200")
        self.root.update()
        window.close()
        saved = json.loads(self.settings.read_text(encoding="utf-8"))
        self.assertEqual(saved["geometry"][:2], list(normal[:2]))
        self.assertEqual(saved["mini"], [300, 200, width, height])
        again = self.start()
        self.assertFalse(again.mini)
        self.assertEqual(self.place(again)[:2], normal[:2])
        self.ctrl_h(again)
        self.assertEqual(self.place(again)[:2], (300, 200))

    def test_mini_place_off_screen_starts_in_the_corner(self) -> None:
        self.settings.write_text(json.dumps({"mini": [-5000, -5000, 480, 270]}), encoding="utf-8")
        window = self.start(on_screen=lambda rect: rect[0] >= 0)
        self.ctrl_h(window)
        self.assertNear(self.place(window), first_mini(WORK, self.scale(window)))

    def mapped(self, *widgets: Any) -> list[bool]:
        self.root.update()
        return [bool(widget.winfo_ismapped()) for widget in widgets]

    def test_mini_shows_its_own_controls(self) -> None:
        window = self.start()
        self.engine.duration = 3_600_000
        self.playing(window, at=1_000)
        mini = (window.mini_play_button, window.mini_window_button, window.mini_close_button,
                window.mini_strip)
        bands = (window.top_band, window.bottom_band)
        self.ctrl_h(window)
        window.refresh_controls()
        self.assertEqual(self.mapped(*mini, *bands), [True] * 4 + [False] * 2)
        self.clock.now += 3.1  # idle while playing: they fade
        window.refresh_controls()
        self.assertEqual(self.mapped(*mini), [False] * 4)
        window.activity()
        self.ctrl_h(window)  # back to the window: its bands
        window.refresh_controls()
        self.assertEqual(self.mapped(*mini, *bands), [False] * 4 + [True] * 2)

    def test_pointer_on_the_mini_controls_keeps_them(self) -> None:
        window = self.start()
        self.engine.duration = 3_600_000
        self.playing(window, at=1_000)
        self.ctrl_h(window)
        self.root.update()
        strip = window.mini_strip
        self.pointer = (
            strip.winfo_rootx() + strip.winfo_width() // 2,
            strip.winfo_rooty() + strip.winfo_height() // 2,
        )
        self.clock.now += 10
        window.refresh_controls()
        self.assertTrue(window.controls_visible)

    def test_mini_play_and_seek(self) -> None:
        window = self.start()
        self.engine.duration = 3_600_000
        self.playing(window, at=754_000)
        self.ctrl_h(window)
        self.assertEqual(window.mini_time_label.cget("text"), "12:34 / 1:00:00")
        window.mini_play_button.invoke()
        self.assertTrue(window.paused)
        self.root.update()
        bar = window.mini_seek_bar
        middle = bar.winfo_width() // 2
        bar.event_generate("<ButtonPress-1>", x=middle, y=4)
        bar.event_generate("<ButtonRelease-1>", x=middle, y=4)
        self.pump(
            lambda: any(
                call[0] == "seek" and abs(call[1] - 1_800_000) < 90_000
                for call in self.engine.calls
            ),
            "a seek to the middle",
        )

    def test_mini_window_and_close_buttons(self) -> None:
        window = self.start()
        self.engine.duration = 3_600_000
        self.playing(window, at=42_000)
        self.ctrl_h(window)
        window.mini_window_button.invoke()
        self.assertFalse(window.mini)
        self.ctrl_h(window)
        window.mini_close_button.invoke()
        self.root.update()
        self.assertFalse(window.winfo_exists())
        self.assertEqual(self.sent()[-1], Stopped(ms=42_000, duration_ms=3_600_000))

    def test_next_video_stays_mini(self) -> None:
        window = self.start()
        self.engine.duration = 3_600_000
        self.playing(window, at=1_000)
        self.ctrl_h(window)
        second = play(file="C:\\Videos\\Lantern Hill\\Lantern.Hill.S01E04.mkv", title="Next")
        self.stdin.feed(second)
        self.pump(self.called("load", second.file), "the second video")
        window.activity()
        self.assertTrue(window.mini)
        self.assertEqual(self.mapped(window.mini_strip, window.top_band), [True, False])

    def test_skip_intro_shows_in_mini(self) -> None:
        window = self.start()
        self.engine.duration = 3_600_000
        self.playing(window, play(intro=(0, 90_000)), at=10_000)
        self.ctrl_h(window)
        self.pump(lambda: window.skip_shown, "Skip intro")
        self.assertEqual(self.mapped(window.skip_button), [True])

    def test_tuck_into_the_corner(self) -> None:
        window = self.start()
        self.ctrl_h(window)
        self.root.update()
        gap = round(MINI_GAP * self.scale(window))
        height = window.video.winfo_height()
        window.geometry("+300+300")
        self.root.update()
        below = window.video.winfo_rooty() - 300  # the tests' window has Windows' title bar
        # Dropped just off the bottom-left corner (not the top: Windows keeps a title bar below
        # the screen's top; the real player has none).
        window.geometry(f"+{5 + gap}+{WORK[3] - height - 5 - gap - below}")
        self.root.update()
        window.tuck()
        self.root.update()
        self.assertEqual(
            (window.video.winfo_rootx(), window.video.winfo_rooty() + height), (0, WORK[3])
        )  # flush with both edges
        window.geometry("+600+400")  # in the middle: stays
        self.root.update()
        where = (window.video.winfo_rootx(), window.video.winfo_rooty())
        window.tuck()
        self.root.update()
        self.assertEqual((window.video.winfo_rootx(), window.video.winfo_rooty()), where)

    def resized(self, window: Any, width: int, height: int) -> None:
        scale = self.scale(window)
        window.geometry(f"{round(width / scale)}x{round(height / scale)}")
        self.root.update()

    def test_shape_back_to_16_9(self) -> None:
        window = self.start(button_down=lambda: False)
        self.ctrl_h(window)
        # The width changed most (the mini player began 720 wide): 16:9 from it. Within MINI_LEAST and
        # MINI_MOST at 100 % and 150 % (800 x 450).
        self.resized(window, 800, 400)
        window.reshape()
        self.root.update()
        self.assertNear((window.winfo_width(), window.winfo_height()), (800, 450))

    def test_shape_follows_the_side_that_changed(self) -> None:
        window = self.start(button_down=lambda: False)
        self.ctrl_h(window)
        scale = self.scale(window)
        self.assertEqual(window._mini_size, (round(480 * scale), round(270 * scale)))  # known at once
        tall = round(300 * scale)
        self.resized(window, round(480 * scale), tall)  # only the height changed, at any scale
        window.reshape()
        self.root.update()
        self.assertNear((window.winfo_width(), window.winfo_height()), (round(tall * 16 / 9), tall))

    def test_shape_waits_for_the_button(self) -> None:
        down = [True]
        window = self.start(button_down=lambda: down[0])
        self.ctrl_h(window)
        self.resized(window, 800, 400)
        window.reshape()
        self.root.update()
        self.assertNear((window.winfo_width(), window.winfo_height()), (800, 400))
        self.assertIn("shape", window._jobs)  # it looks again
        down[0] = False
        window.reshape()  # what that timer does, without waiting for the clock
        self.root.update()
        self.assertNear((window.winfo_width(), window.winfo_height()), (800, 450))

    def test_mini_never_larger_than_its_most(self) -> None:
        window = self.start(button_down=lambda: False)
        self.ctrl_h(window)
        most = mini_most(WORK, self.scale(window))
        limit = window.wm_maxsize()
        self.assertLessEqual(abs(limit[0] - most[0]), 1)  # Windows' own resize stops there
        window._mini_size = (most[0] - 100, round((most[0] - 100) * 9 / 16))
        from app.media_player_window import NO_MOST

        window.maxsize(*NO_MOST)  # as if Windows had let it grow
        self.resized(window, most[0] + 300, most[1] + 300)
        window.reshape()
        self.root.update()
        self.assertNear((window.winfo_width(), window.winfo_height()), most)
        self.ctrl_h(window)  # back to the window: no such limit
        self.assertGreater(window.wm_maxsize()[0], most[0] * 2)

    def test_saved_mini_larger_than_its_most_comes_back_at_most(self) -> None:
        window = self.start()
        window._mini_place = [100, 100, 3000, 1688]
        self.ctrl_h(window)
        most = mini_most(WORK, self.scale(window))
        self.assertNear((window.winfo_width(), window.winfo_height()), most)

    def video_size(self, window: Any, width: int, height: int) -> None:
        """libVLC tells the picture's size (the engine thread's poll, here by hand)."""
        window.handle(VideoSize(window._generation, width, height))
        self.root.update()

    def test_the_mini_player_takes_the_videos_shape(self) -> None:
        window = self.start(button_down=lambda: False)
        self.playing(window, at=1_000)
        self.ctrl_h(window)
        scale = self.scale(window)
        _x, _y, width, height = self.place(window)
        self.assertNear((width, height), (round(480 * scale), round(270 * scale)))  # 16:9 until it is known
        self.video_size(window, 1920, 804)  # a 2.39:1 film
        least, most = mini_limits(1920 / 804, WORK, scale)
        self.assertNear((window.winfo_width(), window.winfo_height()), (width, round(width / (1920 / 804))))
        video = window.video  # its corner stays: the bottom right one, flush with the work area as it was dropped
        self.assertNear(
            (video.winfo_rootx() + video.winfo_width(), video.winfo_rooty() + video.winfo_height()),
            (WORK[2], WORK[3]),
        )
        self.assertNear(window.wm_minsize(), least)  # not squeezed to 400 x 225 (at this scale)
        self.assertLess(least[1], round(225 * scale))
        self.assertNear(window.wm_maxsize(), most)
        self.video_size(window, 1920, 804)  # the same news again: nothing moves
        self.assertNear((window.winfo_width(), window.winfo_height()), (width, round(width / (1920 / 804))))

    def test_another_video_another_shape_once(self) -> None:
        window = self.start(button_down=lambda: False)
        self.playing(window, at=1_000)
        self.ctrl_h(window)
        self.video_size(window, 1920, 804)
        self.video_size(window, 640, 480)  # a 4:3 show
        self.assertNear(
            (window.winfo_width(), window.winfo_height()),
            (window.winfo_width(), round(window.winfo_width() * 3 / 4)),
        )
        self.video_size(window, 0, 0)  # sound alone: 16:9
        self.assertNear(
            (window.winfo_width(), window.winfo_height()),
            (window.winfo_width(), round(window.winfo_width() * 9 / 16)),
        )

    def test_the_shape_the_person_chose_counts(self) -> None:
        window = self.start(button_down=lambda: False)
        self.playing(window, at=1_000)
        self.ctrl_h(window)
        self.video_size(window, 1920, 1080)
        window.set_shape("4:3")
        self.root.update()
        self.assertNear(
            (window.winfo_width(), window.winfo_height()),
            (window.winfo_width(), round(window.winfo_width() * 3 / 4)),
        )
        window.set_shape("")  # the video's own again
        self.root.update()
        self.assertNear(
            (window.winfo_width(), window.winfo_height()),
            (window.winfo_width(), round(window.winfo_width() * 9 / 16)),
        )

    def test_news_from_an_old_video_is_ignored(self) -> None:
        window = self.start(button_down=lambda: False)
        self.playing(window, at=1_000)
        self.ctrl_h(window)
        before = (window.winfo_width(), window.winfo_height())
        window.handle(VideoSize(window._generation + 1, 1920, 804))
        self.root.update()
        self.assertEqual((window.winfo_width(), window.winfo_height()), before)

    def test_the_window_holds_the_mini_players_shape_while_an_edge_is_dragged(self) -> None:
        window = self.start(button_down=lambda: False)
        native = SimpleNamespace(shapes=[])
        native.hold_shape = lambda window_id, shape: native.shapes.append(shape)
        window._native = native
        self.playing(window, at=1_000)
        self.ctrl_h(window)
        self.video_size(window, 1920, 804)
        scale = self.scale(window)
        shape = native.shapes[-1]
        self.assertAlmostEqual(shape.ratio, 1920 / 804)
        self.assertEqual((shape.least, shape.most), mini_limits(1920 / 804, WORK, scale))
        self.ctrl_h(window)  # back to the window: any shape
        self.assertIsNone(native.shapes[-1])

    def test_a_remembered_mini_comes_back_in_the_videos_shape(self) -> None:
        window = self.start()
        self.playing(window, at=1_000)
        self.video_size(window, 1920, 804)
        window._mini_place = [100, 100, 600, 338]
        self.ctrl_h(window)
        self.assertNear(
            (window.winfo_width(), window.winfo_height()),
            (round(600 * self.scale(window)), round(600 * self.scale(window) / (1920 / 804))),
        )

    WINDOW_LABELS = [
        "Subtitles ▸",
        "Speed 1× ▸",
        "Picture: Normal (L)",
        "Fill the window (A)",
        "Picture shape: The video's own",
        "Repeat this video (R)",
        "Sound output…",
        "Stay on top",
        "Sleep timer: Off (T)",
        "Screenshot (S)",
        "Mini player (Ctrl+H)",
        "Full screen (F)",
        "Close (Ctrl+W)",
    ]

    def test_the_right_click_menu_per_mode(self) -> None:
        window = self.start()
        self.playing(window, at=1_000)
        self.assertEqual(window.context_menu_labels(), self.WINDOW_LABELS)
        self.ctrl_h(window)  # the mini player: always on top, a way back
        mini = [label for label in self.WINDOW_LABELS if label not in ("Stay on top", "Mini player (Ctrl+H)")]
        mini.insert(mini.index("Full screen (F)"), "Back to the window (Ctrl+H)")
        self.assertEqual(window.context_menu_labels(), mini)
        self.ctrl_h(window)
        window.toggle_full_screen()  # full screen: no Stay on top, a way out
        full = [label for label in self.WINDOW_LABELS if label != "Stay on top"]
        full[full.index("Full screen (F)")] = "Leave full screen (Esc)"
        self.assertEqual(window.context_menu_labels(), full)

    def test_the_right_click_menu_has_the_sound_track_only_with_more_than_one(self) -> None:
        window = self.start()
        self.engine.audio = [Track(1, "eng", "English")]
        self.playing(window, at=1_000)
        self.pump(lambda: window._audio != (), "the tracks")
        self.assertNotIn("Audio ▸", window.context_menu_labels())
        self.engine.audio = [Track(1, "eng", "English"), Track(2, "dut", "Dutch")]
        self.pump(lambda: len(window._audio) == 2, "two tracks")
        labels = window.context_menu_labels()
        self.assertEqual(labels[:3], ["Subtitles ▸", "Audio ▸", "Speed 1× ▸"])

    def test_a_right_click_on_the_picture_opens_it_without_a_drag_or_a_pause(self) -> None:
        window = self.start(button_down=lambda: False)
        self.playing(window, at=1_000)
        self.ctrl_h(window)
        self.engine.calls.clear()
        window.video.event_generate("<ButtonPress-3>", x=10, y=10)
        window.video.event_generate("<ButtonRelease-3>", x=10, y=10)
        self.root.update()
        self.assertTrue(window._menu_open())
        self.assertEqual(window._menu.labels, tuple(window.context_menu_labels()))
        self.assertIsNone(window._press)  # no drag to come
        self.assertIsNone(window._click_from)
        self.root.update()
        time.sleep(0.4)  # past CLICK_WAIT_MS
        self.root.update()
        self.assertNotIn(("pause",), self.engine.calls)
        window._close_menu()

    def test_the_sub_menus_open_where_the_right_click_was(self) -> None:
        window = self.start()
        self.engine.subtitles = [Track(3, "eng", "English")]
        self.playing(window, at=1_000)
        self.pump(lambda: bool(window._subtitles), "the subtitle track")
        window.open_context_menu((300, 300))
        self.assertEqual(window._menu_point, (300, 300))
        subtitles = window._menu.buttons[0]
        subtitles.invoke()
        self.root.update()
        self.assertTrue(window._menu_open())
        self.assertIn("English", window._menu.labels)
        self.assertIn("Off", window._menu.labels)
        self.assertEqual(window._menu_point, (300, 300))
        window._close_menu()
        window.open_subtitle_menu()  # from its button: under it again
        self.assertIsNone(window._menu_point)
        window._close_menu()

    def test_the_speed_menu_sets_the_speed(self) -> None:
        window = self.start()
        self.playing(window, at=1_000)
        self.assertEqual(
            [entry.label for entry in window.speed_menu_entries()], ["0.5×", "0.75×", "1×", "1.25×", "1.5×", "2×"]
        )
        self.assertEqual([entry.checked for entry in window.speed_menu_entries()][2], True)
        window.speed_menu_entries()[4].action()
        self.pump(self.called("set_rate", 1.5), "the speed")
        self.assertEqual(window.context_menu_labels()[1], "Speed 1.5× ▸")

    def test_a_menu_in_full_screen_keeps_the_controls(self) -> None:
        window = self.start()
        self.playing(window, at=1_000)
        window.toggle_full_screen()
        window.open_context_menu((300, 300))
        self.clock.now += 60  # long past the controls' idle time
        window.refresh_controls()
        self.assertTrue(window.controls_visible)
        window._close_menu()

    def test_wheel_turns_the_volume(self) -> None:
        window = self.start()
        self.assertTrue(window.bind("<MouseWheel>"))
        self.assertTrue(window.overlay.bind("<MouseWheel>"))
        window.set_volume(50)
        window._on_wheel(SimpleNamespace(delta=120))
        self.assertEqual(window.volume, 55)
        window._on_wheel(SimpleNamespace(delta=-240))
        self.assertEqual(window.volume, 50)

    def test_double_click_in_mini_goes_full_screen_and_back(self) -> None:
        window = self.start()
        self.ctrl_h(window)
        window._on_double(None)
        self.assertTrue(window.full_screen)
        self.assertFalse(window.mini)
        window._on_double(None)
        self.root.update()
        self.assertFalse(window.full_screen)
        self.assertTrue(window.mini)


@unittest.skipUnless(sys.platform == "win32", "Windows' owned windows")
class OverlayAboveTests(unittest.TestCase):
    """Tk gives the player a new wrapper when full screen switches, drawn on top; the overlay
    owned again by it (`_own`) must be put back above it, or the controls hide behind."""

    def test_owned_again_the_overlay_is_above_its_owner(self) -> None:
        from app.media_player_window import _own, _wrapper

        try:
            root = tk.Tk()
        except tk.TclError as exc:
            self.skipTest(f"no display: {exc}")
        self.addCleanup(root.destroy)
        root.withdraw()
        owner = tk.Toplevel(root)
        owner.geometry("300x200+50+50")
        overlay = tk.Toplevel(root)
        overlay.overrideredirect(True)
        overlay.geometry("300x200+50+50")
        root.update()
        owner.lift()
        root.update()
        user32 = ctypes.WinDLL("user32")
        user32.GetWindow.restype = ctypes.c_void_p
        user32.GetWindow.argtypes = (ctypes.c_void_p, ctypes.c_uint)

        def above(upper: int, lower: int) -> bool:
            hwnd = user32.GetWindow(lower, 3)  # GW_HWNDPREV
            while hwnd:
                if hwnd == upper:
                    return True
                hwnd = user32.GetWindow(hwnd, 3)
            return False

        self.assertFalse(above(_wrapper(overlay), _wrapper(owner)))
        _own(overlay, owner)
        self.assertTrue(above(_wrapper(overlay), _wrapper(owner)))


@unittest.skipUnless(sys.platform == "win32", "Windows' owned windows")
class OverlayFollowsTests(PlayerTestCase):
    """The overlay owned again (`_own`) and moved in one `_follow`: putting it above its owner
    must not undo the move Tk still has to make (the controls stayed where full screen had
    put them after the mini player, full screen and back)."""

    def test_the_video_fills_the_window_and_the_bar_floats_over_it(self) -> None:
        from app.media_player_window import BAR_INSET, OVERLAY_ALPHA

        window = self.start()
        window._win32 = True
        self.wait(0.3)
        video, overlay = window.video, window.overlay
        # No frame around the video.
        self.assertEqual(
            (video.winfo_rootx(), video.winfo_rooty(), video.winfo_width(), video.winfo_height()),
            (window.winfo_rootx(), window.winfo_rooty(), window.winfo_width(), window.winfo_height()),
        )
        # The panels on the glass at the solid look's alpha, the words above them solid (Beam's depth, 2026-12-01).
        assert window.glass is not None
        self.assertAlmostEqual(float(tk.Toplevel.wm_attributes(window.glass, "-alpha")), OVERLAY_ALPHA, 2)
        self.assertAlmostEqual(float(tk.Toplevel.wm_attributes(overlay, "-alpha")), 1.0, 2)

        def bar_floats() -> None:
            self.root.update()
            bar, pill, close = window.bottom_band, window.top_band, window.close_button
            inset = round(BAR_INSET * ctk.ScalingTracker.get_widget_scaling(window))
            left = bar.winfo_rootx() - video.winfo_rootx()
            right = video.winfo_width() - left - bar.winfo_width()
            self.assertLessEqual(abs(left - right), 2)  # centred
            self.assertGreater(left, 0)  # the picture beside it
            bottom = video.winfo_rooty() + video.winfo_height() - bar.winfo_rooty() - bar.winfo_height()
            self.assertLessEqual(abs(bottom - inset), 2)
            self.assertLessEqual(abs(pill.winfo_rootx() - video.winfo_rootx() - inset), 2)
            self.assertLessEqual(abs(pill.winfo_rooty() - video.winfo_rooty() - inset), 2)
            close_right = video.winfo_rootx() + video.winfo_width() - close.winfo_rootx()
            self.assertLessEqual(abs(close_right - close.winfo_width() - inset), 2)

        bar_floats()
        # They go with the controls, and stay away in the mini player.
        self.engine.duration = 3_600_000
        self.playing(window, at=1_000)
        self.clock.now += 3.1
        window.refresh_controls()
        self.wait(0.1)
        self.assertFalse(window.top_band.winfo_ismapped())
        window.activity()
        self.wait(0.1)
        self.assertTrue(window.top_band.winfo_ismapped())
        window.toggle_mini()
        self.wait(0.3)
        self.assertFalse(window.top_band.winfo_ismapped())
        self.assertFalse(window.bottom_band.winfo_ismapped())
        # Full screen: the same bar, wider.
        window.toggle_full_screen()
        self.wait(0.3)
        window.activity()
        bar_floats()

    def test_after_mini_full_screen_and_back_the_overlay_is_on_the_video(self) -> None:
        window = self.start()
        window._win32 = True  # the real owning, on InertNative's window
        self.wait(0.3)
        for _ in range(6):
            window.toggle_mini()
            self.wait(0.3)
            window.toggle_full_screen()
            self.wait(0.3)
            window.toggle_full_screen()
            self.wait(0.3)
            video = window.video
            self.assertEqual(
                (window.overlay.winfo_rootx(), window.overlay.winfo_rooty()),
                (video.winfo_rootx(), video.winfo_rooty()),
            )


class AccentTests(unittest.TestCase):
    """Beam wearing AirGrabber's accent colour in the desktop app (the standalone host passes its name)."""

    def test_the_accent_name_is_read_and_is_not_the_accent_colour_option(self) -> None:
        options = parse_options(["--accent", "#123456", "--accent-name", "ocean", "--accent-hover", "#654321"])
        assert options is not None
        self.assertEqual((options.look.accent, options.look.accent_hover, options.accent), ("#123456", "#654321", "ocean"))
        plain = parse_options(["--title", "Beam"])
        assert plain is not None
        self.assertEqual(plain.accent, "")

    def test_a_known_accent_changes_the_colours_and_nothing_else(self) -> None:
        from app.models import Accent
        from app.ui import palettes

        look = Look(title="Beam")
        worn = media_player.look_for_accent(look, "ocean")
        self.assertEqual(worn.accent, palettes.PALETTES[Accent.OCEAN].accent)
        self.assertNotEqual(worn.accent, look.accent)
        self.assertEqual((worn.title, worn.texts, worn.decimal_mark), (look.title, look.texts, look.decimal_mark))
        for colour in (worn.background, worn.surface, worn.accent, worn.accent_hover, worn.foreground, worn.muted):
            self.assertRegex(colour, r"^#[0-9A-Fa-f]{6}$")

    def test_slate_and_unknown_names_leave_beams_own_colours(self) -> None:
        look = Look()
        self.assertIs(media_player.look_for_accent(look, ""), look)
        self.assertIs(media_player.look_for_accent(look, "no-such-colour"), look)
        slate = media_player.look_for_accent(look, "slate")
        self.assertEqual((slate.background, slate.surface, slate.accent), (look.background, look.surface, look.accent))

    def test_every_accent_gives_usable_colours(self) -> None:
        from app.models import Accent

        for accent in Accent:
            with self.subTest(accent=accent):
                worn = media_player.look_for_accent(Look(), accent.value)
                self.assertRegex(worn.accent, r"^#[0-9A-Fa-f]{6}$")


class OptionTests(unittest.TestCase):
    def test_colours_checked_and_texts_passed(self) -> None:
        options = parse_options(
            ["--accent", "#123456", "--surface", "red", "--resume", "Hervatten vanaf {time}"]
        )
        assert options is not None
        self.assertEqual(options.look.accent, "#123456")
        self.assertEqual(options.look.surface, Look().surface)  # not #rrggbb: the default
        self.assertEqual(options.look.text("resume", time="1:00"), "Hervatten vanaf 1:00")
        self.assertEqual(options.look.text("start_over"), "Start over")
        self.assertIsNone(options.engine_folder)
        engine = parse_options(["--engine", "C:\\Program Files\\VideoLAN\\VLC"])
        assert engine is not None
        self.assertEqual(engine.engine_folder, "C:\\Program Files\\VideoLAN\\VLC")

    def test_text_arguments_round_trip(self) -> None:
        arguments = text_arguments(str.upper)
        options = parse_options(arguments)
        assert options is not None
        for name, english in TEXTS.items():
            self.assertEqual(options.look.text(name), english.upper())

    def test_the_decimal_mark_follows_the_apps_language(self) -> None:
        from app import i18n

        self.assertNotIn(".", TEXTS.values())  # not a text: app.i18n.number's rule
        self.addCleanup(i18n.set_language, i18n.current_language())
        for language, mark in ((i18n.Language.EN, "."), (i18n.Language.NL, ",")):
            with self.subTest(language=language):
                i18n.set_language(language)
                options = parse_options(text_arguments(i18n.t))
                assert options is not None
                self.assertEqual(options.look.decimal_mark, mark)
        for odd in ("", "12", "x"):
            options = parse_options(["--decimal-mark", odd])
            assert options is not None
            self.assertEqual(options.look.decimal_mark, ".")

    def test_braces_in_a_text_never_break_it(self) -> None:
        options = parse_options(["--next-episode", "{oops} {label} {n}"])
        assert options is not None
        self.assertEqual(options.look.text("next_episode", label="S01E04", n=3), "{oops} S01E04 3")

    def test_default_colours_are_the_themes_dark_halves(self) -> None:
        look = Look()
        for name, token in (
            ("background", theme.BG),
            ("surface", theme.SURFACE),
            ("accent", theme.ACCENT),
            ("accent_hover", theme.ACCENT_HOVER),
            ("foreground", theme.TEXT),
            ("muted", theme.TEXT_MUTED),
        ):
            self.assertEqual(getattr(look, name).lower(), theme.pick(token, dark=True).lower())

    def test_exit_codes(self) -> None:
        self.assertEqual(EXIT_CLOSED, 0)
        self.assertEqual(EXIT_NO_ENGINE, 2)
        self.assertIn(EXIT_NO_ENGINE, EXIT_CODES)

    def test_a_binding_that_exits_means_no_engine(self) -> None:
        import builtins
        from unittest import mock

        real_import = builtins.__import__

        def exiting_import(name: str, *args: Any, **kwargs: Any) -> Any:
            if name == "vlc":
                raise SystemExit(1)  # python-vlc's find_lib without a libvlc
            return real_import(name, *args, **kwargs)

        with mock.patch("builtins.__import__", exiting_import):
            with self.assertRaises(OSError):
                media_player.VlcEngine.start(None)
            with mock.patch.object(media_player, "_quiet_output", lambda: lambda _line: None):
                self.assertEqual(media_player.main([]), EXIT_NO_ENGINE)

    def test_main_keeps_the_cycle_collector_on_tks_thread(self) -> None:
        # D6: the stdin reader and the engine's thread must never collect a Tk object.
        from unittest import mock

        root = mock.Mock(name="root")
        order: list[str] = []

        def run_player(master: Any, *_args: Any, **_kwargs: Any) -> int:
            self.assertIs(master, root)
            order.append("run")
            return EXIT_CLOSED

        def guard(master: Any) -> None:
            self.assertIs(master, root)
            order.append("guard")

        with (
            mock.patch.object(media_player, "_quiet_output", lambda: lambda _line: None),
            mock.patch.object(media_player.VlcEngine, "start", return_value=FakeEngine()),
            mock.patch.object(media_player, "settings_path", return_value=Path("unused.json")),
            mock.patch("app.identity.set_process_app_id"),
            mock.patch("app.ui.theme.apply_appearance"),
            mock.patch("app.ui.branding.set_window_icon"),
            mock.patch("customtkinter.CTk", return_value=root),
            mock.patch("app.ui.gc_guard.start", side_effect=guard),
            mock.patch("app.media_player_window.run_player", side_effect=run_player),
        ):
            self.assertEqual(media_player.main(["--engine", "C:\\VLC"]), EXIT_CLOSED)
        self.assertEqual(order, ["guard", "run"])

    def test_main_is_dpi_aware_before_tk_measures_the_screen(self) -> None:
        # Tk keeps the screen's size from its start: before Windows' scaling is known it is the
        # scaled-down size (1707×1067 for 2560×1600 at 150 %), and full screen covered only that.
        from unittest import mock

        order: list[str] = []

        def make_root() -> Any:
            order.append("tk")
            return mock.Mock(name="root")

        with (
            mock.patch.object(media_player, "_quiet_output", lambda: lambda _line: None),
            mock.patch.object(media_player.VlcEngine, "start", return_value=FakeEngine()),
            mock.patch.object(media_player, "settings_path", return_value=Path("unused.json")),
            mock.patch.object(media_player, "dpi_aware", lambda: order.append("dpi")),
            mock.patch("app.identity.set_process_app_id"),
            mock.patch("app.ui.theme.apply_appearance"),
            mock.patch("app.ui.branding.set_window_icon"),
            mock.patch("customtkinter.CTk", side_effect=make_root),
            mock.patch("app.ui.gc_guard.start"),
            mock.patch("app.media_player_window.run_player", return_value=EXIT_CLOSED),
        ):
            self.assertEqual(media_player.main(["--engine", "C:\\VLC"]), EXIT_CLOSED)
        self.assertEqual(order, ["dpi", "tk"])

    def test_entry_module_is_stdlib_only_at_import(self) -> None:
        import ast
        import sys

        from app import media_preview

        for module in (media_player, media_preview):  # the preview's imports Pillow inside
            tree = ast.parse(Path(module.__file__ or "").read_text(encoding="utf-8"))
            names: set[str] = set()
            for node in tree.body:
                if isinstance(node, ast.Import):
                    names.update(alias.name.split(".")[0] for alias in node.names)
                elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
                    names.add(node.module.split(".")[0])
            names -= {"app", "__future__"}
            self.assertEqual(names - set(sys.stdlib_module_names), set(), module.__name__)
        tree = ast.parse(Path(media_player.__file__).read_text(encoding="utf-8"))
        app_modules = {
            node.module
            for node in tree.body
            if isinstance(node, ast.ImportFrom) and node.module and node.module.startswith("app")
        }
        self.assertLessEqual(
            app_modules,
            {"app.i18n", "app.identity", "app.media_protocol", "app.media_player_logic", "app.media_preview"},
        )


class RoundFiveTests(PlayerTestCase):
    """The sound output, the picture's shape, repeat and screenshots (owner, 2026-12-22)."""

    SPEAKERS, HEADPHONES = ("{0.1}", "Speakers"), ("{0.2}", "Headphones")

    def test_the_sound_menu_has_windows_choice_then_the_outputs(self) -> None:
        window = self.start()
        self.playing(window, at=1_000)
        window.open_sound_menu()
        self.pump(self.called("sound_outputs"), "the outputs asked for")
        entries = window.sound_menu_entries((self.SPEAKERS, self.HEADPHONES))
        self.assertEqual([e.label for e in entries], ["Windows' choice", "Speakers", "Headphones"])
        self.assertEqual([e.checked for e in entries], [True, False, False])

    def test_an_output_picked_is_sent_kept_and_written_down(self) -> None:
        window = self.start()
        self.playing(window, at=1_000)
        entries = window.sound_menu_entries((self.SPEAKERS, self.HEADPHONES))
        action = entries[2].action
        assert action is not None
        action()
        self.pump(self.called("set_sound_output", "{0.2}"), "the output set")
        self.assertEqual(window.notice_text, "Sound: Headphones")
        self.assertIn(Happened(kind="sound_output_changed"), self.sent())
        self.assertTrue(window.sound_menu_entries((self.SPEAKERS, self.HEADPHONES))[2].checked)
        window.close()
        saved = json.loads(self.settings.read_text(encoding="utf-8"))
        self.assertEqual(saved["sound_output"], "{0.2}")
        self.engine.calls.clear()
        self.start()  # the next run starts on it again
        self.pump(self.called("set_sound_output", "{0.2}"), "the output set again")

    def test_an_output_that_went_away_is_windows_choice_again_with_a_notice(self) -> None:
        window = self.start()
        self.playing(window, at=1_000)
        window.set_sound_output("{0.2}", "Headphones")
        window.handle(OutputLost())
        self.assertEqual(window.notice_text, "That sound output went away: back to Windows' choice")
        self.assertIn(Happened(kind="sound_output_lost"), self.sent())
        self.assertTrue(window.sound_menu_entries((self.SPEAKERS,))[0].checked)
        window.close()
        saved = json.loads(self.settings.read_text(encoding="utf-8"))
        self.assertEqual(saved["sound_output"], "")

    def test_the_worker_says_when_the_chosen_output_is_gone(self) -> None:
        engine = FakeEngine()
        engine.output_lost = lambda: True  # type: ignore[method-assign]
        events: queue.Queue[Event] = queue.Queue()
        worker = EngineWorker(engine, events, poll_s=0.01)
        worker.start()
        self.addCleanup(worker.stop)
        with mock.patch.object(media_player, "OUTPUT_CHECK_POLLS", 2):
            worker.watch(1)
            deadline = time.monotonic() + 3
            seen: list[Event] = []
            while time.monotonic() < deadline and not any(isinstance(e, OutputLost) for e in seen):
                try:
                    seen.append(events.get(timeout=0.1))
                except queue.Empty:
                    pass
        self.assertTrue(any(isinstance(e, OutputLost) for e in seen))

    def worker_sees(self, engine: FakeEngine, kind: type, *, polls: int = 0, wait: float = 3.0) -> list[Any]:
        events: queue.Queue[Event] = queue.Queue()
        worker = EngineWorker(engine, events, poll_s=0.01)
        worker.start()
        self.addCleanup(worker.stop)
        with mock.patch.object(media_player, "SIZE_WAIT_POLLS", polls or media_player.SIZE_WAIT_POLLS):
            worker.watch(1)
            deadline = time.monotonic() + wait
            seen: list[Any] = []
            while time.monotonic() < deadline and not any(isinstance(e, kind) for e in seen):
                try:
                    seen.append(events.get(timeout=0.05))
                except queue.Empty:
                    pass
            time.sleep(0.1)  # a second one would show
            while True:
                try:
                    seen.append(events.get_nowait())
                except queue.Empty:
                    break
        return [e for e in seen if isinstance(e, kind)]

    def test_the_worker_tells_the_pictures_size_once(self) -> None:
        engine = FakeEngine()
        engine.size = (1920, 804)
        sizes = self.worker_sees(engine, VideoSize)
        self.assertEqual([(e.generation, e.width, e.height) for e in sizes], [(1, 1920, 804)])

    def test_the_worker_calls_a_video_with_no_picture_sound_alone(self) -> None:
        engine = FakeEngine()  # no size ever
        sizes = self.worker_sees(engine, VideoSize, polls=3)
        self.assertEqual([(e.width, e.height) for e in sizes], [(0, 0)])

    def test_the_worker_says_the_size_again_when_it_changes(self) -> None:
        engine = FakeEngine()
        engine.size = (1920, 1080)
        events: queue.Queue[Event] = queue.Queue()
        worker = EngineWorker(engine, events, poll_s=0.01)
        worker.start()
        self.addCleanup(worker.stop)
        worker.watch(1)
        time.sleep(0.2)
        engine.size = (640, 480)
        time.sleep(0.2)
        seen = []
        while not events.empty():
            event = events.get_nowait()
            if isinstance(event, VideoSize):
                seen.append((event.width, event.height))
        self.assertEqual(seen, [(1920, 1080), (640, 480)])

    def test_a_picture_shape_replaces_fill_and_fill_replaces_it(self) -> None:
        window = self.start()
        self.playing(window, at=1_000)
        window.toggle_fill()
        self.assertTrue(window.fill)
        window.set_shape("4:3")
        self.pump(self.called("set_aspect", "4:3"), "the shape set")
        self.assertFalse(window.fill)
        self.assertEqual(window.notice_text, "Picture shape: 4:3")
        self.assertIn("Picture shape: 4:3", window.more_menu_labels())
        window.toggle_fill()
        self.pump(self.called("set_aspect", ""), "the shape given back")
        self.assertIn("Picture shape: The video's own", window.more_menu_labels())

    def test_a_picture_shape_is_for_one_video(self) -> None:
        window = self.start()
        self.playing(window, at=1_000)
        window.set_shape("21:9")
        self.engine.calls.clear()
        self.playing(window, play(file="C:\\Videos\\Other.mkv"), at=0)
        self.assertIn(("set_aspect", ""), self.engine.calls)
        self.assertIn("Picture shape: The video's own", window.more_menu_labels())

    def test_repeat_plays_the_video_again_instead_of_ending_it(self) -> None:
        window = self.start()
        self.engine.duration = 1_800_000
        message = play(next_label="S01E04")
        self.playing(window, message, at=1_790_000)
        window.press("r")
        self.assertEqual(window.notice_text, "Repeating this video")
        self.engine.calls.clear()
        self.engine.position = 1_799_000
        self.engine.end()
        self.pump(self.called("play"), "played again")
        self.assertLess(self.engine.calls.index(("load", message.file)), self.engine.calls.index(("play",)))
        self.assertFalse(any(isinstance(m, (Ended, WantNext)) for m in self.sent()))
        self.assertFalse(window.paused)
        self.engine.position = 3_000
        self.pump(lambda: window.position_ms == 3_000, "back at the start")
        window.press("r")
        self.assertEqual(window.notice_text, "Not repeating")

    def test_repeat_gives_a_found_subtitle_back(self) -> None:
        window = self.start()
        self.engine.duration = 1_800_000
        self.playing(window, at=1_790_000)
        window.handle(Incoming(LoadSubtitle(path="C:\\Videos\\Lantern.nl.srt")))
        window.press("r")
        self.engine.calls.clear()
        self.engine.end()
        self.pump(self.called("add_subtitle", "C:\\Videos\\Lantern.nl.srt"), "the subtitle back on")

    def test_without_repeat_a_video_ends_as_before(self) -> None:
        window = self.start()
        self.engine.duration = 1_800_000
        self.playing(window, at=1_790_000)
        self.engine.end()
        self.pump(lambda: any(isinstance(m, Ended) for m in self.sent()), "Ended")

    def test_a_screenshot_goes_to_the_pictures_folder_with_a_plain_notice(self) -> None:
        window = self.start()
        self.playing(window, at=1_000)
        window.press("s")
        self.pump(lambda: any(call[0] == "snapshot" for call in self.engine.calls), "the snapshot")
        path = next(str(call[1]) for call in self.engine.calls if call[0] == "snapshot")
        self.assertRegex(path, r"Pictures[\\/]Beam[\\/]Beam \d{4}-\d\d-\d\d \d\d\.\d\d\.\d\d\.png$")
        self.pump(lambda: window.notice_text == "Screenshot saved in your Pictures folder", "the toast")
        self.assertIn(Happened(kind="screenshot_saved"), self.sent())
        self.assertNotIn("Lantern", path)  # the video's name is not in the file's

    def test_a_screenshot_libvlc_refused_says_so(self) -> None:
        window = self.start()
        self.playing(window, at=1_000)
        self.engine.snapshot_ok = False
        window.screenshot()
        self.pump(lambda: window.notice_text == "The screenshot couldn't be saved", "the notice")
        self.assertIn(Happened(kind="screenshot_failed"), self.sent())

    def test_no_screenshot_before_a_video_plays(self) -> None:
        window = self.start()
        window.screenshot()
        self.wait(0.3)
        self.assertFalse(any(call[0] == "snapshot" for call in self.engine.calls))

    def test_the_keys_list_has_the_new_keys(self) -> None:
        from app.media_player_window import _SHORTCUTS

        self.assertIn(("S", "key_screenshot"), _SHORTCUTS)
        self.assertIn(("R", "key_loop"), _SHORTCUTS)


if __name__ == "__main__":
    unittest.main()


class BeamTests(PlayerTestCase):
    """Beam's name and look (owner, 2026-12-01): the title, the orange seek bar with its knob's halo, the warm
    hover, the countdown's ring and the sign's warm edge."""

    def test_the_title_bar_says_beam_and_the_video(self) -> None:
        from app.media_player_window import window_title

        self.assertEqual(window_title("Beam", "The Bear", "S05E01 · Tomorrow"), "Beam — The Bear · S05E01 · Tomorrow")
        self.assertEqual(window_title("Beam", "Dune", ""), "Beam — Dune")
        self.assertEqual(window_title("Beam", "", ""), "Beam")
        window = self.start()
        self.playing(window, at=1_000)
        self.assertTrue(window.title().endswith(" — " + window.title_label.cget("text") + " · " + window.line_label.cget("text")))

    def test_the_orange_seek_bar_and_its_halo(self) -> None:
        from app.media_player_window import GLOW

        window = self.start()
        self.engine.duration = 1_800_000
        self.playing(window, at=900_000)
        window.update_idletasks()
        window._draw_seek()
        bar = window.seek_bar
        (knob,) = bar.find_withtag("knob")
        self.assertEqual(bar.itemcget(knob, "fill").lower(), GLOW)
        self.assertEqual(len(bar.find_withtag("halo")), 1)  # under the knob, in the window's bar
        self.assertEqual(window.mini_seek_bar.find_withtag("halo"), ())  # the mini player's: no room, none
        self.assertNotEqual(window._hover, window.look.surface)
        red, green, blue = (int(window._hover[i : i + 2], 16) for i in (1, 3, 5))
        self.assertGreater(red, blue)  # warm, not grey

    def test_the_countdown_is_words_only(self) -> None:
        """No ring (owner, 2026-12-01: "the countdown is enough"): the card holds its words and its two buttons."""
        window = self.start()
        self.engine.duration = 1_800_000
        self.playing(window, play(next_label="S01E04"), at=1_700_000)
        self.engine.position = 1_785_000
        self.pump(lambda: window.countdown_shown, "the countdown")
        self.assertFalse(hasattr(window, "countdown_ring"))
        canvases = [child for child in window.countdown_label.master.winfo_children() if child.winfo_class() == "Canvas"]
        self.assertEqual(canvases, [])
        self.engine.position = 1_790_000
        self.pump(lambda: window.countdown_text.endswith("in 5…"), "5 left")

    def test_a_halo_picture(self) -> None:
        from app.media_player_window import halo_image

        picture = halo_image(40, 10, 4, 0.4, "#ff8a00", "#202020")
        self.assertEqual(picture.size, (40, 40))
        self.assertEqual(picture.getpixel((0, 0)), (0x20, 0x20, 0x20))  # its corner: the background
        red, _green, blue = picture.convert("RGB").getpixel((20, 20))  # type: ignore[misc]  # its middle: warm
        self.assertGreater(red, 0x60)
        self.assertGreater(red, blue)


class BeamCardTests(PlayerTestCase):
    """Beam's cards as its control bar (owner, 2026-12-01): no AirGrabber blue; the primary orange-edged."""

    def test_no_blue_and_the_code_stands_out(self) -> None:
        from app.media_player_window import GLOW

        window = self.start()
        self.engine.duration = 1_800_000
        self.playing(window, play(next_label="S05E03"), at=1_780_000)
        self.pump(lambda: window.countdown_shown, "the countdown")
        self.assertEqual(window.countdown_code.cget("text"), "S05E03")
        self.assertEqual(window.countdown_text, "Next episode S05E03 in 10…")
        accent = window.look.accent.lower()
        for button in (window.play_now_button, window.resume_button, window.skip_button, window.credits_button):
            self.assertNotEqual(str(button.cget("fg_color")).lower(), accent)
            self.assertNotEqual(str(button.cget("hover_color")).lower(), accent)
            self.assertEqual(str(button.cget("border_color")).lower(), GLOW)
        for button in (window.cancel_button, window.start_over_button):
            self.assertEqual(button.cget("fg_color"), "transparent")
            self.assertEqual(button.cget("hover_color"), window._hover)

    def test_a_menu_in_beams_colours(self) -> None:
        from app.media_player_window import GLOW

        window = self.start()
        self.playing(window, at=1_000)
        window.open_subtitle_menu()
        self.pump(lambda: window._menu is not None and window._menu.is_open, "the menu")
        menu = window._menu
        self.assertTrue(all(button.cget("hover_color") == window._hover for button in menu.buttons))
        self.assertTrue(all(str(mark.cget("text_color")).lower() == GLOW for mark in menu.checks))
        menu.close()


class GlassTests(PlayerTestCase):
    """Beam's glass (owner, 2026-12-01): the panels on a see-through layer of their own, the words solid above."""

    def test_the_panels_are_drawn_on_the_glass(self) -> None:
        from app.media_player_window import KEY_COLOUR

        window = self.start(glass=True)
        self.playing(window, at=1_000)
        self.assertEqual(window._layers(), (window.glass, window.overlay))
        self.assertEqual(window.bottom_band.cget("fg_color"), KEY_COLOUR)  # a hole onto the glass
        self.assertEqual(window.top_band.cget("fg_color"), KEY_COLOUR)
        window._show_controls(True)
        self.pump(lambda: window.glass_shapes >= 3, "the bar, the title and the ✕ on the glass")
        shown = window.glass_shapes
        window.show_notice("A line")
        self.pump(lambda: window.glass_shapes == shown + 1, "the notice on the glass")

    def test_without_see_through_the_glass_is_as_solid_as_before(self) -> None:
        from app.media_player_window import OVERLAY_ALPHA

        window = self.start()  # Windows' Transparency effects off
        assert window.glass is not None  # the panels and their depth are still drawn on it
        self.assertAlmostEqual(float(window.glass.attributes("-alpha")), OVERLAY_ALPHA, places=2)
        self.assertAlmostEqual(float(window.overlay.attributes("-alpha")), 1.0, places=2)

    def test_windows_transparency_switch(self) -> None:
        import sys as system

        from app import media_player_window

        if system.platform != "win32":
            self.assertFalse(media_player_window.glass_wanted())
            return
        import winreg

        class Key:
            def __enter__(self) -> "Key":
                return self

            def __exit__(self, *_args: object) -> None:
                return None

        for value, wanted in ((1, True), (0, False)):
            with self.subTest(value), mock.patch.object(winreg, "OpenKey", return_value=Key()), mock.patch.object(
                winreg, "QueryValueEx", return_value=(value, winreg.REG_DWORD)
            ):
                self.assertEqual(media_player_window.glass_wanted(), wanted)
        with mock.patch.object(winreg, "OpenKey", side_effect=OSError):
            self.assertTrue(media_player_window.glass_wanted())  # Windows doesn't say: on

    def test_the_knobs_halo_has_holes_onto_the_glass(self) -> None:
        from app.media_player_window import KEY_COLOUR, halo_image

        picture = halo_image(40, 10, 4, 0.4, "#ff8a00", "#202020", hole=KEY_COLOUR)
        self.assertEqual(picture.getpixel((0, 0)), (1, 2, 3))
        self.assertNotEqual(picture.getpixel((20, 20)), (1, 2, 3))



class _Pixels:
    """An RGBA picture's pixels as tuples (Pillow's getpixel is typed loosely)."""

    def __init__(self, image: Any) -> None:
        self.image = image.convert("RGBA")
        self.size: tuple[int, int] = self.image.size

    def getpixel(self, at: tuple[int, int]) -> tuple[int, int, int, int]:
        red, green, blue, alpha = self.image.getpixel(at)
        return (int(red), int(green), int(blue), int(alpha))

    def getchannel(self, name: str) -> Any:
        return self.image.getchannel(name)


class BorderlessIslandsAndRoundCloseTests(PlayerTestCase):
    """Owner, 2026-12-06: no border on any island (the glass panels), and a ✕ whose hit area is exactly its circle."""

    def shown(self, **options: Any) -> Any:
        window = self.start(**options)
        self.engine.duration = 3_600_000
        self.playing(window, at=1_000)
        window.activity()
        self.wait(0.3)
        window.update()
        return window

    def test_the_glass_panels_have_no_edge(self) -> None:
        window = self.shown(glass=True)
        window._draw_glass()
        canvas = window._glass_canvas
        assert canvas is not None
        kinds = {canvas.type(item) for item in canvas.find_all()}
        self.assertTrue({"rectangle", "oval"} <= kinds)
        self.assertFalse(kinds & {"line", "arc"})  # no edge drawn round a panel
        for item in canvas.find_all():
            if canvas.type(item) in ("rectangle", "oval"):
                self.assertEqual(str(canvas.itemcget(item, "outline")), "")

    def test_a_press_in_the_circle_on_the_glass_closes_but_not_in_its_corner(self) -> None:
        window = self.shown(glass=True)
        button = window.close_button
        self.assertTrue(button.winfo_ismapped())
        left, top = button.winfo_rootx(), button.winfo_rooty()
        width, height = button.winfo_width(), button.winfo_height()
        self.assertEqual(width, height)  # a circle, not a pill
        corner = SimpleNamespace(x_root=left + 1, y_root=top + 1)
        window._on_glass_press(corner)  # the square's corner: outside the drawn circle
        self.assertFalse(window._closed)
        edge = SimpleNamespace(x_root=left + 3, y_root=top + height // 2)  # just inside the circle's left
        window._on_glass_press(edge)
        self.assertTrue(window._closed)

    def test_the_circle_lights_red_on_the_glass_under_the_pointer(self) -> None:
        from app.media_player_window import CLOSE_HOVER

        window = self.shown(glass=True)
        button = window.close_button
        centre = SimpleNamespace(
            x_root=button.winfo_rootx() + button.winfo_width() // 2,
            y_root=button.winfo_rooty() + button.winfo_height() // 2,
        )
        window._on_glass_motion(centre)
        self.assertIs(window._round_hot, button)
        window._draw_glass()
        fills = {str(window._glass_canvas.itemcget(item, "fill")) for item in window._glass_canvas.find_all()}
        self.assertIn(CLOSE_HOVER, fills)
        window._on_glass_motion(SimpleNamespace(x_root=button.winfo_rootx() - 50, y_root=button.winfo_rooty()))
        self.assertIsNone(window._round_hot)

    def test_the_button_itself_ignores_its_corners(self) -> None:
        window = self.shown()  # no glass: the button is the solid circle
        button = window.close_button
        left, top = button.winfo_rootx(), button.winfo_rooty()
        width, height = button.winfo_width(), button.winfo_height()
        self.assertEqual(width, height)
        self.assertTrue(button.hits(left + width // 2, top + height // 2))
        self.assertFalse(button.hits(left + 1, top + 1))
        self.assertFalse(button.hits(left + width - 1, top + height - 1))
        button._mouse_inside = True
        button._on_release(SimpleNamespace(x_root=left + 1, y_root=top + 1))
        self.assertFalse(window._closed)  # a release in the corner is not a click
        button._on_enter(SimpleNamespace(x_root=left + 1, y_root=top + 1))
        self.assertIsNone(window._round_hot)
        button._on_release(SimpleNamespace(x_root=left + width // 2, y_root=top + height // 2))
        self.assertTrue(window._closed)

    def test_the_mini_players_close_is_round_too(self) -> None:
        from app.media_player_window import _RoundButton

        window = self.start()
        self.assertIsInstance(window.mini_close_button, _RoundButton)
        self.assertEqual(
            int(window.mini_close_button.cget("corner_radius")) * 2, int(window.mini_close_button.cget("width"))
        )


class DepthTests(PlayerTestCase):
    """Beam's pop-ups with depth (owner, 2026-12-01): one rule (gradient, light top edge, soft shadow), primary pills
    top-lit with a soft orange glow, the Episodes list in a well."""

    def test_a_raised_picture(self) -> None:
        from app.media_player_window import depth_image

        image, pad = depth_image("raised", 200, 60, 16, 1.0, "#1d242b", "#ffffff")
        picture = _Pixels(image)
        self.assertEqual(pad, 8)
        self.assertEqual(picture.size, (216, 76))
        histogram = picture.getchannel("A").histogram()
        self.assertEqual(sum(histogram[1:255]), 0)  # solid or empty: no partial alpha
        top = picture.getpixel((108, pad + 6))[:3]
        bottom = picture.getpixel((108, pad + 54))[:3]
        self.assertGreater(sum(top), sum(bottom))  # lit from the top
        edge = picture.getpixel((108, pad))[:3]
        self.assertLess(sum(edge) - sum(top), 20)  # no light edge along the top (owner, 2026-12-06: no borders)
        side = picture.getpixel((pad, pad + 30))[:3]
        inside = picture.getpixel((pad + 6, pad + 30))[:3]
        self.assertEqual(side, inside)  # nor a line round the sides
        below = [picture.getpixel((x, y))[3] for x in range(20, 196) for y in range(pad + 60, 76)]
        self.assertTrue(0.1 * len(below) < below.count(255) < 0.9 * len(below))  # the shadow under it: dithered

    def test_a_primary_and_a_well(self) -> None:
        from app.media_player_window import GLOW, depth_image

        image, pad = depth_image("primary", 120, 40, 20, 1.0, "#1d242b", "#ffffff")
        picture = _Pixels(image)
        self.assertEqual(pad, 0)  # nothing round it
        red, green, blue, _alpha = picture.getpixel((60, 8))
        self.assertGreater(red, blue)  # orange-lit
        self.assertGreater(sum(picture.getpixel((60, 1))[:3]), sum(picture.getpixel((60, 8))[:3]))  # lit inside
        self.assertGreater(sum(picture.getpixel((60, 8))[:3]), sum(picture.getpixel((60, 34))[:3]))  # from the top
        self.assertTrue(GLOW)
        well_image, well_pad = depth_image("well", 100, 80, 10, 1.0, "#1d242b", "#ffffff")
        well = _Pixels(well_image)
        self.assertEqual(well_pad, 0)
        self.assertLess(sum(well.getpixel((50, 40))[:3]), sum((0x1D, 0x24, 0x2B)))  # darker: inset

    def test_the_pop_ups_are_raised_on_the_glass(self) -> None:
        from app.media_player_window import KEY_COLOUR

        window = self.start(glass=True)
        self.engine.duration = 1_800_000
        self.playing(window, play(next_label="S05E03"), at=1_780_000)
        self.pump(lambda: window.countdown_shown, "the countdown")
        window.update()
        window._draw_glass()
        self.assertEqual(window.play_now_button.cget("fg_color"), KEY_COLOUR)  # a hole onto its lit pill
        images = window._glass_canvas.find_withtag("part") + window._glass_canvas.find_withtag("panel")
        kinds = {key[0] for key in window._depths}
        self.assertEqual(kinds, {"raised", "primary"})
        self.assertTrue(images)
