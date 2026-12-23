"""A vacuum whose map fails in the Xiaomi format gets a one-click repair to its own format.

#182: the same mismatch can fail at the download instead (the cloud has no map URL for the name the
Xiaomi format asks for), which showed only `map_download_failing`, saying the settings are fine.

Upstream #731, #763 and #784: Roborock vacuums set to the Xiaomi map format never got a map and
the only hint was in the log. The repair appears only after a real failure, so a vacuum whose map
works in the Xiaomi format is never touched.
"""

from __future__ import annotations

import asyncio
import dataclasses
import itertools
import logging
from unittest.mock import MagicMock, patch

import pytest
from freezegun.api import FrozenDateTimeFactory
from homeassistant.components.repairs import repairs_flow_manager
from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers import issue_registry as ir
from homeassistant.setup import async_setup_component
from .harness import MockConfigEntry

import custom_components.better_xiaomi_cloud_map_extractor as integration
from custom_components.better_xiaomi_cloud_map_extractor.connector.model import (
    XiaomiCloudMapExtractorConnectorStatus as Status,
    XiaomiCloudMapExtractorData,
)
from custom_components.better_xiaomi_cloud_map_extractor.connector.utils.exceptions import (
    CloudRefusedException,
    EncryptedMapUnsupportedException,
    FailedLoginException,
)
from custom_components.better_xiaomi_cloud_map_extractor.connector.vacuums.base.model import VacuumApi
from custom_components.better_xiaomi_cloud_map_extractor.connector.vacuums.vacuum_xiaomi import XiaomiCloudVacuum
from custom_components.better_xiaomi_cloud_map_extractor.const import CONF_USED_MAP_API, DOMAIN
from custom_components.better_xiaomi_cloud_map_extractor.defaults import default_colors, default_image_config
from custom_components.better_xiaomi_cloud_map_extractor.issues import (
    CLOUD_OUTAGE_REPAIR_AFTER,
    DATA_CLOUD_OUTAGE,
    DATA_FAILURES,
    FAILURE_THRESHOLD,
    LAN_UNREACHABLE_UPDATES,
)

from .const import ENTRY_DATA, MAC
from .fake_miio import lan_vacuum
from .fake_xiaomi import API, FakeResponse, bad_gateway
from .logs import integration_records
from .vacuum_home import AsyncVacuum, IMAGE, MAP_URL, VENDORS, Vendor, xiaomi_map

ROBOROCK = "roborock.vacuum.s5e"


def _entry(hass: HomeAssistant, model: str = ROBOROCK, used_api: str | None = "XIAOMI") -> MockConfigEntry:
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


def _status(map_connector: MagicMock, status: Status) -> None:
    map_connector.get_data.return_value = XiaomiCloudMapExtractorData(status=status, map_requested=True)


def _issue(hass: HomeAssistant, entry: MockConfigEntry) -> ir.IssueEntry | None:
    return ir.async_get(hass).async_get_issue(DOMAIN, f"wrong_map_format_{entry.entry_id}")


async def _setup(hass: HomeAssistant, entry: MockConfigEntry) -> None:
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()


async def test_failed_xiaomi_map_offers_the_detected_format_and_the_fix_switches_it(
    hass: HomeAssistant, map_connector: MagicMock
) -> None:
    """Failure → fixable issue → one confirm → entry uses Roborock, is reloaded, issue gone."""
    _status(map_connector, Status.FAILED_MAP_PARSING)
    entry = _entry(hass)
    await _setup(hass, entry)

    issue = _issue(hass, entry)
    assert issue is not None
    assert issue.is_fixable
    assert issue.translation_key == "wrong_map_format"
    assert issue.translation_placeholders == {
        "name": "Living room vacuum",
        "model": ROBOROCK,
        "used_api": "Xiaomi",
        "detected_api": "Roborock",
    }

    _status(map_connector, Status.OK)
    connector_class = integration.XiaomiCloudMapExtractorConnector  # patched by map_connector
    assert await async_setup_component(hass, "repairs", {})
    manager = repairs_flow_manager(hass)
    result = await manager.async_init(DOMAIN, data={"issue_id": issue.issue_id})
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "confirm"
    assert result["description_placeholders"]["detected_api"] == "Roborock"

    result = await manager.async_configure(result["flow_id"], {})
    await hass.async_block_till_done()

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert entry.data[CONF_USED_MAP_API] == "ROBOROCK"
    assert entry.state is ConfigEntryState.LOADED
    used_apis = [call.args[1].used_api for call in connector_class.call_args_list]
    assert used_apis[0] is VacuumApi.XIAOMI
    assert used_apis[-1] is VacuumApi.ROBOROCK
    assert _issue(hass, entry) is None
    # Everything else in the entry is kept.
    assert {k: v for k, v in entry.data.items() if k != CONF_USED_MAP_API} == {
        k: v for k, v in {**ENTRY_DATA, "model": ROBOROCK}.items() if k != CONF_USED_MAP_API
    }


