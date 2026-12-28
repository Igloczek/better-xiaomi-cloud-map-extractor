"""Entry lifetime during cloud session renewal."""

import asyncio
from datetime import timedelta
from unittest.mock import patch

import pytest
from homeassistant.const import CONF_MAC
from homeassistant.core import HomeAssistant
from homeassistant.helpers.storage import Store

from custom_components import better_xiaomi_cloud_map_extractor as integration
from custom_components.better_xiaomi_cloud_map_extractor import store

from .cloud import STORE_KEY, stored_session, stored_session_data, vacuum_cloud
from .entries import make_entry


@pytest.mark.usefixtures("no_map_parsing")
@pytest.mark.parametrize("when", ["active", "before_save", "during_write", "replacement", "shared"])
async def test_update_session_ownership(hass: HomeAssistant, hass_storage: dict, when: str) -> None:
    entry = make_entry()
    entry.add_to_hass(hass)
    mac = entry.data[CONF_MAC]
    original = stored_session(expires_in=timedelta(days=20))
    hass_storage[STORE_KEY] = stored_session_data(original)
    cloud = vacuum_cloud()
    cloud.valid_service_tokens.add(original.service_token)
    with patch.object(integration, "async_create_clientsession", lambda _: cloud.session_creator()):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    cloud.valid_service_tokens.clear()
    cloud.pass_token_login()
    cloud.sts_issuing("renewed")
    deleting = asyncio.Event()
    remove = integration.remove_connector_config
    write = Store.async_save
    removal = None

    async def start_delete(*args, **kwargs):
        deleting.set()
        await remove(*args, **kwargs)

    async def write_session(self, data):
        nonlocal removal
        if self.key == STORE_KEY and when == "during_write":
            removal = asyncio.create_task(hass.config_entries.async_remove(entry.entry_id))
            await deleting.wait()
        await write(self, data)

    async def save(*args, **kwargs):
        if when in {"before_save", "replacement", "shared"}:
            if when == "shared":
                other = make_entry()
                other.add_to_hass(hass)
                hass.config_entries.async_update_entry(other, data={**other.data, CONF_MAC: mac.upper()})
            await hass.config_entries.async_remove(entry.entry_id)
            if when == "replacement":
                make_entry().add_to_hass(hass)
                await store.save_connector_config(hass, mac.upper(), original)
        await store.save_connector_config(*args, **kwargs)

    with (
        patch.object(integration, "save_connector_config", save),
        patch.object(integration, "remove_connector_config", start_delete),
        patch.object(Store, "async_save", write_session),
    ):
        await entry.runtime_data.coordinator.force_update_data()
        if when == "during_write":
            assert removal is not None
            await removal
        await hass.async_block_till_done()

    assert "renewed" in cloud.valid_service_tokens
    if when == "active":
        assert (await store.restore_connector_config(hass, mac)).service_token == "renewed"
    elif when in {"replacement", "shared"}:
        assert (await store.restore_connector_config(hass, mac)).service_token == original.service_token
    else:
        assert STORE_KEY not in hass_storage


async def test_queued_save_rechecks_owner_after_waiting(hass: HomeAssistant) -> None:
    entry = make_entry()
    mac = entry.data[CONF_MAC]
    session = stored_session(expires_in=timedelta(days=20))
    assert await store.save_connector_config(hass, mac, session)
    assert (await store.restore_connector_config(hass, mac)).service_token == session.service_token
    entry.add_to_hass(hass)

    async with store._session_lock(hass, mac.upper()):
        save = hass.async_create_task(store.save_connector_config(hass, mac, session, owner=entry), eager_start=True)
        assert not save.done()
        removal = hass.async_create_task(hass.config_entries.async_remove(entry.entry_id), eager_start=True)
        assert hass.config_entries.async_get_entry(entry.entry_id) is None
        assert not removal.done()

    assert not await save
    await removal
    assert await store.restore_connector_config(hass, mac) is None


@pytest.mark.parametrize("after_write", [False, True])
async def test_import_removed_while_saving_its_first_mac(hass: HomeAssistant, after_write: bool) -> None:
    entry = make_entry()
    mac = entry.data[CONF_MAC]
    entry.add_to_hass(hass)
    write = Store.async_save
    removal = None

    def remove():
        nonlocal removal
        removal = hass.async_create_task(hass.config_entries.async_remove(entry.entry_id), eager_start=True)

    async def write_and_remove(self, data):
        await write(self, data)
        if self.key == STORE_KEY:
            if after_write:
                # Run after the storage task returns, before the shielded caller resumes.
                await asyncio.sleep(0)
                hass.loop.call_soon(remove)
            else:
                remove()

    with patch.object(Store, "async_save", write_and_remove):
        assert not await store.save_connector_config(hass, mac, stored_session(expires_in=timedelta(days=20)), owner=entry)
        assert removal is not None
        await removal
    assert await store.restore_connector_config(hass, mac) is None


