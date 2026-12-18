"""A vacuum stored with a format an earlier release detected wrongly gets a one-click repair.

`roidmi.vacuum.v62` (Roidmi EVE CC, upstream #477, #790) was detected as Roidmi by its
`roidmi.vacuum.` prefix, but its map is in the Ijai format: the Roidmi parser can never read it.
Entries created then (here or in the original integration) store ROIDMI, so detecting it as Ijai
alone would not reach them: the stored format wins over detection.
"""

from __future__ import annotations

import logging
from unittest.mock import MagicMock

import pytest
from homeassistant.components.repairs import repairs_flow_manager
from homeassistant import config_entries
from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers import issue_registry as ir
from homeassistant.setup import async_setup_component
from pytest_homeassistant_custom_component.common import MockConfigEntry

import custom_components.better_xiaomi_cloud_map_extractor as integration
from custom_components.better_xiaomi_cloud_map_extractor import issues
from custom_components.better_xiaomi_cloud_map_extractor.connector.model import (
    XiaomiCloudMapExtractorConnectorStatus as Status,
    XiaomiCloudMapExtractorData,
)
from custom_components.better_xiaomi_cloud_map_extractor.connector.utils.exceptions import (
    FailedMapDownloadException,
)
from custom_components.better_xiaomi_cloud_map_extractor.connector.vacuums.base.model import VacuumApi
from custom_components.better_xiaomi_cloud_map_extractor.const import CONF_USED_MAP_API, DOMAIN
from custom_components.better_xiaomi_cloud_map_extractor.defaults import default_colors, default_image_config

from .const import ENTRY_DATA, MAC

V62 = "roidmi.vacuum.v62"


def _entry(hass: HomeAssistant, model: str = V62, used_api: str | None = "ROIDMI") -> MockConfigEntry:
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id=MAC,
        title="Living room vacuum",
        data={**ENTRY_DATA, "model": model, CONF_USED_MAP_API: used_api},
        options={
            "image_config": default_image_config(),
            "colors": default_colors(),
            "room_colors": {},
            "drawables": ["charger", "path"],
            "sizes": {},
            "texts": [],
        },
    )
    entry.add_to_hass(hass)
    return entry


def _issue(hass: HomeAssistant, entry: MockConfigEntry) -> ir.IssueEntry | None:
    return ir.async_get(hass).async_get_issue(DOMAIN, f"map_format_corrected_{entry.entry_id}")


async def _setup(hass: HomeAssistant, entry: MockConfigEntry) -> None:
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()


async def _fix(hass: HomeAssistant, issue: ir.IssueEntry) -> None:
    assert await async_setup_component(hass, "repairs", {})
    manager = repairs_flow_manager(hass)
    result = await manager.async_init(DOMAIN, data={"issue_id": issue.issue_id})
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "confirm"
    assert result["description_placeholders"]["detected_api"] == "Ijai"
    result = await manager.async_configure(result["flow_id"], {})
    await hass.async_block_till_done()
    assert result["type"] is FlowResultType.CREATE_ENTRY


def test_v62_is_detected_as_ijai() -> None:
    assert VacuumApi.detect(V62) is VacuumApi.IJAI
    # The other Roidmi models keep the Roidmi format.
    for model in ("roidmi.vacuum.v60", "roidmi.vacuum.v66", "roidmi.vacuum.sdj60"):
        assert VacuumApi.detect(model) is VacuumApi.ROIDMI


@pytest.mark.parametrize("stored", ["ROIDMI", "roidmi"])
async def test_roidmi_entry_gets_ijai_in_one_confirm(
    hass: HomeAssistant, map_connector: MagicMock, stored: str
) -> None:
    """Setup → fixable error → one confirm → entry uses Ijai, is reloaded, issue gone, rest kept.

    `roidmi` is how a v2 YAML `force_api` was stored before 0.1.5."""
    entry = _entry(hass, used_api=stored)
    await _setup(hass, entry)
    assert entry.state is ConfigEntryState.LOADED

    issue = _issue(hass, entry)
    assert issue is not None
    assert issue.is_fixable
    assert issue.severity is ir.IssueSeverity.ERROR
    assert issue.translation_key == "map_format_corrected"
    assert issue.translation_placeholders == {
        "name": "Living room vacuum",
        "model": V62,
        "used_api": "Roidmi",
        "detected_api": "Ijai",
    }
    assert ir.async_get(hass).async_get_issue(DOMAIN, f"map_format_upgrade_{entry.entry_id}") is None

    connector_class = integration.XiaomiCloudMapExtractorConnector  # patched by map_connector
    await _fix(hass, issue)

    assert entry.data[CONF_USED_MAP_API] == "IJAI"
    assert entry.state is ConfigEntryState.LOADED
    used_apis = [call.args[1].used_api for call in connector_class.call_args_list]
    assert used_apis[0] is VacuumApi.ROIDMI
    assert used_apis[-1] is VacuumApi.IJAI
    assert _issue(hass, entry) is None
    assert {k: v for k, v in entry.data.items() if k != CONF_USED_MAP_API} == {
        k: v for k, v in {**ENTRY_DATA, "model": V62}.items() if k != CONF_USED_MAP_API
    }


