"""The news band: what is new about the shows and films a person follows (owner's request 2026-12-18; the
contract is the news band contract in the Server team's notes).

Four kinds of items, none about anything the person doesn't follow:

- news: a headline from Deadline, Variety, TVLine, The Hollywood Reporter or Collider (app/services/news_feeds.py)
  that is about a followed title (app/services/news_match.py). The PC reads the five feeds every hour and keeps
  the matching headlines 14 days, where "matching" is anything a person on this PC follows. Whole feeds are
  fetched and matched here: what people follow never leaves the PC.
- season: a followed show's new season has a date (premiere in the next 30 days), its season finale airs today,
  it was renewed (a new season counted, or it came back) or ended (TMDB's status). The last two are told by
  comparing with what the PC saw the hour before; the first look at a show only records it.
- film: a followed film got a release date (or it moved), is in cinemas, or can be streamed / downloaded.
- next: with nothing of the above, the next followed episodes (today's, else the coming week's).

The kept part (headlines, noticed changes, the baselines they are told from) is `<data>/news.json`: this
PC's own, never in a backup or a move, never read by an older version, and a cache: lost or damaged, it is
read again and the baselines start over (nothing then shows as new). Logs give counts only: never a headline,
title, link or feed address.
"""

from __future__ import annotations

import asyncio
import logging
import os
from collections.abc import Awaitable, Callable, Sequence
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Protocol

import httpx
from pydantic import ValidationError

from app import power
from app.config import AppPaths
from app.health import RECORD
from app.models import (
    CalendarEntry,
    DiscoverShow,
    Episode,
    LibraryEntry,
    Movie,
    Show,
    SpotlightItem,
    SpotlightReason,
    TVDetails,
    WatchlistEntry,
)
from app.models.news import (
    FilmSeen,
    NewsArticle,
    NewsBandItem,
    NewsEvent,
    NewsStore,
    ShowSeen,
    TitleRef,
)
from app.services import news_feeds, news_match
from app.services.news_feeds import FeedItem
from app.services.spotlight import air_moment, pick_episodes
from app.services.tmdb import TMDBError
from app.services.watchlist import available_on

log = logging.getLogger(__name__)

INTERVAL_S = 3600.0
START_DELAY_S = 90.0  # after the start: the window and the library come first
KEEP_DAYS = 14  # headlines and noticed changes
PREMIERE_DAYS = 30  # a new season's date counts this far ahead
CINEMA_DAYS = 2  # "in cinemas" / "can be streamed" from the day on, this many days
MAX_ITEMS = 8
MAX_PER_TITLE = 2
MAX_NEXT = 5
_AFTER_FINALES = 1e10  # a `when` later than any finale's air time
_ENDED = frozenset({"Ended", "Canceled"})

Clock = Callable[[], datetime]
Reader = Callable[[datetime], Awaitable[Sequence[FeedItem]]]
Listener = Callable[[], object]


class Shows(Protocol):
    async def tracked(self, *, profile_id: int) -> list[LibraryEntry]: ...

    async def calendar(self, start: date, end: date, *, profile_id: int) -> list[CalendarEntry]: ...

    async def episodes(self, show_id: int) -> list[Episode]: ...


class Films(Protocol):
    async def by_release_of(self, profile_id: int) -> tuple[WatchlistEntry, ...]: ...


class Tmdb(Protocol):
    @property
    def has_tmdb_key(self) -> bool: ...

    async def show_tmdb_id(self, show: Show) -> int | None: ...

    async def tv_details(self, tv_id: int) -> TVDetails: ...

    async def show(self, tv_id: int) -> DiscoverShow: ...


class Band:
    """What `GET /v1/news` answers with (before it is put in the wire's words)."""

    def __init__(self, items: tuple[NewsBandItem, ...], *, fallback: bool, updated: datetime | None) -> None:
        self.items = items
        self.fallback = fallback
        self.updated = updated


def _now() -> datetime:
    return datetime.now().astimezone()


def _load(path: Path) -> NewsStore:
    try:
        return NewsStore.model_validate_json(path.read_bytes())
    except (OSError, ValueError, ValidationError):
        return NewsStore()


