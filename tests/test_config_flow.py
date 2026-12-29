"""Config flow: cloud login, vacuum selection and entry creation.

What depends on the Xiaomi cloud's answers (the login, the device list and what it says of each
vacuum) runs against the fake cloud with the real connector (`flow_cloud`): a `MagicMock`
connector hands the flow tidy objects the real cloud does not always send. The `cloud_connector`
mock remains for flow plumbing: errors no cloud answer produces, and reauth.
"""

from __future__ import annotations

import hashlib
from unittest.mock import AsyncMock, MagicMock

import pytest
from homeassistant import config_entries
from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from .harness import MockConfigEntry

from custom_components.better_xiaomi_cloud_map_extractor.flow import vacuum
from custom_components.better_xiaomi_cloud_map_extractor.connector.xiaomi_cloud.client import XiaomiCloudClient
from custom_components.better_xiaomi_cloud_map_extractor.defaults import default_options
from custom_components.better_xiaomi_cloud_map_extractor.connector.utils.exceptions import (
    CaptchaRequiredException,
    TwoFactorAuthRequiredException,
)
from custom_components.better_xiaomi_cloud_map_extractor.const import (
    CONF_CAPTCHA_CODE,
    CONF_DRAWABLES,
    CONF_TWO_FACTOR_CODE,
    CONF_USED_MAP_API,
    DOMAIN,
)

from .cloud import device_listing, list_devices_in
from .const import ENTRY_DATA, HOST, MAC, PASSWORD, TOKEN, USERNAME, VACUUM_DEVICE
from .fake_xiaomi import C_USER_ID, PASS_TOKEN, SERVICE_LOGIN_AUTH2, USER_ID, FakeXiaomiCloud
from .entries import make_device, OPTIONS

# An entry the flow creates is set up with the mocked map connector: the map is not under test here.
pytestmark = pytest.mark.usefixtures("no_store", "map_connector")


async def _start_credentials_login(hass: HomeAssistant) -> dict:
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": config_entries.SOURCE_USER})
    assert result["type"] is FlowResultType.MENU
    assert result["menu_options"] == ["auth_credentials", "auth_qr"]
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {"next_step_id": "auth_credentials"})
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "auth_credentials"
    return result


async def _submit_credentials(hass: HomeAssistant, result: dict) -> dict:
    return await hass.config_entries.flow.async_configure(
        result["flow_id"], {"username": USERNAME, "password": PASSWORD}
    )


async def _confirm(hass: HomeAssistant, result: dict, used_map_api: str = "VIOMI") -> dict:
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "confirm_data"
    return await hass.config_entries.flow.async_configure(
        result["flow_id"], {"host": HOST, "token": TOKEN, CONF_USED_MAP_API: used_map_api}
    )


async def test_credentials_login_creates_entry(
    hass: HomeAssistant, flow_cloud: FakeXiaomiCloud, no_store: AsyncMock
) -> None:
    result = await _submit_credentials(hass, await _start_credentials_login(hass))
    [login] = flow_cloud.calls(SERVICE_LOGIN_AUTH2)
    assert (login.params["user"], login.params["hash"]) == (USERNAME, hashlib.md5(PASSWORD.encode()).hexdigest().upper())

    result = await _confirm(hass, result)

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "Living room vacuum"
    assert result["data"] == ENTRY_DATA
    assert result["result"].unique_id == MAC
    options = result["options"]
    assert options == default_options()
    assert "room_names" not in options[CONF_DRAWABLES]
    mac, session = no_store.await_args.args[1:]
    assert mac.lower() == MAC
    assert (str(session.user_id), session.c_user_id, session.pass_token) == (USER_ID, C_USER_ID, PASS_TOKEN)
    assert (session.service_token, session.server) == ("flow-service-token", "de")
    # The stored session finds the vacuum again after a restart, without another password login.
    restored = await XiaomiCloudClient.from_config(session, flow_cloud.session_creator)
    assert [device.device_id for device in await restored.get_devices("de")] == [VACUUM_DEVICE["device_id"]]
    assert flow_cloud.password_login_count() == 1


