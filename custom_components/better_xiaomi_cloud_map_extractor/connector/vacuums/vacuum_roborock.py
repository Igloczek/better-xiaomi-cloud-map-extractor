import logging
from collections.abc import Hashable
from typing import Self

from miio import RoborockVacuum

from vacuum_map_parser_roborock.map_data_parser import RoborockMapDataParser
from .room_labels import install_room_labels
from .base.lan import call_lan
from .base.model import VacuumConfig, VacuumApi
from .base.vacuum_base import BaseXiaomiCloudVacuum
from ..utils.exceptions import InvalidDeviceTokenException, VacuumUnreachableException
from ..utils.dict_operations import path_extractor
from ..utils.exceptions import MapNameLookupFailedException, VacuumRefusedCommandException

_LOGGER = logging.getLogger(__name__)

MISSING_MAP_VALUE = "retry"
# `get_status` states in which the vacuum moves.
MOVING_STATES = frozenset({
    1,  # Starting
    4,  # Remote control active
    5,  # Cleaning
    6,  # Returning home
    7,  # Manual mode
    11,  # Spot cleaning
    15,  # Docking
    16,  # Going to target
    17,  # Zoned cleaning
    18,  # Segment cleaning
    26,  # Going to wash the mop
})


async def roborock_answers(host: str, token: str) -> bool:
    """Whether the Roborock at `host` answers a status read with `token`: the config flow's check.

    Raises what `call_lan` raises when it doesn't.
    """
    return await call_lan(RoborockVacuum(host, token).status) is not None


class RoborockCloudVacuum(BaseXiaomiCloudVacuum):
    has_map_signal = True
    map_needs_lan = True
    missing_map_names = frozenset({MISSING_MAP_VALUE})
    _roborock_map_data_parser: RoborockMapDataParser
    _vacuum: RoborockVacuum

    def __init__(self: Self, vacuum_config: VacuumConfig) -> None:
        super().__init__(vacuum_config)
        self._roborock_map_data_parser = RoborockMapDataParser(
            vacuum_config.palette,
            vacuum_config.sizes,
            vacuum_config.drawables,
            vacuum_config.image_config,
            vacuum_config.texts
        )
        install_room_labels(self._roborock_map_data_parser, vacuum_config)
        self._vacuum = RoborockVacuum(vacuum_config.host, vacuum_config.token)
        self._map_status: int | None = None

    async def get_map_url(self: Self, map_name: str) -> str | None:
        url = self._client.get_api_url(self._server) + "/home/getmapfileurl"
        params = {
            "data": '{"obj_name":"' + map_name + '"}'
        }
        api_response = await self._call_api(url, params)
        signed = path_extractor(api_response, "result.url")
        if signed is not None:
            self._record_health("map_url", "ok", "ok", {"endpoint": "getmapfileurl", "used_fallback": False})
            return signed
        self._record_health(
            "map_url", "failed", "no_url", {"endpoint": "getmapfileurl", "api_code": self._api_error_code(api_response)}
        )
        return None

    async def should_update_map(self: Self) -> bool | None:
        try:
            status = await self._lan_status(self._lan(self._vacuum.status))
        except VacuumRefusedCommandException:
            self._map_status = None
            return None  # it answers, only not whether it moves
        except VacuumUnreachableException:
            self._map_status = None
            return False
        code = status.state_code
        self._map_status = status.data.get("map_status")
        _LOGGER.debug("Vacuum status: %d", code)
        return self._moving_from_status(code, idle=code not in MOVING_STATES)

    async def map_signal(self: Self) -> Hashable | None:
        """`map_status` of the last `get_status` (python-miio, python-roborock: the current map is
        `map_status >> 2`), so switching to another map is noticed while docked. Roborock has no known
        status that changes when rooms or zones are edited."""
        return self._map_status

    @staticmethod
    def vacuum_platform() -> VacuumApi:
        return VacuumApi.ROBOROCK

    @property
    def map_data_parser(self: Self) -> RoborockMapDataParser:
        return self._roborock_map_data_parser

    async def get_map_name(self: Self) -> str | None:
        """The map's object name, asked once over the LAN (one `get_map_v1` request).

        "retry" means its upload is under way: when a map is needed, `get_map` asks again within a few
        seconds (`NOT_UPLOADED_REASK`), then the download fails as not uploaded and the update policy
        asks at the next update (`MapUpdatePolicy`). A vacuum that does not answer gives None (no
        answer, not "not uploaded") and is not asked again either: python-miio already waited its
        timeout and retried (#75).
        """
        _LOGGER.debug("Retrieving map name from device")
        try:
            map_name = (await self._lan(self._vacuum.map))[0]
        except InvalidDeviceTokenException:
            self._record_health("map_name", "failed", "invalid_token")
            raise
        except VacuumRefusedCommandException as exc:
            self._record_health("map_name", "failed", "command_refused", {"error_type": exc.error_type})
            raise MapNameLookupFailedException() from None
        except VacuumUnreachableException as exc:
            _LOGGER.debug("The vacuum did not give the map name over the local network (%s)", exc.error_type)
            self._record_health("map_name", "failed", "lan_unreachable", {"error_type": exc.error_type})
            return None
        _LOGGER.debug("Map name %s", self._loggable(map_name))
        if map_name != MISSING_MAP_VALUE:
            self._record_health("map_name", "ok", "ok")
        return map_name
