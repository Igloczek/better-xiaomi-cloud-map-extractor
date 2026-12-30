"""CloudSession: the session the map updates use, tested at its own interface.

The update cycle tests (test_session_lifecycle.py, test_transient_errors.py) drive it through the
map update against the fake cloud; these cover the cases that are hard to reach from there.
"""

from __future__ import annotations

import logging
from datetime import timedelta
from unittest.mock import AsyncMock, MagicMock

import pytest
from freezegun.api import FrozenDateTimeFactory

from custom_components.better_xiaomi_cloud_map_extractor.connector import cloud_session
from custom_components.better_xiaomi_cloud_map_extractor.connector.cloud_session import (
    PASSWORD_LOGIN_RETRY_INTERVAL,
    RENEWAL_RETRY_INTERVAL,
    CloudSession,
)
from custom_components.better_xiaomi_cloud_map_extractor.connector.utils.exceptions import (
    FailedConnectionException,
    FailedLoginException,
    InvalidCredentialsException,
    RetryLaterException,
)
from custom_components.better_xiaomi_cloud_map_extractor.connector.xiaomi_cloud.client import XiaomiCloudClient


def _config(username: str | None = "user@example.com", password: str | None = "made-up-password") -> MagicMock:
    return MagicMock(username=username, password=password, server="de")


def _session(
    *, has_token: bool = True, expiring: bool = False, pass_token: bool = True, config: MagicMock | None = None
) -> tuple[CloudSession, MagicMock, AsyncMock]:
    saver = AsyncMock()
    session = CloudSession(MagicMock(), config or _config(), None, saver)
    connector = MagicMock(spec=XiaomiCloudClient)
    connector.has_service_token.return_value = has_token
    connector.is_session_expiring.return_value = expiring
    connector.has_pass_token.return_value = pass_token
    session.client = connector
    return session, connector, saver


async def test_working_session_is_used_as_is() -> None:
    session, connector, saver = _session()

    assert await session.connect() is connector

    connector.renew_session.assert_not_called()
    connector.login_with_credentials.assert_not_called()
    saver.assert_not_awaited()


async def test_expiring_session_renewal_refused_is_retried_an_hour_later(freezer: FrozenDateTimeFactory) -> None:
    session, connector, saver = _session(expiring=True)
    connector.renew_session = AsyncMock(return_value=False)

    await session.connect()
    await session.connect()
    assert connector.renew_session.await_count == 1

    freezer.tick(RENEWAL_RETRY_INTERVAL)
    await session.connect()
    assert connector.renew_session.await_count == 2
    saver.assert_not_awaited()


async def test_expiring_session_is_kept_while_xiaomi_cannot_be_reached() -> None:
    session, connector, _ = _session(expiring=True)
    connector.renew_session = AsyncMock(side_effect=FailedConnectionException(TimeoutError()))

    assert await session.connect() is connector
    connector.login_with_credentials.assert_not_called()


async def test_renewed_session_is_stored() -> None:
    session, connector, saver = _session(has_token=False)
    connector.renew_session = AsyncMock(return_value=True)

    await session.connect()

    saver.assert_awaited_once_with(connector.to_config.return_value)
    connector.login_with_credentials.assert_not_called()


async def test_without_stored_credentials_no_password_login_is_tried() -> None:
    session, connector, _ = _session(pass_token=False, config=_config(password=None))

    with pytest.raises(FailedLoginException):
        await session.recover()
    connector.login_with_credentials.assert_not_called()


async def test_failed_password_login_waits_before_the_next_one(freezer: FrozenDateTimeFactory) -> None:
    session, connector, _ = _session(pass_token=False)
    connector.login_with_credentials = AsyncMock(side_effect=InvalidCredentialsException())

    with pytest.raises(InvalidCredentialsException):
        await session.recover()
    with pytest.raises(RetryLaterException):
        await session.recover()
    assert connector.login_with_credentials.await_count == 1

    freezer.tick(PASSWORD_LOGIN_RETRY_INTERVAL + timedelta(seconds=1))
    connector.login_with_credentials = AsyncMock(return_value="service-token")
    await session.recover()
    connector.login_with_credentials.assert_awaited_once()


async def test_login_without_a_service_token_is_a_failed_login(caplog: pytest.LogCaptureFixture) -> None:
    session, connector, saver = _session(has_token=False, pass_token=False)
    connector.login_with_credentials = AsyncMock(return_value=None)

    with pytest.raises(FailedLoginException):
        await session.recover()
    assert "Not authenticated!" in caplog.text
    saver.assert_not_awaited()


async def test_session_that_cannot_be_stored_is_still_used(caplog: pytest.LogCaptureFixture) -> None:
    session, connector, saver = _session(has_token=False)
    connector.renew_session = AsyncMock(return_value=True)
    saver.side_effect = OSError("disk full")

    with caplog.at_level(logging.WARNING):
        assert await session.connect() is connector
    assert "Failed to store the Xiaomi Cloud session: OSError" in caplog.text
    assert "disk full" not in caplog.text


