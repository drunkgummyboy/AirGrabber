"""Reusable widgets."""

from __future__ import annotations

import asyncio
import tkinter as tk
from collections.abc import Callable, Sequence
from typing import TYPE_CHECKING, Any

import customtkinter as ctk

from app.i18n import N_, t
from app.ui import theme
from app.ui.borderless import clearance, make_borderless
from app.ui.branding import set_window_icon
from app.ui.dialog_kit import LINE_GAP, activate_later, heading_row, place_over
from app.ui.missing_control import MenuItem, popup_menu
from app.ui.tasks import spawn

if TYPE_CHECKING:
    from app.services.images import ImageCache

# The right-click menu of text fields (shown through t()).
CUT_TEXT = N_("Cut")
COPY_TEXT = N_("Copy")
PASTE_TEXT = N_("Paste")
SELECT_ALL_TEXT = N_("Select all")
# Tk's classes of the text fields inside CTkEntry, CTkComboBox and CTkTextbox.
_TEXT_FIELD_CLASSES = ("Entry", "Text")


def install_edit_menus(root: tk.Misc) -> None:
    """Right-click on any text field (CTkEntry, CTkTextbox, …: their Tk Entry / Text) opens a
    menu at the pointer with Cut / Copy / Paste / Select all for it (`edit_actions`). Class
    bindings: once per Tk root (MainWindow), for every window it opens; calling it again
    changes nothing."""
    for widget_class in _TEXT_FIELD_CLASSES:
        root.bind_class(widget_class, "<Button-3>", _open_edit_menu)


def install_window_release(root: tk.Misc) -> None:
    """customtkinter keeps every window its widgets were scaled in (ScalingTracker's tables)
    and never forgets a closed one, so a closed window stayed in memory for the rest of the
    run with all it held (widgets, pictures). A class binding: once per Tk root (MainWindow),
    every Toplevel it opens, CTkToplevel or plain (PopupMenu's), is forgotten as it goes."""
    root.bind_class("Toplevel", "<Destroy>", _forget_window, add="+")


def _forget_window(event: tk.Event[Any]) -> None:
    # Only Toplevels have this class tag, so this is the window itself, not a child of it.
    ctk.ScalingTracker.window_widgets_dict.pop(event.widget, None)
    ctk.ScalingTracker.window_dpi_scaling_dict.pop(event.widget, None)


def _open_edit_menu(event: tk.Event[Any]) -> None:
    field = event.widget
    if isinstance(field, (tk.Entry, tk.Text)):
        field.focus_set()
        popup_menu(field, edit_actions(field), point=(event.x_root, event.y_root))


def _editable(field: tk.Entry | tk.Text) -> bool:
    try:
        return str(field.cget("state")) == "normal"
    except tk.TclError:
        return False


def edit_actions(field: tk.Entry | tk.Text) -> list[MenuItem]:
    """The right-click menu of `field`: Cut / Copy / Paste / Select all, only Copy and Select
    all when it can't be edited (disabled or read-only). Each acts as its keyboard shortcut
    would, once the field has the focus back (after CTkEntry put its placeholder away)."""

    def act(virtual_event: str) -> Callable[[], None]:
        def run() -> None:
            if not field.winfo_exists():
                return
            field.focus_set()
            field.after_idle(lambda: field.winfo_exists() and field.event_generate(virtual_event))

        return run

    editable = _editable(field)
    items: list[MenuItem] = []
    if editable:
        items.append((t(CUT_TEXT), act("<<Cut>>")))
    items.append((t(COPY_TEXT), act("<<Copy>>")))
    if editable:
        items.append((t(PASTE_TEXT), act("<<Paste>>")))
    items.append((t(SELECT_ALL_TEXT), act("<<SelectAll>>")))
    return items


def elided(text: str, fits: Callable[[str], bool]) -> str:
    """`text`, or its start and end around "…" so that it `fits` (a path's drive or share and its
    last folder stay readable)."""
    if fits(text):
        return text
    keep = len(text) - 1
    while keep > 2:
        head = (keep + 1) // 2
        tail = keep - head
        shorter = f"{text[:head]}…{text[len(text) - tail:]}"
        if fits(shorter):
            return shorter
        keep -= 1
    return "…"


