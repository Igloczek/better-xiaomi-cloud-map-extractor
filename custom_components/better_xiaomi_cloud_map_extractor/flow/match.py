"""Finding a configured vacuum among what Xiaomi Cloud lists; shared by reauth and the repairs."""
from __future__ import annotations

from homeassistant.helpers.device_registry import format_mac

from ..connector.xiaomi_cloud.connector import XiaomiCloudDeviceInfo


def same_value(value: object) -> object:
    """A stored or listed value as compared: a hex token typed in capitals or a host with spaces
    around it (v2 YAML) is the same as the cloud's."""
    return value.strip().lower() if isinstance(value, str) else value


def listings_of(
    vacuums: list[XiaomiCloudDeviceInfo], device_id: str | None, mac: str | None
) -> list[XiaomiCloudDeviceInfo]:
    """Every region's listing of the vacuum with this device id, else with this MAC.

    A vacuum paired again keeps its MAC but gets a new device id, so the MAC still finds it."""
    if device_id and (by_id := [v for v in vacuums if v.device_id == device_id]):
        return by_id
    if mac:
        return [v for v in vacuums if v.mac and format_mac(v.mac) == format_mac(mac)]
    return []
