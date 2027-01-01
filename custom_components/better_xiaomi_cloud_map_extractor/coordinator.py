import logging
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, Self

from aiohttp import ClientError
from homeassistant.config_entries import ConfigEntry, ConfigEntryState
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed, HomeAssistantError
from homeassistant.helpers import issue_registry as ir
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from .connector import XiaomiCloudMapExtractorConnector
from .connector.model import (
    XiaomiCloudMapExtractorConnectorStatus,
    XiaomiCloudMapExtractorData,
)
from .connector.utils.exceptions import (
    XiaomiCloudMapExtractorException,
    FailedLoginException,
    TwoFactorAuthRequiredException,
    InvalidDeviceTokenException,
    InvalidCredentialsException,
    CaptchaRequiredException,
    CloudRefusedException,
    DeviceNotFoundException,
    FailedConnectionException,
    FailedMapDownloadException,
    FailedMapParseException,
    MapNotUploadedException,
    MapSavingDisabledException,
    EncryptedMapUnsupportedException,
    RetryLaterException,
    SessionRefusedException,
    UserActionRequiredException,
    VacuumUnreachableException,
)
from .const import DOMAIN, DEFAULT_UPDATE_INTERVAL
from .issues import MAP_NOT_UPLOADED, async_check_map_format, async_report_update, entry_issue_id
from .migration import async_map_shown, async_vacuum_listed

_LOGGER = logging.getLogger(__name__)


@dataclass(frozen=True)
class AuthIssue:
    """Why the background update needs the user; the reauth flow reads it to explain what happened."""
    reason: str
    verification_url: str | None = None


def auth_issue_for(err: XiaomiCloudMapExtractorException) -> AuthIssue:
    if isinstance(err, UserActionRequiredException):
        return AuthIssue(err.reason, err.verification_url)
    if isinstance(err, CaptchaRequiredException):
        return AuthIssue("captcha_required")
    if isinstance(err, TwoFactorAuthRequiredException):
        return AuthIssue("verification_required", err.url)
    if isinstance(err, InvalidCredentialsException):
        return AuthIssue("invalid_credentials")
    if isinstance(err, (DeviceNotFoundException, InvalidDeviceTokenException)):
        return AuthIssue("device_not_found")
    if isinstance(err, SessionRefusedException):
        return AuthIssue("session_refused")
    return AuthIssue("session_expired")


def update_failure_key(err: Exception) -> str:
    """Why a map update failed, as a translated message (`exceptions` in translations/en.json)."""
    if isinstance(err, CloudRefusedException) or (
        isinstance(err, RetryLaterException) and err.cause == "cloud_refused"
    ):
        return "cloud_refused"
    if isinstance(err, RetryLaterException):
        return "login_retry_later"
    if isinstance(err, DeviceNotFoundException):
        return "vacuum_not_in_region"
    if isinstance(err, InvalidDeviceTokenException):
        return "vacuum_token_refused"
    if isinstance(err, (FailedConnectionException, ClientError, TimeoutError)):
        return "cloud_unavailable"
    if isinstance(err, MapNotUploadedException):
        return "map_not_uploaded"
    if isinstance(err, FailedMapDownloadException):
        return "map_download_failed"
    if isinstance(err, MapSavingDisabledException):
        return "map_saving_disabled"
    if isinstance(err, EncryptedMapUnsupportedException):
        return "map_encrypted"
    if isinstance(err, FailedMapParseException):
        return "map_parse_failed"
    if isinstance(err, VacuumUnreachableException):
        return "vacuum_unreachable"
    return "unexpected_error"


_STATUS_FAILURE_KEYS: dict[XiaomiCloudMapExtractorConnectorStatus, str] = {
    XiaomiCloudMapExtractorConnectorStatus.FAILED_MAP_DOWNLOAD: "map_download_failed",
    XiaomiCloudMapExtractorConnectorStatus.FAILED_MAP_PARSING: "map_parse_failed",
    XiaomiCloudMapExtractorConnectorStatus.MAP_SAVING_DISABLED: "map_saving_disabled",
    XiaomiCloudMapExtractorConnectorStatus.MAP_ENCRYPTED: "map_encrypted",
    XiaomiCloudMapExtractorConnectorStatus.CLOUD_UNAVAILABLE: "cloud_unavailable",
    XiaomiCloudMapExtractorConnectorStatus.INVALID_TOKEN: "vacuum_token_refused",
    XiaomiCloudMapExtractorConnectorStatus.UNSUPPORTED_MODEL: "unsupported_model",
}


def status_failure_key(data: XiaomiCloudMapExtractorData) -> str | None:
    """Why the map shown is not current, as a translated message; None when it is."""
    if data.status is XiaomiCloudMapExtractorConnectorStatus.FAILED_MAP_DOWNLOAD:
        if data.lan_reachable is False:
            # A Roborock names its map only on the LAN (the LAN repair has the fix, issues.py).
            return "vacuum_unreachable"
        if data.map_not_uploaded:
            return "map_not_uploaded"
    return _STATUS_FAILURE_KEYS.get(data.status)


