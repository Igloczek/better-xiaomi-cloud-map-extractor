import logging
from collections.abc import Hashable
from typing import Any, Self

from miio import RoborockVacuum

from vacuum_map_parser_roborock.map_data_parser import RoborockMapDataParser
from .base.lan import call_lan
from .base.model import VacuumConfig, VacuumApi
from .base.vacuum_base import BaseXiaomiCloudVacuum
from ..health import StageStatus
from ..xiaomi_cloud.client import XiaomiCloudClient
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


def _single_result(response: Any) -> Any:
    """The one item of a miIO answer forwarded by the cloud (`{"code": 0, "result": [<item>]}`), else None."""
    result = path_extractor(response, "result")
    if not isinstance(result, list) or len(result) != 1:
        return None
    return result[0]


def _int_field(item: Any, key: str) -> int | None:
    value = item.get(key) if isinstance(item, dict) else None
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def roborock_cloud_status(response: Any) -> tuple[int, int | None] | None:
    """`state` and `map_status` of a `get_status` answer forwarded by the cloud
    (`[{"state": 8, "map_status": 3, ...}]`, the LAN answer's shape), None without a state."""
    item = _single_result(response)
    state = _int_field(item, "state")
    return None if state is None else (state, _int_field(item, "map_status"))


def roborock_cloud_map_name(response: Any) -> str | None:
    """The map name of a `get_map_v1` answer forwarded by the cloud (`["<map name>"]`)."""
    item = _single_result(response)
    return item if isinstance(item, str) and item else None


def _api_code(response: Any) -> int | None:
    code = response.get("code") if isinstance(response, dict) else None
    return code if isinstance(code, int) and not isinstance(code, bool) else None


async def roborock_answers(host: str, token: str) -> bool:
    """Whether the Roborock at `host` answers a status read with `token`: the config flow's check.

    Raises what `call_lan` raises when it doesn't.
    """
    return await call_lan(RoborockVacuum(host, token).status) is not None


async def roborock_answers_through_cloud(client: XiaomiCloudClient, server: str | None, device_id: str) -> bool:
    """Whether the cloud reaches the Roborock (`get_status` forwarded to it): the config flow's check
    for a vacuum that does not answer on the local network. Raises what the cloud call raises."""
    return roborock_cloud_status(await client.call_device_rpc(device_id, "get_status", [], server)) is not None


