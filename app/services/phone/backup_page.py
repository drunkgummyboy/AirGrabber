"""Backups from the app (docs/companion/2026-11-30-backup-contract.md; `/v1/hello` says
`"backup": true`): Settings › Updates & backup's "Save a backup" and "Load a backup", through the
PC's own BackupService (app/services/backup.py), so the same rules hold: this PC's own markers
never go in one (MACHINE_FIELDS), keys and passwords only when asked for (SECRET_FIELDS), and
**the Plex tokens never, not even with keys and passwords** (MACHINE_SECRETS).

- `GET /v1/backup?secrets=0|1`: the backup file's bytes (the same JSON a PC's save writes), for the
  device to keep or share (as "AirGrabber backup <date>.airgrabber", the PC's name for it).
- `POST /v1/backup/check` {backup}: what a file holds (the question before loading); nothing
  changes. `POST /v1/backup/load` {backup, mode: replace|add}: loads it as the PC does.

Library managers only (403 `not_manager`), saving included (with `secrets=1` a backup holds the
keys). The two POSTs take a body up to the phone server's MAX_LARGE_BODY. A file that isn't a
backup, is damaged or was made by a newer AirGrabber is 400 with the PC's own sentence. Logs:
counts only (BackupService's own lines), never a title.
"""

from __future__ import annotations

import json
import logging
from typing import Any, Protocol

from pydantic import ValidationError

from app.models.backup import BackupFile, BackupLoadResult, BackupSummary, LoadMode
from app.services.backup import BackupError, decode, encode, summarize
from app.services.phone.server import (
    AnyReply,
    DataReply,
    Reply,
    Request,
    Route,
    bad_request,
    error_reply,
    manager_only,
    not_manager,
)

log = logging.getLogger(__name__)

_MODES = frozenset(mode.value for mode in LoadMode)


class Backups(Protocol):
    async def build(self, *, include_secrets: bool) -> BackupFile: ...

    async def load(self, backup: BackupFile, mode: LoadMode) -> BackupLoadResult: ...


def _summary(summary: BackupSummary) -> dict[str, Any]:
    return {
        **summary.model_dump(mode="json", exclude={"created"}),
        "created": summary.created.astimezone().isoformat(timespec="seconds"),
    }


class PhoneBackup:
    def __init__(self, backups: Backups) -> None:
        self._backups = backups

    def routes(self) -> dict[tuple[str, str], Route]:
        return {
            ("GET", "/v1/backup"): self._save,
            ("POST", "/v1/backup/check"): manager_only(self._check),
            ("POST", "/v1/backup/load"): manager_only(self._load),
        }

    async def _save(self, request: Request) -> AnyReply:
        if request.phone is None or not request.phone.manager:
            return not_manager()
        secrets = request.query.get("secrets", "0")
        if secrets not in ("0", "1"):
            return bad_request()
        backup = await self._backups.build(include_secrets=secrets == "1")
        summary = summarize(backup)
        log.info(
            "A device saved a backup: %d people, %d shows, %d films, %d grabs, %s keys",
            summary.people, summary.shows, summary.films, summary.grabs,
            "with" if summary.secrets else "without",
        )
        return DataReply("application/json", encode(backup))

    def _backup_of(self, request: Request) -> BackupFile | Reply:
        raw = request.body.get("backup")
        if not isinstance(raw, dict):
            return bad_request()
        try:
            return decode(json.dumps(raw).encode("utf-8"))
        except BackupError as exc:  # plain words, no path
            return error_reply(400, "bad_request", str(exc))
        except (ValidationError, ValueError, RecursionError):
            return bad_request()

    async def _check(self, request: Request) -> Reply:
        backup = self._backup_of(request)
        if isinstance(backup, Reply):
            return backup
        return Reply(200, {"summary": _summary(summarize(backup))})

    async def _load(self, request: Request) -> Reply:
        mode = request.body.get("mode")
        if mode not in _MODES:
            return bad_request()
        backup = self._backup_of(request)
        if isinstance(backup, Reply):
            return backup
        try:
            result = await self._backups.load(backup, LoadMode(str(mode)))
        except (ValidationError, ValueError):  # its settings wouldn't store: nothing changed
            return bad_request()
        return Reply(200, {"result": result.model_dump(mode="json")})

