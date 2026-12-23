"""Xiaomi-branded vacuums built by Dreame: the Xiaomi map format in the config entry, the Dreame map protocol.

#188: the Xiaomi Robot Vacuum X20+ (`xiaomi.vacuum.c102gl`) is read with the Xiaomi map format, and its
config entries keep it, but its spec has no Xiaomi map property. The Xiaomi class therefore asked for
map "0", which the cloud does not have. Its spec (urn:miot-spec-v2:device:vacuum:0000A006:xiaomi-c102gl:1)
has the Dreame map service 6 instead:

- property 3 `object-name` (notify only) announces each map upload as `"<uid>/<did>/<name>,<key>"` (the
  key is missing on an unencrypted upload). The cloud keeps its history, newest first.
- action 1 `map-req`, with property 2 `frame-info` as its input, asks for an I-frame. Its answer lists
  `object-name` among its out properties.

The history alone says which upload is newest, and an upload is its name, key and time together (a name
can be used again). A map request only makes the vacuum upload; the object it names, which nothing dates,
gives the first map when the history gives none. Home Assistant's clock never orders uploads.

The object is served by `get_interim_file_url_pro` (or `get_interim_file_url`). It holds the Dreame
I-frame, zlib-compressed and AES-CBC encrypted with sha256(key)[:32] and an IV fixed per model, as on the
models in `DreameMapDataParser.IVs`.
"""

from __future__ import annotations

import hashlib
import json
import logging
import time
from collections.abc import Awaitable, Hashable
from statistics import median_low
from typing import Any, Final, NamedTuple, Self

from .base import vacuum_base
from .base.cloud_run_state import CloudRunState, CloudRunStateProperty
from .base.model import VacuumConfig
from .base.vacuum_base import NOT_UPLOADED_REASK, MapDownload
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
# Why a lookup got no usable answer, and the outage when Xiaomi was out of reach.
type LookupFailure = tuple[str, FailedConnectionException | None]


class Upload(NamedTuple):
    path: str
    key: str | None
    at: int | None  # when it was uploaded, by Xiaomi's time; None when Xiaomi gave none

    def is_named(self: Self, other: Upload | ObjectName) -> bool:
        return self[:2] == other[:2]

    def is_same(self: Self, other: Upload) -> bool:
        return self.is_named(other) and (self.at is None or other.at is None or self.at == other.at)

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
# What `get_map_name` returns when the history is empty and the vacuum, if asked, named no object
# (`missing_map_names`): the update asks again while a map is needed, and the `map_not_uploaded` repair
# counts it. Never a real name, the last segment of a "<uid>/<did>/<name>" path.
NOT_UPLOADED: Final = "<not uploaded>"
# Uploads known to be older than the one shown; the history itself lists 5.
_REMEMBERED_UPLOADS = 50
# A history time above this is in milliseconds: in seconds it would be past the year 5000.
_MILLISECONDS = 100_000_000_000
# What the vacuum's answer to a map request says when it took the request.
_REQUEST_ACCEPTED = ("ok", "no_object_name", "unreadable_name")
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


