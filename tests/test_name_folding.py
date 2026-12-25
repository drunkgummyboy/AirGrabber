"""One folding for names (owner's screenshot, 2026-12-25: "Æon Flux" listed twice).

`subtitle_files.normalize` turned every letter outside a-z into a space, so "Æon Flux" (the grab's
release title) was "on flux" and "Aeon Flux" (the program's task) "aeon flux": the task was not the
grab's, a second card showed and the grab looked "never picked up". `app/text_fold.py` folds accents
and the letters NFKD doesn't split on both sides.
"""

from __future__ import annotations

import unittest

from app.models import MediaType
from app.services.download_status import _identity, _normal, match_tasks
from app.services.search import normalize_text
from app.services.subtitle_files import movie_identity, normalize, split_episode
from app.text_fold import fold_letters
from tests.test_download_status import NOW, record, task

AEON = "Æon Flux (2005) [2160p] [web] [x265] [YTS]"
AEON_PLAIN = "Aeon Flux (2005) [2160p] [web] [x265] [YTS]"


class FoldTests(unittest.TestCase):
    def test_accents_and_the_letters_nfkd_does_not_split(self) -> None:
        cases = {
            "Amélie": "Amelie", "Æon": "Aeon", "æon": "aeon", "Œuvre": "Oeuvre",
            "Ørsted": "Orsted", "Straße": "Strasse", "Łódź": "Lodz", "Đorđe": "Dorde",
            "Ðe": "De", "Þór": "Thor", "ınput": "input", "Shōgun": "Shogun", "Zoë": "Zoe",
        }
        for text, folded in cases.items():
            with self.subTest(text):
                self.assertEqual(fold_letters(text), folded)

    def test_other_scripts_are_left_as_they_are(self) -> None:
        self.assertEqual(fold_letters("Дюна 2021"), "Дюна 2021")


class NormalizeTests(unittest.TestCase):
    def test_a_ligature_is_not_a_hole(self) -> None:
        self.assertEqual(normalize(AEON), normalize(AEON_PLAIN))
        self.assertEqual(normalize("Æon Flux (2005)"), "aeon flux 2005")
        self.assertEqual(normalize("Amélie.2001.1080p"), normalize("Amelie.2001.1080p"))
        self.assertEqual(normalize("Amélie"), "amelie")

    def test_identities_agree(self) -> None:
        self.assertEqual(_identity(AEON), _identity(AEON_PLAIN))
        self.assertEqual(movie_identity(AEON), ("aeon flux", "2005"))
        self.assertEqual(split_episode("Œdipe.S01E02.720p"), ("oedipe", 1, 2))
        self.assertEqual(_normal(AEON), _normal(AEON_PLAIN))

    def test_search_folds_them_too(self) -> None:
        self.assertEqual(normalize_text("Æon Flux"), normalize_text("Aeon Flux"))
        self.assertEqual(normalize_text("Straße"), "strasse")

    def test_names_in_other_scripts_do_not_become_equal(self) -> None:
        self.assertEqual(normalize("Дюна"), "")
        self.assertIsNone(movie_identity("Дюна"))
        self.assertIsNone(_identity("Вий"))


class MatchTests(unittest.TestCase):
    def grab(self) -> object:
        return record(AEON, media_type=MediaType.MOVIE, media_id=8202, record_id=299)

    def test_a_task_named_without_the_ligature_is_the_grabs(self) -> None:
        grabbed = record(AEON, media_type=MediaType.MOVIE, media_id=8202, record_id=299)
        program = task(AEON_PLAIN)
        self.assertEqual(match_tasks([grabbed], [program]), {0: program})

    def test_and_the_other_way_round(self) -> None:
        grabbed = record(AEON_PLAIN, media_type=MediaType.MOVIE, media_id=8202, record_id=299)
        program = task(AEON)
        self.assertEqual(match_tasks([grabbed], [program]), {0: program})

    def test_by_what_it_is_when_the_torrent_is_named_differently(self) -> None:
        grabbed = record(AEON, media_type=MediaType.MOVIE, media_id=8202, record_id=299)
        program = task("Aeon.Flux.2005.2160p.WEB.x265-YTS", added_at=NOW)
        self.assertEqual(match_tasks([grabbed], [program], by_identity=True), {0: program})

    def test_the_real_pair_from_the_journal(self) -> None:
        """MediaForge's journal: the program's name for grab 299 and the grab's release title."""
        grabbed = record(
            "Æon Flux (2005) [2160p] [web] [x265] [YTS]",
            media_type=MediaType.MOVIE, media_id=8202, record_id=299,
        )
        program = task("AEon Flux (2005) [2160p] [4K] [WEB] [5.1] [YTS.MX]", added_at=NOW)
        self.assertEqual(match_tasks([grabbed], [program], by_identity=True), {0: program})
        self.assertEqual(_identity(grabbed.release_title), _identity(program.name))

    def test_an_accent_does_not_hide_a_task(self) -> None:
        grabbed = record("Amélie (2001) [1080p]", media_type=MediaType.MOVIE, media_id=194)
        program = task("Amelie (2001) [1080p]")
        self.assertEqual(match_tasks([grabbed], [program]), {0: program})

    def test_two_different_names_in_another_script_are_not_the_same_task(self) -> None:
        grabbed = record("Дюна", media_type=MediaType.MOVIE, media_id=1)
        program = task("Вий")
        self.assertEqual(match_tasks([grabbed], [program], by_identity=True), {})


if __name__ == "__main__":
    unittest.main()
