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

2026-12-29 (owner: "that is asking two times the same thing"): the person's pick is the answer. The
new download takes the old one's place whatever language it starts in, unless that would be a loss: it
can't be read ("unreadable"), or the old video had English sound and the new one has none
("no_english"); the held download then says why. A new video with English in it is not flagged again.
"""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable, Sequence
from pathlib import Path
from typing import Literal

from app.services.audio_flags import AudioFlags

log = logging.getLogger(__name__)

# How the file check says a video's sound starts: (language when it isn't wanted, English is there);
# None when the video can't be read.
Sound = Callable[[Path], Awaitable[tuple[str | None, bool] | None]]

# What `wanted` says: True (take the place by itself), False (no, nothing to say: nobody picked it) or
# the reason word of a no for a download the person did pick (app/forge/core/auto.py's SwapAnswer).
Wanted = bool | Literal["unreadable", "no_english"]


class EnglishSwap:
    def __init__(self, flags: AudioFlags, sound: Sound) -> None:
        self._flags = flags
        self._sound = sound

    async def wanted(self, download: Path, copies: Sequence[Path]) -> Wanted:
        """Should `download` take the place of the library files `copies`?"""
        asked = [key for key in map(self._flags.key, copies) if self._flags.swap_asked(key)]
        if not asked:
            return False
        heard = await self._sound(download)
        reason: Literal["unreadable", "no_english"] | None = None
        if heard is None:
            reason = "unreadable"
        elif not heard[1] and any((flag := self._flags.of(key)) is not None and flag.english for key in asked):
            reason = "no_english"
        if reason is not None:
            for key in asked:
                self._flags.cancel_swap(key)
            log.info(
                "A replacement was left alone: %s",
                "its sound can't be read" if reason == "unreadable" else "it has no English sound, the old one has",
            )
            return reason
        log.info("A replacement may take a video's place by itself")
        return True

    def replaced(self, copies: Sequence[Path]) -> None:
        """MediaForge moved these library files aside: they are not flagged videos any more."""
        gone = sum(self._flags.replaced(self._flags.key(copy)) for copy in copies)
        log.info("Replaced %d video(s) that started in another language", gone)
