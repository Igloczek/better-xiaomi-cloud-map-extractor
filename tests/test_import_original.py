"""Importing a vacuum set up in the original Xiaomi Cloud Map Extractor (`xiaomi_cloud_map_extractor`).

Every test runs over each shape of original entry alpha-24 leaves behind (tests/original_entries.py):
set up in its UI flow (unique_id = MAC), imported from v2 YAML (no unique_id, MAC in data), and
imported from v2 YAML when the cloud lookup failed (no MAC at all).
"""

from __future__ import annotations

from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
from homeassistant import config_entries
from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.setup import async_setup_component
from homeassistant.helpers import issue_registry as ir
from .harness import MockConfigEntry

from custom_components.better_xiaomi_cloud_map_extractor.flow import original as original_flow
from custom_components.better_xiaomi_cloud_map_extractor.const import DOMAIN, ORIGINAL_DOMAIN

from .const import ENTRY_DATA, HOST, MAC, PASSWORD, TOKEN, USERNAME
from .maps import shown_map
from .original_entries import (
    ALPHA24_ENTITIES,
    ENABLED,
    OPTIONS,
    SESSION,
    YAML,
    YAML_WITHOUT_MAC,
    OriginalShape,
    add_original,
    install_original,
)

OTHER_MAC = "11:22:33:44:55:66"
OTHER_HOST = "192.168.1.77"


async def _import_from_menu(hass: HomeAssistant, original: MockConfigEntry) -> dict:
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": config_entries.SOURCE_USER})
    assert result["type"] is FlowResultType.MENU
    assert result["menu_options"] == ["import_original", "auth_credentials", "auth_qr"]
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {"next_step_id": "import_original"})
    assert result["step_id"] == "import_original"
    return await hass.config_entries.flow.async_configure(result["flow_id"], {"original_entry": original.entry_id})


async def _menu_options(hass: HomeAssistant) -> list[str]:
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": config_entries.SOURCE_USER})
    hass.config_entries.flow.async_abort(result["flow_id"])
    return result["menu_options"]


def _entity_id(shape: OriginalShape, domain: str, key: str) -> str:
    if (domain, key) == ("sensor", "vacuum_room_name"):
        return "sensor.robot_room"
    return f"{domain}.living_room_vacuum_{key}"


async def test_import_keeps_settings_session_and_entity_ids(
    hass: HomeAssistant, hass_storage: dict[str, Any], map_connector: MagicMock, original_with_mac: OriginalShape
) -> None:
    shape = original_with_mac
    original = add_original(hass, hass_storage, shape)

    result = await _import_from_menu(hass, original)
    await hass.async_block_till_done()

    assert result["type"] is FlowResultType.CREATE_ENTRY
    entry = result["result"]
    assert entry.title == shape.title
    assert entry.unique_id == MAC
    assert dict(entry.data) == shape.data
    assert dict(entry.options) == OPTIONS
    assert entry.state is ConfigEntryState.LOADED
    if shape.has_session:
        assert hass_storage[f"{DOMAIN}_{MAC}"]["data"] == SESSION
    else:
        assert f"{DOMAIN}_{MAC}" not in hass_storage

    # All 26 entities moved with their entity ids and enabled state; none was created twice.
    registry = er.async_get(hass)
    for domain, key in ALPHA24_ENTITIES:
        moved = registry.async_get(_entity_id(shape, domain, key))
        assert (moved.platform, moved.config_entry_id, moved.unique_id) == (
            DOMAIN,
            entry.entry_id,
            f"{shape.device_id}_{domain}_{key}",
        )
        expected_enabled = (domain, key) in ENABLED or (domain, key) == ("button", "force_update")
        assert (moved.disabled_by is None) == expected_enabled, moved.entity_id
    assert len(er.async_entries_for_config_entry(registry, entry.entry_id)) == len(ALPHA24_ENTITIES) == 26
    assert er.async_entries_for_config_entry(registry, original.entry_id) == []
    assert hass.states.get("image.living_room_vacuum_live_map") is not None

    image = registry.async_get("image.living_room_vacuum_live_map")
    device = dr.async_get(hass).async_get(image.device_id)
    assert device.name_by_user == "Robot"
    assert device.config_entry_id == entry.entry_id
    assert device.identifiers == {(DOMAIN, shape.device_id)}
    assert len(dr.async_entries_for_config_entry(dr.async_get(hass), entry.entry_id)) == 1

    # The original entry is only disabled; its data and session file are left as they were.
    assert hass.config_entries.async_get_entry(original.entry_id) is original
    assert original.disabled_by is config_entries.ConfigEntryDisabler.USER
    assert dict(original.data) == shape.data
    assert original.unique_id == shape.unique_id
    if shape.has_session:
        assert hass_storage[f"{ORIGINAL_DOMAIN}_{MAC}"]["data"] == SESSION

    # Nothing is left to import.
    assert await _menu_options(hass) == ["auth_credentials", "auth_qr"]

    # Deleting the leftover original entry afterwards keeps everything that moved.
    assert await hass.config_entries.async_remove(original.entry_id)
    await hass.async_block_till_done()
    assert registry.async_get("image.living_room_vacuum_live_map").config_entry_id == entry.entry_id
    assert registry.async_get("sensor.robot_room") is not None
    assert dr.async_get(hass).async_get(image.device_id).name_by_user == "Robot"


