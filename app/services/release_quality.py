"""The quality words of a release name ("1080p WEB"), for the Downloads page's Found step. Only
words of a fixed list come out, never the name itself (a release's name and group stay on the PC).
Stdlib only, logs nothing."""

from __future__ import annotations

import re

_EDGE = r"(?<![a-z0-9])(?:{})(?![a-z0-9])"


def _words(*alternatives: str) -> re.Pattern[str]:
    return re.compile(_EDGE.format("|".join(alternatives)), re.IGNORECASE)


_PICTURE = (
    (_words("2160p", "4k", "uhd"), "2160p"),
    (_words("1080p"), "1080p"),
    (_words("720p"), "720p"),
    (_words("576p", "480p"), "480p"),
)
_SOURCE = (
    (_words("remux"), "Remux"),
    (_words("blu-?ray", "bdrip", "brrip"), "BluRay"),
    (_words("web-?dl", "web-?rip", "web"), "WEB"),
    (_words("hdtv"), "HDTV"),
    (_words("dvd-?rip", "dvd"), "DVD"),
)


def quality_words(name: str) -> str | None:
    """"Bad.Monkey.S02E03.1080p.WEB.H264-CAKES" -> "1080p WEB"; None when the name says neither
    the picture nor where it comes from."""
    picture = next((word for pattern, word in _PICTURE if pattern.search(name)), None)
    source = next((word for pattern, word in _SOURCE if pattern.search(name)), None)
    found = [word for word in (picture, source) if word is not None]
    return " ".join(found) if found else None
