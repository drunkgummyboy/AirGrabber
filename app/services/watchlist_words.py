"""The film cards' words, shared by the window (app/ui/watchlist_cards.py, app/ui/media_cards.py) and the desktop
app's watchlist (app/services/phone/watchlist.py, hello's `watchlist_words`), so both say the same: "Out now",
"Waiting for a good release (searched 2 h ago)", "Downloaded 17 Nov", the "not yet" button's "⬇ 12 Nov" / "🎬 16 Dec"
/ "⬇ ~30 Nov" and their tips. Moved here from the window's modules on 2026-11-30; no Tk."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime
from typing import Literal

from app.i18n import N_, month_short, t, tn
from app.models import WatchlistEntry
from app.services.watchlist import GIVE_UP_AFTER, available_on, is_out

OUT_TO_DOWNLOAD_TEXT = N_("Out to download on {date}")
IN_CINEMAS_TEXT = N_("In cinemas from {date}; not out to download yet")
NOT_OUT_TEXT = N_("Not out yet")  # where "Not Released" / "Release date unknown" won't fit
OUT_NOW_TEXT = N_("Out now")
WAITING_TEXT = N_("Waiting for a good release")
UNKNOWN_TEXT = N_("Release date unknown")
GAVE_UP_SHORT = N_("No good release found")
GUESS_TEXT = N_("~{date}")  # the "not yet" button's date when it is AirGrabber's own guess
DOWNLOADED_TEXT = N_("Downloaded")  # under the title of a film downloaded already (no date)
DOWNLOADED_ON_TEXT = N_("Downloaded {date}")  # … on that day ("Downloaded 17 Nov")

Tone = Literal["soon", "out", "waiting", "gave_up", "downloaded"]
# later: the grey "not yet" button with the date; again: "Download again…" (downloaded already)
BottomRow = Literal["later", "download", "again"]
# The icon before a "not yet" date (app/ui/download_control.py's DateIcon).
DateIcon = Literal["cinema", "download"]


def release_day(day: date, today: date) -> str:
    """"12 Nov", with the year when it isn't this year's."""
    text = f"{day:%d} {month_short(day)}"
    return text if day.year == today.year else f"{text} {day:%Y}"


def searched_ago(last_try: datetime, now: datetime) -> str:
    """"just now", "25 min ago", "2 h ago", "1 day ago", "3 days ago"."""
    seconds = max(0.0, (now - last_try).total_seconds())
    if seconds < 60:
        return t("just now")
    if seconds < 3600:
        return t("{n} min ago", n=int(seconds // 60))
    if seconds < 86400:
        return t("{n} h ago", n=int(seconds // 3600))
    return tn("{n} day ago", "{n} days ago", int(seconds // 86400))


@dataclass(frozen=True, slots=True)
class ReleaseDate:
    """When a film that isn't out yet comes out, as its "not yet" button shows it: the date
    after a drawn icon (the download arrow: out to download; the clapperboard: in cinemas),
    shorter forms where the longest won't fit, and the words for its hover tip."""

    texts: tuple[str, ...]
    icon: DateIcon | None
    tip: str


def release_date(entry: WatchlistEntry, today: date) -> ReleaseDate:
    """TMDB's digital release: ⬇ "12 Nov". Only a cinema release, still ahead: 🎬 "16 Dec".
    The cinema release has been: ⬇ "~30 Nov", AirGrabber's own guess (`available_on`, the
    day it starts looking). No date: "Release date unknown" / "Not out yet", no icon."""
    if entry.digital_release is not None:
        day = release_day(entry.digital_release, today)
        return ReleaseDate((day,), "download", t(OUT_TO_DOWNLOAD_TEXT, date=day))
    theatrical = entry.theatrical_release or entry.movie.release_date
    if theatrical is not None and theatrical > today:
        day = release_day(theatrical, today)
        tip = t(IN_CINEMAS_TEXT, date=day)
        return ReleaseDate((day,), "cinema", tip)
    expected = available_on(entry)
    if expected is None or theatrical is None:
        return ReleaseDate((t(UNKNOWN_TEXT), t(NOT_OUT_TEXT)), None, "")
    day = release_day(expected, today)
    tip = t(
        "Expected to download around {date}, about 2 months after the cinema ({cinema})",
        date=day,
        cinema=release_day(theatrical, today),
    )
    return ReleaseDate((t(GUESS_TEXT, date=day),), "download", tip)


def release_text(entry: WatchlistEntry, today: date) -> str:
    """When a film that isn't out yet comes out, in words: the button's tip, or its text when
    there is no date."""
    when = release_date(entry, today)
    return when.tip or when.texts[0]


@dataclass(frozen=True, slots=True)
class WatchStatus:
    """What a watchlist card says about its film, and what its row offers."""

    text: str
    tone: Tone
    bottom: BottomRow
    auto: bool  # the ⋯ menu offers "Download when it's out"
    short: tuple[str, ...] = ()  # shorter forms of `text`, for where it won't fit
    icon: DateIcon | None = None  # not out yet: the icon before the date
    tip: str = ""  # not out yet: the date in words, the button's hover tip

    @property
    def texts(self) -> tuple[str, ...]:
        """`text` and its shorter forms, longest first."""
        return (self.text, *self.short)


def watch_status(entry: WatchlistEntry, today: date, now: datetime) -> WatchStatus:
    """Downloaded already → "Downloaded" + "Download again…", no toggle; given up → "No good
    release found in 30 days" + Download; not out yet → when it comes out on the "not yet"
    button, the menu's toggle; out and looked for automatically → "Waiting for a good release
    (searched 2 h ago)" + Download, the menu's toggle; out and not looked for → "Out now" +
    Download."""
    if entry.downloaded:
        return WatchStatus(downloaded_text(entry, today), "downloaded", "again", auto=False)
    if entry.gave_up:
        text = t("No good release found in {days} days", days=GIVE_UP_AFTER.days)
        return WatchStatus(text, "gave_up", "download", auto=False, short=(t(GAVE_UP_SHORT),))
    if not is_out(entry, today):
        when = release_date(entry, today)
        full, *short = when.texts
        return WatchStatus(
            full, "soon", "later", auto=True, short=tuple(short), icon=when.icon, tip=when.tip
        )
    if entry.auto_download:
        text = t(WAITING_TEXT)
        if entry.last_try is None:
            return WatchStatus(text, "waiting", "download", auto=True)
        ago = searched_ago(entry.last_try, now)
        searched = t("{status} (searched {ago})", status=text, ago=ago)
        return WatchStatus(searched, "waiting", "download", auto=True, short=(text,))
    return WatchStatus(t(OUT_NOW_TEXT), "out", "download", auto=False)


def downloaded_text(entry: WatchlistEntry, today: date) -> str:
    """"Downloaded 17 Nov" (its latest grab, the local day; with the year when it isn't this
    year's); "Downloaded" when the moment isn't known."""
    if entry.downloaded_at is None:
        return t(DOWNLOADED_TEXT)
    day = entry.downloaded_at.astimezone().date()
    return t(DOWNLOADED_ON_TEXT, date=release_day(day, today))


def downloaded_line(*, library: bool, marked: bool) -> bool:
    """Whether a downloaded film's card says "Downloaded 17 Nov" under its title: only while
    there is a library, and not when its cover has the library mark (that says it); else the
    year and rating."""
    return library and not marked
