import asyncio
import base64
import contextlib
import json
import logging
import re
import time
import zlib
from collections.abc import Hashable
from typing import Self, Any

from miio.miot_device import MiotDevice
from vacuum_map_parser_base.map_data import MapData
from vacuum_map_parser_xiaomi.aes_decryptor import gen_md5_key
from vacuum_map_parser_xiaomi.map_data_parser import XiaomiMapDataParser

from .base.model import VacuumConfig, VacuumApi
from .base.vacuum_base import MapDownload
from .base.lan import LAN_FAILURES
from .base.interim_file import BaseInterimFileVacuum
from .xiaomi_miot import (
    POSITION_UNKNOWN,
    Property,
    as_int,
    decode_trajectory,
    describe_map_paths,
    describe_object_name,
    layout_for,
    mostly_on_map,
    object_name,
    object_path,
    room_key_rule, ROOM_KEY_LOG,
    read_map_path,
    vacuum_position,
    with_live_data,
    with_unique_room_ids,
)
from ..utils.dict_operations import path_extractor
from ..utils.exceptions import (
    FailedMapDownloadException,
    FailedMapParseException,
    InvalidDeviceTokenException,
    MapFailedTokenRefusedException,
    VacuumRefusedCommandException,
    VacuumUnreachableException,
    XiaomiCloudMapExtractorException,
)

_LOGGER = logging.getLogger(__name__)
# The Xiaomi Home map plugin keys the map with the last 16 characters of the model
# (`Device.model.slice(-16)`): "xiaomi.vacuum.ov81gl" -> "mi.vacuum.ov81gl",
# "xiaomi.vacuum.c107" -> "aomi.vacuum.c107". AES-128 needs exactly 16 bytes.
MODEL_KEY_LENGTH = 16


