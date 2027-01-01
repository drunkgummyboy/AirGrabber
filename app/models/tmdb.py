"""TMDB wire format (https://developer.themoviedb.org/reference) → domain models.

Payloads are validated here, at the boundary; nothing downstream ever sees raw dicts.
Field names mirror the API; shapes were checked against live responses (tests/fixtures/tmdb).
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import date, datetime
from enum import IntEnum
from typing import Annotated, Any

from pydantic import BaseModel, BeforeValidator, ConfigDict, Field, model_validator

from app.models.domain import (
    CastMember,
    DiscoverShow,
    Movie,
    MovieDetails,
    TitleInfo,
    TVDetails,
    Video,
)
from app.models.person import Person, PersonCredit, PersonMatch
from app.models.types import ImdbId, OptionalDate


def _empty_to_none(value: object) -> object:
    return None if value == "" else value


# Release dates are ISO datetimes ("2026-10-06T00:00:00.000Z"); "" when unknown.
_OptionalDatetime = Annotated[datetime | None, BeforeValidator(_empty_to_none)]


class ReleaseType(IntEnum):
    """TMDB release types (`release_dates[].type`)."""

    PREMIERE = 1
    THEATRICAL_LIMITED = 2
    THEATRICAL = 3
    DIGITAL = 4
    PHYSICAL = 5
    TV = 6


class _Wire(BaseModel):
    model_config = ConfigDict(frozen=True, extra="ignore")


class TMDBMovieItem(_Wire):
    """A film in a list response: /trending/movie, /discover/movie, /search/movie."""

    id: int
    title: str
    original_title: str | None = None
    original_language: str | None = None
    overview: str | None = None
    release_date: OptionalDate = None  # for /discover with a region: that region's release
    poster_path: str | None = None
    backdrop_path: str | None = None
    vote_average: float | None = None
    vote_count: int | None = None
    popularity: float | None = None
    genre_ids: list[int] = Field(default_factory=list)

    def to_movie(self) -> Movie:
        return Movie(
            id=self.id,
            title=self.title,
            original_title=self.original_title,
            original_language=self.original_language,
            overview=self.overview or "",
            release_date=self.release_date,
            poster_path=self.poster_path or None,
            backdrop_path=self.backdrop_path or None,
            vote_average=self.vote_average or 0.0,
            vote_count=self.vote_count or 0,
            popularity=self.popularity or 0.0,
            genre_ids=tuple(self.genre_ids),
        )


class TMDBTVItem(_Wire):
    """A show in a list response: /trending/tv, /tv/on_the_air, /discover/tv."""

    id: int
    name: str
    original_name: str | None = None
    original_language: str | None = None
    overview: str | None = None
    first_air_date: OptionalDate = None
    poster_path: str | None = None
    vote_average: float | None = None
    vote_count: int | None = None
    popularity: float | None = None
    origin_country: list[str] = Field(default_factory=list)
    genre_ids: list[int] = Field(default_factory=list)

    def to_discover_show(self) -> DiscoverShow:
        return DiscoverShow(
            id=self.id,
            name=self.name,
            original_name=self.original_name,
            original_language=self.original_language,
            overview=self.overview or "",
            first_air_date=self.first_air_date,
            poster_path=self.poster_path or None,
            vote_average=self.vote_average or 0.0,
            vote_count=self.vote_count or 0,
            popularity=self.popularity or 0.0,
            origin_country=tuple(self.origin_country),
            genre_ids=tuple(self.genre_ids),
        )


class TMDBExternalIds(_Wire):
    """`append_to_response=external_ids`."""

    imdb_id: str | None = None
    tvdb_id: int | None = None


class TMDBReleaseDate(_Wire):
    type: int
    certification: str | None = None
    release_date: _OptionalDatetime = None

    @property
    def day(self) -> date | None:
        return self.release_date.date() if self.release_date else None


class TMDBCountryReleases(_Wire):
    iso_3166_1: str
    release_dates: list[TMDBReleaseDate] = Field(default_factory=list)


class TMDBReleaseDates(_Wire):
    """`append_to_response=release_dates`: release dates grouped per country."""

    results: list[TMDBCountryReleases] = Field(default_factory=list)

    def for_region(self, region: str) -> list[TMDBReleaseDate]:
        region = region.upper()
        return next(
            (entry.release_dates for entry in self.results if entry.iso_3166_1.upper() == region),
            [],
        )


class TMDBContentRating(_Wire):
    iso_3166_1: str
    rating: str | None = None


class TMDBContentRatings(_Wire):
    """`append_to_response=content_ratings`: a show's rating per country."""

    results: list[TMDBContentRating] = Field(default_factory=list)


