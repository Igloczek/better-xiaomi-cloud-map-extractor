"""After the settings of a vacuum change, only the current ones ask for a login or keep a repair open (#202).

The suite changed settings only while no update was running, and never compared the repairs before and after.
"""

from __future__ import annotations

import asyncio
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from freezegun.api import FrozenDateTimeFactory
from homeassistant import config_entries
from homeassistant.components.repairs import repairs_flow_manager
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import MAJOR_VERSION, MINOR_VERSION
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import issue_registry as ir
from homeassistant.helpers.update_coordinator import UpdateFailed
from homeassistant.setup import async_setup_component

from custom_components.better_xiaomi_cloud_map_extractor import async_setup_entry
from custom_components.better_xiaomi_cloud_map_extractor.connector.model import (
    XiaomiCloudMapExtractorConnectorStatus as Status,
    XiaomiCloudMapExtractorData,
)
from custom_components.better_xiaomi_cloud_map_extractor.connector.utils.exceptions import (
    CloudRefusedException,
    DeviceNotFoundException,
    EncryptedMapUnsupportedException,
    FailedConnectionException,
    FailedLoginException,
    InvalidDeviceTokenException,
    MapSavingDisabledException,
)
from custom_components.better_xiaomi_cloud_map_extractor.const import DOMAIN
from custom_components.better_xiaomi_cloud_map_extractor.issues import (
    CLOUD_OUTAGE_REPAIR_AFTER,
    FAILURE_THRESHOLD,
    entry_issue_id,
)

from .const import ENTRY_DATA, HOST, MAC, PASSWORD, TOKEN, USERNAME
from .entries import OPTIONS, make_device, reauth_flows
from .harness import MockConfigEntry

VIOMI = {**ENTRY_DATA, "model": "viomi.vacuum.v8", "used_map_api": "VIOMI"}
SETUP = "custom_components.better_xiaomi_cloud_map_extractor.async_setup_entry"
FLOWS = "custom_components.better_xiaomi_cloud_map_extractor.repairs"
OTHER_HOST = "192.168.1.77"


def _entry(hass: HomeAssistant, **data) -> MockConfigEntry:
    entry = MockConfigEntry(domain=DOMAIN, unique_id=MAC, title="Vacuum", data={**VIOMI, **data}, options=OPTIONS)
    entry.add_to_hass(hass)
    return entry


async def _loaded(hass: HomeAssistant, **data) -> MockConfigEntry:
    entry = _entry(hass, **data)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    return entry


def _answers(connector: MagicMock, outcome: Exception | Status) -> None:
    connector.get_data.side_effect = outcome if isinstance(outcome, Exception) else None
    if isinstance(outcome, Status):
        connector.get_data.return_value = XiaomiCloudMapExtractorData(
            status=outcome, map_requested=True, cloud_map_answered=True
        )


async def _reconfigure(hass: HomeAssistant, entry: MockConfigEntry, **values) -> None:
    await _save_reconfigure(hass, await entry.start_reconfigure_flow(hass), **values)


async def _reconfigure_form_of_a_disabled_entry(hass: HomeAssistant, entry: MockConfigEntry) -> dict:
    """From 2027.1 Home Assistant starts no reconfigure of a disabled entry, but still saves a form that was
    open when the entry was disabled."""
    opens_first = (MAJOR_VERSION, MINOR_VERSION) >= (2027, 1)
    result = await entry.start_reconfigure_flow(hass) if opens_first else None
    await hass.config_entries.async_set_disabled_by(entry.entry_id, config_entries.ConfigEntryDisabler.USER)
    await hass.async_block_till_done()
    return result or await entry.start_reconfigure_flow(hass)


async def _save_reconfigure(hass: HomeAssistant, result: dict, **values) -> None:
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"host": HOST, "token": TOKEN, "used_map_api": "VIOMI", **values}
    )
    assert result["reason"] == "reconfigure_successful"
    await hass.async_block_till_done()


