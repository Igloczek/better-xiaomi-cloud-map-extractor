"""The map update: downloading the map, and what its status is.

When to download is decided by `update_policy.MapUpdatePolicy`. The cloud session it downloads with is kept working by `cloud_session.CloudSession`; the vendor class
that downloads and parses the map is picked from `platforms.AVAILABLE_VACUUM_PLATFORMS`.
"""
import asyncio
import dataclasses
import hashlib
import logging
import time
from collections.abc import Callable
from enum import Enum, auto
from typing import Any, Self

from aiohttp import ClientError, ClientSession
from homeassistant.util import dt as dt_util
from vacuum_map_parser_base.map_data import MapData

from .cloud_session import CloudSession, SessionSaver
from .health import HealthRecorder, StageStatus
from .model import (
    XiaomiCloudMapExtractorData,
    XiaomiCloudMapExtractorConnectorConfiguration,
    XiaomiCloudMapExtractorConnectorStatus
)
from .platforms import AVAILABLE_VACUUM_PLATFORMS
from .utils import to_image
from .utils.exceptions import (
    CaptchaRequiredException,
    CloudRefusedException,
    DeviceNotFoundException,
    FailedConnectionException,
    RetryLaterException,
    InvalidCredentialsException,
    SessionExpiredException,
    SessionRefusedException,
    InvalidDeviceTokenException,
    MapFailedTokenRefusedException,
    TwoFactorAuthRequiredException,
    FailedLoginException,
    FailedMapDownloadException,
    FailedMapParseException,
    MapNameLookupFailedException,
    MapNotUploadedException,
    MapSavingDisabledException,
    EncryptedMapUnsupportedException,
)
from .utils.compare import same_value
from .vacuums.base.lan import LAN_FAILURES, lan_failure_reason
from .vacuums.base.model import UnsupportedCause, VacuumConfig, VacuumApi
from .update_policy import (
    FAILED_MAP_RETRY_INTERVAL,
    FAILURE_BACKOFF,
    FAILURE_BACKOFF_AFTER,
    IDLE_MAP_CHECK_INTERVAL,
    MAP_SIGNAL_CHECK_INTERVAL,
    NOISY_SIGNAL_CHANGES,
    UNCHANGED_MAP_CHECK_INTERVAL,
    UNCHANGED_MAP_DOWNLOADS,
    MapUpdatePolicy,
    UpdateDecision,
)
from .vacuums.base.vacuum_base import BaseXiaomiCloudVacuum, MapDownload
from .vacuums.vacuum_unsupported import UnsupportedCloudVacuum, placeholder_map
from .xiaomi_cloud.client import (
    XiaomiCloudClient,
    XiaomiCloudClientConfig,
    XiaomiCloudDeviceInfo,
)

_LOGGER = logging.getLogger(__name__)

# Re-exported: the update cycle tests and older imports name them from here.
__all__ = [
    "FAILED_MAP_RETRY_INTERVAL",
    "FAILURE_BACKOFF",
    "FAILURE_BACKOFF_AFTER",
    "IDLE_MAP_CHECK_INTERVAL",
    "MAP_SIGNAL_CHECK_INTERVAL",
    "NOISY_SIGNAL_CHANGES",
    "UNCHANGED_MAP_CHECK_INTERVAL",
    "UNCHANGED_MAP_DOWNLOADS",
    "XiaomiCloudMapExtractorConnector",
]


