import asyncio
import base64
import binascii
import hashlib
import json
import logging
import struct
import time
import zlib
from collections.abc import Hashable, Iterator
from typing import Final, Self, Any

from miio import DreameVacuum, DeviceException

from vacuum_map_parser_base.map_data import MapData

from vacuum_map_parser_dreame.map_data_parser import DreameMapDataParser, FrameType
from .base.model import VacuumConfig, VacuumApi
from .base.cloud_run_state import DREAME_RUN_STATES, CloudRunState
from .base.interim_file import BaseInterimFileVacuum
from .base.vacuum_base import MapDownload, MapUpdateTimings
from ..utils.dict_operations import path_extractor
from ..utils.exceptions import (
    EncryptedMapUnsupportedException,
    FailedLoginException,
    FailedMapParseException,
    RetryLaterException,
    SessionRefusedException,
)

_LOGGER = logging.getLogger(__name__)


class _RedactMapKey(logging.Filter):
    """vacuum-map-parser-dreame logs the map decryption key at DEBUG ("Enc Key: %s"); users paste
    debug logs into public issues, so the key is replaced before any handler sees it."""

    def filter(self: Self, record: logging.LogRecord) -> bool:
        if isinstance(record.msg, str) and record.msg.startswith("Enc Key"):
            record.msg, record.args = "Enc Key: <redacted>", ()
        return True


logging.getLogger(DreameMapDataParser.__module__).addFilter(_RedactMapKey())

# AES IVs of models vacuum-map-parser-dreame does not know, from each model's Xiaomi Home plugin
# (`global.Const.AES_IV`). They are the same for every vacuum of the model, like the parser's own table.
EXTRA_IVS: Final[dict[str, str]] = {
    # Upstream #450, #757, #772: Xiaomi Robot Vacuum-Mop 2C.
    "dreame.vacuum.md1808": "OWJlY2QzZDM4MDc0",
}

# Models that announce each map upload only through the object-name property (siid 23, piid 3,
# "<user id>/<device id>/<slot>,<key>", notify only, so it cannot be read with get_properties) and
# answer no map request with the object name. The cloud keeps the property's history, newest first.
# Slot 1 is the saved map as an I-frame; slot 0 holds live frames while cleaning (an I-frame if
# action A 23.1 triggers one, otherwise P-frames whose 27-byte header carries the live robot pose).
OBJECT_NAME_HISTORY_MODELS: Final = frozenset({"dreame.vacuum.md1808"})
_OBJECT_NAME_PROPERTY = "23.3"
_LIVE_MAP_SLOT = "0"
_SAVED_MAP_SLOT = "1"
_OBJECT_NAME_HISTORY_LIMIT = 10
# MIoT action map-req (siid 23, aiid 1, in piid 2): asks for a live I-frame while cleaning.
_MAP_REQ_SIID = 23
_MAP_REQ_AIID = 1
_MAP_REQ_PIID = 2
# The start of DreameMapDataParser's 27-byte header, little-endian: map id (int16, offset 0), frame id
# (int16, offset 2), frame type (byte, offset 4), then the robot x, y and angle (three int16, offset 5).
_FRAME_HEADER = struct.Struct("<hhB3h")
_VACUUM_POSITION_OFFSET = 5
_VACUUM_POSITION_END = _VACUUM_POSITION_OFFSET + 6
# Failures of the live map's optional requests that are not the live map's to absorb: the cloud session
# renews or reports them.
_SESSION_ERRORS = (FailedLoginException, RetryLaterException)


def has_known_iv(model: str) -> bool:
    return model in DreameMapDataParser.IVs or model in EXTRA_IVS


def _history_entries(response: Any) -> Iterator[tuple[str, str]]:
    """(slot, key) of each upload in an object-name history answer, newest first."""
    entries = path_extractor(response, "result")
    if not isinstance(entries, list):
        return
    for entry in entries:
        try:
            values = json.loads(entry["value"])
            object_name = values[0] if isinstance(values, list) else values
            path, _, key = str(object_name).partition(",")
        except (KeyError, TypeError, IndexError, ValueError):
            continue
        slot = path.rsplit("/", 1)[-1]
        if key and slot:
            yield slot, key