def hairline(master: Any, color: theme.Color) -> tk.Frame:
    """A 1-pixel line (a CTkFrame that thin isn't drawn): a plain Tk frame in `color`,
    repainted on a switch between light and dark. Not placed yet."""
    line = tk.Frame(master, height=1, bd=0, highlightthickness=0, bg=theme.pick(color))

    def repaint() -> None:
        line.configure(bg=theme.pick(color))

    theme.on_mode_change(line, repaint)
    return line


def destroy_tree(widget: Any) -> None:
    """Destroy `widget` and its descendants with one Tk call.

    tkinter's destroy() walks the tree in Python and destroys every descendant with its own Tk
    call, child first: ~0.5 ms per widget on Windows, ~600 ms for a three-week calendar grid.
    A single Tk `destroy` of the root takes the whole subtree down at once (~40 ms); destroy()
    then only releases the Python side (CTk callbacks, poster loads), its own Tk calls being
    no-ops.
    """
    widget.tk.call("destroy", str(widget))
    widget.destroy()


UNDERLINE_BAR = 44  # the "underline" look's tab row: the names, the accent line, the thin line
UNDERLINE_PAGE_GAP = 10  # between that row and the page
UNDERLINE_LEFT = 5  # the first name's left margin (the main window's pages sit 15 in)
UNDERLINE_TAB_GAP = 26  # between two names
UNDERLINE_MARK = 3  # the accent line under the chosen name
UNDERLINE_FONT_SIZE = 15


class UnderlineTabs(ctk.CTkFrame):
    """The "underline" look's tab row: the names left-aligned on the page's background, the
    chosen one in TEXT with an ACCENT line under it, the others muted (TEXT under the pointer),
    a thin line under them all. A click calls `on_select(name)`. `colors`: a window's own accent
    tokens (Forge's `app_look()`) instead of AirGrabber's."""

    def __init__(
        self,
        master: Any,
        *,
        on_select: Callable[[str], None],
        colors: theme.Look | None = None,
        line: bool = True,
    ) -> None:
        """`line`: the thin line under them all (not on a row they share with other things)."""
        super().__init__(master, fg_color="transparent", corner_radius=0, height=UNDERLINE_BAR)
        self._with_line = line
        self._on_select = on_select
        self._colors = colors
        self._names: list[str] = []
        self._current = ""
        self._labels: dict[str, ctk.CTkLabel] = {}
        self._marks: dict[str, ctk.CTkFrame] = {}
        # The thin line: a plain frame (a CTkFrame this thin draws nothing), one physical pixel
        # per scaling step, repainted on a switch between light and dark.
        scaling = float(ctk.ScalingTracker.get_widget_scaling(self))
        self._line = tk.Frame(
            self,
            height=max(1, round(scaling)),
            background=theme.pick(self._line_color()),
            borderwidth=0,
            highlightthickness=0,
        )
        theme.on_mode_change(
            self._line, lambda: self._line.configure(background=theme.pick(self._line_color()))
        )

    def _line_color(self) -> theme.Pair:
        # PANEL_EDGE follows PLACEHOLDER (theme.apply_accent): a look's own PLACEHOLDER.
        return theme.PANEL_EDGE if self._colors is None else self._colors.PLACEHOLDER

    @property
    def names(self) -> tuple[str, ...]:
        return tuple(self._names)

    @property
    def current(self) -> str:
        return self._current

    def set_names(self, names: Sequence[str], current: str) -> None:
        """Show `names` (in order) with `current` chosen; rebuilt only when they changed."""
        if list(names) != self._names:
            for widget in (*self._labels.values(), *self._marks.values()):
                widget.destroy()
            self._labels, self._marks = {}, {}
            self.grid_columnconfigure(len(self._names), weight=0)  # the old spare column
            self._names = list(names)
            for column, name in enumerate(self._names):
                label = ctk.CTkLabel(
                    self,
                    text=name,
                    height=UNDERLINE_BAR - UNDERLINE_MARK - 1,
                    font=theme.font(UNDERLINE_FONT_SIZE, bold=True),
                    cursor="hand2",
                )
                left = UNDERLINE_LEFT if column == 0 else 0
                label.grid(row=0, column=column, sticky="sw", padx=(left, UNDERLINE_TAB_GAP))
                label.bind("<Button-1>", lambda _event, n=name: self._on_select(n))
                label.bind("<Enter>", lambda _event, n=name: self._hover(n, True))
                label.bind("<Leave>", lambda _event, n=name: self._hover(n, False))
                mark = ctk.CTkFrame(
                    self, width=1, height=UNDERLINE_MARK, corner_radius=1, fg_color="transparent"
                )
                mark.grid(row=1, column=column, sticky="ew", padx=(left, UNDERLINE_TAB_GAP))
                self._labels[name], self._marks[name] = label, mark
            self.grid_columnconfigure(len(self._names), weight=1)
            if self._with_line:
                self._line.grid(row=2, column=0, columnspan=len(self._names) + 1, sticky="ew")
        self.select(current)

    def select(self, name: str) -> None:
        """Mark `name` as chosen (the accent colour read now)."""
        self._current = name
        for each, label in self._labels.items():
            chosen = each == name
            label.configure(text_color=theme.TEXT if chosen else theme.TEXT_MUTED)
            accent = theme.ACCENT if self._colors is None else self._colors.ACCENT
            self._marks[each].configure(fg_color=accent if chosen else "transparent")

    def _hover(self, name: str, inside: bool) -> None:
        label = self._labels.get(name)
        if label is not None and name != self._current:
            label.configure(text_color=theme.TEXT if inside else theme.TEXT_MUTED)


