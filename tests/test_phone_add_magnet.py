"""Paste a magnet link on the phone connection (app/services/phone/add_magnet.py): the right it takes and the answer
of each refusal. A real DownloadService and magnet guard on a fake torrent program: never a real program."""

from __future__ import annotations

import json
import logging
from typing import Any

from app.models import PairedPhone
from app.models.rights import Allow, Rights
from app.services.phone.add_magnet import PhoneAddMagnet
from app.services.phone.server import Reply, Request
from tests.test_magnet_paste import HEX, LINK, PASSKEY, PasteCase


def phone() -> PairedPhone:
    from datetime import UTC, datetime

    return PairedPhone(id="d1", name="Tablet", token_hash="0" * 64, profile_id=1, paired_at=datetime(2026, 12, 28, tzinfo=UTC), manager=False)


class RouteCase(PasteCase):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        self.routes = PhoneAddMagnet(self.paste).routes()

    async def post(self, body: dict[str, Any], *, download: Allow = Allow.YES) -> Reply:
        request = Request("POST", "/v1/downloads/magnet", {}, body, phone(), rights=Rights(download=download))
        reply = await self.routes[("POST", "/v1/downloads/magnet")](request)
        json.dumps(reply.body)
        return reply


class RightsTests(RouteCase):
    async def test_only_a_person_who_may_download_without_asking_adds_a_link(self) -> None:
        for allow in (Allow.ASK, Allow.NO):
            reply = await self.post({"link": LINK}, download=allow)
            self.assertEqual((reply.status, reply.body["error"]), (403, "not_allowed"), allow)
        self.assertEqual((self.program.magnets, self.heard), ([], 0))


class AnswerTests(RouteCase):
    async def test_a_link_is_202_with_its_name(self) -> None:
        reply = await self.post({"link": LINK})
        self.assertEqual((reply.status, reply.body), (202, {"name": "Some.Show.S01E02.1080p.WEB"}))
        self.assertEqual(self.program.magnets, [LINK])

    async def test_a_link_without_a_name_has_null(self) -> None:
        reply = await self.post({"link": f"magnet:?xt=urn:btih:{HEX}"})
        self.assertEqual((reply.status, reply.body), (202, {"name": None}))

    async def test_each_refusal_has_its_status_code_and_one_sentence(self) -> None:
        reply = await self.post({"link": "nope"})
        self.assertEqual((reply.status, reply.body["error"]), (400, "not_magnet"))
        for body in ({}, {"link": 5}, {"link": None}):
            self.assertEqual((await self.post(body)).body["error"], "not_magnet", body)
        self.program.has(HEX)
        reply = await self.post({"link": LINK})
        self.assertEqual((reply.status, reply.body["error"]), (409, "already_there"))
        self.assertEqual(reply.body["message"], "qBittorrent already has that download.")
        self.program.tasks.clear()
        await self.settings.update(refused_hashes=(HEX,))
        reply = await self.post({"link": LINK})
        self.assertEqual((reply.status, reply.body["error"]), (409, "refused"))
        await self.settings.update(refused_hashes=(), remote_url="")
        reply = await self.post({"link": LINK})
        self.assertEqual((reply.status, reply.body["error"]), (409, "no_program"))
        await self.settings.update(remote_url="http://192.168.1.20:8080")
        self.program.down = True
        reply = await self.post({"link": LINK})
        self.assertEqual((reply.status, reply.body["error"]), (502, "failed"))
        for body in (reply.body,):
            self.assertEqual(sorted(body), ["error", "message"])

    async def test_the_link_is_never_echoed_or_logged(self) -> None:
        with self.assertLogs("app", logging.DEBUG) as logs:
            logging.getLogger("app").info("start")
            ok = await self.post({"link": LINK})
            bad = await self.post({"link": LINK + " "})  # pasted with a trailing space: still the same link
        text = "\n".join(logs.output) + json.dumps([ok.body, bad.body])
        for secret in (PASSKEY, "tracker.example", HEX):
            self.assertNotIn(secret, text)
