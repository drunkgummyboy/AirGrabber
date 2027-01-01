"""The video player's window (app/media_player.py's process; `start_player` / `run_player`).

A borderless window in AirGrabber's dark look, like the trailer window: the video filling it
edge to edge (no frame, the owner's wish), libVLC drawing into `video` (`EngineSeam.attach`),
and the controls floating over the picture.

How the controls float: libVLC draws with Direct3D into a child window of its own inside
`video`, and Tk widgets placed over that child aren't reliably drawn above it (VLC's own
interface keeps its full-screen controls in a separate window for the same reason). So the
controls live in `overlay`, a borderless top-level window owned by this one (above it, hidden
and shown with it, stay-on-top with it) that always covers the video exactly (`_follow`). Its
background is a colour key (KEY_COLOUR): Windows shows the video through it and passes clicks
there on to the video, so only the bar, the pill, buttons and cards show, at OVERLAY_ALPHA. It
hides while the window is dragged, then comes back where the video went. libVLC leaves the mouse
and keys to us (`VlcEngine.attach`), so the pointer moving over the picture and a double click
reach `video`.

What shows: the floating bar's look (owner, 2026-11-21, docs/player/2026-11-21-floating-bar-
design.md): a title pill top left (title, episode line, "Ends at …"; a press moves the window),
a round ✕ top right, and one rounded bar above the bottom edge (`_size_bar`: BAR_SHARE of the
width): [⏮] back 10 s / play-pause / forward 30 s [⏭], elapsed, the seek bar (a time, and the
picture there, app/media_preview.py, under the pointer), remaining, mute and volume, [Episodes],
the Audio and Subtitles menus (Find subtitles…, Always pick: …), Settings (the picture, Fit /
Fill, stay on top, chapters, the sleep timer, the keys), the mini player and full screen. A drag
on the picture moves the window too. They show on any movement or key and hide after
IDLE_S without, AWAY_S once the pointer left the player (`controls_shown`: not while paused
or with the pointer on them). Floating on
their own: the resume prompt (when the app asks and the video doesn't start at the
beginning), Skip intro (inside Plex's intro marker), the next episode countdown (from
`countdown_from`, counted in video time, so it waits while paused) and a Notice line.

VLC's keys (KEYS; round 2): G / H the subtitles and J / K the sound SYNC_STEP_MS earlier / later
(also the menus' "Sync… (G / H)"), [ / ] the speed through SPEEDS and = back to 1×, each with a
QUICK_NOTICE_S notice; they last for the video only. N / P (and ⏮ / ⏭, shown only when the app
gave an episode before or after it) ask for the next (`WantNext(by_hand=True)`) or the previous
episode (`WantPrevious`), A switches Fit ↔ Fill (cropped to the window's shape, made again on a
resize, kept across videos). Esc only leaves full screen or the mini player; Ctrl+W closes.

Round 3 (owner, 2026-11-21, from other players): the More menu (⋯) holds the picture (L:
brighter, brightest; for this run of the player), Fit / Fill, the chapters and the sleep timer;
the Audio menu Clearer voices (D, remembered), the Subtitles menu their size and height
(remembered; libVLC takes these only at its start, so a change starts it afresh and opens the
video again where it was, `_restyle`). The chapters (PgUp / PgDn) are gaps in the seek bar and
named in its time tip. The sleep timer (T steps through it) counts playing time, fades the sound
in its last SLEEP_FADE_S and pauses; "End of this video" pauses at the end instead of the next
episode. A press held still on the picture plays at HOLD_RATE until it is let go. ? or F1 show
the keys (`toggle_shortcuts`). The media keys and a headset's buttons work while another window
is in front (app/media_keys.py, `MediaKey`).

Round 4 (owner, 2026-11-21): "Ends at 23:41" beside the controls (at this speed), the sound up
to VOLUME_MAX, a pause when Windows locks (app/media_keys.py) or the sound output goes away
(app/sound_device.py), the Episodes panel (the Play's list by season; a pick says WantEpisode),
⏮ ⏯ ⏭ under the taskbar preview (app/taskbar_buttons.py, on Tk's wrapper, attached again when
Tk makes a new one) and Skip credits for a video no episode follows (from Plex's credits marker:
to the end, so it ends and counts as watched).

libVLC's end event counts as the end only near it (`played_to_the_end`): it also comes when a
read fails part-way (a share or Wi-Fi gone, a cut-off file), and that video pauses where it
stopped instead (`Position` paused, no `Ended`: it isn't marked watched); Play opens it again
there. After a start past the beginning, a position of 0 is never believed until libVLC has
said another (`_zero_wait`).

The mini player (Ctrl+H as VLC's minimal interface, the top band's button; `toggle_mini`) is
this same window made small, borderless all round and always on top, so the video plays on:
only the picture, and on hover a round play / pause, back to the window, ✕ and a thin seek
strip. It starts in the work area's bottom-right corner (`first_mini`), then where it was last
left; dragged by its picture it sits flush against an edge (or corner) it is let go near or past
(`tuck`), and resized by its edges it goes back to 16:9 once the mouse button is up (`reshape`),
never larger than `mini_most`. Esc, Ctrl+H, the button
or a double click go back to the window; F goes to full screen and from there to the window.

Threads: every engine call runs on the EngineWorker's thread; the stdin reader and libVLC's
end event hand their news over through one queue this window drains every DRAIN_MS. Nothing
off Tk's thread touches Tk. Remembered in the settings file: the window's place and size, the mini
player's (`mini`), stay on top and the volume.
"""

from __future__ import annotations

import ctypes
import functools
import queue
import re
import sys
import threading
import time
import tkinter as tk
import tkinter.font as tkfont
from collections.abc import Callable
from pathlib import Path
from typing import Any, Literal, Protocol

import customtkinter as ctk
from PIL import Image, ImageDraw, ImageTk

from app.media_preview import (
    PreviewFrame,
    PreviewSeam,
    PreviewWorker,
    place_of,
    without_key,
)
from app.media_player import (
    EXIT_CLOSED,
    Dropped,
    LANGUAGES,
    RELEASE_WAIT_S,
    EngineSeam,
    EngineWorker,
    Event,
    Incoming,
    InputEnded,
    Look,
    MediaKey,
    Output,
    OutputLost,
    Outputs,
    Rect,
    SnapshotDone,
    Tick,
    TrackLists,
    VideoEnded,
    VideoSize,
    is_link,
    load_settings,
    read_input,
    save_settings,
    work_area_under_pointer,
)
from app.media_keys import MediaKeysSeam
from app.windows_user import pictures_folder
from app.sound_device import SoundWatchSeam
from app.taskbar_buttons import ThumbButtonsSeam
from app.media_player_logic import (
    BRIGHTNESS,
    COUNTDOWN_S,
    HOLD_MS,
    HOLD_RATE,
    NORMAL_SIZE,
    SLEEP_END,
    SLEEP_STEPS,
    SUBTITLE_SIZES,
    VOLUME_MAX,
    Chapter,
    chapter_index,
    credits_button,
    ends_at,
    chapter_step,
    faded_volume,
    next_sleep,
    JUMP_BACK_MS,
    JUMP_FORWARD_MS,
    KEYS,
    MINI_FLOOR,
    OFF,
    SHAPES,
    SPEEDS,
    WIDE,
    SUBTITLES_OFF,
    SYNC_STEP_MS,
    Track,
    clock,
    controls_shown,
    countdown_from,
    first_geometry,
    first_mini,
    intro_button,
    anchored,
    is_close_key,
    is_mini_key,
    language_key,
    mini_limits,
    mini_most,
    mini_shape,
    next_speed,
    pick_start_audio,
    pick_track,
    played_to_the_end,
    shape_ratio,
    signed_ms,
    speed_text,
    tucked,
)
from app.media_protocol import (
    AlwaysPick,
    Ended,
    FindSubtitles,
    Happened,
    LoadSubtitle,
    Message,
    Notice,
    OpenFile,
    Play,
    Position,
    Ready,
    Stopped,
    Tracks,
    WantEpisode,
    WantNext,
    WantPrevious,
    encode,
)
from app.ui import borderless, theme
from app.ui.branding import PLAYER_ICON_FILE, set_own_icon
from app.ui.missing_control import MenuEntry, PopupMenu
from app.ui.scrollable import ScrollableFrame
from app.ui.tooltip import Tooltip, add_tooltip

DRAIN_MS = 50  # how often the queue from the other threads is emptied
REFRESH_MS = 250  # how often the controls' fading and the notice are checked
REPORT_S = 10.0  # a Position this often while playing (and on every pause and seek)
NOTICE_S = 5.0  # a notice shows this long
QUICK_NOTICE_S = 1.5  # a sync, speed or Fit / Fill change's notice: this long
SCREENSHOT_FOLDER = "Beam"  # inside Windows' Pictures folder
READ_FAILED_NOTICE_S = 20.0  # "the video stopped part-way": long enough to read and press play
FLASH_MS = 1400  # play / pause, a jump or the sound: its sign in the middle this long (owner 2026-12-06: 700 went too fast)
FLASH_FADE_MS = 350  # then it fades away over this long (its own small window's see-through level steps down)
FLASH_FADE_STEPS = 7
SIGN_ALPHA = 0.9  # the sign window's level while it holds still
FILL_MS = 150  # Fill: the crop made again this long after the window's last resize
LOOKING_S = 60.0  # "Looking for subtitles…" until the app answers, at most this long
VOLUME_STEP = 5
END_ROOM_MS = 1_000  # a jump forward stops this far before the end
MIN_WIDTH, MIN_HEIGHT = 480, 270
NO_MOST = (1_000_000, 1_000_000)  # customtkinter's own "no largest size"
SHAPE_MS = 300  # the mini player's shape put back this long after its last resize
PREVIEW_WIDTH = 240  # the seek bar's picture, CTk units
PICTURES_KEPT = 300  # one video's pictures kept (app/media_preview.py's STEPS)
KEY_RGB = (1, 2, 3)  # KEY_COLOUR as numbers: never a pixel of a picture on the overlay
DRAG_START_PX = 4  # a press on the mini player's picture moved this far: a drag
CLICK_WAIT_MS = 250  # a click on the picture: play / pause once no second click (full screen) came

# CTk units (scaled by Windows' scaling, like the rest of the app).
FLOAT_INSET = 24  # Skip intro and the countdown from the video's right and bottom edges
MINI_INSET = 8  # the mini player's controls from its edges
OVERLAY_ALPHA = 0.92
# The floating bar (owner, 2026-11-21): its card, the title pill and ✕ this far from the edges.
BAR_INSET = 16
BAR_HEIGHT = 52
BAR_RADIUS = 16
BAR_SHARE = 0.82  # of the video's width
BAR_LEAST = 640
PILL_RADIUS = 18
CLOSE_HOVER = "#C42B1C"  # ✕ under the pointer, as Windows' own
KEY_COLOUR = "#010203"  # the overlay's see-through colour (nothing else uses it)
# Beam's glow (owner, 2026-12-01: the mock-up's picks at 33 %): the seek bar's watched part and knob, a soft halo
# round the knob, a warm hover on the buttons (the countdown's ring was taken out again, owner 2026-12-01: the words
# count down; the sign in the middle lost its orange edge, and every panel its border, owner 2026-12-06).
GLOW = "#ff8a00"
GLOW_STRENGTH = 0.33
KNOB_HALO_ALPHA = 0.25 + 0.45 * GLOW_STRENGTH
KNOB_HALO_SPREAD = 2 + 3 * GLOW_STRENGTH  # px at 100 %, beyond the knob
HOVER_TINT = 0.10 + 0.22 * GLOW_STRENGTH  # the glow's share of a button under the pointer
SEEK_HEIGHT = 30  # the window's seek bar (room for the knob's halo; the mini player's stays 18)
# Beam's buttons (owner, 2026-12-01: the cards as the control bar): the primary an orange-edged pill with a faint
# orange fill, the quiet one the bar's own (no fill, the warm hover). No AirGrabber blue anywhere in Beam.
PRIMARY_FILL = 0.16  # the glow's share of the primary's fill
PRIMARY_HOVER = 0.38  # brighter than the pill's top (PRIMARY_TOP)
CURRENT_FILL = 0.22  # the Episodes panel's current episode
CURRENT_EDGE = 0.45  # its soft edge
CARD_TEXT_SIZE = 13  # the cards' words: the control bar's time labels'
# Beam's glass (owner, 2026-12-01: "a bit more translucent / glassy"): the panels drawn on a layer of their own under
# the controls (`_Glass`, GLASS_ALPHA see-through), the controls' own window fully opaque with holes where the panels
# are, so the picture shows through the panels while the words and icons stay solid. Tk can't blur, and Windows'
# acrylic would blur the whole layered overlay (it spans the video), so it is see-through, not frosted. Off when
# Windows' "Transparency effects" are (`glass_wanted`): today's opaque panels.
GLASS_ALPHA = 0.72
# Beam's pop-ups with depth (owner, 2026-12-01: "a bit flat"): one rule for every pop-up (Up next, Resume, the notice,
# the Episodes panel, the keys' list): a gentle vertical gradient (the top a touch lighter) and a soft shadow under it;
# no border (owner, 2026-12-06: none on any panel); the primary buttons a top-lit orange pill, glowing from inside (a soft glow round them came
# out as dots: one alpha per layer); the Episodes list an inset well. Drawn on the glass layer as pictures
# (`depth_image`); the shadow's last pixels are a dither of the see-through key (`_dither`), not partial alpha.
DEPTH_TOP_LIGHT = 0.08  # the gradient's top: the foreground's share over the surface
DEPTH_BOTTOM_DARK = 0.06  # its bottom: black's share
DEPTH_HIGHLIGHT = 0.34  # the menus' light top edge (they are Tk's own pop-up windows, not glass panels)
SHADOW_SIZE = 8  # px at 100 %: how far the shadow reaches
SHADOW_DROP = 3  # px at 100 %: how far it sits below the panel
SHADOW_STRENGTH = 0.85
SHADOW_BLUR = 1.6  # px at 100 %: tight, so the dither only shows in its last pixels
SHADOW_COLOUR = "#08090b"  # not black: black is how a picture of the key comes back (and it is near the key)
PRIMARY_TOP = 0.30  # the primary pill's gradient: the glow's share at the top, at the bottom
PRIMARY_BOTTOM = 0.12
PRIMARY_LIT = 0.60  # the light line inside the primary's top edge (its glow: from inside, not dots round it)
WELL_DARK = 0.22  # the Episodes list's well: black's share
WELL_RIM = 0.45  # its top inner edge
_BAYER = (0, 8, 2, 10, 12, 4, 14, 6, 3, 11, 1, 9, 15, 7, 13, 5)  # 4 x 4 ordered dither
TRANSPARENCY_KEY = r"Software\Microsoft\Windows\CurrentVersion\Themes\Personalize"

# Segoe Fluent Icons (Windows 11) / Segoe MDL2 Assets (Windows 10): the media glyphs.
ICON_FONTS = ("Segoe Fluent Icons", "Segoe MDL2 Assets")
PLAY_GLYPH = ""
PAUSE_GLYPH = ""
BACK_GLYPH = ""  # SkipBack10
FORWARD_GLYPH = ""  # SkipForward30
PREVIOUS_GLYPH = ""  # Previous: the episode before
NEXT_GLYPH = ""  # Next: the episode after
VOLUME_GLYPH = ""
MUTED_GLYPH = ""
FULL_SCREEN_GLYPH = ""
WINDOW_GLYPH = ""
MINI_ICON = 20  # the mini player's picture-in-picture sign (`mini_icon`), CTk units
BIG_GLYPH = "\uee47"  # back to the window
CLOSE_GLYPH = "\ue711"
MORE_GLYPH = "\ue712"  # More (⋯)
SETTINGS_GLYPH = "\ue713"  # the Settings menu (the ⋯ menu before)
AUDIO_GLYPH = "\ue7f6"  # Headphone: the Audio menu
SUBTITLES_GLYPH = "\ue7f0"  # ClosedCaption: the Subtitles menu
EPISODES_GLYPH = "\ue8fd"  # BulletedList: the Episodes panel
MINUS = "−"

_GEOMETRY = re.compile(r"(\d+)x(\d+)\+(-?\d+)\+(-?\d+)")
_PLACEHOLDER_KEY = re.compile(r"\{(\w+)\}")
TrackKind = Literal["audio", "subtitles"]
# KEYS' sync and speed actions: (whose delay, how much) and the speed's step (0: back to 1×).
_SYNC_KEYS: dict[str, tuple[TrackKind, int]] = {
    "subtitles_earlier": ("subtitles", -SYNC_STEP_MS),
    "subtitles_later": ("subtitles", SYNC_STEP_MS),
    "audio_earlier": ("audio", -SYNC_STEP_MS),
    "audio_later": ("audio", SYNC_STEP_MS),
}
_SPEED_KEYS = {"slower": -1, "faster": 1, "normal_speed": 0}
_SYNC_LETTERS: dict[TrackKind, tuple[str, str]] = {"subtitles": ("G", "H"), "audio": ("J", "K")}
_PICTURE_NAMES = ("picture_normal", "picture_brighter", "picture_brightest")  # BRIGHTNESS' levels
_FORCED_WORD = re.compile(r"\bforced\b", re.IGNORECASE)  # a track named so: only the foreign lines
_SIZE_NAMES = ("size_small", "size_normal", "size_large", "size_extra")  # SUBTITLE_SIZES'
# The keys' list (`toggle_shortcuts`): the keys (a TEXTS name in braces: translated) and what
# they do (TEXTS' names), in two columns.
_SHORTCUTS: tuple[tuple[str, str], ...] = (
    ("{key_space}", "key_pause"),
    ("← / →", "key_jumps"),
    ("↑ / ↓", "key_volume"),
    ("M", "key_mute"),
    ("{key_double}", "key_full"),
    ("Ctrl+H", "key_mini"),
    ("Esc", "key_escape"),
    ("N / P", "key_episodes"),
    ("PgUp / PgDn", "key_chapters"),
    ("{key_hold_mouse}", "key_hold"),
    ("V / B", "key_tracks"),
    ("G / H", "key_subtitle_sync"),
    ("J / K", "key_audio_sync"),
    ("[ / ] / =", "key_speed"),
    ("A", "key_fill"),
    ("D", "key_voices"),
    ("L", "key_brighter"),
    ("T", "key_sleep"),
    ("S", "key_screenshot"),
    ("R", "key_loop"),
    ("Ctrl+W", "key_close"),
    ("? / F1", "key_list"),
)


def halo_image(
    size: int, core: float, sigma: float, alpha: float, glow: str, background: str, hole: str | None = None
) -> Image.Image:
    """A soft round glow `size` px square: `glow` at `alpha` over a disc of radius `core`, blurred by `sigma`,
    on `background` (opaque: Tk can't draw see-through pixels, so it is mixed with what lies under it). `hole`:
    where the glow has faded out the picture is that colour instead (the see-through key over Beam's glass)."""
    from PIL import ImageFilter

    mask = Image.new("L", (size, size), 0)
    middle = (size - 1) / 2
    ImageDraw.Draw(mask).ellipse(
        (middle - core, middle - core, middle + core, middle + core), fill=round(255 * alpha)
    )
    if sigma > 0:
        mask = mask.filter(ImageFilter.GaussianBlur(sigma))
    picture = Image.new("RGB", (size, size), background)
    picture.paste(Image.new("RGB", (size, size), glow), mask=mask)
    if hole is not None:
        faded = mask.point(lambda value: 255 if value < 8 else 0)
        picture.paste(Image.new("RGB", (size, size), hole), mask=faded)
    return picture


def _dither(mask: Image.Image) -> Image.Image:
    """`mask` (L, how strongly each pixel is covered) as on / off pixels (255 / 0) by a 4 x 4 ordered dither: the
    share of pixels on follows the cover, so a layer with one alpha still looks soft."""
    from PIL import ImageChops

    width, height = mask.size
    tile = Image.new("L", (4, 4))
    tile.putdata([round((value + 0.5) * 16) for value in _BAYER])
    threshold = Image.new("L", (width, height))
    for y in range(0, height, 4):
        for x in range(0, width, 4):
            threshold.paste(tile, (x, y))
    return ImageChops.subtract(mask, threshold).point(lambda value: 255 if value > 0 else 0)


def _soft(size: tuple[int, int], box: tuple[float, float, float, float], radius: float, sigma: float,
          strength: float) -> Image.Image:
    """A blurred rounded box's cover (L) at `strength`."""
    from PIL import ImageFilter

    mask = Image.new("L", size, 0)
    ImageDraw.Draw(mask).rounded_rectangle(box, radius=radius, fill=round(255 * strength))
    return mask.filter(ImageFilter.GaussianBlur(sigma)) if sigma > 0 else mask


