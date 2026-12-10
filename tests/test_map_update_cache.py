"""Unchanged map update fast paths: step timings, raw-map parse/render cache, and safe download skip."""

from __future__ import annotations

import json
import logging
import re
from unittest.mock import patch

import pytest
from homeassistant.components.button import DOMAIN as BUTTON_DOMAIN, SERVICE_PRESS
from homeassistant.const import ATTR_ENTITY_ID, EVENT_STATE_CHANGED
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er
from pytest_homeassistant_custom_component.common import async_capture_events

from custom_components.better_xiaomi_cloud_map_extractor.connector import utils as connector_utils
from custom_components.better_xiaomi_cloud_map_extractor.connector.utils.exceptions import (
    FailedMapParseException,
)
from custom_components.better_xiaomi_cloud_map_extractor.connector.vacuums.vacuum_dreame import (
    DreameCloudVacuum,
)
from custom_components.better_xiaomi_cloud_map_extractor.connector.vacuums.vacuum_ijai import (
    IjaiCloudVacuum,
)
from custom_components.better_xiaomi_cloud_map_extractor.connector.vacuums.vacuum_roborock import (
    RoborockCloudVacuum,
)
from custom_components.better_xiaomi_cloud_map_extractor.connector.vacuums.vacuum_roidmi import (
    RoidmiCloudVacuum,
)
from custom_components.better_xiaomi_cloud_map_extractor.connector.vacuums.vacuum_viomi import (
    ViomiCloudVacuum,
)
from custom_components.better_xiaomi_cloud_map_extractor.connector.vacuums.vacuum_xiaomi import (
    XiaomiCloudVacuum,
)
from custom_components.better_xiaomi_cloud_map_extractor.const import DOMAIN

from .dreame_map import MD1808_IV, build_frame, encrypted_map, object_name_history
from .fake_miio import ROBOROCK_NEXT_MAP_NAME, lan_vacuum
from .fake_xiaomi import API, USER_ID, FakeResponse
from .ijai_map import DEVICE_ID
from .log_secrets import assert_no_secrets
from .test_update_cycle import IMAGE, MAP_URL, MD1808, MD1808_MAP_KEY, VENDORS, Vendor, setup_vacuum  # noqa: F401

FORCE_UPDATE_UNIQUE_ID = f"{DEVICE_ID}_{BUTTON_DOMAIN}_force_update"
TIMING_RE = re.compile(
    r"unchanged=(True|False).*skipped=([a-z+]+).*name=\d+\.\d+ms\s+url=\d+\.\d+ms\s+"
    r"download=\d+\.\d+ms\s+parse=\d+\.\d+ms\s+render=\d+\.\d+ms\s+total=\d+\.\d+ms"
)


def _vendor(model: str) -> Vendor:
    return next(v for v in VENDORS if v.model == model)


def _force_update_entity_id(hass: HomeAssistant) -> str:
    registry = er.async_get(hass)
    entity_id = registry.async_get_entity_id(BUTTON_DOMAIN, DOMAIN, FORCE_UPDATE_UNIQUE_ID)
    assert entity_id is not None
    return entity_id


async def _press_force_update(hass: HomeAssistant, vacuum) -> None:
    with lan_vacuum(vacuum.home.lan):
        await hass.services.async_call(
            BUTTON_DOMAIN,
            SERVICE_PRESS,
            {ATTR_ENTITY_ID: _force_update_entity_id(hass)},
            blocking=True,
        )


