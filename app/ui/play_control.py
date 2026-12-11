"""▶ Play in the info windows (app/ui/movie_details.py, app/ui/show_details.py): a title that is
in Plex plays in AirGrabber's own player (`MediaPlayerHost`, app/ui/media_player.py, one per
app), which finds its file through MediaForge's Series / Movies folders (app/services/playback.py)
and falls back to VLC itself.

`play_button` is the buttons row's outlined "▶ Play" (tip "Play it on this PC", or the show
window's "Play S04E08 on this PC"); `episode_play_button` an episode row's compact outlined ▶ (the
show window's rows, same tip). `Play` hands a play to the player and says "▶ Finding …" on the
status bar; how it went the player says there itself.
A film plays at once (its video read from Plex first, `PlaybackService.film_video`: a problem
there is said instead; one look at a time per window). In a show's window each playable
episode's row plays it (`Play.episode`, with the show's whole list for the player's next one)
and the header's ▶ Play the next unwatched one at once (`Play.next_up`: the window's list, or,
while it has none, read first; Plex not answering is said on the status bar). The Library
page's show cards open the EpisodePicker (`Play.pick`):
borderless in AirGrabber's dialog look, its seasons as chips and the season's episodes as rows
("E03 · Title", a muted ✓ on a watched one, a thin progress line under one Plex has a place in:
`0 < view_offset_ms < 90 %` of its length, a small muted "Downloaded" on one that plays from the
user's own folders beside Plex; without Plex they are the library and no row says it), the next unwatched one (`playback.next_episode`) selected and scrolled into
view. A show's episodes are Plex's and the folders' together (`ShowTitles`, one list). Each picker reads the episodes from Plex again; a list read
less than EPISODES_TTL_S ago (`PlaybackService.kept_episodes`) shows at once meanwhile and is
redrawn when Plex's answer differs (the season and selection kept once the user chose one), and
stays when Plex doesn't answer. A click on a row, or Enter on the selection, plays it with the
whole list (the player's next episode) and closes the window; Up / Down move the selection;
Escape and ✕ close it.

`Play.resume` is the Library page's Continue watching card: where Plex left it, without the
Resume prompt (`MediaPlayerHost.play(ask_resume=False)`), an episode with its show's episodes.
"""

from __future__ import annotations

import asyncio
import logging
import tkinter as tk
from collections.abc import Awaitable, Callable, Sequence
from typing import TYPE_CHECKING, Any, Protocol

import customtkinter as ctk

from app.i18n import N_, t
from app.models.plex import PlexContinue, PlexTitle, PlexVideo
from app.services.folder_library.playing import is_folder_video
from app.services.playback import (
    FINDING_TEXT,
    PlayOutcome,
    PlayProblem,
    ShowTitles,
    episode_name,
    next_episode,
)
from app.services.plex import PlexError
from app.ui import library_words, theme
from app.ui.borderless import make_borderless
from app.ui.branding import set_window_icon
from app.ui.dialog_kit import (
    CLOSE_CLEARANCE,
    DETAIL_SIZE,
    LINE_GAP,
    PAD_X,
    PAD_Y,
    activate_later,
    heading_row,
    place_over,
    text_label,
)
from app.ui.media_player import WATCHED_SHARE  # the player marks it watched there: no line
from app.ui.scrollable import ScrollableFrame
from app.ui.send_to_phone import (
    LOADING_TEXT,
    NO_EPISODES_TEXT,
    PLEX_AWAY_TEXT,
    season_text,
)
from app.ui.tasks import spawn
from app.ui.tooltip import add_tooltip

if TYPE_CHECKING:
    from app.services.playback import PlaybackService
    from app.ui.views.base import StatusReporter

log = logging.getLogger(__name__)