async def test_import_without_mac_asks_to_log_in_once(
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
    map_connector: MagicMock,
    cloud_connector: MagicMock,
    no_store: AsyncMock,
) -> None:
    """The original's YAML import found no vacuum in the cloud, so the entry has no MAC or device id.

    It is offered and imported as it is; setup then asks to log in (reauth, one click with the
    stored credentials), which fills in the MAC, the device id and the unique id.
    """
    original = add_original(hass, hass_storage, YAML_WITHOUT_MAC)

    result = await _import_from_menu(hass, original)
    await hass.async_block_till_done()

    assert result["type"] is FlowResultType.CREATE_ENTRY
    entry = result["result"]
    assert entry.unique_id is None
    assert dict(entry.data) == YAML_WITHOUT_MAC.data
    assert entry.state is ConfigEntryState.SETUP_ERROR
    [reauth] = entry.async_get_active_flows(hass, {config_entries.SOURCE_REAUTH})
    assert await _menu_options(hass) == ["auth_credentials", "auth_qr"]

    result = await hass.config_entries.flow.async_configure(reauth["flow_id"], {})
    assert result["menu_options"][0] == "auth_saved_credentials"
    result = await hass.config_entries.flow.async_configure(
        reauth["flow_id"], {"next_step_id": "auth_saved_credentials"}
    )
    cloud_connector.login_with_credentials.assert_awaited_once_with(USERNAME, PASSWORD)
    await hass.async_block_till_done()

    # Reauth only logs in: the vacuum is found by its token, nothing else is asked.
    assert result["reason"] == "reauth_successful"
    assert entry.unique_id == MAC
    assert entry.data == {**ENTRY_DATA, "used_map_api": YAML_WITHOUT_MAC.data["used_map_api"]}
    assert entry.state is ConfigEntryState.LOADED
    assert await _menu_options(hass) == ["auth_credentials", "auth_qr"]
    assert hass.config_entries.async_get_entry(original.entry_id).data == YAML_WITHOUT_MAC.data


async def _load_original(hass: HomeAssistant, original: MockConfigEntry, shape: OriginalShape) -> None:
    install_original(hass)
    await hass.config_entries.async_setup(original.entry_id)
    await hass.async_block_till_done()
    if shape.has_entities:
        assert original.state is ConfigEntryState.LOADED
        assert hass.states.get("image.living_room_vacuum_live_map") is not None


