"""Reconfigure: the vacuum's own settings (IP address, token, map format), without a cloud login.

Values Xiaomi Cloud lists are offered by the repairs (repairs.py); here the user types them. The
Roborock local check never blocks saving: a vacuum Home Assistant can't reach on purpose (another
network or VLAN) can still be saved, and the `vacuum_unreachable` repair follows up if it stays silent.
"""
from __future__ import annotations

from typing import Any

import voluptuous as vol
from homeassistant.config_entries import ConfigFlowResult
from homeassistant.const import CONF_HOST, CONF_MODEL, CONF_TOKEN
from homeassistant.helpers import issue_registry as ir
from homeassistant.helpers.selector import (
    SelectOptionDict,
    SelectSelector,
    SelectSelectorConfig,
    SelectSelectorMode,
)

from .base import FlowBase
from .errors import valid_token
from ..connector.vacuums.base.model import VacuumApi
from ..const import CONF_USED_MAP_API, DOMAIN
from ..issues import LAN_FAILURES, MAP_FORMAT_UPGRADE, WRONG_MAP_FORMAT, async_clear_entry_state, vacuum_name


class ReconfigureSteps(FlowBase):

    async def async_step_reconfigure(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        entry = self._get_reconfigure_entry()
        errors: dict[str, str] = {}
        if user_input is not None:
            host = user_input[CONF_HOST].strip()
            token = valid_token(user_input[CONF_TOKEN])
            used_map_api = VacuumApi(user_input[CONF_USED_MAP_API])
            self._reconfigure_values = {CONF_HOST: host, CONF_TOKEN: user_input[CONF_TOKEN], CONF_USED_MAP_API: used_map_api.value}
            if token is None:
                errors[CONF_TOKEN] = "invalid_token"
            else:
                self._reconfigure_values[CONF_TOKEN] = token
                if used_map_api is VacuumApi.ROBOROCK and not await self._validate_vacuum(host, token, used_map_api):
                    return await self.async_step_reconfigure_unreachable()
                return self._save_reconfigure()

        data = entry.data
        detected = VacuumApi.detect(data.get(CONF_MODEL) or "")
        stored = data.get(CONF_USED_MAP_API)
        stored_api = VacuumApi.known(stored) if stored else None
        placeholders = {"name": vacuum_name(entry), "map_format": str(stored)}
        if stored and stored_api is None and not errors:
            errors["base"] = "unknown_map_format"  # a warning: nothing changes until the form is submitted
        values = self._reconfigure_values or {}
        api_options = [
            SelectOptionDict(value=api, label=api.title() + (" *" if api == detected else "")) for api in VacuumApi
        ]
        default_api = values.get(CONF_USED_MAP_API) or stored_api or detected
        schema = vol.Schema({
            vol.Required(CONF_HOST, default=values.get(CONF_HOST, data.get(CONF_HOST)) or vol.UNDEFINED): str,
            vol.Required(CONF_TOKEN, default=values.get(CONF_TOKEN, data.get(CONF_TOKEN)) or vol.UNDEFINED): str,
            vol.Required(CONF_USED_MAP_API, default=default_api or vol.UNDEFINED): SelectSelector(
                SelectSelectorConfig(options=api_options, custom_value=False, sort=False, mode=SelectSelectorMode.LIST)
            ),
        })
        return self.async_show_form(
            step_id="reconfigure", data_schema=schema, errors=errors, description_placeholders=placeholders
        )

    async def async_step_reconfigure_unreachable(
            self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """The Roborock didn't answer at the new address: save anyway or change the values."""
        assert self._reconfigure_values is not None  # set by the reconfigure form
        return self.async_show_menu(
            step_id="reconfigure_unreachable",
            menu_options=["reconfigure_save", "reconfigure"],
            description_placeholders={
                "name": vacuum_name(self._get_reconfigure_entry()),
                "host": self._reconfigure_values[CONF_HOST],
            },
        )

    async def async_step_reconfigure_save(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        return self._save_reconfigure()

    def _save_reconfigure(self) -> ConfigFlowResult:
        entry = self._get_reconfigure_entry()
        assert self._reconfigure_values is not None  # set by the reconfigure form
        # Failures counted with the old values say nothing about the new ones: count again from zero.
        async_clear_entry_state(self.hass, entry.entry_id)
        for key in (*LAN_FAILURES, WRONG_MAP_FORMAT, MAP_FORMAT_UPGRADE):
            ir.async_delete_issue(self.hass, DOMAIN, f"{key}_{entry.entry_id}")
        return self.async_update_reload_and_abort(entry, data_updates=self._reconfigure_values)
