"""Colour palette and fonts: a light and a dark look (Settings → Looks → Theme).

Every colour is a (light, dark) pair, the way customtkinter takes colours: CTk widgets repaint
themselves when the mode changes. The dark values are the 1.x look carried over. A few brand
colours (IMDb's yellow) are one colour in both modes.

Plain Tk widgets, canvas items, ttk styles and images baked with Pillow take one colour: they
`pick` the current mode's colour, and repaint when the mode changes (`on_mode_change`, or a CTk
widget's own `_set_appearance_mode`).

The accent colour (Settings → Looks → Accent colour, app/ui/palettes.py): the values written
below are Slate's, the default. `apply_accent` sets another palette's, once at startup before the
first window (main.py); a change takes a restart. So read the tokens when a widget is made or
painted (`theme.ACCENT`), never into a module-level copy or a default argument at import time.
"""

from __future__ import annotations

import tkinter as tk
from collections.abc import Callable
from typing import Any, Protocol

import customtkinter as ctk

from app.models import Accent, ProfileColour, ThemeMode
from app.ui import palettes

Pair = tuple[str, str]  # (light, dark)
Color = str | Pair  # a colour as CTk takes it: one for both modes, or a pair

BG: Pair = ("#E9EFF5", "#10161C")  # window background
SURFACE: Pair = ("#FFFFFF", "#1D242B")  # cards and inputs
TAB_BG: Pair = ("#F8FAFB", "#151C23")  # tab view body
EDGE: Pair = ("#768DA4", "#4E6A85")  # slate-blue borders
ACCENT: Pair = ("#4E6A85", "#4E6A85")  # primary buttons
ACCENT_HOVER: Pair = ("#427839", "#427839")  # button hover
TEXT: Pair = ("#1B2530", "#FFFFFF")
TEXT_MUTED: Pair = ("#4D5B6A", "#A4B2C6")
TEXT_DIM: Pair = ("#596573", "gray60")
DANGER: Pair = ("#B5302A", "#E74C3C")
SUCCESS: Pair = ("#1A6F47", "#2FA572")  # positive results (connection test passed)
LINK: Pair = ("#2D6390", "#5D8AA8")
# "Grabber" in the spotlight band's "AirGrabber", over the band's picture: in dark a light tint
# of the accent (LINK's dark half is too deep over a dark picture), in light LINK's.
BRAND: Pair = ("#2D6390", "#8FB0D0")
DANGER_BUTTON: Pair = ("#C0392B", "#C0392B")  # destructive buttons (remove)
DANGER_BUTTON_HOVER: Pair = ("#922B21", "#922B21")
IMDB = "#F5C518"  # IMDb brand yellow, both modes
# Plex's yellow (Settings → Plex: "Connect to Plex…", its logo square), with dark text on it.
PLEX: Pair = ("#E5A00D", "#E5A00D")
PLEX_HOVER: Pair = ("#C98C0B", "#C98C0B")
ON_PLEX: Pair = ("#1B1B1B", "#1B1B1B")
PLACEHOLDER: Pair = ("#DCE2E9", "#29333D")  # poster placeholder

# Buttons that aren't filled with a colour (transparent, SURFACE or CHIP behind the text):
# their text (CTk's own default in dark) and hover. Accent-filled buttons keep light text
# (ON_ACCENT, the CTkButton default after `apply_appearance`) and ACCENT_HOVER.
BUTTON_TEXT: Pair = ("#1B2530", "#DCE4EE")
ON_ACCENT: Pair = ("#FFFFFF", "#DCE4EE")  # a button's text on ACCENT (or GRABBED, DANGER...)
ON_COLOR = "#FFFFFF"  # a badge's text on a coloured fill, both modes
HOVER: Pair = ("#DEE6EF", "#427839")
MENU_HOVER: Pair = ("#DEE6EF", "#4E6A85")  # a popup menu's item under the pointer
# The chosen part of a segmented control (tabs, Card size, week count): one text colour serves
# both parts, so in light it is a soft tint with dark text rather than the accent.
SELECTED: Pair = ("#C9D8E8", "#4E6A85")
SELECTED_HOVER: Pair = ("#B8CADD", "#427839")
SCROLLBAR: Pair = ("#D5DCE4", "#1D242B")  # a scrollbar's handle on the page background

