"""One private snapshot of the displayed entities, independent of the cloud session."""

from __future__ import annotations

import asyncio
import base64
import hashlib
import json
from datetime import datetime
from pathlib import Path

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_DEVICE_ID, CONF_MAC, CONF_MODEL
from homeassistant.core import HomeAssistant
from homeassistant.helpers import issue_registry as ir
from homeassistant.util.file import write_utf8_file_atomic

from .connector.health import HealthRecorder
from .connector.model import XiaomiCloudMapExtractorData as Data
from .connector.vacuums.base.model import VacuumApi
from .const import CONF_KEEP_MAP, CONF_MAP_UPDATES, CONF_USED_MAP_API, DOMAIN
from .issues import entry_issue_id

# Bound the whole encoded file, including large paths and room lists.
_MAX_SIZE = 32 * 1024 * 1024


def enabled(entry: ConfigEntry) -> bool:
    return entry.options.get(CONF_MAP_UPDATES, {}).get(CONF_KEEP_MAP) is True


def snapshot_path(hass: HomeAssistant, entry: ConfigEntry) -> Path:
    return Path(hass.config.path(".storage", f"{DOMAIN}.paused.{entry.entry_id}"))


def _write(path: Path, identity: str, data: Data) -> None:
    # Project through the actual entity descriptions. Never persist raw cloud data,
    # credentials, parser objects or the vendor's additional parameters.
    from .binary_sensor import SENSOR_TYPES as binary
    from .sensor import SENSOR_TYPES as sensors

    model = data.map_data
    assert model and data.map_image and data.last_successful_update_timestamp and data.last_real_update_timestamp
    readings = {desc.key: (desc.value_fn(model), list(desc.attributes_fn(model).items())) for desc in sensors}
    for description in binary:
        readings[description.key] = (description.value_fn(model), [])
    # Pairs keep integer room ids intact through JSON.
    body = json.dumps(
        {
            "version": 1,
            "identity": identity,
            "image": base64.b64encode(data.map_image).decode("ascii"),
            "calibration": model.calibration(),
            "sensors": readings,
            "updated": data.last_successful_update_timestamp.isoformat(),
            "changed": data.last_real_update_timestamp.isoformat(),
        },
        allow_nan=False,
    ).encode()
    if len(body) + 32 > _MAX_SIZE:
        raise ValueError("Map too large")
    path.parent.mkdir(exist_ok=True)
    write_utf8_file_atomic(str(path), hashlib.sha256(body).digest() + body, private=True, mode="wb")


def _read(path: Path, identity: str) -> Data:
    from .binary_sensor import SENSOR_TYPES as binary
    from .sensor import SENSOR_TYPES as sensors

    with path.open("rb") as stream:
        checksum = stream.read(32)
        body = stream.read(_MAX_SIZE)
    if len(body) + 32 > _MAX_SIZE or hashlib.sha256(body).digest() != checksum:
        raise ValueError("Damaged map")
    saved = json.loads(body)
    if saved["version"] != 1 or saved["identity"] != identity:
        raise ValueError("Incompatible map")
    image = base64.b64decode(saved["image"], validate=True)
    updated = datetime.fromisoformat(saved["updated"])
    changed = datetime.fromisoformat(saved["changed"])
    if not image.startswith(b"\x89PNG\r\n\x1a\n") or not updated.tzinfo or not changed.tzinfo:
        raise ValueError("Invalid map")
    readings = {}
    for desc in (*sensors, *binary):
        value, pairs = saved["sensors"][desc.key]
        readings[desc.key] = (value, dict(pairs))
    return Data(
        map_image=image,
        saved_sensors=readings,
        saved_calibration=saved["calibration"],
        last_update_timestamp=updated,
        last_successful_update_timestamp=updated,
        last_real_update_timestamp=changed,
    )


class PausedMap:
    """Serialize writes, resume and unload so a late download cannot undo deletion."""

    def __init__(self, hass: HomeAssistant, entry: ConfigEntry, health: HealthRecorder) -> None:
        self.hass = hass
        self.entry = entry
        self.health = health
        self.path = snapshot_path(hass, entry)
        self.lock = asyncio.Lock()
        self.closed = False
        self.issue = entry_issue_id("paused_map", entry.entry_id)
        model = entry.data[CONF_MODEL]
        api = VacuumApi.configured(entry.data[CONF_USED_MAP_API], model)
        self.identity = hashlib.sha256(
            json.dumps([entry.entry_id, entry.data[CONF_DEVICE_ID], entry.data[CONF_MAC], model, str(api)]).encode()
        ).hexdigest()

    def _failed(self, reason: str) -> None:
        self.health.record("paused_map", "degraded", reason)
        ir.async_create_issue(
            self.hass,
            DOMAIN,
            self.issue,
            is_fixable=False,
            severity=ir.IssueSeverity.WARNING,
            translation_key="paused_map",
            translation_placeholders={"name": self.entry.title},
        )

    async def restore(self) -> Data:
        try:
            data = await self.hass.async_add_executor_job(_read, self.path, self.identity)
        except FileNotFoundError:
            self._failed("missing")
        except Exception:
            await self.remove()
            self._failed("unreadable")
        else:
            self.health.record("paused_map", "ok", "restored")
            ir.async_delete_issue(self.hass, DOMAIN, self.issue)
            return data
        return Data()

    async def save(self, data: Data) -> None:
        if not data.map_data or not data.map_image or not data.last_successful_update_timestamp:
            return
        async with self.lock:
            if self.closed:
                return
            try:
                await self.hass.async_add_executor_job(_write, self.path, self.identity, data)
            except Exception:
                self._failed("write_failed")
            else:
                ir.async_delete_issue(self.hass, DOMAIN, self.issue)

    async def remove(self) -> None:
        async with self.lock:
            try:
                await self.hass.async_add_executor_job(self.path.unlink, True)
            except OSError:
                self._failed("remove_failed")
            else:
                ir.async_delete_issue(self.hass, DOMAIN, self.issue)

    async def close(self) -> None:
        async with self.lock:
            self.closed = True