PLAY_TEXT = N_("▶ Play")
PLAY_TIP = N_("Play it on this PC")
PLAY_NEXT_TIP = N_("Play {code} on this PC")  # a show window's ▶ Play: the next unwatched one
PICK_TEXT = N_("Choose an episode to play.")
DOWNLOADED_CUE = N_("Downloaded")  # a picker row whose episode plays from the user's own folders
WATCHED_MARK = "✓"
PLAY_WIDTH = 100
EPISODE_PLAY_WIDTH = 36  # an episode row's ▶
STATUS_MS = 8000  # how long the status bar keeps what Play said
WIDTH = 460  # the picker's list (CTk units)
LIST_HEIGHT = 340
ROW_HEIGHT = 32
CHIP_WIDTH = 92
CHIP_HEIGHT = 30
CHIPS_PER_ROW = 4
PROGRESS_HEIGHT = 3  # the progress line under a row Plex has a place in
NEXT_WAIT_S = 3.0  # Continue watching: the show's episodes (the next one) by then, or played alone


class PlayerHost(Protocol):
    """MediaPlayerHost's `play` (app/ui/media_player.py; tests pass fakes)."""

    def play(
        self,
        title: PlexTitle,
        video: PlexVideo,
        *,
        episodes: Sequence[PlexVideo] = (),
        ask_resume: bool = True,
    ) -> None: ...


def play_button(
    master: Any,
    command: Callable[[], None],
    *,
    height: int,
    font_size: int = 15,
    radius: int = 8,
    tip: str | None = None,
) -> ctk.CTkButton:
    """The buttons row's outlined "▶ Play", as tall as the row's other buttons; `tip` (else
    "Play it on this PC")."""
    button = ctk.CTkButton(
        master,
        text=t(PLAY_TEXT),
        width=PLAY_WIDTH,
        height=height,
        corner_radius=radius,
        font=theme.font(font_size, bold=True),
        fg_color="transparent",
        hover_color=theme.HOVER,
        text_color=theme.BUTTON_TEXT,
        text_color_disabled=theme.TEXT_MUTED,
        border_width=1,
        border_color=theme.EDGE,
        command=command,
    )
    add_tooltip(button, tip if tip is not None else t(PLAY_TIP))
    return button


def episode_play_button(
    master: Any, command: Callable[[], None], *, height: int, font_size: int, radius: int
) -> ctk.CTkButton:
    """An episode row's compact outlined ▶ (the show window), as tall as the row's buttons."""
    button = ctk.CTkButton(
        master,
        text="▶",
        width=EPISODE_PLAY_WIDTH,
        height=height,
        corner_radius=radius,
        font=theme.font(font_size, bold=True),
        fg_color="transparent",
        hover_color=theme.HOVER,
        text_color=theme.BUTTON_TEXT,
        border_width=1,
        border_color=theme.EDGE,
        command=command,
    )
    add_tooltip(button, t(PLAY_TIP))
    return button


def episode_code(video: PlexVideo) -> str:
    """"S04E08" ("S04" without a number, "" without a season)."""
    return episode_name("", video)


def next_tip(episodes: Sequence[PlexVideo] | None) -> str:
    """A show window's ▶ Play tip: "Play S04E08 on this PC" for the next unwatched one, "Play it
    on this PC" while the list isn't known."""
    video = next_episode(episodes) if episodes else None
    code = episode_code(video) if video is not None else ""
    return t(PLAY_NEXT_TIP, code=code) if code else t(PLAY_TIP)


def episode_line(video: PlexVideo) -> str:
    """"E03 · Title" (the picker's row)."""
    code = f"E{video.episode:02d}" if video.episode is not None else ""
    return " · ".join(part for part in (code, video.title) if part)


def watched_share(video: PlexVideo) -> float | None:
    """How far Plex says `video` was watched (0-1) when the picker draws its progress line:
    begun and below WATCHED_SHARE of a known length; else None."""
    duration = video.duration_ms
    if duration <= 0 or not 0 < video.view_offset_ms < duration * WATCHED_SHARE:
        return None
    return video.view_offset_ms / duration


