"""The v2 YAML camera platform: imported into a config entry, with a repair saying it is deprecated.

What the YAML may contain is in `legacy_schema.py`.
"""
from collections.abc import Callable, Mapping
from typing import Any

import logging
from aiohttp import ClientSession
from homeassistant.config_entries import SOURCE_IMPORT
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
from homeassistant.helpers.device_registry import format_mac
from homeassistant.helpers.issue_registry import IssueSeverity, async_create_issue
from homeassistant.helpers.typing import ConfigType

from vacuum_map_parser_base.config.size import Size

from .const import (
    CONF_USED_MAP_API,
    CONF_SERVER,
    CONF_COLORS,
    CONF_IMAGE_CONFIG,
    CONF_SIZES,
    CONF_IMAGE_CONFIG_SCALE,
    CONF_IMAGE_CONFIG_ROTATE,
    CONF_IMAGE_CONFIG_TRIM_LEFT,
    CONF_IMAGE_CONFIG_TRIM_BOTTOM,
    CONF_IMAGE_CONFIG_TRIM_TOP,
    CONF_IMAGE_CONFIG_TRIM_RIGHT,
    DOMAIN,
    NAME,
)
from .connector.vacuums.base.model import VacuumApi
from .defaults import default_options, rgba_colors
from .connector.xiaomi_cloud.client import XiaomiCloudClient, XiaomiCloudClientConfig, pick_listing
from .legacy_schema import (
    LEGACY_CONF_BOTTOM,
    LEGACY_CONF_COLORS,
    LEGACY_CONF_COUNTRY,
    LEGACY_CONF_FORCE_API,
    LEGACY_CONF_LEFT,
    LEGACY_CONF_MAP_TRANSFORM,
    LEGACY_CONF_RIGHT,
    LEGACY_CONF_ROTATE,
    LEGACY_CONF_SCALE,
    LEGACY_CONF_SIZES,
    LEGACY_CONF_SIZE_CHARGER_RADIUS,
    LEGACY_CONF_SIZE_IGNORED_OBSTACLE_RADIUS,
    LEGACY_CONF_SIZE_IGNORED_OBSTACLE_WITH_PHOTO_RADIUS,
    LEGACY_CONF_SIZE_MOP_PATH_WIDTH,
    LEGACY_CONF_SIZE_OBSTACLE_RADIUS,
    LEGACY_CONF_SIZE_OBSTACLE_WITH_PHOTO_RADIUS,
    LEGACY_CONF_SIZE_PATH_WIDTH,
    LEGACY_CONF_SIZE_VACUUM_RADIUS,
    LEGACY_CONF_TOP,
    LEGACY_CONF_TRIM,
)

_LOGGER = logging.getLogger(__name__)


def _map_api(force_api: str | None) -> str | None:
    """v2 YAML spells `force_api` in lower case; entries hold the `VacuumApi` value."""
    return VacuumApi(force_api.upper()).value if force_api else None


def handle_old_config(hass: HomeAssistant, config: ConfigType) -> None:
    hass.async_create_task(
        hass.config_entries.flow.async_init(
            DOMAIN,
            context={"source": SOURCE_IMPORT},
            data={**config},
        )
    )

    async_create_issue(
        hass,
        DOMAIN,
        f"deprecated_yaml_{DOMAIN}",
        is_fixable=False,
        issue_domain=DOMAIN,
        severity=IssueSeverity.WARNING,
        translation_key="deprecated_yaml",
        translation_placeholders={
            "domain": DOMAIN,
            "integration_title": NAME,
        },
    )


