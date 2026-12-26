"""What an entry leaves behind: recorder rows, diagnostics after a failed setup, the stored session.

Covers the parts of an entry's life that no map test reaches: which attributes the recorder keeps,
diagnostics when setup never got to create the coordinator, the session file once the entry is
removed, and how the entry's objects print.
"""

from __future__ import annotations

import asyncio
from dataclasses import fields
from datetime import UTC, datetime, timedelta
from typing import Any
from unittest.mock import MagicMock, patch

import pytest
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import CONF_DEVICE_ID
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er
from homeassistant.setup import async_setup_component
from vacuum_map_parser_base.map_data import MapData, Room
from .harness import ClientSessionGenerator, get_diagnostics_for_config_entry, MockConfigEntry

from custom_components.better_xiaomi_cloud_map_extractor import to_configuration
from custom_components.better_xiaomi_cloud_map_extractor.connector.model import (
    XiaomiCloudMapExtractorConnectorStatus,
    XiaomiCloudMapExtractorData,
)
from custom_components.better_xiaomi_cloud_map_extractor.connector.xiaomi_cloud.renewal import SessionRenewal
from custom_components.better_xiaomi_cloud_map_extractor.connector.xiaomi_cloud.session import (
    XiaomiCloudClientConfig,
)
from custom_components.better_xiaomi_cloud_map_extractor.const import DOMAIN

from .cloud import stored_session, stored_session_data, vacuum_cloud
from .const import ENTRY_DATA, HOST, MAC, PASSWORD, TOKEN, USERNAME
from .original_entries import OPTIONS, SESSION

PACKAGE = f"custom_components.{DOMAIN}"
STORE_KEY = f"{DOMAIN}_{MAC}"


def _entry(hass: HomeAssistant, **data: Any) -> MockConfigEntry:
    entry = MockConfigEntry(
        domain=DOMAIN, unique_id=MAC, title="Living room vacuum", data={**ENTRY_DATA, **data}, options=OPTIONS
    )
    entry.add_to_hass(hass)
    return entry