async def test_import_while_the_original_is_installed_and_loaded(
    hass: HomeAssistant, hass_storage: dict[str, Any], map_connector: MagicMock, original_shape: OriginalShape
) -> None:
    """The Marketplace only uninstalls the original once its entries are deleted, and deleting an
    entry deletes its entities: the import must work while the original is installed and loaded.

    It disables the original entry (reversible), moves the device and entities with everything the
    user set on them, and loads the imported entry; the original can then be deleted.
    """
    map_connector.get_data.return_value = shown_map()
    shape = original_shape
    original = add_original(hass, hass_storage, shape)
    registry = er.async_get(hass)
    if shape.has_entities:
        registry.async_update_entity("image.living_room_vacuum_live_map", name="My map", icon="mdi:map")
        registry.async_update_entity_options("sensor.living_room_vacuum_rooms", "sensor", {"display_precision": 1})
        registry.async_update_entity("sensor.living_room_vacuum_walls", disabled_by=er.RegistryEntryDisabler.USER)
    await _load_original(hass, original, shape)
    before = {e.entity_id: e for e in er.async_entries_for_config_entry(registry, original.entry_id)}

    result = await _import_from_menu(hass, original)
    await hass.async_block_till_done()

    assert result["type"] is FlowResultType.CREATE_ENTRY
    entry = result["result"]
    assert original.disabled_by is config_entries.ConfigEntryDisabler.USER
    assert original.state is ConfigEntryState.NOT_LOADED
    assert dict(original.data) == shape.data
    assert dict(entry.data) == shape.data
    assert entry.unique_id == shape.mac

    # Without a MAC setup still asks to log in, so there is no map and the original is kept.
    issues = ir.async_get(hass)
    said, unsaid = ("left", "kept") if shape.has_entities else ("kept", "left")
    assert issues.async_get_issue(DOMAIN, f"original_{said}_{original.entry_id}") is not None
    assert issues.async_get_issue(DOMAIN, f"original_{unsaid}_{original.entry_id}") is None

    if shape.has_entities:
        assert entry.state is ConfigEntryState.LOADED
        moved = {e.entity_id: e for e in er.async_entries_for_config_entry(registry, entry.entry_id)}
        assert moved.keys() == before.keys() and len(moved) == 26
        for entity_id, old in before.items():
            new = moved[entity_id]
            assert (new.platform, new.unique_id) == (DOMAIN, old.unique_id)
            # Everything the user set stays; integration-disabled force_update is enabled by default here.
            expected_disabled = (
                None
                if entity_id == "button.living_room_vacuum_force_update"
                and old.disabled_by is er.RegistryEntryDisabler.INTEGRATION
                else old.disabled_by
            )
            assert (new.disabled_by, new.name, new.icon, new.device_id) == (
                expected_disabled, old.name, old.icon, old.device_id,
            ), entity_id
            # Loading adds this integration's own suggestions next to the user's options.
            for options_domain, options in old.options.items():
                assert new.options[options_domain].items() >= options.items(), entity_id
        assert moved["sensor.living_room_vacuum_walls"].disabled_by is er.RegistryEntryDisabler.USER
        assert moved["sensor.living_room_vacuum_rooms"].options["sensor"]["display_precision"] == 1
        assert hass.states.get("image.living_room_vacuum_live_map") is not None
        device = dr.async_get(hass).async_get(moved["image.living_room_vacuum_live_map"].device_id)
        assert (device.config_entry_id, device.disabled_by, device.name_by_user) == (entry.entry_id, None, "Robot")
        assert not [e for e in registry.entities.values() if e.entity_id.endswith("_2")]
    else:
        # Never set up by the original: nothing to move; logging in once fills in the vacuum.
        assert entry.state is ConfigEntryState.SETUP_ERROR

    # Deleting the disabled original afterwards keeps everything that moved, and the issue goes.
    assert await hass.config_entries.async_remove(original.entry_id)
    await hass.async_block_till_done()
    assert hass.config_entries.async_entries(ORIGINAL_DOMAIN) == []
    assert issues.async_get_issue(DOMAIN, f"original_{said}_{original.entry_id}") is None
    if shape.has_entities:
        assert {e.entity_id for e in er.async_entries_for_config_entry(registry, entry.entry_id)} == before.keys()
        assert dr.async_get(hass).async_get(device.id).name_by_user == "Robot"