class Tabview(ctk.CTkTabview):
    """A CTkTabview whose tab pages keep their (light, dark) colour pair.

    CTk gives the pages only the current mode's colour, and what sits on them inherits that
    one colour as its background (a transparent frame inside a scrolling page, a card's
    rounded corners): after a switch between light and dark it would keep the old one.

    `look="underline"` (the main window's pages): instead of CTk's segmented button over a rounded
    box, the tab names sit left-aligned in a row of their own (`UnderlineTabs`, an accent line under
    the chosen name), and the pages have no box around them (BG, no border). The default "segmented"
    look is CTk's own (the info window, Import Shows). `row_master`: the names' row goes in that
    widget instead (its owner places it: the main window's row under the band, with the page's
    controls). `colors`: a window's own accent tokens for the row and the page (Forge's `app_look()`,
    app/forge/ui/look.py) instead of AirGrabber's (`look` names the tab row's style).
    """

    def __init__(
        self,
        master: Any,
        *,
        look: str = "segmented",
        row_master: Any = None,
        colors: theme.Look | None = None,
        **kwargs: Any,
    ) -> None:
        self._look = look
        self._underline_own = True  # the "underline" row is in this widget (not `row_master`)
        self._underline: UnderlineTabs | None = None
        if look == "underline":
            kwargs.setdefault("corner_radius", 0)
            kwargs.setdefault("border_width", 0)
            kwargs.setdefault("fg_color", theme.BG if colors is None else colors.BG)
        super().__init__(master, **kwargs)
        if look == "underline":
            own = row_master is None
            self._underline_own = own
            self._underline = UnderlineTabs(
                self if own else row_master, on_select=self._tab_clicked, colors=colors, line=own
            )
            if own:
                self._underline.grid(row=0, column=0, sticky="nsew")
            else:
                self._configure_grid()  # CTk's start assumed the row was here

    @property
    def underline(self) -> UnderlineTabs | None:
        """The "underline" look's tab row (None in the other looks)."""
        return self._underline

    @property
    def tab_row(self) -> UnderlineTabs | None:
        """The tab names' row in the look with its own (None in the segmented one)."""
        return self._underline

    def _own_row(self) -> bool:
        """The tab names in a row of the look's own (not CTk's segmented button)."""
        return getattr(self, "_look", "segmented") == "underline"

    def _configure_grid(self) -> None:
        if not self._own_row():
            super()._configure_grid()
            return
        # A row in `row_master` takes no room here.
        bar = UNDERLINE_BAR if self._underline_own else 0
        self.grid_rowconfigure(0, weight=0, minsize=self._apply_widget_scaling(bar))
        self.grid_rowconfigure((1, 2), weight=0, minsize=0)
        self.grid_rowconfigure(3, weight=1)
        self.grid_columnconfigure(0, weight=1)

    def _set_grid_canvas(self) -> None:
        if not self._own_row():
            super()._set_grid_canvas()
            return
        self._canvas.grid(row=3, column=0, sticky="nsew")

    def _set_grid_segmented_button(self) -> None:
        if not self._own_row():
            super()._set_grid_segmented_button()

    def _set_grid_current_tab(self) -> None:
        if not self._own_row():
            super()._set_grid_current_tab()
            return
        # A row in `row_master` holds the page's controls too: right above the page.
        gap = UNDERLINE_PAGE_GAP if self._underline_own else 0
        self._tab_dict[self._current_name].grid(
            row=3,
            column=0,
            sticky="nsew",
            pady=(self._apply_widget_scaling(gap), 0),
        )

    def _sync_underline(self) -> None:
        if self._underline is not None:
            self._underline.set_names(self._name_list, self._current_name)

    def _tab_clicked(self, name: str) -> None:
        """A tab name in the look's own row: as a click on CTk's segmented button."""
        if name == self._current_name or name not in self._tab_dict:
            return
        self._segmented_button.set(name)
        self._segmented_button_callback(name)
        self._sync_underline()

    def insert(self, index: int, name: str) -> ctk.CTkFrame:
        tab: ctk.CTkFrame = super().insert(index, name)
        self._sync_underline()
        return tab

    def set(self, name: str) -> None:
        super().set(name)
        self._sync_underline()

    def delete(self, name: str) -> None:
        super().delete(name)
        self._sync_underline()

    def rename(self, old_name: str, new_name: str) -> None:
        super().rename(old_name, new_name)
        self._sync_underline()

    def _page_color(self) -> theme.Color:
        color: theme.Color = self._fg_color if self._fg_color != "transparent" else self._bg_color
        return color

    def _create_tab(self) -> ctk.CTkFrame:
        tab: ctk.CTkFrame = super()._create_tab()
        tab.configure(fg_color=self._page_color(), bg_color=self._page_color())
        return tab

    def _draw(self, no_color_updates: bool = False) -> None:
        super()._draw(no_color_updates)
        color = self._page_color()
        for tab in getattr(self, "_tab_dict", {}).values():  # none yet while CTk builds it
            if tab.cget("fg_color") != color:
                tab.configure(fg_color=color, bg_color=color)


