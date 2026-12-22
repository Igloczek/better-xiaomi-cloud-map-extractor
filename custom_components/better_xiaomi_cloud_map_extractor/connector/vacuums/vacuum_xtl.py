from typing import Any, Self

from .base.model import VacuumConfig, VacuumApi
from .base.interim_file import BaseInterimFileVacuum
from .map_parser_xtl import XtlMapDataParser


class XtlCloudVacuum(BaseInterimFileVacuum):
    """Jonr P20 (`xtl.vacuum.xm2216`): the map is a plain JSON file, parsed by `map_parser_xtl`."""

    _xtl_map_data_parser: XtlMapDataParser

    def __init__(self: Self, vacuum_config: VacuumConfig) -> None:
        super().__init__(vacuum_config)
        self._xtl_map_data_parser = XtlMapDataParser(
            vacuum_config.palette,
            vacuum_config.sizes,
            vacuum_config.drawables,
            vacuum_config.image_config,
            vacuum_config.texts,
        )

    @staticmethod
    def vacuum_platform() -> VacuumApi:
        return VacuumApi.XTL

    @property
    def map_data_parser(self: Self) -> XtlMapDataParser:
        return self._xtl_map_data_parser

    def _parse_health_detail(self: Self) -> dict[str, Any]:
        # What the map left out: the path dropped silently, a marker outside the picture.
        parser = self._xtl_map_data_parser
        return {"path_status": parser.path_status, "off_map": ",".join(parser.off_map)}
