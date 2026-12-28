"""After an import, the original's entry is described as kept until the imported entry shows a map.

Deleting the original before that leaves nothing to go back to when the first map fails, so the
Repairs issue that says to delete it (`original_left_<entry_id>`) waits for a real map; until then
`original_kept_<entry_id>` says to keep it and what to do when no map comes. The state is worked out
anew at each start, so users who imported with an earlier version get the same treatment.
"""

from __future__ import annotations

import dataclasses
import json
from datetime import timedelta
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from homeassistant import config_entries
from homeassistant.config_entries import ConfigEntry, ConfigEntryDisabler, ConfigEntryState
from homeassistant.core import HomeAssistant
from homeassistant.helpers import discovery_flow
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers import issue_registry as ir
from homeassistant.setup import async_setup_component
from homeassistant.util import dt as dt_util

import custom_components.better_xiaomi_cloud_map_extractor as integration
from custom_components.better_xiaomi_cloud_map_extractor import async_setup, to_configuration
from custom_components.better_xiaomi_cloud_map_extractor.connector import XiaomiCloudMapExtractorConnector
from custom_components.better_xiaomi_cloud_map_extractor.connector.model import (
    XiaomiCloudMapExtractorConnectorStatus as Status,
)
from custom_components.better_xiaomi_cloud_map_extractor.connector.model import XiaomiCloudMapExtractorData
from custom_components.better_xiaomi_cloud_map_extractor.connector.utils.exceptions import (
    CaptchaRequiredException,
    CloudRefusedException,
    DeviceNotFoundException,
    EncryptedMapUnsupportedException,
    FailedConnectionException,
    FailedLoginException,
    InvalidCredentialsException,
    InvalidDeviceTokenException,
    MapSavingDisabledException,
    RetryLaterException,
    TwoFactorAuthRequiredException,
    VacuumUnreachableException,
)
from custom_components.better_xiaomi_cloud_map_extractor.connector.vacuums.base.vacuum_base import BaseXiaomiCloudVacuum
from custom_components.better_xiaomi_cloud_map_extractor.connector.vacuums.vacuum_roborock import RoborockCloudVacuum
from custom_components.better_xiaomi_cloud_map_extractor.connector.vacuums.vacuum_viomi import ViomiCloudVacuum
from custom_components.better_xiaomi_cloud_map_extractor.connector.xiaomi_cloud.client import (
    XiaomiCloudClient,
    XiaomiCloudDeviceInfo,
)
from custom_components.better_xiaomi_cloud_map_extractor.const import DOMAIN, ORIGINAL_DOMAIN
from custom_components.better_xiaomi_cloud_map_extractor.coordinator import XiaomiCloudMapExtractorDataUpdateCoordinator
from custom_components.better_xiaomi_cloud_map_extractor.migration import (
    async_disable_original,
    async_flag_leftover_originals,
    original_label,
)

from .const import ENTRY_DATA, MAC, TOKEN
from .entries import make_device
from .harness import MockConfigEntry, async_fire_time_changed
from .maps import empty_map, shown_map
from .original_entries import (
    ALL_SHAPES,
    CONFIG_FLOW,
    OPTIONS,
    YAML,
    YAML_WITHOUT_MAC,
    OriginalShape,
    add_original,
    install_original,
)

OTHER_MAC = "11:22:33:44:55:66"
OTHER_TOKEN = "f" * 32
OTHER_DATA = {**ENTRY_DATA, "host": "192.168.1.77", "mac": OTHER_MAC, "device_id": "987", "token": OTHER_TOKEN}
OTHER_VACUUM = make_device(device_id="987", token=OTHER_TOKEN, mac=OTHER_MAC, local_ip="192.168.1.77")

NO_MAP = {
    "download_failed": XiaomiCloudMapExtractorData(status=Status.FAILED_MAP_DOWNLOAD, map_requested=True),
    "parse_failed": XiaomiCloudMapExtractorData(status=Status.FAILED_MAP_PARSING, map_requested=True),
    "unsupported_placeholder": XiaomiCloudMapExtractorData(status=Status.UNSUPPORTED_MODEL, map_data=empty_map()),
    "empty_map": XiaomiCloudMapExtractorData(status=Status.OK, map_data=empty_map()),
    "cloud_down": FailedConnectionException(TimeoutError()),
    "login_refused": FailedLoginException(),
}


def _answers(connector: MagicMock, outcome: XiaomiCloudMapExtractorData | Exception) -> None:
    connector.get_data.side_effect = outcome if isinstance(outcome, Exception) else None
    connector.get_data.return_value = outcome


async def _import(hass: HomeAssistant, original: ConfigEntry) -> ConfigEntry:
    flow = hass.config_entries.flow
    result = await flow.async_init(DOMAIN, context={"source": config_entries.SOURCE_USER})
    result = await flow.async_configure(result["flow_id"], {"next_step_id": "import_original"})
    result = await flow.async_configure(result["flow_id"], {"original_entry": original.entry_id})
    await hass.async_block_till_done()
    return result["result"]


async def _next_update(hass: HomeAssistant) -> None:
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(minutes=10))
    await hass.async_block_till_done(wait_background_tasks=True)


def _said(hass: HomeAssistant, original: ConfigEntry) -> str | None:
    """What Repairs says about the original's entry: "kept", "left" (delete it) or nothing."""
    issues = ir.async_get(hass)
    active = [
        said
        for said in ("kept", "left")
        if (issue := issues.async_get_issue(DOMAIN, f"original_{said}_{original.entry_id}")) and issue.active
    ]
    assert len(active) <= 1, "Repairs says both to keep and to delete the original"
    return active[0] if active else None


@pytest.mark.parametrize("outcome", NO_MAP.values(), ids=NO_MAP)
async def test_the_original_is_kept_until_the_first_map(
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
    map_connector: MagicMock,
    original_with_mac: OriginalShape,
    outcome: XiaomiCloudMapExtractorData | Exception,
) -> None:
    _answers(map_connector, outcome)
    original = add_original(hass, hass_storage, original_with_mac)

    entry = await _import(hass, original)

    assert original.disabled_by is ConfigEntryDisabler.USER
    assert _said(hass, original) == "kept"

    # The map comes much later, after a reload.
    _answers(map_connector, shown_map())
    await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    assert _said(hass, original) == "left"

    # A failure after the first map takes the advice back neither at an update nor at a reload.
    _answers(map_connector, outcome)
    await _next_update(hass)
    assert _said(hass, original) == "left"
    await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    assert _said(hass, original) == "left"


async def test_a_first_map_from_a_later_update_brings_the_advice(
    hass: HomeAssistant, hass_storage: dict[str, Any], map_connector: MagicMock, original_with_mac: OriginalShape
) -> None:
    _answers(map_connector, NO_MAP["download_failed"])
    original = add_original(hass, hass_storage, original_with_mac)
    entry = await _import(hass, original)
    assert entry.state is ConfigEntryState.LOADED
    await _next_update(hass)
    assert _said(hass, original) == "kept"

    _answers(map_connector, shown_map())
    await _next_update(hass)

    assert _said(hass, original) == "left"