async def test_issue_is_raised_and_fixed_while_setup_is_retrying(
    hass: HomeAssistant, map_connector: MagicMock
) -> None:
    """Raised at setup, before the first map update: the Roidmi download may fail before parsing."""
    map_connector.get_data.side_effect = FailedMapDownloadException()
    entry = _entry(hass)
    await _setup(hass, entry)
    assert entry.state is ConfigEntryState.SETUP_RETRY

    issue = _issue(hass, entry)
    assert issue is not None

    map_connector.get_data.side_effect = None
    map_connector.get_data.return_value = XiaomiCloudMapExtractorData(status=Status.OK)
    await _fix(hass, issue)

    assert entry.data[CONF_USED_MAP_API] == "IJAI"
    assert entry.state is ConfigEntryState.LOADED
    assert _issue(hass, entry) is None


async def test_issue_is_logged_once(
    hass: HomeAssistant, map_connector: MagicMock, caplog: pytest.LogCaptureFixture
) -> None:
    entry = _entry(hass)
    await _setup(hass, entry)
    await entry.runtime_data.coordinator.async_refresh()
    await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()

    lines = [r for r in caplog.records if r.levelno >= logging.WARNING and V62 in r.getMessage()]
    assert len(lines) == 1
    assert "Ijai" in lines[0].getMessage()


@pytest.mark.parametrize(
    ("model", "used_api"),
    [
        # Already on its format.
        (V62, "IJAI"),
        # The YAML import stores no format: it is detected at every setup.
        (V62, None),
        # A format chosen on purpose that no release ever detected for this model.
        (V62, "VIOMI"),
        # Xiaomi is covered by the wrong-format repair, after a failed map.
        (V62, "XIAOMI"),
        # Roidmi is still right for the other Roidmi models.
        ("roidmi.vacuum.v60", "ROIDMI"),
    ],
)
async def test_no_issue_for_a_format_no_release_detected_wrongly(
    hass: HomeAssistant, map_connector: MagicMock, model: str, used_api: str | None
) -> None:
    entry = _entry(hass, model, used_api)
    await _setup(hass, entry)

    assert _issue(hass, entry) is None
    assert entry.data[CONF_USED_MAP_API] == used_api


@pytest.mark.parametrize(
    ("model", "superseded"),
    [
        # A row that lists the format detection gives today (a later release detects it again).
        (V62, VacuumApi.IJAI),
        # A row for a model no release reads: nothing better to offer.
        ("acme.vacuum.x1", VacuumApi.ROIDMI),
    ],
)
async def test_no_issue_when_detection_offers_nothing_better(
    hass: HomeAssistant, map_connector: MagicMock, monkeypatch: pytest.MonkeyPatch, model: str, superseded: VacuumApi
) -> None:
    monkeypatch.setitem(issues.SUPERSEDED_FORMATS, model, frozenset({superseded}))
    entry = _entry(hass, model, superseded.value)
    await _setup(hass, entry)

    assert _issue(hass, entry) is None
    assert entry.data[CONF_USED_MAP_API] == superseded.value


async def test_a_stale_issue_never_overwrites_a_format_chosen_since(
    hass: HomeAssistant, map_connector: MagicMock
) -> None:
    """The issue was raised for Roidmi; Viomi was picked later while the entry didn't set up again."""
    entry = _entry(hass)
    await _setup(hass, entry)
    issue = _issue(hass, entry)
    assert issue is not None
    await hass.config_entries.async_set_disabled_by(entry.entry_id, config_entries.ConfigEntryDisabler.USER)
    await hass.async_block_till_done()
    hass.config_entries.async_update_entry(entry, data={**entry.data, CONF_USED_MAP_API: "VIOMI"})

    assert await async_setup_component(hass, "repairs", {})
    manager = repairs_flow_manager(hass)
    result = await manager.async_init(DOMAIN, data={"issue_id": issue.issue_id})
    await hass.async_block_till_done()

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "format_changed"
    assert entry.data[CONF_USED_MAP_API] == "VIOMI"
    assert _issue(hass, entry) is None


async def test_entry_without_a_stored_format_uses_ijai(hass: HomeAssistant, map_connector: MagicMock) -> None:
    entry = _entry(hass, used_api=None)
    await _setup(hass, entry)

    connector_class = integration.XiaomiCloudMapExtractorConnector
    assert connector_class.call_args_list[-1].args[1].used_api is VacuumApi.IJAI


async def test_issue_is_cleared_once_the_entry_has_another_format(
    hass: HomeAssistant, map_connector: MagicMock
) -> None:
    entry = _entry(hass)
    await _setup(hass, entry)
    assert _issue(hass, entry) is not None

    hass.config_entries.async_update_entry(entry, data={**entry.data, CONF_USED_MAP_API: "IJAI"})
    await hass.async_block_till_done()

    assert _issue(hass, entry) is None


async def test_issue_is_removed_with_the_entry(hass: HomeAssistant, map_connector: MagicMock) -> None:
    entry = _entry(hass)
    await _setup(hass, entry)
    assert _issue(hass, entry) is not None

    assert await hass.config_entries.async_remove(entry.entry_id)

    assert _issue(hass, entry) is None