async def test_confirm_data_suggests_cloud_values_and_detected_api(
    hass: HomeAssistant, flow_cloud: FakeXiaomiCloud
) -> None:
    result = await _submit_credentials(hass, await _start_credentials_login(hass))

    defaults = {str(key): key.default() for key in result["data_schema"].schema}
    assert defaults == {"host": HOST, "token": TOKEN, CONF_USED_MAP_API: "VIOMI"}


async def test_failed_login_shows_error_and_allows_retry(hass: HomeAssistant, flow_cloud: FakeXiaomiCloud) -> None:
    flow_cloud.password_login("invalid")
    result = await _submit_credentials(hass, await _start_credentials_login(hass))

    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": "cloud_login_error"}

    flow_cloud.password_login("ok")
    result = await _submit_credentials(hass, result)
    assert result["step_id"] == "confirm_data"


async def test_login_returning_none_shows_error(hass: HomeAssistant, cloud_connector: MagicMock) -> None:
    cloud_connector.login_with_credentials.return_value = None
    result = await _submit_credentials(hass, await _start_credentials_login(hass))

    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": "cloud_login_error"}


async def test_unexpected_login_error_shows_error(hass: HomeAssistant, cloud_connector: MagicMock) -> None:
    """Never "Unknown error": the form says what happened and the login can be retried."""
    cloud_connector.login_with_credentials.side_effect = [RuntimeError("boom"), "user_id"]
    result = await _submit_credentials(hass, await _start_credentials_login(hass))

    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": "unexpected_response"}
    result = await _submit_credentials(hass, result)
    assert result["step_id"] == "confirm_data"


async def test_captcha_then_login(hass: HomeAssistant, cloud_connector: MagicMock) -> None:
    cloud_connector.login_with_credentials.side_effect = CaptchaRequiredException("https://captcha", b"png")
    cloud_connector.continue_login_with_captcha = AsyncMock(return_value="user_id")
    result = await _submit_credentials(hass, await _start_credentials_login(hass))

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "auth_captcha"
    assert result["description_placeholders"] == {"captcha_image_b64": "cG5n"}

    result = await hass.config_entries.flow.async_configure(result["flow_id"], {CONF_CAPTCHA_CODE: "abcd"})
    cloud_connector.continue_login_with_captcha.assert_awaited_once_with("abcd")
    result = await _confirm(hass, result)
    assert result["type"] is FlowResultType.CREATE_ENTRY


async def test_wrong_captcha_shows_new_captcha(hass: HomeAssistant, cloud_connector: MagicMock) -> None:
    cloud_connector.login_with_credentials.side_effect = CaptchaRequiredException("https://captcha", b"one")
    cloud_connector.continue_login_with_captcha = AsyncMock(
        side_effect=CaptchaRequiredException("https://captcha", b"two")
    )
    result = await _submit_credentials(hass, await _start_credentials_login(hass))
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {CONF_CAPTCHA_CODE: "wrong"})

    assert result["step_id"] == "auth_captcha"
    assert result["errors"] == {CONF_CAPTCHA_CODE: "invalid_captcha"}
    assert result["description_placeholders"] == {"captcha_image_b64": "dHdv"}


async def test_two_factor_then_login(hass: HomeAssistant, cloud_connector: MagicMock) -> None:
    two_factor = TwoFactorAuthRequiredException("https://2fa", "context")
    cloud_connector.login_with_credentials.side_effect = two_factor
    cloud_connector.continue_login_with_two_factor = AsyncMock(return_value=True)
    result = await _submit_credentials(hass, await _start_credentials_login(hass))

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "auth_two_factor"

    result = await hass.config_entries.flow.async_configure(result["flow_id"], {CONF_TWO_FACTOR_CODE: "123456"})
    cloud_connector.continue_login_with_two_factor.assert_awaited_once_with("123456", two_factor)
    result = await _confirm(hass, result)
    assert result["type"] is FlowResultType.CREATE_ENTRY


async def test_no_vacuums_in_account_aborts(hass: HomeAssistant, flow_cloud: FakeXiaomiCloud) -> None:
    list_devices_in(flow_cloud, "de", device_listing(spec_type="urn:miot-spec-v2:device:light:0000A001"))
    result = await _submit_credentials(hass, await _start_credentials_login(hass))

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "cloud_no_devices"


