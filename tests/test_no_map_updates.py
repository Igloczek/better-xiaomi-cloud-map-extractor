"""Update cycles of a vacuum that has no map shown yet (#169), with what else happens on a failed update.

Such a vacuum is asked whether it moves before each try, so a refusal, a second device lookup or a map
signal can meet that status read.
"""

from __future__ import annotations

import datetime

import pytest
from freezegun.api import FrozenDateTimeFactory
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import issue_registry as ir

from custom_components.better_xiaomi_cloud_map_extractor.connector import FAILURE_BACKOFF, FAILURE_BACKOFF_AFTER
from custom_components.better_xiaomi_cloud_map_extractor.connector.model import (
    XiaomiCloudMapExtractorConnectorStatus as Status,
)
from custom_components.better_xiaomi_cloud_map_extractor.connector.vacuums.base.lan import OFF_UPDATES
from custom_components.better_xiaomi_cloud_map_extractor.connector.vacuums.base.vacuum_base import NOT_UPLOADED_REASK
from custom_components.better_xiaomi_cloud_map_extractor.const import DEFAULT_UPDATE_INTERVAL, DOMAIN
from custom_components.better_xiaomi_cloud_map_extractor.diagnostics import async_get_config_entry_diagnostics
from custom_components.better_xiaomi_cloud_map_extractor.issues import FAILURE_THRESHOLD, LAN_UNREACHABLE_UPDATES

from .cloud import list_vacuum_in, other_regions_empty
from .fake_miio import ROBOROCK_MAP_NAME, lan_vacuum
from .fake_xiaomi import FakeResponse, api_host
from .vacuum_home import DEVICE_ID, MAP_URL, VENDORS, AsyncVacuum, Vendor, without_region

ROBOROCK = next(v for v in VENDORS if v.api == "ROBOROCK")
XIAOMI = next(v for v in VENDORS if v.model == "xiaomi.vacuum.ov81gl")
LAN_STATUS = [v for v in VENDORS if v.api in ("ROBOROCK", "IJAI", "XIAOMI")]
CLOUD_MAPS = [v for v in LAN_STATUS if v.api != "ROBOROCK"]
ASKS_PER_UPDATE = 1 + len(NOT_UPLOADED_REASK)
LOOKUP = f"{api_host('de')}/v2/homeroom/gethome"
LONGEST_WAIT = int(FAILURE_BACKOFF[-1] / DEFAULT_UPDATE_INTERVAL)


def _issues(hass: HomeAssistant) -> set[str | None]:
    return {issue.translation_key for (domain, _), issue in ir.async_get(hass).issues.items() if domain == DOMAIN}


def _asks(vacuum: AsyncVacuum) -> int:
    return sum(call.command == "get_map_v1" for call in vacuum.home.lan.calls)


def _lookups(vacuum: AsyncVacuum) -> int:
    return len(vacuum.home.cloud.calls(LOOKUP))


def _stages(vacuum: AsyncVacuum) -> dict:
    return vacuum.entry.runtime_data.coordinator.connector.health.as_dict()["stages"]


async def _set_up_without_a_map(setup_vacuum, vendor: Vendor) -> tuple[AsyncVacuum, object]:
    """Loaded, docked, no map: the map file could not be downloaded. Returns the file's working handler."""
    vacuum = setup_vacuum(vendor)
    map_file = vacuum.home.cloud.routes[("GET", MAP_URL)]
    vacuum.home.cloud.on("GET", MAP_URL, lambda _request: FakeResponse(status=502, body="Bad Gateway"))
    await vacuum.setup()
    assert vacuum.entry.runtime_data.coordinator.data.map_data is None
    return vacuum, map_file


async def _roborock_listed_offline(setup_vacuum) -> AsyncVacuum:
    """A docked Roborock answering "retry", its entry without a region and its listing offline."""
    vacuum = setup_vacuum(ROBOROCK)
    vacuum.entry = without_region(vacuum.entry)
    other_regions_empty(vacuum.home.cloud)
    list_vacuum_in(vacuum.home.cloud, "de", isOnline=False, did=DEVICE_ID, model=ROBOROCK.model)
    vacuum.home.lan.roborock_map_name = "retry"
    await vacuum.setup()
    return vacuum


async def test_docked_tries_ask_once_and_look_the_vacuum_up_again_when_due(
    hass: HomeAssistant, setup_vacuum, freezer: FrozenDateTimeFactory
) -> None:
    vacuum = await _roborock_listed_offline(setup_vacuum)
    await vacuum.cycles(freezer, OFF_UPDATES, failing=None)  # these docked statuses still read as moving

    asks: list[int] = []
    lookups: list[int] = []
    for update in range(int(datetime.timedelta(hours=1) / DEFAULT_UPDATE_INTERVAL)):
        asked, looked_up = _asks(vacuum), _lookups(vacuum)
        await vacuum.cycles(freezer, failing=None)
        if _asks(vacuum) > asked:
            assert _asks(vacuum) - asked == 1
            asks.append(update)
        if _lookups(vacuum) > looked_up:
            assert _lookups(vacuum) - looked_up == 1
            lookups.append(update)

    assert set(lookups) <= set(asks), "looked up only when the map is tried"
    gaps = [later - earlier for earlier, later in zip(lookups, lookups[1:], strict=False)]
    assert len(lookups) >= 10 and min(gaps) >= LONGEST_WAIT
    assert [later - earlier for earlier, later in zip(asks[-5:], asks[-4:], strict=False)] == [LONGEST_WAIT] * 4


