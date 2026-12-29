"""Importing a vacuum from the original integration (its config entry or its YAML camera)."""
from __future__ import annotations

import asyncio
from collections.abc import Mapping
from typing import Any, Self

import voluptuous as vol
from aiohttp import ClientSession
from homeassistant.config_entries import SOURCE_INTEGRATION_DISCOVERY, ConfigFlowResult
from homeassistant.const import CONF_HOST, CONF_MAC
from homeassistant.core import callback
from homeassistant.helpers.aiohttp_client import async_create_clientsession
from homeassistant.helpers.device_registry import format_mac
from homeassistant.helpers.discovery_flow import DiscoveryKey
from homeassistant.helpers.selector import (
    SelectOptionDict,
    SelectSelector,
    SelectSelectorConfig,
    SelectSelectorMode,
)

from .base import FlowBase
from ..const import DOMAIN, NAME, ORIGINAL_NAME
from ..store import PENDING_SESSIONS, SessionData
from ..legacy import create_config_entry_data_from_yaml
from ..migration import (
    async_read_original_session,
    async_disable_original,
    importable_original_entries,
    original_label,
    unique_id_taken,
    unknown_map_format,
    vacuum_mac,
)


class OriginalImportSteps(FlowBase):
    _import_closed = False
    _pending_key: tuple[str, str] | None = None

    @callback
    def async_remove(self) -> None:
        """Discard the handoff if setup never took it."""
        self._import_closed = True
        self._discard_pending_session()
        super().async_remove()

    def _discard_pending_session(self) -> None:
        sessions = self.hass.data.get(PENDING_SESSIONS, {})
        if self._pending_key and (pending := sessions.get(self._pending_key)) and pending[0] == self.flow_id:
            del sessions[self._pending_key]

    def _handoff_session(self, mac: str, session: SessionData, original_id: str | None = None) -> None:
        self._pending_key = (self.context["source"], format_mac(mac))
        self.hass.data.setdefault(PENDING_SESSIONS, {})[self._pending_key] = (self.flow_id, session, original_id)

    async def async_step_import(
            self, import_info: Mapping[str, Any]
    ) -> ConfigFlowResult:
        """Import an entry."""

        def session_creator() -> ClientSession:
            return async_create_clientsession(self.hass)

        # Checked before logging in: Home Assistant runs this for every YAML camera at each start.
        self._async_abort_entries_match({CONF_HOST: import_info[CONF_HOST]})
        data, options, session = await create_config_entry_data_from_yaml(import_info, session_creator)
        if self._import_closed:
            return self.async_abort(reason="already_configured")
        if (mac := data.get(CONF_MAC)) is not None and any(
            vacuum_mac(entry) == format_mac(mac) for entry in self._async_current_entries(include_ignore=False)
        ):
            return self.async_abort(reason="already_configured")
        if mac is not None and not unique_id_taken(self.hass, format_mac(mac)):
            await self.async_set_unique_id(format_mac(mac), raise_on_progress=False)
        if mac is not None and session is not None:
            # Awaiting a store write here lets another YAML camera pass the duplicate check.
            self._handoff_session(mac, session)
            # HA 2026.9 skips async_remove when entry creation raises. Each YAML import runs in its own task.
            if task := asyncio.current_task():
                task.add_done_callback(lambda _: self._discard_pending_session())
        return self.async_create_entry(
            title=NAME,
            data=data,
            options=options,
        )

    async def async_step_import_original(
            self: Self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Pick a vacuum set up in the original Xiaomi Cloud Map Extractor and import it."""
        originals = importable_original_entries(self.hass)
        if not originals:
            return self.async_abort(reason="no_original_entries")
        errors: dict[str, str] = {}
        if user_input is not None:
            self._original = next((e for e in originals if e.entry_id == user_input["original_entry"]), None)
            if self._original is not None:
                if (map_format := unknown_map_format(self._original)) is not None:
                    return self.async_abort(
                        reason="original_unknown_map_format",
                        description_placeholders={
                            "name": original_label(self._original),
                            "map_format": map_format,
                            "original_name": ORIGINAL_NAME,
                        },
                    )
                return await self._async_import_original()
        schema = vol.Schema({
            vol.Required("original_entry", default=originals[0].entry_id): SelectSelector(
                SelectSelectorConfig(
                    options=[SelectOptionDict(value=e.entry_id, label=original_label(e)) for e in originals],
                    mode=SelectSelectorMode.LIST,
                ))
        })
        return self.async_show_form(
            step_id="import_original",
            data_schema=schema,
            errors=errors,
            description_placeholders={"original_name": ORIGINAL_NAME},
        )

    async def async_step_integration_discovery(
            self: Self, discovery_info: Mapping[str, Any]
    ) -> ConfigFlowResult:
        """A vacuum is still set up in the original integration (started by async_setup)."""
        original = self.hass.config_entries.async_get_entry(discovery_info["entry_id"])
        if (
            original is None
            or original not in importable_original_entries(self.hass)
            or unknown_map_format(original) is not None
        ):
            return self.async_abort(reason="no_original_entries")
        await self.async_set_unique_id(vacuum_mac(original))
        self._abort_if_unique_id_configured()
        self._original = original
        self.context["title_placeholders"] = {"name": original_label(original)}
        return await self.async_step_import_original_confirm()

    async def async_step_import_original_confirm(
            self: Self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        if user_input is not None:
            return await self._async_import_original()
        assert self._original is not None  # chosen before this step
        return self.async_show_form(
            step_id="import_original_confirm",
            description_placeholders={"name": original_label(self._original), "original_name": ORIGINAL_NAME},
        )

    async def _async_import_original(self: Self) -> ConfigFlowResult:
        """Copy the original entry and its cloud session, and disable the original entry.

        The user confirmed this step, which says the original entry will be disabled. The device and
        entities move over when the new entry sets up (`migration.async_adopt_original_entities`).
        """
        original = self._original
        if original not in importable_original_entries(self.hass):
            return self.async_abort(reason="already_configured")
        # Entries the original imported from YAML have no unique id; the copy gets the MAC. Without
        # a MAC (the YAML import's cloud lookup failed), setup asks to log in, which fills it in.
        await self.async_set_unique_id(vacuum_mac(original), raise_on_progress=False)
        self._abort_if_unique_id_configured()
        mac = vacuum_mac(original)
        if mac and format_mac(original.data.get(CONF_MAC) or mac) == format_mac(mac):
            before = original.data
            session = await async_read_original_session(self.hass, mac)
            if self._import_closed or original.data != before or original not in importable_original_entries(self.hass):
                return self.async_abort(reason="already_configured")
            if session is not None:
                # HA persists discovery provenance together with the replacement, before setup runs.
                self.context["discovery_key"] = DiscoveryKey(
                    domain=DOMAIN, key=(original.entry_id, original.modified_at.isoformat()), version=1
                )
                self._handoff_session(mac, session, original.entry_id)
        if self._pending_key is None:
            await async_disable_original(self.hass, original)
        self._async_close_discovered(original.entry_id)
        return self.async_create_entry(title=original.title, data=dict(original.data), options=dict(original.options))

    def _async_close_discovered(self: Self, original_entry_id: str) -> None:
        """Take the imported vacuum off "Discovered" when it was imported from the menu.

        Home Assistant closes the other flows of a unique id, but an original without a MAC has none.
        """
        for flow in self.hass.config_entries.flow.async_progress_by_init_data_type(
            dict, lambda data: data.get("entry_id") == original_entry_id
        ):
            if (
                flow["handler"] == DOMAIN
                and flow["context"].get("source") == SOURCE_INTEGRATION_DISCOVERY
                and flow["flow_id"] != self.flow_id
            ):
                self.hass.config_entries.flow.async_abort(flow["flow_id"])