async def test_vacuum_listed_in_several_regions_offers_the_one_where_it_is_online(
    hass: HomeAssistant, flow_cloud: FakeXiaomiCloud
) -> None:
    """#75: a stale offline cn copy is not offered next to the online listing."""
    list_devices_in(flow_cloud, "cn", device_listing(isOnline=False))
    list_devices_in(flow_cloud, "de", device_listing(isOnline=True))
    result = await _confirm(hass, await _submit_credentials(hass, await _start_credentials_login(hass)))

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"]["server"] == "de"


async def test_vacuum_in_several_regions_the_cloud_cannot_tell_apart_lets_the_user_pick(
    hass: HomeAssistant, flow_cloud: FakeXiaomiCloud
) -> None:
    list_devices_in(flow_cloud, "cn", device_listing(without=("isOnline",)))
    list_devices_in(flow_cloud, "de", device_listing(without=("isOnline",)))
    result = await _submit_credentials(hass, await _start_credentials_login(hass))

    assert result["step_id"] == "select_vacuum"
    options = result["data_schema"].schema["select_vacuum"].config["options"]
    assert sorted(o["value"] for o in options) == ["cn_123456789", "de_123456789"]


async def test_several_vacuums_ask_which_one(hass: HomeAssistant, flow_cloud: FakeXiaomiCloud) -> None:
    second = device_listing(did="987", name="Upstairs", mac="11:22:33:44:55:66", localip="192.168.1.51")
    list_devices_in(flow_cloud, "de", device_listing(), second)
    result = await _submit_credentials(hass, await _start_credentials_login(hass))

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "select_vacuum"

    result = await hass.config_entries.flow.async_configure(result["flow_id"], {"select_vacuum": "de_987"})
    assert result["step_id"] == "confirm_data"
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"host": "192.168.1.51", "token": TOKEN, CONF_USED_MAP_API: "VIOMI"}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "Upstairs"
    assert result["result"].unique_id == "11:22:33:44:55:66"


async def test_same_vacuum_twice_aborts(hass: HomeAssistant, flow_cloud: FakeXiaomiCloud) -> None:
    MockConfigEntry(domain=DOMAIN, unique_id=MAC, data={**ENTRY_DATA, "host": "192.168.1.99"}).add_to_hass(hass)
    result = await _confirm(hass, await _submit_credentials(hass, await _start_credentials_login(hass)))

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"


async def test_roborock_unreachable_shows_error(
    hass: HomeAssistant, flow_cloud: FakeXiaomiCloud, monkeypatch: pytest.MonkeyPatch
) -> None:
    answers = AsyncMock(return_value=False)
    monkeypatch.setattr(vacuum, "roborock_answers", answers)
    result = await _submit_credentials(hass, await _start_credentials_login(hass))
    typed = {"host": " vacuum.local ", "token": "b" * 32, CONF_USED_MAP_API: "ROBOROCK"}
    result = await _submit_shown_values(hass, result, **typed)

    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": "invalid_vacuum"}
    assert result["data_schema"]({}) == typed
    answers.assert_awaited_once_with("vacuum.local", typed["token"])


async def test_blank_setup_host_is_a_field_error(
    hass: HomeAssistant, flow_cloud: FakeXiaomiCloud, no_store: AsyncMock
) -> None:
    result = await _submit_credentials(hass, await _start_credentials_login(hass))
    result = await _submit_shown_values(hass, result, host="   ")

    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"host": "invalid_host"}
    no_store.assert_not_awaited()


async def test_device_list_error_shows_retry_form(hass: HomeAssistant, cloud_connector: MagicMock) -> None:
    """Never "Unknown error" (more cases in tests/test_actionable_failures.py)."""
    cloud_connector.get_devices.side_effect = RuntimeError("boom")
    result = await _submit_credentials(hass, await _start_credentials_login(hass))

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "devices_failed"
    assert result["errors"] == {"base": "unexpected_response"}


