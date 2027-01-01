"""The paired phones and the one-time code that pairs a new one.

A phone's token is shown to it once, when it pairs; only its SHA-256 hash is kept. Never log a
token or a code.
"""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import logging
import secrets
import uuid
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import cast

from app.bootstrap import version_tuple
from app.models import MANAGER, LibraryViewChoice, PairedPhone, Rights, tv_rights, unpicked_rights
from app.models.settings import DEVICE_KINDS, VERSION_NAME, DeviceKind
from app.services.profiles import ProfileService
from app.services.settings import SettingsService

log = logging.getLogger(__name__)

CODE_LIFETIME = timedelta(minutes=5)
# A device's last request moves on in memory at most this often, and reaches the settings (the
# database) at most this often and when the connection stops: never a write for every request.
SEEN_EVERY = timedelta(minutes=1)
SAVE_EVERY = timedelta(minutes=10)


def clean_kind(value: object) -> DeviceKind | None:
    """What a device says it is, if it is one of the five kinds; anything else is nothing."""
    if isinstance(value, str) and value in DEVICE_KINDS:
        return cast(DeviceKind, value)
    return None


def clean_version(value: object) -> str | None:
    """A version name a device says, if it is short and from the safe set (at most 40 characters:
    letters, digits, dot, underscore, hyphen); anything else is nothing."""
    if isinstance(value, str) and VERSION_NAME.fullmatch(value):
        return value
    return None


def is_older(version: object, latest: object) -> bool:
    """Whether `version` is a lower number than `latest`. Either unknown (or not a number) is
    never older: a missing fact never says an update waits."""
    if not isinstance(version, str) or not isinstance(latest, str):
        return False
    have, wanted = version_tuple(version), version_tuple(latest)
    return have is not None and wanted is not None and have < wanted


def _token_hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def _same(left: str, right: str) -> bool:
    return hmac.compare_digest(left.encode(), right.encode())


def rights_of(phone: PairedPhone, profiles: ProfileService) -> Rights:
    """What a device may do: its person's rights; everything for this PC's desktop app; for one
    nobody picked a person for, no more than a viewer's phone; for a TV, never Settings, MediaForge
    or the Downloads page (`tv_rights`: its person is the one it names, tv_people.py)."""
    if phone.this_pc:
        return MANAGER
    person = profiles.rights(phone.profile_id)
    if phone.kind == "tv":
        person = tv_rights(person)
    return unpicked_rights(person) if phone.unpicked else person


class LastManager(Exception):
    """The change would leave no library manager's device (`keep_a_manager`)."""


def _has_a_manager(phones: tuple[PairedPhone, ...]) -> bool:
    """A TV never manages (`tv_rights`), so it is nobody's way into Settings."""
    return any(phone.manager and phone.kind != "tv" for phone in phones)


