"""Draws floor that belongs to no room in Roidmi maps.

vacuum-map-parser-roidmi draws it in the Unknown colour, black by default, which it also uses for
values it does not recognise (#223).
"""

from typing import Self

from PIL import Image
from PIL.Image import Image as ImageType
from PIL.Image import Resampling, Transpose
from vacuum_map_parser_base.config.color import Color, ColorsPalette, SupportedColor
from vacuum_map_parser_base.config.image_config import ImageConfig
from vacuum_map_parser_roidmi.image_parser import RoidmiImageParser

# What entries store unless the user picked another colour; not the parser's current default, which
# a newer version may change under them.
_UNCHANGED_UNKNOWN = (0, 0, 0, 255)


def unassigned_floor_color(palette: ColorsPalette) -> Color:
    """Scan, unless the user changed Unknown, which used to be the only way to recolour this floor."""
    unknown = palette.get_color(SupportedColor.UNKNOWN)
    rgba = unknown if len(unknown) == 4 else (*unknown, 255)
    return palette.get_color(SupportedColor.SCAN) if rgba == _UNCHANGED_UNKNOWN else unknown


class UnassignedFloorImageParser(RoidmiImageParser):
    def __init__(self: Self, palette: ColorsPalette, image_config: ImageConfig) -> None:
        super().__init__(palette, image_config)
        self._floor_color = unassigned_floor_color(palette)
        self._trim = image_config.trim

    def parse(
        self: Self, raw_data: bytes, width: int, height: int, room_numbers: list[int]
    ) -> tuple[ImageType | None, dict[int, tuple[int, int, int, int]]]:
        image, rooms = super().parse(raw_data, width, height, room_numbers)
        if image is not None:
            image.paste(self._floor_color, mask=self._floor_mask(raw_data, width, height, image.size))
        return image, rooms

    def _floor_mask(self: Self, raw_data: bytes, width: int, height: int, size: tuple[int, int]) -> ImageType:
        """The floor cells, trimmed, flipped and scaled as the parser does it."""
        trim = self._trim
        left, right = int(trim.left * width / 100), width - int(trim.right * width / 100)
        bottom, top = int(trim.bottom * height / 100), height - int(trim.top * height / 100)
        rows = Image.frombytes("L", (width, top - bottom), raw_data[width * bottom:width * top])
        floor = rows.crop((left, 0, right, top - bottom)).point(
            lambda value: 255 if value == RoidmiImageParser.MAP_UNKNOWN else 0
        )
        return floor.transpose(Transpose.FLIP_TOP_BOTTOM).resize(size, resample=Resampling.NEAREST)