# Reauth. The coordinator starts it when the cloud session expires or Xiaomi asks for captcha or
# identity verification. Entries exist in three shapes: created by this flow, imported from YAML
# (source import, no unique_id, possibly no MAC) and imported from the original integration
# (unique_id = MAC). The host the user confirms may differ from the stored one (DHCP, typo).
OLD_HOST = "192.168.1.10"


def _yaml_imported_entry(**data) -> MockConfigEntry:
    return MockConfigEntry(
        domain=DOMAIN,
        source=config_entries.SOURCE_IMPORT,
        unique_id=None,
        title="Xiaomi Cloud Map Extractor",
        data={**ENTRY_DATA, "host": OLD_HOST, "username": "old-user", "password": "old-password", **data},
        options=OPTIONS,
    )


def _entry_imported_from_original() -> MockConfigEntry:
    """What `_async_import_original` creates: a copy of the original entry, unique_id = MAC."""
    return MockConfigEntry(
        domain=DOMAIN,
        source=config_entries.SOURCE_USER,
        unique_id=MAC,
        title="Living room vacuum",
        data={**ENTRY_DATA, "host": OLD_HOST, "password": "old-password"},
        options=OPTIONS,
    )


async def _reauth_login(hass: HomeAssistant, entry: MockConfigEntry) -> dict:
    result = await entry.start_reauth_flow(hass)
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "reauth_confirm"
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {})
    assert result["type"] is FlowResultType.MENU
    # Reauth of an entry with stored credentials also offers logging in again with them.
    assert result["menu_options"] == ["auth_saved_credentials", "auth_credentials", "auth_qr"]
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {"next_step_id": "auth_credentials"})
    return await _submit_credentials(hass, result)


async def _cloud_changed(hass: HomeAssistant, result: dict, choice: str) -> dict:
    """Reauth only logs in; Xiaomi listing another IP address is offered at the end, never written unasked."""
    assert result["type"] is FlowResultType.MENU, result
    assert result["step_id"] == "reauth_cloud_changed"
    return await hass.config_entries.flow.async_configure(result["flow_id"], {"next_step_id": choice})


@pytest.mark.parametrize(
    "make_entry",
    [_yaml_imported_entry, _entry_imported_from_original],
    ids=["imported_from_yaml", "imported_from_original"],
)
async def test_reauth_with_changed_host_updates_and_reloads_entry(
    hass: HomeAssistant, cloud_connector: MagicMock, map_connector: MagicMock, no_store: AsyncMock, make_entry
) -> None:
    """Regression: the entry was looked up by the confirmed host, so Submit crashed with
    AttributeError: 'NoneType' object has no attribute 'data' ("Unknown error occurred")."""
    entry = make_entry()
    entry.add_to_hass(hass)

    result = await _cloud_changed(hass, await _reauth_login(hass, entry), "reauth_cloud_use")
    await hass.async_block_till_done()

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reauth_successful"
    # The stored map format stays: reauth never changes it (the YAML import stores none).
    assert entry.data == {**ENTRY_DATA, "used_map_api": make_entry().data["used_map_api"]}
    assert entry.options == OPTIONS
    assert entry.unique_id == MAC
    assert entry.state is ConfigEntryState.LOADED
    assert len(hass.config_entries.async_entries(DOMAIN)) == 1
    no_store.assert_awaited_once()


async def test_reauth_keeps_the_region_of_a_vacuum_listed_in_several(
    hass: HomeAssistant, cloud_connector: MagicMock, map_connector: MagicMock
) -> None:
    """#75: Xiaomi also lists the de vacuum in cn; reauth keeps the configured region, no choice."""
    cloud_connector.get_devices.return_value = [make_device(server="cn"), make_device(server="de")]
    entry = _yaml_imported_entry()
    entry.add_to_hass(hass)

    result = await _cloud_changed(hass, await _reauth_login(hass, entry), "reauth_cloud_keep")
    await hass.async_block_till_done()

    assert result["reason"] == "reauth_successful"
    assert entry.data["server"] == "de"
    assert entry.data["host"] == OLD_HOST


