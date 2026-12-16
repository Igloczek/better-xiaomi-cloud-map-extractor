from __future__ import annotations

import logging
from enum import Enum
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
from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.helpers.aiohttp_client import async_create_clientsession
from homeassistant.helpers.device_registry import format_mac
from vacuum_map_parser_base.config.color import ColorsPalette, SupportedColor
from vacuum_map_parser_base.config.drawable import Drawable
from vacuum_map_parser_base.config.image_config import ImageConfig, TrimConfig
from vacuum_map_parser_base.config.size import Sizes, Size
from vacuum_map_parser_base.config.text import Text

from .button import FORCE_UPDATE_KEY
from . import paused_map
from .switch import restored_off
from .connector import XiaomiCloudMapExtractorConnector
from .connector.model import XiaomiCloudMapExtractorConnectorConfiguration
from .connector.xiaomi_cloud.client import XiaomiCloudClientConfig
from .connector.vacuums.base.model import VacuumApi, unsupported_cause
from .const import (
    ORIGINAL_DOMAIN,
    CONF_SERVER,
    CONF_MAP_UPDATES,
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
    async_fill_unique_id,
    async_flag_leftover_originals,
    async_original_changed,
    importable_original_entries,
    unknown_map_format,
)
from .original_yaml import async_check_original_yaml, async_find_original_yaml, original_yaml_issue_id
from .issues import (
    async_check_format_upgrade,
    async_check_unsupported,
    async_clear_entry_state,
    async_warn_unknown_format,
    issue_ids,
)
from .store import remove_connector_config, restore_connector_config, save_connector_config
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


async def async_setup_entry(hass: HomeAssistant, entry: XiaomiCloudMapExtractorConfigEntry) -> bool:
    async_fill_unique_id(hass, entry)
    async_check_original_yaml(hass, entry)
    await async_adopt_original_entities(hass, entry)
    _async_enable_force_update_button(hass, entry)
    async_warn_unknown_format(hass, entry)
    async_check_format_upgrade(hass, entry)
    async_check_unsupported(hass, entry)
    xcme_configuration = to_configuration(entry)
    # Only a YAML import the cloud lookup failed for lacks the MAC, and to_configuration starts reauth for it.
    mac = xcme_configuration.mac
    assert mac is not None

    def session_creator() -> ClientSession:
        return async_create_clientsession(hass)

    unreadable_session: list[str] = []
    session_config = await restore_connector_config(hass, mac, unreadable_session.append)

    async def session_saver(config: XiaomiCloudClientConfig) -> None:
        # Renewed sessions and background logins must survive a restart, otherwise every restart
        # after the stored session expires means another password login (and another captcha).
        await save_connector_config(hass, mac, config)

    xcme_connector = XiaomiCloudMapExtractorConnector(
        session_creator, xcme_configuration, session_config, session_saver
    )
    for error_type in unreadable_session:
        xcme_connector.health.record(
            "cloud_session", "degraded", "stored_session_unreadable", {"error_type": error_type}
        )
    xcme_update_coordinator = XiaomiCloudMapExtractorDataUpdateCoordinator(hass, xcme_connector, entry)
    # Set before the first refresh so a reauth flow started by it can read why it was started.
    entry.runtime_data = XiaomiCloudMapExtractorRuntimeData(xcme_update_coordinator)
    if CONF_MAP_UPDATES in entry.options:
        snapshot = paused_map.PausedMap(hass, entry, xcme_connector.health)
        supported = paused_map.enabled(entry) and xcme_configuration.used_api is not VacuumApi.UNSUPPORTED
        if supported:
            xcme_update_coordinator.paused_map = snapshot
            xcme_connector.keep_map_when_paused = True
        if supported and restored_off(hass, xcme_configuration.device_id):
            xcme_connector.set_auto_updating(False)
            xcme_connector.restore_paused_map(await snapshot.restore())
        else:
            await snapshot.remove()
    await xcme_update_coordinator.async_config_entry_first_refresh()
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)

    entry.async_on_unload(entry.add_update_listener(async_reload_entry))
    return True


async def async_unload_entry(hass: HomeAssistant, entry: XiaomiCloudMapExtractorConfigEntry) -> bool:
    if not await hass.config_entries.async_unload_platforms(entry, PLATFORMS):
        return False
    if snapshot := entry.runtime_data.coordinator.paused_map:
        await snapshot.close()
    return True


async def async_remove_entry(hass: HomeAssistant, entry: XiaomiCloudMapExtractorConfigEntry) -> None:
    async_clear_entry_state(hass, entry.entry_id)
    for issue_id in issue_ids(entry.entry_id):
        ir.async_delete_issue(hass, DOMAIN, issue_id)
    ir.async_delete_issue(hass, DOMAIN, original_yaml_issue_id(entry))
    mac = entry.data.get(CONF_MAC)
    if mac and not any(
        other.data.get(CONF_MAC) and format_mac(other.data[CONF_MAC]) == format_mac(mac)
        for other in hass.config_entries.async_entries(DOMAIN)
        if other.entry_id != entry.entry_id
    ):
        # The stored session holds the password and session tokens; it must not outlive the entry.
        await remove_connector_config(hass, mac)
    await hass.async_add_executor_job(paused_map.snapshot_path(hass, entry).unlink, True)


async def async_reload_entry(hass: HomeAssistant, entry: XiaomiCloudMapExtractorConfigEntry) -> None:
    coordinator = entry.runtime_data.coordinator
    if (paused_map.enabled(entry) and not coordinator.paused_map and not coordinator.is_auto_updating()
        and coordinator.data is not None and coordinator.data.map_data_raw is not None):
        # Opting in while paused must capture the visible map before reload discards it.
        snapshot = paused_map.PausedMap(hass, entry, coordinator.connector.health)
        await snapshot.save(coordinator.data)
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


async def async_migrate_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Alpha-24 and earlier fork entries keep their one startup download."""
    if entry.version != 1:
        return False
    if entry.minor_version < 2:
        # Absence means off. Preserve imported options byte for byte until the user opts in.
        hass.config_entries.async_update_entry(entry, minor_version=2)
    return True
