"""The v2 YAML camera turned into config entry data and options (`legacy.create_config_entry_data_from_yaml`).

The config flow tests replace this function; here it runs against the fake cloud, with the YAML
validated by the v2 schema like Home Assistant does before the import starts.
"""

from __future__ import annotations

import asyncio
import logging
from unittest.mock import patch

import pytest
from homeassistant.config_entries import SOURCE_IMPORT, ConfigEntryState
from homeassistant.core import HomeAssistant
from homeassistant.helpers.storage import Store
from homeassistant.const import CONF_PLATFORM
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
from custom_components.better_xiaomi_cloud_map_extractor.diagnostics import async_get_config_entry_diagnostics
from custom_components.better_xiaomi_cloud_map_extractor.store import (
    PENDING_SESSIONS,
    restore_connector_config,
    save_connector_config,
)

from .cloud import MAP_URL, list_devices_in, stored_config, vacuum_cloud
from .harness import MockConfigEntry
from .const import HOST, MAC, PASSWORD, TOKEN, USERNAME
from .fake_xiaomi import USER_ID, FakeXiaomiCloud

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

    data, options, _ = await create_config_entry_data_from_yaml(yaml, _cloud([DEVICE]).session_creator)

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
    _, options, _ = await create_config_entry_data_from_yaml(_yaml(country="de"), _cloud([DEVICE]).session_creator)

    expected = default_options()
    expected[CONF_SIZES][Size.MOP_PATH_WIDTH.value] = 6  # v2 YAML's own default; the parser's is 16
    assert options == expected


async def test_vacuum_missing_from_the_cloud_still_gives_an_entry() -> None:
    """Setup asks to log in later and fills in the device; the YAML settings are kept."""
    data, _, session = await create_config_entry_data_from_yaml(_yaml(country="de"), _cloud([]).session_creator)

    assert session is None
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

    data, _, session = await create_config_entry_data_from_yaml(_yaml(), cloud.session_creator)

    assert session is not None and session.server == "de"
    assert (data["device_id"], data["server"]) == ("123456789", "de")


async def test_vacuum_listed_in_several_regions_keeps_the_yaml_country() -> None:
    cloud = _cloud([DEVICE])
    _also_in(cloud, "cn", [DEVICE])

    data, _, _ = await create_config_entry_data_from_yaml(_yaml(country="de"), cloud.session_creator)

    assert data["server"] == "de"


async def test_vacuum_in_several_regions_that_the_cloud_cannot_tell_apart_leaves_the_region_open() -> None:
    """Setup then raises the region repair, where the user picks; list order never decides."""
    cloud = _other_regions_empty(_cloud([DEVICE]))
    _also_in(cloud, "cn", [DEVICE])

    data, _, session = await create_config_entry_data_from_yaml(_yaml(), cloud.session_creator)

    assert session is not None and session.server is None
    assert (data["device_id"], data["mac"], data["server"]) == ("123456789", MAC, None)


async def test_failed_login_still_gives_an_entry(caplog: pytest.LogCaptureFixture) -> None:
    cloud = FakeXiaomiCloud()
    cloud.pass_token_login(accepted=False)
    cloud.password_login("invalid")

    with caplog.at_level(logging.ERROR):
        data, options, _ = await create_config_entry_data_from_yaml(_yaml(), cloud.session_creator)

    assert data["host"] == HOST
    assert data["model"] is None
    assert options[CONF_IMAGE_CONFIG]["scale"] == 1
    assert "Failed to connect to Xiaomi Cloud" in caplog.text


async def test_force_api_is_stored_as_the_map_format() -> None:
    """v2 YAML spells `force_api` in lower case; the entry must hold a `VacuumApi` value that loads."""
    data, _, _ = await create_config_entry_data_from_yaml(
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

    data, _, _ = await create_config_entry_data_from_yaml(yaml, _cloud([DEVICE]).session_creator)

    assert data["device_id"] == "123456789"


PACKAGE = f"custom_components.{DOMAIN}"


def _import_cloud() -> FakeXiaomiCloud:
    cloud = vacuum_cloud()
    cloud.pass_token_login(accepted=False)
    cloud.password_login("ok")
    cloud.sts_issuing("yaml-service-token")
    list_devices_in(cloud, "de", {**DEVICE, "isOnline": True})
    _other_regions_empty(cloud)
    _also_in(cloud, "cn", [{**DEVICE, "isOnline": False}])
    return cloud


async def _import(hass: HomeAssistant, cloud: FakeXiaomiCloud, **settings):
    def session_creator(_hass):
        return cloud.session_creator()

    with (
        patch(f"{PACKAGE}.flow.original.async_create_clientsession", session_creator),
        patch(f"{PACKAGE}.async_create_clientsession", session_creator),
    ):
        result = await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": SOURCE_IMPORT}, data=_yaml(**settings)
        )
        await hass.async_block_till_done()
    return result


@pytest.mark.usefixtures("no_map_parsing")
@pytest.mark.parametrize("settings", [{"country": "de"}, {}], ids=["configured", "detected"])
async def test_yaml_import_reuses_login_on_first_download(hass: HomeAssistant, settings: dict) -> None:
    cloud = _import_cloud()
    result = await _import(hass, cloud, **settings)

    entry = result["result"]
    assert entry.state is ConfigEntryState.LOADED
    assert (entry.unique_id, entry.data["mac"], entry.data["server"]) == (MAC, MAC, "de")
    assert len(cloud.calls(MAP_URL)) == 1
    assert cloud.password_login_count() == 1
    assert "yaml-service-token" not in str((entry.data, entry.options))
    assert "yaml-service-token" not in str(await async_get_config_entry_diagnostics(hass, entry))
    session = await restore_connector_config(hass, MAC)
    assert session is not None
    assert (session.server, session.service_token) == ("de", "yaml-service-token")


