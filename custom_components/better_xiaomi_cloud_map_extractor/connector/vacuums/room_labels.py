"""Room labels for the standard map parsers and fitted Ijai maps."""

from __future__ import annotations

import logging
from functools import cache, cached_property
from io import BytesIO
from pathlib import Path
from unicodedata import normalize

from PIL import ImageDraw, ImageFont
from vacuum_map_parser_base.config.color import Color, SupportedColor
from vacuum_map_parser_base.image_generator import ImageGenerator
from vacuum_map_parser_base.map_data import ImageData, MapData
from vacuum_map_parser_base.map_data_parser import MapDataParser

from .base.model import VacuumConfig

_LOGGER = logging.getLogger(__name__)
_FONT = Path(__file__).with_name("fonts") / "better_xiaomi_room_names.ttf"


@cache
def _font_bytes() -> bytes:
    # A filename passed to Pillow can silently resolve to a system font.
    return _FONT.read_bytes()


@cache
def _warn_font_unavailable() -> None:
    _LOGGER.warning("Room label font unavailable, using Pillow's default font")


def install_room_labels(parser: MapDataParser, config: VacuumConfig, zoom: float = 1) -> None:
    parser._image_generator = RoomLabelGenerator(config, zoom)


class RoomLabelGenerator(ImageGenerator):
    def __init__(self, config: VacuumConfig, zoom: float) -> None:
        super().__init__(config.palette, config.sizes, config.drawables, config.image_config, config.texts)
        self._health = config.health
        self._size = 10 * zoom

    @cached_property
    def _fallback(self) -> ImageFont.FreeTypeFont | None:
        try:
            font = ImageFont.truetype(BytesIO(_font_bytes()), self._size)
        except (OSError, ImportError):
            _font_bytes.cache_clear()
            _warn_font_unavailable()
            if self._health is not None:
                self._health.record("room_labels", "degraded", "font_unavailable")
            return None
        if self._health is not None:
            self._health.record("room_labels", "ok", "ok")
        return font

    @cached_property
    def _default(self) -> ImageFont.FreeTypeFont | ImageFont.ImageFont | None:
        return None if self._size == 10 else ImageFont.load_default(size=self._size)

    def _draw_room_names(self, map_data: MapData) -> None:
        if map_data.rooms is None or map_data.image is None:
            return
        color = self._get_color(SupportedColor.ROOM_NAMES)
        for room in map_data.rooms.values():
            point = room.point()
            if point is not None and room.name is not None:
                position = point.to_img(map_data.image.dimensions)
                self._draw_name(map_data.image, room.name, position.x, position.y, color)

    def _draw_name(self, image: ImageData, text: str, x: float, y: float, color: Color) -> None:
        font = self._default if text.isascii() else self._fallback or self._default
        text = normalize("NFC", text)

        def draw_func(draw: ImageDraw.ImageDraw) -> None:
            left, top, right, bottom = draw.textbbox((0, 0), text, font)
            draw.text((x - (right - left) / 2, y - (bottom - top) / 2), text, font=font, fill=color)

        ImageGenerator._draw_on_new_layer(image, draw_func, ImageGenerator._use_transparency(color))
