"""Reauthentication: tells the user what the map update ran into, then only logs in again.

After the login the entry's vacuum is found in the account and the new session is stored. The vacuum's
own settings (IP address, token, map format) are never asked for here and no local check runs, so a
vacuum Home Assistant can't reach never blocks logging in again; those change in the reconfigure flow
(reconfigure.py). When Xiaomi lists another IP address or token than the stored one, a last optional
step offers them.
"""
from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from homeassistant.config_entries import ConfigFlowResult
from homeassistant.const import (
    CONF_DEVICE_ID,
    CONF_HOST,
    CONF_MAC,
    CONF_MODEL,
    CONF_NAME,
    CONF_PASSWORD,
    CONF_TOKEN,
    CONF_USERNAME,
)
from homeassistant.helpers.device_registry import format_mac

from . import _LOGGER
from .base import FlowBase
from .errors import device_list_error
from .match import listings_of, same_value
from ..connector.xiaomi_cloud.client import XiaomiCloudDeviceInfo, pick_listing
from ..const import CONF_SERVER
from ..coordinator import AuthIssue
from ..store import restore_connector_config, save_connector_config


class ReauthSteps(FlowBase):

    async def async_step_reauth(
            self, entry_data: Mapping[str, Any]
    ) -> ConfigFlowResult:
        """Perform reauth upon an authentication error or missing cloud credentials."""
        issue = self._reauth_issue = self._background_auth_issue()
        reason = issue.reason if issue else None
        if reason == "captcha_required":
            return await self.async_step_reauth_captcha()
        if reason == "verification_required" and issue and issue.verification_url:
            return await self.async_step_reauth_verification()
        return await self.async_step_reauth_confirm()

    def _background_auth_issue(self) -> AuthIssue | None:
        """What the map update ran into, when the entry is loaded far enough to know."""
        runtime_data = getattr(self._get_reauth_entry(), "runtime_data", None)
        coordinator = getattr(runtime_data, "coordinator", None)
        return getattr(coordinator, "auth_issue", None)

    async def async_step_reauth_confirm(
            self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Dialog that informs the user that reauth is required."""
        if user_input is not None:
            return await self.async_step_auth_method_selection()
        return self.async_show_form(step_id="reauth_confirm", description_placeholders=self._entry_placeholders())

    async def async_step_reauth_captcha(
            self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Xiaomi asked for a captcha when the map update tried to log in again."""
        if user_input is not None:
            return await self.async_step_auth_method_selection()
        return self.async_show_form(step_id="reauth_captcha", description_placeholders=self._entry_placeholders())

    async def async_step_reauth_verification(
            self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Xiaomi asked to verify the account (email/SMS) when the map update tried to log in again."""
        if user_input is not None:
            return await self.async_step_auth_method_selection()
        issue = self._reauth_issue
        assert issue is not None and issue.verification_url is not None  # async_step_reauth comes here only then
        return self.async_show_form(
            step_id="reauth_verification",
            description_placeholders={
                **self._entry_placeholders(),
                "verification_url": issue.verification_url,
            },
        )

    def _entry_placeholders(self) -> dict[str, str]:
        return {"name": self._get_reauth_entry().title}

    # --- After the login ------------------------------------------------------------------------

    async def _after_reauth(self) -> ConfigFlowResult:
        """Find the entry's vacuum in the account that just logged in."""
        assert self._client is not None  # set by every login step
        try:
            devices = await self._client.get_devices()
        except Exception as e:  # every error becomes a message on the retry form
            self._devices_error = device_list_error(e)
            return await self.async_step_devices_failed()
        vacuums = [device for device in devices if "vacuum" in device.spec_type]
        data = self._get_reauth_entry().data
        device_id = data.get(CONF_DEVICE_ID)
        mac = data.get(CONF_MAC) or self._get_reauth_entry().unique_id
        self._preselected_vacuum = None

        if device_id or mac:
            listings = listings_of(vacuums, device_id, mac)
            if not listings:
                return await self.async_step_reauth_vacuum_not_in_account()
        elif listings := [v for v in vacuums if same_value(v.token) == same_value(data.get(CONF_TOKEN))]:
            pass  # v2 YAML entries may know neither: the token belongs to one vacuum
        else:
            # The IP address may have gone to another vacuum since: it only decides when nothing contradicts it.
            by_host = [v for v in vacuums if v.local_ip and same_value(v.local_ip) == same_value(data.get(CONF_HOST))]
            if by_host and not data.get(CONF_TOKEN) and len({v.device_id for v in by_host}) == 1:
                listings = by_host
            elif not vacuums:
                return await self.async_step_reauth_vacuum_not_in_account()
            else:
                self._preselected_vacuum = by_host[0] if len(by_host) == 1 else None
                self._cloud_vacuums = vacuums
                return await self.async_step_select_vacuum()

        if picked := pick_listing(listings, data.get(CONF_SERVER)):
            return await self._reauth_vacuum_found(picked)
        self._cloud_vacuums = listings  # listed in several regions and the cloud can't tell
        return await self.async_step_select_vacuum()

    async def async_step_reauth_vacuum_not_in_account(
            self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """The account that logged in doesn't have the vacuum: log in with the one that does."""
        if user_input is not None:
            return await self.async_step_auth_method_selection()
        return self.async_show_form(
            step_id="reauth_vacuum_not_in_account", description_placeholders=self._entry_placeholders()
        )

    async def _reauth_vacuum_found(self, vacuum: XiaomiCloudDeviceInfo) -> ConfigFlowResult:
        entry = self._get_reauth_entry()
        configured_mac = entry.unique_id or entry.data.get(CONF_MAC)
        if configured_mac and vacuum.mac and format_mac(configured_mac) != format_mac(vacuum.mac):
            return self.async_abort(reason="reauth_wrong_vacuum")
        if not (vacuum.mac or configured_mac):
            # The MAC tells vacuums apart (unique id, stored session); without it no entry can work.
            return self.async_abort(reason="vacuum_without_mac")
        self._cloud_vacuum = vacuum
        self._reauth_cloud_values = {
            key: value
            for key, value in ((CONF_HOST, vacuum.local_ip), (CONF_TOKEN, vacuum.token))
            if value and same_value(value) != same_value(entry.data.get(key))
        }
        if self._reauth_cloud_values:
            return await self.async_step_reauth_cloud_changed()
        return await self._finish_reauth({})

    async def async_step_reauth_cloud_changed(
            self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Xiaomi lists another IP address or token: offered, never written unasked."""
        entry = self._get_reauth_entry()
        return self.async_show_menu(
            step_id="reauth_cloud_changed",
            menu_options=["reauth_cloud_use", "reauth_cloud_keep"],
            description_placeholders={
                **self._entry_placeholders(),
                "host": self._reauth_cloud_values.get(CONF_HOST, entry.data.get(CONF_HOST)) or "?",
                "stored_host": entry.data.get(CONF_HOST) or "?",
            },
        )

    async def async_step_reauth_cloud_use(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        return await self._finish_reauth(self._reauth_cloud_values)

    async def async_step_reauth_cloud_keep(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        return await self._finish_reauth({})

    async def _finish_reauth(self, vacuum_values: dict[str, str]) -> ConfigFlowResult:
        """Store the session under the vacuum's MAC, then update the entry with what the login proved."""
        entry = self._get_reauth_entry()
        vacuum = self._cloud_vacuum
        assert vacuum is not None and self._client is not None  # found after a login
        mac = format_mac(vacuum.mac or entry.unique_id or entry.data[CONF_MAC])
        self._client.server = vacuum.server
        updates: dict[str, Any] = {
            **vacuum_values,
            CONF_SERVER: vacuum.server,
            CONF_DEVICE_ID: vacuum.device_id,
        }
        for key, value in ((CONF_MAC, mac), (CONF_MODEL, vacuum.model), (CONF_NAME, vacuum.name)):
            if not entry.data.get(key) and value:
                updates[key] = value
        if self._password is not None:
            updates[CONF_USERNAME] = self._username
            updates[CONF_PASSWORD] = self._password
        elif not await self._same_account_as_stored(mac):
            # Logged in by QR into another account: the stored password belongs to the old one.
            updates[CONF_USERNAME] = None
            updates[CONF_PASSWORD] = None
        try:
            if not entry.data.get(CONF_MAC) and self.hass.config_entries.async_get_entry(entry.entry_id) is entry:
                self.hass.config_entries.async_update_entry(entry, data={**entry.data, CONF_MAC: mac})
            if not await save_connector_config(self.hass, mac, self._client.to_config(), owner=entry):
                return self.async_abort(reason="entry_removed")
        except Exception:  # without the session the entry could not log in
            _LOGGER.exception("Could not save the Xiaomi Cloud session")
            self._devices_error = "session_not_saved"
            return await self.async_step_devices_failed()
        return self._update_and_reload(entry, self._unique_id_for(entry, mac), updates)

    async def _same_account_as_stored(self, mac: str) -> bool:
        """Whether the new session belongs to the account of the session stored for this vacuum."""
        stored = await restore_connector_config(self.hass, mac)
        assert self._client is not None  # called after a login
        new = self._client.to_config()
        return bool(stored and new and stored.user_id and str(stored.user_id) == str(new.user_id))
