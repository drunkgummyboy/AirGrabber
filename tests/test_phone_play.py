"""Stage 4: playing through the server (`/v1/play/{key}`, app/services/phone/play.py), against fake
Plex, folder library and locate, with the real play link server's `make` (never started)."""

from __future__ import annotations

import logging
import os
import tempfile
import unittest
from types import SimpleNamespace
from datetime import UTC, datetime
from pathlib import Path
from collections.abc import Sequence
from typing import Any, cast
from unittest import mock

from app.models import PairedPhone, Settings
from app.models.plex import PlexTitle, PlexTrack, PlexTracks, PlexVideo
from app.services.phone.play import PhonePlay, subtitle_beside
from app.services.phone.play_links import PlayLinks
from app.services.phone.server import Reply, Request
from app.services.playback import Located, PlayOutcome, PlayProblem
from app.services.playing_now import PlayingNow
from app.services.plex import PlexPlayItem, PlexUnreachable
from tests.forge.core.test_subtitle_shape import srt

NOW = datetime(2026, 11, 29, 13, 0, tzinfo=UTC)
PERSON = 4
HOME = "192.168.1.20"
SHOW_TMDB = 95396


def phone() -> PairedPhone:
    return PairedPhone(
        id="dev1", name="Tablet", token_hash="h", profile_id=PERSON, paired_at=NOW
    )


def episode(key: str, season: int, number: int, **extra: Any) -> PlexVideo:
    return PlexVideo(key=key, file=f"/srv/Severance S{season:02d}E{number:02d}.mkv",
                     season=season, episode=number, title=f"E{number}", **extra)


PLEX_SHOW = PlexTitle(kind="show", key="900", title="Severance", tmdb_id=SHOW_TMDB)
FOLDER_SHOW = PlexTitle(
    kind="show", key=f"folder:show:{SHOW_TMDB}", title="Severance", tmdb_id=SHOW_TMDB
)
FOLDER_FILM = PlexTitle(kind="movie", key="folder:movie:603", title="The Matrix", year=1999,
                        tmdb_id=603)


class FakePlex:
    def __init__(self) -> None:
        self.connected = True
        self.items: dict[str, PlexPlayItem] = {}
        self.shows: dict[str, list[PlexVideo]] = {}
        self.error: Exception | None = None
        self.reports: list[tuple[str, str, int, int]] = []
        self.marked: list[str] = []
        self.markers_of: dict[str, tuple[tuple[int, int] | None, int | None]] = {}
        self.markers_asked: list[str] = []
        self.more_titles: list[PlexTitle] = []  # Plex's films

    async def markers(self, key: str) -> tuple[tuple[int, int] | None, int | None]:
        self.markers_asked.append(key)
        if self.error is not None:
            raise self.error
        return self.markers_of.get(key, (None, None))

    async def play_item(self, key: str) -> PlexPlayItem | None:
        if self.error is not None:
            raise self.error
        return self.items.get(key)

    async def titles(self) -> list[PlexTitle]:
        return [PLEX_SHOW, *self.more_titles]

    async def show_videos(self, show: PlexTitle) -> list[PlexVideo]:
        return list(self.shows.get(show.key, []))

    async def report(self, key: str, state: Any, position_ms: int, duration_ms: int) -> None:
        if self.error is not None:
            raise self.error
        self.reports.append((key, state, position_ms, duration_ms))

    async def mark_watched(self, key: str) -> None:
        self.marked.append(key)


class FakeFolders:
    def __init__(self) -> None:
        self.on = True
        self.films: dict[str, PlexVideo] = {}
        self.episodes: list[PlexVideo] = []
        self.watched: set[str] = set()
        self.reports: list[tuple[str, int, int | None, int]] = []
        self.marked: list[tuple[str, int]] = []

    async def titles(self) -> list[PlexTitle]:
        return [FOLDER_SHOW, FOLDER_FILM]

    async def film_video(self, title: PlexTitle, *, profile_id: int) -> PlexVideo | None:
        return self.films.get(title.key)

    async def show_videos(self, title: PlexTitle, *, profile_id: int) -> list[PlexVideo]:
        return list(self.episodes) if title.key == FOLDER_SHOW.key else []

    async def watched_items(self, *, profile_id: int) -> set[str]:
        return set(self.watched)

    async def report(
        self, video: PlexVideo, position_ms: int, duration_ms: int | None, *, profile_id: int
    ) -> None:
        self.reports.append((video.key, position_ms, duration_ms, profile_id))

    async def mark_watched(self, video: PlexVideo, *, profile_id: int) -> None:
        self.marked.append((video.key, profile_id))


