import asyncio
import logging
from collections.abc import Callable
from dataclasses import asdict
from typing import Any
from weakref import WeakValueDictionary

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_MAC
from homeassistant.core import HomeAssistant
from homeassistant.helpers.device_registry import format_mac
from homeassistant.helpers.storage import Store
from homeassistant.util.hass_dict import HassKey

from .connector.xiaomi_cloud.client import XiaomiCloudClientConfig
from .const import STORAGE_VERSION, DOMAIN

_LOGGER = logging.getLogger(__name__)

_LOCKS: HassKey[WeakValueDictionary[str, asyncio.Lock]] = HassKey(f"{DOMAIN}_session_locks")


def _session_lock(hass: HomeAssistant, mac: str) -> asyncio.Lock:
    """Store instances have separate write locks, even for the same file."""
    locks = hass.data.setdefault(_LOCKS, WeakValueDictionary())
    return locks.setdefault(format_mac(mac), asyncio.Lock())


def _has_owner(hass: HomeAssistant, mac: str) -> bool:
    return any(
        (other := entry.data.get(CONF_MAC)) and format_mac(other) == format_mac(mac)
        for entry in hass.config_entries.async_entries(DOMAIN)
    )


async def save_connector_config(
    hass: HomeAssistant, mac: str, config: XiaomiCloudClientConfig, *, owner: ConfigEntry | None = None
) -> bool:
    """Return whether the entry still owns the session, not a disk durability guarantee."""
    return await save_session_data(hass, mac, {"connector_config": asdict(config)}, owner=owner)


async def save_session_data(
    hass: HomeAssistant, mac: str, data: dict[str, Any], *, owner: ConfigEntry | None = None
) -> bool:
    """Keep the lock until a submitted disk write finishes, even if its caller is cancelled."""
    async with _session_lock(hass, mac):
        if owner is not None and hass.config_entries.async_get_entry(owner.entry_id) is not owner:
            return False
        store = session_store(hass, mac)
        write = hass.async_create_task(store.async_save(data), eager_start=True)
        cancelled = False
        while not write.done():
            try:
                await asyncio.shield(write)
            except asyncio.CancelledError:
                cancelled = True
        write.result()
        current = owner is None or hass.config_entries.async_get_entry(owner.entry_id) is owner
        # An imported entry can disappear before its first MAC is attached by reauth.
        if not current and owner is not None and not owner.data.get(CONF_MAC) and not _has_owner(hass, mac):
            await store.async_remove()
        if cancelled:
            raise asyncio.CancelledError
        return current


async def restore_connector_config(
    hass: HomeAssistant, mac: str, on_unreadable: Callable[[str], None] | None = None
) -> XiaomiCloudClientConfig | None:
    """The stored session, or None when there is none or it can't be read.

    A session written by another fork or version may lack a field or hold a value this version
    can't read. That is no reason to fail setup: without a stored session the entry logs in again.
    `on_unreadable` gets the error type, to record it.
    """
    store = session_store(hass, mac)
    async with _session_lock(hass, mac):
        stored_data = await store.async_load()
    if not isinstance(stored_data, dict) or (connector_config := stored_data.get("connector_config")) is None:
        return None
    try:
        if not isinstance(connector_config, dict):
            raise TypeError("connector_config is not a mapping")
        return XiaomiCloudClientConfig.from_dict(connector_config)
    except (KeyError, TypeError, ValueError, AttributeError) as err:
        _LOGGER.warning(
            "The stored Xiaomi Cloud session of this vacuum can't be read (%s); logging in again",
            type(err).__name__,
        )
        if on_unreadable is not None:
            on_unreadable(type(err).__name__)
        return None


async def remove_connector_config(hass: HomeAssistant, mac: str) -> None:
    """Only peers already registered at removal can inherit this session."""
    if _has_owner(hass, mac):
        return
    async with _session_lock(hass, mac):
        await session_store(hass, mac).async_remove()


def session_store(hass: HomeAssistant, mac: str) -> Store:
    """The stored Xiaomi session of one vacuum: `.storage/better_xiaomi_cloud_map_extractor_<mac>`.

    It holds the account password and session tokens, so it is written owner-only (`private`).
    """
    return Store(hass, STORAGE_VERSION, f"{DOMAIN}_{format_mac(mac)}", private=True)
