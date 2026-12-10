"""The map update: when to download the map, and what its status is.

The cloud session it downloads with is kept working by `cloud_session.CloudSession`; the vendor class
that downloads and parses the map is picked from `platforms.AVAILABLE_VACUUM_PLATFORMS`.
"""
import asyncio
import dataclasses
import hashlib
import logging
import time
from collections.abc import Callable, Hashable
from datetime import datetime, timedelta
from enum import Enum, auto
from typing import Self

from aiohttp import ClientError, ClientSession

from .cloud_session import CloudSession, SessionSaver
from .health import HealthRecorder, StageStatus, UpdateKind
from .model import (
    XiaomiCloudMapExtractorData,
    XiaomiCloudMapExtractorConnectorConfiguration,
    XiaomiCloudMapExtractorConnectorStatus
)
from .platforms import AVAILABLE_VACUUM_PLATFORMS
from .utils import to_image
from .utils.exceptions import (
    CaptchaRequiredException,
    DeviceNotFoundException,
    FailedConnectionException,
    RetryLaterException,
    InvalidCredentialsException,
    SessionExpiredException,
    InvalidDeviceTokenException,
    TwoFactorAuthRequiredException,
    FailedLoginException,
    FailedMapDownloadException,
    FailedMapParseException,
    MapNotUploadedException,
    MapSavingDisabledException,
    EncryptedMapUnsupportedException,
)
from .vacuums.base.model import VacuumConfig, VacuumApi
from .vacuums.base.vacuum_base import BaseXiaomiCloudVacuum, MapUpdateTimings
from .vacuums.vacuum_unsupported import UnsupportedCloudVacuum
from .xiaomi_cloud.connector import (
    XiaomiCloudDeviceInfo,
    XiaomiCloudConnectorConfig,
)

_LOGGER = logging.getLogger(__name__)

# A vacuum that cannot report whether it moves (no status over the local network) gets its map
# downloaded every update only while the map changes. After this many identical downloads it is
# checked once per UNCHANGED_MAP_CHECK_INTERVAL until it changes again (upstream #764, #719).
UNCHANGED_MAP_DOWNLOADS = 3
UNCHANGED_MAP_CHECK_INTERVAL = timedelta(minutes=1)
# A vacuum that reports it is idle or docked is not downloaded every minute: a download costs cloud
# calls and parsing, and makes a Roborock upload its map. A map edited in the Xiaomi Home app meanwhile
# (another map, rooms, no-go zones) is noticed from the vendor's map signal, a few properties read
# without downloading (`BaseXiaomiCloudVacuum.map_signal`) once per MAP_SIGNAL_CHECK_INTERVAL. A changed
# signal is followed by up to UNCHANGED_MAP_DOWNLOADS downloads until the map changes (the vacuum
# uploads the edited map after the property changes). A signal that changes NOISY_SIGNAL_CHANGES times
# without the map changing is ignored until restart. Every idle vacuum is still downloaded once per
# IDLE_MAP_CHECK_INTERVAL, for what no signal shows; "Force map update" downloads at once.
MAP_SIGNAL_CHECK_INTERVAL = timedelta(minutes=1)
NOISY_SIGNAL_CHANGES = 3
IDLE_MAP_CHECK_INTERVAL = timedelta(hours=1)
# A download that failed while the vacuum is idle (a short Xiaomi Cloud outage) is tried again after
# this long, not at the next hourly check: the map and its status come back, and a failure that keeps
# happening reaches the repair from real attempts.
FAILED_MAP_RETRY_INTERVAL = timedelta(minutes=1)
# A download that keeps failing (no map uploaded, a map file the cloud refuses, a vacuum without a
# state whose map fails) is not tried at every update: after FAILURE_BACKOFF_AFTER failures in a row the
# next attempt waits FAILURE_BACKOFF[0], every later one FAILURE_BACKOFF[1]. A working download or
# "Force map update" ends the wait. Only the first failure and the recovery are logged above DEBUG. A
# failure because the vacuum does not answer on the LAN is not counted: the LAN repair counts updates.
FAILURE_BACKOFF_AFTER = 3
FAILURE_BACKOFF = (timedelta(minutes=1), timedelta(minutes=5))


