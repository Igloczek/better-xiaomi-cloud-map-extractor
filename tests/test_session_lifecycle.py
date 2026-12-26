"""XiaomiCloudMapExtractorConnector: how the cloud session is kept alive between map updates."""

from __future__ import annotations

import datetime

import pytest

from custom_components.better_xiaomi_cloud_map_extractor.connector.model import (
    XiaomiCloudMapExtractorConnectorStatus,
)
from custom_components.better_xiaomi_cloud_map_extractor.connector.utils.exceptions import (
    CaptchaRequiredException,
    FailedConnectionException,
    UserActionRequiredException,
    XiaomiCloudMapExtractorException,
)

from .fake_xiaomi import API, EXPIRED_SESSION_ANSWERS, PASS_TOKEN, SERVICE_LOGIN
from .cloud import make_connector, SessionSaver, stored_session, vacuum_cloud













# Map parsing is not under test; the session handling around the download is.
pytestmark = pytest.mark.usefixtures("no_map_parsing")






async def test_expiring_session_is_renewed_with_pass_token_not_password() -> None:
    cloud = vacuum_cloud()
    cloud.valid_service_tokens.add("stored-service-token")
    cloud.pass_token_login()
    cloud.password_login("captcha")  # what a password login would get on a server
    cloud.sts_issuing("renewed-service-token")
    saver = SessionSaver()
    connector = make_connector(cloud, stored_session(expires_in=datetime.timedelta(hours=6)), saver)

    data = await connector.get_data()

    assert data.status == XiaomiCloudMapExtractorConnectorStatus.OK
    assert cloud.password_login_count() == 0
    assert cloud.calls(SERVICE_LOGIN)[0].cookies["passToken"] == PASS_TOKEN
    assert saver.saved and saver.saved[-1].service_token == "renewed-service-token"


@pytest.mark.parametrize("expired_answer", EXPIRED_SESSION_ANSWERS)
async def test_token_rejected_by_api_is_renewed_and_map_download_retried(expired_answer: str) -> None:
    cloud = vacuum_cloud()  # "stored-service-token" is NOT valid any more
    cloud.expired_session_answer = EXPIRED_SESSION_ANSWERS[expired_answer]
    cloud.pass_token_login()
    cloud.password_login("captcha")
    cloud.sts_issuing("renewed-service-token")
    saver = SessionSaver()
    connector = make_connector(cloud, stored_session(expires_in=datetime.timedelta(days=20)), saver)

    data = await connector.get_data()

    assert data.status == XiaomiCloudMapExtractorConnectorStatus.OK
    assert data.map_data_raw == b"raw-map-bytes"
    assert cloud.password_login_count() == 0
    assert saver.saved[-1].service_token == "renewed-service-token"


async def test_network_timeout_never_triggers_a_login() -> None:
    cloud = vacuum_cloud()
    cloud.valid_service_tokens.add("stored-service-token")
    cloud.pass_token_login()
    cloud.password_login("captcha")

    def timeout(_request):
        raise TimeoutError()

    cloud.on("POST", f"{API}/v2/homeroom/gethome", timeout)
    connector = make_connector(cloud, stored_session(expires_in=datetime.timedelta(days=20)), SessionSaver())

    with pytest.raises(FailedConnectionException):
        await connector.get_data()

    assert cloud.calls(SERVICE_LOGIN) == []
    assert cloud.password_login_count() == 0


@pytest.mark.parametrize("expired_answer", EXPIRED_SESSION_ANSWERS)
async def test_rejected_pass_token_falls_back_to_password_login_and_surfaces_captcha(expired_answer: str) -> None:
    """A token Xiaomi revoked is never "no such vacuum": it ends in a login the user can act on."""
    cloud = vacuum_cloud()
    cloud.expired_session_answer = EXPIRED_SESSION_ANSWERS[expired_answer]
    cloud.pass_token_login(accepted=False)
    cloud.password_login("captcha")
    connector = make_connector(cloud, stored_session(expires_in=datetime.timedelta(days=20)), SessionSaver())

    with pytest.raises(CaptchaRequiredException):
        await connector.get_data()

    assert cloud.password_login_count() == 1


async def test_expiring_session_keeps_working_when_renewal_times_out() -> None:
    cloud = vacuum_cloud()
    cloud.valid_service_tokens.add("stored-service-token")
    cloud.password_login("captcha")

    def timeout(_request):
        raise TimeoutError()

    cloud.on("GET", SERVICE_LOGIN, timeout)
    connector = make_connector(cloud, stored_session(expires_in=datetime.timedelta(hours=6)), SessionSaver())

    data = await connector.get_data()

    assert data.status == XiaomiCloudMapExtractorConnectorStatus.OK
    assert cloud.password_login_count() == 0


async def test_failed_proactive_renewal_is_not_retried_on_every_update() -> None:
    cloud = vacuum_cloud()
    cloud.valid_service_tokens.add("stored-service-token")
    cloud.pass_token_login(accepted=False)
    cloud.password_login("captcha")
    connector = make_connector(cloud, stored_session(expires_in=datetime.timedelta(hours=6)), SessionSaver())

    await connector.get_data()
    connector.force_refresh()
    await connector.get_data()

    assert len(cloud.calls(SERVICE_LOGIN)) == 1
    assert cloud.password_login_count() == 0


async def test_first_password_login_is_persisted_so_restarts_reuse_it() -> None:
    """Entries imported from YAML start without a stored session."""
    cloud = vacuum_cloud()
    cloud.pass_token_login(accepted=False)
    cloud.password_login("ok")
    cloud.sts_issuing("token-from-password")
    saver = SessionSaver()
    connector = make_connector(cloud, None, saver)

    data = await connector.get_data()

    assert data.status == XiaomiCloudMapExtractorConnectorStatus.OK
    assert saver.saved[-1].service_token == "token-from-password"
    assert saver.saved[-1].pass_token == PASS_TOKEN


@pytest.mark.parametrize("answer", ["captcha", "two_factor", "invalid"])
async def test_first_login_that_needs_the_user_is_not_repeated_after_a_restart(answer: str) -> None:
    """Without a stored session too, as after a YAML import: every login would provoke another captcha."""
    cloud = vacuum_cloud()
    cloud.pass_token_login(accepted=False)
    cloud.password_login(answer)
    saver = SessionSaver()

    with pytest.raises(XiaomiCloudMapExtractorException):
        await make_connector(cloud, None, saver).get_data()
    assert cloud.password_login_count() == 1
    assert saver.saved

    with pytest.raises(UserActionRequiredException):
        await make_connector(cloud, saver.saved[-1], saver).get_data()
    assert cloud.password_login_count() == 1