async def test_reauth_yaml_entry_without_mac_gets_unique_id(
    hass: HomeAssistant, cloud_connector: MagicMock, map_connector: MagicMock
) -> None:
    """The YAML import stores no MAC when the cloud lookup failed; reauth fills it in."""
    entry = _yaml_imported_entry(mac=None, device_id=None)
    entry.add_to_hass(hass)

    result = await _cloud_changed(hass, await _reauth_login(hass, entry), "reauth_cloud_keep")
    await hass.async_block_till_done()

    assert result["reason"] == "reauth_successful"
    assert entry.unique_id == MAC
    assert entry.data["mac"] == MAC
    assert entry.data["device_id"] == ENTRY_DATA["device_id"]
    assert entry.state is ConfigEntryState.LOADED


@pytest.mark.parametrize(
    "make_entry",
    [_yaml_imported_entry, _entry_imported_from_original],
    ids=["imported_from_yaml", "imported_from_original"],
)
async def test_reauth_with_an_account_without_the_vacuum_changes_nothing(
    hass: HomeAssistant, cloud_connector: MagicMock, no_store: AsyncMock, make_entry
) -> None:
    entry = make_entry()
    entry.add_to_hass(hass)
    cloud_connector.get_devices.return_value = [make_device(device_id="987", mac="11:22:33:44:55:66")]

    result = await _reauth_login(hass, entry)

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "reauth_vacuum_not_in_account"
    assert entry.data["host"] == OLD_HOST
    assert entry.data["password"] == "old-password"
    no_store.assert_not_awaited()


async def test_reauth_with_another_vacuum_under_the_device_id_aborts(
    hass: HomeAssistant, cloud_connector: MagicMock, no_store: AsyncMock
) -> None:
    """The MAC tells vacuums apart: a listing with the entry's device id but another MAC is not this vacuum."""
    entry = _entry_imported_from_original()
    entry.add_to_hass(hass)
    cloud_connector.get_devices.return_value = [make_device(mac="11:22:33:44:55:66")]

    result = await _reauth_login(hass, entry)

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reauth_wrong_vacuum"
    assert entry.data["password"] == "old-password"
    no_store.assert_not_awaited()


@pytest.mark.parametrize("submitted", [HOST, f" {HOST} "])
async def test_user_flow_adopts_yaml_entry_with_same_host(
    hass: HomeAssistant, cloud_connector: MagicMock, map_connector: MagicMock, submitted: str
) -> None:
    """A YAML-imported entry has no unique_id, so only its host ties it to the vacuum."""
    entry = _yaml_imported_entry(host=HOST)
    entry.add_to_hass(hass)

    result = await _submit_credentials(hass, await _start_credentials_login(hass))
    result = await _submit_shown_values(hass, result, host=submitted)
    await hass.async_block_till_done()

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reauth_successful"
    assert len(hass.config_entries.async_entries(DOMAIN)) == 1
    assert entry.data["host"] == HOST
    assert entry.unique_id == MAC
    assert entry.data["username"] == USERNAME


async def test_setup_adopts_yaml_entry_with_padded_host_and_no_device_id(
    hass: HomeAssistant, cloud_connector: MagicMock, map_connector: MagicMock
) -> None:
    padded = f" {HOST} "
    entry = _yaml_imported_entry(host=padded, mac=None, device_id=None)
    entry.add_to_hass(hass)

    result = await _submit_credentials(hass, await _start_credentials_login(hass))
    result = await _submit_shown_values(hass, result, host=padded)
    await hass.async_block_till_done()

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reauth_successful"
    assert hass.config_entries.async_entries(DOMAIN) == [entry]
    assert entry.unique_id == MAC
    assert entry.data["host"] == HOST
    assert entry.options == OPTIONS


@pytest.mark.parametrize("unique_id", [None, "11:22:33:44:55:66"])
async def test_user_flow_does_not_take_over_another_vacuums_entry_on_same_host(
    hass: HomeAssistant, cloud_connector: MagicMock, unique_id: str | None
) -> None:
    """The vacuum's IP was reused by another vacuum: create a new entry, keep the old one."""
    other = MockConfigEntry(
        domain=DOMAIN, unique_id=unique_id, data={**ENTRY_DATA, "mac": "11:22:33:44:55:66"}
    )
    other.add_to_hass(hass)

    result = await _confirm(hass, await _submit_credentials(hass, await _start_credentials_login(hass)))

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["result"].unique_id == MAC
    assert other.data["mac"] == "11:22:33:44:55:66"


