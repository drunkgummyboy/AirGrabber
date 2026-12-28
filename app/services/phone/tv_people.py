"""One TV, several people (docs/companion/2026-12-27-tv-people-and-cards-contract.md; hello's
`tv_people`): a device the PC already holds as a TV may name, in the `X-Companion-Person` header of a
request, the person it asks for. The server then answers as a copy of that device that follows
that person, so everything personal (places, seen marks, picks, follows, For you, requests, who hears
a notice) goes by them; what the TV may do is theirs without Settings, MediaForge and the Downloads
page (`app/models/rights.py`'s `tv_rights`, applied in `devices.rights_of` to every TV).

Kind is only what a device says about itself, so saying it counts only where nothing is gained:
- the header counts for a device recorded as a TV, nobody else (it is ignored, like an unknown header);
- a device becomes a TV by saying so only when its own person already has everything a TV can have
  (`may_become_a_tv`: Huiskamer, paired for a manager before the kind was read); a device recorded as
  anything else, one nobody picked a person for, or one of someone who has to ask never does.

The person named is checked against the people there are: an unknown, removed or unreadable one is
409 `unknown_person`, never somebody else's lists. Logs: never a person's name or id.
"""

from __future__ import annotations

from collections.abc import Mapping

from app.i18n import N_, t
from app.models import MANAGER, PairedPhone, tv_rights
from app.services.phone.server import Reply, error_reply
from app.services.profiles import ProfileService

PERSON_HEADER = "x-companion-person"
UNKNOWN_PERSON_TEXT = N_("That person isn't in AirGrabber any more, so ask who is watching again.")

_MAX_DIGITS = 9


def named(headers: Mapping[str, str]) -> str | None:
    """The person a request names (header text, trimmed), if it names one."""
    value = headers.get(PERSON_HEADER)
    value = value.strip() if value is not None else ""
    return value or None


def person_named(text: str, profiles: ProfileService) -> int | None:
    """The id `text` names, if that person is there."""
    if not (text.isascii() and text.isdigit() and len(text) <= _MAX_DIGITS):
        return None
    wanted = int(text)
    return wanted if profiles.get(wanted) is not None else None


def acting_phone(
    phone: PairedPhone, headers: Mapping[str, str], profiles: ProfileService
) -> PairedPhone | Reply:
    """`phone` as the request asks to be answered: a TV that names a person follows them for this
    request only (nothing is stored). Anyone else, a TV that names nobody and a TV nobody picked a
    person for (it has a viewer's rights at most) is answered as it is."""
    text = named(headers)
    if text is None or phone.kind != "tv" or phone.this_pc or phone.unpicked:
        return phone
    person = person_named(text, profiles)
    if person is None:
        return error_reply(409, "unknown_person", t(UNKNOWN_PERSON_TEXT))
    return phone if person == phone.profile_id else phone.model_copy(update={"profile_id": person})


def may_become_a_tv(profile_id: int, *, unpicked: bool, profiles: ProfileService) -> bool:
    """Whether a device of this person may say it is a TV: when a TV of theirs can do all a manager's
    device can do besides the three a TV never does, so naming somebody else can never gain it more."""
    if unpicked:
        return False
    return tv_rights(profiles.rights(profile_id)) == tv_rights(MANAGER)
