"""`python -m tools.phone_release` (tools/phone_release.py): the phone app packed for a release,
as app/services/phone_app.py reads it back. Temporary folders only."""

from __future__ import annotations

import contextlib
import hashlib
import importlib
import io
import json
import tempfile
import unittest
from pathlib import Path
from typing import Any

from app.services.phone_app import parse_release

# Imported by name: mypy reads tools/ as top-level modules (it has no __init__.py).
phone_release: Any = importlib.import_module("tools.phone_release")

APK = b"PK\x03\x04 a release build " * 50
SHA = hashlib.sha256(APK).hexdigest()


class ReleaseCase(unittest.TestCase):
    def setUp(self) -> None:
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.build = Path(temp.name, "build")
        self.out = Path(temp.name, "out")
        self.build.mkdir()
        (self.build / "app-release.apk").write_bytes(APK)
        self.describe(versionCode=101, versionName="4.1.0")

    def describe(self, **fields: Any) -> None:
        (self.build / "version.json").write_text(json.dumps(fields), encoding="utf-8")

    def run_tool(self, version: str = "4.1.0") -> tuple[int, str]:
        said = io.StringIO()
        with contextlib.redirect_stdout(said), contextlib.redirect_stderr(said):
            code = phone_release.main([str(self.build), version, "--out", str(self.out)])
        return code, said.getvalue()

    def test_the_versioned_apk_and_what_the_pc_reads(self) -> None:
        code, said = self.run_tool()
        self.assertEqual(code, 0, said)
        self.assertEqual((self.out / "AirGrabber-Companion-4.1.0.apk").read_bytes(), APK)
        release = parse_release((self.out / "phone_release.json").read_text(encoding="utf-8"))
        assert release is not None
        self.assertEqual(
            (release.version_code, release.version_name, release.file, release.size, release.sha256),
            (101, "4.1.0", "AirGrabber-Companion-4.1.0.apk", len(APK), SHA),
        )

    def test_what_is_not_this_release_is_refused(self) -> None:
        cases: list[tuple[str, dict[str, Any]]] = [
            ("another version", {"versionCode": 101, "versionName": "4.0.9"}),
            ("a Nightwatch try", {"versionCode": 1081, "versionName": "4.1.0-nightwatch.81"}),
            ("no version code", {"versionName": "4.1.0"}),
            ("a checksum that isn't the file's",
             {"versionCode": 101, "versionName": "4.1.0", "sha256": "0" * 64}),
        ]
        for name, fields in cases:
            with self.subTest(name):
                self.describe(**fields)
                code, said = self.run_tool()
                self.assertEqual(code, 1, said)
                self.assertFalse(self.out.exists())

    def test_two_apks_need_a_checksum_to_choose_by(self) -> None:
        (self.build / "AirGrabber-Nightwatch-81.apk").write_bytes(b"other")
        self.assertEqual(self.run_tool()[0], 1)
        self.describe(versionCode=101, versionName="4.1.0", sha256=SHA)
        self.assertEqual(self.run_tool()[0], 0)

    def test_a_file_that_is_there_is_never_written_over(self) -> None:
        self.assertEqual(self.run_tool()[0], 0)
        (self.build / "app-release.apk").write_bytes(APK + b"changed")
        code, said = self.run_tool()
        self.assertEqual(code, 1, said)
        self.assertEqual((self.out / "AirGrabber-Companion-4.1.0.apk").read_bytes(), APK)


if __name__ == "__main__":
    unittest.main()
