"""Who was mentioned in a film's subtitles (docs/companion/2026-12-29-whos-who-contract.md). Pure and stdlib
only: subtitle text in, cues out (`parse_cues`: SRT, WebVTT, ASS / SSA), and cues + a cast's character names
in, the times each character is mentioned out (`find_mentions`).

A mention is a character's name as whole words, folded (accents off, case ignored). A first or last name
alone counts only when it is one person's, starts with a capital in the line, and isn't an everyday word; in
doubt, no mention:

- two people with one first name: that name alone is nobody's (their full names still are);
- an everyday word (Grace, Will, Ben: English and Dutch) alone counts only for a character of that one name,
  and only when it is capitalised in the middle of a sentence ("Thank you, Grace."), never at the start of
  one ("Grace, come here." / "Will you come?"), and never as the first or last name of a longer one;
- a line in capitals shows no capital: only a full name counts there;
- "(voice)" and the like, titles (Dr., Mr.) and parts without a name ("Guard", "Waiter #2", "Man") are left
  out; "Young Curtis" is Curtis; "Neil / Cassidy" is two names of one person;
- a name of one or two letters is never enough alone.

Times are the cue's start in milliseconds; a mention after the viewer's position is listed with its true time
(the apps filter it, so nothing is given away). Logs nothing: no name or line ever leaves this module.
"""

from __future__ import annotations

import re
from collections.abc import Hashable, Sequence
from dataclasses import dataclass
from typing import NamedTuple

from app.text_fold import fold_letters

MOST_MENTIONS = 400  # per person
SHORTEST_ALONE = 3
# Subtitles are other people's files: every pattern below takes time in proportion to the text, and these keep
# one endless line from costing more than a normal one.
MOST_RAW = 8000  # of a cue as written, tags and all
MOST_CUE = 1000  # of its text
MOST_NAME = 200  # of a character's name
_LOOK_BACK = 40  # before a word, for the start of a sentence

# Words that are also first names; English and Dutch, as they are folded.
EVERYDAY = frozenset(
    """
    will grace hope joy faith mark bill rose daisy frank rob pat art june april may august summer autumn
    sky jack page chase hunter ray drew miles cash dawn bishop major king queen prince princess duke earl
    ben wil man kan dan door hoop lief mooi heer van bij mag kim ik me is pen bob guy lane dean case
    patience mercy charity destiny lily violet ivy amber ruby pearl crystal jewel angel honey candy
    sue ward wade rich bruce stone park field lee long young little old good best
    """.split()
)
TITLES = frozenset(
    """dr doctor mr mrs ms miss mister sir lady lord prof professor capt captain sgt sergeant det detective
    officer lt lieutenant col colonel gen general judge father mother sister brother mx madam madame""".split()
)
# What a part is when nothing else names it.
GENERIC = frozenset(
    """guard waiter waitress man woman boy girl cop officer doctor nurse driver bartender student teacher
    soldier reporter customer voice narrator extra stranger clerk receptionist passenger pilot neighbor
    neighbour security agent bystander crowd child kid baby teen teenager husband wife father mother
    reporter anchor host guest victim thug henchman villager townsperson kidnapper policeman policewoman
    paramedic bouncer cashier priest farmer sailor worker employee manager boss""".split()
)
AGES = frozenset(
    "young old older little teen teenage adult additional various unnamed uncredited extra".split()
)

_PAREN = re.compile(r"\([^)]*\)|\[[^\]]*\]")  # on MOST_NAME characters at most
_SPLIT = re.compile(r"\s*(?:/|&|;|\band\b|\bor\b)\s*", re.IGNORECASE)
_WORD = re.compile(r"[^\W\d_]+")
_TAGS = re.compile(r"<[^<>]*>|\{[^{}]*\}")  # no opener inside, so each is looked at once
_SENTENCE_END = re.compile(r"""(?:^|[.!?…:;\-–—])["'“”‘’«»(\[¿¡\-–—\s]*$""")
_STAMP = re.compile(r"(?:(\d{1,3}):)?(\d{1,2}):(\d{2})[.,](\d{1,3})")
_TIMING = re.compile(rf"({_STAMP.pattern})\s*-->\s*{_STAMP.pattern}")


class Cue(NamedTuple):
    at_ms: int
    text: str


@dataclass(frozen=True, slots=True)
class Character:
    """A cast member's part: `key` names the person (their TMDB id), `name` the character as TMDB says."""

    key: Hashable
    name: str


# -- reading subtitles ------------------------------------------------------------------------------


def _ms(hours: str | None, minutes: str, seconds: str, fraction: str) -> int:
    return ((int(hours or 0) * 60 + int(minutes)) * 60 + int(seconds)) * 1000 + int(fraction.ljust(3, "0")[:3])


def _clean(text: str) -> str:
    return " ".join(_TAGS.sub("", text[:MOST_RAW]).replace("\\N", " ").replace("\\n", " ").split())[:MOST_CUE]


def parse_cues(text: str, fmt: str) -> list[Cue]:
    """The cues of a subtitle's text: `fmt` is "srt", "vtt", "ass" or "ssa". Garbage gives none."""
    text = text.removeprefix("\ufeff").replace("\r\n", "\n").replace("\r", "\n")
    if fmt in ("ass", "ssa"):
        return _ass(text)
    cues: list[Cue] = []
    for block in text.split("\n\n"):
        lines = block.strip("\n").split("\n")
        for number, line in enumerate(lines):
            timing = _TIMING.search(line)
            if timing is None:
                continue
            start = _STAMP.match(timing.group(1))
            if start is None:
                continue
            said = _clean(" ".join(lines[number + 1 :]))
            if said:
                cues.append(Cue(_ms(*start.groups()), said))
            break
    return cues


