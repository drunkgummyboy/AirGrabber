"""Plex (app/services/plex.py): plex.tv's and the Plex Media Server's JSON → models.

The wire models validate the replies at the boundary (unknown fields ignored); the domain models
are what the services hand on and the Settings box and the connect window show. No domain model
ever holds the Plex token: it lives in the settings (`plex_token`, and a server that isn't the
account's own its own `plex_server_token`) and travels in the X-Plex-Token header only; the one
wire model that brings a server's token from plex.tv keeps it a SecretStr.
"""

from __future__ import annotations

from datetime import datetime
from enum import StrEnum
from typing import Annotated, Any, Literal

from pydantic import BaseModel, BeforeValidator, ConfigDict, Field, SecretStr

from app.models.domain import DomainModel
from app.models.types import UtcDatetime


def _text(value: Any) -> Any:
    """Plex writes keys as strings, but a number is read as one too."""
    return str(value) if isinstance(value, int) and not isinstance(value, bool) else value


def _number(value: Any) -> Any:
    """An index Plex may write as a string ("3")."""
    if isinstance(value, str) and value.strip().isdigit():
        return int(value)
    return value


_Key = Annotated[str, BeforeValidator(_text)]
_Index = Annotated[int | None, BeforeValidator(_number)]


class _Wire(BaseModel):
    model_config = ConfigDict(frozen=True, extra="ignore", populate_by_name=True)


# -- plex.tv ---------------------------------------------------------------------------------------


class PlexPinReply(_Wire):
    """POST /api/v2/pins and GET /api/v2/pins/{id}: `auth_token` once the code was entered."""

    id: int
    code: str
    expires_at: datetime | None = Field(default=None, alias="expiresAt")
    expires_in: int | None = Field(default=None, alias="expiresIn")  # seconds
    auth_token: str | None = Field(default=None, alias="authToken")


class PlexConnectionReply(_Wire):
    protocol: str = "http"
    address: str = ""
    port: int | None = None
    uri: str
    local: bool = False
    relay: bool = False


class PlexResourceReply(_Wire):
    """One of /api/v2/resources: a server (`provides` holds "server"), player or the like."""

    name: str = ""
    product: str = ""
    client_identifier: str = Field(alias="clientIdentifier")
    provides: str = ""
    owned: bool = False
    home: bool = False  # a server of the user's Plex Home (not the account's own)
    # The token requests to this server take (a shared or Plex Home server's own; a secret).
    access_token: SecretStr | None = Field(default=None, alias="accessToken")
    connections: list[PlexConnectionReply] = Field(default_factory=list)

    @property
    def is_server(self) -> bool:
        return "server" in (part.strip() for part in self.provides.split(","))


# -- the server ------------------------------------------------------------------------------------


class PlexGuidReply(_Wire):
    id: str


def _flag(value: Any) -> bool:
    """A Plex yes/no that is written true, 1 or "1"."""
    return value is True or value == 1 or value == "1"


class PlexStreamReply(_Wire):
    """One of a part's streams (`Stream`): `stream_type` 1 picture, 2 sound, 3 subtitles; an external
    subtitle file has a `key`. Only the language and the marks are read."""

    stream_type: _Index = Field(default=None, alias="streamType")
    language_tag: str | None = Field(default=None, alias="languageTag")  # "en", "pt-BR"
    language_code: str | None = Field(default=None, alias="languageCode")  # "eng"
    default: Annotated[bool, BeforeValidator(_flag)] = False
    forced: Annotated[bool, BeforeValidator(_flag)] = False


class PlexPartReply(_Wire):
    """A version's file: `key` is where the server hands it out ("/library/parts/…")."""

    key: str | None = None
    streams: list[PlexStreamReply] = Field(default_factory=list, alias="Stream")
    size: int | None = None
    container: str | None = None
    file: str | None = None  # the file as the server sees it ("/volume1/video/Movies/…"): ▶ Play


class PlexMediaReply(_Wire):
    """A film's version as Plex describes it (the first one counts on the Library page)."""

    video_resolution: _Key | None = Field(default=None, alias="videoResolution")  # "1080", "4k"
    height: _Index = None
    duration: _Index = None  # milliseconds
    parts: list[PlexPartReply] = Field(default_factory=list, alias="Part")


class PlexMarkerReply(_Wire):
    """One of an item's markers (/library/metadata/{key}?includeMarkers=1): "intro" or
    "credits", its start and end in milliseconds."""

    type: str = ""
    start_ms: _Index = Field(default=None, alias="startTimeOffset")
    end_ms: _Index = Field(default=None, alias="endTimeOffset")


class PlexTagReply(_Wire):
    """One of an item's tags (its `Genre` list): the tag's text as the library's language has it."""

    tag: str = ""