def _uploads(entries: list[Any]) -> list[Upload]:
    """The readable uploads of a history, newest first."""
    uploads: list[Upload] = []
    for entry in entries:
        named = parse_object_name(entry.get("value")) if isinstance(entry, dict) else None
        if named is not None:
            at = _code(entry.get("time"))
            uploads.append(Upload(*named, at // 1000 if at is not None and at > _MILLISECONDS else at))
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
        # The upload shown, and those known to be older: listed below it, or shown before it.
        self._shown: Upload | None = None
        self._older: list[Upload] = []
        # Whether the shown upload came from a map request and the history has not listed it yet.
        self._unlisted = False
        # Whether the last update failed, or drew an upload below the newest.
        self._retry = False
        # Whether the update before could not draw an upload it wanted to.
        self._failed_before = False
        self._start_update(needed=False)

    def _start_update(self: Self, *, needed: bool) -> None:
        self._needed = needed
        self._asked = False
        self._listing: list[Upload] = []
        self._history_reason = ""
        self._history_outage: FailedConnectionException | None = None
        self._request_reason = ""
        self._request_unchecked = False
        self._request_outage: FailedConnectionException | None = None
        self._requested: ObjectName | None = None
        self._tried: list[Upload] = []
        self._next: list[Upload] = []
        self._failed_upload = ""
        self._lookup_failure = ""

    def _iv_source(self: Self) -> str:
        return "xiaomi_dreame"

    async def get_map(self: Self, *, map_needed: bool = False) -> MapDownload:
        self._failed_before = bool(self._failed_upload)
        self._start_update(needed=map_needed or self._retry)
        self.newer_map_failure = None
        self._retry = True
        download: MapDownload | None = None
        while download is None:
            try:
                download = await super().get_map(map_needed=map_needed)
            except MapNotUploadedException:
                raise  # the connector records it
            except (MapNameLookupFailedException, FailedConnectionException):
                self._record_name()
                raise
            except (FailedMapDownloadException, FailedMapParseException) as err:
                # Xiaomi does not have that upload (yet, or any more), or it cannot be read.
                failure = "unreadable" if isinstance(err, FailedMapParseException) else "unavailable"
                self._failed_upload = self._failed_upload or f"{self._source()}_upload_{failure}"
                if not await self._find_next():
                    self._record_name()
                    raise
        self._record_name()
        return download

    def map_shown(self: Self) -> None:
        # Only now: an update whose map was not rendered leaves the one shown before, or none, as it was.
        self._retry = bool(self._failed_upload)
        drawn = self._tried[-1]
        if drawn == self._shown:
            self.newer_map_failure = self._why_no_newer_map()
        else:
            before = [self._shown] if self._shown is not None else []
            self._shown = drawn
            self._unlisted = drawn not in self._listing
            self._older = before + self._older
            self._remember_older(self._listing if self._unlisted else self._listing[self._listing.index(drawn) + 1:])

    def _why_no_newer_map(self: Self) -> str | None:
        if self._failed_upload:
            return "map_parse_failed" if self._failed_upload.endswith("_unreadable") else "map_download_failed"
        if self._request_reason not in ("", *_REQUEST_ACCEPTED):
            return "map_request_failed"
        return "map_download_failed" if self._request_unchecked else None

    def _remember_older(self: Self, listed: list[Upload]) -> None:
        known = [old for old in self._older if not any(map(old.is_same, [*self._listing, *self._tried[-1:]]))]
        self._older = (listed + known)[:_REMEMBERED_UPLOADS]

    async def get_map_name(self: Self) -> str | None:
        if not self._next:
            self._start_update(needed=self._needed)
            await self._read_history()
            if self._history_reason not in ("ok", "empty") or (self._listing and self._newer() is None):
                await vacuum_base.reask_sleep(NOT_UPLOADED_REASK[0])
                await self._reread_history()  # one bad answer is not a failed update
            if not await self._find_next():
                return self._no_upload()
        upload = self._next.pop(0)
        self._tried.append(upload)
        self._object_path, self._enc_key = upload.path, upload.key
        return upload.path.rsplit("/", 1)[-1]

    async def _find_next(self: Self) -> bool:
        """Whether there is an upload to draw (`_next`): the newest one not tried, else the one shown.

        Not the one shown when newer ones could not be drawn in the last update either: that update fails.
        """
        if self._next:
            return True
        newer = self._newer()
        self._next = [upload for upload in newer or [] if upload not in self._tried]
        readable = self._history_reason in ("ok", "empty")
        if not self._next and not self._asked and (self._shown is None or (self._needed and readable)):
            await self._request_upload()
            newer = self._newer()
            self._next = [upload for upload in newer or [] if upload not in self._tried]
        if self._next:
            return True
        if self._shown is None:
            if self._requested is not None and (upload := Upload(*self._requested, None)) not in self._tried:
                self._next = [upload]
        elif self._failed_upload and self._failed_before:
            return False
        elif self._shown not in self._tried and self._history_reason == "ok" and newer is not None and (
            not newer or any(upload.is_named(self._shown) for upload in self._listing)
        ):
            self._next = [self._shown]
        return bool(self._next)

    def _newer(self: Self) -> list[Upload] | None:
        """The listed uploads newer than the one shown, newest first; None when the answer is an older one."""
        shown, listing = self._shown, self._listing
        if shown is None:
            return listing
        for index, upload in enumerate(listing):
            if None in (upload.at, shown.at) and any(
                above.at is not None and above in self._older for above in listing[:index]
            ):
                continue  # listed below an older one: it can be an earlier use of the shown one's name
            if upload.is_named(shown) and shown.at is None and upload.at is not None:
                return listing[:index + 1]  # dated since: its name can have been used again
            if upload.is_same(shown):
                self._unlisted = False
                self._remember_older(listing[index + 1:])
                return listing[:index]
        known = next((i for i, upload in enumerate(listing) if self._is_older(upload, shown)), len(listing))
        newer = listing[:known]
        if not newer:
            return [] if self._unlisted else None
        times = [upload.at for upload in newer if upload.at is not None]
        if shown.at is None or not times or max(times) >= shown.at:
            return newer
        # Dated before the one shown: an older answer, which would list an upload known as older. A full
        # answer that lists none came after all of them, and the shown one is dated wrong. The middle times
        # tell, as single uploads can be dated wrong.
        older_times = [old.at for old in self._older if old.at is not None][:_OBJECT_NAME_HISTORY_LIMIT]
        is_full = known == len(listing) == len(times) >= _OBJECT_NAME_HISTORY_LIMIT
        moved_on = is_full and older_times and median_low(times) > median_low(older_times)
        return newer if moved_on else None

    def _is_older(self: Self, upload: Upload, shown: Upload) -> bool:
        """Whether the upload is known to be older than the one shown."""
        dated_later = upload.at is not None and shown.at is not None and upload.at > shown.at
        return any(upload.is_same(old) and not (dated_later and old.at is None) for old in self._older)

    async def _request_upload(self: Self) -> None:
        """Asks the vacuum to upload its map, and reads the history again, for a few seconds when it named an upload.

        `map_request` in the health record says whether it did: whether this model's requested uploads
        reach the history at all is not known (#188).
        """
        self._asked = True
        before, had_history = self._listing, self._history_reason in ("ok", "empty")
        is_current = had_history and self._newer() is not None
        self._request_reason, self._requested, self._request_outage = await self._object_name_from_map_request()
        if self._request_reason not in _REQUEST_ACCEPTED:
            self._record_health("map_request", "failed", self._request_reason)
            return
        readable = is_new = False
        newer: list[Upload] | None = None
        for wait in (0.0, *NOT_UPLOADED_REASK) if had_history else ():
            if wait:
                await vacuum_base.reask_sleep(wait)
            readable = await self._reread_history()
            newer = self._newer()
            is_new = any(not any(map(upload.is_same, before)) for upload in newer or [])
            if not readable or is_new or self._requested is None:
                break
        self._request_unchecked = not readable
        # No verdict from an answer that is missing or older than the map shown.
        is_judged = is_current and readable and newer is not None
        reason = "history_unavailable" if not is_judged else "new_upload" if is_new else "no_new_upload"
        named = None if self._request_reason == "unreadable_name" else self._requested is not None
        status: StageStatus = "ok" if is_new and is_judged else "degraded"
        self._record_health("map_request", status, reason, {"named_upload": named})

    async def _reread_history(self: Self) -> bool:
        """Whether the history could be read again; what it said before stands when not."""
        before = self._history_reason, self._listing, self._history_outage
        await self._read_history()
        if self._history_reason == "ok" or (self._history_reason == "empty" and before[0] != "ok"):
            return True
        self._history_reason, self._listing, self._history_outage = before
        return False

    def _no_upload(self: Self) -> str:
        if self._history_reason == "empty" and self._request_reason in ("", "no_object_name"):
            return NOT_UPLOADED  # the connector records it
        history = "older_answer" if self._history_reason == "ok" else self._history_reason
        self._lookup_failure = history
        _LOGGER.debug("The %s map name could not be looked up (history: %s, map request: %s)",
                      self.model, history, self._request_reason or "not sent")
        if self._history_outage is not None and (not self._asked or self._request_outage is not None):
            raise self._history_outage  # the cloud is out of reach
        raise MapNameLookupFailedException()

    def _source(self: Self) -> str:
        """Where the upload being drawn was named."""
        upload = self._tried[-1]
        return "history" if upload in self._listing or (upload == self._shown and not self._unlisted) else "vacuum"

    def _record_name(self: Self) -> None:
        """Once per update: the upload drawn, the last one tried, or why there is none."""
        if not self._tried:
            self._record_health("map_name", "failed", "lookup_failed", {"history": self._lookup_failure})
            return
        upload = self._tried[-1]
        detail: dict[str, Any] = {
            "mode": "history_6_3" if self._source() == "history" else "action_6_1",
            "encrypted": upload.key is not None,
        }
        if self._history_reason != "ok":
            detail["history"] = self._history_reason
        if upload.at is not None:
            detail["upload_age_s"] = int(time.time() - upload.at)
        if self._failed_upload:
            self._record_health("map_name", "degraded", self._failed_upload, detail)
        else:
            self._record_health("map_name", "ok", "ok", detail)

    async def _read_history(self: Self) -> None:
        """Reads `_listing`, `_history_reason` and the outage when Xiaomi was out of reach."""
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
        self._listing, self._history_outage = [], None
        reply = await self._ask(self._client.call_api(url, params))
        if not isinstance(reply, ApiReply):
            self._history_reason, self._history_outage = reply
            return
        entries = path_extractor(reply.result, "result")
        if (refusal := _refusal(reply)) is not None:
            self._history_reason = refusal
        elif not isinstance(entries, list):
            self._history_reason = "unreadable"
        elif not entries:
            self._history_reason = "empty"
        elif not isinstance(entries[0], dict) or "value" not in entries[0]:
            self._history_reason = "unreadable_name"
        else:
            self._history_reason, newest = _read_object_name(entries[0]["value"], missing="empty")
            if newest is not None:  # never the next one, whose map is out of date
                self._listing = _uploads(entries)

    async def _object_name_from_map_request(
        self: Self,
    ) -> tuple[str, ObjectName | None, FailedConnectionException | None]:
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
            reason, outage = reply
            return reason, None, outage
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

    async def _ask(self: Self, call: Awaitable[ApiReply]) -> ApiReply | LookupFailure:
        """A lookup's reply, or why it failed. A session or login failure is left to the cloud session."""
        try:
            return await call
        except FailedConnectionException as err:
            return _error_reason(err), err
        except XiaomiCloudMapExtractorException:
            raise
        except Exception as err:
            return _error_reason(err), None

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
        # The same upload is an unchanged file; without a key and a time, a name used again looks the same.
        if not self._tried or (upload := self._tried[-1]).path != self._object_path:
            return None
        if upload.key is None and upload.at is None:
            return None
        key = hashlib.sha256((upload.key or "").encode("utf-8")).digest()
        return upload.path, key, upload.at