def _issues(hass: HomeAssistant) -> set[str]:
    return {issue.translation_key for (domain, _), issue in ir.async_get(hass).issues.items() if domain == DOMAIN}


@pytest.mark.parametrize("change", ["reload", "reconfigure"])
@pytest.mark.parametrize(
    "outcome", [FailedLoginException(), CloudRefusedException(426), Status.MAP_ENCRYPTED], ids=["login", "error", "data"]
)
async def test_an_update_that_ends_after_a_change_asks_for_nothing(
    hass: HomeAssistant, map_connector: MagicMock, change: str, outcome: Exception | Status
) -> None:
    """ "Force map update" outlives the reload; its result is about the settings before."""
    entry = await _loaded(hass)
    coordinator = entry.runtime_data.coordinator
    started, finish = asyncio.Event(), asyncio.Event()

    async def slow() -> XiaomiCloudMapExtractorData:
        started.set()
        await finish.wait()
        if isinstance(outcome, Exception):
            raise outcome
        return XiaomiCloudMapExtractorData(status=outcome, map_requested=True)

    updates = []
    for _ in range(FAILURE_THRESHOLD):  # as many as raise a repair
        started.clear()
        map_connector.get_data.side_effect = slow
        updates.append(hass.async_create_background_task(coordinator.update_data(), "force map update"))
        await started.wait()
    _answers(map_connector, Status.OK)
    if change == "reload":
        await hass.config_entries.async_reload(entry.entry_id)
        await hass.async_block_till_done()
    else:
        await _reconfigure(hass, entry, host=OTHER_HOST)
    assert entry.state is ConfigEntryState.LOADED
    finish.set()
    results = await asyncio.gather(*updates, return_exceptions=True)
    await hass.async_block_till_done()

    # A ConfigEntryAuthFailed would have Home Assistant's coordinator start a login.
    assert [type(r) for r in results] == [UpdateFailed if isinstance(outcome, Exception) else type(results[0])] * 3
    assert reauth_flows(hass) == []
    assert _issues(hass) == set()


async def test_an_outdated_login_failure_starts_no_login_through_the_button(
    hass: HomeAssistant, map_connector: MagicMock
) -> None:
    """The way the button asks: Home Assistant's coordinator starts the login, and the press says what failed."""
    entry = await _loaded(hass)
    coordinator = entry.runtime_data.coordinator

    async def reconfigured_meanwhile() -> XiaomiCloudMapExtractorData:
        _answers(map_connector, Status.OK)
        await _reconfigure(hass, entry, host=OTHER_HOST)
        raise FailedLoginException()

    map_connector.get_data.side_effect = reconfigured_meanwhile
    with pytest.raises(HomeAssistantError) as failed:
        await coordinator.force_update_data()
    await hass.async_block_till_done()

    assert failed.value.translation_key == "map_download_failed"  # not "open the re-authentication"
    assert reauth_flows(hass) == []


@pytest.mark.parametrize("map_format", ["UNSUPPORTED", "XIAOMI"])
@pytest.mark.parametrize("login_open", [False, True], ids=["no login open", "login open"])
async def test_reconfigure_of_a_vacuum_never_looked_up_asks_for_a_login(
    hass: HomeAssistant, map_connector: MagicMock, map_format: str, login_open: bool
) -> None:
    entry = _entry(hass, model=None, device_id=None, mac=None, name=None, used_map_api=None)
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert len(reauth_flows(hass)) == 1
    if not login_open:
        hass.config_entries.flow.async_abort(reauth_flows(hass)[0]["flow_id"])

    await _reconfigure(hass, entry, used_map_api=map_format)

    assert entry.data["used_map_api"] == map_format
    assert entry.error_reason_translation_key == "vacuum_not_looked_up"
    assert len(reauth_flows(hass)) == 1


