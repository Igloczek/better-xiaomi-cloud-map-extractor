from collections.abc import Callable
from typing import Any, Self
from urllib.parse import unquote_plus

from vacuum_map_parser_base.map_data import Point, Room
from vacuum_map_parser_roidmi.map_data_parser import RoidmiMapDataParser
from .room_labels import install_room_labels
from .base.model import VacuumConfig, VacuumApi
from .base.cloud_run_state import ROIDMI_RUN_STATES, CloudRunState
from .base.interim_file import BaseInterimFileVacuum
from .roidmi_render import UnassignedFloorImageParser


class _ViomiRoomNamesParser(RoidmiMapDataParser):
    """Viomi's maps in this format carry room names form-encoded ("Living+room", issue 222).

    Decoded here because `parse` draws the names on the picture before it returns.
    """

    @staticmethod
    def _parse_rooms(
        map_info: dict[str, Any],
        rooms_raw: dict[int, tuple[int, int, int, int]],
        points_converter: Callable[[int, int], Point],
    ) -> dict[int, Room]:
        rooms = RoidmiMapDataParser._parse_rooms(map_info, rooms_raw, points_converter)
        for room in rooms.values():
            if isinstance(room.name, str):
                room.name = unquote_plus(room.name)
        return rooms


class RoidmiCloudVacuum(BaseInterimFileVacuum):
    _roidmi_map_data_parser: RoidmiMapDataParser

    def __init__(self: Self, vacuum_config: VacuumConfig) -> None:
        super().__init__(vacuum_config)
        self._run_state = CloudRunState(
            self._client, self._server, self._device_id, ROIDMI_RUN_STATES.get(self.model), self._health)
        # Roidmi's own vacuums are not known to encode names, so a "+" of theirs stays.
        parser = _ViomiRoomNamesParser if self.model.startswith("viomi.vacuum.") else RoidmiMapDataParser
        self._roidmi_map_data_parser = parser(
            vacuum_config.palette,
            vacuum_config.sizes,
            vacuum_config.drawables,
            vacuum_config.image_config,
            vacuum_config.texts
        )
        install_room_labels(self._roidmi_map_data_parser, vacuum_config)
        self._roidmi_map_data_parser._image_parser = UnassignedFloorImageParser(
            vacuum_config.palette, vacuum_config.image_config)

    async def should_update_map(self: Self) -> bool | None:
        return await self._run_state.should_update_map()

    @staticmethod
    def vacuum_platform() -> VacuumApi:
        return VacuumApi.ROIDMI

    @property
    def map_data_parser(self: Self) -> RoidmiMapDataParser:
        return self._roidmi_map_data_parser