async def test_force_update_during_the_wait_looks_up_and_asks_again_at_once(
    hass: HomeAssistant, setup_vacuum, freezer: FrozenDateTimeFactory
) -> None:
    vacuum = await _roborock_listed_offline(setup_vacuum)
    looked_up = _lookups(vacuum)
    updates = 0
    while _lookups(vacuum) < looked_up + 2 and updates < 3 * LONGEST_WAIT:
        await vacuum.cycles(freezer, failing=None)
        updates += 1
    asked, looked_up = _asks(vacuum), _lookups(vacuum)
    await vacuum.cycles(freezer, failing=None)
    assert (_asks(vacuum), _lookups(vacuum)) == (asked, looked_up), "waiting: neither is due"

    vacuum.entry.runtime_data.coordinator.connector.force_refresh()
    await vacuum.cycles(freezer, failing=None)

    assert _asks(vacuum) - asked == ASKS_PER_UPDATE
    assert _lookups(vacuum) - looked_up == 1


@pytest.mark.parametrize("cleaning", [False, True], ids=["docked", "cleaning"])
@pytest.mark.parametrize("vendor", LAN_STATUS, ids=str)
async def test_a_token_refused_before_the_first_map_gets_its_repair(
    hass: HomeAssistant, setup_vacuum, freezer: FrozenDateTimeFactory, vendor: Vendor, cleaning: bool
) -> None:
    vacuum, map_file = await _set_up_without_a_map(setup_vacuum, vendor)
    vacuum.home.cloud.on("GET", MAP_URL, map_file)
    if cleaning:
        vacuum.home.start_cleaning()
    vacuum.home.lan.token_refused = True

    await vacuum.cycles(freezer, FAILURE_THRESHOLD + 1, failing=None)

    coordinator = vacuum.entry.runtime_data.coordinator
    assert coordinator.last_exception.translation_key == "vacuum_token_refused"
    assert _issues(hass) == {"vacuum_token"}

    vacuum.home.lan.token_refused = False
    await vacuum.cycles(freezer, LONGEST_WAIT + 1, failing=None)
    assert coordinator.last_update_success and coordinator.data.status is Status.OK
    assert _issues(hass) == set()


@pytest.mark.parametrize("vendor", CLOUD_MAPS, ids=str)
async def test_a_refused_token_does_not_keep_the_first_map_from_coming_through_the_cloud(
    hass: HomeAssistant, setup_vacuum, freezer: FrozenDateTimeFactory, vendor: Vendor
) -> None:
    """Ijai and Xiaomi maps need no answer from the vacuum: the status read's refusal must not end the try."""
    vacuum, map_file = await _set_up_without_a_map(setup_vacuum, vendor)
    vacuum.home.cloud.on("GET", MAP_URL, map_file)
    vacuum.home.lan.token_refused = True

    await vacuum.cycles(freezer, failing=False)

    data = vacuum.entry.runtime_data.coordinator.data
    assert data.shows_map and data.status is Status.OK


@pytest.mark.parametrize("vendor", LAN_STATUS, ids=str)
async def test_a_refused_status_before_the_first_map_is_not_reported_off_the_network(
    hass: HomeAssistant, setup_vacuum, freezer: FrozenDateTimeFactory, vendor: Vendor
) -> None:
    vacuum, map_file = await _set_up_without_a_map(setup_vacuum, vendor)
    vacuum.home.lan.unknown_commands = frozenset({"get_status", "get_properties"})

    await vacuum.cycles(freezer, LAN_UNREACHABLE_UPDATES, failing=None)

    assert vacuum.entry.runtime_data.coordinator.data.lan_reachable is True
    assert _issues(hass) == {"map_download_failing"}
    assert _stages(vacuum)["run_state"]["reason"] == "command_refused"

    vacuum.home.cloud.on("GET", MAP_URL, map_file)
    await vacuum.cycles(freezer, LONGEST_WAIT + 1, failing=None)
    assert vacuum.entry.runtime_data.coordinator.data.status is Status.OK
    assert _issues(hass) == set()


