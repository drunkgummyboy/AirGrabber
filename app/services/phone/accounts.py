"""Settings › Accounts & keys in the app (docs/companion/2026-11-30-accounts-contract.md;
`/v1/hello` says `"accounts": true`): the TMDB key with its check, and OpenSubtitles (the user's
own account and API key, both optional) with theirs.

Every one of these is a secret (backup.py's SECRET_FIELDS): **none ever goes back to a device**,
only whether one is stored. A PATCH sets them ("" clears one); a check uses what is sent, else
what is stored, and only ever sends it to the service it belongs to (TMDB's, OpenSubtitles'
fixed addresses). Managers only (403 `not_manager`), reading included: a viewer's device has no
use for which keys exist. Logs: field names and the kind of a failure, never a key, name or
password.
"""

from __future__ import annotations

import logging
from typing import Any, Protocol

from app.i18n import N_, t
from app.services.phone.server import (
    Handler,
    Reply,
    Request,
    bad_request,
    error_reply,
    manager_only,
)
from app.services.settings import SettingsService

log = logging.getLogger(__name__)

_FIELDS = {
    "tmdb_api_key": "tmdb_api_key",
    "opensubtitles_username": "opensubtitles_username",
    "opensubtitles_password": "opensubtitles_password",
    "opensubtitles_own_key": "opensubtitles_own_key",
}
_SHOWN = frozenset({"tmdb", "opensubtitles"})

KEY_WORKS_TEXT = N_("The key works.")
KEY_REFUSED_TEXT = N_("TMDB doesn't accept that key, so check it.")
TMDB_AWAY_TEXT = N_("TMDB can't be reached just now, so try again in a moment.")
NOTHING_TO_CHECK_TEXT = N_("Fill it in first, then check it.")
SIGNED_IN_TEXT = N_("Signed in to OpenSubtitles.")
OPENSUBTITLES_AWAY_TEXT = N_("OpenSubtitles can't be reached just now, so try again in a moment.")
FORGE_STARTING_TEXT = N_("The Forge is still starting, so try again in a moment.")


class TmdbCheck(Protocol):
    async def check_tmdb_key(self, key: str) -> bool: ...


class Subtitles(Protocol):
    async def sign_in(self, username: str, password: str) -> Any: ...

    async def check_key(self, key: str) -> None: ...


class ForgeRuntime(Protocol):
    @property
    def services(self) -> Any: ...


class PhoneAccounts:
    def __init__(self, settings: SettingsService, tmdb: TmdbCheck, forge: ForgeRuntime) -> None:
        """`tmdb`: DiscoveryService (its `check_tmdb_key`); `forge`: MediaForge's runtime (its
        `subtitles`, once started)."""
        self._settings = settings
        self._tmdb = tmdb
        self._forge = forge

    def routes(self) -> dict[tuple[str, str], Handler]:
        return {
            ("GET", "/v1/accounts"): manager_only(self._read),
            ("PATCH", "/v1/accounts"): manager_only(self._change),
            ("POST", "/v1/accounts/tmdb-check"): manager_only(self._tmdb_check),
            ("POST", "/v1/accounts/opensubtitles-check"): manager_only(self._opensubtitles_check),
        }

    def _page(self) -> Reply:
        current = self._settings.current
        return Reply(
            200,
            {
                "tmdb": {"has_key": bool(current.tmdb_api_key.get_secret_value())},
                "opensubtitles": {
                    "username": current.opensubtitles_username,
                    "has_password": bool(current.opensubtitles_password.get_secret_value()),
                    "has_own_key": bool(current.opensubtitles_own_key.get_secret_value()),
                },
            },
        )

    async def _read(self, request: Request) -> Reply:
        return self._page()

    async def _change(self, request: Request) -> Reply:
        body = request.body
        unknown = body.keys() - _FIELDS.keys() - _SHOWN
        sent = body.keys() & _FIELDS.keys()
        if unknown or not all(isinstance(body[field], str) for field in sent):
            return bad_request()
        changes = {
            _FIELDS[field]: (value if field == "opensubtitles_password" else value.strip())
            for field, value in body.items()
            if field in _FIELDS
        }
        if changes:
            await self._settings.update(**changes)
            device = request.phone.id if request.phone is not None else "?"
            log.info("Device %s changed accounts: %s", device, ", ".join(sorted(changes)))
        return self._page()

    async def _tmdb_check(self, request: Request) -> Reply:
        from app.services.tmdb import TMDBError

        key = request.body.get("api_key", self._settings.current.tmdb_api_key.get_secret_value())
        if not isinstance(key, str):
            return bad_request()
        key = key.strip()
        if not key:
            return Reply(200, {"ok": False, "message": t(NOTHING_TO_CHECK_TEXT)})
        try:
            works = await self._tmdb.check_tmdb_key(key)
        except TMDBError as exc:  # never the key or the URL: only what kind of failure
            log.info("A device's TMDB key check failed: %s", type(exc).__name__)
            return Reply(200, {"ok": False, "message": t(TMDB_AWAY_TEXT)})
        text = t(KEY_WORKS_TEXT if works else KEY_REFUSED_TEXT)
        return Reply(200, {"ok": works, "message": text})

    async def _opensubtitles_check(self, request: Request) -> Reply:
        """The own key's check (`own_key`), or signing in (`username` + `password`); fields not
        sent are the stored ones."""
        from app.forge.models.subtitles import OpenSubtitlesError

        services = self._forge.services
        subtitles: Subtitles | None = getattr(services, "subtitles", None)
        if subtitles is None:
            return error_reply(503, "forge_starting", t(FORGE_STARTING_TEXT))
        current = self._settings.current
        body = request.body
        own = body.get("own_key", current.opensubtitles_own_key.get_secret_value())
        username = body.get("username", current.opensubtitles_username)
        password = body.get("password", current.opensubtitles_password.get_secret_value())
        if not all(isinstance(value, str) for value in (own, username, password)):
            return bad_request()
        try:
            if "own_key" in body or (own.strip() and "username" not in body):
                if not own.strip():
                    return Reply(200, {"ok": False, "message": t(NOTHING_TO_CHECK_TEXT)})
                await subtitles.check_key(own.strip())
                return Reply(200, {"ok": True, "message": t(KEY_WORKS_TEXT)})
            if not username.strip() or not password:
                return Reply(200, {"ok": False, "message": t(NOTHING_TO_CHECK_TEXT)})
            account = await subtitles.sign_in(username.strip(), password)
        except OpenSubtitlesError as exc:
            # Its words are plain and hold no key or password (KeyRejected, LoginRejected); one
            # that couldn't reach OpenSubtitles says so.
            log.info("A device's OpenSubtitles check: %s", type(exc).__name__)
            text = str(exc) if str(exc) else t(OPENSUBTITLES_AWAY_TEXT)
            return Reply(200, {"ok": False, "message": text})
        return Reply(
            200,
            {
                "ok": True,
                "message": t(SIGNED_IN_TEXT),
                "level": getattr(account, "level", ""),
                "allowed_downloads": getattr(account, "allowed_downloads", 0),
                "remaining_downloads": getattr(account, "remaining_downloads", None),
            },
        )
