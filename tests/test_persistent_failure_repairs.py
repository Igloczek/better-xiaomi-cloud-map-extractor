"""Failures that keep happening become a Repairs issue with the most direct fix, gone once the map works.

The map update fails the same way several times in a row (FAILURE_THRESHOLD): the vacuum is not in
the configured Xiaomi region, the vacuum refuses the stored token, or Xiaomi has no map to download.
The fix flow looks the vacuum up in every region with the stored session, so nobody logs in again
or types a token from the log, and only asks for a login when the account really lacks the vacuum.
"""

from __future__ import annotations

import datetime
from collections.abc import Generator
from unittest.mock import MagicMock, patch

import pytest
from homeassistant.components.repairs import repairs_flow_manager
from homeassistant.config_entries import SOURCE_REAUTH, ConfigEntryState
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers import issue_registry as ir
from homeassistant.setup import async_setup_component
from .harness import MockConfigEntry

from custom_components.better_xiaomi_cloud_map_extractor.connector.model import (
    XiaomiCloudMapExtractorConnectorStatus as Status,
)
from custom_components.better_xiaomi_cloud_map_extractor.connector.model import XiaomiCloudMapExtractorData
from custom_components.better_xiaomi_cloud_map_extractor.connector.utils.exceptions import (
    DeviceNotFoundException,
    InvalidDeviceTokenException,
    EncryptedMapUnsupportedException,
    MapSavingDisabledException,
)
from custom_components.better_xiaomi_cloud_map_extractor.const import DOMAIN
from custom_components.better_xiaomi_cloud_map_extractor.issues import FAILURE_THRESHOLD, LAN_UNREACHABLE_UPDATES
from custom_components.better_xiaomi_cloud_map_extractor.defaults import default_colors, default_image_config
from custom_components.better_xiaomi_cloud_map_extractor.store import (
    restore_connector_config,
    save_connector_config,
)

from .fake_xiaomi import API, FakeResponse, FakeXiaomiCloud
from .cloud import DEVICE_ID, list_vacuum_in, other_regions_empty, stored_session, vacuum_cloud
from .translations import TRANSLATIONS

MAC = "60:1d:9d:3b:87:37"  # the vacuum vacuum_cloud() lists, on "de" at 192.168.1.14
CLOUD_HOST = "192.168.1.14"
CLOUD_TOKEN = "0" * 32
ENTRY = {
    "host": "192.168.1.99",
    "token": "f" * 32,
    "device_id": DEVICE_ID,
    "model": "viomi.vacuum.v8",
    "mac": MAC,
    "name": "Viomi V8",
    "username": "user@example.com",
    "password": "made-up-password",
    "server": "us",
    "used_map_api": "VIOMI",
}


@pytest.fixture
def cloud() -> Generator[FakeXiaomiCloud]:
    cloud = vacuum_cloud()
    other_regions_empty(cloud)
    with patch(
        "custom_components.better_xiaomi_cloud_map_extractor.repairs.async_create_clientsession",
        lambda hass: cloud.session_creator(),
    ):
        yield cloud


async def _unloaded_entry(
    hass: HomeAssistant, cloud: FakeXiaomiCloud, *, title: str = "Viomi V8", **data
) -> MockConfigEntry:
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id=MAC,
        title=title,
        data={**ENTRY, **data},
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
    session = stored_session(expires_in=datetime.timedelta(days=20))
    cloud.valid_service_tokens.add(session.service_token)
    await save_connector_config(hass, MAC, session)
    return entry


async def _entry(
    hass: HomeAssistant, cloud: FakeXiaomiCloud, map_connector: MagicMock, *, title: str = "Viomi V8", **data
) -> MockConfigEntry:
    entry = await _unloaded_entry(hass, cloud, title=title, **data)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.LOADED
    assert await async_setup_component(hass, "repairs", {})
    return entry


def _fails(map_connector: MagicMock, failure: Exception | Status) -> None:
    if isinstance(failure, Status):
        map_connector.get_data.side_effect = None
        map_connector.get_data.return_value = XiaomiCloudMapExtractorData(status=failure, map_requested=True)
    else:
        map_connector.get_data.side_effect = failure


async def _updates(entry: MockConfigEntry, count: int) -> None:
    for _ in range(count):
        await entry.runtime_data.coordinator.async_refresh()