AGE_COUNTRIES = ("NL", "BE")  # the age mark the TV shows: the Dutch one first, else the Belgian
_LONGEST_MARK = 12


def _age_mark(mark: str | None) -> str | None:
    text = (mark or "").strip()
    return text if 0 < len(text) <= _LONGEST_MARK else None


class TMDBMovieDetails(_Wire):
    """/movie/{id}?append_to_response=release_dates,external_ids"""

    id: int
    imdb_id: str | None = None
    runtime: int | None = None
    external_ids: TMDBExternalIds = Field(default_factory=TMDBExternalIds)
    release_dates: TMDBReleaseDates = Field(default_factory=TMDBReleaseDates)

    def to_details(self, region: str) -> MovieDetails:
        """The film's details with `region`'s certification and release dates."""
        own = self.release_dates.for_region(region)
        age, age_country = None, None
        for country in AGE_COUNTRIES:
            age = _age_mark(_certification(self.release_dates.for_region(country)))
            if age is not None:
                age_country = country
                break
        return MovieDetails(
            id=self.id,
            imdb_id=self.imdb_id or self.external_ids.imdb_id,
            runtime=self.runtime or None,  # TMDB reports 0 when unknown
            certification=_certification(own),
            age=age,
            age_country=age_country,
            digital_release=_earliest(own, ReleaseType.DIGITAL),
            theatrical_release=_theatrical(own),
        )


class TMDBCollectionLink(_Wire):
    id: int


class TMDBMovieCollection(_Wire):
    """/movie/{id}, read only for the collection (film series) it belongs to."""

    belongs_to_collection: TMDBCollectionLink | None = None


class TMDBNetwork(_Wire):
    name: str = ""


class TMDBAlternativeTitle(_Wire):
    title: str = ""


class TMDBAlternativeTitles(_Wire):
    """`alternative_titles`: a show's are `results`, a film's `titles`."""

    results: list[TMDBAlternativeTitle] = Field(default_factory=list)
    titles: list[TMDBAlternativeTitle] = Field(default_factory=list)


class TMDBTitleNames(_Wire):
    """/tv/{id} or /movie/{id} with `append_to_response=alternative_titles`: the names it goes by."""

    name: str = ""
    original_name: str = ""
    title: str = ""
    original_title: str = ""
    origin_country: list[str] = Field(default_factory=list)
    alternative_titles: TMDBAlternativeTitles = Field(default_factory=TMDBAlternativeTitles)

    def names(self) -> tuple[str, ...]:
        found = [
            self.name,
            self.original_name,
            self.title,
            self.original_title,
            *(entry.title for entry in self.alternative_titles.results),
            *(entry.title for entry in self.alternative_titles.titles),
        ]
        return tuple(dict.fromkeys(name.strip() for name in found if name.strip()))


class TMDBTVDetails(_Wire):
    """/tv/{id}?append_to_response=external_ids"""

    id: int
    status: str | None = None
    number_of_seasons: int | None = None
    external_ids: TMDBExternalIds = Field(default_factory=TMDBExternalIds)
    networks: list[TMDBNetwork] = Field(default_factory=list)
    content_ratings: TMDBContentRatings = Field(default_factory=TMDBContentRatings)

    def to_details(self) -> TVDetails:
        marks = {
            entry.iso_3166_1.upper(): mark
            for entry in self.content_ratings.results
            if (mark := _age_mark(entry.rating)) is not None
        }
        age_country = next((country for country in AGE_COUNTRIES if country in marks), None)
        return TVDetails(
            id=self.id,
            status=self.status or None,
            number_of_seasons=self.number_of_seasons,
            imdb_id=self.external_ids.imdb_id,
            tvdb_id=self.external_ids.tvdb_id,
            networks=tuple(name for network in self.networks if (name := network.name.strip())),
            age=marks[age_country] if age_country is not None else None,
            age_country=age_country,
        )


