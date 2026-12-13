"""Lighter on battery (app/power.py). No test reads this PC's power: `power._read_status`
is faked everywhere (tests/__init__.py)."""

from __future__ import annotations

import asyncio
import unittest
from unittest.mock import patch

from app import power


class PowerTests(unittest.TestCase):
    def test_tests_are_on_mains_unless_they_say_otherwise(self) -> None:
        self.assertFalse(power.on_battery())

    def test_on_battery_when_windows_says_the_charger_is_out(self) -> None:
        for status, expected in (
            ((0, 1), True),  # no charger, a battery
            ((1, 1), False),  # plugged in
            ((255, 255), False),  # unknown
            ((0, 128), False),  # no battery at all
            (None, False),  # Windows didn't say
        ):
            with (
                patch("sys.platform", "win32"),  # on_battery() is False anywhere else
                patch.object(power, "in_image", return_value=False),
                patch.object(power, "_read_status", lambda status=status: status),
            ):
                self.assertEqual(power.on_battery(), expected, status)

    def test_a_read_that_fails_is_mains(self) -> None:
        def broken() -> tuple[int, int]:
            raise OSError("no")

        with patch.object(power, "_read_status", broken):
            self.assertFalse(power.on_battery())

    def test_never_asked_off_windows_or_in_the_image(self) -> None:
        asked: list[bool] = []

        def read() -> tuple[int, int]:
            asked.append(True)
            return (0, 1)

        with patch.object(power, "_read_status", read):
            with patch("sys.platform", "linux"):
                self.assertFalse(power.on_battery())
            with patch.object(power, "in_image", lambda: True):
                self.assertFalse(power.on_battery())
        self.assertEqual(asked, [])

    def test_light_checks_go_at_half_the_pace_on_battery(self) -> None:
        self.assertEqual(power.pace(60.0), 60.0)
        with patch.object(power, "_read_status", lambda: (0, 1)):
            with patch("sys.platform", "win32"):
                self.assertEqual(power.pace(60.0), 120.0)


class WaitTests(unittest.IsolatedAsyncioTestCase):
    async def test_on_mains_it_does_not_wait(self) -> None:
        async def sleep(seconds: float) -> None:
            raise AssertionError("must not wait")

        await power.wait_for_mains(sleep)

    async def test_it_waits_until_the_charger_is_back(self) -> None:
        state = [(0, 1)]
        waits: list[float] = []

        async def sleep(seconds: float) -> None:
            waits.append(seconds)
            if len(waits) == 3:
                state[0] = (1, 1)

        with patch.object(power, "_read_status", lambda: state[0]):
            with patch("sys.platform", "win32"):
                await asyncio.wait_for(power.wait_for_mains(sleep), 5)

        self.assertEqual(waits, [power.MAINS_LOOK_S] * 3)


if __name__ == "__main__":
    unittest.main()
