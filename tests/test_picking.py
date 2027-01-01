"""pick_best / rank_releases: fake filters, dead torrents, pack fallback, quality profiles per
kind and the size ranges."""

from __future__ import annotations

import unittest
from typing import Any

from app.models import (
    QualityProfile,
    SearchKind,
    SearchRequest,
    Settings,
    TorrentRelease,
)
from app.services.picking import (
    is_burned_in,
    is_dual_audio,
    is_multi_audio,
    language_rank,
    is_likely_fake,
    is_multi_episode,
    is_pre_release,
    pick_best,
    quality_profile,
    quality_rank,
    rank_releases,
    size_range,
    size_rank,
)

MIB = 1024 * 1024
GIB = 1024 * MIB

EPISODE = SearchRequest(kind=SearchKind.EPISODE, title="Severance", year=2022, season=2, episode=1)
MOVIE = SearchRequest(kind=SearchKind.MOVIE, title="Dune Part Two", year=2024)
DEFAULTS = Settings()  # 1080p, excluded: cam, telesync, hdcam, sample

_counter = iter(range(1, 1_000_000))


def rel(title: str, *, seeders: int = 10, size: int = 2 * GIB, **fields: Any) -> TorrentRelease:
    """A release with its own info hash."""
    return TorrentRelease(
        title=title,
        source=fields.pop("source", "apibay"),
        seeders=seeders,
        size_bytes=size,
        info_hash=f"{next(_counter):040x}",
        **fields,
    )


def titles(releases: list[TorrentRelease]) -> list[str]:
    return [release.title for release in releases]


def best_title(
    releases: list[TorrentRelease],
    request: SearchRequest = EPISODE,
    settings: Settings = DEFAULTS,
) -> str | None:
    best = pick_best(releases, request, settings)
    return best.title if best else None


class FakeWordTests(unittest.TestCase):
    def test_fake_words_as_extensions_or_words(self) -> None:
        for title in (
            "Severance.S02E01.1080p.WEB.H264.mkv.exe",
            "Severance S02E01 1080p WEB x264 [scr]",
            "Severance.S02E01.1080p.bat",
            "Severance S02E01 1080p Setup.msi",
            "Severance.S02E01.1080p.mp4.lnk",
            "Severance.S02E01.1080p.WEB.zip",
            "Severance S02E01 1080p WEB RAR",
            "Severance S02E01 1080p WEB Passworded",
            "Severance S02E01 1080p WEB (password in txt)",
            "Severance S02E01 1080p WEB Codec Pack Required",
        ):
            with self.subTest(title):
                self.assertTrue(is_likely_fake(rel(title), EPISODE))

    def test_words_inside_words_are_fine(self) -> None:
        for title in (
            "Severance.S02E01.1080p.WEB.H264-RARBG",  # "rarbg" is not "rar"
            "Severance.S02E01.Zipper.1080p.WEB.H264-GRP",
            "Severance.S02E01.1080p.WEB.H264-EXEcutive",
            "Severance.S02E01.1080p.WEB.H264-NTb",
        ):
            with self.subTest(title):
                self.assertFalse(is_likely_fake(rel(title), EPISODE))

    def test_a_fake_word_in_the_title_itself_is_fine(self) -> None:
        password = SearchRequest(kind=SearchKind.EPISODE, title="Password", season=1, episode=3)
        self.assertFalse(is_likely_fake(rel("Password.2022.S01E03.1080p.WEB.h264"), password))
        # ...but another fake word still counts.
        self.assertTrue(is_likely_fake(rel("Password.2022.S01E03.1080p.WEB.exe"), password))

    def test_fakes_are_never_picked(self) -> None:
        fake = rel("Severance.S02E01.1080p.WEB.mkv.exe", seeders=5000)
        real = rel("Severance.S02E01.1080p.WEB.H264-NTb", seeders=3)
        self.assertEqual(best_title([fake, real]), real.title)
        self.assertIsNone(best_title([fake]))


