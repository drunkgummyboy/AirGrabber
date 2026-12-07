"""The engine's own health record (app/health.py): numbers only, in memory, added to a
report sent to the developer. Fake clocks and memory throughout."""

from __future__ import annotations

import asyncio
import json
import unittest
from datetime import UTC, datetime
from typing import Any

from app.health import (
    MAX_KINDS,
    SAMPLES,
    SLOW_S,
    Health,
    app_health,
    process_memory,
)

NOW = datetime(2026, 12, 7, 12, 0, tzinfo=UTC)


class Clock:
    def __init__(self) -> None:
        self.at = 100.0

    def __call__(self) -> float:
        return self.at


class HealthCase(unittest.TestCase):
    def setUp(self) -> None:
        self.clock = Clock()
        self.memory: tuple[int, int] | None = (150 * 1024**2, 200 * 1024**2)
        self.health = Health(
            clock=self.clock, now=lambda: NOW, memory=lambda: self.memory, began=90.0
        )


class StartTests(HealthCase):
    def test_how_long_the_start_took_and_how_long_it_has_run(self) -> None:
        self.clock.at = 93.5
        self.health.started()
        self.clock.at = 690.0
        self.health.started()  # only the first counts

        record = self.health.as_dict()

        self.assertEqual(record["start_s"], 3.5)
        self.assertEqual(record["up_s"], 600)
        self.assertEqual(record["started"], "2026-12-07T11:50:00+00:00")

    def test_memory_now_and_its_peak_in_mb(self) -> None:
        record = self.health.as_dict()

        self.assertEqual((record["memory_mb"], record["memory_peak_mb"]), (150, 200))

    def test_memory_nobody_can_say_is_left_empty(self) -> None:
        self.memory = None

        record = self.health.as_dict()

        self.assertIsNone(record["memory_mb"])
        self.assertIsNone(record["memory_peak_mb"])

    def test_the_memory_samples_keep_the_newest(self) -> None:
        for number in range(SAMPLES + 3):
            self.clock.at = 90.0 + number
            self.health.sample_memory()

        samples = self.health.as_dict()["memory_samples"]

        self.assertEqual(len(samples), SAMPLES)
        self.assertEqual(samples[0], [3, 150])
        self.assertEqual(samples[-1], [SAMPLES + 2, 150])


class LoopTests(HealthCase):
    def test_a_loops_runs_are_counted_with_their_times(self) -> None:
        for took in (1.0, 4.0):
            with self.health.loop_run("plex"):
                self.clock.at += took

        self.assertEqual(
            self.health.as_dict()["loops"]["plex"],
            {"runs": 2, "failed": 0, "last_s": 4.0, "max_s": 4.0, "total_s": 5.0},
        )

    def test_a_failed_run_is_counted_and_the_error_goes_on(self) -> None:
        with self.assertRaises(ValueError):
            with self.health.loop_run("plex"):
                raise ValueError("C:\\Users\\someone\\secret title")

        record = self.health.as_dict()

        self.assertEqual(record["loops"]["plex"]["failed"], 1)
        self.assertNotIn("secret", json.dumps(record))

    def test_a_cancelled_run_is_not_a_run(self) -> None:
        with self.assertRaises(asyncio.CancelledError):
            with self.health.loop_run("plex"):
                raise asyncio.CancelledError

        self.assertEqual(self.health.as_dict()["loops"], {})


class CallTests(HealthCase):
    def test_only_slow_or_failed_kinds_are_listed(self) -> None:
        with self.health.call("tmdb") as call:
            self.clock.at += 0.2
            call.status(200)
        with self.health.call("plex") as call:
            self.clock.at += SLOW_S + 1
            call.status(200)

        record = self.health.as_dict()

        self.assertEqual(list(record["calls"]), ["plex"])
        self.assertEqual(
            record["calls"]["plex"], {"calls": 1, "slow": 1, "failed": 0, "max_s": 3.0}
        )

    def test_what_counts_as_failed(self) -> None:
        for status in (200, 404, 401, 429, 503):
            with self.health.call("tmdb") as call:
                call.status(status)
        with self.assertRaises(OSError):
            with self.health.call("tmdb"):
                raise OSError("no answer")

        self.assertEqual(self.health.as_dict()["calls"]["tmdb"]["failed"], 4)
        self.assertEqual(self.health.as_dict()["calls"]["tmdb"]["calls"], 6)

    def test_a_route_is_counted_by_its_pattern(self) -> None:
        for name, took in (
            ("GET /v1/library/{key}", 0.1),
            ("GET /v1/library/{key}", 2.5),
            ("GET /v1/hello", 0.1),
        ):
            with self.health.route(name):
                self.clock.at += took

        self.assertEqual(
            self.health.as_dict()["routes"],
            {"GET /v1/library/{key}": {"calls": 2, "slow": 1, "failed": 0, "max_s": 2.5}},
        )

    def test_the_number_of_kinds_is_bounded(self) -> None:
        for number in range(MAX_KINDS + 10):
            with self.health.route(f"GET /v1/{number}"):
                self.clock.at += 3.0

        self.assertEqual(len(self.health.as_dict()["routes"]), MAX_KINDS)

    def test_the_record_is_json(self) -> None:
        self.health.started()
        self.health.sample_memory()

        self.assertIsInstance(json.dumps(self.health.as_dict()), str)