class TMDBGenre(_Wire):
    name: str = ""


class TMDBListedGenre(_Wire):
    id: int
    name: str = ""


class TMDBGenreList(_Wire):
    """/genre/movie/list and /genre/tv/list: what a list item's `genre_ids` mean."""

    genres: list[TMDBListedGenre] = Field(default_factory=list)

    def to_names(self) -> dict[int, str]:
        return {genre.id: name for genre in self.genres if (name := genre.name.strip())}


def _genre_names(genres: Sequence[TMDBGenre]) -> tuple[str, ...]:
    return tuple(name for genre in genres if (name := genre.name.strip()))


class TMDBMovieInfo(_Wire):
    """/movie/{id}?language=…: what the info window shows (overview and genres in that
    language)."""

    id: int
    overview: str | None = None
    tagline: str | None = None
    genres: list[TMDBGenre] = Field(default_factory=list)
    backdrop_path: str | None = None
    poster_path: str | None = None
    runtime: int | None = None
    status: str | None = None
    original_language: str | None = None
    vote_average: float | None = None
    vote_count: int | None = None

    def to_info(self) -> TitleInfo:
        return TitleInfo(
            id=self.id,
            overview=(self.overview or "").strip(),
            tagline=(self.tagline or "").strip(),
            genres=_genre_names(self.genres),
            backdrop_path=self.backdrop_path or None,
            poster_path=self.poster_path or None,
            runtime=self.runtime or None,  # TMDB reports 0 when unknown
            status=self.status or None,
            original_language=self.original_language or None,
            vote_average=self.vote_average or 0.0,
            vote_count=self.vote_count or 0,
        )


class TMDBTVInfo(_Wire):
    """/tv/{id}?language=…: what the info window shows of a show."""

    id: int
    overview: str | None = None
    tagline: str | None = None
    genres: list[TMDBGenre] = Field(default_factory=list)
    backdrop_path: str | None = None
    poster_path: str | None = None
    number_of_seasons: int | None = None
    status: str | None = None
    original_language: str | None = None
    vote_average: float | None = None
    vote_count: int | None = None

    def to_info(self) -> TitleInfo:
        return TitleInfo(
            id=self.id,
            overview=(self.overview or "").strip(),
            tagline=(self.tagline or "").strip(),
            genres=_genre_names(self.genres),
            backdrop_path=self.backdrop_path or None,
            poster_path=self.poster_path or None,
            seasons=self.number_of_seasons or None,
            status=self.status or None,
            original_language=self.original_language or None,
            vote_average=self.vote_average or 0.0,
            vote_count=self.vote_count or 0,
        )


class TMDBVideo(_Wire):
    """One entry of /movie/{id}/videos or /tv/{id}/videos."""

    key: str = ""
    site: str = ""
    type: str = ""
    official: bool = False
    iso_639_1: str | None = None
    name: str = ""
    published_at: _OptionalDatetime = None

    def to_video(self) -> Video | None:
        """None for an entry without a key (nothing to open)."""
        key = self.key.strip()
        if not key:
            return None
        return Video(
            key=key,
            site=self.site,
            type=self.type,
            official=self.official,
            language=(self.iso_639_1 or "").strip().lower() or None,
            name=self.name,
            published_at=self.published_at,
        )


class TMDBVideos(_Wire):
    results: list[TMDBVideo] = Field(default_factory=list)

    def to_videos(self) -> list[Video]:
        return [video for item in self.results if (video := item.to_video()) is not None]


class TMDBCastCredit(_Wire):
    """A cast entry of /movie/{id}/credits."""

    id: int | None = None  # the person's
    name: str = ""
    character: str | None = None
    profile_path: str | None = None

    def to_member(self) -> CastMember | None:
        name = self.name.strip()
        if not name:
            return None
        return CastMember(
            name=name,
            character=(self.character or "").strip(),
            profile_path=self.profile_path or None,
            id=self.id or None,
        )