async def test_reenabling_the_original_after_the_import_does_not_take_anything_back(
    hass: HomeAssistant, hass_storage: dict[str, Any], map_connector: MagicMock, original_with_mac: OriginalShape
) -> None:
    """The original then sets the vacuum up again next to this integration, under new entity ids."""
    original = add_original(hass, hass_storage, original_with_mac)
    await _load_original(hass, original, original_with_mac)
    entry = (await _import_from_menu(hass, original))["result"]
    await hass.async_block_till_done()

    assert await hass.config_entries.async_set_disabled_by(original.entry_id, None)
    await hass.async_block_till_done()

    assert entry.state is ConfigEntryState.LOADED
    registry = er.async_get(hass)
    image = registry.async_get("image.living_room_vacuum_live_map")
    assert (image.platform, image.config_entry_id) == (DOMAIN, entry.entry_id)
    assert len(er.async_entries_for_config_entry(registry, entry.entry_id)) == 26
    assert original.state is ConfigEntryState.LOADED
    assert registry.async_get("image.living_room_vacuum_live_map_2").platform == ORIGINAL_DOMAIN
    # Each integration keeps its own device for the vacuum.
    devices = dr.async_get(hass)
    ours = devices.async_get(image.device_id)
    [theirs] = dr.async_entries_for_config_entry(devices, original.entry_id)
    assert (ours.config_entry_id, ours.name_by_user) == (entry.entry_id, "Robot")
    assert theirs.id != ours.id
    assert hass.states.get("image.living_room_vacuum_live_map") is not None
    # Its issue no longer applies while it is enabled: the import is offered again only if removed here.
    assert ir.async_get(hass).async_get_issue(DOMAIN, f"original_left_{original.entry_id}") is None


async def test_entities_stay_with_an_enabled_original(
    hass: HomeAssistant, hass_storage: dict[str, Any], map_connector: MagicMock, original_with_mac: OriginalShape
) -> None:
    """A vacuum set up in both integrations without the import: setup must not take the original's entities."""
    original = add_original(hass, hass_storage, original_with_mac)
    await _load_original(hass, original, original_with_mac)
    entry = MockConfigEntry(domain=DOMAIN, unique_id=MAC, data=original_with_mac.data, options=OPTIONS)
    entry.add_to_hass(hass)

    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    image = er.async_get(hass).async_get("image.living_room_vacuum_live_map")
    assert (image.platform, image.config_entry_id) == (ORIGINAL_DOMAIN, original.entry_id)
    assert original.state is ConfigEntryState.LOADED
    assert hass.states.get("image.living_room_vacuum_live_map_2") is not None


async def test_menu_has_no_import_without_original_entries(hass: HomeAssistant) -> None:
    assert await _menu_options(hass) == ["auth_credentials", "auth_qr"]


async def test_remaining_original_vacuums_are_discovered(
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
    map_connector: MagicMock,
    original_shape: OriginalShape,
) -> None:
    """Once the integration runs, vacuums left in the original show up under Discovered."""
    original = add_original(hass, hass_storage, original_shape)
    await _load_original(hass, original, original_shape)
    imported = MockConfigEntry(
        domain=DOMAIN,
        unique_id=OTHER_MAC,
        data={**ENTRY_DATA, "host": OTHER_HOST, "mac": OTHER_MAC, "device_id": "987"},
        options=OPTIONS,
    )
    imported.add_to_hass(hass)

    assert await hass.config_entries.async_setup(imported.entry_id)
    await hass.async_block_till_done()

    flows = hass.config_entries.flow.async_progress_by_handler(DOMAIN)
    assert [(f["context"]["source"], f["context"].get("unique_id"), f["step_id"]) for f in flows] == [
        (config_entries.SOURCE_INTEGRATION_DISCOVERY, original_shape.mac, "import_original_confirm")
    ]

    result = await hass.config_entries.flow.async_configure(flows[0]["flow_id"], {})
    await hass.async_block_till_done()
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == original_shape.title
    assert result["result"].unique_id == original_shape.mac
    assert dict(result["result"].data) == original_shape.data
    assert original.disabled_by is config_entries.ConfigEntryDisabler.USER
    if original_shape.has_entities:
        image = er.async_get(hass).async_get("image.living_room_vacuum_live_map")
        assert (image.platform, image.config_entry_id) == (DOMAIN, result["result"].entry_id)


