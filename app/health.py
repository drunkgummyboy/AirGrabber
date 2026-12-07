"""The engine's own health record (the owner, 2026-12-07): numbers only, in memory, and added to a
report only when the user sends one to the developer (report_drop.py's health.json). It goes
nowhere else and is never stored.

What it holds: the process's memory (now, its peak, and a sample every half hour for a day), when
it started and how long the start took, how long each background loop's runs take
(background.py's TASK_NAMES), and the phone routes and outside calls (Plex, TMDB, TVMaze,
Prowlarr) that were slow (over SLOW_S) or failed, with how many there were in all.

Names are fixed words and route patterns (`GET /v1/library/{key}`): never a path, a title, an
address, a value from a request or an error's text. `app_health` is the apps' side of the same
report (contract part 32): only the agreed numbers get through.

`RECORD` is this run's record. Stdlib only.
"""

from __future__ import annotations

import asyncio
import contextlib
import ctypes
import math
import re
import sys
import time
from collections import deque
from collections.abc import Awaitable, Callable, Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from app import BEGAN

SLOW_S = 2.0  # a route or a call that takes longer is counted as slow
SAMPLE_EVERY_S = 1800.0  # the memory, this often
SAMPLES = 48  # a day of them
MAX_KINDS = 200  # names kept per list
_FAILED_STATUSES = frozenset({401, 429})  # beside every 5xx; a 404 is an ordinary answer
_APP_NAMES = ("windows", "android")
# The apps' pages, and how a call of theirs can fail (contract part 32).
_APP_PAGES = (
    "calendar", "tracked", "discover", "movies", "library", "forge", "downloads", "settings", "title",
)  # fmt: skip
_APP_FAILURES = ("timeout", "offline", "refused", "other")
_APP_PAGE_NUMBERS = ("opens", "avg_ms", "max_ms", "slow", "failed")
_TIME = re.compile(r"\d{4}-\d\d-\d\dT\d\d:\d\d(:\d\d(\.\d{1,9})?)?(Z|[+\-]\d\d:\d\d)?")
_VERSION = re.compile(r"[0-9A-Za-z.\-+]{1,32}")
_MB = 1024 * 1024


def _utc_now() -> datetime:
    return datetime.now(UTC)


class _MemoryCounters(ctypes.Structure):
    _fields_ = [
        ("cb", ctypes.c_uint32),
        ("PageFaultCount", ctypes.c_uint32),
        ("PeakWorkingSetSize", ctypes.c_size_t),
        ("WorkingSetSize", ctypes.c_size_t),
        ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
        ("QuotaPagedPoolUsage", ctypes.c_size_t),
        ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
        ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
        ("PagefileUsage", ctypes.c_size_t),
        ("PeakPagefileUsage", ctypes.c_size_t),
    ]


def process_memory() -> tuple[int, int] | None:
    """This process's memory in bytes (now, its peak); None when it can't be told."""
    try:
        if sys.platform == "win32":
            kernel32 = ctypes.WinDLL("kernel32")
            kernel32.GetCurrentProcess.restype = ctypes.c_void_p
            ask = kernel32.K32GetProcessMemoryInfo
            ask.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_uint32]
            counters = _MemoryCounters()
            counters.cb = ctypes.sizeof(counters)
            if not ask(kernel32.GetCurrentProcess(), ctypes.byref(counters), counters.cb):
                return None
            return int(counters.WorkingSetSize), int(counters.PeakWorkingSetSize)
        found: dict[str, int] = {}
        for line in Path("/proc/self/status").read_text(encoding="ascii").splitlines():
            name, _, value = line.partition(":")
            if name in ("VmRSS", "VmHWM"):
                found[name] = int(value.split()[0]) * 1024
        return found["VmRSS"], found["VmHWM"]
    except (OSError, KeyError, ValueError, IndexError, AttributeError):
        return None


