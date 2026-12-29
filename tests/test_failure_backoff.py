"""A map download that keeps failing is retried less and less often, and logged once, not every 10 s.

Upstream retried a failing download at every update (every 10 s) for a vacuum without a map yet and
for a vacuum that cannot report whether it moves (viomi.vacuum.x1), with an ERROR line each time: about
8,640 cloud calls and log lines a day. After FAILURE_BACKOFF_AFTER failures in a row the connector
waits FAILURE_BACKOFF[0], then FAILURE_BACKOFF[1] between attempts; a working download or "Force map
update" ends the wait. These tests drive the connector itself with a frozen clock; the update cycle
through Home Assistant is in `test_update_cycle.py`.
"""

from __future__ import annotations

import contextlib
import logging
from datetime import timedelta
from unittest.mock import AsyncMock, MagicMock

import pytest
from freezegun.api import FrozenDateTimeFactory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.update_coordinator import UpdateFailed

from custom_components.better_xiaomi_cloud_map_extractor.connector import (
    FAILURE_BACKOFF,
    FAILURE_BACKOFF_AFTER,
    XiaomiCloudMapExtractorConnector,
)
from custom_components.better_xiaomi_cloud_map_extractor.connector.update_policy import (
    NOT_UPLOADED_RETRY,
    NOT_UPLOADED_STUCK_AFTER,
)
from custom_components.better_xiaomi_cloud_map_extractor.connector.cloud_session import (
    PASSWORD_LOGIN_RETRY_INTERVAL,
)
from custom_components.better_xiaomi_cloud_map_extractor.connector.model import (
    XiaomiCloudMapExtractorConnectorStatus as Status,
)
from custom_components.better_xiaomi_cloud_map_extractor.connector.utils.exceptions import (
    FailedConnectionException,
    FailedMapDownloadException,
    FailedLoginException,
    MapNotUploadedException,
    RetryLaterException,
)
from custom_components.better_xiaomi_cloud_map_extractor.connector.vacuums.base.vacuum_base import (
    MapDownload,
    MapUpdateTimings,
)
from custom_components.better_xiaomi_cloud_map_extractor.const import DEFAULT_UPDATE_INTERVAL
from custom_components.better_xiaomi_cloud_map_extractor.coordinator import (
    XiaomiCloudMapExtractorDataUpdateCoordinator,
)
from .entries import failing_extractor

LOGGER = "custom_components.better_xiaomi_cloud_map_extractor"
MAP = MapDownload(MagicMock(name="map_data"), b"raw map", MapUpdateTimings())




async def _attempts_over(
    extractor: XiaomiCloudMapExtractorConnector, freezer: FrozenDateTimeFactory, span: timedelta
) -> list[int]:
    """The update numbers (one every DEFAULT_UPDATE_INTERVAL, the first at 0) that tried a download."""
    attempts = []
    for update in range(int(span / DEFAULT_UPDATE_INTERVAL)):
        before = extractor._vacuum.get_map.await_count
        with contextlib.suppress(Exception):  # raised failures are what some tests drive
            await extractor.get_data()
        if extractor._vacuum.get_map.await_count > before:
            attempts.append(update)
        freezer.tick(DEFAULT_UPDATE_INTERVAL)
    return attempts


def _expected_attempts(span: timedelta) -> list[int]:
    """Updates every 10 s: FAILURE_BACKOFF_AFTER in a row, then FAILURE_BACKOFF[0], then every FAILURE_BACKOFF[-1]."""
    step = DEFAULT_UPDATE_INTERVAL
    attempts = list(range(FAILURE_BACKOFF_AFTER))
    attempts.append(attempts[-1] + int(FAILURE_BACKOFF[0] / step))
    while (nxt := attempts[-1] + int(FAILURE_BACKOFF[-1] / step)) < int(span / step):
        attempts.append(nxt)
    return attempts


def test_backoff_is_one_then_five_minutes_after_three_failures() -> None:
    assert FAILURE_BACKOFF_AFTER == 3
    assert FAILURE_BACKOFF == (timedelta(minutes=1), timedelta(minutes=5))


@pytest.mark.parametrize(
    "moving", [None, True], ids=["cannot tell whether it moves (viomi.vacuum.x1)", "cleaning"]
)
@pytest.mark.parametrize("has_map", [False, True], ids=["no map yet", "map shown"])
async def test_failing_download_backs_off(freezer: FrozenDateTimeFactory, moving: bool | None, has_map: bool) -> None:
    extractor = failing_extractor(moving=moving)
    if has_map:
        extractor._map_cache.map_data = MAP.map_data
    span = timedelta(minutes=20)

    attempts = await _attempts_over(extractor, freezer, span)

    assert attempts == _expected_attempts(span)  # 0, 1, 2, 8, 38, 68, 98
    assert extractor._map_cache.status is Status.FAILED_MAP_DOWNLOAD
    updates = extractor.health.as_dict()["updates"]
    assert updates["failed"] == len(attempts)
    assert updates["skipped_failure_backoff"] == int(span / DEFAULT_UPDATE_INTERVAL) - len(attempts)


