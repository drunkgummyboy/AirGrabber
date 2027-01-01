"""The video player's pure logic (`app/media_player.py`): no Tk, no VLC, stdlib only.

Times are in milliseconds. The spec's values (docs/player/2026-11-13-pc-player-design.md): the
controls fade after IDLE_S idle, AWAY_S with the pointer off the player (owner, 2026-11-15: quicker
than the first 3 s; not while paused or with the pointer on them), jumps of
JUMP_BACK_MS / JUMP_FORWARD_MS, the next episode countdown COUNTDOWN_S long, starting at Plex's
credits marker or NO_CREDITS_MS before the end; libVLC's end event only counts as the end
within END_SLACK_MS / END_SLACK_SHARE of it (`played_to_the_end`); the first window
WIDTH_SHARE of the work area, 16:9, centred, at most MAX_HEIGHT_SHARE tall. The mini player
(owner, 2026-11-14): MINI_SIZE in the bottom-right corner at first, flush against an edge it is
dropped near (`tucked`), kept in the video's own shape (`shape_ratio`; 16:9 until it is known), held while an edge
is dragged (borderless.py's WM_SIZING) and put right afterwards where that isn't live, never below nor above
`mini_limits`; Ctrl+H (`is_mini_key`). VLC's sync and speed
keys (round 2, item 20): G / H the subtitles, J / K the sound SYNC_STEP_MS earlier / later,
[ / ] through SPEEDS, = back to 1×; N / P the next / previous episode, A Fit / Fill, Ctrl+W
closes (`is_close_key`; Esc only leaves full screen or the mini player). Round 3 (owner,
2026-11-21, ideas from other players): D clearer voices (VOICE_BANDS), L a brighter picture
(BRIGHTNESS), T the sleep timer (SLEEP_STEPS), PgUp / PgDn the chapters (`chapter_step`), ? or
F1 the keys' list, the subtitles' size (SUBTITLE_SIZES) and height, a press held on the picture
plays at HOLD_RATE.
"""

from __future__ import annotations

import math
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from types import MappingProxyType

IDLE_S = 1.5
AWAY_S = 0.5  # the pointer off the player's window: the controls go sooner
JUMP_BACK_MS = 10_000
JUMP_FORWARD_MS = 30_000
COUNTDOWN_S = 10
NO_CREDITS_MS = 20_000
END_SLACK_MS = 60_000  # libVLC's end event counts as the end this close to it…
END_SLACK_SHARE = 0.05  # …or within this share of the length (the larger)
WIDTH_SHARE = 0.70
MAX_HEIGHT_SHARE = 0.90

OFF = "off"
"""Always pick's / a carried subtitle language's "no subtitles"."""

SUBTITLES_OFF = -1
"""`pick_track`'s answer for "subtitles off" (libVLC's track id for none)."""


def clock(ms: int) -> str:
    """A time as the controls show it: "1:12:40", "4:05" (never below "0:00")."""
    seconds = max(0, ms) // 1000
    hours, rest = divmod(seconds, 3600)
    minutes, seconds = divmod(rest, 60)
    if hours:
        return f"{hours}:{minutes:02d}:{seconds:02d}"
    return f"{minutes}:{seconds:02d}"


def controls_shown(
    idle_s: float, paused: bool, pointer_on_controls: bool, pointer_away: bool = False
) -> bool:
    """Whether the controls show: hidden after IDLE_S idle while playing (AWAY_S with the pointer
    off the player), never with the pointer on them."""
    limit = AWAY_S if pointer_away else IDLE_S
    return idle_s < limit or paused or pointer_on_controls


# -- tracks --------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Track:
    """An audio or subtitle track as libVLC lists it: its id, language code and name."""

    id: int
    language: str
    name: str


