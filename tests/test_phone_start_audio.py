"""`start_audio` in `GET /v1/play/{key}` and `plays` in the tracks answer (docs/companion/2026-12-29-one-question-contract.md,
part 2; owner 2026-12-29 "Yes, play English"). Fake Plex, folders and TMDB: nothing is asked for real."""

from __future__ import annotations

import asyncio
from typing import Any

from app.models import MediaType, Settings
from app.models.plex import PlexVideo
from app.services.original_language import OriginalLanguages
from app.services.phone.play import PhonePlay
from app.services.phone.server import Reply, Request
from app.services.plex import PlexPlayItem
from tests.test_original_language import FakeTmdb
from tests.test_phone_play import FOLDER_FILM, PlayCase, phone, tracks


class StartAudioCase(PlayCase):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        self.tmdb = FakeTmdb()
        self.originals = OriginalLanguages(self.tmdb, limit_s=0.2)
        self.settings = Settings(always_audio="", always_subtitles="off", subtitle_languages=("en", "nl"))
        self.build()
        self.folders.films[FOLDER_FILM.key] = PlexVideo(key="movie:603", file="x", title="The Matrix")

    def build(self, *, with_originals: bool = True) -> None:
        self.page = PhonePlay(
            lambda: self.settings, self.plex, self.folders, self.locate, self.own_file, self.links,
            length_of=self.file_length,
            original_language=self.original_of if with_originals else None,
        )
        self.routes = self.page.routes()

    async def original_of(self, kind: MediaType, tmdb_id: int | None) -> str | None:
        return await self.originals.get(kind, tmdb_id) if tmdb_id is not None else None

    async def tracks_of(self, key: str) -> Reply:
        handler = self.routes[("GET", "/v1/play/{key}/tracks")]
        return await handler(Request("GET", "/v1/play/{key}/tracks", {"key": key}, {}, phone()))

    def plex_film(self, found: Any, key: str = "55") -> None:
        film = PlexVideo(key=key, file="/srv/Heat.mkv", title="Heat", duration_ms=10)
        self.plex.items[key] = PlexPlayItem("movie", film, None, "", 1995, found)


class StartAudioAnswerTests(StartAudioCase):
    async def test_a_korean_film_says_korean_then_english(self) -> None:
        self.tmdb.languages[("movie", 603)] = "ko"
        body = (await self.get("movie:603")).body
        self.assertEqual(body["start_audio"], {"prefer": ["ko", "en"], "fine": ["en", "nl"]})
        self.assertEqual(body["always_audio"], "")  # the person's own rule stays as it is

    async def test_an_english_film_says_english_only(self) -> None:
        self.tmdb.languages[("movie", 603)] = "en"
        self.assertEqual((await self.get("movie:603")).body["start_audio"]["prefer"], ["en"])

    async def test_an_unknown_original_language_says_english_only(self) -> None:
        body = (await self.get("movie:603")).body  # TMDB says nothing
        self.assertEqual(body["start_audio"], {"prefer": ["en"], "fine": ["en", "nl"]})

    async def test_a_tmdb_that_does_not_answer_never_delays_play(self) -> None:
        self.tmdb.hang = True
        loop = asyncio.get_running_loop()
        started = loop.time()
        reply = await self.get("movie:603")
        self.assertEqual(reply.status, 200)
        self.assertLess(loop.time() - started, 2)
        self.assertEqual(reply.body["start_audio"]["prefer"], ["en"])

    async def test_a_tmdb_that_fails_still_plays(self) -> None:
        self.tmdb.fail = True
        reply = await self.get("movie:603")
        self.assertEqual((reply.status, reply.body["start_audio"]["prefer"]), (200, ["en"]))

    async def test_what_was_asked_is_remembered_for_the_next_play(self) -> None:
        self.tmdb.languages[("movie", 603)] = "ko"
        await self.get("movie:603")
        await self.get("movie:603")
        self.assertEqual(self.tmdb.asked, [("movie", 603)])

    async def test_a_plex_video_has_no_tmdb_id_so_english_only(self) -> None:
        self.plex_episode()
        body = (await self.get("plex:123")).body
        self.assertEqual(body["start_audio"]["prefer"], ["en"])
        self.assertEqual(self.tmdb.asked, [])

    async def test_an_episode_asks_about_its_show(self) -> None:
        self.tmdb.languages[("tv", 95396)] = "ko"
        from tests.test_phone_play import SHOW_TMDB, episode

        self.folders.episodes = [episode(f"episode:{SHOW_TMDB}:2:3", 2, 3)]
        body = (await self.get(f"episode:{SHOW_TMDB}:2:3")).body
        self.assertEqual(body["start_audio"]["prefer"], ["ko", "en"])

    async def test_without_a_source_of_languages_nothing_is_said(self) -> None:
        self.build(with_originals=False)  # a PC that doesn't send it: the apps play as before
        self.assertNotIn("start_audio", (await self.get("movie:603")).body)

    async def test_the_log_names_no_title_or_language(self) -> None:
        self.tmdb.languages[("movie", 603)] = "ko"
        with self.assertLogs("app.services.phone.play", "INFO") as logged:
            await self.get("movie:603")
        self.assertNotIn("ko", " ".join(logged.output).replace("Play: a", ""))


class PlaysTests(StartAudioCase):
    async def test_the_title_page_says_english_for_an_italian_first_file_with_english(self) -> None:
        self.plex_film(tracks([("it", True), ("en", False)], []))
        self.assertEqual((await self.tracks_of("plex:55")).body["plays"]["audio"], "en")

    async def test_the_file_with_a_sound_the_person_understands_first_keeps_it(self) -> None:
        self.plex_film(tracks([("nl", True), ("en", False)], []))
        self.assertEqual((await self.tracks_of("plex:55")).body["plays"]["audio"], "nl")

    async def test_a_korean_film_keeps_its_own_sound(self) -> None:
        self.tmdb.languages[("movie", 603)] = "ko"
        self.video_file.write_bytes(b"x" * 10)
        self.plex.more_titles = []
        from app.models.plex import PlexTitle

        self.plex.more_titles = [PlexTitle(kind="movie", key="77", title="The Matrix", tmdb_id=603)]
        self.plex_film(tracks([("ko", True), ("en", False)], [], 10), "77")
        self.assertEqual((await self.tracks_of("movie:603")).body["plays"]["audio"], "ko")

    async def test_the_persons_own_rule_comes_first(self) -> None:
        self.settings = Settings(always_audio="en", always_subtitles="off")
        self.plex_film(tracks([("ko", True), ("en", False)], []))
        self.assertEqual((await self.tracks_of("plex:55")).body["plays"]["audio"], "en")

    async def test_without_a_source_it_is_the_files_default_as_before(self) -> None:
        self.build(with_originals=False)
        self.plex_film(tracks([("it", True), ("en", False)], []))
        self.assertEqual((await self.tracks_of("plex:55")).body["plays"]["audio"], "it")

    async def test_a_tmdb_that_hangs_never_delays_the_tracks_either(self) -> None:
        self.tmdb.hang = True
        self.video_file.write_bytes(b"x" * 10)
        loop = asyncio.get_running_loop()
        started = loop.time()
        reply = await self.tracks_of("movie:603")
        self.assertEqual(reply.status, 200)
        self.assertLess(loop.time() - started, 2)
