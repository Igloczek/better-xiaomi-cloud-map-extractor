from __future__ import annotations

import importlib.metadata
from typing import Any

from homeassistant.components.diagnostics import async_redact_data
from homeassistant.const import (
    CONF_DEVICE_ID,
    CONF_HOST,
    CONF_MAC,
    CONF_MODEL,
    CONF_NAME,
    CONF_PASSWORD,
    CONF_TOKEN,
    CONF_USERNAME,
    __version__ as HA_VERSION,
)
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import issue_registry as ir
from homeassistant.loader import async_get_integration

from .connector.health import HealthRecorder
from .connector.utils.exceptions import redact_device_id
from .connector.vacuums.base.model import VacuumApi
from .const import CONF_SERVER, CONF_USED_MAP_API, DOMAIN
from .issues import DATA_FAILURES
from .types import XiaomiCloudMapExtractorConfigEntry

# Diagnostics get attached to public issues (upstream #778): no credentials, device token, host,
# MAC, device id, map decryption key, two-factor link or signed map URL. The Xiaomi session
# (`store.py`) is never included.
TO_REDACT_ENTRY = {
    CONF_DEVICE_ID,
    CONF_HOST,
    CONF_MAC,
    CONF_NAME,
    CONF_PASSWORD,
    CONF_TOKEN,
    CONF_USERNAME,
    "title",
    "unique_id",
}
TO_REDACT_DEVICE = {"enc_key", "last_used_url", "two_factor_url"}
# Defense-in-depth redaction for `health` (excludes CONF_NAME so timing keys are never masked).
TO_REDACT_HEALTH = (TO_REDACT_ENTRY - {CONF_NAME}) | TO_REDACT_DEVICE | {
    "cUserId",
    "passToken",
    "psecurity",
    "serviceToken",
    "ssecurity",
    "userId",
    "wifi_sn",
}

_PARSER_PACKAGES: dict[VacuumApi, str] = {
    VacuumApi.ROBOROCK: "vacuum-map-parser-roborock",
    VacuumApi.VIOMI: "vacuum-map-parser-viomi",
    VacuumApi.ROIDMI: "vacuum-map-parser-roidmi",
    VacuumApi.DREAME: "vacuum-map-parser-dreame",
    VacuumApi.IJAI: "vacuum-map-parser-ijai",
    VacuumApi.XIAOMI: "vacuum-map-parser-xiaomi",
}
# Formats parsed by this integration's own code: their parser version is the integration's.
_IN_TREE_PARSERS: dict[VacuumApi, str] = {
    VacuumApi.XTL: "in-tree:map_parser_xtl",
}
_PARSER_VERSION_CACHE: dict[str, str | None] = {}


# Base64 map bytes and image: a chance match of the device id's digits must not corrupt them.
_BINARY_KEYS = {"map_data_raw", "map_image"}


def _without_device_id(value: Any, device_id: Any) -> Any:
    """`value` with the Xiaomi device id taken out of every string, e.g. Roborock's map name
    (`robomap%2F<did>%2F4`); the `device_id` key itself is already redacted."""
    if isinstance(value, str):
        return redact_device_id(value, device_id)
    if isinstance(value, dict):
        return {
            key: item if key in _BINARY_KEYS else _without_device_id(item, device_id) for key, item in value.items()
        }
    if isinstance(value, list | tuple):
        return [_without_device_id(item, device_id) for item in value]
    return value


def _read_package_version(package_name: str) -> str | None:
    try:
        return importlib.metadata.version(package_name)
    except importlib.metadata.PackageNotFoundError:
        return None


async def _async_parser_version(hass: HomeAssistant, package_name: str | None) -> str | None:
    if package_name is None:
        return None
    if package_name not in _PARSER_VERSION_CACHE:
        _PARSER_VERSION_CACHE[package_name] = await hass.async_add_executor_job(_read_package_version, package_name)
    return _PARSER_VERSION_CACHE[package_name]