async def test_issue_is_cleared_when_the_map_works_again(hass: HomeAssistant, map_connector: MagicMock) -> None:
    _status(map_connector, Status.FAILED_MAP_PARSING)
    entry = _entry(hass)
    await _setup(hass, entry)
    assert _issue(hass, entry) is not None

    _status(map_connector, Status.OK)
    await entry.runtime_data.coordinator.async_refresh()

    assert _issue(hass, entry) is None


async def test_failure_is_logged_once(
    hass: HomeAssistant, map_connector: MagicMock, caplog: pytest.LogCaptureFixture
) -> None:
    _status(map_connector, Status.FAILED_MAP_PARSING)
    entry = _entry(hass)
    await _setup(hass, entry)
    await entry.runtime_data.coordinator.async_refresh()
    await entry.runtime_data.coordinator.async_refresh()

    lines = [r for r in integration_records(caplog, logging.WARNING) if ROBOROCK in r.getMessage()]
    assert len(lines) == 1
    assert "Roborock" in lines[0].getMessage()


@pytest.mark.parametrize(
    ("model", "used_api", "status"),
    [
        # The Xiaomi format works for this Roborock: leave it alone.
        (ROBOROCK, "XIAOMI", Status.OK),
        # A Xiaomi model failing in its own format: nothing better to offer.
        ("xiaomi.vacuum.c107", "XIAOMI", Status.FAILED_MAP_PARSING),
        # Unknown vendor: no detected format to switch to.
        ("mijia.vacuum.m40pro", "XIAOMI", Status.FAILED_MAP_PARSING),
        # One failed download says nothing about the format.
        (ROBOROCK, "XIAOMI", Status.FAILED_MAP_DOWNLOAD),
        # Already on the detected format.
        (ROBOROCK, "ROBOROCK", Status.FAILED_MAP_PARSING),
    ],
)
async def test_no_issue_without_a_real_format_mismatch(
    hass: HomeAssistant, map_connector: MagicMock, model: str, used_api: str, status: Status
) -> None:
    _status(map_connector, status)
    entry = _entry(hass, model, used_api)
    await _setup(hass, entry)

    assert _issue(hass, entry) is None
    assert entry.data[CONF_USED_MAP_API] == used_api


async def test_issue_is_removed_with_the_entry(hass: HomeAssistant, map_connector: MagicMock) -> None:
    _status(map_connector, Status.FAILED_MAP_PARSING)
    entry = _entry(hass)
    await _setup(hass, entry)
    assert _issue(hass, entry) is not None

    assert await hass.config_entries.async_remove(entry.entry_id)

    assert _issue(hass, entry) is None


# --- the wrong format fails at the download (#182) --------------------------------------------------

INTERIM_URLS = ("/v2/home/get_interim_file_url", "/v2/home/get_interim_file_url_pro")


def _stored_as_xiaomi(model: str) -> Vendor:
    """A vacuum at home whose entry has the Xiaomi map format, whatever its model."""
    vendor = next(v for v in VENDORS if v.api == VacuumApi.detect(model))
    return dataclasses.replace(vendor, model=model, api="XIAOMI")


def _no_map_url(vacuum: AsyncVacuum) -> None:
    """Xiaomi Cloud answers, without a URL: it has no map under the name the Xiaomi format asks for."""
    for endpoint in INTERIM_URLS:
        vacuum.home.cloud.encrypted_api(endpoint, {"result": {}})


def _issues(hass: HomeAssistant) -> set[str | None]:
    return {i.translation_key for (domain, _), i in ir.async_get(hass).issues.items() if domain == DOMAIN}


@pytest.mark.parametrize("model", ["roborock.vacuum.a65", "roborock.vacuum.s5"])
async def test_failed_downloads_in_the_xiaomi_format_offer_the_format_that_loads_the_map(
    hass: HomeAssistant, setup_vacuum, freezer: FrozenDateTimeFactory, model: str
) -> None:
    vacuum = setup_vacuum(_stored_as_xiaomi(model))
    _no_map_url(vacuum)
    await vacuum.setup()
    await vacuum.cycles(freezer, FAILURE_THRESHOLD - 2)
    assert _issues(hass) == set(), "fewer than three failures in a row raise nothing"

    await vacuum.cycles(freezer, 1)
    assert vacuum.entry.runtime_data.coordinator.data.status is Status.FAILED_MAP_DOWNLOAD
    assert "get_map_v1" not in [call.command for call in vacuum.home.lan.calls]
    assert _issues(hass) == {"wrong_map_format"}
    assert vacuum.entry.data[CONF_USED_MAP_API] == "XIAOMI", "only the user switches the format"

    assert await async_setup_component(hass, "repairs", {})
    manager = repairs_flow_manager(hass)
    with lan_vacuum(vacuum.home.lan):
        result = await manager.async_init(DOMAIN, data={"issue_id": f"wrong_map_format_{vacuum.entry.entry_id}"})
        assert result["step_id"] == "confirm"
        assert result["description_placeholders"]["detected_api"] == "Roborock"
        await manager.async_configure(result["flow_id"], {})
        await hass.async_block_till_done()
        await vacuum.entry.runtime_data.coordinator.force_update_data()
        await hass.async_block_till_done()

    assert vacuum.entry.data[CONF_USED_MAP_API] == "ROBOROCK"
    assert "get_map_v1" in [call.command for call in vacuum.home.lan.calls]
    assert vacuum.entry.runtime_data.coordinator.data.status is Status.OK
    assert hass.states.get(IMAGE).state not in ("unknown", "unavailable")
    assert _issues(hass) == set()