async def test_the_map_signal_is_first_read_once_a_map_shows(
    hass: HomeAssistant, setup_vacuum, freezer: FrozenDateTimeFactory
) -> None:
    """Nothing to compare it with before: not read, and diagnostics do not call that a failed read."""
    vacuum, map_file = await _set_up_without_a_map(setup_vacuum, XIAOMI)

    def signal_reads() -> int:  # the no-go zones, read for the map signal only
        return sum(
            call.command == "get_properties" and any((p["siid"], p["piid"]) == (2, 13) for p in call.parameters)
            for call in vacuum.home.lan.calls
        )

    await vacuum.cycles(freezer, 2 * LONGEST_WAIT, failing=None)
    assert signal_reads() == 0
    diagnostics = await async_get_config_entry_diagnostics(hass, vacuum.entry)
    assert "map_signal" not in diagnostics["health"]["stages"]
    assert "map_signal" not in {event["stage"] for event in diagnostics["health"]["recent_events"]}

    vacuum.home.cloud.on("GET", MAP_URL, map_file)
    await vacuum.cycles(freezer, LONGEST_WAIT + 12, failing=None)
    assert signal_reads() > 0
    assert (_stages(vacuum)["map_signal"]["status"], _stages(vacuum)["map_signal"]["reason"]) == ("ok", "ok")


async def test_a_clean_starting_during_the_wait_downloads_at_the_next_update(
    hass: HomeAssistant, setup_vacuum, freezer: FrozenDateTimeFactory
) -> None:
    vacuum = await _roborock_listed_offline(setup_vacuum)
    await vacuum.cycles(freezer, OFF_UPDATES + FAILURE_BACKOFF_AFTER + 1, failing=None)
    assert vacuum.entry.runtime_data.coordinator.connector.retry_after() is not None

    vacuum.home.start_cleaning()
    vacuum.home.lan.roborock_map_name = ROBOROCK_MAP_NAME
    await vacuum.cycles(freezer)

    assert vacuum.home.downloads == 1
    assert vacuum.entry.runtime_data.coordinator.data.status is Status.OK


def _an_hour_of_updates() -> int:
    return int(datetime.timedelta(hours=1) / DEFAULT_UPDATE_INTERVAL)


@pytest.mark.parametrize("shown", [False, True], ids=["no map", "map shown"])
@pytest.mark.parametrize("vendor", CLOUD_MAPS, ids=str)
async def test_a_map_the_cloud_does_not_give_backs_off_for_a_vacuum_off_the_lan(
    hass: HomeAssistant, setup_vacuum, freezer: FrozenDateTimeFactory, vendor: Vendor, shown: bool
) -> None:
    """An Ijai or Xiaomi map comes from the cloud: the silent LAN is not why it fails."""
    vacuum = setup_vacuum(vendor)
    map_file = vacuum.home.cloud.routes[("GET", MAP_URL)]
    if shown:
        await vacuum.setup()
    vacuum.home.cloud.on("GET", MAP_URL, lambda _request: FakeResponse(status=502, body="Bad Gateway"))
    if not shown:
        await vacuum.setup()
    vacuum.home.lan.reachable = False
    vacuum.home.map_version += 1
    downloads = vacuum.home.downloads

    await vacuum.cycles(freezer, _an_hour_of_updates(), failing=None)

    assert 10 <= vacuum.home.downloads - downloads <= 16
    coordinator = vacuum.entry.runtime_data.coordinator
    assert (coordinator.data.map_data is not None) is shown
    assert "map_download_failing" in _issues(hass)
    with lan_vacuum(vacuum.home.lan), pytest.raises(HomeAssistantError) as error:
        await coordinator.force_update_data()
    assert error.value.translation_key == "map_download_failed"

    await vacuum.cycles(freezer, FAILURE_BACKOFF_AFTER + 1, failing=None)
    vacuum.home.cloud.on("GET", MAP_URL, map_file)
    wait = coordinator.connector.retry_after()
    assert wait is not None
    await vacuum.cycles(freezer, int(wait / DEFAULT_UPDATE_INTERVAL.total_seconds()) + 1)
    assert coordinator.data.shows_map
    await vacuum.cycles(freezer, LAN_UNREACHABLE_UPDATES)
    assert _issues(hass) == {"vacuum_unreachable"}


async def test_a_roborock_off_the_lan_without_a_map_is_asked_at_every_update(
    hass: HomeAssistant, setup_vacuum, freezer: FrozenDateTimeFactory
) -> None:
    """It names its map only there: the LAN repair counts the updates and the next answer brings the map."""
    vacuum, map_file = await _set_up_without_a_map(setup_vacuum, ROBOROCK)
    vacuum.home.cloud.on("GET", MAP_URL, map_file)
    vacuum.home.lan.reachable = False
    await vacuum.cycles(freezer, LAN_UNREACHABLE_UPDATES, failing=None)
    asked = _asks(vacuum)

    await vacuum.cycles(freezer, LONGEST_WAIT, failing=None)

    assert _asks(vacuum) - asked == LONGEST_WAIT
    assert _issues(hass) == {"vacuum_unreachable"}
    vacuum.home.lan.reachable = True
    await vacuum.cycles(freezer)
    assert vacuum.entry.runtime_data.coordinator.data.status is Status.OK
    assert _issues(hass) == set()
