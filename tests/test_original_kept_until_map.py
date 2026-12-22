"""After an import, the original's entry is described as kept until the imported entry shows a map.

Deleting the original before that leaves nothing to go back to when the first map fails, so the
Repairs issue that says to delete it (`original_left_<entry_id>`) waits for a real map; until then
`original_kept_<entry_id>` says to keep it and what to do when no map comes. The state is worked out
anew at each start, so users who imported with an earlier version get the same treatment.
"""

from __future__ import annotations

from datetime import timedelta
from typing import Any
from unittest.mock import MagicMock

import pytest
from homeassistant import config_entries
from homeassistant.config_entries import ConfigEntry, ConfigEntryDisabler, ConfigEntryState
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers import issue_registry as ir
from homeassistant.setup import async_setup_component
from homeassistant.util import dt as dt_util

from custom_components.better_xiaomi_cloud_map_extractor.connector.model import (
    XiaomiCloudMapExtractorConnectorStatus as Status,
)
from custom_components.better_xiaomi_cloud_map_extractor.connector.model import XiaomiCloudMapExtractorData
from custom_components.better_xiaomi_cloud_map_extractor.connector.utils.exceptions import (
    FailedConnectionException,
    FailedLoginException,
)
from custom_components.better_xiaomi_cloud_map_extractor.const import DOMAIN

from .const import ENTRY_DATA, MAC
from .harness import MockConfigEntry, async_fire_time_changed
from .maps import empty_map, shown_map
from .original_entries import OPTIONS, YAML_WITHOUT_MAC, OriginalShape, add_original, install_original

OTHER_MAC = "11:22:33:44:55:66"
OTHER_DATA = {**ENTRY_DATA, "host": "192.168.1.77", "mac": OTHER_MAC, "device_id": "987", "token": "f" * 32}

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
