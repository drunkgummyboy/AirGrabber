"""What a problem report says about playing (app/services/play_facts.py, problem_report.gather_extras): the few words
and the player's and the desktop app's own logs that tell why ▶ Play opened nothing. Fakes for the registry, the
engine and the folders: nothing of this PC is read."""

from __future__ import annotations

import io
import tempfile
import zipfile
from datetime import datetime
from pathlib import Path
from unittest import TestCase

from app import identity
from app.services import desktop_app, play_facts, problem_report, report_drop

INSTALL = Path(r"C:\Users\Friend\AppData\Local\Programs\AirGrabber")
PYTHONW = r"C:\Python313\pythonw.exe"
MAIN = str(INSTALL / "main.py")
NOW = datetime(2026, 12, 22, 22, 36, 6)


def start_line(program: str = PYTHONW, script: str = MAIN, flag: str = "--server") -> str:
    return f'"{program}" "{script}" {flag}'


class StartKindTests(TestCase):
    def kind(self, line: str | None) -> str:
        return play_facts.start_kind(line, INSTALL)

    def test_this_installs_own_start(self) -> None:
        self.assertEqual(self.kind(start_line()), "ok")
        self.assertEqual(self.kind(start_line(r"C:\Python313\python.exe")), "ok")
        self.assertEqual(self.kind(start_line(script=MAIN.upper())), "ok")  # Windows doesn't mind the case

    def test_what_the_desktop_app_will_not_run(self) -> None:
        self.assertEqual(self.kind(None), "missing")
        self.assertEqual(self.kind(""), "unreadable")
        self.assertEqual(self.kind(start_line(r"C:\Tools\runner.exe")), "not_python")
        self.assertEqual(self.kind(start_line(r"C:\Users\Friend\AppData\Local\Microsoft\WindowsApps\pythonw.exe")), "store_python")
        self.assertEqual(self.kind(start_line(script=r"D:\Other\AirGrabber\main.py")), "other_install")
        self.assertEqual(self.kind(start_line(flag="--window")), "other_install")
        self.assertEqual(self.kind(f"{PYTHONW} {MAIN}"), "other_install")  # not the three parts
        self.assertEqual(self.kind(r'"pythonw.exe" "main.py" --server'), "unreadable")  # not a drive's absolute path
        self.assertEqual(self.kind(r'"\\server\share\pythonw.exe" "main.py" --server'), "unreadable")

    def test_the_value_name_is_the_one_the_desktop_app_is_given(self) -> None:
        self.assertEqual(play_facts.SERVER_START_VALUE, desktop_app.SERVER_START_VALUE)

    def test_split_command(self) -> None:
        self.assertEqual(play_facts.split_command('"C:\\a b\\x.exe"  "C:\\c\\main.py" --server'), ["C:\\a b\\x.exe", "C:\\c\\main.py", "--server"])


class FactsTests(TestCase):
    def facts(self, *, values: dict[str, str] | None = None, engine: str | None = None, there: bool = True, windows: bool = True) -> tuple[str, ...]:
        stored = {"DesktopApp": r"C:\x\desktop\AirGrabber.exe", "ServerStart": start_line()} if values is None else values
        return play_facts.facts(
            INSTALL,
            environ={},
            read_value=stored.get,
            engine_problem=lambda _environ: engine,
            is_file=lambda _path: there,
            windows=windows,
        )

    def test_all_well(self) -> None:
        self.assertEqual(
            self.facts(), ("Beam engine: ok", "Desktop app registered: yes", "Server start: ok")
        )

    def test_what_is_wrong_in_a_word(self) -> None:
        self.assertEqual(
            self.facts(values={}, engine="no_binding"),
            ("Beam engine: no_binding", "Desktop app registered: no", "Server start: missing"),
        )
        self.assertEqual(self.facts(there=False)[1], "Desktop app registered: no")

    def test_nothing_away_from_windows(self) -> None:
        self.assertEqual(self.facts(windows=False), ())

    def test_a_read_that_fails_says_so(self) -> None:
        def broken(_name: str) -> str | None:
            raise OSError("no")

        facts = play_facts.facts(INSTALL, environ={}, read_value=broken, engine_problem=lambda _e: None, windows=True)
        self.assertEqual(facts[1:], ("Desktop app registered: unreadable", "Server start: unreadable"))

    def test_no_path_or_name_in_a_fact(self) -> None:
        for line in self.facts():
            for private in ("Friend", "AppData", "C:\\", "pythonw"):
                self.assertNotIn(private, line)