def depth_image(
    kind: str, width: int, height: int, radius: float, scale: float, surface: str, foreground: str
) -> tuple[Image.Image, int]:
    """A pop-up's picture with depth for Beam's glass (RGBA, every pixel either solid or empty), and how far it
    reaches beyond the widget on each side. `kind`: "raised" (a pop-up: gradient, soft shadow, no border),
    "primary" (a top-lit orange pill, a light line inside its top; the button draws its own orange edge over it) or "well"
    (the Episodes list: an inset, darker well with a dark top rim)."""
    pad = round(SHADOW_SIZE * scale) if kind == "raised" else 0
    size = (width + 2 * pad, height + 2 * pad)
    box = (pad, pad, pad + width - 1, pad + height - 1)
    r = max(0.0, min(radius, width / 2, height / 2))
    picture = Image.new("RGBA", size, (0, 0, 0, 0))
    body = Image.new("L", size, 0)
    ImageDraw.Draw(body).rounded_rectangle(box, radius=r, fill=255)
    if kind == "raised":
        drop = round(SHADOW_DROP * scale)
        shadow = _soft(size, (box[0], box[1] + drop, box[2], box[3] + drop), r, SHADOW_BLUR * scale,
                       SHADOW_STRENGTH)
        picture.paste(Image.new("RGBA", size, SHADOW_COLOUR), mask=_dither(shadow))
        top, bottom = _mix(surface, foreground, DEPTH_TOP_LIGHT), _mix(surface, "#000000", DEPTH_BOTTOM_DARK)
    elif kind == "primary":
        top, bottom = _mix(surface, GLOW, PRIMARY_TOP), _mix(surface, GLOW, PRIMARY_BOTTOM)
    else:
        top = bottom = _mix(surface, "#000000", WELL_DARK)
    gradient = Image.new("RGBA", size)
    shade = ImageDraw.Draw(gradient)
    for y in range(size[1]):
        share = min(1.0, max(0.0, (y - pad) / max(1, height - 1)))
        shade.line([(0, y), (size[0], y)], fill=_mix(top, bottom, share))
    picture.paste(gradient, mask=body)
    lines = ImageDraw.Draw(picture)
    if kind == "primary":  # lit from inside: a light line just inside the button's own orange edge, at the top
        inner = (box[0] + 1, box[1] + 1, box[2] - 1, box[3] - 1)
        light = Image.new("RGBA", size, (0, 0, 0, 0))
        ImageDraw.Draw(light).rounded_rectangle(inner, radius=max(0.0, r - 1), outline=_mix(surface, GLOW, PRIMARY_LIT),
                                                width=1)
        upper = Image.new("L", size, 0)
        ImageDraw.Draw(upper).rectangle((0, 0, size[0], box[1] + max(r, 1) // 2), fill=255)
        picture.paste(light, mask=_multiply(light.getchannel("A"), upper))
    elif kind == "well":
        lines.arc((box[0], box[1], box[0] + 2 * r, box[1] + 2 * r), 180, 270, fill=_mix(surface, "#000000", WELL_RIM))
        lines.line((box[0] + r, box[1], box[2] - r, box[1]), fill=_mix(surface, "#000000", WELL_RIM))
        lines.arc((box[2] - 2 * r, box[1], box[2], box[1] + 2 * r), 270, 360, fill=_mix(surface, "#000000", WELL_RIM))
    return picture, pad


def _multiply(first: Image.Image, second: Image.Image) -> Image.Image:
    """Two masks multiplied (where both cover)."""
    from PIL import ImageChops

    return ImageChops.multiply(first, second)


def glass_wanted() -> bool:
    """Whether Beam's panels are glass: Windows' "Transparency effects" on (Settings → Personalisation → Colours;
    on when Windows doesn't say). Never away from Windows (no see-through key there)."""
    if sys.platform != "win32":
        return False
    import winreg

    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, TRANSPARENCY_KEY) as key:
            value, _kind = winreg.QueryValueEx(key, "EnableTransparency")
    except OSError:
        return True
    return bool(value != 0)


def _round_box(
    canvas: tk.Canvas, left: float, top: float, right: float, bottom: float, radius: float, fill: str
) -> None:
    """A rounded box on `canvas` from circles and rectangles (Tk's smoothed polygon rounds far less than asked), with
    no border; tagged "panel" once (its body) and "part" for the rest."""
    r = max(0.0, min(radius, (right - left) / 2, (bottom - top) / 2))
    d = 2 * r
    canvas.create_rectangle(left + r, top, right - r, bottom, fill=fill, outline="", tags="panel")
    canvas.create_rectangle(left, top + r, right, bottom - r, fill=fill, outline="", tags="part")
    if r > 0:
        for x, y in ((left, top), (right - d, top), (right - d, bottom - d), (left, bottom - d)):
            canvas.create_oval(x, y, x + d, y + d, fill=fill, outline="", tags="part")


def window_title(name: str, title: str, line: str) -> str:
    """The title bar's (and the taskbar's) words: "Beam — The Bear · S05E01 · Name"; the name alone
    without a title."""
    video = " · ".join(part for part in (title, line) if part)
    return f"{name} — {video}" if video else name


def _mix(first: str, second: str, share: float) -> str:
    """`first` moved `share` of the way to `second` (#rrggbb)."""
    a = [int(first[i : i + 2], 16) for i in (1, 3, 5)]
    b = [int(second[i : i + 2], 16) for i in (1, 3, 5)]
    return "#" + "".join(f"{round(x + (y - x) * share):02x}" for x, y in zip(a, b, strict=True))


def _place_of(geometry: str) -> list[int] | None:
    """A Tk geometry ("WxH+X+Y") as the settings file keeps it: [x, y, width, height]."""
    match = _GEOMETRY.fullmatch(geometry or "")
    if match is None:
        return None
    width, height, x, y = (int(part) for part in match.groups())
    return [x, y, width, height]


def _saved_place(saved: object, least: tuple[int, int]) -> list[int] | None:
    """A place from the settings file: four whole numbers, at least `least` big; else None."""
    if not (isinstance(saved, list) and len(saved) == 4):
        return None
    if not all(isinstance(n, int) and not isinstance(n, bool) for n in saved):
        return None
    if saved[2] < least[0] or saved[3] < least[1]:
        return None
    return [int(n) for n in saved]


def mini_icon(px: int, colour: str) -> Image.Image:
    """The mini player button's sign, `px` square: a screen's outline with a small picture filled
    in its bottom-right corner (picture in picture). Drawn four times larger, then made small, for
    smooth edges; the stroke about as thick as the icon font's at that size."""
    k = 4
    unit = px * k / 20  # the drawing's 20 x 20 grid
    big = Image.new("RGBA", (px * k, px * k), (0, 0, 0, 0))
    draw = ImageDraw.Draw(big)
    stroke = max(k, round(1.05 * unit))
    draw.rounded_rectangle(
        (1.5 * unit, 3.5 * unit, 18.5 * unit, 16.5 * unit),
        radius=2.5 * unit,
        outline=colour,
        width=stroke,
    )
    draw.rounded_rectangle((10 * unit, 10 * unit, 16 * unit, 14.5 * unit), radius=unit, fill=colour)
    return big.resize((px, px), Image.Resampling.LANCZOS)


def _left_button_down() -> bool:
    """Whether the left mouse button is held (a resize by the window's edge still going)."""
    if sys.platform != "win32":
        return False
    try:
        return bool(ctypes.WinDLL("user32").GetAsyncKeyState(0x01) & 0x8000)  # VK_LBUTTON
    except (OSError, AttributeError):
        return False


def _icon_family(widget: tk.Misc) -> str:
    try:
        families = set(tkfont.families(widget))
    except tk.TclError:
        families = set()
    return next((name for name in ICON_FONTS if name in families), ICON_FONTS[-1])


_GWLP_HWNDPARENT = -8
_GWL_EXSTYLE, _WS_EX_TOPMOST = -20, 0x0008
_WS_EX_TRANSPARENT, _WS_EX_LAYERED, _WS_EX_NOACTIVATE = 0x00000020, 0x00080000, 0x08000000
_GW_HWNDPREV = 3
_SWP_NOSIZE, _SWP_NOMOVE, _SWP_NOACTIVATE = 0x0001, 0x0002, 0x0010
_DWMWA_WINDOW_CORNER_PREFERENCE = 33  # Windows 11
_DWMWCP_DONOTROUND, _DWMWCP_ROUND, _DWMWCP_ROUNDSMALL = 1, 2, 3


def _wrapper(window: tk.Misc) -> int:
    """Tk's wrapper (the real top-level window) of a toplevel; 0 when there is none."""
    try:
        return int(window.wm_frame(), 16)  # type: ignore[attr-defined]
    except (tk.TclError, ValueError, AttributeError):
        return 0


def _own(window: tk.Misc, owner: tk.Misc | None) -> None:
    """Make `owner`'s wrapper the owner of `window`'s (None: no owner): Windows then keeps the
    overlay above the player and minimises and restores it with it. Tk gives an override-redirect
    window no owner (`wm transient` doesn't). Windows destroys an owned window with its owner, and
    Tk replaces the player's wrapper when full screen switches: the overlay is let go first
    (`toggle_full_screen`) and owned again on the next `_follow`."""
    if sys.platform != "win32":
        return
    try:
        user32 = ctypes.WinDLL("user32")
        user32.SetWindowLongPtrW.argtypes = (ctypes.c_void_p, ctypes.c_int, ctypes.c_ssize_t)
        user32.SetWindowLongPtrW.restype = ctypes.c_ssize_t
        user32.GetWindowLongPtrW.argtypes = (ctypes.c_void_p, ctypes.c_int)
        user32.GetWindowLongPtrW.restype = ctypes.c_ssize_t
        hwnd = _wrapper(window)
        wanted = _wrapper(owner) if owner is not None else 0
        if hwnd and user32.GetWindowLongPtrW(hwnd, _GWLP_HWNDPARENT) != wanted:
            user32.SetWindowLongPtrW(hwnd, _GWLP_HWNDPARENT, wanted)
            if wanted:
                _just_above(user32, hwnd, wanted)
    except (OSError, AttributeError):
        pass


def _just_above(user32: Any, hwnd: int, owner: int) -> None:
    """`hwnd` put right above `owner` without activating it: a new owner doesn't move a window,
    and Tk's new wrapper (full screen switched) is drawn on top of the overlay it lets go."""
    user32.GetWindow.argtypes = (ctypes.c_void_p, ctypes.c_uint)
    user32.GetWindow.restype = ctypes.c_void_p
    user32.SetWindowPos.argtypes = (
        ctypes.c_void_p, ctypes.c_void_p, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
        ctypes.c_uint,
    )

    def topmost(window: int) -> bool:
        return bool(user32.GetWindowLongPtrW(window, _GWL_EXSTYLE) & _WS_EX_TOPMOST)

    after = user32.GetWindow(owner, _GW_HWNDPREV) or 0
    if after == hwnd:
        return
    if after and topmost(after) != topmost(owner):
        after = 0  # HWND_TOP: the top of the owner's own band, not into the topmost ones
    user32.SetWindowPos(hwnd, after, 0, 0, 0, 0, _SWP_NOSIZE | _SWP_NOMOVE | _SWP_NOACTIVATE)


def _round_corners(window: tk.Misc, on: bool, *, small: bool = False) -> None:
    """Windows 11's rounded corners on (a window; `small`: a menu's) or off (full screen: square to the screen)."""
    if sys.platform != "win32":
        return
    try:
        value = ctypes.c_int((_DWMWCP_ROUNDSMALL if small else _DWMWCP_ROUND) if on else _DWMWCP_DONOTROUND)
        ctypes.WinDLL("dwmapi").DwmSetWindowAttribute(
            ctypes.c_void_p(_wrapper(window)),
            _DWMWA_WINDOW_CORNER_PREFERENCE,
            ctypes.byref(value),
            ctypes.sizeof(value),
        )
    except (OSError, AttributeError):
        pass


class _Overlay(tk.Toplevel):
    """The controls' window. It holds CTk widgets, so customtkinter treats it as one of its
    windows when Windows' scaling changes (a move to another monitor): it rescales the widgets
    (good) and dims the window and blocks its size events meanwhile, which a plain Toplevel can't
    take; here those are no-ops, and only `see_through` sets how see-through it is."""

    def block_update_dimensions_event(self) -> None:
        pass

    def unblock_update_dimensions_event(self) -> None:
        pass

    def see_through(self, alpha: float) -> None:
        tk.Toplevel.wm_attributes(self, "-alpha", alpha)

    def wm_attributes(self, *args: Any, **kwargs: Any) -> Any:
        if len(args) == 2 and args[0] == "-alpha":
            return None  # customtkinter's dimming around a rescale
        return tk.Toplevel.wm_attributes(self, *args, **kwargs)

    attributes = wm_attributes


class _Glass(_Overlay):
    """Beam's glass: the panels' shapes on a see-through layer of its own, under the controls' window."""


class _RoundButton(ctk.CTkButton):
    """A round button (the ✕) whose hit area is exactly its circle (owner, 2026-12-06: clicks missed it). A press, a
    release and a hover count only inside the circle, not in the square's corners; over Beam's glass, where the button's
    own pixels are the see-through key and Windows passes clicks through them, the glass layer asks `hits`."""

    def __init__(self, *args: Any, on_hover: Callable[[bool], None] | None = None, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self._hover_callback = on_hover
        self.bind("<Motion>", self._moved)

    def _create_grid(self) -> None:
        """customtkinter keeps a corner radius of room each side of the glyph: with a radius of half the size that made
        the ✕ much wider than high (88 × 60 px at 150 %), a pill, not a circle. No such room: the glyph is centred."""
        super()._create_grid()
        self.grid_columnconfigure((0, 4), minsize=0)

    def hits(self, x_root: int, y_root: int) -> bool:
        """Whether the screen point is inside the circle (and the button is shown)."""
        try:
            if not self.winfo_ismapped():
                return False
            width, height = self.winfo_width(), self.winfo_height()
            radius = min(width, height) / 2
            dx = x_root - (self.winfo_rootx() + width / 2)
            dy = y_root - (self.winfo_rooty() + height / 2)
        except tk.TclError:
            return False
        return bool(dx * dx + dy * dy <= radius * radius)

    def _inside(self, event: Any) -> bool:
        return self.hits(int(event.x_root), int(event.y_root))

    def _notify_hover(self, on: bool) -> None:
        callback = getattr(self, "_hover_callback", None)
        if callback is not None:
            callback(on)

    def _moved(self, event: Any) -> None:
        inside = self._inside(event)
        if inside and not self._mouse_inside:
            self._on_enter()
        elif not inside and self._mouse_inside:
            self._on_leave()

    def _on_enter(self, event: Any = None) -> None:
        if event is not None and not self._inside(event):
            return  # in a corner of the square: not on the button
        super()._on_enter(event)
        self._notify_hover(True)

    def _on_leave(self, event: Any = None) -> None:
        super()._on_leave(event)
        self._notify_hover(False)

    def _on_release(self, event: Any = None) -> None:
        if event is not None and not self._inside(event):
            return
        super()._on_release(event)


def _click_through(window: tk.Misc) -> None:
    """Mouse clicks go through `window` to what lies under it (Windows' transparent, no-activate styles on its
    wrapper): the sign in the middle must never take a click meant for the picture."""
    if sys.platform != "win32":
        return
    try:
        user32 = ctypes.WinDLL("user32")
        user32.SetWindowLongPtrW.argtypes = (ctypes.c_void_p, ctypes.c_int, ctypes.c_ssize_t)
        user32.SetWindowLongPtrW.restype = ctypes.c_ssize_t
        user32.GetWindowLongPtrW.argtypes = (ctypes.c_void_p, ctypes.c_int)
        user32.GetWindowLongPtrW.restype = ctypes.c_ssize_t
        hwnd = _wrapper(window)
        if hwnd:
            style = user32.GetWindowLongPtrW(hwnd, _GWL_EXSTYLE)
            user32.SetWindowLongPtrW(hwnd, _GWL_EXSTYLE, style | _WS_EX_TRANSPARENT | _WS_EX_LAYERED | _WS_EX_NOACTIVATE)
    except (OSError, AttributeError):
        pass


class DropSeam(Protocol):
    """Explorer drops on a window (app/forge/ui/file_drops.py's `WindowsNative`; tests: a fake).
    `deliver` runs inside the window's procedure: it only queues."""

    def attach(self, window_id: int, deliver: Callable[[list[str]], None]) -> bool: ...

    def detach(self, window_id: int) -> None: ...


class PlayerWindow(ctk.CTkToplevel):
    """The player's window (see the module's notes). Driven by `handle` (the queue's events),
    the keys (`press`) and its controls; it says what happens through `send` (one line each)."""

    _round_buttons: list[_RoundButton]
    _round_hot: _RoundButton | None

    def __init__(
        self,
        master: tk.Misc,
        engine: EngineSeam,
        look: Look,
        *,
        send: Callable[[str], None],
        settings_path: Path,
        work_area: Callable[[], Rect] = work_area_under_pointer,
        on_screen: Callable[[Rect], bool] = lambda _rect: True,
        pointer: Callable[[], tuple[int, int]] | None = None,
        now: Callable[[], float] = time.monotonic,
        button_down: Callable[[], bool] = _left_button_down,
        drops: DropSeam | None = None,
        preview: PreviewSeam | None = None,
        media_keys: MediaKeysSeam | None = None,
        sound: SoundWatchSeam | None = None,
        thumbs: ThumbButtonsSeam | None = None,
        wall: Callable[[], float] = time.time,
        glass: bool | None = None,
    ) -> None:
        super().__init__(master, fg_color=look.background)
        self._glass_on = glass_wanted() if glass is None else glass  # Beam's glass panels see-through
        self._drops = drops
        self._media_keys = media_keys
        self._sound = sound
        self._thumbs = thumbs
        self._wall = wall  # the clock "Ends at" reads (seconds since the epoch)
        self._credits = False  # Skip credits shown
        self._episodes_card: ctk.CTkFrame | None = None
        self._episodes_list: ScrollableFrame | None = None
        self._episodes_header: ctk.CTkLabel | None = None
        self._episodes_season: int | None = None
        # The seek bar's pictures (app/media_preview.py): per place of this video, made on Tk's
        # thread from the previews' thread's Pillow images; `_asked`: the place last asked for.
        self._previews = (
            PreviewWorker(preview, lambda frame: self.events.put(frame)) if preview else None
        )
        self._pictures: dict[int, ImageTk.PhotoImage | None] = {}
        self._asked: int | None = None
        self._hover_place: int | None = None
        self._drop_ids: list[int] = []
        self._click_from: tuple[int, int] | None = None
        self._flashed = ""
        self._full_from_mini = False  # full screen entered from the mini player: back to it
        self.look = look
        self.events: queue.Queue[Event] = queue.Queue()
        self.worker = EngineWorker(engine, self.events)
        self._send = send
        self._settings_path = settings_path
        self._now = now
        self._pointer = pointer or self.winfo_pointerxy
        self._jobs: dict[str, str] = {}
        self._closed = False

        # The video and its state.
        self._play: Play | None = None
        self._generation = 0
        self._position = 0
        self._duration = 0
        self._started = False  # playing (or paused) since the prompt or the start
        self._paused = True
        self._ended = False
        self._pending = 0  # the engine job a tick must have seen (the last seek or start)
        self._reported_at: float | None = None
        self._audio: tuple[Track, ...] = ()
        self._subtitles: tuple[Track, ...] = ()
        self._audio_id: int | None = None  # None: the file's own choice, untouched
        self._subtitle_id: int | None = None
        self._picked_audio: str | None = None  # a language picked by hand in this video
        self._picked_subtitles: str | None = None
        self._always: dict[TrackKind, str] = {"audio": "", "subtitles": ""}
        self._applied: set[TrackKind] = set()
        self._new_subtitle = False  # a found subtitle loading: it becomes the current track
        self._finding = ""  # the language Find subtitles asked for
        self._audio_playing = -1  # the sound libVLC started with
        self._others_ok = False  # the server can find other subtitles for a language that has full ones
        self._have_full: set[str] = set()  # the languages that have a full subtitle (codes: "nl")
        self._countdown_at: int | None = None  # where the countdown began (video time)
        self._countdown_cancelled = False
        self._want_sent = False
        self._sound_set = False  # the volume given again once the video plays (libVLC's output)
        # After a start past the beginning libVLC says 0 until it has opened the file and applied
        # the start time (long, for 4K on a sleeping NAS; for ever when it can't open it): ticks
        # saying 0 are passed over until a real position comes, so 0 never reaches Plex.
        self._zero_wait = False
        # libVLC's end event before the video's end (a read that failed part-way): where it
        # stopped. Paused there; Play opens the file again there (`_reopen`).
        self._cut: int | None = None
        self._prompt = False
        self._skip = False
        self._countdown = False
        self._dragging_seek: float | None = None
        # VLC's sync and speed keys: for this video only (a new one starts in sync, at 1×).
        self._delays: dict[TrackKind, int] = {"audio": 0, "subtitles": 0}  # ms, later when > 0
        self._rate = 1.0
        self._previous_sent = False  # WantPrevious said for this video
        self._fill = False  # A: Fill (cropped to the window) instead of Fit; kept across videos
        # Round 3: the picture (L, a BRIGHTNESS level, for this run), the chapters, the sleep
        # timer (a SLEEP_STEPS step; seconds of playing left; the sound it faded to), a press held
        # on the picture (the speed before it) and the keys' list.
        self._brightness = 0
        self._chapters: tuple[Chapter, ...] = ()
        self._sleep = 0
        self._sleep_left = 0.0
        self._sleep_at: float | None = None
        self._faded: int | None = None
        self._held: float | None = None
        self._shortcuts: ctk.CTkFrame | None = None
        self._loaded_subtitle: str | None = None  # Find subtitles' file (opened again by `_restyle`)
        self._loaded_id: int | None = None
        self._loaded_name = ""  # what the host called the file being loaded ("Dutch (forced)")
        self._track_names: dict[int, str] = {}  # such a name per subtitle track it became
        self._shape = ""  # the picture's shape for this video (SHAPES; "": its own)
        self._loop = False  # R: this video plays again when it ends

        settings = load_settings(settings_path)
        volume = settings.get("volume")
        self._volume = volume if isinstance(volume, int) and 0 <= volume <= VOLUME_MAX else 100
        self._muted = False
        self._on_top = settings.get("on_top") is True
        self._voices = settings.get("voices") is True
        size = settings.get("subtitle_size")
        self._subtitle_size = (
            size if isinstance(size, int) and 0 <= size < len(SUBTITLE_SIZES) else NORMAL_SIZE
        )
        self._subtitles_raised = settings.get("subtitles_raised") is True
        output = settings.get("sound_output")  # libVLC's id for it: this PC's own, never logged
        self._sound_output = output if isinstance(output, str) else ""
        self._full_screen = False
        self._window_geometry = ""  # the window's, kept while full screen
        # The mini player (`toggle_mini`): the window's geometry kept meanwhile, and the mini
        # player's last place ([x, y, width, height] as `geometry` is saved).
        self._mini = False
        self._normal_geometry = ""
        self._mini_place = _saved_place(settings.get("mini"), (MINI_FLOOR, 100))
        self._work_area = work_area
        self._on_screen = on_screen
        self._button_down = button_down
        self._mini_size: tuple[int, int] | None = None  # its last shape put right (pixels)
        self._video_size = (0, 0)  # the picture's size as libVLC told it ((0, 0): not known)
        self._ratio = WIDE  # the shape the mini player keeps (`shape_ratio`)
        self._press: tuple[int, int] | None = None  # a press on its picture (a drag to come?)
        self._last_activity = now()
        self._last_pointer: tuple[int, int] | None = None
        self._controls_visible = False
        self._notice = ""
        self._notice_until = 0.0
        self._menu: PopupMenu | None = None
        self._menu_point: tuple[int, int] | None = None  # a right-click menu's place: its sub-menus open there too
        self._native: borderless.Native | None = None
        self._win32 = False  # the real borderless window (tests' stand-in: no Win32 calls here)

        self.title(look.title)
        set_own_icon(self, PLAYER_ICON_FILE)  # the player's, not AirGrabber's or customtkinter's
        self.minsize(MIN_WIDTH, MIN_HEIGHT)
        self._place_window(settings.get("geometry"), work_area, on_screen)
        self.video = tk.Frame(self, bg="#000000", highlightthickness=0, takefocus=0)
        self._place_video()
        self._build_overlay()
        self._go_borderless()
        if self._on_top:
            self.attributes("-topmost", True)
            for layer in self._layers():
                layer.attributes("-topmost", True)

        self.protocol("WM_DELETE_WINDOW", self.close)
        # Alt+F4 with the controls active closes the player, not just its controls; the overlay
        # gone some other way does too (`_on_overlay_destroy`).
        for layer in self._layers():
            layer.protocol("WM_DELETE_WINDOW", self.close)
            layer.bind("<Destroy>", self._on_overlay_destroy, add="+")
        targets: tuple[tk.Misc, ...] = (self, *self._layers())
        for target in targets:
            target.bind("<KeyPress>", self._on_key, add="+")
            target.bind("<Motion>", self._on_motion, add="+")
            target.bind("<MouseWheel>", self._on_wheel, add="+")
        self.video.bind("<Double-Button-1>", self._on_double)
        self.video.bind("<ButtonPress-1>", self._on_video_press, add="+")
        self.video.bind("<B1-Motion>", self._on_video_drag, add="+")
        self.video.bind("<ButtonRelease-1>", self._on_video_release, add="+")
        self.video.bind("<ButtonPress-3>", self._on_context, add="+")  # the picture only, not the controls
        self._accept_drops()
        self._take_media_keys()
        self._watch_sound()
        if self._voices:
            self.worker.submit(lambda engine: engine.set_voices(True))
        if self._subtitle_size != NORMAL_SIZE or self._subtitles_raised:
            size, raised = self._subtitle_size, self._subtitles_raised
            self.worker.submit(lambda engine: engine.restyle(size, raised))  # before `attach`
        if self._sound_output:  # last time's choice; the engine is back on Windows' choice when it's gone
            output = self._sound_output
            self.worker.submit(lambda engine: engine.set_sound_output(output))
        self.bind("<Configure>", self._on_configure, add="+")
        self.bind("<Unmap>", self._on_unmap, add="+")
        self.bind("<Map>", self._on_map, add="+")
        self.bind("<Destroy>", self._on_destroy, add="+")
        self._show_controls(True)
        self._schedule("drain", DRAIN_MS, self._drain)
        self._schedule("refresh", REFRESH_MS, self._refresh_loop)

    # -- what tests and the controls read -----------------------------------------------------

    @property
    def position_ms(self) -> int:
        return self._position

    @property
    def paused(self) -> bool:
        return self._paused

    @property
    def volume(self) -> int:
        return self._volume

    @property
    def full_screen(self) -> bool:
        return self._full_screen

    @property
    def on_top(self) -> bool:
        return self._on_top

    @property
    def mini(self) -> bool:
        return self._mini

    @property
    def controls_visible(self) -> bool:
        return self._controls_visible

    @property
    def prompt_shown(self) -> bool:
        return self._prompt

    @property
    def skip_shown(self) -> bool:
        return self._skip

    @property
    def countdown_shown(self) -> bool:
        return self._countdown

    @property
    def notice_text(self) -> str:
        return self._notice

    @property
    def fill(self) -> bool:
        return self._fill

    @property
    def audio_tracks(self) -> tuple[Track, ...]:
        return self._audio

    @property
    def subtitle_tracks(self) -> tuple[Track, ...]:
        return self._subtitles

    # -- building ------------------------------------------------------------------------------

    def _scale(self) -> float:
        return float(ctk.ScalingTracker.get_window_scaling(self)) or 1.0

    def _px(self, units: float) -> int:
        return round(units * self._scale())

    def _place_window(
        self, saved: object, work_area: Callable[[], Rect], on_screen: Callable[[Rect], bool]
    ) -> None:
        scale = self._scale()
        if isinstance(saved, list) and len(saved) == 4 and all(isinstance(n, int) for n in saved):
            x, y, width, height = saved
            physical = (x, y, round(width * scale), round(height * scale))
            if width >= MIN_WIDTH and height >= MIN_HEIGHT and on_screen(physical):
                self.geometry(f"{width}x{height}+{x}+{y}")
                return
        x, y, width, height = first_geometry(work_area())
        self.geometry(f"{round(width / scale)}x{round(height / scale)}+{x}+{y}")

    def _place_video(self) -> None:
        self.video.place(x=0, y=0, relwidth=1.0, relheight=1.0)

    def _layers(self) -> tuple[_Overlay, ...]:
        """The controls' windows over the video, the lowest first: Beam's glass when it is on, then the overlay
        (the floating bar's look has no separate title window)."""
        return (self.overlay,) if self.glass is None else (self.glass, self.overlay)

    def _glass_panel(self, panel: tk.Misc, radius: float, kind: str = "flat") -> None:
        """`panel` drawn on Beam's glass while it is shown (with `radius` corners at 100 %): "flat" (the bar, the
        title, the buttons over the video), "raised" (a pop-up), "primary" (a primary button) or "well" (the Episodes
        list): `depth_image`."""
        if self.glass is None:
            return
        self._glass_panels.append((panel, radius, kind))
        for event in ("<Configure>", "<Map>", "<Unmap>"):
            panel.bind(event, lambda _event: self._glass_later(), add="+")

    def _glass_later(self) -> None:
        if self.glass is not None and "glass" not in self._jobs and not self._closed:
            self._jobs["glass"] = self.after_idle(self._draw_glass)

    def _draw_glass(self) -> None:
        """The shown panels' shapes on the glass, where they are on the overlay: the surface with a faint light
        edge (the layer's GLASS_ALPHA makes both see-through)."""
        self._jobs.pop("glass", None)
        canvas = self._glass_canvas
        if canvas is None:
            return
        look = self.look
        try:
            canvas.delete("all")
            left, top = self.overlay.winfo_rootx(), self.overlay.winfo_rooty()
            scale = self._scale()
            # Over the video first (the bar, the title, Skip intro), then the pop-ups, then what sits in them.
            order = {"flat": 0, "floating": 0, "raised": 1, "well": 2, "primary": 3}
            for panel, radius, kind in sorted(self._glass_panels, key=lambda item: order[item[2]]):
                if not panel.winfo_ismapped() or not panel.winfo_viewable():
                    continue
                x, y = panel.winfo_rootx() - left, panel.winfo_rooty() - top
                width, height = panel.winfo_width(), panel.winfo_height()
                if width <= 1 or height <= 1:
                    continue
                if kind == "flat":
                    fill = CLOSE_HOVER if panel is self._round_hot else look.surface  # a ✕ under the pointer: red
                    _round_box(canvas, x, y, x + width - 1, y + height - 1, radius * scale, fill)
                    continue
                photo, pad = self._depth(
                    "primary" if kind == "floating" else kind, width, height, round(radius * scale)
                )
                canvas.create_image(
                    x - pad, y - pad, anchor="nw", image=photo, tags="panel" if kind == "raised" else "part"
                )
        except tk.TclError:
            pass

    def _depth(self, kind: str, width: int, height: int, radius: int) -> tuple[ImageTk.PhotoImage, int]:
        """`depth_image` as a Tk picture, made once per size on Tk's thread and kept (the newest 48)."""
        key = (kind, width, height, radius)
        found = self._depths.get(key)
        if found is None:
            if len(self._depths) >= 48:
                self._depths.clear()  # sizes while a window is resized: no need to keep them all
            image, pad = depth_image(kind, width, height, radius, self._scale(), self.look.surface,
                                     self.look.foreground)
            found = self._depths[key] = (ImageTk.PhotoImage(image, master=self), pad)
        return found

    def _on_glass_press(self, event: Any) -> None:
        """A press on a panel's see-through part (the overlay lets it through to the glass): the title pill's
        moves the window, as a press on its words does; a ✕'s circle closes (the button's own pixels there are the
        see-through key, so its clicks come here); anything else is nothing."""
        band = self.top_band
        try:
            x, y = int(event.x_root), int(event.y_root)
            if any(button.hits(x, y) for button in self._round_buttons):
                self.close()
                return
            inside = (
                band.winfo_ismapped()
                and band.winfo_rootx() <= x < band.winfo_rootx() + band.winfo_width()
                and band.winfo_rooty() <= y < band.winfo_rooty() + band.winfo_height()
            )
        except tk.TclError:
            return
        if inside:
            self._on_press_band(event)

    def _on_glass_motion(self, event: Any) -> None:
        """The pointer over the glass: a ✕'s circle lights red where the button's own pixels can't say so."""
        x, y = int(event.x_root), int(event.y_root)
        self._set_hot(next((button for button in self._round_buttons if button.hits(x, y)), None))

    def _set_hot(self, button: _RoundButton | None) -> None:
        if button is not self._round_hot:
            self._round_hot = button
            self._glass_later()

    @property
    def glass_shapes(self) -> int:
        """How many panels the glass shows now (tests)."""
        canvas = self._glass_canvas
        return 0 if canvas is None else len(canvas.find_withtag("panel"))

    def _on_overlay_resize(self, event: Any) -> None:
        if event.widget is self.overlay and self._controls_visible and not self._mini:
            self._size_bar()
        if event.widget is self.overlay:
            self._glass_later()

    def _go_borderless(self) -> None:
        """Windows' title bar off (borderless.py's way, without its close button: the ✕ is in
        the top band); the window keeps its taskbar entry, rounded corners and resizing."""
        native = borderless.current_native()
        if native is None:
            return
        self.update_idletasks()
        if native.attach(self.winfo_id(), dark=True):
            setattr(self, "_deactivate_windows_window_header_manipulation", True)
            self._native = native
            self._win32 = isinstance(native, borderless.WindowsNative)

    def _build_overlay(self) -> None:
        look = self.look
        surface = look.surface
        self._hover = _mix(surface, GLOW, HOVER_TINT)  # Beam's warm hover
        self._quiet = _mix(surface, look.foreground, 0.08)
        self._track = _mix(surface, look.foreground, 0.22)
        self._progress = GLOW  # the watched part and the knob: Beam's orange
        self._halos: dict[tuple[int, int], ImageTk.PhotoImage | None] = {}  # the knob's, by (radius, height)
        self._icon_font = ctk.CTkFont(family=_icon_family(self), size=17)
        # The panels are drawn on the glass layer under the overlay (their depth too): see-through (GLASS_ALPHA) with
        # Windows' Transparency effects, else as solid as the overlay used to be (OVERLAY_ALPHA). Where Tk can't
        # make a colour see-through (not Windows) there is no glass: the panels are the overlay's own surface.
        self._glass_panels: list[tuple[tk.Misc, float, str]] = []  # (panel, radius at 100 %, kind)
        self._depths: dict[tuple[str, int, int, int], tuple[ImageTk.PhotoImage, int]] = {}
        self._round_buttons = []  # the ✕s: their circles take the glass's clicks
        self._round_hot = None  # the ✕ the pointer is on
        self.glass: _Glass | None = None
        self._glass_canvas: tk.Canvas | None = None
        glass = _Glass(self, bg=KEY_COLOUR, highlightthickness=0)
        glass.withdraw()
        glass.overrideredirect(True)  # owned by this window, the overlay by it (`_follow`)
        try:
            glass.attributes("-transparentcolor", KEY_COLOUR)
            glass.see_through(GLASS_ALPHA if self._glass_on else OVERLAY_ALPHA)
        except tk.TclError:
            glass.destroy()
        else:
            self.glass = glass
            canvas = self._glass_canvas = tk.Canvas(glass, bg=KEY_COLOUR, highlightthickness=0)
            canvas.pack(fill="both", expand=True)
            canvas.bind("<ButtonPress-1>", self._on_glass_press)
            canvas.bind("<Motion>", self._on_glass_motion)
            canvas.bind("<Leave>", lambda _event: self._set_hot(None))
        # The panels' colour on the overlay: the see-through key over the glass (the glass draws them), else the
        # surface itself.
        self._panel = KEY_COLOUR if self.glass is not None else surface
        overlay = self.overlay = _Overlay(self, bg=KEY_COLOUR, highlightthickness=0)
        overlay.withdraw()
        overlay.overrideredirect(True)  # owned by this window in `_follow` (`_own`)
        try:
            overlay.attributes("-transparentcolor", KEY_COLOUR)
            overlay.see_through(1.0 if self.glass is not None else OVERLAY_ALPHA)  # over glass: solid words
        except tk.TclError:
            pass  # not on Windows: the overlay is opaque
        overlay.bind("<Configure>", self._on_overlay_resize, add="+")
        self._build_top_band()
        self._build_bottom_band()
        self._build_mini_controls()
        self._build_floating()
        for panel, radius, kind in (
            (self.top_band, PILL_RADIUS, "flat"),
            (self.close_button, 20, "flat"),
            (self.bottom_band, BAR_RADIUS, "flat"),
            (self.mini_play_button, 28, "flat"),
            (self.mini_window_button, 18, "flat"),
            (self.mini_close_button, 18, "flat"),
            (self.mini_strip, 0, "flat"),
            (self.countdown_card, BAR_RADIUS, "raised"),
            (self.prompt_card, BAR_RADIUS, "raised"),
            (self.notice_label, BAR_RADIUS, "raised"),
            (self.skip_button, 22, "floating"),
            (self.credits_button, 22, "floating"),
            (self.play_now_button, 20, "primary"),
            (self.resume_button, 22, "primary"),
        ):
            self._glass_panel(panel, radius, kind)

    def _icon_button(
        self, master: Any, glyph: str, command: Callable[[], None], tip: str, *, size: int = 40
    ) -> tuple[ctk.CTkButton, Tooltip]:
        button = ctk.CTkButton(
            master,
            text=glyph,
            font=self._icon_font,
            width=size,
            height=36,
            corner_radius=8,
            fg_color="transparent",
            hover_color=self._hover,
            text_color=self.look.foreground,
            command=command,
        )
        return button, add_tooltip(button, tip)

    def _close_circle(self, master: Any, tip: str, size: int) -> _RoundButton:
        """A round ✕ of `size` CTk units, its hit area exactly the circle (`_RoundButton`). Over the glass the circle
        is drawn there (red under the pointer, `_round_hot`), so the button itself stays the see-through key."""
        button = _RoundButton(
            master,
            text=CLOSE_GLYPH,
            font=self._icon_font,
            width=size,
            height=size,
            corner_radius=size // 2,
            fg_color=self._panel,
            hover_color=self._panel if self.glass is not None else CLOSE_HOVER,
            text_color=self.look.foreground,
            command=self.close,
            on_hover=lambda on: self._on_round_hover(button, on),
        )
        add_tooltip(button, tip)
        self._round_buttons.append(button)
        return button

    def _on_round_hover(self, button: _RoundButton, on: bool) -> None:
        if on:
            self._set_hot(button)
        elif self._round_hot is button:
            self._set_hot(None)

    def _primary_fill(self) -> str:
        """A primary button's fill: a hole onto its top-lit pill on the glass, else the flat orange tint."""
        return KEY_COLOUR if self.glass is not None else _mix(self.look.surface, GLOW, PRIMARY_FILL)

    def _text_button(
        self, master: Any, text: str, command: Callable[[], None], *, primary: bool = False
    ) -> ctk.CTkButton:
        look = self.look
        surface = look.surface
        return ctk.CTkButton(
            master,
            text=text,
            font=theme.font(14, bold=primary),
            width=40,
            height=40,
            corner_radius=20,  # a pill, as the bar's and the title's
            border_width=1 if primary else 0,
            border_color=GLOW if primary else surface,
            fg_color=self._primary_fill() if primary else "transparent",
            hover_color=_mix(surface, GLOW, PRIMARY_HOVER) if primary else self._hover,
            text_color=look.foreground,
            command=command,
        )

    def _build_top_band(self) -> None:
        """The title pill, top left on the overlay (the title, the episode line, "Ends at …"; a
        press on it moves the window), and a round ✕ top right (the floating bar's look, owner
        2026-11-21: docs/player/2026-11-21-floating-bar-design.md)."""
        look = self.look
        pill = self.top_band = ctk.CTkFrame(
            self.overlay, fg_color=self._panel, corner_radius=PILL_RADIUS
        )
        self.title_label = ctk.CTkLabel(
            pill, text=look.title, font=theme.font(15, bold=True), text_color=look.foreground
        )
        self.title_label.pack(side="left", padx=(16, 8), pady=5)
        self.line_label = ctk.CTkLabel(pill, text="", font=theme.font(14), text_color=look.muted)
        self.line_label.pack(side="left", padx=(0, 6))
        self.ends_label = ctk.CTkLabel(pill, text="", font=theme.font(13), text_color=look.muted)
        self.ends_label.pack(side="left", padx=(6, 16))
        for widget in (pill, self.title_label, self.line_label, self.ends_label):
            widget.bind("<ButtonPress-1>", self._on_press_band, add="+")
        self.close_button = self._close_circle(self.overlay, look.text("close_tip"), 40)

    def _build_bottom_band(self) -> None:
        """The floating bar: one rounded card above the video's bottom edge (`_size_bar`):
        [⏮] ⟲ ▶ ⟳ [⏭], the times around the seek bar, the sound, [Episodes], Audio, Subtitles,
        Settings, the mini player and full screen."""
        look = self.look
        band = self.bottom_band = ctk.CTkFrame(
            self.overlay, fg_color=self._panel, corner_radius=BAR_RADIUS, height=BAR_HEIGHT,
            width=BAR_LEAST,
        )
        band.pack_propagate(False)
        self._time_tip = tk.Label(  # the time under the pointer on the seek bar
            self.overlay,
            bg=look.surface,
            fg=look.foreground,
            font=theme.font(13).create_scaled_tuple(self._scale()),
            padx=self._px(6),
            pady=self._px(2),
        )
        row = ctk.CTkFrame(band, fg_color="transparent")
        row.pack(fill="both", expand=True, padx=8, pady=4)
        self.back_button, _tip = self._icon_button(
            row, BACK_GLYPH, lambda: self.jump(-JUMP_BACK_MS), look.text("back_tip"), size=36
        )
        self.back_button.pack(side="left")
        self.play_button, self._play_tip = self._icon_button(
            row, PLAY_GLYPH, self.toggle_pause, look.text("play_tip"), size=44
        )
        self.play_button.configure(font=ctk.CTkFont(family=self._icon_font.cget("family"), size=22))
        self.play_button.pack(side="left", padx=1)
        self.forward_button, _tip = self._icon_button(
            row, FORWARD_GLYPH, lambda: self.jump(JUMP_FORWARD_MS), look.text("forward_tip"),
            size=36,
        )
        self.forward_button.pack(side="left")
        # ⏮ / ⏭ around them, only for an episode (`_show_episode_buttons`).
        dimmed = _mix(look.surface, look.foreground, 0.35)
        self.previous_button, _tip = self._icon_button(
            row, PREVIOUS_GLYPH, self.previous_episode, look.text("previous_tip"), size=36
        )
        self.next_button, _tip = self._icon_button(
            row, NEXT_GLYPH, self.next_episode, look.text("next_tip"), size=36
        )
        for button in (self.previous_button, self.next_button):
            button.configure(text_color_disabled=dimmed)
        label: dict[str, Any] = {"font": theme.font(13), "text_color": look.muted, "width": 52}
        self.elapsed_label = ctk.CTkLabel(row, text="0:00", anchor="e", **label)
        self.elapsed_label.pack(side="left", padx=(6, 0))
        # The right-hand side, packed from the right edge inwards; then the seek bar between.
        self.full_screen_button, self._full_screen_tip = self._icon_button(
            row, FULL_SCREEN_GLYPH, self.toggle_full_screen, look.text("full_screen_tip"),
            size=36,
        )
        self.full_screen_button.pack(side="right")
        self.mini_button, _tip = self._icon_button(
            row, "", self.toggle_mini, look.text("mini_tip"), size=36
        )
        # Picture in picture (owner's pick, 2026-11-29): Windows' icon font has no such sign, so
        # it is drawn, at the screen's own pixels (`mini_icon`).
        icon = mini_icon(self._px(MINI_ICON), look.foreground)
        self._mini_icon = ctk.CTkImage(
            light_image=icon, dark_image=icon, size=(MINI_ICON, MINI_ICON)
        )
        self.mini_button.configure(image=self._mini_icon)
        self.mini_button.pack(side="right")
        self.more_button, _tip = self._icon_button(
            row, SETTINGS_GLYPH, self.open_more_menu, look.text("more_tip"), size=36
        )
        self.more_button.pack(side="right")
        self.subtitles_button, _tip = self._icon_button(
            row, SUBTITLES_GLYPH, self.open_subtitle_menu, look.text("subtitles"), size=36
        )
        self.subtitles_button.pack(side="right")
        self.audio_button, _tip = self._icon_button(
            row, AUDIO_GLYPH, self.open_audio_menu, look.text("audio"), size=36
        )
        self.audio_button.pack(side="right")
        # Episodes: packed only for a Play with an episode list (`play`).
        self.episodes_button, _tip = self._icon_button(
            row, EPISODES_GLYPH, self.toggle_episodes, look.text("episodes"), size=36
        )
        self.volume_slider = ctk.CTkSlider(
            row,
            from_=0,
            to=VOLUME_MAX,
            number_of_steps=VOLUME_MAX,
            width=80,
            height=16,
            fg_color=self._track,
            progress_color=look.foreground,
            button_color=look.foreground,
            button_hover_color=look.foreground,
            command=lambda value: self.set_volume(round(float(value)), flash=False),
        )
        self.volume_slider.set(self._volume)
        self.volume_slider.pack(side="right", padx=(0, 8))
        self.mute_button, self._mute_tip = self._icon_button(
            row, VOLUME_GLYPH, self.toggle_mute, look.text("mute_tip"), size=36
        )
        self.mute_button.pack(side="right")
        self.remaining_label = ctk.CTkLabel(row, text="", anchor="w", **label)
        self.remaining_label.pack(side="right", padx=(0, 6))
        self.seek_bar = self._seek_canvas(row, height=SEEK_HEIGHT)
        self.seek_bar.pack(side="left", fill="x", expand=True, padx=6)

    def _size_bar(self) -> None:
        """The bar's width: BAR_SHARE of the video's, at least BAR_LEAST, within the margins."""
        try:
            width = self.overlay.winfo_width() / self._scale()
        except tk.TclError:
            return
        room = max(200.0, width - 2 * BAR_INSET)
        wanted = min(room, max(width * BAR_SHARE, BAR_LEAST))
        if abs(float(self.bottom_band.cget("width")) - wanted) >= 1:
            self.bottom_band.configure(width=round(wanted))

    def _build_mini_controls(self) -> None:
        """The mini player's few controls, straight on the overlay (the picture between them):
        play / pause in the middle, back to the window and ✕ top right, the time and a thin
        seek line along the bottom (`_layout_controls` places them)."""
        look = self.look
        overlay = self.overlay
        family = self._icon_font.cget("family")

        def floating(glyph: str, command: Callable[[], None], tip: str) -> ctk.CTkButton:
            button, _tip = self._icon_button(overlay, glyph, command, tip, size=36)
            button.configure(fg_color=self._panel)
            return button

        self.mini_play_button, self._mini_play_tip = self._icon_button(
            overlay, PLAY_GLYPH, self.toggle_pause, look.text("play_tip"), size=56
        )
        self.mini_play_button.configure(
            height=56,
            corner_radius=28,
            fg_color=self._panel,
            font=ctk.CTkFont(family=family, size=24),
        )
        self.mini_window_button = floating(
            BIG_GLYPH, self.toggle_mini, look.text("back_to_window_tip")
        )
        self.mini_close_button = self._close_circle(overlay, look.text("close_mini_tip"), 36)
        strip = self.mini_strip = ctk.CTkFrame(overlay, fg_color=self._panel, corner_radius=0)
        self.mini_time_label = ctk.CTkLabel(
            strip, text="0:00", font=theme.font(13), text_color=look.muted, height=20
        )
        self.mini_time_label.pack(side="left", padx=(10, 6), pady=4)
        self.mini_seek_bar = self._seek_canvas(strip, height=18)
        self.mini_seek_bar.pack(side="left", fill="x", expand=True, padx=(0, 10))

    def _seek_canvas(self, master: Any, *, height: int) -> tk.Canvas:
        """A seek bar (the window's or the mini player's): click or drag to jump."""
        bar = tk.Canvas(
            master,
            height=self._px(height),
            bg=self._panel,
            highlightthickness=0,
            cursor="hand2",
        )
        bar.bind("<Configure>", lambda _event: self._draw_seek(), add="+")
        bar.bind("<ButtonPress-1>", self._seek_press)
        bar.bind("<B1-Motion>", self._seek_drag)
        bar.bind("<ButtonRelease-1>", self._seek_release)
        bar.bind("<Motion>", self._seek_hover, add="+")
        bar.bind("<Leave>", lambda _event: self._time_tip.place_forget())
        return bar

    def _build_floating(self) -> None:
        look = self.look
        overlay = self.overlay
        self.skip_button = ctk.CTkButton(
            overlay,
            text=look.text("skip_intro"),
            font=theme.font(15, bold=True),
            height=44,
            corner_radius=22,
            border_width=1,
            border_color=GLOW,
            fg_color=self._primary_fill(),
            hover_color=_mix(look.surface, GLOW, PRIMARY_HOVER),
            text_color=look.foreground,
            command=self.skip_intro,
        )

        self.credits_button = ctk.CTkButton(
            overlay,
            text=look.text("skip_credits"),
            font=theme.font(15, bold=True),
            height=44,
            corner_radius=22,
            border_width=1,
            border_color=GLOW,
            fg_color=self._primary_fill(),
            hover_color=_mix(look.surface, GLOW, PRIMARY_HOVER),
            text_color=look.foreground,
            command=self.skip_credits,
        )

        card = self.countdown_card = ctk.CTkFrame(
            overlay, fg_color=self._panel, corner_radius=BAR_RADIUS
        )
        heading = ctk.CTkFrame(card, fg_color="transparent")
        heading.pack(anchor="w", padx=16, pady=(14, 10))
        # "Next episode " · "S05E03" · " in 7…": the bar's time labels' words, the code the one emphasis.
        words: dict[str, Any] = {"font": theme.font(CARD_TEXT_SIZE), "text_color": look.muted}
        self.countdown_label = ctk.CTkLabel(heading, text="", **words)
        self.countdown_label.pack(side="left")
        self.countdown_code = ctk.CTkLabel(
            heading, text="", font=theme.font(CARD_TEXT_SIZE, bold=True), text_color=look.foreground
        )
        self.countdown_code.pack(side="left")
        self.countdown_after = ctk.CTkLabel(heading, text="", **words)
        self.countdown_after.pack(side="left")
        buttons = ctk.CTkFrame(card, fg_color="transparent")
        buttons.pack(fill="x", padx=16, pady=(0, 14))
        self.play_now_button = self._text_button(
            buttons, look.text("play_now"), self.want_next, primary=True
        )
        self.play_now_button.configure(width=110)
        self.play_now_button.pack(side="left")
        self.cancel_button = self._text_button(buttons, look.text("cancel"), self.cancel_countdown)
        self.cancel_button.configure(width=110)
        self.cancel_button.pack(side="left", padx=(8, 0))

        prompt = self.prompt_card = ctk.CTkFrame(
            overlay, fg_color=self._panel, corner_radius=BAR_RADIUS
        )
        self.resume_button = self._text_button(
            prompt, look.text("resume", time="0:00"), self.resume, primary=True
        )
        self.resume_button.configure(width=260, height=44, corner_radius=22)
        self.resume_button.pack(fill="x", padx=20, pady=(20, 10))
        self.start_over_button = self._text_button(
            prompt, look.text("start_over"), self.start_over
        )
        self.start_over_button.configure(width=260, height=44, corner_radius=22)
        self.start_over_button.pack(fill="x", padx=20, pady=(0, 20))

        # The sign in the middle for play / pause, a jump and the sound (`flash`, owner 2026-11-20): a small window of
        # its own just big enough for its card (so it can fade, which one panel on the glass can't), no border (owner
        # 2026-12-06), clicks going through it to the picture (`_click_through`).
        sign = self.sign = _Overlay(self, bg=KEY_COLOUR, highlightthickness=0)
        sign.withdraw()
        sign.overrideredirect(True)
        try:
            sign.attributes("-transparentcolor", KEY_COLOUR)
        except tk.TclError:
            pass  # not on Windows: the sign window is opaque
        flash = self.flash_card = ctk.CTkFrame(sign, fg_color=look.surface, corner_radius=18, border_width=0)
        flash.pack()
        self.flash_glyph = ctk.CTkLabel(
            flash,
            text="",
            font=ctk.CTkFont(family=_icon_family(self), size=40),
            text_color=look.foreground,
            width=72,
        )
        self.flash_glyph.pack(padx=24, pady=18)
        self.flash_text = ctk.CTkLabel(
            flash, text="", font=theme.font(16), text_color=look.foreground
        )
        self.notice_label = ctk.CTkLabel(
            overlay,
            text="",
            font=theme.font(15),
            text_color=look.foreground,
            fg_color=self._panel,
            corner_radius=BAR_RADIUS,
            height=38,
        )

    # -- the overlay following the video -------------------------------------------------------

    def _follow_later(self) -> None:
        if "follow" not in self._jobs:
            self._jobs["follow"] = self.after_idle(self._follow)

    def _follow(self) -> None:
        self._jobs.pop("follow", None)
        if self._closed or not self.winfo_exists():
            return
        try:
            if self.state() in ("withdrawn", "iconic"):
                return
            video = self.video
            width, height = max(1, video.winfo_width()), max(1, video.winfo_height())
            x, y = video.winfo_rootx(), video.winfo_rooty()
            if self._win32:  # first: put above its owner after the move, it undid the move
                if self.glass is not None:  # the glass right above the player, the overlay above it
                    _own(self.glass, self)
                    _own(self.overlay, self.glass)
                else:
                    _own(self.overlay, self)
            for layer in self._layers():
                layer.geometry(f"{width}x{height}+{x}+{y}")
                if layer.state() == "withdrawn":
                    layer.deiconify()
            self._take_thumbs()
        except tk.TclError:
            pass

    def _on_map(self, event: Any) -> None:
        if event.widget is self:
            self._follow_later()

    def _on_unmap(self, event: Any) -> None:
        if event.widget is self and not self._closed:
            try:
                for layer in self._layers():
                    layer.withdraw()
            except tk.TclError:
                pass

    def _on_press_band(self, _event: Any) -> None:
        self._drag()

    def _drag(self) -> None:
        if self._native is None or self._full_screen:
            return
        for layer in self._layers():
            layer.withdraw()  # it would lag behind: back once the window is let go
        try:
            self._native.start_drag(self.winfo_id())
        finally:
            self._follow_later()

    def _on_configure(self, event: Any) -> None:
        self._follow_later()
        if event.widget is self.video and self._fill:
            self._unschedule("fill")  # the crop to the new shape once the resize settles
            self._schedule("fill", FILL_MS, self._apply_fill)
        if event.widget is self and self._mini:
            job = self._jobs.pop("shape", None)
            if job is not None:
                self.after_cancel(job)
            self._schedule("shape", SHAPE_MS, self.reshape)

    def _on_double(self, _event: Any) -> None:
        """A double click on the picture: full screen, from the window or the mini player; in
        full screen, back to whichever it came from (`toggle_full_screen`)."""
        self._unschedule("hold")
        self._unschedule("click")  # its first click doesn't play / pause
        self._click_from = None
        self.toggle_full_screen()

    def _on_video_press(self, event: Any) -> None:
        where = (int(event.x_root), int(event.y_root))
        self._click_from = where
        self._press = where if not self._full_screen else None  # a drag moves the window
        self._unschedule("hold")
        self._schedule("hold", HOLD_MS, self._start_hold)

    def _start_hold(self) -> None:
        """The press held still on the picture: HOLD_RATE until it is let go (`_end_hold`); no
        click, no drag of the mini player."""
        self._jobs.pop("hold", None)
        if (
            self._click_from is None  # let go, or a drag
            or not self._started
            or self._paused
            or self._prompt
            or self._ended
            or self._cut is not None
        ):
            return
        self._click_from = self._press = None
        self._held = self._rate
        self.worker.submit(lambda engine: engine.set_rate(HOLD_RATE))
        speed = speed_text(HOLD_RATE, self.look.decimal_mark)
        self.show_notice(self.look.text("speed", speed=speed) + "  ▶▶", seconds=3_600.0)

    def _end_hold(self) -> None:
        if self._held is None:
            return
        self._held = None
        rate = self._rate  # what [ / ] made it meanwhile, else what it was
        self.worker.submit(lambda engine: engine.set_rate(rate))
        self.hide_notice()

    @property
    def held(self) -> bool:
        """Whether a press held on the picture plays it faster now (tests)."""
        return self._held is not None

    def _on_video_release(self, _event: Any) -> None:
        """The picture clicked (pressed and let go where it was): play / pause, after CLICK_WAIT_MS
        so a double click (full screen, `_on_double`) doesn't pause and play first."""
        self._unschedule("hold")
        if self._held is not None:
            self._end_hold()
            return
        clicked, self._click_from = self._click_from is not None, None
        if clicked and self._started and not self._prompt:
            self._unschedule("click")
            self._schedule("click", CLICK_WAIT_MS, self._on_click)

    def _on_context(self, event: Any) -> str:
        """A right-click on the picture: the menu at the pointer (`open_context_menu`). No drag, no play / pause."""
        self.open_context_menu((int(event.x_root), int(event.y_root)))
        return "break"

    def _on_click(self) -> None:
        self._jobs.pop("click", None)
        if self._started and not self._prompt:
            self.press("space")

    def _unschedule(self, name: str) -> None:
        job = self._jobs.pop(name, None)
        if job is not None:
            try:
                self.after_cancel(job)
            except tk.TclError:
                pass

    def _on_video_drag(self, event: Any) -> None:
        """The mini player's picture pressed and moved: the window follows (Windows' own move),
        then tucks into a corner it was let go near (`tuck`). A press alone stays a click."""
        if self._held is not None:
            return  # held for the speed: no drag
        start = self._click_from
        if start is not None:
            moved = max(abs(int(event.x_root) - start[0]), abs(int(event.y_root) - start[1]))
            if moved >= DRAG_START_PX:
                self._click_from = None  # a drag, not a click
                self._unschedule("hold")
        if self._press is None or self._full_screen:
            return
        x, y = self._press
        if max(abs(int(event.x_root) - x), abs(int(event.y_root) - y)) < DRAG_START_PX:
            return
        self._press = None
        self._drag()
        if self._mini:
            self.tuck()

    def tuck(self) -> None:
        """The mini player let go near or past an edge of the work area: flush against it."""
        if not self._mini or self._closed:
            return
        try:
            self.update_idletasks()
            place = _place_of(self.geometry())
            video = self.video
            shown = (
                video.winfo_rootx(),
                video.winfo_rooty(),
                video.winfo_width(),
                video.winfo_height(),
            )
        except tk.TclError:
            return
        if place is None:
            return
        target = tucked(shown, self._work_area(), self._scale())
        if target != shown:
            x, y = place[0] + target[0] - shown[0], place[1] + target[1] - shown[1]
            self.geometry(f"+{x}+{y}")

    def reshape(self) -> None:
        """The mini player resized by its edges: back to 16:9 (`mini_shape`), once the mouse
        button is let go."""
        self._jobs.pop("shape", None)
        if not self._mini or self._closed:
            return
        if self._button_down():
            self._schedule("shape", SHAPE_MS, self.reshape)
            return
        try:
            size = (self.winfo_width(), self.winfo_height())
        except tk.TclError:
            return
        scale = self._scale()
        least, most = self._mini_limits()
        width, height = mini_shape(size, self._mini_size or size, least, most, self._ratio)
        if abs(width - size[0]) > 1 or abs(height - size[1]) > 1:
            self.geometry(f"{round(width / scale)}x{round(height / scale)}")
        self._mini_size = (width, height)

    def _on_video_size(self, event: VideoSize) -> None:
        """libVLC says how big the picture is (or, with 0 x 0, that there is none): the mini player
        takes its shape (`_use_shape`)."""
        if event.generation != self._generation:
            return
        self._video_size = (event.width, event.height)
        self._use_shape()

    def _use_shape(self) -> None:
        """The shape the mini player keeps follows the picture the person chose, else the video's own (16:9
        until it is known): another shape reshapes the mini player once, its corner or edge kept."""
        ratio = shape_ratio(self._video_size, self._shape)
        if abs(ratio - self._ratio) < 0.005:
            return
        self._ratio = ratio
        if self._mini and not self._closed:
            self._limit_mini()
            self._reshape_for_video()

    def _reshape_for_video(self) -> None:
        """The mini player made the new shape, keeping its width where the limits allow: the picture's rectangle
        `anchored` to the corner or edge it is nearest, `tucked` where it was flush (its own maths on what was
        measured before: Tk hasn't moved the window yet)."""
        try:
            self.update_idletasks()
            place = _place_of(self.geometry())
            size = (self.winfo_width(), self.winfo_height())
            video = self.video
            shown = (video.winfo_rootx(), video.winfo_rooty(), video.winfo_width(), video.winfo_height())
        except tk.TclError:
            return
        if place is None:
            return
        scale = self._scale()
        least, most = self._mini_limits()
        width, height = mini_shape(size, size, least, most, self._ratio)
        work = self._work_area()
        target = tucked(anchored(shown, (width, height), work), work, scale)  # the picture fills the mini player
        x, y = place[0] + target[0] - shown[0], place[1] + target[1] - shown[1]
        self.geometry(f"{round(width / scale)}x{round(height / scale)}+{x}+{y}")
        self._mini_size = (width, height)

    # -- the queue -----------------------------------------------------------------------------

    def _schedule(self, name: str, delay_ms: int, action: Callable[[], None]) -> None:
        if not self._closed:
            self._jobs[name] = self.after(delay_ms, action)

    def _drain(self) -> None:
        self._jobs.pop("drain", None)
        while not self._closed:
            try:
                event = self.events.get_nowait()
            except queue.Empty:
                break
            self.handle(event)
        self._schedule("drain", DRAIN_MS, self._drain)

    def handle(self, event: Event) -> None:
        """One piece of news from the other threads."""
        if self._closed:
            return
        if isinstance(event, Incoming):
            self._on_message(event.message)
        elif isinstance(event, InputEnded):
            self.close()
        elif isinstance(event, Tick):
            self._on_tick(event)
        elif isinstance(event, TrackLists):
            self._on_tracks(event)
        elif isinstance(event, VideoSize):
            self._on_video_size(event)
        elif isinstance(event, VideoEnded):
            self._on_ended(event.generation)
        elif isinstance(event, PreviewFrame):
            self._on_preview(event)
        elif isinstance(event, Dropped):
            self._on_drop(event.paths)
        elif isinstance(event, MediaKey):
            self._on_media_key(event.name)
        elif isinstance(event, Outputs):
            self._open_sound_menu(event.devices)
        elif isinstance(event, OutputLost):
            self._on_output_lost()
        elif isinstance(event, SnapshotDone):
            self._on_snapshot(event.ok)

    # -- files dropped from Explorer -------------------------------------------------------------

    def _accept_drops(self) -> None:
        """Explorer drops on the picture and the controls: the window and its layers."""
        drops = self._drops
        if drops is None:
            return
        events = self.events

        def deliver(paths: list[str]) -> None:  # inside a window procedure: only queue
            if paths:
                events.put(Dropped(tuple(paths)))

        windows: tuple[tk.Misc, ...] = (self, *self._layers())
        for window in windows:
            try:
                window_id = window.winfo_id()
            except tk.TclError:
                continue
            if drops.attach(window_id, deliver):
                self._drop_ids.append(window_id)

    def _take_media_keys(self) -> None:
        """The media keys and a headset's buttons, to the video window (app/media_keys.py)."""
        keys = self._media_keys
        if keys is None:
            return
        events = self.events

        def deliver(name: str) -> None:  # inside a window procedure: only queue
            events.put(MediaKey(name))

        try:
            keys.attach(self.video.winfo_id(), deliver)
        except tk.TclError:
            pass

    def _watch_sound(self) -> None:
        """The sound output going away (app/sound_device.py) comes as a "sound_gone" media key."""
        if self._sound is not None:
            events = self.events
            self._sound.start(lambda name: events.put(MediaKey(name)))

    def _take_thumbs(self) -> None:
        """⏮ ⏯ ⏭ under the taskbar preview, on Tk's wrapper (again when Tk made a new one)."""
        thumbs = self._thumbs
        if thumbs is None or self._closed:
            return
        wrapper = _wrapper(self)
        if not wrapper or wrapper == thumbs.window:
            return
        events = self.events

        def deliver(name: str) -> None:  # inside a window procedure: only queue
            events.put(MediaKey(name))

        if thumbs.attach(wrapper, deliver):
            self._update_thumbs()

    def _update_thumbs(self) -> None:
        thumbs = self._thumbs
        if thumbs is None:
            return
        look, message = self.look, self._play
        episodes = message is not None and self._has_episodes()
        if episodes and message is not None:
            tips = (look.text("previous_tip"), "", look.text("next_tip"))
            enabled = (message.previous_label is not None, True, message.next_label is not None)
        else:
            tips = (look.text("back_tip"), "", look.text("forward_tip"))
            enabled = (True, True, True)
        playing = self._started and not self._paused
        middle = look.text("pause_tip" if playing else "play_tip")
        thumbs.update(playing, (tips[0], middle, tips[2]), enabled)

    def _on_media_key(self, name: str) -> None:
        """▶⏸ plays / pauses, ⏹ pauses, ⏭ / ⏮ the next / previous episode (a jump for a film)."""
        message = self._play
        if message is None:
            return
        if name in ("lock", "sound_gone"):  # Windows locked, the headphones gone: a pause
            if self._started and not self._paused and not self._ended:
                self.toggle_pause()
                key = "paused_locked" if name == "lock" else "paused_sound"
                self.show_notice(self.look.text(key), seconds=60.0)
            return
        self.activity()
        if name == "play_pause":
            self.toggle_pause()
        elif name == "stop":
            if self._started and not self._paused:
                self.toggle_pause()
        elif name == "next":
            if message.next_label is not None:
                self.next_episode()
            else:
                self.jump(JUMP_FORWARD_MS)
        elif name == "previous":
            if message.previous_label is not None:
                self.previous_episode()
            else:
                self.jump(-JUMP_BACK_MS)

    def _let_go_of_drops(self) -> None:
        drops, ids, self._drop_ids = self._drops, self._drop_ids, []
        if drops is not None:
            for window_id in ids:
                drops.detach(window_id)

    def _on_drop(self, paths: tuple[str, ...]) -> None:
        """A file dropped on the player: the app plays it (the first of a drop), as a file from
        Explorer's "Open with", or says it isn't a video."""
        self.activity()
        try:
            self.lift()
            self.focus_force()
        except tk.TclError:
            pass
        self._say(OpenFile(file=paths[0]))

    def _say(self, message: Message) -> None:
        self._send(encode(message))

    def _on_message(self, message: Message) -> None:
        if isinstance(message, Play):
            self.play(message)
        elif isinstance(message, LoadSubtitle):
            self._load_subtitle(message.path, message.language, message.name, message.forced)
        elif isinstance(message, Notice):
            self.show_notice(message.text)

    # -- a video -------------------------------------------------------------------------------

    def play(self, message: Play) -> None:
        """Show `message`'s video (the one before reported Stopped first)."""
        self._report_stopped()
        self._play = message
        self._generation += 1
        self._pictures.clear()  # Tk's thread: the old video's pictures go here
        self._asked = self._hover_place = None
        self._position = message.start_ms  # also what a Stopped says before it starts
        self._duration = 0
        self._started = False
        self._paused = True
        self._ended = False
        self._pending = 0
        self._reported_at = None
        self._audio = self._subtitles = ()
        self._audio_id = self._subtitle_id = None
        self._picked_audio = self._picked_subtitles = None
        self._always = {"audio": message.always_audio, "subtitles": message.always_subtitles}
        self._applied = set()
        self._new_subtitle = False
        self._countdown_at = None
        self._countdown_cancelled = False
        self._want_sent = False
        self._sound_set = False
        self._zero_wait = False
        self._cut = None
        self._chapters = ()
        self._loaded_subtitle = self._loaded_id = None
        self._loaded_name = ""
        self._audio_playing = -1
        self._others_ok = message.others_ok
        self._have_full = {language_key(code) for code in message.have_full} - {""}
        self._track_names.clear()
        self._loop = False  # repeating and the picture's shape are for one video, as the speed is
        if self._shape:
            self._shape = ""
            self.worker.submit(lambda engine: engine.set_aspect(""))
        self._unschedule("hold")
        self._held = None
        self.title(window_title(self.look.title, message.title, message.line))
        self.title_label.configure(text=message.title)
        self.line_label.configure(text=message.line)
        path, generation = message.file, self._generation
        self.worker.submit(lambda engine: engine.load(path))
        # The delays and the speed were for the video before: in sync and at 1× again. libVLC
        # keeps the speed for the next video; the delays start at 0 with its new input, and
        # `_apply_picture` gives only this video's own (none yet) after its play.
        if self._rate != 1.0:
            self.worker.submit(lambda engine: engine.set_rate(1.0))
        self._rate = 1.0
        self._delays = {"audio": 0, "subtitles": 0}
        self._previous_sent = False
        self._show_episode_buttons()
        self._show_credits(False)
        self._hide_episodes()
        if message.episodes:
            if not self.episodes_button.winfo_manager():
                self.episodes_button.pack(side="right", after=self.audio_button)
        else:
            self.episodes_button.pack_forget()
        self.worker.watch(generation)
        self._show_skip(False)
        self._show_countdown(False)
        if message.ask_resume and message.start_ms > 0:
            self.resume_button.configure(text=self.look.text("resume", time=clock(message.start_ms)))
            self._show_prompt(True)
        else:
            self._show_prompt(False)
            self._begin(message.start_ms, seek=message.start_ms > 0)
        self._update_play_button()
        self._draw_seek()
        self._update_times()
        self.activity()
        try:
            self.focus_force()
        except tk.TclError:
            pass

    def resume(self) -> None:
        if self._play is not None and self._prompt:
            self._begin(self._play.start_ms, seek=True)

    def start_over(self) -> None:
        if self._play is not None and self._prompt:
            self._begin(0, seek=True)

    def _begin(self, start_ms: int, *, seek: bool) -> None:
        self._show_prompt(False)
        if seek:
            self.worker.submit(lambda engine: engine.seek(start_ms))
        self._pending = self.worker.submit(lambda engine: engine.play())
        self._apply_picture()
        self._started = True
        self._paused = False
        self._position = start_ms
        self._zero_wait = start_ms > 0
        self._update_play_button()
        self._apply_tracks()
        self.activity()

    def _apply_picture(self) -> None:
        """Right after a play: the delays set again (libVLC drops them with a new input: a video
        opened again, one played again after its end, keys pressed at the resume prompt) and
        Fill kept on."""
        for kind, ms in self._delays.items():
            if ms:
                self._send_delay(kind, ms)
        if self._fill:
            self._apply_fill()
        if self._shape:
            shape = self._shape
            self.worker.submit(lambda engine: engine.set_aspect(shape))

    def _report_stopped(self) -> None:
        if self._play is not None and not self._ended:
            self._say(Stopped(ms=self._position, duration_ms=self._duration))

    def _report(self) -> None:
        state: Literal["playing", "paused"] = "paused" if self._paused else "playing"
        self._say(Position(ms=self._position, duration_ms=self._duration, state=state))
        self._reported_at = self._now()

    def _on_tick(self, tick: Tick) -> None:
        if tick.generation != self._generation or tick.done < self._pending or self._ended:
            return
        if tick.duration_ms > 0:
            self._duration = tick.duration_ms
        if not self._started:
            # Loaded, not playing yet (the resume prompt): libVLC has no position, and the
            # one to keep (a Stopped now) is where the video would start.
            self._update_times()
            self._draw_seek()
            return
        if self._cut is not None:
            return  # stopped early: libVLC's ended player says nothing that counts
        if self._zero_wait:
            if tick.ms == 0:
                return  # libVLC hasn't opened it or applied the start time yet
            self._zero_wait = False
        self._position = tick.ms
        if self._started and not self._sound_set and tick.ms > 0:
            # libVLC has no sound output before a video plays: the volume and mute again now.
            self._sound_set = True
            volume, muted = self._volume, self._muted
            self.worker.submit(lambda engine: engine.volume(volume))
            self.worker.submit(lambda engine: engine.mute(muted))
        if self._started and not self._paused and self._duration > 0:
            if self._reported_at is None or self._now() - self._reported_at >= REPORT_S:
                self._report()
        self._draw_seek()
        self._update_times()
        self._update_markers()

    def _on_ended(self, generation: int) -> None:
        if (
            generation != self._generation
            or self._ended
            or self._play is None
            or self._cut is not None
        ):
            return
        if not played_to_the_end(self._position, self._duration, self._play.credits_ms):
            self._stopped_early()
            return
        if self._loop:
            self._play_again()
            return
        countdown_running = self._countdown and not self._countdown_cancelled
        if self._sleep == SLEEP_END:  # the sleep timer: no next episode, the end stays
            countdown_running = False
            self._sleep = 0
            self.show_notice(self.look.text("sleep_paused"))
        if self._duration > 0:
            self._position = self._duration
        self._ended = True
        self._paused = True
        self._say(Ended(duration_ms=self._duration))
        if countdown_running:
            self.want_next()
        self._show_skip(False)
        self._show_countdown(False)
        self._update_play_button()
        self._draw_seek()
        self._update_times()
        self.activity()

    def _play_again(self) -> None:
        """R: the video played to its end again from the start: opened afresh (libVLC plays an ended one
        only anew) with its tracks picked again and a subtitle found for it back on. No Ended is sent."""
        self._position = 0
        self._countdown_at = None
        self._show_skip(False)
        self._show_countdown(False)
        self._cut = 0
        self._reopen()
        self._put_found_subtitle_back()

    def _stopped_early(self) -> None:
        """libVLC's end event far from the end: a read failed part-way (the share or Wi-Fi gone,
        a cut-off file). No Ended (it would be marked watched): a pause at the last real
        position, the window as it was."""
        self._cut = self._position
        self._paused = True
        self._say(Happened(kind="read_failed"))
        self.show_notice(self.look.text("read_failed"), seconds=READ_FAILED_NOTICE_S)
        self._countdown_at = None
        self._show_skip(False)
        self._show_countdown(False)
        self._report()
        self._update_play_button()
        self._draw_seek()
        self._update_times()
        self.activity()

    def _reopen(self) -> None:
        """Play after a video stopped early: the file opened again where it stopped, its
        tracks picked again (a language picked by hand in it first) once its fresh track lists
        come: the old ones would be picked from before libVLC has opened it, and lost."""
        cut, self._cut = self._cut, None
        if self._play is None or cut is None:
            return
        path = self._play.file
        self.worker.submit(lambda engine: engine.load(path))
        self._audio = self._subtitles = ()
        self.worker.watch(self._generation)  # the lists reported again, even when unchanged
        self._applied = set()
        self._sound_set = False
        self._begin(cut, seek=cut > 0)

    # -- playing -------------------------------------------------------------------------------

    def toggle_pause(self) -> None:
        """Play / pause. Its sign goes on screen before the controls come back (owner, 2026-11-29:
        with the controls hidden, drawing them took most of the sign's time)."""
        if self._prompt:
            self.activity()
            self.resume()
            return
        if not self._started:
            self.activity()
            return
        if self._paused and self._cut is not None:
            self.flash(PLAY_GLYPH)
            self.activity()
            self._reopen()
            self._report()
            return
        if self._paused:
            self._pending = self.worker.submit(lambda engine: engine.play())
            if self._ended:  # played to the end: from the start again
                self._ended = False
                self._position = 0
                self._countdown_at = None
                self._want_sent = False
                self._previous_sent = False
                self._apply_picture()  # a new input: the delays again
            self._paused = False
        else:
            self.worker.submit(lambda engine: engine.pause())
            self._paused = True
        self.flash(PAUSE_GLYPH if self._paused else PLAY_GLYPH)
        self.activity()
        self._report()
        self._update_play_button()

    def jump(self, ms: int) -> None:
        if not self._started or self._ended:
            return
        self._seek(self._position + ms)
        self.flash(BACK_GLYPH if ms < 0 else FORWARD_GLYPH, clock(self._position))

    def seek_to_fraction(self, fraction: float) -> None:
        if self._duration > 0:
            self._seek(round(max(0.0, min(1.0, fraction)) * self._duration))

    def skip_intro(self) -> None:
        if self._play is not None and self._play.intro is not None:
            self._seek(self._play.intro[1])

    def _seek(self, ms: int) -> None:
        if not self._started or self._ended:
            return
        if self._duration > 0:
            ms = min(ms, max(0, self._duration - END_ROOM_MS))
        target = max(0, ms)
        if self._cut is not None:
            self._cut = target  # stopped early: where Play opens it again
        else:
            self._pending = self.worker.submit(lambda engine: engine.seek(target))
        if target == 0:
            self._zero_wait = False  # the start asked for: 0 is real now
        self._position = target
        if target < (self._countdown_at or 0):
            self._countdown_at = None
        self._report()
        self._draw_seek()
        self._update_times()
        self._update_markers()
        self.activity()

    def set_volume(self, level: int, *, flash: bool = True) -> None:
        """0–VOLUME_MAX; its sign in the middle unless from the slider (`flash`), which shows it."""
        self._volume = max(0, min(VOLUME_MAX, level))
        volume = self._volume
        self.worker.submit(lambda engine: engine.volume(volume))
        self.volume_slider.set(volume)
        self.activity()
        if flash:
            self.flash(MUTED_GLYPH if self._muted else VOLUME_GLYPH, f"{volume}%")

    def toggle_mute(self) -> None:
        self._muted = not self._muted
        muted = self._muted
        self.worker.submit(lambda engine: engine.mute(muted))
        self.mute_button.configure(text=MUTED_GLYPH if muted else VOLUME_GLYPH)
        self._mute_tip.set_text(self.look.text("unmute_tip" if muted else "mute_tip"))
        self.activity()
        self.flash(MUTED_GLYPH if muted else VOLUME_GLYPH, "" if muted else f"{self._volume}%")

    def _update_play_button(self) -> None:
        playing = self._started and not self._paused
        tip = self.look.text("pause_tip" if playing else "play_tip")
        for button, button_tip in (
            (self.play_button, self._play_tip),
            (self.mini_play_button, self._mini_play_tip),
        ):
            button.configure(text=PAUSE_GLYPH if playing else PLAY_GLYPH)
            button_tip.set_text(tip)
        self._update_thumbs()

    # -- the markers: Skip intro and the countdown ----------------------------------------------

    def _update_markers(self) -> None:
        message = self._play
        if message is None or not self._started or self._ended or self._cut is not None:
            self._show_skip(False)
            self._show_credits(False)
            self._show_countdown(False)
            return
        self._show_skip(intro_button(self._position, message.intro))
        self._show_credits(
            credits_button(
                self._position, self._duration, message.credits_ms, message.next_label is not None
            )
        )
        if (
            message.next_label is None
            or self._duration <= 0
            or self._sleep == SLEEP_END  # the sleep timer stops at this video's end
            or self._countdown_cancelled
            or self._loop  # repeating: no next episode
            or self._want_sent
            or self._previous_sent  # P / ⏮: the episode before is on its way
        ):
            self._show_countdown(False)
            return
        start = countdown_from(self._duration, message.credits_ms)
        if self._position < start:
            self._countdown_at = None
            self._show_countdown(False)
            return
        if self._countdown_at is None:
            self._countdown_at = self._position
        left = COUNTDOWN_S - (self._position - self._countdown_at) // 1000
        if left <= 0:
            self.want_next()
            return
        self._set_countdown_text(message.next_label, left)
        self._show_countdown(True)

    def _set_countdown_text(self, code: str, left: int) -> None:
        """The countdown's words in three labels, the episode's code bold between them."""
        marker = "\ue000"  # a private-use sign no translation holds
        whole = self.look.text("next_episode", label=marker, n=left)
        before, found, after = whole.partition(marker)
        if not found:  # a translation without {label}
            before, code, after = whole, "", ""
        self.countdown_label.configure(text=before)
        self.countdown_code.configure(text=code)
        self.countdown_after.configure(text=after)

    @property
    def countdown_text(self) -> str:
        """The countdown's words as one line (tests)."""
        return "".join(
            label.cget("text")
            for label in (self.countdown_label, self.countdown_code, self.countdown_after)
        )

    def want_next(self, *, by_hand: bool = False) -> None:
        """The countdown reached 0, or Play now (or N / ⏭: `by_hand`): the app sends the next
        episode."""
        if self._want_sent or self._previous_sent or self._play is None:
            return
        self._want_sent = True
        self._say(WantNext(by_hand=by_hand))
        self._show_countdown(False)

    def cancel_countdown(self) -> None:
        self._countdown_cancelled = True
        self._show_countdown(False)

    # -- next / previous episode, sync, speed, Fit / Fill ----------------------------------------

    def _has_episodes(self) -> bool:
        """Whether the app gave this video an episode list (an episode before or after it)."""
        message = self._play
        return message is not None and (
            message.next_label is not None or message.previous_label is not None
        )

    def _show_episode_buttons(self) -> None:
        """⏮ / ⏭ beside the jumps for an episode (the one without a neighbour greyed out);
        none for a film or a file alone."""
        message = self._play
        if message is None or not self._has_episodes():
            self.previous_button.pack_forget()
            self.next_button.pack_forget()
            return
        if not self.previous_button.winfo_manager():
            self.previous_button.pack(side="left", before=self.back_button)
            self.next_button.pack(side="left", after=self.forward_button)
        for button, label in (
            (self.previous_button, message.previous_label),
            (self.next_button, message.next_label),
        ):
            button.configure(state="normal" if label is not None else "disabled")

    def next_episode(self) -> None:
        """N or ⏭: the next episode (nothing without one, or once one was asked for). In the
        credits (where the countdown starts, shown or cancelled) it counts as Play now, so the
        app marks this one watched; before them it is a skip (`by_hand`)."""
        message = self._play
        if message is None or message.next_label is None:
            return
        in_credits = self._duration > 0 and self._position >= countdown_from(
            self._duration, message.credits_ms
        )
        self.want_next(by_hand=not in_credits)

    def previous_episode(self) -> None:
        """P or ⏮: the episode before (WantPrevious, once per video)."""
        message = self._play
        if message is None or message.previous_label is None:
            return
        if self._previous_sent or self._want_sent:
            return
        self._previous_sent = True
        self._say(WantPrevious())
        self._show_countdown(False)

    def shift_sync(self, kind: TrackKind, ms: int) -> None:
        """G / H (the subtitles), J / K (the sound): `ms` later (earlier when negative)."""
        self._set_delay(kind, self._delays[kind] + ms)

    def reset_sync(self, kind: TrackKind) -> None:
        self._set_delay(kind, 0)

    def _set_delay(self, kind: TrackKind, ms: int) -> None:
        if self._play is None:
            return
        self._delays[kind] = ms
        self._send_delay(kind, ms)
        name = "subtitle_delay" if kind == "subtitles" else "audio_delay"
        self.show_notice(self.look.text(name, delay=signed_ms(ms)), seconds=QUICK_NOTICE_S)
        self.activity()

    def _send_delay(self, kind: TrackKind, ms: int) -> None:
        us = ms * 1000  # libVLC's delays are in microseconds
        if kind == "subtitles":
            self.worker.submit(lambda engine: engine.set_spu_delay(us))
        else:
            self.worker.submit(lambda engine: engine.set_audio_delay(us))

    def change_speed(self, step: int) -> None:
        """[ / ] (`step` -1 / 1) through SPEEDS; = (`step` 0) back to 1×."""
        if self._play is None:
            return
        self.set_speed(1.0 if step == 0 else next_speed(self._rate, step))

    def set_speed(self, rate: float) -> None:
        """The speed `rate` (one of SPEEDS) for this and the next videos."""
        if self._play is None:
            return
        self._rate = rate
        self.worker.submit(lambda engine: engine.set_rate(rate))
        speed = speed_text(rate, self.look.decimal_mark)
        self.show_notice(self.look.text("speed", speed=speed), seconds=QUICK_NOTICE_S)
        self.activity()

    def toggle_fill(self) -> None:
        """A: Fit (the whole picture, at first) ↔ Fill (cropped to the window's shape)."""
        self._fill = not self._fill
        if self._fill and self._shape:
            self._shape = ""
            self.worker.submit(lambda engine: engine.set_aspect(""))
        self._apply_fill()
        self.show_notice(
            self.look.text("fill" if self._fill else "fit"), seconds=QUICK_NOTICE_S
        )
        self.activity()

    def _apply_fill(self) -> None:
        self._jobs.pop("fill", None)
        if self._closed:
            return
        try:
            width, height = self.video.winfo_width(), self.video.winfo_height()
        except tk.TclError:
            return
        on = self._fill
        self.worker.submit(lambda engine: engine.set_fill(on, width, height))

    # -- tracks ----------------------------------------------------------------------------------

    def _on_tracks(self, lists: TrackLists) -> None:
        if lists.generation != self._generation:
            return
        before = {track.id for track in self._subtitles}
        self._audio, self._subtitles = lists.audio, lists.subtitles
        self._audio_playing = lists.audio_playing
        if lists.chapters != self._chapters:
            self._chapters = lists.chapters
            self._draw_seek()
        if self._new_subtitle:
            added = [track.id for track in self._subtitles if track.id not in before]
            if added:
                self._subtitle_id = self._loaded_id = added[-1]
                if self._loaded_name:
                    self._track_names[added[-1]] = self._loaded_name
                self._new_subtitle = False
        self._apply_tracks()

    def _apply_tracks(self) -> None:
        """At a video's start, once its tracks are known: the carried language (one picked by hand
        in this video first, when it is opened again), else Always pick."""
        message = self._play
        if message is None or not self._started:
            return
        if "audio" not in self._applied and self._audio:
            self._applied.add("audio")
            carried = self._picked_audio if self._picked_audio is not None else message.carry_audio
            found = pick_track(self._audio, message.always_audio, carried)
            if not (carried or message.always_audio.strip()):
                # Nothing of the person's own: the start sound (never kept as a choice: no hand pick, nothing carried)
                found = pick_start_audio(
                    self._audio, self._audio_playing, message.start_prefer, message.start_fine
                )
            if found is not None:
                self._set_audio(found)
        if "subtitles" not in self._applied and self._subtitles:
            self._applied.add("subtitles")
            found = pick_track(
                self._subtitles,
                message.always_subtitles,
                (
                    self._picked_subtitles
                    if self._picked_subtitles is not None
                    else message.carry_subtitles
                ),
                subtitles=True,
            )
            if found is not None:
                self._set_subtitle(found)

    def _set_audio(self, track_id: int) -> None:
        self._audio_id = track_id
        self.worker.submit(lambda engine: engine.set_audio(track_id))

    def _set_subtitle(self, track_id: int) -> None:
        self._subtitle_id = track_id
        self.worker.submit(lambda engine: engine.set_subtitle(track_id))

    def choose_audio(self, track_id: int) -> None:
        """An audio track picked by hand: for this video, and carried to the next episode."""
        self._applied.add("audio")
        self._set_audio(track_id)
        track = next((t for t in self._audio if t.id == track_id), None)
        self._picked_audio = self._language_of(track) if track is not None else ""
        if track is not None:
            self.show_notice(f"{self.look.text('audio')}: {self._track_label(track)}")
        self._say_tracks()

    def choose_subtitle(self, track_id: int) -> None:
        """A subtitle track (or off) picked by hand: as `choose_audio`."""
        self._applied.add("subtitles")
        self._new_subtitle = False
        self._set_subtitle(track_id)
        if track_id == SUBTITLES_OFF:
            self._picked_subtitles = OFF
            label = self.look.text("subtitles_off")
        else:
            track = next((t for t in self._subtitles if t.id == track_id), None)
            self._picked_subtitles = self._language_of(track) if track is not None else ""
            label = self._track_label(track) if track is not None else ""
        self.show_notice(f"{self.look.text('subtitles')}: {label}")
        self._say_tracks()

    def _say_tracks(self) -> None:
        message = self._play
        carried_audio = message.carry_audio if message is not None else ""
        carried_subtitles = message.carry_subtitles if message is not None else ""
        audio = self._picked_audio if self._picked_audio is not None else carried_audio
        subtitles = (
            self._picked_subtitles if self._picked_subtitles is not None else carried_subtitles
        )
        self._say(Tracks(audio=audio, subtitles=subtitles))

    def next_subtitle(self) -> None:
        if not self._started:
            return
        options = [SUBTITLES_OFF, *(track.id for track in self._subtitles)]
        current = self._subtitle_id if self._subtitle_id is not None else SUBTITLES_OFF
        index = options.index(current) if current in options else 0
        self.choose_subtitle(options[(index + 1) % len(options)])

    def next_audio(self) -> None:
        if not self._started or not self._audio:
            return
        options = [track.id for track in self._audio]
        current = self._audio_id if self._audio_id is not None else options[0]
        index = options.index(current) if current in options else 0
        self.choose_audio(options[(index + 1) % len(options)])

    def always_pick(self, kind: TrackKind, language: str) -> None:
        """Always pick `language` for `kind` (the app stores it); switched to now when the video
        has it. No hand pick: nothing to carry."""
        self._always[kind] = language
        self._say(AlwaysPick(kind=kind, language=language))
        if not language or not self._started:
            return
        if kind == "audio":
            found = pick_track(self._audio, language, "")
            if found is not None:
                self._set_audio(found)
        else:
            found = pick_track(self._subtitles, language, "", subtitles=True)
            if found is not None:
                self._set_subtitle(found)

    def find_subtitles(self, language: str) -> None:
        """Ask the app for subtitles in `language`; it answers LoadSubtitle or a Notice. A language that has full
        ones already asks for other ones (when the server can)."""
        other = self._others_ok and language_key(language) in self._have_full
        self._say(FindSubtitles(language=language, other=True) if other else FindSubtitles(language=language))
        self._finding = language
        self.show_notice(self.look.text("looking"), seconds=LOOKING_S)

    def _load_subtitle(self, path: str, language: str = "", name: str = "", forced: bool = False) -> None:
        self.hide_notice()
        if self._play is None:
            return
        if not forced:  # a full subtitle: that language is looked for "others" from now on
            self._have_full.add(language_key(language or self._finding))
            self._have_full.discard("")
        self.worker.submit(lambda engine: engine.add_subtitle(path))
        self._loaded_subtitle = path
        self._loaded_name = name.strip()
        self._applied.add("subtitles")
        self._new_subtitle = True
        self._picked_subtitles = language or self._finding
        self._say_tracks()

    def _language_of(self, track: Track) -> str:
        key = language_key(track.language)
        if key:
            return key
        for code, _name in LANGUAGES:
            if pick_track([track], code, "") == track.id:
                return code
        return ""

    def _subtitle_labels(self) -> dict[int, str]:
        """Each subtitle track's label in the menu; two of one name are numbered: "English", "English 2"."""
        labels: dict[int, str] = {}
        seen: dict[str, int] = {}
        for track in self._subtitles:
            label = self._track_label(track)
            seen[label] = seen.get(label, 0) + 1
            labels[track.id] = label if seen[label] == 1 else f"{label} {seen[label]}"
        return labels

    def _foreign_lines_label(self, track: Track) -> str | None:
        """A subtitle track flagged forced, or named "Forced" by whoever made the file: its name in plain words
        ("English · foreign speech only"; the word "forced" is never shown). None for any other track."""
        name = track.name.strip()
        if not _FORCED_WORD.search(name):
            return None
        rest = _FORCED_WORD.sub("", name).strip(" -–·:,.()[]")
        if not rest:
            key = self._language_of(track)
            rest = self._language_name(key, "subtitles") if key else ""
        return self.look.text("foreign_lines", label=rest) if rest else self.look.text("only_foreign")

    def _track_label(self, track: Track) -> str:
        if track.id in self._track_names and track in self._subtitles:
            return self._track_names[track.id]
        if track in self._subtitles and (foreign := self._foreign_lines_label(track)) is not None:
            return foreign
        if track.name.strip():
            return track.name.strip()
        number = next((i for i, t in enumerate(self._all_tracks(track), 1) if t == track), 1)
        return self.look.text("track", number=number)

    def _all_tracks(self, track: Track) -> tuple[Track, ...]:
        return self._audio if track in self._audio else self._subtitles

    def _language_name(self, language: str, kind: TrackKind) -> str:
        if not language:
            return self.look.text("video_default")
        if language == OFF and kind == "subtitles":
            return self.look.text("subtitles_off")
        names = dict(LANGUAGES)
        key = language_key(language)
        return self.look.text(names[key]) if key in names else language.upper()

    # -- round 3: the sound, the picture, chapters, the sleep timer, the subtitles' look ---------

    def toggle_voices(self) -> None:
        """D: clearer voices (the booms down, the voices up) on or off, for every video."""
        self._voices = not self._voices
        on = self._voices
        self.worker.submit(lambda engine: engine.set_voices(on))
        self.show_notice(
            self.look.text("voices_on" if on else "voices_off"), seconds=QUICK_NOTICE_S
        )
        self.activity()

    @property
    def voices(self) -> bool:
        return self._voices

    def set_brightness(self, level: int) -> None:
        """L steps through BRIGHTNESS (the menu picks one): for this run of the player."""
        self._brightness = max(0, min(len(BRIGHTNESS) - 1, level))
        level = self._brightness
        self.worker.submit(lambda engine: engine.set_brightness(level))
        name = self.look.text(_PICTURE_NAMES[level])
        self.show_notice(self.look.text("picture_notice", level=name), seconds=QUICK_NOTICE_S)
        self.activity()

    @property
    def brightness(self) -> int:
        return self._brightness

    def _chapter_name(self, index: int) -> str:
        name = self._chapters[index][1] if 0 <= index < len(self._chapters) else ""
        return name or self.look.text("chapter", number=index + 1)

    def chapter_jump(self, step: int) -> None:
        """PgDn (`step` 1) the next chapter, PgUp (-1) this one's start or the one before."""
        if not self._started or self._ended:
            return
        target = chapter_step(self._chapters, self._position, step)
        if target is not None:
            self.go_to_chapter(chapter_index(self._chapters, target) or 0)

    def go_to_chapter(self, index: int) -> None:
        if not (0 <= index < len(self._chapters)) or not self._started or self._ended:
            return
        self._seek(self._chapters[index][0])
        self.show_notice(self._chapter_name(index), seconds=QUICK_NOTICE_S)

    @property
    def chapters(self) -> tuple[Chapter, ...]:
        return self._chapters

    def _sleep_name(self, step: int) -> str:
        if step == SLEEP_END:
            return self.look.text("sleep_end")
        if step <= 0:
            return self.look.text("sleep_off")
        return self.look.text("sleep_minutes", n=step)

    def _sleep_state(self) -> str:
        """The sleep timer as the More menu says it: off, the end of this video, minutes left."""
        if self._sleep > 0:
            return self.look.text("sleep_left", n=max(1, -(-int(self._sleep_left) // 60)))
        return self._sleep_name(self._sleep)

    def set_sleep(self, step: int) -> None:
        """The sleep timer (T steps through SLEEP_STEPS): minutes of playing from now, the end of
        this video, or off."""
        self._restore_sound()
        self._sleep = step if step in SLEEP_STEPS else 0
        self._sleep_left = max(0, self._sleep) * 60.0
        self._sleep_at = None
        if self._sleep == SLEEP_END:
            self._show_countdown(False)
        self.show_notice(
            self.look.text("sleep_notice", state=self._sleep_name(self._sleep)),
            seconds=QUICK_NOTICE_S,
        )
        self.activity()

    @property
    def sleep(self) -> int:
        return self._sleep

    @property
    def sleep_left(self) -> float:
        return self._sleep_left

    def _sleep_tick(self) -> None:
        """Every REFRESH_MS: the sleep timer's playing time counted down, the sound faded in its
        last SLEEP_FADE_S, the video paused at 0 (the sound back for the next Play)."""
        if self._sleep <= 0 or self._closed:
            self._sleep_at = None
            return
        now = self._now()
        playing = (
            self._started
            and not self._paused
            and not self._ended
            and not self._prompt
            and self._cut is None
        )
        if playing and self._sleep_at is not None:
            self._sleep_left -= max(0.0, now - self._sleep_at)
        self._sleep_at = now if playing else None
        if self._sleep_left <= 0:
            self._sleep = 0
            if self._started and not self._paused and not self._ended:
                self.toggle_pause()
            self._restore_sound()
            self.show_notice(self.look.text("sleep_paused"))
            return
        level = faded_volume(self._volume, self._sleep_left)
        if level != self._volume or self._faded is not None:
            if level != self._faded:
                self._faded = level
                self.worker.submit(lambda engine: engine.volume(level))

    def _restore_sound(self) -> None:
        """The sleep timer's fade undone: the volume as set."""
        if self._faded is not None:
            self._faded = None
            volume = self._volume
            self.worker.submit(lambda engine: engine.volume(volume))

    def set_subtitle_size(self, size: int) -> None:
        size = max(0, min(len(SUBTITLE_SIZES) - 1, size))
        if size == self._subtitle_size:
            return
        self._subtitle_size = size
        self._restyle()
        name = self.look.text(_SIZE_NAMES[size])
        self.show_notice(self.look.text("subtitle_size_notice", size=name), seconds=QUICK_NOTICE_S)

    def toggle_subtitles_higher(self) -> None:
        self._subtitles_raised = not self._subtitles_raised
        self._restyle()
        where = (
            self.look.text("subtitles_higher")
            if self._subtitles_raised
            else self.look.text(_SIZE_NAMES[self._subtitle_size])
        )
        self.show_notice(self.look.text("subtitle_size_notice", size=where), seconds=QUICK_NOTICE_S)

    @property
    def subtitle_look(self) -> tuple[int, bool]:
        return self._subtitle_size, self._subtitles_raised

    def _restyle(self) -> None:
        """The subtitles' size or height changed: libVLC started afresh with them (it reads them
        only at its start), the video opened again where it was, playing or paused as it was,
        with its tracks, delays, speed and found subtitles again."""
        size, raised = self._subtitle_size, self._subtitles_raised
        self._say(Happened(kind="engine_restarted"))
        self.worker.submit(lambda engine: engine.restyle(size, raised))
        message = self._play
        if message is None:
            return
        path = message.file
        self.worker.submit(lambda engine: engine.load(path))
        self._audio = self._subtitles = ()
        self.worker.watch(self._generation)  # the lists reported again, even when unchanged
        if not self._started or self._ended or self._cut is not None:
            return  # the resume prompt, the end or a stop: opened as it is when played
        paused = self._paused
        self._applied = set()
        self._sound_set = False
        self._faded = None
        self._begin(self._position, seek=self._position > 0)
        if self._rate != 1.0:
            rate = self._rate
            self.worker.submit(lambda engine: engine.set_rate(rate))
        self._put_found_subtitle_back()
        if paused:
            self.worker.submit(lambda engine: engine.pause())
            self._paused = True
            self._update_play_button()

    def _put_found_subtitle_back(self) -> None:
        """A video opened again: the subtitle Find subtitles (or a dropped file) gave it, on again."""
        found = self._loaded_subtitle
        if found is not None:
            on_it = self._loaded_id is not None and self._subtitle_id == self._loaded_id
            self.worker.submit(lambda engine: engine.add_subtitle(found))
            if on_it:
                self._applied.add("subtitles")
                self._new_subtitle = True

    # -- sound output, picture shape, repeat and screenshots (round 5) -------------------------

    def open_sound_menu(self) -> None:
        """Sound output…: libVLC's outputs are asked on the engine's thread, the menu opens when they come."""
        worker = self.worker

        def ask(engine: EngineSeam) -> None:
            try:
                devices = tuple(engine.sound_outputs())
            except Exception:
                devices = ()
            worker.post(Outputs(devices))

        worker.submit(ask)

    def _open_sound_menu(self, devices: tuple[Output, ...]) -> None:
        if not self._closed:
            self._open_menu(self.more_button, self.sound_menu_entries(devices))

    def sound_menu_entries(self, devices: tuple[Output, ...]) -> list[MenuEntry]:
        """Windows' choice, then each output libVLC listed; the chosen one ticked."""
        entries = [
            MenuEntry(
                self.look.text("sound_default"),
                functools.partial(self.set_sound_output, "", self.look.text("sound_default")),
                checked=not self._sound_output,
            )
        ]
        entries += [
            MenuEntry(
                name or self.look.text("track", number=index),
                functools.partial(self.set_sound_output, device, name),
                checked=device == self._sound_output,
            )
            for index, (device, name) in enumerate(devices, 1)
        ]
        return entries

    def set_sound_output(self, device: str, name: str = "") -> None:
        self._sound_output = device
        self.worker.submit(lambda engine: engine.set_sound_output(device))
        self._say(Happened(kind="sound_output_changed"))
        self.show_notice(
            self.look.text("sound_notice", output=name or self.look.text("sound_default")),
            seconds=QUICK_NOTICE_S,
        )
        self.activity()

    def _on_output_lost(self) -> None:
        """The chosen sound output went away: the engine is on Windows' choice again."""
        if not self._sound_output:
            return
        self._sound_output = ""
        self._say(Happened(kind="sound_output_lost"))
        self.show_notice(self.look.text("sound_lost"), seconds=NOTICE_S)

    def shape_name(self, shape: str) -> str:
        return shape or self.look.text("video_default")

    def _open_shape_menu(self) -> None:
        entries = [
            MenuEntry(
                self.shape_name(shape),
                functools.partial(self.set_shape, shape),
                checked=shape == self._shape,
            )
            for shape in SHAPES
        ]
        self._open_menu(self.more_button, entries)

    def set_shape(self, shape: str) -> None:
        """A stretched file's picture shown as `shape` ("16:9", "4:3"…; "" its own). It replaces Fill:
        Fill's crop wants the video's own shape."""
        if shape and self._fill:
            self._fill = False
            self._apply_fill()
        self._shape = shape
        self._use_shape()
        self.worker.submit(lambda engine: engine.set_aspect(shape))
        self.show_notice(
            self.look.text("shape_notice", shape=self.shape_name(shape)), seconds=QUICK_NOTICE_S
        )
        self.activity()

    def toggle_loop(self) -> None:
        """R: repeat this video when it ends (no next episode then)."""
        if self._play is None:
            return
        self._loop = not self._loop
        self.show_notice(
            self.look.text("loop_on" if self._loop else "loop_off"), seconds=QUICK_NOTICE_S
        )
        self.activity()

    def screenshot(self) -> None:
        """S: the picture as it is now, a PNG in Windows' Pictures folder (Beam's own folder in it)."""
        if self._play is None or not self._started:
            return
        path = str(
            pictures_folder() / SCREENSHOT_FOLDER / time.strftime("Beam %Y-%m-%d %H.%M.%S.png")
        )
        worker = self.worker

        def take(engine: EngineSeam) -> None:
            try:
                ok = engine.snapshot(path)
            except Exception:
                ok = False
            worker.post(SnapshotDone(ok))

        worker.submit(take)
        self.activity()

    def _on_snapshot(self, ok: bool) -> None:
        self._say(Happened(kind="screenshot_saved" if ok else "screenshot_failed"))
        self.show_notice(self.look.text("screenshot_saved" if ok else "screenshot_failed"))

    # -- the Episodes panel (round 4) ----------------------------------------------------------

    @property
    def episodes_shown(self) -> bool:
        card = self._episodes_card
        return card is not None and bool(card.winfo_ismapped())

    def toggle_episodes(self) -> None:
        """Episodes ▾: the show's episodes by season at the right, this one's season first; a
        click plays one (WantEpisode); again, Esc or a pick: gone."""
        self.activity()
        if self.episodes_shown:
            self._hide_episodes()
            return
        message = self._play
        if message is None or not message.episodes or self._mini:
            return
        self._close_menu()
        card = self._episodes_card or self._build_episodes()
        index = message.episode_index
        seasons = message.episode_seasons
        season = seasons[index] if 0 <= index < len(seasons) else (seasons[0] if seasons else 0)
        self._fill_episodes(season)
        self.update_idletasks()
        scale = self._scale()
        top = BAR_INSET + round(self.top_band.winfo_reqheight() / scale) + 12
        bottom = BAR_INSET + round(self.bottom_band.winfo_reqheight() / scale) + 12
        height = max(160, round(self.overlay.winfo_height() / scale) - top - bottom)
        card.configure(height=height)
        card.place(relx=1.0, x=-FLOAT_INSET, y=top, anchor="ne")
        card.lift()

    def _hide_episodes(self) -> None:
        if self._episodes_card is not None:
            self._episodes_card.place_forget()

    def _build_episodes(self) -> ctk.CTkFrame:
        look = self.look
        card = self._episodes_card = ctk.CTkFrame(
            self.overlay, fg_color=self._panel, corner_radius=BAR_RADIUS, width=380
        )
        self._glass_panel(card, BAR_RADIUS, "raised")
        card.pack_propagate(False)
        header = ctk.CTkFrame(card, fg_color="transparent")
        header.pack(fill="x", padx=10, pady=(10, 4))
        earlier = self._text_button(header, "‹", lambda: self._step_season(-1))
        earlier.pack(side="left")
        later = self._text_button(header, "›", lambda: self._step_season(1))
        later.pack(side="right")
        self._episodes_header = ctk.CTkLabel(
            header, text="", font=theme.font(16, bold=True), text_color=look.foreground
        )
        self._episodes_header.pack(side="left", expand=True)
        self._episodes_list = ScrollableFrame(
            card, fg_color="transparent", scrollbar_button_color=self._track
        )
        self._episodes_list.pack(fill="both", expand=True, padx=6, pady=(0, 10))
        self._glass_panel(self._episodes_list, 10, "well")
        return card

    def _seasons(self) -> list[int]:
        message = self._play
        if message is None:
            return []
        found = sorted(set(message.episode_seasons))
        return [season for season in found if season] + ([0] if 0 in found else [])  # specials last

    def _step_season(self, step: int) -> None:
        seasons = self._seasons()
        if self._episodes_season in seasons:
            index = seasons.index(self._episodes_season) + step
            if 0 <= index < len(seasons):
                self._fill_episodes(seasons[index])

    def _fill_episodes(self, season: int) -> None:
        message, rows = self._play, self._episodes_list
        if message is None or rows is None or self._episodes_header is None:
            return
        look = self.look
        self._episodes_season = season
        self._episodes_header.configure(
            text=look.text("season", n=season) if season else look.text("specials")
        )
        for child in rows.winfo_children():
            child.destroy()
        current_row: ctk.CTkButton | None = None
        shown = 0
        for index, label in enumerate(message.episodes):
            seasons = message.episode_seasons
            if (seasons[index] if index < len(seasons) else 0) != season:
                continue
            watched = index < len(message.episodes_watched) and message.episodes_watched[index]
            current = index == message.episode_index
            row = ctk.CTkButton(
                rows,
                text=f"{label}  ✓" if watched else label,
                anchor="w",
                font=theme.font(14, bold=current),
                height=34,
                corner_radius=8,
                fg_color=_mix(look.surface, GLOW, CURRENT_FILL) if current else "transparent",
                border_width=1 if current else 0,
                border_color=_mix(look.surface, GLOW, CURRENT_EDGE),
                hover_color=self._hover,
                text_color=look.foreground if current or not watched else look.muted,
                command=functools.partial(self.want_episode, index),
            )
            row.pack(fill="x", pady=1)
            shown += 1
            if current:
                current_row = row
        if current_row is not None and shown:  # into view once drawn
            self.after_idle(lambda: self._scroll_to(current_row, shown))

    def _scroll_to(self, row: ctk.CTkButton, shown: int) -> None:
        rows = self._episodes_list
        if rows is None or not row.winfo_exists():
            return
        position = rows.winfo_children().index(row) if row in rows.winfo_children() else 0
        try:
            rows._parent_canvas.yview_moveto(max(0.0, (position - 2) / max(1, shown)))
        except (tk.TclError, AttributeError):
            pass

    def episode_rows(self) -> list[str]:
        """The panel's rows as shown (tests)."""
        rows = self._episodes_list
        if rows is None:
            return []
        return [str(child.cget("text")) for child in rows.winfo_children()]

    def want_episode(self, index: int) -> None:
        """A row of the panel: that episode (the app sends it); this one: the panel closes."""
        message = self._play
        self._hide_episodes()
        if message is None or not (0 <= index < len(message.episodes)):
            return
        if index == message.episode_index:
            return
        self._say(WantEpisode(index=index))

    # -- the keys' list ----------------------------------------------------------------------

    @property
    def shortcuts_shown(self) -> bool:
        card = self._shortcuts
        return card is not None and bool(card.winfo_ismapped())

    def toggle_shortcuts(self) -> None:
        """? / F1 or the More menu: the keys' list in the middle; again, Esc or a click: gone."""
        self.activity()
        if self.shortcuts_shown and self._shortcuts is not None:
            self._shortcuts.place_forget()
            return
        card = self._shortcuts or self._build_shortcuts()
        card.place(relx=0.5, rely=0.5, anchor="center")
        card.lift()

    def _build_shortcuts(self) -> ctk.CTkFrame:
        look = self.look
        card = self._shortcuts = ctk.CTkFrame(
            self.overlay, fg_color=self._panel, corner_radius=BAR_RADIUS
        )
        self._glass_panel(card, BAR_RADIUS, "raised")
        title = ctk.CTkLabel(
            card, text=look.text("shortcuts_title"), font=theme.font(17, bold=True),
            text_color=look.foreground,
        )
        title.grid(row=0, column=0, columnspan=5, sticky="w", padx=20, pady=(16, 8))
        half = (len(_SHORTCUTS) + 1) // 2
        for index, (keys, what) in enumerate(_SHORTCUTS):
            row, column = 1 + index % half, 0 if index < half else 3
            shown = _PLACEHOLDER_KEY.sub(lambda match: look.text(match.group(1)), keys)
            key = ctk.CTkLabel(
                card, text=shown, font=theme.font(14, bold=True), text_color=look.foreground
            )
            key.grid(row=row, column=column, sticky="w", padx=(20, 10), pady=1)
            label = ctk.CTkLabel(
                card, text=look.text(what), font=theme.font(14), text_color=look.muted
            )
            label.grid(row=row, column=column + 1, sticky="w", padx=(0, 20), pady=1)
        ctk.CTkFrame(card, fg_color="transparent", height=14).grid(row=half + 1, column=0)
        for widget in (card, title, *card.winfo_children()):
            widget.bind("<ButtonPress-1>", lambda _event: self.toggle_shortcuts(), add="+")
        return card

    # -- the menus -----------------------------------------------------------------------------

    def audio_menu_entries(self) -> list[MenuEntry]:
        entries = [
            MenuEntry(
                self._track_label(track),
                functools.partial(self.choose_audio, track.id),
                checked=track.id == self._audio_id,
            )
            for track in self._audio
        ]
        if entries:
            entries.append(MenuEntry("", None, separator=True))
        entries.append(
            MenuEntry(self.look.text("voices"), self.toggle_voices, checked=self._voices)
        )
        entries.append(self._sync_entry("audio"))
        entries.append(self._always_entry("audio"))
        return entries

    def subtitle_menu_entries(self) -> list[MenuEntry]:
        current = self._subtitle_id
        entries = [
            MenuEntry(
                self.look.text("subtitles_off"),
                lambda: self.choose_subtitle(SUBTITLES_OFF),
                checked=current == SUBTITLES_OFF,
            )
        ]
        labels = self._subtitle_labels()
        entries += [
            MenuEntry(
                labels[track.id],
                functools.partial(self.choose_subtitle, track.id),
                checked=track.id == current,
            )
            for track in self._subtitles
        ]
        entries.append(MenuEntry("", None, separator=True))
        if self._play is None or self._play.find_subtitles:  # not for a file from Explorer
            entries.append(MenuEntry(self.look.text("find_subtitles"), self._open_find_menu))
        size = self.look.text(_SIZE_NAMES[self._subtitle_size])
        entries.append(  # its menu: the sizes and the height
            MenuEntry(self.look.text("subtitle_size", size=size), self._open_size_menu)
        )
        entries.append(self._sync_entry("subtitles"))
        entries.append(self._always_entry("subtitles"))
        return entries

    def _sync_entry(self, kind: TrackKind) -> MenuEntry:
        """"Sync… (G / H)": its keys on the line, the steps in the menu it opens."""
        keys = " / ".join(_SYNC_LETTERS[kind])
        return MenuEntry(self.look.text("sync", keys=keys), lambda: self._open_sync_menu(kind))

    def sync_menu_entries(self, kind: TrackKind) -> list[MenuEntry]:
        earlier, later = _SYNC_LETTERS[kind]
        look = self.look
        return [
            MenuEntry(
                look.text("sync_earlier", ms=SYNC_STEP_MS, key=earlier),
                functools.partial(self.shift_sync, kind, -SYNC_STEP_MS),
            ),
            MenuEntry(
                look.text("sync_later", ms=SYNC_STEP_MS, key=later),
                functools.partial(self.shift_sync, kind, SYNC_STEP_MS),
            ),
            MenuEntry(
                look.text("sync_reset"),
                functools.partial(self.reset_sync, kind),
                checked=self._delays[kind] == 0,
            ),
        ]

    def _open_sync_menu(self, kind: TrackKind) -> None:
        anchor = self.audio_button if kind == "audio" else self.subtitles_button
        self._open_menu(anchor, self.sync_menu_entries(kind))

    def _always_entry(self, kind: TrackKind) -> MenuEntry:
        name = self._language_name(self._always[kind], kind)
        return MenuEntry(
            self.look.text("always_pick", language=name), lambda: self._open_always_menu(kind)
        )

    def audio_menu_labels(self) -> list[str]:
        return [entry.label for entry in self.audio_menu_entries() if not entry.separator]

    def subtitle_menu_labels(self) -> list[str]:
        return [entry.label for entry in self.subtitle_menu_entries() if not entry.separator]

    def _languages(self, kind: TrackKind) -> list[str]:
        """Always pick's and Find subtitles' languages: LANGUAGES, then the video's others."""
        codes = [code for code, _name in LANGUAGES]
        tracks = self._audio if kind == "audio" else self._subtitles
        for track in tracks:
            key = self._language_of(track)
            if key and key not in codes:
                codes.append(key)
        return codes

    def _open_always_menu(self, kind: TrackKind) -> None:
        current = self._always[kind]
        choices = ["", *([OFF] if kind == "subtitles" else []), *self._languages(kind)]
        entries = [
            MenuEntry(
                self._language_name(code, kind),
                functools.partial(self.always_pick, kind, code),
                checked=code == current,
            )
            for code in choices
        ]
        anchor = self.audio_button if kind == "audio" else self.subtitles_button
        self._open_menu(anchor, entries)

    def find_menu_entries(self) -> list[MenuEntry]:
        """Find subtitles' languages; one that has full subtitles says "(find others)" (what it will do)."""
        entries = []
        for code in self._languages("subtitles"):
            name = self._language_name(code, "subtitles")
            if self._others_ok and language_key(code) in self._have_full:
                name = self.look.text("find_others", language=name)
            entries.append(MenuEntry(name, functools.partial(self.find_subtitles, code)))
        return entries

    def find_menu_labels(self) -> list[str]:
        return [entry.label for entry in self.find_menu_entries()]

    def _open_find_menu(self) -> None:
        self._open_menu(self.subtitles_button, self.find_menu_entries())

    def open_audio_menu(self) -> None:
        self._menu_point = None
        self._open_menu(self.audio_button, self.audio_menu_entries())

    def open_subtitle_menu(self) -> None:
        self._menu_point = None
        self._open_menu(self.subtitles_button, self.subtitle_menu_entries())

    def speed_menu_entries(self) -> list[MenuEntry]:
        mark = self.look.decimal_mark
        return [
            MenuEntry(
                speed_text(rate, mark) + "×",
                functools.partial(self.set_speed, rate),
                checked=abs(rate - self._rate) < 1e-9,
            )
            for rate in SPEEDS
        ]

    def context_menu_entries(self) -> list[MenuEntry]:
        """The right-click menu on the picture (window, full screen and mini player alike): Subtitles, the sound
        track (when there is more than one), Speed, what ⋯ holds, then the window's own ways: the mini player or
        back to the window, full screen, close. A ▸ marks an entry that opens another menu."""
        look = self.look
        more = self.more_menu_entries()
        while more and (more[-1].separator or more[-1].action == self.toggle_shortcuts):
            more.pop()  # the keys' list stays in ⋯
        speed = speed_text(self._rate, look.decimal_mark)
        entries = [
            MenuEntry(look.text("subtitles") + " ▸", self._sub_menu(self.subtitle_menu_entries)),
        ]
        if len(self._audio) > 1:
            entries.append(MenuEntry(look.text("audio") + " ▸", self._sub_menu(self.audio_menu_entries)))
        entries.append(
            MenuEntry(look.text("speed", speed=speed) + " ▸", self._sub_menu(self.speed_menu_entries))
        )
        entries.append(MenuEntry("", None, separator=True))
        entries += more
        entries.append(MenuEntry("", None, separator=True))
        entries.append(
            MenuEntry(look.text("back_to_window_tip" if self._mini else "mini_tip"), self.toggle_mini)
        )
        entries.append(
            MenuEntry(
                look.text("window_tip" if self._full_screen else "full_screen_tip"), self.toggle_full_screen
            )
        )
        entries.append(MenuEntry(look.text("close_tip"), self.close))
        return entries

    def context_menu_labels(self) -> list[str]:
        return [entry.label for entry in self.context_menu_entries() if not entry.separator]

    def _sub_menu(self, entries: Callable[[], list[MenuEntry]]) -> Callable[[], None]:
        """An entry that opens `entries`' menu where the right-click menu was."""
        return lambda: self._open_menu(self.more_button, entries())

    def open_context_menu(self, point: tuple[int, int]) -> None:
        """The right-click menu at `point` (screen pixels); its sub-menus open there too."""
        self._menu_point = point
        self._open_menu(self.more_button, self.context_menu_entries())
    def more_menu_entries(self) -> list[MenuEntry]:
        """⋯: the picture, Fit / Fill, the chapters (when the video has them), the sleep timer and
        the keys' list."""
        look = self.look
        level = look.text(_PICTURE_NAMES[self._brightness])
        entries = [
            MenuEntry(look.text("picture", level=level), self._open_picture_menu),
            MenuEntry(look.text("fill_entry"), self.toggle_fill, checked=self._fill),
            MenuEntry(look.text("shape_entry", shape=self.shape_name(self._shape)), self._open_shape_menu),
            MenuEntry(look.text("loop_entry"), self.toggle_loop, checked=self._loop),
            MenuEntry(look.text("sound_entry"), self.open_sound_menu),
        ]
        if not self._full_screen and not self._mini:  # the mini player is always on top
            entries.append(
                MenuEntry(look.text("on_top_tip"), self.toggle_on_top, checked=self._on_top)
            )
        if self._chapters:
            entries.append(MenuEntry(look.text("chapters"), self._open_chapters_menu))
        entries.append(
            MenuEntry(look.text("sleep", state=self._sleep_state()), self._open_sleep_menu)
        )
        entries.append(MenuEntry(look.text("screenshot_entry"), self.screenshot))
        entries.append(MenuEntry("", None, separator=True))
        entries.append(MenuEntry(look.text("shortcuts_entry"), self.toggle_shortcuts))
        return entries

    def more_menu_labels(self) -> list[str]:
        return [entry.label for entry in self.more_menu_entries() if not entry.separator]

    def open_more_menu(self) -> None:
        self._menu_point = None
        self._open_menu(self.more_button, self.more_menu_entries())

    def _open_picture_menu(self) -> None:
        entries = [
            MenuEntry(
                self.look.text(name),
                functools.partial(self.set_brightness, level),
                checked=level == self._brightness,
            )
            for level, name in enumerate(_PICTURE_NAMES)
        ]
        self._open_menu(self.more_button, entries)

    def _open_chapters_menu(self) -> None:
        current = chapter_index(self._chapters, self._position)
        entries = [
            MenuEntry(
                f"{clock(start)}   {self._chapter_name(index)}",
                functools.partial(self.go_to_chapter, index),
                checked=index == current,
            )
            for index, (start, _name) in enumerate(self._chapters)
        ]
        self._open_menu(self.more_button, entries)

    def _open_sleep_menu(self) -> None:
        entries = [
            MenuEntry(
                self._sleep_name(step),
                functools.partial(self.set_sleep, step),
                checked=step == self._sleep,
            )
            for step in SLEEP_STEPS
        ]
        self._open_menu(self.more_button, entries)

    def _open_size_menu(self) -> None:
        entries = [
            MenuEntry(
                self.look.text(name),
                functools.partial(self.set_subtitle_size, size),
                checked=size == self._subtitle_size,
            )
            for size, name in enumerate(_SIZE_NAMES)
        ]
        entries.append(MenuEntry("", None, separator=True))
        entries.append(
            MenuEntry(
                self.look.text("subtitles_higher"),
                self.toggle_subtitles_higher,
                checked=self._subtitles_raised,
            )
        )
        self._open_menu(self.subtitles_button, entries)

    def _open_menu(self, anchor: tk.Misc, entries: list[MenuEntry]) -> None:
        self.activity()
        # Upwards first, kept on the screen: the controls are a strip at the video's bottom,
        # often the screen's (a long list of subtitles went off it, downwards).
        self._menu = PopupMenu(
            anchor, entries, bounds=self._work_area(), above=True, point=self._menu_point
        )
        self._beam_menu(self._menu)

    def _beam_menu(self, menu: PopupMenu) -> None:
        """A menu in Beam's colours: the player's surface, a quiet edge, the warm hover, an orange ✓ (PopupMenu
        paints AirGrabber's blue; it closes on a theme switch, so this holds for its life)."""
        look = self.look
        edge = _mix(look.surface, look.foreground, 0.16)
        try:
            menu._top.configure(bg=edge)
            for part in menu._top.winfo_children():
                if isinstance(part, ctk.CTkFrame):
                    part.configure(fg_color=look.surface)
                    for inner in part.winfo_children():
                        if isinstance(inner, tk.Frame) and not isinstance(inner, ctk.CTkBaseClass):
                            inner.configure(bg=edge if int(inner.cget("height")) <= 1 else look.surface)
            for button in menu.buttons:
                button.configure(hover_color=self._hover)
            for mark in menu.checks:
                mark.configure(text_color=GLOW)
            boxes = [part for part in menu._top.winfo_children() if isinstance(part, ctk.CTkFrame)]
            if boxes:
                children = boxes[0].winfo_children()
                light = tk.Frame(boxes[0], height=1, bg=_mix(look.surface, look.foreground, DEPTH_HIGHLIGHT))
                if children:
                    light.pack(fill="x", before=children[0])
                else:
                    light.pack(fill="x")
            _round_corners(menu._top, True, small=True)  # Windows 11 draws its shadow round them
        except tk.TclError:
            pass

    def _menu_open(self) -> bool:
        return self._menu is not None and self._menu.is_open

    # -- the window ------------------------------------------------------------------------------

    def toggle_full_screen(self) -> None:
        """Full screen and back to the way it was watched before: the window, or the mini
        player where it was (owner, 2026-11-21)."""
        self._close_menu()
        entering = not self._full_screen
        if entering:
            self._full_from_mini = self._mini
            if self._mini:
                self.toggle_mini()  # the window's place first: what full screen leaves to
        if not self._full_screen:
            self._window_geometry = self.geometry()
        self._full_screen = not self._full_screen
        if self._win32:
            for layer in self._layers():
                _own(layer, None)  # Tk makes a new wrapper: Windows would take the layer along
        try:
            self.attributes("-fullscreen", self._full_screen)
        except tk.TclError:
            pass
        if self._win32:
            _round_corners(self, not self._full_screen)
        self._place_video()
        full = self._full_screen
        self.full_screen_button.configure(text=WINDOW_GLYPH if full else FULL_SCREEN_GLYPH)
        self._full_screen_tip.set_text(self.look.text("window_tip" if full else "full_screen_tip"))
        if not entering and self._full_from_mini:
            self._full_from_mini = False
            self.toggle_mini()  # back to the mini player it came from
            return
        self._follow_later()
        self.activity()

    def toggle_on_top(self) -> None:
        self._on_top = not self._on_top
        if not self._mini:  # the mini player is always on top
            self._topmost(self._on_top)
        self.activity()

    def _topmost(self, on: bool) -> None:
        try:
            self.attributes("-topmost", on)
            for layer in self._layers():
                layer.attributes("-topmost", on)
        except tk.TclError:
            pass

    def toggle_mini(self) -> None:
        """To the mini player (from full screen too) and back to the window: the same window,
        so the video plays on. The mini player is always on top and starts where it was last
        left (`_mini_geometry`); the window comes back where it was."""
        self._close_menu()
        if self._full_screen:
            self._full_from_mini = False  # the mini player follows anyway: not twice
            self.toggle_full_screen()
        if not self._mini:
            self._hide_episodes()
            self._normal_geometry = self.geometry()
            self._mini = True
            self._limit_mini()
            geometry = self._mini_geometry()
            self.geometry(geometry)
            place = _place_of(geometry)
            if place is not None:  # what it was made, not what Tk has measured yet (still the window's size)
                scale = self._scale()
                self._mini_size = (round(place[2] * scale), round(place[3] * scale))
        else:
            self._mini_place = _place_of(self.geometry())
            self._mini = False
            self.minsize(MIN_WIDTH, MIN_HEIGHT)
            self.maxsize(*NO_MOST)
            if self._native is not None:
                self._native.hold_shape(self.winfo_id(), None)  # any shape in the window again
            if self._normal_geometry:
                self.geometry(self._normal_geometry)
        try:
            # The new place applied first: Tk's -topmost puts back a place still pending.
            self.update_idletasks()
        except tk.TclError:
            pass
        self._topmost(self._mini or self._on_top)
        self._place_video()
        self._layout_controls()
        self._follow_later()
        self.activity()

    def _mini_most(self) -> tuple[int, int]:
        """The mini player's largest size here, in pixels (`mini_most`)."""
        return mini_most(self._work_area(), self._scale())

    def _mini_limits(self) -> tuple[tuple[int, int], tuple[int, int]]:
        """The mini player's smallest and largest size here in its shape, in pixels (`mini_limits`)."""
        return mini_limits(self._ratio, self._work_area(), self._scale())

    def _limit_mini(self) -> None:
        """Windows' own resize stops at the mini player's smallest and largest size (owner, 2026-11-29), and
        holds its shape while an edge is dragged (borderless's WM_SIZING; elsewhere `reshape` puts it right)."""
        scale = self._scale()
        least, most = self._mini_limits()
        self.minsize(round(least[0] / scale), round(least[1] / scale))
        self.maxsize(round(most[0] / scale), round(most[1] / scale))
        if self._native is not None:
            self._native.hold_shape(self.winfo_id(), borderless.Shape(self._ratio, least, most))

    def _mini_geometry(self) -> str:
        """Where the mini player was last left, while that is on a screen (no larger than
        `mini_most`); else in the bottom right corner of the work area (`first_mini`)."""
        scale = self._scale()
        least, most = self._mini_limits()

        def shaped(width: int, height: int) -> tuple[int, int]:
            """A size in pixels made the mini player's shape, from its width, within its limits."""
            wide, high = mini_shape((width, height), (width, height), least, most, self._ratio)
            return round(wide / scale), round(high / scale)

        if self._mini_place is not None:
            x, y, width, height = self._mini_place
            width, height = shaped(round(width * scale), round(height * scale))
            if self._on_screen((x, y, round(width * scale), round(height * scale))):
                return f"{width}x{height}+{x}+{y}"
        work = self._work_area()
        first = first_mini(work, scale)
        wide, high = mini_shape(first[2:], first[2:], least, most, self._ratio)
        x, y, wide, high = anchored(first, (wide, high), work)  # still in the corner
        return f"{round(wide / scale)}x{round(high / scale)}+{x}+{y}"

    def press(self, keysym: str) -> None:
        """A key, as in VLC (`KEYS`)."""
        action = KEYS.get(keysym)
        if action is None:
            return
        if action == "pause":
            self.toggle_pause()  # its sign before the controls (`toggle_pause`)
            return
        self.activity()
        if action == "fullscreen":
            self.toggle_full_screen()
        elif action == "escape":
            # As in VLC: only out of full screen (the mini player: back to the window). In a
            # window nothing; ✕, Alt+F4 and Ctrl+W close it. The keys' list closes first.
            if self.shortcuts_shown:
                self.toggle_shortcuts()
            elif self.episodes_shown:
                self._hide_episodes()
            elif self._full_screen:
                self.toggle_full_screen()
            elif self._mini:
                self.toggle_mini()
        elif action == "back":
            self.jump(-JUMP_BACK_MS)
        elif action == "forward":
            self.jump(JUMP_FORWARD_MS)
        elif action == "louder":
            self.set_volume(self._volume + VOLUME_STEP)
        elif action == "softer":
            self.set_volume(self._volume - VOLUME_STEP)
        elif action == "mute":
            self.toggle_mute()
        elif action == "subtitle_track":
            self.next_subtitle()
        elif action == "audio_track":
            self.next_audio()
        elif action in _SYNC_KEYS:
            kind, ms = _SYNC_KEYS[action]
            self.shift_sync(kind, ms)
        elif action in _SPEED_KEYS:
            self.change_speed(_SPEED_KEYS[action])
        elif action == "next":
            self.next_episode()
        elif action == "previous":
            self.previous_episode()
        elif action == "aspect":
            self.toggle_fill()
        elif action == "voices":
            self.toggle_voices()
        elif action == "brighter":
            self.set_brightness((self._brightness + 1) % len(BRIGHTNESS))
        elif action == "sleep":
            self.set_sleep(next_sleep(self._sleep))
        elif action == "next_chapter":
            self.chapter_jump(1)
        elif action == "previous_chapter":
            self.chapter_jump(-1)
        elif action == "screenshot":
            self.screenshot()
        elif action == "loop":
            self.toggle_loop()
        elif action == "shortcuts":
            self.toggle_shortcuts()

    def _on_key(self, event: Any) -> str | None:
        state = getattr(event, "state", 0)
        keysym, held = str(event.keysym), state if isinstance(state, int) else 0
        if is_mini_key(keysym, held):  # before KEYS: plain H is the subtitles' delay
            self.activity()
            self.toggle_mini()
            return "break"
        if is_close_key(keysym, held):
            self.close()
            return "break"
        if event.keysym in KEYS:
            self.press(event.keysym)
            return "break"
        return None

    def _on_wheel(self, event: Any) -> str | None:
        """The mouse wheel over the player: the volume up or down, a step a notch; over the
        Episodes panel it scrolls the panel (its own binding)."""
        card = self._episodes_card
        if card is not None and self.episodes_shown:
            x, y = int(getattr(event, "x_root", -1)), int(getattr(event, "y_root", -1))
            left, top = card.winfo_rootx(), card.winfo_rooty()
            if left <= x < left + card.winfo_width() and top <= y < top + card.winfo_height():
                return None
        delta = int(getattr(event, "delta", 0))
        if delta:
            self.set_volume(self._volume + (VOLUME_STEP if delta > 0 else -VOLUME_STEP))
        return "break"

    def _on_motion(self, event: Any) -> None:
        where = (int(event.x_root), int(event.y_root))
        if where != self._last_pointer:
            self._last_pointer = where
            self.activity()

    # -- the controls showing and fading -------------------------------------------------------

    def activity(self) -> None:
        """The pointer moved or a key was pressed: the controls show (again)."""
        self._last_activity = self._now()
        if not self._controls_visible and not self._closed:
            self._show_controls(True)

    def refresh_controls(self) -> None:
        """Show or hide the controls (IDLE_S without activity), and end a notice's time."""
        if self._closed:
            return
        idle = self._now() - self._last_activity
        paused = self._paused or not self._started or self._prompt
        on_them = self._pointer_on_controls() or self._menu_open()
        away = not self._pointer_on_player()
        self._show_controls(controls_shown(idle, paused, on_them, away))
        if self._notice and self._now() >= self._notice_until:
            self.hide_notice()

    def _refresh_loop(self) -> None:
        self._jobs.pop("refresh", None)
        self.refresh_controls()
        self._sleep_tick()
        self._schedule("refresh", REFRESH_MS, self._refresh_loop)

    def _pointer_on_player(self) -> bool:
        """Whether the pointer is over the player's window (the video and its controls)."""
        try:
            x, y = self._pointer()
            left, top = self.winfo_rootx(), self.winfo_rooty()
            width, height = self.winfo_width(), self.winfo_height()
        except tk.TclError:
            return True  # not known: the usual wait
        return bool(left <= x < left + width and top <= y < top + height)

    def _pointer_on_controls(self) -> bool:
        if not self._controls_visible:
            return False
        try:
            x, y = self._pointer()
        except tk.TclError:
            return False
        for band in self._current_controls():
            try:
                left, top = band.winfo_rootx(), band.winfo_rooty()
                width, height = band.winfo_width(), band.winfo_height()
            except tk.TclError:
                continue
            if left <= x < left + width and top <= y < top + height:
                return True
        return False

    def _current_controls(self) -> tuple[tk.Misc, ...]:
        """The controls of the way it is watched: the two bands, or the mini player's."""
        if self._mini:
            return (
                self.mini_play_button,
                self.mini_window_button,
                self.mini_close_button,
                self.mini_strip,
            )
        bar = (self.top_band, self.close_button, self.bottom_band)
        if self.episodes_shown and self._episodes_card is not None:
            return (*bar, self._episodes_card)
        return bar

    def _show_controls(self, show: bool) -> None:
        if show == self._controls_visible:
            return
        self._controls_visible = show
        self.video.configure(cursor="" if show else "none")
        self._layout_controls()

    def _layout_controls(self) -> None:
        """The current controls placed while they show (the others never), then the floating
        ones clear of them."""
        for widget in (
            self.bottom_band,
            self.top_band,
            self.close_button,
            self.mini_play_button,
            self.mini_window_button,
            self.mini_close_button,
            self.mini_strip,
        ):
            widget.place_forget()
        self._time_tip.place_forget()
        if self._controls_visible and self._mini:
            self.mini_play_button.place(relx=0.5, rely=0.5, anchor="center")
            self.mini_close_button.place(relx=1.0, x=-MINI_INSET, y=MINI_INSET, anchor="ne")
            self.mini_window_button.place(
                relx=1.0, x=-(MINI_INSET + 36 + 6), y=MINI_INSET, anchor="ne"
            )
            self.mini_strip.place(relx=0, rely=1.0, relwidth=1.0, anchor="sw")
        elif self._controls_visible:
            self._size_bar()
            self.bottom_band.place(relx=0.5, rely=1.0, y=-BAR_INSET, anchor="s")
            self.top_band.place(x=BAR_INSET, y=BAR_INSET, anchor="nw")
            self.close_button.place(relx=1.0, x=-BAR_INSET, y=BAR_INSET, anchor="ne")
        self._place_floating()

    def _place_floating(self) -> None:
        """Skip intro, the countdown and the notice: clear of the bands (or the mini player's
        controls) when they show; nearer the edges in the mini player."""
        scale = self._scale()
        inset = MINI_INSET if self._mini else FLOAT_INSET
        bottom = inset
        top = MINI_INSET if self._mini else 16
        if self._controls_visible:
            self.update_idletasks()
            lower = self.mini_strip if self._mini else self.bottom_band
            upper = self.mini_close_button if self._mini else self.top_band
            bottom += round(lower.winfo_reqheight() / scale) + (0 if self._mini else BAR_INSET)
            top += round(upper.winfo_reqheight() / scale) + (MINI_INSET if self._mini else BAR_INSET)
        if self._skip:
            self.skip_button.place(relx=1.0, rely=1.0, x=-inset, y=-bottom, anchor="se")
        if self._credits:
            self.credits_button.place(relx=1.0, rely=1.0, x=-inset, y=-bottom, anchor="se")
        if self._countdown:
            self.countdown_card.place(relx=1.0, rely=1.0, x=-inset, y=-bottom, anchor="se")
        if self._notice:
            self.notice_label.place(relx=0.5, y=top, anchor="n")

    def _show_skip(self, show: bool) -> None:
        if show == self._skip:
            return
        self._skip = show
        if not show:
            self.skip_button.place_forget()
        self._place_floating()

    def _show_credits(self, show: bool) -> None:
        if show == self._credits:
            return
        self._credits = show
        if not show:
            self.credits_button.place_forget()
        self._place_floating()

    @property
    def credits_shown(self) -> bool:
        return self._credits

    def skip_credits(self) -> None:
        """Skip credits: to the end, so the video ends (and counts as watched)."""
        self._show_credits(False)
        if self._duration > 0:
            self._seek(self._duration)

    def _show_countdown(self, show: bool) -> None:
        if show == self._countdown:
            return
        self._countdown = show
        if not show:
            self.countdown_card.place_forget()
        self._place_floating()

    def _show_prompt(self, show: bool) -> None:
        self._prompt = show
        if show:
            self.prompt_card.place(relx=0.5, rely=0.5, anchor="center")
            self.prompt_card.lift()
        else:
            self.prompt_card.place_forget()

    def flash(self, glyph: str, text: str = "") -> None:
        """A sign in the middle of the picture for FLASH_MS: what play / pause, a jump or the sound
        just did (`text` under it: the time, the volume). Not over the resume prompt."""
        if self._closed or self._prompt:
            return
        self.flash_glyph.configure(text=glyph)
        self.flash_text.configure(text=text)
        if text:
            self.flash_glyph.pack_configure(pady=(18, 0))
            self.flash_text.pack(padx=24, pady=(2, 14))
        else:
            self.flash_text.pack_forget()
            self.flash_glyph.pack_configure(pady=18)
        self._flashed = glyph
        self._unschedule("flash")
        self._show_sign()
        if not self._closed:  # FLASH_MS from when it is drawn, not from when it was asked for
            self._jobs["flash"] = self.after_idle(self._time_flash)

    def _show_sign(self) -> None:
        """The sign window in the middle of the picture, at full strength (it may be fading from an earlier one)."""
        sign = self.sign
        try:
            sign.see_through(SIGN_ALPHA)
            sign.update_idletasks()
            width, height = sign.winfo_reqwidth(), sign.winfo_reqheight()
            video = self.video
            x = video.winfo_rootx() + (video.winfo_width() - width) // 2
            y = video.winfo_rooty() + (video.winfo_height() - height) // 2
            sign.geometry(f"{width}x{height}+{x}+{y}")
            if sign.state() == "withdrawn":
                sign.deiconify()
            if self._win32:
                _own(sign, self.overlay)
                _click_through(sign)
            sign.lift()
        except tk.TclError:
            pass

    def _time_flash(self) -> None:
        self._jobs.pop("flash", None)
        try:
            self.update_idletasks()  # the sign (and the controls coming back) drawn first
        except tk.TclError:
            return
        if not self._flashed:
            return
        self._schedule("flash", FLASH_MS, lambda: self._fade_flash(0))

    def _fade_flash(self, step: int) -> None:
        """The sign's last FLASH_FADE_MS: its window's level stepping down to nothing."""
        self._jobs.pop("flash", None)
        if step >= FLASH_FADE_STEPS:
            self._end_flash()
            return
        try:
            self.sign.see_through(SIGN_ALPHA * (1 - (step + 1) / FLASH_FADE_STEPS))
        except tk.TclError:
            return
        self._schedule("flash", FLASH_FADE_MS // FLASH_FADE_STEPS, lambda: self._fade_flash(step + 1))

    def _end_flash(self) -> None:
        self._jobs.pop("flash", None)
        self._flashed = ""
        try:
            self.sign.withdraw()
        except tk.TclError:
            pass

    @property
    def flashed(self) -> str:
        """The sign in the middle now ("" none; tests)."""
        return self._flashed

    def show_notice(self, text: str, *, seconds: float = NOTICE_S) -> None:
        self._notice = text
        self._notice_until = self._now() + seconds
        self.notice_label.configure(text=f"  {text}  ")
        self._place_floating()

    def hide_notice(self) -> None:
        self._notice = ""
        self.notice_label.place_forget()

    # -- the seek bar --------------------------------------------------------------------------

    def _update_times(self) -> None:
        self.elapsed_label.configure(text=clock(self._position))
        remaining = MINUS + clock(self._duration - self._position) if self._duration > 0 else ""
        self.remaining_label.configure(text=remaining)
        both = clock(self._position)
        if self._duration > 0:
            both += f" / {clock(self._duration)}"
        self.mini_time_label.configure(text=both)
        end = (
            ends_at(self._wall(), self._position, self._duration, self._rate)
            if self._started and not self._ended
            else None
        )
        at = time.strftime("%H:%M", time.localtime(end)) if end is not None else ""
        self.ends_label.configure(text=self.look.text("ends_at", time=at) if at else "")

    def _draw_seek(self) -> None:
        for bar in (self.seek_bar, self.mini_seek_bar):
            self._draw_bar(bar)

    def _draw_bar(self, bar: tk.Canvas) -> None:
        try:
            width, height = bar.winfo_width(), bar.winfo_height()
        except tk.TclError:
            return
        bar.delete("all")
        radius = self._px(6)
        thick = self._px(4)
        left, right = radius, max(radius, width - radius)
        middle = height / 2
        if self._dragging_seek is not None:
            fraction = self._dragging_seek
        elif self._duration > 0:
            fraction = max(0.0, min(1.0, self._position / self._duration))
        else:
            fraction = 0.0
        x = left + (right - left) * fraction
        halo = self._knob_halo(radius, height)
        if halo is not None:
            bar.create_image(x, middle, image=halo, tags="halo")
        bar.create_line(left, middle, right, middle, fill=self._track, width=thick, capstyle="round")
        if fraction > 0:
            bar.create_line(
                left, middle, x, middle, fill=self._progress, width=thick, capstyle="round"
            )
        if self._duration > 0:  # the chapters: a gap where each begins
            gap = max(2, self._px(2))
            for start, _name in self._chapters:
                if 0 < start < self._duration:
                    at = left + (right - left) * start / self._duration
                    bar.create_line(
                        at, middle - thick, at, middle + thick, fill=self._panel, width=gap,
                        tags="chapter",
                    )
        bar.create_oval(
            x - radius, middle - radius, x + radius, middle + radius,
            fill=self._progress, outline="", tags="knob",
        )

    def _knob_halo(self, radius: int, height: int) -> ImageTk.PhotoImage | None:
        """The knob's soft glow, as big as the bar's height lets it fade out (None: no room). Made once per size
        on Tk's thread (a few hundred pixels) and kept."""
        key = (radius, height)
        if key in self._halos:
            return self._halos[key]
        core = radius + self._px(KNOB_HALO_SPREAD)
        room = height / 2 - core
        picture: ImageTk.PhotoImage | None = None
        if room >= 2:
            image = halo_image(
                2 * (height // 2), core, room / 2.5, KNOB_HALO_ALPHA, GLOW, self.look.surface,
                hole=KEY_COLOUR if self.glass is not None else None,
            )
            picture = ImageTk.PhotoImage(image, master=self)
        self._halos[key] = picture
        return picture

    def _fraction_at(self, bar: tk.Misc, x: int) -> float:
        radius = self._px(6)
        width = max(1, bar.winfo_width() - 2 * radius)
        return max(0.0, min(1.0, (x - radius) / width))

    def _seek_press(self, event: Any) -> None:
        if self._duration > 0 and self._started:
            self._dragging_seek = self._fraction_at(event.widget, int(event.x))
            self._draw_seek()

    def _seek_drag(self, event: Any) -> None:
        if self._dragging_seek is not None:
            self._dragging_seek = self._fraction_at(event.widget, int(event.x))
            self._draw_seek()
            self._seek_hover(event)

    def _seek_release(self, event: Any) -> None:
        if self._dragging_seek is None:
            return
        fraction = self._fraction_at(event.widget, int(event.x))
        self._dragging_seek = None
        self.seek_to_fraction(fraction)

    def _seek_hover(self, event: Any) -> None:
        if self._duration <= 0:
            return
        bar = event.widget
        ms = round(self._fraction_at(bar, int(event.x)) * self._duration)
        tip = self._time_tip
        index = chapter_index(self._chapters, ms)
        named = f"{clock(ms)}  ·  {self._chapter_name(index)}" if index is not None else clock(ms)
        tip.configure(text=named)
        if bar is self.seek_bar and not self._mini:
            self._preview_at(ms)
        else:
            tip.configure(image="")
        overlay = self.overlay
        x = bar.winfo_rootx() - overlay.winfo_rootx() + int(event.x)
        y = bar.winfo_rooty() - overlay.winfo_rooty() - self._px(6)
        tip.update_idletasks()
        half = tip.winfo_reqwidth() // 2
        x = max(half, min(x, overlay.winfo_width() - half))  # the picture kept inside the window
        tip.place(x=x, y=y, anchor="s")
        tip.lift()

    def _preview_at(self, ms: int) -> None:
        """The picture of the place under the pointer in the time tip: kept, or asked for (the
        tip keeps the picture before until it comes)."""
        play, previews = self._play, self._previews
        if play is None or previews is None or not self._started or is_link(play.file):
            return  # no pictures for a play link: they would fetch the video a second time
        place = place_of(ms, self._duration)
        self._hover_place = place
        if place in self._pictures:
            self._show_picture(self._pictures[place])
        elif place != self._asked:
            self._asked = place
            previews.want(self._generation, play.file, place, self._px(PREVIEW_WIDTH))

    def _on_preview(self, frame: PreviewFrame) -> None:
        if frame.generation != self._generation:
            return  # an earlier video's
        picture: ImageTk.PhotoImage | None = None
        if frame.image is not None:
            picture = ImageTk.PhotoImage(without_key(frame.image, KEY_RGB), master=self)
        self._pictures[frame.place_ms] = picture
        while len(self._pictures) > PICTURES_KEPT:  # the oldest go, on Tk's thread
            del self._pictures[next(iter(self._pictures))]
        if self._asked == frame.place_ms:
            self._asked = None
        if frame.place_ms == self._hover_place and self._time_tip.winfo_ismapped():
            self._show_picture(picture)

    def _show_picture(self, picture: ImageTk.PhotoImage | None) -> None:
        if picture is None:
            self._time_tip.configure(image="")
        else:
            self._time_tip.configure(image=picture, compound="top")

    # -- closing -------------------------------------------------------------------------------

    def _close_menu(self) -> None:
        if self._menu is not None:
            self._menu.close()
            self._menu = None

    def close(self) -> None:
        """✕, Ctrl+W, Alt+F4, or stdin's end: Stopped for the video, the settings saved,
        the window gone. Never waits for the engine."""
        if self._closed:
            return
        self._report_stopped()
        self._save()
        self._closed = True
        self._close_menu()
        self._let_go_of_drops()
        if self._media_keys is not None:
            self._media_keys.detach()
        if self._sound is not None:
            self._sound.stop()
        if self._thumbs is not None:
            self._thumbs.detach()
        if self._previews is not None:
            self._previews.stop()
        for job in self._jobs.values():
            try:
                self.after_cancel(job)
            except tk.TclError:
                pass
        self._jobs.clear()
        self.worker.stop()
        self._cancel_own_jobs()
        for layer in (self.sign, *self._layers()):
            try:
                layer.destroy()
            except tk.TclError:
                pass
        try:
            self.destroy()
        except tk.TclError:
            pass

    def _cancel_own_jobs(self) -> None:
        """customtkinter's own `after` jobs on this window (its icon, 200 ms after it opened):
        they would run for a window that's gone."""
        own = set(getattr(self, "_tclCommands", None) or ())
        try:
            pending = self.tk.splitlist(self.tk.call("after", "info"))
        except tk.TclError:
            return
        for job in pending:
            try:
                script = self.tk.splitlist(self.tk.call("after", "info", job))[0]
            except (tk.TclError, IndexError):
                continue
            if str(script) in own:
                try:
                    self.after_cancel(job)
                except tk.TclError:
                    pass

    def _on_destroy(self, event: Any) -> None:
        if event.widget is self and not self._closed:
            self._closed = True
            for job in self._jobs.values():
                try:
                    self.after_cancel(job)
                except tk.TclError:
                    pass
            self._jobs.clear()
            self.worker.stop()
            if self._previews is not None:
                self._previews.stop()

    def _on_overlay_destroy(self, event: Any) -> None:
        """The controls' window gone without `close` (closed on its own): the player closes
        too, once Tk is done destroying (when the whole window is going, `_on_destroy` comes
        first and this finds it closed)."""
        if event.widget in self._layers() and not self._closed and "overlay" not in self._jobs:
            self._jobs["overlay"] = self.after_idle(self._overlay_gone)

    def _overlay_gone(self) -> None:
        self._jobs.pop("overlay", None)
        self.close()

    def _save(self) -> None:
        try:
            current = self.geometry()
        except tk.TclError:
            return  # the window is already gone: nothing to measure
        if self._full_screen:
            geometry = self._window_geometry
        elif self._mini:
            geometry = self._normal_geometry
            self._mini_place = _place_of(current)
        else:
            geometry = current
        data: dict[str, Any] = {
            "on_top": self._on_top,
            "volume": self._volume,
            "voices": self._voices,
            "subtitle_size": self._subtitle_size,
            "subtitles_raised": self._subtitles_raised,
            "sound_output": self._sound_output,
        }
        place = _place_of(geometry)
        if place is not None:
            data["geometry"] = place
        if self._mini_place is not None:
            data["mini"] = self._mini_place
        save_settings(self._settings_path, data)


def start_player(
    master: tk.Misc,
    engine: EngineSeam,
    look: Look,
    *,
    stdin: Any,
    send: Callable[[str], None],
    settings_path: Path,
    work_area: Callable[[], Rect] = work_area_under_pointer,
    on_screen: Callable[[Rect], bool] = lambda _rect: True,
    pointer: Callable[[], tuple[int, int]] | None = None,
    now: Callable[[], float] = time.monotonic,
    button_down: Callable[[], bool] = _left_button_down,
    drops: DropSeam | None = None,
    preview: PreviewSeam | None = None,
    media_keys: MediaKeysSeam | None = None,
    sound: SoundWatchSeam | None = None,
    thumbs: ThumbButtonsSeam | None = None,
    wall: Callable[[], float] = time.time,
    glass: bool | None = None,
) -> PlayerWindow:
    """The window, its engine thread and its stdin reader running; Ready said."""
    window = PlayerWindow(
        master,
        engine,
        look,
        send=send,
        settings_path=settings_path,
        work_area=work_area,
        on_screen=on_screen,
        pointer=pointer,
        now=now,
        button_down=button_down,
        drops=drops,
        preview=preview,
        media_keys=media_keys,
        sound=sound,
        thumbs=thumbs,
        wall=wall,
        glass=glass,
    )
    worker, events = window.worker, window.events
    engine.on_end(lambda: events.put(VideoEnded(worker.generation)))
    video_id, volume = window.video.winfo_id(), window.volume
    worker.submit(lambda engine: engine.attach(video_id))
    worker.submit(lambda engine: engine.volume(volume))
    worker.start()
    if window._previews is not None:
        window._previews.start()
    send(encode(Ready()))
    threading.Thread(
        target=read_input, args=(stdin, events), name="media-stdin", daemon=True
    ).start()
    return window


def run_player(
    master: tk.Misc,
    engine: EngineSeam,
    look: Look,
    *,
    stdin: Any,
    send: Callable[[str], None],
    settings_path: Path,
    work_area: Callable[[], Rect] = work_area_under_pointer,
    on_screen: Callable[[Rect], bool] = lambda _rect: True,
    pointer: Callable[[], tuple[int, int]] | None = None,
    drops: DropSeam | None = None,
    preview: PreviewSeam | None = None,
    media_keys: MediaKeysSeam | None = None,
    sound: SoundWatchSeam | None = None,
    thumbs: ThumbButtonsSeam | None = None,
) -> int:
    """The player until its window closes; the exit code. libVLC gets RELEASE_WAIT_S to let
    go; one stuck on a stalled share is left behind (the process ends anyway)."""
    window = start_player(
        master,
        engine,
        look,
        stdin=stdin,
        send=send,
        settings_path=settings_path,
        work_area=work_area,
        on_screen=on_screen,
        pointer=pointer,
        drops=drops,
        preview=preview,
        media_keys=media_keys,
        sound=sound,
        thumbs=thumbs,
    )
    worker = window.worker
    window.wait_window()
    worker.join(RELEASE_WAIT_S)
    return EXIT_CLOSED