def _ass(text: str) -> list[Cue]:
    cues: list[Cue] = []
    fields = ["layer", "start", "end", "style", "name", "marginl", "marginr", "marginv", "effect", "text"]
    for line in text.split("\n"):
        stripped = line.strip()
        lowered = stripped.lower()
        if lowered.startswith("format:") and "text" in lowered:
            fields = [part.strip().lower() for part in stripped.split(":", 1)[1].split(",")]
        elif lowered.startswith("dialogue:"):
            parts = stripped.split(":", 1)[1].split(",", len(fields) - 1)
            if len(parts) < len(fields) or "start" not in fields or "text" not in fields:
                continue
            start = _STAMP.fullmatch(parts[fields.index("start")].strip())
            said = _clean(parts[fields.index("text")])
            if start is not None and said:
                cues.append(Cue(_ms(*start.groups()), said))
    return cues


# -- characters' names ------------------------------------------------------------------------------


def _names_of(raw: str) -> list[list[str]]:
    """The names a character is called by: each as its folded words, titles, ages and marks left out;
    nothing for a part that has no name."""
    names: list[list[str]] = []
    for alternative in _SPLIT.split(_PAREN.sub(" ", raw[:MOST_NAME])):
        words = [fold_letters(word).casefold() for word in _WORD.findall(alternative)]
        words = [word for word in words if word not in TITLES and word not in AGES]
        if words and all(word in GENERIC for word in words):
            continue
        if words:
            names.append(words)
    return names


@dataclass(slots=True)
class _Names:
    phrases: list[list[str]]  # every full name, as words
    alone: set[str]  # the words that may stand for the person alone


def _roster(characters: Sequence[Character]) -> tuple[dict[Hashable, _Names], dict[str, set[Hashable]]]:
    people: dict[Hashable, _Names] = {}
    owners: dict[str, set[Hashable]] = {}
    for character in characters:
        names = _names_of(character.name)
        if not names:
            continue
        mine = people.setdefault(character.key, _Names([], set()))
        for words in names:
            mine.phrases.append(words)
            for word in words:
                if len(word) >= SHORTEST_ALONE:
                    owners.setdefault(word, set()).add(character.key)
    for key, mine in people.items():
        single = [words[0] for words in mine.phrases if len(words) == 1]
        longer = [word for words in mine.phrases if len(words) > 1 for word in words]
        # A one-name character may be called by it alone, an everyday word too (with a capital in the
        # middle of a sentence); a longer name's parts only when they are no everyday word.
        mine.alone = {w for w in single if len(w) >= SHORTEST_ALONE} | {
            w for w in longer if len(w) >= SHORTEST_ALONE and w not in EVERYDAY
        }
        mine.alone = {w for w in mine.alone if owners.get(w) == {key}}
    return people, owners


# -- finding them -----------------------------------------------------------------------------------


def _words(line: str) -> list[tuple[str, str, int, int]]:
    """(folded, as written, start, end) of each word of the line."""
    found = []
    for match in _WORD.finditer(line):
        word = match.group()
        found.append((fold_letters(word).casefold(), word, match.start(), match.end()))
    return found


def _in_capitals(line: str) -> bool:
    letters = [char for char in line if char.isalpha()]
    return len(letters) >= 2 and all(char.isupper() for char in letters)


def _at_sentence_start(line: str, start: int) -> bool:
    before = line[max(0, start - _LOOK_BACK) : start]
    if start > _LOOK_BACK:
        before = "x" + before  # cut off: its beginning is not the line's
    return _SENTENCE_END.search(before) is not None


def find_mentions(cues: Sequence[Cue], characters: Sequence[Character]) -> dict[Hashable, list[int]]:
    """For each person mentioned, the start times (ms, ascending, each once) of the cues that mention
    them; people nobody mentions are left out."""
    people, _owners = _roster(characters)
    if not people:
        return {}
    found: dict[Hashable, set[int]] = {}
    for cue in cues:
        for key in _mentioned_in(cue.text, people):
            found.setdefault(key, set()).add(cue.at_ms)
    return {key: sorted(times)[:MOST_MENTIONS] for key, times in found.items()}


def _mentioned_in(line: str, people: dict[Hashable, _Names]) -> set[Hashable]:
    words = _words(line)
    if not words:
        return set()
    folded = [word[0] for word in words]
    used = [False] * len(words)
    mentioned: set[Hashable] = set()
    phrases = sorted(
        ((key, phrase) for key, mine in people.items() for phrase in mine.phrases if len(phrase) > 1),
        key=lambda item: -len(item[1]),
    )
    for key, phrase in phrases:  # the longest names first: "John Smith" is not "John"
        size = len(phrase)
        for at in range(len(words) - size + 1):
            if folded[at : at + size] == phrase and not any(used[at : at + size]):
                for place in range(at, at + size):
                    used[place] = True
                mentioned.add(key)
    for at, word in enumerate(words):  # what is left may be a name standing alone
        if used[at]:
            continue
        for key, mine in people.items():
            if word[0] in mine.alone and _alone_counts(line, word, key, people):
                mentioned.add(key)
    return mentioned


def _alone_counts(
    line: str, word: tuple[str, str, int, int], key: Hashable, people: dict[Hashable, _Names]
) -> bool:
    """A name standing alone: unique to the person, capitalised, not in a line of capitals, and an
    everyday word only in the middle of a sentence."""
    folded, written, start, _end = word
    if folded not in people[key].alone or not written[:1].isupper() or _in_capitals(line):
        return False
    return folded not in EVERYDAY or not _at_sentence_start(line, start)