def saved_map_from_history(response: Any) -> tuple[str, str] | None:
    """The newest saved map (slot 1) in an object-name history answer, as (map name, key)."""
    for slot, key in _history_entries(response):
        if slot == _SAVED_MAP_SLOT:
            return _SAVED_MAP_SLOT, key
    return None


def live_map_key_from_history(response: Any) -> str | None:
    """The key of the live frame (slot 0) when it is the newest upload in the history, else None."""
    for slot, key in _history_entries(response):
        return key if slot == _LIVE_MAP_SLOT else None
    return None


def _history_download_key(map_name: str, key: str) -> Hashable:
    """What identifies a history upload's file: each upload writes a new key, so an unchanged (slot, key)
    proves the cloud file is the same."""
    return (map_name, hashlib.sha256(key.encode("utf-8")).digest())


def _int_or_none(value: Any) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def _frame_header(unpacked: bytes) -> tuple[int, int, int, tuple[int, int, int]] | None:
    """(map id, frame id, frame type, robot (x, y, angle)) from an unpacked Dreame frame, None when too
    short."""
    if len(unpacked) < max(DreameMapDataParser.HEADER_SIZE, _FRAME_HEADER.size):
        return None
    map_id, frame_id, frame_type, robot_x, robot_y, robot_angle = _FRAME_HEADER.unpack_from(unpacked, 0)
    return map_id, frame_id, frame_type, (robot_x, robot_y, robot_angle)


# A zlib stream starts with this CMF byte (deflate, 32 KiB window), whatever the compression level.
_ZLIB_CMF = 0x78
_AES_BLOCK = 16


def _looks_encrypted(raw_map: bytes) -> bool:
    """Whether a map the parser could not inflate is an AES ciphertext: whole AES blocks, not zlib.

    Upstream #450: dreame.vacuum.md1808 serves standard base64 of an AES-CBC ciphertext like the
    models in `DreameMapDataParser.IVs`; a model whose IV is in neither table reaches zlib as is.
    """
    try:
        decoded = base64.b64decode(raw_map.decode().replace("_", "/").replace("-", "+"), validate=False)
    except (ValueError, UnicodeDecodeError):
        return False
    return len(decoded) >= _AES_BLOCK and len(decoded) % _AES_BLOCK == 0 and decoded[0] != _ZLIB_CMF