class _Calls:
    """One name's calls: all of them, the slow ones, the failed ones, the longest."""

    __slots__ = ("calls", "failed", "max_s", "slow")

    def __init__(self) -> None:
        self.calls = self.slow = self.failed = 0
        self.max_s = 0.0

    def add(self, seconds: float, *, failed: bool) -> None:
        self.calls += 1
        self.slow += seconds > SLOW_S
        self.failed += failed
        self.max_s = max(self.max_s, seconds)

    def as_dict(self) -> dict[str, Any]:
        return {
            "calls": self.calls,
            "slow": self.slow,
            "failed": self.failed,
            "max_s": round(self.max_s, 2),
        }


class _Loop:
    __slots__ = ("failed", "last_s", "max_s", "runs", "total_s")

    def __init__(self) -> None:
        self.runs = self.failed = 0
        self.last_s = self.max_s = self.total_s = 0.0

    def add(self, seconds: float, *, failed: bool) -> None:
        self.runs += 1
        self.failed += failed
        self.last_s = seconds
        self.max_s = max(self.max_s, seconds)
        self.total_s += seconds

    def as_dict(self) -> dict[str, Any]:
        return {
            "runs": self.runs,
            "failed": self.failed,
            "last_s": round(self.last_s, 2),
            "max_s": round(self.max_s, 2),
            "total_s": round(self.total_s, 2),
        }


class Call:
    """One outside call being timed: `status` says how it was answered."""

    failed = False

    def status(self, code: int) -> None:
        self.failed = code >= 500 or code in _FAILED_STATUSES