class _OnFailure(Enum):
    RAISE = auto()
    KEEP_MAP = auto()  # the update returns the cached map with the failure as its status
    KEEP_SHOWN_MAP = auto()  # the same while a map is shown; without one the update fails


Status = XiaomiCloudMapExtractorConnectorStatus
# Why a map download failed: the status it leaves (None keeps the last one), the outcome the health
# record shows, and whether the update fails. The first matching row wins, so subclasses come first.
_DOWNLOAD_FAILURES: tuple[tuple[type[Exception], Status | None, str | None, _OnFailure], ...] = (
    (DeviceNotFoundException, Status.DEVICE_NOT_FOUND, None, _OnFailure.RAISE),
    (InvalidCredentialsException, Status.INVALID_CREDENTIALS, None, _OnFailure.RAISE),
    (FailedLoginException, Status.FAILED_LOGIN, None, _OnFailure.RAISE),
    (InvalidDeviceTokenException, Status.INVALID_TOKEN, None, _OnFailure.RAISE),
    (TwoFactorAuthRequiredException, Status.TWO_FACTOR_REQUIRED, None, _OnFailure.RAISE),
    (FailedMapDownloadException, Status.FAILED_MAP_DOWNLOAD, None, _OnFailure.KEEP_MAP),
    (FailedMapParseException, Status.FAILED_MAP_PARSING, None, _OnFailure.KEEP_MAP),
    (MapSavingDisabledException, Status.MAP_SAVING_DISABLED, None, _OnFailure.KEEP_SHOWN_MAP),
    (EncryptedMapUnsupportedException, Status.MAP_ENCRYPTED, None, _OnFailure.KEEP_SHOWN_MAP),
    (CaptchaRequiredException, None, "captcha_required", _OnFailure.RAISE),
    (RetryLaterException, None, "login_retry_later", _OnFailure.RAISE),
    (FailedConnectionException, None, "cloud_unavailable", _OnFailure.RAISE),
    (ClientError, None, "cloud_unavailable", _OnFailure.RAISE),
    (TimeoutError, None, "cloud_unavailable", _OnFailure.RAISE),
)


def _download_failure(err: Exception) -> tuple[Status | None, str, _OnFailure]:
    """The status, health outcome and handling of a failed download (`_DOWNLOAD_FAILURES`)."""
    for kind, status, outcome, on_failure in _DOWNLOAD_FAILURES:
        if isinstance(err, kind):
            return status, outcome or (status.name.lower() if status else type(err).__name__), on_failure
    return None, type(err).__name__, _OnFailure.RAISE


