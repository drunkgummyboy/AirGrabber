"""User preferences: stored as key/value rows, validated as a single model."""

from __future__ import annotations

import math
import re
from enum import StrEnum
from pathlib import Path
from datetime import datetime
from collections.abc import Mapping
from typing import Annotated, Any, Literal
from urllib.parse import urlsplit

from pydantic import (
    AfterValidator,
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    PlainSerializer,
    SecretStr,
    ValidationInfo,
    field_validator,
    model_validator,
)

from app.i18n import N_, Language, t
from app.models.types import UtcDatetime
from app.windows_user import downloads_folder


class QualityProfile(StrEnum):
    ANY = "Any"
    HD = "720p"
    FULL_HD = "1080p"
    UHD = "2160p"
    HEVC = "x265"


# Plain names for the quality profiles, in the Settings window's menu order (shown through t();
# the phone's Settings gets them in English, app/services/phone/settings.py). The stored values
# stay QualityProfile's.
QUALITY_NAMES: dict[QualityProfile, str] = {
    QualityProfile.FULL_HD: N_("Full HD (1080p)"),
    QualityProfile.HD: N_("HD (720p)"),
    QualityProfile.UHD: N_("4K (2160p)"),
    QualityProfile.HEVC: N_("Smaller files (1080p x265)"),
    QualityProfile.ANY: N_("Any quality"),
}


class DownloadMode(StrEnum):
    APP = "app"  # open the .torrent / magnet in the torrent program on this PC
    REMOTE = "remote"  # send the .torrent / magnet to the torrent program on a NAS or another PC
    # Save the .torrent into `download_dir`; a magnet-only release goes to the remote program.
    FOLDER = "folder"


class RemoteKind(StrEnum):
    """The torrent program on a NAS or another computer (`remote_*` settings)."""

    SYNOLOGY = "synology"  # Synology Download Station (DSM Web API)
    QBITTORRENT = "qbittorrent"  # qBittorrent's Web UI (Web API v2)
    TRANSMISSION = "transmission"  # Transmission's RPC

    @property
    def program(self) -> str:
        """Its short name in messages: "Sent to qBittorrent"."""
        return _PROGRAM_NAMES[self]


_PROGRAM_NAMES = {
    RemoteKind.SYNOLOGY: "Download Station",
    RemoteKind.QBITTORRENT: "qBittorrent",
    RemoteKind.TRANSMISSION: "Transmission",
}


def remote_ready(kind: RemoteKind, url: str, username: str, password: str) -> bool:
    """Whether these settings are enough to reach the program: an address, plus a DSM account
    for Download Station (qBittorrent and Transmission may run without a sign-in)."""
    if not url.strip():
        return False
    return kind is not RemoteKind.SYNOLOGY or bool(username.strip() and password)


# Subtitle languages offered in Settings: OpenSubtitles' code -> plain name, in menu order (the
# names in English; Settings shows them through t()).
# OpenSubtitles uses ISO 639-1 codes, plus pt-PT / pt-BR and zh-CN / zh-TW.
SUBTITLE_LANGUAGES: dict[str, str] = {
    "en": N_("English"),
    "nl": N_("Dutch"),
    "de": N_("German"),
    "fr": N_("French"),
    "es": N_("Spanish"),
    "it": N_("Italian"),
    "pt-PT": N_("Portuguese"),
    "pt-BR": N_("Portuguese (Brazil)"),
    "sv": N_("Swedish"),
    "da": N_("Danish"),
    "no": N_("Norwegian"),
    "fi": N_("Finnish"),
    "pl": N_("Polish"),
    "cs": N_("Czech"),
    "hu": N_("Hungarian"),
    "ro": N_("Romanian"),
    "el": N_("Greek"),
    "tr": N_("Turkish"),
    "ru": N_("Russian"),
    "uk": N_("Ukrainian"),
    "ar": N_("Arabic"),
    "he": N_("Hebrew"),
    "hi": N_("Hindi"),
    "id": N_("Indonesian"),
    "ja": N_("Japanese"),
    "ko": N_("Korean"),
    "zh-CN": N_("Chinese (simplified)"),
    "zh-TW": N_("Chinese (traditional)"),
}
_LANGUAGE_CODES = {code.lower(): code for code in SUBTITLE_LANGUAGES}


def _subtitle_languages(value: Any) -> Any:
    """Known codes in their canonical spelling ("pt-br" -> "pt-BR"), without repeats, in the
    order given; unknown codes are dropped. A comma-separated string is accepted too."""
    if isinstance(value, str):
        value = [part for part in value.split(",")]
    if not isinstance(value, (list, tuple)):
        return value
    codes: list[str] = []
    for item in value:
        code = _LANGUAGE_CODES.get(str(item).strip().lower())
        if code is not None and code not in codes:
            codes.append(code)
    return tuple(codes)


SubtitleLanguages = Annotated[tuple[str, ...], BeforeValidator(_subtitle_languages)]


class Weekday(StrEnum):
    MONDAY = "Monday"
    TUESDAY = "Tuesday"
    WEDNESDAY = "Wednesday"
    THURSDAY = "Thursday"
    FRIDAY = "Friday"
    SATURDAY = "Saturday"
    SUNDAY = "Sunday"

    @property
    def weekday(self) -> int:
        """0 = Monday, matching date.weekday()."""
        return list(Weekday).index(self)