@pytest.mark.parametrize(
    ("model", "vacuum_cls"),
    [
        ("roborock.vacuum.s5", RoborockCloudVacuum),
        ("viomi.vacuum.v8", ViomiCloudVacuum),
        ("roidmi.vacuum.v60", RoidmiCloudVacuum),
        ("ijai.vacuum.v3", IjaiCloudVacuum),
        ("dreame.vacuum.p2008", DreameCloudVacuum),
    ],
)
async def test_unchanged_raw_map_skips_parse_and_render_but_still_downloads(
    hass: HomeAssistant,
    setup_vacuum,  # noqa: F811
    caplog: pytest.LogCaptureFixture,
    model: str,
    vacuum_cls: type,
) -> None:
    """Roborock and fixed-name vendors always download, skip parse+render when bytes match, and re-parse on change."""
    caplog.set_level(logging.DEBUG)
    vendor = _vendor(model)
    vacuum = setup_vacuum(vendor)

    parse_calls = 0
    render_calls = 0
    orig_parse = vacuum_cls.decode_and_parse
    orig_to_image = connector_utils.to_image

    def counting_parse(self, raw_map: bytes):
        nonlocal parse_calls
        parse_calls += 1
        return orig_parse(self, raw_map)

    def counting_to_image(map_data):
        nonlocal render_calls
        render_calls += 1
        return orig_to_image(map_data)

    with (
        patch.object(vacuum_cls, "decode_and_parse", counting_parse),
        patch("custom_components.better_xiaomi_cloud_map_extractor.connector.to_image", counting_to_image),
    ):
        await vacuum.setup()
        assert parse_calls == 1
        assert render_calls == 1
        downloads_after_setup = vacuum.home.downloads

        # On Roborock, get_map_v1 returns a fresh map_name on every call even when map bytes are unchanged.
        if model == "roborock.vacuum.s5":
            vacuum.home.lan.roborock_map_name = ROBOROCK_NEXT_MAP_NAME

        events = async_capture_events(hass, EVENT_STATE_CHANGED)
        caplog.clear()
        await _press_force_update(hass, vacuum)

        # Must still download, but skip parse and render, and write no map image state.
        assert vacuum.home.downloads == downloads_after_setup + 1
        assert parse_calls == 1
        assert render_calls == 1
        assert not [e for e in events if e.data.get("entity_id") == IMAGE]
        if model == "roborock.vacuum.s5":
            assert vacuum.entry.runtime_data.coordinator.data.map_data.map_name == ROBOROCK_NEXT_MAP_NAME

        timing_lines = [r.getMessage() for r in caplog.records if TIMING_RE.search(r.getMessage())]
        assert timing_lines
        assert "unchanged=True" in timing_lines[-1]
        assert "skipped=parse+render" in timing_lines[-1]
        assert_no_secrets(caplog, vendor.secrets)

        # Changing the map bytes must re-parse, re-render, and update the image entity.
        vacuum.home.map_version += 1
        events.clear()
        caplog.clear()
        await _press_force_update(hass, vacuum)

        assert vacuum.home.downloads == downloads_after_setup + 2
        assert parse_calls == 2
        assert render_calls == 2
        assert [e for e in events if e.data.get("entity_id") == IMAGE]
        timing_lines = [r.getMessage() for r in caplog.records if TIMING_RE.search(r.getMessage())]
        assert timing_lines
        assert "unchanged=False" in timing_lines[-1]
        assert "skipped=none" in timing_lines[-1]


