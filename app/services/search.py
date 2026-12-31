"""Torrent search: queries, relevance and settings filters, de-duplication, concurrent search.

`TorrentSearchService.search` runs every usable indexer at once and yields a `SearchUpdate`
snapshot whenever one of them finishes, so the UI can show results while slower sources are
still working. The pure functions below are the building blocks and are used on their own too.

Release titles are compared in a normalized form: accents folded, apostrophes dropped, case
folded and every run of other non-alphanumeric characters (dots, dashes, brackets...) turned
into one space, so "Grey's.Anatomy.S02E01" reads "greys anatomy s02e01".

Log hygiene: indexer download links may embed an API key, so nothing here logs a release or a
URL; failures are logged by indexer label and IndexerError text only.
"""

from __future__ import annotations

import asyncio
import functools
import logging
import math
import re
import time
import unicodedata
from collections.abc import AsyncGenerator, Callable, Iterable, Sequence
from dataclasses import dataclass
from typing import Any, Protocol
from urllib.parse import urlsplit

from app.i18n import N_, t
from app.indexers import (
    BaseIndexer,
    EztvIndexer,
    IndexerError,
    IndexerUnavailable,
    ProwlarrIndexer,
)
from app.indexers.base import text_queries
from app.models import (
    IndexerState,
    IndexerStatus,
    Movie,
    MovieDetails,
    QualityProfile,
    Resolution,
    SearchKind,
    SearchRequest,
    SearchUpdate,
    Settings,
    Show,
    TorrentRelease,
)
from app.services.settings import SettingsService
from app.text_fold import fold_special

log = logging.getLogger(__name__)

QUALITY_KEYS = ("2160p", "1080p", "720p", "480p", "x265", "any")
# Not one of the panel's usual chips: 1080p and 4K together, for a Library film's ⬆ Upgrade
# (the release panel shows it as an extra first chip only when opened on it).
UPGRADE_KEY = "1080p+"

_STOPWORDS = frozenset({"the", "a", "an", "of", "and", "&"})
_APOSTROPHES = re.compile(r"['’`´]")
_SEPARATORS = re.compile(r"[\W_]+")
_PUNCTUATION = re.compile(r"[^\w\s]|_")
# Any TV episode marker: "S01E02", "S1 E2", "1x02" (but not "5.1x264": an audio and a codec tag).
_ANY_EPISODE = re.compile(
    r"(?<!\w)(?:s\d{1,2}\s*e\d{1,3}|\d{1,2}x(?!26[45](?!\d))\d{2,3})(?!\d)"
)
# Where a show's name ends in a release title: the first season/episode marker or "complete".
_SERIES_END = re.compile(
    r"(?<!\w)(?:s\d{1,3}(?:\s*e\d{1,4})?(?!\d)|\d{1,2}x(?!26[45](?!\d))\d{2,3}(?!\d)"
    r"|season\s*\d{1,3}(?!\d)|complete(?!\w))"
)
_YEAR = re.compile(r"(?:19|20)\d\d")
# Where a release's name ends when it has no year: its first quality / source / codec tag.
_TAG_WORD = re.compile(
    r"\d{3,4}[pi]|4k|uhd|bluray|brrip|bdrip|webrip|web|webdl|hdrip|dvdrip|hdtv|x26[45]|h26[45]"
    r"|hevc|avc|remux|hdcam|hdts|cam|dvdscr|proper|repack"
)
# One release naming a show twice ("Ghosts / Призраки S01E02"): the alternative names' separators.
_ALTERNATE_NAMES = re.compile(r"\s*[/|]\s*|\s+aka\s+", re.IGNORECASE)
# What the countries of a show are called in a release name ("The.Office.US", "…UK", "…USA").
_COUNTRY_TAGS = {"gb": ("uk",), "uk": ("gb",), "us": ("usa",), "usa": ("us",)}
# What may come before a film's name in a release title: bracketed tags ("[YTS.MX]") and a site
# ("www.Torrenting.com - "), each followed by separators.
_LEADING_TAG = re.compile(r"^\s*[\[({][^\])}]*[\])}][\s\-–:._]*")
_LEADING_SITE = re.compile(
    r"^\s*(?:www\.[\w-]+(?:\.[\w-]+)*|[\w-]+\.(?:com|org|net|mx|cc|ws|info|io))(?![\w-])"
    r"[\s\-–:._]*",
    re.IGNORECASE,
)
# The release group: what follows the last '-' up to a space, bracket, parenthesis or dot.
_GROUP = re.compile(r"[^\s\[\](){}.]+")
# What follows a '-' without being a group: "WEB-DL", "BluRay-Rip", "x264", "1080p", a number.
_NOT_A_GROUP = re.compile(
    r"\d+|dl|rip|ray|web|\d{3,4}p|[xh]\.?26[45]|hevc|avc|xvid|av1", re.IGNORECASE
)
_RESOLUTION_KEYS = {
    "2160p": Resolution.UHD,
    "1080p": Resolution.FULL_HD,
    "720p": Resolution.HD,
    "480p": Resolution.SD,
}
_PROFILE_KEYS = {
    QualityProfile.ANY: "any",
    QualityProfile.HD: "720p",
    QualityProfile.FULL_HD: "1080p",
    QualityProfile.UHD: "2160p",
    QualityProfile.HEVC: "x265",
}
_UNAVAILABLE = N_("not available for this search")  # through t(), as the other reasons
_RESTING = N_("resting after failing, back in {minutes} min")