class FakeSizeTests(unittest.TestCase):
    def assert_floor(
        self, request: SearchRequest, title: str, too_small_mib: float, fine_mib: float
    ) -> None:
        with self.subTest(title):
            small = rel(title, size=round(too_small_mib * MIB))
            fine = rel(title, size=round(fine_mib * MIB))
            self.assertTrue(is_likely_fake(small, request), f"{too_small_mib} MiB")
            self.assertFalse(is_likely_fake(fine, request), f"{fine_mib} MiB")

    def test_episode_floors(self) -> None:
        self.assert_floor(EPISODE, "Severance S02E01 720p WEB", 99, 101)
        self.assert_floor(EPISODE, "Severance S02E01 1080p WEB", 249, 251)
        self.assert_floor(EPISODE, "Severance S02E01 2160p WEB", 699, 701)
        self.assert_floor(EPISODE, "Severance S02E01 WEB", 79, 81)  # no resolution
        self.assert_floor(EPISODE, "Severance S02E01 480p WEB", 79, 81)  # unknown floor too

    def test_season_requests_use_the_episode_floors(self) -> None:
        season = SearchRequest(kind=SearchKind.SEASON, title="Severance", season=2)
        self.assert_floor(season, "Severance S02 1080p WEB", 249, 251)

    def test_movie_floors(self) -> None:
        self.assert_floor(MOVIE, "Dune Part Two 2024 720p WEB", 399, 401)
        self.assert_floor(MOVIE, "Dune Part Two 2024 1080p WEB", 699, 701)
        self.assert_floor(MOVIE, "Dune Part Two 2024 2160p WEB", 2047, 2049)
        self.assert_floor(MOVIE, "Dune Part Two 2024 WEB", 299, 301)

    def test_hevc_episode_floors(self) -> None:
        self.assert_floor(EPISODE, "Severance S02E01 720p WEB x265-A", 59, 61)
        self.assert_floor(EPISODE, "Severance S02E01 1080p WEB HEVC-A", 119, 121)
        self.assert_floor(EPISODE, "Severance S02E01 2160p WEB H.265-A", 349, 351)
        self.assert_floor(EPISODE, "Severance S02E01 WEB x265-A", 49, 51)  # no resolution
        self.assert_floor(EPISODE, "Severance S02E01 480p WEB x265-A", 49, 51)

    def test_hevc_movie_floors(self) -> None:
        self.assert_floor(MOVIE, "Dune Part Two 2024 720p WEB x265", 249, 251)
        self.assert_floor(MOVIE, "Dune Part Two 2024 1080p WEB HEVC", 399, 401)
        self.assert_floor(MOVIE, "Dune Part Two 2024 2160p WEB H265", 1023, 1025)
        self.assert_floor(MOVIE, "Dune Part Two 2024 WEB x265", 199, 201)

    def test_a_small_1080p_x265_episode_is_picked(self) -> None:
        # The real MeGusta release the x264 floors used to skip.
        request = SearchRequest(
            kind=SearchKind.EPISODE,
            title="Georgie & Mandy's First Marriage",
            season=3,
            episode=1,
        )
        megusta = rel(
            "Georgie and Mandys First Marriage S03E01 1080p HEVC x265-MeGusta",
            seeders=220,
            size=206 * MIB,
        )
        tiny_x264 = rel(
            "Georgie and Mandys First Marriage S03E01 1080p WEB H264-FAKE",
            seeders=900,
            size=206 * MIB,
        )
        self.assertFalse(is_likely_fake(megusta, request))
        self.assertTrue(is_likely_fake(tiny_x264, request))
        self.assertEqual(best_title([tiny_x264, megusta], request), megusta.title)

    def test_unknown_size_is_allowed(self) -> None:
        self.assertFalse(is_likely_fake(rel("Severance S02E01 1080p WEB", size=0), EPISODE))
        self.assertFalse(is_likely_fake(rel("Dune Part Two 2024 2160p", size=0), MOVIE))

    def test_unknown_size_ranks_below_a_known_one(self) -> None:
        unknown = rel("Severance S02E01 1080p WEB-A", size=0, seeders=50)
        known = rel("Severance S02E01 1080p WEB-B", size=900 * MIB, seeders=50)
        self.assertEqual(titles(rank_releases([unknown, known], EPISODE, DEFAULTS)), [
            known.title,
            unknown.title,
        ])
        # Seeders still come first, and an unknown size alone is picked.
        busier = rel("Severance S02E01 1080p WEB-C", size=0, seeders=51)
        self.assertEqual(best_title([known, busier]), busier.title)
        self.assertEqual(best_title([unknown]), unknown.title)

    def test_too_small_is_never_picked(self) -> None:
        tiny = rel("Severance S02E01 1080p WEB-A", size=40 * MIB, seeders=900)
        real = rel("Severance S02E01 720p WEB-B", size=600 * MIB, seeders=2)
        self.assertEqual(best_title([tiny, real]), real.title)


class PreReleaseTests(unittest.TestCase):
    NO_KEYWORDS = Settings(excluded_keywords="")  # the filter doesn't depend on them

    def test_pre_release_tags_in_every_spelling(self) -> None:
        for tag in (
            "CAM", "CAMRip", "CAM-Rip", "HDCAM", "HDCAMRip",
            "TS", "HDTS", "HD-TS", "TSRip", "TELESYNC", "PDVD", "PreDVD",
            "TC", "HDTC", "TELECINE",
            "SCR", "DVDScr", "DVD-SCR", "SCREENER", "BDSCR", "WEBSCR",
        ):
            title = f"Dune.Part.Two.2024.1080p.{tag}.x264-GRP"
            with self.subTest(tag):
                self.assertTrue(is_pre_release(rel(title), MOVIE))
                self.assertIsNone(best_title([rel(title)], MOVIE, self.NO_KEYWORDS))

    def test_dvdscr_and_hdts_are_skipped_for_a_web_dl(self) -> None:
        request = SearchRequest(kind=SearchKind.MOVIE, title="Bethlehem Kudumba Unit", year=2026)
        dvdscr = rel(
            "www.5MovieRulz.company - Bethlehem Kudumba Unit (2026) 1080p Telugu DVDScr - x264 "
            "- AAC - 2.8GB.mkv",
            seeders=1447,
            size=2800 * MIB,
        )
        hdts = rel("Bethlehem Kudumba Unit 2026 1080p HDTS x264-GRP", seeders=900)
        web = rel(
            "Bethlehem Kudumba Unit (2026) [1080p] [web] [x264] [YTS]", seeders=91, size=2 * GIB
        )
        ranked = rank_releases([dvdscr, hdts, web], request, self.NO_KEYWORDS)
        self.assertEqual(titles(ranked), [web.title])

    def test_words_that_merely_contain_a_tag_are_fine(self) -> None:
        for title in (
            "Scream.2022.1080p.WEB-DL.DDP5.1.H.264-FLUX",
            "Scrubs.S02E01.1080p.WEB",
            "Camden.S02E01.1080p.WEB",
            "Ghosts.S02E01.1080p.WEB",
            "Severance.S02E01.Description.1080p.WEB",
            "Severance.S02E01.1080p.WEB.H264-TCPGRP",
            "Severance.S02E01.1080p.BluRay.M2TS",
        ):
            with self.subTest(title):
                self.assertFalse(is_pre_release(rel(title), EPISODE))

    def test_a_film_named_after_a_tag(self) -> None:
        cam = SearchRequest(kind=SearchKind.MOVIE, title="Cam", year=2018)
        web = rel("Cam.2018.1080p.NF.WEB-DL.DDP5.1.x264-NTG")
        self.assertFalse(is_pre_release(web, cam))
        self.assertEqual(best_title([web], cam, self.NO_KEYWORDS), web.title)
        self.assertTrue(is_pre_release(rel("Cam.2018.HDTS.x264"), cam))


