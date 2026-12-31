"""What is in the middle of its work, so a server that retires (`POST /v1/server/retire`, app/services/phone/server_control.py)
never ends in the middle of a move: a Move to… job, a Delete files job, a MediaForge run. One word each, in this order."""

from __future__ import annotations

import logging
from collections.abc import Callable
from typing import Protocol

log = logging.getLogger(__name__)


class _Working(Protocol):
    @property
    def working(self) -> bool: ...


class _Engine(Protocol):
    def busy(self) -> bool: ...


def busy_with(move_to: _Working, delete_files: _Working, engine: Callable[[], _Engine | None]) -> list[str]:
    """["move", "delete", "sort"], those that are under way. Never raises: what can't say is not a reason to stay."""
    found: list[str] = []
    if move_to.working:
        found.append("move")
    if delete_files.working:
        found.append("delete")
    try:
        running = engine()
        if running is not None and running.busy():
            found.append("sort")
    except Exception as exc:
        log.warning("MediaForge's busy state couldn't be read (%s)", type(exc).__name__)
    return found
