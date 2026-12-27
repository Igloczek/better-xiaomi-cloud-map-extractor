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
    """Distinguish a replacement write from registration alone while removal waits."""

    revision = 0


_LOCKS: HassKey[WeakValueDictionary[str, _SessionLock]] = HassKey(f"{DOMAIN}_session_locks")


def _session_lock(hass: HomeAssistant, mac: str) -> _SessionLock:
    """Store instances have separate write locks, even for the same file."""
    locks = hass.data.setdefault(_LOCKS, WeakValueDictionary())
    return locks.setdefault(format_mac(mac), _SessionLock())


STAGED_LOGINS: HassKey[set[str]] = HassKey(f"{DOMAIN}_staged_logins")

type SessionData = XiaomiCloudClientConfig | dict[str, Any]
UNSAVED_SESSIONS: HassKey[dict[str, SessionData]] = HassKey(f"{DOMAIN}_unsaved_sessions")
PENDING_SESSIONS: HassKey[dict[tuple[str, str], tuple[str, SessionData]]] = HassKey(f"{DOMAIN}_pending_sessions")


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


async def save_connector_config(
    hass: HomeAssistant, mac: str, config: SessionData, *, owner: ConfigEntry | None = None, adopting: bool = False
) -> bool:
    """Only initial setup saves without a registered owner. Preserve imported payloads verbatim."""
    lock = _session_lock(hass, mac)
    async with lock:
        if owner is not None and hass.config_entries.async_get_entry(owner.entry_id) is not owner:
            return False
        previous = owner.data.get(CONF_MAC) if owner else None
        switching = previous is not None and format_mac(previous) != format_mac(mac)
        if switching and not adopting:
            return False
        data = config if isinstance(config, dict) else {"connector_config": asdict(config)}
        if not isinstance(config, dict) and config.expiration is not None:
            data["connector_config"]["expiration"] = config.expiration.isoformat()
        store = session_store(hass, mac)

        async def persist() -> None:
            await store.async_save(data)
            # Store logs some write failures and returns normally. Read through a fresh instance.
            if await session_store(hass, mac).async_load() != data:
                raise OSError("Session write could not be verified")
            if owner is not None and not switching:
                hass.data.get(STAGED_LOGINS, set()).discard(owner.entry_id)
                hass.data.get(UNSAVED_SESSIONS, {}).pop(owner.entry_id, None)
                if hass.config_entries.async_get_entry(owner.entry_id) is owner:
                    lock.revision += 1

        completed = False
        try:
            await _finish(hass, persist())
            completed = owner is None or hass.config_entries.async_get_entry(owner.entry_id) is owner
            if completed and (owner is None or switching):
                lock.revision += 1
                if owner is not None:
                    hass.data.get(UNSAVED_SESSIONS, {}).pop(owner.entry_id, None)
            return completed
        finally:
            # Until adoption commits, removal only knows the previous MAC.
            if switching and not completed and not any(
                (address := entry.data.get(CONF_MAC)) and format_mac(address) == format_mac(mac)
                for entry in hass.config_entries.async_entries(DOMAIN)
            ):
                await _finish(hass, store.async_remove())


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
        stored_data = await _finish(hass, store.async_load())
    return parse_session_data(stored_data, on_unreadable)


def parse_session_data(
    stored_data: SessionData | None, on_unreadable: Callable[[str], None] | None
) -> XiaomiCloudClientConfig | None:
    if isinstance(stored_data, XiaomiCloudClientConfig):
        return stored_data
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
    lock = _session_lock(hass, mac)
    revision = lock.revision

    async def remove() -> None:
        async with lock:
            if lock.revision == revision:
                await session_store(hass, mac).async_remove()

    await _finish(hass, remove())


def session_store(hass: HomeAssistant, mac: str) -> Store:
    """The stored Xiaomi session of one vacuum: `.storage/better_xiaomi_cloud_map_extractor_<mac>`.

    It holds the account password and session tokens, so it is written owner-only (`private`).
    """
    return Store(hass, STORAGE_VERSION, f"{DOMAIN}_{format_mac(mac)}", private=True)