class SeederTests(unittest.TestCase):
    def test_dead_torrents_are_skipped_when_any_candidate_has_seeders(self) -> None:
        dead = rel("Severance S02E01 1080p WEB-A", seeders=0)
        alive = rel("Severance S02E01 480p WEB-B", seeders=1, size=300 * MIB)
        self.assertEqual(titles(rank_releases([dead, alive], EPISODE, DEFAULTS)), [alive.title])

    def test_all_dead_still_picks(self) -> None:
        a = rel("Severance S02E01 720p WEB-A", seeders=0)
        b = rel("Severance S02E01 1080p WEB-B", seeders=0)
        self.assertEqual(best_title([a, b]), b.title)

    def test_seeders_only_count_among_real_candidates(self) -> None:
        # The fake's seeders don't make the dead real release go away.
        fake = rel("Severance S02E01 1080p WEB.exe", seeders=999)
        dead = rel("Severance S02E01 1080p WEB-A", seeders=0)
        self.assertEqual(best_title([fake, dead]), dead.title)

    def test_more_seeders_first(self) -> None:
        releases = [
            rel("Severance S02E01 1080p WEB-A", seeders=5),
            rel("Severance S02E01 1080p WEB-B", seeders=50),
            rel("Severance S02E01 1080p WEB-C", seeders=20),
        ]
        self.assertEqual(
            titles(rank_releases(releases, EPISODE, DEFAULTS)),
            ["Severance S02E01 1080p WEB-B", "Severance S02E01 1080p WEB-C",
             "Severance S02E01 1080p WEB-A"],
        )


class DualAudioTests(unittest.TestCase):
    def setUp(self) -> None:
        self.settings = Settings()

    def test_dual_ranks_below_single_audio_of_the_same_quality(self) -> None:
        dual = rel("Severance S02E01 1080p AMZN WEB DL DDP5 1 H 264 DUAL BiOMA", seeders=900)
        plain = rel("Severance S02E01 1080p WEB h264-GRACE", seeders=20)
        self.assertEqual(rank_releases([dual, plain], EPISODE, self.settings), [plain, dual])

    def test_a_clean_release_comes_first_whatever_the_quality(self) -> None:
        # Turned round on 2026-12-29 (things-to-avoid contract): the owner's "avoid" outranks quality.
        dual = rel("Severance S02E01 1080p WEB DUAL-GRP", seeders=20)
        low = rel("Severance S02E01 480p WEB-GRP", seeders=900)
        self.assertEqual(pick_best([dual, low], EPISODE, self.settings), low)

    def test_quality_still_comes_first_among_the_avoided(self) -> None:
        dual = rel("Severance S02E01 1080p WEB DUAL-GRP", seeders=20)
        low = rel("Severance S02E01 480p WEB DUAL-GRP", seeders=900)
        self.assertEqual(rank_releases([low, dual], EPISODE, self.settings), [dual, low])

    def test_dual_is_still_picked_when_nothing_else_is_there(self) -> None:
        dual = rel("Severance S02E01 1080p WEB DUAL-GRP", seeders=20)
        self.assertEqual(pick_best([dual], EPISODE, self.settings), dual)

    def test_only_the_whole_word_and_not_the_shows_own_name(self) -> None:
        self.assertFalse(is_dual_audio(rel("Severance S02E01 Dualist 1080p"), EPISODE))
        own = EPISODE.model_copy(update={"title": "Dual Survival"})
        self.assertFalse(is_dual_audio(rel("Dual Survival S02E01 1080p"), own))
        self.assertTrue(is_dual_audio(rel("Severance.S02E01.1080p.DUAL.mkv"), EPISODE))


EBENEZER = SearchRequest(kind=SearchKind.MOVIE, title="Ebenezer", year=2026)
UHD_MOVIES = Settings(quality_movie=QualityProfile.UHD)


