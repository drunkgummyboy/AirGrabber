"""What Plex says about playing (app/services/plex.py, for AirGrabber's own player): where a
video was left and how long it is (`film_video` / `show_videos`), its intro and credits markers
(`markers`), the position reported to Plex's timeline (`report`) and the watched mark
(`mark_watched`). A fake Plex Media Server answers through httpx.MockTransport from
tests/fixtures/plex/; nothing reaches the network, the token only ever in its header."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from typing import Any

import httpx

from app.database import Database
from app.models.plex import PlexTitle
from app.services.plex import (
    SCREEN_TIMEOUT,
    PlexClient,
    PlexError,
    PlexService,
    PlexUnreachable,
)
from tests.plex_link import TOKEN, plex_settings

FIXTURES = Path(__file__).parent / "fixtures" / "plex"
SERVER = "https://192-168-1-20.a1b2c3d4e5f6.plex.direct:32400"
CLIENT_ID = "00000000-0000-4000-8000-000000000001"


def fixture(name: str) -> Any:
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


class FakeServer:
    """A Plex Media Server: film 3001 (left at 1:12:40), episode 42 with its markers, The Ark's
    episodes (1001); the timeline and scrobble calls answer 200 with nothing, or `status`."""

    def __init__(self) -> None:
        self.requests: list[httpx.Request] = []
        self.status = 200
        film = fixture("metadata_movie.json")
        film["MediaContainer"]["Metadata"][0].update(viewOffset=4360000, duration=9000000)
        self.pages: dict[str, Any] = {
            "/library/metadata/3001": film,
            "/library/metadata/42": fixture("metadata_episode_markers.json"),
            "/library/metadata/1001/allLeaves": fixture("all_leaves.json"),
        }

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        if request.headers.get("X-Plex-Token") != TOKEN:
            return httpx.Response(401)
        if self.status != 200:
            return httpx.Response(self.status, headers={"Location": "https://elsewhere.example/x"})
        path = request.url.path
        if path in ("/:/timeline", "/:/scrobble", "/actions/removeFromContinueWatching"):
            return httpx.Response(200)
        if path in self.pages:
            return httpx.Response(200, json=self.pages[path])
        return httpx.Response(404)


class PlayingTestCase(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(tmp.cleanup)
        self.db = await Database.open(Path(tmp.name) / "library.db")
        self.addAsyncCleanup(self.db.close)
        self.settings = plex_settings(self.db, plex_client_id=CLIENT_ID, plex_server_uri=SERVER)
        self.server = FakeServer()
        # follow_redirects on the shared client: Plex's requests must still never follow one.
        self.http = httpx.AsyncClient(
            transport=httpx.MockTransport(self.server), follow_redirects=True
        )
        self.addAsyncCleanup(self.http.aclose)
        self.plex = PlexService(
            PlexClient(self.http, client_id=lambda: CLIENT_ID), self.db.plex, self.settings
        )

    def last(self) -> httpx.Request:
        return self.server.requests[-1]

    def assert_token_in_header_only(self, request: httpx.Request) -> None:
        self.assertEqual(request.headers["X-Plex-Token"], TOKEN)
        self.assertNotIn(TOKEN, str(request.url))


class PositionTests(PlayingTestCase):
    async def test_film_video_reads_position_and_length(self) -> None:
        video = await self.plex.film_video("3001")
        assert video is not None
        self.assertEqual(video.view_offset_ms, 4360000)
        self.assertEqual(video.duration_ms, 9000000)
        self.assertIsNone(video.intro)
        self.assertIsNone(video.credits_ms)
        # Asked with its markers: the player needn't ask again (none here).
        self.assertTrue(video.markers_known)
        self.assertEqual(self.last().url.params["includeMarkers"], "1")

    async def test_episodes_without_a_position_start_at_zero(self) -> None:
        videos = await self.plex.show_videos(PlexTitle(kind="show", key="1001", title="The Ark"))
        self.assertTrue(videos)
        self.assertEqual({v.view_offset_ms for v in videos}, {0})


class PlayItemTests(PlayingTestCase):
    """`play_item`: a device's player's video (app/services/phone/play.py)."""

    async def test_a_film_with_its_year(self) -> None:
        found = await self.plex.play_item("3001")
        assert found is not None
        self.assertEqual((found.kind, found.year, found.show_key), ("movie", 2024, None))
        self.assertEqual(found.video.view_offset_ms, 4360000)
        self.assertTrue(found.video.markers_known)
        self.assertEqual(self.last().url.params["includeMarkers"], "1")
        self.assert_token_in_header_only(self.last())

    async def test_an_episode_with_its_show_and_markers(self) -> None:
        found = await self.plex.play_item("42")
        assert found is not None
        self.assertEqual((found.kind, found.show_key, found.show_title), ("show", "1001", "The Ark"))
        self.assertIsNone(found.year)
        self.assertEqual(found.video.intro, (61000, 142000))
        self.assertIsNotNone(found.video.season)

    async def test_the_tracks_of_the_version_that_plays(self) -> None:
        """Plex's stream facts of the chosen version's first part: sound and subtitle languages (base
        codes), what is the default / forced one, the file's size; languages only (docs/companion/
        2026-12-27-tv-people-and-cards-contract.md, section 4)."""
        found = await self.plex.play_item("3001")
        assert found is not None
        tracks = found.tracks
        self.assertEqual(
            [(one.language, one.default) for one in tracks.audio], [("en", True), ("nl", False)]
        )
        self.assertEqual(
            [(one.language, one.forced) for one in tracks.subtitles],
            [("nl", False), ("en", True), ("en", False)],
        )
        self.assertEqual(tracks.size, 61000000000)
        self.assertNotIn("Film", repr(tracks))  # no file name in it

    async def test_a_version_without_stream_facts_has_none(self) -> None:
        found = await self.plex.play_item("42")
        assert found is not None
        self.assertEqual((found.tracks.audio, found.tracks.subtitles), ((), ()))

    async def test_one_the_server_doesnt_have_and_a_bad_key(self) -> None:
        self.assertIsNone(await self.plex.play_item("777"))
        with self.assertRaises(PlexError):
            await self.plex.play_item("12/../x")


class ScreenTests(PlayingTestCase):
    async def test_a_screen_call_gives_up_after_eight_seconds(self) -> None:
        # The calls a person waits on (▶ Play, the picker, the player's markers): 8 s, not 30.
        self.assertEqual(SCREEN_TIMEOUT, httpx.Timeout(8.0, connect=3.0))
        ark = PlexTitle(kind="show", key="1001", title="The Ark")
        await self.plex.film_video("3001")
        await self.plex.show_videos(ark)
        await self.plex.episodes(ark)
        await self.plex.markers("42")
        asked = {
            request.url.path: request.extensions["timeout"] for request in self.server.requests
        }
        for path in ("/library/metadata/3001", "/library/metadata/1001/allLeaves",
                     "/library/metadata/42"):
            self.assertEqual((asked[path]["read"], asked[path]["connect"]), (8.0, 3.0), path)


class MarkerTests(PlayingTestCase):
    async def test_markers_intro_and_credits(self) -> None:
        self.assertEqual(await self.plex.markers("42"), ((61000, 142000), 2550000))
        asked = self.last()
        self.assertEqual(asked.url.path, "/library/metadata/42")
        self.assertEqual(asked.url.params["includeMarkers"], "1")
        self.assert_token_in_header_only(asked)

    async def test_credits_before_half_the_length_are_passed_over(self) -> None:
        # An opening-credits marker (or a wrong one): the countdown would start in the first act.
        item = self.server.pages["/library/metadata/42"]["MediaContainer"]["Metadata"][0]
        early = {"type": "credits", "startTimeOffset": 45000, "endTimeOffset": 90000}
        item["Marker"] = [early, *item["Marker"]]
        self.assertEqual(await self.plex.markers("42"), ((61000, 142000), 2550000))
        item["Marker"] = [early]
        self.assertEqual(await self.plex.markers("42"), (None, None))
        # Without Plex's length a credits start can't be checked: none.
        item["Marker"] = [{"type": "credits", "startTimeOffset": 2550000}]
        del item["duration"]
        self.assertEqual(await self.plex.markers("42"), (None, None))

    async def test_markers_none(self) -> None:
        self.assertEqual(await self.plex.markers("3001"), (None, None))

    async def test_markers_of_an_item_the_server_doesnt_have(self) -> None:
        self.assertEqual(await self.plex.markers("3999"), (None, None))

    async def test_a_key_that_doesnt_read_is_never_asked(self) -> None:
        for call in (
            self.plex.markers("1/../2"),
            self.plex.report("1/../2", "playing", 0, 1),
            self.plex.mark_watched("1/../2"),
        ):
            with self.assertRaises(PlexError):
                await call
        self.assertEqual(self.server.requests, [])


class ReportTests(PlayingTestCase):
    async def test_report_sends_state_and_time(self) -> None:
        await self.plex.report("42", "paused", 120000, 9000000)
        asked = self.last()
        self.assertEqual(asked.method, "GET")
        self.assertEqual(asked.url.path, "/:/timeline")
        params = asked.url.params
        self.assertEqual(params["ratingKey"], "42")
        self.assertEqual(params["key"], "/library/metadata/42")
        self.assertEqual(params["state"], "paused")
        self.assertEqual(params["time"], "120000")
        self.assertEqual(params["duration"], "9000000")
        self.assert_token_in_header_only(asked)

    async def test_a_redirect_is_never_followed(self) -> None:
        self.server.status = 302
        with self.assertRaises(PlexError):
            await self.plex.report("42", "playing", 0, 9000000)
        self.assertEqual(len(self.server.requests), 1)

    async def test_mark_watched(self) -> None:
        await self.plex.mark_watched("42")
        asked = self.last()
        self.assertEqual(asked.url.path, "/:/scrobble")
        self.assertEqual(asked.url.params["key"], "42")
        self.assertEqual(asked.url.params["identifier"], "com.plexapp.plugins.library")
        self.assert_token_in_header_only(asked)

    async def test_remove_from_continue_watching(self) -> None:
        await self.plex.remove_from_continue_watching("42")
        asked = self.last()
        self.assertEqual(asked.method, "PUT")
        self.assertEqual(asked.url.path, "/actions/removeFromContinueWatching")
        self.assertEqual(dict(asked.url.params), {"ratingKey": "42"})
        self.assert_token_in_header_only(asked)
        with self.assertRaises(PlexError):
            await self.plex.remove_from_continue_watching("../42")
        self.server.status = 302
        with self.assertRaises(PlexError):
            await self.plex.remove_from_continue_watching("42")
        self.assertEqual(len(self.server.requests), 2)  # a bad key never asked; no redirect followed

    async def test_report_never_logs_url(self) -> None:
        self.server.status = 500
        with self.assertLogs("app.services.plex", "DEBUG") as logs:
            with self.assertRaises(PlexError) as caught:
                await self.plex.report("42", "stopped", 120000, 9000000)
            with self.assertRaises(PlexError):
                await self.plex.mark_watched("42")
        for line in logs.output + [str(caught.exception)]:
            self.assertNotIn("http", line)
            self.assertNotIn(TOKEN, line)
            self.assertNotIn("plex.direct", line)

    async def test_without_plex_nothing_is_asked(self) -> None:
        await self.settings.update(plex_token="")
        self.assertEqual(await self.plex.markers("42"), (None, None))
        with self.assertRaises(PlexUnreachable):
            await self.plex.report("42", "playing", 0, 9000000)
        with self.assertRaises(PlexUnreachable):
            await self.plex.mark_watched("42")
        self.assertEqual(self.server.requests, [])


class EveryFileTests(PlayingTestCase):
    """`film_files` / `episode_files` (the old-copy lookup, app/services/old_copies.py): every
    version's file with that version's own picture quality."""

    async def test_a_film_with_two_versions_gives_both_files_each_its_own_quality(self) -> None:
        files = await self.plex.film_files("3001")
        self.assertEqual(
            [(file.file.rsplit("/", 1)[-1], file.quality) for file in files],
            [("Dune Part Two (2024).mkv", "4K"), ("Dune Part Two (2024) 1080p.mkv", "1080p")],
        )
        self.assert_token_in_header_only(self.last())

    async def test_a_film_the_server_lacks_has_no_files(self) -> None:
        self.assertEqual(await self.plex.film_files("9999"), [])

    async def test_an_odd_key_is_refused(self) -> None:
        with self.assertRaises(PlexError):
            await self.plex.film_files("../x")

    async def test_a_shows_episode_gives_every_version_of_that_episode_only(self) -> None:
        def episode(key: str, number: int, *versions: tuple[str, str]) -> dict[str, Any]:
            return {
                "ratingKey": key, "type": "episode", "title": f"E{number}", "parentIndex": 2,
                "index": number,
                "Media": [
                    {"videoResolution": quality, "Part": [{"key": "/p", "file": file}]}
                    for quality, file in versions
                ],
            }

        self.server.pages["/library/metadata/1001/allLeaves"] = {"MediaContainer": {"Metadata": [
            episode("1", 3, ("1080", "/tv/Show/Season 02/Show S02E03.mkv")),
            episode("2", 4, ("720", "/tv/Show/Season 02/Show S02E04.mkv"),
                    ("4k", "/uhd/Show/Show S02E04.mkv")),
            episode("3", 5, ("1080", "/tv/Show/Season 02/Show S02E05.mkv")),
        ]}}
        show = PlexTitle(kind="show", key="1001", title="Show")
        files = await self.plex.episode_files(show, 2, (4,))
        self.assertEqual(
            [(file.file, file.quality) for file in files],
            [("/tv/Show/Season 02/Show S02E04.mkv", "720p"), ("/uhd/Show/Show S02E04.mkv", "4K")],
        )

    async def test_a_double_episode_file_is_given_once(self) -> None:
        double = {"ratingKey": "1", "type": "episode", "title": "E", "parentIndex": 1, "index": 1,
                  "Media": [{"videoResolution": "1080", "Part": [{"key": "/p", "file": "/tv/S01E01-E02.mkv"}]}]}
        twin = {**double, "ratingKey": "2", "index": 2}
        self.server.pages["/library/metadata/1001/allLeaves"] = {
            "MediaContainer": {"Metadata": [double, twin]}
        }
        show = PlexTitle(kind="show", key="1001", title="Show")
        files = await self.plex.episode_files(show, 1, (1, 2))
        self.assertEqual([file.file for file in files], ["/tv/S01E01-E02.mkv"])


class LibraryFoldersTests(PlayingTestCase):
    """`library_folders`: where Plex keeps a kind of library, as the server names it (the first place of "Move to …")."""

    async def test_the_folders_of_each_kind(self) -> None:
        self.server.pages["/library/sections"] = fixture("sections.json")
        self.assertEqual(await self.plex.library_folders("show"), ["/volume1/video/TV"])
        self.assertEqual(
            await self.plex.library_folders("movie"), ["/volume1/video/Movies", "/volume1/video/Home"]
        )
        self.assert_token_in_header_only(self.last())

    async def test_nothing_without_a_server(self) -> None:
        self.server.pages["/library/sections"] = fixture("sections.json")
        await self.settings.update(plex_server_uri="")
        self.assertEqual(await self.plex.library_folders("show"), [])


class FilesOfATitleTests(PlayingTestCase):
    """`film_copies` / `episode_copies` ("Move to …", app/services/move_files.py): one read gives
    each film's or episode's Plex key, whether Plex has it watched and every version's file."""

    def episode(self, key: str, number: int, watched: int, *versions: tuple[str, str]) -> dict[str, Any]:
        return {
            "ratingKey": key, "type": "episode", "title": f"E{number}", "parentIndex": 2,
            "index": number, "viewCount": watched,
            "Media": [
                {"videoResolution": quality, "Part": [{"key": "/p", "file": file}]}
                for quality, file in versions
            ],
        }

    async def test_a_film_gives_its_key_its_mark_and_every_version(self) -> None:
        found = await self.plex.film_copies("3001")
        assert found is not None
        self.assertEqual(found.key, "3001")
        self.assertEqual(
            [(copy.file.rsplit("/", 1)[-1], copy.quality) for copy in found.copies],
            [("Dune Part Two (2024).mkv", "4K"), ("Dune Part Two (2024) 1080p.mkv", "1080p")],
        )
        self.assertEqual((found.season, found.episode), (None, None))
        self.assert_token_in_header_only(self.last())

    async def test_a_film_plex_has_watched_says_so(self) -> None:
        self.server.pages["/library/metadata/3001"]["MediaContainer"]["Metadata"][0]["viewCount"] = 2
        found = await self.plex.film_copies("3001")
        assert found is not None
        self.assertTrue(found.watched)

    async def test_a_film_the_server_lacks_is_none_and_an_odd_key_is_refused(self) -> None:
        self.assertIsNone(await self.plex.film_copies("9999"))
        with self.assertRaises(PlexError):
            await self.plex.film_copies("../x")

    async def test_a_shows_episodes_come_in_one_read_each_with_its_versions_and_mark(self) -> None:
        self.server.pages["/library/metadata/1001/allLeaves"] = {"MediaContainer": {"Metadata": [
            self.episode("1", 3, 1, ("1080", "/tv/Show/Season 02/Show S02E03.mkv")),
            self.episode("2", 4, 0, ("720", "/tv/Show/S02E04.mkv"), ("4k", "/uhd/Show/S02E04.mkv")),
        ]}}
        before = len(self.server.requests)
        found = await self.plex.episode_copies(PlexTitle(kind="show", key="1001", title="Show"))
        self.assertEqual(len(self.server.requests) - before, 1)
        self.assertEqual(
            [(one.key, one.season, one.episode, one.watched, [c.quality for c in one.copies]) for one in found],
            [("1", 2, 3, True, ["1080p"]), ("2", 2, 4, False, ["720p", "4K"])],
        )

    async def test_an_episode_without_a_file_is_left_out_and_a_film_is_no_show(self) -> None:
        bare = {"ratingKey": "9", "type": "episode", "title": "E", "parentIndex": 1, "index": 1}
        self.server.pages["/library/metadata/1001/allLeaves"] = {"MediaContainer": {"Metadata": [bare]}}
        self.assertEqual(await self.plex.episode_copies(PlexTitle(kind="show", key="1001", title="S")), [])
        self.assertEqual(await self.plex.episode_copies(PlexTitle(kind="movie", key="1001", title="F")), [])


if __name__ == "__main__":
    unittest.main()
