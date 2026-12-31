"""Which sound a video starts with (docs/companion/2026-12-29-one-question-contract.md, part 2; owner
2026-12-29 "Yes, play English"): a file with English in it plays in English and nothing is asked, a
film made in another language keeps its own sound. `start_audio` is the answer `GET /v1/play/{key}`
carries (`prefer`, `fine`), `starting_sound` the rule every player applies (one shared function per code
base) and `/v1/play/{key}/tracks`' `plays` follows. Pure: languages only, never a title or a path.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from typing import Any

from app.language_codes import base_language

ENGLISH = "en"


def _dedupe(codes: Iterable[str]) -> list[str]:
    return list(dict.fromkeys(code for code in codes if code))


def start_audio(original: str | None, understood: Iterable[str]) -> dict[str, list[str]]:
    """`prefer`: the title's original language, then English (an English or unknown title: English only).
    `fine`: what the person understands, English first (Settings › Subtitles' languages as MediaForge's
    file check has them)."""
    own = base_language(original)
    return {
        "prefer": _dedupe([own, ENGLISH]),
        "fine": _dedupe([ENGLISH, *(base_language(code) for code in understood)]),
    }


def starting_sound(
    audio: Sequence[dict[str, Any]], prefer: Sequence[str], fine: Sequence[str]
) -> str | None:
    """The language to start with, from the file's named sound tracks (language, default), in its order;
    None when it has none. The file's own first sound (the default one, else the first) stays when it is
    in `fine` or is `prefer`'s first; else the first of `prefer` the file has; none of them: its own."""
    if not audio:
        return None
    first = next((one["language"] for one in audio if one.get("default")), audio[0]["language"])
    if first in fine or (prefer and first == prefer[0]):
        return str(first)
    have = {one["language"] for one in audio}
    return next((str(code) for code in prefer if code in have), str(first))
