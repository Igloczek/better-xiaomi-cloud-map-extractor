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
from .base.vacuum_base import MapUpdateTimings
from .base.vacuum_v2 import BaseXiaomiCloudVacuumV2
from ..utils.dict_operations import path_extractor
from ..utils.exceptions import (
    EncryptedMapUnsupportedException,
    FailedMapDownloadException,
    FailedMapParseException,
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
_MAP_REQ_SIID = 23
_MAP_REQ_AIID = 1
_MAP_REQ_PIID = 2
# Offsets in DreameMapDataParser's 27-byte header: robot (x, y, angle) as three signed int16 LE.
_VACUUM_POSITION_OFFSET = 5
_VACUUM_POSITION_SIZE = 6


def has_known_iv(model: str) -> bool:
    return model in DreameMapDataParser.IVs or model in EXTRA_IVS


def _iter_history_entries(response: Any) -> Iterator[tuple[str, str]]:
    """Yield (slot, key) pairs from an object-name history response, newest first."""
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
    for slot, key in _iter_history_entries(response):
        if slot == _SAVED_MAP_SLOT:
            return _SAVED_MAP_SLOT, key
    return None


def _live_and_saved_maps_from_history(
    response: Any,
) -> tuple[tuple[str, str] | None, tuple[str, str] | None]:
    """Return (newest slot-0 entry if it is the latest upload, newest slot-1 entry)."""
    live_map: tuple[str, str] | None = None
    saved_map: tuple[str, str] | None = None
    for index, (slot, key) in enumerate(_iter_history_entries(response)):
        if index == 0 and slot == _LIVE_MAP_SLOT:
            live_map = (slot, key)
        if saved_map is None and slot == _SAVED_MAP_SLOT:
            saved_map = (slot, key)
        if saved_map is not None and (index > 0 or live_map is not None):
            break
    return live_map, saved_map


def _parse_frame_header(unpacked: bytes) -> tuple[int, int, tuple[int, int, int]] | None:
    """Read (frame_id, frame_type, (x, y, angle)) from the 27-byte Dreame frame header."""
    if len(unpacked) < DreameMapDataParser.HEADER_SIZE:
        return None
    _, frame_id, frame_type, robot_x, robot_y, robot_angle = struct.unpack_from("<hhB3h", unpacked, 0)
    return frame_id, frame_type, (robot_x, robot_y, robot_angle)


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


class DreameCloudVacuum(BaseXiaomiCloudVacuumV2):
    _dreame_map_data_parser: DreameMapDataParser
    _robot_stamp: int
    _enc_key: str | None

    def __init__(self: Self, vacuum_config: VacuumConfig) -> None:
        super().__init__(vacuum_config)
        self._run_state = CloudRunState(
            self._connector, self._server, self._device_id, DREAME_RUN_STATES.get(self.model))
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
        self._saved_map_cache: tuple[str, bytes, bytes] | None = None
        self._dreame_vacuum = DreameVacuum(vacuum_config.host, vacuum_config.token, model=vacuum_config.model)

    async def should_update_map(self: Self) -> bool | None:
        return await self._run_state.should_update_map()

    @staticmethod
    def vacuum_platform() -> VacuumApi:
        return VacuumApi.DREAME

    @property
    def map_archive_extension(self: Self) -> str:
        if has_known_iv(self.model):
            return "enc.b64"
        return "b64"

    @property
    def map_data_parser(self: Self) -> DreameMapDataParser:
        return self._dreame_map_data_parser

    def decode_and_parse(self: Self, raw_map: bytes) -> MapData:
        # vacuum-map-parser-dreame raises whatever its decoding hits (zlib, base64, JSON, an
        # unsupported frame); each is a map that could not be read, never an unknown error.
        try:
            decoded_map = self.map_data_parser.unpack_map(raw_map, enckey=self._enc_key)
        except (zlib.error, binascii.Error, ValueError) as err:
            if not has_known_iv(self.model) and _looks_encrypted(raw_map):
                failure = EncryptedMapUnsupportedException(self.model)
                _LOGGER.debug("%s", failure)  # the update failure and Repairs say it
                raise failure from err
            _LOGGER.debug("Failed to unpack the map: %r", err)
            raise FailedMapParseException() from err
        try:
            return self.map_data_parser.parse(decoded_map)
        except Exception as err:  # whatever the parser hits is a map it could not read
            _LOGGER.debug("Failed to parse the map: %r", err)
            raise FailedMapParseException() from err

    async def get_map_name(self: Self) -> str | None:
        if self.model in OBJECT_NAME_HISTORY_MODELS:
            return await self._saved_map_name_from_history()
        if self.model in DreameMapDataParser.IVs:
            if self._robot_stamp != 0:
                parameters = [{'piid': 2, 'value': f'{{"req_type":1,"frame_type":"I","time":{self._robot_stamp}}}'}]
            else:
                parameters = [{'piid': 2, 'value': '{"req_type":1,"frame_type":"I"}'}]

            response = await self._connector.get_other_info(self._device_id, "action", parameters={
                "did": self._device_id,
                "siid": 6,
                "aiid": 1,
                "in": parameters,
            })

            if response is None:
                return None

            _key = path_extractor(response, "result.out.1.value")

            if _key is None or len(_key) == 0:
                self._robot_stamp = path_extractor(response, "result.out.2.value") or 0
                return None

            _map_name = _key.split(",")
            map_name = _map_name[0].split("/")[2]
            self._enc_key = _map_name[1]
            self._robot_stamp = 0
            return map_name
        else:
            try:
                await asyncio.to_thread(
                    self._dreame_vacuum.call_action, "map_view", params=[{'piid': 2, 'value': '{"frame_type":"I"}'}]
                )
            except DeviceException as e:
                _LOGGER.debug("Error while calling map_view: %s", e)
            return await super().get_map_name()

    async def get_map(self: Self) -> tuple[MapData, bytes]:
        if self.model in OBJECT_NAME_HISTORY_MODELS and self._run_state.is_moving:
            # Live frames change every update, so they bypass the base download/parse cache but
            # still report their own timings instead of leaving the previous update's in place.
            timings = MapUpdateTimings()
            self._active_timings = timings
            total_start = time.perf_counter()
            try:
                return await self._get_live_history_map()
            finally:
                timings.total_ms = (time.perf_counter() - total_start) * 1000
                self.last_timings = timings
                self._active_timings = None
        return await super().get_map()

    async def _fetch_object_name_history(self: Self) -> Any:
        url = self._connector.get_api_url(self._server) + "/user/get_user_device_data"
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
        return await self._connector.execute_api_call_encrypted(url, params)

    async def _saved_map_name_from_history(self: Self) -> str | None:
        response = await self._fetch_object_name_history()
        saved_map = saved_map_from_history(response)
        if saved_map is None:
            _LOGGER.debug("No saved map in the %s object-name history", self.model)
            return None
        map_name, self._enc_key = saved_map
        return map_name

    def _download_cache_key(self: Self, map_name: str | None) -> Hashable | None:
        # Each upload on OBJECT_NAME_HISTORY_MODELS (md1808) writes a new enc_key to property 23.3
        # history, so an unchanged (slot, enc_key) proves the cloud file has not changed.
        if self.model in OBJECT_NAME_HISTORY_MODELS and map_name is not None and self._enc_key:
            return (map_name, hashlib.sha256(self._enc_key.encode("utf-8")).digest())
        return None

    def _parse_cache_extra(self: Self) -> bytes:
        return self._enc_key.encode("utf-8") if self._enc_key else b""

    async def _request_live_map(self: Self) -> None:
        """Best-effort MIoT action A 23.1 (map-req) requesting a live I-frame while cleaning."""
        params = {
            "did": str(self._device_id),
            "siid": _MAP_REQ_SIID,
            "aiid": _MAP_REQ_AIID,
            "in": [{"piid": _MAP_REQ_PIID, "value": '{"frame_type":"I"}'}],
        }
        try:
            response = await self._connector.execute_api_call_encrypted(
                self._connector.get_api_url(self._server) + "/v2/miotspec/action",
                {"data": json.dumps({"params": params}, separators=(",", ":"))},
            )
            code = response.get("code") if isinstance(response, dict) else None
            _LOGGER.debug("Requested live I-frame for %s (A 23.1): code=%s", self.model, code)
        except Exception as err:
            _LOGGER.debug("Failed to request live I-frame for %s (A 23.1): %r", self.model, err)

    async def _get_saved_map_for_overlay(
        self: Self, saved_entry: tuple[str, str] | None
    ) -> tuple[str, bytes, bytes] | None:
        """Download and unpack saved slot 1 once per key so P-frames can overlay robot pose onto it."""
        if saved_entry is None:
            return self._saved_map_cache
        saved_key = saved_entry[1]
        if self._saved_map_cache is not None and self._saved_map_cache[0] == saved_key:
            return self._saved_map_cache
        raw_saved = await self.get_raw_map_data(_SAVED_MAP_SLOT)
        if raw_saved is None:
            return self._saved_map_cache
        unpacked_saved = await asyncio.to_thread(
            self.map_data_parser.unpack_map, raw_saved, enckey=saved_key
        )
        header = _parse_frame_header(unpacked_saved)
        if header is None or header[1] != FrameType.I_FRAME:
            return None
        self._saved_map_cache = (saved_key, raw_saved, unpacked_saved)
        return self._saved_map_cache

    async def _try_live_slot(
        self: Self, live_key: str, saved_entry: tuple[str, str] | None
    ) -> tuple[MapData, bytes] | None:
        raw_live = await self.get_raw_map_data(_LIVE_MAP_SLOT)
        if raw_live is None:
            return None
        try:
            unpacked_live = await asyncio.to_thread(
                self.map_data_parser.unpack_map, raw_live, enckey=live_key
            )
        except Exception as err:
            _LOGGER.debug("Failed to unpack %s live slot 0: %r", self.model, err)
            return None

        header = _parse_frame_header(unpacked_live)
        if header is None:
            _LOGGER.debug("%s live slot 0 header was too short (%d bytes)", self.model, len(unpacked_live))
            return None

        frame_id, frame_type, robot_pos = header
        if frame_type == FrameType.I_FRAME:
            try:
                map_data = await asyncio.to_thread(self.map_data_parser.parse, unpacked_live)
            except Exception as err:
                _LOGGER.debug("Failed to parse %s live I-frame: %r", self.model, err)
                return None
            if map_data is None or map_data.image is None:
                return None
            self._enc_key = live_key
            map_data.map_name = _LIVE_MAP_SLOT
            _LOGGER.debug(
                "%s returned a live I-frame (frame_id=%d, size=%dx%d)",
                self.model, frame_id, map_data.image.dimensions.width, map_data.image.dimensions.height,
            )
            return map_data, raw_live

        if frame_type == FrameType.P_FRAME:
            _LOGGER.debug("%s returned a live P-frame (frame_id=%d, robot=%s)", self.model, frame_id, robot_pos)
            try:
                saved = await self._get_saved_map_for_overlay(saved_entry)
                if saved is None:
                    return None
                saved_key, _saved_raw, saved_unpacked = saved
                pos_end = _VACUUM_POSITION_OFFSET + _VACUUM_POSITION_SIZE
                patched = (
                    saved_unpacked[:_VACUUM_POSITION_OFFSET]
                    + unpacked_live[_VACUUM_POSITION_OFFSET:pos_end]
                    + saved_unpacked[pos_end:]
                )
                map_data = await asyncio.to_thread(self.map_data_parser.parse, patched)
            except Exception as err:
                _LOGGER.debug("Failed to overlay %s live P-frame onto saved map: %r", self.model, err)
                return None
            if map_data is None or map_data.image is None:
                return None
            self._enc_key = saved_key
            map_data.map_name = _SAVED_MAP_SLOT
            return map_data, raw_live

        _LOGGER.debug("%s live slot 0 had unsupported frame_type=%d", self.model, frame_type)
        return None

    async def _get_live_history_map(self: Self) -> tuple[MapData, bytes]:
        await self._request_live_map()
        history = await self._fetch_object_name_history()
        live_entry, saved_entry = _live_and_saved_maps_from_history(history)

        if live_entry is not None:
            live_result = await self._try_live_slot(live_entry[1], saved_entry)
            if live_result is not None:
                return live_result

        if saved_entry is None:
            _LOGGER.debug("No saved map in the %s object-name history", self.model)
            raise FailedMapDownloadException()

        self._enc_key = saved_entry[1]
        raw_saved = await self.get_raw_map_data(_SAVED_MAP_SLOT)
        if raw_saved is None:
            raise FailedMapDownloadException()
        map_data = await asyncio.to_thread(self.decode_and_parse, raw_saved)
        if map_data is None or map_data.image is None:
            raise FailedMapParseException()
        map_data.map_name = _SAVED_MAP_SLOT
        return map_data, raw_saved

    def additional_data(self: Self) -> dict[str, Any]:
        super_data = super().additional_data()
        return {**super_data, "enc_key": self._enc_key}