class ExtrasTests(TestCase):
    def setUp(self) -> None:
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.logs = self.root / "data" / "logs"
        self.logs.mkdir(parents=True)
        (self.logs / "airgrabber.log").write_text("server line\n", encoding="utf-8", newline="")
        self.local = self.root / "local"
        self.player = self.local / f"{identity.NAMES.folder} Player" / "logs"
        self.player.mkdir(parents=True)
        self.environ = {"LOCALAPPDATA": str(self.local)}

    def gather(self, **options: object) -> problem_report.Extras:
        return problem_report.gather_extras(
            self.logs, environ=self.environ, install_dir=INSTALL, facts=lambda _install: ("Beam engine: ok",), live=lambda: (), **options
        )

    def test_the_players_and_the_desktop_apps_logs(self) -> None:
        (self.player / "player.log").write_text("2026-12-22 22:35 INFO app.player_host: The player host found no VLC engine (no_binding)\n", encoding="utf-8", newline="")
        (self.player / "player.log.1").write_text("older\n", encoding="utf-8", newline="")
        desktop = self.logs.parent / "desktop"
        desktop.mkdir()
        (desktop / "desktop.log").write_text("2026-12-22 22:35:01 4.1.0 play: no_server_start\n", encoding="utf-8", newline="")
        extras = self.gather()
        self.assertEqual([name for name, _ in extras.files], ["player.log", "player.log.1", "desktop.log"])
        self.assertIn("no_binding", extras.files[0][1])
        self.assertEqual(extras.facts, ("Beam engine: ok",))

    def test_none_of_them_there(self) -> None:
        self.assertEqual(self.gather().files, ())

    def test_a_long_log_gives_its_newest_part_from_a_whole_line(self) -> None:
        lines = [f"line {number:06d} " + "x" * 80 + "\n" for number in range(4000)]
        (self.player / "player.log").write_text("".join(lines), encoding="utf-8", newline="")
        text = dict(self.gather().files)["player.log"]
        self.assertLessEqual(len(text.encode()), problem_report.TAIL_BYTES)
        self.assertTrue(text.startswith("line "))
        self.assertTrue(text.endswith(lines[-1]))
        self.assertNotIn("line 000000", text)

    def test_the_player_that_was_given_the_data_folder_writes_into_its_logs(self) -> None:
        elsewhere = self.root / "dev"
        (elsewhere / "logs").mkdir(parents=True)
        (elsewhere / "logs" / "player.log").write_text("dev player\n", encoding="utf-8", newline="")
        self.environ["AIRGRABBER_DATA_DIR"] = str(elsewhere)
        self.assertEqual(dict(self.gather().files), {"player.log": "dev player\n"})

    def test_the_servers_own_logs_folder_is_not_read_twice(self) -> None:
        (self.logs / "player.log").write_text("same folder\n", encoding="utf-8", newline="")
        self.environ["AIRGRABBER_DATA_DIR"] = str(self.logs.parent)
        self.assertEqual(self.gather().files, ())

    def test_the_report_file_holds_them(self) -> None:
        (self.player / "player.log").write_text("a line\n", encoding="utf-8", newline="")
        extras = self.gather()
        target = problem_report.make_report(self.logs, self.root, version="4.2.0", now=NOW, extras=extras)
        with zipfile.ZipFile(target) as archive:
            self.assertIn("Beam engine: ok", archive.read("about.txt").decode())
            self.assertEqual(archive.read("player.log").decode(), "a line\n")
            self.assertEqual(archive.read("airgrabber.log").decode(), "server line\n")

    def test_the_sent_report_holds_them_scrubbed(self) -> None:
        extras = problem_report.Extras(
            facts=("Server start: ok",),
            files=(("player.log", r"opened C:\Users\Friend\Videos\x.mkv"), ("desktop.log", "fine")),
        )
        data = report_drop.build(self.logs, version="4.2.0", now=NOW, user="Friend", extras=extras)
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            self.assertIn("Server start: ok", archive.read("about.txt").decode())
            self.assertNotIn("Friend", archive.read("player.log").decode())
            self.assertEqual(archive.read("desktop.log").decode(), "fine")

    def test_a_report_without_extras_given_collects_none_in_tests(self) -> None:
        target = problem_report.make_report(self.logs, self.root, version="4.2.0", now=NOW)
        with zipfile.ZipFile(target) as archive:
            self.assertEqual(sorted(archive.namelist()), ["about.txt", "airgrabber.log"])