def _issues(hass: HomeAssistant) -> dict[str, ir.IssueEntry]:
    return {
        issue.translation_key: issue
        for (domain, _), issue in ir.async_get(hass).issues.items()
        if domain == DOMAIN
    }


def _reauth_flows(hass: HomeAssistant) -> list:
    return [f for f in hass.config_entries.flow.async_progress_by_handler(DOMAIN) if f["context"]["source"] == SOURCE_REAUTH]


FAILURES = {
    "not in the configured region": (DeviceNotFoundException(), "device_not_found"),
    "token refused on the LAN": (InvalidDeviceTokenException("DeviceException"), "vacuum_token"),
    "map download keeps failing": (Status.FAILED_MAP_DOWNLOAD, "map_download_failing"),
}


@pytest.mark.parametrize(("failure", "key"), FAILURES.values(), ids=FAILURES.keys())
async def test_repeated_failure_raises_a_fixable_issue_and_success_clears_it(
    hass: HomeAssistant, cloud: FakeXiaomiCloud, map_connector: MagicMock, failure, key: str
) -> None:
    entry = await _entry(hass, cloud, map_connector)

    _fails(map_connector, failure)
    await _updates(entry, FAILURE_THRESHOLD - 1)
    assert key not in _issues(hass), "a single bad update is not worth a repair"

    await _updates(entry, 1)
    issue = _issues(hass)[key]
    assert issue.is_fixable
    assert issue.translation_placeholders["name"] == "Viomi V8"
    assert not _reauth_flows(hass), "the vacuum, not the login, is the problem: no reauth"

    _fails(map_connector, Status.OK)
    await _updates(entry, 1)
    assert key not in _issues(hass)


MAP_SAVING_OFF = {
    "last map kept": Status.MAP_SAVING_DISABLED,
    "no map to keep": MapSavingDisabledException(),
}


@pytest.mark.parametrize("failure", MAP_SAVING_OFF.values(), ids=MAP_SAVING_OFF.keys())
async def test_map_saving_off_raises_one_issue_until_the_next_good_map(
    hass: HomeAssistant, cloud: FakeXiaomiCloud, map_connector: MagicMock, failure
) -> None:
    """An Ijai vacuum with map saving off in Xiaomi Home (upstream #759): one issue that says so.

    Nothing in Home Assistant fixes it, so the issue has no fix flow; it goes away with the next map.
    """
    entry = await _entry(hass, cloud, map_connector)

    _fails(map_connector, failure)
    await _updates(entry, FAILURE_THRESHOLD - 1)
    assert not _issues(hass), "a single bad update is not worth a repair"

    await _updates(entry, FAILURE_THRESHOLD + 1)
    assert list(_issues(hass)) == ["map_saving_disabled"], "one issue, not the generic map failure too"
    issue = _issues(hass)["map_saving_disabled"]
    assert not issue.is_fixable
    assert issue.translation_placeholders["name"] == "Viomi V8"
    texts = TRANSLATIONS["issues"]["map_saving_disabled"]
    assert "turn on map saving in the xiaomi home app" in texts["description"].lower()
    assert not _reauth_flows(hass)

    _fails(map_connector, Status.OK)
    await _updates(entry, 1)
    assert not _issues(hass)


async def test_map_saving_off_at_setup_says_what_to_do(
    hass: HomeAssistant, cloud: FakeXiaomiCloud, map_connector: MagicMock
) -> None:
    """No map yet: setup is retried with the message on the integration card ("Failed setup, will retry")."""
    map_connector.get_data.side_effect = MapSavingDisabledException()
    entry = await _unloaded_entry(hass, cloud)

    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    assert entry.state is ConfigEntryState.SETUP_RETRY
    assert entry.error_reason_translation_key == "map_saving_disabled"


MAP_ENCRYPTED = {
    "last map kept": Status.MAP_ENCRYPTED,
    "no map to keep": EncryptedMapUnsupportedException("dreame.vacuum.md1808"),
}