# The ways a track names its language (ISO 639-1, 639-2/B and /T, English, native and Dutch
# names) → the two-letter code. Anything else compares as itself, lowercased.
_LANGUAGES: tuple[tuple[str, ...], ...] = (
    ("en", "eng", "english", "engels"),
    ("nl", "dut", "nld", "dutch", "nederlands", "flemish", "vlaams"),
    ("de", "ger", "deu", "german", "deutsch", "duits"),
    ("fr", "fre", "fra", "french", "français", "francais", "frans"),
    ("es", "spa", "spanish", "español", "espanol", "castellano", "spaans"),
    ("it", "ita", "italian", "italiano", "italiaans"),
    ("pt", "por", "portuguese", "português", "portugues", "portugees"),
    ("sv", "swe", "swedish", "svenska", "zweeds"),
    ("da", "dan", "danish", "dansk", "deens"),
    ("no", "nor", "nob", "nno", "nb", "nn", "norwegian", "norsk", "noors"),
    ("fi", "fin", "finnish", "suomi", "fins"),
    ("pl", "pol", "polish", "polski", "pools"),
    ("tr", "tur", "turkish", "türkçe", "turks"),
    ("ru", "rus", "russian", "russisch"),
    ("ja", "jpn", "japanese", "japans"),
    ("ko", "kor", "korean", "koreaans"),
    ("zh", "chi", "zho", "chinese", "chinees", "mandarin", "cantonese"),
    ("ar", "ara", "arabic", "arabisch"),
    ("hi", "hin", "hindi"),
    ("he", "heb", "iw", "hebrew", "ivrit"),
    ("th", "tha", "thai"),
    ("uk", "ukr", "ukrainian", "oekraïens"),
    ("cs", "ces", "cze", "czech", "čeština", "tsjechisch"),
    ("fa", "fas", "per", "persian", "farsi"),
    ("tl", "fil", "tgl", "filipino", "tagalog"),
    ("id", "ind", "indonesian", "bahasa"),
    ("ms", "msa", "may", "malay"),
    ("hu", "hun", "hungarian", "magyar", "hongaars"),
    ("ro", "ron", "rum", "romanian", "română", "roemeens"),
    ("el", "ell", "gre", "greek", "ελληνικά", "grieks"),
    ("bg", "bul", "bulgarian", "bulgaars"),
    ("hr", "hrv", "croatian", "hrvatski", "kroatisch"),
    ("sr", "srp", "serbian", "srpski", "servisch"),
    ("sk", "slk", "slo", "slovak", "slovenčina", "slowaaks"),
    ("sl", "slv", "slovenian", "slovenščina", "sloveens"),
    ("vi", "vie", "vietnamese", "vietnamees"),
    ("bn", "ben", "bengali", "bangla"),
    ("ta", "tam", "tamil"),
    ("te", "tel", "telugu"),
    ("ur", "urd", "urdu"),
    ("ca", "cat", "catalan", "català", "catalaans"),
    ("is", "isl", "ice", "icelandic", "íslenska", "ijslands"),
    ("et", "est", "estonian", "eesti", "estisch"),
    ("lv", "lav", "latvian", "latviešu", "lets"),
    ("lt", "lit", "lithuanian", "lietuvių", "litouws"),
)
_ALIASES: Mapping[str, str] = {name: names[0] for names in _LANGUAGES for name in names}
_UNKNOWN = frozenset(("", "und", "unknown", "mis", "zxx", "mul"))
# Full names only (every code has at most three letters, every name at least four).
_NAMES: Mapping[str, str] = {name: key for name, key in _ALIASES.items() if len(name) > 3}
_WORD = re.compile(r"[^\W\d_]+")
_BRACKET = re.compile(r"\[([^\[\]]*)\]\s*$")


def language_key(text: str) -> str:
    """`text`'s language as one key ("eng", "English", "en-US" → "en"; "" when unknown)."""
    word = text.strip().lower()
    word = re.split(r"[-_]", word, maxsplit=1)[0]
    if word in _UNKNOWN:
        return ""
    return _ALIASES.get(word, word)


def _speaks(track: Track, key: str) -> bool:
    own = language_key(track.language)
    if own:
        return own == key
    # No language on the track: its name may say it. libVLC's "Track 2 - [Dutch]" first: the
    # bracket at the end, read whole.
    name = track.name.lower()
    bracket = _BRACKET.search(name)
    if bracket:
        text = bracket.group(1)
        if language_key(text) == key:
            return True
        name = text
    # Otherwise only a language's full name among the words, never a code: "en", "it", "no",
    # "dan" are everyday words ("Ondertitels voor doven en slechthorenden").
    return any(_NAMES.get(word) == key for word in _WORD.findall(name))


def _find(tracks: Sequence[Track], language: str, subtitles: bool) -> int | None:
    if language.strip().lower() == OFF:
        return SUBTITLES_OFF if subtitles else None
    key = language_key(language)
    if not key:
        return None
    return next((track.id for track in tracks if _speaks(track, key)), None)