# Calendar grid
CELL_BG: Pair = ("#ECF0F5", "#121620")  # day cell
CELL_BORDER: Pair = ("#D5DDE7", "#1C222E")
TODAY_BG: Pair = ("#DEE8F3", "#182133")  # today's cell (its border is ACCENT)
SUGGESTION_BG: Pair = ("#F5F3F9", "#14121A")  # untracked-show suggestion card
SUGGESTION_BORDER: Pair = ("#DAD3E6", "#2A2438")
SUGGESTION_TEXT: Pair = ("#6C6878", "gray40")  # a suggestion's episode code
SUGGESTION_BUTTON_EDGE: Pair = ("#B9B3C6", "gray30")  # its round + (follow)
SUGGESTION_BUTTON_TEXT: Pair = ("#5A5666", "gray60")  # the +, and the ✦ before the name
# A stack card (several episodes of one show on one day): the two cards peeking out behind it,
# the nearer one first; their edges a little lighter (light) / darker (dark) than EDGE.
STACK_NEAR: Pair = ("#F6F8FB", "#212830")
STACK_NEAR_EDGE: Pair = ("#9AABBD", "#46607A")
STACK_FAR: Pair = ("#EEF2F6", "#1E2329")
STACK_FAR_EDGE: Pair = ("#B9C6D3", "#3A4E63")
GRABBED: Pair = ("#2E7D4F", "#2E7D4F")  # episode button once downloaded
NOT_AIRED: Pair = ("#E1E6EC", "#33404D")  # disabled episode button before broadcast
NOT_AIRED_TEXT: Pair = ("#56616D", "gray60")  # its text

# Discover / Movies shelf titles
SECTION_HOT: Pair = ("#9C5100", "#F39C12")  # trending
SECTION_NEW: Pair = ("#186E3D", "#2ECC71")  # premieres, fresh digital releases
WARNING = SECTION_HOT  # amber: something is missing rather than broken (no torrent program)
ON_WARNING: Pair = (ON_COLOR, TEXT[0])  # a badge's text on WARNING, readable in both modes
PANEL_EDGE = PLACEHOLDER  # a quiet 1 px border around a group of settings (Prowlarr)

# Indexer search dialog
CHIP: Pair = ("#E6EBF1", "#1E262E")  # unselected season / episode / version button
CHIP_HOVER: Pair = ("#D5DDE6", "#33404D")
PENDING: Pair = ("#765D00", "#F1C40F")  # indexer still searching
ROW_SELECTED: Pair = ("#D7E3F0", "#2A3A4D")  # selected results-table row
GOLD: Pair = ("#7A5200", "#FFD36A")  # the release list's ★ Recommended tag (dark gold in light)
TEXT_FAINT: Pair = ("#7D8792", "gray40")  # skipped indexers, results hidden by the filters
TEXT_QUIET: Pair = ("#58636F", "gray50")  # "No movies found." and other empty results

# People (app/services/profiles.py): each person's colour, their avatar and name button, with a
# white letter (ON_COLOR) on it; the swatches in the order of app.models.ProfileColour. Not
# accent colours: they stay whatever the accent is.
PERSON_BLUE: Pair = ("#4E6A85", "#4E6A85")
PERSON_PINK: Pair = ("#A84D70", "#B5567A")
PERSON_GREEN: Pair = ("#3F7A4B", "#47805A")
PERSON_COPPER: Pair = ("#94561F", "#A0612B")
PERSON_PURPLE: Pair = ("#7356A0", "#7A5AA8")
_PERSON_TOKENS = {
    ProfileColour.BLUE: "PERSON_BLUE",
    ProfileColour.PINK: "PERSON_PINK",
    ProfileColour.GREEN: "PERSON_GREEN",
    ProfileColour.COPPER: "PERSON_COPPER",
    ProfileColour.PURPLE: "PERSON_PURPLE",
}


def person_colour(colour: ProfileColour) -> Pair:
    """A person's colour token (PERSON_*)."""
    pair: Pair = globals()[_PERSON_TOKENS[colour]]
    return pair


# A pop-up's round ✕ (app/ui/borderless.py): a quiet disc on the window background, red with a
# white ✕ (ON_COLOR) under the pointer.
CLOSE_BUTTON = CHIP
CLOSE_BUTTON_HOVER = DANGER_BUTTON
CLOSE_GLYPH = TEXT_MUTED

