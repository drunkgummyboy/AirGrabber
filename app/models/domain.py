"""Validated, immutable domain models. The UI renders these and nothing else."""

from __future__ import annotations

import re
from datetime import UTC, date, datetime, time
from enum import StrEnum
from typing import Any, Self, TypeAlias
from urllib.parse import quote

from pydantic import BaseModel, ConfigDict, Field, model_validator

from app.models.types import Count, ImdbId, InfoHash, UtcDatetime
from app.pack_seasons import seasons_of

TMDB_IMAGE_BASE = "https://image.tmdb.org/t/p/"


class DomainModel(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class FollowRecord(DomainModel):
    """A person's follow of a show as it was stored: what Undo puts back after a removal."""

    show_id: int
    profile_id: int
    tracked_at: str
    auto_download: bool
    synced_at: str | None = None
    auto_since: str | None = None


class MediaType(StrEnum):
    TV = "tv"
    MOVIE = "movie"


class Show(DomainModel):
    """A TV series. Ids are TVMaze ids."""

    id: int
    name: str
    status: str | None = None  # Running / Ended / To Be Determined / In Development
    type: str | None = None  # Scripted / Animation / Reality / ...
    language: str | None = None
    genres: tuple[str, ...] = ()
    premiered: date | None = None
    ended: date | None = None
    network: str | None = None  # broadcast network or streaming service
    runtime: int | None = None  # minutes
    rating: float | None = None
    weight: int = 0  # TVMaze popularity, 0-100
    imdb_id: ImdbId = None
    tvdb_id: int | None = None  # TheTVDB's id (TVMaze's externals): Plex's shows match by it
    poster_url: str | None = None
    poster_url_original: str | None = None
    summary: str = ""
    updated: int | None = None  # TVMaze change stamp; lets sync skip unchanged shows

    @property
    def is_ended(self) -> bool:
        return self.status == "Ended"

    @property
    def year(self) -> int | None:
        return self.premiered.year if self.premiered else None

    @property
    def imdb_url(self) -> str | None:
        return f"https://www.imdb.com/title/{self.imdb_id}/" if self.imdb_id else None


class Episode(DomainModel):
    id: int
    show_id: int
    season: int
    number: int | None = None  # None for specials
    name: str = ""
    type: str = "regular"
    air_date: date | None = None  # network-local calendar date
    air_time: time | None = None  # network-local
    airstamp: UtcDatetime | None = None  # exact broadcast instant
    runtime: int | None = None
    rating: float | None = None
    image_url: str | None = None
    summary: str = ""

    @property
    def code(self) -> str:
        if self.number is None:
            return f"S{self.season:02d} Special"
        return f"S{self.season:02d}E{self.number:02d}"

    def has_aired(self, now: datetime | None = None) -> bool:
        now = now or datetime.now(UTC)
        if self.airstamp is not None:
            return self.airstamp <= now
        return self.air_date is not None and self.air_date <= now.date()


class LibraryEntry(DomainModel):
    """A show in the user's tracked library."""

    show: Show
    tracked_at: UtcDatetime
    auto_download: bool = False  # new episodes are downloaded automatically (AutoDownloadService)
    synced_at: UtcDatetime | None = None  # None = metadata never synced from TVMaze


class LibraryStats(DomainModel):
    tracked_shows: int
    episodes: int
    last_synced: UtcDatetime | None = None


class CalendarEntry(DomainModel):
    """One episode slot on the calendar grid, produced by a single SQL JOIN."""

    show: Show
    episode: Episode
    is_tracked: bool
    is_downloaded: bool = False


class ShowSearchResult(DomainModel):
    show: Show
    is_tracked: bool


class SyncProgress(DomainModel):
    done: int
    total: int
    current: str | None = None  # name of the show just refreshed


class SyncReport(DomainModel):
    checked: int  # tracked shows considered
    refreshed: int  # re-fetched from TVMaze
    failed: int
    started_at: UtcDatetime
    finished_at: UtcDatetime


class ImportResult(DomainModel):
    added: tuple[str, ...] = ()  # display names
    already_tracked: tuple[str, ...] = ()
    not_found: tuple[str, ...] = ()  # the input lines that matched nothing
    failed: tuple[str, ...] = ()  # input lines that hit a TVMaze/network error


class ImportMatch(DomainModel):
    """The TVMaze show a name from another app was matched to, before anything is tracked.

    The show fields are None when TVMaze found nothing for the name. `failed`: the TVMaze
    lookup itself failed (network/server error), so nothing is known either way.
    """

    source_name: str
    show_id: int | None = None
    show_name: str | None = None
    year: int | None = None
    network: str | None = None
    already_tracked: bool = False
    failed: bool = False

    @property
    def found(self) -> bool:
        return self.show_id is not None


class AirdatesPreview(DomainModel):
    """What an airdates.tv export would import: its matches, the ids airdates.tv couldn't name,
    and how many lookups failed (airdates.tv or TVMaze unreachable)."""

    matches: tuple[ImportMatch, ...] = ()
    unknown_ids: tuple[int, ...] = ()
    failed: int = 0


class Movie(DomainModel):
    """A film. Ids are TMDB ids. (Checked against live TMDB payloads in Step 3.)"""

    id: int
    title: str
    original_title: str | None = None
    original_language: str | None = None
    overview: str = ""
    release_date: date | None = None
    poster_path: str | None = None
    backdrop_path: str | None = None
    vote_average: float = 0.0
    vote_count: int = 0
    popularity: float = 0.0
    genre_ids: tuple[int, ...] = ()
    imdb_id: ImdbId = None

    @property
    def year(self) -> int | None:
        return self.release_date.year if self.release_date else None

    def poster_url(self, size: str = "w342") -> str | None:
        return f"{TMDB_IMAGE_BASE}{size}{self.poster_path}" if self.poster_path else None

    def backdrop_url(self, size: str = "w1280") -> str | None:
        return f"{TMDB_IMAGE_BASE}{size}{self.backdrop_path}" if self.backdrop_path else None


class MovieDetails(DomainModel):
    """Per-film extras from TMDB's details endpoint; release data is for one region."""

    id: int  # TMDB id
    imdb_id: ImdbId = None
    runtime: int | None = None  # minutes
    certification: str | None = None  # e.g. "PG-13"
    age: str | None = None  # the Dutch age mark ("12", "AL"), else the Belgian one, from the same answer
    age_country: str | None = None  # "NL" or "BE": whose mark `age` is
    digital_release: date | None = None
    theatrical_release: date | None = None

    @property
    def imdb_url(self) -> str | None:
        return f"https://www.imdb.com/title/{self.imdb_id}/" if self.imdb_id else None


class DiscoverShow(DomainModel):
    """A TV show from TMDB lists. Ids are TMDB ids — not TVMaze ids."""

    id: int
    name: str
    original_name: str | None = None
    original_language: str | None = None
    overview: str = ""
    first_air_date: date | None = None
    poster_path: str | None = None
    vote_average: float = 0.0
    vote_count: int = 0
    popularity: float = 0.0
    origin_country: tuple[str, ...] = ()
    genre_ids: tuple[int, ...] = ()  # TMDB's TV genre ids (not the same as its film ones)

    @property
    def year(self) -> int | None:
        return self.first_air_date.year if self.first_air_date else None

    def poster_url(self, size: str = "w185") -> str | None:
        return f"{TMDB_IMAGE_BASE}{size}{self.poster_path}" if self.poster_path else None


class TVDetails(DomainModel):
    """Per-show extras from TMDB's details endpoint."""

    id: int  # TMDB id
    status: str | None = None  # "Returning Series", "Ended", ...
    number_of_seasons: int | None = None
    imdb_id: ImdbId = None
    tvdb_id: int | None = None
    networks: tuple[str, ...] = ()  # where it airs: a channel or a streaming service, main first
    age: str | None = None  # the Dutch age mark, else the Belgian one (as MovieDetails.age)
    age_country: str | None = None


class TitleInfo(DomainModel):
    """A film's or show's TMDB details in one language: what the info window shows of it."""

    id: int  # TMDB id
    overview: str = ""  # "" when TMDB has none in that language
    tagline: str = ""  # "" when TMDB has none in that language
    genres: tuple[str, ...] = ()  # TMDB's names, in that language
    backdrop_path: str | None = None
    poster_path: str | None = None
    runtime: int | None = None  # minutes (films)
    seasons: int | None = None  # series
    status: str | None = None  # "Released", "Post Production", "Returning Series", ...
    original_language: str | None = None  # ISO 639-1
    vote_average: float = 0.0
    vote_count: int = 0

    def backdrop_url(self, size: str = "w1280") -> str | None:
        return f"{TMDB_IMAGE_BASE}{size}{self.backdrop_path}" if self.backdrop_path else None


class Video(DomainModel):
    """A film's or show's video as TMDB lists it (trailers, teasers, clips)."""

    key: str  # the site's own id (YouTube's video id)
    site: str = ""  # "YouTube", "Vimeo"
    type: str = ""  # "Trailer", "Teaser", "Clip", "Featurette", ...
    official: bool = False
    language: str | None = None  # ISO 639-1; None when TMDB names none
    name: str = ""
    published_at: UtcDatetime | None = None

    @property
    def watch_url(self) -> str | None:
        """Its page on YouTube; None on another site."""
        if self.site.casefold() != "youtube":
            return None
        return f"https://www.youtube.com/watch?v={quote(self.key, safe='')}"


class CastMember(DomainModel):
    """One actor of a film's or show's cast (TMDB credits), the first billed first."""

    name: str
    character: str = ""  # the part they play ("" when TMDB names none)
    profile_path: str | None = None  # their photo
    id: int | None = None  # TMDB's person id (None when unknown)

    def photo_url(self, size: str = "w185") -> str | None:
        return f"{TMDB_IMAGE_BASE}{size}{self.profile_path}" if self.profile_path else None


class TitleExtras(DomainModel):
    """What the info window adds from TMDB: the details in the app's language, the trailer to
    offer, and the first billed actors."""

    info: TitleInfo
    trailer: Video | None = None
    trailers: tuple[Video, ...] = ()  # the phone's to try in turn (`pick_trailers`)
    cast: tuple[CastMember, ...] = ()


class DiscoverShowEntry(DomainModel):
    """A TMDB show on a TV dashboard shelf, flagged when it is (probably) in the library."""

    show: DiscoverShow
    is_tracked: bool


class TVDashboard(DomainModel):
    trending: tuple[DiscoverShowEntry, ...] = ()
    on_air: tuple[DiscoverShowEntry, ...] = ()
    premieres: tuple[DiscoverShowEntry, ...] = ()
    # "Because you follow Reacher": TMDB's picks for one show the person follows (none followed
    # yet, or TMDB knows none: empty).
    because_name: str = ""
    because: tuple[DiscoverShowEntry, ...] = ()
    failed: tuple[str, ...] = ()  # names of the shelves that couldn't be loaded ("trending", ...)


class MovieDashboard(DomainModel):
    just_dropped: tuple[Movie, ...] = ()
    trending: tuple[Movie, ...] = ()
    upcoming: tuple[Movie, ...] = ()
    failed: tuple[str, ...] = ()  # names of the shelves that couldn't be loaded
    # There is a library (named before the folder library: Plex, or the folder library, or both;
    # app/services/library_source.py `has_library`): only then do the films in it count as had
    # and can the page hide them. Their ids, recomputed on every call: `in_plex`, the main
    # source's (Plex's with a token, else the folders'); `in_folders`, beside Plex the ones
    # only the folders have ("✓ Downloaded"). Had: either.
    plex_connected: bool = False
    in_plex: frozenset[int] = frozenset()
    in_folders: frozenset[int] = frozenset()
    # The shelves (by name) whose TMDB list has more after the films shown: See more
    # (`DiscoveryService.more_movies`).
    more: frozenset[str] = frozenset()
    # Which fetch of TMDB's lists these are: See more goes on from it (`more_movies`' `listing`).
    listing: int = 0

    def is_had(self, movie_id: int) -> bool:
        return movie_id in self.in_plex or movie_id in self.in_folders


class MoviePage(DomainModel):
    """A movie shelf's next films (the Movies page's See more, `DiscoveryService.more_movies`):
    `more` while TMDB's list goes on after them; the films had as in MovieDashboard."""

    movies: tuple[Movie, ...] = ()
    more: bool = False
    in_plex: frozenset[int] = frozenset()
    in_folders: frozenset[int] = frozenset()


class SearchKind(StrEnum):
    EPISODE = "episode"
    SEASON = "season"  # whole-season pack
    MOVIE = "movie"


class SearchRequest(DomainModel):
    """What to look for on the torrent indexers; every indexer answers from these fields."""

    kind: SearchKind
    title: str  # show or movie title as the user knows it
    year: int | None = None
    season: int | None = None  # EPISODE and SEASON
    episode: int | None = None  # EPISODE only
    episode_count: int | None = None  # SEASON: its aired episodes, when known (a pack's size)
    imdb_id: ImdbId = None
    tvdb_id: int | None = None
    # The show's TVMaze id / the film's or show's TMDB id, when known: what the namesake check
    # asks for the other names the title goes by (app/services/show_names.py).
    tvmaze_id: int | None = None
    tmdb_id: int | None = None
    queries: tuple[str, ...] = ()  # free-text queries, best first (built by the search service)


class Resolution(StrEnum):
    UHD = "2160p"
    FULL_HD = "1080p"
    HD = "720p"
    SD = "480p"


def _release_token(pattern: str) -> re.Pattern[str]:
    # Release names separate tokens with '.', '-', '_' or spaces; \b would treat '_' as a word char.
    return re.compile(rf"(?<![a-z0-9])(?:{pattern})(?![a-z0-9])", re.IGNORECASE)


_RESOLUTION_PATTERNS = (
    (Resolution.UHD, _release_token(r"2160p|4k|uhd")),
    (Resolution.FULL_HD, _release_token(r"1080[pi]")),
    (Resolution.HD, _release_token(r"720p")),
    (Resolution.SD, _release_token(r"480p|576p|dvdrip|sdtv")),
)
_HEVC_PATTERN = _release_token(r"x\.?265|h\.?265|hevc")
_BTIH_PATTERN = re.compile(r"urn:btih:([0-9a-f]{40}|[a-z2-7]{32})", re.IGNORECASE)


class TorrentRelease(DomainModel):
    """A search hit from any indexer, normalized so results from every source sort together."""

    title: str
    source: str  # indexer that produced the hit
    size_bytes: Count = 0
    seeders: Count = 0
    leechers: Count = 0
    info_hash: InfoHash = None
    magnet_uri: str | None = None
    # Direct .torrent link. Kept out of repr: Prowlarr's links embed its API key.
    download_url: str | None = Field(default=None, repr=False)
    info_url: str | None = None  # indexer's details page
    published_at: UtcDatetime | None = None
    # Its name has words the title doesn't, and the names TVMaze / TMDB know say it is the same
    # show or film all the same (set by the search service; search.py's `is_same_show`).
    same_show: bool = False

    @model_validator(mode="before")
    @classmethod
    def _hash_from_magnet(cls, data: Any) -> Any:
        if isinstance(data, dict) and not data.get("info_hash"):
            if match := _BTIH_PATTERN.search(data.get("magnet_uri") or ""):
                return {**data, "info_hash": match.group(1)}
        return data

    @model_validator(mode="after")
    def _must_be_fetchable(self) -> Self:
        if not (self.info_hash or self.magnet_uri or self.download_url):
            raise ValueError("release has no info hash, magnet URI or download URL")
        return self

    @property
    def resolution(self) -> Resolution | None:
        return next((res for res, pattern in _RESOLUTION_PATTERNS if pattern.search(self.title)), None)

    @property
    def is_hevc(self) -> bool:
        return bool(_HEVC_PATTERN.search(self.title))

    @property
    def magnet(self) -> str | None:
        if self.magnet_uri:
            return self.magnet_uri
        if self.info_hash:
            return f"magnet:?xt=urn:btih:{self.info_hash}&dn={quote(self.title)}"
        return None


class DownloadRecord(DomainModel):
    """A grabbed release; used to flag episodes and movies that were already downloaded."""

    id: int | None = None  # assigned by the database
    media_type: MediaType
    media_id: int  # TVMaze show id (tv) or TMDB movie id (movie)
    season: int | None = None
    episode: int | None = None  # None with a season set = whole-season pack
    release_title: str
    info_hash: InfoHash = None
    source: str | None = None
    size_bytes: int | None = None
    saved_path: str | None = None
    downloaded_at: UtcDatetime = Field(default_factory=lambda: datetime.now(UTC))

    @model_validator(mode="after")
    def _tv_needs_season(self) -> Self:
        if self.media_type is MediaType.TV and self.season is None:
            raise ValueError("TV downloads must record a season")
        return self

    @property
    def seasons(self) -> tuple[int, ...]:
        """The seasons it covers: a season pack named for a range (\"S01-S03\") holds every
        season in it (`app/pack_seasons.py`); anything else its own season, or none."""
        if self.season is None:
            return ()
        if self.episode is not None or self.media_type is not MediaType.TV:
            return (self.season,)
        return seasons_of(self.release_title, self.season)


class ShowActivity(DomainModel):
    """What a tracked show's card says under its title: its next episode, as far as the cached
    episodes know."""

    show_id: int
    next_episode: Episode | None = None  # the first numbered episode still to air


class ShowDetails(DomainModel):
    """What the show details window shows: a TVMaze show with its episodes (in season and
    number order), whether it is tracked (and its "Download new episodes" switch), which
    episodes were downloaded, and its next episode."""

    show: Show
    episodes: tuple[Episode, ...] = ()
    tracked: bool = False
    auto_download: bool = False
    # Ids of the episodes in the download history: the episode itself or its season's pack.
    # Never shown as such (owner's decision, 3.1.0): it only keeps "missing" and the downloads
    # from fetching an episode twice.
    downloaded: frozenset[int] = frozenset()
    # The same, of the grabs of the last JUST_GRABBED (library.py): the Downloads page may not
    # have looked yet. A phone says `downloading` for these and for what that page lists, never
    # for an older history row alone (Tulsa King, 2026-12-19).
    just_grabbed: frozenset[int] = frozenset()
    next_episode: Episode | None = None  # the first numbered episode still to air
    # There is a library (named before the folder library: Plex, or the folder library, or
    # both; app/services/library_source.py `has_library`): only then does the window show what
    # you have and miss. Then, for tracked shows (see app.services.missing): the latest season
    # (the highest with an aired regular numbered episode), its episodes neither had nor
    # downloaded (ids) that aired at least a day ago (`missing`) or less (`new`), and the
    # episodes had (ids, any season), the only ones that count as had: `in_plex`, the main
    # source's (Plex's with a token; with the folders only, theirs, "In your library"), and
    # `in_folders`, beside Plex the ones only the folders have ("✓ Downloaded").
    plex_connected: bool = False
    latest_season: int | None = None
    missing: frozenset[int] = frozenset()
    new: frozenset[int] = frozenset()
    in_plex: frozenset[int] = frozenset()
    in_folders: frozenset[int] = frozenset()

    def is_downloaded(self, episode: Episode) -> bool:
        return episode.id in self.downloaded

    def is_missing(self, episode: Episode) -> bool:
        return episode.id in self.missing

    def is_new(self, episode: Episode) -> bool:
        """Aired less than a day ago and neither in Plex nor downloaded: not missing yet."""
        return episode.id in self.new

    def is_in_plex(self, episode: Episode) -> bool:
        """In the main source: the user's Plex libraries (with the folders only, the folders)."""
        return episode.id in self.in_plex

    def is_in_folders(self, episode: Episode) -> bool:
        """Beside Plex, in the user's own folders only (Plex doesn't have it)."""
        return episode.id in self.in_folders

    @property
    def had(self) -> frozenset[int]:
        """The ids of the episodes had, from either source."""
        return self.in_plex | self.in_folders


class GrabTarget(DomainModel):
    """What a grabbed release is for: recorded in the download history, drives calendar flags."""

    media_type: MediaType
    media_id: int  # TVMaze show id (tv) or TMDB movie id (movie)
    season: int | None = None
    episode: int | None = None  # None with a season set = whole-season pack

    @model_validator(mode="after")
    def _tv_needs_season(self) -> Self:
        if self.media_type is MediaType.TV and self.season is None:
            raise ValueError("TV grabs must name a season")
        if self.episode is not None and self.season is None:
            raise ValueError("an episode needs a season")
        return self


class GrabOutcome(StrEnum):
    SAVED = "saved"  # .torrent written to the watch folder
    SENT = "sent"  # handed to the torrent program on a NAS or another computer
    OPENED = "opened"  # .torrent or magnet opened in the torrent program on this PC


class GrabResult(DomainModel):
    outcome: GrabOutcome
    path: str | None = None  # the .torrent file written (SAVED, or OPENED from a file)
    message: str  # short text for the UI


class QuickDownloadResult(DomainModel):
    """What a one-click download did: the release it picked (if any) and how the grab went."""

    found: bool  # False: no release was good enough, and nothing was grabbed
    # The target was in the download history already (e.g. grabbed meanwhile from another
    # window or by the automatic downloads): nothing was searched or grabbed; `found` is False.
    already_downloaded: bool = False
    # With `already_downloaded`, for a person's own click: the grab is still on the Downloads page
    # (on its way or finished there) or only just made, so the words say where it is. A person's
    # click is refused for nothing else: an older history entry alone never stops it.
    on_the_page: bool = False
    release_title: str | None = None
    quality: str | None = None  # the picked release's resolution ("1080p"), when its title says
    seeders: int | None = None
    size_bytes: int | None = None  # the picked release's size, when its source tells
    grab: GrabResult | None = None


class MissingRunReport(DomainModel):
    """What one "Download missing" run did, by episode label ("Severance S02E04")."""

    show_id: int
    total: int = 0  # episodes this run set out to fetch (at most the per-run cap)
    downloaded: tuple[str, ...] = ()  # grabbed by this run
    already: tuple[str, ...] = ()  # found in the download history meanwhile: nothing searched
    not_found: tuple[str, ...] = ()  # no good enough release yet
    left_over: int = 0  # missing episodes beyond the per-run cap, not tried
    error: str | None = None  # the failed grab's user-facing reason; the run stopped there


class AutoDownloaded(DomainModel):
    """Event: the automatic downloads grabbed a new episode."""

    label: str  # "Severance S02E04"
    quality: str | None = None  # the release's resolution ("1080p"), when its title says
    # Which title it is, for the apps' pop-up cards (notice_ids.py); what isn't known is None.
    show_id: int | None = None  # TVMaze's
    tmdb_id: int | None = None  # the show's
    season: int | None = None
    episode: int | None = None  # None for a season pack
    poster: str | None = None


class AutoGaveUp(DomainModel):
    """Event: an episode wasn't found within the automatic downloads' window; it isn't tried
    again."""

    label: str  # "Severance S02E04"
    key: str | None = None  # "episode:<episode id>": what the release chooser takes (given-up routes)
    show_id: int | None = None  # which title it is, as `AutoDownloaded`'s
    tmdb_id: int | None = None
    season: int | None = None
    episode: int | None = None
    poster: str | None = None


class AutoError(DomainModel):
    """Event: a grab failed (no torrent program, unwritable folder, ...); that run stopped."""

    message: str  # user-facing reason, as the one-click Download reports it


class AutoMovieDownloaded(DomainModel):
    """Event: the automatic downloads grabbed a film from the watchlist (it left the list)."""

    title: str  # "Dune: Part Three"
    quality: str | None = None  # the release's resolution ("1080p"), when its title says
    tmdb_id: int | None = None  # which film it is, for the apps' pop-up cards (notice_ids.py)
    poster: str | None = None


class AutoMovieGaveUp(DomainModel):
    """Event: a watchlist film wasn't found within the automatic downloads' window; its
    "Download when it's out" switch went off."""

    title: str  # "Dune: Part Three"
    key: str | None = None  # "movie:<TMDB id>": what the release chooser takes (given-up routes)
    tmdb_id: int | None = None
    poster: str | None = None


AutoEvent: TypeAlias = (
    AutoDownloaded | AutoGaveUp | AutoError | AutoMovieDownloaded | AutoMovieGaveUp
)


class AutoDownloadReport(DomainModel):
    """What one run of the automatic downloads did."""

    downloaded: tuple[AutoDownloaded, ...] = ()
    not_found: tuple[str, ...] = ()  # labels searched without a good enough release (tried again)
    gave_up: tuple[str, ...] = ()  # labels
    error: str | None = None  # the AutoError message that stopped the run
    # Watchlist films: downloaded, searched without a good enough release, given up (titles).
    movies_downloaded: tuple[AutoMovieDownloaded, ...] = ()
    movies_not_found: tuple[str, ...] = ()
    movies_gave_up: tuple[str, ...] = ()


class WatchlistEntry(DomainModel):
    """A film on the user's watchlist: the TMDB list data it was saved with (enough to draw its
    card offline), its release dates as TMDB's details last said, and the automatic downloads'
    "Download when it's out" switch with its tries."""

    movie: Movie
    added_at: UtcDatetime
    auto_download: bool = True  # "Download when it's out"
    imdb_id: ImdbId = None  # from TMDB's details (list entries rarely carry one)
    digital_release: date | None = None  # for the TMDB client's region
    theatrical_release: date | None = None
    details_at: UtcDatetime | None = None  # when the release dates were last read from TMDB
    tries: int = 0  # automatic searches that found nothing good enough (or failed to grab)
    first_try: UtcDatetime | None = None
    last_try: UtcDatetime | None = None
    gave_up: bool = False  # the automatic downloads stopped looking (the switch went off)
    # In the download history (read with the row, never stored): a grab keeps a film on the
    # lists, its switch off; the card says it was downloaded, the automatic downloads skip it.
    downloaded: bool = False
    downloaded_at: UtcDatetime | None = None  # its latest grab, when `downloaded` (if known)

    @property
    def movie_id(self) -> int:
        return self.movie.id


class TorrentApp(DomainModel):
    """The torrent program Windows opens magnet links / .torrent files with."""

    name: str  # friendly name, e.g. "qBittorrent"
    # The program .torrent files open in, when Windows has another one for them than for magnet
    # links (`name`); None when it's the same one.
    torrent_files: str | None = None


class QBittorrentState(DomainModel):
    """qBittorrent's settings file as AirGrabber reads it (app/services/qbittorrent_setup.py)."""

    exists: bool  # the settings file is there (qBittorrent ran, or was set up, before)
    quiet: bool  # no "Add new torrent" pop-up for each download: set up for AirGrabber
    save_path: str  # its default save folder, as a Windows path


class QBittorrentSetupResult(StrEnum):
    """What turning qBittorrent's "Add new torrent" pop-up off did."""

    DONE = "done"  # the settings file was changed
    ALREADY = "already"  # nothing to change: no pop-up already
    RUNNING = "running"  # qBittorrent runs: nothing changed (close it and try again)
    FAILED = "failed"  # the file couldn't be read or written


class QBittorrentInstallResult(StrEnum):
    """How installing qBittorrent with winget went: installed, or why not (from winget's exit
    code; its output is never read)."""

    INSTALLED = "installed"  # winget installed it and Windows opens torrents with it
    NO_WINGET = "no_winget"  # Windows' app installer (winget) is missing or wouldn't start
    OFFLINE = "offline"  # the download failed: no internet, a proxy or a certificate problem
    DECLINED = "declined"  # Windows' permission prompt was answered No
    BUSY = "busy"  # another installation was running
    NO_SPACE = "no_space"  # the disk is full
    BLOCKED = "blocked"  # the PC's policies don't allow installing it
    RESTART = "restart"  # Windows needs a restart first
    NOT_LINKED = "not_linked"  # qBittorrent is there, but Windows doesn't open torrents with it
    RUNNING = "running"  # a reinstall: qBittorrent is open, and has to be closed first
    FAILED = "failed"  # anything else

    @property
    def installed(self) -> bool:
        return self is QBittorrentInstallResult.INSTALLED


class IndexerState(StrEnum):
    WAITING = "waiting"
    SEARCHING = "searching"
    FOUND = "found"
    EMPTY = "empty"
    FAILED = "failed"
    SKIPPED = "skipped"


class IndexerStatus(DomainModel):
    """Where one indexer stands in a running torrent search."""

    name: str  # BaseIndexer.name
    label: str  # BaseIndexer.label
    state: IndexerState
    count: int = 0  # raw hits (FOUND), before merging and filtering
    message: str | None = None  # why it was SKIPPED or FAILED
    web_url: str | None = None  # that indexer's own search page for the first query
    resting: bool = False  # SKIPPED because it kept failing (TorrentSearchService's rest)


class SearchUpdate(DomainModel):
    """A snapshot of a running torrent search; every update replaces the previous one."""

    statuses: tuple[IndexerStatus, ...]
    releases: tuple[TorrentRelease, ...]  # merged, relevant, settings-filtered; seeders desc
    # The merged releases that failed the relevance or settings filters; seeders desc.
    hidden: tuple[TorrentRelease, ...] = ()
    done: bool


class UpdateInfo(DomainModel):
    current: str  # version running now
    latest: str  # version on GitHub
    available: bool  # latest is newer than current
    skipped: bool = False  # latest is the version this copy went back from: not offered again
    installable: bool  # False in a development copy, which is never overwritten


class ProwlarrSetupResult(DomainModel):
    """What the automatic setup of a Prowlarr on this PC did during one run."""

    connected: bool = False  # found it and saved its URL and API key in Settings
    added: tuple[str, ...] = ()  # names of the public sites added to it, in the order added
    unfinished: bool = False  # something is still missing (its site list isn't there yet): ask again later


class ProwlarrState(StrEnum):
    CONNECTED_LOCAL = "connected_local"  # the configured Prowlarr answers and runs on this PC
    CONNECTED_REMOTE = "connected_remote"  # it answers from another computer
    NOT_RUNNING = "not_running"  # installed on this PC (config.xml), but it doesn't answer
    NOT_INSTALLED = "not_installed"  # nothing configured and none on this PC
    NOT_CONNECTED = "not_connected"  # configured, but the URL or key doesn't work
    GETTING = "getting"  # AirGrabber's own Prowlarr is being fetched or is starting


class ProwlarrStatus(DomainModel):
    """Where AirGrabber stands with Prowlarr (Settings → Quality & sources)."""

    state: ProwlarrState
    sites: int | None = Field(default=None, ge=0)  # CONNECTED_LOCAL: its enabled sites, if read
    # …of which it has stopped asking for now (they keep failing); None when it couldn't be read
    sites_failing: int | None = Field(default=None, ge=0)
    retrying: bool = False  # setup hasn't finished adding the sites and will try again
    address: str = ""  # the web address "Open Prowlarr" opens; "" when there is none
    built_in: bool = False  # the Prowlarr is AirGrabber's own (app/services/builtin_prowlarr.py)
    fraction: float | None = Field(default=None, ge=0, le=1)  # GETTING: how far the download is
    note: str = ""  # translated: why its own Prowlarr isn't running (blocked, couldn't be fetched)
    # The other Prowlarr on this PC isn't answering: "Use AirGrabber's own" is offered
    # (BuiltInProwlarr.offer / use_own).
    use_own: bool = False
    # AirGrabber switched to its own by itself (a day without an answer): "Use the old one again".
    use_old: bool = False
    # Translated: why that switch happened (by itself after a day, after a move, or on the person's click); "" without use_old.
    use_old_note: str = ""
    built_in_possible: bool = False  # "Install Prowlarr" can bring AirGrabber's own
