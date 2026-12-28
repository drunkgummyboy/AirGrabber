"""Delete files on the phone connection (app/services/phone/delete_files.py): every route needs the Settings right, the
answers each refusal gets, and that a group's route can never become "Empty now". Real service over fakes: never a NAS,
Plex or the owner's files."""

from __future__ import annotations

import asyncio
import json
import tempfile
import unittest
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from app.database import Database
from app.i18n import Language, set_language
from app.models import PairedPhone
from app.models.rights import Rights
from app.services.delete_files import DeleteService, Ended, PutBack
from app.services.move_to import EngineBusy, PlaceTimeout
from app.services.deleted_marks import DeletedMarks
from app.services.phone.delete_files import PhoneDeleteFiles, group_id
from app.services.phone.server import Reply, Request
from app.services.plex import PlexUnreachable
from tests.test_delete_files import FakeEngine, FakeFiles, episode, group

NOW = datetime(2026, 12, 28, 12, tzinfo=UTC)
TMDB = 95396
WHAT = {"kind": "season", "tmdb_id": TMDB, "season": 1}

ALL_ROUTES = (
    ("POST", "/v1/delete/look"), ("POST", "/v1/delete"), ("GET", "/v1/delete/{id}"), ("POST", "/v1/delete/{id}/cancel"),
    ("GET", "/v1/deleted"), ("POST", "/v1/deleted/{id}/restore"), ("DELETE", "/v1/deleted/{id}"), ("DELETE", "/v1/deleted"),
)


def phone(person: int = 1) -> PairedPhone:
    return PairedPhone(id="d1", name="Tablet", token_hash="0" * 64, profile_id=person, paired_at=NOW, manager=False)


