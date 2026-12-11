"""tools/desktop_release.py: the zip and `desktop_release.json` a release hands the installed copies."""

from __future__ import annotations

import importlib
import io
import json
import tempfile
import unittest
import zipfile
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from typing import Any

from app.services import desktop_app

desktop_release: Any = importlib.import_module("tools.desktop_release")


class DesktopReleaseToolTests(unittest.TestCase):
    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)

    def build(self, *, version: str = "4.0.0", edition: str = "airgrabber") -> Path:
        """A folder as Gradle's createDistributable leaves it."""
        folder = self.root / "desktop"
        (folder / "app").mkdir(parents=True)
        (folder / "runtime" / "bin").mkdir(parents=True)
        (folder / "AirGrabber.exe").write_bytes(b"exe")
        (folder / "runtime" / "bin" / "java.dll").write_bytes(b"dll")
        (folder / "app" / "AirGrabber.cfg").write_text(
            f"[JavaOptions]\njava-options=-Djpackage.app-version={version}\n", encoding="utf-8"
        )
        with zipfile.ZipFile(folder / "app" / "desktop-abc123.jar", "w") as jar:
            jar.writestr("edition.txt", edition)
        with zipfile.ZipFile(folder / "app" / "desktop-jvm-1.9.3.jar", "w") as jar:  # Compose's own
            jar.writestr("other.txt", "")
        (folder / "app" / "app.jsa").write_bytes(b"this PC's start cache")
        return folder

    def run_tool(self, folder: Path, version: str = "4.0.0") -> tuple[int, str]:
        said = io.StringIO()
        with redirect_stdout(said), redirect_stderr(said):
            code = desktop_release.main([str(folder), version, "--out", str(self.root / "out")])
        return code, said.getvalue()

    def test_the_zip_and_its_json_are_what_an_installed_copy_takes(self) -> None:
        code, said = self.run_tool(self.build())
        self.assertEqual(code, 0, said)
        text = (self.root / "out" / "desktop_release.json").read_text(encoding="utf-8")
        release = desktop_app.parse_release(text)
        assert release is not None
        self.assertEqual((release.version, release.file), ("4.0.0", "AirGrabber-desktop-4.0.0.zip"))
        self.assertEqual(set(json.loads(text)), {"version", "file", "size", "sha256"})
        archive = self.root / "out" / release.file
        self.assertEqual(archive.stat().st_size, release.size)
        self.assertIn(release.sha256, said)
        # AirGrabber's own unpacking takes it, and writes the version itself.
        staging = self.root / "staging"
        staging.mkdir()
        desktop_app._unpack(archive, staging, release.version)
        new = staging / "new"
        self.assertEqual((new / "AirGrabber.exe").read_bytes(), b"exe")
        self.assertTrue((new / "runtime" / "bin" / "java.dll").is_file())
        self.assertFalse((new / "app" / "app.jsa").exists())

    def test_the_same_folder_gives_the_same_bytes(self) -> None:
        folder = self.build()
        self.run_tool(folder)
        first = (self.root / "out" / "desktop_release.json").read_text(encoding="utf-8")
        self.run_tool(folder)
        self.assertEqual((self.root / "out" / "desktop_release.json").read_text(encoding="utf-8"), first)

    def test_a_test_edition_or_another_version_is_refused(self) -> None:
        for build, wanted in (({"edition": "nightwatch"}, "nightwatch"), ({"version": "1.0.0"}, "1.0.0")):
            with self.subTest(build):
                self.setUp()
                code, said = self.run_tool(self.build(**build))
                self.assertEqual(code, 1)
                self.assertIn(wanted, said)
                self.assertFalse((self.root / "out" / "desktop_release.json").exists())


if __name__ == "__main__":
    unittest.main()
