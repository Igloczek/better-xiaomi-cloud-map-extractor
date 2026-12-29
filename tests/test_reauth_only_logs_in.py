"""Reauth only logs in again; the vacuum's own settings (IP address, token, map format) change in reconfigure.

Before, reauth ended in the setup form for host, token and map format and ran the Roborock LAN check,
so a Roborock Home Assistant could not reach at that moment blocked logging in again, although the
map comes from the cloud. The suite drove reauth only through that form, always with a vacuum the
LAN check accepted, and there was no way to change the vacuum's settings outside reauth and repairs.
"""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock

import pytest
from homeassistant import config_entries
from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers import issue_registry as ir
from .harness import MockConfigEntry

from custom_components.better_xiaomi_cloud_map_extractor.config_flow import XiaomiCloudMapExtractorFlowHandler
from custom_components.better_xiaomi_cloud_map_extractor.const import DOMAIN
from custom_components.better_xiaomi_cloud_map_extractor.issues import (
    DATA_FAILURES,
    VACUUM_UNREACHABLE,
    async_check_settings,
)

from .const import ENTRY_DATA, HOST, MAC, PASSWORD, TOKEN, USERNAME
from .entries import make_device, OPTIONS

ROBOROCK_DATA = {**ENTRY_DATA, "model": "roborock.vacuum.s5", "used_map_api": "ROBOROCK"}
OTHER_HOST = "192.168.1.77"
OTHER_TOKEN = "fedcba9876543210fedcba9876543210"


def _entry(source: str = config_entries.SOURCE_USER, unique_id: str | None = MAC, **data) -> MockConfigEntry:
    return MockConfigEntry(
        domain=DOMAIN,
        source=source,
        unique_id=unique_id,
        title="Living room vacuum",
        data={**ROBOROCK_DATA, **data},
        options=OPTIONS,
    )


def _yaml_entry(**data) -> MockConfigEntry:
    """What the v2 YAML import writes when the cloud lookup failed: no MAC, no device id, no unique id."""
    return _entry(
        config_entries.SOURCE_IMPORT, None, **{"mac": None, "device_id": None, "model": None, "name": None, **data}
    )


@pytest.fixture
def lan_check(monkeypatch: pytest.MonkeyPatch) -> AsyncMock:
    """The Roborock LAN check, failing as for a vacuum on another VLAN or asleep."""
    check = AsyncMock(return_value=False)
    monkeypatch.setattr(XiaomiCloudMapExtractorFlowHandler, "_validate_vacuum", check)
    return check


async def _login(hass: HomeAssistant, result: dict, password: str = PASSWORD) -> dict:
    assert result["type"] is FlowResultType.MENU
    assert result["step_id"] == "auth_method_selection"
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {"next_step_id": "auth_credentials"})
    return await hass.config_entries.flow.async_configure(
        result["flow_id"], {"username": USERNAME, "password": password}
    )


async def _reauth(hass: HomeAssistant, entry: MockConfigEntry) -> dict:
    result = await entry.start_reauth_flow(hass)
    assert result["step_id"] == "reauth_confirm"
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {})
    return await _login(hass, result)


# --- Reauth ----------------------------------------------------------------------------------------


async def test_reauth_of_an_unreachable_roborock_logs_in(
    hass: HomeAssistant, cloud_connector: MagicMock, map_connector: MagicMock, no_store: AsyncMock,
    lan_check: AsyncMock,
) -> None:
    entry = _entry(password="old-password")
    entry.add_to_hass(hass)

    result = await _reauth(hass, entry)
    await hass.async_block_till_done()

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reauth_successful"
    lan_check.assert_not_awaited()
    no_store.assert_awaited_once()
    assert no_store.await_args.args[1] == MAC
    assert entry.data == ROBOROCK_DATA  # the new password, nothing else
    assert entry.state is ConfigEntryState.LOADED


async def test_reauth_credentials_form_suggests_the_stored_username(
    hass: HomeAssistant, cloud_connector: MagicMock
) -> None:
    entry = _entry()
    entry.add_to_hass(hass)
    result = await entry.start_reauth_flow(hass)
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {})
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {"next_step_id": "auth_credentials"})

    defaults = {str(key): key.default() for key in result["data_schema"].schema if key.default is not vol_undefined()}
    assert defaults == {"username": USERNAME}


