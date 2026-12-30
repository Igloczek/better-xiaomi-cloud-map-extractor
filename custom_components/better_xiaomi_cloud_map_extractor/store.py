import asyncio
import logging
from collections.abc import Callable, Coroutine
from dataclasses import asdict
from typing import Any
from weakref import WeakValueDictionary

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_MAC
from homeassistant.core import CoreState, HomeAssistant
from homeassistant.helpers.device_registry import format_mac
from homeassistant.helpers.storage import Store
from homeassistant.util.hass_dict import HassKey

from .connector.xiaomi_cloud.client import XiaomiCloudClientConfig
from .const import STORAGE_VERSION, DOMAIN

_LOGGER = logging.getLogger(__name__)


class LoginCommitted(asyncio.CancelledError):
    """The caller was cancelled after the new login became durable."""


class _SessionLock(asyncio.Lock):
    """Distinguish a replacement write from registration alone while removal waits."""

    revision = 0
    login = 0


_LOCKS: HassKey[WeakValueDictionary[str, _SessionLock]] = HassKey(f"{DOMAIN}_session_locks")


def _session_lock(hass: HomeAssistant, mac: str) -> _SessionLock:
    """Store instances have separate write locks, even for the same file."""
    locks = hass.data.setdefault(_LOCKS, WeakValueDictionary())
    return locks.setdefault(format_mac(mac), _SessionLock())


def login_guard(hass: HomeAssistant, mac: str) -> Callable[[], bool]:
    """Renewals belong to the login that started them, even on the same entry and MAC."""
    lock = _session_lock(hass, mac)
    login = lock.login
    return lambda: lock.login == login


STAGED_LOGINS: HassKey[dict[str, str]] = HassKey(f"{DOMAIN}_staged_logins")

type SessionData = XiaomiCloudClientConfig | dict[str, Any]
UNSAVED_SESSIONS: HassKey[dict[str, SessionData]] = HassKey(f"{DOMAIN}_unsaved_sessions")
PENDING_SESSIONS: HassKey[dict[tuple[str, str], tuple[str, SessionData, str | None]]] = HassKey(f"{DOMAIN}_pending_sessions")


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


def owns_session(hass: HomeAssistant, entry: ConfigEntry, mac: str) -> bool:
    address = entry.data.get(CONF_MAC) or hass.data.get(STAGED_LOGINS, {}).get(entry.entry_id)
    return (
        hass.config_entries.async_get_entry(entry.entry_id) is entry
        and address is not None and format_mac(address) == format_mac(mac)
    )


def has_committed_owner(hass: HomeAssistant, mac: str, *, excluding: ConfigEntry | None = None) -> bool:
    staged = hass.data.get(STAGED_LOGINS, {})
    return any(
        entry is not excluding and entry.entry_id not in staged and owns_session(hass, entry, mac)
        for entry in hass.config_entries.async_entries(DOMAIN)
    )


def import_receipt(hass: HomeAssistant, mac: str) -> Store[dict[str, str]]:
    """Only the confirmed handoff can authorize a retry after restart."""
    return Store(hass, 1, f"{DOMAIN}_import_{format_mac(mac)}", private=True)


async def record_import(
    hass: HomeAssistant, entry: ConfigEntry, mac: str, original_id: str, *, current: Callable[[], bool] | None = None
) -> None:
    async with _session_lock(hass, mac):
        if not owns_session(hass, entry, mac) or hass.state is CoreState.stopping or (current and not current()):
            raise OSError("Import interrupted")
        receipt = {"entry": entry.entry_id, "original": original_id}
        await _finish(hass, import_receipt(hass, mac).async_save(receipt))
        if await import_receipt(hass, mac).async_load() != receipt:
            raise OSError("Import confirmation could not be verified")


def _retire_logins(hass: HomeAssistant, mac: str, lock: _SessionLock) -> None:
    lock.login += 1
    _clear_retries(hass, mac)


def _clear_retries(hass: HomeAssistant, mac: str) -> None:
    retries = hass.data.get(UNSAVED_SESSIONS, {})
    for peer in hass.config_entries.async_entries(DOMAIN):
        if owns_session(hass, peer, mac):
            retries.pop(peer.entry_id, None)


