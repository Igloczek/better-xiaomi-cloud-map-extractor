from __future__ import annotations

import logging
from enum import Enum
from types import MappingProxyType
from typing import Any

from aiohttp import ClientSession
from homeassistant.components.button import DOMAIN as BUTTON_DOMAIN
from homeassistant.const import (
    CONF_HOST,
    CONF_TOKEN,
    CONF_MAC,
    CONF_USERNAME,
    CONF_PASSWORD,
    CONF_MODEL,
    CONF_DEVICE_ID
)
from homeassistant.config_entries import (
    SIGNAL_CONFIG_ENTRY_CHANGED,
    SOURCE_IMPORT,
    SOURCE_INTEGRATION_DISCOVERY,
    ConfigEntry,
    ConfigEntryChange,
)
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers import discovery_flow
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers import issue_registry as ir
from homeassistant.helpers.typing import ConfigType
from homeassistant.exceptions import ConfigEntryAuthFailed, ConfigEntryNotReady, HomeAssistantError
from homeassistant.helpers.aiohttp_client import async_create_clientsession
from homeassistant.helpers.device_registry import format_mac
from vacuum_map_parser_base.config.color import ColorsPalette, SupportedColor
from vacuum_map_parser_base.config.drawable import Drawable
from vacuum_map_parser_base.config.image_config import ImageConfig, TrimConfig
from vacuum_map_parser_base.config.size import Sizes, Size
from vacuum_map_parser_base.config.text import Text

from .button import FORCE_UPDATE_KEY
from .connector import XiaomiCloudMapExtractorConnector
from .connector.model import XiaomiCloudMapExtractorConnectorConfiguration
from .connector.xiaomi_cloud.client import XiaomiCloudClientConfig
from .connector.vacuums.base.model import VacuumApi, unsupported_cause
from .const import (
    ORIGINAL_DOMAIN,
    CONF_SERVER,
    CONF_USED_MAP_API,
    PLATFORMS,
    CONF_SIZES,
    CONF_COLORS,
    CONF_DRAWABLES,
    CONF_IMAGE_CONFIG,
    CONF_IMAGE_CONFIG_SCALE,
    CONF_IMAGE_CONFIG_ROTATE,
    CONF_IMAGE_CONFIG_TRIM_LEFT,
    CONF_IMAGE_CONFIG_TRIM_RIGHT,
    CONF_IMAGE_CONFIG_TRIM_TOP,
    CONF_IMAGE_CONFIG_TRIM_BOTTOM,
    CONF_IMAGE_CONFIG_FIT_TO_EXPLORED,
    CONF_ROOM_COLORS,
    DOMAIN,
)
from .coordinator import XiaomiCloudMapExtractorDataUpdateCoordinator
from .migration import (
    async_adopt_original_entities,
    async_disable_original,
    async_fill_unique_id,
    async_flag_leftover_originals,
    async_follow_device_id,
    async_imported_entry_removed,
    async_link_original,
    async_recover_original_session,
    async_read_original_session,
    same_import_account,
    vacuum_mac,
    async_original_changed,
    entries_of_other_vacuums,
    importable_original_entries,
    unknown_map_format,
)
from .original_yaml import async_check_original_yaml, async_find_original_yaml, original_yaml_issue_id
from .issues import (
    async_check_format_upgrade,
    async_check_settings,
    async_check_unsupported,
    async_clear_entry_state,
    async_warn_unknown_format,
    issue_ids,
)
from .store import (
    PENDING_SESSIONS,
    STAGED_LOGINS,
    login_guard,
    import_receipt,
    record_import,
    has_committed_owner,
    owns_session,
    UNSAVED_SESSIONS,
    parse_session_data,
    remove_connector_config,
    restore_connector_config,
    save_connector_config,
)
from .types import XiaomiCloudMapExtractorConfigEntry, XiaomiCloudMapExtractorRuntimeData

_LOGGER = logging.getLogger(__name__)

CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Offer every vacuum still set up in the original integration under "Discovered"."""

    @callback
    def original_changed(change: ConfigEntryChange, changed: ConfigEntry) -> None:
        if changed.domain == ORIGINAL_DOMAIN:
            async_original_changed(hass, changed, removed=change is ConfigEntryChange.REMOVED)

    async_dispatcher_connect(hass, SIGNAL_CONFIG_ENTRY_CHANGED, original_changed)
    async_find_original_yaml(hass, config)
    async_flag_leftover_originals(hass)

    for original in importable_original_entries(hass):
        if unknown_map_format(original) is not None:
            continue
        discovery_flow.async_create_flow(
            hass,
            DOMAIN,
            context={"source": SOURCE_INTEGRATION_DISCOVERY},
            data={"entry_id": original.entry_id},
        )
    return True


@callback
def _async_enable_force_update_button(
    hass: HomeAssistant, entry: XiaomiCloudMapExtractorConfigEntry
) -> None:
    """Re-enable the force_update button when it was only disabled or hidden by the integration."""
    device_id = entry.data.get(CONF_DEVICE_ID)
    if not device_id:
        return
    expected_unique_id = f"{device_id}_{BUTTON_DOMAIN}_{FORCE_UPDATE_KEY}"
    registry = er.async_get(hass)
    for entity_entry in er.async_entries_for_config_entry(registry, entry.entry_id):
        if entity_entry.domain != BUTTON_DOMAIN or entity_entry.unique_id != expected_unique_id:
            continue
        if entity_entry.disabled_by is er.RegistryEntryDisabler.USER:
            continue
        updates: dict[str, Any] = {}
        if entity_entry.disabled_by is er.RegistryEntryDisabler.INTEGRATION:
            updates["disabled_by"] = None
        if entity_entry.hidden_by is er.RegistryEntryHider.INTEGRATION:
            updates["hidden_by"] = None
        if updates:
            registry.async_update_entity(entity_entry.entity_id, **updates)


async def _prepare_import(hass: HomeAssistant, entry: ConfigEntry, address: str, errors: list[str]) -> None:
    pending = hass.data.get(PENDING_SESSIONS, {}).pop((entry.source, format_mac(address)), None)
    keys = entry.discovery_keys.get(DOMAIN)
    retries = hass.data.setdefault(UNSAVED_SESSIONS, {})
    if pending is not None and pending[2] is not None:
        original_id = pending[2]
    elif keys and isinstance(keys[0].key, tuple) and len(keys[0].key) == 2:
        original_id = keys[0].key[0]
    else:
        return
    source = hass.config_entries.async_get_entry(original_id)
    current = login_guard(hass, address)

    def valid() -> bool:
        return (
            current() and owns_session(hass, entry, address)
            and (not keys or (
                source is not None and source is hass.config_entries.async_get_entry(original_id)
                and source.domain == ORIGINAL_DOMAIN and vacuum_mac(source) == format_mac(address)
                and keys[0].key == (source.entry_id, source.modified_at.isoformat())
                and same_import_account(source, entry)
            ))
        )

    def consume_confirmation() -> None:
        if keys and owns_session(hass, entry, address):
            remaining = {k: v for k, v in entry.discovery_keys.items() if k != DOMAIN}
            hass.config_entries.async_update_entry(entry, discovery_keys=MappingProxyType(remaining))

    if not valid():
        consume_confirmation()
        return
    try:
        session = pending[1] if pending else await async_read_original_session(hass, address)
    except (HomeAssistantError, OSError) as err:
        raise ConfigEntryNotReady("Could not read the original login. Check Home Assistant storage") from err
    if session is None or not valid():
        consume_confirmation()
        return
    # Leave the original enabled until either the confirmation or the session survives a restart.
    try:
        await record_import(hass, entry, address, original_id, current=valid)
    except (HomeAssistantError, OSError) as err:
        errors.append(type(err).__name__)
        try:
            await save_connector_config(hass, address, session, owner=entry, current=valid)
        except (HomeAssistantError, OSError) as failure:
            raise ConfigEntryNotReady("Could not save the import. Check Home Assistant storage") from failure
    # HA records both changes together. Never persist a disabled source with permission to disable it again.
    consume_confirmation()
    if valid():
        retries[entry.entry_id] = session
        if source is not None:
            await async_disable_original(hass, source)


async def async_setup_entry(hass: HomeAssistant, entry: XiaomiCloudMapExtractorConfigEntry) -> bool:
    if entry.entry_id in hass.data.get(STAGED_LOGINS, {}):
        raise ConfigEntryNotReady("Waiting for the first login to finish")
    unreadable_session: list[str] = []
    yaml_session = None
    if address := entry.data.get(CONF_MAC):
        if entry.source == SOURCE_IMPORT:
            yaml_session = hass.data.get(PENDING_SESSIONS, {}).pop((entry.source, format_mac(address)), None)
            yaml_current = login_guard(hass, address)
        else:
            await _prepare_import(hass, entry, address, unreadable_session)
    async_fill_unique_id(hass, entry)
    async_check_original_yaml(hass, entry, entries_of_other_vacuums(hass, entry))
    async_link_original(hass, entry)
    await async_adopt_original_entities(hass, entry)
    async_follow_device_id(hass, entry)
    _async_enable_force_update_button(hass, entry)
    async_warn_unknown_format(hass, entry)
    async_check_format_upgrade(hass, entry)
    async_check_unsupported(hass, entry)
    async_check_settings(hass, entry)
    settings = entry.data
    xcme_configuration = to_configuration(entry)
    # Only a YAML import the cloud lookup failed for lacks the MAC, and to_configuration starts reauth for it.
    mac = xcme_configuration.mac
    assert mac is not None

    def session_creator() -> ClientSession:
        return async_create_clientsession(hass)

    current = login_guard(hass, mac)
    if yaml_session is not None and address and yaml_current() and owns_session(hass, entry, address):
        hass.data.setdefault(UNSAVED_SESSIONS, {})[entry.entry_id] = yaml_session[1]
    imported = hass.data.get(UNSAVED_SESSIONS, {}).get(entry.entry_id)
    session_config = None
    if imported is None:
        try:
            receipt = await import_receipt(hass, mac).async_load()
            if isinstance(receipt, dict) and receipt.get("entry") == entry.entry_id:
                recovered = await async_recover_original_session(hass, entry, mac, receipt.get("original", ""))
                if recovered is not None and current() and owns_session(hass, entry, mac):
                    imported = recovered
                    hass.data.setdefault(UNSAVED_SESSIONS, {})[entry.entry_id] = imported
        except (HomeAssistantError, OSError) as err:
            unreadable_session.append(type(err).__name__)
        if imported is None:
            current = login_guard(hass, mac)
            try:
                session_config = await restore_connector_config(hass, mac, unreadable_session.append)
            except (HomeAssistantError, OSError) as err:
                unreadable_session.append(type(err).__name__)
    if imported is not None:
        session_config = parse_session_data(imported, unreadable_session.append)

    async def session_saver(config: XiaomiCloudClientConfig) -> None:
        # Renewed sessions and background logins must survive a restart, otherwise every restart
        # after the stored session expires means another password login (and another captcha).
        try:
            await save_connector_config(hass, mac, config, owner=entry, current=current)
        except Exception:
            if current() and owns_session(hass, entry, mac):
                hass.data.setdefault(UNSAVED_SESSIONS, {})[entry.entry_id] = config
            raise

    xcme_connector = XiaomiCloudMapExtractorConnector(
        session_creator, xcme_configuration, session_config, session_saver
    )
    if imported is not None:
        try:
            await save_connector_config(
                hass, mac, imported, owner=entry,
                current=lambda: current() and hass.data.get(UNSAVED_SESSIONS, {}).get(entry.entry_id) is imported,
            )
        except Exception as err:
            error_type = type(err).__name__
            xcme_connector.health.record(
                "cloud_session", "degraded", "imported_session_save_failed", {"error_type": error_type}
            )
            _LOGGER.warning("Could not save the imported session (%s). Using it in memory", error_type)
    for error_type in unreadable_session:
        xcme_connector.health.record(
            "cloud_session", "degraded", "stored_session_unreadable", {"error_type": error_type}
        )
    xcme_update_coordinator = XiaomiCloudMapExtractorDataUpdateCoordinator(hass, xcme_connector, entry, settings)
    # Set before the first refresh so a reauth flow started by it can read why it was started.
    entry.runtime_data = XiaomiCloudMapExtractorRuntimeData(xcme_update_coordinator)
    await xcme_update_coordinator.async_config_entry_first_refresh()
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)

    entry.async_on_unload(entry.add_update_listener(async_reload_entry))
    return True


async def async_unload_entry(hass: HomeAssistant, entry: XiaomiCloudMapExtractorConfigEntry) -> bool:
    return await hass.config_entries.async_unload_platforms(entry, PLATFORMS)


async def async_remove_entry(hass: HomeAssistant, entry: XiaomiCloudMapExtractorConfigEntry) -> None:
    async_clear_entry_state(hass, entry.entry_id)
    for issue_id in issue_ids(entry.entry_id):
        ir.async_delete_issue(hass, DOMAIN, issue_id)
    ir.async_delete_issue(hass, DOMAIN, original_yaml_issue_id(entry))
    hass.data.get(UNSAVED_SESSIONS, {}).pop(entry.entry_id, None)
    async_imported_entry_removed(hass, entry)
    mac = entry.data.get(CONF_MAC) or hass.data.get(STAGED_LOGINS, {}).get(entry.entry_id)
    if mac and not has_committed_owner(hass, mac, excluding=entry):
        # The stored session holds the password and session tokens; it must not outlive the entry.
        await remove_connector_config(hass, mac)


async def async_reload_entry(hass: HomeAssistant, entry: XiaomiCloudMapExtractorConfigEntry) -> None:
    await hass.config_entries.async_reload(entry.entry_id)


def to_configuration(entry: XiaomiCloudMapExtractorConfigEntry) -> XiaomiCloudMapExtractorConnectorConfiguration:
    host = entry.data[CONF_HOST]
    token = entry.data[CONF_TOKEN]
    device_id = entry.data[CONF_DEVICE_ID]
    if device_id is None:
        # Imported from YAML while the cloud lookup failed: logging in once fills in the device.
        raise ConfigEntryAuthFailed(translation_domain=DOMAIN, translation_key="vacuum_not_looked_up")
    model = entry.data[CONF_MODEL]
    mac = entry.data[CONF_MAC]
    username = entry.data[CONF_USERNAME]
    password = entry.data[CONF_PASSWORD]
    server = entry.data[CONF_SERVER]
    used_api = VacuumApi.configured(entry.data[CONF_USED_MAP_API], model)

    scale = entry.options[CONF_IMAGE_CONFIG][CONF_IMAGE_CONFIG_SCALE]
    rotate = entry.options[CONF_IMAGE_CONFIG][CONF_IMAGE_CONFIG_ROTATE]
    trim_left = entry.options[CONF_IMAGE_CONFIG][CONF_IMAGE_CONFIG_TRIM_LEFT]
    trim_right = entry.options[CONF_IMAGE_CONFIG][CONF_IMAGE_CONFIG_TRIM_RIGHT]
    trim_top = entry.options[CONF_IMAGE_CONFIG][CONF_IMAGE_CONFIG_TRIM_TOP]
    trim_bottom = entry.options[CONF_IMAGE_CONFIG][CONF_IMAGE_CONFIG_TRIM_BOTTOM]
    image_config = ImageConfig(scale, rotate, TrimConfig(trim_left, trim_right, trim_top, trim_bottom))
    fit_to_explored = entry.options[CONF_IMAGE_CONFIG].get(CONF_IMAGE_CONFIG_FIT_TO_EXPLORED, False)

    # Options written by a newer parser or another fork may name keys the installed parser doesn't
    # know: they are skipped with one warning instead of failing setup.
    unknown: list[str] = []
    colors = ColorsPalette(
        {color: tuple(v) for k, v in entry.options[CONF_COLORS].items()
         if (color := _known(SupportedColor, k, unknown)) is not None},
        {k: tuple(v) for k, v in entry.options[CONF_ROOM_COLORS].items()},
    )
    drawables = [
        drawable for e in entry.options[CONF_DRAWABLES]
        if (drawable := _known(Drawable, e, unknown)) is not None
    ]
    sizes = Sizes({
        size: v for k, v in entry.options[CONF_SIZES].items()
        if (size := _known(Size, k, unknown)) is not None
    })
    if unknown:
        _LOGGER.warning(
            "Skipping map options this version doesn't know (%s); open the options to save them again",
            ", ".join(sorted(unknown)),
        )
    texts: list[Text] = []

    return XiaomiCloudMapExtractorConnectorConfiguration(
        host=host,
        token=token,
        username=username,
        password=password,
        server=server,
        used_api=used_api,
        device_id=device_id,
        mac=mac,
        model=model,
        image_config=image_config,
        colors=colors,
        drawables=drawables,
        sizes=sizes,
        texts=texts,
        fit_to_explored=fit_to_explored,
        unsupported_cause=unsupported_cause(entry.data[CONF_USED_MAP_API], model),
    )


def _known[E: Enum](kind: type[E], value: Any, unknown: list[str]) -> E | None:
    try:
        return kind(value)
    except ValueError:
        unknown.append(str(value))
        return None