class XiaomiCloudVacuum(BaseInterimFileVacuum):
    has_map_signal = True

    def __init__(self, vacuum_config: VacuumConfig) -> None:
        super().__init__(vacuum_config)
        self._token = vacuum_config.token
        self._host = vacuum_config.host

        self._miot_device = MiotDevice(self._host, self._token, timeout=2, mapping={})

        self._xiaomi_map_data_parser = XiaomiMapDataParser(
            vacuum_config.palette,
            vacuum_config.sizes,
            vacuum_config.drawables,
            vacuum_config.image_config,
            vacuum_config.texts
        )

        # Where this model keeps its status, current map and live position (xiaomi_miot.py).
        self._layout = layout_for(self.model)
        self._state: dict[Property, Any] | None = None
        # The object paths the vacuum reported, by object name (upstream #762).
        self._object_paths: dict[str, str] = {}
        # The current map properties of the last answer, for when neither the LAN nor the cloud answers.
        self._last_map_state: dict[Property, Any] = {}
        self._live_path: list[dict[str, Any]] = []
        self._live_position: dict[str, Any] | None = None
        self._logged_room_key_rules: set[str] = set()
        self._last_room_key_rule: str | None = None
        self._logged_trajectory: set[tuple[str, str]] = set()
        self._logged_map_paths: set[str] = set()
        # What the last parsed map's own `paths` held, before an unusable one was taken out.
        self._map_paths_shape: str | None = None
        # A trajectory read this update, recorded once its points were checked against the map, so
        # one update records `live_trajectory` once (#80 council).
        self._pending_trajectory: dict[str, Any] | None = None
        self._last_live_path_drawn: bool | None = None
        # Whether the last state read found the vacuum moving (a status outside `idle_at`).
        self._moving = False
        self._state_source: str = "lan"
        # Whether the vacuum refused the token when this update's download asked it for its state.
        self._token_refused = False
        self._last_encoding: str | None = None

    @property
    def _model_key(self: Self) -> str:
        return self.model[-MODEL_KEY_LENGTH:]

    async def should_update_map(self: Self) -> bool | None:
        try:
            values = await self._lan_status(self._read_lan([self._layout.status]))
        except VacuumUnreachableException as err:
            # Busy cleaning or on another network: unknown, so the map keeps following the cloud
            # (it used to stop downloading for good, upstream PR #748).
            _LOGGER.debug("The vacuum did not report its status on the local network (%s)", err.error_type)
            return None

        status_value = as_int(values.get(self._layout.status))
        if status_value is None:
            self._record_lan_run_state("degraded", "unknown_status", moving=None, status_code=None, lan_reachable=True)
            return None  # not a status: a model this integration does not know
        return self._moving_from_status(status_value, idle=status_value in self._layout.idle_at)

    async def map_signal(self: Self) -> Hashable | None:
        """The properties an app edit changes (xiaomi_miot.py `map_signal`), on the LAN only.

        Read apart from the status, so a property a model lacks or a large answer never costs the
        status. `map-obj-name` counts by its object name: its `index` may change at every upload.
        """
        properties = list(self._layout.map_signal)
        if not properties:
            return None
        try:
            values = await self._read_lan(properties)
        except LAN_FAILURES as err:
            self._record_health("map_signal", "degraded", _lan_failure_reason(err), {"error_type": err.error_type})
            _LOGGER.debug("The vacuum did not report its map signal on the local network (%s)", err.error_type)
            return None
        if all(values.get(p) is None for p in properties):
            return None
        return tuple(
            object_path(values.get(p)) if p == self._layout.map_obj_name else json.dumps(values.get(p), sort_keys=True)
            for p in properties
        )

    @staticmethod
    def vacuum_platform() -> VacuumApi:
        return VacuumApi.XIAOMI

    @property
    def map_data_parser(self) -> XiaomiMapDataParser:
        return self._xiaomi_map_data_parser

    async def _prepare_get_map(self: Self) -> None:
        self._state = await self._read_state()
        layout = self._layout
        self._object_paths = {
            path.split("/")[-1]: path
            for prop in (layout.map_obj_name, layout.trajectory_obj_name)
            if prop and (path := object_path(self._state.get(prop))) is not None
        }
        self._live_path, self._live_position = await self._read_live_data(self._state)

    def _parse_cache_extra(self: Self) -> bytes:
        # Live position and trajectory are overlaid onto the parsed map payload by with_live_data().
        return json.dumps((self._live_path, self._live_position), sort_keys=True, separators=(",", ":")).encode("utf-8")

    def _log_room_key_rule(self: Self, rule: str | None) -> None:
        # Once per rule and vacuum, counted only when the line is really written.
        if rule and rule not in self._logged_room_key_rules and _LOGGER.isEnabledFor(logging.DEBUG):
            self._logged_room_key_rules.add(rule)
            _LOGGER.debug(ROOM_KEY_LOG[rule], self.model)

    def _on_map_cache_hit(self: Self) -> None:
        self._log_room_key_rule(self._last_room_key_rule)
        # The parse cache key holds the live path, so the last parse's map check still applies.
        self._settle_trajectory(self._last_live_path_drawn)

    async def get_map_name(self: Self) -> str | None:
        state = self._state if self._state is not None else await self._read_state()
        layout = self._layout
        raw_obj = state.get(layout.map_obj_name) if layout.map_obj_name else None
        name = object_name(raw_obj) if layout.map_obj_name else None
        name_source = "map_obj_name"
        if name is None and layout.current_map_id:
            # Upstream #720: map "0" may be a deleted map on a vacuum that had several.
            current = as_int(state.get(layout.current_map_id))
            name = str(current) if current is not None else None
            name_source = "current_map_id"
        if name is None:
            name_source = "default_0"
            name = await super().get_map_name()
        detail: dict[str, Any] = {"source": self._state_source, "name_source": name_source}
        if raw_obj is not None:
            detail["shape"] = describe_object_name(raw_obj, str(self._user_id), str(self._device_id))
        if self._state_source == "lan":
            self._record_health("map_name", "ok", "ok", detail)
        else:
            self._record_health("map_name", "degraded", self._state_source, detail)
        return name

    async def _read_state(self: Self) -> dict[Property, Any]:
        """The status, current map and live data properties: the LAN first, then the cloud."""
        layout = self._layout
        properties = [p for p in (layout.status, layout.map_obj_name, layout.current_map_id,
                                  layout.trajectory_obj_name, layout.vacuum_position) if p]
        map_properties = [p for p in (layout.map_obj_name, layout.current_map_id) if p]
        self._state_source = "lan"
        self._token_refused = False
        try:
            values = await self._read_lan(properties)
        except LAN_FAILURES as lan_error:
            self._token_refused = isinstance(lan_error, InvalidDeviceTokenException)
            if not map_properties:
                return {}
            _LOGGER.debug("The vacuum did not report its state on the local network (%s, %s), asking the cloud",
                          _lan_failure_reason(lan_error), lan_error.error_type)
            try:
                values = await self._read_cloud(properties)
                self._state_source = "cloud_fallback"
            except XiaomiCloudMapExtractorException:
                raise  # an expired session is renewed by the extractor
            except Exception as cloud_error:
                if not self._last_map_state:
                    raise self._no_map_state(lan_error, {"error_type": type(cloud_error).__name__}) from None
                values = {}
            if all(values.get(p) is None for p in map_properties):
                if not self._last_map_state:
                    # Never told which map is current: fail rather than show map "0", which may be a
                    # deleted one (upstream #720).
                    raise self._no_map_state(lan_error) from None
                # The map the vacuum last reported; when it does not answer, the vacuum_unreachable repair says why.
                self._state_source = "cached_state_fallback"
                return {**values, **self._last_map_state}
        if any(values.get(p) is not None for p in map_properties):
            self._last_map_state = {p: values.get(p) for p in map_properties}
        return values

    def _no_map_state(
        self: Self, lan_error: InvalidDeviceTokenException | VacuumUnreachableException, detail: dict[str, Any] | None = None
    ) -> XiaomiCloudMapExtractorException:
        """The failure when neither the vacuum nor the cloud says which map is current: why the vacuum did not."""
        reason = _lan_failure_reason(lan_error)
        self._record_health(
            "map_name", "failed", "lan_and_cloud_unreachable" if reason == "lan_unreachable" else reason, detail
        )
        # It answered, only not with its state: another map format may fit, its address and token are fine.
        return FailedMapDownloadException() if reason == "command_refused" else lan_error

    async def _read_lan(self: Self, properties: list[Property]) -> dict[Property, Any]:
        """Properties from the vacuum on the LAN; `lan_reachable` says whether it answered (repairs.py)."""
        response = await self._lan(
            self._miot_device.send,
            "get_properties",
            [{"did": f"{siid}-{piid}", "siid": siid, "piid": piid} for siid, piid in properties],
        )
        return self._property_values(response)

    async def _read_cloud(self: Self, properties: list[Property]) -> dict[Property, Any]:
        response = await self._client.call_device_rpc(
            str(self._device_id), "get_properties",
            parameters=[{"did": str(self._device_id), "siid": siid, "piid": piid} for siid, piid in properties])
        return self._property_values(path_extractor(response, "result"))

    @staticmethod
    def _property_values(response: Any) -> dict[Any, Any]:
        if not isinstance(response, list):
            return {}
        return {
            (item.get("siid"), item.get("piid")): item.get("value")
            for item in response
            if isinstance(item, dict) and item.get("code", 0) == 0
        }

    async def _read_live_data(
        self: Self, state: dict[Property, Any]
    ) -> tuple[list[dict[str, Any]], dict[str, Any] | None]:
        """The robot position and path of the current clean (upstream PR #781, every model that has them)."""
        layout = self._layout
        self._pending_trajectory = None
        traj_prop = "/".join(map(str, layout.trajectory_obj_name)) if layout.trajectory_obj_name else None
        status = as_int(state.get(layout.status))
        self._moving = status is not None and status not in layout.idle_at
        if status in layout.docked_at:
            if layout.vacuum_position:
                self._record_health("live_position", "skipped", "docked")
            if traj_prop:
                self._record_health("live_trajectory", "skipped", "docked", {"property": traj_prop})
            return [], None  # the trajectory property still names the previous clean's path

        position: dict[str, Any] | None = None
        if layout.vacuum_position:
            raw_pos = state.get(layout.vacuum_position)
            position = vacuum_position(raw_pos)
            if position is not None:
                self._record_health("live_position", "ok", "ok")
            else:
                self._record_health("live_position", "degraded", _position_failure_reason(raw_pos))

        if not layout.trajectory_obj_name:
            return [], position
        value = state.get(layout.trajectory_obj_name)
        shape = describe_object_name(value, str(self._user_id), str(self._device_id))
        name = object_name(value)
        if name is None:
            if value is not None:
                self._log_trajectory("could not read", value)
                self._record_health(
                    "live_trajectory", "failed", "unreadable_name", {"property": traj_prop, "shape": shape}
                )
            else:
                self._log_trajectory("reported no trajectory", value)
                self._record_health(
                    "live_trajectory", "degraded", "not_reported", {"property": traj_prop}
                )
            return [], position
        try:
            raw, path_source, had_url = await self._download_object(name, record_map_url=False)
            path = await asyncio.to_thread(decode_trajectory, raw, self._map_key()) if raw else []
        except Exception as e:  # live data is optional, never fail the map for it
            self._record_health(
                "live_trajectory",
                "failed",
                "error",
                {"property": traj_prop, "shape": shape, "error_type": type(e).__name__},
            )
            _LOGGER.debug("Failed to read the trajectory of the current clean (%s)", type(e).__name__)
            return [], position
        if not raw:
            self._log_trajectory("not found", value)
            if not had_url:
                self._record_health(
                    "live_trajectory",
                    "failed",
                    "url_failed",
                    {"property": traj_prop, "shape": shape, "path_source": path_source},
                )
            else:
                reason, err_detail = self._download_failure()
                self._record_health(
                    "live_trajectory",
                    "failed",
                    reason,
                    {"property": traj_prop, "shape": shape, "path_source": path_source, **err_detail},
                )
        elif not path:
            self._log_trajectory("no path points", value, len(raw))
            self._record_health(
                "live_trajectory",
                "failed",
                "no_path_points",
                {"property": traj_prop, "shape": shape, "path_source": path_source, "bytes": len(raw)},
            )
        else:
            self._pending_trajectory = {
                "property": traj_prop, "path_source": path_source, "bytes": len(raw), "points_count": len(path)
            }
        return path, position

    def _settle_trajectory(self: Self, drawn: bool | None) -> None:
        """Record this update's readable trajectory once: `ok`, or `outside_map_bounds` when the map
        check dropped it (`drawn` False; None when no map was parsed this update)."""
        detail, self._pending_trajectory = self._pending_trajectory, None
        if detail is None:
            return
        if drawn is False:
            self._record_health(
                "live_trajectory", "failed", "outside_map_bounds", {"points_count": detail["points_count"]}
            )
        else:
            self._record_health("live_trajectory", "ok", "ok", detail)

    async def get_map(self: Self, *, map_needed: bool = False) -> MapDownload:
        try:
            return await super().get_map(map_needed=map_needed)
        except (FailedMapDownloadException, FailedMapParseException):
            if self._token_refused:
                # The cloud stood in for the vacuum, and that gave no map: the token is what the user can fix.
                raise MapFailedTokenRefusedException() from None
            raise
        finally:
            self._settle_trajectory(None)

    def _log_trajectory(self: Self, reason: str, value: Any, size: int | None = None) -> None:
        """Why the current clean has no path (#80): once per reason and property shape, per vacuum.

        Digits do not count towards the shape, so an object name that changes at every update is
        still logged once.
        """
        if not _LOGGER.isEnabledFor(logging.DEBUG):
            return
        prop = "/".join(map(str, self._layout.trajectory_obj_name or ()))
        shape = describe_object_name(value, str(self._user_id), str(self._device_id))
        key = (reason, re.sub(r"\d+", "#", shape))
        if key in self._logged_trajectory:
            return
        self._logged_trajectory.add(key)
        if reason == "not found":
            _LOGGER.debug("The trajectory object of the current clean was not found in the cloud, so no path is "
                          "drawn (%s, property %s: %s)", self.model, prop, shape)
        elif reason == "no path points":
            _LOGGER.debug("The trajectory object of the current clean (%d bytes) has no path points in the known "
                          "format, so no path is drawn (%s, property %s: %s)", size, self.model, prop, shape)
        elif reason == "could not read":
            _LOGGER.debug("The integration could not read the trajectory object name, so no path is drawn "
                          "(%s, property %s: %s)", self.model, prop, shape)
        else:
            _LOGGER.debug("The vacuum reported no trajectory object for the current clean, so no path is drawn "
                          "(%s, property %s)", self.model, prop)

    def _read_map_path(self: Self, payload: dict[str, Any], live_path_drawn: bool) -> None:
        """Read the map object's own path into the points the parser draws (#80) and record it.

        The S40 Pro sends `paths.points` as text, which the parser skips. A path that cannot be
        drawn (an unknown format, mostly off the map, or empty) is taken out of the payload, so the
        live trajectory, when there is one, is drawn instead of being hidden behind it.
        """
        self._map_paths_shape = None
        if "paths" not in payload:
            return
        self._map_paths_shape = describe_map_paths(payload)
        read = read_map_path(payload["paths"])
        live = {"live_path_drawn": live_path_drawn}
        if read.points is None:
            del payload["paths"]
            self._record_health("map_path", "failed", "unknown_format", {**(read.facts or {}), **live})
            return
        if read.format != "list" and not mostly_on_map(payload, read.points):
            del payload["paths"]
            self._record_health(
                "map_path",
                "failed",
                "outside_map_bounds",
                {"format": read.format, "points_count": len(read.points), **live},
            )
            _LOGGER.debug("Most of the %d path points in the %s map lie outside the map, so they are not drawn",
                          len(read.points), self.model)
            return
        self._record_health("map_path", "ok", "ok", {"format": read.format, "points_count": len(read.points)})
        if not read.points:
            del payload["paths"]
        elif read.format != "list":
            if isinstance(payload["paths"], dict):
                payload["paths"]["points"] = read.points
            else:
                payload["paths"] = read.points

    def _log_map_paths(self: Self, payload: dict[str, Any]) -> None:
        """Why the map of a cleaning vacuum draws no path (#80): once per shape of its `paths`, per vacuum.

        The trajectory object was not usable either (its own line says why). Digits do not count
        towards the shape, so a point count that grows at every update is logged once.
        """
        if not self._moving or not _LOGGER.isEnabledFor(logging.DEBUG):
            return
        shape = self._map_paths_shape or describe_map_paths(payload)
        key = re.sub(r"\d+", "#", shape)
        if key in self._logged_map_paths:
            return
        self._logged_map_paths.add(key)
        _LOGGER.debug("The map object of the current clean has no path points the parser reads, so no path is "
                      "drawn (%s, map paths: %s)", self.model, shape)

    def _map_key(self: Self) -> bytes | None:
        try:
            return bytes.fromhex(gen_md5_key(self._model_key, str(self._device_id)))
        except ValueError:
            return None

    async def get_map_url(self, map_name: str) -> str | None:
        return await self.get_fallback_map_url(map_name)

    async def _download_object(
        self: Self, map_name: str | None, *, record_map_url: bool
    ) -> tuple[bytes | None, str, bool]:
        """Download an object at the vacuum-reported path, falling back to the account path."""
        if map_name is None:
            return None, "account_path", False
        path = self._object_paths.get(map_name)
        used_vacuum_path = path is not None and path != self._account_path(map_name)
        if used_vacuum_path:
            t0 = time.perf_counter()
            url = await self.get_fallback_map_url(map_name, obj_name=path)
            t1 = time.perf_counter()
            raw = await self._download(url) if url is not None else None
            t2 = time.perf_counter()
            if self._active_timings is not None:
                self._active_timings.url_ms += (t1 - t0) * 1000
                self._active_timings.download_ms += (t2 - t1) * 1000
            if raw is not None:
                if record_map_url:
                    self._record_health(
                        "map_url",
                        "ok",
                        "ok",
                        {"endpoint": "get_interim_file_url_pro", "used_fallback": False, "path_source": "vacuum_path"},
                    )
                return raw, "vacuum_path", True
            _LOGGER.debug("Nothing at the object path the vacuum reported, trying the account's")

        path_source = "account_path_fallback" if used_vacuum_path else "account_path"
        t0 = time.perf_counter()
        map_url = await self.get_map_url(map_name)
        t1 = time.perf_counter()
        had_url = map_url is not None
        if record_map_url:
            if had_url:
                self._record_health(
                    "map_url",
                    "degraded" if used_vacuum_path else "ok",
                    "account_path_fallback" if used_vacuum_path else "ok",
                    {"endpoint": "get_interim_file_url_pro", "used_fallback": used_vacuum_path, "path_source": path_source},
                )
            else:
                self._record_health(
                    "map_url",
                    "failed",
                    "no_url",
                    {
                        "endpoint": "get_interim_file_url_pro",
                        "used_fallback": used_vacuum_path,
                        "path_source": path_source,
                        "api_code": self._api_error_code(None),
                    },
                )
        raw = await self._download(map_url)
        t2 = time.perf_counter()
        if self._active_timings is not None:
            self._active_timings.url_ms += (t1 - t0) * 1000
            self._active_timings.download_ms += (t2 - t1) * 1000
        return raw, path_source, had_url

    async def get_raw_map_data(self: Self, map_name: str | None) -> bytes | None:
        """The object at the path the vacuum reported, then at the account's path as before.

        The vacuum may store its objects under another uid than the account's (upstream #762): the
        cloud signs a URL for the account's path all the same, and the download answers 404.
        """
        raw, _path_source, had_url = await self._download_object(map_name, record_map_url=True)
        self._last_download_had_url = had_url
        return raw

    def _account_path(self: Self, name: str) -> str:
        return f"{self._user_id}/{self._device_id}/{name}"

    def _parse_health_detail(self: Self) -> dict[str, Any]:
        rule = (self._last_room_key_rule or "standard").replace(" ", "_")
        detail: dict[str, Any] = {"room_key_rule": rule}
        if self._last_encoding:
            detail["encoding"] = self._last_encoding
        return detail

    def decode_and_parse(self, raw_map: bytes) -> MapData:
        # Encrypted maps come in a {"version": 2, "data": ...} envelope or as raw ciphertext; c107
        # uploads base64(zlib(JSON)) without one, decoded when decryption fails.
        had_envelope = False
        with contextlib.suppress(json.JSONDecodeError, UnicodeDecodeError, ValueError):
            envelope = json.loads(raw_map)
            if isinstance(envelope, dict) and isinstance(envelope.get("data"), str):
                raw_map = base64.decodebytes(envelope["data"].encode("latin1"))
                had_envelope = True

        try:
            try:
                decoded_map = self.map_data_parser.unpack_map(
                    raw_map.hex(),
                    model=self._model_key,
                    device_id=str(self._device_id),
                )
                payload = json.loads(decoded_map) if isinstance(decoded_map, str) else decoded_map
                self._last_encoding = "aes_envelope" if had_envelope else "aes_raw"
            except Exception:
                payload, encoding = _decode_unencrypted_map_with_kind(raw_map)
                if payload is None:
                    raise
                self._last_encoding = encoding
            if isinstance(payload, dict):
                rule = room_key_rule(payload, self.model)
                self._last_room_key_rule = rule
                self._log_room_key_rule(rule)
                payload = with_unique_room_ids(payload, self.model)
                live_path_drawn = bool(self._live_path) and mostly_on_map(payload, self._live_path)
                self._read_map_path(payload, live_path_drawn)
                if self._live_path:
                    self._last_live_path_drawn = live_path_drawn
                    self._settle_trajectory(live_path_drawn)
                payload = with_live_data(payload, self._live_path, self._live_position)
            map_data = self.map_data_parser.parse(payload)
            if isinstance(payload, dict) and map_data.path is None:
                self._log_map_paths(payload)
            return map_data
        except Exception as err:
            # A map in another vendor's format fails here with whatever the cipher, zlib or JSON
            # step raises; report it as a parse failure so the coordinator can offer the right format.
            self._record_health("map_parse", "failed", "parse_failed", {"error_type": type(err).__name__})
            _LOGGER.debug("Failed to read the %s map (%s)", self.model, type(err).__name__)
            raise FailedMapParseException(f"{self.model}: the map could not be read in the Xiaomi format") from err

    def additional_data(self: Self) -> dict[str, Any]:
        super_data = super().additional_data()
        try:
            enc_key = gen_md5_key(self._model_key, str(self._device_id))
        except ValueError:
            # The model is shorter than an AES key, so it is not a Xiaomi-format vacuum.
            enc_key = None

        return {**super_data, "enc_key": enc_key}


