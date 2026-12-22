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
from collections import deque
from collections.abc import Awaitable, Hashable
from typing import Any, Final, Self

from .base.cloud_run_state import CloudRunState, CloudRunStateProperty
from .base.model import VacuumConfig
from .base.vacuum_base import MapDownload
from .vacuum_dreame import DreameCloudVacuum, set_parser_iv
from .xiaomi_miot import layout_for
from ..health import StageStatus
from ..utils.dict_operations import path_extractor
from ..utils.exceptions import (
    FailedConnectionException,
    FailedMapDownloadException,
    FailedMapParseException,
    MapNameLookupFailedException,
    MapNotUploadedException,
    UnexpectedResponseError,
    XiaomiCloudMapExtractorException,
)
from ..xiaomi_cloud.api import ApiReply

_LOGGER = logging.getLogger(__name__)

type ObjectName = tuple[str, str | None]  # the object path and its key, None when unencrypted
# A lookup's reason, the object it names, and the outage when Xiaomi was out of reach.
type LookupAnswer = tuple[str, ObjectName | None, FailedConnectionException | None]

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
# What `get_map_name` returns when the history is empty and the vacuum answered the map request without
# an object name (`missing_map_names`): the update asks again while a map is needed, and the
# `map_not_uploaded` repair counts it. Never a real name, the last segment of a "<uid>/<did>/<name>" path.
NOT_UPLOADED: Final = "<not uploaded>"
# Enough to tell an older upload from a new one; a cleaning vacuum uploads without end.
_REMEMBERED_UPLOADS = 50
# A history time above this is in milliseconds: in seconds it would be past the year 5000.
_MILLISECONDS = 100_000_000_000
# Asks for a full map (I-frame) upload, as the Xiaomi Home app does.
_MAP_REQUEST = '{"req_type":1,"frame_type":"I","force_type":1}'


def is_xiaomi_dreame(model: str) -> bool:
    return model in XIAOMI_DREAME_IVS


def _object_name_text(value: Any) -> Any:
    """An object-name value without the one-item JSON list the history wraps it in."""
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except ValueError:
            return value
    if isinstance(value, list):
        return value[0] if value else None
    return value


def parse_object_name(value: Any) -> ObjectName | None:
    """`"<uid>/<did>/<name>,<key>"` (also as a one-item JSON list) as (object path, key or None)."""
    text = _object_name_text(value)
    if not isinstance(text, str):
        return None
    path, _, key = text.partition(",")
    parts = path.split("/")
    if len(parts) < 3 or not all(parts):
        return None
    return path, key or None


def _read_object_name(value: Any, *, missing: str) -> tuple[str, ObjectName | None]:
    """The reason and object name of a value; `missing` is the reason of an empty one."""
    if _object_name_text(value) in (None, ""):
        return missing, None
    named = parse_object_name(value)
    return ("ok", named) if named is not None else ("unreadable_name", None)


def _uploads(entries: list[Any]) -> dict[ObjectName, float | None]:
    """The readable uploads of a history, newest first, and when they were uploaded."""
    uploads: dict[ObjectName, float | None] = {}
    for entry in entries:
        named = parse_object_name(entry.get("value")) if isinstance(entry, dict) else None
        if named is not None and named not in uploads:
            uploaded_at = _code(entry.get("time"))
            if uploaded_at is not None and uploaded_at > _MILLISECONDS:
                uploaded_at //= 1000
            uploads[named] = uploaded_at
    return uploads


def _code(value: Any) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def _refusal(reply: ApiReply) -> str | None:
    """Why a cloud answer is an error, None when it is not one."""
    if reply.result is None:
        return "no_response" if reply.api_code is None else f"api_code_{reply.api_code}"
    code = _code(path_extractor(reply.result, "code"))
    return f"api_code_{code}" if code else None


