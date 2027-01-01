"""Release or beta: which versions this copy gets (docs/companion/2026-12-31-release-and-beta-contract.md).

One small file of this PC, `<data>/update-channel`: `beta`, or no file (any other word, an unreadable file: release). It is not a
field of `Settings`: `main.py --fetch-update` (AirGrabber runs elsewhere) and install.ps1 (`main.py --update-channel beta`) must be
able to read and write it without opening a database. Never in a backup, a server move or the Docker image (there it is neither read nor
written). Standard library only: main.py runs `run` before the package check.

A beta copy's updater looks at both branches and takes the higher version (app/services/updates.py); a staged update remembers
its branch in `<install>/.update/branch`, so changing to release can drop a downloaded beta that waits to be installed.
Logs give the word only.
"""

from __future__ import annotations

import contextlib
import logging
import os
from pathlib import Path

from app.config import in_image
from app.update_guard import STAGING_DIR, remove_tree

log = logging.getLogger(__name__)

FILE = "update-channel"
BETA = "beta"
RELEASE = "release"
BRANCH_FILE = "branch"  # in <install>/.update: the branch the staged files came from (`main` or `beta`)
BETA_BRANCH = "beta"
MAIN_BRANCH = "main"


def read(data_dir: Path | None) -> str:
    """"beta" or "release". Never raises; the image and a missing folder are release."""
    if data_dir is None or in_image():
        return RELEASE
    try:
        text = (data_dir / FILE).read_bytes().decode("utf-8")
    except (OSError, UnicodeDecodeError):
        return RELEASE
    return BETA if text.strip().lower() == BETA else RELEASE


def is_beta(data_dir: Path | None) -> bool:
    return read(data_dir) == BETA


def write(data_dir: Path, word: str) -> bool:
    """Store the choice: `beta` writes the file (atomically), `release` removes it. False for any other word, in the image,
    or when it can't be done. Never raises."""
    if word not in (BETA, RELEASE) or in_image():
        return False
    target = data_dir / FILE
    try:
        if word == RELEASE:
            if target.is_dir():
                return False
            with contextlib.suppress(FileNotFoundError):
                target.unlink()
            return True
        part = data_dir / (FILE + ".part")
        part.write_text(BETA + "\n", encoding="utf-8")
        os.replace(part, target)
        return True
    except OSError as exc:
        log.warning("The update choice couldn't be stored (%s)", type(exc).__name__)
        return False


def staged_branch(install_dir: Path) -> str:
    """The branch the staged update came from: `beta` only when it says so, else `main` (also for one without a note)."""
    try:
        text = (install_dir / STAGING_DIR / BRANCH_FILE).read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return MAIN_BRANCH
    return BETA_BRANCH if text.strip().lower() == BETA_BRANCH else MAIN_BRANCH


def drop_staged_beta(install_dir: Path) -> bool:
    """Changing to release: a downloaded beta that waits to be installed goes (a staged release stays). True when dropped.
    The caller holds the staging lock when a download could be under way (UpdateService); main.py's command has none to ask."""
    staging = install_dir / STAGING_DIR
    if not staging.is_dir() or staged_branch(install_dir) != BETA_BRANCH:
        return False
    with contextlib.suppress(OSError):
        (staging / "ready").unlink()  # first: a half-removed tree is never applied
    remove_tree(staging)
    log.info("A downloaded beta that waited was dropped")
    return True


def run(data_dir: Path, install_dir: Path, word: str) -> int:
    """`main.py --update-channel beta|release`: store the choice, one line, the exit code (0 stored, 1 not). Never raises."""
    saved = word in (BETA, RELEASE) and write(data_dir, word)
    if saved and word == RELEASE:
        drop_staged_beta(install_dir)
    with contextlib.suppress(OSError, ValueError):  # a pythonw start has no stdout
        print(f"update-channel: {word if saved else 'failed'}", flush=True)
    log.info("Update choice: %s", word if saved else "not stored")
    return 0 if saved else 1