# An indexer that failed (gave up after its retries, or timed out) REST_AFTER_FAILURES times in a
# row sits the searches out for INDEXER_REST_S seconds: one that is down slowed every search.
INDEXER_REST_S = 900.0
REST_AFTER_FAILURES = 2

# A search's last update waits at most this long for the names that prove a release with extra
# words in its name is the same show (`_Proof`): the search itself never waits for them.
NAMES_WAIT_S = 3.0


# --- queries ----------------------------------------------------------------------------------


def build_queries(
    kind: SearchKind,
    title: str,
    *,
    year: int | None = None,
    season: int | None = None,
    episode: int | None = None,
) -> tuple[str, ...]:
    """Free-text indexer queries, best first, without repeats (as the 1.x app built them).

    `clean` is the title with everything but letters, digits and spaces removed
    ("Marvel's Agents of S.H.I.E.L.D." -> "Marvels Agents of SHIELD"). Raises ValueError when an
    episode search lacks its season or episode, or a season search its season.
    """
    title = " ".join(title.split())
    if not title:
        return ()
    clean = " ".join(_PUNCTUATION.sub("", title).split())
    names = [title, clean] if clean else [title]
    queries: list[str] = []
    if kind is SearchKind.MOVIE:
        if year is not None:
            queries += [f"{name} {year}" for name in names]
        queries += names
    elif kind is SearchKind.EPISODE:
        if season is None or episode is None:
            raise ValueError("an episode search needs a season and an episode")
        code = f"S{season:02d}E{episode:02d}"
        queries.append(f"{title} {code}")
        if year is not None:
            queries.append(f"{title} {year} {code}")
        if clean:
            queries.append(f"{clean} {code}")
    else:
        if season is None:
            raise ValueError("a season search needs a season")
        code = f"S{season:02d}"
        queries += [f"{title} {code}", f"{title} Season {season}", f"{title} {code} Complete"]
        if year is not None:
            queries += [f"{title} {year} {code}", f"{title} {year} Season {season}"]
        if clean:
            queries += [f"{clean} {code}", f"{clean} Season {season}"]
    return tuple(dict.fromkeys(queries))


# --- relevance --------------------------------------------------------------------------------


def normalize_text(text: str) -> str:
    """Accent-folded, case-folded, apostrophe-free text with single spaces between words. Also
    the phone's actor page's (app/services/phone/person.py): its name match and self filter."""
    folded = unicodedata.normalize("NFKD", fold_special(text).casefold())
    folded = "".join(char for char in folded if not unicodedata.combining(char))
    return _SEPARATORS.sub(" ", _APOSTROPHES.sub("", folded)).strip()


def _words(normalized: str) -> list[str]:
    """The words of normalized text, single-letter runs joined: "s h i e l d" -> "shield"."""
    words: list[str] = []
    letters: list[str] = []

    def flush() -> None:
        if len(letters) > 1:
            words.append("".join(letters))
        else:
            words.extend(letters)
        letters.clear()

    for word in normalized.split():
        if len(word) == 1 and word.isalpha():
            letters.append(word)
            continue
        flush()
        words.append(word)
    flush()
    return words


def _title_matches(title_words: tuple[str, ...], release_words: list[str]) -> bool:
    """Every significant title word is a word of the release title; failing that, the title
    written without spaces equals a run of whole release words ("Spider-Man" vs "Spiderman")."""
    if not title_words:
        return True
    present = set(release_words)
    if all(word in present for word in title_words):
        return True
    compact = "".join(title_words)
    significant = [word for word in release_words if word not in _STOPWORDS]
    for start in range(len(significant)):
        joined = ""
        for word in significant[start:]:
            joined += word
            if joined == compact:
                return True
            if not compact.startswith(joined):
                break
    return False


def _mostly_overlap(title_words: Iterable[str], series_words: Iterable[str]) -> bool:
    """At least 2 shared words, covering at least 60% of the smaller set: "Law & Order: Special
    Victims Unit" vs "Law.and.Order.SVU", "Marvel's Daredevil: Born Again" vs
    "Daredevil.Born.Again". A one-word title can never pass this way."""
    title_set, series_set = set(title_words), set(series_words)
    shared = len(title_set & series_set)
    return shared >= 2 and shared * 5 >= 3 * min(len(title_set), len(series_set))


def _name_key(text: str) -> str:
    """A name as releases are compared: normalized, the/a/of/and dropped, one space between."""
    return " ".join(word for word in _words(normalize_text(text)) if word not in _STOPWORDS)


@dataclass(frozen=True, slots=True)
class KnownNames:
    """Other names the same show or film is known by (TVMaze's akas, TMDB's original and
    alternative titles) and where it is from, as `is_same_show` compares them."""

    names: frozenset[str] = frozenset()
    countries: frozenset[str] = frozenset()  # lower case: "us", "usa", "gb", "uk" …

    @classmethod
    def of(cls, names: Iterable[str], countries: Iterable[str]) -> KnownNames:
        keys = {key for name in names if (key := _name_key(name))}
        tags: set[str] = set()
        for country in countries:
            code = country.strip().casefold()
            if code:
                tags.add(code)
                tags.update(_COUNTRY_TAGS.get(code, ()))
        return cls(frozenset(keys), frozenset(tags))