class DeviceStore:
    """The paired phones, kept in the settings (`phone_devices`)."""

    def __init__(
        self, settings: SettingsService, *, clock: Callable[[], datetime] | None = None
    ) -> None:
        self._settings = settings
        self._clock = clock or (lambda: datetime.now(UTC))
        # When each device last asked something (`saw`): the settings hold it up to SAVE_EVERY late.
        self._seen: dict[str, datetime] = {}
        self._saved_at = self._clock()
        # A change is worked out from the list as it stands, so one at a time: a second one
        # started while the first is being saved would otherwise undo it.
        self._lock = asyncio.Lock()

    async def add(
        self, name: str, profile_id: int, *, manager: bool = False,
        this_pc: bool = False, unpicked: bool = False,
        kind: object = None, app_version: object = None,
    ) -> tuple[PairedPhone, str]:
        """Pair a phone. The token comes back only here: it can't be read again later."""
        token = secrets.token_urlsafe(32)
        phone = PairedPhone(
            id=uuid.uuid4().hex,
            name=name,
            token_hash=_token_hash(token),
            profile_id=profile_id,
            paired_at=datetime.now(UTC),
            manager=manager,
            this_pc=this_pc,
            unpicked=unpicked,
            kind=clean_kind(kind),
            app_version=clean_version(app_version),
        )
        async with self._lock:
            await self._settings.update(
                phone_devices=(*self._settings.current.phone_devices, phone)
            )
        log.info("Paired phone %s", phone.id)
        return phone, token

    def find(self, token: str) -> PairedPhone | None:
        """The phone this token belongs to, or None for an unknown or disconnected one."""
        wanted = _token_hash(token)
        for phone in self._settings.current.phone_devices:
            if _same(phone.token_hash, wanted):
                return phone
        return None

    async def describe(self, id: str, *, kind: object = None, app_version: object = None) -> None:
        """What a device says about itself at hello. What isn't valid, or isn't said, leaves what
        was known; nothing is written when nothing changed."""
        changes: dict[str, object] = {}
        if (said := clean_kind(kind)) is not None:
            changes["kind"] = said
        if (version := clean_version(app_version)) is not None:
            changes["app_version"] = version
        if not changes:
            return
        async with self._lock:
            phones = self._settings.current.phone_devices
            found = next((phone for phone in phones if phone.id == id), None)
            if found is None:
                return
            changed = found.model_copy(update=changes)
            if changed != found:
                await self._settings.update(
                    phone_devices=tuple(changed if phone.id == id else phone for phone in phones)
                )

    async def remember_tv(self, id: str, *, address: str | None) -> None:
        """A TV app said `tv-orders` (tv_orders.py), asking from `address` (a home address; None: unknown): both are kept
        with the device. Nothing is written when nothing changed."""
        async with self._lock:
            phones = self._settings.current.phone_devices
            found = next((phone for phone in phones if phone.id == id), None)
            if found is None:
                return
            changes: dict[str, object] = {"tv_orders": True}
            if address is not None:
                changes["tv_address"] = address
            changed = found.model_copy(update=changes)
            if changed != found:
                await self._settings.update(
                    phone_devices=tuple(changed if phone.id == id else phone for phone in phones)
                )

    async def set_tv_pin(self, id: str, pin: str | None) -> bool:
        """Keep (or, with None, forget) the certificate a TV's remote service showed when it was linked. False for an
        unknown device."""
        async with self._lock:
            phones = self._settings.current.phone_devices
            found = next((phone for phone in phones if phone.id == id), None)
            if found is None:
                return False
            changed = found.model_copy(update={"tv_pin": pin})
            if changed != found:
                await self._settings.update(
                    phone_devices=tuple(changed if phone.id == id else phone for phone in phones)
                )
            return True

    def last_seen(self, phone: PairedPhone) -> datetime | None:
        """When this device last asked something: this run's memory, else what was saved."""
        return self._seen.get(phone.id) or phone.last_seen

    async def saw(self, id: str) -> None:
        """An authenticated request from this device. In memory at most once a minute; the
        settings follow at most every 10 minutes (and at `flush`). Never fails the request."""
        now = self._clock()
        last = self._seen.get(id)
        if last is not None and now - last < SEEN_EVERY:
            return
        self._seen[id] = now
        if now - self._saved_at >= SAVE_EVERY:
            await self.flush()

    async def flush(self) -> None:
        """Save the last-seen times that are only in memory. A failure is logged (its kind) and
        tried again at the next one."""
        try:
            async with self._lock:
                self._saved_at = self._clock()
                phones = self._settings.current.phone_devices
                after = tuple(self._with_seen(phone) for phone in phones)
                if after != phones:
                    await self._settings.update(phone_devices=after)
        except Exception as exc:
            log.warning("Saving when devices were last seen failed: %s", type(exc).__name__)

    def _with_seen(self, phone: PairedPhone) -> PairedPhone:
        seen = self._seen.get(phone.id)
        if seen is None or (phone.last_seen is not None and phone.last_seen >= seen):
            return phone
        return phone.model_copy(update={"last_seen": seen})

    async def remove(self, id: str, *, keep_a_manager: bool = False) -> None:
        """Disconnect a phone; its token stops working at once, and what was sent to it and
        what it said it holds go with it. An unknown id changes nothing. `keep_a_manager`:
        raise LastManager instead when it is the last library manager's device."""
        async with self._lock:
            current = self._settings.current
            if keep_a_manager:
                left = tuple(phone for phone in current.phone_devices if phone.id != id)
                if _has_a_manager(current.phone_devices) and not _has_a_manager(left):
                    raise LastManager
            await self._settings.update(
                phone_devices=tuple(phone for phone in current.phone_devices if phone.id != id),
                phone_orders=tuple(order for order in current.phone_orders if order.phone_id != id),
                phone_contents=tuple(
                    report for report in current.phone_contents if report.phone_id != id
                ),
            )
            self._seen.pop(id, None)
        log.info("Removed phone %s", id)

    async def change(
        self,
        id: str,
        *,
        name: str | None = None,
        manager: bool | None = None,
        profile_id: int | None = None,
        library_view: str | None = None,
        keep_a_manager: bool = False,
    ) -> PairedPhone | None:
        """A phone's new name, role, person or library view ("pc": the PC's again). None: as it
        was; returns None for an unknown phone.
        The server reads the phone at every request, so a new role counts at once.
        `keep_a_manager`: raise LastManager instead of taking the last manager's tick away."""
        changes: dict[str, object] = {}
        if name is not None:
            changes["name"] = name
        if manager is not None:
            changes["manager"] = manager
        if profile_id is not None:
            changes["profile_id"] = profile_id
            changes["unpicked"] = False  # someone picked the person it follows
        if library_view is not None:
            changes["library_view"] = None if library_view == "pc" else LibraryViewChoice(library_view)
        async with self._lock:
            phones = self._settings.current.phone_devices
            found = next((phone for phone in phones if phone.id == id), None)
            if found is None:
                return None
            changed = found.model_copy(update=changes)
            if changed != found:
                after = tuple(changed if phone.id == id else phone for phone in phones)
                if keep_a_manager and _has_a_manager(phones) and not _has_a_manager(after):
                    raise LastManager
                await self._settings.update(phone_devices=after)
                log.info("Changed phone %s", id)
            return changed


class PairingCode:
    """One code at a time, good for one use within 5 minutes; a new one cancels the old one.

    The code travels in the picture the phone scans and is never typed, so it can be long enough
    that guessing is hopeless. That's why a wrong try leaves it working: nobody on the network
    can spoil a pairing by sending wrong codes.
    """

    def __init__(self) -> None:
        self._code: str | None = None
        self._expires: datetime | None = None
        self.person: int | None = None  # who the current (or just taken) code was made for

    def new(self, now: datetime, person: int | None = None) -> str:
        self.person = person
        self._code = secrets.token_urlsafe(16)
        self._expires = now + CODE_LIFETIME
        return self._code

    def take(self, code: str, now: datetime) -> bool:
        """Whether `code` is the current code; a good one is used up."""
        if self._code is None or self._expires is None:
            return False
        if now >= self._expires:
            self._code = self._expires = None
            return False
        if not _same(self._code, code):
            return False
        self._code = self._expires = None
        return True