class PlayCase(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.tmp = Path(folder.name)
        self.video_file = self.tmp / "Severance S02E03.mkv"
        self.video_file.write_bytes(b"")
        (self.tmp / "Severance S02E03.nl.srt").write_text("1")
        self.plex = FakePlex()
        self.folders = FakeFolders()
        self.located: Located | PlayOutcome = Located("Severance S02E03", "show", str(self.video_file))
        self.own: Path | str | None = self.video_file
        self.length: int | None = None  # the folder copy's length as ffprobe says it, in ms
        self.measured: list[Path] = []
        self.links = PlayLinks(now=lambda: NOW)
        self.links._port = 58762  # as if listening (it never starts here)
        self.settings = Settings(always_audio="en", always_subtitles="off")
        self.page = PhonePlay(
            lambda: self.settings,
            self.plex,
            self.folders,
            self.locate,
            self.own_file,
            self.links,
            length_of=self.file_length,
        )
        self.routes = self.page.routes()
        self.gone = 0
        self.page.on_file_gone = self.file_gone

    def file_gone(self) -> None:
        self.gone += 1

    async def file_length(self, path: Path) -> int | None:
        self.measured.append(path)
        return self.length

    async def locate(self, title: PlexTitle, video: PlexVideo) -> Located | PlayOutcome:
        self.located_for = (title, video)
        return self.located

    async def own_file(self, item: str) -> Any:
        return self.own

    async def get(self, key: str, *, peer: str = HOME) -> Reply:
        handler = self.routes[("GET", "/v1/play/{key}")]
        return await handler(
            Request("GET", "/v1/play/{key}", {"key": key}, {}, phone(),
                    local_address=HOME, peer_address=peer)
        )

    async def progress(self, key: str, body: dict[str, Any]) -> Reply:
        handler = self.routes[("POST", "/v1/play/{key}/progress")]
        return await handler(
            Request("POST", "/v1/play/{key}/progress", {"key": key}, body, phone())
        )

    def plex_episode(self) -> None:
        video = episode("123", 2, 3, view_offset_ms=754000, duration_ms=3120000,
                        intro=(62000, 121000), credits_ms=3010000, markers_known=True)
        self.plex.items["123"] = PlexPlayItem("show", video, "900", "Severance", None)
        self.plex.shows["900"] = [
            episode("121", 2, 1, watched=True), episode("123", 2, 3), episode("199", 0, 1)
        ]


class PlexTests(PlayCase):
    async def test_an_episode(self) -> None:
        self.plex_episode()
        reply = await self.get("plex:123")
        self.assertEqual(reply.status, 200)
        body = reply.body
        self.assertEqual((body["key"], body["kind"], body["title"]), ("plex:123", "episode", "Severance"))
        self.assertEqual((body["season"], body["episode"], body["name"]), (2, 3, "E3"))
        self.assertEqual((body["position_ms"], body["duration_ms"]), (754000, 3120000))
        self.assertEqual((body["intro"], body["credits_ms"]), ([62000, 121000], 3010000))
        self.assertEqual((body["always_audio"], body["always_subtitles"]), ("en", "off"))
        self.assertIsNone(body["source"]["path"])  # not asked over loopback
        self.assertTrue(body["source"]["url"].startswith(f"http://{HOME}:58762/p/"))
        self.assertTrue(body["source"]["url"].endswith("/video.mkv"))
        (subtitle,) = body["subtitles"]
        self.assertEqual((subtitle["id"], subtitle["language"]), ("0", "nl"))
        self.assertEqual(subtitle["label"], "Dutch")
        self.assertIs(subtitle["forced"], False)
        self.assertEqual(
            [(one["key"], one["code"], one["watched"]) for one in body["episodes"]],
            [("plex:121", "S02E01", True), ("plex:123", "S02E03", False), ("plex:199", "S00E01", False)],
        )
        self.assertEqual(body["index"], 1)
        self.assertEqual(body["progress_to"], "plex")
        title, _video = self.located_for
        self.assertEqual((title.kind, title.key), ("show", "900"))

    async def test_each_subtitle_says_whether_it_is_a_forced_one(self) -> None:
        """"Film.nl.forced.srt" is only for foreign speech: a device choosing the Dutch subtitles
        must be able to tell it from "Film.nl.srt" (it sorts first by name)."""
        (self.tmp / "Severance S02E03.nl.forced.srt").write_text("1")
        (self.tmp / "Severance S02E03.en.FORCED.vtt").write_text("1")
        self.plex_episode()
        body = (await self.get("plex:123")).body
        self.assertEqual(
            sorted((one["language"], one["forced"]) for one in body["subtitles"]),
            [("en", True), ("nl", False), ("nl", True)],
        )
        by_name = {one["id"]: one for one in body["subtitles"]}
        self.assertEqual(len(by_name), 3)  # ids and urls unchanged: one per file
        for one in body["subtitles"]:
            self.assertIs(type(one["forced"]), bool)

    async def test_over_loopback_the_path_too(self) -> None:
        self.plex_episode()
        body = (await self.get("plex:123", peer="127.0.0.1")).body
        self.assertEqual(body["source"]["path"], str(self.video_file))

    async def test_over_loopback_the_link_names_this_pcs_home_address(self) -> None:
        self.plex_episode()
        page = PhonePlay(
            lambda: self.settings, self.plex, self.folders, self.locate, self.own_file,
            self.links, addresses=lambda: ["10.0.0.7", HOME],
        )
        handler = page.routes()[("GET", "/v1/play/{key}")]

        async def ask(query: dict[str, str]) -> dict[str, Any]:
            reply = await handler(
                Request("GET", "/v1/play/{key}", {"key": "plex:123", **query}, {}, phone(),
                        local_address="127.0.0.1", peer_address="127.0.0.1")
            )
            return reply.body

        body = await ask({})
        self.assertTrue(body["source"]["url"].startswith("http://10.0.0.7:58762/p/"))
        self.assertEqual(body["source"]["path"], str(self.video_file))  # its own player's path
        body = await ask({"tv_address": HOME[:-1] + "9"})  # the TV's network: this one's
        self.assertTrue(body["source"]["url"].startswith(f"http://{HOME}:58762/p/"))
        self.assertTrue(body["subtitles"][0]["url"].startswith(f"http://{HOME}:58762/p/"))

    async def test_a_film_with_its_year_and_no_episodes(self) -> None:
        film = PlexVideo(key="55", file="/srv/Heat.mkv", title="Heat", duration_ms=10)
        self.plex.items["55"] = PlexPlayItem("movie", film, None, "", 1995)
        body = (await self.get("plex:55")).body
        self.assertEqual((body["kind"], body["title"], body["year"]), ("movie", "Heat", 1995))
        self.assertEqual((body["episodes"], body["index"], body["season"]), ([], None, None))

    async def test_watched_starts_at_the_beginning(self) -> None:
        self.plex_episode()
        item = self.plex.items["123"]
        video = item.video.model_copy(update={"watched": True})
        self.plex.items["123"] = item._replace(video=video)
        self.assertEqual((await self.get("plex:123")).body["position_ms"], 0)

    async def test_errors(self) -> None:
        self.assertEqual((await self.get("plex:12a")).status, 400)
        self.assertEqual((await self.get("nonsense")).status, 400)
        self.assertEqual((await self.get("plex:404")).status, 404)
        self.plex_episode()
        self.located = PlayOutcome("Severance S02E03", "show", problem=PlayProblem.TIMED_OUT)
        self.assertEqual((await self.get("plex:123")).body["error"], "folder_timeout")
        self.located = PlayOutcome("Severance S02E03", "show", problem=PlayProblem.NOT_FOUND)
        self.assertEqual((await self.get("plex:123")).body["error"], "no_longer_there")
        self.plex.error = PlexUnreachable("away")
        reply = await self.get("plex:123")
        self.assertEqual((reply.status, reply.body["error"]), (502, "plex_unreachable"))
        self.plex.connected = False
        self.assertEqual((await self.get("plex:123")).status, 409)

    async def test_without_the_link_server_only_loopback_gets_a_source(self) -> None:
        self.plex_episode()
        self.links._port = None
        self.assertEqual((await self.get("plex:123")).status, 404)
        body = (await self.get("plex:123", peer="::1")).body
        self.assertEqual(body["source"], {"path": str(self.video_file), "url": None})

    async def test_logs_never_hold_a_path_or_a_title(self) -> None:
        self.plex_episode()
        with self.assertLogs("app.services.phone.play", logging.INFO) as logs:
            await self.get("plex:123")
        text = "\n".join(logs.output)
        for secret in ("Severance", str(self.tmp), "/p/"):
            self.assertNotIn(secret, text)


class FolderTests(PlayCase):
    async def test_an_episode_merged_with_plexs(self) -> None:
        mine = episode(f"episode:{SHOW_TMDB}:2:3", 2, 3, view_offset_ms=5000)
        self.folders.episodes = [mine]
        self.plex.shows["900"] = [episode("121", 2, 1), episode("123", 2, 3)]
        self.folders.watched = {f"episode:{SHOW_TMDB}:2:1"}
        body = (await self.get(f"episode:{SHOW_TMDB}:02:3")).body
        self.assertEqual(body["key"], f"episode:{SHOW_TMDB}:2:3")
        self.assertEqual(body["progress_to"], "folders")
        self.assertEqual(body["position_ms"], 5000)
        self.assertEqual(
            [(one["key"], one["watched"]) for one in body["episodes"]],
            [("plex:121", True), (f"episode:{SHOW_TMDB}:2:3", False)],  # the folder copy wins
        )
        self.assertEqual(body["index"], 1)
        self.assertIsNone(body["intro"])

    async def test_a_film(self) -> None:
        self.folders.films[FOLDER_FILM.key] = PlexVideo(key="movie:603", file="x", title="The Matrix")
        body = (await self.get("movie:603")).body
        self.assertEqual((body["kind"], body["title"], body["year"]), ("movie", "The Matrix", 1999))

    async def test_a_share_asleep_and_a_file_gone(self) -> None:
        self.folders.films[FOLDER_FILM.key] = PlexVideo(key="movie:603", file="x")
        self.own = "timed_out"
        self.assertEqual((await self.get("movie:603")).status, 504)
        self.own = None
        self.assertEqual((await self.get("movie:603")).status, 404)
        self.assertEqual(self.gone, 1)  # the folders are read again; a share asleep (above) asked for nothing
        self.folders.on = False
        self.own = self.video_file
        self.assertEqual((await self.get("movie:603")).status, 404)


class ProgressTests(PlayCase):
    async def test_plex_timeline_and_watched_once(self) -> None:
        body = {"state": "playing", "position_ms": 1000, "duration_ms": 10000}
        self.assertEqual((await self.progress("plex:123", body)).status, 204)
        late = {"state": "playing", "position_ms": 9500, "duration_ms": 10000}
        await self.progress("plex:123", late)
        await self.progress("plex:123", late)
        self.assertEqual(self.plex.reports[0], ("123", "playing", 1000, 10000))
        self.assertEqual(self.plex.marked, ["123"])  # once

    async def test_watched_said_by_the_host(self) -> None:
        await self.progress("plex:7", {"state": "stopped", "position_ms": 100, "duration_ms": None,
                                       "watched": True})
        self.assertEqual(self.plex.marked, ["7"])

    async def test_plex_away_is_502(self) -> None:
        self.plex.error = PlexUnreachable("away")
        reply = await self.progress("plex:7", {"state": "paused", "position_ms": 1, "duration_ms": 2})
        self.assertEqual((reply.status, reply.body["error"]), (502, "plex_unreachable"))

    async def test_a_folder_video_for_the_devices_person(self) -> None:
        await self.progress("movie:0603", {"state": "playing", "position_ms": 60000, "duration_ms": 100000})
        self.assertEqual(self.folders.reports, [("movie:603", 60000, 100000, PERSON)])
        await self.progress("movie:603", {"state": "stopped", "position_ms": 1, "duration_ms": None,
                                          "watched": True})
        self.assertEqual(self.folders.marked, [("movie:603", PERSON)])

    async def test_bad_bodies(self) -> None:
        for key, body in (
            ("plex:7", {"state": "flying", "position_ms": 1, "duration_ms": 2}),
            ("plex:7", {"state": "playing", "position_ms": -1, "duration_ms": 2}),
            ("plex:7", {"state": "playing", "position_ms": True, "duration_ms": 2}),
            ("plex:7", {"state": "playing", "position_ms": 1, "duration_ms": 2, "watched": "y"}),
            ("plex:x", {"state": "playing", "position_ms": 1, "duration_ms": 2}),
            ("film", {"state": "playing", "position_ms": 1, "duration_ms": 2}),
        ):
            with self.subTest(key=key, body=body):
                self.assertEqual((await self.progress(key, body)).status, 400)
        self.assertEqual(self.plex.reports, [])


class FakeFinder:
    can_find_other = True  # MediaForge's ForgeSubtitles says so (`GET /v1/play/{key}`'s `other_subtitles`)
    available = True

    def __init__(self, outcome: str, folder: Path | None = None) -> None:
        self.outcome = outcome
        self.folder = folder
        self.asked: list[tuple[str, list[str], Any]] = []
        self.full: list[bool] = []  # whether each try wanted a full (not a forced-only) subtitle
        self.other: list[bool] = []  # whether each try asked for another one of a language that is there
        self.quota = SimpleNamespace(reset_at=datetime(2026, 12, 1, 0, 0, tzinfo=UTC))

    async def fetch(
        self,
        video: Path,
        identity: Any,
        languages: Sequence[str],
        *,
        full: bool = False,
        other: bool = False,
    ) -> Any:
        from app.forge.models.subtitles import SubtitleFetch, SubtitleFetchOutcome

        self.asked.append((video.name, list(languages), identity))
        self.full.append(full)
        self.other.append(other)
        if self.outcome == "saved":
            target = video.with_name(f"{video.stem}.{languages[0]}.srt")
            serial = 2
            while other and target.exists():  # the next free place, as MediaForge's
                target = video.with_name(f"{video.stem}.{languages[0]}.{serial}.srt")
                serial += 1
            target.write_text("1")
        return SubtitleFetch(outcome=SubtitleFetchOutcome(self.outcome))


class SubtitleBesideTests(unittest.TestCase):
    """Which file beside a video is "the subtitles in <language>": the plain "<stem>.<lang>.srt",
    else a plain variant, a forced one ("foreign speech only") only when nothing else is there
    (app/ui/media_player.py's `subtitle_file` is the same rule)."""

    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.tmp = Path(folder.name)
        self.video = self.tmp / "Film.mkv"
        self.video.write_bytes(b"")

    def put(self, *names: str) -> None:
        for name in names:
            (self.tmp / name).write_text("1")

    def test_the_plain_file_wins(self) -> None:
        self.put("Film.nl.forced.srt", "Film.nl.sdh.srt", "Film.nl.srt")
        self.assertEqual(subtitle_beside(self.video, "nl"), self.tmp / "Film.nl.srt")

    def test_a_plain_variant_beats_a_forced_one_whatever_the_name_order(self) -> None:
        self.put("Film.nl.forced.srt", "Film.nl.sdh.srt")  # "forced" sorts before "sdh"
        self.assertEqual(subtitle_beside(self.video, "nl"), self.tmp / "Film.nl.sdh.srt")
        (self.tmp / "Film.nl.sdh.srt").unlink()
        self.put("Film.nl.ass")
        self.assertEqual(subtitle_beside(self.video, "nl"), self.tmp / "Film.nl.ass")

    def test_the_first_plain_variant_by_name(self) -> None:
        self.put("Film.nl.sdh.srt", "Film.nl.cc.srt", "Film.nl.FORCED.srt")
        self.assertEqual(subtitle_beside(self.video, "nl"), self.tmp / "Film.nl.cc.srt")

    def test_a_forced_one_only_when_nothing_else_is_there(self) -> None:
        self.put("Film.nl.forced.srt", "Film.en.srt", "Film.nl.txt")
        self.assertEqual(subtitle_beside(self.video, "nl"), self.tmp / "Film.nl.forced.srt")
        self.assertIsNone(subtitle_beside(self.video, "fr"))

    def test_a_language_in_the_middle_of_another_name_is_not_a_match(self) -> None:
        self.put("Film 2.nl.srt", "Film.nld.srt")
        self.assertIsNone(subtitle_beside(self.video, "nl"))

    def test_the_newest_of_a_language_is_the_one(self) -> None:
        """Find other subtitles saves "Film.nl.2.srt" … beside the first: the last one asked for starts next time."""
        self.put("Film.nl.srt", "Film.nl.2.srt", "Film.nl.3.srt", "Film.nl.sdh.srt")
        self.assertEqual(subtitle_beside(self.video, "nl"), self.tmp / "Film.nl.3.srt")
        (self.tmp / "Film.nl.3.srt").unlink()
        self.assertEqual(subtitle_beside(self.video, "nl"), self.tmp / "Film.nl.2.srt")

    def test_a_numbered_one_alone_is_still_the_language(self) -> None:
        self.put("Film.nl.2.srt")
        self.assertEqual(subtitle_beside(self.video, "nl"), self.tmp / "Film.nl.2.srt")

    def test_a_forced_numbered_one_does_not_beat_a_plain_one(self) -> None:
        self.put("Film.nl.srt", "Film.nl.forced.2.srt")
        self.assertEqual(subtitle_beside(self.video, "nl"), self.tmp / "Film.nl.srt")

    def test_a_file_with_only_the_foreign_lines_is_not_the_plain_one(self) -> None:
        """The measured case: 93 lines in 81 minutes beside a Dutch one of 1100; the full English one is the newer."""
        (self.tmp / "Film.en.srt").write_text(srt(93, 81, begins=31 * 60))
        (self.tmp / "Film.nl.srt").write_text(srt(1100, 115))
        self.assertEqual(subtitle_beside(self.video, "nl"), self.tmp / "Film.nl.srt")
        self.assertEqual(subtitle_beside(self.video, "en"), self.tmp / "Film.en.srt")  # nothing else: still choosable
        (self.tmp / "Film.en.2.srt").write_text(srt(1000, 110))
        self.assertEqual(subtitle_beside(self.video, "en"), self.tmp / "Film.en.2.srt")
        (self.tmp / "Film.en.2.srt").unlink()
        (self.tmp / "Film.en.sdh.srt").write_text(srt(1000, 110))
        self.assertEqual(subtitle_beside(self.video, "en"), self.tmp / "Film.en.sdh.srt")


class SubtitleTests(PlayCase):
    async def find(self, language: str = "en", *, peer: str = HOME) -> Reply:
        handler = self.routes[("POST", "/v1/play/{key}/subtitles")]
        return await handler(
            Request("POST", "/v1/play/{key}/subtitles", {"key": "plex:123"}, {"language": language},
                    phone(), local_address=HOME, peer_address=peer)
        )

    def use(self, finder: FakeFinder | None) -> None:
        self.page._subtitles = lambda: cast(Any, finder)
        self.routes = self.page.routes()

    async def test_saved_comes_with_a_link_and_over_loopback_its_path(self) -> None:
        self.plex_episode()
        finder = FakeFinder("saved")
        self.use(finder)
        body = (await self.find("en")).body
        self.assertEqual(body["outcome"], "saved")
        self.assertEqual(body["subtitle"]["language"], "en")
        self.assertTrue(body["subtitle"]["url"].endswith("/sub/0.vtt"))
        self.assertIsNone(body["path"])  # not loopback
        (_, languages, identity), = finder.asked
        self.assertEqual((languages, identity.title, identity.season), (["en"], "Severance", 2))
        body = (await self.find("en", peer="127.0.0.1")).body
        self.assertEqual(body["path"], str(self.tmp / "Severance S02E03.en.srt"))

    async def test_already_there(self) -> None:
        self.plex_episode()
        self.use(FakeFinder("already"))
        body = (await self.find("nl")).body  # Severance S02E03.nl.srt is there
        self.assertEqual((body["outcome"], body["subtitle"]["language"]), ("already", "nl"))
        self.assertIs(body["subtitle"]["forced"], False)

    async def test_a_plain_variant_found_beside_the_video_is_not_forced(self) -> None:
        (self.tmp / "Severance S02E03.fr.forced.srt").write_text("1")
        (self.tmp / "Severance S02E03.fr.sdh.srt").write_text("1")
        self.plex_episode()
        self.use(FakeFinder("already"))
        body = (await self.find("fr", peer="127.0.0.1")).body
        self.assertEqual((body["outcome"], body["subtitle"]["language"]), ("already", "fr"))
        self.assertIs(body["subtitle"]["forced"], False)
        self.assertEqual(body["path"], str(self.tmp / "Severance S02E03.fr.sdh.srt"))

    async def test_find_asks_for_a_full_subtitle_and_never_answers_with_a_forced_one(self) -> None:
        """Only "<stem>.nl.forced.srt" is there: the Find is a call for a full one (`full`), and if
        nothing full came of it the answer is not the forced file again."""
        (self.tmp / "Severance S02E03.nl.srt").unlink()
        (self.tmp / "Severance S02E03.nl.forced.srt").write_text("1")
        self.plex_episode()
        finder = FakeFinder("already")  # what the PC says when it counts the forced file
        self.use(finder)
        body = (await self.find("nl", peer="127.0.0.1")).body
        self.assertEqual(finder.full, [True])
        self.assertEqual((body["outcome"], body["subtitle"], body["path"]), ("not_found", None, None))
        finder = FakeFinder("saved")  # a full one came: that is the answer
        self.use(finder)
        body = (await self.find("nl", peer="127.0.0.1")).body
        self.assertEqual(body["outcome"], "saved")
        self.assertIs(body["subtitle"]["forced"], False)
        self.assertEqual(body["path"], str(self.tmp / "Severance S02E03.nl.srt"))

    async def find_other(self, language: str = "nl", other: object = True, *, peer: str = HOME) -> Reply:
        handler = self.routes[("POST", "/v1/play/{key}/subtitles")]
        return await handler(
            Request("POST", "/v1/play/{key}/subtitles", {"key": "plex:123"},
                    {"language": language, "other": other}, phone(), local_address=HOME, peer_address=peer)
        )

    async def test_other_asks_for_another_and_answers_with_the_new_one(self) -> None:
        self.plex_episode()
        finder = FakeFinder("saved")  # "Severance S02E03.nl.srt" is there
        self.use(finder)
        body = (await self.find_other("nl", peer="127.0.0.1")).body
        self.assertEqual((finder.other, finder.full), ([True], [True]))
        self.assertEqual(body["outcome"], "saved")
        self.assertEqual(body["path"], str(self.tmp / "Severance S02E03.nl.2.srt"))
        self.assertEqual((body["subtitle"]["language"], body["subtitle"]["forced"]), ("nl", False))
        self.assertTrue(body["subtitle"]["url"].endswith("/sub/0.vtt"))

    async def test_without_other_the_finder_is_not_told(self) -> None:
        self.plex_episode()
        finder = FakeFinder("already")
        self.use(finder)
        await self.find("nl")
        await self.find_other("nl", False)
        self.assertEqual(finder.other, [False, False])

    async def test_other_is_true_or_false_only(self) -> None:
        self.plex_episode()
        finder = FakeFinder("saved")
        self.use(finder)
        for bad in ("yes", 1, None, [True]):
            self.assertEqual((await self.find_other("nl", bad)).status, 400, bad)
        self.assertEqual(finder.asked, [])

    async def test_no_more_is_an_answer_of_its_own(self) -> None:
        self.plex_episode()
        self.use(FakeFinder("no_more"))
        body = (await self.find_other("nl")).body
        self.assertEqual((body["outcome"], body["subtitle"], body["path"], body["reset_at"]), ("no_more", None, None, None))

    async def test_the_play_answer_says_when_the_pc_can_find_others(self) -> None:
        self.plex_episode()
        for finder, expected in (
            (FakeFinder("saved"), True),
            (None, False),  # MediaForge isn't running
            (cast(Any, SimpleNamespace()), False),  # a finder from before
        ):
            self.use(finder)
            self.assertIs((await self.get("plex:123")).body["other_subtitles"], expected)
        unconfigured = FakeFinder("saved")
        unconfigured.available = False  # no OpenSubtitles key in this version
        self.use(unconfigured)
        self.assertIs((await self.get("plex:123")).body["other_subtitles"], False)

    async def test_a_find_for_a_full_one_never_answers_with_a_file_that_has_only_the_foreign_lines(self) -> None:
        (self.tmp / "Severance S02E03.nl.srt").write_text(srt(1100, 115))
        (self.tmp / "Severance S02E03.en.srt").write_text(srt(93, 81, begins=31 * 60))
        self.plex_episode()
        self.use(FakeFinder("already"))  # what the PC says when it counts that file
        body = (await self.find("en", peer="127.0.0.1")).body
        self.assertEqual((body["outcome"], body["subtitle"], body["path"]), ("not_found", None, None))

    async def test_the_subtitles_list_marks_what_is_in_the_file_and_puts_the_newest_first(self) -> None:
        (self.tmp / "Severance S02E03.nl.srt").write_text(srt(1100, 115))
        (self.tmp / "Severance S02E03.en.srt").write_text(srt(93, 81, begins=31 * 60))
        (self.tmp / "Severance S02E03.en.2.srt").write_text(srt(1000, 110))
        self.plex_episode()
        made: list[list[Path]] = []
        real = self.links.make

        def spy(path: Path, subtitles: Sequence[Path] = ()) -> Any:
            made.append(list(subtitles))
            return real(path, subtitles)

        self.links.make = spy  # type: ignore[method-assign,assignment]
        body = (await self.get("plex:123")).body
        order = [one.name.removeprefix("Severance S02E03.") for one in made[-1]]
        self.assertEqual(order, ["en.2.srt", "en.srt", "nl.srt"])
        self.assertEqual(
            [(one["id"], one["language"], one["forced"]) for one in body["subtitles"]],
            [("0", "en", False), ("1", "en", True), ("2", "nl", False)],  # an id is its file's place in the link
        )

    async def test_the_subtitles_come_in_one_order_however_the_disk_lists_them(self) -> None:
        for name in ("nl", "en", "en.2"):
            (self.tmp / f"Severance S02E03.{name}.srt").write_text(srt(1000, 110))
        self.plex_episode()
        real = os.listdir
        for turned in (False, True):  # a Linux disk and a share list a folder in any order
            with mock.patch("os.listdir", lambda folder, turned=turned: sorted(real(folder), reverse=turned)):
                body = (await self.get("plex:123")).body
            self.assertEqual([one["language"] for one in body["subtitles"]], ["en", "en", "nl"])

    async def test_the_other_outcomes_are_kinds(self) -> None:
        self.plex_episode()
        for outcome, kind in (("not_found", "not_found"), ("no_video", "no_video"),
                              ("unavailable", "unavailable"), ("problem", "failed")):
            with self.subTest(outcome=outcome):
                self.use(FakeFinder(outcome))
                body = (await self.find("en")).body
                self.assertEqual((body["outcome"], body["subtitle"]), (kind, None))
        self.use(FakeFinder("quota"))
        body = (await self.find("en")).body
        self.assertEqual((body["outcome"], body["reset_at"]), ("quota", "2026-12-01T00:00:00+00:00"))
        self.use(None)
        self.assertEqual((await self.find("en")).body["outcome"], "forge_off")

    async def test_a_language_offered_only(self) -> None:
        self.plex_episode()
        self.use(FakeFinder("saved"))
        self.assertEqual((await self.find("xx")).status, 400)


if __name__ == "__main__":
    unittest.main()


class FileSubtitleTests(PlayCase):
    """The standalone player's file mode (2026-12-01, the hub's (A)): no token, a loopback peer with this
    run's secret, Windows, 10 a minute; the file name's identity; only <stem>.<lang>.srt beside it."""

    SECRET = "s" * 22

    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        self.now = [100.0]
        self.film = self.tmp / "Dune.2021.1080p.WEB.x264-GROUP.mkv"
        self.film.write_bytes(b"")
        self.page = PhonePlay(
            lambda: self.settings, self.plex, self.folders, self.locate, self.own_file, self.links,
            file_secret_ok=lambda secret: secret == self.SECRET,
            windows=lambda: True,
            clock=lambda: self.now[0],
        )
        self.finder: FakeFinder | None = FakeFinder("saved")
        self.page._subtitles = lambda: cast(Any, self.finder)
        self.routes = self.page.file_routes()

    async def ask(self, body: dict[str, Any] | None = None, *, peer: str = "127.0.0.1",
                  secret: str | None = SECRET) -> Reply:
        headers = {"x-airgrabber-file-secret": secret} if secret is not None else {}
        request = Request("POST", "/v1/play/file/subtitles", {}, body or {"path": str(self.film), "language": "en"},
                          None, headers, local_address="127.0.0.1", peer_address=peer)
        return await self.routes[("POST", "/v1/play/file/subtitles")](request)

    async def test_saved_beside_the_file_by_its_name(self) -> None:
        body = (await self.ask()).body
        self.assertEqual((body["outcome"], body["path"]), ("saved", str(self.tmp / "Dune.2021.1080p.WEB.x264-GROUP.en.srt")))
        assert self.finder is not None
        (_, languages, identity), = self.finder.asked
        self.assertEqual(languages, ["en"])
        self.assertEqual(identity.release, self.film.name)  # the file name's identity

    async def test_a_file_with_only_a_forced_subtitle_gets_a_full_one_asked_for(self) -> None:
        (self.tmp / "Dune.2021.1080p.WEB.x264-GROUP.en.forced.srt").write_text("1")
        assert self.finder is not None
        self.finder.outcome = "already"  # what the PC says when it counts the forced file
        body = (await self.ask()).body
        self.assertEqual(self.finder.full, [True])
        self.assertEqual((body["outcome"], body["subtitle"], body["path"]), ("not_found", None, None))
        self.finder.outcome = "saved"
        body = (await self.ask()).body
        self.assertEqual(
            (body["outcome"], body["path"]),
            ("saved", str(self.tmp / "Dune.2021.1080p.WEB.x264-GROUP.en.srt")),
        )

    async def test_other_in_file_mode(self) -> None:
        assert self.finder is not None
        (self.tmp / "Dune.2021.1080p.WEB.x264-GROUP.en.srt").write_text("1")
        body = (await self.ask({"path": str(self.film), "language": "en", "other": True})).body
        self.assertEqual(self.finder.other, [True])
        self.assertEqual(
            (body["outcome"], body["path"]), ("saved", str(self.tmp / "Dune.2021.1080p.WEB.x264-GROUP.en.2.srt"))
        )
        self.assertEqual((await self.ask({"path": str(self.film), "language": "en", "other": "yes"})).status, 400)
        self.assertEqual(len(self.finder.other), 1)
        self.finder.outcome = "no_more"
        body = (await self.ask({"path": str(self.film), "language": "en", "other": True})).body
        self.assertEqual((body["outcome"], body["subtitle"], body["path"]), ("no_more", None, None))

    async def test_only_this_pcs_player_with_the_secret(self) -> None:
        for peer, secret in (("192.168.1.9", self.SECRET), ("127.0.0.1", None), ("127.0.0.1", "wrong")):
            reply = await self.ask(peer=peer, secret=secret)
            self.assertEqual((reply.status, reply.body["error"]), (403, "not_local"), (peer, secret))
        assert self.finder is not None
        self.assertEqual(self.finder.asked, [])

    async def test_a_real_video_file_only(self) -> None:
        for body in ({"path": "relative.mkv", "language": "en"}, {"path": str(self.tmp / "notes.txt"), "language": "en"},
                     {"path": str(self.film), "language": "xx"}):
            self.assertEqual((await self.ask(body)).status, 400, body)
        gone = await self.ask({"path": str(self.tmp / "Gone.mkv"), "language": "en"})
        self.assertEqual(gone.status, 404)

    async def test_ten_a_minute_and_mediaforge_off(self) -> None:
        self.finder = FakeFinder("not_found")
        for _ in range(10):
            self.assertEqual((await self.ask()).status, 200)
        self.assertEqual((await self.ask()).status, 429)
        self.now[0] += 61
        self.finder = None
        reply = await self.ask()
        self.assertEqual((reply.status, reply.body["error"]), (409, "failed"))

    async def test_the_log_never_names_the_file(self) -> None:
        with self.assertLogs("app.services.phone.play", "INFO") as logs:
            await self.ask()
        self.assertNotIn("Dune", " ".join(logs.output))


class TwinMarkersTests(PlayCase):
    """S5 (docs/companion/2026-12-26-tv-episodes-contract.md): a folder episode's intro and credits come
    from its Plex twin (same show, season and episode) when the two copies are the same length to
    within MARKER_MARGIN_MS, else there are none."""

    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        self.folders.episodes = [episode(f"episode:{SHOW_TMDB}:2:3", 2, 3, view_offset_ms=5000)]
        self.plex.shows["900"] = [
            episode("121", 2, 1), episode("123", 2, 3, duration_ms=3_120_000)
        ]
        self.plex.markers_of["123"] = ((62_000, 121_000), 3_010_000)
        self.length = 3_120_000

    async def play(self) -> dict[str, Any]:
        reply = await self.get(f"episode:{SHOW_TMDB}:2:3")
        self.assertEqual(reply.status, 200, reply.body)
        body: dict[str, Any] = reply.body
        return body

    async def test_the_same_length_takes_plexs_times(self) -> None:
        body = await self.play()
        self.assertEqual((body["intro"], body["credits_ms"]), ([62_000, 121_000], 3_010_000))
        self.assertEqual(self.plex.markers_asked, ["123"])
        self.assertEqual(self.measured, [self.video_file])  # the file it plays

    async def test_the_margin_is_two_seconds(self) -> None:
        self.length = 3_122_000  # exactly two seconds longer
        self.assertEqual((await self.play())["intro"], [62_000, 121_000])
        self.length = 3_118_000  # exactly two seconds shorter
        self.assertEqual((await self.play())["intro"], [62_000, 121_000])
        self.length = 3_122_001
        body = await self.play()
        self.assertEqual((body["intro"], body["credits_ms"]), (None, None))

    async def test_a_different_cut_gets_none_and_plex_is_not_even_asked(self) -> None:
        self.length = 3_240_000  # two minutes longer: an ad break, another release
        body = await self.play()
        self.assertEqual((body["intro"], body["credits_ms"]), (None, None))
        self.assertEqual(self.plex.markers_asked, [])

    async def test_a_length_that_is_not_known_gets_none(self) -> None:
        self.length = None  # ffprobe couldn't say
        self.assertIsNone((await self.play())["intro"])
        self.length = 3_120_000
        self.plex.shows["900"] = [episode("123", 2, 3, duration_ms=0)]  # Plex neither
        self.assertIsNone((await self.play())["intro"])
        self.assertEqual(self.plex.markers_asked, [])

    async def test_without_a_twin_or_with_plex_away_there_are_none(self) -> None:
        self.plex.shows["900"] = [episode("121", 2, 1, duration_ms=3_120_000)]  # not this episode
        self.assertIsNone((await self.play())["intro"])
        self.plex.shows["900"] = [episode("123", 2, 3, duration_ms=3_120_000)]
        self.plex.connected = False
        self.assertIsNone((await self.play())["intro"])
        self.plex.connected = True
        self.plex.markers_of["123"] = (None, None)  # Plex has none of its own
        body = await self.play()
        self.assertEqual((body["intro"], body["credits_ms"]), (None, None))

    async def test_only_a_credits_time_is_taken_as_it_is(self) -> None:
        self.plex.markers_of["123"] = (None, 3_010_000)
        body = await self.play()
        self.assertEqual((body["intro"], body["credits_ms"]), (None, 3_010_000))

    async def test_a_markers_call_that_fails_leaves_the_play_answer_whole(self) -> None:
        async def broken(key: str) -> Any:
            raise PlexUnreachable("away")

        self.plex.markers = broken  # type: ignore[method-assign]
        body = await self.play()
        self.assertEqual((body["intro"], body["credits_ms"], body["position_ms"]), (None, None, 5000))

    async def test_a_film_or_a_plex_episode_is_left_alone(self) -> None:
        self.folders.films[FOLDER_FILM.key] = PlexVideo(key="movie:603", file="x", title="The Matrix")
        await self.get("movie:603")
        self.plex_episode()
        await self.get("plex:123")
        self.assertEqual(self.plex.markers_asked, [])
        self.assertEqual(self.measured, [])

    async def test_without_a_measure_there_are_none(self) -> None:
        page = PhonePlay(lambda: self.settings, self.plex, self.folders, self.locate,
                         self.own_file, self.links)
        handler = page.routes()[("GET", "/v1/play/{key}")]
        reply = await handler(Request("GET", "/v1/play/{key}", {"key": f"episode:{SHOW_TMDB}:2:3"}, {},
                                      phone(), local_address=HOME, peer_address=HOME))
        self.assertIsNone(reply.body["intro"])

    async def test_the_log_says_how_it_went_and_names_nothing(self) -> None:
        with self.assertLogs("app.services.phone.play", logging.INFO) as logs:
            await self.play()
            self.length = 3_300_000
            await self.play()
        text = "\n".join(logs.output)
        self.assertIn("Plex's twin's markers", text)
        self.assertNotIn("Severance", text)
        self.assertNotIn(str(self.tmp), text)


def tracks(audio: Sequence[tuple[str, bool]], subtitles: Sequence[tuple[str, bool]],
           size: int | None = None) -> PlexTracks:
    """Plex's stream facts: (language, default) sounds and (language, forced) subtitles."""
    return PlexTracks(
        audio=tuple(PlexTrack(language=lang, default=mark) for lang, mark in audio),
        subtitles=tuple(PlexTrack(language=lang, forced=mark) for lang, mark in subtitles),
        size=size,
    )


def tracks_marked(audio: Sequence[tuple[str, bool]], subtitles: Sequence[tuple[str, bool, bool]]) -> PlexTracks:
    """As `tracks`, with each subtitle's (language, forced, default)."""
    return PlexTracks(
        audio=tuple(PlexTrack(language=lang, default=mark) for lang, mark in audio),
        subtitles=tuple(PlexTrack(language=lang, forced=forced, default=mark) for lang, forced, mark in subtitles),
    )


class TracksTests(PlayCase):
    """Section 4 of docs/companion/2026-12-27-tv-people-and-cards-contract.md: `GET /v1/play/{key}/tracks`,
    what the TV's title page says before Play ("English sound, Dutch subtitles"): languages only, from what the
    PC knows without a slow read (Plex's stream facts, the subtitle files beside the video), never a file read."""

    async def tracks_of(self, key: str) -> Reply:
        handler = self.routes[("GET", "/v1/play/{key}/tracks")]
        return await handler(Request("GET", "/v1/play/{key}/tracks", {"key": key}, {}, phone()))

    def plex_film(self, found: PlexTracks, key: str = "55") -> None:
        film = PlexVideo(key=key, file="/srv/Heat.mkv", title="Heat", duration_ms=10)
        self.plex.items[key] = PlexPlayItem("movie", film, None, "", 1995, found)

    async def test_a_plex_video_says_its_sound_and_subtitles(self) -> None:
        self.plex_film(tracks([("en", True), ("nl", False)], [("nl", False), ("en", True), ("en", False)], 99))
        reply = await self.tracks_of("plex:55")
        self.assertEqual(reply.status, 200, reply.body)
        self.assertEqual(
            reply.body,
            {
                "key": "plex:55",
                "audio": [
                    {"language": "en", "name": "English", "default": True},
                    {"language": "nl", "name": "Dutch", "default": False},
                ],
                "subtitles": [
                    {"language": "nl", "name": "Dutch", "forced": False, "default": False},
                    {"language": "en", "name": "English", "forced": True, "default": False},
                    {"language": "en", "name": "English", "forced": False, "default": False},
                ],
                "subtitles_complete": True,
                "from": "plex",
                "pending": False,
                "plays": {"audio": "en", "subtitles": None},  # Settings: English sound, subtitles off
            },
        )

    async def test_what_plays_follows_the_always_pick_rules_then_the_default(self) -> None:
        self.plex_film(tracks([("nl", True), ("en", False)], [("en", True), ("nl", True), ("nl", False)]))
        for audio, subtitles, plays in (
            ("en", "off", {"audio": "en", "subtitles": None}),
            ("", "", {"audio": "nl", "subtitles": None}),  # no rule: the file's default sound
            ("de", "nl", {"audio": "nl", "subtitles": "nl"}),  # a rule the file can't meet: its default
            ("", "en", {"audio": "nl", "subtitles": "en"}),  # the player takes a forced one of that language too
            ("", "fr", {"audio": "nl", "subtitles": None}),
        ):
            with self.subTest(audio=audio, subtitles=subtitles):
                self.settings = Settings(always_audio=audio, always_subtitles=subtitles)
                self.assertEqual((await self.tracks_of("plex:55")).body["plays"], plays)

    async def test_without_a_rule_the_subtitles_the_file_marks_as_default_are_what_plays(self) -> None:
        self.plex_film(tracks_marked([("en", True)], [("nl", False, False), ("nl", True, True)]))
        self.settings = Settings(always_audio="", always_subtitles="")
        body = (await self.tracks_of("plex:55")).body
        self.assertEqual(body["plays"], {"audio": "en", "subtitles": "nl"})  # a default-marked forced one starts too
        self.assertEqual([one["default"] for one in body["subtitles"]], [False, True])
        self.settings = Settings(always_audio="", always_subtitles="off")
        self.assertEqual((await self.tracks_of("plex:55")).body["plays"]["subtitles"], None)
        self.settings = Settings(always_audio="", always_subtitles="fr")  # no French: the file's own choice stands
        self.assertEqual((await self.tracks_of("plex:55")).body["plays"]["subtitles"], "nl")

    async def test_a_video_without_stream_facts_has_no_sound_to_name(self) -> None:
        self.plex_film(tracks([], []))
        body = (await self.tracks_of("plex:55")).body
        self.assertEqual((body["audio"], body["subtitles"], body["subtitles_complete"]), (None, [], False))
        self.assertEqual(body["plays"], {"audio": None, "subtitles": None})

    async def test_a_plex_video_that_is_gone_or_plex_away(self) -> None:
        self.assertEqual((await self.tracks_of("plex:55")).status, 404)
        self.plex_film(tracks([("en", True)], []))
        self.plex.error = PlexUnreachable("down")
        self.assertEqual((await self.tracks_of("plex:55")).status, 502)
        for bad in ("plex:x", "nonsense", "plex:"):
            self.assertEqual((await self.tracks_of(bad)).status, 400, bad)

    async def test_a_folder_film_whose_file_is_gone_asks_for_a_check_but_a_share_asleep_does_not(self) -> None:
        self.folders.films[FOLDER_FILM.key] = PlexVideo(key="movie:603", file="x", title="The Matrix")
        self.own = "timed_out"
        self.assertEqual((await self.tracks_of("movie:603")).status, 504)
        self.assertEqual(self.gone, 0)
        self.own = None
        self.assertEqual((await self.tracks_of("movie:603")).status, 404)
        self.assertEqual(self.gone, 1)

    async def test_a_folder_film_alone_says_only_the_files_beside_it(self) -> None:
        self.folders.films[FOLDER_FILM.key] = PlexVideo(key="movie:603", file="x", title="The Matrix")
        self.video_file.write_bytes(b"x" * 10)
        (self.tmp / "Severance S02E03.en.forced.srt").write_text("1")
        reply = await self.tracks_of("movie:603")
        self.assertEqual(reply.status, 200, reply.body)
        body = reply.body
        self.assertIsNone(body["audio"])  # embedded tracks need a read of the file: not asked here
        self.assertEqual(
            sorted((one["language"], one["forced"]) for one in body["subtitles"]),
            [("en", True), ("nl", False)],
        )
        self.assertEqual((body["subtitles_complete"], body["from"]), (False, "files"))
        self.assertEqual(body["plays"], {"audio": None, "subtitles": None})

    async def test_a_folder_film_the_same_file_as_plexs_takes_plexs_facts(self) -> None:
        self.folders.films[FOLDER_FILM.key] = PlexVideo(key="movie:603", file="x", title="The Matrix")
        self.video_file.write_bytes(b"x" * 10)
        self.plex.more_titles = [PlexTitle(kind="movie", key="77", title="The Matrix", tmdb_id=603)]
        self.plex_film(tracks([("en", True), ("nl", False)], [("en", False), ("nl", False)], 10), "77")
        body = (await self.tracks_of("movie:603")).body
        self.assertEqual([one["language"] for one in body["audio"]], ["en", "nl"])
        # Plex's subtitles and the file beside the video: each language and mark once
        self.assertEqual(
            sorted((one["language"], one["forced"]) for one in body["subtitles"]),
            [("en", False), ("nl", False)],
        )
        self.assertEqual((body["subtitles_complete"], body["from"]), (True, "plex_copy"))
        self.assertEqual(body["plays"], {"audio": "en", "subtitles": None})

    def with_book(self) -> Any:
        """The page with a TrackBook of its own (a fake read: what ffprobe would say of the file)."""
        from app.services.phone.track_book import TrackBook

        self.read: list[Path] = []
        self.said: dict[str, Any] | None = None

        async def probe(path: Path) -> dict[str, Any] | None:
            self.read.append(path)
            return self.said

        book = TrackBook(probe)
        self.addAsyncCleanup(book.aclose)
        self.page = PhonePlay(
            lambda: self.settings, self.plex, self.folders, self.locate, self.own_file, self.links,
            length_of=self.file_length, track_book=book,
        )
        self.routes = self.page.routes()
        self.folders.films[FOLDER_FILM.key] = PlexVideo(key="movie:603", file="x", title="The Matrix")
        return book

    async def test_a_file_nobody_read_yet_is_asked_for_and_says_so(self) -> None:
        book = self.with_book()
        self.said = {"streams": [
            {"codec_type": "audio", "tags": {"language": "eng"}, "disposition": {"default": 1}},
            {"codec_type": "subtitle", "tags": {"language": "dut"}, "disposition": {}},
        ]}
        first = (await self.tracks_of("movie:603")).body
        self.assertEqual((first["audio"], first["pending"], first["from"]), (None, True, "files"))
        self.assertEqual([one["language"] for one in first["subtitles"]], ["nl"])  # the file beside it
        await book.settle()
        again = (await self.tracks_of("movie:603")).body
        self.assertEqual(
            ([one["language"] for one in again["audio"]], again["pending"], again["from"],
             again["subtitles_complete"]),
            (["en"], False, "file", True),
        )
        self.assertEqual(again["plays"], {"audio": "en", "subtitles": None})
        self.assertEqual(self.read, [self.video_file])  # read once

    async def test_a_file_that_cannot_be_read_stays_unknown_and_the_page_never_waited(self) -> None:
        book = self.with_book()
        self.said = None
        body = (await self.tracks_of("movie:603")).body
        self.assertEqual((body["audio"], body["pending"]), (None, True))
        await book.settle()
        body = (await self.tracks_of("movie:603")).body  # not asked again at once
        self.assertEqual((body["audio"], body["pending"]), (None, False))
        self.assertEqual(len(self.read), 1)

    async def test_plexs_copy_of_the_same_file_needs_no_read(self) -> None:
        self.with_book()
        self.video_file.write_bytes(b"x" * 10)
        self.plex.more_titles = [PlexTitle(kind="movie", key="77", title="The Matrix", tmdb_id=603)]
        self.plex_film(tracks([("en", True)], [], 10), "77")
        body = (await self.tracks_of("movie:603")).body
        self.assertEqual((body["from"], body["pending"]), ("plex_copy", False))
        self.assertEqual(self.read, [])

    async def test_another_file_is_not_plexs(self) -> None:
        """A different size is another release: Plex's tracks are not this file's."""
        self.folders.films[FOLDER_FILM.key] = PlexVideo(key="movie:603", file="x", title="The Matrix")
        self.video_file.write_bytes(b"x" * 11)
        self.plex.more_titles = [PlexTitle(kind="movie", key="77", title="The Matrix", tmdb_id=603)]
        self.plex_film(tracks([("fr", True)], [("fr", False)], 10), "77")
        body = (await self.tracks_of("movie:603")).body
        self.assertEqual((body["audio"], body["from"], body["subtitles_complete"]), (None, "files", False))
        self.assertEqual([one["language"] for one in body["subtitles"]], ["nl"])

    async def test_a_folder_episode_finds_its_plex_twin_by_season_and_number(self) -> None:
        self.folders.episodes = [episode(f"episode:{SHOW_TMDB}:2:3", 2, 3)]
        self.plex.shows["900"] = [episode("121", 2, 1), episode("123", 2, 3)]
        self.video_file.write_bytes(b"x" * 10)
        film = PlexVideo(key="123", file="/srv/x.mkv", season=2, episode=3, title="E3")
        self.plex.items["123"] = PlexPlayItem("show", film, "900", "Severance", None,
                                              tracks([("en", True)], [("nl", False)], 10))
        body = (await self.tracks_of(f"episode:{SHOW_TMDB}:2:3")).body
        self.assertEqual(([one["language"] for one in body["audio"]], body["from"]), (["en"], "plex_copy"))

    async def test_plex_not_answering_leaves_the_files_beside_it(self) -> None:
        self.folders.films[FOLDER_FILM.key] = PlexVideo(key="movie:603", file="x", title="The Matrix")
        self.plex.more_titles = [PlexTitle(kind="movie", key="77", title="The Matrix", tmdb_id=603)]
        self.plex.error = PlexUnreachable("down")
        reply = await self.tracks_of("movie:603")
        self.assertEqual(reply.status, 200)
        self.assertEqual((reply.body["audio"], reply.body["from"]), (None, "files"))

    async def test_a_share_asleep_and_a_file_gone(self) -> None:
        self.folders.films[FOLDER_FILM.key] = PlexVideo(key="movie:603", file="x", title="The Matrix")
        self.own = "timed_out"
        self.assertEqual((await self.tracks_of("movie:603")).status, 504)
        self.own = None
        self.assertEqual((await self.tracks_of("movie:603")).status, 404)

    async def test_the_log_says_kinds_only(self) -> None:
        self.folders.films[FOLDER_FILM.key] = PlexVideo(key="movie:603", file="x", title="The Matrix")
        with self.assertLogs("app.services.phone.play", logging.INFO) as logs:
            await self.tracks_of("movie:603")
        text = "\n".join(logs.output)
        self.assertNotIn("Matrix", text)
        self.assertNotIn(str(self.tmp), text)
        self.assertNotIn("Severance", text)



class PlayingNowTests(PlayCase):
    """What the players tell the page goes to the book of what plays now (Move to … never moves a file
    from under a player)."""

    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        self.book = PlayingNow()
        self.page = PhonePlay(
            lambda: self.settings, self.plex, self.folders, self.locate, self.own_file, self.links,
            length_of=self.file_length, playing=self.book,
        )
        self.routes = self.page.routes()

    async def test_asking_for_a_video_and_reporting_it_say_it_plays(self) -> None:
        self.folders.films[FOLDER_FILM.key] = PlexVideo(key="movie:603", file="x", title="The Matrix")
        self.assertEqual((await self.get("movie:0603")).status, 200)
        self.assertEqual(self.book.keys(), {"movie:603"})  # as the library stores the key
        await self.progress("plex:123", {"state": "playing", "position_ms": 1, "duration_ms": 9})
        self.assertEqual(self.book.keys(), {"movie:603", "plex:123"})

    async def test_stopped_ends_it_and_paused_keeps_it(self) -> None:
        await self.progress("plex:123", {"state": "paused", "position_ms": 1, "duration_ms": 9})
        self.assertTrue(self.book.playing(["plex:123"]))
        await self.progress("plex:123", {"state": "stopped", "position_ms": 1, "duration_ms": 9})
        self.assertFalse(self.book.playing(["plex:123"]))

    async def test_a_folder_videos_progress_counts_under_its_item_key(self) -> None:
        await self.progress(
            f"episode:{SHOW_TMDB}:02:3", {"state": "playing", "position_ms": 5, "duration_ms": 90}
        )
        self.assertEqual(self.book.keys(), {f"episode:{SHOW_TMDB}:2:3"})

    async def test_a_refused_or_unreadable_report_says_nothing(self) -> None:
        self.assertEqual((await self.progress("plex:1", {"state": "dancing", "position_ms": 1})).status, 400)
        self.assertEqual((await self.progress("nonsense", {"state": "playing", "position_ms": 1})).status, 400)
        self.assertEqual(self.book.keys(), frozenset())

    async def test_a_page_without_a_book_still_works(self) -> None:
        page = PhonePlay(lambda: self.settings, self.plex, self.folders, self.locate, self.own_file, self.links)
        handler = page.routes()[("POST", "/v1/play/{key}/progress")]
        reply = await handler(Request("POST", "/v1/play/{key}/progress", {"key": "plex:5"},
                                      {"state": "playing", "position_ms": 1, "duration_ms": 2}, phone()))
        self.assertEqual(reply.status, 204)