@dataclass(frozen=True, slots=True)
class _Matcher:
    """`is_relevant` for one request, with its patterns compiled once."""

    kind: SearchKind
    title_words: tuple[str, ...]
    required: tuple[re.Pattern[str], ...]  # at least one must match
    forbidden: tuple[re.Pattern[str], ...]  # none may match
    years: frozenset[str]  # MOVIE: the accepted release years; empty when the year is unknown
    # A show named with numbers only ("12 12 12", "24", "9-1-1"): its words are too common to be
    # found among others, so the release must carry exactly that name (`_whole_number_name`).
    numeric: bool = False
    # TV: the years a release may carry for this show (its year and one either side); empty when
    # the year is unknown, then no year in a release name counts against it.
    show_years: frozenset[str] = frozenset()

    def matches(self, title: str) -> bool:
        text = normalize_text(title)
        if self.required and not any(pattern.search(text) for pattern in self.required):
            return False
        if any(pattern.search(text) for pattern in self.forbidden):
            return False
        if self.kind is SearchKind.MOVIE and not self._starts_with_title(title):
            return False
        if self.numeric and self.kind is not SearchKind.MOVIE:
            return self._whole_number_name(title)
        if _title_matches(self.title_words, _words(text)):
            return True
        return _mostly_overlap(self.title_words, self._series_words(text))

    def _whole_number_name(self, title: str) -> bool:
        """The release's series part (what comes before its season / episode marker, without a
        site or bracketed tag in front, a year that isn't the title, "the" and the like) is the
        title's words in order and nothing else: "12.12.12.S01E08" is "12 12 12", "12.Monkeys.S01E08"
        and "24.Legacy.S01E01" are not "12 12 12" and "24"; "911" is "9-1-1" written together."""
        rest, previous = title, None
        while rest != previous:
            previous = rest
            rest = _LEADING_SITE.sub("", _LEADING_TAG.sub("", rest))
        series = self._series_words(normalize_text(rest))
        return series == list(self.title_words) or "".join(series) == "".join(self.title_words)

    def _starts_with_title(self, title: str) -> bool:
        """A film's release name starts with the film's title (after bracketed tags and a site):
        its first significant word is a title word, or the start of the title written without
        spaces ("Spiderman"). "Heart.Of.The.Beast.2026" is no release of "The Beast" (2026)."""
        if not self.title_words:
            return True
        rest, previous = title, None
        while rest != previous:
            previous = rest
            rest = _LEADING_SITE.sub("", _LEADING_TAG.sub("", rest))
        first = next(
            (word for word in _words(normalize_text(rest)) if word not in _STOPWORDS), None
        )
        if first is None:
            return True
        return first in self.title_words or "".join(self.title_words).startswith(first)

    def _series_words(self, text: str, *, exact: bool = False) -> list[str]:
        """The significant words naming the show or film in a normalized release title: those
        before the first season/episode marker (TV) or before the year (MOVIE). `exact`
        (the namesake check): a film without a year stops at its first quality tag, and a show's
        year that isn't its own stays."""
        if self.kind is SearchKind.MOVIE:
            words = _words(text)
            cut = next(
                (
                    index
                    for index, word in enumerate(words)
                    if index
                    and (
                        (word in self.years if self.years else _YEAR.fullmatch(word))
                        or (exact and _TAG_WORD.fullmatch(word))
                    )
                ),
                len(words),
            )
            series = words[:cut]
        else:
            end = _SERIES_END.search(text)
            series = _words(text[: end.start()] if end else text)
            # A year in a show's release name ("Law.and.Order.SVU.1999.S27E01") is no title word.
            kept: list[str] = []
            for index, word in enumerate(series):
                if (
                    word in self.title_words
                    or not _YEAR.fullmatch(word)
                    or (exact and bool(self.show_years) and word not in self.show_years)
                ):
                    # A range that starts with the show's year ("2023-2025") is the show's too:
                    # its second year is no extra name.
                    if not (exact and index and self._ends_a_year_range(series[index - 1], word)):
                        kept.append(word)
            series = kept
        return [word for word in series if word not in _STOPWORDS]

    def _ends_a_year_range(self, before: str, word: str) -> bool:
        """`word` is the later year of a range whose first year (`before`) is this show's."""
        return (
            before in self.show_years
            and _YEAR.fullmatch(before) is not None
            and _YEAR.fullmatch(word) is not None
            and int(before) < int(word) <= int(before) + 15
        )

    def _names(self, title: str) -> list[list[str]]:
        """The names a release gives (its series part, once for each alternative name), in
        Latin letters: another script is the same name in another language."""
        rest, previous = title, None
        while rest != previous:
            previous = rest
            rest = _LEADING_SITE.sub("", _LEADING_TAG.sub("", rest))
        names: list[list[str]] = []
        for part in _ALTERNATE_NAMES.split(rest):
            words = [
                word
                for word in self._series_words(normalize_text(part), exact=True)
                if word.isascii()
            ]
            if words:
                names.append(words)
        return names

    def _is_the_name(self, words: list[str]) -> bool:
        """`words` (a release's name) say exactly the title: no word it doesn't have, or the
        same written together ("Spiderman"), or its abbreviation ("SVU"); or a part of the title
        that leaves out at most one word or two fifths of it ("Daredevil Born Again")."""
        if not self.title_words:
            return True
        wanted = set(self.title_words)
        extra = [word for word in words if word not in wanted]
        missing = [word for word in self.title_words if word not in words]
        if not extra:
            return len(missing) <= 1 or (len(wanted) - len(set(missing))) * 5 >= 3 * len(wanted)
        if "".join(words) == "".join(self.title_words):
            return True
        return len(extra) == 1 and bool(missing) and extra[0] == "".join(w[0] for w in missing)

    def exact_name(self, title: str) -> bool:
        """The release's name is the title, with nothing added (`_is_the_name`); one that gives
        its name twice counts when either is."""
        names = self._names(title)
        return not names or any(self._is_the_name(words) for words in names)

    def known_name(self, title: str, known: KnownNames) -> bool:
        """A name with extra words that the lookups say is this show or film: it is one of its
        other names, or the extra words are only a country it is from."""
        wanted = set(self.title_words)
        for words in self._names(title):
            if " ".join(words) in known.names:
                return True
            extra = [word for word in words if word not in wanted]
            if extra and all(word in known.countries for word in extra):
                return True
        return False