def vol_undefined():
    import voluptuous as vol

    return vol.UNDEFINED


@pytest.mark.parametrize(("choice", "expected_host", "expected_token"), [
    ("reauth_cloud_keep", HOST, TOKEN),
    ("reauth_cloud_use", OTHER_HOST, OTHER_TOKEN),
])
async def test_reauth_offers_what_the_cloud_lists_without_checking_the_vacuum(
    hass: HomeAssistant, cloud_connector: MagicMock, map_connector: MagicMock, no_store: AsyncMock,
    lan_check: AsyncMock, choice: str, expected_host: str, expected_token: str,
) -> None:
    """A new router lease or re-pairing: the login proves the cloud's values, the user decides."""
    cloud_connector.get_devices.return_value = [make_device(local_ip=OTHER_HOST, token=OTHER_TOKEN)]
    entry = _entry()
    entry.add_to_hass(hass)

    result = await _reauth(hass, entry)
    assert result["type"] is FlowResultType.MENU
    assert result["step_id"] == "reauth_cloud_changed"
    assert result["description_placeholders"]["host"] == OTHER_HOST
    no_store.assert_not_awaited()

    result = await hass.config_entries.flow.async_configure(result["flow_id"], {"next_step_id": choice})
    await hass.async_block_till_done()

    assert result["reason"] == "reauth_successful"
    assert (entry.data["host"], entry.data["token"]) == (expected_host, expected_token)
    assert entry.data["used_map_api"] == "ROBOROCK"
    lan_check.assert_not_awaited()
    no_store.assert_awaited_once()


async def test_reauth_follows_a_vacuum_paired_again(
    hass: HomeAssistant, cloud_connector: MagicMock, map_connector: MagicMock, no_store: AsyncMock
) -> None:
    """Paired again: same MAC, new device id. The map is downloaded by device id, so it must follow."""
    cloud_connector.get_devices.return_value = [make_device(device_id="555")]
    entry = _entry()
    entry.add_to_hass(hass)

    result = await _reauth(hass, entry)
    await hass.async_block_till_done()

    assert result["reason"] == "reauth_successful"
    assert entry.data["device_id"] == "555"


async def test_reauth_keeps_the_name_the_entry_has(
    hass: HomeAssistant, cloud_connector: MagicMock, map_connector: MagicMock, no_store: AsyncMock
) -> None:
    """Renamed in the Xiaomi Home app: the name names the device and entities here, so it stays."""
    cloud_connector.get_devices.return_value = [make_device(name="Renamed in the app", server="cn")]
    entry = _entry()
    entry.add_to_hass(hass)

    result = await _reauth(hass, entry)
    await hass.async_block_till_done()

    assert result["reason"] == "reauth_successful"
    assert entry.data["name"] == ROBOROCK_DATA["name"]
    assert entry.data["server"] == "cn"


async def test_yaml_entry_without_mac_is_matched_by_token(
    hass: HomeAssistant, cloud_connector: MagicMock, map_connector: MagicMock, no_store: AsyncMock
) -> None:
    other = make_device(device_id="987", mac="11:22:33:44:55:66", token=OTHER_TOKEN, local_ip=OTHER_HOST)
    cloud_connector.get_devices.return_value = [other, make_device()]
    entry = _yaml_entry(token=TOKEN.upper())
    entry.add_to_hass(hass)

    result = await _reauth(hass, entry)
    await hass.async_block_till_done()

    assert result["reason"] == "reauth_successful"
    assert entry.unique_id == MAC
    assert entry.data["mac"] == MAC
    assert entry.data["device_id"] == "123456789"
    assert entry.data["model"] == "viomi.vacuum.v8"
    assert entry.data["token"] == TOKEN.upper()  # matched as the same token, not rewritten
    assert entry.state is ConfigEntryState.LOADED