FAILURES = {
    "device_not_found": DeviceNotFoundException(),
    "vacuum_token": InvalidDeviceTokenException("DeviceException"),
    "map_download_failing": Status.FAILED_MAP_DOWNLOAD,
    "map_saving_disabled": MapSavingDisabledException(),
    "map_encrypted": EncryptedMapUnsupportedException("made-up"),
    "cloud_refused": CloudRefusedException(426),
}


async def _raised(hass: HomeAssistant, map_connector: MagicMock, key: str, **data) -> MockConfigEntry:
    entry = await _loaded(hass, **data)
    _answers(map_connector, FAILURES[key])
    for _ in range(FAILURE_THRESHOLD):
        await entry.runtime_data.coordinator.async_refresh()
    assert _issues(hass) == {key}
    return entry


@pytest.mark.parametrize("disabled", [False, True], ids=["enabled", "disabled"])
@pytest.mark.parametrize("key", FAILURES)
async def test_reconfigure_withdraws_the_repairs_of_the_old_settings(
    hass: HomeAssistant, map_connector: MagicMock, key: str, disabled: bool
) -> None:
    entry = await _raised(hass, map_connector, key)
    form = await _reconfigure_form_of_a_disabled_entry(hass, entry) if disabled else None
    # The new settings fail another way, so no map comes to clear anything.
    _answers(map_connector, Status.FAILED_MAP_PARSING)

    await _save_reconfigure(hass, form or await entry.start_reconfigure_flow(hass), used_map_api="ROIDMI")

    # The account decides these, whatever the vacuum's own settings are; an answer from Xiaomi ends a refusal.
    assert _issues(hass) == {key} & ({"device_not_found", "cloud_refused"} if disabled else {"device_not_found"})


async def test_a_repair_of_the_new_settings_is_raised_again(hass: HomeAssistant, map_connector: MagicMock) -> None:
    entry = await _raised(hass, map_connector, "map_encrypted")
    _answers(map_connector, Status.MAP_ENCRYPTED)
    await _reconfigure(hass, entry, used_map_api="ROIDMI")
    assert _issues(hass) == set()

    for _ in range(FAILURE_THRESHOLD - 1):  # the reload that saved them counted already
        await entry.runtime_data.coordinator.async_refresh()

    assert _issues(hass) == {"map_encrypted"}


async def test_a_reload_with_the_same_settings_keeps_the_repair(hass: HomeAssistant, map_connector: MagicMock) -> None:
    entry = await _raised(hass, map_connector, "map_saving_disabled")
    _answers(map_connector, Status.FAILED_MAP_PARSING)

    await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()

    assert _issues(hass) == {"map_saving_disabled"}


async def test_a_format_switched_by_its_repair_withdraws_the_repairs_of_the_old_one(
    hass: HomeAssistant, map_connector: MagicMock
) -> None:
    """Every change of the settings counts, not only Reconfigure."""
    entry = await _raised(hass, map_connector, "map_download_failing", used_map_api="XIAOMI")
    assert await async_setup_component(hass, "repairs", {})
    _answers(map_connector, Status.FAILED_MAP_PARSING)
    await entry.runtime_data.coordinator.async_refresh()
    assert _issues(hass) == {"map_download_failing", "wrong_map_format"}

    manager = repairs_flow_manager(hass)
    assert manager is not None
    result = await manager.async_init(DOMAIN, data={"issue_id": entry_issue_id("wrong_map_format", entry.entry_id)})
    with patch.object(hass.config_entries, "async_schedule_reload") as scheduled:
        await manager.async_configure(result["flow_id"], {})
        await hass.async_block_till_done()
    scheduled.assert_not_called()  # the loaded entry reloads through its listener

    assert entry.data["used_map_api"] == "VIOMI"
    assert _issues(hass) == set()