async def _submit_shown_values(hass: HomeAssistant, result: dict, **changes: str) -> dict:
    """Submits the confirm form the way the frontend does: with the values it shows."""
    assert result["type"] is FlowResultType.FORM, result
    assert result["step_id"] == "confirm_data"
    shown = {str(key): key.default() for key in result["data_schema"].schema}
    return await hass.config_entries.flow.async_configure(result["flow_id"], {**shown, **changes})


NOT_HEX_TOKEN = "z" * 32


@pytest.mark.parametrize("used_map_api", ["ROBOROCK", "VIOMI"])
async def test_token_that_is_not_32_hex_characters_is_a_field_error(
    hass: HomeAssistant, flow_cloud: FakeXiaomiCloud, used_map_api: str
) -> None:
    """Never "Unknown error", never an entry that can't talk to the vacuum."""
    result = await _submit_credentials(hass, await _start_credentials_login(hass))

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"host": HOST, "token": NOT_HEX_TOKEN, CONF_USED_MAP_API: used_map_api}
    )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "confirm_data"
    assert result["errors"] == {"token": "invalid_token"}
    assert result["data_schema"]({}) == {"host": HOST, "token": NOT_HEX_TOKEN, CONF_USED_MAP_API: used_map_api}
    assert not hass.config_entries.async_entries(DOMAIN)


async def test_token_pasted_with_spaces_is_stored_without_them(
    hass: HomeAssistant, flow_cloud: FakeXiaomiCloud
) -> None:
    result = await _submit_credentials(hass, await _start_credentials_login(hass))

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"host": HOST, "token": f" {TOKEN}\n", CONF_USED_MAP_API: "VIOMI"}
    )

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"]["token"] == TOKEN


@pytest.mark.parametrize("listing", [{"token": ""}, {"token": None}, {}], ids=["empty", "null", "missing"])
async def test_vacuum_listed_without_a_token_asks_for_one(
    hass: HomeAssistant, flow_cloud: FakeXiaomiCloud, no_store: AsyncMock, listing: dict
) -> None:
    """Xiaomi lists some devices without their token: the form says so, never "Unknown error", and
    the token the user then types in is the one stored."""
    list_devices_in(flow_cloud, "de", device_listing(without=() if listing else ("token",), **listing))
    result = await _submit_credentials(hass, await _start_credentials_login(hass))

    result = await _submit_shown_values(hass, result)
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"token": "invalid_token"}
    no_store.assert_not_awaited()

    result = await _submit_shown_values(hass, result, token=TOKEN)
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"]["token"] == TOKEN


@pytest.mark.parametrize(
    ("listed", "stored"), [(TOKEN.upper(), TOKEN.upper()), (f" {TOKEN}\n", TOKEN)], ids=["upper-case", "padded"]
)
async def test_vacuum_listed_with_an_odd_but_usable_token_is_set_up(
    hass: HomeAssistant, flow_cloud: FakeXiaomiCloud, listed: str, stored: str
) -> None:
    list_devices_in(flow_cloud, "de", device_listing(token=listed))
    result = await _submit_shown_values(hass, await _submit_credentials(hass, await _start_credentials_login(hass)))

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"]["token"] == stored


@pytest.mark.parametrize("listed", [NOT_HEX_TOKEN, TOKEN[:-1], TOKEN + "0"], ids=["not-hex", "short", "long"])
async def test_vacuum_listed_with_an_unusable_token_is_a_field_error(
    hass: HomeAssistant, flow_cloud: FakeXiaomiCloud, listed: str
) -> None:
    """A token python-miio can't use would fail every update: the form asks for a correct one."""
    list_devices_in(flow_cloud, "de", device_listing(token=listed))
    result = await _submit_shown_values(hass, await _submit_credentials(hass, await _start_credentials_login(hass)))

    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"token": "invalid_token"}
    assert not hass.config_entries.async_entries(DOMAIN)