async def test_yaml_entry_host_only_match_is_confirmed_by_the_user(
    hass: HomeAssistant, cloud_connector: MagicMock, map_connector: MagicMock, no_store: AsyncMock
) -> None:
    """The IP address may belong to another vacuum by now: preselected, not taken."""
    other = make_device(device_id="987", mac="11:22:33:44:55:66", local_ip="192.168.1.99", token="1" * 32)
    cloud_connector.get_devices.return_value = [other, make_device(token=OTHER_TOKEN)]
    entry = _yaml_entry()
    entry.add_to_hass(hass)

    result = await _reauth(hass, entry)

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "select_vacuum"
    [field] = result["data_schema"].schema
    assert field.default() == "de_123456789"
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {"select_vacuum": "de_987"})
    assert result["step_id"] == "reauth_cloud_changed"  # its IP address and token differ from the stored ones
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {"next_step_id": "reauth_cloud_keep"})
    await hass.async_block_till_done()

    assert result["reason"] == "reauth_successful"
    assert entry.data["device_id"] == "987"
    assert entry.data["host"] == HOST


async def test_reauth_with_an_account_without_the_vacuum_lets_the_user_log_in_again(
    hass: HomeAssistant, cloud_connector: MagicMock, map_connector: MagicMock, no_store: AsyncMock
) -> None:
    cloud_connector.get_devices.side_effect = [
        [make_device(device_id="987", mac="11:22:33:44:55:66")],
        [make_device()],
    ]
    entry = _entry()
    entry.add_to_hass(hass)

    result = await _reauth(hass, entry)
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "reauth_vacuum_not_in_account"
    no_store.assert_not_awaited()

    result = await hass.config_entries.flow.async_configure(result["flow_id"], {})
    result = await _login(hass, result)
    await hass.async_block_till_done()

    assert result["reason"] == "reauth_successful"
    no_store.assert_awaited_once()


async def test_reauth_with_an_account_without_vacuums_lets_the_user_log_in_again(
    hass: HomeAssistant, cloud_connector: MagicMock, no_store: AsyncMock
) -> None:
    cloud_connector.get_devices.return_value = []
    entry = _yaml_entry()
    entry.add_to_hass(hass)

    result = await _reauth(hass, entry)

    assert result["step_id"] == "reauth_vacuum_not_in_account"


async def test_reauth_keeps_the_entry_mac_when_the_listing_has_none(
    hass: HomeAssistant, cloud_connector: MagicMock, map_connector: MagicMock, no_store: AsyncMock
) -> None:
    cloud_connector.get_devices.return_value = [make_device(mac=None)]
    entry = _entry()
    entry.add_to_hass(hass)

    result = await _reauth(hass, entry)
    await hass.async_block_till_done()

    assert result["reason"] == "reauth_successful"
    assert no_store.await_args.args[1] == MAC


async def test_session_not_saved_is_retried_from_a_form(
    hass: HomeAssistant, cloud_connector: MagicMock, map_connector: MagicMock, no_store: AsyncMock
) -> None:
    no_store.side_effect = [OSError("read-only"), True]
    entry = _entry()
    entry.add_to_hass(hass)

    result = await _reauth(hass, entry)
    assert result["step_id"] == "devices_failed"
    assert result["errors"] == {"base": "session_not_saved"}

    result = await hass.config_entries.flow.async_configure(result["flow_id"], {})
    await hass.async_block_till_done()
    assert result["reason"] == "reauth_successful"


# --- Reconfigure -----------------------------------------------------------------------------------


async def _reconfigure(hass: HomeAssistant, entry: MockConfigEntry) -> dict:
    result = await entry.start_reconfigure_flow(hass)
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "reconfigure"
    return result


def _defaults(result: dict) -> dict:
    return {str(key): key.default() for key in result["data_schema"].schema}


async def test_reconfigure_changes_the_vacuum_settings_without_logging_in(
    hass: HomeAssistant, cloud_connector: MagicMock, map_connector: MagicMock
) -> None:
    entry = _entry(used_map_api="VIOMI", model="viomi.vacuum.v8")
    entry.add_to_hass(hass)

    result = await _reconfigure(hass, entry)
    assert _defaults(result) == {"host": HOST, "token": TOKEN, "used_map_api": "VIOMI"}
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"host": f" {OTHER_HOST} ", "token": f"{OTHER_TOKEN} ", "used_map_api": "XIAOMI"}
    )
    await hass.async_block_till_done()

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    assert entry.data == {
        **ROBOROCK_DATA, "model": "viomi.vacuum.v8", "host": OTHER_HOST, "token": OTHER_TOKEN, "used_map_api": "XIAOMI",
    }
    cloud_connector.login_with_credentials.assert_not_called()
    assert entry.state is ConfigEntryState.LOADED


