"""A vacuum read in the Xiaomi map format that answers on the local network, but not with its state (#201).

The fake vacuum answered every command it was asked, so an error answer was never told apart from no
answer, and a refused token was only tried on a vacuum whose map already showed.
"""

from __future__ import annotations

from datetime import timedelta
from unittest.mock import patch

import pytest
from freezegun.api import FrozenDateTimeFactory
from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import issue_registry as ir
from miio.exceptions import DeviceError, DeviceException

from custom_components.better_xiaomi_cloud_map_extractor.connector import XiaomiCloudMapExtractorConnector
from custom_components.better_xiaomi_cloud_map_extractor.connector.model import XiaomiCloudMapExtractorData
from custom_components.better_xiaomi_cloud_map_extractor.const import DOMAIN
from custom_components.better_xiaomi_cloud_map_extractor.diagnostics import async_get_config_entry_diagnostics
from custom_components.better_xiaomi_cloud_map_extractor.issues import FAILURE_THRESHOLD, LAN_UNREACHABLE_UPDATES

from .fake_miio import ROBOROCK_MAP_NAME, TOKEN_REFUSED, lan_vacuum
from .fake_xiaomi import FakeResponse
from .vacuum_home import DEVICE_ID, IMAGE, MAP_URL, OBJ_NAME, VENDORS, AsyncVacuum, Vendor

ROBOROCK = Vendor("roborock.vacuum.s5", "XIAOMI", OBJ_NAME, OBJ_NAME, lambda version: b"not a Xiaomi map")
GET_PROPERTIES = frozenset({"get_properties"})


def _issues(hass: HomeAssistant) -> set[str]:
    return {issue.translation_key for (domain, _), issue in ir.async_get(hass).issues.items() if domain == DOMAIN}


def _no_map_in_the_cloud(vacuum: AsyncVacuum) -> None:
    vacuum.home.cloud.on("GET", MAP_URL, lambda _request: FakeResponse(status=404))


@pytest.mark.parametrize("cloud_state", [True, False], ids=["cloud state", "no cloud state"])
async def test_a_vacuum_that_rejects_the_command_is_not_reported_off_the_network(
    hass: HomeAssistant, setup_vacuum, freezer: FrozenDateTimeFactory, cloud_state: bool
) -> None:
    vacuum = setup_vacuum(ROBOROCK)
    _no_map_in_the_cloud(vacuum)
    vacuum.home.lan.unknown_commands = GET_PROPERTIES
    vacuum.home.lan.online = cloud_state

    await vacuum.setup()  # without a state from the cloud, setup used to retry for good
    data = vacuum.entry.runtime_data.coordinator.data
    assert data.lan_reachable is True
    await vacuum.cycles(freezer, LAN_UNREACHABLE_UPDATES, failing=None)

    assert _issues(hass) == {"map_download_failing"}
    stage = vacuum.entry.runtime_data.coordinator.connector.health.as_dict()["stages"]["map_name"]
    assert stage["reason"] == ("cloud_fallback" if cloud_state else "command_refused")


async def test_a_shown_map_keeps_updating_when_the_vacuum_rejects_the_command(
    hass: HomeAssistant, setup_vacuum, freezer: FrozenDateTimeFactory
) -> None:
    vacuum = setup_vacuum(next(v for v in VENDORS if v.model == "xiaomi.vacuum.ov81gl"))
    vacuum.home.lan.unknown_commands = GET_PROPERTIES
    await vacuum.setup()

    await vacuum.cycles(freezer, LAN_UNREACHABLE_UPDATES)

    assert _issues(hass) == set()
    stage = vacuum.entry.runtime_data.coordinator.connector.health.as_dict()["stages"]["run_state"]
    assert (stage["reason"], stage["detail"]["lan_reachable"]) == ("command_refused", True)


