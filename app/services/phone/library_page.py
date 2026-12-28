"""The window's Library page for the desktop app (contract docs/companion/2026-11-30-old-window-contract.md,
part 2; hello's `"library_page": true`), from the window's own service (app/services/plex_library.py):

- `GET /v1/library-page?shelf=plex|downloaded&kind=show|movie&filter=&sort=&q=`: a shelf's cards as the page
  shows them (`PlexLibraryService.contents` for the device's own person, then `shown_shows` / `shown_films`):
  the shows with their follow, gaps and ended, the films with their quality and Upgrade. Without `shelf`: the main
  one (Plex's first); `kind` defaults to shows, `filter` to all, `sort` to recently added.
- `GET /v1/library-page/continue?shelf=`: the shelf's Continue watching row (Plex's; on Downloaded the device's
  person's places), each with where to go on from, newest watched first (`last_viewed_at`, epoch seconds).
- `POST /v1/library-page/follow {"shelf", "key"}`: a show card's "+" (`PlexLibraryService.follow`), for the
  device's person.
- `POST /v1/library-page/continue/watched` and `…/continue/remove` `{"shelf", "key"}` (hello's
  `continue_actions`; owner's request 2026-12-01): a Continue watching card (`key`: its `video.key`) marked
  watched, or taken off without marking it (`PlexLibraryService.continue_watched` / `continue_removed`): Plex's,
  or the device's person's place in a folder video. 204; 404 `no_longer_there` when the card isn't on the row any
  more; 502 `failed` when Plex didn't answer. Notice `continue_changed` after either.
- Plex film cards Plex got wrong (app/services/plex_film_fixes.py; hello's `plex_fix_match`; owner's findings
  2026-12-02) carry TMDB's title and poster (`poster_url`) instead of a release's name and art, and `needs_fix`
  when Plex didn't match them, with `guess_tmdb_id` (TMDB's film its search found, or null). `POST
  /v1/library-page/fix-match {"key", "tmdb_id"}` (library managers): Plex's
  Fix match to that TMDB film (`PlexLibraryService.fix_match`), only ever on the owner's click: 200
  `{"matched": true}`; 404 `no_results` when Plex finds no such film to match to, `no_longer_there` for a card
  that isn't a Plex film any more, `not_found` for a TMDB id TMDB doesn't know; 502 `failed` when Plex or TMDB
  didn't answer. Plex is checked again a little later, then notice `library_page`.

The one list (owner, 2026-12-10; docs/folder-library/2026-12-10-one-list-contract.md): while hello's
`library_view` is "one", `shelf=all` is both as one list (the page, Continue watching and the actions); a
request without `shelf`, or for a part, answers as before. Every card says where it is (`sources`, `plex_key`,
`folder_key`, a film's `play_key`), a Continue watching card its own part (`shelf`).

Genres (owner's plan "PC, phone and tablet work the same", 2026-12-18; hello's `library_genres`): `genre=<one
English genre name>` (as `/v1/suggestions` names them, compared without case, at most GENRE_LONGEST characters)
keeps the cards of that genre, with `kind`, `filter`, `sort` and `q` as well; the answer's `genres` lists the
ones the shelf's titles of that `kind` have (before any of those narrow it), A-Z. A Plex title's are Plex's
own tags, a folder title's TMDB's by its TMDB id (genre_book.py). A request with `genre` waits (up to 8 s) for the lookups it needs; one
without never does, and `genres_complete` says whether every title's are known yet (the list only grows). A title
without Plex's tags or a TMDB id has none; no TMDB key: no TMDB genres, complete.

Filters (owner 2026-12-25; contract docs/companion/2026-12-25-library-filters-contract.md; hello's `library_filters`):
`quality`, `watched`, `years`, `length`, `rating`, `status`, `added` (comma-separated names; an unknown one is 400, one
for the other kind is ignored) combine with each other, with `filter`, `q` and `genre`: one of these within a group, all
between groups (library_filters.py). The answer also gives `count` (the cards that pass everything, whatever `count_only=1`
leaves out of `items`), `facts_complete` (false while lengths or ratings are still looked up: library_facts.py; a request
with `length` or `rating` waits up to 8 s for them, any other never does) and `watched_known` (false while Plex hasn't said
its marks yet: a title whose marks aren't known is in none of Watched's choices, never "Not watched").

Any paired device; they need a library (the wiring's `_needs_library`). `thumb` is the Plex server's picture path
(no token in it: the device fetches it with its own Plex token, as the Companion does); `poster_url` a folder
title's TMDB poster. The log gets counts only, never a title or a key.
"""