class XiaomiCloudMapExtractorDataUpdateCoordinator(DataUpdateCoordinator[XiaomiCloudMapExtractorData]):

    def __init__(
            self: Self,
            hass: HomeAssistant,
            connector: XiaomiCloudMapExtractorConnector,
            config_entry: ConfigEntry | None = None,
            connector_settings: Mapping[str, Any] | None = None,
    ) -> None:
        """`connector_settings`: the entry's data the connector was made from; the current data if not given."""
        self.connector = connector
        self.auth_issue: AuthIssue | None = None
        if connector_settings is None and config_entry is not None:
            connector_settings = config_entry.data
        self._connector_settings = connector_settings
        # always_update=False: an update that brings the same map and status writes no state.
        super().__init__(
            hass,
            _LOGGER,
            config_entry=config_entry,
            name=f"{DOMAIN} {config_entry.title}" if config_entry is not None else DOMAIN,
            update_interval=DEFAULT_UPDATE_INTERVAL,
            update_method=self.update_data,
            always_update=False,
        )

    def _entry_with_connector_settings(self: Self) -> ConfigEntry | None:
        """The entry, unless its data changed since the connector was made: what the connector learned is then
        about the settings before."""
        entry = self.config_entry
        return entry if entry is not None and entry.data == self._connector_settings else None

    def _entry_to_report(self: Self) -> ConfigEntry | None:
        """`_entry_with_connector_settings`, while the entry is set up with this coordinator. A running "Force
        map update" outlives a reload and the entry's removal: its result is then not the entry's any more."""
        entry = self._entry_with_connector_settings()
        if entry is None or entry.state not in (ConfigEntryState.SETUP_IN_PROGRESS, ConfigEntryState.LOADED):
            return None
        # Home Assistant drops `runtime_data` when the entry unloads; the next setup stores its own.
        runtime_data = getattr(entry, "runtime_data", None)
        return entry if runtime_data is not None and runtime_data.coordinator is self else None

    async def update_data(self: Self) -> XiaomiCloudMapExtractorData:
        try:
            data = await self.connector.get_data()
        except (
                FailedLoginException,
                InvalidCredentialsException,
                TwoFactorAuthRequiredException,
                CaptchaRequiredException,
        ) as err:
            self.auth_issue = auth_issue_for(err)
            _LOGGER.debug("Triggering reauth flow (%s)...", self.auth_issue.reason)
            if self.config_entry is not None and self._entry_to_report() is None:
                # The settings that could not log in are not the entry's any more: there is no login to ask for.
                raise UpdateFailed(str(err), translation_domain=DOMAIN, translation_key="map_download_failed") from err
            raise ConfigEntryAuthFailed(
                str(err), translation_domain=DOMAIN, translation_key=self.auth_issue.reason
            ) from err
        except Exception as err:  # every failure gets a translated message
            if (entry := self._entry_to_report()) is not None:
                async_report_update(
                    self.hass,
                    entry,
                    err,
                    skipped_lan_reachable=self.connector.skipped_lan_reachable,
                    cloud_map_answered=self.connector.cloud_map_answered,
                )
            key = update_failure_key(err)
            if key == "unexpected_error" and not self.connector.replayed_failure:
                _LOGGER.error("Unexpected error while updating the map", exc_info=err)
            # Only the integration's own messages are known to be redacted: python-miio's name the
            # vacuum's address, and Home Assistant logs this message with every failed update.
            message = (str(err) if isinstance(err, XiaomiCloudMapExtractorException) else "") or key
            raise UpdateFailed(
                message,
                translation_domain=DOMAIN,
                translation_key=key,
                # Home Assistant waits this long before the next update instead of the update interval.
                retry_after=err.retry_after if isinstance(err, RetryLaterException) else self.connector.retry_after(),
            ) from err
        finally:
            if (entry := self._entry_with_connector_settings()) is not None:
                async_vacuum_listed(self.hass, entry, self.connector.listed_vacuum)
        if self._entry_to_report() is None:
            return data
        self.auth_issue = None
        if self.config_entry is not None:
            async_check_map_format(self.hass, self.config_entry, data.status)
            async_report_update(self.hass, self.config_entry, data)
        if data.shows_map and (entry := self._entry_with_connector_settings()) is not None:
            async_map_shown(self.hass, entry, self.connector.map_source)
        return data

    async def force_update_data(self) -> None:
        self.connector.force_refresh()
        await self.async_refresh()
        if not self.last_update_success:
            err = self.last_exception
            if (
                isinstance(err, HomeAssistantError)
                and err.translation_domain == DOMAIN
                and err.translation_key
            ):
                raise HomeAssistantError(
                    translation_domain=DOMAIN,
                    translation_key=err.translation_key,
                    translation_placeholders=err.translation_placeholders,
                ) from err
            detail = str(err) if err is not None else ""
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="force_update_failed",
                translation_placeholders={"error": detail or "unknown error"},
            ) from err
        if self.data is not None and (status_key := status_failure_key(self.data)):
            if (
                status_key == "map_not_uploaded"
                and self.config_entry is not None
                and ir.async_get(self.hass).async_get_issue(
                    DOMAIN, entry_issue_id(MAP_NOT_UPLOADED, self.config_entry.entry_id)
                )
            ):
                status_key = "map_not_uploaded_ongoing"  # the repair says what to check and try
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key=status_key,
            )

    async def set_auto_updating(self, updating: bool) -> None:
        self.connector.set_auto_updating(updating)

    def is_auto_updating(self) -> bool:
        return self.connector.is_auto_updating()