async def test_recorder_skips_tokens_and_map_geometry(hass: HomeAssistant, map_connector: MagicMock) -> None:
    """The image and camera tokens rotate every few minutes; recording them grows the database."""
    map_connector.get_data.return_value = XiaomiCloudMapExtractorData(
        status=XiaomiCloudMapExtractorConnectorStatus.OK,
        map_image=b"png",
        last_update_timestamp=datetime(2026, 1, 1, 12, 0, tzinfo=UTC),
        last_successful_update_timestamp=datetime(2026, 1, 1, 12, 0, tzinfo=UTC),
    )
    entry = _entry(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    registry = er.async_get(hass)
    for registry_entry in er.async_entries_for_config_entry(registry, entry.entry_id):
        if registry_entry.disabled_by is not None:  # the camera is disabled by default
            registry.async_update_entity(registry_entry.entity_id, disabled_by=None)
    assert await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()

    states = {
        registry_entry.domain: hass.states.get(registry_entry.entity_id)
        for registry_entry in er.async_entries_for_config_entry(registry, entry.entry_id)
        if registry_entry.domain in {"image", "camera"}
    }
    assert set(states) == {"image", "camera"}
    for domain, state in states.items():
        assert state is not None, domain
        unrecorded = state.state_info["unrecorded_attributes"]
        assert {"access_token", "entity_picture"} <= unrecorded, domain
        assert {"rooms", "calibration_points", "path"} <= unrecorded, domain
        assert {"last_update_timestamp", "last_successful_update_timestamp"} <= unrecorded, domain


async def test_image_and_camera_give_the_card_the_same_map_attributes(
    hass: HomeAssistant, map_connector: MagicMock
) -> None:
    """The map card reads either entity; both describe the same map in the same shape."""
    calibration = [{"vacuum": {"x": 25500, "y": 25500}, "map": {"x": 10, "y": 20}}]
    map_data = MapData()
    map_data.rooms = {16: Room(1, 2, 3, 4, 16, "Kitchen")}
    map_data.calibration = lambda: calibration
    map_connector.get_data.return_value = XiaomiCloudMapExtractorData(
        status=XiaomiCloudMapExtractorConnectorStatus.OK,
        map_image=b"png",
        map_data=map_data,
        last_update_timestamp=datetime(2026, 1, 1, 12, 0, tzinfo=UTC),
        last_successful_update_timestamp=datetime(2026, 1, 1, 12, 0, tzinfo=UTC),
    )
    entry = _entry(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    registry = er.async_get(hass)
    camera = next(e for e in er.async_entries_for_config_entry(registry, entry.entry_id) if e.domain == "camera")
    registry.async_update_entity(camera.entity_id, disabled_by=None)
    assert await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()

    attributes = {}
    for registry_entry in er.async_entries_for_config_entry(registry, entry.entry_id):
        if registry_entry.domain in {"image", "camera"}:
            state = hass.states.get(registry_entry.entity_id)
            assert state is not None, registry_entry.domain
            attributes[registry_entry.domain] = {
                k: v for k, v in state.attributes.items()
                if k in {"calibration_points", "rooms", "last_update_timestamp", "last_successful_update_timestamp"}
            }
    assert attributes["image"] == attributes["camera"]
    assert attributes["image"]["calibration_points"] == calibration
    assert attributes["image"]["rooms"] == {16: {"x0": 1, "y0": 2, "x1": 3, "y1": 4, "number": 16, "name": "Kitchen"}}
    assert set(attributes["image"]) == {
        "calibration_points", "rooms", "last_update_timestamp", "last_successful_update_timestamp"
    }


async def test_diagnostics_after_setup_failed_before_the_coordinator(
    hass: HomeAssistant, hass_client: ClientSessionGenerator, map_connector: MagicMock
) -> None:
    """Diagnostics are most needed when setup fails; they must not answer HTTP 500 then."""
    entry = _entry(hass, **{CONF_DEVICE_ID: None})
    assert await async_setup_component(hass, "diagnostics", {})
    assert not await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.SETUP_ERROR

    diagnostics = await get_diagnostics_for_config_entry(hass, hass_client, entry)

    assert diagnostics["device_data"] is None
    assert diagnostics["config_entry_data"]["data"]["model"] == ENTRY_DATA["model"]
    assert diagnostics["config_entry_data"]["data"]["password"] == "**REDACTED**"
    context = diagnostics["health"]["context"]
    assert context["model"] == ENTRY_DATA["model"]
    assert context["coordinator_last_update_success"] is None
    assert context["status"] is None
    assert isinstance(context["active_repairs"], list)
    assert isinstance(context["failure_counters"], dict)


async def test_removing_the_entry_deletes_its_stored_session(
    hass: HomeAssistant, hass_storage: dict[str, Any], map_connector: MagicMock
) -> None:
    """The stored session holds the password and session tokens; it must not outlive the entry."""
    hass_storage[STORE_KEY] = {"version": 1, "key": STORE_KEY, "data": SESSION}
    entry = _entry(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    assert await hass.config_entries.async_remove(entry.entry_id)
    await hass.async_block_till_done()

    assert STORE_KEY not in hass_storage


async def test_session_store_is_private(hass: HomeAssistant) -> None:
    """Written with owner-only permissions, like Home Assistant's own credential stores."""
    from custom_components.better_xiaomi_cloud_map_extractor import store

    with patch.object(store, "Store", wraps=store.Store) as created:
        store.session_store(hass, MAC)

    assert created.call_args.kwargs["private"] is True


def test_configuration_objects_do_not_print_secrets() -> None:
    entry = MockConfigEntry(domain=DOMAIN, unique_id=MAC, data=ENTRY_DATA, options=OPTIONS)
    session = XiaomiCloudClientConfig.from_dict(SESSION["connector_config"])
    printed = f"{to_configuration(entry)!r} {session!r}"

    secrets = {"password": PASSWORD, "username": USERNAME, "token": TOKEN, "host": HOST}
    secrets |= {
        field.name: getattr(session, field.name)
        for field in fields(session)
        if field.name in {"password", "username", "service_token", "ssecurity", "pass_token"}
    }
    assert {name for name, value in secrets.items() if value and str(value) in printed} == set()
    assert "model" in printed  # the rest still prints, for debugging


async def test_each_entry_has_its_own_coordinator_name(hass: HomeAssistant, map_connector: MagicMock) -> None:
    """With two vacuums, "Error fetching … data" must say which one failed."""
    entry = _entry(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    name = entry.runtime_data.coordinator.name
    assert name != DOMAIN
    assert entry.title in name


@pytest.mark.usefixtures("no_map_parsing")
async def test_update_still_running_does_not_store_the_session_of_a_removed_entry(
    hass: HomeAssistant, hass_storage: dict[str, Any]
) -> None:
    """"Force map update" outlives the entry: the session it renews must not bring the password back."""
    session = stored_session(expires_in=timedelta(days=20))
    hass_storage[STORE_KEY] = stored_session_data(session)
    cloud = vacuum_cloud()
    cloud.valid_service_tokens.add("stored-service-token")
    entry = _entry(hass, **{CONF_DEVICE_ID: "428789378"})
    with patch(f"{PACKAGE}.async_create_clientsession", side_effect=lambda _hass: cloud.session_creator()):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
    coordinator = entry.runtime_data.coordinator

    cloud.valid_service_tokens.clear()
    cloud.pass_token_login()
    cloud.sts_issuing("renewed-service-token")
    renewing, removed = asyncio.Event(), asyncio.Event()
    renew = SessionRenewal.renew

    async def renew_after_removal(self: SessionRenewal) -> bool:
        renewing.set()
        await removed.wait()
        return await renew(self)

    with patch.object(SessionRenewal, "renew", renew_after_removal):
        update = asyncio.create_task(coordinator.force_update_data())
        await renewing.wait()
        await hass.config_entries.async_remove(entry.entry_id)
        removed.set()
        await asyncio.gather(update, return_exceptions=True)
        await hass.async_block_till_done()

    assert "renewed-service-token" in cloud.valid_service_tokens, "the session was renewed"
    assert STORE_KEY not in hass_storage