@pytest.mark.parametrize("failure", MAP_ENCRYPTED.values(), ids=MAP_ENCRYPTED.keys())
async def test_encrypted_map_raises_one_issue_until_the_next_good_map(
    hass: HomeAssistant, cloud: FakeXiaomiCloud, map_connector: MagicMock, failure
) -> None:
    """A Dreame model whose map comes encrypted with an unknown IV (upstream #450): one issue that says
    so and names the model. Nothing in Home Assistant fixes it, so the issue has no fix flow."""
    entry = await _entry(hass, cloud, map_connector, model="dreame.vacuum.md1808")

    _fails(map_connector, failure)
    await _updates(entry, FAILURE_THRESHOLD - 1)
    assert not _issues(hass)

    await _updates(entry, FAILURE_THRESHOLD + 1)
    assert list(_issues(hass)) == ["map_encrypted"]
    issue = _issues(hass)["map_encrypted"]
    assert not issue.is_fixable
    assert issue.translation_placeholders["model"] == "dreame.vacuum.md1808"
    assert issue.translation_placeholders["issues_url"].startswith(
        "https://github.com/Igloczek/better-xiaomi-cloud-map-extractor/")
    texts = TRANSLATIONS["issues"]["map_encrypted"]
    assert "{model}" in texts["description"] and "{issues_url}" in texts["description"]
    assert not _reauth_flows(hass)

    _fails(map_connector, Status.OK)
    await _updates(entry, 1)
    assert not _issues(hass)


async def test_failures_must_be_consecutive(
    hass: HomeAssistant, cloud: FakeXiaomiCloud, map_connector: MagicMock
) -> None:
    entry = await _entry(hass, cloud, map_connector)
    for _ in range(3):
        _fails(map_connector, DeviceNotFoundException())
        await _updates(entry, FAILURE_THRESHOLD - 1)
        _fails(map_connector, Status.OK)
        await _updates(entry, 1)

    assert not _issues(hass)


async def _fix(hass: HomeAssistant, key: str) -> tuple:
    manager = repairs_flow_manager(hass)
    result = await manager.async_init(DOMAIN, data={"issue_id": _issues(hass)[key].issue_id})
    return manager, result


async def test_region_fix_moves_the_entry_to_the_region_that_has_the_vacuum(
    hass: HomeAssistant, cloud: FakeXiaomiCloud, map_connector: MagicMock
) -> None:
    entry = await _entry(hass, cloud, map_connector)
    _fails(map_connector, DeviceNotFoundException())
    await _updates(entry, FAILURE_THRESHOLD)

    manager, result = await _fix(hass, "device_not_found")
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "confirm_device"
    assert result["description_placeholders"]["server"] == "de"
    assert result["description_placeholders"]["host"] == CLOUD_HOST

    _fails(map_connector, Status.OK)
    result = await manager.async_configure(result["flow_id"], {})
    await hass.async_block_till_done()

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert (entry.data["server"], entry.data["host"], entry.data["token"]) == ("de", CLOUD_HOST, CLOUD_TOKEN)
    assert entry.state is ConfigEntryState.LOADED
    assert not _issues(hass)


# Entry titles that name the integration, not the vacuum: v3.0.0-alpha-24's import of v2 YAML (kept by
# the import from the original) and this integration's own import of v2 YAML.
GENERIC_TITLES = {
    "alpha-24 YAML import": "Xiaomi Cloud Map Extractor",
    "own YAML import": "Better Xiaomi Cloud Map Extractor",
}


@pytest.mark.parametrize("title", GENERIC_TITLES.values(), ids=GENERIC_TITLES.keys())
async def test_issue_and_fix_name_the_vacuum_not_the_integration(
    hass: HomeAssistant, cloud: FakeXiaomiCloud, map_connector: MagicMock, title: str
) -> None:
    """The maintainer's repair read "Update Xiaomi Cloud Map Extractor" and "Xiaomi Cloud lists Xiaomi
    Cloud Map Extractor in the de region": an entry imported from v2 YAML is titled after the
    integration, so the vacuum's name comes from the entry's data."""
    entry = await _entry(hass, cloud, map_connector, title=title)
    _fails(map_connector, DeviceNotFoundException())
    await _updates(entry, FAILURE_THRESHOLD)

    assert _issues(hass)["device_not_found"].translation_placeholders["name"] == "Viomi V8"
    _, result = await _fix(hass, "device_not_found")
    assert result["step_id"] == "confirm_device"
    assert result["description_placeholders"]["name"] == "Viomi V8"