def pick_track(
    tracks: Sequence[Track], rule: str, carried: str, *, subtitles: bool = False
) -> int | None:
    """The track to switch to at a video's start, or None to keep the file's default.

    The language picked by hand in the episode before (`carried`) first, then Always pick
    (`rule`). "off" means no subtitles: SUBTITLES_OFF when picking `subtitles`, passed over for
    audio. A language no track has is passed over.
    """
    for language in (carried, rule):
        found = _find(tracks, language, subtitles)
        if found is not None:
            return found
    return None


# -- the sound a video starts in ---------------------------------------------------------------------

# A track that is no sound track for watching: the director's / cast's commentary, audio description for the blind
# (libVLC's names carry whatever title the file's maker gave the track).
_EXTRA_SOUND = re.compile(
    r"comment|kommentar|descri|beschrijving|\bad\b|visually|impaired|blind|narrat|isolated|karaoke", re.IGNORECASE
)


def track_language(track: Track) -> str:
    """The language `track` is in as one key ("en"), from its own language, else the end of its name
    ("Track 2 - [English]"), else a language's full name among its words; "" when nothing names it."""
    own = language_key(track.language)
    if own:
        return own
    name = track.name.lower()
    bracket = _BRACKET.search(name)
    if bracket:
        found = language_key(bracket.group(1))
        if found:
            return found
        name = bracket.group(1)
    for word in _WORD.findall(name):
        if word in _NAMES:
            return _NAMES[word]
    return ""


def pick_start_audio(
    tracks: Sequence[Track], current: int | None, prefer: Sequence[str], fine: Sequence[str]
) -> int | None:
    """The sound track to switch to before anything was chosen, or None to keep the file's own.

    `current` is the track libVLC started with (the file's default, else its first; None: not known, the first
    of `tracks`). It stays when its language isn't named, is one of `fine` (what the person understands) or is
    `prefer`'s first (the title's own language). Else the first of `prefer` the file has, never a commentary or
    an audio description track; none of them in the file: the file's own."""
    wanted = [key for key in (language_key(code) for code in prefer) if key]
    if not wanted or not tracks:
        return None
    own = next((track for track in tracks if track.id == current), tracks[0])
    language = track_language(own)
    if language == wanted[0] or language in {language_key(code) for code in fine}:
        return None
    if language not in _ALIASES.values():
        return None  # not named, or a language this player has no name for: the file's own sound
    for key in wanted:
        for track in tracks:
            if track_language(track) == key and not _EXTRA_SOUND.search(track.name):
                return None if track.id == own.id else track.id
    return None


# -- markers -------------------------------------------------------------------------------------


def intro_button(position_ms: int, intro: tuple[int, int] | None) -> bool:
    """Whether "Skip intro" shows: during Plex's intro marker (start included, end not)."""
    return intro is not None and intro[0] <= position_ms < intro[1]


def countdown_from(duration_ms: int, credits_ms: int | None) -> int:
    """Where the next episode countdown starts: the credits, else NO_CREDITS_MS before the end
    (also for a credits start outside the video, or while its length is unknown)."""
    if credits_ms is not None and 0 <= credits_ms < duration_ms:
        return credits_ms
    return max(0, duration_ms - NO_CREDITS_MS)


def played_to_the_end(position_ms: int, duration_ms: int, credits_ms: int | None) -> bool:
    """Whether libVLC's end event, the last real position at `position_ms`, is the video's end:
    within END_SLACK_MS or END_SLACK_SHARE of its length (the larger), or past where the next
    episode countdown starts. libVLC says "ended" too when a read fails part-way (a share or
    Wi-Fi gone, a cut-off file): that is no end, nor is anything while the length is unknown."""
    if duration_ms <= 0:
        return False
    slack = max(END_SLACK_MS, round(duration_ms * END_SLACK_SHARE))
    return position_ms >= duration_ms - slack or position_ms >= countdown_from(
        duration_ms, credits_ms
    )


# -- keys and the window -------------------------------------------------------------------------

_KEYS = {
    "space": "pause",
    "f": "fullscreen",
    "Escape": "escape",
    "Left": "back",
    "Right": "forward",
    "Up": "louder",
    "Down": "softer",
    "m": "mute",
    "v": "subtitle_track",
    "b": "audio_track",
    "g": "subtitles_earlier",
    "h": "subtitles_later",  # Ctrl+H is the mini player (`is_mini_key`, checked first)
    "j": "audio_earlier",
    "k": "audio_later",
    "bracketleft": "slower",
    "bracketright": "faster",
    "equal": "normal_speed",
    "n": "next",
    "p": "previous",
    "a": "aspect",
    "d": "voices",
    "l": "brighter",
    "t": "sleep",
    "s": "screenshot",
    "r": "loop",
    "Prior": "previous_chapter",  # Page Up
    "Next": "next_chapter",  # Page Down
    "question": "shortcuts",
    "F1": "shortcuts",
}
KEYS: Mapping[str, str] = MappingProxyType(
    _KEYS | {keysym.upper(): action for keysym, action in _KEYS.items() if len(keysym) == 1}
)
"""Tk keysym → action, as in VLC (a letter with Shift or Caps Lock acts the same)."""


