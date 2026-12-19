"""After logging in: the device list, choosing the vacuum, confirming its settings, creating the entry."""
from __future__ import annotations

from collections.abc import Mapping
from typing import Any, Self

import voluptuous as vol
from homeassistant.config_entries import ConfigFlowResult, SOURCE_REAUTH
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
from homeassistant.helpers.selector import (
    SelectOptionDict,
    SelectSelector,
    SelectSelectorConfig,
    SelectSelectorMode,
)

from . import _LOGGER
from .base import FlowBase, map_format_selector
from .errors import device_list_error, valid_token
from ..connector.vacuums.base.model import VacuumApi
from ..connector.vacuums.vacuum_roborock import roborock_answers, roborock_answers_through_cloud
from ..connector.utils.exceptions import VacuumUnreachableException
from ..connector.xiaomi_cloud.client import XiaomiCloudDeviceInfo, pick_listing
from ..const import (
    CONF_USED_MAP_API,
    CONF_SERVER,
)
from ..defaults import default_options
from ..store import save_connector_config
from ..types import XiaomiCloudMapExtractorConfigEntry


def _names_vacuum(data: Mapping[str, Any], vacuum: XiaomiCloudDeviceInfo) -> bool:
    """Whether an entry's data names this cloud vacuum: its device id, or, when it has none (a YAML
    import the cloud could not match), the token Xiaomi lists for it. Not the token the user typed: that
    proves nothing when only the cloud reached the vacuum."""
    if (entry_device_id := data.get(CONF_DEVICE_ID)) is not None:
        return str(entry_device_id) == str(vacuum.device_id)
    entry_token = str(data.get(CONF_TOKEN) or "").strip().lower()
    return bool(vacuum.token) and entry_token == str(vacuum.token).strip().lower()