@pytest.mark.parametrize("outcome", [NO_MAP["cloud_down"], NO_MAP["login_refused"]], ids=["cloud_down", "login"])
async def test_a_restart_waits_for_a_map_again(
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
    map_connector: MagicMock,
    original_with_mac: OriginalShape,
    outcome: Exception,
) -> None:
    """Also what a user who imported with an earlier version, and saw its repair, gets on updating."""
    original = add_original(hass, hass_storage, original_with_mac)
    await hass.config_entries.async_set_disabled_by(original.entry_id, ConfigEntryDisabler.USER)
    entry = MockConfigEntry(domain=DOMAIN, unique_id=MAC, data=original_with_mac.data, options=OPTIONS)
    entry.add_to_hass(hass)
    _answers(map_connector, outcome)

    assert await async_setup_component(hass, DOMAIN, {})
    await hass.async_block_till_done()
    assert _said(hass, original) == "kept"

    _answers(map_connector, shown_map())
    await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    assert _said(hass, original) == "left"


async def test_each_vacuum_waits_for_its_own_map(
    hass: HomeAssistant, hass_storage: dict[str, Any], map_connector: MagicMock, original_with_mac: OriginalShape
) -> None:
    original = add_original(hass, hass_storage, original_with_mac)
    other = MockConfigEntry(domain="xiaomi_cloud_map_extractor", unique_id=OTHER_MAC, data=OTHER_DATA, options=OPTIONS)
    other.add_to_hass(hass)
    _answers(map_connector, NO_MAP["download_failed"])
    await _import(hass, original)
    other_entry = await _import(hass, other)
    assert (_said(hass, original), _said(hass, other)) == ("kept", "kept")

    _answers(map_connector, shown_map())
    map_connector.map_source = OTHER_VACUUM
    await hass.config_entries.async_reload(other_entry.entry_id)
    await hass.async_block_till_done()

    assert (_said(hass, original), _said(hass, other)) == ("kept", "left")


async def test_an_original_without_mac_is_kept_until_the_login_brings_a_map(
    hass: HomeAssistant, hass_storage: dict[str, Any], map_connector: MagicMock
) -> None:
    """Its import asks to log in, which fills in the MAC the original's entry lacks."""
    original = add_original(hass, hass_storage, YAML_WITHOUT_MAC)
    entry = await _import(hass, original)
    assert entry.state is ConfigEntryState.SETUP_ERROR
    assert _said(hass, original) == "kept"

    _answers(map_connector, shown_map())
    hass.config_entries.async_update_entry(entry, unique_id=MAC, data=ENTRY_DATA)
    await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()

    assert _said(hass, original) == "left"


async def _imported_without_mac_and_moved(hass: HomeAssistant, original: ConfigEntry) -> ConfigEntry:
    """Imported without a MAC; logging in filled it in and saved the new address the cloud lists."""
    entry = await _import(hass, original)
    hass.config_entries.async_update_entry(entry, unique_id=MAC, data={**ENTRY_DATA, "host": "192.168.1.200"})
    return entry


@pytest.mark.parametrize("then", ["map", "removed"])
async def test_an_original_without_mac_follows_its_entry_to_a_new_address(
    hass: HomeAssistant, hass_storage: dict[str, Any], map_connector: MagicMock, then: str
) -> None:
    original = add_original(hass, hass_storage, YAML_WITHOUT_MAC)
    entry = await _imported_without_mac_and_moved(hass, original)
    assert _said(hass, original) == "kept"

    if then == "map":
        _answers(map_connector, shown_map())
        await hass.config_entries.async_reload(entry.entry_id)
    else:
        await hass.config_entries.async_remove(entry.entry_id)
    await hass.async_block_till_done()

    assert _said(hass, original) == ("left" if then == "map" else None)


async def _log_in(hass: HomeAssistant, entry: ConfigEntry, cloud_values: str | None) -> None:
    """The login an import without a MAC asks for. The user picks the only vacuum the account lists when
    the token does not find it, then uses or keeps the values the cloud lists."""
    flow = hass.config_entries.flow
    [reauth] = entry.async_get_active_flows(hass, {config_entries.SOURCE_REAUTH})
    await flow.async_configure(reauth["flow_id"], {})
    result = await flow.async_configure(reauth["flow_id"], {"next_step_id": "auth_saved_credentials"})
    if result.get("step_id") == "select_vacuum":
        [field] = result["data_schema"].schema
        [option] = result["data_schema"].schema[field].config["options"]
        result = await flow.async_configure(reauth["flow_id"], {str(field): option["value"]})
    if cloud_values is not None:
        assert result["step_id"] == "reauth_cloud_changed"
        result = await flow.async_configure(reauth["flow_id"], {"next_step_id": f"reauth_cloud_{cloud_values}"})
    assert result["reason"] == "reauth_successful"
    await hass.async_block_till_done()


@pytest.mark.parametrize(
    ("listed", "cloud_values", "said"),
    [
        (make_device(token=TOKEN.upper()), None, "left"),
        (make_device(local_ip="192.168.1.200"), "use", "left"),
        (make_device(local_ip="192.168.1.200"), "keep", "left"),
        (OTHER_VACUUM, "use", None),
        (OTHER_VACUUM, "keep", None),
        (make_device(token="e" * 32), "use", None),
    ],
    ids=["found", "moved_use", "moved_keep", "another_use", "another_keep", "new_token_unproven"],
)
async def test_after_a_login_without_mac_only_the_originals_own_vacuum_brings_the_advice(
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
    map_connector: MagicMock,
    cloud_connector: MagicMock,
    no_store: AsyncMock,
    listed: XiaomiCloudDeviceInfo,
    cloud_values: str | None,
    said: str | None,
) -> None:
    original = add_original(hass, hass_storage, YAML_WITHOUT_MAC)
    entry = await _import(hass, original)
    assert _said(hass, original) == "kept"
    cloud_connector.get_devices.return_value = [listed]
    map_connector.map_source = listed
    _answers(map_connector, shown_map())

    await _log_in(hass, entry, cloud_values)

    assert entry.state is ConfigEntryState.LOADED
    assert _said(hass, original) == said


# What login, Reconfigure, the repairs and adding a vacuum over an entry without unique id can store.
SETTINGS = {
    "unchanged": {},
    "other_address": {"host": OTHER_DATA["host"]},
    "other_token": {"token": OTHER_TOKEN},
    "other_address_and_token": {"host": OTHER_DATA["host"], "token": OTHER_TOKEN},
    "other_vacuum": OTHER_DATA,
}


