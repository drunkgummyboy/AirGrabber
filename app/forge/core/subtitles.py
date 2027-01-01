"""Subtitles from OpenSubtitles.com, saved next to a video MediaForge knows.

A rename whose preset has the Subtitles extra asks here right after it (Executor), and so does
CC ▾ on the queue's done bands and History's rows. There are no background checks and no second
tries: one request is one search, and the disk is the only memory. A language whose subtitle is
next to the video already ("<stem>.<lang>.srt", or a variant such as ".<lang>.forced.srt") is
skipped, so no download is spent on it.

`fetch` looks by the file's moviehash first (the best sync), then by what MediaForge knows of the
file (`SubtitleIdentity`: a film's or a series' TMDB id with season and episode, else title and
year). Machine- and AI-translated subtitles are never taken; a moviehash match wins, then the
hearing-impaired choice (Settings › Subtitles: avoid (the default), prefer or either), then the one
made for the same release as the file's original name (same group, then same source), then the most
downloads. It never raises for OpenSubtitles or the folder: the outcome says.

Undo: with a `run_id` (the run that renamed the video) a saved subtitle is journaled in that run
as a created file, so Undo removes it with the run or with its video (app/forge/core/undo.py).

The settings live in AirGrabber's `Settings` (`subtitle_languages`, `subtitles_hearing_impaired`,
`opensubtitles_*`). The user's own free OpenSubtitles account is optional: signed in, the downloads
count against it (20 a day for a free account), without one against this PC's address (5 a day).

Other subtitles (docs/companion/2026-12-29-other-subtitles-contract.md): a full find (`full`) for a
language whose only file has only the foreign lines (known by what is in it: `shape_of`, `ShapeBook`)
saves beside it, and `other` asks for another one of a language that is there: the best candidate not
fetched for this video before (`SubtitlePicks`), saved as "<stem>.<lang>.2.srt" up to ".5.srt", nothing
overwritten. A download that is the same text as a file there, or has only the foreign lines, isn't
saved: the next candidate is taken, once.

Log hygiene: ids and counts only; never a URL, key, password, token or a file's path.
"""

from __future__ import annotations

import asyncio
import logging
import os
import re
import threading
from collections.abc import Awaitable, Callable, Collection, Iterable, Sequence
from datetime import UTC, datetime, timedelta
from enum import Enum, auto
from pathlib import Path
from typing import TYPE_CHECKING, NamedTuple, Protocol, TypeVar

from app.forge.clients.opensubtitles import (
    KEY_REJECTED_TEXT,
    LOGIN_REJECTED_TEXT,
    OWN_KEY_REJECTED_TEXT,
    QUOTA_TEXT,
    UNREACHABLE_TEXT,
    OpenSubtitlesClient,
    movie_hash,
)
from app.forge.core import fsops
from app.forge.core.parser import parse_filename
from app.forge.core.subtitle_picks import SubtitlePicks
from app.forge.db.history import HistoryRepo
from app.forge.models.history import OpKind
from app.forge.models.media import MediaKind, TypeHint
from app.forge.models.moves import MoveRecord
from app.forge.models.opensubtitles import SubtitleCandidate
from app.forge.models.subtitles import (
    KeyRejected,
    LoginRejected,
    OpenSubtitlesError,
    QuotaExceeded,
    SubtitleAccount,
    SubtitleFetch,
    SubtitleFetchOutcome,
    SubtitleIdentity,
    SubtitleQuota,
    Unreachable,
)
from app.i18n import N_, t
from app.models import HearingImpaired, Settings, SubtitlesFor, SubtitlesMode

if TYPE_CHECKING:
    from app.forge.core.presets_service import PresetService
    from app.forge.core.settings import ForgeSettingsService
    from app.services.settings import SettingsService

log = logging.getLogger(__name__)

T = TypeVar("T")

SUBTITLE_EXTENSIONS = frozenset({".srt", ".ass", ".ssa", ".sub", ".vtt"})
SLOTS = 5  # "<stem>.<lang>.srt", then ".2.srt" … ".5.srt": the most of one language beside a video
READ_TIMEOUT_S = 8.0  # reading a folder's small subtitle files, at most; past it they count as full
MOST_COMPARED = 2_000_000  # a file this big is never compared with a download

# Journal notes stay in English (the language can change between runs): t() them where shown.
PROBLEM_TEXT = N_("Couldn't get subtitles")
WRITE_FAILED_TEXT = N_(
    "Couldn't save subtitles next to the video. Check that the folder is writable"
)


def quota_text(reset_at: datetime | None) -> str:
    """"Today's subtitle downloads are used up; more after 02:00" (local time)."""
    if reset_at is None:
        return t("Today's subtitle downloads are used up; more tomorrow")
    return t(
        "Today's subtitle downloads are used up; more after {time}",
        time=f"{reset_at.astimezone():%H:%M}",
    )


