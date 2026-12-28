"""The Library page's "Check now" (owner 2026-12-28; contract docs/companion/2026-12-28-library-check-contract.md;
`POST /v1/library/check`, `checking` on `GET /v1/library-page`, hello's `library_check`).

`POST /v1/library/check {"shelf": "downloaded" | "plex" | "all"}` (no shelf = "all"; any paired person: it reads, it
changes nothing a person owns): the folders' check starts now (`FolderLibraryService.check_soon(0)`) when the folders
count, Plex's own check (`PlexService.check`) when Plex is connected, whichever the shelf names. 202
`{"started": true | false}`: false when what was asked is running already or ended less than QUIET_S ago (or was asked
that long ago), the same 202. A shelf with no source there (Plex not connected for "plex", the folders off for
"downloaded", neither for "all") is 409 `no_library`; any other shelf 400.

`checking` (a bool) on the Library page's answer: the shelf the answer is for has a check running ("all": either
part). Every time a check starts or ends the existing page event `library_page` goes out, so a device reads the
page again and sees `checking` flip; nothing new to listen for.

A file turning out to be gone (▶ Play, a play link or the file itself of a folder video: `file_gone`, called by
library.py and play.py only for a copy that answered "not there", never for a folder that didn't answer in time)
asks the folders for a check the same way, so a title whose file was moved or deleted outside AirGrabber catches up;
a folder that doesn't answer keeps its titles (the check itself never forgets a folder it couldn't reach).

Logs: kinds only, never a path, address, title or exception text.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import time
from collections.abc import Callable
from typing import Any, Literal, Protocol

from app.i18n import t
from app.services.phone.server import Handler, Reply, Request, bad_request, error_reply
from app.services.phone.shows_tools import NO_LIBRARY_TEXT

log = logging.getLogger(__name__)

QUIET_S = 15.0  # a check running, asked for or ended this recently isn't started again
SHELVES = ("plex", "downloaded", "all")
Source = Literal["plex", "folders"]
_SOURCES: tuple[Source, ...] = ("plex", "folders")


class PlexChecks(Protocol):
    @property
    def connected(self) -> bool: ...

    @property
    def checking(self) -> bool: ...

    def subscribe(self, listener: Callable[[], None]) -> Callable[[], None]: ...

    async def check(self, *, again: bool = False) -> None: ...


class FolderChecks(Protocol):
    @property
    def status(self) -> Any: ...  # FolderLibraryStatus: `on` and `checking`

    def subscribe(self, listener: Callable[[], None]) -> Callable[[], None]: ...

    def check_soon(self, delay_s: float = 0) -> None: ...


class LibraryCheck:
    def __init__(
        self,
        plex: PlexChecks,
        folders: FolderChecks,
        post: Callable[[], None],
        *,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        """`post`: the `library_page` page event (`Notices.post_library_page`)."""
        self._plex = plex
        self._folders = folders
        self._post = post
        self._clock = clock
        self._was: dict[Source, bool] = {"plex": plex.checking, "folders": bool(folders.status.checking)}
        self._left_at: dict[Source, float] = {}  # when a check last ended or was asked for
        self._tasks: set[asyncio.Task[None]] = set()
        self._unsubscribe = [
            plex.subscribe(self._changed),
            folders.subscribe(self._changed),
        ]

    async def aclose(self) -> None:
        for unsubscribe in self._unsubscribe:
            unsubscribe()
        self._unsubscribe = []
        running = list(self._tasks)
        for task in running:
            task.cancel()
        await asyncio.gather(*running, return_exceptions=True)

    def routes(self) -> dict[tuple[str, str], Handler]:
        return {("POST", "/v1/library/check"): self._ask}

    # -- what is there --------------------------------------------------------------------------

    def _present(self) -> dict[Source, bool]:
        return {"plex": self._plex.connected, "folders": bool(self._folders.status.on)}

    def _running(self, source: Source) -> bool:
        return self._plex.checking if source == "plex" else bool(self._folders.status.checking)

    @staticmethod
    def _sources_of(shelf: str | None) -> tuple[Source, ...]:
        if shelf == "plex":
            return ("plex",)
        if shelf == "downloaded":
            return ("folders",)
        return _SOURCES

    def checking(self, shelf: str | None) -> bool:
        """A check is running for `shelf` ("all" or None: either source there is)."""
        present = self._present()
        return any(present[one] and self._running(one) for one in self._sources_of(shelf))

    # -- asking ---------------------------------------------------------------------------------

    async def _ask(self, request: Request) -> Reply:
        shelf = request.body.get("shelf", "all")
        if not isinstance(shelf, str) or shelf not in SHELVES:
            return bad_request()
        present = self._present()
        sources = [one for one in self._sources_of(shelf) if present[one]]
        if not sources:
            return error_reply(409, "no_library", t(NO_LIBRARY_TEXT))
        started = [one for one in sources if self._start(one)]
        log.info("Library check asked for: %d of %d source(s) started", len(started), len(sources))
        return Reply(202, {"started": bool(started)})

    def file_gone(self) -> None:
        """A folder video's file isn't there although its folder answered: the folders are read again."""
        if self._present()["folders"]:
            self._start("folders")

    def _start(self, source: Source) -> bool:
        """Start `source`'s check unless one is running or was asked or ended in the last QUIET_S."""
        now = self._clock()
        left = self._left_at.get(source)
        if self._running(source) or (left is not None and now - left < QUIET_S):
            return False
        self._left_at[source] = now
        if source == "folders":
            self._folders.check_soon(0)
            return True
        task = asyncio.get_running_loop().create_task(self._check_plex(), name="library-check-plex")
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)
        return True

    async def _check_plex(self) -> None:
        try:
            await self._plex.check()
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # PlexService logged what it knows; here the kind only
            log.info("Library check: Plex's check failed (%s)", type(exc).__name__)

    # -- the page hears it ----------------------------------------------------------------------

    def _changed(self) -> None:
        """A service's status changed: when a check began or ended since the last look, the page is told."""
        flipped = False
        for source in _SOURCES:
            now_running = self._running(source)
            if now_running != self._was[source]:
                if not now_running:
                    self._left_at[source] = self._clock()
                self._was[source] = now_running
                flipped = True
        if flipped:
            with contextlib.suppress(Exception):
                self._post()
