"""Other subtitles for a language that is there (app/forge/core/subtitles.py, `fetch(other=True)`;
contract docs/companion/2026-12-29-other-subtitles-contract.md, parts 1 and 2): the best candidate
not used for this video before is saved beside the old one as "<stem>.<lang>.2.srt" … ".5.srt",
nothing overwritten, a download that is the same text as a file there or has only the foreign lines
isn't saved (the next one is taken, once), the picks are remembered, `no_more` when there are no
others, and the quota running out halfway. A temporary folder and a fake OpenSubtitles."""

from __future__ import annotations

import json
import logging
import tempfile
import unittest
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, cast
from unittest import mock

from app.forge.clients.opensubtitles import OpenSubtitlesClient
from app.forge.core import fsops
from app.forge.core.subtitle_picks import MOST_VIDEOS, SubtitlePicks
from app.forge.core.subtitles import ForgeSubtitles, has_subtitle
from app.forge.models.opensubtitles import OSSearch, candidates
from app.forge.models.subtitles import SubtitleFetchOutcome as Outcome
from tests.forge.core.test_subtitle_shape import srt
from tests.forge.core.test_subtitles import (
    EPISODE,
    NOW,
    VIDEO_SIZE,
    FakeClient,
    FakeSettings,
    candidate,
)


def full(seed: str, lines: int = 1000) -> bytes:
    return srt(lines, 110).replace("Line", f"Line {seed}").encode()


def foreign_only() -> bytes:
    return srt(93, 81, begins=31 * 60).encode()


class Client(FakeClient):
    """A fake OpenSubtitles whose downloads have the text `contents` says (by file id)."""

    def __init__(self) -> None:
        super().__init__()
        self.found = []
        self.contents: dict[int, bytes] = {}

    async def fetch(self, link: str) -> bytes:
        file_id = int(link.rsplit("/", 1)[1])
        return self.contents.get(file_id, f"subtitle {file_id}".encode())