# A release's source: families that share a sync, and the words for them in a name.
_SOURCE_FAMILIES = {
    "web": frozenset({"web", "webdl", "webrip"}),
    "bluray": frozenset({"bluray", "bdrip", "brrip", "bdremux", "remux"}),
    "tv": frozenset({"hdtv", "pdtv", "dsr"}),
    "dvd": frozenset({"dvd", "dvdrip"}),
}
_SOURCE = re.compile(
    r"(?<![0-9a-z])(web[ ._-]?dl|web[ ._-]?rip|web|blu[ ._-]?ray|bdrip|brrip|bdremux|remux|hdtv"
    r"|pdtv|dsr|dvd[ ._-]?rip|dvd)(?![0-9a-z])",
    re.IGNORECASE,
)
_TECHNICAL = re.compile(
    r"(?<![0-9a-z])(\d{3,4}p|[xh][ .]?26[45]|hevc|avc|xvid|av1)(?![0-9a-z])", re.IGNORECASE
)
_VIDEO_END = re.compile(r"\.[0-9a-z]{2,4}$", re.IGNORECASE)
_BRACKETS_AT_END = re.compile(r"\s*\[[^\]]*\]$")
_GROUP_AT_END = re.compile(r"-([0-9a-z]+)$", re.IGNORECASE)
_NOT_A_GROUP = re.compile(r"dl|rip|ray|web|\d{3,4}p|[xh]26[45]|hevc|avc|xvid|av1", re.IGNORECASE)


def _source_of(name: str) -> str | None:
    """The family of where a release came from (they sync alike), or None."""
    found = _SOURCE.search(name)
    if found is None:
        return None
    word = re.sub(r"[ ._-]", "", found.group(1).casefold())
    return next(family for family, words in _SOURCE_FAMILIES.items() if word in words)


def release_marks(name: str) -> tuple[str | None, str | None]:
    """The (group, source) in a release-style name, casefolded: "…1080p.WEB-DL.x265-NTb.mkv" ->
    ("ntb", "web"). A name without release words has no group ("Spider-Man.mkv" isn't by "Man")."""
    stem = _BRACKETS_AT_END.sub("", _VIDEO_END.sub("", name.strip()))
    source = _source_of(stem)
    if source is None and _TECHNICAL.search(stem) is None:
        return None, None
    last = _GROUP_AT_END.search(stem)
    group = last.group(1).casefold() if last else None
    if group is not None and (group.isdigit() or _NOT_A_GROUP.fullmatch(group)):
        group = None
    return group, source


def _release_fit(release: str, marks: tuple[str | None, str | None]) -> tuple[bool, bool]:
    """How a subtitle's release (free text at OpenSubtitles) fits the video's: (group, source)."""
    group, source = marks
    words = re.split(r"[^0-9a-z]+", release.casefold())
    return (
        group is not None and group in words,
        source is not None and _source_of(release) == source,
    )


def pick(
    found: Iterable[SubtitleCandidate],
    language: str,
    hearing_impaired: HearingImpaired = HearingImpaired.AVOID,
    release: str = "",
    skip: Collection[int] = (),
) -> SubtitleCandidate | None:
    """The best subtitle in `language`: a moviehash match first, then the hearing-impaired
    choice (AVOID: one without; PREFER: one with; EITHER: no matter), then the one made for the
    same release as `release` (the video's original name), then the most downloads.
    (Machine- and AI-translated ones never reach this.) `skip`: file ids not to take (fetched
    for this video before)."""
    wanted = language.lower()
    matches = [c for c in found if c.language.lower() == wanted and c.file_id not in skip]
    if not matches:
        return None

    def fits(candidate: SubtitleCandidate) -> bool:
        if hearing_impaired is HearingImpaired.AVOID:
            return not candidate.hearing_impaired
        if hearing_impaired is HearingImpaired.PREFER:
            return candidate.hearing_impaired
        return True

    marks = release_marks(release)

    def rank(candidate: SubtitleCandidate) -> tuple[bool, bool, tuple[bool, bool], int]:
        fit = _release_fit(candidate.release, marks)
        return (candidate.moviehash_match, fits(candidate), fit, candidate.download_count)

    return max(matches, key=rank)


def subtitle_path(video: Path, language: str) -> Path:
    """"…/Show.S01E02.mkv" + "en" -> "…/Show.S01E02.en.srt" (next to the video)."""
    return video.with_name(f"{video.stem}.{language}.srt")


def is_forced_name(name: str) -> bool:
    """Whether a subtitle file's name says it is a forced one ("Film.nl.forced.srt", any case):
    foreign speech only, not the language's subtitles."""
    return "forced" in os.path.splitext(name)[0].casefold().split(".")[1:]


def subtitle_serial(name: str) -> int:
    """Which of its language's files beside a video this is: "Film.en.srt" 1, "Film.en.2.srt" 2 (up to
    9; what AirGrabber saves is up to SLOTS). The number is the last word of the name and comes after
    at least two words ("Film.2.srt" is no number)."""
    words = os.path.splitext(name)[0].split(".")
    if len(words) >= 3 and len(words[-1]) == 1 and "2" <= words[-1] <= "9":
        return int(words[-1])
    return 1


def slot_path(video: Path, language: str, serial: int) -> Path:
    """The place of its language's `serial`-th file beside `video`: "<stem>.<lang>.srt" for 1, else
    "<stem>.<lang>.<serial>.srt"."""
    if serial <= 1:
        return subtitle_path(video, language)
    return video.with_name(f"{video.stem}.{language}.{serial}.srt")


def _language_files(video: Path, language: str, names: Iterable[str]) -> list[str]:
    """The subtitle files among `names` that are `video`'s in `language` (any variant, any number)."""
    prefix = f"{video.stem}.{language}.".casefold()
    return [
        name
        for name in names
        if name.casefold().startswith(prefix)
        and os.path.splitext(name)[1].lower() in SUBTITLE_EXTENSIONS
    ]