async def test_failures_in_the_old_format_do_not_count_after_the_switch(
    hass: HomeAssistant, setup_vacuum, freezer: FrozenDateTimeFactory
) -> None:
    """One failed download right after the switch is not the fourth in a row."""
    vacuum = setup_vacuum(_stored_as_xiaomi("roborock.vacuum.s5"))
    _no_map_url(vacuum)
    vacuum.home.cloud.on("GET", MAP_URL, lambda _request: FakeResponse(status=404, body="Not Found"))
    await vacuum.setup()
    await vacuum.cycles(freezer, FAILURE_THRESHOLD - 1)

    assert await async_setup_component(hass, "repairs", {})
    manager = repairs_flow_manager(hass)
    with lan_vacuum(vacuum.home.lan):
        result = await manager.async_init(DOMAIN, data={"issue_id": f"wrong_map_format_{vacuum.entry.entry_id}"})
        await manager.async_configure(result["flow_id"], {})
        await hass.async_block_till_done()

    assert vacuum.entry.runtime_data.coordinator.data.status is Status.FAILED_MAP_DOWNLOAD
    assert _issues(hass) == set()

    await vacuum.cycles(freezer, FAILURE_THRESHOLD - 1)
    assert _issues(hass) == {"map_download_failing"}, "the switched vacuum is in its own format"


async def test_a_roborock_whose_map_works_in_the_xiaomi_format_is_left_alone(
    hass: HomeAssistant, setup_vacuum, freezer: FrozenDateTimeFactory
) -> None:
    """Its later failed downloads are not the format's, with the map shown or after a reload without one."""
    model = "roborock.vacuum.s5"
    vacuum = setup_vacuum(dataclasses.replace(_stored_as_xiaomi(model), raw_map=xiaomi_map(model)))
    await vacuum.setup()
    coordinator = vacuum.entry.runtime_data.coordinator
    assert coordinator.data.status is Status.OK
    assert _issues(hass) == set()

    _no_map_url(vacuum)
    with lan_vacuum(vacuum.home.lan):
        for _ in range(FAILURE_THRESHOLD):
            coordinator.connector.force_refresh()
            await coordinator.async_refresh()
    assert coordinator.data.status is Status.FAILED_MAP_DOWNLOAD
    assert coordinator.data.map_data is not None
    assert _issues(hass) == {"map_download_failing"}

    with lan_vacuum(vacuum.home.lan):
        assert await hass.config_entries.async_reload(vacuum.entry.entry_id)
        await hass.async_block_till_done()
    await vacuum.cycles(freezer, FAILURE_THRESHOLD)
    assert vacuum.entry.runtime_data.coordinator.data.map_data is None
    assert _issues(hass) == {"map_download_failing"}


async def test_an_api_outage_does_not_offer_another_format(
    hass: HomeAssistant, setup_vacuum, freezer: FrozenDateTimeFactory
) -> None:
    vacuum = setup_vacuum(_stored_as_xiaomi("roborock.vacuum.s5"))
    _no_map_url(vacuum)
    await vacuum.setup()
    for endpoint in INTERIM_URLS:
        vacuum.home.cloud.on("POST", f"{API}{endpoint}", bad_gateway)
    await vacuum.cycles(freezer, FAILURE_THRESHOLD, failing=True)

    assert vacuum.entry.runtime_data.coordinator.last_exception.translation_key == "cloud_unavailable"
    assert _issues(hass) == set()


async def test_a_vacuum_that_drops_off_the_lan_is_not_offered_another_format(
    hass: HomeAssistant, setup_vacuum, freezer: FrozenDateTimeFactory
) -> None:
    vacuum = setup_vacuum(_stored_as_xiaomi("roborock.vacuum.s5"))
    _no_map_url(vacuum)
    await vacuum.setup()
    vacuum.home.lan.reachable = False
    await vacuum.cycles(freezer, FAILURE_THRESHOLD, failing=True)

    assert vacuum.entry.runtime_data.coordinator.last_exception.translation_key == "vacuum_unreachable"
    assert _issues(hass) == set()