class ThingsToAvoidTests(unittest.TestCase):
    """Owner, 2026-12-29: names with "Ukr Dub", "Hindi", "MULTi VF2", "DUAL" and "HC" are things to
    avoid (docs/companion/2026-12-29-things-to-avoid-contract.md): below every release without
    such a sign whatever the quality, still taken when it is all there is."""

    CLEAN = "Ebenezer 2026 1080p WEB h264 Ginnungagap"
    CLEAN_4K = "Ebenezer.2026.2160p.WEB-DL.DDP5.1.H.265-iT"
    HC = "Ebenezer.2026.HC.1080p.WEB-DL.DDP5.1.H.264-DUDU"
    MULTI = "Ebenezer.2026.MULTi.VF2.1080p.WEB.H264-GRP"
    DUAL = "Ebenezer.2026.1080p.WEB-DL.DUAL.DDP5.1.H.264-GRP"
    DUAL_4K = "Ebenezer.2026.2160p.WEB-DL.DUAL.DDP5.1.H.265-GRP"
    UKR = "Ebenezer.2026.1080p.WEB-DL.Ukr.Dub.H.264-GRP"
    HINDI = "Ebenezer.2026.1080p.WEB-DL.Hindi.Dubbed.H.264-GRP"

    def ebenezer(self) -> dict[str, TorrentRelease]:
        return {
            title: rel(title, seeders=seeders, size=size)
            for title, seeders, size in (
                (self.CLEAN, 30, 2 * GIB),
                (self.CLEAN_4K, 40, 8 * GIB),
                (self.HC, 2045, 2 * GIB),
                (self.MULTI, 300, 2 * GIB),
                (self.DUAL, 200, 2 * GIB),
                (self.DUAL_4K, 500, 8 * GIB),
                (self.UKR, 900, 2 * GIB),
                (self.HINDI, 800, 2 * GIB),
            )
        }

    def ranked(self, settings: Settings) -> list[str]:
        found = self.ebenezer()
        # The most-seeded avoided ones first in the list, as the owner's screen had them.
        ordered = [found[t] for t in (self.HC, self.UKR, self.HINDI, self.MULTI, self.DUAL_4K,
                                      self.DUAL, self.CLEAN_4K, self.CLEAN)]
        return titles(rank_releases(ordered, EBENEZER, settings))

    def test_the_owner_s_names_in_1080p(self) -> None:
        self.assertEqual(
            self.ranked(DEFAULTS),
            [self.CLEAN, self.CLEAN_4K,  # clean first, whatever their quality
             self.HC, self.MULTI, self.DUAL, self.DUAL_4K,  # avoided: 1080p before 4K, then seeders
             self.UKR, self.HINDI],  # another language and no English: last
        )

    def test_the_owner_s_names_in_2160p(self) -> None:
        self.assertEqual(
            self.ranked(UHD_MOVIES),
            [self.CLEAN_4K, self.CLEAN,
             self.DUAL_4K, self.HC, self.MULTI, self.DUAL,
             self.UKR, self.HINDI],
        )

    def test_a_4k_dual_no_longer_beats_a_clean_1080p(self) -> None:
        found = self.ebenezer()
        both = [found[self.DUAL_4K], found[self.CLEAN]]
        self.assertEqual(pick_best(both, EBENEZER, UHD_MOVIES), found[self.CLEAN])

    def test_the_best_of_the_avoided_is_still_taken(self) -> None:
        found = self.ebenezer()
        avoided = [found[t] for t in (self.UKR, self.HINDI, self.HC, self.DUAL_4K, self.MULTI)]
        self.assertEqual(pick_best(avoided, EBENEZER, DEFAULTS), found[self.HC])
        only_other_language = [found[self.HINDI], found[self.UKR]]
        self.assertEqual(pick_best(only_other_language, EBENEZER, DEFAULTS), found[self.UKR])
        self.assertEqual(pick_best([found[self.HC]], EBENEZER, DEFAULTS), found[self.HC])

    RANKS = (
        (CLEAN, 0),
        (HC, 1),
        (MULTI, 1),  # French beside the original: not "French only"
        (DUAL, 1),
        (UKR, 2),
        (HINDI, 2),
        ("Ebenezer.2026.1080p.WEB-DL.MULTi.H264-GRP", 1),
        ("Ebenezer.2026.1080p.WEB-DL.Multi.Audio.H264-GRP", 1),
        ("Ebenezer.2026.1080p.WEB-DL.Dual.Audio.H264-GRP", 1),
        ("Ebenezer.2026.MULTi.VF.1080p.WEB", 1),
        ("Ebenezer.2026.MULTi.VFI.1080p.WEB", 1),
        ("Ebenezer.2026.MULTi.VOF.1080p.WEB", 1),
        ("Ebenezer.2026.MULTi.VFF.1080p.WEB", 1),
        ("Ebenezer.2026.MULTi.VOSTFR.1080p.WEB", 1),  # French subtitles beside others
        ("Ebenezer 2026 1080p WEB MULTi VF2 x264-GRP", 1),
        ("Ebenezer.2026.1080p.WEB-DL.ITA.ENG.HC.H264", 1),
        ("Ebenezer.2026.HC.1080p.WEB-DL.Hindi.H264-GRP", 2),  # HC adds nothing to 2
        ("Ebenezer.2026.1080p.WEB-DL.Ukr.Dub.HC.H264-GRP", 2),
        ("Ebenezer.2026.VF2.1080p.WEB", 2),  # French and nothing else
        ("Ebenezer.2026.VFI.1080p.WEB", 2),
        ("Ebenezer.2026.VOF.1080p.WEB", 2),
        ("Ebenezer.2026.VF.1080p.WEB", 2),
    )

    def test_the_rank_of_each_name(self) -> None:
        for title, expected in self.RANKS:
            with self.subTest(title):
                self.assertEqual(language_rank(rel(title), EBENEZER), expected)

    def test_when_the_name_leaves_doubt_there_is_no_mark(self) -> None:
        for title in (
            "Ebenezer.2026.1080p.WEB-DL.Multi.Subs.H264-GRP",
            "Ebenezer.2026.1080p.WEB-DL.MULTI-SUB.H264-GRP",
            "Ebenezer.2026.1080p.WEB-DL.MultiSub.H264-GRP",
            "Ebenezer.2026.1080p.WEB-DL.MULTI-SUB",  # "SUB" would read as the group
            "Ebenezer.2026.1080p.WEB-DL.Multi.Subtitles.H264-GRP",
            "Ebenezer.2026.1080p.WEB-DL.ENG.SUB.H264-GRP",
            "Ebenezer.2026.1080p.WEB-DL.VOSTFR.H264-GRP",  # French subtitles: not sound
            "Ebenezer.2026.1080p.WEB-DL.HCRip.H264-GRP",  # not the word HC
            "Ebenezer.2026.1080p.WEB-DL.Dualist.H264-GRP",
            "Ebenezer.2026.1080p.WEB-DL.Multiverse.H264-GRP",
            "Ebenezer.Multi.2026.1080p.WEB-DL.H264-GRP",  # a word before the year is the title's
            "Ebenezer.Dual.2026.1080p.WEB-DL.H264-GRP",
            "Ebenezer.HC.2026.1080p.WEB-DL.H264-GRP",
        ):
            with self.subTest(title):
                self.assertEqual(language_rank(rel(title), EBENEZER), 0)

    def test_a_release_group_with_the_word_is_not_a_mark(self) -> None:
        for group in ("HC", "DUAL", "MULTi", "HARDSUB"):
            with self.subTest(group):
                title = f"Ebenezer.2026.1080p.WEB-DL.H264-{group}"
                self.assertEqual(language_rank(rel(title), EBENEZER), 0)

    def test_the_films_own_word_is_not_a_mark(self) -> None:
        for name, title in (
            ("Dual", "Dual.2026.1080p.WEB-DL.H264-GRP"),
            ("Dual", "Dual 2026 1080p WEB DL"),
            ("Multi", "Multi.2026.1080p.WEB-DL.H264-GRP"),
            ("HC", "HC.2026.1080p.WEB-DL.H264-GRP"),
            ("Multi Dual HC", "Multi.Dual.HC.2026.1080p.WEB-DL.H264-GRP"),
        ):
            with self.subTest(title):
                own = SearchRequest(kind=SearchKind.MOVIE, title=name, year=2026)
                self.assertEqual(language_rank(rel(title), own), 0)
        # The film's own word again after the year is still its own word: doubt, no mark.
        own = SearchRequest(kind=SearchKind.MOVIE, title="Dual", year=2026)
        self.assertEqual(language_rank(rel("Dual.2026.1080p.WEB-DL.DUAL.H264-GRP"), own), 0)
        hc = SearchRequest(kind=SearchKind.MOVIE, title="HC", year=2026)
        self.assertEqual(language_rank(rel("HC.2026.1080p.WEB-DL.HC.H264-GRP"), hc), 0)
        multi = SearchRequest(kind=SearchKind.MOVIE, title="Multi", year=2026)
        self.assertEqual(language_rank(rel("Multi.2026.1080p.WEB-DL.MULTi.H264-GRP"), multi), 0)

    def test_a_language_in_an_episode_title_is_not_the_sound(self) -> None:
        episode = rel("Severance.S02E01.The.Hindi.Wedding.1080p.WEB-DL.x264-GRP")
        self.assertEqual(language_rank(episode, EPISODE), 0)
        self.assertEqual(language_rank(rel("Severance.S02E01.Ukr.Dub.1080p.WEB"), EPISODE), 2)

    def test_the_words_behind_the_ranks(self) -> None:
        for title, multi, burned in (
            (self.MULTI, True, False),
            (self.HC, False, True),
            (self.DUAL, False, False),
            (self.CLEAN, False, False),
            ("Ebenezer.2026.1080p.WEB-DL.Multi.Subs", False, False),
            ("Ebenezer.2026.1080p.WEB-DL.H264-HC", False, False),
        ):
            with self.subTest(title):
                self.assertEqual(is_multi_audio(rel(title), EBENEZER), multi)
                self.assertEqual(is_burned_in(rel(title), EBENEZER), burned)
        self.assertTrue(is_dual_audio(rel(self.DUAL), EBENEZER))
        # A "DUAL" before the year is the film's own word.
        self.assertFalse(is_dual_audio(rel("Dual.2026.1080p.WEB"), EBENEZER.model_copy(update={"title": "Dual"})))


