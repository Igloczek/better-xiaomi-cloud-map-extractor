"""Config entries, flows and connectors the tests set up."""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock

from homeassistant import config_entries
from homeassistant.const import (
    CONF_DEVICE_ID,
    CONF_HOST,
    CONF_MAC,
    CONF_MODEL,
    CONF_NAME,
    CONF_PASSWORD,
    CONF_TOKEN,
    CONF_USERNAME,
)
from homeassistant.core import HomeAssistant
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.better_xiaomi_cloud_map_extractor.connector import XiaomiCloudMapExtractorConnector
from custom_components.better_xiaomi_cloud_map_extractor.connector.utils.exceptions import FailedMapDownloadException
from custom_components.better_xiaomi_cloud_map_extractor.connector.xiaomi_cloud.client import (
    XiaomiCloudClient,
    XiaomiCloudDeviceInfo,
)
from custom_components.better_xiaomi_cloud_map_extractor.const import (
    CONF_COLORS,
    CONF_DRAWABLES,
    CONF_IMAGE_CONFIG,
    CONF_ROOM_COLORS,
    CONF_SERVER,
    CONF_SIZES,
    CONF_TEXTS,
    CONF_USED_MAP_API,
    DOMAIN,
)

from custom_components.better_xiaomi_cloud_map_extractor.defaults import default_colors, default_image_config

from .const import VACUUM_DEVICE


def make_entry() -> MockConfigEntry:
    return MockConfigEntry(
        domain=DOMAIN,
        source=config_entries.SOURCE_IMPORT,
        title="Xiaomi Cloud Map Extractor",
        unique_id="60:1d:9d:3b:87:37",
        data={
            CONF_HOST: "192.168.1.14",
            CONF_TOKEN: "0" * 32,
            CONF_DEVICE_ID: "428789378",
            CONF_MODEL: "viomi.vacuum.v8",
            CONF_MAC: "60:1d:9d:3b:87:37",
            CONF_NAME: "Viomi V8",
            CONF_USERNAME: "user@example.com",
            CONF_PASSWORD: "stored-password",
            CONF_SERVER: "de",
            CONF_USED_MAP_API: "VIOMI",
        },
        options={
            CONF_IMAGE_CONFIG: {
                "scale": 1, "rotate": 0, "trim_left": 0, "trim_right": 0, "trim_top": 0, "trim_bottom": 0,
            },
            CONF_COLORS: {},
            CONF_ROOM_COLORS: {},
            CONF_DRAWABLES: [],
            CONF_SIZES: {},
            CONF_TEXTS: [],
        },
    )


def reauth_flows(hass: HomeAssistant) -> list[dict]:
    return [f for f in hass.config_entries.flow.async_progress_by_handler(DOMAIN)
            if f["context"]["source"] == config_entries.SOURCE_REAUTH]


OPTIONS = {
    "image_config": default_image_config(),
    "colors": default_colors(),
    "room_colors": {"16": [10, 20, 30, 255]},
    "drawables": ["charger", "path"],
    "sizes": {},
    "texts": [],
}


def failing_extractor(*, moving: bool | None = None) -> XiaomiCloudMapExtractorConnector:
    extractor = XiaomiCloudMapExtractorConnector(MagicMock(), MagicMock(model="viomi.vacuum.x1"), None)
    extractor._cloud.client = MagicMock(spec=XiaomiCloudClient)
    extractor._cloud.client.has_service_token.return_value = True
    extractor._cloud.client.is_session_expiring.return_value = False
    vacuum = MagicMock()
    vacuum.get_map = AsyncMock(side_effect=FailedMapDownloadException())
    vacuum.should_update_map = AsyncMock(return_value=moving)
    vacuum.lan_reachable = None
    vacuum.map_blocked_off_lan = False
    vacuum.lan_explains_map_failure = False
    extractor._vacuum = vacuum
    return extractor


def make_device(**overrides) -> XiaomiCloudDeviceInfo:
    return XiaomiCloudDeviceInfo(**{**VACUUM_DEVICE, **overrides})
