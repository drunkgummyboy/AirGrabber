"""Which followed titles a headline is about (the news band; pure functions, no I/O).

A name matches only as a whole phrase with the name's own capitals ("The Bear" is not "the bear market",
"Fargo" is not "fargo"). How much more it takes depends on how likely the name is to show up in a
sentence that has nothing to do with the show or film:

- strong: two or more distinctive words ("Stranger Things", "The Last of Us"): the phrase is enough.
- medium: several words of which at most one is distinctive ("The Bear", "Breaking Bad"), or one longer word
  that isn't an everyday one ("Severance"): the phrase plus a TV / film word (series, season, trailer,
  Netflix …) or the show's year or network somewhere in the headline or summary.
- weak: one short or everyday word ("You", "Lost", "Ghosts", "Fargo"): the same, and the name also stands
  in quotes.

Alongside the name, TMDB's original name matches (and the part after a colon when it has three words or
more: "Strange New Worlds"). The worst a wrong guess does is a headline in the wrong band; the worst a missed
guess does is a story not shown.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from functools import lru_cache

from app.models.news import Media, TitleRef

# Words that don't make a title distinctive.
_STOP = frozenset("the a an of and in on to for at with my your our i we it is as or".split())
_COMMON = frozenset(
    """you me us them lost ghosts ghost friends girls girl boys boy house office bear bears dark light fire
    water earth love life death dead blood home family game games last first new old black white red blue
    green gold star stars time day days night man men woman women kids kid one two three four five six seven
    east west north south high low big little good bad bones monk shield doctor doctors city town road
    sea king queen prince princess war peace world land island hotel school class club team crown
    shameless bridge wire pretender resident reservation industry alone survivor yellowstone
    breaking""".split()
)
_CONTEXT = re.compile(
    r"\b(series|season|seasons|episode|episodes|show|shows|film|films|movie|movies|sequel|prequel|spinoff|"
    r"spin-off|premiere|premieres|trailer|teaser|cast|casts|casting|finale|renewed|renews|renewal|canceled|"
    r"cancelled|cancels|streaming|streamer|showrunner|starring|filming|filmed|pilot|reboot|remake|"
    r"miniseries|docuseries|netflix|hbo|hulu|disney\+|peacock|paramount\+|apple tv\+|prime video|amazon|"
    r"fx|amc|showtime|starz|abc|cbs|nbc|bbc|release date|box office|cinemas|theaters|theatres)\b",
    re.IGNORECASE,
)
_WORD = re.compile(r"[^\W_]+(?:['’][^\W_]+)?", re.UNICODE)
_QUOTES_BEFORE = "\"'"
_MEDIUM_SINGLE_WORD = 7  # letters: a longer one-word name that isn't an everyday word counts as medium


@dataclass(frozen=True)
class Followed:
    """A title somebody follows, with the names it goes by."""

    ref: TitleRef
    names: tuple[str, ...]
    year: int | None = None
    network: str | None = None  # a show's channel / service


def straighten(text: str) -> str:
    """Curly quotes to straight ones, no-break spaces to spaces."""
    return (
        text.replace("’", "'").replace("‘", "'").replace("“", '"').replace("”", '"').replace(" ", " ")
    )


def _words(name: str) -> list[str]:
    return _WORD.findall(name)


def strength(name: str) -> str:
    """'strong', 'medium' or 'weak' (see the module docstring)."""
    words = _words(name)
    distinctive = [w for w in words if w.casefold() not in _STOP and w.casefold() not in _COMMON]
    if len(distinctive) >= 2 and len(name) >= 9:
        return "strong"
    if len(words) >= 2 and len(name) >= 7:
        return "medium"
    if len(words) == 1 and len(distinctive) == 1 and len(words[0]) >= _MEDIUM_SINGLE_WORD:
        return "medium"
    return "weak"


def variants(names: Iterable[str]) -> list[str]:
    """The spellings to look for: each name, and a long subtitle on its own."""
    seen: dict[str, None] = {}
    for raw in names:
        name = straighten(raw).strip()
        if not name:
            continue
        seen.setdefault(name)
        for sep in (":", " - "):
            if sep in name:
                tail = name.split(sep, 1)[1].strip()
                if len(_words(tail)) >= 3:
                    seen.setdefault(tail)
    return list(seen)


@lru_cache(maxsize=2048)
def _phrase(name: str) -> re.Pattern[str]:
    parts = [re.escape(part) for part in name.split()]
    return re.compile(r"(?<![\w])" + r"\s+".join(parts) + r"(?![\w])")


def _quoted(text: str, start: int, end: int) -> bool:
    before = text[:start].rstrip()
    after = text[end:].lstrip()
    return bool(before) and before[-1] in _QUOTES_BEFORE and bool(after) and after[0] in _QUOTES_BEFORE


def matches(text: str, followed: Followed) -> bool:
    """Whether `text` (a headline and its summary) is about `followed`."""
    text = straighten(text)
    context: bool | None = None  # worked out when the first name needs it
    for name in variants(followed.names):
        level = strength(name)
        for hit in _phrase(name).finditer(text):
            if level == "strong":
                return True
            if context is None:
                context = bool(_CONTEXT.search(text)) or _mentions(text, followed)
            if not context:
                continue
            if level == "medium" or _quoted(text, hit.start(), hit.end()):
                return True
    return False


def _mentions(text: str, followed: Followed) -> bool:
    if followed.year is not None and re.search(rf"(?<!\d){followed.year}(?!\d)", text):
        return True
    network = straighten(followed.network or "").strip()
    return len(network) >= 3 and re.search(
        r"(?<![\w])" + re.escape(network) + r"(?![\w])", text, re.IGNORECASE
    ) is not None


def about(text: str, titles: Sequence[Followed]) -> tuple[TitleRef, ...]:
    """The followed titles `text` is about, each once, in the order given."""
    found: dict[tuple[Media, int], TitleRef] = {}
    for title in titles:
        if matches(text, title):
            found.setdefault((title.ref.media, title.ref.id), title.ref)
    return tuple(found.values())
