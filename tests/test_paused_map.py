"""Restart with two independently paused maps (Refs #172)."""

import datetime
from unittest.mock import patch

import pytest
from homeassistant.components import camera, image
from homeassistant.core import State
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers import issue_registry as ir
from pytest_homeassistant_custom_component.common import mock_restore_cache, mock_restore_cache_with_extra_data

from custom_components.better_xiaomi_cloud_map_extractor import paused_map
from custom_components.better_xiaomi_cloud_map_extractor.const import DOMAIN

from . import vacuum_home
from .fake_miio import lan_vacuum
from .vacuum_home import VENDORS

KEEP = {"map_updates": {"keep_map_when_paused": True}}


def prepare(hass, vacuum, keep=True):
    entry = vacuum.entry
    entry.add_to_hass(hass)
    if keep:
        hass.config_entries.async_update_entry(entry, options={**entry.options, **KEEP})
    registry = er.async_get(hass)
    return {
        domain: registry.async_get_or_create(
            domain,
            DOMAIN,
            f"{entry.data['device_id']}_{domain}_{key}",
            suggested_object_id=f"renamed_{entry.entry_id}",
        ).entity_id
        for domain, key in (
            ("switch", "auto_update"),
            ("camera", "live_map"),
            ("image", "live_map"),
            ("sensor", "rooms"),
            ("binary_sensor", "is_map_empty"),
        )
    }


async def shown(hass, ids):
    attrs = hass.states.get(ids["image"]).attributes
    assert hass.states.get(ids["binary_sensor"]).state in ("on", "off")
    png = (await image.async_get_image(hass, ids["image"])).content
    assert (await camera.async_get_image(hass, ids["camera"])).content == png
    assert hass.states.get(ids["sensor"]).state == str(len(attrs["rooms"]))
    return png, attrs["rooms"], attrs["calibration_points"], attrs["last_successful_update_timestamp"]


async def test_two_paused_maps_survive_restart(hass, setup_vacuum, freezer):
    homes = []
    for i, vendor in enumerate((VENDORS[6], VENDORS[2])):
        mac = f"02:00:00:00:00:0{i}"
        with patch.multiple(
            vacuum_home,
            MAC=mac,
            DEVICE_ID=str(int(vacuum_home.DEVICE_ID) + i),
            ENTRY_DATA={**vacuum_home.ENTRY_DATA, "mac": mac},
        ):
            vacuum = setup_vacuum(vendor)
        ids = prepare(hass, vacuum)
        with lan_vacuum(vacuum.home.lan):
            assert await hass.config_entries.async_setup(vacuum.entry.entry_id)
            await hass.async_block_till_done()
            vacuum.home.map_version += 1
            await vacuum.entry.runtime_data.coordinator.force_update_data()
            await hass.services.async_call("switch", "turn_off", {"entity_id": ids["switch"]}, blocking=True)
            homes.append((vacuum, ids, await shown(hass, ids)))
    assert len(homes[0][2][1]) == 2
    assert homes[0][2][0] != homes[1][2][0]
    for _ in range(2):
        for vacuum, _, _expected in homes:
            assert await hass.config_entries.async_unload(vacuum.entry.entry_id)
        mock_restore_cache_with_extra_data(
            hass, [(State(ids["switch"], "unavailable"), {"auto_update": False}) for _, ids, _expected in homes]
        )
        for vacuum, ids, expected in homes:
            vacuum.home.start_cleaning()
            lan_calls = len(vacuum.home.lan.calls)
            before = [len(v.home.cloud.requests) for v, _, _expected in homes]
            with lan_vacuum(vacuum.home.lan):
                await hass.config_entries.async_setup(vacuum.entry.entry_id)
                await hass.async_block_till_done()
            assert [len(v.home.cloud.requests) for v, _, _expected in homes] == before
            freezer.tick(datetime.timedelta(hours=2))
            await vacuum.cycles(freezer, 3)
            assert [len(v.home.cloud.requests) for v, _, _expected in homes] == before
            assert len(vacuum.home.lan.calls) == lan_calls
            assert await shown(hass, ids) == expected
        vacuum, ids, previous = homes[1]
        vacuum.home.map_version += 1
        with lan_vacuum(vacuum.home.lan):
            await vacuum.entry.runtime_data.coordinator.force_update_data()
        assert hass.states.get(ids["switch"]).state == "off"
        updated = await shown(hass, ids)
        assert updated != previous
        homes[1] = vacuum, ids, updated


async def change_option(hass, entry, keep):
    options = hass.config_entries.options
    menu = await options.async_init(entry.entry_id)
    assert "map_updates" in menu["menu_options"]
    result = await options.async_configure(menu["flow_id"], {"next_step_id": "map_updates"})
    assert result["data_schema"]({}) == {"keep_map_when_paused": not keep}
    await hass.config_entries.options.async_configure(result["flow_id"], {"keep_map_when_paused": keep})
    await hass.async_block_till_done()