@pytest.mark.parametrize("shape", ALL_SHAPES, ids=lambda shape: shape.name)
@pytest.mark.parametrize("settings", SETTINGS.values(), ids=SETTINGS)
@pytest.mark.parametrize("restarted", [False, True], ids=["same_run", "after_a_restart"])
@pytest.mark.parametrize("source", [OTHER_VACUUM, None, "own"], ids=["other_map", "uncertain_map", "own_map"])
async def test_only_a_map_surely_of_the_originals_vacuum_advises_to_delete_it(
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
    map_connector: MagicMock,
    shape: OriginalShape,
    settings: dict[str, Any],
    restarted: bool,
    source: XiaomiCloudDeviceInfo | str | None,
) -> None:
    """Whatever the imported entry's settings became, and whether or not Home Assistant restarted."""
    _answers(map_connector, NO_MAP["download_failed"])
    original = add_original(hass, hass_storage, shape)
    if restarted:
        await hass.config_entries.async_set_disabled_by(original.entry_id, ConfigEntryDisabler.USER)
        entry = MockConfigEntry(domain=DOMAIN, data={**ENTRY_DATA, **settings}, options=OPTIONS)
        entry.add_to_hass(hass)
        assert await async_setup_component(hass, DOMAIN, {})
    else:
        entry = await _import(hass, original)
        hass.config_entries.async_update_entry(entry, data={**ENTRY_DATA, **settings})
    await hass.async_block_till_done()
    flagged = _said(hass, original)
    assert flagged in ("kept", None) and (restarted or flagged == "kept")

    map_connector.map_source = make_device() if source == "own" else source
    _answers(map_connector, shown_map())
    await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()

    assert _said(hass, original) == ("left" if source == "own" and flagged else None)
    assert original.disabled_by is ConfigEntryDisabler.USER


@pytest.mark.parametrize("restarted", [False, True], ids=["same_run", "after_a_restart"])
async def test_a_made_up_token_shared_by_two_vacuums_gives_no_advice(
    hass: HomeAssistant, hass_storage: dict[str, Any], map_connector: MagicMock, restarted: bool
) -> None:
    """v2 YAML needs a token even where none is used, so users repeat one; the cloud never lists it."""
    shape = dataclasses.replace(YAML_WITHOUT_MAC, data={**YAML_WITHOUT_MAC.data, "token": "0" * 32})
    original = add_original(hass, hass_storage, shape)
    other = MockConfigEntry(
        domain=DOMAIN, unique_id=OTHER_MAC, data={**OTHER_DATA, "token": "0" * 32}, options=OPTIONS
    )
    other.add_to_hass(hass)
    if restarted:
        await hass.config_entries.async_set_disabled_by(original.entry_id, ConfigEntryDisabler.USER)
        assert await async_setup_component(hass, DOMAIN, {})
    else:
        await _import(hass, original)

    map_connector.map_source = OTHER_VACUUM
    _answers(map_connector, shown_map())
    await hass.config_entries.async_reload(other.entry_id)
    await hass.async_block_till_done()

    assert _said(hass, original) == (None if restarted else "kept")


@pytest.mark.parametrize(
    ("platform", "token", "certain"),
    [
        (RoborockCloudVacuum, TOKEN.upper(), True),
        (RoborockCloudVacuum, OTHER_TOKEN, False),
        (ViomiCloudVacuum, OTHER_TOKEN, True),
    ],
    ids=["roborock", "roborock_with_another_token", "map_from_the_cloud"],
)
async def test_the_connector_names_the_vacuum_its_maps_are_of(
    platform: type[BaseXiaomiCloudVacuum], token: str, certain: bool
) -> None:
    """A Roborock names its map on the LAN, so another one's address and token would show that one's map."""
    entry = MockConfigEntry(domain=DOMAIN, data={**ENTRY_DATA, "token": token}, options=OPTIONS)
    config = to_configuration(entry)
    config.used_api = platform.vacuum_platform()
    connector = XiaomiCloudMapExtractorConnector(MagicMock(), config, None)
    assert connector.map_source is None and connector.listed_vacuum is None

    listed = make_device()
    client = MagicMock(spec=XiaomiCloudClient, get_device_details=AsyncMock(return_value=listed))
    connector._vacuum = await connector._initialize(client)

    assert connector.map_source is (listed if certain else None)
    assert connector.listed_vacuum is listed


@pytest.mark.parametrize("restarted", [False, True], ids=["same_run", "after_a_restart"])
async def test_another_vacuum_at_the_old_address_does_not_speak_for_an_original_without_mac(
    hass: HomeAssistant, hass_storage: dict[str, Any], map_connector: MagicMock, restarted: bool
) -> None:
    original = add_original(hass, hass_storage, YAML_WITHOUT_MAC)
    other = MockConfigEntry(
        domain=DOMAIN, unique_id=OTHER_MAC, data={**OTHER_DATA, "host": original.data["host"]}, options=OPTIONS
    )
    _answers(map_connector, NO_MAP["download_failed"])
    if restarted:
        await hass.config_entries.async_set_disabled_by(original.entry_id, ConfigEntryDisabler.USER)
        other.add_to_hass(hass)
        assert await async_setup_component(hass, DOMAIN, {})
    else:
        await _imported_without_mac_and_moved(hass, original)
        other.add_to_hass(hass)
        await hass.config_entries.async_setup(other.entry_id)
    await hass.async_block_till_done()

    _answers(map_connector, shown_map())
    map_connector.map_source = OTHER_VACUUM
    await hass.config_entries.async_reload(other.entry_id)
    await hass.async_block_till_done()
    assert _said(hass, original) == (None if restarted else "kept")

    await hass.config_entries.async_remove(other.entry_id)
    await hass.async_block_till_done()
    assert _said(hass, original) == (None if restarted else "kept")


@pytest.mark.parametrize("first", [NO_MAP["download_failed"], shown_map()], ids=["before_the_map", "after_the_map"])
async def test_removing_the_imported_entry_withdraws_what_was_said(
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
    map_connector: MagicMock,
    original_with_mac: OriginalShape,
    first: XiaomiCloudMapExtractorData,
) -> None:
    """The original's entry is the only setup left then, so nothing may call it no longer needed.

    Going back works as the repair says: enabling it creates its entities again, with default ids.
    """
    install_original(hass)
    _answers(map_connector, first)
    original = add_original(hass, hass_storage, original_with_mac)
    entry = await _import(hass, original)
    assert _said(hass, original) is not None

    await hass.config_entries.async_remove(entry.entry_id)
    await hass.async_block_till_done()
    assert _said(hass, original) is None

    assert await hass.config_entries.async_set_disabled_by(original.entry_id, None)
    await hass.async_block_till_done()
    assert original.state is ConfigEntryState.LOADED
    registry = er.async_get(hass)
    assert registry.async_get("image.living_room_vacuum_live_map").config_entry_id == original.entry_id

    # Imported again: it waits for a map again.
    _answers(map_connector, NO_MAP["download_failed"])
    await _import(hass, original)
    assert _said(hass, original) == "kept"


@pytest.mark.parametrize("change", ["enable", "enable_uninstalled", "delete"])
async def test_enabling_or_deleting_the_original_while_it_is_kept_withdraws_the_issue(
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
    map_connector: MagicMock,
    original_with_mac: OriginalShape,
    change: str,
) -> None:
    if change == "enable":
        install_original(hass)
    _answers(map_connector, NO_MAP["download_failed"])
    original = add_original(hass, hass_storage, original_with_mac)
    await _import(hass, original)

    if change == "delete":
        await hass.config_entries.async_remove(original.entry_id)
    else:
        await hass.config_entries.async_set_disabled_by(original.entry_id, None)
    await hass.async_block_till_done()
    if change != "enable_uninstalled":  # the minimum Home Assistant announces it only when the entry loads
        assert _said(hass, original) is None

    _answers(map_connector, shown_map())
    await _next_update(hass)
    assert _said(hass, original) is None