async def test_without_a_saver_a_new_session_is_only_kept_in_memory() -> None:
    session = CloudSession(MagicMock(), _config(), None)
    connector = MagicMock(spec=XiaomiCloudClient)
    connector.has_service_token.return_value = False
    connector.has_pass_token.return_value = True
    connector.renew_session = AsyncMock(return_value=True)
    session.client = connector

    await session.connect()

    connector.to_config.assert_not_called()


def test_logs_under_the_update_loop() -> None:
    from custom_components.better_xiaomi_cloud_map_extractor.connector import cloud_session

    assert cloud_session._LOGGER.name == "custom_components.better_xiaomi_cloud_map_extractor.connector"


async def test_refused_pass_token_is_tried_again_once_it_changes() -> None:
    session, connector, _ = _session(has_token=False)
    connector.current_pass_token.return_value = "refused-pass-token"
    connector.renew_session = AsyncMock(return_value=False)
    connector.login_with_credentials = AsyncMock(side_effect=FailedConnectionException(TimeoutError()))

    with pytest.raises(FailedConnectionException):
        await session.recover()
    session._last_failed_password_login = None  # the wait after the failed login is not under test
    with pytest.raises(FailedConnectionException):
        await session.recover()
    assert connector.renew_session.await_count == 1

    session._last_failed_password_login = None
    connector.current_pass_token.return_value = "new-pass-token"
    connector.renew_session = AsyncMock(return_value=True)
    await session.recover()
    connector.renew_session.assert_awaited_once()


async def test_waiting_password_login_is_checked_before_any_renewal() -> None:
    session, connector, _ = _session(has_token=False, pass_token=False)
    connector.login_with_credentials = AsyncMock(side_effect=FailedConnectionException(TimeoutError()))
    with pytest.raises(FailedConnectionException):
        await session.recover()

    connector.has_pass_token.return_value = True
    connector.renew_session = AsyncMock(return_value=True)
    with pytest.raises(RetryLaterException):
        await session.recover()
    connector.renew_session.assert_not_called()


async def test_background_password_login_asks_xiaomi_to_send_no_code() -> None:
    session, connector, _ = _session(pass_token=False)
    connector.login_with_credentials = AsyncMock(return_value="service-token")

    await session.recover()

    connector.login_with_credentials.assert_awaited_once_with(
        "user@example.com", "made-up-password", send_verification_code=False
    )


@pytest.fixture
def uptime(monkeypatch: pytest.MonkeyPatch) -> MagicMock:
    clock = MagicMock()
    clock.monotonic.return_value = 1000.0
    monkeypatch.setattr(cloud_session, "time", clock, raising=False)
    return clock.monotonic


@pytest.mark.parametrize("hours", [-1, 1])
async def test_password_retry_ignores_wall_clock_jump(
    freezer: FrozenDateTimeFactory, uptime: MagicMock, hours: int
) -> None:
    session, connector, _ = _session(has_token=False, pass_token=False)
    login = connector.login_with_credentials = AsyncMock(side_effect=FailedConnectionException(TimeoutError()))
    with pytest.raises(FailedConnectionException):
        await session.connect()

    freezer.tick(timedelta(hours=hours))
    for elapsed in (0, 899):
        uptime.return_value = 1000.0 + elapsed
        assert session.password_login_retry_after() == 900 - elapsed
        with pytest.raises(RetryLaterException) as waiting:
            await session.connect()
        assert waiting.value.retry_after == 900 - elapsed
        assert login.await_count == 1

    uptime.return_value += 1
    assert session.password_login_retry_after() is None
    with pytest.raises(FailedConnectionException):
        await session.connect()
    assert login.await_count == 2


@pytest.mark.parametrize("hours", [-1, 1])
async def test_proactive_renewal_ignores_wall_clock_jump(
    freezer: FrozenDateTimeFactory, uptime: MagicMock, hours: int
) -> None:
    session, connector, _ = _session(expiring=True)
    renew = connector.renew_session = AsyncMock(return_value=False)
    await session.connect()

    freezer.tick(timedelta(hours=hours))
    for elapsed in (0, 3599):
        uptime.return_value = 1000.0 + elapsed
        assert await session.connect() is connector
        assert renew.await_count == 1

    uptime.return_value += 1
    assert await session.connect() is connector
    assert renew.await_count == 2
    connector.login_with_credentials.assert_not_called()


async def test_reactive_recovery_does_not_wait_for_proactive_renewal() -> None:
    session, connector, _ = _session(expiring=True)
    connector.renew_session = AsyncMock(side_effect=[False, True])
    await session.connect()
    assert connector.renew_session.await_count == 1

    await session.recover()
    assert connector.renew_session.await_count == 2
    connector.login_with_credentials.assert_not_called()