def has_subtitle(
    video: Path,
    language: str,
    names: Iterable[str],
    *,
    full: bool = False,
    foreign: Collection[str] = (),
) -> bool:
    """A subtitle for this language is next to the video already: "<stem>.<lang>.srt", or a
    variant such as "<stem>.<lang>.forced.srt" / ".<lang>.ass" / ".<lang>.2.srt" (`names`: its
    folder's files). `full`: one a person asked for by hand wants more than a forced one, which then
    doesn't count; neither does a file in `foreign` (names `foreign_names` found to have only the
    foreign lines by what is in them). A rename's own check (not `full`) keeps its rule: any file counts."""
    skipped = {name.casefold() for name in foreign} if full else set()
    return any(
        not (full and is_forced_name(name)) and name.casefold() not in skipped
        for name in _language_files(video, language, names)
    )


def free_serials(video: Path, language: str, names: Iterable[str]) -> list[int]:
    """The numbers (1 … SLOTS) of `language`'s files beside `video` that nothing has yet."""
    taken = {name.casefold() for name in names}
    return [n for n in range(1, SLOTS + 1) if slot_path(video, language, n).name.casefold() not in taken]


# --- a subtitle with only the foreign lines, known by what is in the file -------------------------
#
# "Snowpiercer.en.srt" had 93 lines in 81 minutes, the Dutch one beside it 1100: it only translates the
# Korean lines, and nothing in its name said so. A normal subtitle has 500 lines an hour or more; the
# measured one 69. Alone, a file is foreign-only when it has under FEW_LINES lines, covers at least
# LEAST_SPAN_S (less is too little to say anything) and has under FEW_PER_HOUR lines an hour. With another
# text subtitle of the video beside it (its own language's other file too) the ratio decides alone: under
# a quarter of the biggest one's lines. So a quiet film that is quiet in every language stays full. When
# in doubt it is a full one: a file that can't be read, has no cues or is over BIG_FILE is full.

FEW_PER_HOUR = 100
FEW_LINES = 200
LEAST_SPAN_S = 20 * 60
BIG_FILE = 40 * 1024  # a bigger file is full without being read
BYTES_PER_LINE = 80  # a cue's size in an SRT, for a big file's lines without reading it
_TEXT_FORMATS = frozenset({".srt", ".ass", ".ssa", ".vtt"})  # what shape_of can read
_CUE = re.compile(
    r"(?:(\d{1,3}):)?(\d{1,2}):(\d{2})[,.](\d{1,3})\s*-->\s*(?:(\d{1,3}):)?(\d{1,2}):(\d{2})[,.](\d{1,3})"
)
# Within one line and bounded: a downloaded file must not be able to keep the search busy (a regex holds
# up the whole program, whatever thread it runs in).
_DIALOGUE = re.compile(
    r"^[ \t]{0,20}Dialogue:[^,\n]{0,40},[ \t]{0,20}(\d{1,3}):(\d{2}):(\d{2})[.:](\d{2,3})[ \t]{0,20},"
    r"[ \t]{0,20}(\d{1,3}):(\d{2}):(\d{2})[.:](\d{2,3})",
    re.MULTILINE,
)


class Shape(NamedTuple):
    lines: int  # cues in the file
    seconds: float  # from the first cue's start to the last one's end


def _decoded(data: bytes) -> str:
    """UTF-16 (a BOM) or UTF-8 (a BOM or not), else Windows' Western encoding."""
    if data.startswith((b"\xff\xfe", b"\xfe\xff")):
        return data.decode("utf-16", errors="replace")
    try:
        return data.decode("utf-8-sig")
    except UnicodeDecodeError:
        return data.decode("cp1252", errors="replace")


def _seconds(hours: str, minutes: str, seconds: str, fraction: str) -> float:
    return int(hours or 0) * 3600 + int(minutes) * 60 + int(seconds) + int(fraction.ljust(3, "0")[:3]) / 1000


def shape_of(data: bytes) -> Shape | None:
    """How many cues a subtitle (SRT, WebVTT or ASS / SSA) has and how long it covers; None when no cue
    is found."""
    text = _decoded(data)
    starts: list[float] = []
    ends: list[float] = []
    for found in _CUE.findall(text):
        starts.append(_seconds(*found[:4]))
        ends.append(_seconds(*found[4:]))
    if not starts:
        for found in _DIALOGUE.findall(text):
            starts.append(_seconds(*found[:4]))
            ends.append(_seconds(*found[4:]))
    if not starts:
        return None
    return Shape(len(starts), max(0.0, max(ends) - min(starts)))


def is_foreign(shape: Shape, siblings: Sequence[int]) -> bool:
    """Whether a file of this `shape` has only the foreign lines; `siblings`: the lines of the video's
    other text subtitles (see above)."""
    if siblings:
        return shape.lines * 4 < max(siblings)
    return (
        shape.lines < FEW_LINES
        and shape.seconds >= LEAST_SPAN_S
        and shape.lines * 3600 < FEW_PER_HOUR * shape.seconds
    )


def _read_head(path: Path) -> bytes:
    """A small subtitle file's bytes (never more than BIG_FILE + 1)."""
    with open(fsops.long_path(path), "rb") as file:
        return file.read(BIG_FILE + 1)