class RoborockCloudVacuum(BaseXiaomiCloudVacuum):
    """Roborock names its map and tells its state on the local network (python-miio).

    When Home Assistant can't reach it there (another network, VLAN isolation, a changed IP address),
    the same miIO commands go through the Xiaomi cloud (`/v2/home/rpc/<did>`), which forwards them to
    the vacuum over its own connection, so the map keeps working. `lan_reachable` still reports the
    local network, so the LAN repair stays.
    """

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
        self._vacuum = RoborockVacuum(vacuum_config.host, vacuum_config.token)
        self._map_status: int | None = None
        # Whether this update reached Xiaomi Cloud for the vacuum after the LAN did not answer: the cloud
        # answered for it, or the cloud call itself failed (a session the connector renews). Either way the
        # map is not waiting for the LAN.
        self._cloud_answered = False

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

    @property
    def map_blocked_off_lan(self: Self) -> bool:
        return self.lan_reachable is False and not self._cloud_answered

    @property
    def lan_explains_map_failure(self: Self) -> bool:
        # Once the cloud took over, a failed download is a map failure, not the LAN's.
        return self.map_blocked_off_lan

    def begin_update(self: Self) -> None:
        super().begin_update()
        self._cloud_answered = False

    async def should_update_map(self: Self) -> bool | None:
        try:
            status = await self._lan_status(self._lan(self._vacuum.status))
        except VacuumRefusedCommandException:
            self._map_status = None
            return None  # it answers, only not whether it moves
        except VacuumUnreachableException:
            return await self._should_update_from_cloud()
        code = status.state_code
        self._map_status = status.data.get("map_status")
        _LOGGER.debug("Vacuum status: %d", code)
        return self._moving_from_status(code, idle=code not in MOVING_STATES)

    async def _should_update_from_cloud(self: Self) -> bool | None:
        """The LAN did not answer: `get_status` through the cloud. False (the map waits) when the cloud has
        no answer from the vacuum either; None (it cannot tell) when the cloud call itself fails."""
        self._map_status = None
        try:
            response = await self._cloud_rpc("get_status")
        except Exception as err:
            # Not the LAN's to explain, so the map is not blocked: as for a cloud run state that fails
            # (CloudRunState), the download that follows renews a rejected session, or reports the outage
            # and backs off.
            _LOGGER.debug("Could not read the state through the cloud (%s)", type(err).__name__)
            self._cloud_answered = True
            self._record_cloud_run_state("failed", "cloud_error", moving=None, error_type=type(err).__name__)
            return None
        status = roborock_cloud_status(response)
        if status is None:
            code = _api_code(response)
            _LOGGER.debug("The cloud did not report a state (code %s)", code)
            self._record_cloud_run_state("failed", "unknown_status", api_code=code)
            return False
        state, self._map_status = status
        self._cloud_answered = True
        _LOGGER.debug("Vacuum status through the cloud: %d", state)
        moving = self._idle.read(idle=state not in MOVING_STATES)
        self._record_cloud_run_state("ok", "ok", moving=moving, status_code=state)
        return moving

    async def _cloud_rpc(self: Self, method: str) -> Any:
        return await self._client.call_device_rpc(self._device_id, method, [], self._server)

    def _record_cloud_run_state(
        self: Self,
        status: StageStatus,
        reason: str,
        *,
        moving: bool | None = False,
        status_code: int | None = None,
        error_type: str | None = None,
        api_code: int | None = None,
    ) -> None:
        detail: dict[str, Any] = {
            "source": "cloud", "moving": moving, "status_code": status_code, "lan_reachable": False,
        }
        if error_type is not None:
            detail["error_type"] = error_type
        if api_code is not None:
            detail["api_code"] = api_code
        self._record_health("run_state", status, reason, detail)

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
        """The map's object name: one `get_map_v1` request, on the LAN or through the cloud.

        The LAN first, unless the vacuum did not answer there during this update; a LAN that does not
        answer hands over to the cloud right away. When the LAN was skipped and the cloud has no name,
        the LAN is asked once more, as before the cloud took over. "retry" means its upload is under way: when a map is
        needed, `get_map` asks again within a few seconds (`NOT_UPLOADED_REASK`), then the download
        fails as not uploaded and the update policy asks at the next update (`MapUpdatePolicy`). When
        neither answers it gives None (no answer, not "not uploaded") and is not asked again either:
        python-miio already waited its timeout and retried (#75). A refused token raises.
        """
        if self.lan_reachable is not False:
            _LOGGER.debug("Retrieving map name from device")
            try:
                map_name = (await self._lan(self._vacuum.map))[0]
            except InvalidDeviceTokenException:
                self._record_health("map_name", "failed", "invalid_token")
                raise
            except VacuumUnreachableException as exc:
                _LOGGER.debug("The vacuum did not give the map name over the local network (%s)", exc.error_type)
                return await self._map_name_from_cloud(exc.error_type)
            return self._named(map_name, None)
        map_name = await self._map_name_from_cloud(None)
        if map_name is None:
            # The LAN did not answer this update's status read, but it may answer now (as it was asked
            # before the cloud took over): a pending map refresh is not left to the cloud alone.
            return await self._map_name_from_lan_again()
        return map_name

    async def _map_name_from_lan_again(self: Self) -> str | None:
        try:
            map_name = (await self._lan(self._vacuum.map))[0]
        except InvalidDeviceTokenException:
            self._record_health("map_name", "failed", "invalid_token")
            raise
        except VacuumRefusedCommandException as exc:
            self._record_health("map_name", "failed", "command_refused", {"error_type": exc.error_type})
            raise MapNameLookupFailedException() from None
        except VacuumUnreachableException as exc:
            _LOGGER.debug("Nor over the local network (%s)", exc.error_type)
            return None  # the cloud's failure record stays
        return self._named(map_name, None)

    async def _map_name_from_cloud(self: Self, lan_error_type: str | None) -> str | None:
        # A failed cloud call raises: the connector renews the session or reports the outage, as for
        # the map download that would follow.
        response = await self._cloud_rpc("get_map_v1")
        map_name = roborock_cloud_map_name(response)
        if map_name is None:
            code = _api_code(response)
            _LOGGER.debug("No map name through the cloud either (code %s)", code)
            detail: dict[str, Any] = {"api_code": code}
            if lan_error_type is not None:
                detail["error_type"] = lan_error_type
            self._record_health("map_name", "failed", "lan_unreachable", detail)
            return None  # blocked unless the cloud gave the state this update: then a counted failure
        self._cloud_answered = True
        return self._named(map_name, "cloud")

    def _named(self: Self, map_name: str, source: str | None) -> str:
        """`map_name`, recorded as named unless it is "retry"; `source` "cloud" when it came through the cloud."""
        _LOGGER.debug("Map name %s%s", self._loggable(map_name), " (through the cloud)" if source else "")
        if map_name != MISSING_MAP_VALUE:
            self._record_health("map_name", "ok", "ok", {"source": source} if source else None)
        return map_name