@pytest.mark.parametrize("cleanup", ["switch", "option", "remove", "disable"])
async def test_opt_in_while_paused(hass, setup_vacuum, cleanup):
    vacuum = setup_vacuum(VENDORS[6])
    ids = prepare(hass, vacuum, keep=False)
    entry = vacuum.entry
    path = paused_map.snapshot_path(hass, entry)
    mock_restore_cache(hass, [State(ids["switch"], "off")])
    with lan_vacuum(vacuum.home.lan):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
        expected = await shown(hass, ids)
        assert not await hass.async_add_executor_job(path.exists)
        await change_option(hass, entry, True)
        assert vacuum.home.downloads == 1
        assert await shown(hass, ids) == expected
        assert (await hass.async_add_executor_job(path.stat)).st_mode & 0o077 == 0
        if cleanup == "switch":
            await hass.services.async_call("switch", "turn_on", {"entity_id": ids["switch"]}, blocking=True)
            assert vacuum.home.downloads == 2
        elif cleanup == "option":
            await change_option(hass, entry, False)
            assert vacuum.home.downloads == 2
        elif cleanup == "remove":
            await hass.config_entries.async_remove(entry.entry_id)
        else:
            er.async_get(hass).async_update_entity(ids["switch"], disabled_by=er.RegistryEntryDisabler.USER)
            await hass.config_entries.async_reload(entry.entry_id)
            assert entry.runtime_data.coordinator.is_auto_updating()
        assert not await hass.async_add_executor_job(path.exists)


@pytest.mark.parametrize("fault", ["missing", "corrupt", "identity", "png", "too_large"])
async def test_paused_map_recovery(hass, setup_vacuum, freezer, fault, monkeypatch):
    vacuum = setup_vacuum(VENDORS[6])
    ids = prepare(hass, vacuum)
    entry = vacuum.entry
    path = paused_map.snapshot_path(hass, entry)
    mock_restore_cache(hass, [State(ids["switch"], "off")])
    if fault != "missing":

        def damage():
            import hashlib
            import json

            path.parent.mkdir(exist_ok=True)
            body = json.dumps({"version": 1, "identity": "other"}).encode()
            if fault == "png":
                identity = paused_map.PausedMap(hass, entry, None).identity
                body = json.dumps(
                    {"version": 1, "identity": identity, "image": "", "updated": "2026-01-01", "changed": "2026-01-01"}
                ).encode()
            path.write_bytes(b"broken" if fault == "corrupt" else hashlib.sha256(body).digest() + body)

        await hass.async_add_executor_job(damage)
    if fault == "too_large":
        monkeypatch.setattr(paused_map, "_MAX_SIZE", 32)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    await vacuum.cycles(freezer, 2)
    assert not vacuum.home.cloud.requests
    registry = ir.async_get(hass)
    issue = f"paused_map_{entry.entry_id}"
    assert registry.async_get_issue(DOMAIN, issue)
    coordinator = entry.runtime_data.coordinator
    with lan_vacuum(vacuum.home.lan):
        await coordinator.force_update_data()
        if fault == "too_large":
            assert registry.async_get_issue(DOMAIN, issue)
            monkeypatch.setattr(paused_map, "_MAX_SIZE", 32 * 1024 * 1024)
            await coordinator.force_update_data()
        assert not registry.async_get_issue(DOMAIN, issue)
        expected = await shown(hass, ids)
        vacuum.home.cloud.on("GET", vacuum_home.MAP_URL, lambda _: vacuum_home.FakeResponse(body=b"broken"))
        with pytest.raises(HomeAssistantError):
            await coordinator.force_update_data()
        await hass.config_entries.async_reload(entry.entry_id)
        await hass.async_block_till_done()
        assert await shown(hass, ids) == expected
        assert hass.states.get(ids["switch"]).state == "off"


async def test_snapshot_cleanup_failure_and_late_write(hass, setup_vacuum, tmp_path):
    vacuum = setup_vacuum(VENDORS[6])
    ids = prepare(hass, vacuum)
    entry = vacuum.entry
    with lan_vacuum(vacuum.home.lan):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
    coordinator = entry.runtime_data.coordinator
    snapshot = coordinator.paused_map
    await snapshot.save(paused_map.Data())
    stored = coordinator.data
    await snapshot.save(stored)
    content = await hass.async_add_executor_job(snapshot.path.read_bytes)
    assert b"map_data_raw" not in content and b"additional_parameters" not in content
    assert entry.data["token"].encode() not in content and entry.data["mac"].encode() not in content
    await snapshot.remove()
    snapshot.path = tmp_path  # cannot unlink a directory
    await snapshot.remove()
    assert ir.async_get(hass).async_get_issue(DOMAIN, f"paused_map_{entry.entry_id}")
    snapshot.path = tmp_path / "saved"
    await snapshot.close()
    await snapshot.save(coordinator.data)
    assert not await hass.async_add_executor_job(snapshot.path.exists)
    with patch.object(hass.config_entries, "async_unload_platforms", return_value=False):
        from custom_components.better_xiaomi_cloud_map_extractor import async_unload_entry

        assert not await async_unload_entry(hass, entry)
    assert hass.states.get(ids["switch"]).state == "on"