from __future__ import annotations

import logging
from collections.abc import Mapping, Sequence
from datetime import datetime
from typing import Any, Protocol

from app.i18n import N_, t
from app.models.domain import TMDB_IMAGE_BASE
from app.models.plex import PlexContinue, PlexTitle
from app.services.approvals import Ask, Subject
from app.services.folder_library.playing import film_item, from_folders, is_folder_video
from app.services.phone.asking import AskRule
from app.services.phone.coming_up import person_gone
from app.services.phone.genre_book import GenreBook, distinct
from app.services.phone.library_check import LibraryCheck
from app.services.phone.server import (
    Handler,
    Reply,
    Request,
    auto_download_for,
    bad_request,
    error_reply,
    follow_only,
    manager_only,
)
from app.services.library_filters import (
    FilterAsk,
    TitleFacts,
    parse_filters,
    passes_film,
    passes_show,
    watch_state,
)
from app.services.phone.card_details import CardDetails
from app.services.phone.library_facts import FactBook
from app.services.plex import PlexError, poster_url
from app.services.plex_library import (
    FILM_FILTERS,
    SHOW_FILTERS,
    LibraryFilter,
    LibraryKindTab,
    LibraryShow,
    LibrarySort,
    PlexLibraryService,
    Shelf,
    can_upgrade,
    card_sources,
    continue_line,
    film_line,
    gaps_text,
    library_counts,
    show_line,
    shown_films,
    shown_shows,
)
from app.services.profiles import ProfileService
from app.services.tmdb import TMDBError, TMDBNotFound
from app.services.watch_book import PlaceCount, WatchBook

log = logging.getLogger(__name__)

SHELVES: tuple[Shelf, ...] = ("plex", "downloaded", "all")
QUERY_LONGEST = 200
GENRE_LONGEST = 40
GONE_TEXT = N_("That show isn't in your library any more, so refresh the Library.")
CONTINUE_GONE_TEXT = N_("That isn't in Continue watching any more, so refresh the Library.")
PLEX_SILENT_TEXT = N_("Plex didn't answer, so try again in a moment.")
FILM_GONE_TEXT = N_("That film isn't in Plex any more, so refresh the Library.")
NO_MATCH_TEXT = N_("Plex couldn't find that film to match it to, so try another one.")
TMDB_UNKNOWN_TEXT = N_("TMDB doesn't know that film, so search again.")
TMDB_SILENT_TEXT = N_("TMDB didn't answer, so try again in a moment.")


def _groups(asked: FilterAsk) -> int:
    """How many filter groups a request used (for the log: never which)."""
    return sum(
        bool(group)
        for group in (
            asked.quality, asked.watched, asked.years, asked.length, asked.status,
            asked.rating is not None, asked.added,
        )
    )


def _when(moment: datetime | None) -> str | None:
    return moment.astimezone().isoformat(timespec="seconds") if moment is not None else None


def _pictures(title: PlexTitle) -> dict[str, str | None]:
    """Plex's picture path (`thumb`) or a folder title's TMDB poster (`poster_url`)."""
    url = poster_url(title)
    if url is not None and url.startswith(TMDB_IMAGE_BASE):
        return {"thumb": None, "poster_url": url}
    return {"thumb": title.thumb or None, "poster_url": None}


def _title(title: PlexTitle) -> dict[str, Any]:
    return {
        "key": title.key,
        "title": title.title,
        "year": title.year,
        **_pictures(title),
        "tmdb_id": title.tmdb_id,
        "imdb_id": title.imdb_id,
        "added_at": _when(title.added_at),
    }


