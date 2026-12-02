"""Make the developer's key pair for the report drop (app/services/report_drop.py).

    python -m tools.report_key [--data DIR] [--force]

Writes the PRIVATE key to <data>/report-key.private (the data folder AirGrabber uses here,
AIRGRABBER_DATA_DIR respected; only this user may read it where the system allows) and prints the
PUBLIC key, to put into report_drop.py's PUBLIC_KEY. With the private key there, AirGrabber on this
PC picks up and opens the reports friends send. An existing key is never replaced without --force
(reports sealed to it could no longer be opened). The private key is never printed or logged.
"""

from __future__ import annotations

import argparse
import base64
import os
import sys
from pathlib import Path

from app.config import AppPaths
from app.services.report_drop import KEY_FILE


def make_pair() -> tuple[bytes, bytes]:
    """(private, public), 32 raw bytes each."""
    from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey
    from cryptography.hazmat.primitives.serialization import (
        Encoding,
        NoEncryption,
        PrivateFormat,
        PublicFormat,
    )

    key = X25519PrivateKey.generate()
    private = key.private_bytes(Encoding.Raw, PrivateFormat.Raw, NoEncryption())
    public = key.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw)
    return private, public


def write_private(path: Path, private: bytes) -> None:
    """The private key as base64, readable by this user only where the system allows."""
    path.parent.mkdir(parents=True, exist_ok=True)
    flags = os.O_WRONLY | os.O_CREAT | os.O_TRUNC | getattr(os, "O_BINARY", 0)
    handle = os.open(path, flags, 0o600)
    with os.fdopen(handle, "wb") as out:
        out.write(base64.b64encode(private) + b"\n")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Make the report drop's key pair.")
    parser.add_argument("--data", type=Path, default=None, help="AirGrabber's data folder")
    parser.add_argument("--force", action="store_true", help="replace an existing key")
    args = parser.parse_args(argv)
    root = args.data if args.data is not None else AppPaths.default().root
    path = root / KEY_FILE
    if path.exists() and not args.force:
        print(f"A key is there already ({path}). Use --force to replace it.", file=sys.stderr)
        return 1
    private, public = make_pair()
    write_private(path, private)
    print(f"Private key written to {path}")
    print("Public key, for report_drop.py's PUBLIC_KEY:")
    print(base64.b64encode(public).decode("ascii"))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