async def test_already_imported_original_is_not_offered_or_discovered(
    hass: HomeAssistant, hass_storage: dict[str, Any], map_connector: MagicMock, original_shape: OriginalShape
) -> None:
    add_original(hass, hass_storage, original_shape)
    # What the import creates: a copy of the original with its MAC (if any) as unique id.
    MockConfigEntry(domain=DOMAIN, unique_id=original_shape.mac, data=original_shape.data).add_to_hass(hass)

    assert await async_setup_component(hass, DOMAIN, {})
    await hass.async_block_till_done()

    assert await _menu_options(hass) == ["auth_credentials", "auth_qr"]
    discovered = hass.config_entries.flow.async_progress_by_handler(
        DOMAIN, match_context={"source": config_entries.SOURCE_INTEGRATION_DISCOVERY}
    )
    assert discovered == []


async def test_v2_yaml_with_the_new_platform_name_is_imported(
    hass: HomeAssistant, map_connector: MagicMock, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`camera: platform: better_xiaomi_cloud_map_extractor` replaces the original's v2 YAML."""
    monkeypatch.setattr(
        original_flow, "create_config_entry_data_from_yaml", AsyncMock(return_value=(ENTRY_DATA, OPTIONS, None))
    )
    yaml = {"platform": DOMAIN, "host": HOST, "token": TOKEN, "username": USERNAME, "password": PASSWORD}

    assert await async_setup_component(hass, "camera", {"camera": [yaml]})
    await hass.async_block_till_done()

    [entry] = hass.config_entries.async_entries(DOMAIN)
    assert dict(entry.data) == ENTRY_DATA
    original_flow.create_config_entry_data_from_yaml.assert_awaited_once()


async def test_v2_yaml_with_the_new_platform_name_takes_over_the_originals_yaml_entry(
    hass: HomeAssistant, hass_storage: dict[str, Any], map_connector: MagicMock, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The user renamed the YAML platform instead of using the import: one entry, same entity ids."""
    original = add_original(hass, hass_storage, YAML)
    monkeypatch.setattr(
        original_flow, "create_config_entry_data_from_yaml", AsyncMock(return_value=(YAML.data, OPTIONS, None))
    )
    yaml = {"platform": DOMAIN, "host": HOST, "token": TOKEN, "username": USERNAME, "password": PASSWORD}

    assert await async_setup_component(hass, "camera", {"camera": [yaml]})
    await hass.async_block_till_done()

    [entry] = hass.config_entries.async_entries(DOMAIN)
    assert entry.state is ConfigEntryState.LOADED
    registry = er.async_get(hass)
    image = registry.async_get("image.living_room_vacuum_live_map")
    assert (image.platform, image.config_entry_id) == (DOMAIN, entry.entry_id)
    assert len(er.async_entries_for_config_entry(registry, entry.entry_id)) == 26
    assert er.async_entries_for_config_entry(registry, original.entry_id) == []
    assert await _menu_options(hass) == ["auth_credentials", "auth_qr"]


async def test_v2_yaml_for_an_imported_vacuum_does_not_create_a_second_entry(
    hass: HomeAssistant, hass_storage: dict[str, Any], map_connector: MagicMock, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Imported from the original, then the YAML platform renamed too: no second entry, no login."""
    original = add_original(hass, hass_storage, YAML)
    await _import_from_menu(hass, original)
    await hass.async_block_till_done()
    monkeypatch.setattr(
        original_flow, "create_config_entry_data_from_yaml", AsyncMock(return_value=(YAML.data, OPTIONS, None))
    )
    yaml = {"platform": DOMAIN, "host": HOST, "token": TOKEN, "username": USERNAME, "password": PASSWORD}

    assert await async_setup_component(hass, "camera", {"camera": [yaml]})
    await hass.async_block_till_done()

    assert len(hass.config_entries.async_entries(DOMAIN)) == 1
    original_flow.create_config_entry_data_from_yaml.assert_not_awaited()


async def test_originals_imported_from_yaml_are_told_apart_by_host(
    hass: HomeAssistant, hass_storage: dict[str, Any]
) -> None:
    """The original titles every YAML-imported entry "Xiaomi Cloud Map Extractor"."""
    add_original(hass, hass_storage, YAML)
    second = MockConfigEntry(
        domain=ORIGINAL_DOMAIN,
        source=config_entries.SOURCE_IMPORT,
        title=YAML.title,
        data={**YAML.data, "host": OTHER_HOST, "mac": OTHER_MAC, "device_id": "987"},
        options=OPTIONS,
    )
    second.add_to_hass(hass)

    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": config_entries.SOURCE_USER})
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {"next_step_id": "import_original"})

    [selector] = result["data_schema"].schema.values()
    assert sorted(option["label"] for option in selector.config["options"]) == [
        f"Xiaomi Cloud Map Extractor ({HOST})",
        f"Xiaomi Cloud Map Extractor ({OTHER_HOST})",
    ]


def _unknown_format_original(hass: HomeAssistant, hass_storage: dict[str, Any]) -> MockConfigEntry:
    """An entry of another fork of the original, in a map format this version can't read."""
    import dataclasses

    from .original_entries import CONFIG_FLOW

    shape = dataclasses.replace(
        CONFIG_FLOW, data={**CONFIG_FLOW.data, "model": "xtl.vacuum.xm2216", "used_map_api": "NO_SUCH_FORMAT"}
    )
    return add_original(hass, hass_storage, shape)


async def test_original_in_an_unknown_map_format_is_not_offered_for_discovery(
    hass: HomeAssistant, hass_storage: dict[str, Any], map_connector: MagicMock
) -> None:
    """Importing it would disable a working map in the original for one that shows as unsupported."""
    original = _unknown_format_original(hass, hass_storage)

    assert await async_setup_component(hass, DOMAIN, {})
    await hass.async_block_till_done()

    assert hass.config_entries.flow.async_progress_by_handler(DOMAIN) == []
    assert original.disabled_by is None


async def test_menu_import_of_an_original_in_an_unknown_map_format_changes_nothing(
    hass: HomeAssistant, hass_storage: dict[str, Any], map_connector: MagicMock
) -> None:
    original = _unknown_format_original(hass, hass_storage)

    result = await _import_from_menu(hass, original)

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "original_unknown_map_format"
    assert result["description_placeholders"]["map_format"] == "NO_SUCH_FORMAT"
    assert original.disabled_by is None
    assert hass.config_entries.async_entries(DOMAIN) == []
    assert ir.async_get(hass).async_get_issue(DOMAIN, f"original_left_{original.entry_id}") is None


async def test_import_stops_if_destination_claimed_while_copy_waits(
    hass: HomeAssistant, hass_storage: dict, map_connector: MagicMock, monkeypatch: pytest.MonkeyPatch
) -> None:
    import asyncio

    from .original_entries import CONFIG_FLOW

    original = add_original(hass, hass_storage, CONFIG_FLOW)
    copying = asyncio.Event()
    resume = asyncio.Event()
    copy = original_flow.async_read_original_session

    async def copy_session(*args):
        copying.set()
        await resume.wait()
        return await copy(*args)

    monkeypatch.setattr(original_flow, "async_read_original_session", copy_session)
    importing = hass.async_create_task(_import_from_menu(hass, original))
    await copying.wait()
    MockConfigEntry(domain=DOMAIN, unique_id=None, data=ENTRY_DATA).add_to_hass(hass)
    resume.set()
    result = await importing
    assert f"{DOMAIN}_{MAC}" not in hass_storage
    assert original.disabled_by is None
    assert result["reason"] == "already_configured"


async def test_yaml_registration_during_disable_never_receives_original_session(
    hass: HomeAssistant, hass_storage: dict, map_connector: MagicMock, monkeypatch: pytest.MonkeyPatch
) -> None:
    from custom_components import better_xiaomi_cloud_map_extractor as integration
    from .original_entries import CONFIG_FLOW

    original = add_original(hass, hass_storage, CONFIG_FLOW)
    disable = integration.async_disable_original
    attempts = []

    async def disable_and_import(hass, entry):
        assert f"{DOMAIN}_import_{MAC}" in hass_storage
        assert f"{DOMAIN}_{MAC}" not in hass_storage
        await disable(hass, entry)
        attempts.append(await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": config_entries.SOURCE_IMPORT}, data={"host": HOST}
        ))

    monkeypatch.setattr(integration, "async_disable_original", disable_and_import)
    replacement = (await _import_from_menu(hass, original))["result"]
    assert replacement.state is ConfigEntryState.LOADED
    assert [attempt["type"] for attempt in attempts] == [FlowResultType.ABORT]
    assert hass.config_entries.async_entries(DOMAIN) == [replacement]
    assert hass_storage[f"{DOMAIN}_{MAC}"]["data"] == hass_storage[f"{ORIGINAL_DOMAIN}_{MAC}"]["data"]
    assert not hass.data.get(original_flow.PENDING_SESSIONS)