class ShapeBook:
    """What was read of the subtitle files, by path, size and modified time (memory only)."""

    MOST = 2000

    def __init__(self) -> None:
        self._seen: dict[str, tuple[int, int, int, Shape | None]] = {}
        self._lock = threading.Lock()

    def _look(self, path: Path) -> tuple[int, Shape | None] | None:
        """(its lines: read, or from its size when it is big; its shape when read); None when the file
        can't be read (it counts as full and as nobody's twin)."""
        try:
            info = os.stat(fsops.long_path(path))
        except OSError:
            return None
        key = os.path.normcase(str(path))
        with self._lock:
            hit = self._seen.get(key)
        if hit is not None and hit[0] == info.st_size and hit[1] == info.st_mtime_ns:
            return hit[2], hit[3]
        lines, shape = info.st_size // BYTES_PER_LINE, None
        if info.st_size <= BIG_FILE:
            try:
                data = _read_head(path)
            except OSError:
                return None
            shape = shape_of(data)
            lines = shape.lines if shape is not None else 0
        with self._lock:
            if len(self._seen) >= self.MOST:
                self._seen.clear()
            self._seen[key] = (info.st_size, info.st_mtime_ns, lines, shape)
        return lines, shape

    def line_counts(self, paths: Iterable[Path]) -> list[int]:
        """The lines of each readable text subtitle among `paths` (a forced one by its name is left out)."""
        counts: list[int] = []
        for path in paths:
            if is_forced_name(path.name):
                continue
            look = self._look(path)
            if look is not None:
                counts.append(look[0])
        return counts

    def foreign_among(self, paths: Sequence[Path]) -> set[Path]:
        """Which of these subtitle files of one video have only the foreign lines. Blocking (small reads)."""
        judged = [path for path in paths if not is_forced_name(path.name)]
        looks = {path: self._look(path) for path in judged}
        found: set[Path] = set()
        for path, look in looks.items():
            if look is None or look[1] is None:
                continue
            siblings = [other[0] for one, other in looks.items() if one != path and other is not None]
            if is_foreign(look[1], siblings):
                found.add(path)
        return found


SHAPES = ShapeBook()


def foreign_names(video: Path, names: Iterable[str]) -> set[str]:
    """The names among `names` (the video's folder's files) of subtitles of `video` that have only the
    foreign lines by what is in them (a name that says "forced" is left to `is_forced_name`). Blocking."""
    prefix = f"{video.stem}.".casefold()
    mine = [
        name
        for name in names
        if name.casefold().startswith(prefix) and os.path.splitext(name)[1].lower() in _TEXT_FORMATS
    ]
    found = SHAPES.foreign_among([video.parent / name for name in mine])
    return {name for name in mine if video.parent / name in found}


def is_forced_file(video: Path, subtitle: Path) -> bool:
    """Whether `subtitle` (beside `video`) is a forced one: by its name, or by what is in it. Blocking."""
    if is_forced_name(subtitle.name):
        return True
    names = fsops.list_names(video.parent)
    return subtitle.name in foreign_names(video, [*names, subtitle.name])


def write_new_file(path: Path, content: bytes) -> tuple[int, int] | None:
    """Write `content` to `path` atomically, never over an existing file: written to a temporary
    file next to it, then linked (or, where links aren't possible, renamed, which Windows refuses
    over an existing file) into place. Returns its (size, mtime_ns); None when `path` exists
    already. Blocking; raises OSError when the folder can't be written."""
    target = fsops.long_path(path)
    if os.path.exists(target):
        return None
    temporary = f"{target}.airgrabber-{os.getpid()}.tmp"
    with open(temporary, "xb") as file:
        file.write(content)
        file.flush()
        os.fsync(file.fileno())
    try:
        try:
            os.link(temporary, target)
        except FileExistsError:
            return None
        except OSError:  # no hard links here (FAT, some network shares)
            if os.path.exists(target):
                return None
            try:
                os.rename(temporary, target)
            except FileExistsError:
                return None
        return fsops.stamp(path)
    finally:
        if os.path.exists(temporary):
            os.remove(temporary)


def file_identity(
    name: str, record: MoveRecord | None = None, original_name: str = ""
) -> SubtitleIdentity:
    """The identity of a file known only by its name and maybe a move record (History's rows):
    the record's kind and TMDB id, the rest read from the name; `original_name`: its name before
    the rename."""
    parsed = parse_filename(name, TypeHint.AUTO)
    return SubtitleIdentity(
        kind=record.kind if record is not None else parsed.kind,
        title=parsed.title,
        year=parsed.year,
        tmdb_id=record.tmdb_id if record is not None else None,
        season=parsed.season,
        episode=parsed.episode,
        release=original_name,
    )


def _reason_of(exc: OpenSubtitlesError, *, own_key: bool) -> str:
    """The English note of a stop (a journal note, t() where shown)."""
    if isinstance(exc, KeyRejected):
        return OWN_KEY_REJECTED_TEXT if own_key else KEY_REJECTED_TEXT
    if isinstance(exc, LoginRejected):
        return LOGIN_REJECTED_TEXT
    if isinstance(exc, Unreachable):
        return UNREACHABLE_TEXT
    return PROBLEM_TEXT


def _is_one_off(exc: OpenSubtitlesError) -> bool:
    """An error about one subtitle (an odd answer), not about the key, account or connection."""
    return not isinstance(exc, (KeyRejected, LoginRejected, Unreachable))