async def test_xiaomi_miot_skips_parse_when_unchanged_and_reparses_when_live_position_changes(
    hass: HomeAssistant,
    setup_vacuum,  # noqa: F811
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Xiaomi MIoT always downloads (app edits keep the same map-obj-name), skips parse+render when bytes and live
    pose/path match, and re-parses when live position changes even with identical raw map bytes."""
    caplog.set_level(logging.DEBUG)
    vendor = _vendor("xiaomi.vacuum.ov81gl")
    vacuum = setup_vacuum(vendor)
    # Cleaning state so live position property (10, 4) is read and drawn onto the map.
    vacuum.home.lan.properties.update(vendor.cleaning)
    vacuum.home.lan.properties[(10, 4)] = json.dumps({"position": [100, 100, 0]})

    parse_calls = 0
    render_calls = 0
    orig_parse = XiaomiCloudVacuum.decode_and_parse
    orig_to_image = connector_utils.to_image

    def counting_parse(self, raw_map: bytes):
        nonlocal parse_calls
        parse_calls += 1
        return orig_parse(self, raw_map)

    def counting_to_image(map_data):
        nonlocal render_calls
        render_calls += 1
        return orig_to_image(map_data)

    with (
        patch.object(XiaomiCloudVacuum, "decode_and_parse", counting_parse),
        patch("custom_components.better_xiaomi_cloud_map_extractor.connector.to_image", counting_to_image),
    ):
        await vacuum.setup()
        assert parse_calls == 1
        assert render_calls == 1
        downloads_after_setup = vacuum.home.downloads

        # Same raw map bytes AND same live position -> downloads, skips parse & render.
        await _press_force_update(hass, vacuum)
        assert vacuum.home.downloads == downloads_after_setup + 1
        assert parse_calls == 1
        assert render_calls == 1

        # Same raw map bytes, DIFFERENT live position -> must re-parse and re-render!
        vacuum.home.lan.properties[(10, 4)] = json.dumps({"position": [250, -120, 1571]})
        await _press_force_update(hass, vacuum)
        assert vacuum.home.downloads == downloads_after_setup + 2
        assert parse_calls == 2
        assert render_calls == 2

        # Same map-obj-name, DIFFERENT raw map bytes (e.g. app edit) -> must download, re-parse, re-render!
        vacuum.home.map_version += 1
        await _press_force_update(hass, vacuum)
        assert vacuum.home.downloads == downloads_after_setup + 3
        assert parse_calls == 3
        assert render_calls == 3
        assert_no_secrets(caplog, vendor.secrets)


async def test_dreame_md1808_skips_url_and_download_when_history_key_unchanged(
    hass: HomeAssistant,
    setup_vacuum,  # noqa: F811
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Dreame md1808 skips URL+download+parse+render when (map_name, enc_key) in 23.3 history is unchanged,
    downloads when a new enc_key appears, and never leaks the enc_key in debug logs."""
    caplog.set_level(logging.DEBUG)
    current_key = MD1808_MAP_KEY
    new_key = "second-made-up-md1808-key"
    vacuum = setup_vacuum(MD1808)
    vacuum.home.cloud.encrypted_api(
        "/user/get_user_device_data",
        lambda _params: object_name_history(("1", current_key), user_id=int(USER_ID), device_id=DEVICE_ID),
    )
    vacuum.home.cloud.on(
        "GET",
        MAP_URL,
        lambda _request: FakeResponse(
            body=encrypted_map(build_frame(map_id=vacuum.home.map_version), current_key, MD1808_IV)
        ),
    )

    parse_calls = 0
    render_calls = 0
    orig_parse = DreameCloudVacuum.decode_and_parse
    orig_to_image = connector_utils.to_image

    def counting_parse(self, raw_map: bytes):
        nonlocal parse_calls
        parse_calls += 1
        return orig_parse(self, raw_map)

    def counting_to_image(map_data):
        nonlocal render_calls
        render_calls += 1
        return orig_to_image(map_data)

    with (
        patch.object(DreameCloudVacuum, "decode_and_parse", counting_parse),
        patch("custom_components.better_xiaomi_cloud_map_extractor.connector.to_image", counting_to_image),
    ):
        url_endpoint = f"{API}/v2/home/get_interim_file_url"
        await vacuum.setup()
        assert vacuum.home.downloads == 1
        url_calls_after_setup = len(vacuum.home.cloud.calls(url_endpoint))
        assert url_calls_after_setup == 1
        assert parse_calls == 1
        assert render_calls == 1

        # Unchanged (slot, enc_key) -> skips get_map_url, HTTP GET, parse, and render!
        events = async_capture_events(hass, EVENT_STATE_CHANGED)
        caplog.clear()
        await _press_force_update(hass, vacuum)

        assert len(vacuum.home.cloud.calls(url_endpoint)) == url_calls_after_setup
        assert vacuum.home.downloads == 1
        assert parse_calls == 1
        assert render_calls == 1
        assert not [e for e in events if e.data.get("entity_id") == IMAGE]

        timing_lines = [r.getMessage() for r in caplog.records if TIMING_RE.search(r.getMessage())]
        assert timing_lines
        assert "unchanged=True" in timing_lines[-1]
        assert "skipped=download+parse+render" in timing_lines[-1]
        assert_no_secrets(caplog, {"map key": current_key, "new key": new_key})

        # New upload in history with a new enc_key -> downloads, parses, renders, and updates state!
        current_key = new_key
        vacuum.home.map_version += 1
        events.clear()
        caplog.clear()
        await _press_force_update(hass, vacuum)

        assert vacuum.home.downloads == 2
        assert parse_calls == 2
        assert render_calls == 2
        assert [e for e in events if e.data.get("entity_id") == IMAGE]
        timing_lines = [r.getMessage() for r in caplog.records if TIMING_RE.search(r.getMessage())]
        assert timing_lines
        assert "unchanged=False" in timing_lines[-1]
        assert "skipped=none" in timing_lines[-1]
        assert_no_secrets(caplog, {"map key": MD1808_MAP_KEY, "new key": new_key})


async def test_failed_parse_does_not_populate_cache_and_force_update_still_raises(
    hass: HomeAssistant,
    setup_vacuum,  # noqa: F811
) -> None:
    """When parsing fails, the cache is not populated and force_update still raises a translated error."""
    vendor = _vendor("dreame.vacuum.p2008")
    vacuum = setup_vacuum(vendor)
    await vacuum.setup()

    with patch.object(DreameCloudVacuum, "decode_and_parse", side_effect=FailedMapParseException()):
        # Change raw bytes so the cache does not match the previous good map.
        vacuum.home.map_version += 1
        with pytest.raises(HomeAssistantError) as exc_info:
            await _press_force_update(hass, vacuum)
        assert exc_info.value.translation_domain == DOMAIN
        assert exc_info.value.translation_key == "map_parse_failed"

        # A second attempt with the same failing bytes must NOT skip parsing (still fails!).
        with pytest.raises(HomeAssistantError) as exc_info_2:
            await _press_force_update(hass, vacuum)
        assert exc_info_2.value.translation_domain == DOMAIN
        assert exc_info_2.value.translation_key == "map_parse_failed"
