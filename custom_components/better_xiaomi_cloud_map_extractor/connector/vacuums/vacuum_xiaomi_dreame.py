"""Xiaomi-branded vacuums built by Dreame: the Xiaomi map format in the config entry, the Dreame map protocol.

#188: the Xiaomi Robot Vacuum X20+ (`xiaomi.vacuum.c102gl`) is read with the Xiaomi map format, and its
config entries keep it, but its spec has no Xiaomi map property. The Xiaomi class therefore asked for
map "0", which the cloud does not have. Its spec (urn:miot-spec-v2:device:vacuum:0000A006:xiaomi-c102gl:1)
has the Dreame map service 6 instead:

- property 3 `object-name` (notify only) announces each map upload as `"<uid>/<did>/<name>,<key>"` (the
  key is missing on an unencrypted upload). The cloud keeps its history, newest first.
- action 1 `map-req`, with property 2 `frame-info` as its input, asks for an I-frame. Its answer lists
  `object-name` among its out properties.

The object is served by `get_interim_file_url_pro` (or `get_interim_file_url`). It holds the Dreame
I-frame, zlib-compressed and AES-CBC encrypted with sha256(key)[:32] and an IV fixed per model, as on the
models in `DreameMapDataParser.IVs`.
"""

from __future__ import annotations

import hashlib
import json
import logging
import time
from collections.abc import Hashable
from typing import Any, Final, Self

from .base.cloud_run_state import CloudRunState, CloudRunStateProperty
from .base.model import VacuumConfig
from .vacuum_dreame import DreameCloudVacuum, set_parser_iv
from .xiaomi_miot import layout_for
from ..utils.dict_operations import path_extractor
from ..utils.exceptions import (
    FailedConnectionException,
    MapNameLookupFailedException,
    XiaomiCloudMapExtractorException,
)

_LOGGER = logging.getLogger(__name__)

# AES IVs of the Dreame-built Xiaomi models, the same for every vacuum of a model. The c102gl one comes from
# public decoders and has not been checked against its Xiaomi Home plugin (`global.Const.AES_IV`); a
# reporter's confirmation of the #188 alpha settles it. A wrong IV is a map that cannot be unpacked:
# `map_parse` `unpack_failed` with `iv_source` `xiaomi_dreame`, never a crash.
XIAOMI_DREAME_IVS: Final[dict[str, str]] = {
    "xiaomi.vacuum.c102gl": "OFULk9To37qRdXY3",
}

_MAP_SIID = 6
_MAP_REQ_AIID = 1
_FRAME_INFO_PIID = 2
_OBJECT_NAME_PIID = 3
_OBJECT_NAME_PROPERTY = f"{_MAP_SIID}.{_OBJECT_NAME_PIID}"
_OBJECT_NAME_HISTORY_LIMIT = 5
# Lookup answers that say there is no upload, rather than that the lookup failed: an empty history,
# or a map request answered without an object name.
_NO_UPLOAD_ANSWERS: Final = frozenset({"empty", "no_object_name"})
# An upload was named in a form `parse_object_name` does not know: never "not uploaded". The other
# lookup may still name a readable one; the health detail keeps this reason either way.
_UNREADABLE_NAME: Final = "unreadable_name"
# What `get_map_name` returns when the vacuum itself answered the map request without an object name
# (`missing_map_names`): the update asks again while a map is needed, and the `map_not_uploaded`
# repair counts it. Never a real name: those are the last segment of a "<uid>/<did>/<name>" path.
NOT_UPLOADED: Final = "<not uploaded>"
# Asks for a full map (I-frame) upload, as the Xiaomi Home app does.
_MAP_REQUEST = '{"req_type":1,"frame_type":"I","force_type":1}'


def is_xiaomi_dreame(model: str) -> bool:
    return model in XIAOMI_DREAME_IVS