async def test_nothing_is_said_about_a_disabled_original_that_was_never_imported(
    hass: HomeAssistant, hass_storage: dict[str, Any], map_connector: MagicMock, original_with_mac: OriginalShape
) -> None:
    """The user ignored the discovered vacuum and disabled the original: it does not run here."""
    original = add_original(hass, hass_storage, original_with_mac)
    await hass.config_entries.async_set_disabled_by(original.entry_id, ConfigEntryDisabler.USER)
    MockConfigEntry(domain=DOMAIN, unique_id=MAC, source=config_entries.SOURCE_IGNORE).add_to_hass(hass)

    assert await async_setup_component(hass, DOMAIN, {})
    await hass.async_block_till_done()

    assert _said(hass, original) is None


async def test_nothing_is_said_when_the_vacuum_was_added_at_another_address_instead_of_imported(
    hass: HomeAssistant, hass_storage: dict[str, Any], map_connector: MagicMock
) -> None:
    """The disabled original still holds the only copy of its settings."""
    original = add_original(hass, hass_storage, YAML_WITHOUT_MAC)
    await hass.config_entries.async_set_disabled_by(original.entry_id, ConfigEntryDisabler.USER)
    entry = MockConfigEntry(
        domain=DOMAIN, unique_id=MAC, data={**ENTRY_DATA, "host": "192.168.1.200"}, options=OPTIONS
    )
    entry.add_to_hass(hass)
    map_connector.map_source = make_device(local_ip="192.168.1.200")
    _answers(map_connector, shown_map())

    assert await async_setup_component(hass, DOMAIN, {})
    await hass.async_block_till_done()

    assert entry.state is ConfigEntryState.LOADED
    assert _said(hass, original) is None


async def test_an_original_that_still_has_its_entities_is_never_advised_away(
    hass: HomeAssistant, hass_storage: dict[str, Any], map_connector: MagicMock
) -> None:
    """The vacuum was added here next to the running original, so the same entities exist twice:
    deleting the original would delete the ones dashboards and automations use."""
    install_original(hass)
    original = add_original(hass, hass_storage, CONFIG_FLOW)
    entry = MockConfigEntry(domain=DOMAIN, unique_id=MAC, data=ENTRY_DATA, options=OPTIONS)
    entry.add_to_hass(hass)
    _answers(map_connector, NO_MAP["download_failed"])
    assert await async_setup_component(hass, DOMAIN, {})
    await hass.async_block_till_done()
    await hass.config_entries.async_set_disabled_by(original.entry_id, ConfigEntryDisabler.USER)

    async_flag_leftover_originals(hass)  # what a restart does before it sets the entry up again
    assert _said(hass, original) == "kept"
    _answers(map_connector, shown_map())
    await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()

    assert entry.state is ConfigEntryState.LOADED
    assert _said(hass, original) is None
    registry = er.async_get(hass)
    assert registry.async_get("image.living_room_vacuum_live_map").config_entry_id == original.entry_id


async def test_an_original_holding_another_vacuums_settings_is_not_advised_away(
    hass: HomeAssistant, hass_storage: dict[str, Any], map_connector: MagicMock
) -> None:
    """alpha-24 lets a vacuum added at a used address replace that entry's data, but not its unique id."""
    shape = dataclasses.replace(CONFIG_FLOW, data={**CONFIG_FLOW.data, **OTHER_DATA})
    original = add_original(hass, hass_storage, shape)
    for mac in (MAC, OTHER_MAC):
        key = f"{ORIGINAL_DOMAIN}_{mac}"
        hass_storage[key] = {"version": 1, "key": key, "data": {"connector_config": {}}}
    _answers(map_connector, shown_map())

    await _import(hass, original)
    assert f"{DOMAIN}_{MAC}" not in hass_storage
    assert f"{DOMAIN}_{OTHER_MAC}" not in hass_storage

    assert original.disabled_by is ConfigEntryDisabler.USER
    assert _said(hass, original) is None


@pytest.mark.parametrize("said", ["kept", "left"])
async def test_the_issue_tells_apart_originals_with_the_same_title(
    hass: HomeAssistant, hass_storage: dict[str, Any], map_connector: MagicMock, said: str
) -> None:
    """Every vacuum the original imported from YAML is titled like the integration."""
    _answers(map_connector, shown_map() if said == "left" else NO_MAP["download_failed"])
    original = add_original(hass, hass_storage, YAML)

    await _import(hass, original)

    issue = ir.async_get(hass).async_get_issue(DOMAIN, f"original_{said}_{original.entry_id}")
    assert issue is not None and issue.translation_placeholders is not None
    assert issue.translation_placeholders["name"] == f"{original.title} ({original.data['host']})"


def test_an_original_without_an_address_is_named_by_its_title() -> None:
    original = MockConfigEntry(domain=ORIGINAL_DOMAIN, title="Upstairs", data={"mac": MAC})
    assert original_label(original) == "Upstairs"


async def test_removing_the_imported_entry_before_its_first_setup_withdraws_the_issue(
    hass: HomeAssistant, hass_storage: dict[str, Any], original_shape: OriginalShape
) -> None:
    original = add_original(hass, hass_storage, original_shape)
    await async_disable_original(hass, original)
    entry = MockConfigEntry(domain=DOMAIN, unique_id=original_shape.mac, data=original_shape.data, options=OPTIONS)
    entry.add_to_hass(hass)
    assert _said(hass, original) == "kept"

    await hass.config_entries.async_remove(entry.entry_id)

    assert _said(hass, original) is None


async def test_another_entry_for_the_same_vacuum_does_not_speak_for_the_import(
    hass: HomeAssistant, hass_storage: dict[str, Any], map_connector: MagicMock
) -> None:
    """Added by hand at its new address, then imported too: the import, which has the settings, waits for a login."""
    original = add_original(hass, hass_storage, YAML_WITHOUT_MAC)
    by_hand = MockConfigEntry(
        domain=DOMAIN, unique_id=MAC, data={**ENTRY_DATA, "host": "192.168.1.200"}, options=OPTIONS
    )
    by_hand.add_to_hass(hass)
    await _import(hass, original)
    _answers(map_connector, shown_map())

    await hass.config_entries.async_reload(by_hand.entry_id)
    await hass.async_block_till_done()

    assert by_hand.state is ConfigEntryState.LOADED
    assert _said(hass, original) == "kept"


async def _advised(hass: HomeAssistant, original: ConfigEntry, connector: MagicMock) -> ConfigEntry:
    """Imported, and a map of its vacuum was shown."""
    _answers(connector, shown_map())
    entry = await _import(hass, original)
    hass.config_entries.async_update_entry(entry, unique_id=MAC, data=ENTRY_DATA)
    await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    assert _said(hass, original) == "left"
    return entry


async def test_pointed_back_at_the_originals_vacuum_nothing_is_said_until_the_next_start(
    hass: HomeAssistant, hass_storage: dict[str, Any], map_connector: MagicMock, original_shape: OriginalShape
) -> None:
    original = add_original(hass, hass_storage, original_shape)
    entry = await _advised(hass, original, map_connector)

    for data, vacuum in ((OTHER_DATA, OTHER_VACUUM), (ENTRY_DATA, make_device())):
        map_connector.map_source = map_connector.listed_vacuum = vacuum
        hass.config_entries.async_update_entry(entry, data=data)
        await hass.async_block_till_done()
        assert _said(hass, original) is None

    async_flag_leftover_originals(hass)
    assert _said(hass, original) == "kept"
    await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    assert _said(hass, original) == "left"