async def _failed_downloads(
    hass: HomeAssistant, map_connector: MagicMock, entry: MockConfigEntry, *,
    updates: int = FAILURE_THRESHOLD, lan_reachable: bool = True,
) -> None:
    map_connector.get_data.side_effect = lambda: XiaomiCloudMapExtractorData(
        status=Status.FAILED_MAP_DOWNLOAD, lan_reachable=lan_reachable, map_requested=True
    )
    await _setup(hass, entry)
    for _ in range(updates - 1):
        await entry.runtime_data.coordinator.async_refresh()


async def test_downloads_failing_while_the_vacuum_is_off_the_lan_get_the_lan_repair(
    hass: HomeAssistant, map_connector: MagicMock
) -> None:
    entry = _entry(hass)
    await _failed_downloads(hass, map_connector, entry, updates=LAN_UNREACHABLE_UPDATES, lan_reachable=False)

    assert _issues(hass) == {"vacuum_unreachable"}


@pytest.mark.parametrize(
    ("model", "used_api", "raised"),
    [
        ("dreame.vacuum.p2008", "XIAOMI", "wrong_map_format"),
        ("rockrobo.vacuum.v1", "XIAOMI", "wrong_map_format"),
        # Imported from YAML before 0.1.5: the format is stored as the YAML spelled it.
        (ROBOROCK, "xiaomi", "wrong_map_format"),
        # Already in its own format, or none better known: the format is not the problem.
        (ROBOROCK, "ROBOROCK", "map_download_failing"),
        ("xiaomi.vacuum.c107", "XIAOMI", "map_download_failing"),
        ("mijia.vacuum.m40pro", "XIAOMI", "map_download_failing"),
    ],
)
async def test_failed_downloads_offer_a_format_only_to_a_vacuum_in_the_wrong_one(
    hass: HomeAssistant, map_connector: MagicMock, model: str, used_api: str, raised: str
) -> None:
    entry = _entry(hass, model, used_api)
    await _failed_downloads(hass, map_connector, entry)

    assert _issues(hass) == {raised}


async def test_the_format_repair_replaces_a_raised_download_repair(
    hass: HomeAssistant, map_connector: MagicMock, caplog: pytest.LogCaptureFixture
) -> None:
    entry = _entry(hass)
    ir.async_create_issue(
        hass, DOMAIN, f"map_download_failing_{entry.entry_id}", is_fixable=True, severity=ir.IssueSeverity.ERROR,
        translation_key="map_download_failing",
        translation_placeholders={"name": "Living room vacuum", "server": "de", "host": "192.168.1.50"},
        data={"entry_id": entry.entry_id, "failure": "map_download_failing"},
    )
    await _failed_downloads(hass, map_connector, entry)
    await entry.runtime_data.coordinator.async_refresh()

    assert _issues(hass) == {"wrong_map_format"}
    warnings = [r for r in integration_records(caplog, logging.WARNING) if "Repairs" in r.getMessage()]
    assert len(warnings) == 1, [r.getMessage() for r in warnings]


async def test_a_map_that_worked_in_a_format_stored_in_lower_case_is_remembered(
    hass: HomeAssistant, map_connector: MagicMock
) -> None:
    """Reconfigure rewrites `xiaomi` as `XIAOMI`; the map that worked before still counts."""
    _status(map_connector, Status.OK)
    entry = _entry(hass, used_api="xiaomi")
    await _setup(hass, entry)
    map_connector.get_data.side_effect = lambda: XiaomiCloudMapExtractorData(
        status=Status.FAILED_MAP_DOWNLOAD, lan_reachable=True, map_requested=True
    )
    hass.config_entries.async_update_entry(entry, data={**entry.data, CONF_USED_MAP_API: "XIAOMI"})
    await hass.async_block_till_done()
    for _ in range(FAILURE_THRESHOLD):
        await entry.runtime_data.coordinator.async_refresh()

    assert _issues(hass) == {"map_download_failing"}


async def test_the_switch_does_not_restart_a_cloud_outage(hass: HomeAssistant, map_connector: MagicMock) -> None:
    """The 30 minutes until `cloud_unavailable` have nothing to do with the map format."""
    entry = _entry(hass)
    await _failed_downloads(hass, map_connector, entry)
    map_connector.get_data.side_effect = lambda: XiaomiCloudMapExtractorData(
        status=Status.CLOUD_UNAVAILABLE, map_requested=True
    )
    await entry.runtime_data.coordinator.async_refresh()
    started = hass.data[DATA_CLOUD_OUTAGE][entry.entry_id]

    assert await async_setup_component(hass, "repairs", {})
    manager = repairs_flow_manager(hass)
    result = await manager.async_init(DOMAIN, data={"issue_id": f"wrong_map_format_{entry.entry_id}"})
    await manager.async_configure(result["flow_id"], {})
    await hass.async_block_till_done()

    assert entry.data[CONF_USED_MAP_API] == "ROBOROCK"
    assert hass.data[DATA_CLOUD_OUTAGE][entry.entry_id] == started


