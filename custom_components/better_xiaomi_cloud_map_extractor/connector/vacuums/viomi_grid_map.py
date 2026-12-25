"""The grid + JSON map layout of newer Viomi firmware (upstream #746).

vacuum-map-parser-viomi reads only the older "sectioned" binary layout. This one is a 16-byte
header (a little-endian uint32 grid length, then 12 zero bytes), the grid (one byte per cell, rows
from the lowest y upwards), then a JSON document with the grid's size and placement, the rooms,
restricted areas, charger and robot. Positions are millimetres and angles milliradians; the map
data is in metres, like the sectioned layout's.
"""

from __future__ import annotations

import json
import math
from collections.abc import Callable
from typing import Any
from urllib.parse import unquote_plus

from PIL import Image
from PIL.Image import Resampling
from vacuum_map_parser_base.config.color import ColorsPalette, SupportedColor
from vacuum_map_parser_base.config.drawable import Drawable
from vacuum_map_parser_base.config.image_config import ImageConfig
from vacuum_map_parser_base.config.size import Sizes
from vacuum_map_parser_base.config.text import Text
from vacuum_map_parser_base.image_generator import ImageGenerator
from vacuum_map_parser_base.map_data import Area, ImageData, MapData, Point, Room, Wall

HEADER_LENGTH = 16
_WALL = 0
_OUTSIDE = 127
_UNASSIGNED = 255  # floor that belongs to no room yet


def is_grid_json(decoded_map: bytes) -> bool:
    """Whether an inflated map has this layout."""
    if len(decoded_map) <= HEADER_LENGTH:
        return False
    json_start = HEADER_LENGTH + int.from_bytes(decoded_map[:4], "little")
    return (
        decoded_map[4:HEADER_LENGTH] == bytes(HEADER_LENGTH - 4)
        and json_start < len(decoded_map)
        and decoded_map[json_start:json_start + 1] == b"{"
    )


class ViomiGridMapParser:
    """Parser of the grid + JSON layout. Raises on a map it cannot read."""

    def __init__(
        self,
        palette: ColorsPalette,
        sizes: Sizes,
        drawables: list[Drawable],
        image_config: ImageConfig,
        texts: list[Text],
    ) -> None:
        self.palette = palette
        self.image_config = image_config
        self.image_generator = ImageGenerator(palette, sizes, drawables, image_config, texts)

    def parse(self, raw: bytes) -> MapData:
        grid_end = HEADER_LENGTH + int.from_bytes(raw[:4], "little")
        grid = raw[HEADER_LENGTH:grid_end]
        meta = json.loads(raw[grid_end:])
        width, height = int(meta["width"]), int(meta["height"])
        resolution = float(meta["resolution"])
        x_min, y_min = float(meta["x_min"]), float(meta["y_min"])
        if width <= 0 or height <= 0 or resolution <= 0 or len(grid) != width * height:
            raise ValueError("the grid does not match its size")

        def to_pixel(point: Point) -> Point:
            return Point((point.x - x_min) / resolution, (point.y - y_min) / resolution)

        map_data = MapData(0, 1)
        map_data.image = self._image(grid, width, height, to_pixel)
        map_data.rooms = self._rooms(grid, width, meta.get("autoArea", []), x_min, y_min, resolution)
        map_data.charger = self._position(meta, "chargeHandlePos", "chargeHandlePhi")
        map_data.vacuum_position = self._position(meta, "robotPos", "robotPhi")
        map_data.walls, map_data.no_go_areas, map_data.no_mopping_areas = self._restrictions(meta.get("area", []))
        self.image_generator.draw_map(map_data)

        if map_data.vacuum_position is not None:
            cell = to_pixel(map_data.vacuum_position)
            x, y = math.floor(cell.x), math.floor(cell.y)
            if 0 <= x < width and 0 <= y < height and grid[y * width + x] in map_data.rooms:
                map_data.vacuum_room = grid[y * width + x]
                map_data.vacuum_room_name = map_data.rooms[map_data.vacuum_room].name
        return map_data

    def _image(self, grid: bytes, width: int, height: int, to_pixel: Callable[[Point], Point]) -> ImageData:
        colors = {
            _OUTSIDE: self.palette.get_color(SupportedColor.MAP_OUTSIDE),
            _WALL: self.palette.get_color(SupportedColor.MAP_WALL_V2),
            _UNASSIGNED: self.palette.get_color(SupportedColor.SCAN),
        }
        for value in set(grid) - set(colors):
            colors[value] = self.palette.get_room_color(value)

        trim = self.image_config.trim
        left = int(trim.left * width / 100)
        right = width - int(trim.right * width / 100)
        bottom = int(trim.bottom * height / 100)
        top = height - int(trim.top * height / 100)
        if right <= left or top <= bottom:
            raise ValueError("nothing is left of the map after trimming")
        image = Image.new("RGBA", (right - left, top - bottom))
        pixels = image.load()
        assert pixels is not None
        for y in range(bottom, top):
            for x in range(left, right):
                pixels[x - left, top - 1 - y] = colors[grid[y * width + x]]
        scale = self.image_config.scale
        if scale != 1:
            size = (int(image.width * scale), int(image.height * scale))
            image = image.resize(size, resample=Resampling.NEAREST)
        return ImageData(width * height, 0, 0, height, width, self.image_config, image, to_pixel)

    @staticmethod
    def _rooms(
        grid: bytes, width: int, areas: list[dict[str, Any]], x_min: float, y_min: float, resolution: float
    ) -> dict[int, Room]:
        """A room's outline is the box around its cells; its name and label position come from the JSON."""
        boxes: dict[int, tuple[int, int, int, int]] = {}
        for index, value in enumerate(grid):
            if value in (_WALL, _OUTSIDE, _UNASSIGNED):
                continue
            y, x = divmod(index, width)
            x0, y0, x1, y1 = boxes.get(value, (x, y, x, y))
            boxes[value] = (min(x0, x), min(y0, y), max(x1, x), max(y1, y))

        named = {int(area["id"]): area for area in areas}
        rooms = {}
        for number, (x0, y0, x1, y1) in sorted(boxes.items()):
            area = named.get(number, {})
            name, position = area.get("name"), area.get("pos")
            rooms[number] = Room(
                x_min + x0 * resolution,
                y_min + y0 * resolution,
                x_min + (x1 + 1) * resolution,
                y_min + (y1 + 1) * resolution,
                number,
                unquote_plus(name) if name else None,
                position[0] / 1000 if position else None,
                position[1] / 1000 if position else None,
            )
        return rooms

    @staticmethod
    def _position(meta: dict[str, Any], position_key: str, angle_key: str) -> Point | None:
        position = meta.get(position_key)
        if not position:
            return None
        angle = meta.get(angle_key)
        return Point(
            position[0] / 1000, position[1] / 1000, None if angle is None else math.degrees(angle / 1000)
        )

    @staticmethod
    def _restrictions(areas: list[dict[str, Any]]) -> tuple[list[Wall], list[Area], list[Area]]:
        walls: list[Wall] = []
        no_go: list[Area] = []
        no_mopping: list[Area] = []
        for area in areas:
            if area.get("active") != "forbid":
                continue
            points = [value / 1000 for vertex in area["vertexs"] for value in vertex]
            if len(points) == 4:
                walls.append(Wall(*points))
            elif len(points) == 8:
                (no_mopping if area.get("forbidType") == "mop" else no_go).append(Area(*points))
        return walls, no_go, no_mopping
