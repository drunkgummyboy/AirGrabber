"""The plain facts a release carries on the phone's and tablet's download screen
(`app/services/phone/release_facts.py`; design docs/companion/2026-12-29-one-download-button-design.md):
the site as people know it, the version, the speed, tags and warnings, only from what the name says.
A wrong warning is worse than a missing one, so every trap here must come out as nothing."""

from __future__ import annotations

import unittest
from typing import Any

from app.indexers.base import BaseIndexer
from app.models import SearchKind, SearchRequest, TorrentRelease
from app.services import picking
from app.services.phone import release_facts

FOCKER = SearchRequest(kind=SearchKind.MOVIE, title="Focker In-Law", year=2026)
EPISODE = SearchRequest(kind=SearchKind.EPISODE, title="Severance", year=2022, season=2, episode=1)
SEASON = SearchRequest(kind=SearchKind.SEASON, title="Severance", year=2022, season=2)

_hashes = iter(range(1, 1_000_000))


def rel(title: str, *, source: str = "apibay", seeders: int = 10) -> TorrentRelease:
    return TorrentRelease(
        title=title, source=source, seeders=seeders, size_bytes=1 << 30, info_hash=f"{next(_hashes):040x}"
    )


def facts(title: str, request: SearchRequest = FOCKER, **fields: Any) -> dict[str, Any]:
    return release_facts.facts(rel(title, **fields), request)


def film(title: str) -> SearchRequest:
    return SearchRequest(kind=SearchKind.MOVIE, title=title, year=2024)


class OwnersNamesTests(unittest.TestCase):
    """Real names from the owner's screen, 2026-12-29."""

    def test_the_4k_one_with_dolby_vision_hdr_and_atmos(self) -> None:
        found = facts("Focker In Law 2026 2160p MA WEB DL DV HDR10  DDP5 1 Atmos H265 MP4 BTM")
        self.assertEqual(found["tags"], ["dolby_vision", "hdr", "atmos", "x265"])
        self.assertEqual(found["warnings"], [])
        self.assertEqual(found["version"], "4K")

    def test_the_1080p_one_with_atmos_only(self) -> None:
        found = facts("Focker In Law 2026 1080p MA WEB DL DDP5 1 Atmos H 264 BYNDR")
        self.assertEqual(found["tags"], ["atmos"])
        self.assertEqual(found["warnings"], [])
        self.assertEqual(found["version"], "1080p")

    def test_the_portuguese_dub_with_burned_in_subtitles(self) -> None:
        found = facts("FOCKER-IN-LAW (2026) 1080p HC DCPRip AAC5 1 [PT-BR Dub]")
        self.assertEqual(
            found["warnings"],
            [{"kind": "other_audio", "language": "Portuguese"}, {"kind": "burned_subtitles"}],
        )

    def test_a_dcprip_is_not_a_cinema_copy(self) -> None:
        # A DCP is the cinema's own digital package, ripped clean: nobody filmed a screen.
        self.assertNotIn({"kind": "cinema_copy"}, facts("Focker In Law 2026 1080p DCPRip AAC5 1")["warnings"])


class FieldsTests(unittest.TestCase):
    def test_every_fact_is_there_and_nothing_else(self) -> None:
        found = facts("Severance S02E01 1080p WEB x264-GROUP", EPISODE, source="prowlarr:LimeTorrents")
        self.assertEqual(set(found), {"site", "version", "speed", "tags", "warnings"})
        self.assertEqual(found["site"], "LimeTorrents")

    def test_versions(self) -> None:
        for name, version in (
            ("Film 2024 2160p WEB", "4K"),
            ("Film 2024 4K HDR WEB", "4K"),
            ("Film 2024 1080p WEB", "1080p"),
            ("Film 2024 720p WEB", "720p"),
            ("Film 2024 480p WEB", "480p"),
            ("Film 2024 WEB x264", None),
        ):
            with self.subTest(name):
                self.assertEqual(facts(name, film("Film"))["version"], version)

    def test_speed_is_pickings(self) -> None:
        for seeders, word in ((0, "unknown"), (1, "stall"), (5, "slower"), (50, "fast")):
            with self.subTest(seeders):
                found = facts("Film 2024 1080p", film("Film"), seeders=seeders)
                self.assertEqual(found["speed"], word)
                self.assertEqual(found["speed"], picking.speed(rel("x", seeders=seeders)).value)


