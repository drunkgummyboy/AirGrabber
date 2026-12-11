"""The Docker image's files (docker/, .dockerignore): the server's packages match requirements.txt,
the image starts the server on /data, and the release sync carries them. Docker isn't needed."""

from __future__ import annotations

import ast
import inspect
import os
import unittest
from pathlib import Path
from unittest import mock

import main
from app.bootstrap import parse_requirements
from app.config import IN_IMAGE_ENV, in_image

ROOT = Path(__file__).resolve().parent.parent
DOCKER = ROOT / "docker"
WINDOW_ONLY = {"customtkinter", "async-tkinter-loop", "pystray", "pywebview", "python-vlc"}


def _requirements(path: Path) -> dict[str, tuple[tuple[str, str], ...]]:
    return {r.name.lower(): r.clauses for r in parse_requirements(path.read_text(encoding="utf-8"))}


class DockerFilesTests(unittest.TestCase):
    def test_the_servers_packages_are_requirements_txt_without_the_windows(self) -> None:
        everything = _requirements(ROOT / "requirements.txt")
        server = _requirements(DOCKER / "requirements-server.txt")
        self.assertEqual(server, {k: v for k, v in everything.items() if k not in WINDOW_ONLY})

    def test_the_image_starts_the_server_on_data(self) -> None:
        text = (DOCKER / "Dockerfile").read_text(encoding="utf-8")
        self.assertIn("AIRGRABBER_DATA_DIR=/data", text)
        self.assertIn(f"{IN_IMAGE_ENV}=1", text)
        self.assertIn('CMD ["python", "main.py", "--server"]', text)
        self.assertIn("COPY docker/requirements-server.txt", text)
        self.assertIn("USER airgrabber", text)  # never as root

    def test_the_image_builds_the_away_helper_itself_and_hands_it_to_the_app(self) -> None:
        from app.services.away.helper import HELPER_ENV

        text = (DOCKER / "Dockerfile").read_text(encoding="utf-8")
        self.assertIn("COPY helpers/away", text)
        self.assertIn("AS away-helper", text)
        self.assertIn("CGO_ENABLED=0", text)  # nothing from the system but the kernel
        self.assertIn("COPY --from=away-helper /out/airgrab-away /usr/local/bin/airgrab-away", text)
        self.assertIn(f"{HELPER_ENV}=/usr/local/bin/airgrab-away", text)
        self.assertLess(text.index("AS away-helper"), text.index("FROM python"))
        self.assertTrue((ROOT / "helpers" / "away" / "go.mod").is_file())
        self.assertTrue((ROOT / "helpers" / "away" / "go.sum").is_file())
        ignored = (ROOT / ".dockerignore").read_text(encoding="utf-8").split()
        self.assertNotIn("helpers", ignored)  # the build needs its source

    def test_the_sample_compose_shares_the_nas_network(self) -> None:
        text = (DOCKER / "compose.yaml").read_text(encoding="utf-8")
        self.assertIn("network_mode: host", text)  # the finder's broadcast, home addresses
        self.assertIn(":/data", text)

    def test_the_release_sync_carries_them(self) -> None:
        tree = ast.parse((ROOT / "tools" / "sync_repo.py").read_text(encoding="utf-8"))
        published = {
            target.id: ast.literal_eval(node.value)
            for node in tree.body
            if isinstance(node, ast.Assign)
            for target in node.targets
            if isinstance(target, ast.Name) and target.id.startswith("PUBLISHED_")
        }
        self.assertIn("docker", published["PUBLISHED_DIRS"])
        self.assertIn("helpers", published["PUBLISHED_DIRS"])
        self.assertIn(".dockerignore", published["PUBLISHED_FILES"])

    def test_installed_windows_copies_never_get_them(self) -> None:
        from app.services.updates import APP_ENTRIES

        self.assertNotIn("docker", APP_ENTRIES)
        self.assertNotIn("helpers", APP_ENTRIES)  # the helper is fetched, checksum-verified


class InImageTests(unittest.TestCase):
    def test_only_the_images_value_counts(self) -> None:
        for value, expected in (("1", True), ("0", False), ("", False)):
            with self.subTest(value=value), mock.patch.dict(os.environ, {IN_IMAGE_ENV: value}):
                self.assertIs(in_image(), expected)
        with mock.patch.dict(os.environ, {}, clear=True):
            self.assertFalse(in_image())

    def test_the_image_has_no_package_check_at_its_start(self) -> None:
        source = inspect.getsource(main.main)
        self.assertIn("not in_image() and not ensure_requirements(paths)", source)


if __name__ == "__main__":
    unittest.main()
