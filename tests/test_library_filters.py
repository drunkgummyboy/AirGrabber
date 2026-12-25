"""The Library page's combinable filters (app/services/library_filters.py, contract
docs/companion/2026-12-25-library-filters-contract.md): the parts that need no route, no Plex and no TMDB."""

from __future__ import annotations

import unittest
from datetime import UTC, datetime, timedelta

from app.models.plex import PlexTitle
from app.services.library_filters import (
    FilterAsk,
    parse_filters,
    passes_film,
    passes_show,
    watch_state,
)
from app.services.plex_library import LibraryShow
from app.services.watch_book import PlaceCount, WatchCount

NOW = datetime(2026, 12, 25, 12, tzinfo=UTC)


def film(key: str = "1", **fields: object) -> PlexTitle:
    return PlexTitle(kind="movie", key=key, title="Film " + key, **fields)


def ask(**query: str) -> FilterAsk:
    found = parse_filters(query, films=True)
    assert found is not None, query
    return found


class Facts:
    def __init__(self, lengths: dict[str, int] | None = None, ratings: dict[str, float] | None = None) -> None:
        self.lengths = lengths or {}
        self.ratings = ratings or {}

    def length_of(self, title: PlexTitle) -> int | None:
        return self.lengths.get(title.key)

    def rating_of(self, title: PlexTitle) -> float | None:
        return self.ratings.get(title.key)


def kept(titles: list[PlexTitle], *, facts: Facts | None = None,
         states: dict[str, str] | None = None, **query: str) -> list[str]:
    spec = ask(**query)
    states = states or {}
    return [
        one.key
        for one in titles
        if passes_film(one, spec, facts or Facts(), states.get(one.key), now=NOW)
    ]


class ParseTests(unittest.TestCase):
    def test_nothing_asked_is_nothing(self) -> None:
        self.assertEqual(ask(), FilterAsk())
        self.assertEqual(ask(quality="", watched="", count_only=""), FilterAsk())

    def test_lists_are_comma_separated_and_below_1080p_is_720p_and_sd(self) -> None:
        spec = ask(quality="4k,below_1080p")
        self.assertEqual(spec.quality, frozenset({"4K", "720p", "SD"}))
        self.assertEqual(ask(quality="720p,sd").quality, ask(quality="below_1080p").quality)

    def test_an_unknown_name_is_refused(self) -> None:
        for query in (
            {"quality": "8k"}, {"watched": "maybe"}, {"years": "1980s"}, {"years": "199s"},
            {"length": "epic"}, {"rating": "9"}, {"rating": "7,8"}, {"added": "old"},
        ):
            with self.subTest(query=query):
                self.assertIsNone(parse_filters(query, films=True))
        self.assertIsNone(parse_filters({"status": "bad"}, films=False))
        self.assertIsNone(parse_filters({"quality": "4k,x"}, films=True))

    def test_what_belongs_to_the_other_kind_is_ignored_even_when_it_is_nonsense(self) -> None:
        shows = parse_filters({"quality": "banana", "length": "short", "added": "recent",
                               "watched": "no", "status": "ended"}, films=False)
        assert shows is not None
        self.assertEqual((shows.quality, shows.length, shows.added), (frozenset(), frozenset(), False))
        self.assertEqual((shows.watched, shows.status), (frozenset({"no"}), frozenset({"ended"})))
        films = parse_filters({"status": "banana", "quality": "4k"}, films=True)
        assert films is not None
        self.assertEqual(films.status, frozenset())

    def test_further_decades_come_by_themselves(self) -> None:
        self.assertEqual(ask(years="2030s,older,1990s").years, frozenset({"2030s", "older", "1990s"}))
        self.assertIsNone(parse_filters({"years": "1000s"}, films=True))

    def test_count_only_and_what_needs_a_wait(self) -> None:
        spec = ask(count_only="1", length="short")
        self.assertTrue(spec.count_only)
        self.assertTrue(spec.wants_length)
        self.assertFalse(spec.wants_rating)
        self.assertTrue(ask(rating="7").wants_rating)
        self.assertFalse(ask(count_only="0").count_only)