class _IdleMapKept(Exception):
    """The idle vacuum named no new map (it has not uploaded one): the update keeps the shown map."""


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
    (MapFailedTokenRefusedException, Status.INVALID_TOKEN, None, _OnFailure.KEEP_SHOWN_MAP),
    (InvalidDeviceTokenException, Status.INVALID_TOKEN, None, _OnFailure.RAISE),
    (TwoFactorAuthRequiredException, Status.TWO_FACTOR_REQUIRED, None, _OnFailure.RAISE),
    (FailedMapDownloadException, Status.FAILED_MAP_DOWNLOAD, None, _OnFailure.KEEP_MAP),
    (FailedMapParseException, Status.FAILED_MAP_PARSING, None, _OnFailure.KEEP_MAP),
    (MapSavingDisabledException, Status.MAP_SAVING_DISABLED, None, _OnFailure.KEEP_SHOWN_MAP),
    (EncryptedMapUnsupportedException, Status.MAP_ENCRYPTED, None, _OnFailure.KEEP_SHOWN_MAP),
    (CaptchaRequiredException, None, "captcha_required", _OnFailure.RAISE),
    (RetryLaterException, None, "login_retry_later", _OnFailure.RAISE),
    # Xiaomi answers and refuses even a fresh session: Repairs explains it (issues.py, `cloud_refused`).
    (CloudRefusedException, None, "cloud_refused", _OnFailure.RAISE),
    (FailedConnectionException, Status.CLOUD_UNAVAILABLE, "cloud_unavailable", _OnFailure.KEEP_SHOWN_MAP),
    (ClientError, Status.CLOUD_UNAVAILABLE, "cloud_unavailable", _OnFailure.KEEP_SHOWN_MAP),
    (TimeoutError, Status.CLOUD_UNAVAILABLE, "cloud_unavailable", _OnFailure.KEEP_SHOWN_MAP),
)


def _download_failure(err: Exception) -> tuple[Status | None, str, _OnFailure]:
    """The status, health outcome and handling of a failed download (`_DOWNLOAD_FAILURES`)."""
    if isinstance(err, RetryLaterException) and err.cause == "cloud_unavailable":
        # The password login waits because Xiaomi Cloud did not answer it: an outage like any other.
        return Status.CLOUD_UNAVAILABLE, "login_retry_later", _OnFailure.KEEP_SHOWN_MAP
    for kind, status, outcome, on_failure in _DOWNLOAD_FAILURES:
        if isinstance(err, kind):
            return status, outcome or (status.name.lower() if status else type(err).__name__), on_failure
    return None, type(err).__name__, _OnFailure.RAISE


