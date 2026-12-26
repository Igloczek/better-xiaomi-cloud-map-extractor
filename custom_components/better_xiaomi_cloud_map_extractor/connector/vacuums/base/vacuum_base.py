import asyncio
import hashlib
import logging
import time
from abc import ABC, abstractmethod
from collections.abc import Awaitable, Callable, Hashable
from dataclasses import dataclass
from typing import Self, Any

from vacuum_map_parser_base.map_data import MapData
from vacuum_map_parser_base.map_data_parser import MapDataParser

from .lan import IdleDebounce, call_lan
from .model import VacuumConfig, VacuumApi
from ...health import HealthRecorder, MapNameAnswer, StageStatus, http_failure_reason
from ...utils.exceptions import (
    FailedMapDownloadException,
    FailedMapParseException,
    InvalidDeviceTokenException,
    MapNotUploadedException,
    VacuumRefusedCommandException,
    VacuumUnreachableException,
    redact_device_id,
)
from ...xiaomi_cloud.client import FileDownload, XiaomiCloudClient

_LOGGER = logging.getLogger(__name__)

# A vacuum that answers it has not uploaded its map (a Roborock's "retry": the upload is under way) is
# asked again after each of these waits (seconds) within the same update while a map is needed, and the
# map is downloaded as soon as it is named. Upstream re-asked up to 10 times for up to about 1.5 minutes
# (#117 removed that); a few seconds keep the update short while a healthy upload completes (#135).
NOT_UPLOADED_REASK = (0.5, 1.0, 2.0)
# The wait between re-asks; tests replace it to move a frozen clock instead of sleeping.
_reask_sleep: Callable[[float], Awaitable[None]] = asyncio.sleep


@dataclass
class MapUpdateTimings:
    """Per-step timings (ms) and cache-skip flags for one map update."""

    name_ms: float = 0.0
    url_ms: float = 0.0
    download_ms: float = 0.0
    parse_ms: float = 0.0
    render_ms: float = 0.0
    total_ms: float = 0.0
    unchanged: bool = False
    skipped_download: bool = False
    skipped_parse: bool = False
    skipped_render: bool = False


@dataclass(frozen=True, slots=True)
class MapDownload:
    """What one `get_map` returns: the parsed map, the raw map it came from, and how long each step took."""

    map_data: MapData
    raw_map_data: bytes
    timings: MapUpdateTimings