def _lan_failure_reason(err: InvalidDeviceTokenException | VacuumUnreachableException) -> str:
    if isinstance(err, InvalidDeviceTokenException):
        return "invalid_token"
    return "command_refused" if isinstance(err, VacuumRefusedCommandException) else "lan_unreachable"


def _position_failure_reason(value: Any) -> str:
    if value is None:
        return "not_reported"
    if isinstance(value, str):
        with contextlib.suppress(json.JSONDecodeError, AttributeError):
            pos = json.loads(value).get("position")
            if isinstance(pos, list) and len(pos) >= 2 and (POSITION_UNKNOWN in pos[:2] or not any(pos[:2])):
                return "unknown_marker"
    return "unreadable"


def _decode_unencrypted_map_with_kind(raw_map: bytes) -> tuple[dict[str, Any] | None, str | None]:
    """Decode an unencrypted `base64(zlib(map JSON))` or `zlib(map JSON)` Xiaomi map payload.

    Some models (such as `xiaomi.vacuum.c107`, Mijia M30 Pro) upload compressed map JSON as plain
    base64 without AES encryption or the `{"version": 2, "data": ...}` envelope.
    """
    candidates: list[tuple[bytes, str]] = [(raw_map, "unencrypted_zlib")]
    compact = b"".join(raw_map.split())
    if compact:
        with contextlib.suppress(ValueError):
            candidates.insert(0, (base64.b64decode(compact, validate=True), "unencrypted_b64_zlib"))
    for candidate, kind in candidates:
        try:
            payload = json.loads(zlib.decompress(candidate))
        except (zlib.error, UnicodeDecodeError, json.JSONDecodeError):
            continue
        if isinstance(payload, dict):
            return payload, kind
    return None, None
