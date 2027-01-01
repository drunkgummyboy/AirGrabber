"""Pack the Docker image as one file for a NAS whose Docker window can't pull it (Synology's older Docker).

    python -m tools.image_file IMAGE VERSION [--out FOLDER]

IMAGE is a built image of this folder (amd64), VERSION the release it belongs to (`app.__version__`).
Writes into FOLDER (default: dist):

* `airgrabber-image-VERSION-amd64.tar.gz`: `docker save` of the image under `airgrabber:VERSION` and
  `airgrabber:latest`, gzipped; the kind of file Docker's Image > Add > Add from file loads (the one the owner
  loaded on the DS1812+, docs/docker/nas-trial);
* `airgrabber-image-VERSION-amd64.tar.gz.sha256`: `sha256sum`'s own line;
* `nas-image.json`: what the Windows app reads (schema 1: version, arch, file, size, sha256, url, image).

They belong on the `nas-image` GitHub release (docs/docker/nas-steps/README.md): the versioned file is never
replaced once it is up (a changed image is a new version); `nas-image.json` is replaced each release.
Nothing is uploaded here, and Docker is only asked on the machine that runs this (a release's workflow), never
on the owner's PC. Stdlib only.
"""

from __future__ import annotations

import argparse
import gzip
import hashlib
import json
import re
import subprocess
import sys
import tarfile
from collections.abc import Iterator, Sequence
from pathlib import Path
from typing import Any, BinaryIO, Protocol

ROOT = Path(__file__).resolve().parent.parent
REPOSITORY = "airgrabber"
ARCH = "amd64"
RELEASE_URL = "https://github.com/drunkgummyboy/AirGrabber/releases/download/nas-image/"
INDEX = "nas-image.json"
MAX_BYTES = 1_900_000_000  # a GitHub release's file may be 2 GiB
CHUNK = 1 << 20
VERSION = re.compile(r"^\d{1,3}\.\d{1,3}\.\d{1,3}$")


class Refused(Exception):
    """This image can't be the release's file."""


class Docker(Protocol):
    """What is asked of Docker (tests: a fake)."""

    def architecture(self, image: str) -> str: ...

    def tag(self, image: str, name: str) -> None: ...

    def save(self, names: Sequence[str]) -> Iterator[bytes]: ...


class RealDocker:
    def architecture(self, image: str) -> str:
        done = subprocess.run(
            ["docker", "image", "inspect", "--format", "{{.Architecture}}", image],
            capture_output=True, text=True, check=False,
        )
        if done.returncode != 0:
            raise Refused("Docker doesn't know that image: build it first.")
        return done.stdout.strip()

    def tag(self, image: str, name: str) -> None:
        if subprocess.run(["docker", "tag", image, name], capture_output=True, check=False).returncode != 0:
            raise Refused("Docker couldn't name the image.")

    def save(self, names: Sequence[str]) -> Iterator[bytes]:
        with subprocess.Popen(["docker", "save", *names], stdout=subprocess.PIPE) as process:
            assert process.stdout is not None
            yield from iter(lambda: process.stdout.read(CHUNK) if process.stdout else b"", b"")
            if process.wait() != 0:
                raise Refused("docker save failed.")


def file_name(version: str) -> str:
    return f"airgrabber-image-{version}-{ARCH}.tar.gz"


def names(version: str) -> tuple[str, str]:
    """What the image is called inside the file: the row the Docker window shows (`latest`) and its version."""
    return f"{REPOSITORY}:latest", f"{REPOSITORY}:{version}"


def source_version(root: Path = ROOT) -> str | None:
    try:
        text = (root / "app" / "__init__.py").read_text(encoding="utf-8")
    except OSError:
        return None
    found = re.search(r'^__version__\s*=\s*"([^"]+)"', text, re.MULTILINE)
    return found.group(1) if found else None


def _check_archive(path: Path, version: str) -> None:
    """The file really is an image archive that holds both names (what Docker's load reads)."""
    try:
        with tarfile.open(path, "r|gz") as archive:
            for member in archive:
                if member.name != "manifest.json":
                    continue
                handle = archive.extractfile(member)
                listed = json.loads(handle.read()) if handle else []
                have = {tag for entry in listed for tag in entry.get("RepoTags") or []}
                if set(names(version)) <= have:
                    return
                break
    except (OSError, ValueError, tarfile.TarError, AttributeError, TypeError):
        pass
    raise Refused("What was saved isn't an image archive with both names.")


def pack(
    image: str, version: str, out: Path, docker: Docker | None = None, *, root: Path = ROOT
) -> dict[str, object]:
    docker = docker or RealDocker()
    if not VERSION.fullmatch(version):
        raise Refused("The version has to look like 4.3.1.")
    if source_version(root) != version:
        raise Refused(f"This folder is version {source_version(root)}, not {version}: pack the image of that release.")
    if (root / "nightwatch.edition").exists():
        raise Refused("This is the test copy (Nightwatch): its image is never a release's.")
    if docker.architecture(image) != ARCH:
        raise Refused(f"The image has to be {ARCH}: the older Synology Docker's NAS is one (an ARM NAS pulls it from ghcr.io).")
    for name in names(version):
        docker.tag(image, name)
    target = out / file_name(version)
    out.mkdir(parents=True, exist_ok=True)
    part = target.with_name(target.name + ".part")
    digest, size = hashlib.sha256(), 0
    try:
        with part.open("wb") as raw:
            hashing = _Hashing(raw, digest)
            with gzip.GzipFile(filename="", mode="wb", fileobj=hashing, compresslevel=9, mtime=0) as packed:
                for chunk in docker.save(names(version)):
                    packed.write(chunk)
            size = hashing.size
        if size > MAX_BYTES:
            raise Refused("The file is too big for a GitHub release (2 GB).")
        _check_archive(part, version)
        sha = digest.hexdigest()
        if target.exists():
            if hashlib.sha256(target.read_bytes()).hexdigest() != sha:
                raise Refused(f"{target.name} is there already with other content: a changed image is a new version.")
            part.unlink()
        else:
            part.replace(target)
    finally:
        part.unlink(missing_ok=True)
    described: dict[str, object] = {
        "schema": 1,
        "version": version,
        "arch": ARCH,
        "file": target.name,
        "size": size,
        "sha256": sha,
        "url": RELEASE_URL + target.name,
        "image": names(version)[0],
    }
    (out / (target.name + ".sha256")).write_text(f"{sha}  {target.name}\n", encoding="utf-8", newline="\n")
    (out / INDEX).write_text(json.dumps(described, indent=2) + "\n", encoding="utf-8", newline="\n")
    return described


class _Hashing:
    """Counts and hashes what gzip writes: the file's own size and sha256, in one pass."""

    def __init__(self, raw: BinaryIO, digest: Any) -> None:
        self._raw, self._digest, self.size = raw, digest, 0

    def write(self, data: bytes) -> int:
        self._digest.update(data)
        self.size += len(data)
        return self._raw.write(data)

    def flush(self) -> None:
        self._raw.flush()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0] if __doc__ else None)
    parser.add_argument("image", help="the built image, e.g. airgrabber:ci")
    parser.add_argument("version", help="the release, e.g. 4.3.1 (this folder's app version)")
    parser.add_argument("--out", type=Path, default=Path("dist"))
    args = parser.parse_args(argv)
    try:
        described = pack(args.image, args.version, args.out)
    except (Refused, OSError) as exc:
        print(exc, file=sys.stderr)
        return 1
    print(f"Wrote {described['file']} ({described['size']} bytes), its .sha256 and {INDEX}.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