@pytest.mark.usefixtures("no_map_parsing")
async def test_import_uses_session_in_memory_when_save_fails(
    hass: HomeAssistant, hass_storage: dict, caplog: pytest.LogCaptureFixture
) -> None:
    from datetime import timedelta
    from unittest.mock import patch

    from custom_components import better_xiaomi_cloud_map_extractor as integration
    from custom_components.better_xiaomi_cloud_map_extractor.diagnostics import async_get_config_entry_diagnostics

    from .cloud import MAP_URL, device_listing, list_devices_in, stored_session, stored_session_data, vacuum_cloud
    from .original_entries import CONFIG_FLOW

    original = add_original(hass, hass_storage, CONFIG_FLOW)
    session = stored_session(expires_in=timedelta(days=20))
    hass_storage[f"{ORIGINAL_DOMAIN}_{MAC}"]["data"] = stored_session_data(session)["data"]
    cloud = vacuum_cloud()
    list_devices_in(cloud, "de", device_listing())
    cloud.valid_service_tokens.add(session.service_token)
    with (
        patch.object(integration, "async_create_clientsession", lambda _: cloud.session_creator()),
        patch.object(integration, "save_connector_config", side_effect=OSError("private detail")),
    ):
        result = await _import_from_menu(hass, original)

    entry = result["result"]
    assert entry.state is ConfigEntryState.LOADED
    assert len(cloud.calls(MAP_URL)) == 1
    assert cloud.password_login_count() == 0
    diagnostics = await async_get_config_entry_diagnostics(hass, entry)
    events = diagnostics["health"]["recent_events"]
    event = next(e for e in events if e["reason"] == "imported_session_save_failed")
    assert event["stage"] == "cloud_session"
    assert event["status"] == "degraded"
    assert event["detail"] == {"error_type": "OSError"}
    assert "private detail" not in str(diagnostics)
    assert "private detail" not in caplog.text

    assert entry.entry_id in hass.data[integration.UNSAVED_SESSIONS]
    await hass.config_entries.async_remove(entry.entry_id)
    assert not hass.data[integration.UNSAVED_SESSIONS]