class SiteTests(unittest.TestCase):
    def test_a_prowlarr_site_is_named_by_itself(self) -> None:
        self.assertEqual(release_facts.site_name("prowlarr:LimeTorrents"), "LimeTorrents")
        self.assertEqual(release_facts.site_name("prowlarr:1337x"), "1337x")

    def test_the_built_in_sites_by_the_names_people_know(self) -> None:
        for source, name in (
            ("apibay", "The Pirate Bay"),
            ("eztv", "EZTV"),
            ("yts", "YTS"),
            ("bitsearch", "Bitsearch"),
            ("prowlarr", "Prowlarr"),
            ("prowlarr:", "Prowlarr"),
        ):
            with self.subTest(source):
                self.assertEqual(release_facts.site_name(source), name)

    def test_every_built_in_indexer_has_one(self) -> None:
        from app import indexers

        classes = [
            cls for cls in vars(indexers).values()
            if isinstance(cls, type) and issubclass(cls, BaseIndexer) and cls is not BaseIndexer
            and hasattr(cls, "name")
        ]
        self.assertGreaterEqual(len(classes), 5)
        for cls in classes:
            with self.subTest(cls.name):
                self.assertIn(cls.name, release_facts.SITE_NAMES)

    def test_a_site_we_do_not_know_is_left_as_it_is(self) -> None:
        self.assertEqual(release_facts.site_name("somenew"), "somenew")

    def test_a_merged_release_names_each_site_once(self) -> None:
        self.assertEqual(
            release_facts.site_name("apibay+prowlarr:LimeTorrents"), "The Pirate Bay, LimeTorrents"
        )
        self.assertEqual(release_facts.site_name("apibay+prowlarr:The Pirate Bay"), "The Pirate Bay")
        self.assertEqual(release_facts.site_name("apibay+prowlarr:the pirate bay"), "The Pirate Bay")

    def test_the_same_name_as_the_window_chips_gives(self) -> None:
        # The chips (`sites`) carry the indexer's own name too: one mapping for both.
        self.assertEqual(release_facts.site_name("apibay"), release_facts.SITE_NAMES["apibay"])