class RunTests(unittest.IsolatedAsyncioTestCase):
    async def test_the_loop_samples_the_memory_now_and_then(self) -> None:
        health = Health(memory=lambda: (1024**2, 1024**2))
        waits: list[float] = []

        async def sleep(seconds: float) -> None:
            waits.append(seconds)
            if len(waits) == 3:
                raise asyncio.CancelledError

        with self.assertRaises(asyncio.CancelledError):
            await health.run(sleep=sleep)

        self.assertEqual(len(health.as_dict()["memory_samples"]), 3)


class MemoryReadTests(unittest.TestCase):
    def test_this_process_has_some_memory(self) -> None:
        found = process_memory()

        self.assertIsNotNone(found)
        assert found is not None
        current, peak = found
        self.assertGreater(current, 1024**2)
        self.assertGreaterEqual(peak, current // 2)


class AppHealthTests(unittest.TestCase):
    SENT: dict[str, Any] = {
        "app": "windows",
        "version": "42",
        "memory": [{"at": "2026-12-07T10:00:00Z", "working_mb": 410, "heap_mb": 60}],
        "starts": [
            {"at": "2026-12-07T09:00:00+01:00", "window_ms": 1800, "connected_ms": 2100, "first_page_ms": 2600}
        ],
        "pages": {"calendar": {"opens": 12, "avg_ms": 240, "max_ms": 900, "slow": 1, "failed": 0}},
        "slow": [{"at": "2026-12-07T10:00:00.250Z", "what": "library", "ms": 2600}],
        "failures": [{"at": "2026-12-07T10:00:00Z", "what": "library", "kind": "timeout"}],
    }

    def test_the_agreed_fields_are_kept(self) -> None:
        self.assertEqual(app_health(self.SENT), self.SENT)

    def test_anything_else_is_dropped(self) -> None:
        sent = {
            "app": "C:\\Users\\someone",
            "version": "42 (my film)",
            "title": "A private title",
            "memory": [{"at": "yesterday", "working_mb": True, "heap_mb": -1}, "words"],
            "starts": [{"at": "2026-12-07T10:00:00Z", "note": "words", "window_ms": float("nan")}],
            "pages": {
                "calendar": {"opens": 1, "note": "words", "max_ms": "slow"},
                "A private title": {"opens": 1},
                "dune": {"opens": 1},
            },
            "slow": [{"what": "A private title", "ms": 5}, {"what": "library", "ms": 5}],
            "failures": [
                {"what": "library", "kind": "the file D:/x is gone"},
                {"what": "movies", "kind": "offline", "at": "2026-12-07T10:00:00Z secret"},
            ],
        }

        self.assertEqual(
            app_health(sent),
            {
                "starts": [{"at": "2026-12-07T10:00:00Z"}],
                "pages": {"calendar": {"opens": 1}},
                "slow": [{"what": "library", "ms": 5}],
                "failures": [{"what": "movies", "kind": "offline"}],
            },
        )

    def test_nothing_that_fits_is_nothing(self) -> None:
        cases: tuple[object, ...] = (None, "text", 3, [], {}, {"pages": [], "memory": {}})
        for sent in cases:
            self.assertIsNone(app_health(sent), sent)

    def test_each_list_keeps_its_newest(self) -> None:
        sent = {
            "memory": [{"working_mb": number} for number in range(60)],
            "starts": [{"window_ms": number} for number in range(20)],
            "slow": [{"what": "title", "ms": number} for number in range(40)],
        }

        kept = app_health(sent)

        assert kept is not None
        self.assertEqual([len(kept[name]) for name in ("memory", "starts", "slow")], [48, 10, 30])
        self.assertEqual(kept["memory"][-1], {"working_mb": 59})


if __name__ == "__main__":
    unittest.main()