def parse_object_name(value: Any) -> tuple[str, str | None] | None:
    """`"<uid>/<did>/<name>,<key>"` (also as a one-item JSON list) as (object path, key or None)."""
    if isinstance(value, str):
        try:
            parsed = json.loads(value)
        except ValueError:
            parsed = value
        if isinstance(parsed, list) and parsed:
            parsed = parsed[0]
        value = parsed
    if not isinstance(value, str):
        return None
    path, _, key = value.partition(",")
    parts = path.split("/")
    if len(parts) < 3 or not all(parts):
        return None
    return path, key or None


def object_name_from_history(response: Any) -> tuple[str, str | None] | None:
    """The newest upload in an object-name history answer; never an older one, whose map is out of date."""
    entries = path_extractor(response, "result")
    if not isinstance(entries, list) or not entries or not isinstance(entries[0], dict):
        return None
    return parse_object_name(entries[0].get("value"))


def object_name_from_map_request(response: Any) -> tuple[str, str | None] | None:
    """The object name among the out properties of a map-req answer."""
    return parse_object_name(_map_request_object_name(response))


def _map_request_object_name(response: Any) -> Any:
    """The object-name value of a map-req answer as sent, or None."""
    out = path_extractor(response, "result.out")
    if not isinstance(out, list):
        return None
    for item in out:
        if isinstance(item, dict) and item.get("piid") == _OBJECT_NAME_PIID:
            return item.get("value")
    return None


