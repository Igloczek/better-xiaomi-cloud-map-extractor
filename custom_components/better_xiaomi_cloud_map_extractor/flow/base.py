"""The state the config flow steps share."""
from __future__ import annotations

from asyncio import CancelledError, Task
from collections.abc import Iterator
from contextlib import contextmanager
from typing import TYPE_CHECKING, Any

from homeassistant.config_entries import ConfigEntry, ConfigEntryState, ConfigFlow, ConfigFlowResult
from homeassistant.const import CONF_MAC
from homeassistant.util.hass_dict import HassKey
from homeassistant.helpers.selector import (
    SelectOptionDict,
    SelectSelector,
    SelectSelectorConfig,
    SelectSelectorMode,
)

from ..connector.utils.exceptions import CaptchaRequiredException, TwoFactorAuthRequiredException
from ..connector.xiaomi_cloud.client import XiaomiCloudClient, XiaomiCloudDeviceInfo
from ..connector.vacuums.base.model import VacuumApi
from ..coordinator import AuthIssue
from ..issues import async_check_settings
from ..const import DOMAIN
from ..store import STAGED_LOGINS
from ..types import XiaomiCloudMapExtractorConfigEntry


_ACTIVE_LOGINS: HassKey[set[str]] = HassKey(f"{DOMAIN}_active_logins")


def map_format_selector(detected: VacuumApi) -> SelectSelector:
    """The map format choice of confirm_data and reconfigure; `*` marks the one the model suggests."""
    return SelectSelector(SelectSelectorConfig(
        options=[
            SelectOptionDict(value=api, label=api.title() + (" *" if api == detected else "")) for api in VacuumApi
        ],
        custom_value=False,
        sort=False,
        mode=SelectSelectorMode.LIST,
    ))


class FlowBase(ConfigFlow):
    """Set up once per flow; each step module reads and fills these."""

    def __init__(self) -> None:
        """Initialize."""
        self._username: str | None = None
        self._password: str | None = None
        self._cloud_vacuums: list[XiaomiCloudDeviceInfo] = []
        self._cloud_vacuum: XiaomiCloudDeviceInfo | None = None
        self._client: XiaomiCloudClient | None = None
        self._captcha_exception: CaptchaRequiredException | None = None
        self._two_factor_exception: TwoFactorAuthRequiredException | None = None
        self._wait_for_login_task: Task | None = None
        self._qr_placeholders: dict[str, str] = {}
        self._qr_error: str | None = None
        self._devices_error: str = "cannot_connect"
        self._original: ConfigEntry | None = None
        self._reauth_issue: AuthIssue | None = None
        self._reauth_cloud_values: dict[str, str] = {}
        self._preselected_vacuum: XiaomiCloudDeviceInfo | None = None
        self._reconfigure_values: dict[str, str] | None = None

    @contextmanager
    def _login_mac(self, entry: ConfigEntry | None, mac: str, updates: dict[str, Any] | None = None) -> Iterator[None]:
        """Two different vacuum locks cannot protect a single entry from competing switches."""
        if entry is None:
            yield
            return
        active = self.hass.data.setdefault(_ACTIVE_LOGINS, set())
        if entry.entry_id in active:
            raise OSError("Another login is in progress")
        active.add(entry.entry_id)
        try:
            with self._stage_first_mac(entry, mac, updates):
                yield
        finally:
            active.remove(entry.entry_id)

    @contextmanager
    def _stage_first_mac(self, entry: ConfigEntry, mac: str, updates: dict[str, Any] | None) -> Iterator[None]:
        """Let removal find a first login in progress, without committing a failed selection."""
        entries = self.hass.config_entries
        if entry.data.get(CONF_MAC) or entries.async_get_entry(entry.entry_id) is not entry:
            yield
            return
        before = entry.data
        entries.async_update_entry(entry, data={**before, CONF_MAC: mac})
        pending = self.hass.data.setdefault(STAGED_LOGINS, set())
        pending.add(entry.entry_id)
        try:
            yield
        except (Exception, CancelledError):
            if (
                entry.entry_id in pending and entries.async_get_entry(entry.entry_id) is entry
                and entry.data.get(CONF_MAC) == mac
            ):
                restored = {**entry.data, CONF_MAC: before.get(CONF_MAC)}
                if CONF_MAC not in before:
                    del restored[CONF_MAC]
                entries.async_update_entry(entry, data=restored)
            elif updates is not None and entry.entry_id not in pending and entries.async_get_entry(entry.entry_id) is entry:
                # The shielded save committed before cancellation reached this flow.
                entries.async_update_entry(entry, data={**entry.data, **updates})
                entries.async_schedule_reload(entry.entry_id)
            raise
        finally:
            pending.discard(entry.entry_id)

    def _update_and_reload(
            self, entry: ConfigEntry, unique_id: str | None, data_updates: dict[str, Any]
    ) -> ConfigFlowResult:
        """Save what a login found and set the entry up again, once.

        A loaded entry that changes reloads through its update listener (`async_update_reload_and_abort` would
        reload it a second time). Without a change nothing else would load the new session from the store.
        """
        loaded = entry.state is ConfigEntryState.LOADED  # read first: the listener may start at once
        before = (entry.unique_id, entry.data)
        result = self.async_update_and_abort(entry, unique_id=unique_id, data_updates=data_updates)
        async_check_settings(self.hass, entry)
        if not loaded or before == (entry.unique_id, entry.data):
            self.hass.config_entries.async_schedule_reload(entry.entry_id)
        return result

    if TYPE_CHECKING:
        # Steps one module calls in another; the handler in config_flow.py combines them all.
        async def async_step_auth_method_selection(
                self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult: ...

        async def async_step_devices_failed(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult: ...

        async def async_step_select_vacuum(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult: ...

        async def _after_auth(self) -> ConfigFlowResult: ...

        async def _after_reauth(self) -> ConfigFlowResult: ...

        async def _reauth_vacuum_found(self, vacuum: XiaomiCloudDeviceInfo) -> ConfigFlowResult: ...

        async def _validate_vacuum(self, host: str, token: str, used_map_api: VacuumApi) -> bool: ...

        def _unique_id_for(self, entry: XiaomiCloudMapExtractorConfigEntry, unique_id: str) -> str | None: ...