def _word(pattern: str) -> re.Pattern[str]:
    """`pattern` as a whole word (or words) of normalized text."""
    return re.compile(rf"(?<!\w)(?:{pattern})(?!\w)")


def _episode_marker(season: int, episode: int) -> re.Pattern[str]:
    # "S02E01", "S2 E1", "2x01", "Season 2 Episode 1"; "S02E01E02" and "S02E01-02" count too.
    return re.compile(
        rf"(?<!\w)(?:s0*{season}\s*e0*{episode}|0*{season}x0*{episode}"
        rf"|season\s*0*{season}\s*episode\s*0*{episode})(?!\d)"
    )


@functools.lru_cache(maxsize=64)
def _matcher(request: SearchRequest) -> _Matcher:
    title_words = tuple(
        word for word in _words(normalize_text(request.title)) if word not in _STOPWORDS
    )
    required: list[re.Pattern[str]] = []
    forbidden: list[re.Pattern[str]] = []
    years: frozenset[str] = frozenset()
    season = request.season
    if request.kind is SearchKind.EPISODE:
        if season is not None and request.episode is not None:
            required.append(_episode_marker(season, request.episode))
    elif request.kind is SearchKind.SEASON:
        if season is not None:
            # "S02", "Season 2", "Complete 2" / "2 Complete" ("Complete S02" has "S02" already).
            required.append(
                re.compile(
                    rf"(?<!\w)(?:s0*{season}(?!\d)(?!\s*e\d)|season\s*0*{season}(?!\d)"
                    rf"|complete\s*0*{season}(?!\w)|0*{season}\s*complete(?!\w))"
                )
            )
            # A single episode of that season is not a pack.
            forbidden.append(
                re.compile(
                    rf"(?<!\w)(?:s0*{season}\s*e\d|0*{season}x(?!26[45](?!\d))\d"
                    rf"|season\s*0*{season}\s*episode\s*\d)"
                )
            )
    else:
        if request.year is not None:
            # Release years drift by one.
            years = frozenset(str(request.year + delta) for delta in (-1, 0, 1))
            required.append(_word("|".join(sorted(years))))
        forbidden.append(_ANY_EPISODE)
    numeric = bool(title_words) and all(word.isdigit() for word in title_words)
    show_years: frozenset[str] = frozenset()
    if request.kind is not SearchKind.MOVIE and request.year is not None:
        show_years = frozenset(str(request.year + delta) for delta in (-1, 0, 1))
    return _Matcher(
        request.kind, title_words, tuple(required), tuple(forbidden), years, numeric, show_years
    )


def is_relevant(release: TorrentRelease, request: SearchRequest) -> bool:
    """Whether `release` is what `request` asks for, judged by its title.

    Title: every significant title word (minus the/a/an/of/and/&) is a word of the release
    title, or the title and the release's series part (the words before the first season/episode
    marker, or before the year for films) share at least 2 words covering 60% of the smaller
    set. Markers: EPISODE needs that episode's marker; SEASON a season marker and no
    single-episode marker of that season; MOVIE the year (or one either side) when it is known,
    and no TV episode marker.
    """
    return _matcher(request).matches(release.title)


def has_exact_name(release: TorrentRelease, request: SearchRequest) -> bool:
    """The release's name is exactly the show's or film's: no word added to it ("Ghosts of
    Beirut" is not "Ghosts", "Heat Wave" not "Heat"); a year or country that belongs to it, the
    name in two languages, "the", "Law and Order SVU" and "Daredevil Born Again" are the name."""
    return _matcher(request).exact_name(release.title)


def is_same_show(release: TorrentRelease, request: SearchRequest, known: KnownNames) -> bool:
    """A release with words the title doesn't have that `known` (the other names the lookups
    found, and the countries the show is from) says is this show or film all the same."""
    return _matcher(request).known_name(release.title, known)


def names_the_title(release: TorrentRelease, request: SearchRequest) -> bool:
    """The release may be taken without a person looking at it: its name is exact, or the
    search service proved it is the same show (`TorrentRelease.same_show`)."""
    return release.same_show or has_exact_name(release, request)


# --- settings filters -------------------------------------------------------------------------


# Scene shorthand for low-quality sources: an excluded keyword that is a key here also excludes
# every tag of its family (normalized forms: "CAM-Rip" reads "cam rip"). Other keywords match
# only themselves.
_SOURCE_TAG_FAMILIES: tuple[tuple[tuple[str, ...], tuple[str, ...]], ...] = (
    (("cam", "camrip"), ("cam", "camrip", "hdcam", "hdcamrip", "cam rip")),
    (("telesync", "ts"), ("telesync", "ts", "hdts", "tsrip", "hdtsrip", "pdvd", "predvd")),
    (("telecine", "tc"), ("telecine", "tc", "hdtc")),
    (("screener", "scr"), ("screener", "scr", "dvdscr", "bdscr", "webscr")),
)
_SOURCE_TAG_ALIASES = {key: tags for keys, tags in _SOURCE_TAG_FAMILIES for key in keys}
# Skipped whatever Settings' list says: the owner's avoid list, built in (Russian dub groups whose
# names need not say "rus"; ColdFilm added on the owner's word, 2026-12-20).
ALWAYS_SKIPPED: tuple[str, ...] = ("lostfilm", "lostfilms", "coldfilm")


