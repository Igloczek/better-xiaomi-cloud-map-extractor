"""Dreame maps built the way the vacuums upload them, for the real `vacuum-map-parser-dreame`.

A map is an I-frame: a 27-byte header, one byte per pixel and a JSON object, zlib-compressed and
base64-encoded. The unencrypted models (p2008 and other `map_view` models) use urlsafe base64; the
encrypted ones AES-CBC encrypt the zlib stream first, with a key derived from the one that comes
with the map name and an IV that is fixed per model (`DreameMapDataParser.IVs`).
"""

from __future__ import annotations

import base64
import hashlib
import json
import struct
import zlib
from pathlib import Path
from typing import Any

from Crypto.Cipher import AES
from Crypto.Util.Padding import pad

FIXTURES = Path(__file__).parent / "fixtures" / "dreame"
# The shape of what an encrypted Dreame model serves from the cloud (upstream #450), rebuilt from a
# made-up map with a made-up key and an IV no model uses (see fixtures/dreame/README.md).
UNKNOWN_IV_ENCRYPTED_MAP = FIXTURES / "md1808_encrypted_map.b64.txt"
# dreame.vacuum.md1808's IV, from its Xiaomi Home plugin (`global.Const.AES_IV`). Written out here, not
# imported, so a typo in the integration's table fails the tests.
MD1808_IV = "OWJlY2QzZDM4MDc0"

I_FRAME = 73
PIXEL_SIZE = 50  # mm


def build_frame(
    map_id: int = 0,
    width: int = 2,
    height: int = 2,
    *,
    vacuum_position: tuple[int, int, int] = (0, 0, 0),
    left: int = 0,
    top: int = 0,
    pixels: bytes | None = None,
    additional_data: dict[str, Any] | None = None,
) -> bytes:
    """An I-frame of `width` x `height` pixels (empty by default); `map_id` makes a different map.

    `left` and `top` are the map coordinates (mm) of the first pixel; rows go up the y axis."""
    pixels = bytes(width * height) if pixels is None else pixels
    assert len(pixels) == width * height
    header = struct.pack(
        "<hhB3h3h5h",
        map_id, 0, I_FRAME,
        *vacuum_position,
        0, 0, 0,  # charger x, y, angle
        PIXEL_SIZE, width, height, left, top,
    )
    return header + pixels + json.dumps(additional_data or {}).encode()


def room_names(names: dict[int, str]) -> dict[str, Any]:
    """The rooms' names the way the map's JSON (`seg_inf`) carries them."""
    return {str(room): {"name": base64.b64encode(name.encode()).decode()} for room, name in names.items()}


def with_saved_map(saved_frame: bytes) -> dict[str, Any]:
    """The JSON of a frame that carries the saved map (`rism`), whose rooms and image the parser shows."""
    return {"ris": 2, "rism": plain_map(saved_frame).decode()}


def plain_map(frame: bytes) -> bytes:
    """Unencrypted upload: urlsafe base64 of the zlib stream."""
    return base64.urlsafe_b64encode(zlib.compress(frame))


def aes_key(map_key: str) -> bytes:
    return hashlib.sha256(map_key.encode()).hexdigest()[:32].encode()


def encrypted_map(frame: bytes, map_key: str, iv: str) -> bytes:
    """Encrypted upload: standard base64 of the AES-CBC encrypted zlib stream."""
    cipher = AES.new(aes_key(map_key), AES.MODE_CBC, iv=iv.encode())
    return base64.b64encode(cipher.encrypt(pad(zlib.compress(frame), AES.block_size)))


def object_name_history(*uploads: tuple[str, str], user_id: int = 1, device_id: str = "100000001") -> dict:
    """The cloud's answer to the history of property 23/3 (`/user/get_user_device_data`), newest first:
    one entry per map upload, `(slot, key)`."""
    return {"code": 0, "message": "ok", "result": [
        {"did": device_id, "key": "23.3", "type": "prop", "time": 1_700_000_000 - index,
         "value": json.dumps([f"{user_id}/{device_id}/{slot},{key}"])}
        for index, (slot, key) in enumerate(uploads)
    ]}
