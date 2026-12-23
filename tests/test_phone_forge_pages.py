"""MediaForge's pages in the app (app/services/phone/forge_pages.py): the routes over fake Forge
services that answer with the Forge side's own models (app/forge/core/*.py)."""

from __future__ import annotations

import logging
import unittest
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any, cast

from app.forge.core.adding import AddOutcome
from app.forge.core.hand_queue import (
    Candidate,
    ChooseOutcome,
    ForgeOutcome,
    HandFile,
    SearchOutcome,
    UndoneOutcome,
)
from app.forge.core.queue import ItemStatus
from app.forge.core.history_page import HistoryFile, HistoryList, HistoryRun, UndoOutcome
from app.forge.core.owner_waits import MoveOutcome
from app.forge.core.auto import WatchStatus
from app.forge.core.rules_page import NoteView, PresetChoice, RulesPage, RulesSaved
from app.forge.models.history import OpKind, RunSource
from app.forge.models.media import MediaKind, TypeHint
from app.forge.models.rules import Rule
from app.forge.models.settings import ForgeSettings
from app.models import PairedPhone
from app.services.phone.forge_pages import PhoneForgePages
from app.services.phone.server import Reply, Request

NOW = datetime(2026, 11, 29, 13, 0, tzinfo=UTC)
FOLDER = r"D:\Downloads\Series"


def phone(manager: bool = True) -> PairedPhone:
    return PairedPhone(
        id="dev1", name="Tablet", token_hash="h", profile_id=1, paired_at=NOW, manager=manager
    )


RULES = (Rule(id=1, airgrabber=True, name=""), Rule(id=2, folder=FOLDER, name="My series"))


def page(rules: tuple[Rule, ...] = RULES) -> RulesPage:
    return RulesPage(
        rules=rules,
        notes=tuple(
            (NoteView(level="warn", text="Check the folder"),) if rule.id == 2 else ()
            for rule in rules
        ),
        presets=(PresetChoice(name="Series (Folder)", type=TypeHint.TV),),
        series_folder=r"E:\Series",
        movies_folder="",
        automatic="trial",
        clean_downloads=True,
        notify_needs=True,
        daily_summary=False,
        remove_after_forge=False,
    )


class FakeRulesPage:
    def __init__(self) -> None:
        self.calls: list[tuple[str, Any]] = []
        self.refuse = ""

    def _answer(self) -> RulesSaved:
        if self.refuse:
            return RulesSaved(saved=False, problem=self.refuse)
        return RulesSaved(saved=True, page=page())

    async def page(self) -> RulesPage:
        return page()

    async def set_on(self, rule_id: int, on: bool) -> RulesSaved:
        self.calls.append(("on", (rule_id, on)))
        return self._answer()

    async def set_mode(self, rule_id: int, mode: str) -> RulesSaved:
        self.calls.append(("mode", (rule_id, mode)))
        return self._answer()

    async def move(self, rule_id: int, to: int) -> RulesSaved:
        self.calls.append(("move", (rule_id, to)))
        return self._answer()

    async def delete(self, rule_id: int) -> RulesSaved:
        self.calls.append(("delete", rule_id))
        return self._answer()

    async def save(self, rules: Sequence[Rule] | None, changes: Mapping[str, object]) -> RulesSaved:
        self.calls.append(("save", (rules, dict(changes))))
        return self._answer()


class FakeHistory:
    def __init__(self) -> None:
        self.asked: list[Any] = []

    async def runs(self, query: str = "", *, offset: int = 0, limit: int = 50) -> HistoryList:
        self.asked.append((query, offset, limit))
        run = HistoryRun(
            id=9, started_at=NOW, finished_at=NOW, source=RunSource.AUTOMATIC, preset_name=None,
            kinds=(), files=2, undoable=2, undone=0, status="active",
        )
        return HistoryList(runs=(run,), more=True)

    async def files(self, run_id: int) -> tuple[HistoryFile, ...]:
        if run_id != 9:
            return ()
        return (
            HistoryFile(op_id=1, kind=OpKind.RENAME, name="Heat (1995).mkv", was="heat.mkv",
                        folder="Heat (1995)", can_undo=True, why_not="", undone=False),
        )

    async def undo(self, run_id: int, op_ids: Sequence[int] | None = None) -> UndoOutcome:
        self.asked.append(("undo", run_id, op_ids))
        return UndoOutcome(done=True, undone=1, skipped=(("b.mkv", "It was moved"),), message="1 put back")


