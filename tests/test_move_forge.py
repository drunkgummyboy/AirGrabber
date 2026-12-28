"""AirGrabber's meeting points with MediaForge for "Move to …" (app/services/move_forge.py): the rules' folders for the
first place, and the engine over MediaForge's `MoveTo` (a fake carrying MediaForge's real types): what is
handed over, what comes back, and the two exceptions. Never a real MediaForge run."""

from __future__ import annotations

import asyncio
import unittest
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from app.forge.core import move_to as forge
from app.forge.core.rules import rules_from_settings, watched_folders
from app.forge.models.media import MediaKind
from app.forge.models.rules import RuleTarget
from app.forge.models.settings import ForgeSettings
from app.services.move_forge import ForgeMoveEngine, ForgeRules, forge_engine
from app.services.move_to import EngineBusy, EngineItem, PlaceTimeout

SERIES = "\\\\nas\\Multimedia\\Series"
MOVIES = "\\\\nas\\Multimedia\\Movies"
ITEM = EngineItem("\\\\nas\\Down\\S\\S01E01.mkv", "episode", 95396, 1, 1, None, "\\\\nas\\Down")


class Runtime:
    def __init__(self, settings: ForgeSettings | None) -> None:
        self.services: Any = None
        if settings is not None:
            rules = rules_from_settings(settings)
            self.services = SimpleNamespace(
                settings=SimpleNamespace(current=settings),
                rules=SimpleNamespace(
                    current=tuple(rules), watched_folders=lambda: watched_folders(rules, settings)
                ),
            )


class RulesTests(unittest.IsolatedAsyncioTestCase):
    async def test_not_running_is_none(self) -> None:
        self.assertIsNone(await ForgeRules(Runtime(None)).folders())  # type: ignore[arg-type]

    async def test_the_owners_shape_watched_folders_and_the_two_library_folders(self) -> None:
        settings = ForgeSettings(
            watch_folders=["\\\\nas\\Multimedia\\Series\\1.gezien, te sorteren"],
            series_folder=SERIES, movies_folder=MOVIES,
        )
        found = await ForgeRules(Runtime(settings)).folders()  # type: ignore[arg-type]
        assert found is not None
        self.assertEqual((found.shows, found.films), ((SERIES,), (MOVIES,)))
        self.assertIn("\\\\nas\\Multimedia\\Series\\1.gezien, te sorteren", found.watched)

    async def test_the_rule_for_airgrabbers_downloads_says_where_they_land(self) -> None:
        settings = ForgeSettings(watch_folders=["D:\\Seen"])  # no library folders set: each rule names its own
        runtime = Runtime(settings)
        seen, downloads = runtime.services.rules.current
        self.assertTrue(downloads.airgrabber)

        def to(rule: Any, shows: str, films: str) -> Any:
            return rule.model_copy(update={
                "shows": RuleTarget(preset="Series (Folder)", to="folder", folder=shows),
                "films": RuleTarget(preset="Movie (Folder)", to="folder", folder=films),
            })

        rules = (to(downloads, "D:\\New\\series", "D:\\New\\movies"), to(seen, SERIES, MOVIES))
        runtime.services.rules = SimpleNamespace(current=rules, watched_folders=lambda: ["D:\\Seen"])
        found = await ForgeRules(runtime).folders()  # type: ignore[arg-type]
        assert found is not None
        self.assertEqual(found.landing, ("D:\\New\\series", "D:\\New\\movies"))
        self.assertEqual(found.shows, ("D:\\New\\series", SERIES))
        self.assertEqual(found.films, ("D:\\New\\movies", MOVIES))

    async def test_a_rule_with_its_own_folder_adds_it_a_stays_rule_and_an_off_rule_do_not(self) -> None:
        settings = ForgeSettings(watch_folders=["D:\\In", "D:\\In2"], series_folder=SERIES, movies_folder=MOVIES)
        runtime = Runtime(settings)
        first, second, *_ = runtime.services.rules.current
        own = first.model_copy(update={"shows": RuleTarget(preset="Series (Folder)", to="folder", folder="D:\\Own")})
        stays = second.model_copy(update={"stays": True})
        off = runtime.services.rules.current[2].model_copy(
            update={"on": False, "films": RuleTarget(preset="Movie (Folder)", to="folder", folder="D:\\Off")}
        )
        runtime.services.rules = SimpleNamespace(current=(own, stays, off), watched_folders=lambda: [])
        found = await ForgeRules(runtime).folders()  # type: ignore[arg-type]
        assert found is not None
        self.assertEqual(sorted(found.shows), sorted([SERIES, "D:\\Own"]))
        self.assertEqual(found.films, (MOVIES,))