class Health:
    """`clock`, `now`, `memory`, `began`: for tests (`began` is the clock's value when the
    program started)."""

    def __init__(
        self,
        *,
        clock: Callable[[], float] = time.monotonic,
        now: Callable[[], datetime] = _utc_now,
        memory: Callable[[], tuple[int, int] | None] = process_memory,
        began: float = BEGAN,
    ) -> None:
        self._clock = clock
        self._now = now
        self._memory = memory
        self._began = began
        self._start_s: float | None = None
        self._samples: deque[list[int]] = deque(maxlen=SAMPLES)
        self._loops: dict[str, _Loop] = {}
        self._routes: dict[str, _Calls] = {}
        self._outside: dict[str, _Calls] = {}

    def started(self) -> None:
        """AirGrabber is up (the background work starts now): how long that took, once."""
        if self._start_s is None:
            self._start_s = max(0.0, self._clock() - self._began)

    def sample_memory(self) -> None:
        found = self._memory()
        if found is not None:
            self._samples.append([int(self._clock() - self._began), found[0] // _MB])

    async def run(self, *, sleep: Callable[[float], Awaitable[object]] = asyncio.sleep) -> None:
        """The background loop: a memory sample now and every SAMPLE_EVERY_S."""
        while True:
            self.sample_memory()
            await sleep(SAMPLE_EVERY_S)

    @contextlib.contextmanager
    def loop_run(self, name: str) -> Iterator[None]:
        """Time one run of a background loop; an error is counted and goes on. A run cancelled
        (AirGrabber closes) isn't counted."""
        started = self._clock()
        failed = False
        try:
            yield
        except Exception:
            failed = True
            raise
        except BaseException:
            started = math.nan
            raise
        finally:
            if not math.isnan(started):
                loop = self._loops.get(name) or self._loops.setdefault(name, _Loop())
                loop.add(self._clock() - started, failed=failed)

    def call(self, kind: str) -> contextlib.AbstractContextManager[Call]:
        """Time one call to an outside service (`kind`: a fixed word, never an address)."""
        return self._timed(self._outside, kind)

    def route(self, name: str) -> contextlib.AbstractContextManager[Call]:
        """Time one phone route's answer (`name`: its method and pattern)."""
        return self._timed(self._routes, name)

    @contextlib.contextmanager
    def _timed(self, into: dict[str, _Calls], name: str) -> Iterator[Call]:
        """An exception counts as failed and goes on; a call cancelled isn't counted."""
        started = self._clock()
        call = Call()
        try:
            yield call
        except Exception:
            call.failed = True
            self._add(into, name, self._clock() - started, call)
            raise
        else:
            self._add(into, name, self._clock() - started, call)

    def _add(self, into: dict[str, _Calls], name: str, seconds: float, call: Call) -> None:
        calls = into.get(name)
        if calls is None:
            if len(into) >= MAX_KINDS:
                return
            calls = into[name] = _Calls()
        calls.add(seconds, failed=call.failed)

    def as_dict(self) -> dict[str, Any]:
        """The record as a report holds it."""
        up = max(0.0, self._clock() - self._began)
        memory = self._memory()
        started = self._now() - timedelta(seconds=up)
        return {
            "started": started.isoformat(timespec="seconds"),
            "up_s": int(up),
            "start_s": None if self._start_s is None else round(self._start_s, 2),
            "memory_mb": None if memory is None else memory[0] // _MB,
            "memory_peak_mb": None if memory is None else memory[1] // _MB,
            "memory_samples": list(self._samples),
            "loops": {name: loop.as_dict() for name, loop in sorted(self._loops.items())},
            "routes": _troubled(self._routes),
            "calls": _troubled(self._outside),
        }


def _troubled(found: dict[str, _Calls]) -> dict[str, Any]:
    """Those with a slow or a failed call."""
    return {
        name: calls.as_dict()
        for name, calls in sorted(found.items())
        if calls.slow or calls.failed
    }


def _number(value: Any) -> bool:
    return (
        isinstance(value, (int, float)) and not isinstance(value, bool) and 0 <= value < 1e12
    )  # also refuses NaN


def _entry(sent: Any, numbers: tuple[str, ...], words: dict[str, Callable[[Any], bool]]) -> dict[str, Any]:
    """The fields of one entry that fit: its `numbers`, and each of `words` that its check takes."""
    if not isinstance(sent, dict):
        return {}
    kept = {name: sent[name] for name, fits in words.items() if name in sent and fits(sent[name])}
    kept.update({name: sent[name] for name in numbers if _number(sent.get(name))})
    return kept


def _is_time(value: Any) -> bool:
    return isinstance(value, str) and _TIME.fullmatch(value) is not None


def _is_page(value: Any) -> bool:
    return value in _APP_PAGES


def _is_failure(value: Any) -> bool:
    return value in _APP_FAILURES


def app_health(sent: Any) -> dict[str, Any] | None:
    """The app's own health as it may go into a report: the agreed fields that fit, nothing else
    (times, numbers and fixed words, so nothing of the user's can ride along). None when nothing
    fits."""
    if not isinstance(sent, dict):
        return None
    kept: dict[str, Any] = {}
    if sent.get("app") in _APP_NAMES:
        kept["app"] = sent["app"]
    version = sent.get("version")
    if isinstance(version, str) and _VERSION.fullmatch(version):
        kept["version"] = version
    for name, most, numbers, words, needed in _APP_LISTS:
        listed = sent.get(name)
        if not isinstance(listed, list):
            continue
        entries = [_entry(one, numbers, words) for one in listed[-most:]]
        entries = [one for one in entries if one and all(key in one for key in needed)]
        if entries:
            kept[name] = entries
    pages = sent.get("pages")
    if isinstance(pages, dict):
        found = {
            page: _entry(counts, _APP_PAGE_NUMBERS, {})
            for page, counts in pages.items()
            if page in _APP_PAGES
        }
        found = {page: counts for page, counts in found.items() if counts}
        if found:
            kept["pages"] = found
    return kept or None


# name, how many (the newest), its numbers, its words with their checks, the words it needs
_APP_LISTS: tuple[
    tuple[str, int, tuple[str, ...], dict[str, Callable[[Any], bool]], tuple[str, ...]], ...
] = (
    ("memory", 48, ("working_mb", "heap_mb"), {"at": _is_time}, ()),
    ("starts", 10, ("window_ms", "connected_ms", "first_page_ms"), {"at": _is_time}, ()),
    ("slow", 30, ("ms",), {"at": _is_time, "what": _is_page}, ("what",)),
    ("failures", 30, (), {"at": _is_time, "what": _is_page, "kind": _is_failure}, ("what", "kind")),
)


RECORD = Health()
