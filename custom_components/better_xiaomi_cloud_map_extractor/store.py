import asyncio
import logging
from collections.abc import Callable, Coroutine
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


class _SessionLock(asyncio.Lock):
    """Remember the writer only while operations overlap, including a first login before MAC assignment."""

    writer: ConfigEntry | None = None

    def has_writer(self, hass: HomeAssistant) -> bool:
        return self.writer is not None and hass.config_entries.async_get_entry(self.writer.entry_id) is self.writer


_LOCKS: HassKey[WeakValueDictionary[str, _SessionLock]] = HassKey(f"{DOMAIN}_session_locks")


def _session_lock(hass: HomeAssistant, mac: str) -> _SessionLock:
    """Store instances have separate write locks, even for the same file."""
    locks = hass.data.setdefault(_LOCKS, WeakValueDictionary())
    return locks.setdefault(format_mac(mac), _SessionLock())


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


async def _finish[T](hass: HomeAssistant, operation: Coroutine[Any, Any, T]) -> T:
    """Executor jobs can survive cancellation. Finish the whole operation before releasing the lock."""
    task = hass.async_create_task(operation, eager_start=True)
    cancelled = False
    while not task.done():
        try:
            await asyncio.shield(task)
        except asyncio.CancelledError:
            cancelled = True
    result = task.result()
    if cancelled:
        raise asyncio.CancelledError
    return result


async def save_session_data(
    hass: HomeAssistant, mac: str, data: dict[str, Any], *, owner: ConfigEntry | None = None,
    only_if_unclaimed: bool = False,
) -> bool:
    lock = _session_lock(hass, mac)

    async def write() -> bool:
        store = session_store(hass, mac)
        await store.async_save(data)
        lock.writer = owner
        if owner is None or lock.has_writer(hass):
            return True
        # A first login may disappear before its removal hook has a MAC to clean up.
        if not owner.data.get(CONF_MAC) and not _has_owner(hass, mac):
            await store.async_remove()
        return False

    async with lock:
        if owner is not None and hass.config_entries.async_get_entry(owner.entry_id) is not owner:
            return False
        if only_if_unclaimed and (_has_owner(hass, mac) or lock.has_writer(hass)):
            return False
        return await _finish(hass, write())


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
    """Preserve existing peers and a live first login ahead of this removal in the queue."""
    if _has_owner(hass, mac):
        return
    lock = _session_lock(hass, mac)

    async def remove() -> None:
        async with lock:
            if not lock.has_writer(hass):
                await session_store(hass, mac).async_remove()

    await _finish(hass, remove())


def session_store(hass: HomeAssistant, mac: str) -> Store:
    """The stored Xiaomi session of one vacuum: `.storage/better_xiaomi_cloud_map_extractor_<mac>`.

    It holds the account password and session tokens, so it is written owner-only (`private`).
    """
    return Store(hass, STORAGE_VERSION, f"{DOMAIN}_{format_mac(mac)}", private=True)