class TagTests(unittest.TestCase):
    def tags(self, name: str, request: SearchRequest = FOCKER) -> list[str]:
        tags: list[str] = facts(name, request)["tags"]
        return tags

    def test_each_tag_by_its_words(self) -> None:
        for name, tags in (
            ("Focker In Law 2026 2160p WEB DL DV", ["dolby_vision"]),
            ("Focker In Law 2026 2160p WEB DL DoVi", ["dolby_vision"]),
            ("Focker In Law 2026 2160p WEB DL Dolby Vision", ["dolby_vision"]),
            ("Focker In Law 2026 2160p WEB DL HDR", ["hdr"]),
            ("Focker In Law 2026 2160p WEB DL HDR10", ["hdr"]),
            ("Focker In Law 2026 2160p WEB DL HDR10+", ["hdr"]),
            ("Focker In Law 2026 2160p WEB DL HDR10Plus", ["hdr"]),
            ("Focker In Law 2026 2160p WEB DL Atmos", ["atmos"]),
            ("Focker In Law 2026 1080p WEB DL x265", ["x265"]),
            ("Focker In Law 2026 1080p WEB DL HEVC", ["x265"]),
            ("Focker In Law 2026 1080p WEB DL H.265", ["x265"]),
        ):
            with self.subTest(name):
                self.assertEqual(self.tags(name), tags)

    def test_the_order_is_always_the_same(self) -> None:
        self.assertEqual(
            self.tags("Focker In Law 2026 2160p x265 Atmos HDR DV WEB"),
            ["dolby_vision", "hdr", "atmos", "x265"],
        )

    def test_only_a_whole_word_counts(self) -> None:
        for name in (
            "Focker In Law 2026 1080p HDRip x264",  # HDRip is a source
            "Focker In Law 2026 1080p DVDRip x264",
            "Focker In Law 2026 1080p WEB DL SDR",
            "Focker In Law 2026 1080p WEB DL DVS",
            "Focker In Law 2026 1080p WEB DL Dolby Digital 5 1",  # Dolby sound, not Dolby Vision
            "Focker In Law 2026 1080p WEB DL Vision",
        ):
            with self.subTest(name):
                self.assertEqual(self.tags(name), [])

    def test_a_word_of_the_titles_own_name_is_not_a_tag(self) -> None:
        # A film called "DV", "HDR" or "Atmos": the words of its name say nothing about the file.
        for word, tag_name in (("DV", "DV"), ("HDR", "HDR"), ("Atmos", "Atmos")):
            with self.subTest(word):
                request = film(tag_name)
                self.assertEqual(facts(f"{word} 2024 1080p WEB DL x264-GROUP", request)["tags"], [])
                # ... while the same word after the name still counts.
                self.assertNotEqual(facts(f"{word} 2024 2160p WEB DL {word} x264", request)["tags"], [])

    def test_a_longer_name_before_the_year_is_not_a_tag(self) -> None:
        self.assertEqual(self.tags("Focker In Law DV Edition 2026 1080p WEB DL x264-GROUP"), [])

    def test_a_group_called_like_a_tag_is_not_one(self) -> None:
        for group, tag in (("DV", "dolby_vision"), ("HDR", "hdr"), ("Atmos", "atmos")):
            with self.subTest(group):
                self.assertNotIn(tag, self.tags(f"Focker.In.Law.2026.1080p.WEB-DL.x264-{group}"))
                self.assertNotIn(tag, self.tags(f"Focker In Law 2026 1080p WEB DL x264-{group}"))


