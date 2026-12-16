from typing import Any, Self

from homeassistant.const import (
    CONF_DEVICE_ID,
    CONF_MAC,
    CONF_MODEL,
    CONF_NAME,
)
from homeassistant.helpers.device_registry import CONNECTION_NETWORK_MAC, DeviceInfo
from homeassistant.helpers.update_coordinator import CoordinatorEntity
from homeassistant.util import dt as dt_util
from vacuum_map_parser_base.map_data import MapData

from .connector.model import XiaomiCloudMapExtractorData
from .connector.vacuums.base.model import VacuumApi
from .const import CONF_USED_MAP_API, DOMAIN
from .coordinator import XiaomiCloudMapExtractorDataUpdateCoordinator
from .types import XiaomiCloudMapExtractorConfigEntry


class XiaomiCloudMapExtractorEntity(CoordinatorEntity[XiaomiCloudMapExtractorDataUpdateCoordinator]):
    _attr_has_entity_name = True
    # Merged by Home Assistant with each platform's own set (the image and camera access tokens).
    # The timestamps change on every update, so recording them would write a new row each time.
    _unrecorded_attributes = frozenset({
        "path", "zones", "walls", "obstacles", "areas", "calibration_points", "rooms",
        "last_update_timestamp", "last_successful_update_timestamp",
    })
    _mac: str
    _model: str
    _device_id: str
    _used_map_api: VacuumApi
    _attr_device_info: DeviceInfo

    def __init__(
            self: Self,
            coordinator: XiaomiCloudMapExtractorDataUpdateCoordinator,
            config_entry: XiaomiCloudMapExtractorConfigEntry,
            domain: str,
            key: str,
    ) -> None:
        """Initialize."""
        super().__init__(coordinator)
        self._mac = config_entry.data[CONF_MAC]
        self._model = config_entry.data[CONF_MODEL]
        self._name = config_entry.data[CONF_NAME]
        self._device_id = config_entry.data[CONF_DEVICE_ID]
        self._used_map_api = VacuumApi.configured(
            config_entry.data[CONF_USED_MAP_API], config_entry.data[CONF_MODEL]
        )
        self._attr_device_info = DeviceInfo(
            connections={(CONNECTION_NETWORK_MAC, self._mac)},
            identifiers={(DOMAIN, self._device_id)},
            manufacturer=self._used_map_api.title(),
            name=self._name,
            model=self._model,
        )
        self._attr_unique_id = f"{self._device_id}_{domain}_{key}"

    def _data(self: Self) -> XiaomiCloudMapExtractorData | None:
        return self.coordinator.data

    def _map_data(self: Self) -> MapData | None:
        if (data := self._data()) is None:
            return None
        return data.map_data

    @property
    def extra_state_attributes(self: Self) -> dict[str, Any]:
        if (data := self._data()) is None:
            return {}
        # Stored in UTC, shown in Home Assistant's zone: templates that format them keep their wall clock.
        attributes = {}
        if data.last_update_timestamp:
            attributes["last_update_timestamp"] = dt_util.as_local(data.last_update_timestamp)
        if data.last_successful_update_timestamp:
            attributes["last_successful_update_timestamp"] = dt_util.as_local(data.last_successful_update_timestamp)
        return attributes


class XiaomiCloudMapExtractorMapEntity(XiaomiCloudMapExtractorEntity):
    """The image and the camera: the map picture, with what the map card needs to draw over it."""

    def _map_image(self: Self) -> bytes | None:
        if (data := self._data()) is None:
            return None
        return data.map_image

    @property
    def extra_state_attributes(self: Self) -> dict[str, Any]:
        attrs = super().extra_state_attributes
        if (map_data := self._map_data()) is not None:
            attrs["calibration_points"] = map_data.calibration()
            attrs["rooms"] = {k: v.as_dict() for k, v in (map_data.rooms or {}).items()}
        elif (data := self._data()) and data.saved_sensors is not None:
            attrs["calibration_points"] = data.saved_calibration
            attrs["rooms"] = data.saved_sensors["rooms"][1]
        return attrs
