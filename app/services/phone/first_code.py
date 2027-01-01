"""The first code from the setup (`AIRGRABBER_FIRST_CODE`, the Docker image only; docs/companion/2026-12-31-one-windows-app-contract.md
§5): what the person typed into the NAS's setup becomes the first device's lasting invite, so the Windows app pairs a
fresh server without a file to read.

The value is checked as `invites.first_code` does (at least 80 bits of the invites' alphabet); one that isn't one is as
absent, and never said. It works while no device has paired, and once a device has, never again: `<data>/first-code.spent`
holds the SHA-256 (hex, one per line) of each code that was used up, written *before* the device is added, so a restart
after a pairing, or the removal of that device, can't bring a code back that has been in the setup's text all along. Never
a code in a log, a file or an answer."""

from __future__ import annotations

import hashlib
import os
from pathlib import Path

from app.services.phone.invites import first_code

ENV = "AIRGRABBER_FIRST_CODE"
SPENT_FILE = "first-code.spent"


def from_setup() -> str | None:
    """The setup's first code, normalised, or None (not given, or not a first code)."""
    return first_code(os.environ.get(ENV))


def digest(code: str) -> str:
    return hashlib.sha256(code.encode()).hexdigest()


def is_spent(data_dir: Path, code: str) -> bool:
    """Whether this code was used up before. A note that exists but can't be read counts as spent: a code that can't be
    checked is never armed."""
    try:
        text = (data_dir / SPENT_FILE).read_text(encoding="utf-8")
    except FileNotFoundError:
        return False
    except OSError:
        return True
    return digest(code) in text.split()


def spend(data_dir: Path, code: str) -> None:
    """Writes the note (raises OSError when it can't): one more line, the others kept."""
    target = data_dir / SPENT_FILE
    try:
        known = target.read_text(encoding="utf-8").split()
    except FileNotFoundError:
        known = []
    mine = digest(code)
    if mine in known:
        return
    part = target.with_name(SPENT_FILE + ".part")
    part.write_text("".join(f"{line}\n" for line in [*known, mine]), encoding="utf-8")
    os.replace(part, target)