def _error_reason(err: Exception) -> str:
    cause = err.base_exception if isinstance(err, FailedConnectionException) else err
    if isinstance(cause, UnexpectedResponseError):
        return f"http_{cause.status}"
    return f"error_{type(cause).__name__}"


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
        # The upload last drawn, and when it was uploaded (as far as known); the one last tried.
        self._drawn: ObjectName | None = None
        self._drawn_at: float | None = None
        # What the history had listed when the upload drawn, not among it, was named: all older.
        self._superseded: dict[ObjectName, float | None] = {}
        self._tried: ObjectName | None = None
        self._last_failed = False
        self._ask_vacuum = False
        # This update's: the upload to use if the first one cannot be drawn, and the `map_name` record.
        self._fallback: tuple[ObjectName, float | None, str] | None = None
        self._lookup: tuple[StageStatus, str, dict[str, Any]] | None = None
        self._fallback_from = ""
        self._fallback_reason = ""
        self._uploaded_at: float | None = None
        # The uploads the history has listed, newest first, and when they were uploaded; its answers, the
        # last one first.
        self._history: dict[ObjectName, float | None] = {}
        self._answers: deque[dict[ObjectName, float | None]] = deque(maxlen=_REMEMBERED_UPLOADS)

    def _iv_source(self: Self) -> str:
        return "xiaomi_dreame"

    async def get_map(self: Self, *, map_needed: bool = False) -> MapDownload:
        self._ask_vacuum = map_needed or self._last_failed
        self._last_failed = True
        self._lookup, self._fallback = None, None
        not_uploaded = False
        try:
            try:
                download = await super().get_map(map_needed=map_needed)
            except (FailedMapDownloadException, FailedMapParseException) as err:
                not_uploaded = isinstance(err, MapNotUploadedException)
                if self._fallback is None:
                    raise
                # Xiaomi does not have that upload (yet, or any more), or it cannot be read: `get_map_name`
                # gives the other one.
                failure = "unreadable" if isinstance(err, FailedMapParseException) else "unavailable"
                self._fallback_reason = f"{self._fallback_from}_upload_{failure}"
                download = await super().get_map()
        finally:
            # Once per update; "not uploaded" is the connector's to record.
            if self._lookup is not None and not not_uploaded:
                self._record_health("map_name", *self._lookup)
        self._last_failed = False
        if self._tried != self._drawn:
            self._drawn, self._drawn_at = self._tried, self._uploaded_at
            self._superseded = {} if self._drawn in self._history else dict(self._history)
        return download

    def _use(self: Self, named: ObjectName) -> str:
        self._tried = named
        self._object_path, self._enc_key = named
        return self._object_path.rsplit("/", 1)[-1]

    async def get_map_name(self: Self) -> str | None:
        """The newest upload in the object-name history, else the one a map request names.

        A history that still names the upload last tried may miss a newer one, or name one the cloud no
        longer has: the vacuum is then asked too, when the map is needed or the last update failed.
        """
        if self._fallback is not None:
            assert self._lookup is not None
            (other, self._uploaded_at, mode), self._fallback = self._fallback, None
            self._lookup = ("degraded", self._fallback_reason, self._lookup[2] | self._describe(other, mode))
            return self._use(other)
        self._object_path, self._enc_key = None, None
        history_reason, in_history, history_outage = await self._object_name_from_history()
        named = in_history
        older: bool | None = False
        in_doubt = False
        if in_history is not None:
            older = self._older(in_history, self._drawn)
            if older is None and self._uploaded_at is not None and self._drawn_at is not None:
                # Only Home Assistant's clock dates the upload drawn, and it can be wrong: ask the vacuum.
                older = in_doubt = self._uploaded_at < self._drawn_at
            if older:
                named, self._uploaded_at = self._drawn, self._drawn_at  # the vacuum named a newer one
        request_reason: str | None = None
        requested: ObjectName | None = None
        if named is None or in_doubt or (self._ask_vacuum and named == self._tried):
            request_reason, requested, request_outage = await self._object_name_from_map_request()
            if named is None and requested is None:
                if (history_reason, request_reason) == ("empty", "no_object_name"):
                    return NOT_UPLOADED  # the connector records it
                self._lookup = (
                    "failed", "lookup_failed", {"history": history_reason, "map_request": request_reason}
                )
                _LOGGER.debug("The %s map name could not be looked up (history: %s, map request: %s)",
                              self.model, history_reason, request_reason)
                if history_outage is not None and request_outage is not None:
                    raise request_outage  # Xiaomi answered neither: the cloud is out of reach
                raise MapNameLookupFailedException()
        if requested is not None and (
            self._older(requested, self._drawn) or (older and self._older(requested, in_history))
        ):
            request_reason, requested = "older_upload", None
            if named is None:
                named, self._uploaded_at = self._drawn, self._drawn_at
        if requested is not None and requested != named:
            now = time.time()
            if named is None:
                named, self._uploaded_at = requested, now
            elif self._older(requested, named):
                self._fallback, self._fallback_from = (requested, now, "action_6_1"), "history"
            else:
                other_mode = "history_6_3" if named == in_history else "last_action_6_1"
                self._fallback, self._fallback_from = (named, self._uploaded_at, other_mode), "vacuum"
                named, self._uploaded_at = requested, now
        assert named is not None
        mode = "action_6_1" if named == requested else "history_6_3" if named == in_history else "last_action_6_1"
        detail = self._describe(named, mode)
        if history_reason != "ok":
            detail["history"] = history_reason
        if request_reason is not None:
            detail["map_request"] = request_reason
        if request_reason in (None, "ok", "no_object_name", "older_upload"):
            self._lookup = ("ok", "ok", detail)
        else:
            self._lookup = ("degraded", "map_request_failed", detail)
        return self._use(named)

    def _describe(self: Self, named: ObjectName, mode: str) -> dict[str, Any]:
        age = None if self._uploaded_at is None else int(time.time() - self._uploaded_at)
        return {"mode": mode, "encrypted": named[1] is not None, "upload_age_s": age}

    def _older(self: Self, named: ObjectName, other: ObjectName | None) -> bool | None:
        """Whether an upload is older than the other, by what Xiaomi said; None when it did not say."""
        if other is None or named == other:
            return False
        for answer in self._answers:
            if named in answer and other in answer:
                newest_first = list(answer)
                is_older = newest_first.index(named) > newest_first.index(other)
                lower = named if is_older else other
                # An earlier upload of a name used again says nothing about the later one, unless it is on top.
                if answer[lower] in (None, self._history.get(lower)):
                    return is_older
        uploaded_at, other_at = self._history.get(named), self._history.get(other)
        if uploaded_at is not None and other_at is not None and uploaded_at != other_at:
            return uploaded_at < other_at
        if named in self._history and other in self._history:
            newest_first = list(self._history)
            return newest_first.index(named) > newest_first.index(other)
        if other == self._drawn and named in self._superseded and self._superseded[named] == uploaded_at:
            return True
        return None

    def _remember(self: Self, uploads: dict[ObjectName, float | None]) -> None:
        """Adds a history answer to what earlier ones listed. A name can be used again: its newer time counts."""
        if not self._answers or list(self._answers[0].items()) != list(uploads.items()):
            self._answers.appendleft(uploads)
        newest = next(iter(uploads))
        again = {
            named for named, at in uploads.items()
            if at is not None and (known_at := self._history.get(named)) is not None and at > known_at
        }
        if self._drawn in again or self._first_dated_after_drawn(uploads):
            self._last_download_key = None
        is_new = newest not in self._history or newest in again
        known = {**uploads, **self._history} if is_new else {**self._history, **uploads}
        for named in known:
            times = [at for at in (uploads.get(named), self._history.get(named)) if at is not None]
            # An answer with a new upload on top is current: its times replace the ones known.
            known[named] = times[0] if is_new and times else max(times, default=None)
        self._history = dict(list(known.items())[:_REMEMBERED_UPLOADS])

    def _first_dated_after_drawn(self: Self, uploads: dict[ObjectName, float | None]) -> bool:
        """Whether the upload drawn gets its first time, later than the vacuum named it: maybe another upload."""
        if self._drawn is None or self._drawn_at is None or self._history.get(self._drawn) is not None:
            return False
        uploaded_at = uploads.get(self._drawn)
        return uploaded_at is not None and uploaded_at > self._drawn_at

    async def _object_name_from_history(self: Self) -> LookupAnswer:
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
        self._uploaded_at = None
        reply = await self._ask(self._client.call_api(url, params))
        if not isinstance(reply, ApiReply):
            return reply
        if (refusal := _refusal(reply)) is not None:
            return refusal, None, None
        entries = path_extractor(reply.result, "result")
        if not isinstance(entries, list):
            return "unreadable", None, None
        if not entries:
            return "empty", None, None
        newest = entries[0]  # never an older one, whose map is out of date
        if not isinstance(newest, dict) or "value" not in newest:
            return "unreadable_name", None, None
        reason, named = _read_object_name(newest["value"], missing="empty")
        if named is not None:
            self._remember(_uploads(entries))
            self._uploaded_at = self._history[named]
        return reason, named, None

    async def _object_name_from_map_request(self: Self) -> LookupAnswer:
        parameters = {
            "did": str(self._device_id),
            "siid": _MAP_SIID,
            "aiid": _MAP_REQ_AIID,
            "in": [{"piid": _FRAME_INFO_PIID, "value": _MAP_REQUEST}],
        }
        reply = await self._ask(
            self._client.call_device_rpc_reply(str(self._device_id), "action", parameters=parameters)
        )
        if not isinstance(reply, ApiReply):
            return reply
        if (refusal := _refusal(reply)) is not None:
            return refusal, None, None
        code = _code(path_extractor(reply.result, "result.code"))
        out = path_extractor(reply.result, "result.out")
        if code is None or not isinstance(out, list | None):
            return "unreadable", None, None
        if code != 0:
            return f"result_code_{code}", None, None
        value = next(
            (item.get("value") for item in out or []
             if isinstance(item, dict) and item.get("piid") == _OBJECT_NAME_PIID),
            None,
        )
        return *_read_object_name(value, missing="no_object_name"), None

    async def _ask(self: Self, call: Awaitable[ApiReply]) -> ApiReply | LookupAnswer:
        """A lookup's reply, or why it failed. A session or login failure is left to the cloud session."""
        try:
            return await call
        except FailedConnectionException as err:
            return _error_reason(err), None, err
        except XiaomiCloudMapExtractorException:
            raise
        except Exception as err:
            return _error_reason(err), None, None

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
        # An unchanged object and key is an unchanged file, unless the history dates it anew (`_remember`).
        if self._object_path is not None and self._enc_key:
            return (self._object_path, hashlib.sha256(self._enc_key.encode("utf-8")).digest())
        return None
