import asyncio
import base64
import binascii
import hashlib
import json
import logging
import time
import zlib
from collections.abc import Hashable
from typing import Final, Self, Any

from miio import DreameVacuum, DeviceException

from vacuum_map_parser_base.map_data import MapData

from vacuum_map_parser_dreame.map_data_parser import DreameMapDataParser
from .base.model import VacuumConfig, VacuumApi
from .base.cloud_run_state import DREAME_RUN_STATES, CloudRunState
from .base.interim_file import BaseInterimFileVacuum
from ..utils.dict_operations import path_extractor
from ..utils.exceptions import EncryptedMapUnsupportedException, FailedMapParseException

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
# Slot 1 is the saved map as an I-frame; slot 0 holds P-frames, which the parser cannot draw.
OBJECT_NAME_HISTORY_MODELS: Final = frozenset({"dreame.vacuum.md1808"})
_OBJECT_NAME_PROPERTY = "23.3"
_SAVED_MAP_SLOT = "1"
_OBJECT_NAME_HISTORY_LIMIT = 10


def has_known_iv(model: str) -> bool:
    return model in DreameMapDataParser.IVs or model in EXTRA_IVS


def saved_map_from_history(response: Any) -> tuple[str, str] | None:
    """The newest saved map (slot 1) in an object-name history answer, as (map name, key)."""
    entries = path_extractor(response, "result")
    if not isinstance(entries, list):
        return None
    for entry in entries:
        try:
            values = json.loads(entry["value"])
            object_name = values[0] if isinstance(values, list) else values
            path, _, key = str(object_name).partition(",")
        except (KeyError, TypeError, IndexError, ValueError):
            continue
        if key and path.rsplit("/", 1)[-1] == _SAVED_MAP_SLOT:
            return _SAVED_MAP_SLOT, key
    return None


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


def set_parser_iv(parser: DreameMapDataParser, iv: str) -> None:
    """Sets the AES IV of a model the parser's table does not have (it reads the table only in __init__)."""
    parser._iv = iv.encode("utf8")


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
        self._dreame_vacuum = DreameVacuum(vacuum_config.host, vacuum_config.token, model=vacuum_config.model)

    async def should_update_map(self: Self) -> bool | None:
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
            if self._iv_source() == "none" and _looks_encrypted(raw_map):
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

    async def _saved_map_name_from_history(self: Self) -> str | None:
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
        response = await self._client.execute_api_call_encrypted(url, params)
        saved_map = saved_map_from_history(response)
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
            return (map_name, hashlib.sha256(self._enc_key.encode("utf-8")).digest())
        return None

    def _parse_cache_extra(self: Self) -> bytes:
        return self._enc_key.encode("utf-8") if self._enc_key else b""

    def additional_data(self: Self) -> dict[str, Any]:
        super_data = super().additional_data()
        return {**super_data, "enc_key": self._enc_key}