class PlexItemReply(_Wire):
    """A show, a film or an episode of /library/sections/{id}/all."""

    rating_key: _Key | None = Field(default=None, alias="ratingKey")
    title: str = ""
    # Continue watching (a hub's items): "episode" / "movie" (others passed over), an
    # episode's show by its title and poster.
    type: str = ""
    grandparent_title: str = Field(default="", alias="grandparentTitle")
    grandparent_thumb: str | None = Field(default=None, alias="grandparentThumb")
    guid: str | None = None  # "plex://show/…" or an old agent's "com.plexapp.agents.thetvdb://…"
    guids: list[PlexGuidReply] = Field(default_factory=list, alias="Guid")  # includeGuids=1
    grandparent_rating_key: _Key | None = Field(default=None, alias="grandparentRatingKey")
    parent_index: _Index = Field(default=None, alias="parentIndex")  # an episode's season
    index: _Index = None  # an episode's number
    # The Library page's (shows and films): year, the server's picture path, when it came in
    # (Unix seconds), a show's seasons and episodes, a film's files.
    year: _Index = None
    thumb: str | None = None
    added_at: _Index = Field(default=None, alias="addedAt")
    child_count: _Index = Field(default=None, alias="childCount")
    leaf_count: _Index = Field(default=None, alias="leafCount")
    viewed_leaf_count: _Index = Field(default=None, alias="viewedLeafCount")  # a show's episodes watched
    media: list[PlexMediaReply] = Field(default_factory=list, alias="Media")
    view_count: _Index = Field(default=None, alias="viewCount")  # watched once or more: above 0
    # Playing: where it was left and how long it is (milliseconds), its intro / credits markers.
    view_offset: _Index = Field(default=None, alias="viewOffset")
    last_viewed_at: _Index = Field(default=None, alias="lastViewedAt")  # Unix seconds
    duration: _Index = None
    markers: list[PlexMarkerReply] = Field(default_factory=list, alias="Marker")
    genres: list[PlexTagReply] = Field(default_factory=list, alias="Genre")  # shows and films

    def guid_texts(self) -> tuple[str, ...]:
        """Every guid the item names: its own, then the Guid list."""
        own = (self.guid,) if self.guid else ()
        return own + tuple(guid.id for guid in self.guids)


class PlexLocationReply(_Wire):
    """One of a library's folders, as the server sees it ("/volume1/video/TV", "D:\\TV")."""

    path: str = ""


class PlexDirectoryReply(_Wire):
    """A library of /library/sections."""

    key: _Key
    type: str = ""
    title: str = ""
    locations: list[PlexLocationReply] = Field(default_factory=list, alias="Location")


class PlexSearchResultReply(_Wire):
    """One of /library/metadata/{key}/matches' results (Plex's Fix match search): the agent's
    guid ("plex://movie/…", an old agent's "com.plexapp.agents.themoviedb://603?lang=en"), its
    name and year."""

    guid: str = ""
    name: str = ""
    year: _Index = None


class PlexHubReply(_Wire):
    """One hub of /hubs/continueWatching (Plex's "Continue Watching": `hubIdentifier`
    "home.continue"), its items as `Metadata`."""

    hub_identifier: str = Field(default="", alias="hubIdentifier")
    metadata: list[PlexItemReply] = Field(default_factory=list, alias="Metadata")


class PlexContainerReply(_Wire):
    size: int = 0
    total_size: int | None = Field(default=None, alias="totalSize")
    offset: int = 0
    machine_identifier: str | None = Field(default=None, alias="machineIdentifier")
    directories: list[PlexDirectoryReply] = Field(default_factory=list, alias="Directory")
    metadata: list[PlexItemReply] = Field(default_factory=list, alias="Metadata")
    hubs: list[PlexHubReply] = Field(default_factory=list, alias="Hub")
    search_results: list[PlexSearchResultReply] = Field(default_factory=list, alias="SearchResult")


class PlexReply(_Wire):
    container: PlexContainerReply = Field(alias="MediaContainer")


# -- domain ----------------------------------------------------------------------------------------


class PlexFilmFile(DomainModel):
    """A film's biggest version's file (for a phone-sized copy): where the server hands it out
    (`part_key`, never logged with the server's address), its size, height and length."""

    part_key: str
    size: int
    height: int
    duration_s: float
    container: str = ""


class PlexCopy(DomainModel):
    """One file of a film or episode as Plex has it (every version; the old-copy lookup,
    app/services/old_copies.py): the file as the server sees it (never logged) and that
    version's own picture quality ("4K", "1080p", "720p", "SD"; None when Plex says none)."""

    file: str
    quality: str | None = None