class CardSize(StrEnum):
    """How big the poster cards (Movies, Discover, search results, the watchlist) and the My
    shows cards are drawn, smallest first. XL is the original size; M is the default."""

    XS = "xs"
    S = "s"
    M = "m"
    L = "l"
    XL = "xl"


class ThemeMode(StrEnum):
    """AirGrabber's look (Settings → Looks → Theme): like Windows' app mode (the default, also
    for settings stored before there was a choice), always dark or always light."""

    SYSTEM = "system"
    DARK = "dark"
    LIGHT = "light"


class TextSize(StrEnum):
    """Settings › Looks › Text size: every text a little larger, apart from Windows' scaling
    (app/ui/theme.py's `apply_text_size`, at the next start)."""

    NORMAL = "normal"
    LARGE = "large"
    LARGER = "larger"


class Accent(StrEnum):
    """AirGrabber's accent colour (Settings → Looks; the palettes in app/ui/palettes.py): the
    buttons, chosen items, links and a slight tint of the backgrounds. Slate, the slate blue it
    always had, is the default. Applied once at startup: a change takes a restart."""

    SLATE = "slate"
    OCEAN = "ocean"
    PETROL = "petrol"
    TEAL = "teal"
    SAGE = "sage"
    INDIGO = "indigo"
    PLUM = "plum"
    ROSE = "rose"
    MOCHA = "mocha"
    GRAPHITE = "graphite"


def _theme_mode(value: Any) -> Any:
    """Any stored value AirGrabber doesn't know (a newer version's) follows Windows."""
    if isinstance(value, str):
        text = value.strip().lower()
        return text if text in {mode.value for mode in ThemeMode} else ThemeMode.SYSTEM
    return value


def _language(value: Any) -> Any:
    """A language this version doesn't know (a newer version's) is English."""
    if isinstance(value, str):
        text = value.strip().lower()
        return text if text in {language.value for language in Language} else Language.EN
    return value


class TrackedSort(StrEnum):
    """The order of the My shows grid (app/ui/views/tracked_view.py)."""

    NAME = "name"  # A–Z
    NEXT_EPISODE = "next_episode"  # the soonest next episode first, shows without one last
    RECENT = "recent"  # the latest download first, shows never downloaded last


class TrackedFilter(StrEnum):
    """Which shows the My shows grid shows."""

    ALL = "all"
    MISSING = "missing"  # with missing episodes (offered only with Plex; else counts as ALL)
    AUTO = "auto"  # automatic downloads on
    ENDED = "ended"


class SubtitlesMode(StrEnum):
    """When AirGrabber used to fetch subtitles: read only by MediaForge's one-time carry."""

    AUTO = "auto"  # the periodic runs fetch them for every new download (the default)
    ASK = "ask"  # only when asked


class HearingImpaired(StrEnum):
    """Subtitles that also describe sounds: which to pick when OpenSubtitles has both."""

    AVOID = "avoid"  # the default (and the rule before there was a choice)
    PREFER = "prefer"
    EITHER = "either"  # whichever fits best otherwise


class SubtitlesFor(StrEnum):
    """Which downloads AirGrabber used to fetch subtitles for: read only by MediaForge's
    one-time carry."""

    BOTH = "both"
    SERIES = "series"
    FILMS = "films"


class CalendarLayout(StrEnum):
    """Settings → Pages → Calendar."""

    WEEKS = "weeks"  # the grid of whole weeks (1-5 of them)
    ROLLING = "rolling"  # one row with today in the middle (`library.rolling_range`)


class InfoLayout(StrEnum):
    """How a film's or series' info window shows its releases (app/ui/title_info.py): beside
    the info (the default) or in tabs under it. A window reads it when it opens."""

    SIDE = "side"  # the info in a column on the left, the releases (or episodes) on the right
    TABS = "tabs"  # the info on top, then tabs: (Episodes,) Releases, Cast


class LibraryViewChoice(StrEnum):
    """Library page → "Show my library as" (owner, 2026-12-10), a choice only with both Plex and
    the folder library (app/services/plex_library.py)."""

    TWO = "two"  # two parts, Plex and Downloaded, never mixed (the default)
    ONE = "one"  # one list: a title in both shows once, matched by its TMDB id


class PlayIn(StrEnum):
    """Settings → Playing → Play in: what Play opens a film or episode from Plex in
    (docs/player/2026-11-13-pc-player-design.md)."""

    AIRGRABBER = "airgrabber"  # AirGrabber's own player (app/media_player.py)
    VLC = "vlc"  # VLC, as before


def _known[E: StrEnum](kind: type[E], default: E) -> Any:
    """A before-validator: a stored value this version doesn't know (a newer version's) is
    `default`."""

    def check(value: Any) -> Any:
        if isinstance(value, str):
            text = value.strip().lower()
            return text if text in {member.value for member in kind} else default
        return value

    return BeforeValidator(check)


def _split_csv(value: Any) -> Any:
    if isinstance(value, str):
        return tuple(part.strip().lower() for part in value.split(",") if part.strip())
    return value


