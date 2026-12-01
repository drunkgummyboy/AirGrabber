"""CC ▾, Leave it alone ▾ and the preset card for the desktop app (app/services/phone/forge_more.py): the
routes over fakes of MediaForge's services (their own tests: tests/forge/core/test_subtitle_requests.py,
test_leave_alone.py, test_preset_card.py). Nothing reaches OpenSubtitles or a file."""

from __future__ import annotations

import unittest
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any

from app.forge.core.hand_queue import CardButton, PresetSaved, PreviewOutcome, UsedForAll
from app.forge.core.leave_alone import LeaveChoices, LeftAlone
from app.forge.core.subtitle_requests import CcChoice, CcStarted, SubtitleOffer
from app.forge.models.media import MediaKind
from app.models import PairedPhone
from app.services.notices import Notices
from app.services.phone.forge_more import PhoneForgeMore
from app.services.phone.server import Reply, Request

NOW = datetime(2026, 11, 30, 12, 0, tzinfo=UTC)


def phone(manager: bool = True) -> PairedPhone:
    return PairedPhone(id="d1", name="PC", token_hash="0" * 64, profile_id=1, paired_at=NOW, manager=manager)


class FakeRequests:
    def __init__(self) -> None:
        self.calls: list[Any] = []
        self.started = CcStarted(started=True)

    def offer(self) -> SubtitleOffer:
        return SubtitleOffer(shown=True, choices=(CcChoice(label="Get English subtitles", languages=("en",)),))

    async def fetch_history(self, run_id: int, op_ids: Any, languages: Any) -> CcStarted:
        self.calls.append(("history", run_id, list(op_ids), list(languages)))
        return self.started

    async def fetch_queue(self, ids: Any, languages: Any) -> CcStarted:
        self.calls.append(("queue", list(ids), list(languages)))
        return self.started


class FakeLeave:
    def __init__(self) -> None:
        self.calls: list[Any] = []
        self.outcome = LeftAlone(left=2, message="Left 2 files alone.")

    def choices(self, pairs: Any) -> LeaveChoices:
        self.calls.append(("choices", list(pairs)))
        return LeaveChoices(found=True, files_label="Leave this file alone", folder="Course",
                            folder_label="Leave this whole folder alone")

    async def leave_files(self, pairs: Any) -> LeftAlone:
        self.calls.append(("files", list(pairs)))
        return self.outcome

    async def leave_folder(self, pairs: Any) -> LeftAlone:
        self.calls.append(("folder", list(pairs)))
        return self.outcome


class FakeHand:
    def __init__(self) -> None:
        self.calls: list[Any] = []
        self.problem: str | None = None

    async def files(self) -> list[Any]:
        return []

    def card_options(self, kind: MediaKind) -> tuple[CardButton, ...]:
        self.calls.append(("options", kind))
        return (CardButton(group="Extras", label="Poster", tip="The poster beside it", option="movie_poster"),)

    async def change_card(self, ids: Any, **changes: Any) -> str | None:
        self.calls.append(("card", list(ids), changes))
        return self.problem

    async def use_for_all(self, ids: Any, kinds: str) -> UsedForAll:
        self.calls.append(("all", list(ids), kinds))
        return UsedForAll(count=3, message="Used Movie (Folder) for 3 films")

    async def save_to_preset(self, ids: Any) -> PresetSaved:
        self.calls.append(("save", list(ids)))
        return PresetSaved(saved=True, message="Saved to the preset Movie (Folder)")

    async def save_as_preset(self, ids: Any, name: str, *, replace: bool = False) -> PresetSaved:
        self.calls.append(("save_as", list(ids), name, replace))
        return PresetSaved(saved=False, exists=True, message="Replace it?")

    async def preview(self, ids: Any = None) -> PreviewOutcome:
        self.calls.append(("preview", ids))
        return PreviewOutcome(lines=("Dune (2021)\\Dune (2021).mkv",), message="What Forge would do")


