"""The rules of the filter above the Discover and Movies shelves, without the bar itself
(app/ui/shelf_filter.py): the genre chips TMDB's genre ids map onto, which chips a page offers,
and the page's sentences. Shared by the window and the phone connection's Discover shelves
(app/services/phone/discover.py), so it never imports tkinter."""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from enum import StrEnum

from app.i18n import N_, t


ALL_SERVICES = N_("All services")


class Genre(StrEnum):
    """The genre chips, in the order the bar shows them; the value is the chip's text in
    English (`genre_name`: as shown)."""

    ACTION = "Action"
    COMEDY = "Comedy"
    DRAMA = "Drama"
    ANIMATION = "Animation"
    DOCUMENTARY = "Documentary"
    FAMILY = "Kids & Family"
    CRIME = "Crime"
    SCI_FI = "Sci-Fi & Fantasy"
    HORROR = "Horror"


# TMDB's film genres (/genre/movie/list).
MOVIE_GENRES: Mapping[int, Genre] = {
    28: Genre.ACTION,
    35: Genre.COMEDY,
    18: Genre.DRAMA,
    16: Genre.ANIMATION,
    99: Genre.DOCUMENTARY,
    10751: Genre.FAMILY,
    80: Genre.CRIME,
    878: Genre.SCI_FI,  # Science Fiction
    14: Genre.SCI_FI,  # Fantasy
    27: Genre.HORROR,
}

# TMDB's TV genres (/genre/tv/list); TV has no horror genre.
TV_GENRES: Mapping[int, Genre] = {
    10759: Genre.ACTION,  # Action & Adventure
    35: Genre.COMEDY,
    18: Genre.DRAMA,
    16: Genre.ANIMATION,
    99: Genre.DOCUMENTARY,
    10751: Genre.FAMILY,
    10762: Genre.FAMILY,  # Kids
    80: Genre.CRIME,
    10765: Genre.SCI_FI,  # Sci-Fi & Fantasy
}

# The chips' texts, shown through t() (`genre_name`).
_GENRE_NAMES: Mapping[Genre, str] = {
    Genre.ACTION: N_("Action"),
    Genre.COMEDY: N_("Comedy"),
    Genre.DRAMA: N_("Drama"),
    Genre.ANIMATION: N_("Animation"),
    Genre.DOCUMENTARY: N_("Documentary"),
    Genre.FAMILY: N_("Kids & Family"),
    Genre.CRIME: N_("Crime"),
    Genre.SCI_FI: N_("Sci-Fi & Fantasy"),
    Genre.HORROR: N_("Horror"),
}

ALL_TEXT = N_("All")
HIDE_OWNED_TEXT = N_("Hide what I already have")
HIDE_FOLLOWED_TEXT = N_("Hide shows I follow")  # Discover's: about following, not having

def genre_name(genre: Genre) -> str:
    """The chip's text: "Comedy" / "Komedie"."""
    return t(_GENRE_NAMES[genre])


def genres_of(genre_ids: Iterable[int], table: Mapping[int, Genre]) -> frozenset[Genre]:
    """The chips a title with TMDB's `genre_ids` belongs to (`table`: MOVIE_GENRES or
    TV_GENRES)."""
    return frozenset(genre for genre_id in genre_ids if (genre := table.get(genre_id)))


def chip_genres(titles: Iterable[frozenset[Genre]], selected: Genre | None) -> tuple[Genre, ...]:
    """The genres the bar offers, in `Genre` order: those at least one title has, and the
    selected one even when no title has it any more (so it can be switched off again)."""
    present = {genre for genres in titles for genre in genres}
    if selected is not None:
        present.add(selected)
    return tuple(genre for genre in Genre if genre in present)


def service_empty_text(service: str) -> str:
    """The page's one line when nothing from the chosen service is left to show."""
    return t(
        "Nothing from {service} here right now. Pick another service or {all}.",
        service=service,
        all=t(ALL_SERVICES),
    )


def empty_text(genre: Genre | None, hide_owned: bool, all_owned: str) -> str:
    """The page's one line when the filter left every shelf empty. `all_owned`: what the page
    says when only its hide switch did it ("You already follow every show here.")."""
    if genre is None:
        return all_owned
    if hide_owned:
        return t(
            "Nothing new in {genre} here right now. Pick another genre or {all}.",
            genre=genre_name(genre),
            all=t(ALL_TEXT),
        )
    return t(
        "Nothing in {genre} here right now. Pick another genre or {all}.",
        genre=genre_name(genre),
        all=t(ALL_TEXT),
    )
