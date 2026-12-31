"""The release / beta choice's file (app/update_channel.py; docs/companion/2026-12-31-release-and-beta-contract.md §1, §2):
`<data>/update-channel`, `main.py --update-channel`. Temporary folders only."""

from __future__ import annotations

import io
import os
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

from app import update_channel
from app.update_guard import STAGING_DIR


class FileTests(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.data = Path(tmp.name) / "data"
        self.data.mkdir()
        self.file = self.data / "update-channel"

    def test_a_missing_file_is_release(self) -> None:
        self.assertEqual(update_channel.read(self.data), "release")
        self.assertFalse(update_channel.is_beta(self.data))
        self.assertEqual(update_channel.read(None), "release")
        self.assertEqual(update_channel.read(self.data / "nowhere"), "release")

    def test_only_the_word_beta_is_beta(self) -> None:
        for text in ("beta", "beta\n", "  BETA \r\n", "Beta"):
            with self.subTest(text=text):
                self.file.write_text(text, encoding="utf-8")
                self.assertEqual(update_channel.read(self.data), "beta")
        for text in ("", "release", "beta2", "betas", "nightwatch", "1", "bet a", "\ufeffbeta junk"):
            with self.subTest(text=text):
                self.file.write_text(text, encoding="utf-8")
                self.assertEqual(update_channel.read(self.data), "release")

    def test_a_file_that_cannot_be_read_is_release(self) -> None:
        self.file.mkdir()  # a folder where the file goes
        self.assertEqual(update_channel.read(self.data), "release")
        self.file.rmdir()
        self.file.write_bytes(b"\xff\xfe\x00beta")
        self.assertEqual(update_channel.read(self.data), "release")

    def test_never_read_in_the_image(self) -> None:
        self.file.write_text("beta", encoding="utf-8")
        with mock.patch.dict(os.environ, {"AIRGRABBER_IN_IMAGE": "1"}):
            self.assertEqual(update_channel.read(self.data), "release")
            self.assertFalse(update_channel.write(self.data, "beta"))

    def test_writing_beta_then_release(self) -> None:
        self.assertTrue(update_channel.write(self.data, "beta"))
        self.assertEqual(self.file.read_text(encoding="utf-8"), "beta\n")
        self.assertFalse((self.data / "update-channel.part").exists())
        self.assertEqual(update_channel.read(self.data), "beta")
        self.assertTrue(update_channel.write(self.data, "release"))
        self.assertFalse(self.file.exists())  # release = no file
        self.assertTrue(update_channel.write(self.data, "release"))  # nothing to remove: still fine
        self.assertEqual(update_channel.read(self.data), "release")

    def test_an_unknown_word_is_never_written(self) -> None:
        for word in ("", "nightwatch", "BETA ", "x"):
            with self.subTest(word=word):
                self.assertFalse(update_channel.write(self.data, word))
        self.assertFalse(self.file.exists())

    def test_a_write_that_fails_says_false(self) -> None:
        self.assertFalse(update_channel.write(self.data / "missing" / "folder", "beta"))
        self.file.mkdir()  # a folder where the file goes
        self.assertFalse(update_channel.write(self.data, "release"))


class StagedBetaTests(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.install = Path(tmp.name)
        self.staging = self.install / STAGING_DIR
        (self.staging / "new").mkdir(parents=True)
        (self.staging / "ready").write_text("4.4.1", encoding="utf-8")

    def test_a_staged_beta_is_dropped(self) -> None:
        (self.staging / "branch").write_text("beta", encoding="utf-8")
        self.assertTrue(update_channel.drop_staged_beta(self.install))
        self.assertFalse(self.staging.exists())

    def test_a_staged_release_stays(self) -> None:
        (self.staging / "branch").write_text("main", encoding="utf-8")
        self.assertFalse(update_channel.drop_staged_beta(self.install))
        self.assertTrue((self.staging / "ready").exists())

    def test_a_staged_update_without_a_note_counts_as_main(self) -> None:
        self.assertFalse(update_channel.drop_staged_beta(self.install))
        self.assertTrue((self.staging / "ready").exists())

    def test_nothing_staged(self) -> None:
        empty = self.install / "other"
        empty.mkdir()
        self.assertFalse(update_channel.drop_staged_beta(empty))

    def test_the_staged_branch_word(self) -> None:
        self.assertEqual(update_channel.staged_branch(self.install), "main")
        (self.staging / "branch").write_text(" Beta\n", encoding="utf-8")
        self.assertEqual(update_channel.staged_branch(self.install), "beta")
        (self.staging / "branch").write_text("who knows", encoding="utf-8")
        self.assertEqual(update_channel.staged_branch(self.install), "main")


class RunTests(unittest.TestCase):
    """`main.py --update-channel`: one line and an exit code."""

    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.data = Path(tmp.name) / "data"
        self.data.mkdir()
        self.install = Path(tmp.name) / "install"
        (self.install / STAGING_DIR).mkdir(parents=True)
        (self.install / STAGING_DIR / "ready").write_text("4.4.1", encoding="utf-8")
        (self.install / STAGING_DIR / "branch").write_text("beta", encoding="utf-8")

    def run_it(self, word: str) -> tuple[int, str]:
        out = io.StringIO()
        with redirect_stdout(out):
            code = update_channel.run(self.data, self.install, word)
        return code, out.getvalue()

    def test_beta(self) -> None:
        self.assertEqual(self.run_it("beta"), (0, "update-channel: beta\n"))
        self.assertEqual(update_channel.read(self.data), "beta")
        self.assertTrue((self.install / STAGING_DIR / "ready").exists())  # a beta that waits is kept for a beta copy

    def test_release_drops_a_waiting_beta(self) -> None:
        update_channel.write(self.data, "beta")
        self.assertEqual(self.run_it("release"), (0, "update-channel: release\n"))
        self.assertEqual(update_channel.read(self.data), "release")
        self.assertFalse((self.install / STAGING_DIR).exists())

    def test_release_where_nothing_was_set(self) -> None:
        (self.install / STAGING_DIR / "branch").unlink()
        self.assertEqual(self.run_it("release"), (0, "update-channel: release\n"))
        self.assertTrue((self.install / STAGING_DIR / "ready").exists())  # that one is main's

    def test_an_unknown_word_is_exit_1_and_changes_nothing(self) -> None:
        update_channel.write(self.data, "beta")
        for word in ("", "nightwatch", "Beta2"):
            with self.subTest(word=word):
                self.assertEqual(self.run_it(word), (1, "update-channel: failed\n"))
        self.assertEqual(update_channel.read(self.data), "beta")

    def test_not_saved_and_the_image_are_exit_1(self) -> None:
        self.data = self.data / "missing" / "folder"
        self.assertEqual(self.run_it("beta"), (1, "update-channel: failed\n"))
        with mock.patch.dict(os.environ, {"AIRGRABBER_IN_IMAGE": "1"}):
            self.data = self.install
            self.assertEqual(self.run_it("beta"), (1, "update-channel: failed\n"))

    def test_the_word_alone_goes_to_the_log(self) -> None:
        with self.assertLogs("app.update_channel", "INFO") as logs:
            self.run_it("beta")
        text = "\n".join(logs.output)
        self.assertIn("beta", text)
        self.assertNotIn(str(self.data), text)


if __name__ == "__main__":
    unittest.main()
