"""One line of MediaForge's fast list (app/forge/ui/widgets/virtual_list.py draws it): the queue's
bands and lines (app/forge/core/queue_rows.py) and History's rows. No Tk, so the phone server
hands the same rows out (app/forge/core/queue_bands.py)."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict


class Row(BaseModel):
    """One line of the list (frozen: a tick box's click puts a changed copy in its place)."""

    model_config = ConfigDict(frozen=True)

    key: int
    # group: a quiet heading; section: an upper-case heading ("NEEDS YOU · 1"); band: a show's
    # or movie's band (backdrop, poster, title, buttons); item: a file line.
    kind: Literal["group", "item", "section", "band"]
    title: str
    subtitle: str = ""
    badge: str = ""
    status: str = ""
    highlight: tuple[int, int] | None = None  # the SxxEyy part of the title
    checked: bool | None = None  # None: no tick box
    check_disabled: bool = False
    art: str | None = None  # a band's poster (TMDB path)
    backdrop: str | None = None  # a band's backdrop (TMDB path)
    actions: tuple[tuple[str, str], ...] = ()  # a band's or line's buttons: (id, label), a band's
    # last one filled
    greyed: tuple[tuple[str, str], ...] = ()  # of those, the ones that can't now: (id, why, the tip)
    tips: tuple[tuple[str, str], ...] = ()  # of those, what one says under the pointer: (id, tip)
    # Of `actions`, the quiet ones: text-only links in the muted colour ("📂 Show file"), so the
    # eye goes to the others (the answers). Never filled, even when last.
    quiet: tuple[str, ...] = ()
    note: str = ""  # a band's quiet text on the right (a CC request's note)
    chip: str = ""  # a band's preset chip under its status ("Series (Folder) ▾"): action "preset"
    chip_caption: str = ""  # quiet words before the chip ("Name style"), translated
    code: str = ""  # an episode line's code ("S04E03"), in the link colour (readable accent)
    faint: str = ""  # a line's current (old) file name, on the right
    faint_label: str = ""  # quiet words before it ("Current name:"), translated
    # What the rename leaves out of `faint` ("1080p.WEB.H264-CAKES") and what it adds to `title`
    # ("2021"), as spans (app/forge/core/name_diff.py): struck through, and in the link colour.
    faint_dropped: tuple[tuple[int, int], ...] = ()
    title_added: tuple[tuple[int, int], ...] = ()
    new: bool = False  # the line's title is the file's new name: a "→ " in the link colour before it
    band: int | None = None  # an item line's band: the pointer over either shows its buttons
    state: Literal["", "needs", "ready", "done"] = ""  # a band's status (dot + word)
    state_text: str = ""  # that status's words ("Ready to forge"), translated
    # A band's question on its subtitle's line, in place of the subtitle and destination ("Is
    # this Dune (2021)?"): `ask_bold` a span of it drawn bold, `ask_more` muted words after it
    # (on a line of their own under it when both don't fit on one).
    ask: str = ""
    ask_bold: tuple[int, int] | None = None
    ask_more: str = ""
    dest: str = ""  # a band's destination ("📦 Moves to Series › …"), after its subtitle
    dest_look: Literal["moves", "stays", "warn"] = "moves"  # link, muted or warning colour
    rule: str = ""  # a watched band's rule ("Rule: 4K films"), a pill after `dest`: action "rule"
    faded: bool = False  # done today: drawn quieter
    # An episode line's divider: a thin line along its top with these words at its start
    # ("Season 2"), above a new season's first line (its files go to another folder).
    divider: str = ""
