"""The v2 YAML camera turned into config entry data and options (`legacy.create_config_entry_data_from_yaml`).

The config flow tests replace this function; here it runs against the fake cloud, with the YAML
validated by the v2 schema like Home Assistant does before the import starts.
"""

from __future__ import annotations

import logging
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from homeassistant.config_entries import SOURCE_IMPORT
from homeassistant.const import CONF_PLATFORM
from homeassistant.core import HomeAssistant
from vacuum_map_parser_base.config.color import ColorsPalette
from vacuum_map_parser_base.config.size import Size

from custom_components.better_xiaomi_cloud_map_extractor.const import (
    CONF_COLORS,
    CONF_IMAGE_CONFIG,
    CONF_SIZES,
    DOMAIN,
)
from custom_components.better_xiaomi_cloud_map_extractor.connector.vacuums.base.model import VacuumApi
from custom_components.better_xiaomi_cloud_map_extractor.defaults import default_options
from custom_components.better_xiaomi_cloud_map_extractor.legacy import create_config_entry_data_from_yaml
from custom_components.better_xiaomi_cloud_map_extractor.legacy_schema import LEGACY_PLATFORM_SCHEMA

from .const import HOST, MAC, PASSWORD, TOKEN, USERNAME
from .fake_xiaomi import USER_ID, FakeXiaomiCloud

FLOW = f"custom_components.{DOMAIN}.flow.original"

DEVICE = {
    "did": "123456789",
    "name": "Living room vacuum",
    "model": "viomi.vacuum.v8",
    "token": TOKEN,
    "spec_type": "urn:miot-spec-v2:device:vacuum:0000A006:viomi-v8:1",
    "localip": HOST,
    "mac": MAC.upper(),
}


def _yaml(**extra) -> dict:
    return LEGACY_PLATFORM_SCHEMA(
        {CONF_PLATFORM: DOMAIN, "host": HOST, "token": TOKEN, "username": USERNAME, "password": PASSWORD, **extra}
    )


def _cloud(devices: list[dict]) -> FakeXiaomiCloud:
    cloud = FakeXiaomiCloud()
    cloud.pass_token_login(accepted=False)
    cloud.password_login("ok")
    cloud.sts_issuing("yaml-service-token")
    cloud.encrypted_api("/v2/homeroom/gethome", {"result": {"homelist": [{"id": "1", "uid": int(USER_ID)}]}})
    cloud.encrypted_api("/v2/home/home_device_list", {"result": {"device_info": devices}})
    return cloud


async def test_vacuum_found_in_the_cloud_fills_the_entry() -> None:
    yaml = _yaml(
        country="de",
        colors={"color_map_wall": [23, 23, 23]},
        map_transformation={"scale": 2, "rotate": 90, "trim": {"left": 5, "top": 10}},
        sizes={"vacuum_radius": 8},
    )

    data, options = await create_config_entry_data_from_yaml(yaml, _cloud([DEVICE]).session_creator)

    assert data == {
        "host": HOST,
        "token": TOKEN,
        "device_id": "123456789",
        "model": "viomi.vacuum.v8",
        "mac": MAC,
        "name": "Living room vacuum",
        "username": USERNAME,
        "password": PASSWORD,
        "server": "de",
        "used_map_api": None,
    }
    assert options[CONF_IMAGE_CONFIG] == {
        "scale": 2.0, "rotate": 90, "trim_left": 5.0, "trim_right": 0.0, "trim_top": 10.0, "trim_bottom": 0.0,
    }
    assert options[CONF_COLORS]["color_map_wall"] == [23, 23, 23, 255]
    assert len(options[CONF_COLORS]) == len(ColorsPalette.COLORS)
    assert options[CONF_SIZES][Size.VACUUM_RADIUS.value] == 8


async def test_yaml_without_map_settings_starts_with_the_config_flow_defaults() -> None:
    """A vacuum imported from YAML looks like one added in the UI unless the YAML says otherwise."""
    _, options = await create_config_entry_data_from_yaml(_yaml(country="de"), _cloud([DEVICE]).session_creator)

    expected = default_options()
    expected[CONF_SIZES][Size.MOP_PATH_WIDTH.value] = 6  # v2 YAML's own default; the parser's is 16
    assert options == expected


async def test_vacuum_missing_from_the_cloud_still_gives_an_entry() -> None:
    """Setup asks to log in later and fills in the device; the YAML settings are kept."""
    data, _ = await create_config_entry_data_from_yaml(_yaml(country="de"), _cloud([]).session_creator)

    assert data["device_id"] is None
    assert data["mac"] is None
    assert data["server"] == "de"


def _also_in(cloud: FakeXiaomiCloud, server: str, devices: list[dict]) -> FakeXiaomiCloud:
    cloud.encrypted_api(
        "/v2/homeroom/gethome", {"result": {"homelist": [{"id": "1", "uid": int(USER_ID)}]}}, server=server
    )
    cloud.encrypted_api("/v2/home/home_device_list", {"result": {"device_info": devices}}, server=server)
    return cloud


