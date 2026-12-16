"""`/v1/phone-app/…`: the phone app this PC hands out (app/services/phone_app.py; contract
docs/companion/2026-12-13-phone-app-from-pc-contract.md). For any paired phone, with or without a
library; hello says `app_from_pc` (the version code) while there is one. Logs: the device's id and
the version code."""

from __future__ import annotations

import asyncio
import logging

from app.i18n import N_, t
from app.services.phone.server import (
    AnyReply,
    Reply,
    Request,
    Route,
    error_reply,
    file_range,
)
from app.services.phone_app import PhoneApp

log = logging.getLogger(__name__)

APK_TYPE = "application/vnd.android.package-archive"
GONE_TEXT = N_("This AirGrabber has no phone app to hand out just now, so try again later.")


def _none() -> Reply:
    return error_reply(404, "not_found", t(GONE_TEXT))


class PhoneAppRoutes:
    def __init__(self, app: PhoneApp) -> None:
        self._app = app

    def routes(self) -> dict[tuple[str, str], Route]:
        return {
            ("GET", "/v1/phone-app/version.json"): self._version,
            ("GET", "/v1/phone-app/app.apk"): self._file,
        }

    async def _version(self, request: Request) -> Reply:
        offer = await self._app.refresh()
        if offer is None:
            return _none()
        return Reply(
            200,
            {
                "versionCode": offer.version_code,
                "versionName": offer.version_name,
                "sha256": offer.sha256,
            },
        )

    async def _file(self, request: Request) -> AnyReply:
        offer = await self._app.refresh()
        if offer is None:
            return _none()
        try:
            reply = await asyncio.to_thread(file_range, offer.path, APK_TYPE, request.headers)
        except OSError:  # replaced under our feet
            return _none()
        if reply is None:
            return error_reply(416, "bad_request", t(GONE_TEXT))
        device = request.phone.id if request.phone is not None else "?"
        log.info("Phone app %d sent to device %s", offer.version_code, device)
        return reply
