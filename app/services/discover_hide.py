"""What is left out of the discovery lists, by original language and by genre (owner's request,
2026-12-12): the choices Settings offers and the test each listed film or show gets.

Only the lists TMDB fills are filtered (`DiscoveryService`: trending, new and upcoming films,
series on the air and premieres, "Because you follow …", See more, and so /v1/discover and
/v1/suggestions). Search by name, an actor's credits, a film series, followed shows, the
watchlist and the library leave nothing out: who asks for a title gets it.

Shared by the window and the phone connection, so it never imports tkinter."""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass

from app.i18n import N_, t
from app.models import DiscoverShow, Movie, Settings

# TMDB's `original_language` codes: ISO 639-1, but "cn" for Cantonese. The first five are
# offered first (Indian films fill much of TMDB's digital releases), the rest by name.
_FIRST_LANGUAGES = (
    ("hi", N_("Hindi")),
    ("ta", N_("Tamil")),
    ("te", N_("Telugu")),
    ("ml", N_("Malayalam")),
    ("kn", N_("Kannada")),
)
_OTHER_LANGUAGES = (
    ("ar", N_("Arabic")),
    ("bn", N_("Bengali")),
    ("cn", N_("Cantonese")),
    ("zh", N_("Chinese")),
    ("da", N_("Danish")),
    ("nl", N_("Dutch")),
    ("en", N_("English")),
    ("tl", N_("Filipino")),
    ("fi", N_("Finnish")),
    ("fr", N_("French")),
    ("de", N_("German")),
    ("el", N_("Greek")),
    ("he", N_("Hebrew")),
    ("id", N_("Indonesian")),
    ("it", N_("Italian")),
    ("ja", N_("Japanese")),
    ("ko", N_("Korean")),
    ("mr", N_("Marathi")),
    ("no", N_("Norwegian")),
    ("fa", N_("Persian")),
    ("pl", N_("Polish")),
    ("pt", N_("Portuguese")),
    ("pa", N_("Punjabi")),
    ("ru", N_("Russian")),
    ("es", N_("Spanish")),
    ("sv", N_("Swedish")),
    ("th", N_("Thai")),
    ("tr", N_("Turkish")),
    ("uk", N_("Ukrainian")),
    ("ur", N_("Urdu")),
    ("vi", N_("Vietnamese")),
)

# TMDB's genres, which differ for films (/genre/movie/list) and series (/genre/tv/list). Listed
# here rather than asked: TMDB's Dutch names have gaps, and Settings works without a key.
FILM_GENRE_CHOICES: tuple[tuple[int, str], ...] = (
    (28, N_("Action")),
    (12, N_("Adventure")),
    (16, N_("Animation")),
    (35, N_("Comedy")),
    (80, N_("Crime")),
    (99, N_("Documentary")),
    (18, N_("Drama")),
    (10751, N_("Family")),
    (14, N_("Fantasy")),
    (36, N_("History")),
    (27, N_("Horror")),
    (10402, N_("Music")),
    (9648, N_("Mystery")),
    (10749, N_("Romance")),
    (878, N_("Science Fiction")),
    (10770, N_("TV Movie")),
    (53, N_("Thriller")),
    (10752, N_("War")),
    (37, N_("Western")),
)
SHOW_GENRE_CHOICES: tuple[tuple[int, str], ...] = (
    (10759, N_("Action & Adventure")),
    (16, N_("Animation")),
    (35, N_("Comedy")),
    (80, N_("Crime")),
    (99, N_("Documentary")),
    (18, N_("Drama")),
    (10751, N_("Family")),
    (10762, N_("Kids")),
    (9648, N_("Mystery")),
    (10763, N_("News")),
    (10764, N_("Reality")),
    (10765, N_("Sci-Fi & Fantasy")),
    (10766, N_("Soap")),
    (10767, N_("Talk")),
    (10768, N_("War & Politics")),
    (37, N_("Western")),
)