@pytest.mark.parametrize("repair", ["wrong_map_format", "map_download_failing"])
async def test_a_repair_that_changes_a_disabled_entry_withdraws_the_others(
    hass: HomeAssistant, map_connector: MagicMock, repair: str
) -> None:
    """No setup follows that would do it."""
    entry = await _raised(hass, map_connector, "map_download_failing", used_map_api="XIAOMI")
    assert await async_setup_component(hass, "repairs", {})
    _answers(map_connector, Status.FAILED_MAP_PARSING)
    await entry.runtime_data.coordinator.async_refresh()
    await hass.config_entries.async_set_disabled_by(entry.entry_id, config_entries.ConfigEntryDisabler.USER)
    await hass.async_block_till_done()
    assert _issues(hass) == {"map_download_failing", "wrong_map_format"}

    manager = repairs_flow_manager(hass)
    assert manager is not None
    listing = make_device(model=VIOMI["model"], local_ip=OTHER_HOST)
    with patch(f"{FLOWS}.VacuumLookupRepairFlow._find_vacuum", return_value=[listing]):
        result = await manager.async_init(DOMAIN, data={"issue_id": entry_issue_id(repair, entry.entry_id)})
        await manager.async_configure(result["flow_id"], {})
    await hass.async_block_till_done()

    assert _issues(hass) == set()


async def test_reconfigure_keeps_a_cloud_outage_and_its_clock(
    hass: HomeAssistant, map_connector: MagicMock, freezer: FrozenDateTimeFactory
) -> None:
    """The vacuum's address, token and map format neither start nor end an outage."""
    entry = await _loaded(hass)
    _answers(map_connector, FailedConnectionException(TimeoutError()))
    await entry.runtime_data.coordinator.async_refresh()
    freezer.tick(CLOUD_OUTAGE_REPAIR_AFTER)
    await entry.runtime_data.coordinator.async_refresh()
    assert _issues(hass) == {"cloud_unavailable_no_map"}

    await _reconfigure(hass, entry, host=OTHER_HOST)

    assert _issues(hass) == {"cloud_unavailable_no_map"}


async def test_saving_the_same_values_keeps_the_repair(hass: HomeAssistant, map_connector: MagicMock) -> None:
    entry = await _raised(hass, map_connector, "map_saving_disabled")
    _answers(map_connector, Status.FAILED_MAP_PARSING)

    await _reconfigure(hass, entry)

    assert _issues(hass) == {"map_saving_disabled"}


async def test_another_password_keeps_a_repair_that_is_not_about_the_account(
    hass: HomeAssistant, map_connector: MagicMock
) -> None:
    entry = await _raised(hass, map_connector, "map_saving_disabled")
    issue_id = entry_issue_id("map_saving_disabled", entry.entry_id)
    ir.async_ignore_issue(hass, DOMAIN, issue_id, True)

    hass.config_entries.async_update_entry(entry, data={**entry.data, "password": "changed"})
    await hass.async_block_till_done()

    issue = ir.async_get(hass).async_get_issue(DOMAIN, issue_id)
    assert issue is not None and issue.dismissed_version is not None


@pytest.mark.parametrize(
    ("key", "change"),
    [
        ("map_download_failing", {"username": "another@example.com"}),
        ("device_not_found", {"server": "cn"}),
        ("cloud_refused", {"password": "changed"}),
    ],
)
async def test_a_login_that_changes_what_a_repair_is_about_withdraws_it(
    hass: HomeAssistant, map_connector: MagicMock, key: str, change: dict[str, str]
) -> None:
    entry = await _raised(hass, map_connector, key)
    _answers(map_connector, Status.FAILED_MAP_PARSING)

    hass.config_entries.async_update_entry(entry, data={**entry.data, **change})
    await hass.async_block_till_done()

    assert _issues(hass) == set()


async def test_reconfigure_remembers_a_change_no_setup_has_seen(hass: HomeAssistant, map_connector: MagicMock) -> None:
    """A login changed the region of a disabled entry; saving the same values must not forget that."""
    entry = await _raised(hass, map_connector, "device_not_found")
    form = await _reconfigure_form_of_a_disabled_entry(hass, entry)
    hass.config_entries.async_update_entry(entry, data={**entry.data, "server": "cn"})

    await _save_reconfigure(hass, form)

    assert _issues(hass) == set()