async def test_an_update_that_ends_after_the_format_changed_does_not_count_for_the_new_one(
    hass: HomeAssistant, map_connector: MagicMock
) -> None:
    """Force map update pressed, then Reconfigure saved while it still runs: the reload doesn't cancel it,
    and its good map, read as Roborock, passed for one that worked in the Xiaomi format."""
    _status(map_connector, Status.OK)
    entry = _entry(hass, used_api="ROBOROCK")
    await _setup(hass, entry)
    old = entry.runtime_data.coordinator
    started, finish = asyncio.Event(), asyncio.Event()

    async def slow_download() -> XiaomiCloudMapExtractorData:
        map_connector.get_data.side_effect = lambda: XiaomiCloudMapExtractorData(
            status=Status.FAILED_MAP_DOWNLOAD, lan_reachable=True, map_requested=True
        )
        started.set()
        await finish.wait()
        return XiaomiCloudMapExtractorData(status=Status.OK)

    map_connector.get_data.side_effect = slow_download
    pressed = hass.async_create_task(old.force_update_data())
    await started.wait()
    flow = await entry.start_reconfigure_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        flow["flow_id"], {"host": "192.168.1.50", "token": "0" * 32, CONF_USED_MAP_API: "XIAOMI"}
    )
    assert result["reason"] == "reconfigure_successful"
    finish.set()
    await pressed
    await hass.async_block_till_done()
    assert entry.runtime_data.coordinator is not old

    for _ in range(FAILURE_THRESHOLD):
        await entry.runtime_data.coordinator.async_refresh()
    assert _issues(hass) == {"wrong_map_format"}


# --- one repair at a time, about the settings the entry has now ---------------------------------------


def _outcome(map_connector: MagicMock, status: Status, **values: bool) -> None:
    """What every update from now on brings, asked from the cloud."""
    map_connector.get_data.side_effect = lambda: XiaomiCloudMapExtractorData(
        **{"status": status, "lan_reachable": True, "map_requested": True, **values}
    )


async def _refresh(entry: MockConfigEntry, updates: int) -> None:
    for _ in range(updates):
        await entry.runtime_data.coordinator.async_refresh()


async def _open_repair(hass: HomeAssistant, entry: MockConfigEntry) -> str:
    assert await async_setup_component(hass, "repairs", {})
    result = await repairs_flow_manager(hass).async_init(
        DOMAIN, data={"issue_id": f"wrong_map_format_{entry.entry_id}"}
    )
    return result["flow_id"]


async def test_a_second_confirmation_does_not_restart_the_count(
    hass: HomeAssistant, map_connector: MagicMock
) -> None:
    """The repair open in two windows: the second one comes when the new format already fails."""
    entry = _entry(hass)
    await _failed_downloads(hass, map_connector, entry)
    first, second = await _open_repair(hass, entry), await _open_repair(hass, entry)
    await repairs_flow_manager(hass).async_configure(first, {})
    await hass.async_block_till_done()
    await _refresh(entry, FAILURE_THRESHOLD - 2)

    result = await repairs_flow_manager(hass).async_configure(second, {})
    await _refresh(entry, 1)

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "no_longer_needed"
    assert _issues(hass) == {"map_download_failing"}


@pytest.mark.parametrize("change", ["map works", "reconfigured", "removed"])
async def test_a_confirmation_that_comes_too_late_changes_nothing(
    hass: HomeAssistant, map_connector: MagicMock, change: str
) -> None:
    entry = _entry(hass)
    await _failed_downloads(hass, map_connector, entry)
    window = await _open_repair(hass, entry)
    expected = "XIAOMI"
    if change == "map works":
        _outcome(map_connector, Status.OK)
        await _refresh(entry, 1)
    elif change == "reconfigured":
        expected = "DREAME"
        flow = await entry.start_reconfigure_flow(hass)
        await hass.config_entries.flow.async_configure(
            flow["flow_id"], {"host": "192.168.1.50", "token": "0" * 32, CONF_USED_MAP_API: expected}
        )
    else:
        assert await hass.config_entries.async_remove(entry.entry_id)
    await hass.async_block_till_done()

    result = await repairs_flow_manager(hass).async_configure(window, {})
    await hass.async_block_till_done()

    assert result["type"] is FlowResultType.ABORT
    assert entry.data[CONF_USED_MAP_API] == expected