# One choice for a film genre and the series genre that goes with it, as the screens offer them:
# (key, name, film ids, series ids). Every id above is in exactly one, so ticking and unticking
# a choice never touches another. The pairs follow the shelves' chips (app/services/shelf_filter.py).
_GROUPS: tuple[tuple[str, str, tuple[int, ...], tuple[int, ...]], ...] = (
    ("action", N_("Action"), (28,), (10759,)),
    ("adventure", N_("Adventure"), (12,), ()),
    ("animation", N_("Animation"), (16,), (16,)),
    ("comedy", N_("Comedy"), (35,), (35,)),
    ("crime", N_("Crime"), (80,), (80,)),
    ("documentary", N_("Documentary"), (99,), (99,)),
    ("drama", N_("Drama"), (18,), (18,)),
    ("family", N_("Kids & Family"), (10751,), (10751, 10762)),
    ("history", N_("History"), (36,), ()),
    ("horror", N_("Horror"), (27,), ()),
    ("music", N_("Music"), (10402,), ()),
    ("mystery", N_("Mystery"), (9648,), (9648,)),
    ("news", N_("News"), (), (10763,)),
    ("reality", N_("Reality"), (), (10764,)),
    ("romance", N_("Romance"), (10749,), ()),
    ("sci_fi", N_("Sci-Fi & Fantasy"), (878, 14), (10765,)),
    ("soap", N_("Soap"), (), (10766,)),
    ("talk", N_("Talk"), (), (10767,)),
    ("thriller", N_("Thriller"), (53,), ()),
    ("tv_movie", N_("TV Movie"), (10770,), ()),
    ("war", N_("War & Politics"), (10752,), (10768,)),
    ("western", N_("Western"), (37,), (37,)),
)


@dataclass(frozen=True, slots=True)
class GenreGroup:
    """A genre choice: ticked when any of its ids is left out; ticking leaves all of them out,
    unticking takes all of them back."""

    key: str
    name: str  # as shown
    film_ids: tuple[int, ...]
    show_ids: tuple[int, ...]


@dataclass(frozen=True, slots=True)
class Hidden:
    """What the person chose to leave out; false when nothing is."""

    languages: frozenset[str] = frozenset()
    film_genres: frozenset[int] = frozenset()
    show_genres: frozenset[int] = frozenset()

    def __bool__(self) -> bool:
        return bool(self.languages or self.film_genres or self.show_genres)

    def film(self, movie: Movie) -> bool:
        """Whether the film is left out (never for a language TMDB doesn't say)."""
        return movie.original_language in self.languages or not self.film_genres.isdisjoint(
            movie.genre_ids
        )

    def show(self, show: DiscoverShow) -> bool:
        return show.original_language in self.languages or not self.show_genres.isdisjoint(
            show.genre_ids
        )


def hidden_from(settings: Settings) -> Hidden:
    return Hidden(
        frozenset(settings.discover_hide_languages),
        frozenset(settings.discover_hide_film_genres),
        frozenset(settings.discover_hide_show_genres),
    )


def language_choices(chosen: Iterable[str] = ()) -> list[tuple[str, str]]:
    """(code, name as shown) to choose from: the Indian languages first, then by name. A chosen
    code the list doesn't have (another version's) is added as itself, so it can be unticked."""
    first = [(code, t(name)) for code, name in _FIRST_LANGUAGES]
    others = [(code, t(name)) for code, name in _OTHER_LANGUAGES]
    known = {code for code, _ in (*first, *others)}
    others += [(code, code.upper()) for code in dict.fromkeys(chosen) if code not in known]
    return first + sorted(others, key=lambda choice: choice[1].casefold())


def genre_groups() -> list[GenreGroup]:
    """The genre choices for films and series together, by name."""
    groups = [GenreGroup(key, t(name), films, shows) for key, name, films, shows in _GROUPS]
    return sorted(groups, key=lambda group: group.name.casefold())


def genre_choices(choices: tuple[tuple[int, str], ...]) -> list[tuple[int, str]]:
    """FILM_GENRE_CHOICES or SHOW_GENRE_CHOICES as (id, name as shown), by name."""
    named = [(genre_id, t(name)) for genre_id, name in choices]
    return sorted(named, key=lambda choice: choice[1].casefold())