INCOMPLETE = dataclasses.replace(make_device(), mac=None, token=None)
# What Xiaomi Cloud lists for the entry, and the vacuum the map is surely of (`map_source`).
LISTINGS = {
    "own": (make_device(), make_device()),
    "own_uncertain_map": (make_device(), None),
    "another": (OTHER_VACUUM, OTHER_VACUUM),
    "another_uncertain_map": (OTHER_VACUUM, None),
    "incomplete": (INCOMPLETE, INCOMPLETE),
    "none": (None, None),
}
UPDATES = {
    "map": shown_map(),
    **NO_MAP,
    "map_not_uploaded": XiaomiCloudMapExtractorData(status=Status.FAILED_MAP_DOWNLOAD, map_not_uploaded=True),
    "two_factor": TwoFactorAuthRequiredException("https://example.com", "context"),
    "captcha": CaptchaRequiredException("https://example.com", b""),
    "wrong_password": InvalidCredentialsException(),
    "login_waits": RetryLaterException(60),
    "cloud_refused": CloudRefusedException(426),
    "device_not_found": DeviceNotFoundException(),
    "lan_token_refused": InvalidDeviceTokenException(),
    "lan_unreachable": VacuumUnreachableException("DeviceException"),
    "map_saving_off": MapSavingDisabledException(),
    "map_encrypted": EncryptedMapUnsupportedException("example.vacuum.model"),
    "bug": RuntimeError("bug"),
}


@pytest.mark.parametrize("shape", [CONFIG_FLOW, YAML_WITHOUT_MAC], ids=lambda shape: shape.name)
@pytest.mark.parametrize("before", ["kept", "left"])
@pytest.mark.parametrize("listing", LISTINGS)
@pytest.mark.parametrize("update", UPDATES)
async def test_what_is_said_after_every_update(
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
    map_connector: MagicMock,
    shape: OriginalShape,
    before: str,
    listing: str,
    update: str,
) -> None:
    """Giving the advice needs a map surely of the original's vacuum; withdrawing it needs only a listing
    of another vacuum, whatever comes of the update."""
    original = add_original(hass, hass_storage, shape)
    if before == "left":
        entry = await _advised(hass, original, map_connector)
    else:
        _answers(map_connector, NO_MAP["download_failed"])
        entry = await _import(hass, original)
        hass.config_entries.async_update_entry(entry, unique_id=MAC, data=ENTRY_DATA)
        await hass.config_entries.async_reload(entry.entry_id)
        await hass.async_block_till_done()
    assert _said(hass, original) == before

    map_connector.listed_vacuum, map_connector.map_source = LISTINGS[listing]
    _answers(map_connector, UPDATES[update])
    await entry.runtime_data.coordinator.async_refresh()

    if before == "left":
        expected = None if listing.startswith("another") else "left"
    elif update == "map":
        expected = "left" if listing == "own" else None
    else:
        expected = "kept"
    assert _said(hass, original) == expected


@pytest.mark.parametrize(
    ("before", "listed"), [("kept", make_device()), ("left", OTHER_VACUUM)], ids=["not_given", "not_withdrawn"]
)
async def test_an_update_that_ends_after_the_entry_changed_says_nothing(
    hass: HomeAssistant, hass_storage: dict[str, Any], map_connector: MagicMock, before: str, listed: XiaomiCloudDeviceInfo
) -> None:
    """Reconfigure stored another vacuum while the update ran: its listing and map are of the one before."""
    original = add_original(hass, hass_storage, CONFIG_FLOW)
    if before == "left":
        entry = await _advised(hass, original, map_connector)
    else:
        _answers(map_connector, NO_MAP["download_failed"])
        entry = await _import(hass, original)
    coordinator = entry.runtime_data.coordinator
    assert _said(hass, original) == before

    async def changed_meanwhile() -> XiaomiCloudMapExtractorData:
        hass.config_entries.async_update_entry(entry, data=OTHER_DATA)
        return shown_map()

    map_connector.map_source = map_connector.listed_vacuum = listed
    map_connector.get_data.side_effect = changed_meanwhile
    with patch.object(hass.config_entries, "async_reload"):  # it would ask the new vacuum
        await coordinator.update_data()
        await hass.async_block_till_done()

    assert _said(hass, original) == before


@pytest.mark.parametrize(("changed", "said"), [(False, "left"), (True, "kept")], ids=["unchanged", "changed"])
async def test_a_coordinator_without_connector_settings_takes_the_entrys_current_ones(
    hass: HomeAssistant, hass_storage: dict[str, Any], map_connector: MagicMock, changed: bool, said: str
) -> None:
    _answers(map_connector, NO_MAP["download_failed"])
    original = add_original(hass, hass_storage, CONFIG_FLOW)
    entry = await _import(hass, original)
    coordinator = XiaomiCloudMapExtractorDataUpdateCoordinator(hass, map_connector, entry)
    entry.runtime_data.coordinator = coordinator
    assert _said(hass, original) == "kept"

    _answers(map_connector, shown_map())
    with patch.object(hass.config_entries, "async_reload"):  # it would replace the coordinator
        if changed:
            hass.config_entries.async_update_entry(entry, data=OTHER_DATA)
        await coordinator.update_data()
        await hass.async_block_till_done()

    assert _said(hass, original) == said


async def test_an_entry_changed_while_it_is_set_up_brings_no_advice(
    hass: HomeAssistant, hass_storage: dict[str, Any], map_connector: MagicMock
) -> None:
    """The connector already has the settings of the original's vacuum when Reconfigure stores another."""
    _answers(map_connector, NO_MAP["download_failed"])
    original = add_original(hass, hass_storage, CONFIG_FLOW)
    entry = await _import(hass, original)
    await hass.config_entries.async_unload(entry.entry_id)

    async def changed_meanwhile(*_: Any) -> None:
        hass.config_entries.async_update_entry(entry, data=OTHER_DATA)

    _answers(map_connector, shown_map())
    with patch(f"custom_components.{DOMAIN}.restore_connector_config", changed_meanwhile):
        await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    assert entry.state is ConfigEntryState.LOADED
    assert _said(hass, original) == "kept"


async def test_after_a_restart_only_one_matching_entry_can_bring_the_advice(
    hass: HomeAssistant, hass_storage: dict[str, Any], map_connector: MagicMock, original_shape: OriginalShape
) -> None:
    """Two entries match the original equally well: only one of them may have its settings."""
    original = add_original(hass, hass_storage, original_shape)
    await hass.config_entries.async_set_disabled_by(original.entry_id, ConfigEntryDisabler.USER)
    entries = [MockConfigEntry(domain=DOMAIN, data=ENTRY_DATA, options=OPTIONS) for _ in range(2)]
    for entry in entries:
        entry.add_to_hass(hass)
    _answers(map_connector, shown_map())

    assert await async_setup_component(hass, DOMAIN, {})
    await hass.async_block_till_done()

    assert [entry.state for entry in entries] == [ConfigEntryState.LOADED] * 2
    assert _said(hass, original) is None


