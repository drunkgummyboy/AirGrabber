"""What a person may do (docs/companion/2026-12-12-permissions-design.md). Rights belong to a
person, not a device: every device following a person has that person's rights. This PC (the
window, and the desktop app paired as this PC) is always `MANAGER`.

A value this version doesn't know (stored by a newer one) reads as the smallest one: a right is
never gained by going back a version."""

from __future__ import annotations

from enum import StrEnum
from typing import Literal, Annotated, Any

from pydantic import BaseModel, BeforeValidator, ConfigDict
from app.models.types import UtcDatetime


class Allow(StrEnum):
    """A right that can be asked for."""

    YES = "yes"
    ASK = "ask"  # someone with the Settings right has to approve it
    NO = "no"


class Removal(StrEnum):
    """What a person may take off Tonight's list."""

    ALL = "all"
    OWN = "own"
    NONE = "none"


def _allow(value: Any) -> Any:
    return value if value in ("yes", "ask", "no") else "no"


def _removal(value: Any) -> Any:
    return value if value in ("all", "own", "none") else "none"


def _switch(value: Any) -> bool:
    return value is True


_Allow = Annotated[Allow, BeforeValidator(_allow)]
_Removal = Annotated[Removal, BeforeValidator(_removal)]
_Switch = Annotated[bool, BeforeValidator(_switch)]


class Rights(BaseModel):
    model_config = ConfigDict(frozen=True, extra="ignore")

    download: _Allow = Allow.NO  # a film or an episode, and the automatic-download switches
    follow: _Allow = Allow.NO  # follow a show
    tonight_add: _Switch = False
    tonight_remove: _Removal = Removal.NONE
    downloads: _Switch = False  # pause, remove, retry or block on the Downloads page
    forge: _Switch = False  # MediaForge
    settings: _Switch = False  # Settings, people and devices: what makes someone a manager


MANAGER = Rights(
    download=Allow.YES,
    follow=Allow.YES,
    tonight_add=True,
    tonight_remove=Removal.ALL,
    downloads=True,
    forge=True,
    settings=True,
)
# What a new person starts with.
FAMILY = Rights(
    download=Allow.ASK, follow=Allow.ASK, tonight_add=True, tonight_remove=Removal.OWN
)
# What a phone that wasn't a library manager's could do before there were rights.
VIEWER_BEFORE = Rights(
    download=Allow.YES, follow=Allow.NO, tonight_add=True, tonight_remove=Removal.ALL
)


def unpicked_rights(person: Rights) -> Rights:
    """What a device nobody picked a person for may do: a viewer's (`VIEWER_BEFORE`), and never
    more than the person it follows."""
    return person.model_copy(
        update={"follow": Allow.NO, "downloads": False, "forge": False, "settings": False}
    )


def tv_rights(person: Rights) -> Rights:
    """What a TV may do for a person: theirs, but never Settings, MediaForge or the Downloads page,
    whoever is picked (a TV sits in the living room: anyone on the sofa can pick any name)."""
    return person.model_copy(update={"downloads": False, "forge": False, "settings": False})


class Subject(BaseModel):
    """What a request is about, so an app can say "Waiting for approval" on that film, episode
    or show: whichever of these is known."""

    model_config = ConfigDict(frozen=True, extra="ignore")

    media: Literal["movie", "tv"] | None = None
    tmdb_id: int | None = None
    show_id: int | None = None  # TVMaze's
    season: int | None = None
    episode: int | None = None
    key: str | None = None  # a Library card's


class ApprovalRequest(Subject):
    """Something a person asked for that waits for a library manager ("Ask first",
    app/services/approvals.py)."""

    id: int
    person_id: int
    person_name: str
    kind: str  # "download", "follow", "auto_download", "missing", "import"
    label: str
    asked_at: UtcDatetime
    busy: bool = False  # being approved just now
