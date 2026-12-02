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
P_FRAME = 80


def build_frame(
    map_id: int = 0,
    width: int = 2,
    height: int = 2,
    *,
    frame_id: int = 0,
    frame_type: int = I_FRAME,
    vacuum_position: tuple[int, int, int] = (0, 0, 0),
    charger_position: tuple[int, int, int] = (0, 0, 0),
) -> bytes:
    """A Dreame frame (I-frame by default); `map_id` makes a different map."""
    header = struct.pack(
        "<hhB3h3h5h",
        map_id, frame_id, frame_type,
        *vacuum_position,
        *charger_position,
        50, width, height, 0, 0,  # pixel size, width, height, left, top
    )
    if frame_type == P_FRAME:
        return header + json.dumps({}).encode()
    return header + bytes(width * height) + json.dumps({}).encode()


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
