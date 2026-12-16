"""Pack the phone app for a release.

    python -m tools.phone_release BUILD_FOLDER VERSION [--out FOLDER]

BUILD_FOLDER holds the release build's APK and its version.json (`versionCode`, `versionName`, and
`sha256` when there is more than one APK). Writes `AirGrabber-Companion-VERSION.apk` and
`phone_release.json` into FOLDER (default: BUILD_FOLDER). Upload the APK to the `phone-app` GitHub
release, put the json at `app/phone_release.json` of the release (app/services/phone_app.py). A file
the main branch names is never replaced: installed copies check its checksum.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
from pathlib import Path

from app.services import phone_app


class Refused(Exception):
    """This folder can't be the release."""


def pack(folder: Path, version: str, out: Path) -> phone_app.PhoneRelease:
    try:
        described = json.loads((folder / "version.json").read_text(encoding="utf-8-sig"))
        code, name = described.get("versionCode"), described.get("versionName")
        wanted = described.get("sha256")
    except (OSError, ValueError, AttributeError) as exc:
        raise Refused("There is no readable version.json in the folder.") from exc
    if name != version:
        raise Refused(
            f"version.json says {name}, not {version}: a release build of {version} is needed "
            "(never a Nightwatch try)."
        )
    if not (isinstance(code, int) and not isinstance(code, bool) and code > 0):
        raise Refused("version.json holds no versionCode.")
    target = out / f"AirGrabber-Companion-{version}.apk"
    apks = [path for path in folder.glob("*.apk") if path.resolve() != target.resolve()]
    data = [path.read_bytes() for path in sorted(apks)]
    if isinstance(wanted, str):
        data = [one for one in data if hashlib.sha256(one).hexdigest() == wanted.lower()]
    if len(data) != 1:
        raise Refused(
            "The folder needs one APK, or a sha256 in version.json that names one of them."
        )
    apk = data[0]
    if target.exists() and target.read_bytes() != apk:
        raise Refused(
            f"{target.name} is there already with other content: a changed app is a new version."
        )
    text = json.dumps(
        {
            "version_code": code,
            "version_name": version,
            "file": target.name,
            "size": len(apk),
            "sha256": hashlib.sha256(apk).hexdigest(),
        },
        indent=2,
    )
    release = phone_app.parse_release(text)
    if release is None:
        raise Refused("That version or APK can't be named in a release.")
    out.mkdir(parents=True, exist_ok=True)
    target.write_bytes(apk)
    (out / "phone_release.json").write_text(text + "\n", encoding="utf-8", newline="\n")
    return release


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0] if __doc__ else None)
    parser.add_argument("folder", type=Path, help="the release build's APK and version.json")
    parser.add_argument("version", help="the version being released, e.g. 4.1.0")
    parser.add_argument("--out", type=Path, default=None, help="default: the same folder")
    args = parser.parse_args(argv)
    try:
        release = pack(args.folder, args.version, args.out or args.folder)
    except (Refused, OSError) as exc:
        print(exc, file=sys.stderr)
        return 1
    print(f"Wrote {release.file} ({release.size} bytes) and phone_release.json.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
