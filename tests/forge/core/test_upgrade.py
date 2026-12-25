"""An upgraded film or episode takes the place of its old copy, also in another folder
(owner 2026-12-25, "Replace if I chose it"): the pure parts (app/forge/core/upgrade.py): what a
name says of its picture, its edition and its episodes, which old copies count, when MediaForge
replaces by itself and when it asks, what goes along with the old video and where it is shown."""

from __future__ import annotations

import unittest
from pathlib import Path

from app.forge.core.upgrade import (
    OldCopy,
    ask_reason,
    companions,
    edition_of,
    episode_count,
    height_of,
    tidy_dirs,
    usable,
    where_text,
)

LIB = Path("/lib/Movies")
OLD = OldCopy(LIB / "Low quality" / "Aeon Flux (2005)" / "Aeon.Flux[2005]DvDrip.AC3[Eng]-aXXo.avi", LIB)


def idle(path: Path) -> bool:
    return False


def reason(
    *,
    new: str = "Aeon.Flux.2005.2160p.UHD.BluRay.mkv",
    quality: str | None = "2160p H.265",
    episodes: int | None = None,
    old: tuple[OldCopy, ...] = (OLD,),
    by_hand: bool = True,
    busy: object = idle,
) -> str | None:
    return ask_reason(
        new_name=new,
        new_quality=quality,
        new_episodes=episodes,
        old=old,
        by_hand=by_hand,
        busy=busy,  # type: ignore[arg-type]
    )


class HeightTest(unittest.TestCase):
    def test_the_screen_size_in_a_name(self) -> None:
        self.assertEqual(height_of("Dune.2021.2160p.WEB-DL.mkv"), 2160)
        self.assertEqual(height_of("Dune (2021) 1080p.mkv"), 1080)
        self.assertEqual(height_of("Show.S01E01.720p.HDTV.mkv"), 720)
        self.assertEqual(height_of("Show.S01E01.1080i.mkv"), 1080)

    def test_4k_and_uhd_are_2160(self) -> None:
        self.assertEqual(height_of("Dune.2021.4K.HDR.mkv"), 2160)
        self.assertEqual(height_of("Dune.2021.UHD.BluRay.mkv"), 2160)

    def test_a_dvd_rip_is_standard_definition(self) -> None:
        self.assertEqual(height_of("Aeon.Flux[2005]DvDrip.AC3[Eng]-aXXo.avi"), 480)
        self.assertEqual(height_of("Film.2001.DVDRip.XviD.avi"), 480)

    def test_a_name_that_says_nothing_has_no_height(self) -> None:
        self.assertIsNone(height_of("Dune (2021).mkv"))
        self.assertIsNone(height_of("Dune.2021.BluRay.x264.mkv"))
        self.assertIsNone(height_of(""))
        self.assertIsNone(height_of(None))

    def test_sd_is_480_and_a_bare_number_is_a_height(self) -> None:
        self.assertEqual(height_of("SD"), 480)
        self.assertEqual(height_of("sd"), 480)
        self.assertEqual(height_of("720"), 720)
        self.assertEqual(height_of("1080"), 1080)
        self.assertEqual(height_of("4k"), 2160)
        self.assertEqual(height_of("Show.S01.SD.mkv"), 480)
        self.assertIsNone(height_of("Dune (2021) SDR.mkv"))

    def test_a_codec_is_not_a_size(self) -> None:
        self.assertIsNone(height_of("Film.2001.x264.mkv"))
        self.assertIsNone(height_of("Film.2001.h265.mkv"))