class XiaomiCloudMapExtractorConnector:
    _used_api: VacuumApi
    _config: XiaomiCloudMapExtractorConnectorConfiguration
    _cloud: CloudSession
    _vacuum: BaseXiaomiCloudVacuum | None
    skipped_lan_reachable: bool | None = None
    replayed_failure: bool = False
    _map_cache: XiaomiCloudMapExtractorData
    _server: str | None
    _auto_update: bool
    _last_hash: str | None

    def __init__(
        self: Self,
        session_creator: Callable[[], ClientSession],
        config: XiaomiCloudMapExtractorConnectorConfiguration,
        session_config: XiaomiCloudClientConfig | None,
        on_session_changed: SessionSaver | None = None,
    ) -> None:
        self._config = config
        self._health = HealthRecorder()
        # The scheduled update and the refresh button can overlap; one session recovery at a time.
        self._lock = asyncio.Lock()
        self._cloud = CloudSession(session_creator, config, session_config, on_session_changed, self._health)
        self._vacuum: BaseXiaomiCloudVacuum | None = None
        self._device: XiaomiCloudDeviceInfo | None = None
        # When a failed download last had the vacuum looked up again (time.monotonic()).
        self._looked_up_at: float | None = None
        self._lookup_degraded = False
        self._map_cache = XiaomiCloudMapExtractorData()
        self._server = self._config.server
        self._used_api = self._config.used_api
        self._policy = MapUpdatePolicy()
        self._auto_update = True
        self._last_hash = None
        # The failure to raise again while backing off (None when the last one only set a status), and
        # whether the current run of failures was logged.
        self._failure: Exception | None = None
        self._failure_logged = False
        # What the vacuum said this update about moving; None when it was not asked or cannot tell.
        self._moving: bool | None = None
        # This update needs a map (it moves, none is shown, or "Force map update"): a vacuum answering it
        # has not uploaded one is asked again within the update.
        self._map_needed = False

    @property
    def health(self: Self) -> HealthRecorder:
        return self._health

    @property
    def _failure_without_status(self: Self) -> Exception | None:
        """A failure the cached map status cannot show."""
        if self._failure is not None and _download_failure(self._failure)[0] is None:
            return self._failure
        return None

    @property
    def cloud_map_answered(self: Self) -> bool:
        """Whether Xiaomi replied during this map request, even if get_data raised."""
        return self._map_cache.cloud_map_answered

    @property
    def listed_vacuum(self: Self) -> XiaomiCloudDeviceInfo | None:
        """The vacuum Xiaomi Cloud lists for the configured one; None until its lookup succeeds."""
        return self._device

    @property
    def map_source(self: Self) -> XiaomiCloudDeviceInfo | None:
        """The vacuum the maps are of, as Xiaomi Cloud lists it; None when that is not certain.

        A Roborock names its map on the LAN: with a token that is not the listed vacuum's, the one that
        answers at the configured address may be another.
        """
        if self._vacuum is None or self._device is None:
            return None
        if self._vacuum.map_needs_lan and same_value(self._config.token) != same_value(self._device.token):
            return None
        return self._device

    async def get_data(self: Self) -> XiaomiCloudMapExtractorData:
        async with self._lock:
            # Whether the vacuum answered on the LAN during this update; None when it was not asked.
            self.skipped_lan_reachable = None
            self.replayed_failure = False
            self._map_cache.lan_reachable = None
            self._map_cache.map_requested = False
            self._map_cache.cloud_map_answered = False
            self._moving = None
            if self._vacuum is not None:
                self._vacuum.lan_reachable = None
            if self._used_api is VacuumApi.UNSUPPORTED:
                await self._show_placeholder()
                return dataclasses.replace(self._map_cache)
            forced = self._policy.forced
            try:
                decision = await self._decide()
            except Exception as err:
                self._health.record_update("failed", type(err).__name__)
                raise
            if decision.download:
                _LOGGER.debug("Downloading new map.")
                self._map_cache.map_requested = True
                if forced:
                    self._looked_up_at = None  # the user asks now: no waiting
                self._map_needed = forced or self._moving is True or self._map_cache.map_data is None
                await self._get_map()
            else:
                _LOGGER.debug("Using cached map.")
                assert decision.skipped is not None  # a decision not to download names why
                self._health.record_update(decision.skipped, decision.skipped)
                # A repeated exception hides the cached map from Repairs, but this poll is fresh.
                self.skipped_lan_reachable = self._map_cache.lan_reachable
                failure = None
                if decision.skipped == "skipped_failure_backoff":
                    failure = self._failure
                elif decision.skipped in ("skipped_idle", "skipped_unchanged_throttle"):
                    failure = self._failure_without_status
                self.replayed_failure = failure is not None
                if isinstance(failure, RetryLaterException):
                    # Replaying the original delay would restart the login wait on every skipped poll.
                    raise RetryLaterException(self._cloud.password_login_retry_after(), failure.cause)
                if failure is not None:
                    raise failure.with_traceback(None)
            # A copy: the coordinator compares it with the previous one to skip unchanged updates.
            return dataclasses.replace(self._map_cache)

    async def _show_placeholder(self: Self) -> None:
        """No release reads the configured format: draw the placeholder once and never ask the cloud.

        Not a login, a device lookup or a map: nothing it could answer would show a map. Every later update
        returns the same data, so Home Assistant writes no new state; Repairs explains the cause."""
        cause = self._config.unsupported_cause or UnsupportedCause.UNSUPPORTED_MODEL
        self._health.record_update("skipped_unsupported_model", str(cause))
        if self._map_cache.map_data is not None:
            return
        detail = {"configured_map_api": str(VacuumApi.UNSUPPORTED).lower()}
        for stage in ("cloud_session", "device_lookup", "map_download"):
            self._health.record(stage, "skipped", str(cause), detail)
        config = self._config

        def draw() -> tuple[MapData, bytes]:
            # Pillow draws the placeholder (canvas, text, font) as well as encoding it: none of it on the loop.
            map_data = placeholder_map(
                config.model, cause, config.colors, config.sizes, config.drawables, config.image_config, config.texts
            )
            return map_data, to_image(map_data)

        map_data, self._map_cache.map_image = await asyncio.to_thread(draw)
        self._map_cache.map_data = map_data
        self._map_cache.status = XiaomiCloudMapExtractorConnectorStatus.UNSUPPORTED_MODEL
        now = dt_util.utcnow()
        self._map_cache.last_update_timestamp = now
        self._map_cache.last_successful_update_timestamp = now
        self._map_cache.last_real_update_timestamp = now

    async def _update(self: Self) -> MapDownload:
        return await self._cloud.call(self._download_map)

    async def _download_map(self: Self, client: XiaomiCloudClient) -> MapDownload:
        if self._vacuum is None:
            _LOGGER.debug("Initializing...")
            self._vacuum = await self._initialize(client)
            _LOGGER.debug("Initialized.")
        elif self._may_be_a_stale_copy():
            await self._leave_stale_copy(client)

        total_start = time.perf_counter()
        _LOGGER.debug("Downloading map...")
        before = client.api_replies
        try:
            download = await self._vacuum.get_map(map_needed=self._map_needed)
        finally:
            self._map_cache.cloud_map_answered = client.api_replies != before
        _LOGGER.debug("Downloaded map.")
        map_data = download.map_data
        timings = download.timings
        reused_image = (
            map_data is self._map_cache.map_data
            and self._map_cache.map_image is not None
        )
        if reused_image:
            timings.skipped_render = True
            self._health.record("map_render", "skipped", "cache_hit")
        else:
            render_start = time.perf_counter()
            try:
                self._map_cache.map_image = await asyncio.to_thread(to_image, map_data)
            except Exception as err:
                self._health.record("map_render", "failed", "render_error", {"error_type": type(err).__name__})
                raise
            timings.render_ms = (time.perf_counter() - render_start) * 1000
            assert map_data.image is not None  # a parsed map always has its image
            dims = map_data.image.dimensions
            self._health.record(
                "map_render",
                "ok",
                "ok",
                {
                    "width": dims.width,
                    "height": dims.height,
                    "bytes": len(self._map_cache.map_image) if self._map_cache.map_image else 0,
                },
            )

        self._map_cache.map_data = map_data
        self._map_cache.map_data_raw = download.raw_map_data
        timings.total_ms = (time.perf_counter() - total_start) * 1000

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
        return download

    def _may_be_a_stale_copy(self: Self) -> bool:
        """Whether a failed download may be the region's fault: the entry has none, and the listing found was not
        online. The region the vacuum is online in may not have answered that lookup. Asked at most as often as
        the longest backoff: a vacuum that is off can fail every update without one."""
        return (
            self._config.server is None
            and self._map_cache.status is not XiaomiCloudMapExtractorConnectorStatus.OK
            and self._device is not None
            and not self._device.is_online
            and (self._looked_up_at is None or time.monotonic() - self._looked_up_at >= FAILURE_BACKOFF[-1].total_seconds())
        )

    async def _leave_stale_copy(self: Self, client: XiaomiCloudClient) -> None:
        """Moves to the region the vacuum is online in. Any other answer changes nothing: the region found first
        may be the right one, only down now, and a rebuilt vacuum forgets what it was told so far."""
        assert self._device is not None  # `_may_be_a_stale_copy`
        self._looked_up_at = time.monotonic()
        try:
            listing = await client.get_device_details(self._config.device_id)
        # One region can refuse a session the vacuum's own region accepts, so no session error here asks for a
        # login: if the map's region refuses it too, the map request right after this one recovers the session.
        except SessionRefusedException as err:
            self._second_lookup_failed("session_refused", {"http_status": err.status})
            return
        except SessionExpiredException:
            self._second_lookup_failed("session_expired")
            return
        except Exception as err:
            _LOGGER.debug("Looking the vacuum up again failed (%s)", type(err).__name__)
            self._second_lookup_failed("cloud_unavailable", {"error_type": type(err).__name__})
            return
        if listing is None or not (listing.is_online or listing.server == self._server):
            # Not `device_not_found`: a region that did not answer, or several offline listings, end here too.
            self._second_lookup_failed("not_found_online")
            return
        if listing.is_online:
            moved = (listing.server, listing.user_id) != (self._device.server, self._device.user_id)
            self._device = listing
            if moved:
                _LOGGER.debug(
                    "The vacuum is online in the %s region (was %s) or has a new owner", listing.server, self._server
                )
                self._server = client.server = listing.server
                self._vacuum = self._create_device(client, listing)
        self._device_lookup_ok()

    def _second_lookup_failed(self: Self, reason: str, detail: dict[str, Any] | None = None) -> None:
        self._lookup_degraded = True
        self._health.record("device_lookup", "degraded", reason, {"server": self._server, **(detail or {})})

    def _device_lookup_ok(self: Self) -> None:
        self._lookup_degraded = False
        self._health.record("device_lookup", "ok", "ok", {"server": self._server, "platform": str(self._used_api)})

    async def _initialize(self: Self, client: XiaomiCloudClient) -> BaseXiaomiCloudVacuum:
        _LOGGER.debug("Retrieving device info, server: %s", self._config.server)
        self._device = None
        try:
            device_details = await client.get_device_details(
                self._config.device_id, self._config.server
            )
        except SessionRefusedException as err:
            self._health.record(
                "device_lookup", "failed", "session_refused", {"server": self._config.server, "http_status": err.status}
            )
            raise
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

        if device_details is None:
            _LOGGER.error("Failed to retrieve model")
            self._health.record("device_lookup", "failed", "device_not_found", {"server": self._config.server})
            raise DeviceNotFoundException()
        self._server = device_details.server
        self._device = device_details
        if self._config.server is None:
            # Requests and commands go to the client's region: the login's, which need not be the one the vacuum is in.
            client.server = device_details.server
        _LOGGER.debug("Retrieved device model: %s", device_details.model)
        vacuum = self._create_device(client, device_details)
        _LOGGER.debug("Created device, used api: %s", self._used_api)
        self._device_lookup_ok()
        return vacuum

    def retry_after(self: Self) -> float | None:
        """Seconds until a download that keeps failing is tried again; None when the next update tries."""
        return self._policy.retry_after()

    async def _decide(self: Self) -> UpdateDecision:
        """Whether this update downloads the map (`MapUpdatePolicy`), asking the vacuum what it needs."""
        vacuum = self._vacuum
        decision = self._policy.decide_before_status(
            has_map=vacuum is not None and self._map_cache.map_data is not None,
            auto_update=self._auto_update,
            can_ask=vacuum is not None,
        )
        if decision is not None:
            return decision
        assert vacuum is not None  # without a vacuum the policy decides on its own
        moving = self._moving = await vacuum.should_update_map()
        self._map_cache.lan_reachable = vacuum.lan_reachable
        if moving is False and self._policy.start_signal_check():
            await self._read_map_signal(vacuum)
        return self._policy.decide(
            moving,
            lan_reachable=self._map_cache.lan_reachable,
            last_failed=self._map_cache.status in (
                XiaomiCloudMapExtractorConnectorStatus.FAILED_MAP_DOWNLOAD,
                XiaomiCloudMapExtractorConnectorStatus.CLOUD_UNAVAILABLE,
                XiaomiCloudMapExtractorConnectorStatus.INVALID_TOKEN,
            ) or self._failure_without_status is not None,
        )

    async def _read_map_signal(self: Self, vacuum: BaseXiaomiCloudVacuum) -> None:
        try:
            signal = await vacuum.map_signal()
        except LAN_FAILURES as err:
            _LOGGER.debug("The vacuum did not report its map signal on the local network (%s)", err.error_type)
            self._record_map_signal("degraded", lan_failure_reason(err), {"error_type": err.error_type})
            return
        if signal is None:
            if vacuum.has_map_signal:
                self._record_map_signal("degraded", "empty")
            return  # none: the hourly check and the button still work
        if self._policy.map_signal_read(signal):
            _LOGGER.debug("The map signal changed while the vacuum is idle, downloading the map")
            self._record_map_signal("ok", "changed")
        else:
            self._record_map_signal("ok", "ok")

    def _record_map_signal(
        self: Self, status: StageStatus, reason: str, detail: dict[str, Any] | None = None
    ) -> None:
        self._health.record(
            "map_signal",
            status,
            reason,
            {
                "signal_misses": self._policy.signal_misses,
                "noisy_disabled": self._policy.signal_ignored,
                **(detail or {}),
            },
        )

    async def _get_map(self: Self) -> None:
        try:
            changed = await self._try_download()
        except _IdleMapKept:
            self._failure = None
            self._policy.download_not_uploaded_idle()
            return
        except RetryLaterException as err:
            # No download was tried; the exception says when the login may be tried again.
            self._failure = err
            self._policy.download_failed(counted=False)
            raise
        except Exception as err:
            self._policy.download_failed(moving=self._moving)
            self._download_failed(err)
            raise
        if changed is not None:
            self._download_worked(changed)
        else:
            # A vacuum that did not answer on the LAN (a Roborock names its map only there) is asked again
            # at every update, which the LAN repair counts. A cloud outage asked the cloud: it backs off.
            self._policy.download_failed(
                counted=self._map_cache.status is XiaomiCloudMapExtractorConnectorStatus.CLOUD_UNAVAILABLE
                or self._map_cache.lan_reachable is not False,
                moving=self._moving,
                not_uploaded=self._map_cache.map_not_uploaded_answer,
            )
            self._download_failed(None)

    def _download_failed(self: Self, err: Exception | None) -> None:
        self._failure = err
        if err is not None or self._failure_logged:
            # A raised failure is logged by Home Assistant's coordinator, once until it recovers.
            _LOGGER.debug("Map download failed %d time(s) in a row (%s)", self._policy.failed_downloads,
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

    def _download_worked(self: Self, changed: bool) -> None:
        if self._policy.download_worked(changed=changed):
            self._record_map_signal("degraded", "noisy_disabled")
            _LOGGER.debug("The map signal changed %d times without the map changing; ignoring it until restart",
                          self._policy.signal_misses)
        if self._failure_logged:
            _LOGGER.info("The %s map updates again", self._config.model)
        self._failure = None
        self._failure_logged = False
        if self._lookup_degraded:
            self._device_lookup_ok()  # the map came from this region: no further lookup is needed to say so

    async def _try_download(self: Self) -> bool | None:
        """Download the map: whether it changed, None when it failed but the update keeps the map."""
        self._policy.download_started()
        download: MapDownload | None = None
        changed: bool | None = None
        failure_outcome: str | None = None
        kept_idle_map = False
        was_not_uploaded = self._map_cache.map_not_uploaded
        self._map_cache.map_not_uploaded = False
        self._map_cache.map_not_uploaded_answer = False
        self._map_cache.map_name_lookup_failed = False
        try:
            download = await self._update()
            self._map_cache.status = XiaomiCloudMapExtractorConnectorStatus.OK
            self._map_cache.last_successful_update_timestamp = dt_util.utcnow()
            self._map_cache.two_factor_url = None
            # The image too: Xiaomi vacuums draw the robot and path from MIoT properties, so the map
            # moves while the cloud map object stays the same.
            assert self._map_cache.map_data_raw is not None  # a download that succeeded stored it
            new_hash = hashlib.sha256(self._map_cache.map_data_raw + (self._map_cache.map_image or b"")).hexdigest()
            changed = self._last_hash != new_hash
            if changed:
                _LOGGER.debug("Old hash: '%s', New hash: '%s'", self._last_hash, new_hash)
                self._last_hash = new_hash
                self._map_cache.last_real_update_timestamp = self._map_cache.last_successful_update_timestamp
            else:
                _LOGGER.debug("Hash not changed: '%s'", self._last_hash)

        except Exception as err:
            if isinstance(err, MapNotUploadedException) and self._idle_map_is_current():
                kept_idle_map = True
                self._keep_idle_map(err, was_not_uploaded)
                raise _IdleMapKept() from err
            status, failure_outcome, on_failure = _download_failure(err)
            if status is not None:
                self._map_cache.status = status
            self._map_cache.map_not_uploaded = isinstance(err, MapNotUploadedException)
            self._map_cache.map_name_lookup_failed = isinstance(err, MapNameLookupFailedException)
            if isinstance(err, MapNotUploadedException):
                self._record_not_uploaded(err)
            if isinstance(err, TwoFactorAuthRequiredException):
                self._map_cache.two_factor_url = err.url
            if on_failure is _OnFailure.RAISE or (
                on_failure is _OnFailure.KEEP_SHOWN_MAP and self._map_cache.map_data is None
            ):
                raise  # nothing to keep showing: the update failure carries the message
        finally:
            self._map_cache.last_update_timestamp = dt_util.utcnow()
            if kept_idle_map:
                self._health.record_update("skipped_idle", "idle_map_not_uploaded")
            else:
                self._health.record_update(
                    "downloaded" if download is not None else "failed",
                    failure_outcome or self._map_cache.status.name.lower(),
                    download.timings if download is not None else None,
                )
            if self._vacuum:
                self._map_cache.additional_vacuum_data = self._vacuum.additional_data()
                # The download asks the LAN too (Roborock map name, Xiaomi state): a vacuum without a map
                # is never asked whether it moves, and a failed download is then the LAN repair's to explain.
                if self._vacuum.lan_reachable is not None:
                    self._map_cache.lan_reachable = self._vacuum.lan_reachable
        return changed

    def _record_not_uploaded(self: Self, err: MapNotUploadedException) -> None:
        """The vacuum named no map and the shown one is not kept: recorded here, once."""
        if err.explicit:
            # The vacuum itself said it has no map uploaded: the `map_not_uploaded` repair counts it.
            self._map_cache.map_not_uploaded_answer = True
            self._health.record_map_name_request("not_uploaded")
        if err.explicit or not err.recorded:
            self._health.record("map_name", "failed", "map_not_uploaded")

    def _keep_idle_map(self: Self, err: MapNotUploadedException, was_not_uploaded: bool) -> None:
        """Nothing new since the shown map: the last status stays and no failure is counted."""
        self._map_cache.map_not_uploaded = was_not_uploaded
        self._map_cache.map_requested = False
        self._health.record("map_name", "degraded", "idle_map_not_uploaded")
        if err.explicit:
            self._health.record_map_name_request("not_uploaded_idle")

    def _idle_map_is_current(self: Self) -> bool:
        """Whether a vacuum that named no map (it has not uploaded a new one: a Roborock's "retry", a
        Dreame's empty map key) leaves the shown map current: it said it is idle, and answered. A vacuum
        without a map, or one that moves, fails as before."""
        return (
            self._moving is False
            and self._map_cache.map_data is not None
            and self._vacuum is not None
            and self._vacuum.lan_reachable is not False
        )

    def _create_device(
            self: Self, client: XiaomiCloudClient, device_details: XiaomiCloudDeviceInfo
    ) -> BaseXiaomiCloudVacuum:
        vacuum_config = VacuumConfig(
            client=client,
            device_info=device_details,
            server=self._config.server,
            device_id=self._config.device_id,
            host=self._config.host,
            token=self._config.token,
            model=self._config.model,
            palette=self._config.colors,
            drawables=self._config.drawables,
            image_config=self._config.image_config,
            sizes=self._config.sizes,
            texts=self._config.texts,
            fit_to_explored=self._config.fit_to_explored,
            health=self._health,
        )
        vacuum_class = AVAILABLE_VACUUM_PLATFORMS.get(self._used_api, UnsupportedCloudVacuum)
        return vacuum_class(vacuum_config)

    def force_refresh(self):
        self._policy.force()

    def set_auto_updating(self, updating: bool) -> None:
        self._auto_update = updating

    def is_auto_updating(self) -> bool:
        return self._auto_update