# Slate's accent-dependent tokens as written above: what `apply_accent` derives the other
# palettes from (and gives back for Slate).
_SLATE: dict[str, Pair] = {name: globals()[name] for name in palettes.ACCENT_TOKENS}
_accent = Accent.SLATE


class Look(Protocol):
    """A view's accent tokens (palettes.ACCENT_TOKENS, each a (light, dark) pair) as a value:
    app/forge/ui/look.py's ForgeLook. Shared widgets that take an optional `look` paint with it;
    None = the tokens here."""

    @property
    def BG(self) -> Pair: ...
    @property
    def SURFACE(self) -> Pair: ...
    @property
    def TAB_BG(self) -> Pair: ...
    @property
    def EDGE(self) -> Pair: ...
    @property
    def ACCENT(self) -> Pair: ...
    @property
    def ACCENT_HOVER(self) -> Pair: ...
    @property
    def LINK(self) -> Pair: ...
    @property
    def BRAND(self) -> Pair: ...
    @property
    def PLACEHOLDER(self) -> Pair: ...
    @property
    def HOVER(self) -> Pair: ...
    @property
    def MENU_HOVER(self) -> Pair: ...
    @property
    def SELECTED(self) -> Pair: ...
    @property
    def SELECTED_HOVER(self) -> Pair: ...
    @property
    def SCROLLBAR(self) -> Pair: ...
    @property
    def CELL_BG(self) -> Pair: ...
    @property
    def CELL_BORDER(self) -> Pair: ...
    @property
    def TODAY_BG(self) -> Pair: ...
    @property
    def STACK_NEAR(self) -> Pair: ...
    @property
    def STACK_NEAR_EDGE(self) -> Pair: ...
    @property
    def STACK_FAR(self) -> Pair: ...
    @property
    def STACK_FAR_EDGE(self) -> Pair: ...
    @property
    def CHIP(self) -> Pair: ...
    @property
    def CHIP_HOVER(self) -> Pair: ...
    @property
    def ROW_SELECTED(self) -> Pair: ...
    @property
    def NOT_AIRED(self) -> Pair: ...


def apply_accent(accent: Accent) -> None:
    """Set the palette of `accent` as the tokens (and PANEL_EDGE / CLOSE_BUTTON, which follow
    PLACEHOLDER / CHIP). Once at startup, before the first widget is made: what was made before
    keeps the colours it was given."""
    global _accent, PANEL_EDGE, CLOSE_BUTTON
    for name, pair in palettes.tokens(accent, _SLATE).items():
        globals()[name] = pair
    PANEL_EDGE = PLACEHOLDER
    CLOSE_BUTTON = CHIP
    _accent = accent


def current_accent() -> Accent:
    """The accent colour the tokens have now (the one this run started with)."""
    return _accent


def player_colour_options(accent: Accent | None = None) -> list[str]:
    """Beam's colour options (`--background #rrggbb …`: the dark halves, the player is always dark), for
    `accent` (without changing this run's tokens: the standalone host asks for the server's) or the one
    this run has. A colour that can't be written as #rrggbb is left out (the player keeps its own)."""
    if accent is None:
        tokens: dict[str, Color] = {
            "--background": BG,
            "--surface": SURFACE,
            "--accent": ACCENT,
            "--accent-hover": ACCENT_HOVER,
            "--foreground": TEXT,
            "--muted": TEXT_MUTED,
        }
    else:
        shades = palettes.tokens(accent, _SLATE)
        tokens = {
            "--background": shades["BG"],
            "--surface": shades["SURFACE"],
            "--accent": shades["ACCENT"],
            "--accent-hover": shades["ACCENT_HOVER"],
            "--foreground": TEXT,
            "--muted": TEXT_MUTED,
        }
    options: list[str] = []
    for option, token in tokens.items():
        try:
            options += [option, palettes.to_hex(pick(token, dark=True))]
        except ValueError:
            continue
    return options


# CTk's own defaults that only suit dark: (widget, option) → the light value; the dark value
# stays CTk's. White text on the accent reads better than CTk's light grey.
_LIGHT_DEFAULTS: dict[tuple[str, str], str] = {
    ("CTkButton", "text_color"): ON_ACCENT[0],
}

_CTK_MODES = {ThemeMode.SYSTEM: "system", ThemeMode.DARK: "dark", ThemeMode.LIGHT: "light"}


