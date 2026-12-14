"""Synthetic Viomi maps in the shapes the Xiaomi cloud serves them.

No real map is used: `sectioned_map` builds the binary layout vacuum-map-parser-viomi reads (a
4x3 grid with one room and the charger), `grid_json_map` the layout newer firmware uploads, as
described on upstream issue #746 (no raw capture of it exists).
"""

from __future__ import annotations

import gzip
import json
import struct
import zlib

FEATURE_IMAGE = 0x00000002
FEATURE_CHARGE_STATION = 0x00000008
MAP_ID = 0x1234
ROOM = 10  # ViomiImageParser.MAP_ROOM_MIN
WIDTH, HEIGHT = 4, 3


def sectioned_map() -> bytes:
    """An uncompressed map in the sectioned binary layout: image section, then the charger."""
    pixels = bytes([0xFF] * WIDTH + [0xFF, ROOM, ROOM, 0xFF] + [0xFF] * WIDTH)
    image = struct.pack("<I", MAP_ID) + bytes(8) + struct.pack("<II", HEIGHT, WIDTH) + bytes(20) + pixels
    charger = struct.pack("<Ifff", MAP_ID, 0.0, 0.0, 0.0)
    return struct.pack("<I", FEATURE_IMAGE | FEATURE_CHARGE_STATION) + image + charger


def grid_json_map() -> bytes:
    """An uncompressed map in the newer layout: a 16-byte header, a raw grid, then JSON."""
    grid = bytes([127, 255, 1, 255, 127, 0])
    meta = {"width": 3, "height": 2, "resolution": 0.05, "x_min": 0.0, "y_min": 0.0, "autoArea": []}
    return struct.pack("<I", len(grid)) + bytes(12) + grid + json.dumps(meta, indent=2).encode()


def as_zlib(raw: bytes) -> bytes:
    return zlib.compress(raw)


def as_gzip(raw: bytes) -> bytes:
    return gzip.compress(raw)
