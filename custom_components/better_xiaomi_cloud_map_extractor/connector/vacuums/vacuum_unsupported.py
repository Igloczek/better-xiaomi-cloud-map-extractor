"""The placeholder shown when no release reads the configured map format.

The connector draws it without asking Xiaomi Cloud anything (`placeholder_map`); the class stays the
registered platform for `VacuumApi.UNSUPPORTED`.
"""
from typing import Self, Any

from vacuum_map_parser_base.config.color import ColorsPalette
from vacuum_map_parser_base.config.drawable import Drawable
from vacuum_map_parser_base.config.image_config import ImageConfig
from vacuum_map_parser_base.config.size import Sizes
from vacuum_map_parser_base.config.text import Text
from vacuum_map_parser_base.map_data import MapData
from vacuum_map_parser_base.map_data_parser import MapDataParser

from .base.model import UnsupportedCause, VacuumConfig, VacuumApi
from .base.vacuum_v2 import BaseXiaomiCloudVacuumV2


class UnsupportedCloudVacuum(BaseXiaomiCloudVacuumV2):
    _unsupported_map_data_parser: MapDataParser

    def __init__(self: Self, vacuum_config: VacuumConfig) -> None:
        super().__init__(vacuum_config)
        self._unsupported_map_data_parser = UnsupportedMapDataParser(
            vacuum_config.palette,
            vacuum_config.sizes,
            vacuum_config.drawables,
            vacuum_config.image_config,
            vacuum_config.texts
        )

    @staticmethod
    def vacuum_platform() -> VacuumApi:
        return VacuumApi.UNSUPPORTED

    async def should_update_map(self: Self) -> bool | None:
        return False

    @property
    def map_data_parser(self: Self) -> MapDataParser:
        return self._unsupported_map_data_parser

    def _parse_health_detail(self: Self) -> dict[str, Any]:
        return {"unsupported_model": True}

    def decode_and_parse(self: Self, raw_map: bytes) -> MapData | None:
        return self._unsupported_map_data_parser.create_empty(
            placeholder_text(self.model, UnsupportedCause.UNSUPPORTED_MODEL)
        )


def placeholder_text(model: str, cause: UnsupportedCause) -> str:
    """Drawn into the image. Only a model no release reads says so; for the other causes Repairs has the
    fix. The stored format itself is never drawn."""
    if cause is UnsupportedCause.UNSUPPORTED_MODEL:
        return f"Vacuum\n{model}\nis not supported"
    return f"Map of\n{model}\nsee Repairs"


def placeholder_map(
    model: str,
    cause: UnsupportedCause,
    palette: ColorsPalette,
    sizes: Sizes,
    drawables: list[Drawable],
    image_config: ImageConfig,
    texts: list[Text],
) -> MapData:
    return UnsupportedMapDataParser(palette, sizes, drawables, image_config, texts).create_empty(
        placeholder_text(model, cause)
    )


class UnsupportedMapDataParser(MapDataParser):

    def parse(self, raw: bytes, *args: Any, **kwargs: Any) -> MapData:
        return MapData()

    def unpack_map(self, raw_encoded: bytes, *args: Any, **kwargs: Any) -> bytes:
        return b"NO_DATA"
