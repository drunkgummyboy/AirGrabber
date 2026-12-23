"""Which headlines are about a followed title (app/services/news_match.py): the real ones, and the traps
that must not match (short or everyday names in sentences about something else)."""

from __future__ import annotations

import unittest

from app.models.news import TitleRef
from app.services.news_match import Followed, about, matches, strength


def show(name: str, *more: str, year: int | None = None, network: str | None = None) -> Followed:
    return Followed(TitleRef(media="series", id=sum(map(ord, name))), (name, *more), year, network)


class StrengthTests(unittest.TestCase):
    def test_how_risky_a_name_is(self) -> None:
        self.assertEqual(strength("Stranger Things"), "strong")
        self.assertEqual(strength("The Last of Us"), "medium")  # last is an everyday word
        self.assertEqual(strength("Slow Horses"), "strong")
        self.assertEqual(strength("The Bear"), "medium")
        self.assertEqual(strength("Severance"), "medium")
        for name in ("You", "Lost", "Ghosts", "Fargo", "Friends", "Andor"):
            self.assertEqual(strength(name), "weak", name)


class RealNewsTests(unittest.TestCase):
    def test_a_strong_name_needs_nothing_else(self) -> None:
        self.assertTrue(matches("Stranger Things Spinoff Gets A Date", show("Stranger Things")))

    def test_a_medium_name_needs_a_tv_word_a_year_or_a_network(self) -> None:
        bear = show("The Bear", year=2022, network="FX")
        self.assertTrue(matches("The Bear Season 5 Starts Filming Next Week", bear))
        self.assertFalse(matches("The Bear: a new chef joins the kitchen", show("The Bear")))  # nothing to go on
        self.assertTrue(matches("FX sets The Bear return", bear))  # the network
        self.assertTrue(matches("Why The Bear still wins, four years after 2022", bear))  # the year

    def test_a_weak_name_needs_quotes_and_a_tv_word(self) -> None:
        self.assertTrue(matches("Netflix's 'You' Final Season Gets A Date", show("You")))
        self.assertTrue(matches("‘You’ Season 6 Returns", show("You")))  # curly quotes
        self.assertTrue(matches("'Lost' Reboot Rumors: Is ABC Developing A Series?", show("Lost")))

    def test_the_original_name_and_a_long_subtitle_match_too(self) -> None:
        self.assertTrue(matches("Squid Game Season 3 Date Set", show("Ojingeo Geim", "Squid Game")))
        trek = show("Star Trek: Strange New Worlds")
        self.assertTrue(matches("Strange New Worlds Season 4 Trailer Lands", trek))
        self.assertFalse(matches("Star Trek Day Celebrations Announced", trek))  # the franchise isn't the show

    def test_a_title_with_a_possessive_or_punctuation(self) -> None:
        self.assertTrue(matches("Severance's Season 3 Finale Shocks Fans", show("Severance")))
        self.assertTrue(matches("Slow Horses: Season 6 Trailer", show("Slow Horses")))

    def test_two_followed_titles_in_one_headline(self) -> None:
        a, b = show("Stranger Things"), show("Slow Horses")
        refs = about("Stranger Things And Slow Horses Return", [a, b])
        self.assertEqual({r.id for r in refs}, {a.ref.id, b.ref.id})


class FalsePositiveTraps(unittest.TestCase):
    """Sentences that name a followed show's words without being about it."""

    def test_the_bear_market(self) -> None:
        bear = show("The Bear", year=2022, network="FX")
        self.assertFalse(matches("Why the bear market is scaring investors", bear))  # not capitalised
        self.assertFalse(matches("The Bear Market Bites As Stocks Fall", bear))  # no TV word, year or network
        self.assertFalse(matches("The bear attacked the campers", bear))

    def test_you(self) -> None:
        you = show("You", network="Netflix")
        self.assertFalse(matches("You Can Now Stream The Holiday Specials On Netflix", you))  # unquoted, even with a network
        self.assertFalse(matches("What You Need To Know About The New Season", you))
        self.assertFalse(matches("Thank you for watching the season finale", you))

    def test_lost_and_ghosts(self) -> None:
        self.assertFalse(matches("Lost In Translation Director Talks New Film", show("Lost")))
        self.assertFalse(matches("Lost Luggage Chaos Hits Airlines, Film Crews Too", show("Lost")))
        self.assertFalse(matches("Ghosts Of The Past Haunt This New Movie", show("Ghosts")))
        self.assertFalse(matches("Ghosts Season Tour Dates Announced", show("Ghosts")))  # unquoted

    def test_a_quoted_weak_name_without_any_tv_word_still_needs_nothing_to_go_on(self) -> None:
        self.assertFalse(matches("He said 'You' and left", show("You")))

    def test_case_matters(self) -> None:
        self.assertFalse(matches("severance packages for studio staff, a series of cuts", show("Severance")))
        self.assertFalse(matches("Fargo reboot rumours, says someone in fargo", show("Fargo")))

    def test_a_word_inside_a_longer_word(self) -> None:
        self.assertFalse(matches("Stranger Thingsville Opens, A Film Location", show("Stranger Things")))
        # (A headline that only runs the words together, "Breaking Bad News For Studios", with a TV word in
        # it, does match: Title Case gives no way to tell, and the cost is one headline in the band.)

    def test_a_year_alone_inside_a_number(self) -> None:
        self.assertFalse(matches("The Bear Market Index Closed At 120225 Points", show("The Bear", year=2022)))


if __name__ == "__main__":
    unittest.main()
