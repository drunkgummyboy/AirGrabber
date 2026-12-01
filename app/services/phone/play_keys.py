"""What ▶ Play and Send to phone take for a title the info windows show (contract
docs/companion/2026-11-30-old-window-contract.md, §19; hello's `"title_more": true`), found as the window finds it
(app/services/playback.py's `PlaybackService.film` / `show` / `episodes`), never by a title's name:

- a film's `play_key`: what ▶ Play plays (`/v1/play/{key}`): the folders' copy when both have it ("movie:<tmdb>"),
  else Plex's ("plex:<ratingKey>"); its `plex_key`: Plex's ratingKey when Plex has it (Send to phone's key);
- a series' episodes' `play_key`s, by (season, episode), from Plex and the folders together; Plex's list is waited
  for at most EPISODE_KEYS_WAIT_S (a slow Plex leaves them out: the page doesn't wait for it);
- a series' own keys (added 2026-12-01): the top ▶ Play's episode (`next_episode`: the first unwatched one, the
  device's person's marks), and Send to phone's title keys: Plex's (`plex_key`) and the folders' (`folder_key`, as
  `/v1/library` gives it), whichever it is in.

Without a library none. Logs nothing (the play service logs counts).
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Sequence

from app.models import Show
from app.models.plex import PlexTitle, PlexVideo
from app.services.folder_library.playing import film_item, from_folders, is_folder_video
from app.services.playback import PlaybackService, ShowTitles, next_episode
from app.services.plex import PlexError

PLEX_PREFIX = "plex:"  # /v1/play's (play.py)
EPISODE_KEYS_WAIT_S = 8.0


def play_key_of(video: PlexVideo) -> str:
    """A video's `/v1/play/{key}`: a folder video's own item, a Plex video's "plex:<ratingKey>"."""
    return video.key if is_folder_video(video) else f"{PLEX_PREFIX}{video.key}"


def _plex_film(tmdb_id: int, imdb_id: str | None, titles: Sequence[PlexTitle]) -> PlexTitle | None:
    for title in titles:
        if title.kind == "movie" and not from_folders(title) and (
            title.tmdb_id == tmdb_id or (imdb_id is not None and title.imdb_id == imdb_id)
        ):
            return title
    return None


class PlayKeys:
    def __init__(
        self, playback: PlaybackService, plex_titles: Callable[[], Awaitable[list[PlexTitle]]]
    ) -> None:
        """`plex_titles`: Plex's last check's titles (PlexService.titles)."""
        self._playback = playback
        self._plex_titles = plex_titles

    async def film(self, tmdb_id: int, imdb_id: str | None) -> tuple[str | None, str | None]:
        """(play_key, plex_key) of a film; None for what isn't there."""
        title = await self._playback.film(tmdb_id, imdb_id)
        play: str | None = None
        if title is not None:
            if from_folders(title) and title.tmdb_id is not None:
                play = film_item(title.tmdb_id)
            else:
                play = f"{PLEX_PREFIX}{title.key}"
        plex = _plex_film(tmdb_id, imdb_id, await self._plex_titles())
        return play, (plex.key if plex is not None else None)

    async def _videos(self, titles: ShowTitles, person: int | None) -> list[PlexVideo]:
        videos = self._playback.kept_episodes(titles, profile_id=person)
        if videos is not None:
            return videos
        try:
            async with asyncio.timeout(EPISODE_KEYS_WAIT_S):
                return await self._playback.episodes(titles, profile_id=person)
        except (PlexError, TimeoutError):
            return []

    async def episodes(self, show: Show, person: int | None = None) -> dict[tuple[int, int], str]:
        """Each episode's play key, by (season, episode); {} when neither place has the show, or
        Plex doesn't answer in time and the folders have none of it."""
        titles = await self._playback.show(show)
        if titles is None:
            return {}
        videos = await self._videos(titles, person)
        return {
            (video.season, video.episode): play_key_of(video)
            for video in videos
            if video.season is not None and video.episode is not None
        }

    async def series(self, show: Show, person: int | None = None) -> dict[str, str | None]:
        """A series' `play_key` (the top ▶ Play: `next_episode` for `person`), `plex_key` and
        `folder_key` (Send to phone's title keys); each None when it isn't there."""
        titles = await self._playback.show(show)
        if titles is None:
            return {"play_key": None, "plex_key": None, "folder_key": None}
        chosen = next_episode(await self._videos(titles, person))
        return {
            "play_key": play_key_of(chosen) if chosen is not None else None,
            "plex_key": titles.plex.key if titles.plex is not None else None,
            "folder_key": titles.folders.key if titles.folders is not None else None,
        }