async def test_working_download_ends_the_backoff(freezer: FrozenDateTimeFactory) -> None:
    extractor = failing_extractor(moving=True)
    await _attempts_over(extractor, freezer, timedelta(minutes=2))  # backing off: 3 fast failures, one at 1 min

    extractor._vacuum.get_map = AsyncMock(return_value=MAP)
    extractor._map_cache.map_image = b"image"  # skip drawing the mock map
    freezer.tick(timedelta(minutes=5))
    await extractor.get_data()
    assert extractor._map_cache.status is Status.OK

    extractor._vacuum.get_map = AsyncMock(side_effect=FailedMapDownloadException())
    assert await _attempts_over(extractor, freezer, timedelta(minutes=2)) == [0, 1, 2, 8]  # from the start again


async def test_force_map_update_downloads_at_once_while_backing_off(freezer: FrozenDateTimeFactory) -> None:
    extractor = failing_extractor(moving=True)
    await _attempts_over(extractor, freezer, timedelta(minutes=2))
    calls = extractor._vacuum.get_map.await_count
    assert extractor.retry_after() is not None

    extractor.force_refresh()
    await extractor.get_data()

    assert extractor._vacuum.get_map.await_count == calls + 1
    # The forced attempt starts a new count: the next updates try again before backing off.
    assert extractor.retry_after() is None
    assert await _attempts_over(extractor, freezer, timedelta(seconds=30)) == [0, 1]


async def test_raised_failure_is_raised_again_while_backing_off(freezer: FrozenDateTimeFactory) -> None:
    """A failure without a map to show (a cloud outage) keeps failing the update during the wait,
    without asking the cloud; Home Assistant is told when to try again."""
    extractor = failing_extractor(moving=True)
    outage = FailedConnectionException(TimeoutError())
    extractor._vacuum.get_map = AsyncMock(side_effect=outage)

    attempts = await _attempts_over(extractor, freezer, timedelta(minutes=2))

    assert attempts == [0, 1, 2, 8]
    assert extractor.retry_after() == pytest.approx(
        (FAILURE_BACKOFF[-1] - (DEFAULT_UPDATE_INTERVAL * 4)).total_seconds()
    )
    with pytest.raises(FailedConnectionException):
        await extractor.get_data()
    assert extractor._vacuum.get_map.await_count == 4


@pytest.mark.parametrize(
    ("moving", "has_map", "lan_reachable", "kept"),
    [
        (False, True, True, True),
        (False, True, None, True),  # a vendor whose status comes from the cloud
        (True, True, True, False),
        (None, True, None, False),  # cannot tell whether it moves
        (False, False, True, False),  # no map to keep: a vacuum that never uploads gets the repair
        (False, True, False, False),  # the map name went unanswered on the LAN: the LAN repair counts it
    ],
    ids=["idle", "idle, cloud status", "moving", "cannot tell", "no map yet", "off the LAN"],
)
async def test_idle_vacuum_without_a_new_upload_keeps_its_map(
    moving: bool | None, has_map: bool, lan_reachable: bool | None, kept: bool
) -> None:
    """#135: a docked Roborock answering "retry" (a Dreame with an empty map key raises the same) has
    uploaded nothing since the map shown. That counted as a failed download towards the repair and the
    backoff. Only while the vacuum says it is idle and a map is shown is it no failure."""
    extractor = failing_extractor(moving=moving)
    vacuum = extractor._vacuum
    vacuum.lan_reachable = None if lan_reachable is None else True  # the status read answered

    async def no_map_name(**_kwargs: object) -> None:
        vacuum.lan_reachable = lan_reachable  # a Roborock asks the map name on the LAN too
        raise MapNotUploadedException()

    vacuum.get_map = AsyncMock(side_effect=no_map_name)
    extractor._vacuum.map_signal = AsyncMock(return_value=None)
    extractor._map_cache.status = Status.OK
    if has_map:
        extractor._map_cache.map_data = MAP.map_data  # not downloaded since setup: the idle check is due

    data = await extractor.get_data()

    assert extractor._vacuum.get_map.await_count == 1
    health = extractor.health.as_dict()
    if kept:
        assert data.status is Status.OK
        assert not data.map_requested, "nothing new for Repairs to count"
        assert not data.map_not_uploaded
        assert extractor._policy.failed_downloads == 0
        assert health["stages"]["map_name"] == health["stages"]["map_name"] | {
            "status": "degraded", "reason": "idle_map_not_uploaded"
        }
        assert health["updates"]["skipped_idle"] == 1 and health["updates"]["failed"] == 0
    else:
        assert data.status is Status.FAILED_MAP_DOWNLOAD
        assert data.map_requested
        # Off the LAN the LAN repair counts updates, not the backoff (as before).
        assert extractor._policy.failed_downloads == (0 if lan_reachable is False else 1)
        assert health["updates"]["failed"] == 1