async def test_cancelled_save_finishes_before_removal(hass: HomeAssistant, hass_storage: dict) -> None:
    entry = make_entry()
    entry.add_to_hass(hass)
    mac = entry.data[CONF_MAC]
    session = stored_session(expires_in=timedelta(days=20))
    started, finish = asyncio.Event(), asyncio.Event()
    write = Store.async_save

    async def disk_write(self, data):
        started.set()
        await finish.wait()
        await write(self, data)

    async def submit(self, data):
        # Like an executor job, a submitted write survives cancellation of its waiter.
        await asyncio.shield(hass.async_create_task(disk_write(self, data)))

    deleting = asyncio.Event()

    async def delete(*args):
        deleting.set()
        await store.remove_connector_config(*args)

    with patch.object(Store, "async_save", submit), patch.object(integration, "remove_connector_config", delete):
        saving = hass.async_create_task(store.save_connector_config(hass, mac, session, owner=entry))
        await started.wait()
        saving.cancel()
        await asyncio.sleep(0)
        removal = hass.async_create_task(hass.config_entries.async_remove(entry.entry_id), eager_start=True)
        await deleting.wait()
        finish.set()
        with pytest.raises(asyncio.CancelledError):
            await saving
        await removal
        await hass.async_block_till_done()
    assert STORE_KEY not in hass_storage


@pytest.mark.parametrize("copy_original", [False, True])
async def test_replacement_during_queued_removal(hass: HomeAssistant, hass_storage: dict, copy_original: bool) -> None:
    from custom_components.better_xiaomi_cloud_map_extractor.const import ORIGINAL_DOMAIN
    from custom_components.better_xiaomi_cloud_map_extractor.migration import async_read_original_session

    entry = make_entry()
    entry.add_to_hass(hass)
    mac = entry.data[CONF_MAC]
    old = stored_session(expires_in=timedelta(days=20))
    await store.save_connector_config(hass, mac, old)
    deleting = asyncio.Event()

    async def delete(*args):
        deleting.set()
        await store.remove_connector_config(*args)

    with patch.object(integration, "remove_connector_config", delete):
        async with store._session_lock(hass, mac):
            removal = hass.async_create_task(hass.config_entries.async_remove(entry.entry_id))
            await deleting.wait()
            assert not removal.done()
            if copy_original:
                key = f"{ORIGINAL_DOMAIN}_{mac}"
                copied = stored_session(expires_in=timedelta(days=3))
                hass_storage[key] = {**stored_session_data(copied), "key": key}
                replacement = make_entry()
                replacement.add_to_hass(hass)
                data = await async_read_original_session(hass, mac)
                importing = hass.async_create_task(
                    store.save_connector_config(hass, mac, data, owner=replacement), eager_start=True
                )
            else:
                make_entry().add_to_hass(hass)
                reading = hass.async_create_task(store.restore_connector_config(hass, mac), eager_start=True)

    await removal
    if copy_original:
        await importing
        assert (await store.restore_connector_config(hass, mac)).expiration == copied.expiration
    else:
        assert await reading is None
        assert STORE_KEY not in hass_storage


@pytest.mark.parametrize("queued", [False, True])
async def test_removal_preserves_another_entry_first_login(hass: HomeAssistant, queued: bool) -> None:
    first = make_entry()
    first.add_to_hass(hass)
    mac = first.data[CONF_MAC]
    hass.config_entries.async_update_entry(first, unique_id=None, data={**first.data, CONF_MAC: mac.upper()})
    old = make_entry()
    old.add_to_hass(hass)
    session = stored_session(expires_in=timedelta(days=3))
    writing, finish = asyncio.Event(), asyncio.Event()
    write = Store.async_save

    async def pause(self, data):
        if self.key == STORE_KEY:
            writing.set()
            await finish.wait()
        await write(self, data)

    with patch.object(Store, "async_save", pause):
        async with store._session_lock(hass, mac):
            saving = hass.async_create_task(
                store.save_connector_config(hass, mac.upper(), session, owner=first), eager_start=True
            )
            if queued:
                await hass.config_entries.async_remove(old.entry_id)
        await writing.wait()
        if not queued:
            await hass.config_entries.async_remove(old.entry_id)
        finish.set()
        assert await saving
    assert (await store.restore_connector_config(hass, mac)).expiration == session.expiration