async def test_after_a_restart_another_entry_for_the_same_vacuum_does_not_speak_for_the_import(
    hass: HomeAssistant, hass_storage: dict[str, Any], map_connector: MagicMock
) -> None:
    original = add_original(hass, hass_storage, YAML_WITHOUT_MAC)
    await hass.config_entries.async_set_disabled_by(original.entry_id, ConfigEntryDisabler.USER)
    by_hand = MockConfigEntry(
        domain=DOMAIN, unique_id=MAC, data={**ENTRY_DATA, "host": "192.168.1.200"}, options=OPTIONS
    )
    by_hand.add_to_hass(hass)
    imported = MockConfigEntry(domain=DOMAIN, data=YAML_WITHOUT_MAC.data, options=OPTIONS)
    imported.add_to_hass(hass)
    _answers(map_connector, shown_map())

    assert await async_setup_component(hass, DOMAIN, {})
    await hass.async_block_till_done()

    assert by_hand.state is ConfigEntryState.LOADED
    assert _said(hass, original) == "kept"


async def _offered(hass: HomeAssistant) -> tuple[set[str], set[str]]:
    """The originals offered for import in the menu, and under Discovered by a start of Home Assistant."""
    flow = hass.config_entries.flow
    result = await flow.async_init(DOMAIN, context={"source": config_entries.SOURCE_USER})
    menu: set[str] = set()
    if "import_original" in result["menu_options"]:
        step = await flow.async_configure(result["flow_id"], {"next_step_id": "import_original"})
        [field] = step["data_schema"].schema.values()
        menu = {option["value"] for option in field.config["options"]}
    flow.async_abort(result["flow_id"])

    discovery = {"source": config_entries.SOURCE_INTEGRATION_DISCOVERY}
    for progress in flow.async_progress_by_handler(DOMAIN, match_context=discovery):
        flow.async_abort(progress["flow_id"])
    with patch(
        f"custom_components.{DOMAIN}.discovery_flow.async_create_flow", wraps=discovery_flow.async_create_flow
    ) as create:
        await async_setup(hass, {})
        await hass.async_block_till_done()
    started = {call.kwargs["data"]["entry_id"] for call in create.call_args_list}
    assert len(flow.async_progress_by_handler(DOMAIN, match_context=discovery)) == len(started)
    return menu, started


def _add_original_without_mac(hass: HomeAssistant, host: str, token: str = TOKEN) -> MockConfigEntry:
    original = MockConfigEntry(
        domain=ORIGINAL_DOMAIN,
        title=YAML_WITHOUT_MAC.title,
        data={**YAML_WITHOUT_MAC.data, "host": host, "token": token},
        options=OPTIONS,
    )
    original.add_to_hass(hass)
    return original


@pytest.mark.parametrize("cloud_values", ["use", "keep"])
async def test_an_imported_vacuum_is_not_offered_again_after_a_login_saved_its_new_address(
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
    map_connector: MagicMock,
    cloud_connector: MagicMock,
    no_store: AsyncMock,
    cloud_values: str,
) -> None:
    original = add_original(hass, hass_storage, YAML_WITHOUT_MAC)
    entry = await _import(hass, original)
    moved = make_device(local_ip="192.168.1.200")
    cloud_connector.get_devices.return_value = [moved]
    map_connector.map_source = moved
    _answers(map_connector, shown_map())
    await _log_in(hass, entry, cloud_values)
    assert entry.data["host"] == ("192.168.1.200" if cloud_values == "use" else original.data["host"])

    assert await _offered(hass) == (set(), set())

    # Removed here, it can be imported again.
    await hass.config_entries.async_remove(entry.entry_id)
    await hass.async_block_till_done()
    assert await _offered(hass) == ({original.entry_id}, {original.entry_id})


@pytest.mark.parametrize("disabled", [False, True], ids=["enabled", "disabled"])
@pytest.mark.parametrize("sibling", ["without_mac", "with_mac"])
async def test_another_vacuum_with_the_same_made_up_token_is_still_offered(
    hass: HomeAssistant, hass_storage: dict[str, Any], map_connector: MagicMock, disabled: bool, sibling: str
) -> None:
    """The entry here can be the import of either original, so the token does not tell which one."""
    made_up = "0" * 32
    shape = YAML_WITHOUT_MAC if sibling == "without_mac" else YAML
    imported = add_original(hass, hass_storage, dataclasses.replace(shape, data={**shape.data, "token": made_up}))
    entry = await _import(hass, imported)
    hass.config_entries.async_update_entry(
        entry, unique_id=MAC, data={**ENTRY_DATA, "host": "192.168.1.200", "token": made_up}
    )
    await hass.async_block_till_done()
    other = _add_original_without_mac(hass, OTHER_DATA["host"], made_up)
    if disabled:
        await hass.config_entries.async_set_disabled_by(other.entry_id, ConfigEntryDisabler.USER)

    menu, discovered = await _offered(hass)

    assert other.entry_id in menu and other.entry_id in discovered


async def test_an_enabled_original_sharing_a_token_with_a_vacuum_here_is_still_offered(
    hass: HomeAssistant, map_connector: MagicMock
) -> None:
    """The import disables the original, so an enabled one was not imported or is used again."""
    MockConfigEntry(domain=DOMAIN, unique_id=OTHER_MAC, data={**OTHER_DATA, "token": TOKEN}).add_to_hass(hass)
    original = _add_original_without_mac(hass, YAML_WITHOUT_MAC.data["host"])

    assert await _offered(hass) == ({original.entry_id}, {original.entry_id})


async def test_an_original_disabled_by_the_user_but_never_imported_is_still_offered(
    hass: HomeAssistant, hass_storage: dict[str, Any], map_connector: MagicMock, original_shape: OriginalShape
) -> None:
    MockConfigEntry(domain=DOMAIN, unique_id=OTHER_MAC, data=OTHER_DATA).add_to_hass(hass)
    original = add_original(hass, hass_storage, original_shape)
    await hass.config_entries.async_set_disabled_by(original.entry_id, ConfigEntryDisabler.USER)

    assert await _offered(hass) == ({original.entry_id}, {original.entry_id})


def test_texts_only_say_what_holds_for_every_vacuum_they_are_shown_for() -> None:
    """The leftover YAML repair is up before the first login and map, the advice to delete the original
    stays up when a later map fails, and an original without a MAC has no entities to keep."""
    texts = json.loads((Path(integration.__file__).parent / "translations" / "en.json").read_text())
    issues = texts["issues"]
    for key in ("original_left", "original_left_yaml", "original_yaml"):
        assert "now runs in" not in issues[key]["description"]
        assert "and shows its map" not in issues[key]["description"]
    for key in ("original_left", "original_left_yaml"):
        assert "has shown its map at least once since Home Assistant last started" in issues[key]["description"]
    # Address and token don't prove whose block it is, so both texts that name one ask to check first.
    for key in ("original_yaml", "original_left_yaml"):
        description = issues[key]["description"]
        assert "still sets it up" not in description
        before, after = description.split("If it belongs to another vacuum, don't delete it because of this message")
        assert "appears to be this vacuum's, going by its address or token" in before
        assert "address" in before.rsplit("heck", 1)[1]
        assert "elete" not in before
        assert "elete" in after
    # Shown also when a block is left but nothing tells whose it is.
    assert "still has a `xiaomi_cloud_map_extractor` camera" in issues["original_left"]["description"]
    for step in ("import_original", "import_original_confirm"):
        description = texts["config"]["step"][step]["description"]
        assert "Entity ids stay the same" not in description
        assert "if it has any there" in description