@pytest.mark.parametrize("duplicate", [False, True], ids=["missing", "duplicate"])
async def test_yaml_import_preserves_other_sessions(hass: HomeAssistant, duplicate: bool) -> None:
    cloud = _import_cloud()
    previous = stored_config()
    await save_connector_config(hass, MAC, previous)
    if duplicate:
        MockConfigEntry(domain=DOMAIN, unique_id=MAC, data={"mac": MAC}).add_to_hass(hass)
    else:
        list_devices_in(cloud, "de")

    result = await _import(hass, cloud, country="de")

    if duplicate:
        assert result["reason"] == "already_configured"
    else:
        assert result["result"].data["mac"] is None
    assert await restore_connector_config(hass, MAC) == previous


@pytest.mark.usefixtures("no_map_parsing")
async def test_yaml_session_save_failure_is_redacted(hass: HomeAssistant, caplog: pytest.LogCaptureFixture) -> None:
    cloud = _import_cloud()
    with patch(f"{PACKAGE}.save_connector_config", side_effect=OSError("private detail")) as save:
        result = await _import(hass, cloud, country="de")

    entry = result["result"]
    assert entry.state is ConfigEntryState.LOADED
    assert len(cloud.calls(MAP_URL)) == 1
    assert cloud.password_login_count() == 1
    save.assert_awaited_once()
    assert save.await_args.kwargs["owner"] is entry
    assert not hass.data.get(PENDING_SESSIONS)
    diagnostics = await async_get_config_entry_diagnostics(hass, entry)
    events = diagnostics["health"]["recent_events"]
    assert any(e["reason"] == "imported_session_save_failed" and e["detail"]["error_type"] == "OSError" for e in events)
    assert "private detail" not in str(diagnostics)
    assert "private detail" not in caplog.text


@pytest.mark.usefixtures("no_map_parsing")
async def test_two_yaml_cameras_for_one_vacuum(hass: HomeAssistant, caplog: pytest.LogCaptureFixture) -> None:
    cloud = _import_cloud()
    save = Store.async_save

    async def disk_write(store, data):
        if store.key == f"{DOMAIN}_{MAC}":
            await asyncio.sleep(0)
        await save(store, data)

    async def camera():
        return await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": SOURCE_IMPORT}, data=_yaml(country="de")
        )

    with (
        patch(f"{PACKAGE}.flow.original.async_create_clientsession", lambda _: cloud.session_creator()),
        patch(f"{PACKAGE}.async_create_clientsession", lambda _: cloud.session_creator()),
        patch.object(Store, "async_save", disk_write),
    ):
        results = await asyncio.gather(camera(), camera())
        await hass.async_block_till_done()

    [entry] = hass.config_entries.async_entries(DOMAIN)
    assert [r.get("reason") for r in results if r["type"] == "abort"] == ["already_configured"]
    assert [r["result"] for r in results if r["type"] == "create_entry"] == [entry]
    assert entry.state is ConfigEntryState.LOADED
    assert "same unique ID" not in caplog.text
    assert cloud.password_login_count() <= 2
    assert not hass.data.get(PENDING_SESSIONS)
    assert await restore_connector_config(hass, MAC) is not None


@pytest.mark.parametrize("stage", ["create", "setup"])
async def test_failed_yaml_import_discards_session(hass: HomeAssistant, stage: str, caplog: pytest.LogCaptureFixture) -> None:
    cloud = _import_cloud()
    if stage == "create":
        with (
            patch.object(hass.config_entries, "async_add", side_effect=RuntimeError("creation failed")),
            pytest.raises(RuntimeError, match="creation failed"),
        ):
            await hass.async_create_task(_import(hass, cloud, country="de"))
        await hass.async_block_till_done()
    else:
        with patch(f"{PACKAGE}.async_fill_unique_id", side_effect=RuntimeError("setup failed")):
            result = await _import(hass, cloud, country="de")
        assert result["result"].state is ConfigEntryState.SETUP_ERROR

    assert not hass.data.get(PENDING_SESSIONS)
    assert await restore_connector_config(hass, MAC) is None
    assert "yaml-service-token" not in caplog.text


async def test_closed_yaml_flow_does_not_hand_off_a_login(hass: HomeAssistant) -> None:
    cloud = _import_cloud()

    async def close_during_lookup(*args):
        flow = hass.config_entries.flow
        active = next(f for f in flow.async_progress_by_handler(DOMAIN, include_uninitialized=True) if f["context"]["source"] == SOURCE_IMPORT)
        flow.async_abort(active["flow_id"])
        return await create_config_entry_data_from_yaml(*args)

    with patch(f"{PACKAGE}.flow.original.create_config_entry_data_from_yaml", close_during_lookup):
        result = await _import(hass, cloud, country="de")
    assert result["type"] == "abort"
    assert not hass.data.get(PENDING_SESSIONS)
    assert not hass.config_entries.async_entries(DOMAIN)