def _other_regions_empty(cloud: FakeXiaomiCloud) -> FakeXiaomiCloud:
    for server in ("cn", "us", "ru", "tw", "sg", "in", "i2"):
        _also_in(cloud, server, [])
    return cloud


async def test_vacuum_listed_in_several_regions_imports_the_region_where_it_is_online() -> None:
    """#75: without a `country`, a stale offline cn copy (asked first) must not become the region."""
    cloud = _other_regions_empty(_cloud([{**DEVICE, "isOnline": True}]))
    _also_in(cloud, "cn", [{**DEVICE, "isOnline": False}])

    data, _ = await create_config_entry_data_from_yaml(_yaml(), cloud.session_creator)

    assert (data["device_id"], data["server"]) == ("123456789", "de")


async def test_vacuum_listed_in_several_regions_keeps_the_yaml_country() -> None:
    cloud = _cloud([DEVICE])
    _also_in(cloud, "cn", [DEVICE])

    data, _ = await create_config_entry_data_from_yaml(_yaml(country="de"), cloud.session_creator)

    assert data["server"] == "de"


async def test_vacuum_in_several_regions_that_the_cloud_cannot_tell_apart_leaves_the_region_open() -> None:
    """Setup then raises the region repair, where the user picks; list order never decides."""
    cloud = _other_regions_empty(_cloud([DEVICE]))
    _also_in(cloud, "cn", [DEVICE])

    data, _ = await create_config_entry_data_from_yaml(_yaml(), cloud.session_creator)

    assert (data["device_id"], data["mac"], data["server"]) == ("123456789", MAC, None)


async def test_failed_login_still_gives_an_entry(caplog: pytest.LogCaptureFixture) -> None:
    cloud = FakeXiaomiCloud()
    cloud.pass_token_login(accepted=False)
    cloud.password_login("invalid")

    with caplog.at_level(logging.ERROR):
        data, options = await create_config_entry_data_from_yaml(_yaml(), cloud.session_creator)

    assert data["host"] == HOST
    assert data["model"] is None
    assert options[CONF_IMAGE_CONFIG]["scale"] == 1
    assert "Failed to connect to Xiaomi Cloud" in caplog.text


async def test_force_api_is_stored_as_the_map_format() -> None:
    """v2 YAML spells `force_api` in lower case; the entry must hold a `VacuumApi` value that loads."""
    data, _ = await create_config_entry_data_from_yaml(
        _yaml(country="de", force_api="viomi"), _cloud([DEVICE]).session_creator
    )

    assert data["used_map_api"] == VacuumApi.VIOMI
    assert VacuumApi.configured(data["used_map_api"], data["model"]) is VacuumApi.VIOMI


@pytest.mark.parametrize("stored", ["viomi", "VIOMI"])
def test_entries_imported_with_a_lower_case_map_format_still_load(stored: str) -> None:
    """Entries imported before the fix hold the YAML spelling."""
    assert VacuumApi.configured(stored, "viomi.vacuum.v8") is VacuumApi.VIOMI


async def test_yaml_token_matches_the_cloud_token_in_any_case() -> None:
    """v2 YAML tokens were often copied in capitals; Xiaomi Cloud lists them in lower case."""
    yaml = _yaml(country="de")
    yaml["token"] = f"  {TOKEN.upper()} "

    data, _ = await create_config_entry_data_from_yaml(yaml, _cloud([DEVICE]).session_creator)

    assert data["device_id"] == "123456789"


async def test_import_hands_its_session_to_the_entry(hass: HomeAssistant, map_connector: MagicMock) -> None:
    """Setup logged in with the password again right after the import, which can bring a captcha."""
    cloud = _cloud([DEVICE])
    with (
        patch(f"{FLOW}.async_create_clientsession", side_effect=lambda _hass: cloud.session_creator()),
        patch(f"{FLOW}.save_connector_config", AsyncMock(), create=True) as save,
    ):
        await hass.config_entries.flow.async_init(DOMAIN, context={"source": SOURCE_IMPORT}, data=_yaml(country="de"))
        await hass.async_block_till_done()

    save.assert_awaited_once()
    _, mac, session = save.await_args.args
    assert mac == MAC
    assert (session.service_token, session.server) == ("yaml-service-token", "de")
    assert cloud.password_login_count() == 1


async def test_import_without_the_vacuum_stores_no_session(hass: HomeAssistant, map_connector: MagicMock) -> None:
    cloud = _cloud([])
    with (
        patch(f"{FLOW}.async_create_clientsession", side_effect=lambda _hass: cloud.session_creator()),
        patch(f"{FLOW}.save_connector_config", AsyncMock(), create=True) as save,
    ):
        await hass.config_entries.flow.async_init(DOMAIN, context={"source": SOURCE_IMPORT}, data=_yaml(country="de"))
        await hass.async_block_till_done()

    save.assert_not_awaited()