KeywordList = Annotated[tuple[str, ...], BeforeValidator(_split_csv)]


AUTO_WAIT_CHOICES = (1, 2, 4, 6, 12)  # hours, Settings › Automatic


def _wait_hours(value: Any) -> Any:
    """A wait the choices don't have (a newer version's, a hand-edited one) is the nearest one."""
    try:
        hours = int(value)
    except (TypeError, ValueError):
        return 2
    return min(AUTO_WAIT_CHOICES, key=lambda choice: abs(choice - hours))


STUCK_CHOICES = (0, 3, 6, 12, 24)  # hours, Settings › Automatic; 0 = never swap


def _stuck_hours(value: Any) -> Any:
    """A swap time the choices don't have is the nearest one."""
    try:
        hours = int(value)
    except (TypeError, ValueError):
        return 6
    return min(STUCK_CHOICES, key=lambda choice: abs(choice - hours))


def _size_gb(value: Any) -> Any:
    """A size limit as typed: "" = no limit, "2,5" and "2.5" both 2.5 (GB)."""
    if not isinstance(value, str):
        return value
    text = value.strip().replace(",", ".")
    if not text:
        return None
    try:
        return float(text)
    except ValueError:
        raise ValueError(t("Use a number, like 2.5")) from None


def _positive_size(value: float | None) -> float | None:
    if value is not None and not (math.isfinite(value) and value > 0):
        raise ValueError(t("Use a size above 0"))
    return value


# A release size limit in GB (binary, as the search window shows sizes); None = no limit.
SizeLimit = Annotated[float | None, BeforeValidator(_size_gb), AfterValidator(_positive_size)]


def _reveal(value: SecretStr) -> str:
    return value.get_secret_value()


# Persisted verbatim in JSON mode; repr() and logs keep showing '**********'.
StoredSecret = Annotated[SecretStr, PlainSerializer(_reveal, return_type=str, when_used="json")]


def _normalize_url(value: Any) -> Any:
    """'' or an absolute http(s) address without a trailing slash."""
    if not isinstance(value, str):
        return value
    text = value.strip().rstrip("/")
    if not text:
        return ""
    parts = urlsplit(text)
    if parts.scheme.lower() not in ("http", "https") or not parts.netloc:
        raise ValueError(t("Use a full address like https://nas.local:5001"))
    return text


ServiceUrl = Annotated[str, BeforeValidator(_normalize_url)]


def _own_library_view(value: object) -> object:
    return value if value in tuple(LibraryViewChoice) else None


# What a paired device is (it says so at /v1/pair and /v1/hello; docs/companion/2026-12-24-device-facts-contract.md).
DEVICE_KINDS = ("phone", "foldable", "tablet", "pc", "tv")
DeviceKind = Literal["phone", "foldable", "tablet", "pc", "tv"]
# A version name as an app says it: short, from a safe set (the phone app's version.json uses the same).
VERSION_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,39}$")


def _own_kind(value: object) -> object:
    """A kind this version knows; one a newer version stored is None, never a lost device."""
    return value if isinstance(value, str) and value in DEVICE_KINDS else None


def _own_version(value: object) -> object:
    return value if isinstance(value, str) and VERSION_NAME.fullmatch(value) else None


class PairedPhone(BaseModel):
    """A phone paired with the phone connection (app/services/phone/devices.py). Only its
    token's hash is kept: the token itself went to the phone once."""

    model_config = ConfigDict(frozen=True, extra="ignore")

    id: str
    name: str
    token_hash: str
    profile_id: int  # the person whose lists this phone follows
    paired_at: UtcDatetime
    # The Settings right of its person, kept here for an older version that reads it (the
    # server works it out at every request: PhoneService.rights_of).
    manager: bool = True
    # The desktop app on this PC, paired by its local code: always allowed everything.
    this_pc: bool = False
    # Nobody picked the person it follows (from before rights, or paired without one): at most
    # what a viewer's phone could do (owner, 2026-12-12), until someone picks a person for it.
    unpicked: bool = False
    # This device's own "Show my library as" (owner, 2026-12-11); None: the same as the PC
    # (`Settings.library_view`). A value a newer version stored is None too, never a lost phone.
    library_view: Annotated[
        LibraryViewChoice | None, BeforeValidator(_own_library_view)
    ] = None
    # What the device said about itself (None: unknown, or an older app that sends nothing), and
    # when it last asked anything (UTC; kept in memory and saved every 10 minutes, so it can be a
    # little behind). Optional on purpose: an older version reading the file ignores them.
    kind: Annotated[DeviceKind | None, BeforeValidator(_own_kind)] = None
    app_version: Annotated[str | None, BeforeValidator(_own_version)] = None
    last_seen: UtcDatetime | None = None
    # Send to the TV app (app/services/phone/tv_orders.py, docs/companion/2026-12-30-send-to-tv-contract.md): a TV that
    # ever said `tv-orders`, the home address its app last asked from, and the SHA-256 (hex) of the certificate its
    # remote service showed when it was linked (`pin`; the key AirGrabber links with is in <data>/tv-link, never here).
    # This PC's own like every device (`phone_devices` is in backup.MACHINE_FIELDS): never in a backup.
    tv_orders: bool = False
    tv_address: str | None = None
    tv_pin: str | None = None

    @property
    def one_list(self) -> bool | None:
        """Its own choice of the one list (True) or two parts (False); None: the PC's."""
        return None if self.library_view is None else self.library_view is LibraryViewChoice.ONE