async def _login(hass: HomeAssistant, result: dict) -> dict:
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {"next_step_id": "auth_credentials"})
    return await hass.config_entries.flow.async_configure(
        result["flow_id"], {"username": USERNAME, "password": PASSWORD}
    )


@pytest.mark.parametrize("disabled", [False, True], ids=["enabled", "disabled"])
async def test_a_login_withdraws_only_the_repairs_about_what_it_changed(
    hass: HomeAssistant,
    map_connector: MagicMock,
    cloud_connector: MagicMock,
    no_store: AsyncMock,
    disabled: bool,
) -> None:
    """The login finds the vacuum in another region; its address, token and map format stay."""
    entry = await _raised(hass, map_connector, "vacuum_token")
    _answers(map_connector, FAILURES["device_not_found"])
    for _ in range(FAILURE_THRESHOLD):
        await entry.runtime_data.coordinator.async_refresh()
    assert _issues(hass) == {"vacuum_token", "device_not_found"}
    if disabled:
        await hass.config_entries.async_set_disabled_by(entry.entry_id, config_entries.ConfigEntryDisabler.USER)
        await hass.async_block_till_done()
    _answers(map_connector, Status.FAILED_MAP_PARSING)
    cloud_connector.get_devices.return_value = [make_device(server="cn")]

    result = await entry.start_reauth_flow(hass)
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {})
    result = await _login(hass, result)
    assert result["reason"] == "reauth_successful"
    await hass.async_block_till_done()

    assert entry.data["server"] == "cn"
    assert _issues(hass) == {"vacuum_token"}
    assert reauth_flows(hass) == []
    assert entry.state is (ConfigEntryState.NOT_LOADED if disabled else ConfigEntryState.LOADED)


ANOTHER = {"mac": "11:22:33:44:55:66", "device_id": "another"}


async def _second_entry_of_a_vacuum(
    hass: HomeAssistant, map_connector: MagicMock, state: ConfigEntryState = ConfigEntryState.LOADED
) -> MockConfigEntry:
    """It gets no unique id, because the first entry has it: another vacuum added at its address takes it over."""
    _entry(hass, host=OTHER_HOST)
    entry = MockConfigEntry(domain=DOMAIN, unique_id=None, title="Vacuum", data=VIOMI, options=OPTIONS)
    entry.add_to_hass(hass)
    if state is ConfigEntryState.SETUP_RETRY:
        _answers(map_connector, FailedConnectionException(TimeoutError()))
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert (entry.state, entry.unique_id) == (state, None)
    return entry


async def _add_another_vacuum_at_its_address(hass: HomeAssistant, cloud_connector: MagicMock) -> dict:
    cloud_connector.get_devices.return_value = [make_device(**ANOTHER)]
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": config_entries.SOURCE_USER})
    result = await _login(hass, result)
    assert result["step_id"] == "confirm_data"
    return await hass.config_entries.flow.async_configure(
        result["flow_id"], {"host": HOST, "token": TOKEN, "used_map_api": "VIOMI"}
    )


async def test_an_adopted_disabled_entry_loses_the_repairs_of_its_old_vacuum(
    hass: HomeAssistant, map_connector: MagicMock, cloud_connector: MagicMock, no_store: AsyncMock
) -> None:
    entry = await _second_entry_of_a_vacuum(hass, map_connector)
    _answers(map_connector, FAILURES["device_not_found"])
    for _ in range(FAILURE_THRESHOLD):
        await entry.runtime_data.coordinator.async_refresh()
    await hass.config_entries.async_set_disabled_by(entry.entry_id, config_entries.ConfigEntryDisabler.USER)
    await hass.async_block_till_done()
    assert _issues(hass) == {"device_not_found"}

    await _add_another_vacuum_at_its_address(hass, cloud_connector)
    await hass.async_block_till_done()

    assert entry.data["device_id"] == ANOTHER["device_id"]
    assert entry.state is ConfigEntryState.NOT_LOADED
    assert _issues(hass) == set()


