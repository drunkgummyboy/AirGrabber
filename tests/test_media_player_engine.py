"""Beam's engine on a fake python-vlc (app/media_player.py's `VlcEngine`): the sound outputs, the picture's
shape and screenshots. Never libVLC itself."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from app.media_player import OUTPUT_TRIES, VlcEngine
from app.media_player_logic import Track


class _Node:
    """One entry of libVLC's linked list of outputs (ctypes' pointer: true while it points somewhere)."""

    def __init__(self, device: bytes | None, description: bytes | None, following: _Node | None) -> None:
        self.contents = SimpleNamespace(device=device, description=description, next=following)

    def __bool__(self) -> bool:
        return True


class _FakePlayer:
    def __init__(self, outputs: list[tuple[bytes | None, bytes | None]]) -> None:
        self.calls: list[tuple[Any, ...]] = []
        self.outputs = outputs
        self.state = "stopped"
        self.snapshot_result = 0

    def audio_output_device_enum(self) -> _Node | None:
        node: _Node | None = None
        for device, description in reversed(self.outputs):
            node = _Node(device, description, node)
        return node

    def audio_output_device_set(self, module: object, device: str) -> None:
        self.calls.append(("device_set", module, device))

    def get_state(self) -> str:
        return self.state

    def audio_get_track_description(self) -> list[tuple[int, bytes]]:
        return [(-1, b"Disable"), (1, b"Track 1 - [Italian]"), (2, b"Track 2 - [English]")]

    def audio_get_track(self) -> int:
        return 2

    def get_time(self) -> int:
        return 0

    def video_set_aspect_ratio(self, ratio: str | None) -> None:
        self.calls.append(("aspect", ratio))

    def video_set_crop_geometry(self, crop: str | None) -> None:
        self.calls.append(("crop", crop))

    def video_set_scale(self, scale: float) -> None:
        self.calls.append(("scale", scale))

    def video_take_snapshot(self, num: int, path: str, width: int, height: int) -> int:
        self.calls.append(("snapshot", num, path, width, height))
        return self.snapshot_result


class _FakeInstance:
    def __init__(self, player: _FakePlayer) -> None:
        self._player = player

    def media_player_new(self) -> _FakePlayer:
        return self._player


def _engine(outputs: list[tuple[bytes | None, bytes | None]]) -> tuple[VlcEngine, _FakePlayer, list[Any]]:
    released: list[Any] = []
    state = SimpleNamespace(Playing="playing", Paused="paused", Ended="ended")
    vlc = SimpleNamespace(State=state, libvlc_audio_output_device_list_release=released.append)
    player = _FakePlayer(outputs)
    return VlcEngine(vlc, _FakeInstance(player)), player, released


SPEAKERS = (b"{0.0.0.1}.{aaa}", b"Speakers (Realtek)")
HEADPHONES = (b"{0.0.0.1}.{bbb}", b"Headphones")


class SoundTrackTests(unittest.TestCase):
    def test_the_tracks_carry_their_language_and_libvlc_says_which_one_plays(self) -> None:
        engine, _player, _released = _engine([])
        self.assertEqual(
            engine.audio_tracks(),
            [Track(1, "Italian", "Track 1 - [Italian]"), Track(2, "English", "Track 2 - [English]")],
        )  # without "Disable"
        self.assertEqual(engine.audio_current(), 2)


class SoundOutputTests(unittest.TestCase):
    def test_the_list_is_read_whole_and_given_back(self) -> None:
        engine, _player, released = _engine([(b"", b"Default"), SPEAKERS, HEADPHONES])
        self.assertEqual(
            engine.sound_outputs(),
            [("{0.0.0.1}.{aaa}", "Speakers (Realtek)"), ("{0.0.0.1}.{bbb}", "Headphones")],  # without the id-less one
        )
        self.assertEqual(len(released), 1)

    def test_no_list_is_an_empty_one(self) -> None:
        engine, _player, released = _engine([])
        self.assertEqual(engine.sound_outputs(), [])
        self.assertEqual(released, [])

    def test_a_chosen_output_is_said_to_libvlc_and_again_once_a_video_plays(self) -> None:
        engine, player, _released = _engine([SPEAKERS, HEADPHONES])
        engine.set_sound_output("{0.0.0.1}.{bbb}")
        self.assertEqual(player.calls, [("device_set", None, "{0.0.0.1}.{bbb}")])
        player.calls.clear()
        engine.position_ms()  # nothing plays yet: libVLC has no sound output to tell
        self.assertEqual(player.calls, [])
        player.state = "playing"
        for _ in range(OUTPUT_TRIES + 3):
            engine.position_ms()
        self.assertEqual(player.calls, [("device_set", None, "{0.0.0.1}.{bbb}")] * OUTPUT_TRIES)

    def test_windows_choice_is_the_empty_id(self) -> None:
        engine, player, _released = _engine([SPEAKERS])
        engine.set_sound_output("{0.0.0.1}.{aaa}")
        engine.set_sound_output("")
        self.assertEqual(player.calls[-1], ("device_set", None, ""))
        player.state = "playing"
        player.calls.clear()
        engine.position_ms()
        self.assertEqual(player.calls, [])  # nothing to say again

    def test_an_output_that_is_gone_is_given_up_for_windows_choice(self) -> None:
        engine, player, _released = _engine([SPEAKERS, HEADPHONES])
        self.assertFalse(engine.output_lost())  # none chosen
        engine.set_sound_output("{0.0.0.1}.{bbb}")
        self.assertFalse(engine.output_lost())  # still listed
        player.outputs = [SPEAKERS]  # the headphones went away
        player.calls.clear()
        self.assertTrue(engine.output_lost())
        self.assertEqual(player.calls[-1], ("device_set", None, ""))
        self.assertFalse(engine.output_lost())  # back on Windows' choice: nothing more to lose

    def test_a_list_libvlc_cant_give_is_no_news(self) -> None:
        engine, player, _released = _engine([HEADPHONES])
        engine.set_sound_output("{0.0.0.1}.{bbb}")
        player.outputs = []
        self.assertFalse(engine.output_lost())


class PictureTests(unittest.TestCase):
    def test_a_shape_is_set_in_fit_and_left_alone_in_fill(self) -> None:
        engine, player, _released = _engine([])
        engine.set_aspect("4:3")
        self.assertEqual(player.calls[-1], ("aspect", "4:3"))
        engine.set_fill(True, 1920, 1080)  # Fill crops the video's own shape
        self.assertIn(("aspect", None), player.calls[-3:])
        player.calls.clear()
        engine.set_aspect("21:9")
        self.assertEqual(player.calls, [])
        engine.set_fill(False, 1920, 1080)  # Fit again: the shape chosen comes back
        self.assertIn(("aspect", "21:9"), player.calls)
        engine.set_aspect("")
        self.assertEqual(player.calls[-1], ("aspect", None))

    def test_a_screenshot_makes_its_folder_and_says_whether_libvlc_took_it(self) -> None:
        engine, player, _released = _engine([])
        with tempfile.TemporaryDirectory() as folder:
            target = Path(folder) / "Pictures" / "Beam" / "Beam 2026-12-22 21.00.00.png"
            self.assertTrue(engine.snapshot(str(target)))
            self.assertTrue(target.parent.is_dir())
            self.assertEqual(player.calls[-1], ("snapshot", 0, str(target), 0, 0))
            player.snapshot_result = -1
            self.assertFalse(engine.snapshot(str(target)))


if __name__ == "__main__":
    unittest.main()
