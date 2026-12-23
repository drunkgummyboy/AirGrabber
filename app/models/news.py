"""The news band's pieces (app/services/news.py reads the feeds and keeps these; docs: the news band
contract). Titles are named by an id only: a followed show's TVMaze id, a followed film's TMDB id."""

from __future__ import annotations

from datetime import date
from typing import Literal

from pydantic import Field

from app.models.domain import DomainModel, Movie, Show
from app.models.types import UtcDatetime

Media = Literal["series", "movie"]


class TitleRef(DomainModel):
    """Which followed title a piece of news is about."""

    media: Media
    id: int  # series: TVMaze's show id; movie: TMDB's film id


class NewsArticle(DomainModel):
    """A headline from one of the five sites that is about something a person follows."""

    id: str  # a hash of the link (one per article)
    headline: str
    source: str  # the site's name
    url: str  # https, on that site
    published: UtcDatetime
    titles: tuple[TitleRef, ...]


class NewsEvent(DomainModel):
    """A change the PC noticed in what it knows of a followed title (kept 14 days)."""

    code: Literal["renewed", "ended", "date_set"]
    title: TitleRef
    season: int | None = None  # renewed: the seasons TMDB now counts
    day: date | None = None  # date_set: the release date
    seen: date  # the (local) day the PC noticed


class ShowSeen(DomainModel):
    """What TMDB last said of a followed show (the baseline a change is told from)."""

    ended: bool
    seasons: int | None = None


class FilmSeen(DomainModel):
    """The release dates a followed film had when last looked at."""

    theatrical: date | None = None
    digital: date | None = None


class NewsStore(DomainModel):
    """What AirGrabber keeps of the news in `<data>/news.json` (this PC's own; a cache: gone, it is
    read again, and the baselines start over without telling anything as new)."""

    version: int = 1
    articles: tuple[NewsArticle, ...] = ()
    events: tuple[NewsEvent, ...] = ()
    shows: dict[int, ShowSeen] = Field(default_factory=dict)
    films: dict[int, FilmSeen] = Field(default_factory=dict)
    read_at: UtcDatetime | None = None


class NewsBandItem(DomainModel):
    """One thing the band says, before the route puts it in words' inputs (phone/news.py)."""

    id: str
    kind: Literal["news", "season", "film", "next"]
    code: str  # the tag's code
    title: str
    media: Media
    show: Show | None = None
    movie: Movie | None = None
    season: int | None = None
    day: date | None = None
    airs_at: UtcDatetime | None = None
    headline: str | None = None
    source: str | None = None
    url: str | None = None
    published: UtcDatetime | None = None
    episode_code: str | None = None
    episode_name: str | None = None
    rank: int = 2  # the band's order: lower first (contract: "Order")
    when: float = 0.0  # within a rank: lower first