class XiaomiDreameCloudVacuum(DreameCloudVacuum):
    """A Dreame-built Xiaomi vacuum (`XIAOMI_DREAME_IVS`), stored with the Xiaomi map format."""

    missing_map_names = frozenset({NOT_UPLOADED})

    def __init__(self: Self, vacuum_config: VacuumConfig) -> None:
        super().__init__(vacuum_config)
        set_parser_iv(self.map_data_parser, XIAOMI_DREAME_IVS[self.model])
        # The status the Xiaomi class read on the LAN, read through the cloud like the Dreame models'.
        layout = layout_for(self.model)
        self._run_state = CloudRunState(
            self._client, self._server, self._device_id,
            CloudRunStateProperty(idle_at=frozenset(layout.idle_at), siid=layout.status[0], piid=layout.status[1]),
            self._health,
        )
        self._object_path: str | None = None

    def _iv_source(self: Self) -> str:
        return "xiaomi_dreame"

    async def get_map_name(self: Self) -> str | None:
        """The newest upload in the object-name history, else the one a map request names."""
        self._object_path, self._enc_key = None, None
        history_reason, named = await self._object_name_from_history()
        mode = "history_6_3"
        request_reason: str | None = None
        if named is None:
            request_reason, named = await self._object_name_from_map_request()
            mode = "action_6_1"
        if named is None:
            reasons = {"history": history_reason, "map_request": request_reason}
            answers = {history_reason, request_reason}
            if _UNREADABLE_NAME in answers or not answers & _NO_UPLOAD_ANSWERS:
                # Neither lookup answered, or one named an upload we cannot read: a failed download, retried as one, not "no map uploaded".
                self._record_health("map_name", "failed", "lookup_failed", reasons)
                _LOGGER.debug("The %s map name could not be looked up (history: %s, map request: %s)",
                              self.model, history_reason, request_reason)
                raise MapNameLookupFailedException()
            # The cloud or the vacuum answered and names no map: the vacuum has not uploaded one.
            self._record_health("map_name", "failed", "no_object_name", reasons)
            _LOGGER.debug("The %s names no map object (history: %s, map request: %s)",
                          self.model, history_reason, request_reason)
            # Only the vacuum's own answer says it has not uploaded; an empty history alone does not.
            return NOT_UPLOADED if request_reason == "no_object_name" else None
        self._object_path, self._enc_key = named
        detail: dict[str, Any] = {"mode": mode, "encrypted": self._enc_key is not None}
        if mode == "action_6_1":
            detail["history"] = history_reason
        self._record_health("map_name", "ok", "ok", detail)
        return self._object_path.rsplit("/", 1)[-1]

    async def _object_name_from_history(self: Self) -> tuple[str, tuple[str, str | None] | None]:
        url = self._client.get_api_url(self._server) + "/user/get_user_device_data"
        params = {
            "data": json.dumps({
                "did": str(self._device_id),
                "key": _OBJECT_NAME_PROPERTY,
                "type": "prop",
                "time_start": 0,
                "time_end": int(time.time()),
                "limit": _OBJECT_NAME_HISTORY_LIMIT,
            }, separators=(",", ":"))
        }
        try:
            reply = await self._client.call_api(url, params)
        except FailedConnectionException as err:  # the map request may still get through
            _LOGGER.debug("Could not reach the %s object-name history (%s)",
                          self.model, type(err.base_exception).__name__)
            return f"error_{type(err.base_exception).__name__}", None
        except XiaomiCloudMapExtractorException:
            raise  # the session renews or reports it
        except Exception as err:  # the map request is asked instead
            _LOGGER.debug("Could not read the %s object-name history (%s)", self.model, type(err).__name__)
            return f"error_{type(err).__name__}", None
        response = reply.result
        if response is None:
            return f"api_code_{reply.api_code}", None
        named = object_name_from_history(response)
        if named is not None:
            return "ok", named
        entries = path_extractor(response, "result")
        if not isinstance(entries, list):
            return "unreadable", None
        return (_UNREADABLE_NAME if entries else "empty"), None

    async def _object_name_from_map_request(self: Self) -> tuple[str, tuple[str, str | None] | None]:
        parameters = {
            "did": str(self._device_id),
            "siid": _MAP_SIID,
            "aiid": _MAP_REQ_AIID,
            "in": [{"piid": _FRAME_INFO_PIID, "value": _MAP_REQUEST}],
        }
        try:
            response = await self._client.call_device_rpc(str(self._device_id), "action", parameters=parameters)
        except XiaomiCloudMapExtractorException:
            raise  # Xiaomi out of reach keeps the shown map; the session renews or reports the rest
        except Exception as err:  # no map name: the caller records why
            _LOGGER.debug("The %s map request failed (%s)", self.model, type(err).__name__)
            return f"error_{type(err).__name__}", None
        if response is None:
            return "no_response", None
        named = object_name_from_map_request(response)
        if named is not None:
            return "ok", named
        code = path_extractor(response, "result.code")
        if not isinstance(code, int) or isinstance(code, bool):
            return "unreadable", None  # no action result ("device offline"): not the vacuum's answer
        if code != 0:
            return f"result_code_{code}", None
        return (_UNREADABLE_NAME if _map_request_object_name(response) else "no_object_name"), None

    async def get_map_url(self: Self, map_name: str) -> str | None:
        """The signed URL of the object at the path the vacuum named (its uid may not be the account's)."""
        path = self._object_path or f"{self._user_id}/{self._device_id}/{map_name}"
        api_code: int | None = None
        for endpoint in ("get_interim_file_url_pro", "get_interim_file_url"):
            url = self._client.get_api_url(self._server) + f"/v2/home/{endpoint}"
            self.last_used_url = url
            response = await self._call_api(url, {"data": json.dumps({"obj_name": path}, separators=(",", ":"))})
            signed = path_extractor(response, "result.url")
            if signed is not None:
                self._record_health("map_url", "ok", "ok", {"endpoint": endpoint, "path_source": "vacuum_path"})
                return signed
            api_code = self._api_error_code(response)
        self._record_health(
            "map_url", "failed", "no_url",
            {"endpoint": "get_interim_file_url", "path_source": "vacuum_path", "api_code": api_code},
        )
        return None

    def _download_cache_key(self: Self, map_name: str | None) -> Hashable | None:
        # Each upload has a key of its own, so an unchanged (object, key) is an unchanged file.
        if self._object_path is not None and self._enc_key:
            return (self._object_path, hashlib.sha256(self._enc_key.encode("utf-8")).digest())
        return None