async def save_connector_config(
    hass: HomeAssistant, mac: str, config: SessionData, *,
    owner: ConfigEntry | None = None, adopting: bool = False, reauth: bool = False,
    current: Callable[[], bool] | None = None,
) -> bool:
    """Only initial setup saves without a registered owner. Preserve imported payloads verbatim."""
    lock = _session_lock(hass, mac)
    async with lock:
        if current is not None and not current():
            return False
        if owner is not None and hass.config_entries.async_get_entry(owner.entry_id) is not owner:
            return False
        previous = (owner.data.get(CONF_MAC) or hass.data.get(STAGED_LOGINS, {}).get(owner.entry_id)) if owner else None
        if owner is not None and not previous:
            return False
        switching = previous is not None and format_mac(previous) != format_mac(mac)
        if switching and not adopting:
            return False
        data = config if isinstance(config, dict) else {"connector_config": asdict(config)}
        if not isinstance(config, dict) and config.expiration is not None:
            data["connector_config"]["expiration"] = config.expiration.isoformat()
        store = session_store(hass, mac)

        explicit = adopting or reauth or owner is None
        backup = None
        if explicit and has_committed_owner(hass, mac):
            backup = await _finish(hass, store.async_load())
        submitted = False
        committed = False

        async def persist() -> None:
            nonlocal committed, submitted
            # HA defers shutdown saves until final write, outside this lock and after removal.
            if hass.state is CoreState.stopping:
                raise OSError("Session storage is stopping")
            submitted = True
            await store.async_save(data)
            # Store logs some write failures and returns normally. Read through a fresh instance.
            if await session_store(hass, mac).async_load() != data:
                raise OSError("Session write could not be verified")
            if explicit or any(
                peer.entry_id in hass.data.get(UNSAVED_SESSIONS, {}) and owns_session(hass, peer, mac)
                for peer in hass.config_entries.async_entries(DOMAIN)
            ):
                await import_receipt(hass, mac).async_remove()
            if owner is not None and not switching and owns_session(hass, owner, mac):
                if adopting or reauth:
                    _retire_logins(hass, mac, lock)
                else:
                    _clear_retries(hass, mac)
                committed = True

        async def rollback() -> None:
            if backup is not None and has_committed_owner(hass, mac):
                try:
                    if hass.state is not CoreState.stopping:
                        await store.async_save(backup)
                except Exception:
                    _LOGGER.warning("Could not write the previous login during rollback")
                try:
                    if await session_store(hass, mac).async_load() == backup:
                        return
                except Exception:
                    _LOGGER.warning("Could not verify the previous login during rollback")
                _LOGGER.error("Previous login could not be restored. Removing the unverified session")
                retries = hass.data.setdefault(UNSAVED_SESSIONS, {})
                for peer in hass.config_entries.async_entries(DOMAIN):
                    if peer.entry_id not in hass.data.get(STAGED_LOGINS, {}) and owns_session(hass, peer, mac):
                        retries.setdefault(peer.entry_id, backup)
            await store.async_remove()

        try:
            await _finish(hass, persist())
            if owner is None or (switching and hass.config_entries.async_get_entry(owner.entry_id) is owner):
                committed = True
                _retire_logins(hass, mac, lock)
                if owner is not None:
                    hass.data.get(UNSAVED_SESSIONS, {}).pop(owner.entry_id, None)
            return committed and (owner is None or switching or owns_session(hass, owner, mac))
        except asyncio.CancelledError as err:
            if committed and explicit:
                raise LoginCommitted from err
            raise
        finally:
            if committed and (owner is None or switching or owns_session(hass, owner, mac)):
                lock.revision += 1
            # A failed verification can follow a successful replacement of a peer's login.
            if explicit and submitted and not committed:
                await _finish(hass, rollback())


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
                await import_receipt(hass, mac).async_remove()

    await _finish(hass, remove())


def session_store(hass: HomeAssistant, mac: str) -> Store:
    """The stored Xiaomi session of one vacuum: `.storage/better_xiaomi_cloud_map_extractor_<mac>`.

    It holds the account password and session tokens, so it is written owner-only (`private`).
    """
    return Store(hass, STORAGE_VERSION, f"{DOMAIN}_{format_mac(mac)}", private=True)
