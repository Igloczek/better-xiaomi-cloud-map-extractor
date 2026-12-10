"""What the camera and the "map is empty" binary sensor show, with a map and before the first one.

Both are disabled by default, so a mistake in them only shows when a user enables one; the map card
reads the camera's `calibration_points` and `rooms`.
"""

from __future__ import annotations

from unittest.mock import MagicMock

import pytest
from homeassistant.components.camera import async_get_image
from homeassistant.const import STATE_OFF, STATE_ON, STATE_UNKNOWN
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er
from pytest_homeassistant_custom_component.common import MockConfigEntry
from vacuum_map_parser_base.config.image_config import ImageConfig
from vacuum_map_parser_base.map_data import ImageData, MapData, Room

from custom_components.better_xiaomi_cloud_map_extractor.connector.model import (
    XiaomiCloudMapExtractorConnectorStatus,
    XiaomiCloudMapExtractorData,
)
from custom_components.better_xiaomi_cloud_map_extractor.const import DOMAIN

from .const import ENTRY_DATA, MAC, VACUUM_DEVICE
from .entries import OPTIONS

PNG = b"\x89PNG\r\n"
KITCHEN = Room(0, 0, 100, 100, 16, "Kitchen")


def _map(width: int = 400, height: int = 300) -> MapData:
    map_data = MapData()
    map_data.image = ImageData(width * height, 0, 0, height, width, ImageConfig(), None, lambda point: point)
    map_data.rooms = {16: KITCHEN}
    return map_data


async def _set_up(hass: HomeAssistant, map_connector: MagicMock, data: XiaomiCloudMapExtractorData) -> dict[str, str]:
    """Sets the entry up with the camera and the binary sensor enabled; their entity ids by domain."""
    map_connector.get_data.return_value = data
    entry = MockConfigEntry(domain=DOMAIN, unique_id=MAC, title="Living room vacuum", data=ENTRY_DATA, options=OPTIONS)
    entry.add_to_hass(hass)
    registry = er.async_get(hass)
    entity_ids = {
        domain: registry.async_get_or_create(
            domain, DOMAIN, f"{VACUUM_DEVICE['device_id']}_{domain}_{key}", config_entry=entry
        ).entity_id
        for domain, key in (("camera", "live_map"), ("binary_sensor", "is_map_empty"))
    }
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    return entity_ids


async def test_camera_shows_the_map_with_its_calibration_and_rooms(
    hass: HomeAssistant, map_connector: MagicMock
) -> None:
    map_data = _map()
    data = XiaomiCloudMapExtractorData(
        status=XiaomiCloudMapExtractorConnectorStatus.OK, map_data=map_data, map_image=PNG
    )
    entity_ids = await _set_up(hass, map_connector, data)

    camera = hass.states.get(entity_ids["camera"])
    assert camera.attributes["calibration_points"] == map_data.calibration()
    assert len(camera.attributes["calibration_points"]) == 3
    assert camera.attributes["rooms"] == {16: KITCHEN.as_dict()}
    assert (await async_get_image(hass, entity_ids["camera"])).content == PNG
    assert hass.data["camera"].get_entity(entity_ids["camera"]).frame_interval == 0.2
    assert hass.states.get(entity_ids["binary_sensor"]).state == STATE_OFF


async def test_empty_map_is_reported_and_has_no_calibration(hass: HomeAssistant, map_connector: MagicMock) -> None:
    map_data = _map(width=0, height=0)
    map_data.rooms = None
    data = XiaomiCloudMapExtractorData(
        status=XiaomiCloudMapExtractorConnectorStatus.OK, map_data=map_data, map_image=PNG
    )
    entity_ids = await _set_up(hass, map_connector, data)

    assert hass.states.get(entity_ids["binary_sensor"]).state == STATE_ON
    camera = hass.states.get(entity_ids["camera"])
    assert camera.attributes["calibration_points"] is None
    assert camera.attributes["rooms"] == {}


async def test_before_the_first_map_nothing_is_made_up(hass: HomeAssistant, map_connector: MagicMock) -> None:
    """No map yet (the first download is still pending): unknown, not "empty", and no image."""
    entity_ids = await _set_up(
        hass, map_connector, XiaomiCloudMapExtractorData(status=XiaomiCloudMapExtractorConnectorStatus.OK)
    )

    sensor = hass.states.get(entity_ids["binary_sensor"])
    assert sensor.state == STATE_UNKNOWN
    camera = hass.states.get(entity_ids["camera"])
    for state in (sensor, camera):
        assert not {"calibration_points", "rooms"} & state.attributes.keys()
    with pytest.raises(HomeAssistantError):
        await async_get_image(hass, entity_ids["camera"])