@pytest.mark.parametrize("cloud_state", [True, False], ids=["cloud state", "no cloud state"])
@pytest.mark.parametrize("map_in_cloud", [False, True], ids=["no map", "unreadable map"])
async def test_a_refused_token_gets_its_repair_before_a_first_map(
    hass: HomeAssistant, setup_vacuum, cloud_state: bool, map_in_cloud: bool
) -> None:
    vacuum = setup_vacuum(ROBOROCK)
    if not map_in_cloud:
        _no_map_in_the_cloud(vacuum)
    vacuum.home.lan.token_refused = True
    vacuum.home.lan.online = cloud_state
    vacuum.entry.add_to_hass(hass)

    with lan_vacuum(vacuum.home.lan):
        for _ in range(FAILURE_THRESHOLD):  # as Home Assistant retries the setup
            await hass.config_entries.async_reload(vacuum.entry.entry_id)
            await hass.async_block_till_done()

    assert vacuum.entry.state is ConfigEntryState.SETUP_RETRY
    assert vacuum.entry.error_reason_translation_key == "vacuum_token_refused"
    assert _issues(hass) == {"vacuum_token"}


async def test_a_refused_token_gets_its_repair_while_the_cloud_shows_the_map(
    hass: HomeAssistant, setup_vacuum, freezer: FrozenDateTimeFactory
) -> None:
    vacuum = setup_vacuum(next(v for v in VENDORS if v.model == "xiaomi.vacuum.ov81gl"))
    vacuum.home.lan.token_refused = True
    await vacuum.setup()
    assert vacuum.entry.runtime_data.coordinator.data.shows_map

    await vacuum.cycles(freezer, FAILURE_THRESHOLD, failing=True)

    assert _issues(hass) == {"vacuum_token"}


async def test_a_refused_token_keeps_the_shown_map_when_a_forced_update_gets_none(
    hass: HomeAssistant, setup_vacuum, freezer: FrozenDateTimeFactory
) -> None:
    """With automatic updates off only "Force map update" asks the vacuum: its failure takes no map away."""
    vacuum = setup_vacuum(next(v for v in VENDORS if v.model == "xiaomi.vacuum.ov81gl"))
    await vacuum.setup()
    coordinator = vacuum.entry.runtime_data.coordinator
    coordinator.connector.set_auto_updating(False)
    shown = coordinator.data.map_image
    vacuum.home.lan.token_refused = True
    _no_map_in_the_cloud(vacuum)

    for _ in range(FAILURE_THRESHOLD):
        with lan_vacuum(vacuum.home.lan), pytest.raises(HomeAssistantError) as error:
            await coordinator.force_update_data()
        assert error.value.translation_key == "vacuum_token_refused"
        await vacuum.cycles(freezer)  # shows the map again
        assert coordinator.data.map_image == shown

    assert _issues(hass) == {"vacuum_token"}


async def test_a_docked_vacuum_gets_its_map_soon_after_the_token_works_again(
    hass: HomeAssistant, setup_vacuum, freezer: FrozenDateTimeFactory
) -> None:
    vacuum = setup_vacuum(next(v for v in VENDORS if v.model == "xiaomi.vacuum.ov81gl"))
    await vacuum.setup()
    await vacuum.cycles(freezer, 12)  # docked long enough to count as idle
    coordinator = vacuum.entry.runtime_data.coordinator
    map_file = vacuum.home.cloud.routes[("GET", MAP_URL)]
    vacuum.home.lan.token_refused = True
    _no_map_in_the_cloud(vacuum)
    with lan_vacuum(vacuum.home.lan), pytest.raises(HomeAssistantError):
        await coordinator.force_update_data()

    vacuum.home.lan.token_refused = False
    vacuum.home.cloud.on("GET", MAP_URL, map_file)
    await vacuum.cycles(freezer, 12)  # two minutes

    assert coordinator.data.shows_map


