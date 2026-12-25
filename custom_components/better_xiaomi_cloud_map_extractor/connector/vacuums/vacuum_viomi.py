import logging
import zlib
from typing import Any, Self

from vacuum_map_parser_base.map_data import MapData
from vacuum_map_parser_viomi.map_data_parser import ViomiMapDataParser

from ..utils.exceptions import FailedMapParseException
from .base.model import VacuumConfig, VacuumApi
from .base.cloud_run_state import VIOMI_RUN_STATES, CloudRunState
from .base.interim_file import BaseInterimFileVacuum
from .viomi_grid_map import ViomiGridMapParser, is_grid_json

_LOGGER = logging.getLogger(__name__)

_GZIP_MAGIC = b"\x1f\x8b"
# zlib.decompress with this window size reads a zlib or a gzip stream (header auto-detection).
_ZLIB_OR_GZIP = zlib.MAX_WBITS | 32


def _compression(raw_map: bytes) -> str:
    return "gzip" if raw_map.startswith(_GZIP_MAGIC) else "zlib"


def _layout(decoded_map: bytes) -> str:
    """The map layout: "grid_json" (newer firmware) or the parser's "sectioned" binary one."""
    return "grid_json" if is_grid_json(decoded_map) else "sectioned"


class ViomiCloudVacuum(BaseInterimFileVacuum):
    _viomi_map_data_parser: ViomiMapDataParser
    _grid_map_parser: ViomiGridMapParser
    _compression: str | None

    def __init__(self: Self, vacuum_config: VacuumConfig) -> None:
        super().__init__(vacuum_config)
        self._run_state = CloudRunState(
            self._client, self._server, self._device_id, VIOMI_RUN_STATES.get(self.model), self._health)
        self._viomi_map_data_parser = ViomiMapDataParser(
            vacuum_config.palette,
            vacuum_config.sizes,
            vacuum_config.drawables,
            vacuum_config.image_config,
            vacuum_config.texts
        )
        self._grid_map_parser = ViomiGridMapParser(
            vacuum_config.palette,
            vacuum_config.sizes,
            vacuum_config.drawables,
            vacuum_config.image_config,
            vacuum_config.texts
        )
        self._compression = None

    async def should_update_map(self: Self) -> bool | None:
        return await self._run_state.should_update_map()

    @staticmethod
    def vacuum_platform() -> VacuumApi:
        return VacuumApi.VIOMI

    @property
    def map_data_parser(self: Self) -> ViomiMapDataParser:
        return self._viomi_map_data_parser

    def _parse_health_detail(self: Self) -> dict[str, Any]:
        return {"compression": self._compression}

    def decode_and_parse(self: Self, raw_map: bytes) -> MapData:
        # The parser's unpack_map reads zlib only; the cloud serves some maps gzip-compressed
        # (upstream issue 746), so the map is inflated here and handed to its parse.
        self._compression = _compression(raw_map)
        try:
            decoded_map = zlib.decompress(raw_map, _ZLIB_OR_GZIP)
        except zlib.error as err:
            self._record_health(
                "map_parse", "failed", "unpack_failed",
                {"compression": self._compression, "error_type": type(err).__name__},
            )
            _LOGGER.debug("Failed to unpack the %s map (%s)", self.model, type(err).__name__)
            raise FailedMapParseException() from err
        layout = _layout(decoded_map)
        parser = self._grid_map_parser if layout == "grid_json" else self.map_data_parser
        try:
            return parser.parse(decoded_map)
        except Exception as err:  # whatever the parser hits is a map it could not read
            self._record_health(
                "map_parse", "failed", "parse_failed",
                {"compression": self._compression, "layout": layout, "error_type": type(err).__name__},
            )
            _LOGGER.debug("Failed to parse the %s map (%s layout, %s)", self.model, layout, type(err).__name__)
            raise FailedMapParseException() from err
