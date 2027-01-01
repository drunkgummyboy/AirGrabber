"""`python -m tools.image_file` (tools/image_file.py): the image as one file for the older Synology Docker.
A fake Docker and temporary folders: never a real Docker, image or upload."""

from __future__ import annotations

import contextlib
import gzip
import hashlib
import importlib
import io
import json
import tarfile
import tempfile
import unittest
from collections.abc import Iterator, Sequence
from pathlib import Path
from typing import Any
from unittest import mock

# Imported by name: mypy reads tools/ as top-level modules (it has no __init__.py).
image_file: Any = importlib.import_module("tools.image_file")


def _archive(tags: Sequence[str]) -> bytes:
    """What `docker save` writes, as far as the file's check reads it: a tar with manifest.json."""
    out = io.BytesIO()
    with tarfile.open(fileobj=out, mode="w") as tar:
        for name, data in (
            ("manifest.json", json.dumps([{"Config": "c.json", "RepoTags": list(tags), "Layers": ["l/layer.tar"]}]).encode()),
            ("l/layer.tar", b"layer " * 5000),
        ):
            info = tarfile.TarInfo(name)
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))
    return out.getvalue()


class FakeDocker:
    def __init__(self, *, arch: str = "amd64", content: bytes | None = None) -> None:
        self.arch = arch
        self.content = content
        self.tagged: list[str] = []

    def architecture(self, image: str) -> str:
        return self.arch

    def tag(self, image: str, name: str) -> None:
        self.tagged.append(name)

    def save(self, names: Sequence[str]) -> Iterator[bytes]:
        data = self.content if self.content is not None else _archive(names)
        for start in range(0, len(data), 4096):
            yield data[start : start + 4096]


class ImageFileCase(unittest.TestCase):
    def setUp(self) -> None:
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name, "tree")
        (self.root / "app").mkdir(parents=True)
        (self.root / "app" / "__init__.py").write_text('__version__ = "4.3.1"\n', encoding="utf-8")
        self.out = Path(temp.name, "dist")

    def pack(self, docker: FakeDocker | None = None, version: str = "4.3.1") -> dict[str, Any]:
        described: dict[str, Any] = image_file.pack("airgrabber:ci", version, self.out, docker or FakeDocker(), root=self.root)
        return described

    def test_the_file_its_checksum_and_the_index_say_the_same(self) -> None:
        docker = FakeDocker()
        described = self.pack(docker)
        target = self.out / "airgrabber-image-4.3.1-amd64.tar.gz"
        data = target.read_bytes()
        sha = hashlib.sha256(data).hexdigest()
        self.assertEqual(described["file"], target.name)
        self.assertEqual((described["size"], described["sha256"]), (len(data), sha))
        self.assertEqual((self.out / (target.name + ".sha256")).read_text(encoding="utf-8"), f"{sha}  {target.name}\n")
        self.assertEqual(json.loads((self.out / "nas-image.json").read_text(encoding="utf-8")), described)
        self.assertEqual(described["url"], "https://github.com/drunkgummyboy/AirGrabber/releases/download/nas-image/" + target.name)
        self.assertEqual((described["schema"], described["arch"], described["image"]), (1, "amd64", "airgrabber:latest"))
        self.assertEqual(docker.tagged, ["airgrabber:latest", "airgrabber:4.3.1"])
        # What Docker's load reads: a gzip of the tar, with both names.
        with tarfile.open(target, "r:gz") as tar:
            handle = tar.extractfile("manifest.json")
            assert handle is not None
            self.assertEqual(json.load(handle)[0]["RepoTags"], ["airgrabber:latest", "airgrabber:4.3.1"])

    def test_the_same_image_packs_to_the_same_bytes(self) -> None:
        first = self.pack()
        again = self.pack()  # no complaint: the file is the same
        self.assertEqual(first["sha256"], again["sha256"])

    def test_a_file_that_is_up_is_never_replaced_by_another(self) -> None:
        self.pack()
        other = FakeDocker(content=_archive(["airgrabber:latest", "airgrabber:4.3.1"]) + b"\0" * 1024)
        with self.assertRaises(image_file.Refused) as raised:
            self.pack(other)
        self.assertIn("new version", str(raised.exception))
        self.assertEqual(list(self.out.glob("*.part")), [])

    def test_only_this_folders_release_and_never_the_test_copy(self) -> None:
        for version in ("4.3.2", "4.3", "latest"):
            with self.subTest(version=version), self.assertRaises(image_file.Refused):
                self.pack(version=version)
        (self.root / "nightwatch.edition").write_text("", encoding="utf-8")
        with self.assertRaises(image_file.Refused):
            self.pack()
        self.assertFalse(self.out.exists())

    def test_an_arm_image_or_something_that_is_no_image_is_refused(self) -> None:
        with self.assertRaises(image_file.Refused):
            self.pack(FakeDocker(arch="arm64"))
        with self.assertRaises(image_file.Refused):
            self.pack(FakeDocker(content=b"not a tar at all"))
        with self.assertRaises(image_file.Refused):
            self.pack(FakeDocker(content=_archive(["airgrabber:latest"])))  # the version's name is missing
        self.assertEqual(list(self.out.glob("airgrabber-image-*")), [])
        self.assertFalse((self.out / "nas-image.json").exists())

    def test_a_file_too_big_for_a_release_is_refused(self) -> None:
        with mock.patch.object(image_file, "MAX_BYTES", 100), self.assertRaises(image_file.Refused):
            self.pack()
        self.assertEqual(list(self.out.glob("airgrabber-image-*")), [])

    def test_the_command_says_what_it_wrote_and_what_it_refused(self) -> None:
        said = io.StringIO()
        with contextlib.redirect_stdout(said), contextlib.redirect_stderr(said), mock.patch.object(image_file, "RealDocker", FakeDocker):
            code = image_file.main(["airgrabber:ci", "9.9.9", "--out", str(self.out)])
        self.assertEqual(code, 1)  # this folder's app is not 9.9.9
        self.assertIn("not 9.9.9", said.getvalue())

    def test_the_names_the_steps_use_come_out_of_the_one_place(self) -> None:
        self.assertEqual(image_file.file_name("4.3.1"), "airgrabber-image-4.3.1-amd64.tar.gz")
        path = Path(__file__).resolve().parent.parent / "docs" / "docker" / "nas-steps" / "steps.json"
        if not path.is_file():
            self.skipTest("docs/ is only in the development folder, not on GitHub")
        steps = json.loads(path.read_text(encoding="utf-8"))
        spec = steps["image_file"]
        self.assertEqual(spec["name_pattern"], "airgrabber-image-{VERSION}-amd64.tar.gz")
        self.assertEqual(spec["index_url"], image_file.RELEASE_URL + image_file.INDEX)
        self.assertEqual(spec["url_pattern"], image_file.RELEASE_URL + "{FILE}")
        self.assertEqual(spec["image"], image_file.names("1.0.0")[0])
        self.assertTrue(gzip.decompress(gzip.compress(b"x")))  # gzip is the format Docker's window loads


if __name__ == "__main__":
    unittest.main()
