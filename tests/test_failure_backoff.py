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
    RetryLaterException,
)
from custom_components.better_xiaomi_cloud_map_extractor.connector.vacuums.base.vacuum_base import (
    MapDownload,
    MapUpdateTimings,
)
from custom_components.better_xiaomi_cloud_map_extractor.connector.xiaomi_cloud.connector import XiaomiCloudConnector
from custom_components.better_xiaomi_cloud_map_extractor.const import DEFAULT_UPDATE_INTERVAL
from custom_components.better_xiaomi_cloud_map_extractor.coordinator import (
    XiaomiCloudMapExtractorDataUpdateCoordinator,
)

LOGGER = "custom_components.better_xiaomi_cloud_map_extractor"
MAP = MapDownload(MagicMock(name="map_data"), b"raw map", MapUpdateTimings())


def _extractor(*, moving: bool | None = None) -> XiaomiCloudMapExtractorConnector:
    extractor = XiaomiCloudMapExtractorConnector(MagicMock(), MagicMock(model="viomi.vacuum.x1"), None)
    extractor._cloud.cloud_connector = MagicMock(spec=XiaomiCloudConnector)
    extractor._cloud.cloud_connector.has_service_token.return_value = True
    extractor._cloud.cloud_connector.is_session_expiring.return_value = False
    vacuum = MagicMock()
    vacuum.get_map = AsyncMock(side_effect=FailedMapDownloadException())
    vacuum.should_update_map = AsyncMock(return_value=moving)
    vacuum.lan_reachable = None
    extractor._vacuum_connector = vacuum
    return extractor


async def _attempts_over(
    extractor: XiaomiCloudMapExtractorConnector, freezer: FrozenDateTimeFactory, span: timedelta
) -> list[int]:
    """The update numbers (one every DEFAULT_UPDATE_INTERVAL, the first at 0) that tried a download."""
    attempts = []
    for update in range(int(span / DEFAULT_UPDATE_INTERVAL)):
        before = extractor._vacuum_connector.get_map.await_count
        with contextlib.suppress(Exception):  # raised failures are what some tests drive
            await extractor.get_data()
        if extractor._vacuum_connector.get_map.await_count > before:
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
    extractor = _extractor(moving=moving)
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
    extractor = _extractor(moving=True)
    await _attempts_over(extractor, freezer, timedelta(minutes=2))  # backing off: 3 fast failures, one at 1 min

    extractor._vacuum_connector.get_map = AsyncMock(return_value=MAP)
    extractor._map_cache.map_image = b"image"  # skip drawing the mock map
    freezer.tick(timedelta(minutes=5))
    await extractor.get_data()
    assert extractor._map_cache.status is Status.OK

    extractor._vacuum_connector.get_map = AsyncMock(side_effect=FailedMapDownloadException())
    assert await _attempts_over(extractor, freezer, timedelta(minutes=2)) == [0, 1, 2, 8]  # from the start again


async def test_force_map_update_downloads_at_once_while_backing_off(freezer: FrozenDateTimeFactory) -> None:
    extractor = _extractor(moving=True)
    await _attempts_over(extractor, freezer, timedelta(minutes=2))
    calls = extractor._vacuum_connector.get_map.await_count
    assert extractor.retry_after() is not None

    extractor.force_refresh()
    await extractor.get_data()

    assert extractor._vacuum_connector.get_map.await_count == calls + 1
    # The forced attempt starts a new count: the next updates try again before backing off.
    assert extractor.retry_after() is None
    assert await _attempts_over(extractor, freezer, timedelta(seconds=30)) == [0, 1]


async def test_raised_failure_is_raised_again_while_backing_off(freezer: FrozenDateTimeFactory) -> None:
    """A failure without a map to show (a cloud outage) keeps failing the update during the wait,
    without asking the cloud; Home Assistant is told when to try again."""
    extractor = _extractor(moving=True)
    outage = FailedConnectionException(TimeoutError())
    extractor._vacuum_connector.get_map = AsyncMock(side_effect=outage)

    attempts = await _attempts_over(extractor, freezer, timedelta(minutes=2))

    assert attempts == [0, 1, 2, 8]
    assert extractor.retry_after() == pytest.approx(
        (FAILURE_BACKOFF[-1] - (DEFAULT_UPDATE_INTERVAL * 4)).total_seconds()
    )
    with pytest.raises(FailedConnectionException):
        await extractor.get_data()
    assert extractor._vacuum_connector.get_map.await_count == 4


async def test_password_login_throttle_says_when_to_retry(freezer: FrozenDateTimeFactory) -> None:
    extractor = _extractor(moving=True)
    connector = extractor._cloud.cloud_connector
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
    extractor = _extractor(moving=True)

    await _attempts_over(extractor, freezer, timedelta(minutes=20))
    extractor.force_refresh()
    await extractor.get_data()  # a forced attempt that fails too is not a new first failure

    loud = [r for r in caplog.records if r.name.startswith(LOGGER) and r.levelno >= logging.WARNING]
    assert len(loud) == 1, [r.getMessage() for r in loud]
    assert "viomi.vacuum.x1" in loud[0].getMessage()

    caplog.clear()
    extractor._vacuum_connector.get_map = AsyncMock(return_value=MAP)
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
    extractor = _extractor(moving=True)
    vacuum = extractor._vacuum_connector

    async def off_the_lan():
        vacuum.lan_reachable = False
        raise FailedMapDownloadException()

    vacuum.get_map = AsyncMock(side_effect=off_the_lan)

    attempts = await _attempts_over(extractor, freezer, timedelta(minutes=2))

    assert attempts == list(range(12))
    loud = [r for r in caplog.records if r.name.startswith(LOGGER) and r.levelno >= logging.WARNING]
    assert len(loud) == 1, [r.getMessage() for r in loud]
    assert "does not answer on the local network" in loud[0].getMessage()
