"""A double episode that only Plex lists, from Plex's listing to the marks and to Move to (owner 2026-12-28): Plex lists
S01E03-E04.mkv twice (E03 and E04, the same file); asking for one of them names the file, so both episodes are the
delete's and both get their "deleted on purpose" mark, and Move to takes the one file once. Real `FilesOf` over fake Plex,
places and folders; the engines are the fakes of the delete and move tests."""

from __future__ import annotations

import asyncio
import tempfile
import unittest
from datetime import UTC, datetime, timedelta
from pathlib import Path

from app.database import Database
from app.i18n import Language, set_language
from app.models import Episode, MovePlace, Show
from app.services.deleted_marks import DeletedMarks
from app.services.delete_files import DeleteService
from app.services.move_files import FilesOf, What
from app.services.move_to import MoveToService
from tests.test_delete_files import FakeEngine as DeleteEngine
from tests.test_move_files import (
    LIBRARY,
    TMDB,
    FakeFolders,
    FakePlex,
    FakeWhere,
    plex_episode,
)
from tests.test_move_to import FakeEngine as MoveEngine
from tests.test_move_to import FakePlaces
from app.models.plex import PlexTitle

NOW = datetime(2026, 12, 28, 12, tzinfo=UTC)
SHOW = 77
SERVER_DOUBLE = "/volume1/Multimedia/Series/Severance/S01E03-E04.mkv"
SERVER_FIVE = "/volume1/Multimedia/Series/Severance/S01E05.mkv"
DOUBLE = LIBRARY + "\\Severance (2022)\\S01E03-E04.mkv"
FIVE = LIBRARY + "\\Severance (2022)\\S01E05.mkv"


class Chain(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        set_language(Language.EN)
        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(tmp.cleanup)
        self.db = await Database.open(Path(tmp.name) / "a.db")
        self.addAsyncCleanup(self.db.close)
        await self.db.library.save_show(
            Show(id=SHOW, name="Severance", premiered="2022-02-18"),
            [Episode(id=700 + n, show_id=SHOW, season=1, number=n, airstamp=NOW - timedelta(days=9)) for n in range(1, 6)],
        )
        async with self.db.transaction() as conn:
            await conn.execute(
                "INSERT INTO folder_titles (kind, rating_key, title, show_id, tmdb_id) VALUES ('show', 'folder:show:1', 'x', ?, ?)",
                (SHOW, TMDB),
            )
        plex, where = FakePlex(), FakeWhere()
        where.titles = [PlexTitle(kind="show", key="77", title="Severance", tmdb_id=TMDB)]
        where.here = {SERVER_DOUBLE: DOUBLE, SERVER_FIVE: FIVE}
        plex.shows["77"] = [
            plex_episode("3", 1, 3, ("1080p", SERVER_DOUBLE)),
            plex_episode("4", 1, 4, ("1080p", SERVER_DOUBLE)),
            plex_episode("5", 1, 5, ("1080p", SERVER_FIVE)),
        ]
        self.files = FilesOf(FakeFolders(), plex, where)
        self.tmp = Path(tmp.name)

    async def live(self) -> list[int]:
        rows = await self.db.fetch_all("SELECT episode FROM deleted_marks WHERE ended_at IS NULL ORDER BY episode")
        return [r["episode"] for r in rows]

    async def finished(self, service: DeleteService | MoveToService, job: str) -> dict:  # type: ignore[type-arg]
        async with asyncio.timeout(5):
            while True:
                status = service.status(job)
                assert status is not None
                if status["state"] in ("done", "failed"):
                    return status
                await asyncio.sleep(0.01)


class DeleteChain(Chain):
    async def make(self) -> tuple[DeleteService, DeleteEngine]:
        engine = DeleteEngine()
        service = DeleteService(
            self.files, lambda: engine, lambda unit: False, DeletedMarks(self.db.library, now=lambda: NOW),
            ledger=self.tmp / "delete-files.json",
        )
        self.addAsyncCleanup(service.aclose)
        return service, engine

    async def test_asking_for_either_episode_of_the_file_deletes_the_file_and_marks_both(self) -> None:
        for number in (3, 4):
            with self.subTest(episode=number):
                service, engine = await self.make()
                what = What("episode", TMDB, season=1, episode=number)
                look = await service.look(what, person=1)
                self.assertEqual((look["label"], look["plex"]["files"]), ("S01E03-E04", 1))
                job = await service.start(what, "plex", person=1)
                await self.finished(service, job)
                ((items, _title, label),) = engine.deleted
                self.assertEqual([(i.path, i.episode, i.episode_end) for i in items], [(DOUBLE, 3, 4)])
                self.assertEqual(label, "S01E03-E04")
                self.assertEqual(await self.live(), [3, 4])  # E03 is not left to be fetched by itself

    async def test_the_other_episode_beside_it_is_not_touched(self) -> None:
        service, engine = await self.make()
        job = await service.start(What("episode", TMDB, season=1, episode=5), "plex", person=1)
        await self.finished(service, job)
        self.assertEqual([i.path for i in engine.deleted[0][0]], [FIVE])
        self.assertEqual(await self.live(), [5])


class MoveChain(Chain):
    async def test_move_to_takes_the_double_file_once_whichever_episode_is_asked(self) -> None:
        place = MovePlace(id=1, name="Elsewhere", shows_folder="\\\\nas\\Multimedia\\Other")
        for number in (3, 4):
            with self.subTest(episode=number):
                engine = MoveEngine()
                places = FakePlaces()
                places.found = {1: place}
                service = MoveToService(places, self.files, lambda: engine, lambda unit: False, ledger=self.tmp / f"m{number}.json")
                self.addAsyncCleanup(service.aclose)
                what = What("episode", TMDB, season=1, episode=number)
                look = await service.look(what, 1, person=1)
                self.assertEqual(look.files, 1)
                job = await service.start(what, 1, "skip", person=1)
                await self.finished(service, job)
                ((items, *_rest),) = engine.moves
                self.assertEqual([(i.path, i.episode, i.episode_end) for i in items], [(DOUBLE, 3, 4)])


if __name__ == "__main__":
    unittest.main()