async def test_issue_names_a_renamed_entry_by_its_title(
    hass: HomeAssistant, cloud: FakeXiaomiCloud, map_connector: MagicMock
) -> None:
    entry = await _entry(hass, cloud, map_connector, title="Downstairs")
    _fails(map_connector, DeviceNotFoundException())
    await _updates(entry, FAILURE_THRESHOLD)

    assert _issues(hass)["device_not_found"].translation_placeholders["name"] == "Downstairs"


async def test_token_fix_offers_the_cloud_values_and_saves_what_is_submitted(
    hass: HomeAssistant, cloud: FakeXiaomiCloud, map_connector: MagicMock
) -> None:
    entry = await _entry(hass, cloud, map_connector, server="de")
    _fails(map_connector, InvalidDeviceTokenException())
    await _updates(entry, FAILURE_THRESHOLD)

    manager, result = await _fix(hass, "vacuum_token")
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "vacuum"
    defaults = {str(key): key.default() for key in result["data_schema"].schema}
    assert defaults == {"host": CLOUD_HOST, "token": CLOUD_TOKEN}

    _fails(map_connector, Status.OK)
    result = await manager.async_configure(result["flow_id"], {"host": " 192.168.1.20 ", "token": CLOUD_TOKEN})
    await hass.async_block_till_done()

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert (entry.data["host"], entry.data["token"]) == ("192.168.1.20", CLOUD_TOKEN)
    assert not _issues(hass)


async def test_token_fix_without_the_cloud_offers_the_stored_values(
    hass: HomeAssistant, cloud: FakeXiaomiCloud, map_connector: MagicMock
) -> None:
    entry = await _entry(hass, cloud, map_connector, server="de")
    cloud.on("POST", f"{API}/v2/homeroom/gethome", lambda r: FakeResponse(status=502, body="<html/>"))
    _fails(map_connector, InvalidDeviceTokenException())
    await _updates(entry, FAILURE_THRESHOLD)

    _, result = await _fix(hass, "vacuum_token")

    assert result["step_id"] == "vacuum"
    defaults = {str(key): key.default() for key in result["data_schema"].schema}
    assert defaults == {"host": ENTRY["host"], "token": ENTRY["token"]}


async def test_map_download_fix_when_the_settings_already_match(
    hass: HomeAssistant, cloud: FakeXiaomiCloud, map_connector: MagicMock
) -> None:
    entry = await _entry(hass, cloud, map_connector, server="de", host=CLOUD_HOST, token=CLOUD_TOKEN)
    _fails(map_connector, Status.FAILED_MAP_DOWNLOAD)
    await _updates(entry, FAILURE_THRESHOLD)

    manager, result = await _fix(hass, "map_download_failing")
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "settings_match"

    result = await manager.async_configure(result["flow_id"], {})
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert entry.data["server"] == "de"


# How entries store the values the cloud lists, when nothing changed: every shape must compare equal.
HEX_TOKEN = "0a1b2c3d4e5f" * 2 + "abcdef12"
SAME_DEVICE = {
    "this integration's flow": ("Viomi V8", {}),
    "alpha-24 YAML import": (
        "Xiaomi Cloud Map Extractor", {"used_map_api": None, "token": HEX_TOKEN.upper()}
    ),
    "v2 YAML token in capitals": ("Better Xiaomi Cloud Map Extractor", {"token": HEX_TOKEN.upper()}),
    "v2 YAML host with spaces": ("Viomi V8", {"host": f" {CLOUD_HOST} "}),
}


@pytest.mark.parametrize(("title", "shape"), SAME_DEVICE.values(), ids=SAME_DEVICE.keys())
async def test_fix_offers_no_update_when_the_cloud_lists_the_same_vacuum(
    hass: HomeAssistant, cloud: FakeXiaomiCloud, map_connector: MagicMock, title: str, shape: dict
) -> None:
    """The fix step "Update <vacuum>" claims Xiaomi Cloud lists something new. A token typed in capitals into v2 YAML is
    the same token as the cloud's lower-case one, so the fix must say the settings match."""
    list_vacuum_in(cloud, "de", token=HEX_TOKEN)
    data = {"server": "de", "host": CLOUD_HOST, "token": HEX_TOKEN, **shape}
    entry = await _entry(hass, cloud, map_connector, title=title, **data)
    _fails(map_connector, Status.FAILED_MAP_DOWNLOAD)
    await _updates(entry, FAILURE_THRESHOLD)

    _, result = await _fix(hass, "map_download_failing")

    assert result["step_id"] == "settings_match"
    assert result["description_placeholders"]["name"] == "Viomi V8"