@functools.lru_cache(maxsize=16)
def _excluded_phrases(keywords: tuple[str, ...]) -> tuple[str, ...]:
    """The normalized phrases the excluded keywords stand for, source-tag families expanded."""
    phrases: dict[str, None] = {}
    for keyword in keywords:
        phrase = normalize_text(keyword)
        if phrase:
            phrases.update(dict.fromkeys(_SOURCE_TAG_ALIASES.get(phrase, (phrase,))))
    return tuple(phrases)


def passes_settings(release: TorrentRelease, settings: Settings) -> bool:
    """False for releases with an excluded keyword: a whole word or phrase; "cam", "telesync",
    "telecine" and "screener" also cover their scene tags such as CAMRip or HDTS. ALWAYS_SKIPPED
    counts as if it were on the list. Also False for a release of a blocked group
    (`blocked_groups`, ignoring case)."""
    text = f" {normalize_text(release.title)} "
    for phrase in _excluded_phrases((*settings.excluded_keywords, *ALWAYS_SKIPPED)):
        if f" {phrase} " in text:
            return False
    return not _in_groups(release, settings.blocked_groups)


def release_group(title: str) -> str | None:
    """The text after the last '-', up to a space, bracket or extension: "x265-ELiTE EZTV"
    -> "ELiTE", "h264-successfulcrab[EZTVx.to].mkv" -> "successfulcrab". None without one, or
    when that text is no group ("WEB-DL", "x264", "1080p", a number)."""
    _, dash, tail = title.rpartition("-")
    if not dash:
        return None
    match = _GROUP.search(tail)
    if match is None or _NOT_A_GROUP.fullmatch(match.group()):
        return None
    return match.group()


def _in_groups(release: TorrentRelease, groups: Iterable[str]) -> bool:
    group = release_group(release.title)
    if group is None:
        return False
    return group.casefold() in {name.casefold() for name in groups}


def is_preferred(release: TorrentRelease, settings: Settings) -> bool:
    """Whether the release group is one of the user's `preferred_groups` (ignoring case)."""
    return _in_groups(release, settings.preferred_groups)


def is_learned(release: TorrentRelease, settings: Settings) -> bool:
    """Whether the release group is one AirGrabber learned to trust (`learned_groups`)."""
    return _in_groups(release, settings.learned_groups)


# --- de-duplication -----------------------------------------------------------------------------


def _torrent_file_first(urls: list[str]) -> str:
    def rank(url: str) -> int:
        parts = urlsplit(url)
        if parts.scheme.lower() not in ("http", "https"):
            return 2
        return 0 if parts.path.lower().endswith(".torrent") else 1

    return min(urls, key=rank)  # min keeps the first of equal rank


def _combine(group: list[TorrentRelease]) -> TorrentRelease:
    """One release for a group of duplicates: the first one, with the best counts, every source,
    and the links and dates it lacks taken from the others."""
    kept = group[0]
    if len(group) == 1:
        return kept
    sources = dict.fromkeys(part for release in group for part in release.source.split("+"))
    update: dict[str, Any] = {
        "source": "+".join(sources),
        "seeders": max(release.seeders for release in group),
        "leechers": max(release.leechers for release in group),
    }
    if not kept.download_url:
        links = [release.download_url for release in group if release.download_url]
        if links:
            update["download_url"] = _torrent_file_first(links)
    for field in ("magnet_uri", "info_url", "published_at"):
        if getattr(kept, field) is None:
            values = [getattr(release, field) for release in group]
            update[field] = next((value for value in values if value is not None), None)
    if not kept.size_bytes:
        update["size_bytes"] = max(release.size_bytes for release in group)
    return kept.model_copy(update=update)


def merge(releases: Iterable[TorrentRelease]) -> list[TorrentRelease]:
    """De-duplicate releases from several indexers, keeping the order of first appearance.

    Releases with the same info hash become one (see `_combine`); releases without a hash are
    duplicates when their normalized title and size match.
    """
    groups: dict[tuple[object, ...], list[TorrentRelease]] = {}
    for release in releases:
        key: tuple[object, ...] = (
            ("hash", release.info_hash)
            if release.info_hash
            else ("title", normalize_text(release.title), release.size_bytes)
        )
        groups.setdefault(key, []).append(release)
    return [_combine(group) for group in groups.values()]


# --- quality ----------------------------------------------------------------------------------


def matches_quality(release: TorrentRelease, key: str) -> bool:
    """Whether `release` belongs under the quality filter `key` (one of QUALITY_KEYS)."""
    if key == "any":
        return True
    if key == "x265":
        return release.is_hevc
    if key == UPGRADE_KEY:
        return release.resolution in (Resolution.UHD, Resolution.FULL_HD)
    if key not in _RESOLUTION_KEYS:
        raise ValueError(f"unknown quality key {key!r}")
    return release.resolution is _RESOLUTION_KEYS[key]


def quality_counts(
    releases: Iterable[TorrentRelease], keys: Iterable[str] = QUALITY_KEYS
) -> dict[str, int]:
    """How many releases each quality filter would show, for every key in `keys`."""
    items = list(releases)
    return {key: sum(matches_quality(release, key) for release in items) for key in keys}