NEW_REGION = {"server": "cn"}


@pytest.mark.parametrize(
    ("state", "listed", "setups"),
    [
        (ConfigEntryState.LOADED, NEW_REGION, 1),
        # Only the stored session is new, and the running connector still has the old one.
        (ConfigEntryState.LOADED, {}, 1),
        (ConfigEntryState.SETUP_RETRY, NEW_REGION, 1),
        (ConfigEntryState.SETUP_RETRY, {}, 1),
        (ConfigEntryState.SETUP_ERROR, NEW_REGION, 1),
        (ConfigEntryState.NOT_LOADED, NEW_REGION, 0),  # disabled
    ],
    ids=["loaded", "loaded, nothing changed", "retry", "retry, nothing changed", "error", "disabled"],
)
async def test_a_login_sets_the_entry_up_once(
    hass: HomeAssistant,
    map_connector: MagicMock,
    cloud_connector: MagicMock,
    no_store: AsyncMock,
    caplog: pytest.LogCaptureFixture,
    state: ConfigEntryState,
    listed: dict[str, str],
    setups: int,
) -> None:
    entry = _entry(hass, password=PASSWORD, username=USERNAME)
    if state is ConfigEntryState.SETUP_RETRY:
        _answers(map_connector, FailedConnectionException(TimeoutError()))
    elif state is ConfigEntryState.SETUP_ERROR:
        _answers(map_connector, FailedLoginException())
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    if state is ConfigEntryState.NOT_LOADED:
        await hass.config_entries.async_set_disabled_by(entry.entry_id, config_entries.ConfigEntryDisabler.USER)
        await hass.async_block_till_done()
    assert entry.state is state
    data = entry.data
    _answers(map_connector, Status.OK)
    cloud_connector.get_devices.return_value = [make_device(**listed)]

    open_logins = reauth_flows(hass)
    result = open_logins[0] if open_logins else await entry.start_reauth_flow(hass)
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {})
    with patch(SETUP, wraps=async_setup_entry) as setup:
        result = await _login(hass, result)
        await hass.async_block_till_done()

    assert result["reason"] == "reauth_successful"
    assert entry.data == {**data, **listed}
    assert setup.await_count == setups
    assert entry.state is (ConfigEntryState.LOADED if setups else ConfigEntryState.NOT_LOADED)
    assert "has an update listener" not in caplog.text
    assert reauth_flows(hass) == []


async def test_a_session_refused_right_after_the_login_asks_for_another(
    hass: HomeAssistant, map_connector: MagicMock, cloud_connector: MagicMock, no_store: AsyncMock
) -> None:
    """Home Assistant starts no login while one is open, so the only reload must not end before this one is."""
    entry = await _loaded(hass)
    result = await entry.start_reauth_flow(hass)
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {})
    _answers(map_connector, FailedLoginException())
    cloud_connector.get_devices.return_value = [make_device(**NEW_REGION)]

    result = await _login(hass, result)
    assert result["reason"] == "reauth_successful"
    await hass.async_block_till_done()

    assert entry.state is ConfigEntryState.SETUP_ERROR
    assert len(reauth_flows(hass)) == 1


@pytest.mark.parametrize("state", [ConfigEntryState.LOADED, ConfigEntryState.SETUP_RETRY])
async def test_an_adopted_entry_is_set_up_once(
    hass: HomeAssistant,
    map_connector: MagicMock,
    cloud_connector: MagicMock,
    no_store: AsyncMock,
    caplog: pytest.LogCaptureFixture,
    state: ConfigEntryState,
) -> None:
    """An adopted entry always changes: it gets the unique id it lacked."""
    entry = await _second_entry_of_a_vacuum(hass, map_connector, state)
    _answers(map_connector, Status.OK)

    with patch(SETUP, wraps=async_setup_entry) as setup:
        result = await _add_another_vacuum_at_its_address(hass, cloud_connector)
        await hass.async_block_till_done()

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reauth_successful"
    assert (entry.unique_id, entry.data["device_id"]) == (ANOTHER["mac"], ANOTHER["device_id"])
    assert setup.await_count == 1
    assert entry.state is ConfigEntryState.LOADED
    assert "has an update listener" not in caplog.text