# Settings › Looks › Text size: every font a little larger (`apply_text_size`, at startup).
TEXT_SCALES = {"normal": 1.0, "large": 1.1, "larger": 1.2}
_text_scale = 1.0
_text_size = "normal"


def apply_text_size(size: str) -> None:
    """Make every font of this run `size` (a TextSize value). Once at startup, before the first
    widget is made, as the accent colour; CTk's own default size follows too."""
    global _text_scale, _text_size
    _text_size = size if size in TEXT_SCALES else "normal"
    _text_scale = TEXT_SCALES[_text_size]
    defaults = ctk.ThemeManager.theme.get("CTkFont")
    if isinstance(defaults, dict) and isinstance(defaults.get("size"), int):
        defaults["size"] = round(13 * _text_scale)


def current_text_size() -> str:
    """The text size this run started with."""
    return _text_size


def font(size: int = 13, *, bold: bool = False, underline: bool = False) -> ctk.CTkFont:
    return ctk.CTkFont(
        size=round(size * _text_scale), weight="bold" if bold else "normal", underline=underline
    )


def is_dark() -> bool:
    """Whether the app is in its dark look now (Windows' choice under "Follow Windows")."""
    return bool(ctk.get_appearance_mode() == "Dark")


def pick(color: Color, *, dark: bool | None = None) -> str:
    """The colour `color` stands for in the current mode (`dark` overrides it): for what
    takes one colour (plain Tk, canvas items, ttk, Pillow)."""
    if isinstance(color, str):
        return color
    light_color, dark_color = color
    return dark_color if (is_dark() if dark is None else dark) else light_color


def choice_colors(selected: bool) -> dict[str, Color]:
    """A choice button's CTk colours (season and genre chips, the search window's season,
    episode and version buttons): the accent when chosen, else a quiet chip."""
    if selected:
        return {"fg_color": ACCENT, "hover_color": ACCENT_HOVER, "text_color": ON_ACCENT}
    return {"fg_color": CHIP, "hover_color": CHIP_HOVER, "text_color": BUTTON_TEXT}


def apply_appearance(mode: ThemeMode = ThemeMode.SYSTEM) -> None:
    """Light, dark, or Windows' app mode (SYSTEM: CTk follows a change while running). Call
    before the first window is created, and again when Settings changes it: CTk widgets and
    window title bars repaint themselves, the rest through `on_mode_change`."""
    _tune_ctk_defaults()
    ctk.set_appearance_mode(_CTK_MODES[mode])
    if mode is ThemeMode.SYSTEM:
        # Now rather than at CTk's next check, so a switch from DARK / LIGHT shows at once.
        ctk.AppearanceModeTracker.init_appearance_mode()


def _tune_ctk_defaults() -> None:
    """CTk's light defaults where they don't suit AirGrabber (widgets created afterwards)."""
    for (widget, option), light in _LIGHT_DEFAULTS.items():
        defaults: dict[str, Any] = ctk.ThemeManager.theme[widget]
        current = defaults[option]
        if isinstance(current, (list, tuple)) and len(current) == 2:
            defaults[option] = [light, current[1]]


def on_mode_change(widget: tk.Misc, repaint: Callable[[], object], *, early: bool = False) -> None:
    """Call `repaint()` after every switch between light and dark while `widget` exists: for
    what CTk doesn't repaint itself (plain Tk widgets, canvas items, ttk styles). `repaint`
    runs while CTk goes through its widgets: it must not destroy any (schedule that).

    CTk repaints in the order things were made, and a big window takes a moment: `early`
    repaints right after `widget`'s window repaints its own background, rather than after
    everything made before `widget` (a pop-up's close button, made last)."""

    def changed(_mode: str) -> None:
        try:
            if widget.winfo_exists():
                repaint()
        except tk.TclError:
            pass  # gone with its interpreter

    callbacks: list[Callable[[str], object]] = ctk.AppearanceModeTracker.callback_list
    window = widget.winfo_toplevel()
    own = [i for i, c in enumerate(callbacks) if early and getattr(c, "__self__", None) is window]
    if own:
        callbacks.insert(own[0] + 1, changed)
    else:
        ctk.AppearanceModeTracker.add(changed)

    def gone(event: tk.Event[Any]) -> None:
        if event.widget is widget:  # a Toplevel also hears its children go
            ctk.AppearanceModeTracker.remove(changed)

    tk.Misc.bind(widget, "<Destroy>", gone, add="+")