class WarningTests(unittest.TestCase):
    def warnings(self, name: str, request: SearchRequest = FOCKER) -> list[dict[str, Any]]:
        warnings: list[dict[str, Any]] = facts(name, request)["warnings"]
        return warnings

    def test_english_and_nothing_said_is_no_warning(self) -> None:
        for name in (
            "Focker In Law 2026 1080p WEB DL x264-GROUP",
            "Focker In Law 2026 1080p WEB DL ENG x264-GROUP",
            "Focker In Law 2026 1080p WEB DL English AAC",
        ):
            with self.subTest(name):
                self.assertEqual(self.warnings(name), [])

    def test_one_other_language_is_named(self) -> None:
        for name, language in (
            ("Focker In Law 2026 1080p WEB DL ITA x264-GROUP", "Italian"),
            ("Focker In Law 2026 1080p ITA WEB DL x264-GROUP", "Italian"),
            ("Focker In Law 2026 1080p WEB DL German DL", "German"),
            ("Focker In Law 2026 1080p WEB DL TrueFrench", "French"),
            ("Focker In Law 2026 1080p WEB DL Castellano", "Spanish"),
            ("Focker In Law 2026 1080p WEB DL VFF", "French"),
            ("Focker In Law 2026 1080p WEB DL [PT-BR Dub]", "Portuguese"),
            ("Focker In Law 2026 1080p WEB DL PTBR", "Portuguese"),
            ("Focker In Law 2026 1080p WEB DL Brazilian", "Portuguese"),
        ):
            with self.subTest(name):
                self.assertEqual(self.warnings(name), [{"kind": "other_audio", "language": language}])

    def test_english_beside_another_language_is_a_warning_too(self) -> None:
        # "English first": the file may start in the other one (ITA.ENG, CZ.EN).
        for name, language in (
            ("Focker In Law 2026 1080p ITA ENG WEB DL x264-GROUP", "Italian"),
            ("Focker In Law 2026 1080p ENG ITA WEB DL x264-GROUP", "Italian"),
            ("Focker In Law 2026 1080p WEB DL ITAENG x264-GROUP", "Italian"),
            ("Focker In Law 2026 1080p WEB DL CZ EN x264-GROUP", "Czech"),
        ):
            with self.subTest(name):
                self.assertEqual(self.warnings(name), [{"kind": "other_audio", "language": language}])

    def test_several_languages_have_no_one_name(self) -> None:
        self.assertEqual(
            self.warnings("Focker In Law 2026 1080p ITA GER WEB DL x264-GROUP"),
            [{"kind": "other_audio", "language": None}],
        )
        self.assertEqual(
            self.warnings("Focker In Law 2026 1080p ITA ENG GER WEB DL x264-GROUP"),
            [{"kind": "other_audio", "language": None}],
        )

    def test_a_subtitle_language_is_not_the_sound(self) -> None:
        for name in (
            "Focker In Law 2026 1080p WEB DL ENG SUB x264-GROUP",
            "Focker In Law 2026 1080p WEB DL ENG SUBS",
            "Focker In Law 2026 1080p WEB DL Sub ITA",
            "Focker In Law 2026 1080p WEB DL ITA SUB",
            "Focker In Law 2026 1080p WEB DL German Subbed",
        ):
            with self.subTest(name):
                self.assertEqual(self.warnings(name), [])

    def test_dual_audio_or_multi_alone_say_several_languages(self) -> None:
        # Things to avoid (2026-12-29): no language to name, but not "nothing" either.
        for name in (
            "Focker In Law 2026 1080p WEB DL Dual Audio x264",
            "Focker In Law 2026 1080p WEB DL DUAL x264",
            "Focker In Law 2026 1080p WEB DL MULTi x264-GROUP",
            "Focker In Law 2026 1080p WEB DL MULTi VOSTFR x264-GROUP",  # French subtitles: no language
        ):
            with self.subTest(name):
                self.assertEqual(self.warnings(name), [{"kind": "several_languages"}])

    def test_multi_with_a_french_mark_names_french(self) -> None:
        for name in (
            "Focker In Law 2026 MULTi VF2 1080p WEB H264-GROUP",
            "Focker In Law 2026 1080p MULTi VFI WEB H264-GROUP",
            "Focker In Law 2026 1080p MULTi VOF WEB H264-GROUP",
            "Focker In Law 2026 1080p MULTi VFF WEB H264-GROUP",
        ):
            with self.subTest(name):
                # other_audio only: never together with several_languages
                self.assertEqual(self.warnings(name), [{"kind": "other_audio", "language": "French"}])

    def test_several_languages_never_comes_with_other_audio(self) -> None:
        self.assertEqual(
            self.warnings("Focker In Law 2026 1080p WEB DL Dual Audio ITA x264-GROUP"),
            [{"kind": "other_audio", "language": "Italian"}],
        )

    def test_several_languages_comes_after_other_audio_and_before_the_rest(self) -> None:
        self.assertEqual(
            self.warnings("Focker In Law 2026 HDCAM MULTi HC x264"),
            [{"kind": "several_languages"}, {"kind": "burned_subtitles"}, {"kind": "cinema_copy"}],
        )

    def test_hindi_and_ukrainian_dubs_name_their_language(self) -> None:
        self.assertEqual(
            self.warnings("Focker In Law 2026 1080p WEB DL Hindi Dubbed x264-GROUP"),
            [{"kind": "other_audio", "language": "Hindi"}],
        )
        self.assertEqual(
            self.warnings("Focker In Law 2026 1080p WEB DL Ukr Dub x264-GROUP"),
            [{"kind": "other_audio", "language": "Ukrainian"}],
        )

    def test_a_mark_that_is_not_one_says_nothing(self) -> None:
        for name in (
            "Focker In Law 2026 1080p WEB DL Multi Subs x264-GROUP",
            "Focker In Law 2026 1080p WEB DL MULTI-SUB x264-GROUP",
            "Focker In Law 2026 1080p WEB DL MultiSub x264-GROUP",
            "Focker In Law 2026 1080p WEB DL x264-MULTi",  # a group
            "Focker In Law 2026 1080p WEB DL x264-DUAL",
        ):
            with self.subTest(name):
                self.assertEqual(self.warnings(name), [])
        self.assertEqual(facts("Dual 2026 1080p WEB DL x264-GROUP", film("Dual"))["warnings"], [])
        self.assertEqual(facts("Multi 2026 1080p WEB DL x264-GROUP", film("Multi"))["warnings"], [])

    def test_every_warning_the_rank_sinks_for_has_one(self) -> None:
        # A release below the clean ones must say why: the recommendation's reason has no word of it.
        for name in (
            "Focker In Law 2026 1080p WEB DL HC x264-GROUP",
            "Focker In Law 2026 1080p WEB DL DUAL x264-GROUP",
            "Focker In Law 2026 1080p WEB DL MULTi VF2 x264-GROUP",
            "Focker In Law 2026 1080p WEB DL Hindi Dubbed x264-GROUP",
            "Focker In Law 2026 1080p WEB DL ITA ENG x264-GROUP",
            "Focker In Law 2026 1080p WEB DL x264-GROUP ENG SUB",
        ):
            with self.subTest(name):
                rank = picking.language_rank(rel(name), FOCKER)
                self.assertEqual(bool(self.warnings(name)), rank > 0)

    def test_dual_audio_with_a_named_language_still_names_it(self) -> None:
        self.assertEqual(
            self.warnings("Focker In Law 2026 1080p WEB DL Dual Audio ITA ENG x264"),
            [{"kind": "other_audio", "language": "Italian"}],
        )

    def test_a_language_in_the_films_own_name_is_not_the_sound(self) -> None:
        request = film("The French Dispatch")
        self.assertEqual(
            facts("The French Dispatch 2021 1080p BluRay x264-GROUP", request)["warnings"], []
        )
        self.assertEqual(
            facts("The French Dispatch 2021 1080p BluRay ITA x264-GROUP", request)["warnings"],
            [{"kind": "other_audio", "language": "Italian"}],
        )

    def test_a_season_pack_says_what_the_name_says(self) -> None:
        self.assertEqual(
            facts("Severance S02 COMPLETE 1080p WEB ITA ENG x264-GROUP", SEASON)["warnings"],
            [{"kind": "other_audio", "language": "Italian"}],
        )
        self.assertEqual(facts("Severance S02 COMPLETE 1080p WEB x264-GROUP", SEASON)["warnings"], [])
        self.assertEqual(facts("Severance S01-S03 1080p WEB x264-GROUP", SEASON)["warnings"], [])

    def test_an_episode_of_a_show_named_for_a_language(self) -> None:
        request = SearchRequest(kind=SearchKind.EPISODE, title="Dutch", year=2020, season=1, episode=1)
        self.assertEqual(facts("Dutch S01E01 1080p WEB x264-GROUP", request)["warnings"], [])

    def test_burned_in_subtitles_by_their_separate_words(self) -> None:
        for word in ("HC", "HARDSUB", "HardSubs", "Hardcoded", "KORSUB", "KorSubs"):
            with self.subTest(word):
                self.assertEqual(
                    self.warnings(f"Focker In Law 2026 1080p WEB DL {word} x264-GROUP"),
                    [{"kind": "burned_subtitles"}],
                )

    def test_burned_in_is_not_ordinary_subtitles(self) -> None:
        for name in (
            "Focker In Law 2026 1080p WEB DL ENG SUB x264-GROUP",
            "Focker In Law 2026 1080p WEB DL Multi Subs x264-GROUP",
            "Focker In Law 2026 1080p WEB DL HCRip x264",  # not the word HC
            "Focker In Law 2026 1080p WEB DL x264-HC",  # a group called HC
            "Focker In Law 2026 1080p WEB DL x264-HARDSUB",
        ):
            with self.subTest(name):
                self.assertEqual(self.warnings(name), [])

    def test_a_films_own_word_is_not_a_warning(self) -> None:
        self.assertEqual(facts("HC 2024 1080p WEB DL x264-GROUP", film("HC"))["warnings"], [])
        self.assertEqual(
            facts("Cam 2018 1080p WEB DL x264-GROUP", film("Cam"))["warnings"], []
        )

    def test_a_cinema_copy_is_picking_s_pre_release(self) -> None:
        for name in (
            "Focker In Law 2026 HDCAM x264",
            "Focker In Law 2026 CAMRip",
            "Focker In Law 2026 HDTS x264",
            "Focker In Law 2026 TELESYNC",
            "Focker In Law 2026 HDTC",
        ):
            with self.subTest(name):
                self.assertEqual(self.warnings(name), [{"kind": "cinema_copy"}])
                self.assertTrue(picking.is_pre_release(rel(name), FOCKER))

    def test_the_warnings_come_in_one_order(self) -> None:
        self.assertEqual(
            self.warnings("Focker In Law 2026 HDCAM HC ITA x264"),
            [
                {"kind": "other_audio", "language": "Italian"},
                {"kind": "burned_subtitles"},
                {"kind": "cinema_copy"},
            ],
        )