class FakeOwnerWaits:
    def __init__(self) -> None:
        self.moved: list[Any] = []
        self.forged: list[Any] = []
        self.forge_outcome = MoveOutcome()  # nothing of the downloads waiting for the owner

    async def move_now(self, wanted: Sequence[tuple[int, str]]) -> MoveOutcome:
        self.moved.append(list(wanted))
        return MoveOutcome(moved=len(wanted), message="Moved")

    async def forge_now(self, ids: Sequence[int] | None) -> MoveOutcome:
        self.forged.append(None if ids is None else list(ids))
        return self.forge_outcome


class FakeAdding:
    def __init__(self) -> None:
        self.added: list[Any] = []
        self.refuse = ""

    async def add(self, paths: Sequence[str], preset: str | None = None) -> AddOutcome:
        self.added.append((list(paths), preset))
        if self.refuse:
            return AddOutcome(problem=True, message=self.refuse)
        return AddOutcome(added=2, ids=(4, 5), message="2 files added")


def hand_file(**extra: Any) -> HandFile:
    fields: dict[str, Any] = dict(
        id=4, key="k" * 32, file_name="heat.mkv", title="Heat (1995)", kind=MediaKind.MOVIE,
        status=ItemStatus.READY, message="", preset="Plex", chosen=True, moves=True,
        no_library=False, folders=("Movies", "Heat (1995)"), new_name="Heat (1995).mkv",
        run_id=None,
    )
    return HandFile(**{**fields, **extra})


class FakeHandQueue:
    def __init__(self) -> None:
        self.calls: list[Any] = []
        self.preset_problem: str | None = None
        self.search_outcome = SearchOutcome(
            found=True,
            candidates=(Candidate(tmdb_id=949, kind=MediaKind.MOVIE, title="Heat", year=1995,
                                  poster_path="/heat.jpg"),),
        )
        self.choose_outcome = ChooseOutcome(chosen=True)
        self.forge_outcome = ForgeOutcome(renamed=1, message="1 renamed")

    async def files(self) -> list[HandFile]:
        return [hand_file()]

    async def set_preset(self, ids: Sequence[int], preset: str) -> str | None:
        self.calls.append(("preset", list(ids), preset))
        return self.preset_problem

    async def forge(self, ids: Sequence[int] | None = None, *, top: bool = False) -> ForgeOutcome:
        self.calls.append(("forge top" if top else "forge", ids))
        return self.forge_outcome

    async def undo(self, ids: Sequence[int]) -> UndoneOutcome:
        self.calls.append(("undo", list(ids)))
        return UndoneOutcome(put_back=1, message="1 put back")

    def clear(self, what: str = "finished") -> int:
        self.calls.append(("clear", what))
        return 3

    def remove(self, ids: Sequence[int]) -> int:
        self.calls.append(("remove", list(ids)))
        return len(ids) - 1

    async def search(self, item_id: int, key: str, query: str = "") -> SearchOutcome:
        self.calls.append(("search", item_id, key, query))
        return self.search_outcome

    async def choose_match(self, item_id: int, key: str, tmdb_id: int) -> ChooseOutcome:
        self.calls.append(("choose", item_id, key, tmdb_id))
        return self.choose_outcome