class XiaomiCloudMapExtractorConnector:
    _used_api: VacuumApi
    _config: XiaomiCloudMapExtractorConnectorConfiguration
    _cloud: CloudSession
    _vacuum_connector: BaseXiaomiCloudVacuum | None
    _map_cache: XiaomiCloudMapExtractorData
    _status: XiaomiCloudMapExtractorConnectorStatus
    _server: str | None
    _forced_refresh: bool
    _auto_update: bool
    _last_hash: str | None

    def __init__(
        self: Self,
        session_creator: Callable[[], ClientSession],
        config: XiaomiCloudMapExtractorConnectorConfiguration,
        connector_config: XiaomiCloudConnectorConfig | None,
        on_session_changed: SessionSaver | None = None,
    ) -> None:
        self._config = config
        self._health = HealthRecorder()
        # The scheduled update and the refresh button can overlap; one session recovery at a time.
        self._lock = asyncio.Lock()
        self._cloud = CloudSession(session_creator, config, connector_config, on_session_changed, self._health)
        self._vacuum_connector: BaseXiaomiCloudVacuum | None = None
        self._map_cache = XiaomiCloudMapExtractorData()
        self._status: XiaomiCloudMapExtractorConnectorStatus = XiaomiCloudMapExtractorConnectorStatus.UNINITIALIZED
        self._server = self._config.server
        self._used_api = self._config.used_api
        self._forced_refresh = False
        self._auto_update = True
        self._last_hash = None
        self._unchanged_downloads = 0
        self._last_download: datetime | None = None
        self._last_skip_reason: UpdateKind | None = None
        # The map signal the shown map matches, a changed one being followed, and when it was last read.
        self._map_signal: Hashable | None = None
        self._new_map_signal: Hashable | None = None
        self._signal_downloads = 0
        self._signal_misses = 0
        self._last_signal_check: datetime | None = None
        # Downloads that failed in a row, the failure to raise again while waiting (None when the last
        # one only set a status), and whether that run of failures was logged.
        self._failed_downloads = 0
        self._failure: Exception | None = None
        self._failure_logged = False

    @property
    def health(self: Self) -> HealthRecorder:
        return self._health

    async def get_data(self: Self) -> XiaomiCloudMapExtractorData:
        async with self._lock:
            # Whether the vacuum answered on the LAN during this update; None when it was not asked.
            self._map_cache.lan_reachable = None
            self._map_cache.map_requested = False
            self._last_skip_reason = None
            if self._vacuum_connector is not None:
                self._vacuum_connector.lan_reachable = None
            try:
                should_get = await self._should_get_map()
            except Exception as err:
                self._health.record_update("failed", type(err).__name__)
                raise
            if should_get:
                _LOGGER.debug("Downloading new map.")
                self._map_cache.map_requested = True
                await self._get_map()
            else:
                _LOGGER.debug("Using cached map.")
                skip_kind: UpdateKind = self._last_skip_reason or "skipped_idle"
                self._health.record_update(skip_kind, skip_kind)
                if skip_kind == "skipped_failure_backoff" and self._failure is not None:
                    # Nothing new to show: the update keeps failing the way the last attempt did.
                    raise self._failure.with_traceback(None)
            # A copy: the coordinator compares it with the previous one to skip unchanged updates.
            return dataclasses.replace(self._map_cache)

    async def _update(self: Self) -> None:
        await self._cloud.connect()
        try:
            await self._download_map()
        except SessionExpiredException:
            # The serviceToken can stop working before its stored expiration.
            _LOGGER.info("Xiaomi Cloud rejected the session, renewing it")
            await self._cloud.recover()
            await self._download_map()

    async def _download_map(self: Self) -> None:
        if self._vacuum_connector is None or self._status == XiaomiCloudMapExtractorConnectorStatus.UNINITIALIZED:
            _LOGGER.debug("Initializing...")
            await self._initialize()
            _LOGGER.debug("Initialized.")

        total_start = time.perf_counter()
        _LOGGER.debug("Downloading map...")
        map_data, map_raw_data = await self._vacuum_connector.get_map()
        _LOGGER.debug("Downloaded map.")
        if map_data is None:
            raise FailedMapDownloadException()

        timings = getattr(self._vacuum_connector, "last_timings", None)
        reused_image = (
            map_data is self._map_cache.map_data
            and self._map_cache.map_image is not None
        )
        if reused_image:
            render_ms = 0.0
            if isinstance(timings, MapUpdateTimings):
                timings.skipped_render = True
            self._health.record("map_render", "skipped", "cache_hit")
        else:
            render_start = time.perf_counter()
            try:
                self._map_cache.map_image = await asyncio.to_thread(to_image, map_data)
            except Exception as err:
                self._health.record("map_render", "failed", "render_error", {"error_type": type(err).__name__})
                raise
            render_ms = (time.perf_counter() - render_start) * 1000
            dims = getattr(getattr(map_data, "image", None), "dimensions", None)
            self._health.record(
                "map_render",
                "ok",
                "ok",
                {
                    "width": getattr(dims, "width", None),
                    "height": getattr(dims, "height", None),
                    "bytes": len(self._map_cache.map_image) if self._map_cache.map_image else 0,
                },
            )

        self._map_cache.map_data = map_data
        self._map_cache.map_data_raw = map_raw_data
        total_ms = (time.perf_counter() - total_start) * 1000

        if isinstance(timings, MapUpdateTimings):
            timings.render_ms = render_ms
            timings.total_ms = total_ms
            if timings.skipped_download:
                skipped = "download+parse+render" if reused_image else "download+parse"
            elif timings.skipped_parse:
                skipped = "parse+render" if reused_image else "parse"
            else:
                skipped = "none"
            _LOGGER.debug(
                "Map update timings (unchanged=%s, skipped=%s): name=%.1fms url=%.1fms download=%.1fms parse=%.1fms render=%.1fms total=%.1fms",
                timings.unchanged,
                skipped,
                timings.name_ms,
                timings.url_ms,
                timings.download_ms,
                timings.parse_ms,
                timings.render_ms,
                timings.total_ms,
            )

    async def _initialize(self: Self) -> None:
        _LOGGER.debug("Retrieving device info, server: %s", self._config.server)
        try:
            device_details = await self._cloud.cloud_connector.get_device_details(
                self._config.device_id, self._config.server
            )
        except SessionExpiredException:
            self._health.record("device_lookup", "failed", "session_expired", {"server": self._config.server})
            raise
        except Exception as err:
            self._health.record(
                "device_lookup",
                "failed",
                "cloud_unavailable",
                {"server": self._config.server, "error_type": type(err).__name__},
            )
            raise

        if device_details is not None:
            self._server = device_details.server
            _LOGGER.debug("Retrieved device model: %s", device_details.model)
            self._vacuum_connector = self._create_device(device_details)
            _LOGGER.debug("Created device, used api: %s", self._used_api)
            self._status = XiaomiCloudMapExtractorConnectorStatus.OK
            self._health.record(
                "device_lookup",
                "ok",
                "ok",
                {"server": self._server, "platform": str(self._used_api)},
            )
        else:
            _LOGGER.error("Failed to retrieve model")
            self._health.record("device_lookup", "failed", "device_not_found", {"server": self._config.server})
            raise DeviceNotFoundException()

    def retry_after(self: Self) -> float | None:
        """Seconds until a download that keeps failing is tried again; None when the next update tries."""
        if self._failed_downloads < FAILURE_BACKOFF_AFTER or self._last_download is None:
            return None
        wait = FAILURE_BACKOFF[min(self._failed_downloads - FAILURE_BACKOFF_AFTER, len(FAILURE_BACKOFF) - 1)]
        remaining = (self._last_download + wait - datetime.now()).total_seconds()
        return remaining if remaining > 0 else None

    async def _should_get_map(self: Self) -> bool:
        if self._forced_refresh:
            self._forced_refresh = False
            self._failed_downloads = 0
            return True
        if self.retry_after() is not None:
            self._last_skip_reason = "skipped_failure_backoff"
            return False
        if self._vacuum_connector is None or self._map_cache.map_data is None:
            return True
        if not self._auto_update:
            self._last_skip_reason = "skipped_auto_update_off"
            return False
        moving = await self._vacuum_connector.should_update_map()
        self._map_cache.lan_reachable = self._vacuum_connector.lan_reachable
        if moving:
            return True
        if moving is None:
            should = (
                self._unchanged_downloads < UNCHANGED_MAP_DOWNLOADS
                or self._last_download is None
                or datetime.now() - self._last_download >= UNCHANGED_MAP_CHECK_INTERVAL
            )
            if not should:
                self._last_skip_reason = "skipped_unchanged_throttle"
            return should
        should = await self._idle_map_changed()
        if not should:
            self._last_skip_reason = "skipped_idle"
        return should

    async def _idle_map_changed(self: Self) -> bool:
        """Whether an idle vacuum's map may have changed since it was shown."""
        if self._signal_downloads:
            return True  # a changed signal is followed until the map changes
        if await self._map_signal_changed():
            self._signal_downloads = UNCHANGED_MAP_DOWNLOADS
            return True
        if self._map_cache.lan_reachable is False:
            # Not moving because the vacuum did not answer on the LAN (Roborock), where it names its
            # current map: a download would fail. The LAN repair tells the user.
            return False
        if self._last_download is None:
            return True
        since = datetime.now() - self._last_download
        if self._map_cache.status is XiaomiCloudMapExtractorConnectorStatus.FAILED_MAP_DOWNLOAD:
            return since >= FAILED_MAP_RETRY_INTERVAL
        return since >= IDLE_MAP_CHECK_INTERVAL

    async def _map_signal_changed(self: Self) -> bool:
        now = datetime.now()
        if self._signal_misses >= NOISY_SIGNAL_CHANGES:
            return False
        if self._last_signal_check is not None and now - self._last_signal_check < MAP_SIGNAL_CHECK_INTERVAL:
            return False
        self._last_signal_check = now
        signal = await self._vacuum_connector.map_signal()
        if signal is None:
            if type(self._vacuum_connector).map_signal is not BaseXiaomiCloudVacuum.map_signal:
                self._record_map_signal("degraded", "empty")
            return False  # none, or unreadable: the hourly check and the button still work
        if self._map_signal is None:
            # The first idle read after setup, which downloaded the map. Later downloads do not move it,
            # so an edit made while the vacuum moved is not missed: a changed signal is followed instead.
            self._map_signal = signal
            self._record_map_signal("ok", "ok")
            return False
        if signal == self._map_signal:
            self._record_map_signal("ok", "ok")
            return False
        _LOGGER.debug("The map signal changed while the vacuum is idle, downloading the map")
        self._new_map_signal = signal
        self._record_map_signal("ok", "changed")
        return True

    def _record_map_signal(self: Self, status: StageStatus, reason: str) -> None:
        self._health.record(
            "map_signal",
            status,
            reason,
            {"signal_misses": self._signal_misses, "noisy_disabled": self._signal_misses >= NOISY_SIGNAL_CHANGES},
        )

    def _follow_map_signal(self: Self, downloaded: bool) -> None:
        """After a download that followed a changed signal: done once the map changed."""
        if not self._signal_downloads:
            return
        if not downloaded:
            # Failed: the signal stays changed, so it is read and followed again a minute later.
            self._signal_downloads = 0
            return
        if self._unchanged_downloads == 0:
            self._signal_downloads = 0
            self._signal_misses = 0
            self._map_signal = self._new_map_signal
            return
        self._signal_downloads -= 1
        if self._signal_downloads:
            return
        self._map_signal = self._new_map_signal
        self._signal_misses += 1
        if self._signal_misses >= NOISY_SIGNAL_CHANGES:
            self._record_map_signal("degraded", "noisy_disabled")
            _LOGGER.debug("The map signal changed %d times without the map changing; ignoring it until restart",
                          self._signal_misses)

    async def _get_map(self: Self) -> None:
        try:
            await self._try_download()
        except RetryLaterException:
            raise  # no download was tried; the exception says when the login may be tried again
        except Exception as err:
            self._download_failed(err)
            raise
        if self._map_cache.status is XiaomiCloudMapExtractorConnectorStatus.OK:
            self._download_worked()
        else:
            # A vacuum that did not answer on the LAN (a Roborock names its map only there) is asked again
            # at every update, which the LAN repair counts.
            self._download_failed(None, counted=self._map_cache.lan_reachable is not False)

    def _download_failed(self: Self, err: Exception | None, counted: bool = True) -> None:
        if counted:
            self._failed_downloads += 1
        self._failure = err
        if err is not None or self._failure_logged:
            # A raised failure is logged by Home Assistant's coordinator, once until it recovers.
            _LOGGER.debug("Map download failed %d time(s) in a row (%s)", self._failed_downloads,
                          type(err).__name__ if err is not None else self._map_cache.status.name.lower())
            return
        self._failure_logged = True
        _LOGGER.warning(
            "The %s map could not be updated (%s)%s; retrying in the background, less often while it "
            "keeps failing, and logging further failures at debug level",
            self._config.model,
            self._map_cache.status.name.lower(),
            ", the vacuum does not answer on the local network" if self._map_cache.lan_reachable is False else "",
        )

    def _download_worked(self: Self) -> None:
        if self._failure_logged:
            _LOGGER.info("The %s map updates again", self._config.model)
        self._failed_downloads = 0
        self._failure = None
        self._failure_logged = False

    async def _try_download(self: Self) -> None:
        self._last_download = datetime.now()
        downloaded = False
        failure_outcome: str | None = None
        self._map_cache.map_not_uploaded = False
        try:
            await self._update()
            self._map_cache.status = XiaomiCloudMapExtractorConnectorStatus.OK
            self._map_cache.last_successful_update_timestamp = datetime.now()
            self._map_cache.two_factor_url = None
            # The image too: Xiaomi vacuums draw the robot and path from MIoT properties, so the map
            # moves while the cloud map object stays the same.
            new_hash = hashlib.sha256(self._map_cache.map_data_raw + (self._map_cache.map_image or b"")).hexdigest()
            if self._last_hash != new_hash:
                _LOGGER.debug("Old hash: '%s', New hash: '%s'", self._last_hash, new_hash)
                self._last_hash = new_hash
                self._map_cache.last_real_update_timestamp = self._map_cache.last_successful_update_timestamp
                self._unchanged_downloads = 0
            else:
                _LOGGER.debug("Hash not changed: '%s'", self._last_hash)
                self._unchanged_downloads += 1
            downloaded = True

        except Exception as err:
            status, failure_outcome, on_failure = _download_failure(err)
            if status is not None:
                self._map_cache.status = status
            self._map_cache.map_not_uploaded = isinstance(err, MapNotUploadedException)
            if isinstance(err, TwoFactorAuthRequiredException):
                self._map_cache.two_factor_url = err.url
            if on_failure is _OnFailure.RAISE or (
                on_failure is _OnFailure.KEEP_SHOWN_MAP and self._map_cache.map_data is None
            ):
                raise  # nothing to keep showing: the update failure carries the message
        finally:
            self._follow_map_signal(downloaded)
            self._map_cache.last_update_timestamp = datetime.now()
            timings = getattr(self._vacuum_connector, "last_timings", None) if self._vacuum_connector else None
            self._health.record_update(
                "downloaded" if downloaded else "failed",
                failure_outcome or self._map_cache.status.name.lower(),
                timings if isinstance(timings, MapUpdateTimings) else None,
            )
            if self._vacuum_connector:
                self._map_cache.additional_vacuum_data = self._vacuum_connector.additional_data()
                # The download asks the LAN too (Roborock map name, Xiaomi state): a vacuum without a map
                # is never asked whether it moves, and a failed download is then the LAN repair's to explain.
                if self._vacuum_connector.lan_reachable is not None:
                    self._map_cache.lan_reachable = self._vacuum_connector.lan_reachable

    def _create_device(self: Self, device_details: XiaomiCloudDeviceInfo) -> BaseXiaomiCloudVacuum:
        vacuum_config = VacuumConfig(
            self._cloud.cloud_connector,
            device_details,
            self._config.server,
            self._config.device_id,
            self._config.host,
            self._config.token,
            self._config.model,
            self._config.colors,
            self._config.drawables,
            self._config.image_config,
            self._config.sizes,
            self._config.texts,
            self._config.fit_to_explored,
            self._health,
        )
        vacuum_class = AVAILABLE_VACUUM_PLATFORMS.get(self._used_api, UnsupportedCloudVacuum)
        return vacuum_class(vacuum_config)

    def force_refresh(self):
        self._forced_refresh = True

    def set_auto_updating(self, updating: bool) -> None:
        self._auto_update = updating

    def is_auto_updating(self) -> bool:
        return self._auto_update