async def _async_integration_version(hass: HomeAssistant) -> str | None:
    try:
        integration = await async_get_integration(hass, DOMAIN)
    except Exception:
        return None
    return str(integration.version) if integration.version is not None else None


def _active_repairs_for_entry(hass: HomeAssistant, entry_id: str) -> list[str]:
    """Return only translation keys of active repairs for this entry (never placeholders or ids)."""
    suffix = f"_{entry_id}"
    keys: set[str] = set()
    for issue in ir.async_get(hass).issues.values():
        if issue.domain != DOMAIN:
            continue
        data_entry_id = issue.data.get("entry_id") if isinstance(issue.data, dict) else None
        if data_entry_id == entry_id or issue.issue_id.endswith(suffix):
            if issue.translation_key:
                keys.add(issue.translation_key)
    return sorted(keys)


def _last_exception_key(err: BaseException | None) -> str | None:
    if err is None:
        return None
    if isinstance(err, HomeAssistantError) and err.translation_domain == DOMAIN and err.translation_key:
        return err.translation_key
    if isinstance(err, Exception):
        return type(err).__name__
    return None


async def async_get_config_entry_diagnostics(
    hass: HomeAssistant, entry: XiaomiCloudMapExtractorConfigEntry
) -> dict[str, Any]:
    """Return diagnostics for a config entry."""
    # Setup can fail before the coordinator exists; diagnostics matter most then.
    runtime_data = getattr(entry, "runtime_data", None)
    coordinator = runtime_data.coordinator if runtime_data is not None else None
    connector = coordinator.connector if coordinator is not None else None
    data = coordinator.data if coordinator is not None else None

    model = str(entry.data.get(CONF_MODEL) or "")
    configured_api = entry.data.get(CONF_USED_MAP_API)
    effective_api = VacuumApi.configured(configured_api, model)
    detected_api = VacuumApi.detect(model)
    parser_package = _PARSER_PACKAGES.get(effective_api)

    integration_version = await _async_integration_version(hass)
    parser_version = await _async_parser_version(hass, parser_package)
    if parser_package is None and effective_api in _IN_TREE_PARSERS:
        parser_package = _IN_TREE_PARSERS[effective_api]
        parser_version = integration_version

    health = (connector.health if connector is not None else HealthRecorder()).as_dict()
    health["context"] = {
        "integration_version": integration_version,
        "home_assistant_version": HA_VERSION,
        "model": model or None,
        "server": entry.data.get(CONF_SERVER),
        "configured_map_api": configured_api,
        "effective_map_api": str(effective_api),
        "detected_map_api": str(detected_api) if detected_api is not None else None,
        "parser_package": parser_package,
        "parser_version": parser_version,
        "status": data.status.name.lower() if data is not None else None,
        "auto_updating": bool(coordinator.is_auto_updating()) if coordinator is not None else None,
        "coordinator_last_update_success": (
            bool(coordinator.last_update_success) if coordinator is not None else None
        ),
        "coordinator_last_exception_key": (
            _last_exception_key(coordinator.last_exception) if coordinator is not None else None
        ),
        "auth_issue_reason": (
            coordinator.auth_issue.reason
            if coordinator is not None and coordinator.auth_issue is not None
            else None
        ),
        "lan_reachable": data.lan_reachable if data is not None else None,
        "active_repairs": _active_repairs_for_entry(hass, entry.entry_id),
        "failure_counters": dict(hass.data.get(DATA_FAILURES, {}).get(entry.entry_id, {})),
    }

    return _without_device_id({
        "config_entry_data": async_redact_data(entry.as_dict(), TO_REDACT_ENTRY),
        "device_data": (
            async_redact_data(data.as_dict(), TO_REDACT_DEVICE)
            if data is not None
            else None
        ),
        "health": async_redact_data(health, TO_REDACT_HEALTH),
    }, entry.data.get(CONF_DEVICE_ID))