async def test_closed_flow_cannot_stage_a_session_after_read(
    hass: HomeAssistant, hass_storage: dict, map_connector: MagicMock, monkeypatch: pytest.MonkeyPatch
) -> None:
    from .original_entries import CONFIG_FLOW

    original = add_original(hass, hass_storage, CONFIG_FLOW)
    read = original_flow.async_read_original_session

    async def close_during_read(*args):
        flow = hass.config_entries.flow
        active = next(f for f in flow.async_progress_by_handler(DOMAIN) if f["context"]["source"] == "user")
        flow.async_abort(active["flow_id"])
        return await read(*args)

    monkeypatch.setattr(original_flow, "async_read_original_session", close_during_read)
    result = await _import_from_menu(hass, original)
    assert result["type"] is FlowResultType.ABORT
    assert not hass.data.get(original_flow.PENDING_SESSIONS)
    assert original.disabled_by is None


@pytest.mark.parametrize("restart", [
    "normal", "removed", "unreadable", "missing", "reauth", "changed", "receipt", "host", "interrupted",
    "source_host", "source_options",
])
async def test_closing_import_discards_handoff_when_setup_never_starts(
    restart: str, map_connector: MagicMock, hass: HomeAssistant, hass_storage: dict, monkeypatch: pytest.MonkeyPatch
) -> None:
    from homeassistant.exceptions import ConfigEntryNotReady
    from custom_components import better_xiaomi_cloud_map_extractor as integration
    from .original_entries import CONFIG_FLOW

    original = add_original(hass, hass_storage, CONFIG_FLOW)

    async def unavailable(hass, entry):
        assert (entry.source, MAC) in hass.data[original_flow.PENDING_SESSIONS]
        raise ConfigEntryNotReady("Setup unavailable")

    setup = integration.async_setup_entry
    monkeypatch.setattr(integration, "async_setup_entry", unavailable)
    entry = (await _import_from_menu(hass, original))["result"]
    assert entry.state is ConfigEntryState.SETUP_RETRY
    assert not hass.data.get(original_flow.PENDING_SESSIONS)
    assert original.disabled_by is None
    assert f"{DOMAIN}_{MAC}" not in hass_storage
    monkeypatch.setattr(integration, "async_setup_entry", setup)
    if restart == "source_host":
        hass.config_entries.async_update_entry(original, data={**original.data, "host": OTHER_HOST})
    if restart == "source_options":
        hass.config_entries.async_update_entry(original, options={**original.options, "drawables": []})
    if restart == "host":
        hass.config_entries.async_update_entry(entry, data={**entry.data, "host": OTHER_HOST})
    if restart in ("reauth", "changed", "receipt"):
        from datetime import timedelta
        from .cloud import stored_session

        new = stored_session(expires_in=timedelta(days=10))
        operation = "record_import" if restart == "receipt" else "async_read_original_session"
        original_operation = getattr(integration, operation)

        async def change(*args, **kwargs):
            result = await original_operation(*args, **kwargs)
            if restart == "reauth":
                await integration.save_connector_config(hass, MAC, new, owner=entry, reauth=True)
            else:
                hass.config_entries.async_update_entry(original, data={**original.data, "mac": OTHER_MAC})
            return result

        monkeypatch.setattr(integration, operation, change)
    if restart == "interrupted":
        disable = integration.async_disable_original

        async def interrupt(*args):
            await disable(*args)
            raise ConfigEntryNotReady("Interrupted")

        with monkeypatch.context() as context:
            context.setattr(integration, "async_disable_original", interrupt)
            await hass.config_entries.async_reload(entry.entry_id)
        assert original.disabled_by is config_entries.ConfigEntryDisabler.USER
        await hass.config_entries.async_set_disabled_by(original.entry_id, None)
        hass.data[integration.UNSAVED_SESSIONS].clear()
    if restart == "removed":
        await hass.config_entries.async_remove(original.entry_id)
    elif restart == "missing":
        del hass_storage[f"{ORIGINAL_DOMAIN}_{MAC}"]
    elif restart == "unreadable":
        with monkeypatch.context() as context:
            context.setattr(integration, "async_read_original_session", AsyncMock(side_effect=OSError))
            await hass.config_entries.async_reload(entry.entry_id)
            assert entry.state is ConfigEntryState.SETUP_RETRY
            assert original.disabled_by is None
    await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    if restart == "reauth":
        assert await integration.restore_connector_config(hass, MAC) == new
        return
    if restart in ("removed", "missing", "changed", "receipt", "interrupted", "source_host", "source_options"):
        assert f"{DOMAIN}_{MAC}" not in hass_storage
        assert original.disabled_by is None
        return
    assert DOMAIN not in entry.discovery_keys
    assert original.disabled_by is config_entries.ConfigEntryDisabler.USER
    assert hass_storage[f"{DOMAIN}_{MAC}"]["data"] == hass_storage[f"{ORIGINAL_DOMAIN}_{MAC}"]["data"]