async def test_importing_from_the_menu_takes_the_vacuum_off_discovered(
    hass: HomeAssistant, hass_storage: dict[str, Any], map_connector: MagicMock, original_shape: OriginalShape
) -> None:
    """Home Assistant closes the other flows of a unique id, which an original without a MAC lacks."""
    original = add_original(hass, hass_storage, original_shape)
    waiting = _add_original_without_mac(hass, OTHER_DATA["host"], OTHER_TOKEN)
    assert await _offered(hass) == ({original.entry_id, waiting.entry_id}, {original.entry_id, waiting.entry_id})

    await _import(hass, original)

    [card] = hass.config_entries.flow.async_progress_by_handler(
        DOMAIN, match_context={"source": config_entries.SOURCE_INTEGRATION_DISCOVERY}
    )
    assert OTHER_DATA["host"] in card["context"]["title_placeholders"]["name"]


@pytest.mark.parametrize("retry", [False, True])
async def test_import_retries_unsaved_session_before_recommending_deletion(
    hass: HomeAssistant, hass_storage: dict, map_connector: MagicMock, retry: bool
) -> None:
    original = add_original(hass, hass_storage, CONFIG_FLOW)
    _answers(map_connector, NO_MAP["cloud_down"] if retry else shown_map())
    with patch.object(integration, "save_connector_config", side_effect=OSError("read-only")):
        entry = await _import(hass, original)
    assert _said(hass, original) == "kept"

    _answers(map_connector, shown_map())
    await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    assert hass_storage[f"{DOMAIN}_{MAC}"]["data"] == hass_storage[f"{ORIGINAL_DOMAIN}_{MAC}"]["data"]
    assert _said(hass, original) == "left"


@pytest.mark.parametrize("fault", ["write", "serialization"])
async def test_import_verifies_the_saved_copy_before_deletion_advice(
    hass: HomeAssistant, hass_storage: dict, map_connector: MagicMock, fault: str
) -> None:
    from homeassistant.helpers.storage import Store
    from homeassistant.util.file import WriteError
    from homeassistant.util.json import SerializationError

    original = add_original(hass, hass_storage, CONFIG_FLOW)
    _answers(map_connector, shown_map())
    key = f"{DOMAIN}_{MAC}"
    hass_storage[key] = {"version": 1, "key": key, "data": {"connector_config": {}}}
    error = WriteError if fault == "write" else SerializationError
    write = Store._async_write_data

    async def fail(self, data):
        if self.key == key:
            raise error("write failed")
        await write(self, data)

    with patch.object(Store, "_async_write_data", fail):
        entry = await _import(hass, original)
    assert entry.state is ConfigEntryState.LOADED
    assert _said(hass, original) == "kept"
    assert any(e["reason"] == "imported_session_save_failed" for e in map_connector.health.as_dict()["recent_events"])
    await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    assert hass_storage[key]["data"] == hass_storage[f"{ORIGINAL_DOMAIN}_{MAC}"]["data"]
    assert _said(hass, original) == "left"


@pytest.mark.usefixtures("no_map_parsing")
async def test_restart_after_failed_import_needs_a_saved_background_login(
    hass: HomeAssistant, hass_storage: dict
) -> None:
    from .cloud import MAP_URL, device_listing, list_devices_in, vacuum_cloud

    # Only the entries and the original's file survived the failed import.
    original = add_original(hass, hass_storage, CONFIG_FLOW)
    await hass.config_entries.async_set_disabled_by(original.entry_id, ConfigEntryDisabler.USER)
    entry = MockConfigEntry(domain=DOMAIN, unique_id=MAC, data=original.data, options=OPTIONS)
    entry.add_to_hass(hass)
    cloud = vacuum_cloud()
    list_devices_in(cloud, "de", device_listing())
    cloud.pass_token_login(accepted=False)
    cloud.password_login("ok")
    cloud.sts_issuing("new-login")
    with (
        patch.object(integration, "async_create_clientsession", lambda _: cloud.session_creator()),
        patch.object(ViomiCloudVacuum, "decode_and_parse", return_value=shown_map().map_data),
    ):
        with patch.object(integration, "save_connector_config", side_effect=OSError("read-only")):
            assert await async_setup_component(hass, DOMAIN, {})
            await hass.async_block_till_done()
        assert entry.state is ConfigEntryState.LOADED
        assert cloud.password_login_count() == 1
        assert len(cloud.calls(MAP_URL)) == 1
        assert _said(hass, original) == "kept"
        await hass.config_entries.async_reload(entry.entry_id)
        await hass.async_block_till_done()
    assert cloud.password_login_count() == 1
    assert f"{DOMAIN}_{MAC}" in hass_storage
    assert _said(hass, original) == "left"


async def test_import_setup_retry_before_entity_adoption_keeps_handoff(
    hass: HomeAssistant, hass_storage: dict, map_connector: MagicMock
) -> None:
    from homeassistant.exceptions import ConfigEntryNotReady

    original = add_original(hass, hass_storage, CONFIG_FLOW)
    with patch.object(integration, "async_adopt_original_entities", side_effect=ConfigEntryNotReady):
        entry = await _import(hass, original)
    assert entry.state is ConfigEntryState.SETUP_RETRY
    assert _said(hass, original) == "kept"
    _answers(map_connector, shown_map())
    await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    assert hass_storage[f"{DOMAIN}_{MAC}"]["data"] == hass_storage[f"{ORIGINAL_DOMAIN}_{MAC}"]["data"]
    assert _said(hass, original) == "left"


@pytest.mark.parametrize("source", [config_entries.SOURCE_USER, config_entries.SOURCE_IMPORT])
async def test_restart_resumes_exact_import(
    hass: HomeAssistant, hass_storage: dict, map_connector: MagicMock, source: str
) -> None:
    original = add_original(hass, hass_storage, CONFIG_FLOW)
    await hass.config_entries.async_set_disabled_by(original.entry_id, ConfigEntryDisabler.USER)
    entry = MockConfigEntry(
        domain=DOMAIN, unique_id=MAC, source=source, title=original.title, data=original.data, options=original.options
    )
    entry.add_to_hass(hass)
    _receipt(hass_storage, entry, original)
    assert await async_setup_component(hass, DOMAIN, {})
    await hass.async_block_till_done()
    if source == config_entries.SOURCE_USER:
        assert hass_storage[f"{DOMAIN}_{MAC}"]["data"] == hass_storage[f"{ORIGINAL_DOMAIN}_{MAC}"]["data"]
    else:
        assert f"{DOMAIN}_{MAC}" not in hass_storage