async def test_reconfigure_rejects_a_blank_host(hass: HomeAssistant, lan_check: AsyncMock) -> None:
    entry = _entry()
    entry.add_to_hass(hass)

    result = await _reconfigure(hass, entry)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"host": "   ", "token": OTHER_TOKEN, "used_map_api": "ROBOROCK"}
    )

    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"host": "invalid_host"}
    lan_check.assert_not_awaited()
    assert entry.data == ROBOROCK_DATA


async def test_reconfigure_rejects_a_malformed_token(hass: HomeAssistant, map_connector: MagicMock) -> None:
    entry = _entry()
    entry.add_to_hass(hass)

    result = await _reconfigure(hass, entry)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"host": HOST, "token": "not-a-token", "used_map_api": "ROBOROCK"}
    )

    assert result["errors"] == {"token": "invalid_token"}
    assert entry.data == ROBOROCK_DATA


async def test_reconfigure_saves_an_unreachable_roborock_when_asked(
    hass: HomeAssistant, map_connector: MagicMock, lan_check: AsyncMock
) -> None:
    entry = _entry()
    entry.add_to_hass(hass)

    result = await _reconfigure(hass, entry)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"host": OTHER_HOST, "token": TOKEN, "used_map_api": "ROBOROCK"}
    )
    assert result["type"] is FlowResultType.MENU
    assert result["step_id"] == "reconfigure_unreachable"

    # "Change the values" goes back to the form with what was typed.
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {"next_step_id": "reconfigure"})
    assert result["step_id"] == "reconfigure"
    assert _defaults(result)["host"] == OTHER_HOST
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"host": OTHER_HOST, "token": TOKEN, "used_map_api": "ROBOROCK"}
    )
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {"next_step_id": "reconfigure_save"})
    await hass.async_block_till_done()

    assert result["reason"] == "reconfigure_successful"
    assert entry.data["host"] == OTHER_HOST


async def test_reconfigure_offers_a_supported_format_for_an_unknown_stored_one(
    hass: HomeAssistant, map_connector: MagicMock
) -> None:
    """Another fork stores XTL: shown, a supported format preselected, nothing changed yet."""
    entry = _entry(used_map_api="XTL", model="viomi.vacuum.v8")
    entry.add_to_hass(hass)

    result = await _reconfigure(hass, entry)

    assert result["errors"] == {"base": "unknown_map_format"}
    assert result["description_placeholders"]["map_format"] == "XTL"
    assert _defaults(result)["used_map_api"] == "VIOMI"
    assert entry.data["used_map_api"] == "XTL"


async def test_reconfigure_clears_failures_counted_with_the_old_settings(
    hass: HomeAssistant, map_connector: MagicMock
) -> None:
    """A Roborock switched to another format is never asked on the LAN again: its issue must not stay."""
    entry = _entry()
    entry.add_to_hass(hass)
    async_check_settings(hass, entry)  # as the setup whose updates raised the issue
    hass.data.setdefault(DATA_FAILURES, {})[entry.entry_id] = {VACUUM_UNREACHABLE: 40}
    ir.async_create_issue(
        hass, DOMAIN, f"{VACUUM_UNREACHABLE}_{entry.entry_id}", is_fixable=True,
        severity=ir.IssueSeverity.WARNING, translation_key=VACUUM_UNREACHABLE,
        translation_placeholders={"name": "Living room vacuum", "host": HOST, "server": "de"},
        data={"entry_id": entry.entry_id, "failure": VACUUM_UNREACHABLE},
    )

    result = await _reconfigure(hass, entry)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"host": HOST, "token": TOKEN, "used_map_api": "XIAOMI"}
    )
    await hass.async_block_till_done()

    assert result["reason"] == "reconfigure_successful"
    assert ir.async_get(hass).async_get_issue(DOMAIN, f"{VACUUM_UNREACHABLE}_{entry.entry_id}") is None
    assert VACUUM_UNREACHABLE not in hass.data[DATA_FAILURES].get(entry.entry_id, {})


