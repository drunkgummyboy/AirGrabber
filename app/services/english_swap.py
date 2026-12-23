"""A replacement that takes the place of a video in another language by itself (owner's OK
2026-12-21: "Yes, replace it").

"Choose another…" on a card whose video starts in another language marks that video
(`AudioFlags.ask_swap`). When MediaForge then holds the new download as "Already in the library"
(app/forge/core/auto.py's `SwapLike`), `wanted` says yes only if one of the library files holding
its name carries that mark and the new file's own sound doesn't start in another language too (read
now, with the video tools' ffprobe through `sound`). Anything else, a file that can't be read
included, says no: the download waits as before, the old card stays flagged, and the mark is used
up (one try per tap). `replaced` forgets the old video's flag once MediaForge moved it aside (the
journaled "Use this one instead" run, so Undo brings it back). Logs give kinds only, never a path,
a name or a language.
"""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable, Sequence
from pathlib import Path

from app.services.audio_flags import AudioFlags

log = logging.getLogger(__name__)

# How the file check says a video's sound starts: (language when it isn't wanted, English is there);
# None when the video can't be read.
Sound = Callable[[Path], Awaitable[tuple[str | None, bool] | None]]


class EnglishSwap:
    def __init__(self, flags: AudioFlags, sound: Sound) -> None:
        self._flags = flags
        self._sound = sound

    async def wanted(self, download: Path, copies: Sequence[Path]) -> bool:
        """Should `download` take the place of the library files `copies`?"""
        asked = [key for key in map(self._flags.key, copies) if self._flags.swap_asked(key)]
        if not asked:
            return False
        heard = await self._sound(download)
        if heard is None or heard[0] is not None:
            for key in asked:
                self._flags.cancel_swap(key)
            log.info(
                "A replacement was left alone: %s",
                "its sound can't be read" if heard is None else "it starts in another language too",
            )
            return False
        log.info("A replacement may take a video's place by itself")
        return True

    def replaced(self, copies: Sequence[Path]) -> None:
        """MediaForge moved these library files aside: they are not flagged videos any more."""
        gone = sum(self._flags.forget(self._flags.key(copy)) for copy in copies)
        log.info("Replaced %d video(s) that started in another language", gone)