class PlexFiles(DomainModel):
    """One film or episode as Plex has it for "Move to …" (app/services/move_files.py): its Plex key (an
    episode's own ratingKey), `watched` as the Plex account has it, and every version's file. `season` /
    `episode` only for an episode. The files are as the server names them; never logged."""

    key: str
    season: int | None = None
    episode: int | None = None
    watched: bool = False
    copies: tuple[PlexCopy, ...] = ()


class PlexPin(DomainModel):
    """The code the user enters at plex.tv/link, and until when it works."""

    id: int
    code: str
    expires_at: UtcDatetime


class PlexConnection(DomainModel):
    """One way to reach a server. `plain`: AirGrabber's own last try for a local connection,
    http://address:port (a router that blocks *.plex.direct names, DNS-rebinding protection)."""

    uri: str
    local: bool = False
    https: bool = False
    plain: bool = False


class PlexServer(DomainModel):
    """A Plex Media Server the account may use, with the ways to reach it plex.tv lists.
    `owned`: the account's own (else a Plex Home or shared server, reached with its own token,
    which no model holds)."""

    machine_id: str
    name: str
    connections: tuple[PlexConnection, ...] = ()
    owned: bool = True


LibraryKind = Literal["show", "movie"]


class PlexLibrary(DomainModel):
    """A show or film library on the server; `on`: its titles count (Settings' tick box)."""

    key: str
    title: str
    kind: LibraryKind
    on: bool = True


class PlexProblem(StrEnum):
    UNREACHABLE = "unreachable"  # plex.tv or the server didn't answer
    SIGNED_OUT = "signed_out"  # the token was refused: connect again
    NO_SERVER = "no_server"  # the account can use no server (or the chosen one is gone)
    CHOOSE_SERVER = "choose_server"  # several servers: the user picks one
    FAILED = "failed"  # an answer that didn't read


class PlexFilms(DomainModel):
    """The films had, by their TMDB and IMDb ids (a film from Plex's old IMDb agent may have
    only the second): in Plex or in the user's own folders (two shelves). `folder_tmdb` /
    `folder_imdb`: of those, the ones only the folders have (Plex has none by either id), told
    apart only beside Plex ("✓ Downloaded" rather than "✓ In Plex"); empty with one source."""

    tmdb: frozenset[int] = frozenset()
    imdb: frozenset[str] = frozenset()
    folder_tmdb: frozenset[int] = frozenset()
    folder_imdb: frozenset[str] = frozenset()

    def has(self, tmdb_id: int | None, imdb_id: str | None = None) -> bool:
        return (tmdb_id is not None and tmdb_id in self.tmdb) or (
            imdb_id is not None and imdb_id in self.imdb
        )

    def only_in_folders(self, tmdb_id: int | None, imdb_id: str | None = None) -> bool:
        """Had from the folders only, beside Plex (see the class docstring)."""
        return (tmdb_id is not None and tmdb_id in self.folder_tmdb) or (
            imdb_id is not None and imdb_id in self.folder_imdb
        )


class PlexShows(DomainModel):
    """The series with an episode had, by their TheTVDB and IMDb ids (only those AirGrabber's
    shows cache knows: `match_scan`): in Plex or in the user's own folders. `folder_tvdb` /
    `folder_imdb`: of those, the ones only the folders have an episode of, told apart only
    beside Plex (as PlexFilms')."""

    tvdb: frozenset[int] = frozenset()
    imdb: frozenset[str] = frozenset()
    folder_tvdb: frozenset[int] = frozenset()
    folder_imdb: frozenset[str] = frozenset()

    def has(self, tvdb_id: int | None, imdb_id: str | None = None) -> bool:
        return (tvdb_id is not None and tvdb_id in self.tvdb) or (
            imdb_id is not None and imdb_id in self.imdb
        )

    def only_in_folders(self, tvdb_id: int | None, imdb_id: str | None = None) -> bool:
        """Had from the folders only, beside Plex (see the class docstring)."""
        return (tvdb_id is not None and tvdb_id in self.folder_tvdb) or (
            imdb_id is not None and imdb_id in self.folder_imdb
        )


class PlexCounts(DomainModel):
    """What the last check found: `episodes` of `shows` of the series anyone follows, `films`,
    and the Plex shows AirGrabber doesn't know (`unmatched_shows`, counted, not stored)."""

    episodes: int = 0
    shows: int = 0
    films: int = 0
    unmatched_shows: int = 0
    checked_at: UtcDatetime | None = None


class PlexStatus(DomainModel):
    """The Settings box's state."""

    connected: bool = False  # a token is stored
    server: PlexServer | None = None  # the chosen server (its name), once picked
    servers: tuple[PlexServer, ...] = ()  # the owned servers (the dropdown with two or more)
    libraries: tuple[PlexLibrary, ...] = ()
    counts: PlexCounts = Field(default_factory=PlexCounts)
    problem: PlexProblem | None = None
    checking: bool = False