class EnglishFirstTests(unittest.TestCase):
    """A file that starts in Italian or Czech although English is in it (owner, 2026-12-21): a name
    with another language in its sound ranks below one without, in either order (".ENG.ITA."
    releases started in Italian too)."""

    TWO_LANGUAGES = (  # English is in the file, but another language may play first
        "Star.Trek.Strange.New.Worlds.S03E01.ITA.ENG.1080p.PMTP.WEB-DL.DDP5.1.H.264-MeM",
        "Tulsa.King.S02E01.iTA-ENG.WEBRip.1080p.x264-CYBER",
        "Only.Murders.in.the.Building.S04E01.CZ.EN.1080p.WEB.H264",
        "Show S02E01 1080p WEB iTA ENG AC3 SubS-GRP",
        "Show.S02E01.ITAENG.1080p.WEB",
        "Show.S02E01.1080p.WEB.ITA.ENG.SUB.ITA.ENG",
        "Dune.Part.Two.2024.FRENCH.ENG.1080p.WEB",
        "Show.S02E01.ENG.ITA.1080p.WEB",
    )
    OTHER_ONLY = (  # no English named at all
        "Show.S02E01.ITA.1080p.WEB.h264",
        "Show.S02E01.1080p.WEB.FRENCH.H264",
        "Show.S02E01.GERMAN.DL.1080p.WEB",
        "Show S02E01 CZ Dabing 1080p",
    )
    FINE = (  # English only, or nothing said about the sound
        "Show.S02E01.1080p.WEB.h264-GRP",
        "Show.S02E01.ENG.1080p.WEB",
        "Show.S02E01.1080p.WEB.ENG.SUB.ITA",
        "Show.S02E01.1080p.WEB.Sub.iTA",
        "Show.S02E01.1080p.WEB.SubITA",
        "Show.S02E01.1080p.NORDiC.WEB",
        "Show.S02E01.The.French.Connection.1080p.WEB",
        "La.Casa.de.Papel.S02E01.1080p.WEB",
        "The.Italian.Job.1969.1080p.BluRay.x264",
        "It.2017.1080p.BluRay",
        "Show.S02E01.It.Takes.Two.1080p.WEB",
        "Show.S02E01.1080p.WEB-DL.DDP5.1",
    )

    def test_what_names_another_language(self) -> None:
        for title in self.TWO_LANGUAGES:
            with self.subTest(title):
                self.assertEqual(language_rank(rel(title), EPISODE), 1)
        for title in self.OTHER_ONLY:
            with self.subTest(title):
                self.assertEqual(language_rank(rel(title), EPISODE), 2)
        for title in self.FINE:
            with self.subTest(title):
                self.assertEqual(language_rank(rel(title), EPISODE), 0)

    def test_an_english_release_is_picked_over_one_that_starts_in_italian(self) -> None:
        italian = rel("Severance.S02E01.ITA.ENG.1080p.WEB.x264-MeM", seeders=900)
        english = rel("Severance.S02E01.720p.WEB.x264-GRP", seeders=5)
        only_italian = rel("Severance.S02E01.ITA.1080p.WEB", seeders=900)
        self.assertEqual(
            titles(rank_releases([only_italian, italian, english], EPISODE, DEFAULTS)),
            [english.title, italian.title, only_italian.title],
        )

    def test_the_only_release_is_still_picked(self) -> None:
        only = rel("Severance.S02E01.ITA.ENG.1080p.WEB", seeders=3)
        self.assertEqual(pick_best([only], EPISODE, DEFAULTS), only)

    def test_a_title_that_has_the_language_word_is_not_counted(self) -> None:
        own = SearchRequest(kind=SearchKind.MOVIE, title="The French Dispatch", year=2021)
        self.assertEqual(language_rank(rel("The.French.Dispatch.2021.1080p.BluRay"), own), 0)
        self.assertEqual(language_rank(rel("The French Dispatch 1080p BluRay"), own), 0)