class FakeMoveTo:
    def __init__(self) -> None:
        self.auto = SimpleNamespace(parts=SimpleNamespace(run_lock=asyncio.Lock()))
        self.requests: list[forge.MoveRequest] = []
        self.verdict = forge.Verdict.GO
        self.raises: Exception | None = None
        self.result = forge.MoveResult(moved=1, replaced=0, run_id=12)

    async def look(self, request: forge.MoveRequest) -> forge.MoveLook:
        if self.raises:
            raise self.raises
        self.requests.append(request)
        return forge.MoveLook(tuple(
            forge.ItemLook(item, self.verdict, "Name.mkv", "720p", "1080p") for item in request.items
        ))

    async def move(self, request: forge.MoveRequest, on_progress: Any, cancel: Any) -> forge.MoveResult:
        if self.raises:
            raise self.raises
        self.requests.append(request)
        on_progress(forge.MoveProgress(1, 2, 0.25))
        self.cancel = cancel
        return self.result


class EngineTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self.forge = FakeMoveTo()
        self.engine = ForgeMoveEngine(self.forge)  # type: ignore[arg-type]

    async def test_look_hands_over_forges_own_types_and_gives_back_ours(self) -> None:
        self.forge.verdict = forge.Verdict.THERE_ALREADY
        (looked,) = await self.engine.look([ITEM], SERIES, "", "ask")
        self.assertEqual((looked.item, looked.verdict, looked.have, looked.new), (ITEM, "there_already", "720p", "1080p"))
        request = self.forge.requests[0]
        self.assertEqual((request.shows_folder, request.films_folder, request.taken), (Path(SERIES), None, "ask"))
        sent = request.items[0]
        self.assertEqual(
            (sent.path, sent.kind, sent.tmdb_id, sent.season, sent.episode, sent.episode_end, sent.root),
            (Path(ITEM.path), MediaKind.EPISODE, 95396, 1, 1, None, Path("\\\\nas\\Down")),
        )

    async def test_a_film_without_a_root(self) -> None:
        film = EngineItem("D:\\In\\m.mkv", "movie", 603, None, None, None, None)
        await self.engine.look([film], "", MOVIES, "skip")
        sent = self.forge.requests[0].items[0]
        self.assertEqual((sent.kind, sent.root, self.forge.requests[0].taken), (MediaKind.MOVIE, None, "skip"))

    async def test_move_reports_progress_and_the_result_in_our_words(self) -> None:
        seen: list[tuple[int, int, float]] = []
        self.forge.result = forge.MoveResult(
            moved=1, replaced=1, failed=(forge.Failed(forge.MoveItem(Path("x"), MediaKind.MOVIE, 1), "Full."),),
            cancelled=True, run_id=12,
        )
        cancel = asyncio.Event()
        result = await self.engine.move([ITEM], SERIES, MOVIES, "replace", lambda *a: seen.append(a), cancel)
        self.assertEqual(seen, [(1, 2, 0.25)])
        self.assertEqual((result.moved, result.replaced, result.failed, result.cancelled, result.run_id),
                         (1, 1, ("Full.",), True, 12))
        self.assertIs(self.forge.cancel, cancel)

    async def test_the_two_exceptions(self) -> None:
        self.forge.raises = forge.MoveBusy()
        with self.assertRaises(EngineBusy):
            await self.engine.move([ITEM], SERIES, "", "ask", lambda *a: None, asyncio.Event())
        self.forge.raises = forge.PlaceNotAnswering()
        with self.assertRaises(PlaceTimeout):
            await self.engine.move([ITEM], SERIES, "", "ask", lambda *a: None, asyncio.Event())
        with self.assertRaises(PlaceTimeout):
            await self.engine.look([ITEM], SERIES, "", "ask")

    async def test_busy_is_forges_run_lock(self) -> None:
        self.assertFalse(self.engine.busy())
        await self.forge.auto.parts.run_lock.acquire()
        self.assertTrue(self.engine.busy())

    async def test_the_engine_is_there_only_once_forge_runs(self) -> None:
        runtime = SimpleNamespace(services=None)
        current = forge_engine(runtime)  # type: ignore[arg-type]
        self.assertIsNone(current())
        runtime.services = SimpleNamespace(move_to=self.forge)
        self.assertIsInstance(current(), ForgeMoveEngine)


if __name__ == "__main__":
    unittest.main()
