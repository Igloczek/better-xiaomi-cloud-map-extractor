"""The Force map update button is enabled and visible by default, including on upgraded installs."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import pytest
from homeassistant.components.button import DOMAIN as BUTTON_DOMAIN, SERVICE_PRESS
from homeassistant.const import ATTR_ENTITY_ID
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.better_xiaomi_cloud_map_extractor.connector.model import (
    XiaomiCloudMapExtractorConnectorStatus,
    XiaomiCloudMapExtractorData,
)
from custom_components.better_xiaomi_cloud_map_extractor.connector.utils.exceptions import (
    FailedConnectionException,
)
from custom_components.better_xiaomi_cloud_map_extractor.const import DOMAIN

from .const import ENTRY_DATA, MAC
from .original_entries import OPTIONS

FORCE_UPDATE_UNIQUE_ID = f"{ENTRY_DATA['device_id']}_{BUTTON_DOMAIN}_force_update"
TRANSLATIONS = json.loads(
    (Path(__file__).parents[1] / "custom_components/better_xiaomi_cloud_map_extractor/translations/en.json").read_text()
)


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


async def _setup_with_button(hass: HomeAssistant) -> tuple[MockConfigEntry, str]:
    entry = _add_entry(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    registry = er.async_get(hass)
    entity_id = registry.async_get_entity_id(BUTTON_DOMAIN, DOMAIN, FORCE_UPDATE_UNIQUE_ID)
    assert entity_id is not None
    return entry, entity_id


async def test_force_update_bypasses_debouncer_and_awaits_fetch(
    hass: HomeAssistant, map_connector: MagicMock
) -> None:
    """Pressing force_update right after a refresh bypasses the 10s debouncer and awaits the real fetch."""
    entry, entity_id = await _setup_with_button(hass)
    coordinator = entry.runtime_data.coordinator

    # Trigger a normal debounced refresh so HA's 10s debouncer cooldown is active.
    await coordinator.async_request_refresh()
    calls_before_press = map_connector.get_data.call_count

    fetch_started = asyncio.Event()
    allow_fetch_to_finish = asyncio.Event()

    async def slow_fetch() -> XiaomiCloudMapExtractorData:
        fetch_started.set()
        await allow_fetch_to_finish.wait()
        return XiaomiCloudMapExtractorData(
            status=XiaomiCloudMapExtractorConnectorStatus.OK,
            map_image=b"fresh-map",
        )

    map_connector.get_data = AsyncMock(side_effect=slow_fetch)

    press_task = hass.async_create_task(
        hass.services.async_call(
            BUTTON_DOMAIN,
            SERVICE_PRESS,
            {ATTR_ENTITY_ID: entity_id},
            blocking=True,
        )
    )

    # The fetch must start immediately (not deferred by the 10s debouncer).
    await asyncio.wait_for(fetch_started.wait(), timeout=2.0)
    assert not press_task.done()

    allow_fetch_to_finish.set()
    await asyncio.wait_for(press_task, timeout=2.0)

    assert calls_before_press >= 1
    map_connector.force_refresh.assert_called_once()
    map_connector.get_data.assert_awaited_once()
    assert coordinator.data.map_image == b"fresh-map"


async def test_force_update_raises_translated_error_when_fetch_fails(
    hass: HomeAssistant, map_connector: MagicMock
) -> None:
    """Pressing force_update when the download fails raises a translated HomeAssistantError."""
    _, entity_id = await _setup_with_button(hass)
    map_connector.get_data.side_effect = FailedConnectionException(TimeoutError())

    with pytest.raises(HomeAssistantError) as exc_info:
        await hass.services.async_call(
            BUTTON_DOMAIN,
            SERVICE_PRESS,
            {ATTR_ENTITY_ID: entity_id},
            blocking=True,
        )

    assert exc_info.value.translation_domain == DOMAIN
    assert exc_info.value.translation_key == "cloud_unavailable"
    assert exc_info.value.translation_key in TRANSLATIONS["exceptions"]


async def test_force_update_raises_fallback_error_for_untranslated_exception(
    hass: HomeAssistant, map_connector: MagicMock
) -> None:
    """When last_exception has no integration translation key, force_update raises force_update_failed."""
    entry, entity_id = await _setup_with_button(hass)
    coordinator = entry.runtime_data.coordinator

    async def fail_raw_refresh() -> None:
        coordinator.last_update_success = False
        coordinator.last_exception = RuntimeError("boom")

    coordinator.async_refresh = AsyncMock(side_effect=fail_raw_refresh)

    with pytest.raises(HomeAssistantError) as exc_info:
        await hass.services.async_call(
            BUTTON_DOMAIN,
            SERVICE_PRESS,
            {ATTR_ENTITY_ID: entity_id},
            blocking=True,
        )

    assert exc_info.value.translation_domain == DOMAIN
    assert exc_info.value.translation_key == "force_update_failed"
    assert exc_info.value.translation_placeholders == {"error": "boom"}
    assert "force_update_failed" in TRANSLATIONS["exceptions"]


@pytest.mark.parametrize(
    ("status", "expected_key"),
    [
        (XiaomiCloudMapExtractorConnectorStatus.FAILED_MAP_DOWNLOAD, "map_download_failed"),
        (XiaomiCloudMapExtractorConnectorStatus.FAILED_MAP_PARSING, "map_parse_failed"),
        (XiaomiCloudMapExtractorConnectorStatus.MAP_SAVING_DISABLED, "map_saving_disabled"),
        (XiaomiCloudMapExtractorConnectorStatus.MAP_ENCRYPTED, "map_encrypted"),
    ],
)
async def test_force_update_raises_translated_error_when_cached_map_download_fails(
    hass: HomeAssistant,
    map_connector: MagicMock,
    status: XiaomiCloudMapExtractorConnectorStatus,
    expected_key: str,
) -> None:
    """When the connector keeps a cached map after a download/parse failure, force_update still raises."""
    _, entity_id = await _setup_with_button(hass)
    map_connector.get_data.return_value = XiaomiCloudMapExtractorData(
        status=status,
        map_image=b"cached-map",
    )

    with pytest.raises(HomeAssistantError) as exc_info:
        await hass.services.async_call(
            BUTTON_DOMAIN,
            SERVICE_PRESS,
            {ATTR_ENTITY_ID: entity_id},
            blocking=True,
        )

    assert exc_info.value.translation_domain == DOMAIN
    assert exc_info.value.translation_key == expected_key
    assert expected_key in TRANSLATIONS["exceptions"]


async def test_force_update_succeeds_and_updates_map(
    hass: HomeAssistant, map_connector: MagicMock
) -> None:
    """Pressing force_update when the fetch succeeds completes cleanly and updates the map."""
    entry, entity_id = await _setup_with_button(hass)
    coordinator = entry.runtime_data.coordinator
    map_connector.get_data.return_value = XiaomiCloudMapExtractorData(
        status=XiaomiCloudMapExtractorConnectorStatus.OK,
        map_image=b"updated-map",
    )

    await hass.services.async_call(
        BUTTON_DOMAIN,
        SERVICE_PRESS,
        {ATTR_ENTITY_ID: entity_id},
        blocking=True,
    )

    map_connector.force_refresh.assert_called_once()
    assert coordinator.data.map_image == b"updated-map"


async def test_failed_force_refresh_clears_connector_flag() -> None:
    """A failed forced refresh is used once: it does not repeat at every later update."""
    from custom_components.better_xiaomi_cloud_map_extractor.connector import (
        XiaomiCloudMapExtractorConnector,
    )

    connector = XiaomiCloudMapExtractorConnector(MagicMock(), MagicMock(), None)
    connector.set_auto_updating(False)
    connector._vacuum_connector = MagicMock()
    connector._map_cache = XiaomiCloudMapExtractorData(
        map_data=MagicMock(),
        status=XiaomiCloudMapExtractorConnectorStatus.OK,
    )
    connector._get_map = AsyncMock(side_effect=FailedConnectionException(TimeoutError()))

    connector.force_refresh()
    with pytest.raises(FailedConnectionException):
        await connector.get_data()

    assert connector._get_map.await_count == 1
    await connector.get_data()  # auto update is off: the forced download is not repeated
    assert connector._get_map.await_count == 1