SHAPES = ("", "16:9", "4:3", "21:9", "1:1")  # the picture's shape for a stretched file ("": the video's own)
SYNC_STEP_MS = 50  # G / H, J / K: the subtitles' or the sound's delay changes this much
SPEEDS = (0.5, 0.75, 1.0, 1.25, 1.5, 2.0)  # [ / ] step through these; = back to 1.0


def signed_ms(ms: int) -> str:
    """A delay as its notice shows it: "+150", "−50" (a real minus), "0"."""
    if ms > 0:
        return f"+{ms}"
    if ms < 0:
        return f"−{-ms}"
    return "0"


def next_speed(rate: float, step: int) -> float:
    """The speed after `rate` in SPEEDS (`step` 1 up, -1 down); the last / first stays."""
    if step > 0:
        return next((speed for speed in SPEEDS if speed > rate + 1e-9), SPEEDS[-1])
    return next((speed for speed in reversed(SPEEDS) if speed < rate - 1e-9), SPEEDS[0])


def speed_text(rate: float, mark: str = ".") -> str:
    """A speed as its notice shows it ("1.25", "1", "0,5" with `mark` ",")."""
    return f"{rate:g}".replace(".", mark)


def fill_aspect(width: int, height: int) -> str | None:
    """The window's shape as libVLC's crop takes it ("16:9" for 1920×1080); None while it has
    no size."""
    if width <= 0 or height <= 0:
        return None
    common = math.gcd(width, height)
    return f"{width // common}:{height // common}"