class DreameCloudVacuum(BaseInterimFileVacuum):
    _dreame_map_data_parser: DreameMapDataParser
    _robot_stamp: int
    _enc_key: str | None

    def __init__(self: Self, vacuum_config: VacuumConfig) -> None:
        super().__init__(vacuum_config)
        self._run_state = CloudRunState(
            self._client, self._server, self._device_id, DREAME_RUN_STATES.get(self.model), self._health)
        self._dreame_map_data_parser = DreameMapDataParser(
            vacuum_config.palette,
            vacuum_config.sizes,
            vacuum_config.drawables,
            vacuum_config.image_config,
            vacuum_config.texts,
            vacuum_config.model,
        )
        extra_iv = EXTRA_IVS.get(vacuum_config.model)
        if extra_iv is not None and vacuum_config.model not in DreameMapDataParser.IVs:
            # The parser reads its IV table only in __init__ and keeps the IV in `_iv`.
            self._dreame_map_data_parser._iv = extra_iv.encode("utf8")
        self._robot_stamp = 0
        self._enc_key = None
        # The key of the map file last returned and of the one shown (diagnostics): a map that fails
        # to download or to render keeps the shown one.
        self._returned_enc_key: str | None = None
        self._shown_enc_key: str | None = None
        # The newest saved map's file (slot 1) as (key, raw bytes): docked or under a clean's P-frames,
        # it is downloaded once per key.
        self._saved_raw: tuple[str, bytes] | None = None
        # The newest saved map (slot 1) seen in the object-name history, as (map name, key). The cloud
        # answers only the newest uploads, and a clean's live frames soon push slot 1 out of them.
        self._saved_entry: tuple[str, str] | None = None
        # The saved slot-1 I-frame a live P-frame's robot pose is drawn onto: (key, unpacked frame).
        self._saved_frame: tuple[str, bytes] | None = None
        # The last live map drawn, reused while the live frame and the saved map stay the same:
        # ((live key, saved key or None), map, raw live frame).
        self._last_live: tuple[tuple[str, str | None], MapData, bytes] | None = None
        # A history answer the live map read in this update (None too: no answer), handed to the
        # saved-map fallback through `get_map_name` (whose signature the base class fixes) so the cloud
        # is asked only once.
        self._history_response: Any = None
        self._history_pending = False
        # Whether this update already read the run state (`should_update_map`); "Force map update" skips it.
        self._run_state_read = False
        self._dreame_vacuum = DreameVacuum(vacuum_config.host, vacuum_config.token, model=vacuum_config.model)

    def begin_update(self: Self) -> None:
        super().begin_update()
        self._run_state_read = False

    async def should_update_map(self: Self) -> bool | None:
        self._run_state_read = True
        return await self._run_state.should_update_map()

    @staticmethod
    def vacuum_platform() -> VacuumApi:
        return VacuumApi.DREAME

    @property
    def map_data_parser(self: Self) -> DreameMapDataParser:
        return self._dreame_map_data_parser

    def _iv_source(self: Self) -> str:
        if self.model in DreameMapDataParser.IVs:
            return "parser"
        if self.model in EXTRA_IVS:
            return "extra_ivs"
        return "none"

    def _parse_health_detail(self: Self) -> dict[str, Any]:
        return {"iv_source": self._iv_source()}

    def decode_and_parse(self: Self, raw_map: bytes) -> MapData:
        # vacuum-map-parser-dreame raises whatever its decoding hits (zlib, base64, JSON, an
        # unsupported frame); each is a map that could not be read, never an unknown error.
        try:
            decoded_map = self.map_data_parser.unpack_map(raw_map, enckey=self._enc_key)
        except (zlib.error, binascii.Error, ValueError) as err:
            if not has_known_iv(self.model) and _looks_encrypted(raw_map):
                failure = EncryptedMapUnsupportedException(self.model)
                self._record_health(
                    "map_parse", "failed", "encrypted_unsupported", {"iv_source": "none", "looks_encrypted": True}
                )
                _LOGGER.debug("%s", failure)  # the update failure and Repairs say it
                raise failure from err
            self._record_health(
                "map_parse",
                "failed",
                "unpack_failed",
                {"iv_source": self._iv_source(), "looks_encrypted": False, "error_type": type(err).__name__},
            )
            _LOGGER.debug("Failed to unpack the map (%s)", type(err).__name__)
            raise FailedMapParseException() from err
        try:
            return self.map_data_parser.parse(decoded_map)
        except Exception as err:  # whatever the parser hits is a map it could not read
            self._record_health(
                "map_parse",
                "failed",
                "parse_failed",
                {"iv_source": self._iv_source(), "error_type": type(err).__name__},
            )
            _LOGGER.debug("Failed to parse the map (%s)", type(err).__name__)
            raise FailedMapParseException() from err

    async def get_map_name(self: Self) -> str | None:
        if self.model in OBJECT_NAME_HISTORY_MODELS:
            return await self._saved_map_name_from_history()
        if self.model in DreameMapDataParser.IVs:
            if self._robot_stamp != 0:
                parameters = [{'piid': 2, 'value': f'{{"req_type":1,"frame_type":"I","time":{self._robot_stamp}}}'}]
            else:
                parameters = [{'piid': 2, 'value': '{"req_type":1,"frame_type":"I"}'}]

            response = await self._client.call_device_rpc(self._device_id, "action", parameters={
                "did": self._device_id,
                "siid": 6,
                "aiid": 1,
                "in": parameters,
            })

            if response is None:
                self._record_health("map_name", "failed", "no_response", {"mode": "action_6_1"})
                return None

            _key = path_extractor(response, "result.out.1.value")

            if _key is None or len(_key) == 0:
                self._robot_stamp = path_extractor(response, "result.out.2.value") or 0
                self._record_health(
                    "map_name",
                    "degraded",
                    "empty_key_retry",
                    {"mode": "action_6_1", "has_robot_stamp": bool(self._robot_stamp)},
                )
                return None

            # "<a>/<b>/<map name>,<key>"; any other shape is no usable map name.
            _map_name = _key.split(",") if isinstance(_key, str) else []
            path = _map_name[0].split("/") if _map_name else []
            if len(_map_name) < 2 or len(path) < 3:
                self._record_health(
                    "map_name",
                    "failed",
                    "unexpected_map_key",
                    {"mode": "action_6_1", "parts": len(_map_name), "path_parts": len(path)},
                )
                return None
            map_name = path[2]
            self._enc_key = _map_name[1]
            self._robot_stamp = 0
            self._record_health("map_name", "ok", "ok", {"mode": "action_6_1"})
            return map_name
        else:
            lan_failed = False
            try:
                await asyncio.to_thread(
                    self._dreame_vacuum.call_action, "map_view", params=[{'piid': 2, 'value': '{"frame_type":"I"}'}]
                )
            except DeviceException as e:
                lan_failed = True
                self._record_health(
                    "map_name", "degraded", "map_view_lan_failed", {"mode": "map_view", "error_type": type(e).__name__}
                )
                _LOGGER.debug("Error while calling map_view (%s)", type(e).__name__)
            if not lan_failed:
                self._record_health("map_name", "ok", "ok", {"mode": "map_view"})
            return await super().get_map_name()

    async def _fetch_object_name_history(self: Self) -> Any:
        if self._history_pending:
            response, self._history_response, self._history_pending = self._history_response, None, False
            return response
        url = self._client.get_api_url(self._server) + "/user/get_user_device_data"
        params = {
            "data": json.dumps({
                "did": self._device_id,
                "key": _OBJECT_NAME_PROPERTY,
                "type": "prop",
                "time_start": 0,
                "time_end": int(time.time()),
                "limit": _OBJECT_NAME_HISTORY_LIMIT,
            }, separators=(",", ":"))
        }
        return await self._client.execute_api_call_encrypted(url, params)

    def _saved_map(self: Self, response: Any) -> tuple[str, str] | None:
        """The newest saved map in a history answer, or the last one seen when a valid answer no longer
        reaches back to it (only newer uploads, such as a long clean's live frames, are in it)."""
        saved = saved_map_from_history(response)
        if saved is not None:
            self._saved_entry = saved
            return saved
        if isinstance(path_extractor(response, "result"), list):
            return self._saved_entry
        return None

    async def _saved_map_name_from_history(self: Self) -> str | None:
        response = await self._fetch_object_name_history()
        saved_map = self._saved_map(response)
        if saved_map is None:
            self._record_health("map_name", "failed", "no_saved_map_in_history", {"mode": "history_23_3"})
            _LOGGER.debug("No saved map in the %s object-name history", self.model)
            return None
        map_name, self._enc_key = saved_map
        self._record_health("map_name", "ok", "ok", {"mode": "history_23_3"})
        return map_name

    def _download_cache_key(self: Self, map_name: str | None) -> Hashable | None:
        # Each upload on OBJECT_NAME_HISTORY_MODELS (md1808) writes a new enc_key to property 23.3
        # history, so an unchanged (slot, enc_key) proves the cloud file has not changed.
        if self.model in OBJECT_NAME_HISTORY_MODELS and map_name is not None and self._enc_key:
            return _history_download_key(map_name, self._enc_key)
        return None

    def _parse_cache_extra(self: Self) -> bytes:
        return self._enc_key.encode("utf-8") if self._enc_key else b""

    async def get_map(self: Self, *, map_needed: bool = False) -> MapDownload:
        try:
            if self.model in OBJECT_NAME_HISTORY_MODELS and not self._run_state_read:
                await self._run_state.refresh()
            if self.model in OBJECT_NAME_HISTORY_MODELS and self._run_state.is_moving:
                try:
                    live = await self._get_live_map()
                finally:
                    self._active_timings = None
                if live is not None:
                    self._returned_enc_key = self._enc_key
                    return live
            try:
                download = await super().get_map(map_needed=map_needed)
            except (FailedMapParseException, EncryptedMapUnsupportedException):
                self._forget_saved_raw(self._enc_key)  # an unreadable file: the next update downloads it
                raise
            self._returned_enc_key = self._enc_key
            return download
        finally:
            self._history_response, self._history_pending = None, False
            self._run_state_read = False

    async def _get_live_map(self: Self) -> MapDownload | None:
        """While an md1808 cleans: its live slot-0 frame, drawn directly (an I-frame) or as the robot
        pose of a P-frame on the saved slot-1 map. None falls back to the saved map, with the reason
        in the health record."""
        timings = MapUpdateTimings()
        self._active_timings = timings
        total_start = time.perf_counter()
        await self._request_live_map()
        try:
            history = await self._fetch_object_name_history()
        except Exception as err:
            # Raised as it is when docked (the coordinator says why); counted as an unanswered request.
            self._record_health(
                "live_position", "degraded", "history_failed", {"error_type": type(err).__name__}
            )
            if self._health is not None:
                self._health.record_map_name_request("no_answer")
            raise
        self._history_response, self._history_pending = history, True
        live_key = live_map_key_from_history(history)
        saved = self._saved_map(history)
        if live_key is None:
            self._record_live_fallback("no_live_frame")
            return None
        if self._last_live is not None and self._last_live[0][0] == live_key:
            cached = self._live_cache_hit(saved, timings, total_start)
            if cached is not None:
                return cached
        try:
            raw_live = await self.get_raw_map_data(_LIVE_MAP_SLOT)
        except SessionRefusedException as err:
            # Refused at the HTTP layer: perhaps only this optional frame. A refused session refuses the
            # saved map's URL too, which raises it for the session to recover.
            self._record_live_fallback("live_download_failed", error_type=type(err).__name__)
            return None
        except _SESSION_ERRORS:
            raise
        except Exception as err:  # an outage answer for an optional frame: the saved map is drawn
            self._record_live_fallback("live_download_failed", error_type=type(err).__name__)
            return None
        if raw_live is None:
            self._record_live_fallback("live_download_failed")
            return None
        parse_start = time.perf_counter()
        try:
            unpacked_live = await asyncio.to_thread(self.map_data_parser.unpack_map, raw_live, enckey=live_key)
        except Exception as err:  # whatever the parser hits is a frame it could not read
            self._record_live_fallback("live_unpack_failed", error_type=type(err).__name__)
            return None
        header = _frame_header(unpacked_live)
        if header is None:
            self._record_live_fallback("live_header_too_short")
            return None
        map_id, frame_id, frame_type, _ = header
        saved_key: str | None = None
        if frame_type == FrameType.I_FRAME:
            frame, frame_name = unpacked_live, "I"
        elif frame_type == FrameType.P_FRAME:
            saved_frame, why = await self._saved_frame_for(saved)
            if saved_frame is None:
                self._record_live_fallback("no_saved_frame_for_p_frame", **why)
                return None
            if _FRAME_HEADER.unpack_from(saved_frame, 0)[0] != map_id:
                # Its pose is in another map's coordinates (the vacuum re-mapped or switched maps).
                self._record_live_fallback("p_frame_of_another_map")
                return None
            frame = (
                saved_frame[:_VACUUM_POSITION_OFFSET]
                + unpacked_live[_VACUUM_POSITION_OFFSET:_VACUUM_POSITION_END]
                + saved_frame[_VACUUM_POSITION_END:]
            )
            frame_name = "P"
            saved_key = saved[1] if saved is not None else None
        else:
            self._record_live_fallback("live_frame_type_unsupported", frame_type=frame_type)
            return None
        try:
            map_data = await asyncio.to_thread(self.map_data_parser.parse, frame)
        except Exception as err:  # whatever the parser hits is a frame it could not read
            self._record_live_fallback("live_parse_failed", frame=frame_name, error_type=type(err).__name__)
            return None
        if map_data is None or map_data.image is None:
            self._record_live_fallback("live_parse_failed", frame=frame_name)
            return None
        timings.parse_ms = (time.perf_counter() - parse_start) * 1000
        # The robot's pose is where someone's home is being cleaned: drawn, never logged.
        _LOGGER.debug("Drew the %s live %s-frame %d", self.model, frame_name, frame_id)
        # `enc_key` is the key of the map file returned (the live frame); the map keeps the saved map's
        # name (slot 1) for the attributes, as the live frame only updates it.
        self._enc_key = live_key
        map_data.map_name = _SAVED_MAP_SLOT
        self._last_live = ((live_key, saved_key), map_data, raw_live)
        self._record_health("live_position", "ok", "ok", {"frame": frame_name})
        self._record_health("map_name", "ok", "ok", {"mode": "live_23_3", "frame": frame_name})
        if self._health is not None:
            self._health.record_map_name_request("named")
        self._record_health("map_download", "ok", "ok", {"http_status": 200, "bytes": len(raw_live)})
        self._record_health(
            "map_parse",
            "ok",
            "ok",
            {
                "rooms_count": len(map_data.rooms) if map_data.rooms else 0,
                "has_path": bool(map_data.path and map_data.path.path),
                "has_vacuum_position": map_data.vacuum_position is not None,
                "has_charger": map_data.charger is not None,
                "frame": frame_name,
                **self._parse_health_detail(),
            },
        )
        timings.total_ms = (time.perf_counter() - total_start) * 1000
        return MapDownload(map_data, raw_live, timings)

    def _live_cache_hit(
        self: Self, saved: tuple[str, str] | None, timings: MapUpdateTimings, total_start: float
    ) -> MapDownload | None:
        """The last live map again when its live frame and the saved map it was drawn on are unchanged."""
        assert self._last_live is not None
        (live_key, saved_key), map_data, raw_live = self._last_live
        if saved_key is not None and (saved is None or saved[1] != saved_key):
            return None
        _LOGGER.debug("The %s live frame is unchanged, skipping download and parse", self.model)
        self._enc_key = live_key
        timings.unchanged = timings.skipped_download = timings.skipped_parse = True
        self._record_health("live_position", "ok", "ok", {"frame": "P" if saved_key is not None else "I"})
        self._record_health("map_name", "ok", "ok", {"mode": "live_23_3"})
        if self._health is not None:
            self._health.record_map_name_request("named")
        self._record_health("map_download", "skipped", "cache_hit")
        self._record_health("map_parse", "skipped", "cache_hit")
        timings.total_ms = (time.perf_counter() - total_start) * 1000
        return MapDownload(map_data, raw_live, timings)

    def _record_live_fallback(self: Self, reason: str, **detail: Any) -> None:
        self._record_health("live_position", "degraded", reason, {"fallback": "saved_map", **detail})
        _LOGGER.debug("No live %s map (%s), drawing the saved map", self.model, reason)

    async def _request_live_map(self: Self) -> None:
        """Best-effort MIoT action A 23.1 (map-req) asking for a live I-frame while cleaning."""
        params = {
            "did": str(self._device_id),
            "siid": _MAP_REQ_SIID,
            "aiid": _MAP_REQ_AIID,
            "in": [{"piid": _MAP_REQ_PIID, "value": '{"frame_type":"I"}'}],
        }
        try:
            reply = await self._client.call_api(
                self._client.get_api_url(self._server) + "/v2/miotspec/action",
                {"data": json.dumps({"params": params}, separators=(",", ":"))},
            )
        except SessionRefusedException as err:
            # Refused at the HTTP layer: perhaps only this optional action. A refused session refuses
            # the history read too, which raises it for the session to recover.
            self._record_health(
                "live_position", "degraded", "map_request_failed", {"error_type": type(err).__name__}
            )
            _LOGGER.debug("Live map request (A 23.1) refused (%s)", type(err).__name__)
            return
        except _SESSION_ERRORS:
            raise
        except Exception as err:  # the request is only a hint; the history read decides
            self._record_health(
                "live_position", "degraded", "map_request_failed", {"error_type": type(err).__name__}
            )
            _LOGGER.debug("Live map request (A 23.1) failed (%s)", type(err).__name__)
            return
        # A plain error answer has no result, only its code.
        response = reply.result
        api_code = _int_or_none(path_extractor(response, "code")) if response is not None else reply.api_code
        result_code = _int_or_none(path_extractor(response, "result.code"))
        if api_code != 0 or (result_code is not None and result_code != 0):
            self._record_health(
                "live_position", "degraded", "map_request_refused", {"api_code": api_code, "result_code": result_code}
            )
        _LOGGER.debug("Live map request (A 23.1) answered code %s, result code %s", api_code, result_code)

    async def _saved_frame_for(
        self: Self, saved: tuple[str, str] | None
    ) -> tuple[bytes | None, dict[str, Any]]:
        """The unpacked saved slot-1 I-frame, downloaded once per key; without one, why (redacted
        primitives for the caller's health record)."""
        if saved is None:
            return None, {"why": "no_saved_map"}
        key = saved[1]
        if self._saved_frame is not None and self._saved_frame[0] == key:
            return self._saved_frame[1], {}
        try:
            raw_saved = await self._saved_raw_for(key)
        except _SESSION_ERRORS:
            raise
        except Exception as err:  # an outage answer: the caller records the fallback
            return None, {"why": "saved_download_failed", "error_type": type(err).__name__}
        if raw_saved is None:
            return None, {"why": "saved_download_failed"}
        try:
            unpacked = await asyncio.to_thread(self.map_data_parser.unpack_map, raw_saved, enckey=key)
        except Exception as err:  # whatever the parser hits: the caller records the fallback
            self._forget_saved_raw(key)
            return None, {"why": "saved_unpack_failed", "error_type": type(err).__name__}
        header = _frame_header(unpacked)
        if header is None or header[2] != FrameType.I_FRAME:
            self._forget_saved_raw(key)
            return None, {"why": "saved_not_an_i_frame"}
        self._saved_frame = (key, unpacked)
        return unpacked, {}

    def map_shown(self: Self) -> None:
        self._shown_enc_key = self._returned_enc_key

    async def get_raw_map_data(self: Self, map_name: str | None) -> bytes | None:
        if self.model in OBJECT_NAME_HISTORY_MODELS and map_name == _SAVED_MAP_SLOT and self._enc_key:
            return await self._saved_raw_for(self._enc_key)
        return await super().get_raw_map_data(map_name)

    def _forget_saved_raw(self: Self, key: str | None) -> None:
        """Drop the saved map uploaded under `key`, downloaded and unpacked: it could not be read."""
        if self._saved_raw is not None and self._saved_raw[0] == key:
            self._saved_raw = None
        if self._saved_frame is not None and self._saved_frame[0] == key:
            self._saved_frame = None

    async def _saved_raw_for(self: Self, key: str) -> bytes | None:
        """The saved map's file (slot 1) uploaded under `key`, downloaded once per key."""
        if self._saved_raw is not None and self._saved_raw[0] == key:
            return self._saved_raw[1]
        raw = await super().get_raw_map_data(_SAVED_MAP_SLOT)
        if raw is not None:
            self._saved_raw = (key, raw)
        return raw

    def additional_data(self: Self) -> dict[str, Any]:
        super_data = super().additional_data()
        return {**super_data, "enc_key": self._shown_enc_key}