class TMDBCredits(_Wire):
    """/movie/{id}/credits (the cast in billing order)."""

    cast: list[TMDBCastCredit] = Field(default_factory=list)

    def to_cast(self) -> list[CastMember]:
        return [member for item in self.cast if (member := item.to_member()) is not None]


class TMDBEpisodeCredits(_Wire):
    """/tv/{id}/season/{s}/episode/{e}/credits: the episode's regulars, then its guest stars."""

    cast: list[TMDBCastCredit] = Field(default_factory=list)
    guest_stars: list[TMDBCastCredit] = Field(default_factory=list)

    def to_cast(self) -> list[CastMember]:
        """Regulars first, then guests, each person once (by TMDB id; the first part kept)."""
        seen: set[int] = set()
        members: list[CastMember] = []
        for item in (*self.cast, *self.guest_stars):
            member = item.to_member()
            if member is None or (member.id is not None and member.id in seen):
                continue
            if member.id is not None:
                seen.add(member.id)
            members.append(member)
        return members


class TMDBRole(_Wire):
    character: str | None = None
    episode_count: int | None = None


class TMDBAggregateCast(_Wire):
    """A cast entry of /tv/{id}/aggregate_credits: one actor with every part they played."""

    id: int | None = None  # the person's
    name: str = ""
    profile_path: str | None = None
    roles: list[TMDBRole] = Field(default_factory=list)

    def to_member(self) -> CastMember | None:
        name = self.name.strip()
        if not name:
            return None
        # The part they played most (the first such when tied).
        named = [role for role in self.roles if (role.character or "").strip()]
        main = max(named, key=lambda role: role.episode_count or 0, default=None)
        return CastMember(
            name=name,
            character=(main.character or "").strip() if main is not None else "",
            profile_path=self.profile_path or None,
            id=self.id or None,
        )


class TMDBAggregateCredits(_Wire):
    """/tv/{id}/aggregate_credits (the whole run's cast, the most seen first)."""

    cast: list[TMDBAggregateCast] = Field(default_factory=list)

    def to_cast(self) -> list[CastMember]:
        return [member for item in self.cast if (member := item.to_member()) is not None]


class TMDBFindResults(_Wire):
    """/find/{external_id}: what TMDB knows under another site's id (only shows are used)."""

    tv_results: list[TMDBTVItem] = Field(default_factory=list)

    def first_tv_id(self) -> int | None:
        return self.tv_results[0].id if self.tv_results else None


class TMDBTitle(_Wire):
    """A film or a show as MediaForge (Forge) uses it: an entry of /search/movie or /search/tv,
    or /movie/{id} or /tv/{id}. A show's `name` / `original_name` / `first_air_date` map onto
    `title` / `original_title` / `date` (MediaForge's `TmdbResult`)."""

    id: int
    title: str
    original_title: str | None = None
    date: str | None = None  # "YYYY-MM-DD" as TMDB sends it; "" or None when unknown
    overview: str = ""
    poster_path: str | None = None
    backdrop_path: str | None = None
    popularity: float = 0

    @model_validator(mode="before")
    @classmethod
    def _map_tv_fields(cls, data: Any) -> Any:
        if not isinstance(data, dict):
            return data
        fields: dict[str, Any] = dict(data)
        fields.setdefault("title", fields.get("name"))
        fields.setdefault("original_title", fields.get("original_name"))
        fields["date"] = (
            fields.get("release_date") or fields.get("first_air_date") or fields.get("date")
        )
        if fields.get("overview") is None:
            fields["overview"] = ""
        return fields

    @property
    def year(self) -> int | None:
        if self.date and len(self.date) >= 4 and self.date[:4].isdigit():
            return int(self.date[:4])
        return None


class TMDBTitleIds(TMDBTitle):
    """/movie/{id} or /tv/{id}?append_to_response=external_ids: a title with the ids other sites
    give it (the folder library's titles, app/services/folder_library/match.py). A film has
    its IMDb id at the top too."""

    imdb_id: ImdbId = None
    external_ids: TMDBExternalIds = Field(default_factory=TMDBExternalIds)

    @property
    def imdb(self) -> str | None:
        return self.imdb_id or self.external_ids.imdb_id or None

    @property
    def tvdb(self) -> int | None:
        return self.external_ids.tvdb_id or None


