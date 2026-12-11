"""Pack the desktop app for a release.

    python -m tools.desktop_release DESKTOP_FOLDER VERSION [--out FOLDER]

DESKTOP_FOLDER is Gradle's `createDistributable` output (AirGrabber.exe, app\\, runtime\\), built without
`-Pnightwatch` and with VERSION as its packageVersion. Writes `AirGrabber-desktop-VERSION.zip` and
`desktop_release.json` into FOLDER (default: beside DESKTOP_FOLDER). Upload the zip to the `desktop-app`
GitHub release, put the json at `app/desktop_release.json` of the release. A file the main branch names is
never replaced: installed copies check its checksum.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
import zipfile
from pathlib import Path

from app.services import desktop_app

EXE = "AirGrabber.exe"
# Made by the app on the PC it runs on (StartCache.kt), or by AirGrabber when it unpacks.
LEFT_OUT = frozenset({"app/app.jsa", "version.txt"})
_APP_VERSION = re.compile(r"-Djpackage\.app-version=(\S+)")
_OWN_JAR = re.compile(r"^desktop-[0-9a-f]+\.jar$")
_STAMP = (2020, 1, 1, 0, 0, 0)  # the same folder gives the same bytes


class Refused(Exception):
    """This folder can't be the release."""


def build_version(folder: Path) -> str | None:
    """The version the build says it is: what the app writes into `desktop-starts`."""
    try:
        text = (folder / "app" / "AirGrabber.cfg").read_text(encoding="utf-8")
    except OSError:
        return None
    found = _APP_VERSION.search(text)
    return found[1] if found else None


def build_edition(folder: Path) -> str | None:
    for jar in sorted((folder / "app").glob("desktop-*.jar")):
        if not _OWN_JAR.match(jar.name):
            continue
        with zipfile.ZipFile(jar) as archive:
            if "edition.txt" in archive.namelist():
                return archive.read("edition.txt").decode("utf-8", errors="replace").strip()
    return None


def pack(folder: Path, version: str, out: Path) -> desktop_app.DesktopRelease:
    if not (folder / EXE).is_file():
        raise Refused(f"There is no {EXE} in the folder.")
    built = build_version(folder)
    if built != version:
        raise Refused(
            f"The build says it is version {built}, not {version}: build it with that packageVersion, "
            "or a version that never gets going isn't noticed."
        )
    edition = build_edition(folder)
    if edition != "airgrabber":
        raise Refused(f"This is the {edition} edition: build without -Pnightwatch.")
    out.mkdir(parents=True, exist_ok=True)
    target = out / f"AirGrabber-desktop-{version}.zip"
    files = sorted(
        (path.relative_to(folder).as_posix(), path) for path in folder.rglob("*") if path.is_file()
    )
    with zipfile.ZipFile(target, "w") as archive:
        for name, path in files:
            if name in LEFT_OUT:
                continue
            entry = zipfile.ZipInfo(name, date_time=_STAMP)
            archive.writestr(entry, path.read_bytes(), compress_type=zipfile.ZIP_DEFLATED, compresslevel=9)
    data = target.read_bytes()
    text = json.dumps(
        {"version": version, "file": target.name, "size": len(data),
         "sha256": hashlib.sha256(data).hexdigest()},
        indent=2,
    )
    release = desktop_app.parse_release(text)  # what the installed copy will read
    if release is None:
        raise Refused("An installed copy wouldn't accept this version number or size.")
    (out / "desktop_release.json").write_text(text + "\n", encoding="utf-8", newline="\n")
    return release


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m tools.desktop_release")
    parser.add_argument("folder", type=Path)
    parser.add_argument("version")
    parser.add_argument("--out", type=Path)
    args = parser.parse_args(argv)
    try:
        release = pack(args.folder, args.version, args.out or args.folder.resolve().parent)
    except Refused as exc:
        print(exc, file=sys.stderr)
        return 1
    print(f"file    {release.file}\nsize    {release.size}\nsha256  {release.sha256}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