class Play:
    """One window's ▶ Play: hands a play to the app's player (see the module docstring)."""

    def __init__(
        self, playback: PlaybackService, player: PlayerHost, status: StatusReporter
    ) -> None:
        self._playback = playback
        self._player = player
        self._status = status
        self._task: asyncio.Task[None] | None = None
        self.picker: EpisodePicker | None = None

    @property
    def busy(self) -> bool:
        """A film's video (or a show's episodes, `next_up`) is still being read."""
        return self._task is not None and not self._task.done()

    def film(self, title: PlexTitle, *, both: bool = False) -> None:
        """Play a film at once (a second click while Plex is asked does nothing). `both`: the
        one list's card of a film in Plex and in the folders: the folders' copy plays, Plex's
        when that file isn't there."""
        if self.busy:
            return
        self._report(t(FINDING_TEXT, name=title.title), None)
        self._task = spawn(self._film(title, both=both), name="play")

    async def _film(
        self, title: PlexTitle, *, ask_resume: bool = True, both: bool = False
    ) -> None:
        if both:
            title = await self._playback.film(title.tmdb_id, title.imdb_id) or title
        found = await self._playback.film_video(title)
        if isinstance(found, PlayOutcome):
            self._report(found.text, STATUS_MS)
            return
        self._player.play(title, found, ask_resume=ask_resume)

    def resume(self, item: PlexContinue) -> None:
        """A Continue watching card (the Library page): play it where Plex left it, without the
        Resume prompt (the card says where). A film at once (its file read from Plex first when
        the card's item names none); an episode with its show's episodes for the next one (kept
        ones, else read within NEXT_WAIT_S; without them it plays alone). A second click while
        that is read does nothing."""
        if self.busy:
            return
        title, video = item.title, item.video
        if title.kind == "movie":
            self._report(t(FINDING_TEXT, name=title.title), None)
            if video.file:
                self._player.play(title, video, ask_resume=False)
            else:
                self._task = spawn(self._film(title, ask_resume=False), name="play")
            return
        self._report(t(FINDING_TEXT, name=episode_name(title.title, video)), None)
        self._task = spawn(self._resume_episode(title, video), name="play")

    async def _resume_episode(self, title: PlexTitle, video: PlexVideo) -> None:
        episodes = self._playback.kept_episodes(title) or []
        if not episodes:
            try:
                async with asyncio.timeout(NEXT_WAIT_S):
                    episodes = await self._playback.episodes(title)
            except (PlexError, TimeoutError) as exc:
                log.info("Play: the show's episodes didn't read (%s)", type(exc).__name__)
        if not video.file:  # Plex's item named none: the file from the show's list
            listed = next((one for one in episodes if one.key == video.key), None)
            if listed is None or not listed.file:
                name = episode_name(title.title, video)
                self._report(PlayOutcome(name, "show", problem=PlayProblem.NO_FILE).text, STATUS_MS)
                return
            video = video.model_copy(update={"file": listed.file})
        self._player.play(title, video, episodes=episodes, ask_resume=False)

    def episode(self, title: PlexTitle, video: PlexVideo, episodes: Sequence[PlexVideo]) -> None:
        """Play an episode of the show whose `episodes` (all of them, in order) give the next."""
        self._report(t(FINDING_TEXT, name=episode_name(title.title, video)), None)
        self._player.play(title, video, episodes=episodes)

    def next_up(
        self, titles: ShowTitles | PlexTitle, episodes: Sequence[PlexVideo] | None = None
    ) -> None:
        """A show window's ▶ Play: the next unwatched episode (`next_episode`) at once, with the
        whole list. Without `episodes` (not read yet, or Plex didn't answer) they are read
        first: Plex not answering, or no episode, is said on the status bar. A second click
        while that is read does nothing."""
        both = titles if isinstance(titles, ShowTitles) else ShowTitles.of(titles)
        title = both.main
        video = next_episode(episodes) if episodes else None
        if episodes and video is not None:
            self.episode(title, video, episodes)
            return
        if self.busy:
            return
        self._report(t(FINDING_TEXT, name=title.title), None)
        self._task = spawn(self._next_up(both), name="play")

    async def _next_up(self, both: ShowTitles) -> None:
        title = both.main
        try:
            episodes = await self._playback.episodes(both)
        except PlexError as exc:
            log.info("Play: the show's episodes didn't read (%s)", type(exc).__name__)
            away = PlayOutcome(title.title, "show", problem=PlayProblem.PLEX_AWAY)
            self._report(away.text, STATUS_MS)
            return
        video = next_episode(episodes)
        if video is None:
            self._report(t(NO_EPISODES_TEXT), STATUS_MS)
            return
        self.episode(title, video, episodes)

    def pick(self, master: Any, titles: ShowTitles | PlexTitle) -> EpisodePicker:
        """A show: the episode picker (the Library page's show cards; one per page, an open
        one is raised), its episodes from Plex and the folders together (`titles`)."""
        picker = self.picker
        if picker is not None and picker.winfo_exists():
            picker.lift()
            picker.focus_force()
            return picker
        both = titles if isinstance(titles, ShowTitles) else ShowTitles.of(titles)
        title = both.main
        playback = self._playback

        async def episodes(_title: PlexTitle) -> list[PlexVideo]:
            return await playback.episodes(both)

        self.picker = EpisodePicker(
            master,
            title,
            episodes=episodes,
            kept=lambda _title: playback.kept_episodes(both),
            on_play=lambda video, listed: self.episode(title, video, listed),
        )
        return self.picker

    def _report(self, text: str, clear_after_ms: int | None) -> None:
        try:  # the status bar belongs to the main window, which may be gone by now
            self._status(text, clear_after_ms=clear_after_ms)
        except tk.TclError:
            pass

    async def settled(self) -> None:
        """Wait for a film's look at Plex (tests)."""
        if self._task is not None and not self._task.done():
            await asyncio.wait({self._task})

    def close(self) -> None:
        """The window closes: its picker goes too; a play under way goes on in the player."""
        if self.picker is not None and self.picker.winfo_exists():
            self.picker.close()
        self.picker = None