class ShortItem(BaseModel):
    """A row of tonight's shortlist (app/services/phone/shortlist.py). `plex_key`: where it is in
    Plex; `suggestion_id`: what `POST /v1/download` takes with this `kind`."""

    model_config = ConfigDict(frozen=True, extra="ignore")

    key: str
    kind: Literal["movie", "series"]
    title: str
    year: int | None = None
    poster_url: str | None = None
    plex_key: str | None = None
    suggestion_id: int | None = None
    added_by: str
    added_at: UtcDatetime
    # One row per film (2026-12-02): the film's TMDB id (a film's only; None: not known), and the keys
    # of the rows for the same film that were joined into this one (a ☆ on any of them is this ★).
    tmdb_id: int | None = None
    other_keys: tuple[str, ...] = ()
    added_by_id: int | None = None  # the person who added it (None: a row from before, nobody's)


class MovePlace(BaseModel):
    """A place "Move to …" sends a film, show, season or episode to (app/services/move_places.py;
    contract docs/companion/2026-12-28-move-to-contract.md): a name, and a folder for shows and one for
    films (an empty one: this place takes none of that kind; at least one is set). `id` is the number
    the apps name it by, kept for as long as the place is there."""

    model_config = ConfigDict(frozen=True, extra="ignore")

    id: int
    name: str
    shows_folder: str = ""
    films_folder: str = ""


class PhoneOrder(BaseModel):
    """What AirGrabber wants a phone to do with one Plex item (app/services/phone/sends.py):
    `take` it along (copy it from Plex) or `remove` it. `key`: the episode's or film's Plex
    ratingKey; `show`, `season`, `episode` only for an episode. `phone_sized`: a 4K film to take
    as the phone-sized copy this PC makes (app/services/phone/copies.py), not as Plex has it."""

    model_config = ConfigDict(frozen=True, extra="ignore")

    id: str
    phone_id: str
    action: Literal["take", "remove"]
    key: str
    kind: Literal["movie", "episode"]
    title: str
    show: str = ""
    season: int | None = None
    episode: int | None = None
    added_at: UtcDatetime
    phone_sized: bool = False


class PhoneItem(BaseModel):
    """Something on a phone as it last said (`PUT /v1/on-phone`): copying, ready or failed."""

    model_config = ConfigDict(frozen=True, extra="ignore")

    key: str
    kind: Literal["movie", "episode"]
    title: str
    show: str = ""
    season: int | None = None
    episode: int | None = None
    state: Literal["copying", "ready", "failed"]
    progress: int = 0  # percent, while copying
    size: int = 0  # bytes


class PhoneContents(BaseModel):
    """A phone's last report of what is on it, and when it came."""

    model_config = ConfigDict(frozen=True, extra="ignore")

    phone_id: str
    items: tuple[PhoneItem, ...] = ()
    reported_at: UtcDatetime


def _hidden_languages(value: Any) -> tuple[str, ...]:
    """Codes of 2 or 3 letters (TMDB's `original_language`), lower case, each once; anything
    else is dropped."""
    if not isinstance(value, (list, tuple)):
        return ()
    codes = (item.strip().lower() for item in value if isinstance(item, str))
    return tuple(
        dict.fromkeys(c for c in codes if 2 <= len(c) <= 3 and c.isascii() and c.isalpha())
    )


def _hidden_genres(value: Any) -> tuple[int, ...]:
    """TMDB genre ids, each once; anything else is dropped."""
    if not isinstance(value, (list, tuple)):
        return ()
    return tuple(
        dict.fromkeys(
            item for item in value
            if isinstance(item, int) and not isinstance(item, bool) and item > 0
        )
    )


