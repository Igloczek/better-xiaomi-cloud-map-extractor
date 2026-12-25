"""Synthetic Viomi maps in the shapes the Xiaomi cloud serves them.

No real map is used: `sectioned_map` builds the binary layout vacuum-map-parser-viomi reads (a
4x3 grid with one room and the charger), `grid_json_map` the layout newer firmware uploads
(upstream issue #746), modelled on the structure of a viomi.vacuum.v18 capture with invented data.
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


GRID_WIDTH, GRID_HEIGHT = 4, 3
# Bottom row first, as the vacuum stores it: outside, wall, room 1, room 2 / new area in the middle row.
GRID = bytes([127, 0, 0, 127, 0, 1, 2, 0, 127, 255, 2, 127])


def grid_json_meta() -> dict:
    """Positions are in millimetres and angles in milliradians; room names have "+" for spaces."""
    return {
        "width": GRID_WIDTH,
        "height": GRID_HEIGHT,
        "resolution": 0.05,
        "x_min": -0.1,
        "y_min": -0.05,
        "autoArea": [
            {"id": 1, "name": "Dining+room", "pos": [-25, 25]},
            {"id": 2, "name": "Office", "pos": [25, 25]},
        ],
        "area": [
            {"active": "forbid", "forbidType": "all", "vertexs": [[0, 0], [50, 0], [50, 50], [0, 50]]},
            {"active": "forbid", "forbidType": "mop", "vertexs": [[-50, 0], [0, 0], [0, 50], [-50, 50]]},
        ],
        "chargeHandlePos": [-50, 0],
        "chargeHandlePhi": 1571,
        "robotPos": [25, 0],
        "robotPhi": -3142,
    }


def grid_json_map(meta: dict | None = None, grid: bytes = GRID) -> bytes:
    """An uncompressed map in the newer layout: a 16-byte header, a raw grid, then JSON."""
    document = json.dumps(grid_json_meta() if meta is None else meta, indent=2).encode()
    return struct.pack("<I", len(grid)) + bytes(12) + grid + document


def as_zlib(raw: bytes) -> bytes:
    return zlib.compress(raw)


def as_gzip(raw: bytes) -> bytes:
    return gzip.compress(raw)