@pytest.mark.parametrize(
    ("key", "placeholders"),
    [
        (
            "unsupported_model",
            {"name": "Living room vacuum", "model": "viomi.vacuum.v8", "issues_url": "x", "request_url": "x"},
        ),
        ("unknown_map_format", {"name": "Living room vacuum", "model": "viomi.vacuum.v8", "stored": "XTL"}),
    ],
)
async def test_reconfigure_clears_the_unsupported_format_issue_of_an_entry_that_does_not_set_up(
    hass: HomeAssistant, map_connector: MagicMock, key: str, placeholders: dict
) -> None:
    """A disabled entry doesn't set up again, so nothing else would withdraw the issue the old format raised."""
    entry = _entry(used_map_api="XTL", model="viomi.vacuum.v8")
    entry.add_to_hass(hass)
    ir.async_create_issue(
        hass, DOMAIN, f"{key}_{entry.entry_id}", is_fixable=False,
        severity=ir.IssueSeverity.WARNING, translation_key=key, translation_placeholders=placeholders,
    )
    result = await _reconfigure(hass, entry)
    await hass.config_entries.async_set_disabled_by(entry.entry_id, config_entries.ConfigEntryDisabler.USER)
    await hass.async_block_till_done()

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"host": HOST, "token": TOKEN, "used_map_api": "VIOMI"}
    )
    await hass.async_block_till_done()

    assert result["reason"] == "reconfigure_successful"
    assert entry.state is ConfigEntryState.NOT_LOADED
    assert ir.async_get(hass).async_get_issue(DOMAIN, f"{key}_{entry.entry_id}") is None