@pytest.mark.parametrize("failure", ["map_download_failing", "device_not_found"])
async def test_fix_when_xiaomi_lists_the_vacuum_offline_says_so(
    hass: HomeAssistant, cloud: FakeXiaomiCloud, map_connector: MagicMock, failure: str
) -> None:
    """#75: the settings match, but Xiaomi Cloud lists the vacuum offline. "Open the map in the app or
    let it finish a cleaning" cannot help then: an offline vacuum uploads no map at all."""
    list_vacuum_in(cloud, "de", isOnline=False)
    entry = await _entry(hass, cloud, map_connector, server="de", host=CLOUD_HOST, token=CLOUD_TOKEN)
    _fails(map_connector, Status.FAILED_MAP_DOWNLOAD if failure == "map_download_failing" else DeviceNotFoundException())
    await _updates(entry, FAILURE_THRESHOLD)

    manager, result = await _fix(hass, failure)
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "vacuum_offline"
    assert result["description_placeholders"]["name"] == "Viomi V8"

    result = await manager.async_configure(result["flow_id"], {})
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert (entry.data["server"], entry.data["host"]) == ("de", CLOUD_HOST)


async def test_fix_when_xiaomi_does_not_say_whether_the_vacuum_is_online_keeps_settings_match(
    hass: HomeAssistant, cloud: FakeXiaomiCloud, map_connector: MagicMock
) -> None:
    list_vacuum_in(cloud, "de", isOnline=None)
    entry = await _entry(hass, cloud, map_connector, server="de", host=CLOUD_HOST, token=CLOUD_TOKEN)
    _fails(map_connector, Status.FAILED_MAP_DOWNLOAD)
    await _updates(entry, FAILURE_THRESHOLD)

    _, result = await _fix(hass, "map_download_failing")
    assert result["step_id"] == "settings_match"


async def test_vacuum_listed_in_several_regions_keeps_the_configured_region(
    hass: HomeAssistant, cloud: FakeXiaomiCloud, map_connector: MagicMock
) -> None:
    """#75: Xiaomi also lists the de vacuum in cn (listed first). The fix must not move it to cn."""
    list_vacuum_in(cloud, "cn")
    entry = await _entry(hass, cloud, map_connector, server="de", host=CLOUD_HOST, token=CLOUD_TOKEN)
    _fails(map_connector, Status.FAILED_MAP_DOWNLOAD)
    await _updates(entry, FAILURE_THRESHOLD)

    manager, result = await _fix(hass, "map_download_failing")
    assert result["step_id"] == "settings_match"
    assert result["description_placeholders"]["server"] == "de"

    await manager.async_configure(result["flow_id"], {})
    assert entry.data["server"] == "de"


async def test_region_fix_prefers_the_region_where_the_vacuum_is_online(
    hass: HomeAssistant, cloud: FakeXiaomiCloud, map_connector: MagicMock
) -> None:
    """A stale offline copy in cn is not the region to move to; the online listing in de is."""
    list_vacuum_in(cloud, "cn", isOnline=False, localip="10.0.0.5")
    entry = await _entry(hass, cloud, map_connector)  # on "us", which does not list the vacuum
    _fails(map_connector, DeviceNotFoundException())
    await _updates(entry, FAILURE_THRESHOLD)

    manager, result = await _fix(hass, "device_not_found")
    assert result["step_id"] == "confirm_device"
    assert result["description_placeholders"]["server"] == "de"

    await manager.async_configure(result["flow_id"], {})
    assert (entry.data["server"], entry.data["host"]) == ("de", CLOUD_HOST)