class EditionTest(unittest.TestCase):
    def test_editions_are_found(self) -> None:
        self.assertEqual(edition_of("Blade Runner (1982) Directors Cut.mkv"), {"directors cut"})
        self.assertEqual(edition_of("Blade.Runner.1982.Director's.Cut.1080p.mkv"), {"directors cut"})
        self.assertEqual(edition_of("LOTR.2001.EXTENDED.2160p.mkv"), {"extended"})
        self.assertEqual(edition_of("Avatar.2009.3D.HSBS.mkv"), {"3d"})
        self.assertEqual(edition_of("Film.2001.Unrated.Theatrical.mkv"), {"unrated", "theatrical"})

    def test_a_plain_name_has_none(self) -> None:
        self.assertEqual(edition_of("Dune.2021.2160p.WEB-DL.mkv"), frozenset())
        self.assertEqual(edition_of(None), frozenset())

    def test_a_word_inside_another_is_no_edition(self) -> None:
        self.assertEqual(edition_of("The.Extender.2001.mkv"), frozenset())


class EpisodeCountTest(unittest.TestCase):
    def test_how_many_episodes_a_name_holds(self) -> None:
        self.assertEqual(episode_count("Show - S01E02.mkv"), 1)
        self.assertEqual(episode_count("Show - S01E02-E03.mkv"), 2)
        self.assertEqual(episode_count("Show.S01E02E03.mkv"), 2)
        self.assertIsNone(episode_count("Show 1x02.mkv"))
        self.assertIsNone(episode_count("Dune (2021).mkv"))


class UsableTest(unittest.TestCase):
    def setUp(self) -> None:
        self.download = Path("/dl/Aeon.Flux/Aeon.Flux.2160p.mkv")
        self.watched = [Path("/dl")]

    def pick(self, *copies: OldCopy, exists: object = lambda p: True) -> tuple[OldCopy, ...]:
        return usable(copies, download=self.download, watched=self.watched, exists=exists)  # type: ignore[arg-type]

    def test_a_library_copy_counts(self) -> None:
        self.assertEqual(self.pick(OLD), (OLD,))

    def test_never_the_download_itself(self) -> None:
        self.assertEqual(self.pick(OldCopy(self.download, Path("/dl"))), ())

    def test_never_a_file_in_a_watched_folder(self) -> None:
        self.assertEqual(self.pick(OldCopy(Path("/dl/other/film.mkv"), Path("/dl"))), ())

    def test_never_a_file_already_in_a_duplicates_folder(self) -> None:
        aside = OldCopy(Path("/lib/Duplicates/Movies/Film (2005)/Film (2005).mkv"), Path("/lib/Duplicates"))
        self.assertEqual(self.pick(aside), ())

    def test_a_file_that_is_gone_does_not_count(self) -> None:
        self.assertEqual(self.pick(OLD, exists=lambda p: False), ())

    def test_the_same_file_twice_counts_once(self) -> None:
        self.assertEqual(self.pick(OLD, OLD), (OLD,))