def _where(title: PlexTitle, twins: Mapping[str, PlexTitle]) -> dict[str, Any]:
    """Where a card's title is, and its key there."""
    sources = card_sources(twins, title)
    folder = twins.get(title.key) or (title if sources == ("downloaded",) else None)
    return {
        "sources": list(sources),
        "plex_key": title.key if "plex" in sources else None,
        "folder_key": folder.key if folder is not None else None,
    }


def _play_key(title: PlexTitle, twins: Mapping[str, PlexTitle]) -> str:
    """A film card's `/v1/play/{key}`: the folder copy where there is one, else Plex's."""
    folder = twins.get(title.key) or (title if card_sources(twins, title) == ("downloaded",) else None)
    if folder is not None and folder.tmdb_id is not None:
        return film_item(folder.tmdb_id)
    return f"plex:{title.key}"


def show_card(card: LibraryShow, twins: Mapping[str, PlexTitle]) -> dict[str, Any]:
    title = card.title
    return {
        **_title(title),
        **_where(title, twins),
        "line": show_line(title),  # "3 seasons · 34 episodes"
        "seasons": title.seasons,
        "episodes": title.episodes,
        "gaps": card.gaps,
        "gaps_text": gaps_text(card.gaps),  # "2 gaps", "" for none
        "following": card.following,
        "ended": card.ended,
        "show_id": title.show_id,  # TVMaze's
    }


def film_card(title: PlexTitle, twins: Mapping[str, PlexTitle]) -> dict[str, Any]:
    return {
        **_title(title),
        **_where(title, twins),
        "play_key": _play_key(title, twins),
        "line": film_line(title),  # the year
        "resolution": title.resolution,
        "can_upgrade": can_upgrade(title),  # "⬆ Upgrade" (Library's Upgrade: /v1/releases kind upgrade)
        "needs_fix": title.needs_fix,  # Plex didn't match it: the card offers Fix match
        # TMDB's film a needs_fix card most likely is (the info window opens it); null otherwise
        "guess_tmdb_id": title.guess_tmdb_id,
    }


def continue_card(item: PlexContinue) -> dict[str, Any]:
    video = item.video
    duration = video.duration_ms
    return {
        "kind": item.title.kind,
        # The card's own part: what Mark as watched and Remove send back (or "all").
        "shelf": "downloaded" if is_folder_video(video) else "plex",
        **_title(item.title),
        "line": continue_line(item),  # "S02E03 · Title", a film's year
        "video": {
            "key": video.key,
            "season": video.season,
            "episode": video.episode,
            "title": video.title,
            "view_offset_ms": video.view_offset_ms,  # where to go on from
            "duration_ms": duration,
        },
        # When it was last watched, epoch seconds (the row is newest first by it); null: not known
        "last_viewed_at": video.last_viewed_at,
        "progress": (
            round(min(max(video.view_offset_ms / duration, 0.0), 1.0), 3) if duration > 0 else None
        ),
    }


class _NoFacts:
    """No lengths and ratings known (no book wired): the Length and Rating filters keep nothing."""

    def length_of(self, title: PlexTitle) -> int | None:
        return None

    def rating_of(self, title: PlexTitle) -> float | None:
        return None


class Marks(Protocol):
    """FolderPlaying's part: what the person's own places say per title."""

    async def watch_counts(self, *, profile_id: int) -> dict[tuple[str, int], PlaceCount]: ...


