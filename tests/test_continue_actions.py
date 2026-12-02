"""Continue watching's Mark as watched and Remove (PlexLibraryService.continue_watched /
continue_removed; owner's request 2026-12-01): Plex's card goes to Plex, a folder video's to the
person's place; fakes only, nothing reaches Plex or a folder."""

from __future__ import annotations

import unittest
from typing import Any, cast
from unittest import mock

from app.models.plex import PlexContinue, PlexTitle, PlexVideo
from app.services.notices import Notices
from app.services.plex import PlexError
from app.services.plex_library import PlexLibraryService

ARK = PlexTitle(kind="show", key="1001", title="The Ark")
HEAT = PlexTitle(kind="movie", key="folder:movie:949", title="Heat", tmdb_id=949)
ON_PLEX = PlexContinue(title=ARK, video=PlexVideo(key="7122", file="/v/1.mkv", season=1, episode=2))
IN_FOLDER = PlexContinue(title=HEAT, video=PlexVideo(key="movie:949", file=r"D:\Films\Heat.mkv"))


class ContinueActionsTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.plex: Any = mock.Mock()
        self.plex.connected = True
        self.plex.mark_watched = mock.AsyncMock()
        self.plex.remove_from_continue_watching = mock.AsyncMock()
        self.folders: Any = mock.Mock()
        self.folders.on = True
        self.folders.mark_watched = mock.AsyncMock()
        self.folders.clear_place = mock.AsyncMock()
        self.service = PlexLibraryService(
            cast(Any, self.plex), mock.Mock(), folders=self.folders, person=lambda: 2
        )
        self.changes: list[None] = []
        self.service.on_continue_change(lambda: self.changes.append(None))

    async def test_a_plex_card_goes_to_plex(self) -> None:
        await self.service.continue_watched(ON_PLEX, profile_id=5)
        self.plex.mark_watched.assert_awaited_once_with("7122")
        await self.service.continue_removed(ON_PLEX, profile_id=5)
        self.plex.remove_from_continue_watching.assert_awaited_once_with("7122")
        self.folders.mark_watched.assert_not_awaited()
        self.folders.clear_place.assert_not_awaited()
        self.assertEqual(len(self.changes), 2)

    async def test_a_folder_video_goes_to_the_persons_place(self) -> None:
        await self.service.continue_watched(IN_FOLDER, profile_id=5)
        self.folders.mark_watched.assert_awaited_once_with(IN_FOLDER.video, profile_id=5)
        await self.service.continue_removed(IN_FOLDER)  # the window: the PC's selected person
        self.folders.clear_place.assert_awaited_once_with("movie:949", profile_id=2)
        self.plex.mark_watched.assert_not_awaited()
        self.plex.remove_from_continue_watching.assert_not_awaited()
        self.assertEqual(len(self.changes), 2)

    async def test_plex_not_answering_raises_and_tells_no_one(self) -> None:
        self.plex.remove_from_continue_watching.side_effect = PlexError("down")
        with self.assertRaises(PlexError):
            await self.service.continue_removed(ON_PLEX)
        self.assertEqual(self.changes, [])

    async def test_the_folders_off_change_nothing(self) -> None:
        self.folders.on = False
        await self.service.continue_watched(IN_FOLDER)
        self.folders.mark_watched.assert_not_awaited()
        self.assertEqual(self.changes, [])

    async def test_the_log_never_names_a_title_or_key(self) -> None:
        with self.assertLogs("app", "INFO") as logs:
            await self.service.continue_watched(ON_PLEX)
            await self.service.continue_removed(IN_FOLDER)
        text = "\n".join(logs.output)
        for secret in ("The Ark", "Heat", "7122", "949"):
            self.assertNotIn(secret, text)

    def test_the_notice(self) -> None:
        notices = Notices()
        notices.post_continue_changed()
        [notice] = notices.after(0)
        self.assertEqual((notice.kind, notice.values), ("continue_changed", {}))