class EpisodePicker(ctk.CTkToplevel):
    """Which episode of a show ▶ Play plays (see the module docstring)."""

    def __init__(
        self,
        master: Any,
        title: PlexTitle,
        *,
        episodes: Callable[[PlexTitle], Awaitable[list[PlexVideo]]],
        on_play: Callable[[PlexVideo, Sequence[PlexVideo]], None],
        kept: Callable[[PlexTitle], list[PlexVideo] | None] | None = None,
    ) -> None:
        """`on_play(video, episodes)`: the episode chosen, with every episode of the show;
        `kept`: the list read a moment ago, shown while `episodes` reads it again."""
        super().__init__(master, fg_color=theme.BG)
        self.title(title.title)
        set_window_icon(self)
        self.resizable(False, False)
        self.transient(master)
        self.protocol("WM_DELETE_WINDOW", self.close)
        self._item = title
        self._read = episodes
        self._on_play = on_play
        self._videos: list[PlexVideo] = []
        self._chosen = False  # the user picked a season or moved the selection
        self.season: int | None = None
        self.selected: PlexVideo | None = None
        self.chips: dict[int | None, ctk.CTkButton] = {}
        self.rows: dict[str, ctk.CTkButton] = {}  # by an episode's key
        self.progress: dict[str, ctk.CTkProgressBar] = {}  # the rows with a progress line
        self.cues: dict[str, ctk.CTkLabel] = {}  # the rows of folder episodes: "Downloaded"
        body = ctk.CTkFrame(self, fg_color="transparent")
        body.pack(fill="both", expand=True, padx=PAD_X, pady=PAD_Y)
        ctk.CTkFrame(body, width=WIDTH, height=1, fg_color="transparent").pack()
        heading = heading_row(body, title.title, right_room=CLOSE_CLEARANCE)
        heading.pack(fill="x")
        self.note = text_label(
            body, t(LOADING_TEXT), size=DETAIL_SIZE, color=theme.TEXT_MUTED, wraplength=WIDTH
        )
        self.note.pack(anchor="w", pady=(LINE_GAP, 0))
        self._chip_row = ctk.CTkFrame(body, fg_color="transparent")
        self._chip_row.pack(fill="x", pady=(LINE_GAP + 4, 0))
        self._list = ScrollableFrame(body, fg_color="transparent", width=WIDTH, height=LIST_HEIGHT)
        self._list.pack(fill="both", expand=True, pady=(LINE_GAP, 0))
        self._list.grid_columnconfigure(0, weight=1)
        self.bind("<Escape>", lambda _event: self.close())
        self.bind("<Return>", lambda _event: self.play_selected())
        self.bind("<KP_Enter>", lambda _event: self.play_selected())
        self.bind("<Up>", lambda _event: self.move(-1))
        self.bind("<Down>", lambda _event: self.move(1))
        self.borderless = make_borderless(self, drag_widgets=(self, body, heading))
        place_over(self, master)
        activate_later(self)
        shown = kept(title) if kept is not None else None
        if shown:
            self._show(shown)
        self._task: asyncio.Task[None] | None = spawn(self._load(), name="play-episodes")

    async def _load(self) -> None:
        try:
            videos = await self._read(self._item)
        except PlexError as exc:
            log.info("Play: the episodes didn't read (%s)", type(exc).__name__)
            if self.winfo_exists() and not self._videos:  # a kept list stays on screen
                self.note.configure(text=t(PLEX_AWAY_TEXT))
            return
        if not self.winfo_exists() or videos == self._videos:
            return
        self._show(videos)

    def _show(self, videos: list[PlexVideo]) -> None:
        """Draw `videos`: the next one's season with it selected, or, when the user chose
        already, their season and selection where they still are."""
        season, selected = self.season, self.selected
        self._videos = videos
        for chip in self.chips.values():
            chip.destroy()
        self.chips = {}
        chosen = next_episode(videos)
        if chosen is None:
            for row in self.rows.values():
                row.master.destroy()
            self.rows, self.progress, self.cues, self.selected = {}, {}, {}, None
            self._chip_row.pack_forget()  # no chips: no empty gap above the list
            self.note.configure(text=t(NO_EPISODES_TEXT))
            return
        self.note.configure(text=t(PICK_TEXT))
        self._build_chips()
        if self._chosen and season in self._seasons():
            again = next((one for one in videos if selected and one.key == selected.key), None)
            self.choose_season(season, select=again)
        else:
            self.choose_season(chosen.season, select=chosen)

    async def loaded(self) -> None:
        """Wait for the episodes (tests)."""
        if self._task is not None and not self._task.done():
            await asyncio.wait({self._task})

    # -- seasons -----------------------------------------------------------------------------

    def _seasons(self) -> list[int | None]:
        seasons: list[int | None] = []
        for video in self._videos:  # in order: the specials last (PlexService.show_videos)
            if video.season not in seasons:
                seasons.append(video.season)
        return seasons

    def _build_chips(self) -> None:
        seasons = self._seasons()
        if len(seasons) < 2:
            self._chip_row.pack_forget()  # one season: nothing to choose
            return
        if not self._chip_row.winfo_manager():  # hidden for a list with one season
            self._chip_row.pack(fill="x", pady=(LINE_GAP + 4, 0), before=self._list)
        for index, season in enumerate(seasons):
            chip = ctk.CTkButton(
                self._chip_row,
                text=season_text(season),
                width=CHIP_WIDTH,
                height=CHIP_HEIGHT,
                corner_radius=CHIP_HEIGHT // 2,
                font=theme.font(13),
                command=lambda s=season: self._choose(s),
                **theme.choice_colors(False),
            )
            chip.grid(
                row=index // CHIPS_PER_ROW, column=index % CHIPS_PER_ROW, padx=(0, 6), pady=(0, 6)
            )
            self.chips[season] = chip

    def _choose(self, season: int | None) -> None:
        self._chosen = True
        self.choose_season(season)

    def choose_season(self, season: int | None, *, select: PlexVideo | None = None) -> None:
        """Show a season's episodes, `select` (else its next unwatched one) selected."""
        self.season = season
        for chip_season, chip in self.chips.items():
            chip.configure(**theme.choice_colors(chip_season == season))
        for row in self.rows.values():
            row.master.destroy()
        self.rows = {}
        self.progress = {}
        self.cues = {}
        shown = self._shown()
        for index, video in enumerate(shown):
            self._row(index, video)
        self.select(select if select in shown else next_episode(shown))

    def _shown(self) -> list[PlexVideo]:
        return [video for video in self._videos if video.season == self.season]

    def _row(self, index: int, video: PlexVideo) -> None:
        row = ctk.CTkFrame(self._list, fg_color="transparent")
        row.grid(row=index, column=0, sticky="ew", pady=(0, 2))
        row.grid_columnconfigure(0, weight=1)
        button = ctk.CTkButton(
            row,
            text=episode_line(video),
            height=ROW_HEIGHT,
            corner_radius=6,
            anchor="w",
            font=theme.font(DETAIL_SIZE),
            fg_color="transparent",
            hover_color=theme.HOVER,
            text_color=theme.BUTTON_TEXT,
            command=lambda: self.play(video),
        )
        button.grid(row=0, column=0, sticky="ew")
        # It plays from the user's own folders: said only beside Plex (alone they are the library).
        if is_folder_video(video) and not library_words.folders():
            cue = ctk.CTkLabel(
                row, text=t(DOWNLOADED_CUE), font=theme.font(12), text_color=theme.TEXT_MUTED
            )
            cue.grid(row=0, column=1, padx=(4, 0))
            self.cues[video.key] = cue
        ctk.CTkLabel(
            row,
            text=WATCHED_MARK if video.watched else "",
            width=24,
            font=theme.font(DETAIL_SIZE),
            text_color=theme.TEXT_MUTED,
        ).grid(row=0, column=2, padx=(4, 0))
        self.rows[video.key] = button
        share = watched_share(video)
        if share is not None:  # under the row's text, as wide as its button
            bar = ctk.CTkProgressBar(
                row,
                height=PROGRESS_HEIGHT,
                corner_radius=1,
                border_width=0,
                fg_color=theme.PLACEHOLDER,
                progress_color=theme.ACCENT,
            )
            bar.set(share)
            bar.grid(row=1, column=0, sticky="ew", padx=10, pady=(0, 2))
            self.progress[video.key] = bar

    # -- choosing ----------------------------------------------------------------------------

    def select(self, video: PlexVideo | None) -> None:
        """Mark `video`'s row as the selection and scroll it into view."""
        self.selected = video
        for key, button in self.rows.items():
            chosen = video is not None and key == video.key
            if chosen:
                button.configure(fg_color=theme.ROW_SELECTED, hover_color=theme.SELECTED_HOVER)
            else:
                button.configure(fg_color="transparent", hover_color=theme.HOVER)
        if video is not None:
            self.after_idle(self._scroll_to, video.key)

    def _scroll_to(self, key: str) -> None:
        button = self.rows.get(key)
        if button is None or not button.winfo_exists():
            return
        try:
            canvas = self._list._parent_canvas  # CTk has no scroll API
            box = canvas.bbox("all")
            if not box or box[3] <= 0:
                return
            row = button.master
            top, height = row.winfo_y(), row.winfo_height()
            seen_top = canvas.canvasy(0)
            seen_bottom = seen_top + canvas.winfo_height()
            if top < seen_top or top + height > seen_bottom:
                canvas.yview_moveto(max(0, top - height) / box[3])
        except tk.TclError:
            pass

    def move(self, step: int) -> None:
        """Up / Down: the row above or below the selection."""
        shown = self._shown()
        if not shown:
            return
        self._chosen = True
        index = shown.index(self.selected) if self.selected in shown else -step
        self.select(shown[max(0, min(len(shown) - 1, index + step))])

    def play_selected(self) -> None:
        if self.selected is not None:
            self.play(self.selected)

    def play(self, video: PlexVideo) -> None:
        """Play `video` and close the picker."""
        videos = list(self._videos)
        self.close()
        self._on_play(video, videos)

    def close(self) -> None:
        if self._task is not None:
            self._task.cancel()
        if self.winfo_exists():
            self.destroy()