async def _finish_after(hass: HomeAssistant, map_connector: MagicMock, entry: MockConfigEntry, change,
                        outcome: XiaomiCloudMapExtractorData | Exception) -> None:
    """An update that starts before `change` (which a reload doesn't cancel) and ends with `outcome` after."""
    old, later = entry.runtime_data.coordinator, map_connector.get_data.side_effect
    started, finish = asyncio.Event(), asyncio.Event()

    async def slow() -> XiaomiCloudMapExtractorData:
        map_connector.get_data.side_effect = later
        started.set()
        await finish.wait()
        if isinstance(outcome, Exception):
            raise outcome
        return outcome

    map_connector.get_data.side_effect = slow
    running = hass.async_create_task(old.async_refresh())
    await started.wait()
    await change()
    finish.set()
    await running
    await hass.async_block_till_done()


async def test_an_update_from_before_a_reload_does_not_withdraw_the_repair(
    hass: HomeAssistant, map_connector: MagicMock
) -> None:
    """The same settings, but another connector: its map is not the one the entities show."""
    entry = _entry(hass)
    await _failed_downloads(hass, map_connector, entry, updates=1)

    async def reload_and_fail() -> None:
        assert await hass.config_entries.async_reload(entry.entry_id)
        await _refresh(entry, FAILURE_THRESHOLD)
        assert _issues(hass) == {"wrong_map_format"}

    await _finish_after(hass, map_connector, entry, reload_and_fail, XiaomiCloudMapExtractorData(status=Status.OK))
    assert _issues(hass) == {"wrong_map_format"}

    await _refresh(entry, FAILURE_THRESHOLD)
    assert _issues(hass) == {"wrong_map_format"}


@pytest.mark.parametrize(
    "outcome",
    [XiaomiCloudMapExtractorData(status=Status.FAILED_MAP_PARSING, map_requested=True), TimeoutError()],
    ids=["map", "error"],
)
async def test_an_update_that_ends_after_the_entry_was_removed_leaves_nothing_behind(
    hass: HomeAssistant, map_connector: MagicMock, outcome: XiaomiCloudMapExtractorData | Exception
) -> None:
    entry = _entry(hass)
    await _failed_downloads(hass, map_connector, entry, updates=1)

    async def remove() -> None:
        assert await hass.config_entries.async_remove(entry.entry_id)

    await _finish_after(hass, map_connector, entry, remove, outcome)

    assert _issues(hass) == set()
    assert entry.entry_id not in hass.data[DATA_FAILURES]
    assert entry.entry_id not in hass.data.get(DATA_CLOUD_OUTAGE, {})


@pytest.mark.parametrize(
    ("answer", "raised"),
    [
        (lambda _request: FakeResponse(status=404, body="Not Found"), "wrong_map_format"),
        (bad_gateway, "map_download_failing"),
        (lambda _request: FakeResponse(status=429, body="Slow down"), "map_download_failing"),
    ],
    ids=["no such map", "storage down", "storage busy"],
)
async def test_storage_that_is_down_says_nothing_about_the_format(
    hass: HomeAssistant, setup_vacuum, freezer: FrozenDateTimeFactory, answer, raised: str
) -> None:
    vacuum = setup_vacuum(_stored_as_xiaomi("roborock.vacuum.s5"))
    vacuum.home.cloud.on("GET", MAP_URL, answer)
    await vacuum.setup()
    await vacuum.cycles(freezer, FAILURE_THRESHOLD)

    assert _issues(hass) == {raised}


async def test_only_downloads_the_format_can_explain_count_towards_another_one(
    hass: HomeAssistant, map_connector: MagicMock
) -> None:
    entry = _entry(hass)
    _outcome(map_connector, Status.FAILED_MAP_DOWNLOAD, map_storage_unavailable=True)
    await _setup(hass, entry)
    await _refresh(entry, FAILURE_THRESHOLD - 1)
    _outcome(map_connector, Status.FAILED_MAP_DOWNLOAD)
    await _refresh(entry, FAILURE_THRESHOLD - 1)
    assert _issues(hass) == {"map_download_failing"}

    await _refresh(entry, 1)
    assert _issues(hass) == {"wrong_map_format"}

    _outcome(map_connector, Status.FAILED_MAP_DOWNLOAD, map_storage_unavailable=True)
    await _refresh(entry, FAILURE_THRESHOLD)
    assert _issues(hass) == {"wrong_map_format"}, "the three failures before the outage still point at the format"