class OtherCase(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        logging.disable(logging.WARNING)
        self.addCleanup(logging.disable, logging.NOTSET)
        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        self.video = self.tmp / "The Ark - S02E01.mkv"
        self.video.write_bytes(b"v" * VIDEO_SIZE)
        self.client = Client()
        self.settings = FakeSettings()
        self.picks = SubtitlePicks(None)
        self.service = ForgeSubtitles(
            cast(OpenSubtitlesClient, self.client), self.settings, picks=self.picks, clock=lambda: NOW
        )

    def put(self, name: str, content: bytes) -> Path:
        path = self.tmp / f"The Ark - S02E01.{name}"
        path.write_bytes(content)
        return path

    def names(self) -> list[str]:
        return sorted(p.name.removeprefix("The Ark - S02E01.") for p in self.tmp.iterdir() if p != self.video)

    async def other(self, *languages: str) -> Any:
        return await self.service.fetch(self.video, EPISODE, languages or ("en",), other=True)

    def text(self, name: str) -> bytes:
        return (self.tmp / f"The Ark - S02E01.{name}").read_bytes()


class OtherTests(OtherCase):
    async def test_another_one_is_saved_beside_the_first(self) -> None:
        first = full("first")
        self.put("en.srt", first)
        self.client.found = [candidate(2, "en", download_count=500), candidate(3, "en", download_count=100)]
        self.client.contents = {2: full("two"), 3: full("three")}
        result = await self.other()
        self.assertEqual((result.outcome, result.saved), (Outcome.SAVED, ("en",)))
        self.assertEqual(self.names(), ["en.2.srt", "en.srt"])
        self.assertEqual(self.text("en.srt"), first)  # never overwritten
        self.assertEqual(self.text("en.2.srt"), full("two"))
        self.assertEqual(self.client.downloads, [2])

    async def test_the_next_ask_takes_one_not_used_before_and_then_there_are_no_more(self) -> None:
        self.put("en.srt", full("first"))
        self.client.found = [candidate(2, "en", download_count=500), candidate(3, "en", download_count=100)]
        self.client.contents = {2: full("two"), 3: full("three")}
        await self.other()
        again = await self.other()
        self.assertEqual((again.outcome, again.saved), (Outcome.SAVED, ("en",)))
        self.assertEqual(self.names(), ["en.2.srt", "en.3.srt", "en.srt"])
        self.assertEqual(self.text("en.3.srt"), full("three"))
        self.assertEqual(self.client.downloads, [2, 3])
        last = await self.other()
        self.assertEqual((last.outcome, last.saved, last.not_found), (Outcome.NO_MORE, (), ("en",)))
        self.assertEqual(self.client.downloads, [2, 3])  # nothing spent on that ask
        self.assertEqual(self.names(), ["en.2.srt", "en.3.srt", "en.srt"])

    async def test_the_picks_are_remembered_for_the_video_in_a_new_service(self) -> None:
        self.put("en.srt", full("first"))
        self.client.found = [candidate(2, "en")]
        self.client.contents = {2: full("two")}
        await self.other()
        again = ForgeSubtitles(cast(OpenSubtitlesClient, self.client), self.settings, picks=self.picks)
        result = await again.fetch(self.video, EPISODE, ("en",), other=True)
        self.assertEqual(result.outcome, Outcome.NO_MORE)
        self.assertEqual(self.client.downloads, [2])

    async def test_five_there_is_all_and_costs_nothing(self) -> None:
        for name in ("en.srt", "en.2.srt", "en.3.srt", "en.4.srt", "en.5.srt"):
            self.put(name, full(name))
        self.client.found = [candidate(2, "en")]
        result = await self.other()
        self.assertEqual((result.outcome, result.not_found), (Outcome.NO_MORE, ("en",)))
        self.assertEqual((self.client.searches, self.client.downloads), ([], []))

    async def test_a_gap_is_filled_first(self) -> None:
        self.put("en.srt", full("a"))
        self.put("en.3.srt", full("c"))
        self.client.found = [candidate(2, "en")]
        self.client.contents = {2: full("two")}
        await self.other()
        self.assertEqual(self.names(), ["en.2.srt", "en.3.srt", "en.srt"])

    async def test_a_language_that_is_not_there_is_saved_as_always(self) -> None:
        self.put("en.srt", full("first"))
        self.client.found = [candidate(4, "nl")]
        result = await self.other("nl")
        self.assertEqual((result.outcome, result.saved), (Outcome.SAVED, ("nl",)))
        self.assertEqual(self.names(), ["en.srt", "nl.srt"])

    async def test_a_language_that_is_not_there_and_not_found_is_not_found_not_no_more(self) -> None:
        result = await self.other("nl")
        self.assertEqual((result.outcome, result.not_found), (Outcome.NOT_FOUND, ("nl",)))

    async def test_nothing_new_at_all_is_no_more(self) -> None:
        self.put("en.srt", full("first"))
        result = await self.other()
        self.assertEqual((result.outcome, result.not_found), (Outcome.NO_MORE, ("en",)))
        self.assertEqual(self.client.downloads, [])

    async def test_a_search_goes_on_by_what_forge_knows_when_the_hash_ones_are_used(self) -> None:
        self.put("en.srt", full("first"))
        self.picks.add(self.video, 2)
        self.client.found = [candidate(2, "en"), candidate(3, "en")]
        self.client.contents = {3: full("three")}
        await self.other()
        self.assertEqual(self.client.downloads, [3])


class RefusedDownloadTests(OtherCase):
    async def test_a_download_that_is_a_file_there_is_not_saved_and_the_next_is_taken_once(self) -> None:
        same = full("same")
        self.put("en.srt", same)
        self.client.found = [candidate(i, "en", download_count=100 - i) for i in (2, 3, 4)]
        self.client.contents = {2: same, 3: same.replace(b"\n", b"\r\n"), 4: full("four")}
        result = await self.other()
        self.assertEqual((result.outcome, result.saved), (Outcome.NO_MORE, ()))
        self.assertEqual(self.client.downloads, [2, 3])  # one retry, never a third
        self.assertEqual(self.names(), ["en.srt"])
        self.assertEqual(self.picks.used(self.video), {2, 3})

    async def test_the_second_one_is_saved_when_the_first_was_the_same(self) -> None:
        same = full("same")
        self.put("en.srt", same)
        self.client.found = [candidate(2, "en", download_count=90), candidate(3, "en", download_count=80)]
        self.client.contents = {2: same, 3: full("three")}
        result = await self.other()
        self.assertEqual((result.outcome, result.saved), (Outcome.SAVED, ("en",)))
        self.assertEqual(self.text("en.2.srt"), full("three"))
        self.assertEqual(self.client.downloads, [2, 3])

    async def test_a_download_with_only_the_foreign_lines_is_not_saved_as_the_full_one(self) -> None:
        self.put("en.srt", full("first"))
        self.client.found = [candidate(2, "en", download_count=90), candidate(3, "en", download_count=80)]
        self.client.contents = {2: foreign_only(), 3: full("three")}
        result = await self.other()
        self.assertEqual((result.outcome, result.saved), (Outcome.SAVED, ("en",)))
        self.assertEqual(self.names(), ["en.2.srt", "en.srt"])
        self.assertEqual(self.text("en.2.srt"), full("three"))
        self.assertEqual(self.client.downloads, [2, 3])

    async def test_the_same_goes_for_a_plain_find_of_a_missing_language(self) -> None:
        self.client.found = [candidate(2, "en", download_count=90), candidate(3, "en", download_count=80)]
        self.client.contents = {2: foreign_only(), 3: full("three")}
        result = await self.service.fetch(self.video, EPISODE, ("en",), full=True)
        self.assertEqual(result.saved, ("en",))
        self.assertEqual(self.text("en.srt"), full("three"))

    async def test_only_foreign_downloads_twice_saves_none(self) -> None:
        self.client.found = [candidate(i, "en", download_count=100 - i) for i in (2, 3, 4)]
        self.client.contents = {2: foreign_only(), 3: foreign_only(), 4: full("four")}
        result = await self.service.fetch(self.video, EPISODE, ("en",), full=True)
        self.assertEqual((result.outcome, result.not_found), (Outcome.NOT_FOUND, ("en",)))
        self.assertEqual(self.names(), [])
        self.assertEqual(self.client.downloads, [2, 3])

    async def test_the_quota_running_out_halfway_stops_after_what_was_downloaded(self) -> None:
        same = full("same")
        self.put("en.srt", same)
        self.client.remaining = 1  # the first download uses the day up
        self.client.found = [candidate(2, "en", download_count=90), candidate(3, "en", download_count=80)]
        self.client.contents = {2: same, 3: full("three")}
        result = await self.other()
        self.assertEqual(self.client.downloads, [2])
        self.assertEqual((result.outcome, result.saved), (Outcome.QUOTA, ()))
        self.assertTrue(self.service.used_up)
        self.assertEqual(self.names(), ["en.srt"])
        self.assertEqual(self.picks.used(self.video), {2})  # what was downloaded is not asked for again

    async def test_a_quota_refused_on_the_second_download_keeps_the_first_pick(self) -> None:
        same = full("same")
        self.put("en.srt", same)
        self.client.found = [candidate(2, "en", download_count=90), candidate(3, "en", download_count=80)]
        self.client.contents = {2: same}
        real = self.client.download_link

        async def refuse_second(file_id: int) -> Any:
            if file_id == 3:
                self.client.quota_error = True
            return await real(file_id)

        with mock.patch.object(self.client, "download_link", refuse_second):
            result = await self.other()
        self.assertEqual((result.outcome, result.saved), (Outcome.QUOTA, ()))
        self.assertEqual(self.picks.used(self.video), {2})


class FullFindTests(OtherCase):
    """Without `other`: a Find for a full subtitle (the TV's, Beam's) when the file there has only the foreign lines."""

    async def test_a_foreign_only_file_is_not_the_language_for_a_find_and_nothing_is_overwritten(self) -> None:
        foreign = foreign_only()
        self.put("en.srt", foreign)
        self.put("nl.srt", srt(1100, 115).encode())
        self.assertEqual(await self.service.missing(self.video, ("en", "nl"), full=True), ("en",))
        self.assertEqual(await self.service.missing(self.video, ("en", "nl")), ())  # a rename's own check
        self.client.found = [candidate(2, "en")]
        self.client.contents = {2: full("good")}
        result = await self.service.fetch(self.video, EPISODE, ("en",), full=True)
        self.assertEqual((result.outcome, result.saved), (Outcome.SAVED, ("en",)))
        self.assertEqual(self.names(), ["en.2.srt", "en.srt", "nl.srt"])
        self.assertEqual(self.text("en.srt"), foreign)

    async def test_a_numbered_file_is_the_language_so_nothing_is_fetched(self) -> None:
        self.put("en.2.srt", full("two"))
        result = await self.service.fetch(self.video, EPISODE, ("en",), full=True)
        self.assertEqual((result.outcome, result.already), (Outcome.ALREADY, ("en",)))
        self.assertEqual(self.client.searches, [])
        self.assertTrue(has_subtitle(self.video, "en", self.names_for_has()))

    def names_for_has(self) -> list[str]:
        return [p.name for p in self.tmp.iterdir()]

    async def test_a_folder_that_does_not_list_still_never_overwrites(self) -> None:
        first = full("first")
        self.put("en.srt", first)
        self.client.found = [candidate(2, "en")]
        self.client.contents = {2: full("two")}
        with mock.patch.object(fsops, "list_names", return_value=[]):
            result = await self.other()
        self.assertEqual((result.outcome, result.saved), (Outcome.SAVED, ("en",)))
        self.assertEqual(self.names(), ["en.2.srt", "en.srt"])
        self.assertEqual(self.text("en.srt"), first)

    async def test_without_other_it_is_as_before(self) -> None:
        self.put("en.srt", full("first"))
        result = await self.service.fetch(self.video, EPISODE, ("en",), full=True)
        self.assertEqual(result.outcome, Outcome.ALREADY)

    async def test_other_is_never_journaled(self) -> None:
        self.put("en.srt", full("first"))
        self.client.found = [candidate(2, "en")]
        self.client.contents = {2: full("two")}
        history = mock.AsyncMock()
        service = ForgeSubtitles(
            cast(OpenSubtitlesClient, self.client), self.settings, cast(Any, history), picks=self.picks
        )
        result = await service.fetch(self.video, EPISODE, ("en",), run_id=7, other=True)
        self.assertEqual(result.saved, ("en",))
        self.assertEqual(history.mock_calls, [])
        self.assertTrue(service.can_find_other)


class CandidatesTests(unittest.TestCase):
    def search(self, *flags: bool | None) -> OSSearch:
        data = [
            {
                "id": str(number),
                "attributes": {
                    "language": "en",
                    "foreign_parts_only": flag,
                    "files": [{"file_id": 100 + number}],
                },
            }
            for number, flag in enumerate(flags)
        ]
        return OSSearch.model_validate({"total_count": len(data), "data": data})

    def test_foreign_parts_only_is_left_out(self) -> None:
        found = candidates(self.search(False, True, None))
        self.assertEqual([c.file_id for c in found], [100, 102])

    def test_the_fixtures_still_read(self) -> None:
        fixture = Path(__file__).parents[2] / "fixtures" / "opensubtitles" / "search_episode.json"
        found = candidates(OSSearch.model_validate(json.loads(fixture.read_text(encoding="utf-8"))))
        self.assertTrue(found)


class PicksTests(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(tmp.cleanup)
        self.file = Path(tmp.name) / "subtitle-picks.json"

    def test_kept_between_runs_by_a_hash_of_the_path_never_the_name(self) -> None:
        video = Path(tempfile.gettempdir()) / "Secret Film Name (2020).mkv"
        SubtitlePicks(self.file).add(video, 11)
        SubtitlePicks(self.file).add(video, 12)
        self.assertEqual(SubtitlePicks(self.file).used(video), {11, 12})
        self.assertEqual(SubtitlePicks(self.file).used(video.with_name("Other.mkv")), set())
        raw = self.file.read_text(encoding="utf-8")
        self.assertNotIn("Secret", raw)
        self.assertNotIn(str(video.parent), raw)

    def test_the_path_compares_without_case_like_windows(self) -> None:
        picks = SubtitlePicks(None)
        picks.add(Path("D:/Films/Film.mkv"), 5)
        self.assertEqual(picks.used(Path("d:/films/FILM.mkv")), {5} if _windows() else set())

    def test_at_most_so_many_videos_the_oldest_forgotten(self) -> None:
        now = [0.0]
        picks = SubtitlePicks(self.file, clock=lambda: now[0])
        for number in range(MOST_VIDEOS + 3):
            now[0] += 1
            picks.add(Path(f"/films/{number}.mkv"), number)
        fresh = SubtitlePicks(self.file, clock=lambda: now[0])
        self.assertEqual(fresh.used(Path("/films/0.mkv")), set())
        self.assertEqual(fresh.used(Path(f"/films/{MOST_VIDEOS + 2}.mkv")), {MOST_VIDEOS + 2})
        self.assertEqual(len(json.loads(self.file.read_text(encoding="utf-8"))["videos"]), MOST_VIDEOS)

    def test_a_file_that_is_broken_is_an_empty_one(self) -> None:
        self.file.write_text("{ not json", encoding="utf-8")
        picks = SubtitlePicks(self.file)
        self.assertEqual(picks.used(Path("/films/a.mkv")), set())
        picks.add(Path("/films/a.mkv"), 1)
        self.assertEqual(SubtitlePicks(self.file).used(Path("/films/a.mkv")), {1})

    def test_a_folder_that_cant_be_written_keeps_them_in_memory(self) -> None:
        picks = SubtitlePicks(self.file.parent / "missing" / "x.json")
        with self.assertLogs("app.forge.core.subtitle_picks", "WARNING"):
            picks.add(Path("/films/a.mkv"), 1)
        self.assertEqual(picks.used(Path("/films/a.mkv")), {1})

    def test_the_time_is_written_down(self) -> None:
        picks = SubtitlePicks(self.file, clock=lambda: datetime(2026, 12, 29, tzinfo=UTC).timestamp())
        picks.add(Path("/films/a.mkv"), 1)
        [entry] = json.loads(self.file.read_text(encoding="utf-8"))["videos"].values()
        self.assertEqual(entry["ids"], [1])
        self.assertEqual(entry["at"], datetime(2026, 12, 29, tzinfo=UTC).timestamp())


def _windows() -> bool:
    import sys

    return sys.platform == "win32"


if __name__ == "__main__":
    unittest.main()
