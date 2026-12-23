"""The host without Beam: no VLC engine (no VLC, a 32-bit one, or no python-vlc in this Python), so a ▶ Play opens
the video in VLC / Windows' own player instead (fallback.py) and says why. Before 2026-12-22 the host ended with one
status line and the next ▶ Play started it all over again, each time with the same line (a friend pressed ▶ Play
and "nothing opened").

It asks the server for the video as the real host does (`GET /v1/play/{key}`, the same problems in the same words),
takes the path only when it is there from this PC, and opens nothing else: a link is never opened. It keeps no place
and reports no progress (that needs Beam's window). The `problem` line carries `why` (`no_engine_` and why: the
engine's word, `no_vlc` / `not_64bit` / `no_binding`) for the desktop app's own log. Logs: kinds only.
"""

from __future__ import annotations

import asyncio
import logging
import os
from collections.abc import Callable
from typing import Any

from app.i18n import N_, t
from app.identity import PLAYER_NAME
from app.player_host.client import PlayApi, ServerProblem
from app.player_host.fallback import Opened, open_elsewhere
from app.player_host.host import PATH_TIMEOUT_S, PLEX_AWAY_TEXT, Emit, problem_text

log = logging.getLogger(__name__)

NO_ENGINE_TEXT = N_("{player} needs VLC installed (64-bit).")  # {player}: PLAYER_NAME, "Beam"
NO_ENGINE_VLC_TEXT = N_("{player} needs VLC installed (64-bit), so this opens in VLC.")
NO_ENGINE_WINDOWS_TEXT = N_("{player} needs VLC installed (64-bit), so this opens in your video player.")
NO_ENGINE_OPENED: dict[str, str] = {"vlc": NO_ENGINE_VLC_TEXT, "windows": NO_ENGINE_WINDOWS_TEXT}
NOT_ON_THIS_PC_TEXT = N_("{player} needs VLC installed (64-bit), and this video isn't on this PC to open another way.")


class PlainHost:
    """What `StandaloneHost` is to the run loop, without a window: `play`, `close`, `aclose`, `settled`, `idle`."""

    def __init__(
        self,
        server: PlayApi,
        why: str,
        *,
        emit: Emit,
        opener: Callable[[str], Opened] = open_elsewhere,
        is_file: Callable[[str], bool] = os.path.isfile,
    ) -> None:
        """`why`: the engine's word (`vlc_lookup.engine_problem`: no_vlc / not_64bit / no_binding)."""
        self._server = server
        self._why = why or "no_vlc"
        self._emit = emit
        self._opener = opener
        self._is_file = is_file
        self._tasks: set[asyncio.Task[Any]] = set()
        self.idle = asyncio.Event()  # never set: the host ends when the desktop app does

    def play(self, key: str, *, ask_resume: bool = True, play_in: str = "") -> None:
        task = asyncio.get_running_loop().create_task(self._play(key), name="plain play")
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    def close(self) -> None:
        """No window to close."""

    async def aclose(self) -> None:
        for task in list(self._tasks):
            task.cancel()

    async def settled(self) -> None:
        if self._tasks:
            await asyncio.gather(*self._tasks, return_exceptions=True)

    def _problem(self, text: str, kind: str) -> None:
        self._emit("problem", text=text, why=kind)

    async def _play(self, key: str) -> None:
        try:
            info = await self._server.play(key)
        except ServerProblem as problem:
            log.info("Player: AirGrabber gave no video (%s)", problem.kind)
            text = t(PLEX_AWAY_TEXT) if problem.kind == "plex_unreachable" else problem_text(problem)
            self._problem(text, problem.kind)
            return
        path = info.path
        there = False
        if path:
            try:
                there = await asyncio.wait_for(asyncio.to_thread(self._is_file, path), PATH_TIMEOUT_S)
            except (TimeoutError, OSError):
                there = False
        if not there:
            log.info("Player: no file on this PC to open without Beam (%s)", self._why)
            self._problem(t(NOT_ON_THIS_PC_TEXT, player=PLAYER_NAME), f"no_engine_{self._why}")
            return
        assert path is not None
        try:
            opened = await asyncio.to_thread(self._opener, path)
        except OSError as exc:
            log.warning("Player: the video couldn't open without Beam either (%s, %s)", self._why, type(exc).__name__)
            self._problem(t(NO_ENGINE_TEXT, player=PLAYER_NAME), f"no_engine_{self._why}")
            return
        log.info("Player: no VLC engine (%s): the video opened in %s", self._why, opened)
        self._problem(t(NO_ENGINE_OPENED[opened], player=PLAYER_NAME), f"no_engine_{self._why}")
        self._emit("playing", key=info.key)