class TMDBSeasonEpisode(_Wire):
    """An episode of /tv/{id}/season/{n} (MediaForge's `TmdbEpisode`)."""

    episode_number: int
    name: str = ""
    overview: str | None = None


class TMDBSeason(_Wire):
    """/tv/{id}/season/{n}: the season's poster and its episodes' names (MediaForge's
    `TmdbSeason`)."""

    season_number: int
    poster_path: str | None = None
    episodes: tuple[TMDBSeasonEpisode, ...] = ()


def _loose_date(value: object) -> object:
    """A person's date as TMDB writes it ("1963-12-18"); one it can't mean ("", "1963-00-00")
    is unknown rather than a broken answer."""
    if isinstance(value, str):
        try:
            return date.fromisoformat(value)
        except ValueError:
            return None
    return value


_PersonDate = Annotated[date | None, BeforeValidator(_loose_date)]


class TMDBPersonResult(_Wire):
    """A person in /search/person's results."""

    id: int
    name: str
    known_for_department: str | None = None
    profile_path: str | None = None
    known_for: list[Any] | None = None

    def to_match(self) -> PersonMatch:
        titles = []
        for entry in self.known_for or []:
            if isinstance(entry, dict):
                name = entry.get("title") or entry.get("name")
                if isinstance(name, str) and name:
                    titles.append(name)
        return PersonMatch(
            id=self.id,
            name=self.name,
            department=self.known_for_department or "",
            profile_path=self.profile_path,
            known_for=tuple(titles),
        )


class TMDBPerson(_Wire):
    """/person/{id} (its combined_credits are read part by part: `to_person_credit`)."""

    id: int
    name: str = ""
    biography: str | None = None
    birthday: _PersonDate = None
    deathday: _PersonDate = None
    place_of_birth: str | None = None
    known_for_department: str | None = None
    profile_path: str | None = None

    def to_person(self, credits: Sequence[PersonCredit]) -> Person:
        return Person(
            id=self.id,
            name=self.name,
            biography=(self.biography or "").strip(),
            birthday=self.birthday,
            deathday=self.deathday,
            place_of_birth=(self.place_of_birth or "").strip() or None,
            known_for=(self.known_for_department or "").strip() or None,
            profile_path=self.profile_path or None,
            credits=tuple(credits),
        )


class _TMDBCreditHead(_Wire):
    media_type: str = ""
    character: str | None = None
    adult: bool | None = None


def to_person_credit(raw: object) -> PersonCredit | None:
    """A cast part of /person/{id}'s combined_credits: a film ("movie") or a series ("tv"),
    as TMDB's lists describe them; None for anything else, and for a title TMDB flags adult
    (left out as the searches leave them out, `include_adult=false`)."""
    head = _TMDBCreditHead.model_validate(raw)
    if head.adult:
        return None
    title: Movie | DiscoverShow
    if head.media_type == "movie":
        title = TMDBMovieItem.model_validate(raw).to_movie()
    elif head.media_type == "tv":
        title = TMDBTVItem.model_validate(raw).to_discover_show()
    else:
        return None
    return PersonCredit(title=title, character=(head.character or "").strip())


def _earliest(releases: Sequence[TMDBReleaseDate], release_type: ReleaseType) -> date | None:
    days = [day for r in releases if r.type == release_type and (day := r.day) is not None]
    return min(days, default=None)


def _theatrical(releases: Sequence[TMDBReleaseDate]) -> date | None:
    return _earliest(releases, ReleaseType.THEATRICAL) or _earliest(
        releases, ReleaseType.THEATRICAL_LIMITED
    )


def _certification(releases: Sequence[TMDBReleaseDate]) -> str | None:
    """First non-empty rating, preferring the digital release's, then the theatrical one's."""
    rated = [(r.type, rating) for r in releases if (rating := (r.certification or "").strip())]
    for preferred in (ReleaseType.DIGITAL, ReleaseType.THEATRICAL):
        for release_type, rating in rated:
            if release_type == preferred:
                return rating
    return rated[0][1] if rated else None
