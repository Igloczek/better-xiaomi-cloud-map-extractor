"""Xiaomi-format (MIoT, Shunzao family) maps as the vacuums upload them.

The cloud object is `{"version": 2, "data": base64(AES-CBC(zlib(map JSON)))}`; test_vacuum_xiaomi.py
describes the key. `encrypt_xiaomi_map` implements that recipe on its own, so the tests do not share
the code under test. `tests/fixtures/xiaomi/map.json` is a synthetic map, not taken from any device.
"""

from __future__ import annotations

import base64
import hashlib
import json
import zlib
from pathlib import Path

from Crypto.Cipher import AES
from Crypto.Util.Padding import pad


MAP_JSON = (Path(__file__).parent / "fixtures" / "xiaomi" / "map.json").read_text()


DEVICE_ID = "123456789"


USER_ID = 2


IV = b"ABCDEF1234123412"


def app_key(model: str, device_id: str) -> bytes:
    model_key = model[-16:].encode()
    wrapped = AES.new(model_key, AES.MODE_CBC, IV).encrypt(pad(model_key + device_id.encode(), 16))
    return hashlib.md5(wrapped).digest()


def encrypt_xiaomi_map_raw(map_json: str, model: str, device_id: str) -> bytes:
    """Raw AES-CBC ciphertext of zlib(map_json), without the `{"data": ...}` JSON envelope."""
    cipher = AES.new(app_key(model, device_id), AES.MODE_CBC, IV)
    return cipher.encrypt(pad(zlib.compress(map_json.encode()), 16))


def encrypt_xiaomi_map(map_json: str, model: str, device_id: str) -> bytes:
    """Build the cloud object the vacuum uploads, as the Xiaomi Home app reads it."""
    data = encrypt_xiaomi_map_raw(map_json, model, device_id)
    return json.dumps({"version": 2, "data": base64.b64encode(data).decode()}).encode()


FIXTURES = Path(__file__).parent / "fixtures" / "xiaomi"


def fixture_map(name: str) -> str:
    return (FIXTURES / name).read_text()