class PlexEpisode(DomainModel):
    """One episode of a show in Plex (`PlexService.episodes`): its ratingKey, season, number
    and title. Season 0 holds the specials."""

    key: str
    season: int | None = None
    episode: int | None = None
    title: str = ""


class PlexTrack(DomainModel):
    """A sound or subtitle track as far as a TV says it: its language (a base code, "" when the file names none)
    and the marks. Never a title, file name or path."""

    language: str = ""
    default: bool = False
    forced: bool = False


class PlexTracks(DomainModel):
    """The tracks Plex lists for a version's first part, in the file's order, and that part's size in bytes
    (what tells a folder file from its Plex twin)."""

    audio: tuple[PlexTrack, ...] = ()
    subtitles: tuple[PlexTrack, ...] = ()
    size: int | None = None


class PlexVideo(DomainModel):
    """A film's or an episode's file to play (▶ Play, app/services/playback.py): its ratingKey,
    the file as the Plex server sees it (`file`: a path on the server, never logged), an
    episode's season, number and title, and whether it was watched. For the player: where Plex
    says it was left (`view_offset_ms`, 0: from the start) and its length, in milliseconds; the
    intro's (start, end) and the credits' start when Plex has those markers (`markers_known`:
    they were asked for with the video, a film's `film_video`, so the player doesn't ask
    again)."""

    key: str
    file: str
    season: int | None = None
    episode: int | None = None
    title: str = ""
    watched: bool = False
    view_offset_ms: int = 0
    duration_ms: int = 0
    intro: tuple[int, int] | None = None
    credits_ms: int | None = None
    markers_known: bool = False
    # When it was last watched, Unix seconds (Plex's lastViewedAt; a folder video's place's own time):
    # Continue watching's order. None: not known.
    last_viewed_at: int | None = None


class PlexTitle(DomainModel):
    """A show or film in Plex as the Library page shows it (`plex_titles`, replaced per check).
    `thumb`: the server's picture path (fetched with the token in its header only); `show_id`:
    the TVMaze id AirGrabber matched a show to (None: not known yet); `resolution`: "4K",
    "1080p", "720p", "SD" (films)."""

    kind: LibraryKind
    key: str
    title: str
    year: int | None = None
    thumb: str | None = None
    added_at: UtcDatetime | None = None
    seasons: int | None = None
    episodes: int | None = None
    resolution: str | None = None
    show_id: int | None = None
    tvdb_id: int | None = None
    imdb_id: str | None = None
    tmdb_id: int | None = None
    # Only on the Library page's copy of a Plex film Plex got wrong (app/services/plex_film_fixes.py),
    # never stored: TMDB's poster path shown instead of Plex's thumb, an unmatched film's best-guess TMDB id
    # (TMDB's search found it; never `tmdb_id`, which only Plex fills), and whether its card offers Fix match.
    poster_path: str | None = None
    guess_tmdb_id: int | None = None
    needs_fix: bool = False


class PlexContinue(DomainModel):
    """One of Plex's "Continue watching" (`PlexService.continue_watching`): the show or film
    (`title`, the last check's copy when it knows it, else made from the item: an episode's
    show by its key, title and poster) and the video to play, where Plex left it and its
    length (for an episode its season, number and title: the card's code)."""

    title: PlexTitle
    video: PlexVideo


class PlexScan(DomainModel):
    """One check's result, ready to store: the matched episodes as (TVMaze show id, season,
    episode), the films as (TMDB id, IMDb id), and what was counted."""

    episodes: frozenset[tuple[int, int, int]] = frozenset()
    films: frozenset[tuple[int | None, str | None]] = frozenset()
    shows: int = 0  # Plex shows read
    unmatched_shows: int = 0
    unmatched_films: int = 0  # films without a TMDB or IMDb id
    libraries: tuple[PlexLibrary, ...] = ()
    titles: tuple[PlexTitle, ...] = ()  # every show and film read, for the Library page
    # Each of those titles' Plex genre tags by its key (empty: Plex tags it with none); never
    # stored in the database: PlexService hands them to whoever subscribed (`subscribe_genres`).
    genres: dict[str, tuple[str, ...]] = Field(default_factory=dict)
    # Each title's watched count by its key: (watched, of how many, last watched in Unix seconds):
    # a show's episodes, a film 1 of 1. Plex's own account's, as Continue watching is. Never stored
    # either: PlexService hands it to whoever subscribed (`subscribe_watched`, the WatchBook).
    watched: dict[str, tuple[int, int, int | None]] = Field(default_factory=dict)
    # Each film's length in minutes by its key (Plex's section listing): the Library page's Length filter's
    # (app/services/phone/library_facts.py); never stored either (`PlexService.subscribe_lengths`).
    lengths: dict[str, int] = Field(default_factory=dict)