def changes(
    old: NewsStore,
    shows: dict[int, ShowSeen],
    films: dict[int, FilmSeen],
    today: date,
) -> tuple[NewsEvent, ...]:
    """What differs from the baselines `old` holds (a title without one is only recorded)."""
    found: list[NewsEvent] = []
    for show_id, seen in shows.items():
        before = old.shows.get(show_id)
        if before is None:
            continue
        ref = TitleRef(media="series", id=show_id)
        if seen.ended and not before.ended:
            found.append(NewsEvent(code="ended", title=ref, seen=today))
        elif before.ended and not seen.ended:
            found.append(NewsEvent(code="renewed", title=ref, season=seen.seasons, seen=today))
        elif (
            not seen.ended
            and before.seasons is not None
            and seen.seasons is not None
            and seen.seasons > before.seasons
        ):
            found.append(NewsEvent(code="renewed", title=ref, season=seen.seasons, seen=today))
    for film_id, now in films.items():
        before_film = old.films.get(film_id)
        if before_film is None or before_film == now:
            continue
        day = now.theatrical or now.digital
        if day is not None:
            found.append(
                NewsEvent(code="date_set", title=TitleRef(media="movie", id=film_id), day=day, seen=today)
            )
    return tuple(found)


class NewsService:
    """Reads the feeds every hour, notices changes, and says what the band shows for a person."""

    def __init__(
        self,
        paths: AppPaths,
        http: httpx.AsyncClient,
        shows: Shows,
        films: Films,
        people: Callable[[], Sequence[int]],
        tmdb: Tmdb,
        *,
        read: Reader | None = None,
        clock: Clock = _now,
        sleep: Callable[[float], Awaitable[object]] = asyncio.sleep,
    ) -> None:
        """`people`: the ids of everyone on this PC (what they follow is matched together)."""
        self._file = paths.root / "news.json"
        self._shows = shows
        self._films = films
        self._people = people
        self._tmdb = tmdb
        self._clock = clock
        self._sleep = sleep
        self._read: Reader = read if read is not None else _reader(http)
        self._store = _load(self._file)
        self._listeners: list[Listener] = []

    # -- what is kept ------------------------------------------------------------------------------

    def subscribe(self, listener: Listener) -> None:
        """`listener()` runs when the kept news or a noticed change moved (the notice `news_changed`)."""
        self._listeners.append(listener)

    @property
    def store(self) -> NewsStore:
        return self._store

    def _keep(self, store: NewsStore) -> None:
        moved = (store.articles, store.events) != (self._store.articles, self._store.events)
        self._store = store
        try:
            part = self._file.with_name(self._file.name + ".part")
            part.write_text(store.model_dump_json(), encoding="utf-8")
            os.replace(part, self._file)
        except OSError:
            log.info("News: could not keep the news file")
        if moved:
            for listener in self._listeners:
                try:
                    listener()
                except Exception:
                    log.exception("News listener failed")

    # -- the hourly read ---------------------------------------------------------------------------

    async def run(self) -> None:
        """Read now (after a short wait), then every hour, until cancelled."""
        await self._sleep(START_DELAY_S)
        while True:
            try:
                with RECORD.loop_run("news"):
                    await self.refresh()
            except Exception:
                log.exception("News read failed")
            await self._sleep(power.pace(INTERVAL_S))

    async def refresh(self) -> None:
        """One pass: the followed titles, the feeds, the changes."""
        now = self._clock()
        today = now.date()
        shows, films = await self._followed()
        names = await self._titles(shows, films)
        items = await self._read(now)
        found = {a.id: a for a in self._store.articles}
        cutoff = now - timedelta(days=KEEP_DAYS)
        for item in items:
            if item.published < cutoff:
                continue
            refs = news_match.about(f"{item.headline}. {item.summary}", names)
            if not refs:
                continue
            found[item.id] = NewsArticle(
                id=item.id,
                headline=item.headline,
                source=item.source,
                url=item.url,
                published=item.published,
                titles=refs,
            )
        followed = {(t.ref.media, t.ref.id) for t in names}
        articles = tuple(
            sorted(
                (
                    a
                    for a in found.values()
                    if a.published >= cutoff and any((r.media, r.id) in followed for r in a.titles)
                ),
                key=lambda a: a.published,
                reverse=True,
            )
        )
        seen_shows = await self._show_states(shows)
        seen_films = {
            entry.movie_id: FilmSeen(theatrical=entry.theatrical_release, digital=entry.digital_release)
            for entry in films.values()
            if entry.details_at is not None  # until its dates were read, a date arriving isn't news
        }
        new = changes(self._store, seen_shows, seen_films, today)
        kept = [e for e in self._store.events if e.seen >= today - timedelta(days=KEEP_DAYS)]
        for event in new:
            if event not in kept:
                kept.append(event)
        # What stays on record: this read's, else the last one's, for the titles still followed.
        baseline_shows = {i: s for i in shows if (s := seen_shows.get(i) or self._store.shows.get(i))}
        baseline_films = {i: f for i in films if (f := seen_films.get(i) or self._store.films.get(i))}
        self._keep(
            NewsStore(
                articles=articles,
                events=tuple(kept),
                shows=baseline_shows,
                films=baseline_films,
                read_at=now,
            )
        )
        log.info(
            "News: %d headlines kept, %d changes noticed, %d shows and %d films followed",
            len(articles),
            len(new),
            len(shows),
            len(films),
        )

    async def _followed(self) -> tuple[dict[int, Show], dict[int, WatchlistEntry]]:
        shows: dict[int, Show] = {}
        films: dict[int, WatchlistEntry] = {}
        for person in self._people():
            for entry in await self._shows.tracked(profile_id=person):
                shows.setdefault(entry.show.id, entry.show)
            for film in await self._films.by_release_of(person):
                films.setdefault(film.movie_id, film)
        return shows, films

    async def _titles(
        self, shows: dict[int, Show], films: dict[int, WatchlistEntry]
    ) -> list[news_match.Followed]:
        names: list[news_match.Followed] = []
        for show in shows.values():
            spellings = [show.name]
            if self._tmdb.has_tmdb_key:
                try:
                    tmdb_id = await self._tmdb.show_tmdb_id(show)
                    if tmdb_id is not None:
                        found = await self._tmdb.show(tmdb_id)
                        spellings += [found.name, found.original_name or ""]
                except TMDBError:
                    pass
            names.append(
                news_match.Followed(
                    TitleRef(media="series", id=show.id), tuple(spellings), show.year, show.network
                )
            )
        for entry in films.values():
            movie = entry.movie
            names.append(
                news_match.Followed(
                    TitleRef(media="movie", id=movie.id),
                    (movie.title, movie.original_title or ""),
                    movie.year,
                )
            )
        return names

    async def _show_states(self, shows: dict[int, Show]) -> dict[int, ShowSeen]:
        seen: dict[int, ShowSeen] = {}
        if not self._tmdb.has_tmdb_key:
            return seen
        for show in shows.values():
            try:
                tmdb_id = await self._tmdb.show_tmdb_id(show)
                if tmdb_id is None:
                    continue
                details = await self._tmdb.tv_details(tmdb_id)
            except TMDBError:
                continue
            if details.status is None:
                continue
            seen[show.id] = ShowSeen(ended=details.status in _ENDED, seasons=details.number_of_seasons)
        return seen

    # -- what the band says ------------------------------------------------------------------------

    async def band(self, profile_id: int) -> Band:
        """The band of one person: their followed shows' and films' news, else what is on next."""
        now = self._clock()
        today = now.date()
        tracked = {entry.show.id: entry.show for entry in await self._shows.tracked(profile_id=profile_id)}
        films = {entry.movie_id: entry for entry in await self._films.by_release_of(profile_id)}
        entries = await self._shows.calendar(
            today - timedelta(days=1), today + timedelta(days=PREMIERE_DAYS), profile_id=profile_id
        )
        items: list[NewsBandItem] = []
        items += await self._season_items(entries, tracked, now)
        items += self._film_items(films, today)
        items += self._stored_items(tracked, films, today)
        picked = _pick(items)
        if picked:
            return Band(picked, fallback=False, updated=self._store.read_at)
        episodes, _ = pick_episodes(entries, now)
        upcoming = tuple(_next_item(item) for item in episodes)[:MAX_NEXT]
        return Band(upcoming, fallback=True, updated=self._store.read_at)

    def _stored_items(
        self, tracked: dict[int, Show], films: dict[int, WatchlistEntry], today: date
    ) -> list[NewsBandItem]:
        out: list[NewsBandItem] = []
        for article in self._store.articles:
            for ref in article.titles:
                title = _title_of(ref, tracked, films)
                if title is None:
                    continue
                out.append(
                    NewsBandItem(
                        id=f"news:{article.id}",
                        kind="news",
                        code="news",
                        title=title[0],
                        media=ref.media,
                        show=title[1],
                        movie=title[2],
                        headline=article.headline,
                        source=article.source,
                        url=article.url,
                        published=article.published,
                        rank=2,
                        when=-article.published.timestamp(),
                    )
                )
                break  # one band item per article
        cutoff = today - timedelta(days=KEEP_DAYS)
        for event in self._store.events:
            if event.seen < cutoff:
                continue
            title = _title_of(event.title, tracked, films)
            if title is None:
                continue
            is_show = event.title.media == "series"
            out.append(
                NewsBandItem(
                    id=f"{'season' if is_show else 'film'}:{event.code}:{event.title.id}",
                    kind="season" if is_show else "film",
                    code=event.code,
                    title=title[0],
                    media=event.title.media,
                    show=title[1],
                    movie=title[2],
                    season=event.season,
                    day=event.day or event.seen,
                    rank=1,
                    when=-float(event.seen.toordinal()),
                )
            )
        return out

    async def _season_items(
        self, entries: list[CalendarEntry], tracked: dict[int, Show], now: datetime
    ) -> list[NewsBandItem]:
        today = now.date()
        out: list[NewsBandItem] = []
        premieres: dict[int, NewsBandItem] = {}
        finale_candidates: list[tuple[CalendarEntry, datetime | None]] = []
        for entry in sorted(entries, key=lambda e: (e.episode.season, e.episode.number or 0)):
            if not entry.is_tracked or entry.show.id not in tracked or entry.episode.type != "regular":
                continue
            day, moment = air_moment(entry.episode, now.tzinfo)
            if day is None:
                continue
            number = entry.episode.number
            if number == 1 and today <= day <= today + timedelta(days=PREMIERE_DAYS):
                premieres.setdefault(
                    entry.show.id,
                    NewsBandItem(
                        id=f"season:premiere:{entry.show.id}:{entry.episode.season}",
                        kind="season",
                        code="premiere",
                        title=entry.show.name,
                        media="series",
                        show=entry.show,
                        season=entry.episode.season,
                        day=day,
                        airs_at=entry.episode.airstamp,
                        rank=1 if (day - today).days <= 14 else 3,
                        when=float((day - today).days),
                    ),
                )
            if day == today and number is not None:
                finale_candidates.append((entry, moment))
        out += premieres.values()
        for entry, moment in finale_candidates:
            season_episodes = [
                e
                for e in await self._shows.episodes(entry.show.id)
                if e.season == entry.episode.season and e.number is not None and e.type == "regular"
            ]
            if len(season_episodes) > 1 and entry.episode.number == max(e.number or 0 for e in season_episodes):
                out.append(
                    NewsBandItem(
                        id=f"season:finale:{entry.show.id}:{entry.episode.season}",
                        kind="season",
                        code="finale",
                        title=entry.show.name,
                        media="series",
                        show=entry.show,
                        season=entry.episode.season,
                        day=today,
                        airs_at=entry.episode.airstamp,
                        episode_code=entry.episode.code,
                        episode_name=entry.episode.name or None,
                        rank=0,
                        when=moment.timestamp() if moment is not None else float("inf"),
                    )
                )
        return out

    def _film_items(self, films: dict[int, WatchlistEntry], today: date) -> list[NewsBandItem]:
        out: list[NewsBandItem] = []
        recent = timedelta(days=CINEMA_DAYS)
        for entry in films.values():
            movie = entry.movie
            theatrical = entry.theatrical_release or movie.release_date
            streaming = available_on(entry)
            for code, day in (("cinema", theatrical), ("stream", streaming)):
                if day is None or not today - recent <= day <= today:
                    continue
                out.append(
                    NewsBandItem(
                        id=f"film:{code}:{movie.id}",
                        kind="film",
                        code=code,
                        title=movie.title,
                        media="movie",
                        movie=movie,
                        day=day,
                        rank=0,
                        when=_AFTER_FINALES + (today - day).days,  # after tonight's finales
                    )
                )
        return out