def _next_midnight_utc(now: datetime) -> datetime:
    """OpenSubtitles' download counters start again at midnight UTC."""
    tomorrow = (now.astimezone(UTC) + timedelta(days=1)).date()
    return datetime(tomorrow.year, tomorrow.month, tomorrow.day, tzinfo=UTC)


def _utc_now() -> datetime:
    return datetime.now(UTC)


async def _finish_even_if_cancelled(work: Awaitable[T]) -> T:
    """Await `work` to its end; a cancellation meanwhile goes through afterwards (a file being
    saved and journaled is never left halfway)."""
    task = asyncio.ensure_future(work)
    cancelled = False
    while not task.done():
        try:
            await asyncio.shield(task)
        except asyncio.CancelledError:
            cancelled = True
        except Exception:  # noqa: BLE001 - task.result() raises it below
            break
    if cancelled:
        raise asyncio.CancelledError
    return task.result()


def combine_fetches(results: Sequence[SubtitleFetch]) -> SubtitleFetch:
    """One outcome for several videos' requests (a band's): what stopped them, else what the
    languages add up to."""
    saved = tuple(dict.fromkeys(code for r in results for code in r.saved))
    already = tuple(dict.fromkeys(code for r in results for code in r.already))
    missing = tuple(dict.fromkeys(code for r in results for code in r.not_found))
    for stopping in (SubtitleFetchOutcome.QUOTA, SubtitleFetchOutcome.PROBLEM):
        stop = next((r for r in results if r.outcome is stopping), None)
        if stop is not None:
            return SubtitleFetch(
                outcome=stopping,
                saved=saved,
                already=already,
                not_found=missing,
                message=stop.message,
                reason=stop.reason,
            )
    outcomes = {r.outcome for r in results}
    if outcomes and outcomes <= {SubtitleFetchOutcome.NO_VIDEO}:
        outcome = SubtitleFetchOutcome.NO_VIDEO
    elif outcomes and outcomes <= {SubtitleFetchOutcome.UNAVAILABLE}:
        outcome = SubtitleFetchOutcome.UNAVAILABLE
    elif missing:
        outcome = (
            SubtitleFetchOutcome.PARTLY if saved or already else SubtitleFetchOutcome.NOT_FOUND
        )
    else:
        outcome = SubtitleFetchOutcome.SAVED if saved else SubtitleFetchOutcome.ALREADY
    return SubtitleFetch(outcome=outcome, saved=saved, already=already, not_found=missing)


class _Placed(Enum):
    SAVED = auto()
    REFUSED = auto()  # the same text as a file there, or only the foreign lines
    GONE = auto()  # the video left
    FULL = auto()  # SLOTS files of this language are there


def _same_text(a: bytes, b: bytes) -> bool:
    """Two subtitles' text is the same (line endings, encoding and blank edges don't count)."""

    def folded(data: bytes) -> str:
        return "\n".join(line.strip() for line in _decoded(data).splitlines()).strip()

    return folded(a) == folded(b)


def _is_no_use(video: Path, language: str, content: bytes, names: Sequence[str]) -> str | None:
    """Why a download is of no use beside the video: "the same as a file there" or "only the foreign
    lines" (a few lines against the others'); None when it is. Blocking: reads the small files there."""
    for name in _language_files(video, language, names):
        path = video.parent / name
        try:
            with open(fsops.long_path(path), "rb") as file:
                there = file.read(MOST_COMPARED + 1)
        except OSError:
            continue
        if len(there) <= MOST_COMPARED and _same_text(there, content):
            return "the same as a file there"
    if len(content) > BIG_FILE:  # full, like a big file on disk
        return None
    shape = shape_of(content)
    if shape is None:
        return None
    mine = [
        video.parent / name
        for name in names
        if name.casefold().startswith(f"{video.stem}.".casefold())
        and os.path.splitext(name)[1].lower() in _TEXT_FORMATS
    ]
    if is_foreign(shape, SHAPES.line_counts(mine)):
        return "only the foreign lines"
    return None


class _Stop(Exception):
    """Ends a request: `outcome` with its message and English reason."""

    def __init__(self, outcome: SubtitleFetchOutcome, message: str, reason: str) -> None:
        super().__init__(reason)
        self.outcome = outcome
        self.message = message
        self.reason = reason


class AirGrabberSettings(Protocol):
    """What this reads of AirGrabber's SettingsService (where the subtitle settings live)."""

    @property
    def current(self) -> Settings: ...