async def test_reconfigure_during_an_open_reauth_keeps_both_changes(
    hass: HomeAssistant, cloud_connector: MagicMock, no_store: AsyncMock, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Both flows can be open at once; each writes only its own keys."""
    # The entry keeps failing to set up, so the reauth stays open while the reconfigure saves.
    monkeypatch.setattr(hass.config_entries, "async_schedule_reload", MagicMock())
    entry = _entry(password="old-password", used_map_api="VIOMI")
    entry.add_to_hass(hass)
    reauth = await entry.start_reauth_flow(hass)

    result = await _reconfigure(hass, entry)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"host": OTHER_HOST, "token": TOKEN, "used_map_api": "VIOMI"}
    )
    assert result["reason"] == "reconfigure_successful"
    cloud_connector.get_devices.return_value = [make_device(local_ip=OTHER_HOST)]

    result = await hass.config_entries.flow.async_configure(reauth["flow_id"], {})
    result = await _login(hass, result)
    await hass.async_block_till_done()

    assert result["reason"] == "reauth_successful"
    assert entry.data["host"] == OTHER_HOST
    assert entry.data["password"] == PASSWORD


async def test_first_login_registers_mac_before_save_and_retries(
    hass: HomeAssistant, cloud_connector: MagicMock, map_connector: MagicMock, no_store: AsyncMock
) -> None:
    entry = _yaml_entry()
    entry.add_to_hass(hass)
    from custom_components.better_xiaomi_cloud_map_extractor.store import STAGED_LOGINS

    observed = []

    async def fail(*args, **kwargs):
        observed.append((entry.data["mac"], hass.data[STAGED_LOGINS][entry.entry_id]))
        raise OSError("read-only")

    no_store.side_effect = fail
    result = await _reauth(hass, entry)
    assert result["errors"] == {"base": "session_not_saved"}
    assert observed == [(None, MAC)]
    assert entry.entry_id not in hass.data[STAGED_LOGINS]
    assert entry.data["mac"] is None
    no_store.side_effect = None
    await hass.async_block_till_done()
    map_connector.get_data.assert_not_awaited()
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {})
    await hass.async_block_till_done()
    assert result["reason"] == "reauth_successful"
    assert entry.state is ConfigEntryState.LOADED


@pytest.mark.parametrize("when", ["queued", "persisted", "existing", "peer_removed"])
async def test_interrupted_first_login(
    hass: HomeAssistant, cloud_connector: MagicMock, map_connector: MagicMock, when: str
) -> None:
    import asyncio
    from datetime import timedelta
    from unittest.mock import patch

    from homeassistant.helpers.storage import Store
    from custom_components.better_xiaomi_cloud_map_extractor import store
    from .cloud import stored_session

    entry = _entry(password="previous") if when == "existing" else _yaml_entry()
    entry.add_to_hass(hass)
    session = stored_session(expires_in=timedelta(days=10))
    cloud_connector.to_config.return_value = session
    lock = store._session_lock(hass, MAC)
    if when == "queued":
        waiting = asyncio.Event()

        def wait_for_lock(*args):
            waiting.set()
            return lock

        async with lock:
            with patch.object(store, "_session_lock", wait_for_lock):
                login = hass.async_create_task(_reauth(hass, entry))
                await asyncio.wait_for(waiting.wait(), 5)
                login.cancel()
                with pytest.raises(asyncio.CancelledError):
                    await login
    else:
        old = _yaml_entry(mac=MAC)
        old.add_to_hass(hass)
        await store.save_connector_config(hass, MAC, stored_session(expires_in=timedelta(days=1)), owner=old)
        write = Store.async_save
        started, finish = asyncio.Event(), asyncio.Event()

        async def pause(self, data):
            if self.key != f"{DOMAIN}_{MAC}":
                return await write(self, data)
            if when in ("persisted", "existing"):
                await write(self, data)
            started.set()
            await finish.wait()
            if when == "peer_removed":
                raise OSError("read-only")

        with patch.object(Store, "async_save", pause):
            login = hass.async_create_task(_reauth(hass, entry))
            await asyncio.wait_for(started.wait(), 5)
            if when in ("persisted", "existing"):
                login.cancel()
                finish.set()
                with pytest.raises(asyncio.CancelledError):
                    await login
                assert entry.data["password"] == PASSWORD
                assert entry.data["mac"] == MAC
                assert entry.data["device_id"] == ROBOROCK_DATA["device_id"]
                await hass.async_block_till_done()
                assert entry.state is ConfigEntryState.LOADED
                assert await store.restore_connector_config(hass, MAC) == session
                return
            removing = hass.async_create_task(hass.config_entries.async_remove(old.entry_id), eager_start=True)
            await asyncio.sleep(0)
            finish.set()
            assert (await login)["errors"] == {"base": "session_not_saved"}
            await removing
    assert entry.data["mac"] is None
    assert await store.restore_connector_config(hass, MAC) is None


@pytest.mark.parametrize("peer", [False, True, "silent", "raised"])
async def test_failed_first_verification(
    hass: HomeAssistant, cloud_connector: MagicMock, map_connector: MagicMock, peer: bool | str, hass_storage: dict
) -> None:
    from datetime import timedelta
    from unittest.mock import patch

    from homeassistant.helpers.storage import Store
    from .cloud import stored_session

    entry = _yaml_entry()
    entry.add_to_hass(hass)
    from custom_components.better_xiaomi_cloud_map_extractor import store

    previous = stored_session(expires_in=timedelta(days=2))
    if peer:
        other = _entry(unique_id=None)
        other.add_to_hass(hass)
        await store.save_connector_config(hass, MAC, previous)
    cloud_connector.to_config.return_value = stored_session(expires_in=timedelta(days=10))
    key = f"{DOMAIN}_{MAC}"
    load = Store.async_load

    async def fail(self):
        if self.key == key and key in hass_storage and (
            hass_storage[key]["data"]["connector_config"]["expiration"] != previous.expiration.isoformat()
        ):
            raise OSError("readback")
        return await load(self)

    save = Store.async_save

    async def compensate(self, data):
        if self.key == key and data["connector_config"]["expiration"] == previous.expiration.isoformat():
            if peer == "silent":
                return
            if peer == "raised":
                raise OSError("failed rollback")
        await save(self, data)

    with patch.object(Store, "async_load", fail), patch.object(Store, "async_save", compensate):
        assert (await _reauth(hass, entry))["errors"] == {"base": "session_not_saved"}
    assert entry.data["mac"] is None
    await hass.config_entries.async_remove(entry.entry_id)
    if isinstance(peer, str):
        assert key not in hass_storage
        assert await hass.config_entries.async_setup(other.entry_id)
        await hass.async_block_till_done()
        assert await store.restore_connector_config(hass, MAC) == previous
        return
    assert (key in hass_storage) is peer
    if peer:
        assert await store.restore_connector_config(hass, MAC) == previous


@pytest.mark.parametrize("missing", [True, False])
async def test_failed_first_login_keeps_concurrent_settings_only(
    hass: HomeAssistant, cloud_connector: MagicMock, no_store: AsyncMock, missing: bool
) -> None:
    from custom_components.better_xiaomi_cloud_map_extractor.migration import async_fill_unique_id

    entry = _yaml_entry()
    entry.add_to_hass(hass)
    if missing:
        hass.config_entries.async_update_entry(entry, data={k: v for k, v in entry.data.items() if k != "mac"})

    async def fail(*args, **kwargs):
        hass.config_entries.async_update_entry(entry, data={**entry.data, "host": OTHER_HOST})
        async_fill_unique_id(hass, entry)
        raise OSError("read-only")

    no_store.side_effect = fail
    assert (await _reauth(hass, entry))["errors"] == {"base": "session_not_saved"}
    assert entry.data["host"] == OTHER_HOST
    assert ("mac" not in entry.data) == missing
    assert entry.data.get("mac") is None
    assert entry.unique_id is None


@pytest.mark.parametrize("fail", [False, True])
async def test_old_callback_after_account_change(
    hass: HomeAssistant, cloud_connector: MagicMock, map_connector: MagicMock, fail: bool
) -> None:
    from dataclasses import replace
    from datetime import timedelta
    from unittest.mock import patch

    from homeassistant.helpers.storage import Store
    from custom_components import better_xiaomi_cloud_map_extractor as integration
    from custom_components.better_xiaomi_cloud_map_extractor import store
    from .cloud import stored_session

    entry = _entry(username="previous")
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    old_save = integration.XiaomiCloudMapExtractorConnector.call_args.args[3]
    new = stored_session(expires_in=timedelta(days=10))
    cloud_connector.to_config.return_value = new
    assert (await _reauth(hass, entry))["reason"] == "reauth_successful"
    await hass.async_block_till_done()
    old = replace(new, user_id="previous")
    if fail:
        with patch.object(Store, "async_save", side_effect=OSError("read-only")) as write:
            await old_save(old)
            write.assert_not_awaited()
    else:
        await old_save(old)
    await hass.config_entries.async_reload(entry.entry_id)
    assert await store.restore_connector_config(hass, MAC) == new


@pytest.mark.parametrize("renewal", [True, False])
async def test_peer_retry_after_account_change(
    renewal: bool, hass: HomeAssistant, cloud_connector: MagicMock, map_connector: MagicMock
) -> None:
    from dataclasses import replace
    from datetime import timedelta
    from unittest.mock import patch

    from custom_components import better_xiaomi_cloud_map_extractor as integration
    from custom_components.better_xiaomi_cloud_map_extractor import store
    from .cloud import stored_session

    entry, peer = _entry(), _entry(unique_id=None)
    entry.add_to_hass(hass)
    peer.add_to_hass(hass)
    assert await hass.config_entries.async_setup(peer.entry_id)
    await hass.async_block_till_done()
    save = integration.XiaomiCloudMapExtractorConnector.call_args.args[3]
    new = stored_session(expires_in=timedelta(days=10))
    with patch.object(integration, "save_connector_config", side_effect=OSError), pytest.raises(OSError):
        await save(replace(new, user_id="previous"))
    cloud_connector.to_config.return_value = new
    if renewal:
        assert await store.save_connector_config(hass, MAC, new, owner=entry)
    else:
        assert (await _reauth(hass, entry))["reason"] == "reauth_successful"
    await hass.async_block_till_done()
    await hass.config_entries.async_reload(peer.entry_id)
    assert await store.restore_connector_config(hass, MAC) == new