async def test_password_login_throttle_says_when_to_retry(freezer: FrozenDateTimeFactory) -> None:
    extractor = failing_extractor(moving=True)
    connector = extractor._cloud.client
    connector.has_service_token.return_value = False
    connector.has_pass_token.return_value = False
    connector.login_with_credentials = AsyncMock(side_effect=FailedLoginException())
    extractor._cloud._config = MagicMock(username="user@example.com", password="made-up-password")

    with pytest.raises(FailedLoginException):
        await extractor.get_data()
    freezer.tick(timedelta(minutes=1))
    with pytest.raises(RetryLaterException) as err:
        await extractor.get_data()

    assert err.value.retry_after == pytest.approx((PASSWORD_LOGIN_RETRY_INTERVAL - timedelta(minutes=1)).total_seconds())


async def test_first_failure_and_recovery_are_logged_once(
    freezer: FrozenDateTimeFactory, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    extractor = failing_extractor(moving=True)

    await _attempts_over(extractor, freezer, timedelta(minutes=20))
    extractor.force_refresh()
    await extractor.get_data()  # a forced attempt that fails too is not a new first failure

    loud = [r for r in caplog.records if r.name.startswith(LOGGER) and r.levelno >= logging.WARNING]
    assert len(loud) == 1, [r.getMessage() for r in loud]
    assert "viomi.vacuum.x1" in loud[0].getMessage()

    caplog.clear()
    extractor._vacuum.get_map = AsyncMock(return_value=MAP)
    extractor._map_cache.map_image = b"image"
    extractor.force_refresh()
    await extractor.get_data()
    await extractor.get_data()

    info = [r for r in caplog.records if r.name.startswith(LOGGER) and r.levelno >= logging.INFO]
    assert len(info) == 1, [r.getMessage() for r in info]
    assert info[0].levelno == logging.INFO
    assert "again" in info[0].getMessage()


# Home Assistant's side: a failed update says when to try again, and its scheduler waits that long.

@pytest.mark.parametrize(
    ("raised", "connector_wait", "retry_after"),
    [
        (RetryLaterException(840.0), None, 840.0),
        (FailedConnectionException(TimeoutError()), None, None),
        (FailedConnectionException(TimeoutError()), 290.0, 290.0),
    ],
    ids=["password login throttled", "failing, next update tries", "failing, backing off"],
)
async def test_update_failure_tells_home_assistant_when_to_retry(
    hass: HomeAssistant, raised: Exception, connector_wait: float | None, retry_after: float | None
) -> None:
    connector = MagicMock()
    connector.get_data = AsyncMock(side_effect=raised)
    connector.retry_after = MagicMock(return_value=connector_wait)
    coordinator = XiaomiCloudMapExtractorDataUpdateCoordinator(hass, connector)

    with pytest.raises(UpdateFailed) as failure:
        await coordinator.update_data()

    assert failure.value.retry_after == retry_after


async def test_vacuum_off_the_lan_is_asked_at_every_update(
    freezer: FrozenDateTimeFactory, caplog: pytest.LogCaptureFixture
) -> None:
    """A Roborock names its map only on the LAN: without an answer the cloud is not asked, and the LAN
    repair counts updates, so these failures do not back off. They are still logged once."""
    caplog.set_level(logging.DEBUG)
    extractor = failing_extractor(moving=True)
    vacuum = extractor._vacuum

    async def off_the_lan(**_kwargs: object) -> None:
        vacuum.lan_reachable = False
        raise FailedMapDownloadException()

    vacuum.get_map = AsyncMock(side_effect=off_the_lan)

    attempts = await _attempts_over(extractor, freezer, timedelta(minutes=2))

    assert attempts == list(range(12))
    loud = [r for r in caplog.records if r.name.startswith(LOGGER) and r.levelno >= logging.WARNING]
    assert len(loud) == 1, [r.getMessage() for r in loud]
    assert "does not answer on the local network" in loud[0].getMessage()


# --- a vacuum without a map shown (#169) -----------------------------------------------------------------

NOT_UPLOADED_ANSWERS = pytest.mark.parametrize(
    "explicit", [True, False], ids=["says not uploaded (Roborock retry)", "names no map (Dreame empty map key)"]
)


def _no_map_extractor(*, moving: bool | None, explicit: bool) -> XiaomiCloudMapExtractorConnector:
    extractor = failing_extractor(moving=moving)
    extractor._vacuum.get_map = AsyncMock(side_effect=MapNotUploadedException(explicit=explicit))
    extractor._vacuum.map_signal = AsyncMock(return_value=None)
    return extractor


def _not_uploaded_run(first: int, span: timedelta) -> list[int]:
    """A moving vacuum answering "not uploaded" from update `first` on: asked at every update until the run
    has lasted NOT_UPLOADED_STUCK_AFTER, then every NOT_UPLOADED_RETRY."""
    step = DEFAULT_UPDATE_INTERVAL
    attempts = [first]
    while attempts[-1] + 1 < int(span / step):
        last = attempts[-1]
        stuck = (last + 1 - first) * step >= NOT_UPLOADED_STUCK_AFTER  # at the next update's decision
        attempts.append(last + (int(NOT_UPLOADED_RETRY / step) if stuck else 1))
    return [a for a in attempts if a < int(span / step)]


@NOT_UPLOADED_ANSWERS
async def test_moving_vacuum_without_a_map_is_asked_like_one_with_a_map(
    freezer: FrozenDateTimeFactory, explicit: bool
) -> None:
    """#169: an S6 MaxV restarted with no map shown, then a clean in which it answered "retry" for good.
    With no map the vacuum was never asked whether it moves, so its "retry" answers counted as failures and
    the 10-minute "looks stuck" throttle never started: about 250 attempts in 42 minutes, 4 get_map_v1
    requests each, against 124 with a map shown. Without a map it is asked whether it moves (a status
    read) and then asked for the map exactly as with one."""
    span = timedelta(minutes=42)
    with_map = _no_map_extractor(moving=True, explicit=explicit)
    with_map._map_cache.map_data = MAP.map_data
    without_map = _no_map_extractor(moving=True, explicit=explicit)

    shown = await _attempts_over(with_map, freezer, span)
    blind = await _attempts_over(without_map, freezer, span)

    if explicit:
        assert shown == _not_uploaded_run(0, span)
        # The first try after setup does not wait for a status read; the run starts at the next update.
        assert blind == [0, *_not_uploaded_run(1, span)]
        assert len(blind) <= len(shown) + 1
        calls = without_map._vacuum.get_map.await_args_list
        assert all(call.kwargs["map_needed"] for call in calls), "moving: re-asked within the update"
    else:
        # A vacuum that names no map at all is a failure either way: the same 1- and 5-minute backoff.
        assert shown == blind == _expected_attempts(span)


@NOT_UPLOADED_ANSWERS
async def test_docked_vacuum_without_a_map_is_asked_once_per_try(
    freezer: FrozenDateTimeFactory, explicit: bool
) -> None:
    """#169: docked after a restart with no map shown, the S6 MaxV was asked 4 times per try (the
    re-asks within an update are for a moving vacuum) at every try of the backoff: 1132 "retry" answers
    in a day. A docked Roborock that has uploaded nothing answers "retry" to every re-ask. Asked whether
    it moves, a docked vacuum gets one ask per try and the usual 1- and 5-minute backoff; only the first
    try after setup, which cannot know yet, is re-asked."""
    span = timedelta(minutes=30)
    extractor = _no_map_extractor(moving=False, explicit=explicit)

    attempts = await _attempts_over(extractor, freezer, span)

    assert attempts == _expected_attempts(span)
    needed = [call.kwargs["map_needed"] for call in extractor._vacuum.get_map.await_args_list]
    assert needed == [True] + [False] * (len(attempts) - 1)
    assert extractor._map_cache.status is Status.FAILED_MAP_DOWNLOAD


@pytest.mark.parametrize(
    "failure",
    [MapNotUploadedException(explicit=True), MapNotUploadedException(), FailedMapDownloadException()],
    ids=["says not uploaded", "names no map", "download fails"],
)
async def test_docked_vacuum_without_a_map_that_starts_cleaning_is_downloaded_at_once(
    freezer: FrozenDateTimeFactory, failure: Exception
) -> None:
    """A docked vacuum without a map backs off (up to 5 minutes between tries). Its failures were never
    known to be idle ones, so a clean starting during the wait was not followed until the wait ended."""
    extractor = failing_extractor(moving=False)
    extractor._vacuum.get_map = AsyncMock(side_effect=failure)
    extractor._vacuum.map_signal = AsyncMock(return_value=None)
    await _attempts_over(extractor, freezer, timedelta(minutes=3))
    assert extractor.retry_after() is not None, "backing off"

    extractor._vacuum.should_update_map = AsyncMock(return_value=True)
    extractor._vacuum.get_map = AsyncMock(return_value=MAP)
    extractor._map_cache.map_image = b"image"  # skip drawing the mock map
    await extractor.get_data()

    assert extractor._vacuum.get_map.await_count == 1
    assert extractor._map_cache.status is Status.OK
