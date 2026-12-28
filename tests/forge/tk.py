"""Drive Tk and asyncio together in Forge's tests, like the real main loop does (ported from
MediaForge's tests/helpers/tk.py)."""

from __future__ import annotations

import asyncio
import os
import re
import time
import unicodedata
import tkinter as tk
from collections.abc import Callable


async def pump(widget: tk.Misc, seconds: float = 0.2) -> None:
    """Let Tk and the loop run for `seconds`."""
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        widget.update()
        await asyncio.sleep(0.01)


async def pump_until(widget: tk.Misc, condition: Callable[[], object], within: float = 30.0) -> None:
    """Let Tk and the loop run until `condition()` is true; TimeoutError after `within` seconds."""
    deadline = time.monotonic() + within
    while not condition():
        if time.monotonic() > deadline:
            raise TimeoutError("condition not reached")
        widget.update()
        await asyncio.sleep(0.01)


# How much longer a speed check may take on a busy shared computer (GitHub sets CI): what a check
# catches there is a real slowdown, not one busy moment. This PC keeps the strict limit.
SPEED_ROOM = 4.0 if os.environ.get("CI") else 1.0

# A speed check's limit holds on a computer that does `_pace_work` in PACE_REFERENCE_S. This PC
# does Python's work up to twice as slowly while other programs keep it busy (they share its
# clock and its cores; 2026-11-29: 0.016-0.044 s), and Windows' thread clock counts in 15.6 ms
# ticks. So such a check times its part with perf_counter, best of a few tries, each divided by
# `pace()` taken right before it: what is left is the part's own cost, which a busy moment
# doesn't change and a slower piece of code does.
PACE_REFERENCE_S = 0.01
_PACE_WORD = re.compile(r"[^\w\s.-]+")


def _pace_work() -> int:
    """String, regex, dict and sorting work, like building the queue's rows."""
    rows = []
    for i in range(3000):
        name = f"Show{i % 60}.S01E{i // 60 + 1:02d} - Episode {i}"
        clean = _PACE_WORD.sub("", unicodedata.normalize("NFC", name)).strip()
        title = " ".join(word.capitalize() for word in clean.replace(".", " ").split())
        rows.append({"key": i, "title": title, "lower": title.casefold()})
    rows.sort(key=lambda row: str(row["lower"]))
    return len(rows)


def pace(tries: int = 3) -> float:
    """How many times slower than the reference computer this one does Python's work right now
    (1.0 at the least: a faster one keeps the limit as it is)."""
    best = min(_timed(_pace_work) for _ in range(tries))
    return max(1.0, best / PACE_REFERENCE_S)


def _timed(work: Callable[[], object]) -> float:
    start = time.perf_counter()
    work()
    return time.perf_counter() - start


def press(widget: tk.Misc, key: str) -> None:
    """Press `key` (a sequence such as "<Escape>") in `widget`. Tk hands a key only to the
    window with the keyboard focus and drops it while another window has that (another
    program's, or what the rest of a long test run left on screen), so `widget` takes the focus
    first, as the window being typed into has it, with nothing run in between to take it away."""
    widget.focus_force()
    widget.event_generate(key)