class Case(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        set_language(Language.EN)
        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(tmp.cleanup)
        self.db = await Database.open(Path(tmp.name) / "a.db")
        self.addAsyncCleanup(self.db.close)
        self.files = FakeFiles()
        self.engine = FakeEngine()
        self.engine_there = True
        self.service = DeleteService(
            self.files, lambda: self.engine if self.engine_there else None, lambda unit: False,
            DeletedMarks(self.db.library), ledger=Path(tmp.name) / "delete-files.json",
        )
        self.addAsyncCleanup(self.service.aclose)
        self.routes = PhoneDeleteFiles(self.service).routes()

    async def call(
        self, method: str, path: str, body: dict[str, Any] | None = None, *, manager: bool = True, **query: str
    ) -> Reply:
        request = Request(method, path, query, body or {}, phone(), rights=Rights(forge=True, settings=manager))
        reply = await self.routes[(method, path)](request)
        json.dumps(reply.body)  # every answer is plain JSON
        return reply


class RightsTests(Case):
    async def test_every_route_needs_the_settings_right_even_with_the_mediaforge_right(self) -> None:
        self.assertEqual(sorted(self.routes), sorted(ALL_ROUTES))
        self.files.units = [episode(1)]
        self.engine.groups = [group(42)]
        for method, path in ALL_ROUTES:
            reply = await self.call(method, path, {"what": WHAT, "from": "downloaded"}, manager=False, id="42")
            self.assertEqual((reply.status, reply.body["error"]), (403, "not_manager"), path)
        self.assertEqual((self.engine.looked, self.engine.deleted, self.engine.ended_with, self.engine.restored), ([], [], [], []))

    async def test_a_manager_may_use_them(self) -> None:
        self.engine.groups = [group(42)]
        self.assertEqual((await self.call("GET", "/v1/deleted")).status, 200)


class OneDeleteTests(Case):
    async def test_look_answers_per_shelf_and_a_bad_what_is_a_400(self) -> None:
        self.files.units = [episode(1, watched=True), episode(2)]
        reply = await self.call("POST", "/v1/delete/look", {"what": WHAT})
        self.assertEqual(reply.status, 200)
        self.assertEqual(reply.body["downloaded"]["files"], 2)
        self.assertEqual(sorted(reply.body), ["downloaded", "label", "not_reached", "nothing", "playing"])
        for bad in ({}, {"what": "x"}, {"what": {"kind": "show", "tmdb_id": 0}}, {"what": {"kind": "bogus", "tmdb_id": 1}}):
            self.assertEqual((await self.call("POST", "/v1/delete/look", bad)).status, 400, bad)

    async def test_look_refusals(self) -> None:
        self.files.units = None
        self.assertEqual(
            ((r := await self.call("POST", "/v1/delete/look", {"what": WHAT})).status, r.body["error"]), (504, "folder_timeout")
        )
        self.files.units = [episode(1)]
        self.engine_there = False
        self.assertEqual(
            ((r := await self.call("POST", "/v1/delete/look", {"what": WHAT})).status, r.body["error"]), (503, "forge_starting")
        )

    async def test_start_answers_202_with_an_id_and_the_job_can_be_read(self) -> None:
        self.files.units = [episode(1)]
        reply = await self.call("POST", "/v1/delete", {"what": WHAT, "from": "downloaded"})
        self.assertEqual(reply.status, 202)
        job = reply.body["id"]
        self.assertRegex(job, r"^[0-9a-f]{12}$")
        for _ in range(300):
            status = await self.call("GET", "/v1/delete/{id}", id=job)
            if status.body["state"] == "done":
                break
            await asyncio.sleep(0.005)
        self.assertEqual(
            status.body, {"state": "done", "done": 2, "total": 2, "percent": 100, "problem": None, "history_id": 9,
                          "deleted_id": "42"},
        )
        unknown = await self.call("GET", "/v1/delete/{id}", id="nonsense")
        self.assertEqual((unknown.status, unknown.body["error"]), (404, "no_longer_there"))

    async def test_start_needs_a_known_shelf(self) -> None:
        self.files.units = [episode(1)]
        for body in ({"what": WHAT}, {"what": WHAT, "from": "elsewhere"}, {"what": WHAT, "from": 1}, {"from": "plex"}):
            self.assertEqual((await self.call("POST", "/v1/delete", body)).status, 400, body)
        self.assertEqual(self.engine.deleted, [])

    async def test_each_refusal_has_its_own_word_and_status(self) -> None:
        body = {"what": WHAT, "from": "downloaded"}

        async def refusal() -> tuple[int, str]:
            reply = await self.call("POST", "/v1/delete", body)
            return reply.status, reply.body["error"]

        self.files.units = []
        self.assertEqual(await refusal(), (409, "nothing_to_delete"))
        self.files.units = [episode(1)]
        self.engine.verdicts = {episode(1).copies[0].path: "other_drive"}
        self.assertEqual(await refusal(), (409, "cannot_delete"))
        self.engine.verdicts = {}
        self.engine.busy_now = True
        self.assertEqual(await refusal(), (409, "busy"))
        self.engine.busy_now = False
        self.engine_there = False
        self.assertEqual(await refusal(), (503, "forge_starting"))
        self.engine_there = True
        self.engine.timeout = True
        self.assertEqual(await refusal(), (504, "folder_timeout"))
        self.engine.timeout = False
        self.service._in_use = lambda unit: True
        self.assertEqual(await refusal(), (409, "playing"))

    async def test_plex_not_answering_is_a_502(self) -> None:
        async def down(what: Any, *, person: int) -> Any:
            raise PlexUnreachable("down")

        self.files.units_and_unreached = down  # type: ignore[method-assign]
        for path, body in (("/v1/delete/look", {"what": WHAT}), ("/v1/delete", {"what": WHAT, "from": "plex"})):
            reply = await self.call("POST", path, body)
            self.assertEqual((reply.status, reply.body["error"]), (502, "plex_unreachable"))

    async def test_stopping_a_running_delete_is_204_and_an_unknown_one_404(self) -> None:
        self.files.units = [episode(1)]
        self.engine.gate = asyncio.Event()
        job = (await self.call("POST", "/v1/delete", {"what": WHAT, "from": "downloaded"})).body["id"]
        await self.engine.started.wait()
        self.assertEqual((await self.call("POST", "/v1/delete/{id}/cancel", id=job)).status, 204)
        self.engine.gate.set()
        gone = await self.call("POST", "/v1/delete/{id}/cancel", id="nonsense")
        self.assertEqual((gone.status, gone.body["error"]), (404, "no_longer_there"))


class DeletedFilesTests(Case):
    async def test_the_list(self) -> None:
        self.engine.groups = [group(42)]
        reply = await self.call("GET", "/v1/deleted")
        self.assertEqual(reply.body["items"][0]["id"], "42")
        self.engine_there = False
        self.assertEqual((await self.call("GET", "/v1/deleted")).status, 503)

    async def test_put_back(self) -> None:
        self.engine.groups = [group(42)]
        reply = await self.call("POST", "/v1/deleted/{id}/restore", id="42")
        self.assertEqual((reply.status, reply.body), (200, {"restored": 3, "taken": 0, "missing": 0, "problem": None}))
        self.engine.restore_answer = PutBack(taken=1, message="x")
        reply = await self.call("POST", "/v1/deleted/{id}/restore", id="42")
        self.assertEqual((reply.status, reply.body["error"]), (409, "name_taken"))
        self.engine.restore_answer = PutBack()
        reply = await self.call("POST", "/v1/deleted/{id}/restore", id="42")
        self.assertEqual((reply.status, reply.body["error"]), (404, "no_longer_there"))
        for bad in ("", "x", "-1", "0", "4.2"):
            self.assertEqual((await self.call("POST", "/v1/deleted/{id}/restore", id=bad)).status, 400, bad)

    async def test_for_good_one_group(self) -> None:
        self.engine.groups = [group(42), group(7)]
        reply = await self.call("DELETE", "/v1/deleted/{id}", id="7")
        self.assertEqual((reply.status, reply.body), (200, {"files": 2, "bytes": 3 * 1024**3, "left": 0}))
        self.assertEqual(self.engine.ended_with, [7])

    async def test_empty_now_is_the_one_route_that_asks_for_everything(self) -> None:
        reply = await self.call("DELETE", "/v1/deleted")
        self.assertEqual(reply.status, 200)
        self.assertEqual(self.engine.ended_with, [None])

    async def test_a_part_that_stopped_answering_is_a_normal_answer_and_nothing_done_is_a_504(self) -> None:
        self.engine.end_answer = Ended(ended=3, bytes=10, kept=9, why="share")
        reply = await self.call("DELETE", "/v1/deleted")
        self.assertEqual((reply.status, reply.body), (200, {"files": 3, "bytes": 10, "left": 9}))

        async def asleep(group_id: int | None) -> Ended:
            raise PlaceTimeout

        self.engine.end = asleep  # type: ignore[method-assign]
        reply = await self.call("DELETE", "/v1/deleted")
        self.assertEqual((reply.status, reply.body["error"]), (504, "folder_timeout"))

    async def test_nothing_ended_is_404_and_busy_is_409(self) -> None:
        self.engine.end_answer = Ended()
        reply = await self.call("DELETE", "/v1/deleted")
        self.assertEqual((reply.status, reply.body["error"]), (404, "no_longer_there"))
        self.engine.busy_now = True  # the service doesn't ask: the seam's own lock answers
        
        async def locked(group_id: int | None) -> Ended:
            raise EngineBusy

        self.engine.end = locked  # type: ignore[method-assign]
        reply = await self.call("DELETE", "/v1/deleted")
        self.assertEqual((reply.status, reply.body["error"]), (409, "busy"))


class AGroupsRouteNeverReachesEverythingTests(Case):
    """MediaForge's `end(None)` is "Empty now". An id that is missing, empty, not a whole number or unknown is a 400 or a
    404 before the seam is called."""

    BAD = ("", " ", "abc", "-1", "0", "00", "1.5", "1e3", "+4", "٣", "1" * 12, "42 ", " 42", "4 2", "42\n", "0x2a")

    async def test_the_id_is_read_strictly(self) -> None:
        def read(**query: str) -> int | None:
            return group_id(Request("DELETE", "/v1/deleted/{id}", query, {}, phone()))

        self.assertEqual(read(id="42"), 42)
        self.assertEqual(read(id="000042"), 42)
        self.assertIsNone(read())  # missing altogether
        for bad in self.BAD:
            self.assertIsNone(read(id=bad), repr(bad))

    async def test_a_missing_empty_or_odd_id_is_a_400_and_the_seam_is_never_called(self) -> None:
        self.engine.groups = [group(42)]
        for bad in self.BAD:
            reply = await self.call("DELETE", "/v1/deleted/{id}", id=bad)
            self.assertEqual((reply.status, reply.body["error"]), (400, "bad_request"), repr(bad))
        reply = await self.call("DELETE", "/v1/deleted/{id}")  # no id at all
        self.assertEqual(reply.status, 400)
        self.assertEqual(self.engine.ended_with, [])

    async def test_an_id_no_group_has_is_a_404_and_the_seam_is_never_asked_to_end_anything(self) -> None:
        self.engine.groups = [group(42)]
        for unknown in ("1", "43", "999999999"):
            reply = await self.call("DELETE", "/v1/deleted/{id}", id=unknown)
            self.assertEqual((reply.status, reply.body["error"]), (404, "no_longer_there"), unknown)
        self.engine_there = True
        self.assertEqual(self.engine.ended_with, [])

    async def test_no_group_at_all_and_any_id_is_a_404_not_everything(self) -> None:
        self.engine.groups = []
        reply = await self.call("DELETE", "/v1/deleted/{id}", id="1")
        self.assertEqual(reply.status, 404)
        self.assertEqual(self.engine.ended_with, [])


if __name__ == "__main__":
    unittest.main()