async def test_cancellation_during_first_login_cleanup(hass: HomeAssistant, hass_storage: dict) -> None:
    entry = make_entry()
    entry.add_to_hass(hass)
    mac = entry.data[CONF_MAC]
    remove = Store.async_remove
    deleting, finish = asyncio.Event(), asyncio.Event()

    async def pause(self):
        if self.key == STORE_KEY:
            deleting.set()
            await finish.wait()
        await remove(self)

    with patch.object(Store, "async_remove", pause):
        session = stored_session(expires_in=timedelta(days=3))
        await store.save_connector_config(hass, mac, session, owner=entry)
        removal = hass.async_create_task(hass.config_entries.async_remove(entry.entry_id))
        await deleting.wait()
        removal.cancel()
        finish.set()
        with pytest.raises(asyncio.CancelledError):
            await removal
    assert STORE_KEY not in hass_storage


async def test_cancelled_removal_keeps_its_place_before_a_read(hass: HomeAssistant) -> None:
    mac = make_entry().data[CONF_MAC]
    await store.save_connector_config(hass, mac, stored_session(expires_in=timedelta(days=3)))
    async with store._session_lock(hass, mac):
        removal = hass.async_create_task(store.remove_connector_config(hass, mac), eager_start=True)
        removal.cancel()
        reading = hass.async_create_task(store.restore_connector_config(hass, mac), eager_start=True)
    with pytest.raises(asyncio.CancelledError):
        await removal
    assert await reading is None


async def test_failed_adoption_with_staged_peer(hass: HomeAssistant, hass_storage: dict) -> None:
    from custom_components.better_xiaomi_cloud_map_extractor.config_flow import XiaomiCloudMapExtractorFlowHandler

    owner, peer = make_entry(), make_entry()
    mac = owner.data[CONF_MAC]
    for entry, address in [(owner, "other"), (peer, None)]:
        entry.add_to_hass(hass)
        hass.config_entries.async_update_entry(entry, data={**entry.data, CONF_MAC: address})
    flow = XiaomiCloudMapExtractorFlowHandler()
    flow.hass = hass
    session = stored_session(expires_in=timedelta(days=3))
    write = Store.async_save
    started, finish = asyncio.Event(), asyncio.Event()

    async def pause(self, data):
        if started.is_set():
            raise OSError("write")
        await write(self, data)
        started.set()
        await finish.wait()

    async def first_login():
        with flow._login_mac(peer, mac):
            await store.save_connector_config(hass, mac, session, owner=peer)

    with patch.object(Store, "async_save", pause), patch.object(Store, "async_load", side_effect=OSError("read")):
        adoption = hass.async_create_task(store.save_connector_config(hass, mac, session, owner=owner, adopting=True))
        await asyncio.wait_for(started.wait(), 5)
        login = hass.async_create_task(first_login(), eager_start=True)
        finish.set()
        with pytest.raises(OSError, match="read"):
            await adoption
        with pytest.raises(OSError, match="write"):
            await login
    assert peer.data[CONF_MAC] is None
    assert not await store.save_connector_config(hass, mac, session, owner=peer, adopting=True)
    assert STORE_KEY not in hass_storage


async def test_stopping_write_cannot_outlive_removal(hass: HomeAssistant, hass_storage: dict) -> None:
    from homeassistant.const import EVENT_HOMEASSISTANT_FINAL_WRITE
    from homeassistant.core import CoreState

    entry = make_entry()
    entry.add_to_hass(hass)
    mac = entry.data[CONF_MAC]
    with patch.object(hass, "state", CoreState.stopping):
        try:
            saved = await store.save_connector_config(hass, mac, stored_session(expires_in=timedelta(days=2)), owner=entry)
        except OSError:
            saved = False
        await hass.config_entries.async_remove(entry.entry_id)
        hass.bus.async_fire(EVENT_HOMEASSISTANT_FINAL_WRITE)
        await hass.async_block_till_done()
    assert STORE_KEY not in hass_storage
    assert not saved


async def test_repair_cannot_renew_without_a_mac(hass: HomeAssistant) -> None:
    from custom_components.better_xiaomi_cloud_map_extractor.repairs import FailedLoginException, VacuumLookupRepairFlow

    entry = make_entry()
    entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(entry, data={**entry.data, CONF_MAC: None})
    repair = VacuumLookupRepairFlow(entry.entry_id, "device_not_found")
    repair.hass = hass
    with pytest.raises(FailedLoginException):
        await repair._find_vacuum()


async def test_import_confirmation_requires_a_current_owner(hass: HomeAssistant) -> None:
    entry = make_entry()
    with pytest.raises(OSError, match="Import interrupted"):
        await store.record_import(hass, entry, entry.data[CONF_MAC], "original")