class Settings(BaseModel):
    model_config = ConfigDict(frozen=True, extra="ignore")

    # The quality a one-click or automatic download picks: series (an episode or a season pack)
    # and films each have their own. Settings stored with the one `quality` of before move it
    # into both (`_from_one_quality`); the next save drops it.
    quality_tv: QualityProfile = QualityProfile.FULL_HD
    quality_movie: QualityProfile = QualityProfile.FULL_HD
    # The size range (GB) a release of the right quality should be in; None = no limit. Never a
    # filter: outside it the closest size wins (app/services/picking.py). Season packs and
    # multi-episode releases ignore the series range. Each `*_min_gb` comes before its
    # `*_max_gb`, which is checked against it.
    size_tv_min_gb: SizeLimit = None
    size_tv_max_gb: SizeLimit = None
    size_movie_min_gb: SizeLimit = None
    size_movie_max_gb: SizeLimit = None
    # FOLDER keeps the 1.x/2.0 behaviour for existing users; new users choose on first run.
    download_mode: DownloadMode = DownloadMode.FOLDER
    # New settings: the user's Downloads folder where Windows has it (not always in their
    # profile); a stored folder stays as it is.
    download_dir: Path = Field(default_factory=downloads_folder)
    # Films' own watch folder in FOLDER mode; None ("" as typed) = `download_dir`, as before.
    movie_download_dir: Path | None = None
    # Newly followed shows get their "download new episodes automatically" switch turned on.
    auto_download_new_shows: bool = False
    # Films added to a watchlist get their "Download when it's out" switch turned on (off by
    # default, owner 2026-11-17; a film already on a list keeps its switch).
    auto_download_new_films: bool = False
    # How long the automatic downloads wait after an episode airs (proper releases need time to
    # turn up; the first ones are more often fakes): one of AUTO_WAIT_CHOICES.
    auto_wait_hours: Annotated[int, BeforeValidator(_wait_hours)] = 2
    # A download that hasn't moved for this long is swapped for the next best release
    # (app/services/stuck_downloads.py); 0 = never. One of STUCK_CHOICES.
    stuck_swap_hours: Annotated[int, BeforeValidator(_stuck_hours)] = 6
    # The tray menu's pause: no automatic download starts before then (None: not paused).
    auto_paused_until: datetime | None = None
    first_day: Weekday = Weekday.MONDAY
    # The rolling week for new settings (owner, 2026-12-11); stored ones without the key had
    # the weeks (`stored_settings`).
    calendar_layout: CalendarLayout = CalendarLayout.ROLLING
    weeks_to_show: int = Field(default=3, ge=1, le=5)
    show_suggestions: bool = True  # the calendar's suggested (untracked) show per day
    # Left out of the discovery lists, not of search (app/services/discover_hide.py): original
    # languages, and TMDB genre ids for films and for series (they differ). Shared with the
    # devices.
    discover_hide_languages: Annotated[tuple[str, ...], BeforeValidator(_hidden_languages)] = ()
    discover_hide_film_genres: Annotated[tuple[int, ...], BeforeValidator(_hidden_genres)] = ()
    discover_hide_show_genres: Annotated[tuple[int, ...], BeforeValidator(_hidden_genres)] = ()
    # The people whose calendar shows their watchlist films only, without the popular new releases
    # (app/services/phone/calendar_films.py; each sets it on their own device).
    calendar_only_watchlist: tuple[int, ...] = ()
    # The people whose followed films leave their list by themselves once they are really ready
    # (downloaded, sorted and in the library: app/services/ready_films.py). Off for everyone at first;
    # each sets it on their own device, as the one above.
    remove_ready_films: tuple[int, ...] = ()
    # The cards' size on every page, the calendar too (app/ui/card_scale.py). A stored size
    # stays as it is.
    card_size: CardSize = CardSize.M
    # The info window's layout: the releases beside the info, or in tabs under it. An unknown
    # stored value (a newer version's) is the default.
    info_layout: Annotated[InfoLayout, _known(InfoLayout, InfoLayout.SIDE)] = InfoLayout.SIDE
    # The header's spotlight band moves on to the next title by itself (off: it stays put).
    spotlight_motion: bool = True
    # The header's spotlight (picture, poster, title, dots) shows; off, only its top row stays:
    # the logo, the search field and the buttons (app/ui/spotlight_band.py).
    spotlight_shown: bool = True
    # Light, dark or like Windows (app/ui/theme.py); settings stored before there was a choice
    # follow Windows.
    theme_mode: Annotated[ThemeMode, BeforeValidator(_theme_mode)] = ThemeMode.SYSTEM
    # The accent colour (app/ui/palettes.py); applied at startup (main.py), so a change takes a
    # restart. An unknown stored value (a newer version's) is Slate.
    accent: Annotated[Accent, _known(Accent, Accent.SLATE)] = Accent.SLATE
    text_size: Annotated[TextSize, _known(TextSize, TextSize.NORMAL)] = TextSize.NORMAL
    # The interface language (app/i18n.py): English for everyone until chosen otherwise. It
    # takes effect at the next start (main.py applies it before the first window).
    language: Annotated[Language, BeforeValidator(_language)] = Language.EN
    # My shows: the grid's order and which shows it shows (the bar under its heading).
    tracked_sort: TrackedSort = TrackedSort.NAME
    tracked_filter: TrackedFilter = TrackedFilter.ALL
    # The hide switch above the shelves: Discover's "Hide shows I follow" hides the shows you
    # follow, Movies' "Hide what I already have" (only while Plex is connected) the films in
    # Plex (app/ui/shelf_filter.py).
    hide_owned_discover: bool = False
    hide_owned_movies: bool = False
    tmdb_api_key: StoredSecret = SecretStr("")
    excluded_keywords: KeywordList = ("cam", "telesync", "hdcam", "sample")
    # The last searches, newest first (the search box lists them while it is empty): this PC's.
    recent_searches: tuple[str, ...] = ()
    preferred_groups: KeywordList = ()
    # Never shown or picked ("Wrong or fake?" on the Downloads page adds one; Settings › Quality & sources).
    blocked_groups: KeywordList = ()
    # The groups whose grabs the user kept (app/services/release_groups.py), ranked after the
    # preferred ones; learned again from the download history at every start and grab.
    learned_groups: tuple[str, ...] = ()
    # The info hashes (lower case, newest first, at most REFUSED_KEEP) of releases whose .torrent
    # held a program (app/services/downloads.py): never sent again, not even as a magnet when
    # the .torrent can't be fetched to look inside.
    refused_hashes: tuple[str, ...] = ()
    prowlarr_url: ServiceUrl = ""
    prowlarr_api_key: StoredSecret = SecretStr("")
    # The Prowlarr on this PC that AirGrabber already added its public sites to (its base URL);
    # set by the automatic setup only, never shown in the UI.
    prowlarr_seeded_url: str = ""
    # Which list of public sites that setup had (`CURATED_SET` in app/services/prowlarr_setup.py):
    # a Prowlarr seeded with an older list is brought up to date once; 0 = the first list.
    prowlarr_seeded_set: int = Field(default=0, ge=0)
    # AirGrabber brings its own Prowlarr (app/services/builtin_prowlarr.py) while this PC has none
    # of its own: off when install.ps1 ran with -NoProwlarr; Settings' Prowlarr panel turns it on.
    prowlarr_builtin: bool = True
    # This PC's lasting choice (app/services/builtin_prowlarr.py `switch_to_own`): AirGrabber's own
    # Prowlarr, not the one an old install left behind (its address and key in these settings, or
    # its config.xml in %ProgramData%). Ended by an address and key the person fills in themselves.
    prowlarr_own_only: bool = False
    # The Prowlarr on this PC was dead for a day and AirGrabber switched to its own by itself, once
    # (builtin_prowlarr.py `_auto_switch`): never again on this PC, whatever the person does after.
    # `prowlarr_previous_*` are the address and key it replaced, for "Use the old one again" (a
    # secret like the key itself: this PC's, never in a backup).
    prowlarr_auto_switched: bool = False
    prowlarr_previous_url: str = ""
    prowlarr_previous_key: StoredSecret = SecretStr("")
    # The person's click on "Use AirGrabber's own" (not the automatic switch, and not Install): the old
    # address and key were kept in `prowlarr_previous_*` too, so "Use the old one again" works after it.
    prowlarr_own_by_click: bool = False
    # AirGrabber's own FlareSolverr (app/services/builtin_flaresolverr.py, owner's OK 2026-12-18): the
    # helper that solves Cloudflare's check for a few more sites in AirGrabber's own Prowlarr. Off until
    # the person switches it on (Settings › Sources, "More sites"): it is a ~380 MB download. This PC's own.
    flaresolverr_on: bool = False
    # What AirGrabber's own Prowlarr holds of it (`FLARE_PRESENT` / `FLARE_DONE` in app/services/prowlarr_setup.py:
    # our tag and proxy, then the Cloudflare sites of that list added once); 0 = nothing of ours is in
    # it. What it holds is taken out when the switch goes off, and this stays above 0 until that is done.
    flaresolverr_seeded_set: int = Field(default=0, ge=0)
    # Which of its Cloudflare sites (definition names) that Prowlarr has, and which could not be added because
    # their test failed (a site blocked here, or Cloudflare's check not passed): asked again at each start of
    # FlareSolverr and once a day. Both empty means nothing was written down yet (an older copy).
    flaresolverr_added: tuple[str, ...] = ()
    flaresolverr_failed: tuple[str, ...] = ()
    # The torrent program on a NAS or another computer: DownloadMode.REMOTE sends everything
    # there, FOLDER only the releases that have no .torrent file. qBittorrent for new settings;
    # stored settings without the key had Synology's (`stored_settings`).
    remote_kind: RemoteKind = RemoteKind.QBITTORRENT
    remote_url: ServiceUrl = ""  # e.g. http://192.168.1.10:8080
    remote_username: str = ""
    remote_password: StoredSecret = SecretStr("")
    remote_verify_tls: bool = True  # NAS boxes often use self-signed certificates
    # Its download folder: "video/tv" (Download Station), "/downloads/tv"; "" = its default.
    remote_destination: str = ""
    # Films' own download folder there ("video/movies", "/downloads/movies"); "" = the one above.
    movie_remote_destination: str = ""
    disabled_indexers: KeywordList = ()
    # The first-run welcome was completed or dismissed (or skipped for a library that already had
    # shows); never shown in Settings.
    setup_done: bool = False
    # The first-start conversation's place: JSON `{"step", "answers", "skipped"}` (app/services/phone/setup.py,
    # `/v1/setup`). "" = none. This PC's own, never in a backup, never shown in Settings.
    setup_state: str = ""
    # The "Let's get started" window (app/ui/get_started.py) opened by itself once, after the
    # welcome; it never does again (the empty calendar's box still opens it). Never shown in
    # Settings.
    get_started_shown: bool = False
    # Download new versions in the background and install them when AirGrabber closes.
    auto_update: bool = True
    # The version that ran last (stored at every start), for the "Updated to v…" notice; never
    # shown in Settings.
    last_run_version: str = ""
    # The Microsoft Store's Python was said once (status bar and tray, app/services/
    # store_python.py); Settings › Updates & backup keeps saying it while it is true.
    store_python_told: bool = False
    # Closing the window keeps AirGrabber running in the tray (when the tray icon works).
    keep_in_tray: bool = True
    # The "AirGrabber keeps running" notice was shown (the first close to the tray).
    tray_notice_shown: bool = False
    # Mirrors the Startup-folder shortcut (app/services/startup.py) that starts it in the tray.
    start_with_windows: bool = False
    # Subtitles from OpenSubtitles.com: MediaForge's (app/forge/core/subtitles.py), which reads
    # and writes these fields. `subtitles_enabled`, `subtitles_mode` and `subtitles_for` are read
    # only by its one-time carry (`carry_subtitles`) and stay so that older backups load.
    subtitles_enabled: bool = False
    subtitle_languages: SubtitleLanguages = ("en",)
    # Where the torrent program puts finished downloads ("" = not chosen); a UNC path such as
    # \\NAS\video works too.
    subtitles_folder: str = ""
    # Unknown stored values fall back to the defaults.
    subtitles_mode: Annotated[SubtitlesMode, _known(SubtitlesMode, SubtitlesMode.AUTO)] = (
        SubtitlesMode.AUTO
    )
    subtitles_hearing_impaired: Annotated[
        HearingImpaired, _known(HearingImpaired, HearingImpaired.AVOID)
    ] = HearingImpaired.AVOID
    subtitles_for: Annotated[SubtitlesFor, _known(SubtitlesFor, SubtitlesFor.BOTH)] = (
        SubtitlesFor.BOTH
    )
    # The user's own OpenSubtitles account, optional (downloads count against it; AirGrabber's
    # API key is shipped with the app). The password only ever travels in the body of the login
    # POST; the session token lives in memory. An `opensubtitles_api_key` stored by an earlier
    # build is ignored on load and dropped by the next save.
    opensubtitles_username: str = ""
    opensubtitles_password: StoredSecret = SecretStr("")
    # The user's own OpenSubtitles API key, optional: when set it is used instead of the shipped
    # one (app/forge/clients/opensubtitles.py, `effective_api_key`). Header only, never logged.
    opensubtitles_own_key: StoredSecret = SecretStr("")
    # The person whose followed series, watchlist and calendar show (app/services/profiles.py;
    # the top band's name button). AirGrabber opens as the last one chosen; a person that is
    # gone is the first one again. This PC's own: never in a backup.
    current_profile: int = Field(default=1, ge=1)
    # Plex (app/services/plex.py): what is in the user's Plex libraries counts as had, and
    # without a token nothing does (no have / missing cues at all). All of
    # it is this PC's own, never in a backup (app/services/backup.py). The token is a secret:
    # the X-Plex-Token header only, never in a URL, message or log; "" = not connected.
    plex_client_id: str = ""  # X-Plex-Client-Identifier: a random UUID made once
    plex_token: StoredSecret = SecretStr("")
    # A Plex Home or shared server's own token (plex.tv's `accessToken`), filled when such a
    # server is chosen or found; "" for the account's own server (that takes `plex_token`). The
    # same secret as the token: header only (app/services/plex.py's `server_token`).
    plex_server_token: StoredSecret = SecretStr("")
    plex_server_id: str = ""  # the chosen server's machine identifier
    plex_server_name: str = ""
    plex_server_uri: str = ""  # the server's connection that answered last
    plex_sections_off: tuple[str, ...] = ()  # the libraries (section keys) switched off
    # The folder library (docs/folder-library/; app/services/library_source.py): without Plex,
    # the user's own film and series folders as the library, only once switched on ("Count what's
    # in them" on Settings → Folders; an update never does). With a Plex token these are not read. This PC's own,
    # never in a backup (app/services/backup.py).
    folder_library_on: bool = False
    film_folders: tuple[str, ...] = ()
    series_folders: tuple[str, ...] = ()
    # The Library as two parts or one list, while there are both (shared with the devices).
    library_view: Annotated[
        LibraryViewChoice, _known(LibraryViewChoice, LibraryViewChoice.TWO)
    ] = LibraryViewChoice.TWO
    # The PC player (docs/player/2026-11-13-pc-player-design.md): what Play opens in (Settings →
    # Playing), and the always-this-language rules its menus set. `always_audio`: a language code
    # ("nl"), "" = no rule; `always_subtitles`: "" = no rule, "off" = subtitles off, else a code.
    play_in: Annotated[PlayIn, _known(PlayIn, PlayIn.AIRGRABBER)] = PlayIn.AIRGRABBER
    always_audio: str = ""
    always_subtitles: str = ""
    # Explorer's "Open with" offers AirGrabber's player for video files (app/services/open_with.py).
    open_with_player: bool = True
    # The phone connection (app/services/phone): off until turned on. This PC's own, never in a
    # backup (app/services/backup.py).
    phone_connection_on: bool = False
    phone_devices: tuple[PairedPhone, ...] = ()
    phone_pc_id: str = ""  # how a phone recognises this PC: a random id made once
    phone_fingerprint: str = ""  # the certificate the paired phones trust
    phone_port: int = 0  # the port the phone server got last time, tried first (0: none yet)
    phone_shortlist: tuple[ShortItem, ...] = ()  # tonight's, shared by the phones
    phone_shortlist_version: int = 0  # moves with every change to it
    phone_orders: tuple[PhoneOrder, ...] = ()  # sent to a phone from the PC, not done yet
    phone_contents: tuple[PhoneContents, ...] = ()  # each phone's last word on what it holds
    # "Move to …" (app/services/move_places.py): the places things can be moved to, and whether the
    # first one, "Library", was filled in already (once; an emptied list stays empty). This PC's own
    # folders, never in a backup.
    move_places: tuple[MovePlace, ...] = ()
    move_places_filled: bool = False
    # "Move to a server…" (app/services/server_move.py): this PC's background work (the syncs,
    # automatic downloads, checks, MediaForge's watching) moved to the server; the window still
    # opens for the player and Explorer's extras. Read at the start. This PC's own, never in a
    # backup (app/services/backup.py).
    client_only: bool = False
    # "Use it away from home" (app/services/away): switched on, signed in to the person's Tailscale
    # account (until a sign-out), and a phone has come through it once. This PC's own, never in a
    # backup (app/services/backup.py).
    away_on: bool = False
    away_signed_in: bool = False
    away_connected: bool = False
    # The scoped firewall rule for Tailscale's own app (the fallback) AirGrabber made, as the ports
    # it was made for ("58760"); "" when there is none. Taken away again when away is switched off.
    away_firewall: str = ""

    @property
    def remote_configured(self) -> bool:
        """The remote torrent program has what it needs to be reached (see `remote_ready`)."""
        return remote_ready(
            self.remote_kind,
            self.remote_url,
            self.remote_username,
            self.remote_password.get_secret_value(),
        )

    @model_validator(mode="before")
    @classmethod
    def _from_download_station(cls, data: Any) -> Any:
        """Settings stored before other torrent programs existed keep their Synology Download
        Station: `ds_*` become `remote_*` (kind Synology). The next save drops the `ds_*` keys."""
        if not isinstance(data, dict) or any(
            str(key).startswith("remote_") and key != "remote_kind" for key in data
        ):
            return data
        moved = {new: data[old] for old, new in _DOWNLOAD_STATION_KEYS if old in data}
        if not moved:
            return data
        return {**data, **moved, "remote_kind": RemoteKind.SYNOLOGY}

    @model_validator(mode="before")
    @classmethod
    def _from_one_quality(cls, data: Any) -> Any:
        """Settings stored when series and films shared one `quality`: it becomes both
        `quality_tv` and `quality_movie` (a new key already there wins). The next save drops
        `quality`."""
        if not isinstance(data, dict) or "quality" not in data:
            return data
        old = data["quality"]
        return {"quality_tv": old, "quality_movie": old, **data}

    @field_validator("quality_tv", "quality_movie", mode="before")
    @classmethod
    def _legacy_quality(cls, value: Any) -> Any:
        return QualityProfile.HEVC if value == "x265/HEVC" else value

    @field_validator("size_tv_max_gb", "size_movie_max_gb")
    @classmethod
    def _max_not_below_min(cls, value: float | None, info: ValidationInfo) -> float | None:
        name = info.field_name or ""
        low = info.data.get(name.replace("_max_", "_min_"))
        if value is not None and low is not None and value < low:
            raise ValueError(t("The first number can't be bigger than the second"))
        return value

    @field_validator("download_dir", mode="before")
    @classmethod
    def _require_folder(cls, value: Any) -> Any:
        if isinstance(value, str) and not value.strip():
            raise ValueError(t("Choose a folder"))
        return value

    @field_validator("movie_download_dir", mode="before")
    @classmethod
    def _optional_folder(cls, value: Any) -> Any:
        """An empty films folder is none: films go to `download_dir` too."""
        return None if isinstance(value, str) and not value.strip() else value

    @field_validator(
        "tmdb_api_key",
        "prowlarr_api_key",
        "remote_username",
        "remote_destination",
        "movie_remote_destination",
        "subtitles_folder",
        "opensubtitles_username",
        "opensubtitles_own_key",
        mode="before",
    )
    @classmethod
    def _strip_key(cls, value: Any) -> Any:
        # Not the slashes of a destination: qBittorrent and Transmission want absolute paths
        # ("/downloads/tv"); the Download Station client strips them itself.
        return value.strip() if isinstance(value, str) else value


def stored_settings(stored: Mapping[str, Any]) -> dict[str, Any]:
    """Stored settings (the database's, a backup's) as Settings should read them: a key they
    lack means what its default was when they were stored. `remote_kind` was Synology's
    Download Station before new settings started at qBittorrent, `calendar_layout` the weeks
    before they started at the rolling week. Empty (a new install's): today's defaults."""
    data = dict(stored)
    if data:
        data.setdefault("remote_kind", RemoteKind.SYNOLOGY.value)
        data.setdefault("calendar_layout", CalendarLayout.WEEKS.value)
    return data


# Synology Download Station settings of AirGrabber 2.0 before other programs: (old, new) key.
_DOWNLOAD_STATION_KEYS = (
    ("ds_url", "remote_url"),
    ("ds_username", "remote_username"),
    ("ds_password", "remote_password"),
    ("ds_verify_tls", "remote_verify_tls"),
    ("ds_destination", "remote_destination"),
)