@pytest.mark.parametrize("changed_account", [False, True])
async def test_restart_resumes_reconfigured_import(
    hass: HomeAssistant, hass_storage: dict, map_connector: MagicMock, changed_account: bool
) -> None:
    original = add_original(hass, hass_storage, CONFIG_FLOW)
    await hass.config_entries.async_set_disabled_by(original.entry_id, ConfigEntryDisabler.USER)
    data = {**original.data, "host": "changed.local", "used_map_api": "VIOMI"}
    if changed_account:
        data["username"] = "another"
    entry = MockConfigEntry(
        domain=DOMAIN, unique_id=MAC, source=config_entries.SOURCE_USER, title="Renamed", data=data, options=OPTIONS
    )
    entry.add_to_hass(hass)
    _receipt(hass_storage, entry, original)
    assert await async_setup_component(hass, DOMAIN, {})
    await hass.async_block_till_done()
    assert (f"{DOMAIN}_{MAC}" in hass_storage) is not changed_account


async def test_staged_mac_does_not_move_entities(hass: HomeAssistant, hass_storage: dict) -> None:
    from custom_components.better_xiaomi_cloud_map_extractor.config_flow import XiaomiCloudMapExtractorFlowHandler

    original = add_original(hass, hass_storage, CONFIG_FLOW)
    await hass.config_entries.async_set_disabled_by(original.entry_id, ConfigEntryDisabler.USER)
    entry = MockConfigEntry(domain=DOMAIN, unique_id=None, source=config_entries.SOURCE_IMPORT,
                            data={**original.data, "mac": None, "device_id": None}, options=OPTIONS)
    entry.add_to_hass(hass)
    flow = XiaomiCloudMapExtractorFlowHandler()
    flow.hass = hass
    registry = er.async_get(hass)
    before = er.async_entries_for_config_entry(registry, original.entry_id)
    assert before
    with pytest.raises(OSError, match="failed"):
        with flow._login_mac(entry, MAC):
            await hass.config_entries.async_setup(entry.entry_id)
            raise OSError("failed")
    assert er.async_entries_for_config_entry(registry, original.entry_id) == before


def _receipt(hass_storage, entry, original):
    key = f"{DOMAIN}_import_{MAC}"
    hass_storage[key] = {"version": 1, "key": key, "data": {"entry": entry.entry_id, "original": original.entry_id}}


@pytest.mark.parametrize("case", [
    "manual", "read_error", "stale", "missing_original", "storage_error", "enabled", "login", "source_changed",
])
async def test_import_retry_receipt(
    hass: HomeAssistant, hass_storage: dict, map_connector: MagicMock, case: str
) -> None:
    from homeassistant.exceptions import HomeAssistantError
    from homeassistant.helpers.storage import Store
    from .cloud import stored_session, stored_session_data

    original = add_original(hass, hass_storage, CONFIG_FLOW)
    await hass.config_entries.async_set_disabled_by(original.entry_id, ConfigEntryDisabler.USER)
    entry = MockConfigEntry(
        domain=DOMAIN, unique_id=MAC, source=config_entries.SOURCE_USER, title=original.title,
        data=original.data, options=original.options,
    )
    entry.add_to_hass(hass)
    if case != "manual":
        _receipt(hass_storage, entry, original)
    key = f"{DOMAIN}_{MAC}"
    if case == "missing_original":
        await hass.config_entries.async_remove(original.entry_id)
    if case in ("stale", "missing_original"):
        hass_storage[key] = {**stored_session_data(stored_session(expires_in=timedelta(days=8))), "key": key}
    new = stored_session(expires_in=timedelta(days=12))
    load = Store.async_load

    async def read(self):
        if self.key == key and case == "storage_error":
            raise OSError("read failed")
        if self.key == f"{ORIGINAL_DOMAIN}_{MAC}" and case in ("read_error", "storage_error"):
            raise HomeAssistantError("private detail")
        if self.key == f"{ORIGINAL_DOMAIN}_{MAC}":
            if case == "enabled":
                await hass.config_entries.async_set_disabled_by(original.entry_id, None)
            elif case == "login":
                await integration.save_connector_config(hass, MAC, new, owner=entry, reauth=True)
            elif case == "source_changed":
                hass.config_entries.async_update_entry(original, data={**original.data, "username": "different"})
        return await load(self)

    with patch.object(Store, "async_load", read):
        assert await async_setup_component(hass, DOMAIN, {})
        await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.LOADED
    if case == "login":
        assert await integration.restore_connector_config(hass, MAC) == new
        assert integration.XiaomiCloudMapExtractorConnector.call_args.args[2] == new
        return
    if case in ("enabled", "source_changed"):
        assert integration.XiaomiCloudMapExtractorConnector.call_args.args[2] is None
    if case == "missing_original":
        assert integration.XiaomiCloudMapExtractorConnector.call_args.args[2] is not None
    elif case == "stale":
        assert hass_storage[key]["data"] == hass_storage[f"{ORIGINAL_DOMAIN}_{MAC}"]["data"]
        assert f"{DOMAIN}_import_{MAC}" not in hass_storage
    else:
        assert key not in hass_storage
    if case in ("read_error", "storage_error"):
        assert any(e["reason"] == "stored_session_unreadable" for e in map_connector.health.as_dict()["recent_events"])


async def test_failed_import_records_confirmation(
    hass: HomeAssistant, hass_storage: dict, map_connector: MagicMock
) -> None:
    original = add_original(hass, hass_storage, CONFIG_FLOW)
    with patch.object(integration, "save_connector_config", side_effect=OSError):
        entry = await _import(hass, original)
    assert hass_storage[f"{DOMAIN}_import_{MAC}"]["data"] == {"entry": entry.entry_id, "original": original.entry_id}


async def test_import_confirmation_write_failure_still_uses_current_handoff(
    hass: HomeAssistant, hass_storage: dict, map_connector: MagicMock
) -> None:
    from homeassistant.helpers.storage import Store

    original = add_original(hass, hass_storage, CONFIG_FLOW)
    save = Store.async_save

    async def skip(self, data):
        if self.key != f"{DOMAIN}_import_{MAC}":
            await save(self, data)

    with patch.object(Store, "async_save", skip):
        entry = await _import(hass, original)
    assert entry.state is ConfigEntryState.LOADED
    assert hass_storage[f"{DOMAIN}_{MAC}"]["data"] == hass_storage[f"{ORIGINAL_DOMAIN}_{MAC}"]["data"]
    assert any(e["reason"] == "stored_session_unreadable" for e in map_connector.health.as_dict()["recent_events"])


async def test_import_waits_for_durable_handoff(
    hass: HomeAssistant, hass_storage: dict, map_connector: MagicMock
) -> None:
    original = add_original(hass, hass_storage, CONFIG_FLOW)
    with patch.object(integration, "record_import", side_effect=OSError), patch.object(
        integration, "save_connector_config", side_effect=OSError
    ):
        entry = await _import(hass, original)
    assert original.disabled_by is None
    assert entry.state is ConfigEntryState.SETUP_RETRY
    await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    assert original.disabled_by is ConfigEntryDisabler.USER
    assert hass_storage[f"{DOMAIN}_{MAC}"]["data"] == hass_storage[f"{ORIGINAL_DOMAIN}_{MAC}"]["data"]