class AskReasonTest(unittest.TestCase):
    def test_the_owners_case_replaces_by_itself(self) -> None:
        self.assertIsNone(reason())

    def test_without_the_persons_own_pick_it_asks(self) -> None:
        self.assertEqual(reason(by_hand=False), "not_by_hand")

    def test_no_old_copy_known_asks(self) -> None:
        self.assertEqual(reason(old=()), "no_copy")

    def test_more_than_one_old_copy_asks(self) -> None:
        other = OldCopy(LIB / "Aeon Flux (2005)" / "Aeon Flux (2005).mkv", LIB)
        self.assertEqual(reason(old=(OLD, other)), "several")

    def test_equal_or_lower_quality_asks(self) -> None:
        self.assertEqual(reason(new="Aeon.Flux.2005.DVDRip.mkv", quality=None), "quality")
        self.assertEqual(reason(new="Aeon.Flux.2005.480p.mkv", quality="480p"), "quality")
        sd = OldCopy(LIB / "A" / "Aeon.Flux.2005.1080p.mkv", LIB)
        self.assertEqual(reason(old=(sd,), quality="720p"), "quality")

    def test_an_unreadable_quality_asks(self) -> None:
        self.assertEqual(reason(new="Aeon Flux.mkv", quality=None), "quality")
        unknown = OldCopy(LIB / "Aeon Flux (2005)" / "Aeon Flux (2005).mkv", LIB)
        self.assertEqual(reason(old=(unknown,)), "quality")

    def test_the_downloads_quality_comes_from_its_name_too(self) -> None:
        self.assertIsNone(reason(quality=None, new="Aeon.Flux.2005.1080p.BluRay.mkv"))

    def test_a_different_edition_asks(self) -> None:
        self.assertEqual(reason(new="Aeon.Flux.2005.Directors.Cut.2160p.mkv"), "edition")
        cut = OldCopy(LIB / "A" / "Aeon Flux (2005) Extended.avi", LIB)
        self.assertEqual(reason(old=(cut,)), "edition")

    def test_the_same_edition_may_replace(self) -> None:
        cut = OldCopy(LIB / "A" / "Aeon.Flux.2005.Extended.480p.avi", LIB)
        self.assertIsNone(reason(old=(cut,), new="Aeon.Flux.2005.EXTENDED.2160p.mkv"))

    def test_a_file_in_use_asks(self) -> None:
        self.assertEqual(reason(busy=lambda path: True), "in_use")

    def test_an_old_file_with_more_episodes_asks(self) -> None:
        old = OldCopy(LIB / "Show" / "Show - S01E01-E02.480p.avi", LIB)
        self.assertEqual(reason(old=(old,), episodes=1), "episodes")

    def test_an_old_file_with_the_same_episodes_may_go(self) -> None:
        old = OldCopy(LIB / "Show" / "Show - S01E01.480p.avi", LIB)
        self.assertIsNone(reason(old=(old,), episodes=1))

    def test_an_old_episode_file_that_says_no_episode_asks(self) -> None:
        old = OldCopy(LIB / "Show" / "Show 1x01 480p.avi", LIB)
        self.assertEqual(reason(old=(old,), episodes=1), "episodes")


SORTED = OldCopy(LIB / "Film (2013)" / "Film (2013).mkv", LIB)  # named without a quality


class QualitySourcesTest(unittest.TestCase):
    """The old copy's picture: what the lookup says (`OldCopy.quality`), then its name, then (the
    caller reads it) its own file; the download's: its name, then its own file."""

    def test_the_lookups_quality_is_used_for_a_sorted_file(self) -> None:
        old = SORTED._replace(quality="720p")
        self.assertIsNone(reason(old=(old,), new="Film.2013.1080p.BluRay.mkv", quality=None))

    def test_the_lookups_quality_beats_the_name(self) -> None:
        old = OldCopy(LIB / "A" / "Film.2013.1080p.mkv", LIB, "480")  # re-encoded since
        self.assertIsNone(reason(old=(old,), new="Film.2013.2160p.mkv", quality=None))

    def test_equal_by_the_lookup_asks(self) -> None:
        old = SORTED._replace(quality="1080p")
        self.assertEqual(reason(old=(old,), new="Film.2013.1080p.mkv", quality=None), "quality")

    def test_sd_from_the_lookup_is_480(self) -> None:
        old = SORTED._replace(quality="sd")
        self.assertIsNone(reason(old=(old,), new="Film.2013.720p.mkv", quality=None))

    def test_nothing_known_asks(self) -> None:
        self.assertEqual(reason(old=(SORTED,), new="Film.2013.1080p.mkv", quality=None), "quality")

    def test_a_height_read_from_the_file_stands_in(self) -> None:
        # What the caller read with ffprobe, for a side whose name and lookup say nothing.
        self.assertIsNone(
            ask_reason(
                new_name="Film.2013.mkv",
                new_quality=None,
                new_episodes=None,
                old=(SORTED,),
                by_hand=True,
                busy=idle,
                new_height=1080,
                old_height=720,
            )
        )

    def test_a_read_height_never_beats_what_a_name_says(self) -> None:
        old = OldCopy(LIB / "A" / "Film.2013.1080p.mkv", LIB)
        self.assertEqual(
            ask_reason(
                new_name="Film.2013.720p.mkv",
                new_quality=None,
                new_episodes=None,
                old=(old,),
                by_hand=True,
                busy=idle,
                new_height=2160,
            ),
            "quality",
        )

    def test_an_equal_read_height_asks(self) -> None:
        self.assertEqual(
            ask_reason(
                new_name="Film.2013.mkv",
                new_quality=None,
                new_episodes=None,
                old=(SORTED,),
                by_hand=True,
                busy=idle,
                new_height=1080,
                old_height=1080,
            ),
            "quality",
        )


