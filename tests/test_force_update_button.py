"""The Force map update button is enabled and visible by default, including on upgraded installs."""

from __future__ import annotations

from unittest.mock import MagicMock

from homeassistant.components.button import DOMAIN as BUTTON_DOMAIN
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.better_xiaomi_cloud_map_extractor.const import DOMAIN

from .const import ENTRY_DATA, MAC
from .original_entries import OPTIONS

FORCE_UPDATE_UNIQUE_ID = f"{ENTRY_DATA['device_id']}_{BUTTON_DOMAIN}_force_update"


def _add_entry(hass: HomeAssistant) -> MockConfigEntry:
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id=MAC,
        title="Living room vacuum",
        data=ENTRY_DATA,
        options=OPTIONS,
    )
    entry.add_to_hass(hass)
    return entry


async def test_new_setup_enables_force_update_button_by_default(
    hass: HomeAssistant, map_connector: MagicMock
) -> None:
    """Fresh setup creates the Force map update button enabled and visible, while other extras stay disabled."""
    entry = _add_entry(hass)

    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    registry = er.async_get(hass)
    entity_id = registry.async_get_entity_id(BUTTON_DOMAIN, DOMAIN, FORCE_UPDATE_UNIQUE_ID)
    assert entity_id is not None
    reg_entry = registry.async_get(entity_id)
    assert reg_entry is not None
    assert reg_entry.disabled_by is None
    assert reg_entry.hidden_by is None
    assert hass.states.get(entity_id) is not None

    # Other optional entities remain disabled by default.
    auto_update_id = registry.async_get_entity_id(
        "switch", DOMAIN, f"{ENTRY_DATA['device_id']}_switch_auto_update"
    )
    assert auto_update_id is not None
    assert registry.async_get(auto_update_id).disabled_by is er.RegistryEntryDisabler.INTEGRATION


async def test_existing_install_reenables_integration_disabled_force_update_button(
    hass: HomeAssistant, map_connector: MagicMock
) -> None:
    """Upgrading an existing install re-enables and unhides an integration-disabled force_update button."""
    entry = _add_entry(hass)
    registry = er.async_get(hass)
    reg_entry = registry.async_get_or_create(
        BUTTON_DOMAIN,
        DOMAIN,
        FORCE_UPDATE_UNIQUE_ID,
        config_entry=entry,
        suggested_object_id="living_room_vacuum_force_update",
        disabled_by=er.RegistryEntryDisabler.INTEGRATION,
        hidden_by=er.RegistryEntryHider.INTEGRATION,
    )

    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    updated = registry.async_get(reg_entry.entity_id)
    assert updated is not None
    assert updated.disabled_by is None
    assert updated.hidden_by is None
    assert hass.states.get(reg_entry.entity_id) is not None


async def test_existing_install_preserves_user_disabled_force_update_button(
    hass: HomeAssistant, map_connector: MagicMock
) -> None:
    """A force_update button explicitly disabled by the user stays disabled on setup."""
    entry = _add_entry(hass)
    registry = er.async_get(hass)
    reg_entry = registry.async_get_or_create(
        BUTTON_DOMAIN,
        DOMAIN,
        FORCE_UPDATE_UNIQUE_ID,
        config_entry=entry,
        suggested_object_id="living_room_vacuum_force_update",
        disabled_by=er.RegistryEntryDisabler.USER,
        hidden_by=er.RegistryEntryHider.INTEGRATION,
    )

    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    updated = registry.async_get(reg_entry.entity_id)
    assert updated is not None
    assert updated.disabled_by is er.RegistryEntryDisabler.USER
    assert hass.states.get(reg_entry.entity_id) is None