async def test_configured_region_offline_moves_to_the_region_where_the_vacuum_is_online(
    hass: HomeAssistant, cloud: FakeXiaomiCloud, map_connector: MagicMock
) -> None:
    """Re-bound to another region in Xiaomi Home: the configured listing is the stale, offline one."""
    list_vacuum_in(cloud, "cn", isOnline=False)
    entry = await _entry(hass, cloud, map_connector, server="cn", host=CLOUD_HOST, token=CLOUD_TOKEN)
    _fails(map_connector, Status.FAILED_MAP_DOWNLOAD)
    await _updates(entry, FAILURE_THRESHOLD)

    _, result = await _fix(hass, "map_download_failing")
    assert result["step_id"] == "confirm_device"
    assert result["description_placeholders"]["server"] == "de"


async def test_region_fix_asks_which_region_when_the_cloud_cannot_tell(
    hass: HomeAssistant, cloud: FakeXiaomiCloud, map_connector: MagicMock
) -> None:
    """Online in two regions, neither configured: the user picks; list order never decides."""
    list_vacuum_in(cloud, "cn", localip="10.0.0.5")
    entry = await _entry(hass, cloud, map_connector)  # on "us"
    _fails(map_connector, DeviceNotFoundException())
    await _updates(entry, FAILURE_THRESHOLD)

    manager, result = await _fix(hass, "device_not_found")
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "select_region"
    assert "server" not in result["description_placeholders"]
    options = result["data_schema"].schema["server"].config["options"]
    assert [o["value"] for o in options] == ["cn", "de"]

    _fails(map_connector, Status.OK)
    result = await manager.async_configure(result["flow_id"], {"server": "de"})
    await hass.async_block_till_done()

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert (entry.data["server"], entry.data["host"], entry.data["token"]) == ("de", CLOUD_HOST, CLOUD_TOKEN)
    assert not _issues(hass)


async def test_fix_when_the_account_does_not_have_the_vacuum_starts_reauth(
    hass: HomeAssistant, cloud: FakeXiaomiCloud, map_connector: MagicMock
) -> None:
    entry = await _entry(hass, cloud, map_connector)
    cloud.encrypted_api("/v2/homeroom/gethome", {"result": {"homelist": []}})
    _fails(map_connector, DeviceNotFoundException())
    await _updates(entry, FAILURE_THRESHOLD)

    manager, result = await _fix(hass, "device_not_found")
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "not_in_account"

    result = await manager.async_configure(result["flow_id"], {})
    await hass.async_block_till_done()
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert _reauth_flows(hass)


async def test_fix_renews_a_rejected_session_with_the_pass_token(
    hass: HomeAssistant, cloud: FakeXiaomiCloud, map_connector: MagicMock
) -> None:
    entry = await _entry(hass, cloud, map_connector)
    cloud.valid_service_tokens.clear()  # the stored serviceToken expired
    cloud.pass_token_login()
    cloud.sts_issuing("renewed-service-token")
    _fails(map_connector, DeviceNotFoundException())
    await _updates(entry, FAILURE_THRESHOLD)

    _, result = await _fix(hass, "device_not_found")

    assert result["step_id"] == "confirm_device"
    assert (await restore_connector_config(hass, MAC)).service_token == "renewed-service-token"


async def test_fix_with_a_session_that_cannot_be_renewed_starts_reauth(
    hass: HomeAssistant, cloud: FakeXiaomiCloud, map_connector: MagicMock
) -> None:
    entry = await _entry(hass, cloud, map_connector)
    cloud.valid_service_tokens.clear()
    cloud.pass_token_login(accepted=False)
    _fails(map_connector, DeviceNotFoundException())
    await _updates(entry, FAILURE_THRESHOLD)

    manager, result = await _fix(hass, "device_not_found")
    assert result["step_id"] == "login_needed"

    await manager.async_configure(result["flow_id"], {})
    await hass.async_block_till_done()
    assert _reauth_flows(hass)


async def test_fix_after_a_background_login_that_needs_the_user_starts_reauth_without_asking_xiaomi(
    hass: HomeAssistant, cloud: FakeXiaomiCloud, map_connector: MagicMock
) -> None:
    """A captcha or verification is only the user's to resolve: the fix doesn't ask Xiaomi again."""
    entry = await _entry(hass, cloud, map_connector)
    _fails(map_connector, DeviceNotFoundException())
    await _updates(entry, FAILURE_THRESHOLD)
    stored = await restore_connector_config(hass, MAC)
    stored.needs_user = "captcha_required"
    await save_connector_config(hass, MAC, stored)
    cloud.requests.clear()

    manager, result = await _fix(hass, "device_not_found")

    assert result["step_id"] == "login_needed"
    assert cloud.requests == []
    await manager.async_configure(result["flow_id"], {})
    await hass.async_block_till_done()
    assert _reauth_flows(hass)