async def create_config_entry_data_from_yaml(
    import_info: Mapping[str, Any],
    session_creator: Callable[[], ClientSession],
    on_vacuum_found: Callable[[XiaomiCloudClientConfig], None] | None = None,
) -> tuple[Mapping[str, Any], Mapping[str, Any]]:
    """The entry's data and options; `on_vacuum_found` gets the session that found the vacuum."""
    device_id = None
    model = None
    mac = None
    name = None
    server = import_info.get(LEGACY_CONF_COUNTRY, None)
    client = XiaomiCloudClient(session_creator)
    try:
        await client.login_with_credentials(import_info[CONF_USERNAME], import_info[CONF_PASSWORD])
        devices = await client.get_devices(server)
        # v2 YAML tokens were often written in capitals; Xiaomi lists them in lower case.
        yaml_token = str(import_info[CONF_TOKEN]).strip().lower()
        listings = [d for d in devices if d.token and d.token.lower() == yaml_token]
        # A vacuum Xiaomi lists in several regions keeps the region open when the cloud can't tell
        # which one it uses: setup then raises the region repair, where the user picks (#75).
        device = pick_listing(listings, server)
        if device is not None:
            server = device.server
        elif len({d.device_id for d in listings}) == 1:
            device = listings[0]
        if device is not None:
            device_id = device.device_id
            model = device.model
            mac = format_mac(device.mac)
            name = device.name
            if on_vacuum_found is not None:
                client.server = server
                on_vacuum_found(client.to_config())
    except Exception:  # the entry is created anyway; setup asks to log in when needed
        _LOGGER.exception("Failed to connect to Xiaomi Cloud")

    data = {
        CONF_HOST: import_info[CONF_HOST],
        CONF_TOKEN: import_info[CONF_TOKEN],
        CONF_DEVICE_ID: device_id,
        CONF_MODEL: model,
        CONF_MAC: mac,
        CONF_NAME: name,
        CONF_USERNAME: import_info[CONF_USERNAME],
        CONF_PASSWORD: import_info[CONF_PASSWORD],
        CONF_SERVER: server,
        CONF_USED_MAP_API: _map_api(import_info.get(LEGACY_CONF_FORCE_API)),
    }
    options = default_options()
    transform = import_info[LEGACY_CONF_MAP_TRANSFORM]
    options[CONF_IMAGE_CONFIG] |= {
        CONF_IMAGE_CONFIG_SCALE: transform[LEGACY_CONF_SCALE],
        CONF_IMAGE_CONFIG_ROTATE: transform[LEGACY_CONF_ROTATE],
        CONF_IMAGE_CONFIG_TRIM_LEFT: transform[LEGACY_CONF_TRIM][LEGACY_CONF_LEFT],
        CONF_IMAGE_CONFIG_TRIM_RIGHT: transform[LEGACY_CONF_TRIM][LEGACY_CONF_RIGHT],
        CONF_IMAGE_CONFIG_TRIM_TOP: transform[LEGACY_CONF_TRIM][LEGACY_CONF_TOP],
        CONF_IMAGE_CONFIG_TRIM_BOTTOM: transform[LEGACY_CONF_TRIM][LEGACY_CONF_BOTTOM],
    }
    options[CONF_COLORS] |= rgba_colors(import_info[LEGACY_CONF_COLORS])
    sizes = import_info[LEGACY_CONF_SIZES]
    options[CONF_SIZES] |= {
        Size.VACUUM_RADIUS.value: sizes[LEGACY_CONF_SIZE_VACUUM_RADIUS],
        Size.PATH_WIDTH.value: sizes[LEGACY_CONF_SIZE_PATH_WIDTH],
        Size.IGNORED_OBSTACLE_RADIUS.value: sizes[LEGACY_CONF_SIZE_IGNORED_OBSTACLE_RADIUS],
        Size.IGNORED_OBSTACLE_WITH_PHOTO_RADIUS.value: sizes[LEGACY_CONF_SIZE_IGNORED_OBSTACLE_WITH_PHOTO_RADIUS],
        Size.MOP_PATH_WIDTH.value: sizes[LEGACY_CONF_SIZE_MOP_PATH_WIDTH],
        Size.OBSTACLE_RADIUS.value: sizes[LEGACY_CONF_SIZE_OBSTACLE_RADIUS],
        Size.OBSTACLE_WITH_PHOTO_RADIUS.value: sizes[LEGACY_CONF_SIZE_OBSTACLE_WITH_PHOTO_RADIUS],
        Size.CHARGER_RADIUS.value: sizes[LEGACY_CONF_SIZE_CHARGER_RADIUS],
    }
    return data, options