class PackTests(unittest.TestCase):
    def test_multi_episode_titles(self) -> None:
        for title in (
            "Severance.S02E01E02.1080p.WEB",
            "Severance.S02E01-E10.1080p.WEB",
            "Severance S02E01 - E10 1080p",
            "Severance.S02E01-10.1080p.WEB",
            "Severance.S02E01-S02E10.1080p",
            "Severance 2x01-2x02 720p",
        ):
            with self.subTest(title):
                self.assertTrue(is_multi_episode(rel(title)))

    def test_single_episode_titles(self) -> None:
        for title in (
            "Severance.S02E01.1080p.WEB.H264-NTb",
            "Severance.S02E01.720p.WEB",
            "Severance.S02E01.2160p.10bit.HDR.DV",
            "Severance.S02E01.2025.1080p",
            "Severance S02E01 Hello Ms Cobel 1080p ATVP WEB-DL DDP5 1 Atmos H 264-FLUX",
            "Severance.2x01.720p.HDTV.x264",
            "Severance.S02E01.1080p.x265-ELiTE",
        ):
            with self.subTest(title):
                self.assertFalse(is_multi_episode(rel(title)))

    def test_a_single_episode_beats_a_pack(self) -> None:
        pack = rel("Severance.S02E01-E10.1080p.WEB-GRP", seeders=900, size=20 * GIB)
        single = rel("Severance.S02E01.720p.WEB-GRP", seeders=3, size=500 * MIB)
        self.assertEqual(best_title([pack, single]), single.title)

    def test_a_pack_when_no_single_episode_survives(self) -> None:
        pack = rel("Severance.S02E01-E10.1080p.WEB-GRP", seeders=900, size=20 * GIB)
        for singles in (
            [],
            [rel("Severance.S02E01.1080p.WEB.exe")],  # fake
            [rel("Severance.S02E01.1080p.WEB-A", size=10 * MIB)],  # too small
            [rel("Severance.S02E01.1080p.WEB-A", seeders=0)],  # dead while the pack is alive
            [rel("Severance.S02E01.1080p.CAM-A")],  # excluded keyword
        ):
            with self.subTest(singles=titles(singles)):
                self.assertEqual(best_title([*singles, pack]), pack.title)

    def test_a_pack_must_hold_the_episode(self) -> None:
        other = rel("Severance.S02E03-E10.1080p.WEB-GRP", size=20 * GIB)
        whole_season = rel("Severance.S02.1080p.WEB-GRP", size=20 * GIB)
        self.assertIsNone(best_title([other, whole_season]))

    def test_season_requests_take_packs(self) -> None:
        season = SearchRequest(kind=SearchKind.SEASON, title="Severance", season=2)
        pack = rel("Severance.S02.1080p.WEB-GRP", size=20 * GIB)
        self.assertEqual(best_title([pack], season), pack.title)