async def test_fix_with_xiaomi_unreachable_shows_an_error_and_retries(
    hass: HomeAssistant, cloud: FakeXiaomiCloud, map_connector: MagicMock
) -> None:
    entry = await _entry(hass, cloud, map_connector)
    cloud.on("POST", f"{API}/v2/homeroom/gethome", lambda r: FakeResponse(status=502, body="<html/>"))
    _fails(map_connector, DeviceNotFoundException())
    await _updates(entry, FAILURE_THRESHOLD)

    manager, result = await _fix(hass, "device_not_found")
    assert result["step_id"] == "lookup_failed"
    assert result["errors"] == {"base": "cannot_connect"}

    cloud.encrypted_api(
        "/v2/homeroom/gethome", {"result": {"homelist": [{"id": "1", "uid": 1615523263}]}}
    )
    result = await manager.async_configure(result["flow_id"], {})
    assert result["step_id"] == "confirm_device"


def _lan(map_connector: MagicMock, reachable: bool | None) -> None:
    map_connector.get_data.side_effect = None
    map_connector.get_data.return_value = XiaomiCloudMapExtractorData(status=Status.OK, lan_reachable=reachable)


async def test_lan_fix_offers_the_cloud_address_and_the_map_alone_does_not_clear_it(
    hass: HomeAssistant, cloud: FakeXiaomiCloud, map_connector: MagicMock
) -> None:
    """Cloud maps keep working while the vacuum is unreachable on the LAN, so only the vacuum answering
    again clears this issue. The fix is the same as for a refused token: the address and token Xiaomi
    Cloud lists now."""
    entry = await _entry(hass, cloud, map_connector, server="de")
    _lan(map_connector, False)
    await _updates(entry, LAN_UNREACHABLE_UPDATES)
    assert "vacuum_unreachable" in _issues(hass)

    _lan(map_connector, None)  # an update that did not ask the vacuum tells nothing
    await _updates(entry, 1)
    assert "vacuum_unreachable" in _issues(hass)

    manager, result = await _fix(hass, "vacuum_unreachable")
    assert result["step_id"] == "vacuum"
    defaults = {str(key): key.default() for key in result["data_schema"].schema}
    assert defaults == {"host": CLOUD_HOST, "token": CLOUD_TOKEN}

    _lan(map_connector, True)
    result = await manager.async_configure(result["flow_id"], {"host": CLOUD_HOST, "token": CLOUD_TOKEN})
    await hass.async_block_till_done()

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert entry.data["host"] == CLOUD_HOST
    assert not _issues(hass)


async def test_removing_the_entry_removes_its_issues(
    hass: HomeAssistant, cloud: FakeXiaomiCloud, map_connector: MagicMock
) -> None:
    entry = await _entry(hass, cloud, map_connector)
    _fails(map_connector, DeviceNotFoundException())
    await _updates(entry, FAILURE_THRESHOLD)
    assert _issues(hass)

    await hass.config_entries.async_remove(entry.entry_id)

    assert not _issues(hass)


async def test_token_fix_rejects_blank_host(
    hass: HomeAssistant, cloud: FakeXiaomiCloud, map_connector: MagicMock
) -> None:
    entry = await _entry(hass, cloud, map_connector, server="de")
    _fails(map_connector, InvalidDeviceTokenException())
    await _updates(entry, FAILURE_THRESHOLD)
    manager, result = await _fix(hass, "vacuum_token")
    before = dict(entry.data)
    submitted = {"host": "   ", "token": "b" * 32}
    result = await manager.async_configure(result["flow_id"], submitted)

    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"host": "invalid_host"}
    assert entry.data == before
    assert result["data_schema"]({}) == submitted