@pytest.mark.parametrize(
    "refused", [{"get_status"}, {"get_map_v1"}, {"get_status", "get_map_v1"}], ids=["state", "map name", "both"]
)
async def test_a_roborock_that_rejects_a_command_does_not_pass_for_idle(
    hass: HomeAssistant, setup_vacuum, freezer: FrozenDateTimeFactory, refused: set[str]
) -> None:
    vacuum = setup_vacuum(next(v for v in VENDORS if v.model.startswith("roborock.")))
    await vacuum.setup()
    downloads = vacuum.home.downloads
    vacuum.home.lan.roborock_state = 5  # cleaning
    vacuum.home.lan.unknown_commands = frozenset(refused)

    await vacuum.cycles(freezer, 120, failing=None)

    stages = vacuum.entry.runtime_data.coordinator.connector.health.as_dict()["stages"]
    if "get_status" in refused:
        assert (stages["run_state"]["reason"], stages["run_state"]["detail"]["moving"]) == ("command_refused", None)
    if "get_map_v1" in refused:  # the shown map can't be renewed: say so
        assert _issues(hass) == {"map_download_failing"}
        assert stages["map_name"]["reason"] == "command_refused"
    else:  # its state is unknown, so the map keeps being asked for
        assert _issues(hass) == set()
        assert vacuum.home.downloads - downloads >= 3


