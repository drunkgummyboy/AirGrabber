"""What is being played on this PC or by a device right now, as the players say it (owner 2026-12-28, "Move to …":
a file that is playing is never moved from under the player).

Beam (the PC's standalone player), a phone's player and a TV report to `POST /v1/play/{key}/progress` with a
state ("playing", "paused", "stopped"), every few seconds while they run, and ask `GET /v1/play/{key}` when they
start. This keeps, in memory only, which video keys (`plex:<ratingKey>` or playing.py's item,
`movie:<tmdb>` / `episode:<tmdb>:<s>:<e>`) have been heard like that lately:

- "playing" (or a start): for PLAYING_FOR_S (the players report every few seconds; a player that went away
  without saying so stops counting this soon);
- "paused": for PAUSED_FOR_S (a paused player reports once, and holds its file open meanwhile);
- "stopped": no longer.

Nothing is stored and nothing is logged: a key names a title.
"""

from __future__ import annotations

import time
from collections.abc import Callable, Collection

PLAYING_FOR_S = 90.0
PAUSED_FOR_S = 600.0


class PlayingNow:
    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        self._clock = clock
        self._until: dict[str, float] = {}

    def started(self, key: str) -> None:
        """A player asked for this video (`GET /v1/play/{key}`): it is about to play."""
        self.heard(key, "playing")

    def heard(self, key: str, state: str) -> None:
        """A player's report: `state` "playing", "paused" or "stopped" (anything else is ignored)."""
        if state == "stopped":
            self._until.pop(key, None)
        elif state in ("playing", "paused"):
            self._until[key] = self._clock() + (PAUSED_FOR_S if state == "paused" else PLAYING_FOR_S)

    def keys(self) -> frozenset[str]:
        """The keys playing or paused now."""
        now = self._clock()
        self._until = {key: until for key, until in self._until.items() if until > now}
        return frozenset(self._until)

    def playing(self, keys: Collection[str]) -> bool:
        """One of `keys` is being played (or is paused in a player) now."""
        return not self.keys().isdisjoint(keys)
