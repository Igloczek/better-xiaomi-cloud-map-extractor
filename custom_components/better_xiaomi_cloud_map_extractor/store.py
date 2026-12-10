from dataclasses import asdict

from homeassistant.core import HomeAssistant
from homeassistant.helpers.device_registry import format_mac
from homeassistant.helpers.storage import Store

from .connector.xiaomi_cloud.connector import XiaomiCloudConnectorConfig
from .const import STORAGE_VERSION, DOMAIN


async def save_connector_config(
    hass: HomeAssistant, mac: str, config: XiaomiCloudConnectorConfig
) -> None:
    store = session_store(hass, mac)
    connector_config = asdict(config)
    await store.async_save({"connector_config": connector_config})


async def restore_connector_config(
    hass: HomeAssistant, mac: str
) -> XiaomiCloudConnectorConfig | None:
    store = session_store(hass, mac)
    stored_data = await store.async_load()
    if (
        stored_data is None or (connector_config := stored_data.get("connector_config", None)) is None
    ):
        return None
    return XiaomiCloudConnectorConfig.from_dict(connector_config)


async def remove_connector_config(hass: HomeAssistant, mac: str) -> None:
    """Delete the stored session (password, session tokens) of a removed entry."""
    await session_store(hass, mac).async_remove()


def session_store(hass: HomeAssistant, mac: str) -> Store:
    """The stored Xiaomi session of one vacuum: `.storage/better_xiaomi_cloud_map_extractor_<mac>`.

    It holds the account password and session tokens, so it is written owner-only (`private`).
    """
    return Store(hass, STORAGE_VERSION, f"{DOMAIN}_{format_mac(mac)}", private=True)