@pytest.mark.parametrize("cancel", [False, True])
async def test_interrupted_adoption_does_not_leave_the_new_login(
    hass: HomeAssistant, map_connector: MagicMock, hass_storage: dict, cancel: bool
) -> None:
    from datetime import timedelta

    from homeassistant.helpers.storage import Store
    from custom_components.better_xiaomi_cloud_map_extractor.store import save_connector_config
    from .cloud import stored_session

    entry = await _second_entry_of_a_vacuum(hass, map_connector)
    session = stored_session(expires_in=timedelta(days=20))
    await save_connector_config(hass, MAC, session, owner=entry)
    assert not await save_connector_config(hass, ANOTHER["mac"], session, owner=entry)
    assert f"{DOMAIN}_{ANOTHER['mac']}" not in hass_storage
    writing, finish = asyncio.Event(), asyncio.Event()
    write = Store.async_save

    async def pause(self, data):
        await write(self, data)
        if self.key == f"{DOMAIN}_{ANOTHER['mac']}":
            writing.set()
            await finish.wait()

    with patch.object(Store, "async_save", pause):
        saving = hass.async_create_task(
            save_connector_config(hass, ANOTHER["mac"], session, owner=entry, adopting=True)
        )
        await writing.wait()
        if cancel:
            saving.cancel()
        else:
            await hass.config_entries.async_remove(entry.entry_id)
        finish.set()
        if cancel:
            with pytest.raises(asyncio.CancelledError):
                await saving
        else:
            assert not await saving
    assert f"{DOMAIN}_{MAC}" in hass_storage
    assert f"{DOMAIN}_{ANOTHER['mac']}" not in hass_storage


async def test_adoption_write_survives_removal_of_previous_target(
    hass: HomeAssistant, map_connector: MagicMock, cloud_connector: MagicMock
) -> None:
    from datetime import timedelta

    from homeassistant.helpers.storage import Store
    from custom_components.better_xiaomi_cloud_map_extractor.store import restore_connector_config
    from .cloud import stored_session

    entry = await _second_entry_of_a_vacuum(hass, map_connector)
    old = MockConfigEntry(domain=DOMAIN, unique_id=None, data={**VIOMI, **ANOTHER, "host": OTHER_HOST})
    old.add_to_hass(hass)
    session = stored_session(expires_in=timedelta(days=10))
    cloud_connector.to_config.return_value = session
    write = Store.async_save
    removing = None

    async def pause(self, data):
        nonlocal removing
        if self.key == f"{DOMAIN}_{ANOTHER['mac']}":
            removing = hass.async_create_task(hass.config_entries.async_remove(old.entry_id), eager_start=True)
            await asyncio.sleep(0)
        await write(self, data)

    with patch.object(Store, "async_save", pause):
        result = await _add_another_vacuum_at_its_address(hass, cloud_connector)
    assert result["reason"] == "reauth_successful"
    assert removing is not None
    await removing
    await hass.async_block_till_done()
    assert entry.unique_id == ANOTHER["mac"]
    assert await restore_connector_config(hass, entry.unique_id) == session