class FilmTests(unittest.TestCase):
    def test_quality_is_one_of_and_an_unknown_one_is_in_none(self) -> None:
        titles = [film("a", resolution="4K"), film("b", resolution="1080p"), film("c", resolution="SD"),
                  film("d")]
        self.assertEqual(kept(titles, quality="4k"), ["a"])
        self.assertEqual(kept(titles, quality="4k,1080p"), ["a", "b"])
        self.assertEqual(kept(titles, quality="below_1080p"), ["c"])
        self.assertEqual(kept(titles), ["a", "b", "c", "d"])  # nothing asked: everything

    def test_years_by_decade(self) -> None:
        titles = [film("a", year=2024), film("b", year=2015), film("c", year=2005), film("d", year=1995),
                  film("e", year=1985), film("f"), film("g", year=2030)]
        self.assertEqual(kept(titles, years="2020s"), ["a"])  # 2030 is the 2030s
        self.assertEqual(kept(titles, years="2020s,2030s"), ["a", "g"])
        self.assertEqual(kept(titles, years="2010s,2000s"), ["b", "c"])
        self.assertEqual(kept(titles, years="1990s"), ["d"])
        self.assertEqual(kept(titles, years="older"), ["e"])
        self.assertEqual(kept(titles, years="older,1990s,2000s,2010s,2020s,2030s"), list("abcdeg"))

    def test_length_buckets_edges_and_unknown(self) -> None:
        titles = [film(key) for key in "abcdef"]
        facts = Facts(lengths={"a": 89, "b": 90, "c": 120, "d": 121, "e": 1})
        self.assertEqual(kept(titles, facts=facts, length="short"), ["a", "e"])
        self.assertEqual(kept(titles, facts=facts, length="medium"), ["b", "c"])
        self.assertEqual(kept(titles, facts=facts, length="long"), ["d"])
        self.assertEqual(kept(titles, facts=facts, length="short,long"), ["a", "d", "e"])  # f unknown: none

    def test_rating_is_at_least_and_unknown_never_passes(self) -> None:
        titles = [film(key) for key in "abcd"]
        facts = Facts(ratings={"a": 6.9, "b": 7.0, "c": 8.4})
        self.assertEqual(kept(titles, facts=facts, rating="7"), ["b", "c"])
        self.assertEqual(kept(titles, facts=facts, rating="8"), ["c"])

    def test_watched_by_state_and_unknown_state_is_in_none(self) -> None:
        titles = [film(key) for key in "abcd"]
        states = {"a": "no", "b": "started", "c": "yes"}  # d: not known
        self.assertEqual(kept(titles, states=states, watched="no"), ["a"])
        self.assertEqual(kept(titles, states=states, watched="no,started"), ["a", "b"])
        self.assertEqual(kept(titles, states=states, watched="yes,no,started"), ["a", "b", "c"])

    def test_added_lately_is_the_windows_thirty_days(self) -> None:
        titles = [film("a", added_at=NOW - timedelta(days=3)), film("b", added_at=NOW - timedelta(days=45)),
                  film("c")]
        self.assertEqual(kept(titles, added="recent"), ["a"])

    def test_between_groups_all_must_hold(self) -> None:
        titles = [film("a", resolution="4K", year=2021), film("b", resolution="4K", year=1999),
                  film("c", resolution="720p", year=2021)]
        self.assertEqual(kept(titles, quality="4k", years="2020s"), ["a"])
        self.assertEqual(kept(titles, quality="4k,720p", years="2020s"), ["a", "c"])
        self.assertEqual(kept(titles, quality="sd", years="2020s"), [])