class PhoneLibraryPage:
    def __init__(
        self,
        library: PlexLibraryService,
        profiles: ProfileService,
        genres: GenreBook | None = None,
        *,
        facts: FactBook | None = None,
        watched: WatchBook | None = None,
        marks: Marks | None = None,
        details: CardDetails | None = None,
        check: LibraryCheck | None = None,
    ) -> None:
        """`check`: the Library page's "Check now" (library_check.py): `checking` on the answer. `genres`: TMDB's genres of the titles (None: none known, the genre filter keeps nothing). `facts`: their
        lengths and ratings (None: none known). `watched`: Plex's marks, `marks`: the folder library's, the
        device's person's (None: none known). `details`: the cards' story, scene picture, genres, rating and length
        for `details=1` (card_details.py)."""
        self._library = library
        self._profiles = profiles
        self._genres = genres
        self._facts = facts
        self._watched = watched
        self._marks = marks
        self._details = details
        self._check = check

    def routes(self) -> dict[tuple[str, str], Handler]:
        return {
            ("GET", "/v1/library-page"): self._page,
            ("GET", "/v1/library-page/continue"): self._continue,
            ("POST", "/v1/library-page/follow"): follow_only(self._follow),
            ("POST", "/v1/library-page/continue/watched"): self._continue_watched,
            ("POST", "/v1/library-page/continue/remove"): self._continue_removed,
            ("POST", "/v1/library-page/fix-match"): manager_only(self._fix_match),
        }

    @staticmethod
    def _shelf(raw: object) -> tuple[bool, Shelf | None]:
        """(readable, the shelf asked for; None: the main one)."""
        if raw is None or raw == "":
            return True, None
        for shelf in SHELVES:
            if raw == shelf:
                return True, shelf
        return False, None

    async def _page(self, request: Request) -> Reply:
        problem = person_gone(request.phone, self._profiles)
        if problem is not None:
            return problem
        assert request.phone is not None
        query = request.query
        readable, shelf = self._shelf(query.get("shelf"))
        try:
            kind = LibraryKindTab(query.get("kind") or LibraryKindTab.SHOWS)
            chosen = LibraryFilter(query.get("filter") or LibraryFilter.ALL)
            sort = LibrarySort(query.get("sort") or LibrarySort.ADDED)
        except ValueError:
            return bad_request()
        text = query.get("q", "")
        genre = query.get("genre", "").strip()
        allowed = SHOW_FILTERS if kind is LibraryKindTab.SHOWS else FILM_FILTERS
        asked = parse_filters(query, films=kind is LibraryKindTab.FILMS)
        if (
            not readable
            or asked is None
            or chosen not in allowed
            or len(text) > QUERY_LONGEST
            or len(genre) > GENRE_LONGEST
        ):
            return bad_request()
        shelves = self._library.shelves()
        own = request.phone.one_list  # this device's "Show my library as" (None: the PC's)
        contents = await self._library.contents(
            profile_id=request.phone.profile_id, shelf=shelf, one_list=own
        )
        shows, films = library_counts(contents)
        twins = contents.twins
        merged = self._library.merged_for(own)
        if shelf == "all" and not merged:
            shelf = None  # it is two parts now: the main one was answered
        view = None
        if self._library.can_merge:
            view = "one" if merged else "two"
        titles = (
            [card.title for card in contents.shows]
            if kind is LibraryKindTab.SHOWS
            else list(contents.films)
        )
        genres, complete = await self._genres_of(titles, wait=bool(genre))
        facts_complete = await self._facts_of(titles, asked)
        facts: TitleFacts = self._facts or _NoFacts()
        states = await self._states(titles, asked, request.phone.profile_id)
        if kind is LibraryKindTab.SHOWS:
            cards = shown_shows(contents.shows, chosen, sort, text)
            if genre:
                cards = [card for card in cards if self._has_genre(card.title, genre)]
            cards = [
                card for card in cards if passes_show(card, asked, facts, states.get(card.title.key))
            ]
            count, items = len(cards), [show_card(card, twins) for card in cards]
        else:
            kept = shown_films(contents.films, chosen, sort, text)
            if genre:
                kept = [one for one in kept if self._has_genre(one, genre)]
            kept = [one for one in kept if passes_film(one, asked, facts, states.get(one.key))]
            count, items = len(kept), [film_card(one, twins) for one in kept]
        if asked.count_only:
            items = []
        elif self._details is not None and request.query.get("details") == "1":
            self._details.add(items, default_kind=kind.value)
        log.info(
            "Library page: %d cards, %d genres, %d filter group(s)",
            count,
            len(genres),
            _groups(asked),
        )
        answered = shelf if shelf is not None else (shelves[0] if shelves else None)
        return Reply(
            200,
            {
                "shelves": list(shelves),
                "view": view,
                "shelf": answered,
                "checked_at": _when(contents.checked_at),
                # A check of this shelf is running (library_check.py): the page event says when it flips.
                "checking": self._check.checking(answered) if self._check is not None else False,
                "counts": {"shows": shows, "films": films},
                "genres": genres,
                "genres_complete": complete,
                "count": count,
                "facts_complete": facts_complete,
                "watched_known": self._watched_known(titles),
                "items": items,
            },
        )

    async def _facts_of(self, titles: Sequence[PlexTitle], asked: FilterAsk) -> bool:
        """Start the lengths' and ratings' lookups the titles need (a request that filters by them waits a
        while for them); whether every title's are known (always, with nothing to look them up)."""
        if self._facts is None:
            return True
        wait = asked.wants_length or asked.wants_rating
        return await self._facts.settle(
            titles, length=asked.wants_length, rating=asked.wants_rating, wait=wait
        )

    async def _states(
        self, titles: Sequence[PlexTitle], asked: FilterAsk, person: int
    ) -> dict[str, str | None]:
        """Each title's watched state by its key ("yes", "started", "no"; None: not known), only when asked."""
        if not asked.wants_watched:
            return {}
        places = await self._marks.watch_counts(profile_id=person) if self._marks is not None else {}
        states: dict[str, str | None] = {}
        for one in titles:
            folder = places.get((one.kind, one.tmdb_id)) if one.tmdb_id is not None else None
            plex = None if from_folders(one) or self._watched is None else self._watched.of(one)
            states[one.key] = watch_state(one, plex, folder, from_folders=from_folders(one))
        return states

    def _watched_known(self, titles: Sequence[PlexTitle]) -> bool:
        """Whether the marks of these titles are known: a folder title's always are; Plex's once a check told them."""
        if all(from_folders(one) for one in titles):
            return True
        return self._watched is not None and self._watched.known

    async def _genres_of(
        self, titles: Sequence[PlexTitle], *, wait: bool
    ) -> tuple[list[str], bool]:
        """(the English genres these titles have, A-Z; whether every title's are known)."""
        if self._genres is None:
            return [], True
        complete = await self._genres.settle(titles, wait=wait)
        return distinct(name for one in titles for name in self._genres.of(one)), complete

    def _has_genre(self, title: PlexTitle, genre: str) -> bool:
        if self._genres is None:
            return False
        wanted = genre.casefold()
        return any(name.casefold() == wanted for name in self._genres.of(title))

    async def _continue(self, request: Request) -> Reply:
        problem = person_gone(request.phone, self._profiles)
        if problem is not None:
            return problem
        assert request.phone is not None
        readable, shelf = self._shelf(request.query.get("shelf"))
        if not readable:
            return bad_request()
        try:
            items: Sequence[PlexContinue] = await self._library.continue_watching(
                shelf, profile_id=request.phone.profile_id, one_list=request.phone.one_list
            )
        except PlexError as exc:  # the window hides the row then (one quiet line)
            log.info("Library page: Continue watching didn't read (%s)", type(exc).__name__)
            items = []
        cards = [continue_card(item) for item in items]
        if self._details is not None and request.query.get("details") == "1":
            self._details.add(cards)
        return Reply(200, {"items": cards})

    async def _fix_match(self, request: Request) -> Reply:
        """Plex's Fix match for a Plex film card, to the TMDB film the owner picked."""
        body = request.body
        key, tmdb_id = body.get("key"), body.get("tmdb_id")
        if (
            not isinstance(key, str)
            or not key
            or not isinstance(tmdb_id, int)
            or isinstance(tmdb_id, bool)
            or tmdb_id <= 0
        ):
            return bad_request()
        assert request.phone is not None
        if "plex" not in self._library.shelves():
            return error_reply(404, "no_longer_there", t(FILM_GONE_TEXT))
        contents = await self._library.contents(profile_id=request.phone.profile_id, shelf="plex")
        film = next((one for one in contents.films if one.key == key), None)
        if film is None:
            return error_reply(404, "no_longer_there", t(FILM_GONE_TEXT))
        try:
            matched = await self._library.fix_match(film, tmdb_id)
        except TMDBNotFound:
            return error_reply(404, "not_found", t(TMDB_UNKNOWN_TEXT))
        except TMDBError as exc:
            log.info("Library page: Fix match's film didn't read (%s)", type(exc).__name__)
            return error_reply(502, "failed", t(TMDB_SILENT_TEXT))
        except PlexError as exc:
            log.info("Library page: Fix match didn't go (%s)", type(exc).__name__)
            return error_reply(502, "failed", t(PLEX_SILENT_TEXT))
        if not matched:
            return error_reply(404, "no_results", t(NO_MATCH_TEXT))
        return Reply(200, {"matched": True})

    async def _continue_watched(self, request: Request) -> Reply:
        return await self._on_continue(request, watched=True)

    async def _continue_removed(self, request: Request) -> Reply:
        return await self._on_continue(request, watched=False)

    async def _on_continue(self, request: Request, *, watched: bool) -> Reply:
        """A Continue watching card's Mark as watched (`watched`) or Remove, for the device's person."""
        problem = person_gone(request.phone, self._profiles)
        if problem is not None:
            return problem
        assert request.phone is not None
        body = request.body
        (readable, shelf), key = self._shelf(body.get("shelf")), body.get("key")
        if not readable or not isinstance(key, str) or not key:
            return bad_request()
        person, own = request.phone.profile_id, request.phone.one_list
        try:
            items = await self._library.continue_watching(shelf, profile_id=person, one_list=own)
            item = next((one for one in items if one.video.key == key), None)
            if item is None:
                return error_reply(404, "no_longer_there", t(CONTINUE_GONE_TEXT))
            if watched:
                await self._library.continue_watched(item, profile_id=person, one_list=own)
            else:
                await self._library.continue_removed(item, profile_id=person, one_list=own)
        except PlexError as exc:
            log.info("Library page: Continue watching's change didn't go (%s)", type(exc).__name__)
            return error_reply(502, "failed", t(PLEX_SILENT_TEXT))
        return Reply(204, {})

    async def _show_card(self, request: Request) -> LibraryShow | Reply:
        """The show card `shelf` and `key` mean on the person's Library page."""
        problem = person_gone(request.phone, self._profiles)
        if problem is not None:
            return problem
        assert request.phone is not None
        body = request.body
        (readable, shelf), key = self._shelf(body.get("shelf")), body.get("key")
        if not readable or not isinstance(key, str) or not key:
            return bad_request()
        person = request.phone.profile_id
        contents = await self._library.contents(
            profile_id=person, shelf=shelf, one_list=request.phone.one_list
        )
        found = next((one for one in contents.shows if one.title.key == key), None)
        if found is None:
            return error_reply(404, "no_longer_there", t(GONE_TEXT))
        return found

    def asks(self) -> dict[tuple[str, str], AskRule]:
        return {("POST", "/v1/library-page/follow"): AskRule("follow", self._ask_follow)}

    async def _ask_follow(self, request: Request) -> Ask | Reply | None:
        card = await self._show_card(request)
        if isinstance(card, Reply):
            return card
        if card.following:
            return None
        key = card.title.key
        subject = Subject(media="tv", key=key, show_id=card.title.show_id)
        return Ask(f"follow:card:{key}", "follow", card.title.title, subject)

    async def _follow(self, request: Request) -> Reply:
        card = await self._show_card(request)
        if isinstance(card, Reply):
            return card
        assert request.phone is not None
        person = request.phone.profile_id
        following = card.following or await self._library.follow(
            card.title, profile_id=person, auto_download=auto_download_for(request)
        )
        log.info("Library page: a show %s", "followed" if following else "not followed")
        return Reply(200, {"following": following})
