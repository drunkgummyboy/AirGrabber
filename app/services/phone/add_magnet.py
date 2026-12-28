"""`POST /v1/downloads/magnet {"link": "magnet:?…"}`: paste a magnet link on the Downloads page (owner 2026-12-28;
contract docs/companion/2026-12-28-add-magnet-contract.md; hello's `add_magnet` says this copy can send one somewhere).

202 `{"name": "…" | null}` (the link's own `dn`). Refusals, each `{"error","message"}` with one plain sentence: 400
`not_magnet`; 409 `already_there` (the torrent program has that hash), 409 `refused` (that release held a program
before), 409 `no_program` (no torrent program to send it to); 502 `failed` (the program doesn't answer or turns it
down). For a person whose Download right is "yes" only: an Ask-first request is replayed without its links, so a
link can't wait for approval (403 `not_allowed` for "ask" and "no").

The link is never logged, stored or echoed; the log gets the kind of answer only.
"""

from __future__ import annotations

import logging

from app.services.magnet_paste import MagnetPaste, PasteRefused
from app.services.phone.server import (
    Handler,
    Reply,
    Request,
    download_only,
    error_reply,
)

log = logging.getLogger(__name__)

STATUS = {"not_magnet": 400, "already_there": 409, "refused": 409, "no_program": 409, "failed": 502}


class PhoneAddMagnet:
    def __init__(self, paste: MagnetPaste) -> None:
        self._paste = paste

    def routes(self) -> dict[tuple[str, str], Handler]:
        return {("POST", "/v1/downloads/magnet"): download_only(self._add)}

    async def _add(self, request: Request) -> Reply:
        try:
            name = await self._paste.add(request.body.get("link"))
        except PasteRefused as refused:
            log.info("Add magnet: a device's link wasn't added (%s)", refused.kind)
            return error_reply(STATUS[refused.kind], refused.kind, refused.text)
        log.info("Add magnet: a device added a link")
        return Reply(202, {"name": name})