async def test_a_refused_map_name_is_no_proof_that_the_vacuum_uploads_again(
    hass: HomeAssistant, setup_vacuum, freezer: FrozenDateTimeFactory
) -> None:
    """The vacuum named no map, so the repair stays until it names one."""
    vacuum = setup_vacuum(next(v for v in VENDORS if v.model.startswith("roborock.")))
    vacuum.home.lan.roborock_map_name = "retry"
    await vacuum.setup()
    await vacuum.cycles(freezer, 40 * 60 // 10, failing=None)
    assert _issues(hass) == {"map_not_uploaded_no_map"}

    vacuum.home.lan.unknown_commands = frozenset({"get_map_v1"})
    freezer.tick(timedelta(minutes=5))  # past the wait after failed downloads
    asked = len(vacuum.home.lan.calls)
    await vacuum.cycles(freezer, failing=None)
    assert "get_map_v1" in {call.command for call in vacuum.home.lan.calls[asked:]}
    assert _issues(hass) == {"map_not_uploaded_no_map"}

    vacuum.home.lan.unknown_commands = frozenset()
    vacuum.home.lan.roborock_map_name = ROBOROCK_MAP_NAME
    freezer.tick(timedelta(minutes=5))
    await vacuum.cycles(freezer, failing=None)
    assert _issues(hass) == set()


async def test_a_refused_map_name_does_not_restart_the_wait_for_the_map_upload_repair(
    hass: HomeAssistant, setup_vacuum, freezer: FrozenDateTimeFactory
) -> None:
    vacuum = setup_vacuum(next(v for v in VENDORS if v.model.startswith("roborock.")))
    vacuum.home.lan.roborock_map_name = "retry"
    await vacuum.setup()
    await vacuum.cycles(freezer, 20 * 60 // 10, failing=None)
    assert "map_not_uploaded_no_map" not in _issues(hass)

    vacuum.home.lan.unknown_commands = frozenset({"get_map_v1"})
    freezer.tick(timedelta(minutes=5))
    asked = len(vacuum.home.lan.calls)
    await vacuum.cycles(freezer, failing=None)
    assert "get_map_v1" in {call.command for call in vacuum.home.lan.calls[asked:]}

    vacuum.home.lan.unknown_commands = frozenset()
    await vacuum.cycles(freezer, 15 * 60 // 10, failing=None)  # 40 minutes in all, 15 since the refusal
    assert "map_not_uploaded_no_map" in _issues(hass)


@pytest.mark.parametrize(
    ("error", "reason", "detail"),
    [
        (DeviceError({"code": -9999, "message": "error"}), "command_refused", {"error_type": "DeviceError"}),
        (DeviceException(TOKEN_REFUSED), "invalid_token", {"error_type": "DeviceException"}),
        (DeviceException("No response from the device"), "lan_unreachable", {"error_type": "DeviceException"}),
        (None, "empty", {}),
    ],
    ids=["refused", "refused token", "no answer", "no values"],
)
async def test_a_docked_vacuum_that_does_not_tell_its_map_signal_keeps_its_map_updating(
    hass: HomeAssistant,
    setup_vacuum,
    freezer: FrozenDateTimeFactory,
    error: DeviceException | None,
    reason: str,
    detail: dict[str, str],
) -> None:
    """Its status is still read, so the map comes with the hourly check, and the diagnostics say why not sooner."""
    vacuum = setup_vacuum(next(v for v in VENDORS if v.model == "xiaomi.vacuum.ov81gl"))
    if error is not None:
        vacuum.home.lan.failing_properties = {(2, 13): error}  # the no-go zones: read for the map signal only
    else:
        vacuum.home.lan.properties = {(2, 2): 2}  # docked, and nothing else
    await vacuum.setup()
    await vacuum.cycles(freezer, 12)

    diagnostics = await async_get_config_entry_diagnostics(hass, vacuum.entry)
    stage = diagnostics["health"]["stages"]["map_signal"]
    assert (stage["status"], stage["reason"]) == ("degraded", reason)
    assert stage["detail"] == {"signal_misses": 0, "noisy_disabled": False, **detail}

    vacuum.home.map_version += 1  # edited in the app
    shown, downloads = hass.states.get(IMAGE).state, vacuum.home.downloads
    await vacuum.cycles(freezer, 50 * 60 // 10)
    assert vacuum.home.downloads == downloads
    assert hass.states.get(IMAGE).state == shown
    await vacuum.cycles(freezer, 10 * 60 // 10)
    assert vacuum.home.downloads - downloads == 1
    assert hass.states.get(IMAGE).state != shown
    assert _issues(hass) == set()


@pytest.mark.parametrize(
    ("lan", "reason", "failure", "issue"),
    [
        ({"unknown_commands": GET_PROPERTIES}, "command_refused", None, "map_download_failing"),
        ({"token_refused": True}, "invalid_token", "vacuum_token_refused", "vacuum_token"),
        ({"reachable": False}, "lan_and_cloud_unreachable", "vacuum_unreachable", None),
    ],
    ids=["refused command", "refused token", "no answer"],
)
async def test_an_unreadable_cloud_state_before_a_first_map_leaves_the_vacuums_own_failure(
    hass: HomeAssistant, setup_vacuum, lan: dict[str, object], reason: str, failure: str | None, issue: str | None
) -> None:
    """The cloud's answer has no property ids to read, which is no reason to hide why the vacuum gave no state."""
    vacuum = setup_vacuum(ROBOROCK)
    for name, value in lan.items():
        setattr(vacuum.home.lan, name, value)
    vacuum.home.cloud.encrypted_rpc(
        f"/v2/home/rpc/{DEVICE_ID}", lambda _request: {"code": 0, "result": [{"siid": [10], "piid": [1], "code": 0}]}
    )
    vacuum.entry.add_to_hass(hass)
    connectors: list[XiaomiCloudMapExtractorConnector] = []  # an entry that failed to set up keeps none
    update = XiaomiCloudMapExtractorConnector.get_data

    async def get_data(connector: XiaomiCloudMapExtractorConnector) -> XiaomiCloudMapExtractorData:
        connectors.append(connector)
        return await update(connector)

    with lan_vacuum(vacuum.home.lan), patch.object(XiaomiCloudMapExtractorConnector, "get_data", get_data):
        for _ in range(FAILURE_THRESHOLD):  # as Home Assistant retries the setup
            await hass.config_entries.async_reload(vacuum.entry.entry_id)
            await hass.async_block_till_done()

    stage = connectors[-1].health.as_dict()["stages"]["map_name"]
    assert (stage["status"], stage["reason"], stage["detail"].get("error_type")) == ("failed", reason, "TypeError")
    assert vacuum.entry.error_reason_translation_key == failure
    assert _issues(hass) == ({issue} if issue else set())