def quality_key(profile: QualityProfile) -> str:
    """The quality filter that matches the user's preferred quality profile."""
    return _PROFILE_KEYS[profile]


# --- the service ------------------------------------------------------------------------------


def _skip_reason(indexer: BaseIndexer, request: SearchRequest, settings: Settings) -> str | None:
    """Why `indexer` sits this search out, or None when it searches."""
    if indexer.name.casefold() in {name.casefold() for name in settings.disabled_indexers}:
        return t("disabled in Settings")
    if isinstance(indexer, ProwlarrIndexer) and indexer.supports(request) and indexer.starting():
        return t("starting")  # AirGrabber's own Prowlarr is on its way up
    if indexer.supports(request):
        return None
    if request.kind not in indexer.kinds:
        if indexer.kinds == {SearchKind.MOVIE}:
            return t("movies only")
        if SearchKind.MOVIE not in indexer.kinds:
            return t("TV only")
        return t(_UNAVAILABLE)
    if isinstance(indexer, ProwlarrIndexer):
        return t("not configured")
    if isinstance(indexer, EztvIndexer) and not request.imdb_id:
        return t("needs an IMDb id")
    return t(_UNAVAILABLE)


def _name_order(release: TorrentRelease, request: SearchRequest) -> int:
    """This show's or film's own releases first (by name, or proved), then what may be another's."""
    return 0 if names_the_title(release, request) else 1


def _partition(
    results: dict[int, list[TorrentRelease]], request: SearchRequest, settings: Settings
) -> tuple[tuple[TorrentRelease, ...], tuple[TorrentRelease, ...]]:
    """The releases merged in indexer order, split into (shown, hidden): shown ones are relevant
    and allowed by the settings. Both sorted by seeders, most first."""
    merged = merge(release for index in sorted(results) for release in results[index])
    shown: list[TorrentRelease] = []
    hidden: list[TorrentRelease] = []
    for release in merged:
        ok = is_relevant(release, request) and passes_settings(release, settings)
        (shown if ok else hidden).append(release)
    shown.sort(key=lambda release: (_name_order(release, request), -release.seeders))
    hidden.sort(key=lambda release: release.seeders, reverse=True)
    return tuple(shown), tuple(hidden)


def episode_request(show: Show, season: int, episode: int) -> SearchRequest:
    """The search for one episode (also used without the UI, by the automatic downloads)."""
    return SearchRequest(
        kind=SearchKind.EPISODE,
        title=show.name,
        year=show.year,
        season=season,
        episode=episode,
        imdb_id=show.imdb_id,
        tvmaze_id=show.id,
        queries=build_queries(
            SearchKind.EPISODE, show.name, year=show.year, season=season, episode=episode
        ),
    )


def season_request(show: Show, season: int, *, episodes: int | None = None) -> SearchRequest:
    """The search for a season's pack (also used by the automatic downloads); `episodes`: how
    many have aired, when known: what a pack's size is judged by."""
    return SearchRequest(
        kind=SearchKind.SEASON,
        title=show.name,
        year=show.year,
        season=season,
        episode_count=episodes,
        imdb_id=show.imdb_id,
        tvmaze_id=show.id,
        queries=build_queries(SearchKind.SEASON, show.name, year=show.year, season=season),
    )


def movie_request(movie: Movie, details: MovieDetails | None = None) -> SearchRequest:
    """The search for a film; the details' IMDb id wins over the list entry's (also used
    without the UI, by the automatic downloads of watchlist films)."""
    imdb_id = (details.imdb_id if details else None) or movie.imdb_id
    return SearchRequest(
        kind=SearchKind.MOVIE,
        title=movie.title,
        year=movie.year,
        imdb_id=imdb_id,
        tmdb_id=movie.id,
        queries=build_queries(SearchKind.MOVIE, movie.title, year=movie.year),
    )


_Outcome = tuple[IndexerStatus, list[TorrentRelease]]


class NameLookup(Protocol):
    """`ShowNames` (app/services/show_names.py): the other names a show or film goes by."""

    async def known(self, request: SearchRequest) -> KnownNames: ...


class _Proof:
    """One search's namesake check: once a release with extra words in its name is among the
    results, the other names of the show are asked for (once, beside the indexers), and a release
    they prove is the same show is marked (`TorrentRelease.same_show`). Never raises."""

    def __init__(
        self, lookup: NameLookup | None, request: SearchRequest, found: Callable[[], None]
    ) -> None:
        """`found` is called when the names are in: a site that is still searching must not keep
        a one-click download from hearing it."""
        self._lookup = lookup
        self._request = request
        self._found = found
        self._task: asyncio.Task[KnownNames] | None = None

    def _wanted(self, results: dict[int, list[TorrentRelease]]) -> bool:
        return any(
            is_relevant(release, self._request) and not has_exact_name(release, self._request)
            for found in results.values()
            for release in found
        )

    def marked(self, results: dict[int, list[TorrentRelease]]) -> dict[int, list[TorrentRelease]]:
        """`results` with the proved releases marked, from what the lookup has found so far."""
        if self._lookup is None:
            return results
        if self._task is None and self._wanted(results):
            self._task = asyncio.create_task(self._lookup.known(self._request), name="show names")
            self._task.add_done_callback(lambda _: self._found())
        known = self._known()
        if known is None:
            return results
        return {
            index: [self._mark(release, known) for release in found]
            for index, found in results.items()
        }

    def _mark(self, release: TorrentRelease, known: KnownNames) -> TorrentRelease:
        if release.same_show or has_exact_name(release, self._request):
            return release
        if is_relevant(release, self._request) and is_same_show(release, self._request, known):
            return release.model_copy(update={"same_show": True})
        return release

    def _known(self) -> KnownNames | None:
        task = self._task
        if task is None or not task.done() or task.cancelled():
            return None
        if task.exception() is not None:
            log.info("The names of a show couldn't be looked up (%s)", type(task.exception()).__name__)
            return None
        return task.result()

    async def settle(self) -> None:
        """Wait (up to NAMES_WAIT_S) for the lookup: the last update has the names, if any."""
        if self._task is not None and not self._task.done():
            await asyncio.wait({self._task}, timeout=NAMES_WAIT_S)

    def close(self) -> None:
        if self._task is not None and not self._task.done():
            self._task.cancel()