class BaseXiaomiCloudVacuum(ABC):
    model: str
    _client: XiaomiCloudClient
    _server: str | None
    _user_id: int
    _device_id: str
    # Whether the vacuum answered on the local network at the last should_update_map; None when it
    # was not asked (vendors whose maps and status come only from the cloud).
    lan_reachable: bool | None = None
    # Whether the vendor reads a map signal (`map_signal`); its empty read is then recorded as degraded.
    has_map_signal: bool = False
    # Whether the map needs the vacuum on the local network (a Roborock names its map there, or through
    # the cloud when that answers instead): a status read the LAN cannot answer is then a failure and
    # the map waits, instead of following the cloud.
    map_needs_lan: bool = False

    def __init__(self: Self, vacuum_config: VacuumConfig) -> None:
        self.model = vacuum_config.model
        self._client = vacuum_config.client
        self._server = vacuum_config.server
        self._user_id = vacuum_config.device_info.user_id
        self._device_id = vacuum_config.device_id
        self._health: HealthRecorder | None = vacuum_config.health
        self._active_timings: MapUpdateTimings | None = None
        self._last_download_key: Hashable | None = None
        self._last_parse_key: bytes | None = None
        self._last_map_data: MapData | None = None
        self._last_raw_map_data: bytes | None = None
        self._last_download_had_url: bool = True
        # What the last download and the last map URL call of this vacuum returned when they failed,
        # read by `_download_failure` and `_api_error_code` right after them (the update holds a lock).
        self._last_download: FileDownload | None = None
        self._last_api_code: int | None = None
        self._idle = IdleDebounce()
        # Whether the vendor recorded the map name's outcome during the current `get_map`.
        self._map_name_recorded = False

    @property
    def map_blocked_off_lan(self: Self) -> bool:
        """The vacuum did not answer on the local network during this update and its map needs it: the
        map waits (no download while idle, failures left to the LAN repair)."""
        return self.map_needs_lan and self.lan_reachable is False

    def begin_update(self: Self) -> None:
        """Forgets what the last update learned about how the vacuum is reached (the connector calls it
        at the start of every update, forced ones too)."""
        self.lan_reachable = None

    @property
    def lan_explains_map_failure(self: Self) -> bool:
        """A failed download during this update is the LAN repair's to explain (issues.py, coordinator.py):
        the vacuum did not answer on the local network."""
        return self.lan_reachable is False

    def _loggable(self: Self, text: Any) -> str:
        """`text` for a log line: users paste debug logs into public issues, so without the device id."""
        return redact_device_id(str(text), self._device_id)

    def _record_health(
        self: Self,
        stage: str,
        status: StageStatus,
        reason: str,
        detail: dict[str, Any] | None = None,
    ) -> None:
        if stage == "map_name":
            self._map_name_recorded = True
        if self._health is not None:
            self._health.record(stage, status, reason, detail)

    def _map_name_answer(self: Self, map_name: str | None) -> MapNameAnswer:
        """What a `get_map_name` answer says: a map to download, the vacuum saying it has not uploaded
        one (a value in `missing_map_names`), or no usable answer."""
        if self.has_map_name(map_name):
            return "named"
        if map_name is not None and map_name in self.missing_map_names:
            return "not_uploaded"
        return "no_answer"

    def _record_lan_run_state(
        self: Self,
        status: StageStatus,
        reason: str,
        *,
        moving: bool | None,
        status_code: int | None,
        lan_reachable: bool,
        error_type: str | None = None,
    ) -> None:
        """Record `run_state` for a status read over the local network."""
        detail: dict[str, Any] = {
            "source": "lan",
            "moving": moving,
            "status_code": status_code,
            "lan_reachable": lan_reachable,
        }
        if error_type is not None:
            detail["error_type"] = error_type
        self._record_health("run_state", status, reason, detail)

    async def _download(self: Self, url: str | None) -> bytes | None:
        """Downloads a file the cloud handed out; why it failed is kept for `_download_failure`."""
        download = await self._client.download_file(url)
        self._last_download = download
        return download.data

    async def _call_api(self: Self, url: str, params: dict[str, str]) -> Any:
        """An encrypted API call; the error code Xiaomi answered with is kept for `_api_error_code`."""
        reply = await self._client.call_api(url, params)
        self._last_api_code = reply.api_code
        return reply.result

    async def _lan[T](self: Self, func: Callable[..., T], *args: Any) -> T:
        """`call_lan` keeping `lan_reachable`: True once the vacuum answers, False when it does not. A
        refused token leaves it as it was: the vacuum answered, only not to this token."""
        try:
            result = await call_lan(func, *args)
        except VacuumRefusedCommandException:
            self.lan_reachable = True
            raise
        except VacuumUnreachableException:
            self.lan_reachable = False
            raise
        self.lan_reachable = True
        return result

    async def _lan_status[T](self: Self, read: Awaitable[T]) -> T:
        """`read`, a status read on the LAN, recording `run_state` when it fails; the failure is raised.

        Without an answer the vacuum is not moving when `map_needs_lan`, and unknown otherwise (the map
        keeps following the cloud). Unknown too when it answered but refused the command.
        """
        moving = False if self.map_needs_lan else None
        try:
            return await read
        except InvalidDeviceTokenException:
            self._record_lan_run_state(
                "failed", "invalid_token", moving=moving, status_code=None, lan_reachable=False
            )
            raise
        except VacuumUnreachableException as err:
            answered = isinstance(err, VacuumRefusedCommandException)
            self._record_lan_run_state(
                "failed" if self.map_needs_lan else "degraded",
                "command_refused" if answered else "lan_unreachable",
                moving=None if answered else moving,
                status_code=None,
                lan_reachable=answered,
                error_type=err.error_type,
            )
            raise

    def _moving_from_status(self: Self, status_code: int, *, idle: bool) -> bool:
        """Whether the map follows the vacuum after a status read on the LAN (`IdleDebounce`)."""
        moving = self._idle.read(idle=idle)
        self._record_lan_run_state("ok", "ok", moving=moving, status_code=status_code, lan_reachable=True)
        return moving

    def _download_failure(self: Self) -> tuple[str, dict[str, Any]]:
        """Why the last download returned nothing, read right after it (the update holds a lock)."""
        download = self._last_download
        return http_failure_reason(
            download.http_status if download is not None else None,
            download.error_type if download is not None else None,
        )

    def _api_error_code(self: Self, api_response: Any) -> int | None:
        """The error code of a failed cloud call: from its response, else the one the last call returned."""
        for code in (
            api_response.get("code") if isinstance(api_response, dict) else None,
            self._last_api_code,
        ):
            if isinstance(code, int) and not isinstance(code, bool):
                return code
        return None

    def _parse_health_detail(self: Self) -> dict[str, Any]:
        """Vendor-specific redacted detail merged into `map_parse` on success."""
        return {}

    @staticmethod
    @abstractmethod
    def vacuum_platform() -> VacuumApi:
        pass

    async def should_update_map(self: Self) -> bool | None:
        """Whether the vacuum may have a new map: True while it moves, False while it is idle.

        None when the vacuum cannot tell (no status on the local network); the connector then
        downloads less often once the map stops changing.
        """
        return None

    async def map_signal(self: Self) -> Hashable | None:
        """A value read without downloading the map that changes when an idle vacuum's map changes.

        Another map, rooms or no-go zones edited in the Xiaomi Home app while the vacuum stands still.
        Read once a minute while `should_update_map` says the vacuum is idle; None when the vendor has
        no such value or the vacuum answered without one. Raises `LAN_FAILURES` when the read fails on the local
        network, which the connector records; the shown map then stays until the vacuum moves or the hourly check.
        """
        return None

    @property
    @abstractmethod
    def map_data_parser(self: Self) -> MapDataParser:
        pass

    def decode_and_parse(self: Self, raw_map: bytes) -> MapData:
        # The parser packages raise whatever their decompression or decoding hits (zlib, gzip,
        # struct, an index past the end); each is a map that could not be read.
        try:
            decoded_map = self.map_data_parser.unpack_map(raw_map)
            return self.map_data_parser.parse(decoded_map)
        except FailedMapParseException:
            raise
        except Exception as err:
            self._record_health("map_parse", "failed", "parse_failed", {"error_type": type(err).__name__})
            _LOGGER.debug("Failed to read the %s map (%s)", self.model, type(err).__name__)
            raise FailedMapParseException() from err

    @abstractmethod
    async def get_map_url(self: Self, map_name: str) -> str | None:
        pass

    async def get_map_name(self: Self) -> str | None:
        return "0"

    # Names a vendor's get_map_name gives when the vacuum has no map object to download.
    missing_map_names: frozenset[str] = frozenset()

    def has_map_name(self: Self, map_name: str | None) -> bool:
        return bool(map_name) and map_name not in self.missing_map_names

    async def _prepare_get_map(self: Self) -> None:
        """Vendor hook called before get_map_name (e.g. reading MIoT state and live pose/path)."""
        return None

    def _download_cache_key(self: Self, map_name: str | None) -> Hashable | None:
        """A key that provably identifies the cloud object version without downloading it, or None."""
        return None

    def _parse_cache_extra(self: Self) -> bytes:
        """Extra inputs outside raw_map_data that affect decode_and_parse."""
        return b""

    def _parse_cache_key(self: Self, raw_map_data: bytes) -> bytes:
        digest = hashlib.sha256(raw_map_data)
        extra = self._parse_cache_extra()
        if extra:
            digest.update(b"\x00")
            digest.update(extra)
        return digest.digest()

    def _on_map_cache_hit(self: Self) -> None:
        """Vendor hook called when get_map returns a cached MapData."""
        return None

    async def _ask_map_name(self: Self) -> tuple[str | None, MapNameAnswer]:
        """One map-name request, counted in the health record unless the vacuum said "not uploaded"
        (the caller counts that, knowing whether it is asked again or the shown map stays)."""
        self._map_name_recorded = False
        try:
            map_name = await self.get_map_name()
        except Exception:
            if self._health is not None:
                self._health.record_map_name_request("no_answer")
            raise
        answer = self._map_name_answer(map_name)
        if self._health is not None and answer != "not_uploaded":
            self._health.record_map_name_request(answer)
        return map_name, answer

    async def get_map(self: Self, *, map_needed: bool = False) -> MapDownload:
        """Download, parse and cache the map.

        `map_needed`: the vacuum moves, no map is shown, or "Force map update" was pressed; a "not
        uploaded" answer is then asked again within this update (`NOT_UPLOADED_REASK`).
        """
        timings = MapUpdateTimings()
        self._active_timings = timings
        total_start = time.perf_counter()
        try:
            name_start = time.perf_counter()
            await self._prepare_get_map()
            _LOGGER.debug("Getting map name...")
            map_name, answer = await self._ask_map_name()
            for wait in NOT_UPLOADED_REASK if map_needed else ():
                if answer != "not_uploaded":
                    break
                # The last "not uploaded" of an update is counted by the connector, which knows whether
                # the shown map stays; one followed by another request is a needed answer.
                if self._health is not None:
                    self._health.record_map_name_request("not_uploaded")
                _LOGGER.debug("The %s has not uploaded its map yet, asking again in %.1f s", self.model, wait)
                await _reask_sleep(wait)
                map_name, answer = await self._ask_map_name()
            timings.name_ms = max(
                0.0,
                (time.perf_counter() - name_start) * 1000 - timings.url_ms - timings.download_ms,
            )
            _LOGGER.debug("Got map name: \"%s\".", self._loggable(map_name))

            download_key = self._download_cache_key(map_name)
            if (
                download_key is not None
                and download_key == self._last_download_key
                and self._last_map_data is not None
                and self._last_raw_map_data is not None
            ):
                _LOGGER.debug("Map object unchanged, skipping download and parse.")
                timings.unchanged = True
                timings.skipped_download = True
                timings.skipped_parse = True
                self._last_map_data.map_name = map_name
                self._on_map_cache_hit()
                self._record_health("map_download", "skipped", "cache_hit")
                self._record_health("map_parse", "skipped", "cache_hit")
                return MapDownload(self._last_map_data, self._last_raw_map_data, timings)

            if answer != "named":
                # No object to ask the cloud a URL for: the URL call could only fail. The connector
                # records it once, knowing whether the shown map stays; a vendor that recorded why it
                # has no answer (off the LAN, no response) keeps that record.
                _LOGGER.debug("No map name from the %s, skipping the download", self.model)
                raise MapNotUploadedException(explicit=answer == "not_uploaded", recorded=self._map_name_recorded)
            _LOGGER.debug("Downloading map...")
            self._last_download_had_url = True
            raw_map_data = await self.get_raw_map_data(map_name)
            if raw_map_data is None:
                if not self._last_download_had_url:
                    self._record_health("map_download", "failed", "no_url")
                else:
                    reason, detail = self._download_failure()
                    self._record_health("map_download", "failed", reason, detail)
                _LOGGER.debug("FailedMapDownloadException")
                raise FailedMapDownloadException()
            self._record_health("map_download", "ok", "ok", {"http_status": 200, "bytes": len(raw_map_data)})
            _LOGGER.debug("Downloaded raw map: \"%d\".", len(raw_map_data))

            parse_key = self._parse_cache_key(raw_map_data)
            if parse_key == self._last_parse_key and self._last_map_data is not None:
                _LOGGER.debug("Raw map unchanged, skipping parse.")
                timings.unchanged = True
                timings.skipped_parse = True
                self._last_map_data.map_name = map_name
                self._last_raw_map_data = raw_map_data
                self._last_download_key = download_key
                self._on_map_cache_hit()
                self._record_health("map_parse", "skipped", "cache_hit")
                return MapDownload(self._last_map_data, raw_map_data, timings)

            _LOGGER.debug("Parsing map...")
            parse_start = time.perf_counter()
            map_data = await asyncio.to_thread(self.decode_and_parse, raw_map_data)
            timings.parse_ms = (time.perf_counter() - parse_start) * 1000
            if map_data is None or map_data.image is None:
                self._record_health("map_parse", "failed", "empty_image")
                _LOGGER.debug("The %s map parsed to nothing", self.model)
                raise FailedMapParseException()
            self._record_health(
                "map_parse",
                "ok",
                "ok",
                {
                    "rooms_count": len(map_data.rooms) if map_data.rooms else 0,
                    "has_path": bool(map_data.path and map_data.path.path),
                    "has_vacuum_position": map_data.vacuum_position is not None,
                    "has_charger": map_data.charger is not None,
                    **self._parse_health_detail(),
                },
            )
            _LOGGER.debug("Parsed map: (%d x %d)", map_data.image.dimensions.height, map_data.image.dimensions.width)
            map_data.map_name = map_name
            self._last_map_data = map_data
            self._last_raw_map_data = raw_map_data
            self._last_parse_key = parse_key
            self._last_download_key = download_key
            return MapDownload(map_data, raw_map_data, timings)
        finally:
            timings.total_ms = (time.perf_counter() - total_start) * 1000
            self._active_timings = None

    async def get_raw_map_data(self: Self, map_name: str | None) -> bytes | None:
        if map_name is None:
            self._last_download_had_url = False
            return None
        t0 = time.perf_counter()
        map_url = await self.get_map_url(map_name)
        t1 = time.perf_counter()
        self._last_download_had_url = map_url is not None
        raw = await self._download(map_url)
        t2 = time.perf_counter()
        if self._active_timings is not None:
            self._active_timings.url_ms += (t1 - t0) * 1000
            self._active_timings.download_ms += (t2 - t1) * 1000
        return raw

    def additional_data(self: Self) -> dict[str, Any]:
        return {}