def first_geometry(work: tuple[int, int, int, int]) -> tuple[int, int, int, int]:
    """The first window's (x, y, width, height) in the work area (x, y, width, height):
    WIDTH_SHARE of its width, 16:9, at most MAX_HEIGHT_SHARE of its height, centred."""
    left, top, width, height = work
    w = width * WIDTH_SHARE
    h = w * 9 / 16
    if h > height * MAX_HEIGHT_SHARE:
        h = height * MAX_HEIGHT_SHARE
        w = h * 16 / 9
    w_px, h_px = round(w), round(h)
    return (left + (width - w_px) // 2, top + (height - h_px) // 2, w_px, h_px)


# -- the mini player -----------------------------------------------------------------------------

Rect = tuple[int, int, int, int]  # x, y, width, height (physical pixels)

# In customtkinter's units (times Windows' scaling for pixels): the first size, the least, the
# room left to the work area's edges in a corner, and how near a corner a drop tucks it in.
MINI_SIZE = (480, 270)
MINI_LEAST = (400, 225)
# The largest (owner, 2026-11-29): MINI_MOST, and never wider than MINI_MOST_SHARE of the work
# area (a small screen), kept 16:9.
MINI_MOST = (800, 450)
MINI_MOST_SHARE = 0.5
MINI_GAP = 16
MINI_REACH = 48
_CONTROL = 0x0004  # Tk's Control bit in an event's state


def first_mini(work: Rect, scale: float) -> Rect:
    """The mini player's first place: MINI_SIZE, in the work area's bottom-right corner."""
    left, top, width, height = work
    w, h = round(MINI_SIZE[0] * scale), round(MINI_SIZE[1] * scale)
    gap = round(MINI_GAP * scale)
    return (left + width - w - gap, top + height - h - gap, w, h)


def mini_most(work: Rect, scale: float) -> tuple[int, int]:
    """The mini player's largest size in pixels: MINI_MOST, at most MINI_MOST_SHARE of the work
    area's width, 16:9; never below MINI_LEAST."""
    width = min(round(MINI_MOST[0] * scale), round(work[2] * MINI_MOST_SHARE))
    width = max(width, round(MINI_LEAST[0] * scale))
    return (width, round(width * 9 / 16))


def tucked(rect: Rect, work: Rect, scale: float) -> Rect:
    """`rect` dropped near an edge of the work area (within MINI_REACH of it) or past it: moved
    flush against that edge (owner, 2026-11-29: no gap), each way on its own, so near a corner
    it sits in the corner. Anywhere else: where it was dropped."""
    x, y, w, h = rect
    left, top, width, height = work
    reach = round(MINI_REACH * scale)

    def flush(at: int, size: int, start: int, length: int) -> int:
        low, high = start, start + length - size
        if at <= low + reach:
            return low
        if at >= high - reach:
            return high
        return at

    return (flush(x, w, left, width), flush(y, h, top, height), w, h)


WIDE = 16 / 9  # the shape before a video's own is known, and for sound alone
MINI_FLOOR = 300  # the narrowest the mini player gets (CTk units): the controls need the room
SHAPE_LEAST, SHAPE_MOST = 0.5, 3.0  # the shapes taken (width / height): 1:2 to 3:1


def shape_ratio(video: tuple[int, int], chosen: str = "") -> float:
    """The shape (width / height) the mini player keeps: the picture shape the person chose
    ("16:9", "4:3"…), else the video's own (`video`: its width and height as libVLC says, 0 while
    unknown), else WIDE. Kept within SHAPE_LEAST..SHAPE_MOST (a broken size can't make a sliver)."""
    ratio = 0.0
    parts = chosen.split(":")
    if len(parts) == 2 and parts[0].isdigit() and parts[1].isdigit() and int(parts[1]) > 0:
        ratio = int(parts[0]) / int(parts[1])
    elif video[0] > 0 and video[1] > 0:
        ratio = video[0] / video[1]
    if ratio <= 0:
        return WIDE
    return min(max(ratio, SHAPE_LEAST), SHAPE_MOST)


def mini_limits(
    ratio: float, work: Rect, scale: float
) -> tuple[tuple[int, int], tuple[int, int]]:
    """The mini player's smallest and largest size (pixels) in shape `ratio`: for a wide picture
    (16:9 and wider) MINI_LEAST's width up to `mini_most`'s width, for a taller one MINI_LEAST's
    height up to `mini_most`'s height, so a 2.39:1 film is 400 x 167 at least, not 400 x 225. Never
    narrower than MINI_FLOOR, and the most never below the least."""
    most_w, most_h = mini_most(work, scale)
    least_w = round(MINI_LEAST[0] * scale) if ratio >= WIDE else round(MINI_LEAST[1] * scale * ratio)
    least_w = max(least_w, round(MINI_FLOOR * scale))
    least = (least_w, round(least_w / ratio))
    big_w = most_w if ratio >= WIDE else round(most_h * ratio)
    if big_w <= least_w:
        return least, least
    return least, (big_w, round(big_w / ratio))


def anchored(rect: Rect, size: tuple[int, int], work: Rect) -> Rect:
    """`rect` made `size` big, keeping the corner or edge it is nearest in the work area `work`:
    the right edge when its middle is in the right half, else the left; the same below and above."""
    x, y, width, height = rect
    left, top, work_w, work_h = work
    new_w, new_h = size
    if x + width / 2 > left + work_w / 2:
        x += width - new_w
    if y + height / 2 > top + work_h / 2:
        y += height - new_h
    return (x, y, new_w, new_h)


def mini_shape(
    size: tuple[int, int],
    before: tuple[int, int],
    least: tuple[int, int],
    most: tuple[int, int] | None = None,
    ratio: float = WIDE,
) -> tuple[int, int]:
    """A resized mini player back to shape `ratio` (16:9 unless a video says otherwise), from the
    side that changed more since `before` (the width when both did as much), at least `least`
    and at most `most` (both in that shape: `mini_limits`)."""
    width, height = size
    if abs(height - before[1]) > abs(width - before[0]):
        width = round(height * ratio)
    else:
        height = round(width / ratio)
    if width < least[0] or height < least[1]:
        return least
    if most is not None and (width > most[0] or height > most[1]):
        return most
    return (width, height)


def is_mini_key(keysym: str, state: int) -> bool:
    """Ctrl+H: VLC's minimal interface, here the mini player."""
    return bool(state & _CONTROL) and keysym in ("h", "H")


def is_close_key(keysym: str, state: int) -> bool:
    """Ctrl+W: closes the player (Esc doesn't, as in VLC)."""
    return bool(state & _CONTROL) and keysym in ("w", "W")


# -- round 3: sound, picture, sleep timer, chapters ----------------------------------------------

# Clearer voices (D): libVLC's 10-band equalizer (60, 170, 310, 600 Hz, 1, 3, 6, 12, 14, 16 kHz)
# with the rumble and booms down and the voices' range up, in dB; instant, for every video.
VOICE_BANDS = (-9.0, -7.0, -3.0, 1.0, 4.0, 5.0, 3.0, 0.0, -1.0, -2.0)
VOICE_PREAMP = 2.0
# Brighter picture (L): off, brighter, brightest as libVLC's adjust filter's (brightness, gamma);
# the gamma lifts the dark parts most, the brightness also works with a graphics card's decoding.
BRIGHTNESS = ((1.0, 1.0), (1.08, 1.35), (1.16, 1.7))
# The subtitles' size (sub-text-scale, %): small, normal, large, extra large; raised: this many
# pixels higher than libVLC's own place (sub-margin).
SUBTITLE_SIZES = (75, 100, 130, 165)
NORMAL_SIZE = 1
RAISED_MARGIN = 120
# The sleep timer (T steps through, the More menu chooses): minutes of playing, or SLEEP_END:
# the end of this video. In its last SLEEP_FADE_S the sound fades, then the video pauses.
SLEEP_END = -1
SLEEP_STEPS = (0, 15, 30, 45, 60, 90, SLEEP_END)  # 0: off
SLEEP_FADE_S = 15.0
# A press held still on the picture this long plays at HOLD_RATE until it is let go.
HOLD_MS = 450
HOLD_RATE = 2.0
CHAPTER_BACK_MS = 3_000  # PgUp this far into a chapter: its start again, else the one before


# Round 4 (owner, 2026-11-21): the sound up to VOLUME_MAX (libVLC amplifies above 100).
VOLUME_MAX = 150


def ends_at(now_s: float, position_ms: int, duration_ms: int, rate: float) -> float | None:
    """When the video ends (seconds since the epoch, as `now_s`) at this speed; None while its
    length is unknown."""
    if duration_ms <= 0:
        return None
    left_s = max(0, duration_ms - position_ms) / 1000 / (rate if rate > 0 else 1.0)
    return now_s + left_s


def credits_button(
    position_ms: int, duration_ms: int, credits_ms: int | None, has_next: bool
) -> bool:
    """Skip credits shows from Plex's credits marker on, for a video no next episode follows
    (a film, a show's last episode: those have the countdown instead)."""
    if has_next or credits_ms is None or duration_ms <= 0:
        return False
    return credits_ms <= position_ms < duration_ms - 2_000 and credits_ms < duration_ms


def device_gone(previous: str | None, current: str | None, previous_active: bool) -> bool:
    """Windows' default sound output changed because the one before went away (Bluetooth
    headphones off, a cable out), not because another was picked or plugged in."""
    return previous is not None and current != previous and not previous_active


def next_sleep(current: int) -> int:
    """T: the sleep timer's next step after `current` (SLEEP_STEPS; one not in it: off)."""
    if current not in SLEEP_STEPS:
        return SLEEP_STEPS[0]
    return SLEEP_STEPS[(SLEEP_STEPS.index(current) + 1) % len(SLEEP_STEPS)]


def faded_volume(volume: int, left_s: float) -> int:
    """The sound in the sleep timer's last SLEEP_FADE_S: down to 0 as `left_s` reaches 0."""
    if left_s >= SLEEP_FADE_S:
        return volume
    return max(0, round(volume * max(0.0, left_s) / SLEEP_FADE_S))


Chapter = tuple[int, str]  # (start, ms; its name: "" when the file gives none)


def chapter_index(chapters: Sequence[Chapter], ms: int) -> int | None:
    """The chapter `ms` is in (None without chapters, or before the first)."""
    found = None
    for index, (start, _name) in enumerate(chapters):
        if start <= ms:
            found = index
        else:
            break
    return found


def chapter_step(chapters: Sequence[Chapter], ms: int, step: int) -> int | None:
    """PgDn (`step` 1): the next chapter's start; PgUp (-1): this chapter's start once past its
    first CHAPTER_BACK_MS, else the one before's. None: no chapter that way."""
    if not chapters:
        return None
    index = chapter_index(chapters, ms)
    if step > 0:
        following = 0 if index is None else index + 1
        return chapters[following][0] if following < len(chapters) else None
    if index is None:
        return None
    start = chapters[index][0]
    if ms - start >= CHAPTER_BACK_MS or index == 0:
        return start
    return chapters[index - 1][0]
