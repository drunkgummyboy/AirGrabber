"""Stage 4: playing through the server (`/v1/play/{key}`, app/services/phone/play.py), against fake
Plex, folder library and locate, with the real play link server's `make` (never started)."""

from __future__ import annotations

import logging
import tempfile
import unittest
from types import SimpleNamespace
from datetime import UTC, datetime
from pathlib import Path
from collections.abc import Sequence
from typing import Any, cast

from app.models import PairedPhone, Settings
from app.models.plex import PlexTitle, PlexVideo
from app.services.phone.play import PhonePlay
from app.services.phone.play_links import PlayLinks
from app.services.phone.server import Reply, Request
from app.services.playback import Located, PlayOutcome, PlayProblem
from app.services.plex import PlexPlayItem, PlexUnreachable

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

    async def play_item(self, key: str) -> PlexPlayItem | None:
        if self.error is not None:
            raise self.error
        return self.items.get(key)

    async def titles(self) -> list[PlexTitle]:
        return [PLEX_SHOW]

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
        )
        self.routes = self.page.routes()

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
        self.assertEqual(
            [(one["key"], one["code"], one["watched"]) for one in body["episodes"]],
            [("plex:121", "S02E01", True), ("plex:123", "S02E03", False), ("plex:199", "S00E01", False)],
        )
        self.assertEqual(body["index"], 1)
        self.assertEqual(body["progress_to"], "plex")
        title, _video = self.located_for
        self.assertEqual((title.kind, title.key), ("show", "900"))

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
    def __init__(self, outcome: str, folder: Path | None = None) -> None:
        self.outcome = outcome
        self.folder = folder
        self.asked: list[tuple[str, list[str], Any]] = []
        self.quota = SimpleNamespace(reset_at=datetime(2026, 12, 1, 0, 0, tzinfo=UTC))

    async def fetch(self, video: Path, identity: Any, languages: Sequence[str]) -> Any:
        from app.forge.models.subtitles import SubtitleFetch, SubtitleFetchOutcome

        self.asked.append((video.name, list(languages), identity))
        if self.outcome == "saved":
            video.with_name(f"{video.stem}.{languages[0]}.srt").write_text("1")
        return SubtitleFetch(outcome=SubtitleFetchOutcome(self.outcome))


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
