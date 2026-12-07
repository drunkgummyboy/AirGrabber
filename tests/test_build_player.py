"""tools/build_player.py: the standalone player's own folder (only PLAYER_ENTRIES, requirements-player.txt), made in
temporary folders; the built folder's two processes import from it alone."""

from __future__ import annotations

import importlib
import importlib.util
import os
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any
from unittest import TestCase, skipUnless

from app.player_host.install import PLAYER_ENTRIES
# Imported by name: mypy reads tools/ as top-level modules (it has no __init__.py).
build_player: Any = importlib.import_module("tools.build_player")
MARKER, REQUIREMENTS = build_player.MARKER, build_player.REQUIREMENTS
BuildProblem, build, player_requirements = (
    build_player.BuildProblem, build_player.build, build_player.player_requirements
)


class BuildTests(TestCase):
    def setUp(self) -> None:
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))

    def test_only_the_players_files(self) -> None:
        folder = self.root / "AirGrabber Player"
        copied = build(folder)
        self.assertGreater(copied, len(PLAYER_ENTRIES))
        for entry in PLAYER_ENTRIES:
            self.assertTrue((folder / entry).exists(), entry)
        self.assertFalse((folder / "app" / "services").exists())
        self.assertFalse((folder / "app" / "database.py").exists())
        self.assertFalse((folder / "main.py").exists())
        self.assertEqual(list(folder.rglob("__pycache__")), [])
        self.assertTrue((folder / MARKER).is_file())
        wanted = (folder / REQUIREMENTS).read_text(encoding="utf-8").split()
        self.assertEqual(
            wanted, ["customtkinter>=5.2", "Pillow>=10.0", "pydantic>=2.9", "httpx>=0.27", "python-vlc>=3.0.20"]
        )

    def test_built_again_its_app_folder_is_replaced(self) -> None:
        folder = self.root / "player"
        build(folder)
        stray = folder / "app" / "left_over.py"
        stray.write_text("", encoding="utf-8")
        mine = folder / "notes.txt"  # beside app/: left alone
        mine.write_text("mine", encoding="utf-8")
        build(folder)
        self.assertFalse(stray.exists())
        self.assertEqual(mine.read_text(encoding="utf-8"), "mine")

    def test_refused_folders(self) -> None:
        other = self.root / "other"
        other.mkdir()
        (other / "keep.txt").write_text("keep", encoding="utf-8")
        a_file = self.root / "a file"
        a_file.write_text("", encoding="utf-8")
        for folder in (other, a_file, build_player.SOURCE, build_player.SOURCE / "build" / "player"):
            with self.subTest(folder.name), self.assertRaises(BuildProblem):
                build(folder)
        self.assertEqual([one.name for one in other.iterdir()], ["keep.txt"])
        self.assertFalse((build_player.SOURCE / "build" / "player").exists())

    def test_main_says_what_it_did(self) -> None:
        self.assertEqual(build_player.main([str(self.root / "made")]), 0)
        self.assertEqual(build_player.main([str(build_player.SOURCE)]), 1)

    def test_requirements_lines(self) -> None:
        text = "customtkinter>=5.2\n# optional\npython_vlc==3.0.21  # the engine's binding\nPillow\n"
        self.assertEqual(
            player_requirements(text, ("customtkinter", "Pillow", "httpx", "python-vlc")),
            ["customtkinter>=5.2", "Pillow", "httpx", "python_vlc==3.0.21"],
        )

    @skipUnless(importlib.util.find_spec("customtkinter"), "the player's window needs customtkinter")
    def test_the_built_folder_imports_from_itself_alone(self) -> None:
        folder = self.root / "player"
        build(folder)
        code = (
            "import os, sys, app.player_host.__main__, app.media_player, app.media_player_window, app.media_preview\n"
            # GitHub's runner hands out its temp folder as an 8.3 short name: compare real paths.
            "real = lambda p: os.path.normcase(os.path.realpath(p))\n"
            "print(all(not getattr(m, '__file__', None) or real(m.__file__).startswith(real(sys.argv[1]))"
            " for n, m in sys.modules.items() if n == 'app' or n.startswith('app.')))"
        )
        env = {key: value for key, value in os.environ.items() if key != "PYTHONPATH"}
        done = subprocess.run(
            [sys.executable, "-c", code, str(folder.resolve())],
            cwd=folder,
            env=env,
            capture_output=True,
            text=True,
            timeout=120,
            stdin=subprocess.DEVNULL,
        )
        self.assertEqual((done.returncode, done.stdout.strip()), (0, "True"), done.stderr)