class QualityTests(unittest.TestCase):
    RELEASES = (
        ("2160p", "Severance S02E01 2160p WEB H265-A"),
        ("1080p", "Severance S02E01 1080p WEB H264-B"),
        ("1080p x265", "Severance S02E01 1080p WEB x265-C"),
        ("720p", "Severance S02E01 720p WEB H264-D"),
        ("720p x265", "Severance S02E01 720p WEB HEVC-E"),
        ("480p", "Severance S02E01 480p WEB H264-F"),
        ("unknown", "Severance S02E01 WEB H264-G"),
    )

    def order(self, profile: QualityProfile, wanted: tuple[str, ...] | None = None) -> list[str]:
        names = dict((title, name) for name, title in self.RELEASES)
        releases = [
            rel(title, seeders=10, size=3 * GIB)
            for name, title in self.RELEASES
            if wanted is None or name in wanted
        ]
        ranked = rank_releases(releases, EPISODE, Settings(quality_tv=profile))
        return [names[release.title] for release in ranked]

    def test_1080p(self) -> None:
        # 1080p, then 720p, then 2160p, then the rest (equal: their order stays).
        self.assertEqual(
            self.order(QualityProfile.FULL_HD),
            ["1080p", "1080p x265", "720p", "720p x265", "2160p", "480p", "unknown"],
        )

    def test_720p(self) -> None:
        self.assertEqual(
            self.order(QualityProfile.HD),
            ["720p", "720p x265", "1080p", "1080p x265", "480p", "2160p", "unknown"],
        )

    def test_2160p(self) -> None:
        self.assertEqual(
            self.order(QualityProfile.UHD),
            ["2160p", "1080p", "1080p x265", "720p", "720p x265", "480p", "unknown"],
        )

    def test_x265(self) -> None:
        # 1080p x265 is best, then the other HEVC releases, then the rest in the 1080p order.
        self.assertEqual(
            self.order(QualityProfile.HEVC),
            ["1080p x265", "720p x265", "2160p", "1080p", "720p", "480p", "unknown"],
        )

    def test_any_has_no_quality_preference(self) -> None:
        releases = [
            rel("Severance S02E01 480p WEB-A", seeders=30, size=300 * MIB),
            rel("Severance S02E01 2160p WEB-B", seeders=10, size=5 * GIB),
            rel("Severance S02E01 1080p WEB-C", seeders=20),
        ]
        ranked = rank_releases(releases, EPISODE, Settings(quality_tv=QualityProfile.ANY))
        self.assertEqual(
            titles(ranked),
            ["Severance S02E01 480p WEB-A", "Severance S02E01 1080p WEB-C",
             "Severance S02E01 2160p WEB-B"],
        )

    def test_quality_beats_seeders(self) -> None:
        exact = rel("Severance S02E01 1080p WEB-A", seeders=2)
        popular = rel("Severance S02E01 720p WEB-B", seeders=2000, size=800 * MIB)
        self.assertEqual(best_title([popular, exact]), exact.title)

    def test_quality_rank_values(self) -> None:
        self.assertEqual(quality_rank(rel("Severance S02E01 1080p"), QualityProfile.FULL_HD), 0)
        self.assertEqual(quality_rank(rel("Severance S02E01 4K"), QualityProfile.UHD), 0)
        self.assertEqual(quality_rank(rel("Severance S02E01 4K"), QualityProfile.ANY), 0)
        self.assertEqual(quality_rank(rel("Severance S02E01 1080p HEVC"), QualityProfile.HEVC), 0)


class KindQualityTests(unittest.TestCase):
    SETTINGS = Settings(quality_tv=QualityProfile.HD, quality_movie=QualityProfile.UHD)

    def test_each_kind_has_its_own_profile(self) -> None:
        self.assertIs(quality_profile(SearchKind.EPISODE, self.SETTINGS), QualityProfile.HD)
        self.assertIs(quality_profile(SearchKind.SEASON, self.SETTINGS), QualityProfile.HD)
        self.assertIs(quality_profile(SearchKind.MOVIE, self.SETTINGS), QualityProfile.UHD)

    def test_episodes_use_the_series_quality(self) -> None:
        hd = rel("Severance S02E01 720p WEB-A", size=900 * MIB)
        uhd = rel("Severance S02E01 2160p WEB-B", size=6 * GIB)
        self.assertEqual(best_title([uhd, hd], EPISODE, self.SETTINGS), hd.title)

    def test_films_use_the_movie_quality(self) -> None:
        hd = rel("Dune Part Two 2024 720p WEB-A", size=2 * GIB)
        uhd = rel("Dune Part Two 2024 2160p WEB-B", size=20 * GIB)
        self.assertEqual(best_title([hd, uhd], MOVIE, self.SETTINGS), uhd.title)