class PagesCase(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.rules = FakeRulesPage()
        self.history = FakeHistory()
        self.waits = FakeOwnerWaits()
        self.adding = FakeAdding()
        self.hand = FakeHandQueue()
        self.services: Any = SimpleNamespace(
            rules_page=self.rules,
            history_page=self.history,
            owner_waits=self.waits,
            adding=self.adding,
            hand_queue=self.hand,
            # The Sorting page's rows and watch status (2026-11-30).
            settings=SimpleNamespace(current=ForgeSettings()),
            auto=SimpleNamespace(last_status=WatchStatus("trial", "Manual: watching 1 folder")),
        )
        self.runtime = SimpleNamespace(services=self.services, reason="")
        self.routes = PhoneForgePages(cast(Any, self.runtime)).routes()

    async def ask(
        self,
        method: str,
        path: str,
        body: dict[str, Any] | None = None,
        *,
        query: dict[str, str] | None = None,
        manager: bool = True,
    ) -> Reply:
        handler = self.routes[(method, path)]
        return await handler(Request(method, path, query or {}, body or {}, phone(manager)))


class MoveAndAddTests(PagesCase):
    async def test_move(self) -> None:
        reply = await self.ask("POST", "/v1/forge/move", {"items": [{"id": 7, "path_key": "k"}]})
        self.assertEqual(reply.status, 200)
        self.assertEqual(reply.body["moved"], 1)
        self.assertEqual(self.waits.moved, [[(7, "k")]])

    async def test_move_bad_bodies(self) -> None:
        bodies: list[dict[str, Any]] = [{}, {"items": []}, {"items": [{"id": "7", "path_key": "k"}]},
                  {"items": [{"id": 7}]}, {"items": ["x"]}, {"items": [{"id": True, "path_key": "k"}]}]
        for body in bodies:
            with self.subTest(body=body):
                self.assertEqual((await self.ask("POST", "/v1/forge/move", body)).status, 400)
        self.assertEqual(self.waits.moved, [])

    async def test_add(self) -> None:
        reply = await self.ask("POST", "/v1/forge/add", {"paths": [r" D:\Films\Heat "], "preset": "Plex"})
        self.assertEqual(reply.body, {"added": 2, "ids": [4, 5], "message": "2 files added"})
        self.assertEqual(self.adding.added, [([r"D:\Films\Heat"], "Plex")])

    async def test_add_bad_bodies(self) -> None:
        bad: list[dict[str, Any]] = [{}, {"paths": []}, {"paths": "x"}, {"paths": [""]},
                                     {"paths": ["x"], "preset": 3}, {"paths": ["x"], "preset": ""}]
        for body in bad:
            with self.subTest(body=body):
                self.assertEqual((await self.ask("POST", "/v1/forge/add", body)).status, 400)


class AddRefusedTests(PagesCase):
    async def test_a_refused_add_is_409(self) -> None:
        self.adding.refuse = "Only full folder or file paths can be added."
        reply = await self.ask("POST", "/v1/forge/add", {"paths": ["x"]})
        self.assertEqual((reply.status, reply.body["error"]), (409, "failed"))
        self.assertEqual(reply.body["message"], "Only full folder or file paths can be added.")


class QueueTests(PagesCase):
    async def test_the_list(self) -> None:
        (row,) = (await self.ask("GET", "/v1/forge/queue")).body["files"]
        self.assertEqual((row["id"], row["path_key"], row["status"]), (4, "k" * 32, "ready"))
        self.assertNotIn("key", row)
        self.assertEqual(row["folders"], ["Movies", "Heat (1995)"])

    async def test_preset(self) -> None:
        reply = await self.ask("PUT", "/v1/forge/queue/preset", {"ids": [4], "preset": "Plex"})
        self.assertEqual(reply.status, 200)
        self.hand.preset_problem = "That preset isn't for films."
        reply = await self.ask("PUT", "/v1/forge/queue/preset", {"ids": [4], "preset": "Kodi"})
        self.assertEqual((reply.status, reply.body["message"]), (400, "That preset isn't for films."))
        self.assertEqual(
            (await self.ask("PUT", "/v1/forge/queue/preset", {"ids": [], "preset": "x"})).status, 400
        )

    async def test_forge_undo_clear(self) -> None:
        body = (await self.ask("POST", "/v1/forge/queue/forge", {})).body
        self.assertEqual((body["renamed"], len(body["files"])), (1, 1))
        await self.ask("POST", "/v1/forge/queue/forge", {"ids": [4]})
        body = (await self.ask("POST", "/v1/forge/queue/undo", {"ids": [4]})).body
        self.assertEqual(body["put_back"], 1)
        body = (await self.ask("POST", "/v1/forge/queue/clear", {"what": "all"})).body
        self.assertEqual(body["cleared"], 3)
        self.assertEqual(
            self.hand.calls,
            [("forge", None), ("forge", [4]), ("undo", [4]), ("clear", "all")],
        )
        await self.ask("POST", "/v1/forge/queue/forge", {"ids": [4], "top": True})
        self.assertEqual(self.services.hand_queue.calls[-1], ("forge top", [4]))
        reply = await self.ask("POST", "/v1/forge/queue/forge", {"top": 1})
        self.assertEqual(reply.status, 400)
        for path, body in (("/v1/forge/queue/forge", {"ids": ["4"]}),
                           ("/v1/forge/queue/undo", {}),
                           ("/v1/forge/queue/clear", {"what": "some"})):
            with self.subTest(path=path):
                self.assertEqual((await self.ask("POST", path, body)).status, 400)

    async def test_forge_also_moves_the_downloads_that_wait_for_the_owner(self) -> None:
        # The band's Forge this sends its queue ids; a watched download is not in the hand queue.
        self.hand.forge_outcome = ForgeOutcome(message="Nothing is ready to rename.")
        self.waits.forge_outcome = MoveOutcome(moved=2, message="Moved 2 files.")
        body = (await self.ask("POST", "/v1/forge/queue/forge", {"ids": [7, 8]})).body
        self.assertEqual((body["renamed"], body["failed"]), (2, 0))
        self.assertEqual(body["message"], "Moved 2 files.")
        self.assertEqual(self.waits.forged, [[7, 8]])
        self.assertEqual(len(body["files"]), 1)  # the queue page comes with it, as before

    async def test_the_forge_button_without_ids_asks_for_all_of_them(self) -> None:
        self.waits.forge_outcome = MoveOutcome(moved=3, failed=1, message="Moved 3 files. 1 failed")
        self.hand.forge_outcome = ForgeOutcome(renamed=1, message="1 renamed")
        body = (await self.ask("POST", "/v1/forge/queue/forge", {})).body
        self.assertEqual((body["renamed"], body["failed"]), (4, 1))
        self.assertEqual(body["message"], "1 renamed Moved 3 files. 1 failed")
        self.assertEqual(self.waits.forged, [None])

    async def test_a_download_that_still_waits_says_so_and_nothing_else_is_added(self) -> None:
        self.hand.forge_outcome = ForgeOutcome(message="Nothing is ready to rename.")
        self.waits.forge_outcome = MoveOutcome(held=1, message="1 file still waits. The PC says why.")
        body = (await self.ask("POST", "/v1/forge/queue/forge", {"ids": [7]})).body
        self.assertEqual(body["renamed"], 0)
        self.assertEqual(body["message"], "1 file still waits. The PC says why.")

    async def test_nothing_anywhere_keeps_the_hand_queues_words(self) -> None:
        self.hand.forge_outcome = ForgeOutcome(message="Nothing is ready to rename.")
        body = (await self.ask("POST", "/v1/forge/queue/forge", {"ids": [7]})).body
        self.assertEqual((body["renamed"], body["message"]), (0, "Nothing is ready to rename."))

    async def test_remove_some(self) -> None:
        body = (await self.ask("POST", "/v1/forge/queue/remove", {"ids": [4, 5]})).body
        self.assertEqual((body["removed"], len(body["files"])), (1, 1))
        self.assertEqual(self.hand.calls, [("remove", [4, 5])])
        for body in ({}, {"ids": []}, {"ids": ["4"]}, {"ids": [True]}):
            with self.subTest(body=body):
                self.assertEqual((await self.ask("POST", "/v1/forge/queue/remove", body)).status, 400)

    async def test_search_and_choose(self) -> None:
        reply = await self.ask("GET", "/v1/forge/queue/{id}/search",
                               query={"id": "4", "path_key": "k", "q": "heat"})
        (one,) = reply.body["candidates"]
        self.assertEqual((one["tmdb_id"], one["kind"]), (949, "movie"))
        self.assertTrue(one["poster_url"].endswith("/w342/heat.jpg"))
        reply = await self.ask("POST", "/v1/forge/queue/{id}/choose",
                               {"path_key": "k", "tmdb_id": 949}, query={"id": "4"})
        self.assertEqual(reply.status, 200)
        self.assertEqual(self.hand.calls[-1], ("choose", 4, "k", 949))

    async def test_search_and_choose_refusals(self) -> None:
        self.hand.search_outcome = SearchOutcome(found=False, message="Already sorted.")
        reply = await self.ask("GET", "/v1/forge/queue/{id}/search", query={"id": "4", "path_key": "k"})
        self.assertEqual(reply.status, 410)
        self.hand.search_outcome = SearchOutcome(found=True, message="TMDB can't be reached.")
        reply = await self.ask("GET", "/v1/forge/queue/{id}/search", query={"id": "4", "path_key": "k"})
        self.assertEqual(reply.status, 502)
        self.hand.choose_outcome = ChooseOutcome(chosen=False, message="TMDB doesn't know it.")
        reply = await self.ask("POST", "/v1/forge/queue/{id}/choose",
                               {"path_key": "k", "tmdb_id": 1}, query={"id": "4"})
        self.assertEqual((reply.status, reply.body["message"]), (409, "TMDB doesn't know it."))
        for body in ({"path_key": "k"}, {"tmdb_id": 1}, {"path_key": "k", "tmdb_id": 0}):
            with self.subTest(body=body):
                reply = await self.ask("POST", "/v1/forge/queue/{id}/choose", body, query={"id": "4"})
                self.assertEqual(reply.status, 400)


class RulesTests(PagesCase):
    async def test_the_page(self) -> None:
        body = (await self.ask("GET", "/v1/forge/rules")).body
        self.assertEqual([rule["id"] for rule in body["rules"]], [1, 2])
        self.assertEqual(body["rules"][1]["notes"], [{"level": "warn", "text": "Check the folder"}])
        self.assertEqual(body["rules"][1]["shows"]["preset"], "Series (Folder)")
        self.assertEqual(body["automatic"], "trial")
        self.assertEqual(
            body["presets"],
            [{"name": "Series (Folder)", "type": TypeHint.TV.value, "fits": [], "extras": {}}],
        )
        # The window's own row and the switch's status (2026-11-30, hello's `sorting_page`).
        self.assertEqual(body["status"], {"state": "trial", "text": "Manual: watching 1 folder"})
        row = body["rules"][1]["row"]
        self.assertEqual(set(row), {"locked", "folder", "chips", "preset", "destination", "mode", "tip", "dim"})
        self.assertIsInstance(row["chips"], list)

    async def test_switch_and_mode(self) -> None:
        reply = await self.ask("PATCH", "/v1/forge/rules/{id}", {"on": False, "mode": "auto"},
                               query={"id": "2"})
        self.assertEqual(reply.status, 200)
        self.assertEqual(self.rules.calls, [("on", (2, False)), ("mode", (2, "auto"))])

    async def test_a_refusal_is_409_with_the_page(self) -> None:
        self.rules.refuse = "Choose a Series folder first."
        reply = await self.ask("PATCH", "/v1/forge/rules/{id}", {"on": True}, query={"id": "2"})
        self.assertEqual((reply.status, reply.body["error"]), (409, "rule_refused"))
        self.assertEqual(reply.body["message"], "Choose a Series folder first.")
        self.assertEqual(len(reply.body["page"]["rules"]), 2)

    async def test_unknown_rule_and_bad_bodies(self) -> None:
        reply = await self.ask("PATCH", "/v1/forge/rules/{id}", {"on": True}, query={"id": "99"})
        self.assertEqual(reply.status, 404)
        for body, rule in (({}, "2"), ({"on": "yes"}, "2"), ({"mode": "sometimes"}, "2"),
                           ({"name": "x"}, "2"), ({"on": True}, "x")):
            with self.subTest(body=body):
                reply = await self.ask("PATCH", "/v1/forge/rules/{id}", body, query={"id": rule})
                self.assertEqual(reply.status, 400)
        self.assertEqual(self.rules.calls, [])

    async def test_move_and_delete(self) -> None:
        await self.ask("POST", "/v1/forge/rules/{id}/move", {"to": 0}, query={"id": "2"})
        await self.ask("DELETE", "/v1/forge/rules/{id}", query={"id": "2"})
        self.assertEqual(self.rules.calls, [("move", (2, 0)), ("delete", 2)])
        self.assertEqual(
            (await self.ask("POST", "/v1/forge/rules/{id}/move", {"to": -1}, query={"id": "2"})).status, 400
        )

    async def test_save_the_whole_list_with_notes_sent_back(self) -> None:
        listed = (await self.ask("GET", "/v1/forge/rules")).body["rules"]
        reply = await self.ask("PUT", "/v1/forge/rules", {"rules": listed, "changes": {"automatic": "on"}})
        self.assertEqual(reply.status, 200)
        ((kind, (rules, changes)),) = self.rules.calls
        self.assertEqual(kind, "save")
        self.assertEqual([rule.id for rule in rules], [1, 2])
        self.assertEqual(changes, {"automatic": "on"})
        bad = await self.ask("PUT", "/v1/forge/rules", {"rules": [{"mode": "never"}]})
        self.assertEqual(bad.status, 400)

    async def test_logs_never_name_a_rule_or_folder(self) -> None:
        with self.assertLogs("app.services.phone.forge_pages", logging.INFO) as logs:
            await self.ask("PATCH", "/v1/forge/rules/{id}", {"on": False}, query={"id": "2"})
        self.assertNotIn("My series", "\n".join(logs.output))
        self.assertNotIn("Downloads", "\n".join(logs.output))


class HistoryTests(PagesCase):
    async def test_runs(self) -> None:
        reply = await self.ask("GET", "/v1/forge/history", query={"q": "heat", "offset": "50"})
        self.assertEqual(reply.body["more"], True)
        self.assertEqual(reply.body["runs"][0]["id"], 9)
        started = datetime.fromisoformat(reply.body["runs"][0]["started_at"])
        self.assertEqual(started, NOW)  # local time with its offset
        self.assertIsNotNone(started.utcoffset())
        self.assertEqual(self.history.asked, [("heat", 50, 50)])
        for query in ({"limit": "0"}, {"limit": "51"}, {"offset": "-1"}, {"q": "x" * 201}):
            with self.subTest(query=query):
                self.assertEqual((await self.ask("GET", "/v1/forge/history", query=query)).status, 400)

    async def test_a_runs_files(self) -> None:
        body = (await self.ask("GET", "/v1/forge/history/{id}", query={"id": "9"})).body
        self.assertEqual(body["files"][0]["was"], "heat.mkv")
        self.assertEqual((await self.ask("GET", "/v1/forge/history/{id}", query={"id": "8"})).status, 404)

    async def test_undo(self) -> None:
        reply = await self.ask("POST", "/v1/forge/history/{id}/undo", {"op_ids": [1]}, query={"id": "9"})
        self.assertEqual(reply.body["undone"], 1)
        self.assertEqual(reply.body["skipped"], [{"file_name": "b.mkv", "why": "It was moved"}])
        self.assertEqual(self.history.asked, [("undo", 9, [1])])
        bad = await self.ask("POST", "/v1/forge/history/{id}/undo", {"op_ids": []}, query={"id": "9"})
        self.assertEqual(bad.status, 400)


class GateTests(PagesCase):
    async def test_managers_only_and_starting(self) -> None:
        for method, path in self.routes:
            with self.subTest(path=path, method=method):
                reply = await self.ask(method, path, {}, query={"id": "1"}, manager=False)
                self.assertEqual(reply.status, 403)
        self.runtime.services = None
        for method, path in self.routes:
            if path == "/v1/forge/presets/sample":
                continue  # pure: the sample needs no MediaForge running
            with self.subTest(path=path, method=method):
                reply = await self.ask(method, path, {"items": [{"id": 1, "path_key": "k"}]},
                                       query={"id": "1"})
                self.assertEqual((reply.status, reply.body["error"]), (503, "forge_starting"))


if __name__ == "__main__":
    unittest.main()
