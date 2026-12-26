from __future__ import annotations

from dataclasses import dataclass

from homeassistant.config_entries import ConfigEntry
from homeassistant.util.hass_dict import HassKey

from .connector.xiaomi_cloud.client import XiaomiCloudClientConfig
from .const import DOMAIN
from .coordinator import XiaomiCloudMapExtractorDataUpdateCoordinator


@dataclass
class XiaomiCloudMapExtractorRuntimeData:
    coordinator: XiaomiCloudMapExtractorDataUpdateCoordinator


type XiaomiCloudMapExtractorConfigEntry = ConfigEntry[XiaomiCloudMapExtractorRuntimeData]


@dataclass(repr=False)
class PendingYamlSession:
    flow_id: str
    config: XiaomiCloudClientConfig


YAML_SESSIONS: HassKey[dict[str, PendingYamlSession]] = HassKey(f"{DOMAIN}_yaml_sessions")