class ForgeSubtitles:
    """Finds and saves subtitles (see the module docstring); Settings › Subtitles checks the key
    and the account through it."""

    def __init__(
        self,
        client: OpenSubtitlesClient,
        settings: AirGrabberSettings,
        history: HistoryRepo | None = None,
        *,
        own_key: Callable[[], bool] = lambda: False,
        clock: Callable[[], datetime] = _utc_now,
        picks: SubtitlePicks | None = None,
    ) -> None:
        """`picks`: which files were fetched for each video (`<data>/subtitle-picks.json`; none: in memory)."""
        self._client = client
        self._settings = settings
        self._history = history
        self._own_key = own_key
        self._clock = clock
        self._picks = picks if picks is not None else SubtitlePicks(None)
        self._quota = SubtitleQuota()

    # --- what can be asked ---------------------------------------------------------------------

    @property
    def available(self) -> bool:
        """This version ships an OpenSubtitles API key (or the user has one of their own):
        subtitles can be offered at all."""
        return self._client.configured

    @property
    def can_find_other(self) -> bool:
        """`fetch(other=True)` is there (what `GET /v1/play/{key}`'s `other_subtitles` says)."""
        return True

    @property
    def languages(self) -> tuple[str, ...]:
        """The languages chosen in Settings › Subtitles, in order."""
        return self._settings.current.subtitle_languages

    @property
    def quota(self) -> SubtitleQuota:
        """Downloads left today, as OpenSubtitles last said (nothing known before a download or
        a sign-in)."""
        return self._quota

    @property
    def used_up(self) -> bool:
        """Today's allowance is known to be used up, until the count starts again."""
        quota = self._quota
        return (
            quota.remaining == 0 and quota.reset_at is not None and self._clock() < quota.reset_at
        )

    # --- Settings' checks ----------------------------------------------------------------------

    async def sign_in(self, username: str, password: str) -> SubtitleAccount:
        """Sign in with these (unsaved) details; raises LoginRejected / KeyRejected /
        Unreachable. The downloads left today become the known quota."""
        account = await self._client.sign_in(username, password)
        self._quota = SubtitleQuota(
            remaining=account.remaining_downloads,
            allowed=account.allowed_downloads,
            reset_at=self._quota.reset_at,
        )
        return account

    async def check_key(self, key: str) -> None:
        """Check the user's own API key (unsaved) with OpenSubtitles; raises KeyRejected /
        Unreachable / OpenSubtitlesError in plain words, without the key."""
        await self._client.check_key(key)

    # --- requests ------------------------------------------------------------------------------

    async def _folder(self, video: Path, full: bool) -> tuple[list[str], frozenset[str]]:
        """The video's folder's file names and, for a full subtitle, those of them with only the foreign
        lines (by what is in them). Reading has a time limit: a share that doesn't answer in time says
        nothing, so its files count as full."""
        names = await asyncio.to_thread(fsops.list_names, video.parent)
        foreign: frozenset[str] = frozenset()
        if full:
            try:
                async with asyncio.timeout(READ_TIMEOUT_S):
                    foreign = frozenset(await asyncio.to_thread(foreign_names, video, names))
            except (TimeoutError, OSError):
                log.info("Subtitles: the folder's files couldn't be read in time")
        return names, foreign

    async def missing(
        self, video: Path, languages: Sequence[str] | None = None, *, full: bool = False
    ) -> tuple[str, ...]:
        """Which of `languages` (default: the chosen ones) have no subtitle next to `video`."""
        wanted = tuple(dict.fromkeys(self.languages if languages is None else languages))
        names, foreign = await self._folder(video, full)
        return tuple(
            code for code in wanted if not has_subtitle(video, code, names, full=full, foreign=foreign)
        )

    async def fetch(
        self,
        video: Path,
        identity: SubtitleIdentity,
        languages: Sequence[str] | None = None,
        *,
        run_id: int | None = None,
        full: bool = False,
        other: bool = False,
    ) -> SubtitleFetch:
        """One try for `languages` (default: the chosen ones) of `video`. `run_id`: the run that
        renamed it, where a saved subtitle is journaled for Undo. `full`: a person's own Find
        (a device's, Beam's) wants more than a forced subtitle, so a forced file beside the video
        (by its name or by what is in it) doesn't make the language "already there" (`has_subtitle`),
        and a full one is saved beside it as "<stem>.<lang>.2.srt" when the first place is taken.
        `other` (implies `full`): a language that is there isn't "already": the best candidate not
        fetched for this video before is saved beside the old files (never over one; not journaled: a
        person's own Find never was), and `no_more` says there is none, or SLOTS are there. Never raises
        for OpenSubtitles or the folder."""
        wanted = tuple(dict.fromkeys(self.languages if languages is None else languages))
        if not self._client.configured or not wanted:
            return SubtitleFetch(outcome=SubtitleFetchOutcome.UNAVAILABLE)
        if not await asyncio.to_thread(fsops.exists, video):
            log.info("Subtitles: the video is gone")
            return SubtitleFetch(outcome=SubtitleFetchOutcome.NO_VIDEO, not_found=wanted)
        full = full or other
        names, foreign = await self._folder(video, full)
        if other:
            full_up = tuple(code for code in wanted if not free_serials(video, code, names))
            needed = tuple(code for code in wanted if code not in full_up)
            already: tuple[str, ...] = ()
        else:
            needed = tuple(
                code
                for code in wanted
                if not has_subtitle(video, code, names, full=full, foreign=foreign)
            )
            already = tuple(code for code in wanted if code not in needed)
            full_up = ()
        if not needed:
            if other:
                log.info("Subtitles: no more others (%d languages)", len(full_up))
                return SubtitleFetch(outcome=SubtitleFetchOutcome.NO_MORE, not_found=full_up)
            return SubtitleFetch(outcome=SubtitleFetchOutcome.ALREADY, already=already)
        saved: list[str] = []
        stop: _Stop | None = None
        try:
            self._check_quota()
            await self._sign_in_saved()
            fetched = await asyncio.to_thread(self._picks.used, video)
            # Not the one fetched before: for another of a language that is there, and for a full
            # one beside a file that is there; a language with no file asks for its best again.
            skips = {
                code: fetched if other or _language_files(video, code, names) else frozenset()
                for code in needed
            }
            found = await self._search(video, identity, needed, skips, want=2 if other else 1)
            hearing = self._settings.current.subtitles_hearing_impaired
            for code in needed:
                if await self._fetch_language(
                    video, code, found, hearing, identity.release, run_id, skips[code], names, full, other
                ):
                    saved.append(code)
        except _Stop as stopped:
            stop = stopped
        except OpenSubtitlesError as exc:
            stop = self._stop_for(exc)
        except OSError:
            log.warning("Subtitles: the video's folder can't be written")
            stop = _Stop(SubtitleFetchOutcome.PROBLEM, t(WRITE_FAILED_TEXT), WRITE_FAILED_TEXT)
        missing = tuple(code for code in wanted if code not in saved and code not in already)
        log.info("Subtitles: %d saved, %d not there", len(saved), len(missing))
        if stop is not None and missing:
            return SubtitleFetch(
                outcome=stop.outcome,
                saved=tuple(saved),
                already=already,
                not_found=missing,
                message=stop.message,
                reason=stop.reason,
            )
        if not missing:
            outcome = SubtitleFetchOutcome.SAVED
        elif other and not saved and all(
            code in full_up or _language_files(video, code, names) for code in missing
        ):
            outcome = SubtitleFetchOutcome.NO_MORE
        elif saved or already:
            outcome = SubtitleFetchOutcome.PARTLY
        else:
            outcome = SubtitleFetchOutcome.NOT_FOUND
        if other:
            log.info("Subtitles: other: %d saved, %d no more", len(saved), len(missing))
        return SubtitleFetch(
            outcome=outcome, saved=tuple(saved), already=already, not_found=missing
        )

    def _check_quota(self) -> None:
        if self.used_up:
            raise _Stop(SubtitleFetchOutcome.QUOTA, quota_text(self._quota.reset_at), QUOTA_TEXT)

    def _stop_for(self, exc: OpenSubtitlesError) -> _Stop:
        if isinstance(exc, QuotaExceeded):
            self._quota_used_up(exc.reset_at)
            return _Stop(SubtitleFetchOutcome.QUOTA, quota_text(self._quota.reset_at), QUOTA_TEXT)
        return _Stop(
            SubtitleFetchOutcome.PROBLEM, str(exc), _reason_of(exc, own_key=self._own_key())
        )

    async def _sign_in_saved(self) -> None:
        settings = self._settings.current
        await self._client.ensure_session(
            settings.opensubtitles_username, settings.opensubtitles_password.get_secret_value()
        )

    async def _search(
        self,
        video: Path,
        identity: SubtitleIdentity,
        languages: Sequence[str],
        skips: dict[str, frozenset[int]],
        *,
        want: int = 1,
    ) -> list[SubtitleCandidate]:
        """Moviehash first; then the identity for the languages with fewer than `want` candidates left
        (not counting those in `skips`)."""
        wanted = ",".join(sorted(code.lower() for code in languages))
        found: list[SubtitleCandidate] = []
        try:
            digest = await asyncio.to_thread(movie_hash, fsops.long_path(video))
        except OSError:
            digest = None
        if digest is not None:
            found += await self._client.search(
                {"moviehash": digest, "languages": wanted, "ai_translated": "exclude"}
            )

        def usable(code: str) -> int:
            return sum(
                1
                for one in found
                if one.language.lower() == code.lower() and one.file_id not in skips[code]
            )

        left = [code for code in languages if usable(code) < want]
        if not left:
            return found
        params: dict[str, str | int] = {
            "languages": ",".join(sorted(code.lower() for code in left)),
            "ai_translated": "exclude",
        }
        name = identity.title or video.stem
        if identity.kind is MediaKind.EPISODE:
            if identity.tmdb_id is not None:
                params["parent_tmdb_id"] = identity.tmdb_id
            else:
                params["query"] = name
            if identity.season is not None and identity.episode is not None:
                params["season_number"] = identity.season
                params["episode_number"] = identity.episode
            params["type"] = "episode"
        else:
            if identity.tmdb_id is not None:
                params["tmdb_id"] = identity.tmdb_id
            else:
                params["query"] = name
                if identity.year is not None:
                    params["year"] = identity.year
            params["type"] = "movie"
        return found + await self._client.search(params)

    async def _fetch_language(
        self,
        video: Path,
        language: str,
        found: Sequence[SubtitleCandidate],
        hearing: HearingImpaired,
        release: str,
        run_id: int | None,
        skip: frozenset[int],
        names: Sequence[str],
        full: bool,
        other: bool,
    ) -> bool:
        """Download the best candidate and save it; a download that is the same text as a file there or has
        only the foreign lines isn't saved and the next one is taken, once. True when a file was saved (or,
        for a plain find, is there). The picks fetched are written down."""
        rejected: set[int] = set()
        for _try in range(2):
            self._check_quota()
            choice = pick(found, language, hearing, release, skip | rejected)
            if choice is None:
                return False
            rejected.add(choice.file_id)
            content = await self._download(choice)
            if content is None:
                return False
            await asyncio.to_thread(self._picks.add, video, choice.file_id)
            placed = await self._place(video, language, choice, content, run_id, names, full, other)
            if placed is not _Placed.REFUSED:
                return placed is _Placed.SAVED
        return False

    async def _download(self, choice: SubtitleCandidate) -> bytes | None:
        """One subtitle's bytes. None when OpenSubtitles gave nothing usable for this one (the request
        goes on)."""
        try:
            link = await self._client.download_link(choice.file_id)
            self._quota = SubtitleQuota(
                remaining=link.remaining,
                allowed=self._quota.allowed,
                reset_at=link.reset_at or self._quota.reset_at,
            )
            if link.remaining is not None and link.remaining <= 0:
                self._quota_used_up(link.reset_at)
            return await self._client.fetch(link.link)
        except OpenSubtitlesError as exc:
            if isinstance(exc, QuotaExceeded) or not _is_one_off(exc):
                raise
            log.info("Subtitles: file %d: %s", choice.file_id, type(exc).__name__)
            return None

    async def _place(
        self,
        video: Path,
        language: str,
        choice: SubtitleCandidate,
        content: bytes,
        run_id: int | None,
        names: Sequence[str],
        full: bool,
        other: bool,
    ) -> _Placed:
        """Save a download next to the video: REFUSED when it is no use (the same text as a file there, or
        only the foreign lines: the caller takes the next candidate), GONE / FULL when it can't go there."""
        if not await asyncio.to_thread(fsops.exists, video):  # undone or moved meanwhile
            log.info("Subtitles: file %d: its video is gone", choice.file_id)
            return _Placed.GONE
        try:
            async with asyncio.timeout(READ_TIMEOUT_S):
                useless = await asyncio.to_thread(_is_no_use, video, language, content, names)
        except (TimeoutError, OSError):
            useless = None  # the folder didn't say: it is saved, as before
        if useless is not None:
            log.info("Subtitles: file %d: %s", choice.file_id, useless)
            return _Placed.REFUSED
        if not full:
            await _finish_even_if_cancelled(
                self._save(subtitle_path(video, language), content, run_id)
            )
            return _Placed.SAVED
        taken = {name.casefold() for name in names}
        for serial in range(1, SLOTS + 1):
            target = slot_path(video, language, serial)
            if target.name.casefold() in taken:
                continue
            if await _finish_even_if_cancelled(
                self._save(target, content, None if other else run_id)
            ):
                return _Placed.SAVED
        return _Placed.FULL

    async def _save(self, target: Path, content: bytes, run_id: int | None) -> bool:
        """Write it (journaled in `run_id` when that run is still kept). True when written now; False
        when one appeared there meanwhile (kept as it is, not journaled as ours)."""
        op = await self._pending(run_id, target)
        history = self._history
        try:
            stamp = await asyncio.to_thread(write_new_file, target, content)
        except OSError as exc:
            if op is not None and history is not None:
                await history.mark_failed(op, exc.strerror or type(exc).__name__)
            raise
        if op is not None and history is not None:
            if stamp is None:
                await history.mark_failed(op, "already there")
            else:
                await history.mark_done(op, size=stamp[0], mtime_ns=stamp[1])
        return stamp is not None

    async def _pending(self, run_id: int | None, target: Path) -> int | None:
        if run_id is None or self._history is None:
            return None
        try:
            if not await self._history.operations(run_id):
                return None  # the run left the history: nothing can undo it anyway
            return await self._history.record_pending(run_id, OpKind.CREATE_FILE, None, target)
        except Exception as exc:  # noqa: BLE001 - the journal never stops a subtitle
            log.warning("Subtitles: couldn't journal one (%s)", type(exc).__name__)
            return None

    def _quota_used_up(self, reset_at: datetime | None) -> None:
        self._quota = SubtitleQuota(
            remaining=0,
            allowed=self._quota.allowed,
            reset_at=reset_at or self._quota.reset_at or _next_midnight_utc(self._clock()),
        )


