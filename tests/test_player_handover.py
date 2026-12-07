"""Explorer's MediaForge menu → the desktop app (app/player_host/handover.py,
docs/player/2026-11-30-explorer-handover-contract.md): fakes for the pipe, the registry, the start and the clock;
no real pipe, desktop app or message box."""

from __future__ import annotations

import json
import logging
import os
from unittest import TestCase

from app.player_host import __main__ as entry
from app.player_host import handover
from app.player_host.handover import EXIT_HANDED, EXIT_NOT_HANDED, ForgeRequest, PipeAbsent
from tests.on_windows import WINDOWS_ONLY

FILE = r"C:\Downloads\Lantern.Hill.S01E01.mkv"
EXE = r"C:\Users\x\AppData\Local\Programs\AirGrabber\desktop\AirGrabber.exe"


class FakePipe:
    def __init__(self, answer: bytes = b'{"ok": true}\n') -> None:
        self.written = b""
        self.answer = answer
        self.closed = False

    def write(self, data: bytes) -> int:
        self.written += data
        return len(data)

    def readline(self) -> bytes:
        return self.answer

    def close(self) -> None:
        self.closed = True


class Desktop:
    """The pipe's side: absent until `opens_after` connects (the app starting), then FakePipe."""

    def __init__(self, *, running: bool = True, opens_after: int = 0, answer: bytes = b'{"ok": true}\n') -> None:
        self.running = running
        self.opens_after = opens_after
        self.tries = 0
        self.names: list[str] = []
        self.pipes: list[FakePipe] = []
        self.answer = answer

    def connect(self, name: str) -> FakePipe:
        self.names.append(name)
        self.tries += 1
        if not self.running and self.tries <= self.opens_after:
            raise PipeAbsent
        if not self.running and self.opens_after == 0:
            raise PipeAbsent
        pipe = FakePipe(self.answer)
        self.pipes.append(pipe)
        return pipe


class HandOverTests(TestCase):
    def setUp(self) -> None:
        self.told: list[str] = []
        self.started: list[str] = []
        self.now = 0.0
        self.logs = self.enterContext(self.assertLogs("app.player_host", logging.DEBUG))
        logging.getLogger("app.player_host").info("start")

    def tearDown(self) -> None:
        for line in self.logs.output:
            for private in ("Lantern", "Downloads", "Series", "AirGrabber.exe", "Programs"):
                self.assertNotIn(private, line)

    def sleep(self, seconds: float) -> None:
        self.now += seconds

    def hand(self, desktop: Desktop, request: ForgeRequest | None = None, *, exe: str | None = EXE) -> int:
        return handover.hand_over(
            request or ForgeRequest(paths=(FILE,), confirm=True, preset="Series (Folder)"),
            connect=desktop.connect,
            find_exe=lambda: exe,
            start=self.started.append,
            sleep=self.sleep,
            clock=lambda: self.now,
            tell=self.told.append,
            name="\\\\.\\pipe\\AirGrabber.Desktop.x",
        )

    def test_handed_to_the_running_app(self) -> None:
        desktop = Desktop()
        self.assertEqual(self.hand(desktop), EXIT_HANDED)
        line = desktop.pipes[0].written
        self.assertTrue(line.endswith(b"\n"))
        self.assertEqual(
            json.loads(line),
            {"v": 1, "type": "forge", "paths": [FILE], "confirm": True, "preset": "Series (Folder)"},
        )
        self.assertTrue(desktop.pipes[0].closed)
        self.assertEqual((self.started, self.told), ([], []))

    def test_the_app_is_started_and_waited_for(self) -> None:
        desktop = Desktop(running=False, opens_after=5)
        self.assertEqual(self.hand(desktop), EXIT_HANDED)
        self.assertEqual(self.started, [EXE])
        self.assertEqual(desktop.tries, 6)
        self.assertAlmostEqual(self.now, 5 * handover.RETRY_S)

    def test_no_desktop_app(self) -> None:
        self.assertEqual(self.hand(Desktop(running=False), exe=None), EXIT_NOT_HANDED)
        self.assertEqual(self.started, [])
        self.assertEqual(self.told, [handover.NO_DESKTOP_TEXT])

    def test_the_app_never_opens_its_pipe(self) -> None:
        self.assertEqual(self.hand(Desktop(running=False)), EXIT_NOT_HANDED)
        self.assertEqual(self.started, [EXE])
        self.assertGreaterEqual(self.now, handover.WAIT_S)
        self.assertEqual(self.told, [handover.NOT_OPENED_TEXT])

    def test_the_app_says_no(self) -> None:
        for answer in (b'{"ok": false}\n', b"", b"nonsense\n"):
            with self.subTest(answer):
                self.told.clear()
                self.assertEqual(self.hand(Desktop(answer=answer)), EXIT_NOT_HANDED)
                self.assertEqual(self.told, [handover.NOT_TAKEN_TEXT])

    def test_too_much_for_one_request(self) -> None:
        many = ForgeRequest(paths=tuple(f"C:\\x\\{n}.mkv" for n in range(handover.MAX_PATHS + 1)), confirm=False,
                            preset=None)
        desktop = Desktop()
        self.assertEqual(self.hand(desktop, many), EXIT_NOT_HANDED)
        self.assertEqual(desktop.tries, 0)


class PiecesTests(TestCase):
    def test_pipe_name_is_the_users_lower_cased(self) -> None:
        self.assertEqual(handover.pipe_name("Beau"), "\\\\.\\pipe\\AirGrabber.Desktop.beau")

    @WINDOWS_ONLY
    def test_desktop_exe_only_an_existing_full_exe_path(self) -> None:
        cases = {EXE: EXE, "1": None, "": None, "AirGrabber.exe": None, r"C:\x\AirGrabber.txt": None}
        for value, wanted in cases.items():
            with self.subTest(value):
                self.assertEqual(handover.desktop_exe(lambda _k, _n: value, lambda path: path == EXE), wanted)
        self.assertIsNone(handover.desktop_exe(lambda _k, _n: None, lambda _path: True))

    def test_the_request_from_explorer(self) -> None:
        request = handover.request_from([FILE, " "], confirm=False, preset="")
        self.assertEqual(request, ForgeRequest(paths=(os.path.abspath(FILE),), confirm=False, preset=None))

    def test_options(self) -> None:
        options = entry.parse(["--forge", "--confirm", "--preset", "Movie (Folder)", FILE])
        assert options is not None
        self.assertEqual((options.forge, options.confirm, options.preset, options.files),
                         (True, True, "Movie (Folder)", [FILE]))
        self.assertIsNone(entry.parse(["--forge"]))  # no file
        self.assertIsNone(entry.parse([FILE]))  # a file without --forge
        self.assertIsNone(entry.parse(["--forge", "--file", FILE, FILE]))


class RunForgeTests(TestCase):
    def test_main_py_entry(self) -> None:
        from unittest import mock

        with mock.patch.object(handover, "hand_over", return_value=EXIT_HANDED) as handed:
            code = handover.run_forge([FILE], confirm=True, preset="Series (Folder)")
        self.assertEqual(code, EXIT_HANDED)
        handed.assert_called_once_with(ForgeRequest(paths=(os.path.abspath(FILE),), confirm=True, preset="Series (Folder)"))