def _next_item(item: SpotlightItem) -> NewsBandItem:
    """A followed show's coming episode, from the old band's pick (`pick_episodes`)."""
    assert item.episode is not None and item.show is not None
    episode, show = item.episode, item.show
    return NewsBandItem(
        id=f"next:{show.id}:{episode.id}",
        kind="next",
        code="today" if item.reason is SpotlightReason.TODAY else "coming",
        title=show.name,
        media="series",
        show=show,
        season=episode.season,
        day=item.air_day,
        airs_at=item.airs_at,
        episode_code=episode.code,
        episode_name=episode.name or None,
    )


def _title_of(
    ref: TitleRef, tracked: dict[int, Show], films: dict[int, WatchlistEntry]
) -> tuple[str, Show | None, Movie | None] | None:
    if ref.media == "series":
        show = tracked.get(ref.id)
        return (show.name, show, None) if show is not None else None
    entry = films.get(ref.id)
    return (entry.movie.title, None, entry.movie) if entry is not None else None


def _pick(items: list[NewsBandItem]) -> tuple[NewsBandItem, ...]:
    """The band's order (rank, then `when`), a title at most MAX_PER_TITLE times, at most MAX_ITEMS."""
    per_title: dict[tuple[str, int], int] = {}
    picked: list[NewsBandItem] = []
    for item in sorted(items, key=lambda i: (i.rank, i.when, i.id)):
        key = (item.media, item.show.id if item.show is not None else item.movie.id if item.movie is not None else 0)
        if per_title.get(key, 0) >= MAX_PER_TITLE:
            continue
        per_title[key] = per_title.get(key, 0) + 1
        picked.append(item)
        if len(picked) == MAX_ITEMS:
            break
    return tuple(picked)


def _reader(http: httpx.AsyncClient) -> Reader:
    async def read(now: datetime) -> Sequence[FeedItem]:
        return await news_feeds.read_all(http, now)

    return read