@pytest.mark.parametrize("failed", [False, True])
async def test_old_renewal_finishes_after_switch(
    hass: HomeAssistant, map_connector: MagicMock, cloud_connector: MagicMock, failed: bool
) -> None:
    from datetime import timedelta

    from homeassistant.helpers.storage import Store
    from custom_components import better_xiaomi_cloud_map_extractor as integration
    from custom_components.better_xiaomi_cloud_map_extractor import store
    from .cloud import stored_session

    entry = await _second_entry_of_a_vacuum(hass, map_connector)
    peer = next(e for e in hass.config_entries.async_entries(DOMAIN) if e is not entry)
    save = integration.XiaomiCloudMapExtractorConnector.call_args.args[3]
    new = stored_session(expires_in=timedelta(days=20))
    cloud_connector.to_config.return_value = new
    write = Store.async_save
    started, finish = asyncio.Event(), asyncio.Event()

    async def pause(self, data):
        if self.key == f"{DOMAIN}_{MAC}":
            started.set()
            await finish.wait()
            if failed:
                raise OSError("write")
        await write(self, data)

    with patch.object(Store, "async_save", pause):
        saving = hass.async_create_task(save(stored_session(expires_in=timedelta(days=1))))
        await asyncio.wait_for(started.wait(), 5)
        result = await _add_another_vacuum_at_its_address(hass, cloud_connector)
        assert result["reason"] == "reauth_successful"
        removing = hass.async_create_task(hass.config_entries.async_remove(peer.entry_id), eager_start=True)
        await asyncio.sleep(0)
        finish.set()
        if failed:
            with pytest.raises(OSError):
                await saving
        else:
            await saving
        await removing
    await hass.async_block_till_done()
    await hass.config_entries.async_reload(entry.entry_id)
    assert await store.restore_connector_config(hass, MAC) is None
    assert await store.restore_connector_config(hass, ANOTHER["mac"]) == new


@pytest.mark.parametrize("first_mac", [False, True])
async def test_parallel_login_cannot_rebind_busy_entry(
    hass: HomeAssistant, map_connector: MagicMock, cloud_connector: MagicMock, first_mac: bool
) -> None:
    from datetime import timedelta

    from custom_components.better_xiaomi_cloud_map_extractor.config_flow import XiaomiCloudMapExtractorFlowHandler
    from custom_components.better_xiaomi_cloud_map_extractor.store import restore_connector_config
    from .cloud import stored_session

    entry = await _second_entry_of_a_vacuum(hass, map_connector)
    if first_mac:
        await hass.config_entries.async_unload(entry.entry_id)
        hass.config_entries.async_update_entry(entry, data={**entry.data, "mac": None})
    flow = XiaomiCloudMapExtractorFlowHandler()
    flow.hass = hass
    cloud_connector.to_config.return_value = stored_session(expires_in=timedelta(days=10))
    with pytest.raises(OSError, match="first failed"):
        with flow._login_mac(entry, MAC):
            result = await _add_another_vacuum_at_its_address(hass, cloud_connector)
            raise OSError("first failed")
    assert result.get("errors") == {"base": "session_not_saved"}
    assert await restore_connector_config(hass, ANOTHER["mac"]) is None
    assert entry.unique_id is None


async def test_switch_loses_last_peer(
    hass: HomeAssistant, map_connector: MagicMock, cloud_connector: MagicMock
) -> None:
    from datetime import timedelta
    from homeassistant.helpers.storage import Store
    from custom_components.better_xiaomi_cloud_map_extractor import store
    from .cloud import stored_session

    entry = await _second_entry_of_a_vacuum(hass, map_connector)
    peer = next(e for e in hass.config_entries.async_entries(DOMAIN) if e is not entry)
    session = stored_session(expires_in=timedelta(days=10))
    await store.save_connector_config(hass, MAC, session, owner=peer)
    cloud_connector.to_config.return_value = session
    read = Store.async_load

    async def verify(self):
        if self.key == f"{DOMAIN}_{ANOTHER['mac']}" and hass.config_entries.async_get_entry(peer.entry_id):
            await hass.config_entries.async_remove(peer.entry_id)
        return await read(self)

    with patch.object(Store, "async_load", verify):
        result = await _add_another_vacuum_at_its_address(hass, cloud_connector)
    assert result["reason"] == "reauth_successful"
    await hass.async_block_till_done()
    assert await store.restore_connector_config(hass, ANOTHER["mac"]) == session
    assert await store.restore_connector_config(hass, MAC) is None