class LanguageNamesTests(unittest.TestCase):
    def test_every_language_word_picking_knows_has_a_name(self) -> None:
        for word in picking._OTHER_LANGUAGES:
            with self.subTest(word):
                self.assertIn(word, picking.LANGUAGE_NAMES)

    def test_the_names_only_for_words_picking_knows(self) -> None:
        self.assertEqual(set(picking.LANGUAGE_NAMES) - picking._OTHER_LANGUAGES, set())

    def test_sound_words_agree_with_the_rank(self) -> None:
        for name in (
            "Focker In Law 2026 1080p WEB DL x264",
            "Focker In Law 2026 1080p ITA ENG WEB DL",
            "Focker In Law 2026 1080p ENG WEB DL",
            "Focker In Law 2026 1080p ITA GER WEB DL",
            "Focker In Law 2026 1080p ENG SUB",
        ):
            with self.subTest(name):
                words = picking.sound_words(rel(name), FOCKER)
                other = any(word in picking._OTHER_LANGUAGES for word in words)
                english = any(word in picking._ENGLISH for word in words)
                expected = 0 if not other else (1 if english else 2)
                self.assertEqual(picking.language_rank(rel(name), FOCKER), expected)


class PortugueseBrazilianRankTests(unittest.TestCase):
    """The PT-BR name is a language picking now knows (2026-12-29): English first covers it."""

    def test_a_brazilian_dub_ranks_below_an_english_one(self) -> None:
        self.assertEqual(picking.language_rank(rel("Focker In Law 2026 1080p [PT-BR Dub]"), FOCKER), 2)
        self.assertEqual(picking.language_rank(rel("Focker In Law 2026 1080p WEB DL PTBR"), FOCKER), 2)
        self.assertEqual(picking.language_rank(rel("Focker In Law 2026 1080p WEB DL"), FOCKER), 0)

    def test_br_and_pt_alone_are_still_just_words(self) -> None:
        for name in (
            "Focker In Law 2026 1080p BR Rip x264",
            "Focker In Law 2026 1080p WEB DL Pt 2",
            "Focker In Law 2026 1080p BR Disk",
        ):
            with self.subTest(name):
                self.assertEqual(picking.language_rank(rel(name), FOCKER), 0)


if __name__ == "__main__":
    unittest.main()