# noinspection PyTypeChecker,PyBroadException
class VacuumSteps(FlowBase):

    async def async_step_after_auth(self: Self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        return await self._after_auth()

    async def _after_auth(self: Self) -> ConfigFlowResult:
        if self.source == SOURCE_REAUTH:
            return await self._after_reauth()  # reauth.py: only logs in, never asks for the vacuum's settings
        assert self._client is not None  # set by every login step
        try:
            devices_raw = await self._client.get_devices()
        except Exception as e:  # every error becomes a message on the retry form
            self._devices_error = device_list_error(e)
            return await self.async_step_devices_failed()

        self._cloud_vacuums = self._one_listing_each([
            device for device in devices_raw if "vacuum" in device.spec_type
        ])

        if len(self._cloud_vacuums) == 0:
            return self.async_abort(reason="cloud_no_devices")

        if len(self._cloud_vacuums) == 1:
            self._cloud_vacuum = self._cloud_vacuums[0]
            return await self.async_step_confirm_data()

        return await self.async_step_select_vacuum()

    def _one_listing_each(self: Self, vacuums: list[XiaomiCloudDeviceInfo]) -> list[XiaomiCloudDeviceInfo]:
        """One entry per vacuum Xiaomi lists in several regions, unless the cloud can't tell (#75).

        `pick_listing` decides by the listing marked online. When it can't, every region stays in the
        list for the user to pick.
        """
        result: list[XiaomiCloudDeviceInfo] = []
        for device_id in dict.fromkeys(vacuum.device_id for vacuum in vacuums):
            listings = [vacuum for vacuum in vacuums if vacuum.device_id == device_id]
            picked = pick_listing(listings)
            result.extend([picked] if picked else listings)
        return result

    async def async_step_devices_failed(
            self: Self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Logged in, but the device list failed: submitting tries again (or logs in again)."""
        if user_input is not None:
            if self._devices_error == "session_rejected":
                return await self.async_step_auth_method_selection()
            return await self._after_auth()
        return self.async_show_form(step_id="devices_failed", errors={"base": self._devices_error})

    async def async_step_select_vacuum(
            self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Handle multiple cloud devices found."""
        errors: dict[str, str] = {}
        if user_input is not None:
            self._cloud_vacuum = next(filter(
                lambda v: f"{v.server}_{v.device_id}" == user_input["select_vacuum"], self._cloud_vacuums))
            if self.source == SOURCE_REAUTH:
                return await self._reauth_vacuum_found(self._cloud_vacuum)
            return await self.async_step_confirm_data()

        options: list[SelectOptionDict] = [
            SelectOptionDict(value=f"{cloud_vacuum.server}_{cloud_vacuum.device_id}",
                             label=f"[{cloud_vacuum.server}] {cloud_vacuum.name} - {cloud_vacuum.model} ({cloud_vacuum.mac})")
            for cloud_vacuum in self._cloud_vacuums
        ]

        preselected = self._preselected_vacuum
        default = f"{preselected.server}_{preselected.device_id}" if preselected else vol.UNDEFINED
        select_schema = vol.Schema(
            {vol.Required("select_vacuum", default=default): SelectSelector(
                SelectSelectorConfig(
                    options=options,
                    custom_value=False,
                    sort=True,
                    mode=SelectSelectorMode.LIST,
                ))}
        )

        return self.async_show_form(
            step_id="select_vacuum", data_schema=select_schema, errors=errors
        )

    async def async_step_confirm_data(
            self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        errors: dict[str, str] = {}
        vacuum = self._cloud_vacuum
        assert vacuum is not None and self._client is not None  # chosen after a login
        if not vacuum.mac:
            # The MAC tells vacuums apart (unique id, stored session); without it no entry can work.
            return self.async_abort(reason="vacuum_without_mac")
        mac = vacuum.mac
        if user_input is not None:
            host = user_input[CONF_HOST]
            token = valid_token(user_input.get(CONF_TOKEN))
            used_map_api = user_input[CONF_USED_MAP_API]

            if token is None:
                errors[CONF_TOKEN] = "invalid_token"
            elif not await self._validate_vacuum(host, token, VacuumApi(used_map_api)):
                errors["base"] = "invalid_vacuum"
            else:
                unique_id = format_mac(mac)

                await self.async_set_unique_id(unique_id, raise_on_progress=False)
                self._abort_if_unique_id_configured()
                # Entries imported from YAML have no unique_id; adopt the one with the same host. A vacuum
                # that answered only through the cloud did not prove it is the one at that host: then the
                # entry must also name this vacuum (its device id, or its token when it has none).
                existing_entry = next(
                    filter(
                        lambda entry: entry.unique_id is None
                        and entry.data.get(CONF_HOST) == host
                        and (self._answered_on_lan or _names_vacuum(entry.data, vacuum)),
                        self._async_current_entries(include_ignore=False),
                    ),
                    None,
                )
                self._client.server = vacuum.server
                try:
                    await save_connector_config(self.hass, mac, self._client.to_config())
                except Exception:  # without the session the entry could not log in
                    _LOGGER.exception("Could not save the Xiaomi Cloud session")
                    errors["base"] = "session_not_saved"
                else:
                    data = {
                        CONF_HOST: host,
                        CONF_TOKEN: token,
                        CONF_DEVICE_ID: vacuum.device_id,
                        CONF_MODEL: vacuum.model,
                        CONF_MAC: format_mac(mac),
                        CONF_NAME: vacuum.name,
                        CONF_USERNAME: self._username,
                        CONF_PASSWORD: self._password,
                        CONF_SERVER: vacuum.server,
                        CONF_USED_MAP_API: used_map_api,
                    }
                    if existing_entry:
                        return self.async_update_reload_and_abort(
                            existing_entry,
                            unique_id=self._unique_id_for(existing_entry, unique_id),
                            data={**existing_entry.data, **data},
                        )
                    return self.async_create_entry(title=vacuum.name, data=data, options=default_options())

        detected_api = VacuumApi.detect(vacuum.model)
        confirm_data_schema = vol.Schema({
            vol.Required(CONF_HOST, default=vacuum.local_ip): str,
            vol.Required(CONF_TOKEN, default=vacuum.token): str,
            vol.Required(CONF_USED_MAP_API, default=detected_api): map_format_selector(detected_api),
        })

        return self.async_show_form(
            step_id="confirm_data", data_schema=confirm_data_schema, errors=errors, last_step=True
        )

    async def _validate_vacuum(self: Self, host: str, token: str, used_map_api: VacuumApi) -> bool:
        self._answered_on_lan = True
        if used_map_api != VacuumApi.ROBOROCK:
            return True
        try:
            return await roborock_answers(host, token)
        except VacuumUnreachableException as err:
            if self._client is None or self._cloud_vacuum is None:
                _LOGGER.warning("Could not validate the Roborock vacuum (%s)", type(err).__name__)
                return False
            _LOGGER.debug("The Roborock did not answer on the local network (%s), asking Xiaomi Cloud", err.error_type)
        except Exception as err:
            # Log only the kind of failure: an unexpected error may name the vacuum's address. A refused
            # token is the vacuum answering: the cloud can't fix that.
            _LOGGER.warning("Could not validate the Roborock vacuum (%s)", type(err).__name__)
            return False
        # A vacuum on another network or VLAN: its map name and status come through the cloud then.
        self._answered_on_lan = False
        try:
            if await roborock_answers_through_cloud(self._client, self._cloud_vacuum.server, self._cloud_vacuum.device_id):
                return True
        except Exception as err:  # reported as the form error
            _LOGGER.debug("Xiaomi Cloud did not reach the Roborock either (%s)", type(err).__name__)
            return False
        _LOGGER.warning("The Roborock answers neither on the local network nor through Xiaomi Cloud")
        return False

    def _unique_id_for(self: Self, entry: XiaomiCloudMapExtractorConfigEntry, unique_id: str) -> str | None:
        """Give an entry without unique_id (YAML import) the vacuum's MAC, unless another entry already uses it."""
        if entry.unique_id is not None:
            return entry.unique_id
        taken = any(
            other.unique_id == unique_id and other.entry_id != entry.entry_id
            for other in self._async_current_entries(include_ignore=True)
        )
        return None if taken else unique_id