@pytest.mark.parametrize("stored", ["ROBOROCK", None], ids=["chosen", "detected at setup"])
@pytest.mark.parametrize("failure", [Status.FAILED_MAP_PARSING, EncryptedMapUnsupportedException(ROBOROCK)], ids=["unreadable", "encrypted"])
async def test_a_format_that_could_not_read_the_map_is_not_offered_again(
    hass: HomeAssistant, map_connector: MagicMock, stored: str | None, failure: Status | Exception
) -> None:
    _outcome(map_connector, Status.OK)
    entry = _entry(hass, used_api=stored)
    await _setup(hass, entry)
    if isinstance(failure, Exception):
        map_connector.get_data.side_effect = failure
    else:
        _outcome(map_connector, failure)
    await _refresh(entry, 1)
    _outcome(map_connector, Status.FAILED_MAP_DOWNLOAD)
    flow = await entry.start_reconfigure_flow(hass)
    await hass.config_entries.flow.async_configure(
        flow["flow_id"], {"host": "192.168.1.50", "token": "0" * 32, CONF_USED_MAP_API: "XIAOMI"}
    )
    await hass.async_block_till_done()
    await _refresh(entry, FAILURE_THRESHOLD)

    assert _issues(hass) == {"map_download_failing"}


async def test_a_login_failure_ends_the_run_of_failed_downloads(
    hass: HomeAssistant, map_connector: MagicMock
) -> None:
    entry = _entry(hass)
    await _failed_downloads(hass, map_connector, entry, updates=FAILURE_THRESHOLD - 1)
    map_connector.get_data.side_effect = FailedLoginException()
    await _refresh(entry, 1)
    _outcome(map_connector, Status.FAILED_MAP_DOWNLOAD)
    await _refresh(entry, 1)

    assert _issues(hass) == set()


async def test_the_offer_gives_way_to_a_long_cloud_outage(hass: HomeAssistant, map_connector: MagicMock) -> None:
    """`cloud_unavailable` says nothing in the integration needs changing."""
    entry = _entry(hass)
    await _failed_downloads(hass, map_connector, entry)
    _outcome(map_connector, Status.CLOUD_UNAVAILABLE)
    await _refresh(entry, 1)
    hass.data[DATA_CLOUD_OUTAGE][entry.entry_id] -= CLOUD_OUTAGE_REPAIR_AFTER.total_seconds()
    await _refresh(entry, 1)

    assert {(key or "").removesuffix("_no_map") for key in _issues(hass)} == {"cloud_unavailable"}


async def test_the_offer_gives_way_to_the_lan_repair_and_comes_back(
    hass: HomeAssistant, map_connector: MagicMock, caplog: pytest.LogCaptureFixture
) -> None:
    entry = _entry(hass)
    await _failed_downloads(hass, map_connector, entry)
    _outcome(map_connector, Status.FAILED_MAP_DOWNLOAD, lan_reachable=False, map_requested=False)
    await _refresh(entry, LAN_UNREACHABLE_UPDATES + 2)
    assert _issues(hass) == {"vacuum_unreachable"}
    warnings = [r for r in integration_records(caplog, logging.WARNING) if "Repairs" in r.getMessage()]
    assert len(warnings) == 2, "each repair is logged once, not again at every update"

    _outcome(map_connector, Status.FAILED_MAP_DOWNLOAD)
    await _refresh(entry, FAILURE_THRESHOLD)
    assert _issues(hass) == {"wrong_map_format"}


async def test_an_unreadable_map_keeps_its_offer_while_the_vacuum_is_off_the_lan(
    hass: HomeAssistant, map_connector: MagicMock, caplog: pytest.LogCaptureFixture
) -> None:
    entry = _entry(hass)
    _outcome(map_connector, Status.FAILED_MAP_PARSING, lan_reachable=False)
    await _setup(hass, entry)
    await _refresh(entry, LAN_UNREACHABLE_UPDATES + 2)

    assert _issues(hass) == {"vacuum_unreachable", "wrong_map_format"}
    warnings = [r for r in integration_records(caplog, logging.WARNING) if "Repairs" in r.getMessage()]
    assert len(warnings) == 2


async def test_an_unreadable_map_and_failed_downloads_never_show_two_repairs(
    hass: HomeAssistant, map_connector: MagicMock
) -> None:
    """One would say the settings are fine while the other changes them."""
    entry = _entry(hass)
    _outcome(map_connector, Status.OK)
    await _setup(hass, entry)
    _outcome(map_connector, Status.FAILED_MAP_DOWNLOAD)
    await _refresh(entry, FAILURE_THRESHOLD)
    assert _issues(hass) == {"map_download_failing"}

    _outcome(map_connector, Status.FAILED_MAP_PARSING)
    await _refresh(entry, 1)
    assert _issues(hass) == {"wrong_map_format"}

    _outcome(map_connector, Status.FAILED_MAP_DOWNLOAD)
    await _refresh(entry, FAILURE_THRESHOLD)
    assert _issues(hass) == {"map_download_failing"}


