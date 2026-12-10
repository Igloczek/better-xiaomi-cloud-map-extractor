import logging
from collections.abc import Callable
from dataclasses import asdict

from homeassistant.core import HomeAssistant
from homeassistant.helpers.device_registry import format_mac
from homeassistant.helpers.storage import Store

from .connector.xiaomi_cloud.connector import XiaomiCloudConnectorConfig
from .const import STORAGE_VERSION, DOMAIN

_LOGGER = logging.getLogger(__name__)


async def save_connector_config(
    hass: HomeAssistant, mac: str, config: XiaomiCloudConnectorConfig
) -> None:
    store = session_store(hass, mac)
    connector_config = asdict(config)
    await store.async_save({"connector_config": connector_config})


async def restore_connector_config(
    hass: HomeAssistant, mac: str, on_unreadable: Callable[[str], None] | None = None
) -> XiaomiCloudConnectorConfig | None:
    """The stored session, or None when there is none or it can't be read.

    A session written by another fork or version may lack a field or hold a value this version
    can't read. That is no reason to fail setup: without a stored session the entry logs in again.
    `on_unreadable` gets the error type, to record it.
    """
    store = session_store(hass, mac)
    stored_data = await store.async_load()
    if not isinstance(stored_data, dict) or (connector_config := stored_data.get("connector_config")) is None:
        return None
    try:
        if not isinstance(connector_config, dict):
            raise TypeError("connector_config is not a mapping")
        return XiaomiCloudConnectorConfig.from_dict(connector_config)
    except (KeyError, TypeError, ValueError, AttributeError) as err:
        _LOGGER.warning(
            "The stored Xiaomi Cloud session of this vacuum can't be read (%s); logging in again",
            type(err).__name__,
        )
        if on_unreadable is not None:
            on_unreadable(type(err).__name__)
        return None


async def remove_connector_config(hass: HomeAssistant, mac: str) -> None:
    """Delete the stored session (password, session tokens) of a removed entry."""
    await session_store(hass, mac).async_remove()


def session_store(hass: HomeAssistant, mac: str) -> Store:
    """The stored Xiaomi session of one vacuum: `.storage/better_xiaomi_cloud_map_extractor_<mac>`.

    It holds the account password and session tokens, so it is written owner-only (`private`).
    """
    return Store(hass, STORAGE_VERSION, f"{DOMAIN}_{format_mac(mac)}", private=True)