class MessagePanel(ctk.CTkFrame):
    """A centred title + explanation, for empty, error and not-yet-built states.

    `action` adds a button under the text: (label, callback).
    """

    def __init__(
        self,
        master: Any,
        title: str,
        body: str = "",
        *,
        action: tuple[str, Callable[[], None]] | None = None,
        **kwargs: Any,
    ) -> None:
        kwargs.setdefault("fg_color", "transparent")
        super().__init__(master, **kwargs)
        inner = ctk.CTkFrame(self, fg_color="transparent")
        inner.place(relx=0.5, rely=0.45, anchor="center")
        ctk.CTkLabel(inner, text=title, font=theme.font(20, bold=True), text_color=theme.TEXT).pack()
        if body:
            ctk.CTkLabel(
                inner,
                text=body,
                font=theme.font(13),
                text_color=theme.TEXT_MUTED,
                justify="center",
                wraplength=560,
            ).pack(pady=(8, 0))
        if action is not None:
            label, command = action
            ctk.CTkButton(
                inner,
                text=label,
                width=120,
                height=30,
                fg_color=theme.ACCENT,
                hover_color=theme.ACCENT_HOVER,
                command=command,
            ).pack(pady=(16, 0))


def flex_columns(width: float, slot: float) -> int:
    """How many `slot`-wide columns fit in `width` (both in the same pixels): at least one."""
    return max(1, int(width // slot)) if slot > 0 else 1


def flex_cell(index: int, columns: int, *, center: bool = True) -> tuple[int, int]:
    """The (row, column) of the `index`-th child in a `FlexGrid` of `columns` columns, row by
    row. Centred, the cards' columns are 1..`columns`: columns 0 and `columns` + 1 are the
    equal margins left and right of the block, so a short last row stays under the columns
    above it."""
    row, column = divmod(index, columns)
    return row, column + (1 if center else 0)


class FlexGrid(ctk.CTkFrame):
    """Grids its children row by row into as many columns as fit its width.

    With `center` (the default) the block of columns sits in the middle of the width: every
    column is a whole card slot wide (also where a short last row leaves it empty) and two
    stretching margin columns share the rest. Without it, the columns start at the left.

    Children are re-flowed on resize only when the column count changes. Call `relayout()`
    after adding or removing children. `on_inset(units)` hears where the first column's card
    starts from the grid's left edge (CTk units; the same from its right edge) after every
    layout and resize: Continue watching lines up with the Library's cards. `set_order` shows some of them in another order.
    With `whole_rows` only full rows show: what would start a short last row stays hidden
    (TMDB's suggestions, where leaving a few out costs nothing), unless there is just one row.
    """

    def __init__(
        self,
        master: Any,
        *,
        item_width: int,
        pad_x: int = 8,
        pad_y: int = 10,
        center: bool = True,
        whole_rows: bool = False,
        **kwargs: Any,
    ) -> None:
        kwargs.setdefault("fg_color", "transparent")
        super().__init__(master, **kwargs)
        self.item_width = item_width
        self.pad_x = pad_x
        self.pad_y = pad_y
        self.center = center
        self.whole_rows = whole_rows
        self._current_cols = 0
        self._configured_cols = 0  # the grid columns `_configure_columns` last set up
        self._order: list[Any] | None = None  # set_order's children; None = all, as added
        self.on_inset: Callable[[float], None] | None = None  # see the class docstring
        self.bind("<Configure>", self._on_resize, add="+")

    def inset(self, width: float | None = None) -> float:
        """Where the first column's card starts from the grid's left edge, in CTk units:
        the centred block's margin and a card's own pad (`width`: the grid's, physical pixels;
        None: as it is now)."""
        if not self.center:
            return float(self.pad_x)
        shown = float(width if width is not None else self.winfo_width())
        scaling: float = ctk.ScalingTracker.get_widget_scaling(self)
        if shown < 10 or scaling <= 0:
            return float(self.pad_x)
        cols = self._current_cols or self._columns(int(shown))
        margin = max(0.0, (shown - cols * self._slot()) / 2)
        return margin / scaling + self.pad_x

    def _tell_inset(self, width: float | None = None) -> None:
        if self.on_inset is not None:
            self.on_inset(self.inset(width))

    def _slot(self) -> float:
        """One column's width in physical pixels (Tk's); item_width / pad_x are CTk units."""
        scaling: float = ctk.ScalingTracker.get_widget_scaling(self)
        return (self.item_width + self.pad_x * 2) * scaling

    def _columns(self, width: int) -> int:
        return flex_columns(width, self._slot())

    def _on_resize(self, event: tk.Event[Any]) -> None:
        if event.width < 10:
            return
        cols = self._columns(event.width)
        if cols != self._current_cols:
            self._current_cols = cols
            self._regrid(cols)
        self._tell_inset(event.width)  # the margins change with every width

    def _configure_columns(self, cols: int) -> None:
        """Centred: the margin columns 0 and `cols` + 1 stretch equally, the `cols` card
        columns between them keep a slot's width even when empty."""
        for column in range(self._configured_cols + 2):
            self.grid_columnconfigure(column, weight=0, minsize=0)
        self._configured_cols = 0
        if not self.center:
            return
        slot = round(self._slot())
        self.grid_columnconfigure(0, weight=1)
        self.grid_columnconfigure(cols + 1, weight=1)
        for column in range(1, cols + 1):
            self.grid_columnconfigure(column, minsize=slot)
        self._configured_cols = cols

    def set_order(self, children: Sequence[Any] | None) -> None:
        """Show only `children` (its own), in this order, and hide the others; None shows them
        all again in the order they were added. Re-flows at once."""
        self._order = list(children) if children is not None else None
        self.relayout()

    def _shown(self) -> list[Any]:
        children: list[Any] = self.winfo_children()
        if self._order is None:
            return children
        shown = [child for child in self._order if child.winfo_exists()]
        keep = set(shown)
        for child in children:
            if child not in keep:
                child.grid_remove()
        return shown

    def _regrid(self, cols: int) -> None:
        self._configure_columns(cols)
        shown = self._shown()
        if self.whole_rows and len(shown) > cols:
            keep = len(shown) - len(shown) % cols
            for child in shown[keep:]:
                child.grid_remove()
            shown = shown[:keep]
        for idx, child in enumerate(shown):
            row, column = flex_cell(idx, cols, center=self.center)
            child.grid(row=row, column=column, padx=self.pad_x, pady=self.pad_y, sticky="nw")

    def relayout(self) -> None:
        self.update_idletasks()
        width = self.winfo_width()
        if width < 10:
            width = self.master.winfo_width()
        cols = self._columns(width) if width > 10 else 1
        self._current_cols = cols
        self._regrid(cols)
        self._tell_inset(width if width > 10 else None)


class PosterImage(ctk.CTkFrame):
    """A fixed-size poster slot: a placeholder until `show()` has loaded the image.
    `set_on_click` makes it clickable."""

    def __init__(self, master: Any, *, width: int = 68, height: int = 100, **kwargs: Any) -> None:
        kwargs.setdefault("fg_color", theme.PLACEHOLDER)
        kwargs.setdefault("corner_radius", 5)
        super().__init__(master, width=width, height=height, **kwargs)
        self.pack_propagate(False)
        self.grid_propagate(False)
        self._size = (width, height)
        self._image: ctk.CTkImage | None = None
        self._load: asyncio.Task[None] | None = None
        self._on_click: Callable[[], object] | None = None
        self.bind("<Button-1>", self._clicked, add="+")
        self._label = self._new_label()

    def _new_label(self) -> ctk.CTkLabel:
        label = ctk.CTkLabel(self, text="", cursor=self._cursor())
        label.place(relx=0.5, rely=0.5, anchor="center")
        label.bind("<Button-1>", self._clicked, add="+")
        return label

    def set_on_click(self, command: Callable[[], object] | None) -> None:
        """What a click on the poster does (None: nothing); a hand cursor shows while it does."""
        self._on_click = command
        self.configure(cursor=self._cursor())
        self._label.configure(cursor=self._cursor())

    def _cursor(self) -> str:
        return "hand2" if self._on_click is not None else ""

    def _clicked(self, _event: Any) -> None:
        if self._on_click is not None:
            self._on_click()

    def show(self, images: ImageCache, url: str | None) -> None:
        """Load `url` (None: keep the placeholder), replacing any load still in flight."""
        self._cancel_load()
        if self._image is not None:
            # CTkLabel cannot drop an image once set; start over with a bare label.
            self._label.destroy()
            self._label = self._new_label()
            self._image = None
        if url is None:
            return
        self._load = spawn(self._fetch(images, url), name="PosterImage.show")

    async def _fetch(self, images: ImageCache, url: str) -> None:
        width, height = self._size
        scaling = ctk.ScalingTracker.get_widget_scaling(self)
        img = await images.get(url, (round(width * scaling), round(height * scaling)))
        if img is None or not self.winfo_exists():
            return
        self._image = ctk.CTkImage(light_image=img, dark_image=img, size=(width, height))
        self._label.configure(image=self._image)

    def _cancel_load(self) -> None:
        if self._load is not None and not self._load.done():
            self._load.cancel()
        self._load = None

    def destroy(self) -> None:
        self._cancel_load()
        super().destroy()


class LoadingBar(ctk.CTkProgressBar):
    """A thin indeterminate progress bar that animates for as long as it exists."""

    def __init__(self, master: Any, **kwargs: Any) -> None:
        kwargs.setdefault("height", 4)
        kwargs.setdefault("progress_color", theme.ACCENT)
        super().__init__(master, mode="indeterminate", **kwargs)
        self.start()

    def destroy(self) -> None:
        self.stop()
        super().destroy()


_INFO_PAD_X = 25
_INFO_PAD_Y = 20


def show_info(master: ctk.CTk | ctk.CTkToplevel, title: str, message: str) -> None:
    """A small modal message box: `title` as its heading (it has no title bar), the message
    and an OK button, over `master`."""
    dialog = ctk.CTkToplevel(master, fg_color=theme.BG)
    dialog.title(title)
    set_window_icon(dialog)
    dialog.resizable(False, False)
    dialog.transient(master)

    body = ctk.CTkFrame(dialog, fg_color="transparent")
    body.pack(fill="both", expand=True, padx=_INFO_PAD_X, pady=_INFO_PAD_Y)
    heading = heading_row(body, title, right_room=clearance(_INFO_PAD_X))
    heading.pack(fill="x", pady=(0, LINE_GAP))
    ctk.CTkLabel(
        body,
        text=message,
        font=theme.font(13),
        text_color=theme.TEXT,
        wraplength=380,
        justify="left",
    ).pack(anchor="w")
    ctk.CTkButton(
        body,
        text=t("OK"),
        width=100,
        fg_color=theme.ACCENT,
        hover_color=theme.ACCENT_HOVER,
        command=dialog.destroy,
    ).pack(anchor="e", pady=(16, 0))

    dialog.bind("<Escape>", lambda _event: dialog.destroy())
    dialog.bind("<Return>", lambda _event: dialog.destroy())

    make_borderless(dialog, drag_widgets=(dialog, body, heading))
    place_over(dialog, master)
    activate_later(dialog)
