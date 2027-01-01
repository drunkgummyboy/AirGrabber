"""The few messages of Google's Android TV Remote service (version 2), encoded by hand.

Two small protocols run over TLS, each message a protobuf behind a length (a varint):

- the pairing ("polo", port 6467): `OuterMessage` of Android's google-tv-pairing-protocol, to make the TV show a code
  of six signs (0-9, A-F) and to answer with the secret that proves the code was read from its screen;
- the remote (port 6466): `RemoteMessage`, to be let in (configure, set active, start, the ping the TV asks for)
  and, here, to say which app link to open (and the one key that wakes a TV that is off).

Only what is needed is written, and nothing else can be: there is no function in this module that makes a message
for another key, volume, text, voice or app. A message from the TV that isn't read is skipped.

Where the field numbers come from: Android's `polo.proto` (Apache-2.0) and the community's `remotemessage.proto` as the
androidtvremote2 package (Apache-2.0, github.com/tronikos/androidtvremote2) publishes them. No code of that package is
used here; the encoding below is protobuf's own, written for these few messages.

Stdlib only. Nothing here is ever logged: a message may hold a code, a secret or an app link.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass

MAX_MESSAGE = 1024 * 1024  # a message the TV sends is small; a bigger length is a broken stream

# polo.proto
POLO_VERSION = 2
STATUS_OK = 200
_ENCODING_HEX = 3
SYMBOLS = 6  # the code's length
_ROLE_INPUT = 1
SERVICE_NAME = "atvremote"

# remotemessage.proto: RemoteMessage's fields
_CONFIGURE, _SET_ACTIVE, _ERROR, _PING_REQUEST, _PING_RESPONSE, _KEY_INJECT = 1, 2, 3, 8, 9, 10
_START, _APP_LINK = 40, 90

# What the remote service says it can do (RemoteConfigure.code1), and what we say we can.
FEATURE_PING = 1
FEATURE_KEY = 2
FEATURE_POWER = 32
FEATURE_VOLUME = 64
FEATURE_APP_LINK = 512
# The set the proven clients announce (the TV only answers the same set it knows); what is *sent* is only what this
# module has a function for.
OUR_FEATURES = FEATURE_PING | FEATURE_KEY | FEATURE_POWER | FEATURE_VOLUME | FEATURE_APP_LINK

KEYCODE_WAKEUP = 224  # wakes a TV that is off, and never switches one off (KEYCODE_POWER can)
_DIRECTION_SHORT = 3


class WireError(Exception):
    """Bytes that are not a message (cut off, or a length that can't be)."""


# -- protobuf's own encoding ---------------------------------------------------------------------------


def varint(number: int) -> bytes:
    if number < 0:
        number += 1 << 64  # a negative int32 is its 64-bit two's complement
    out = bytearray()
    while True:
        low = number & 0x7F
        number >>= 7
        if number:
            out.append(low | 0x80)
        else:
            out.append(low)
            return bytes(out)


def read_varint(data: bytes | bytearray, position: int) -> tuple[int, int]:
    """The varint at `position` and where it ends. WireError when it is cut off or longer than 10 bytes."""
    value = 0
    shift = 0
    while True:
        if position >= len(data) or shift > 63:
            raise WireError
        byte = data[position]
        position += 1
        value |= (byte & 0x7F) << shift
        if not byte & 0x80:
            return value, position
        shift += 7


def _number(field: int, value: int) -> bytes:
    return varint(field << 3) + varint(value)


def _bytes(field: int, payload: bytes) -> bytes:
    return varint(field << 3 | 2) + varint(len(payload)) + payload


def _text(field: int, text: str) -> bytes:
    return _bytes(field, text.encode())


def parse(data: bytes) -> dict[int, list[int | bytes]]:
    """A message's fields by number, each as the values it holds (a varint as an int, anything delimited as bytes).
    Fixed-width fields are read past; WireError for anything that doesn't fit."""
    fields: dict[int, list[int | bytes]] = {}
    position = 0
    while position < len(data):
        tag, position = read_varint(data, position)
        number, kind = tag >> 3, tag & 7
        value: int | bytes
        if kind == 0:
            value, position = read_varint(data, position)
        elif kind == 2:
            length, position = read_varint(data, position)
            if position + length > len(data):
                raise WireError
            value = data[position : position + length]
            position += length
        elif kind in (1, 5):
            width = 8 if kind == 1 else 4
            if position + width > len(data):
                raise WireError
            position += width
            continue
        else:
            raise WireError
        fields.setdefault(number, []).append(value)
    return fields


def frame(message: bytes) -> bytes:
    """A message as it goes over the stream: its length first."""
    return varint(len(message)) + message


async def read_message(reader: asyncio.StreamReader) -> bytes:
    """The next message of the stream. asyncio.IncompleteReadError when it ends; WireError for a length that can't be."""
    length = 0
    shift = 0
    while True:
        byte = (await reader.readexactly(1))[0]
        length |= (byte & 0x7F) << shift
        if not byte & 0x80:
            break
        shift += 7
        if shift > 35:
            raise WireError
    if length > MAX_MESSAGE:
        raise WireError
    return await reader.readexactly(length)


def _first_number(fields: dict[int, list[int | bytes]], field: int) -> int | None:
    values = fields.get(field)
    return values[0] if values and isinstance(values[0], int) else None


# -- the pairing -----------------------------------------------------------------------------------------


def _outer(field: int, payload: bytes) -> bytes:
    """An OuterMessage (protocol version 2, status OK) holding one of its parts."""
    return _number(1, POLO_VERSION) + _number(2, STATUS_OK) + _bytes(field, payload)


def pairing_request(client_name: str) -> bytes:
    """Ask the TV to start pairing (OuterMessage.pairing_request, 10): our name shows on the TV."""
    return _outer(10, _text(1, SERVICE_NAME) + _text(2, client_name))


def pairing_options() -> bytes:
    """What we can do (OuterMessage.options, 20): read a hexadecimal code of six signs, as the input."""
    encoding = _number(1, _ENCODING_HEX) + _number(2, SYMBOLS)
    return _outer(20, _bytes(1, encoding) + _number(3, _ROLE_INPUT))


def pairing_configuration() -> bytes:
    """What we chose (OuterMessage.configuration, 30)."""
    encoding = _number(1, _ENCODING_HEX) + _number(2, SYMBOLS)
    return _outer(30, _bytes(1, encoding) + _number(2, _ROLE_INPUT))


def pairing_secret(secret: bytes) -> bytes:
    """The proof the code was read (OuterMessage.secret, 40)."""
    return _outer(40, _bytes(1, secret))


@dataclass(frozen=True, slots=True)
class PoloIn:
    status: int
    kind: str  # "request_ack" | "options" | "configuration_ack" | "secret_ack" | "other"


_POLO_KINDS = {11: "request_ack", 20: "options", 31: "configuration_ack", 41: "secret_ack"}


def read_pairing(data: bytes) -> PoloIn:
    """What the TV said while pairing: its status and which step it answered."""
    fields = parse(data)
    status = _first_number(fields, 2) or 0
    kind = next((name for field, name in _POLO_KINDS.items() if field in fields), "other")
    return PoloIn(status, kind)


# -- the remote ------------------------------------------------------------------------------------------


def remote_configure(features: int) -> bytes:
    """Our answer to the TV's configure: the features both sides have, and who we are (RemoteMessage.remote_configure)."""
    device = _number(3, 1) + _text(4, "1") + _text(5, SERVICE_NAME) + _text(6, "1.0.0")
    return _bytes(_CONFIGURE, _number(1, features) + _bytes(2, device))


def remote_set_active(features: int) -> bytes:
    return _bytes(_SET_ACTIVE, _number(1, features))


def ping_response(value: int) -> bytes:
    return _bytes(_PING_RESPONSE, _number(1, value))


def wake_key() -> bytes:
    """One short KEYCODE_WAKEUP: the only key this module can send."""
    return _bytes(_KEY_INJECT, _number(1, KEYCODE_WAKEUP) + _number(2, _DIRECTION_SHORT))


def launch_app_link(link: str) -> bytes:
    """Open an app link on the TV (RemoteMessage.remote_app_link_launch_request): the one thing it is linked for."""
    return _bytes(_APP_LINK, _text(1, link))


@dataclass(frozen=True, slots=True)
class RemoteIn:
    kind: str  # "configure" | "set_active" | "start" | "ping" | "error" | "other"
    number: int = 0  # configure: the TV's features; ping: the number to answer with
    started: bool = False  # start: the TV is on


def read_remote(data: bytes) -> RemoteIn:
    """What the TV said on the remote connection."""
    fields = parse(data)
    if _CONFIGURE in fields:
        inner = fields[_CONFIGURE][0]
        return RemoteIn("configure", (_first_number(parse(inner), 1) or 0) if isinstance(inner, bytes) else 0)
    if _SET_ACTIVE in fields:
        return RemoteIn("set_active")
    if _START in fields:
        inner = fields[_START][0]
        return RemoteIn("start", started=bool(_first_number(parse(inner), 1)) if isinstance(inner, bytes) else False)
    if _PING_REQUEST in fields:
        inner = fields[_PING_REQUEST][0]
        return RemoteIn("ping", (_first_number(parse(inner), 1) or 0) if isinstance(inner, bytes) else 0)
    if _ERROR in fields:
        return RemoteIn("error")
    return RemoteIn("other")