@pytest.mark.parametrize("listing", [{"mac": ""}, {"mac": None}, {}], ids=["empty", "null", "missing"])
async def test_vacuum_without_a_mac_aborts_with_a_reason(
    hass: HomeAssistant, flow_cloud: FakeXiaomiCloud, no_store: AsyncMock, listing: dict
) -> None:
    list_devices_in(flow_cloud, "de", device_listing(without=() if listing else ("mac",), **listing))
    result = await _submit_credentials(hass, await _start_credentials_login(hass))

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "vacuum_without_mac"
    no_store.assert_not_awaited()
    assert not hass.config_entries.async_entries(DOMAIN)


async def test_user_flow_stops_if_yaml_entry_is_removed_during_adoption(
    hass: HomeAssistant, flow_cloud: FakeXiaomiCloud, no_store: AsyncMock
) -> None:
    from custom_components.better_xiaomi_cloud_map_extractor import store

    entry = _yaml_imported_entry(host=HOST, mac=None)
    entry.add_to_hass(hass)

    observed = []

    async def remove_before_save(*args, **kwargs):
        observed.append((entry.data["mac"], hass.data[store.STAGED_LOGINS][entry.entry_id]))
        await hass.config_entries.async_remove(entry.entry_id)
        return await store.save_connector_config(*args, **kwargs)

    no_store.side_effect = remove_before_save
    result = await _confirm(hass, await _submit_credentials(hass, await _start_credentials_login(hass)))

    assert observed == [(None, MAC)]
    assert entry.entry_id not in hass.data[store.STAGED_LOGINS]
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "entry_removed"
    assert await store.restore_connector_config(hass, MAC) is None


async def test_failed_adoption_keeps_yaml_entry_unresolved(
    hass: HomeAssistant, flow_cloud: FakeXiaomiCloud, no_store: AsyncMock
) -> None:
    entry = _yaml_imported_entry(host=HOST, mac=None)
    entry.add_to_hass(hass)
    no_store.side_effect = OSError("read-only")
    result = await _confirm(hass, await _submit_credentials(hass, await _start_credentials_login(hass)))
    assert result["errors"] == {"base": "session_not_saved"}
    assert entry.data["mac"] is None


async def test_successful_setup_write_survives_old_entry_removal(
    hass: HomeAssistant, flow_cloud: FakeXiaomiCloud, no_store: AsyncMock
) -> None:
    import asyncio
    from unittest.mock import patch

    from homeassistant.helpers.storage import Store
    from custom_components.better_xiaomi_cloud_map_extractor import store

    old = _yaml_imported_entry(host=OLD_HOST, mac=MAC)
    old.add_to_hass(hass)
    no_store.side_effect = store.save_connector_config
    write = Store.async_save
    removing = None

    async def pause(self, data):
        nonlocal removing
        if self.key == f"{DOMAIN}_{MAC}":
            removing = hass.async_create_task(hass.config_entries.async_remove(old.entry_id), eager_start=True)
            await asyncio.sleep(0)
        await write(self, data)

    with patch.object(Store, "async_save", pause):
        result = await _confirm(hass, await _submit_credentials(hass, await _start_credentials_login(hass)))
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert removing is not None
    await removing
    assert await store.restore_connector_config(hass, MAC) is not None


async def test_form_error_keeps_what_the_user_typed(hass: HomeAssistant, flow_cloud: FakeXiaomiCloud) -> None:
    result = await _submit_credentials(hass, await _start_credentials_login(hass))
    typed = {"host": "192.168.1.99", "token": "not-a-token", CONF_USED_MAP_API: "ROIDMI"}
    result = await hass.config_entries.flow.async_configure(result["flow_id"], typed)

    assert result["errors"] == {"token": "invalid_token"}
    assert {str(key): key.default() for key in result["data_schema"].schema} == typed


async def test_spaces_around_the_host_are_not_saved(hass: HomeAssistant, flow_cloud: FakeXiaomiCloud) -> None:
    result = await _submit_credentials(hass, await _start_credentials_login(hass))
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"host": " 192.168.1.99 ", "token": TOKEN, CONF_USED_MAP_API: "VIOMI"}
    )

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"]["host"] == "192.168.1.99"