async def test_token_fix_refuses_a_token_that_is_not_32_hex_characters(
    hass: HomeAssistant, cloud: FakeXiaomiCloud, map_connector: MagicMock
) -> None:
    entry = await _entry(hass, cloud, map_connector, server="de")
    _fails(map_connector, InvalidDeviceTokenException())
    await _updates(entry, FAILURE_THRESHOLD)
    manager, result = await _fix(hass, "vacuum_token")
    assert result["step_id"] == "vacuum"

    submitted = {"host": " vacuum.local ", "token": "not-a-token"}
    result = await manager.async_configure(result["flow_id"], submitted)

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "vacuum"
    assert result["errors"] == {"token": "invalid_token"}
    assert entry.data["token"] == ENTRY["token"]

    defaults = result["data_schema"]({})
    assert defaults == submitted
    _fails(map_connector, Status.OK)
    result = await manager.async_configure(result["flow_id"], {**defaults, "token": f" {CLOUD_TOKEN} "})
    await hass.async_block_till_done()
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert entry.data["token"] == CLOUD_TOKEN
    assert entry.data["host"] == "vacuum.local"


async def test_repair_renewal_after_removal(
    hass: HomeAssistant, cloud: FakeXiaomiCloud, map_connector: MagicMock
) -> None:
    entry = await _entry(hass, cloud, map_connector)
    cloud.valid_service_tokens.clear()
    cloud.pass_token_login()
    cloud.sts_issuing("renewed")
    _fails(map_connector, DeviceNotFoundException())
    await _updates(entry, FAILURE_THRESHOLD)

    async def save(*args, **kwargs):
        await hass.config_entries.async_remove(entry.entry_id)
        await save_connector_config(*args, **kwargs)

    with patch(f"custom_components.{DOMAIN}.repairs.save_connector_config", save):
        _, result = await _fix(hass, "device_not_found")
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert "renewed" in cloud.valid_service_tokens
    assert await restore_connector_config(hass, MAC) is None


async def test_repair_lookup_fails_after_removal(
    hass: HomeAssistant, cloud: FakeXiaomiCloud, map_connector: MagicMock
) -> None:
    entry = await _entry(hass, cloud, map_connector)
    _fails(map_connector, DeviceNotFoundException())
    await _updates(entry, FAILURE_THRESHOLD)

    async def lookup():
        await hass.config_entries.async_remove(entry.entry_id)
        raise TimeoutError

    with patch(f"custom_components.{DOMAIN}.repairs.VacuumLookupRepairFlow._find_vacuum", side_effect=lookup):
        _, result = await _fix(hass, "device_not_found")
    assert result["type"] is FlowResultType.CREATE_ENTRY


async def test_fix_uses_active_import(
    hass: HomeAssistant, cloud: FakeXiaomiCloud, map_connector: MagicMock, hass_storage: dict
) -> None:
    from custom_components.better_xiaomi_cloud_map_extractor.store import UNSAVED_SESSIONS

    entry = await _entry(hass, cloud, map_connector)
    hass.data[UNSAVED_SESSIONS] = {entry.entry_id: hass_storage.pop(f"{DOMAIN}_{MAC}")["data"]}
    _fails(map_connector, DeviceNotFoundException())
    await _updates(entry, FAILURE_THRESHOLD)
    _, result = await _fix(hass, "device_not_found")
    assert result["step_id"] == "confirm_device"


async def test_repair_retries_renewal(
    hass: HomeAssistant, cloud: FakeXiaomiCloud, map_connector: MagicMock
) -> None:
    from custom_components.better_xiaomi_cloud_map_extractor.store import UNSAVED_SESSIONS

    entry = await _entry(hass, cloud, map_connector)
    hass.data[UNSAVED_SESSIONS] = {entry.entry_id: await restore_connector_config(hass, MAC)}
    cloud.valid_service_tokens.clear()
    cloud.pass_token_login()
    cloud.sts_issuing("renewed")
    _fails(map_connector, DeviceNotFoundException())
    await _updates(entry, FAILURE_THRESHOLD)
    with patch(f"custom_components.{DOMAIN}.repairs.save_connector_config", side_effect=OSError):
        _, result = await _fix(hass, "device_not_found")
    assert result["step_id"] == "confirm_device"
    assert hass.data[UNSAVED_SESSIONS][entry.entry_id].service_token == "renewed"