class ShowTests(unittest.TestCase):
    def cards(self) -> list[LibraryShow]:
        def one(key: str, **fields: object) -> PlexTitle:
            return PlexTitle(kind="show", key=key, title="Show " + key, **fields)

        return [
            LibraryShow(one("a", year=2022), following=True, gaps=2),
            LibraryShow(one("b", year=2010), following=False, ended=True),
            LibraryShow(one("c", year=2022), following=False),
        ]

    def run_with(self, states: dict[str, str] | None = None, facts: Facts | None = None,
                 **query: str) -> list[str]:
        spec = parse_filters(query, films=False)
        assert spec is not None
        states = states or {}
        return [
            card.title.key
            for card in self.cards()
            if passes_show(card, spec, facts or Facts(), states.get(card.title.key))
        ]

    def test_status_is_one_of_and_joins_the_others(self) -> None:
        self.assertEqual(self.run_with(status="not_followed"), ["b", "c"])
        self.assertEqual(self.run_with(status="gaps,ended"), ["a", "b"])
        self.assertEqual(self.run_with(status="not_followed", years="2020s"), ["c"])

    def test_rating_and_watched_for_shows(self) -> None:
        facts = Facts(ratings={"a": 8.1, "b": 6.0})
        self.assertEqual(self.run_with(facts=facts, rating="8"), ["a"])
        self.assertEqual(self.run_with(states={"a": "started", "b": "yes"}, watched="yes,started"), ["a", "b"])


class WatchStateTests(unittest.TestCase):
    def test_a_film(self) -> None:
        title = film("1")
        self.assertEqual(watch_state(title, WatchCount(1, 1), None, from_folders=False), "yes")
        self.assertEqual(watch_state(title, WatchCount(0, 1), None, from_folders=False), "no")
        self.assertEqual(watch_state(title, None, PlaceCount(0, 1), from_folders=True), "started")
        self.assertEqual(watch_state(title, None, PlaceCount(1, 0), from_folders=True), "yes")
        self.assertEqual(watch_state(title, None, None, from_folders=True), "no")

    def test_plex_not_asked_yet_says_nothing_never_not_watched(self) -> None:
        self.assertIsNone(watch_state(film("1"), None, None, from_folders=False))

    def test_a_title_in_both_places_is_watched_when_either_says_so(self) -> None:
        title = film("1")
        self.assertEqual(watch_state(title, WatchCount(0, 1), PlaceCount(1, 0), from_folders=False), "yes")
        self.assertEqual(watch_state(title, WatchCount(1, 1), PlaceCount(0, 0), from_folders=False), "yes")
        self.assertEqual(watch_state(title, WatchCount(0, 1), PlaceCount(0, 1), from_folders=False), "started")
        self.assertEqual(watch_state(title, None, PlaceCount(1, 0), from_folders=False), "yes")  # Plex silent

    def test_a_show_is_watched_when_every_episode_it_has_is(self) -> None:
        show = PlexTitle(kind="show", key="s", title="S", episodes=10)
        self.assertEqual(watch_state(show, WatchCount(10, 10), None, from_folders=False), "yes")
        self.assertEqual(watch_state(show, WatchCount(4, 10), None, from_folders=False), "started")
        self.assertEqual(watch_state(show, WatchCount(0, 10), None, from_folders=False), "no")
        self.assertEqual(watch_state(show, None, PlaceCount(10, 0), from_folders=True), "yes")
        self.assertEqual(watch_state(show, None, PlaceCount(3, 1), from_folders=True), "started")
        self.assertEqual(watch_state(show, None, PlaceCount(0, 1), from_folders=True), "started")
        # the folders hold 10 episodes, the person watched 9: started
        self.assertEqual(watch_state(show, None, PlaceCount(9, 0), from_folders=True), "started")

    def test_a_show_with_no_episodes_known_is_never_watched(self) -> None:
        show = PlexTitle(kind="show", key="s", title="S")
        self.assertEqual(watch_state(show, None, PlaceCount(5, 0), from_folders=True), "started")


if __name__ == "__main__":
    unittest.main()