class SizeRangeTests(unittest.TestCase):
    TV = Settings(size_tv_min_gb=2.5, size_tv_max_gb=4)
    FILMS = Settings(size_movie_min_gb=6, size_movie_max_gb=15)

    def test_inside_first_then_unknown_then_the_closest(self) -> None:
        releases = [
            rel("Severance S02E01 1080p WEB-A", seeders=900, size=int(1.5 * GIB)),
            rel("Severance S02E01 1080p WEB-B", seeders=5, size=3 * GIB),
            rel("Severance S02E01 1080p WEB-C", seeders=100, size=6 * GIB),
            rel("Severance S02E01 1080p WEB-D", seeders=50, size=2 * GIB),
            rel("Severance S02E01 1080p WEB-E", seeders=1000, size=0),  # unknown
        ]
        ranked = rank_releases(releases, EPISODE, self.TV)
        self.assertEqual([r.title[-1] for r in ranked], ["B", "E", "D", "A", "C"])

    def test_inside_the_range_the_usual_order_decides(self) -> None:
        settings = Settings(size_tv_min_gb=2, size_tv_max_gb=4, preferred_groups="ntb")
        few = rel("Severance.S02E01.1080p.WEB-FLUX", seeders=5, size=3 * GIB)
        many = rel("Severance.S02E01.1080p.WEB-GRP", seeders=500, size=3 * GIB)
        preferred = rel("Severance.S02E01.1080p.WEB-NTb", seeders=1, size=int(2.5 * GIB))
        outside = rel("Severance.S02E01.1080p.WEB-BIG", seeders=900, size=9 * GIB)
        self.assertEqual(
            titles(rank_releases([outside, few, many, preferred], EPISODE, settings)),
            [preferred.title, many.title, few.title, outside.title],
        )

    def test_quality_comes_before_size(self) -> None:
        fits = rel("Severance S02E01 720p WEB-A", size=3 * GIB)
        right_quality = rel("Severance S02E01 1080p WEB-B", size=8 * GIB)
        self.assertEqual(best_title([fits, right_quality], EPISODE, self.TV), right_quality.title)

    def test_size_never_filters(self) -> None:
        huge = rel("Severance S02E01 1080p WEB-A", size=40 * GIB)
        self.assertEqual(best_title([huge], EPISODE, self.TV), huge.title)
        film = rel("Dune Part Two 2024 1080p WEB-A", size=1 * GIB)
        self.assertEqual(best_title([film], MOVIE, self.FILMS), film.title)

    def test_one_sided_ranges(self) -> None:
        small = rel("Severance S02E01 1080p WEB-A", seeders=900, size=2 * GIB)
        big = rel("Severance S02E01 1080p WEB-B", seeders=5, size=10 * GIB)
        at_least = Settings(size_tv_min_gb=3)
        self.assertEqual(titles(rank_releases([small, big], EPISODE, at_least)),
                         [big.title, small.title])
        at_most = Settings(size_tv_max_gb=3)
        self.assertEqual(titles(rank_releases([big, small], EPISODE, at_most)),
                         [small.title, big.title])

    def test_without_a_range_the_old_order_stays(self) -> None:
        unknown = rel("Severance S02E01 1080p WEB-A", seeders=900, size=0)
        known = rel("Severance S02E01 1080p WEB-B", seeders=5, size=3 * GIB)
        self.assertEqual(best_title([known, unknown]), unknown.title)  # seeders first
        self.assertEqual(size_rank(known, EPISODE, DEFAULTS), (0, 0.0))

    def test_packs_ignore_the_series_range(self) -> None:
        busy = rel("Severance.S02E01-E10.1080p.WEB-A", seeders=900, size=20 * GIB)
        close = rel("Severance.S02E01-E10.1080p.WEB-B", seeders=10, size=5 * GIB)
        self.assertIsNone(size_range(busy, EPISODE, self.TV))
        self.assertEqual(best_title([close, busy], EPISODE, self.TV), busy.title)
        season = SearchRequest(kind=SearchKind.SEASON, title="Severance", season=2)
        packs = [
            rel("Severance.S02.1080p.WEB-A", seeders=10, size=4 * GIB),
            rel("Severance.S02.1080p.WEB-B", seeders=900, size=30 * GIB),
        ]
        self.assertEqual(best_title(packs, season, self.TV), packs[1].title)

    def test_films_use_their_own_range(self) -> None:
        in_range = rel("Dune Part Two 2024 1080p WEB-A", seeders=5, size=10 * GIB)
        busy = rel("Dune Part Two 2024 1080p WEB-B", seeders=900, size=30 * GIB)
        self.assertEqual(best_title([busy, in_range], MOVIE, self.FILMS), in_range.title)
        self.assertEqual(best_title([busy, in_range], MOVIE, self.TV), busy.title)  # TV range
        episode = rel("Severance S02E01 1080p WEB-A", size=30 * GIB)
        self.assertIsNone(size_range(episode, EPISODE, self.FILMS))

    def test_size_rank_values(self) -> None:
        self.assertEqual(size_rank(rel("Severance S02E01 1080p", size=3 * GIB), EPISODE, self.TV),
                         (0, 0.0))
        self.assertEqual(size_rank(rel("Severance S02E01 1080p", size=0), EPISODE, self.TV),
                         (1, 0.0))
        self.assertEqual(size_rank(rel("Severance S02E01 1080p", size=5 * GIB), EPISODE, self.TV),
                         (2, 1.0))
        self.assertEqual(size_rank(rel("Severance S02E01 1080p", size=2 * GIB), EPISODE, self.TV),
                         (2, 0.5))


class PreferredGroupTests(unittest.TestCase):
    def test_preferred_group_beats_seeders_but_not_quality(self) -> None:
        settings = Settings(preferred_groups="ntb")
        plain = rel("Severance.S02E01.1080p.WEB.H264-FLUX", seeders=500)
        preferred = rel("Severance.S02E01.1080p.WEB.H264-NTb", seeders=5)
        preferred_720 = rel("Severance.S02E01.720p.WEB.H264-NTb", seeders=900, size=900 * MIB)
        self.assertEqual(
            titles(rank_releases([plain, preferred_720, preferred], EPISODE, settings)),
            [preferred.title, plain.title, preferred_720.title],
        )


class ShownReleasesOnlyTests(unittest.TestCase):
    def test_irrelevant_and_excluded_releases_are_ignored(self) -> None:
        wrong_episode = rel("Severance.S02E02.1080p.WEB-A", seeders=900)
        other_show = rel("Succession.S02E01.1080p.WEB-B", seeders=900)
        cam = rel("Severance.S02E01.1080p.CAM-C", seeders=900)
        sample = rel("Severance.S02E01.1080p.WEB.Sample-D", seeders=900)
        good = rel("Severance.S02E01.1080p.WEB-E", seeders=1)
        releases = [wrong_episode, other_show, cam, sample, good]
        self.assertEqual(titles(rank_releases(releases, EPISODE, DEFAULTS)), [good.title])

    def test_movies(self) -> None:
        wrong_year = rel("Dune Part Two 2019 1080p BluRay", seeders=900, size=8 * GIB)
        episode = rel("Dune Part Two S01E01 1080p", seeders=900, size=8 * GIB)
        good = rel("Dune.Part.Two.2024.1080p.WEB-DL.DDP5.1.H.264-FLUX", seeders=40, size=8 * GIB)
        tiny = rel("Dune.Part.Two.2024.1080p.WEB-DL-YIFY", seeders=4000, size=600 * MIB)
        self.assertEqual(best_title([wrong_year, episode, tiny, good], MOVIE), good.title)

    def test_nothing(self) -> None:
        self.assertIsNone(best_title([]))
        self.assertIsNone(best_title([rel("Something Else S02E01 1080p")]))


if __name__ == "__main__":
    unittest.main()