# --- the one-time carry ----------------------------------------------------------------------


def carried_types(for_what: SubtitlesFor) -> frozenset[TypeHint]:
    """The presets AirGrabber's "For" choice applies to."""
    if for_what is SubtitlesFor.SERIES:
        return frozenset({TypeHint.TV, TypeHint.AUTO})
    if for_what is SubtitlesFor.FILMS:
        return frozenset({TypeHint.MOVIE, TypeHint.AUTO})
    return frozenset(TypeHint)


async def carry_subtitles(
    settings: ForgeSettingsService, presets: PresetService, airgrabber: SettingsService
) -> None:
    """At Forge's start, once: whoever had automatic subtitles in AirGrabber keeps them, as the
    Subtitles extra on the presets it applied to. Marked as carried, so turning the extra off
    stays off. A failure is logged and tried at the next start; it never stops Forge."""
    if settings.current.subtitles_carried:
        return
    try:
        old = airgrabber.current
        if old.subtitles_enabled and old.subtitles_mode is SubtitlesMode.AUTO:
            types = carried_types(old.subtitles_for)
            for preset in await presets.list():
                if preset.type in types and not preset.options.subtitles:
                    options = preset.options.model_copy(update={"subtitles": True})
                    await presets.save(preset.model_copy(update={"options": options}))
            log.info("Automatic subtitles carried over to the presets")
        await settings.update(subtitles_carried=True)
    except Exception as exc:  # noqa: BLE001 - forge.db: tried again at the next start
        log.warning("Couldn't carry over the subtitle settings (%s)", type(exc).__name__)