class TorrentSearchService:
    """Searches every indexer concurrently and streams the merged, filtered results."""

    def __init__(
        self,
        indexers: Sequence[BaseIndexer],
        settings: SettingsService,
        *,
        timeout: float = 25.0,
        clock: Callable[[], float] = time.monotonic,
        names: NameLookup | None = None,
    ) -> None:
        """`timeout` caps each indexer's whole search (retries included), in seconds, unless
        the indexer sets its own `search_timeout`. `clock`: monotonic seconds, for the rests
        (tests move it). `names`: the other names a show goes by, for a release with words its
        title doesn't have (none: such a release is never taken by itself)."""
        self._names = names
        self._indexers = tuple(indexers)
        self._settings = settings
        self._timeout = timeout
        self._clock = clock
        # In memory only, by indexer name: failures in a row, and when a rest ends.
        self._failures: dict[str, int] = {}
        self._rest_until: dict[str, float] = {}
        self._waiting: dict[str, bool] = {}  # by name: left out because its own Prowlarr isn't confirmed

    def prowlarr_starting(self, starting: Callable[[], bool]) -> None:
        """Tell the Prowlarr indexer how to know AirGrabber's own Prowlarr is still starting."""
        for indexer in self._indexers:
            if isinstance(indexer, ProwlarrIndexer):
                indexer.starting = starting

    def _note_waiting(self, indexer: BaseIndexer, request: SearchRequest) -> None:
        """Say in the log, once per change, that AirGrabber's own Prowlarr is left out of searches
        (not confirmed yet) and when it is searched again."""
        if not isinstance(indexer, ProwlarrIndexer) or not indexer.supports(request):
            return
        waiting = indexer.starting()
        if self._waiting.get(indexer.name, False) == waiting:
            return
        self._waiting[indexer.name] = waiting
        if waiting:
            log.info("%s is left out of searches until its own Prowlarr is confirmed", indexer.label)
        else:
            log.info("%s is searched again", indexer.label)

    def prowlarr_busy(self) -> bool:
        """A search runs through Prowlarr now."""
        return any(isinstance(indexer, ProwlarrIndexer) and indexer.active > 0 for indexer in self._indexers)

    def prowlarr_trusts(self, trusts: Callable[[str], bool]) -> None:
        """Tell the Prowlarr indexer which addresses may get the API key."""
        for indexer in self._indexers:
            if isinstance(indexer, ProwlarrIndexer):
                indexer.trusts = trusts

    def resting(self) -> tuple[str, ...]:
        """The labels of the sites sitting searches out after failing (the bell)."""
        off = self._settings.current.disabled_indexers
        return tuple(i.label for i in self._indexers if i.name not in off and self._rest_left(i))

    def resting_minutes(self) -> dict[str, int]:
        """The same sites by their name, with the minutes until each is asked again (Settings' Search sites)."""
        left = {indexer.name: self._rest_left(indexer) for indexer in self._indexers}
        return {name: math.ceil(seconds / 60) for name, seconds in left.items() if seconds}

    def _rest_left(self, indexer: BaseIndexer) -> float:
        """Seconds `indexer` still rests; 0 when it searches."""
        until = self._rest_until.get(indexer.name)
        if until is None:
            return 0.0
        left = until - self._clock()
        if left <= 0:
            del self._rest_until[indexer.name]
            return 0.0
        return left

    def _failed(self, indexer: BaseIndexer) -> None:
        """Count a failure; the REST_AFTER_FAILURES-th in a row starts a rest, logged once
        (searches already running may fail into it), and the count starts afresh."""
        if self._rest_left(indexer):  # a search started before the rest: already counted for
            return
        failures = self._failures.get(indexer.name, 0) + 1
        self._failures[indexer.name] = failures
        if failures >= REST_AFTER_FAILURES:
            self._rest_until[indexer.name] = self._clock() + INDEXER_REST_S
            self._failures[indexer.name] = 0
            log.warning(
                "%s skipped for %d min after %d failures",
                indexer.label,
                round(INDEXER_REST_S / 60),
                failures,
            )

    def _answered(self, indexer: BaseIndexer) -> None:
        """It answered (with or without results): the failures are forgotten."""
        self._failures.pop(indexer.name, None)

    # Request builders: what the UI searches for.

    def episode_request(self, show: Show, season: int, episode: int) -> SearchRequest:
        return episode_request(show, season, episode)

    def season_request(
        self, show: Show, season: int, *, episodes: int | None = None
    ) -> SearchRequest:
        return season_request(show, season, episodes=episodes)

    def movie_request(self, movie: Movie, details: MovieDetails | None = None) -> SearchRequest:
        return movie_request(movie, details)

    async def search(self, request: SearchRequest) -> AsyncGenerator[SearchUpdate, None]:
        """Stream the search for `request` as snapshots.

        The first update lists every indexer as SEARCHING or SKIPPED (one resting after failing:
        `resting=True`, see INDEXER_REST_S); one more follows each time
        an indexer finishes, and the last one has `done=True` (the first already does when no
        indexer searches). Settings are read once, when the search starts. Closing the generator
        (`aclose()`, or cancelling the task iterating it) cancels and awaits the indexers still
        running; consumers that may stop early should iterate it under `contextlib.aclosing`.
        """
        settings = self._settings.current
        queries = text_queries(request)
        statuses: list[IndexerStatus] = []
        results: dict[int, list[TorrentRelease]] = {}
        tasks: dict[asyncio.Task[_Outcome], int] = {}  # running search -> indexer position
        # What a running indexer has found so far (one made of several sources hands it on while
        # the slow ones still run), by position; `wake` says there is news.
        partial: dict[int, list[TorrentRelease]] = {}
        wake = asyncio.Event()
        proof = _Proof(self._names, request, wake.set)

        def hand_on(index: int) -> Callable[[list[TorrentRelease]], None]:
            def report(found: list[TorrentRelease]) -> None:
                partial[index] = found
                wake.set()

            return report

        try:
            for index, indexer in enumerate(self._indexers):
                self._note_waiting(indexer, request)
                reason = _skip_reason(indexer, request, settings)
                resting = False
                if reason is None and (left := self._rest_left(indexer)):
                    reason = t(_RESTING, minutes=math.ceil(left / 60))
                    resting = True
                status = IndexerStatus(
                    name=indexer.name,
                    label=indexer.label,
                    state=IndexerState.SEARCHING if reason is None else IndexerState.SKIPPED,
                    message=reason,
                    web_url=indexer.web_search_url(queries[0]) if queries else None,
                    resting=resting,
                )
                statuses.append(status)
                if reason is None:
                    task = asyncio.create_task(
                        self._run(indexer, request, status, hand_on(index)),
                        name=f"torrent search: {indexer.name}",
                    )
                    tasks[task] = index
            yield SearchUpdate(statuses=tuple(statuses), releases=(), done=not tasks)
            pending: set[asyncio.Task[_Outcome]] = set(tasks)
            while pending:
                news = asyncio.create_task(wake.wait(), name="torrent search news")
                try:
                    woken, _ = await asyncio.wait(
                        {*pending, news}, return_when=asyncio.FIRST_COMPLETED
                    )
                finally:
                    news.cancel()
                wake.clear()
                finished = {task for task in pending if task in woken}
                pending -= finished
                if not finished:  # an indexer's first answers, or the names; it still runs
                    shown, hidden = _partition(
                        proof.marked({**partial, **results}), request, settings
                    )
                    yield SearchUpdate(
                        statuses=tuple(statuses), releases=shown, hidden=hidden, done=False
                    )
                    continue
                ordered = sorted(finished, key=tasks.__getitem__)
                for position, task in enumerate(ordered, start=1):
                    index = tasks[task]
                    statuses[index], results[index] = task.result()
                    partial.pop(index, None)
                    last = not pending and position == len(ordered)
                    if last:
                        proof.marked({**partial, **results})  # starts the lookup, if one is due
                        await proof.settle()
                    shown, hidden = _partition(
                        proof.marked({**partial, **results}), request, settings
                    )
                    yield SearchUpdate(
                        statuses=tuple(statuses), releases=shown, hidden=hidden, done=last
                    )
        finally:
            proof.close()
            running = [task for task in tasks if not task.done()]
            for task in running:
                task.cancel()
            if running:
                await asyncio.wait(running)

    async def _run(
        self,
        indexer: BaseIndexer,
        request: SearchRequest,
        status: IndexerStatus,
        report: Callable[[list[TorrentRelease]], None] = lambda _found: None,
    ) -> _Outcome:
        """One indexer's search, turned into its final status; never raises but CancelledError.
        Giving up after its retries (IndexerUnavailable) or timing out counts towards a rest;
        any answer, even with nothing found, clears the count."""
        limit = self._timeout if indexer.search_timeout is None else indexer.search_timeout
        deadline = asyncio.timeout(limit)
        try:
            async with deadline:
                releases = await indexer.search_streaming(request, report)
        except IndexerError as exc:
            log.warning("%s search failed: %s", indexer.label, exc)
            failure = str(exc)
            if isinstance(exc, IndexerUnavailable):
                self._failed(indexer)
        except Exception as exc:
            if isinstance(exc, TimeoutError) and deadline.expired():
                log.warning("%s search timed out after %g s", indexer.label, limit)
                failure = t("timed out")
                self._failed(indexer)
            else:
                log.exception("%s search failed unexpectedly", indexer.label)
                failure = t("unexpected error")
        else:
            self._answered(indexer)
            log.debug("%s answered: %d releases", indexer.label, len(releases))
            state = IndexerState.FOUND if releases else IndexerState.EMPTY
            return status.model_copy(update={"state": state, "count": len(releases)}), releases
        return status.model_copy(update={"state": IndexerState.FAILED, "message": failure}), []

    async def test_prowlarr(self, url: str | None = None, api_key: str | None = None) -> str:
        """'Prowlarr <version>' when the configured Prowlarr answers (or the one at `url` with
        `api_key`: Settings' fields, not stored); IndexerError otherwise."""
        for indexer in self._indexers:
            if isinstance(indexer, ProwlarrIndexer):
                if url is not None:
                    indexer = indexer.with_connection(url, api_key or "")
                return await indexer.test()
        raise IndexerError(t("Prowlarr is not available"))