async def test_storage_that_was_down_for_the_first_of_two_paths_says_nothing_about_the_format(
    hass: HomeAssistant, setup_vacuum, freezer: FrozenDateTimeFactory
) -> None:
    """The vacuum's own path is tried first; the account's then answers 404, as it always does for it."""
    vacuum = setup_vacuum(_stored_as_xiaomi("roborock.vacuum.s5"))
    answers = itertools.cycle([bad_gateway, lambda _request: FakeResponse(status=404, body="Not Found")])
    vacuum.home.cloud.on("GET", MAP_URL, lambda request: next(answers)(request))
    with patch(f"{XiaomiCloudVacuum.__module__}.object_path", return_value="1/2/0"):
        await vacuum.setup()
        await vacuum.cycles(freezer, FAILURE_THRESHOLD)

    assert vacuum.home.downloads >= 2 * FAILURE_THRESHOLD
    assert _issues(hass) == {"map_download_failing"}


async def test_a_map_that_worked_in_both_formats_is_not_offered_the_switch(
    hass: HomeAssistant, map_connector: MagicMock
) -> None:
    _outcome(map_connector, Status.OK)
    entry = _entry(hass)
    await _setup(hass, entry)
    for used_api in ("ROBOROCK", "XIAOMI"):
        hass.config_entries.async_update_entry(entry, data={**entry.data, CONF_USED_MAP_API: used_api})
        await hass.async_block_till_done()
        if used_api == "ROBOROCK":
            _outcome(map_connector, Status.OK)
            await _refresh(entry, 1)
            _outcome(map_connector, Status.FAILED_MAP_DOWNLOAD)
    await _refresh(entry, FAILURE_THRESHOLD)

    assert _issues(hass) == {"map_download_failing"}


@pytest.mark.parametrize("specific", [Status.MAP_SAVING_DISABLED, Status.MAP_ENCRYPTED])
async def test_the_offer_keeps_a_repair_that_explains_the_vendor_format(
    hass: HomeAssistant, map_connector: MagicMock, specific: Status
) -> None:
    entry = _entry(hass, used_api="ROBOROCK")
    _outcome(map_connector, specific)
    await _setup(hass, entry)
    await _refresh(entry, FAILURE_THRESHOLD)
    _outcome(map_connector, Status.FAILED_MAP_DOWNLOAD)
    hass.config_entries.async_update_entry(entry, data={**entry.data, CONF_USED_MAP_API: "XIAOMI"})
    await hass.async_block_till_done()
    await _refresh(entry, FAILURE_THRESHOLD)

    assert specific.name.lower() in _issues(hass)


async def test_the_cached_map_shown_again_does_not_bring_a_withdrawn_offer_back(
    hass: HomeAssistant, map_connector: MagicMock
) -> None:
    entry = _entry(hass)
    _outcome(map_connector, Status.FAILED_MAP_PARSING)
    await _setup(hass, entry)
    assert _issues(hass) == {"wrong_map_format"}
    map_connector.get_data.side_effect = CloudRefusedException(426)
    await _refresh(entry, 1)
    assert _issues(hass) == {"cloud_refused"}

    _outcome(map_connector, Status.FAILED_MAP_PARSING, map_requested=False)
    await _refresh(entry, 1)

    assert _issues(hass) == {"cloud_refused"}


@pytest.mark.parametrize("state", [ConfigEntryState.UNLOAD_IN_PROGRESS, ConfigEntryState.FAILED_UNLOAD])
async def test_an_update_that_ends_while_the_entry_unloads_does_not_count(
    hass: HomeAssistant, map_connector: MagicMock, state: ConfigEntryState
) -> None:
    entry = _entry(hass)
    await _failed_downloads(hass, map_connector, entry, updates=1)
    before = dict(hass.data[DATA_FAILURES][entry.entry_id])

    entry.mock_state(hass, state)
    await _refresh(entry, 1)
    entry.mock_state(hass, ConfigEntryState.LOADED)

    assert hass.data[DATA_FAILURES][entry.entry_id] == before


@pytest.mark.parametrize(
    ("used_api", "storage_down", "counted"),
    [("XIAOMI", False, True), ("ROBOROCK", False, False), ("XIAOMI", True, False)],
    ids=["wrong format", "its own format", "storage down"],
)
async def test_diagnostics_count_the_format_only_where_it_can_be_wrong(
    hass: HomeAssistant, map_connector: MagicMock, used_api: str, storage_down: bool, counted: bool
) -> None:
    """`failure_counters` in Download diagnostics: a `wrong_map_format` there points at the format."""
    entry = _entry(hass, used_api=used_api)
    _outcome(map_connector, Status.FAILED_MAP_DOWNLOAD, map_storage_unavailable=storage_down)
    await _setup(hass, entry)
    await _refresh(entry, 1)

    expected = {"map_download_failing": 2} | ({"wrong_map_format": 2} if counted else {})
    assert hass.data[DATA_FAILURES][entry.entry_id] == expected
