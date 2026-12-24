"""vacuum-map-parser-dreame, plus the room the vacuum is in (#204).

The parser reads the rooms and the vacuum position but never fills `MapData.vacuum_room` and
`vacuum_room_name`, as the parsers of the other vendors do.
"""

from __future__ import annotations

import json
import struct
from collections.abc import Callable
from typing import Any, Final, Literal, NamedTuple, Self

from vacuum_map_parser_base.map_data import MapData, Point, Room
from vacuum_map_parser_dreame.map_data_parser import DreameMapDataParser, FrameType

# How the room was looked up, recorded in the `map_parse` health detail (public API: name causes, never
# rename a value). `saved_map_format`: a saved map on its own, which the parser reads in the wrong format.
type VacuumRoomLookup = Literal[
    "found", "found_nearby", "saved_map_format", "no_rooms", "position_unknown", "no_room_nearby", "room_not_listed",
]

# How far (mm) from its centre the vacuum reaches: about the radius of these round vacuums.
_VACUUM_RADIUS: Final = 175
# The coordinate or angle of a vacuum that does not know its position.
_UNKNOWN: Final = 32767
_NO_ROOM: Final = 0
# The frame type and, after the vacuum and charger positions, the grid in a frame's little-endian header:
# pixel size (mm), width, height, left and top (mm).
_HEADER: Final = struct.Struct("<4xB12x5h")
# A saved map's pixel: the room id, a carpet flag and a wall flag.
_SAVED_ROOM_ID: Final = 0x3F
_SAVED_CARPET: Final = 0x40
_SAVED_WALL: Final = 0x80


class _Frame(NamedTuple):
    pixel_size: int
    width: int
    height: int
    left: int  # of the first pixel, in pixels
    top: int
    pixels: bytes
    data: dict[str, Any]


def _is_i_frame(raw: bytes) -> bool:
    """Whether the parser reads this frame."""
    return len(raw) >= _HEADER.size and _HEADER.unpack_from(raw)[0] == FrameType.I_FRAME


def _read_frame(raw: bytes) -> _Frame:
    _, size, width, height, left, top = _HEADER.unpack_from(raw)
    end = _HEADER.size + width * height
    # The origin is rounded as the parser rounds it for the image and the rooms.
    return _Frame(
        size, width, height, round(left / size), round(top / size), raw[_HEADER.size:end], json.loads(raw[end:])
    )


def _live_room(pixel: int) -> int:
    room = pixel >> 2
    return room if room < 62 else _NO_ROOM


def _saved_room(pixel: int) -> int:
    return _NO_ROOM if pixel & _SAVED_WALL else pixel & _SAVED_ROOM_ID


def _is_saved_map(data: dict[str, Any]) -> bool:
    """Whether the frame is a saved map on its own, as Tasshack/dreame-vacuum tells them apart."""
    return "ris" not in data and not any(data.get(key) for key in ("fsm", "rpur", "iscleanlog"))


def _room_at(position: Point, frame: _Frame, room_of: Callable[[int], int]) -> tuple[int, bool]:
    """The room of the pixel under the vacuum's centre, or of the nearest one the vacuum covers: in a
    doorway or on its dock the centre can be over a wall or an unmapped pixel. And whether it is the
    pixel under the centre."""
    size = frame.pixel_size
    vacuum_x, vacuum_y = position.x - frame.left * size, position.y - frame.top * size  # mm on the grid
    center_x, center_y = int(vacuum_x // size), int(vacuum_y // size)
    reach = _VACUUM_RADIUS // size + 1
    nearest, nearest_room = float(_VACUUM_RADIUS**2), _NO_ROOM
    for y in range(max(center_y - reach, 0), min(center_y + reach + 1, frame.height)):
        for x in range(max(center_x - reach, 0), min(center_x + reach + 1, frame.width)):
            room = room_of(frame.pixels[y * frame.width + x])
            if room == _NO_ROOM:
                continue
            if (x, y) == (center_x, center_y):
                return room, True
            distance = ((x + 0.5) * size - vacuum_x) ** 2 + ((y + 0.5) * size - vacuum_y) ** 2
            if distance <= nearest:
                nearest, nearest_room = distance, room
    return nearest_room, False


class DreameRoomMapDataParser(DreameMapDataParser):
    # How the last parsed map's room was found, for diagnostics.
    vacuum_room_lookup: VacuumRoomLookup | None = None

    def parse(self: Self, raw: bytes, *args: Any, **kwargs: Any) -> MapData:
        self.vacuum_room_lookup = None
        map_data = super().parse(raw, *args, **kwargs)
        if map_data.image is None:
            return map_data  # a frame cut short, reported as an empty image
        self.vacuum_room_lookup, room = self._look_up_room(raw, map_data)
        if room is not None:
            map_data.vacuum_room = room.number
            map_data.vacuum_room_name = room.name
        return map_data

    def _look_up_room(self: Self, raw: bytes, map_data: MapData) -> tuple[VacuumRoomLookup, Room | None]:
        frame = _read_frame(raw)
        # First: such a map can also come out without rooms, which would hide why.
        if _is_saved_map(frame.data):
            return "saved_map_format", None
        if not map_data.rooms:
            return "no_rooms", None
        position = map_data.vacuum_position
        if position is None or frame.data.get("nr") or _UNKNOWN in (position.x, position.y, position.a):
            return "position_unknown", None
        room_of = _live_room
        if frame.data.get("rism") and frame.data.get("ris") == 2:
            # The parser takes the rooms from the saved map inside the frame when it can read it. That map
            # has its own origin and pixel format; the vacuum position is in the same coordinates.
            saved = self.unpack_map(frame.data["rism"].encode())
            if _is_i_frame(saved):
                frame, room_of = _read_frame(saved), _saved_room
        room_id, under_center = _room_at(position, frame, room_of)
        if room_id == _NO_ROOM:
            return "no_room_nearby", None
        # The parser keeps the carpet flag in the id, so a room that is all carpet is listed only with it.
        room = map_data.rooms.get(room_id) or map_data.rooms.get(room_id | _SAVED_CARPET)
        if room is None:
            return "room_not_listed", None
        return ("found" if under_center else "found_nearby"), room