class ForgeMoreCase(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.requests, self.leave, self.hand = FakeRequests(), FakeLeave(), FakeHand()
        self.runtime = SimpleNamespace(
            services=SimpleNamespace(
                subtitle_requests=self.requests, leave_alone=self.leave, hand_queue=self.hand
            )
        )
        self.routes = PhoneForgeMore(self.runtime).routes()  # type: ignore[arg-type]

    async def call(self, method: str, path: str, *, query: dict[str, str] | None = None,
                   body: dict[str, Any] | None = None, manager: bool = True) -> Reply:
        return await self.routes[(method, path)](Request(method, path, query or {}, body or {}, phone(manager)))


class SubtitleTests(ForgeMoreCase):
    async def test_the_offer(self) -> None:
        reply = await self.call("GET", "/v1/forge/subtitles/offer")
        self.assertEqual(
            reply.body,
            {"shown": True, "greyed": False, "tip": "",
             "choices": [{"label": "Get English subtitles", "languages": ["en"]}]},
        )

    async def test_history_rows_and_queue_files(self) -> None:
        reply = await self.call("POST", "/v1/forge/history/{id}/subtitles", query={"id": "7"},
                                body={"op_ids": [11, 12], "languages": ["en", "en", "nl"]})
        self.assertEqual(reply.body, {"started": True, "message": ""})
        await self.call("POST", "/v1/forge/queue/subtitles", body={"ids": [4], "languages": ["nl"]})
        self.assertEqual(self.requests.calls, [("history", 7, [11, 12], ["en", "nl"]), ("queue", [4], ["nl"])])

    async def test_a_refusal_says_why(self) -> None:
        self.requests.started = CcStarted(started=False, message="Today's limit reached")
        reply = await self.call("POST", "/v1/forge/queue/subtitles", body={"ids": [4], "languages": ["nl"]})
        self.assertEqual(reply.body, {"started": False, "message": "Today's limit reached"})

    async def test_what_makes_no_sense(self) -> None:
        for query, body in (({"id": "x"}, {"op_ids": [1], "languages": ["en"]}),
                            ({"id": "7"}, {"op_ids": [], "languages": ["en"]}),
                            ({"id": "7"}, {"op_ids": [1], "languages": "en"})):
            reply = await self.call("POST", "/v1/forge/history/{id}/subtitles", query=query, body=body)
            self.assertEqual(reply.status, 400, (query, body))
        self.assertEqual(self.requests.calls, [])

    async def test_managers_only_and_forge_starting(self) -> None:
        self.assertEqual((await self.call("GET", "/v1/forge/subtitles/offer", manager=False)).status, 403)
        self.runtime.services = None
        reply = await self.call("GET", "/v1/forge/subtitles/offer")
        self.assertEqual((reply.status, reply.body["error"]), (503, "forge_starting"))


class LeaveAloneTests(ForgeMoreCase):
    ITEMS = [{"id": 1, "path_key": "a" * 32}, {"id": 2, "path_key": "b" * 32}]

    async def test_the_menu(self) -> None:
        reply = await self.call("POST", "/v1/forge/leave-alone/choices", body={"items": self.ITEMS})
        self.assertEqual(reply.body["folder"], "Course")
        self.assertEqual(self.leave.calls, [("choices", [(1, "a" * 32), (2, "b" * 32)])])

    async def test_files_or_their_folder(self) -> None:
        reply = await self.call("POST", "/v1/forge/leave-alone", body={"items": self.ITEMS, "scope": "file"})
        self.assertEqual(reply.body, {"left": 2, "message": "Left 2 files alone."})
        await self.call("POST", "/v1/forge/leave-alone", body={"items": self.ITEMS, "scope": "folder"})
        self.assertEqual([call[0] for call in self.leave.calls], ["files", "folder"])

    async def test_a_refusal_is_a_409_with_the_pcs_words(self) -> None:
        self.leave.outcome = LeftAlone(problem=True, message="Wait until the renaming is done.")
        reply = await self.call("POST", "/v1/forge/leave-alone", body={"items": self.ITEMS, "scope": "file"})
        self.assertEqual((reply.status, reply.body["message"]), (409, "Wait until the renaming is done."))

    async def test_what_makes_no_sense(self) -> None:
        for body in ({"items": self.ITEMS, "scope": "both"}, {"items": [], "scope": "file"},
                     {"items": [{"id": "1", "path_key": "a"}], "scope": "file"}, {"items": [{"id": 1}], "scope": "file"}):
            self.assertEqual((await self.call("POST", "/v1/forge/leave-alone", body=body)).status, 400, body)


class CardTests(ForgeMoreCase):
    async def test_the_buttons_for_a_kind(self) -> None:
        reply = await self.call("GET", "/v1/forge/queue/card-options", query={"kind": "movie"})
        self.assertEqual(reply.body["buttons"][0]["option"], "movie_poster")
        self.assertEqual(self.hand.calls, [("options", MediaKind.MOVIE)])
        self.assertEqual((await self.call("GET", "/v1/forge/queue/card-options", query={"kind": "tv"})).status, 400)

    async def test_a_change_on_the_card(self) -> None:
        reply = await self.call("PUT", "/v1/forge/queue/card", body={"ids": [4], "extras": {"nfo": True}})
        self.assertEqual((reply.status, reply.body), (200, {"files": []}))
        self.assertEqual(
            self.hand.calls,
            [("card", [4], {"preset": None, "extras": {"nfo": True}, "custom": None, "custom_off": False})],
        )
        await self.call("PUT", "/v1/forge/queue/card", body={"ids": [4], "custom": "{n} ({y})"})
        await self.call("PUT", "/v1/forge/queue/card", body={"ids": [4], "custom_off": True})
        await self.call("PUT", "/v1/forge/queue/card", body={"ids": [4], "preset": "Movie (Flat)"})
        self.assertEqual(len(self.hand.calls), 4)

    async def test_a_refused_change(self) -> None:
        self.hand.problem = "AirGrabber doesn't know that extra, so update the app."
        reply = await self.call("PUT", "/v1/forge/queue/card", body={"ids": [4], "extras": {"wings": True}})
        self.assertEqual((reply.status, reply.body["message"]), (400, self.hand.problem))

    async def test_a_change_that_makes_no_sense(self) -> None:
        for body in ({"ids": [4]}, {"ids": [], "custom_off": True}, {"ids": [4], "extras": []},
                     {"ids": [4], "custom_off": "yes"}, {"ids": [4], "custom": "x", "colour": 1}):
            self.assertEqual((await self.call("PUT", "/v1/forge/queue/card", body=body)).status, 400, body)

    async def test_use_for_all_and_saving(self) -> None:
        reply = await self.call("POST", "/v1/forge/queue/use-for-all", body={"ids": [4], "kinds": "movies"})
        self.assertEqual((reply.body["count"], reply.body["files"]), (3, []))
        self.assertEqual((await self.call("POST", "/v1/forge/queue/use-for-all",
                                          body={"ids": [4], "kinds": "films"})).status, 400)
        reply = await self.call("POST", "/v1/forge/queue/save-to-preset", body={"ids": [4]})
        self.assertTrue(reply.body["saved"])
        reply = await self.call("POST", "/v1/forge/queue/save-as-preset",
                                body={"ids": [4], "name": " My films ", "replace": False})
        self.assertEqual((reply.body["exists"], reply.body["message"]), (True, "Replace it?"))
        self.assertIn(("save_as", [4], "My films", False), self.hand.calls)
        self.assertEqual((await self.call("POST", "/v1/forge/queue/save-as-preset",
                                          body={"ids": [4], "name": " "})).status, 400)

    async def test_preview(self) -> None:
        reply = await self.call("GET", "/v1/forge/queue/preview")
        self.assertEqual(reply.body["lines"], ["Dune (2021)\\Dune (2021).mkv"])
        await self.call("GET", "/v1/forge/queue/preview", query={"ids": "4,5"})
        self.assertEqual(self.hand.calls, [("preview", None), ("preview", [4, 5])])
        self.assertEqual((await self.call("GET", "/v1/forge/queue/preview", query={"ids": "4,x"})).status, 400)


class NoticeTests(unittest.IsolatedAsyncioTestCase):
    async def test_a_cc_change_is_a_notice_without_values(self) -> None:
        notices = Notices()
        notices.post_forge_subtitles()
        (notice,) = notices.after(0)
        self.assertEqual((notice.kind, notice.values), ("forge_subtitles", {}))