class CompanionsTest(unittest.TestCase):
    old = Path("/lib/Movies/Low quality/Aeon Flux (2005)/Aeon Flux (2005).avi")

    def test_a_film_folder_with_no_other_video_gives_its_pictures_and_trailer(self) -> None:
        names = [
            "Aeon Flux (2005).avi",
            "Aeon Flux (2005).nfo",
            "Aeon Flux (2005)-trailer.mp4",
            "poster.jpg",
            "fanart.jpg",
            "folder.jpg",
            "movie.nfo",
            "notes.txt",
        ]
        self.assertEqual(
            sorted(companions(self.old, names)),
            ["Aeon Flux (2005)-trailer.mp4", "Aeon Flux (2005).nfo", "fanart.jpg", "folder.jpg", "movie.nfo", "poster.jpg"],
        )

    def test_with_another_video_in_the_folder_only_its_own_files_go(self) -> None:
        names = [
            "Aeon Flux (2005).avi",
            "Aeon Flux (2005) 720p.mkv",
            "Aeon Flux (2005).nfo",
            "poster.jpg",
        ]
        self.assertEqual(companions(self.old, names), ["Aeon Flux (2005).nfo"])

    def test_another_copy_with_the_same_start_is_never_a_companion(self) -> None:
        self.assertEqual(companions(self.old, ["Aeon Flux (2005).avi", "Aeon Flux (2005) 1080p.mkv"]), [])

    def test_subtitles_are_not_here_the_move_aside_takes_them(self) -> None:
        self.assertEqual(companions(self.old, ["Aeon Flux (2005).avi", "Aeon Flux (2005).en.srt"]), [])

    def test_a_trailer_beside_another_video_belongs_to_its_own_stem_only(self) -> None:
        names = ["Aeon Flux (2005).avi", "Other (1999).mkv", "Aeon Flux (2005)-trailer.mp4", "trailer.mp4"]
        self.assertEqual(companions(self.old, names), ["Aeon Flux (2005)-trailer.mp4"])


class TidyTest(unittest.TestCase):
    def test_the_folders_below_the_library_deepest_first(self) -> None:
        self.assertEqual(
            tidy_dirs(OLD.path, LIB),
            [LIB / "Low quality" / "Aeon Flux (2005)", LIB / "Low quality"],
        )

    def test_a_file_right_in_the_library_has_none(self) -> None:
        self.assertEqual(tidy_dirs(LIB / "Film.avi", LIB), [])

    def test_a_file_outside_the_library_has_none(self) -> None:
        self.assertEqual(tidy_dirs(Path("/elsewhere/Film.avi"), LIB), [])


class WhereTest(unittest.TestCase):
    def test_the_library_folder_and_the_sub_folder_it_is_in(self) -> None:
        self.assertEqual(where_text(OLD), "Movies › Low quality")

    def test_the_films_own_folder_is_not_named(self) -> None:
        copy = OldCopy(LIB / "Aeon Flux (2005)" / "Aeon Flux (2005).avi", LIB)
        self.assertEqual(where_text(copy), "Movies")

    def test_a_file_right_in_the_library(self) -> None:
        self.assertEqual(where_text(OldCopy(LIB / "Aeon Flux (2005).avi", LIB)), "Movies")


if __name__ == "__main__":
    unittest.main()
