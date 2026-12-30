"""Session recovery never repeats what Xiaomi already refused, and never emails the user on its own.

Against the fake cloud with Xiaomi's real refusals: a refused passToken is not tried again until it
changes; while a failed password login waits, nothing is asked at all; a background login that needs
the user (captcha, identity verification, wrong password) is stored with the session, so after a
restart setup starts reauth without calling Xiaomi; and only the config flow makes Xiaomi send a
verification code.
"""

from __future__ import annotations

import dataclasses
import datetime
from collections.abc import Generator
from typing import Any
from unittest.mock import patch

import pytest
from freezegun.api import FrozenDateTimeFactory
from homeassistant import config_entries
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import CONF_PASSWORD, CONF_USERNAME
from homeassistant.core import HomeAssistant

from custom_components.better_xiaomi_cloud_map_extractor.connector.cloud_session import (
    PASSWORD_LOGIN_RETRY_INTERVAL,
)
from custom_components.better_xiaomi_cloud_map_extractor.connector.utils.exceptions import (
    CaptchaRequiredException,
    FailedConnectionException,
    InvalidCredentialsException,
    RetryLaterException,
    TwoFactorAuthRequiredException,
    UserActionRequiredException,
)

from .fake_xiaomi import ACCOUNT, PASS_TOKEN, SERVICE_LOGIN_AUTH2, FakeXiaomiCloud, bad_gateway
from .cloud import (
    STORE_KEY,
    SessionSaver,
    make_connector,
    pass_token_renewals,
    stored_session,
    stored_session_data,
    vacuum_cloud,
)
from .const import PASSWORD
from .entries import make_entry, reauth_flows

# Map parsing is not under test; the session handling around the download is.
pytestmark = pytest.mark.usefixtures("no_map_parsing")

PACKAGE = "custom_components.better_xiaomi_cloud_map_extractor"
VERIFICATION_URL = f"{ACCOUNT}/fe/service/identity/authStart?sid=xiaomiio&context=ctx123"
# What a background login must never ask for: sending the code emails or texts the user.
CODE_SENDING = (
    f"{ACCOUNT}/fe/service/identity/authStart",
    f"{ACCOUNT}/identity/list",
    f"{ACCOUNT}/identity/auth/verifyEmail",
    f"{ACCOUNT}/identity/auth/sendEmailTicket",
)


def rejected_session_cloud(password_outcome: str) -> FakeXiaomiCloud:
    """The stored serviceToken is rejected (401) and Xiaomi refuses the passToken (code 70016)."""
    cloud = vacuum_cloud()
    cloud.pass_token_login(accepted=False)
    cloud.password_login(password_outcome)
    return cloud


# --- connector: what is asked of Xiaomi -------------------------------------------------------------


async def test_refused_pass_token_is_not_tried_again_while_the_password_login_waits(
    freezer: FrozenDateTimeFactory,
) -> None:
    cloud = rejected_session_cloud("ok")
    cloud.on("POST", SERVICE_LOGIN_AUTH2, bad_gateway)  # the password login runs into an outage
    connector = make_connector(cloud, stored_session(expires_in=datetime.timedelta(days=20)), SessionSaver())

    with pytest.raises(FailedConnectionException):
        await connector.get_data()
    for _ in range(9):  # the coordinator retries, the user presses refresh
        connector.force_refresh()
        with pytest.raises(RetryLaterException):
            await connector.get_data()

    assert pass_token_renewals(cloud) == 1
    assert cloud.password_login_count() == 1

    # Once the wait is over, the same refused passToken is still skipped: straight to the password.
    freezer.tick(PASSWORD_LOGIN_RETRY_INTERVAL + datetime.timedelta(seconds=1))
    connector.force_refresh()
    with pytest.raises(FailedConnectionException):
        await connector.get_data()
    assert pass_token_renewals(cloud) == 1
    assert cloud.password_login_count() == 2


async def test_background_identity_verification_sends_no_code() -> None:
    cloud = rejected_session_cloud("two_factor")
    connector = make_connector(cloud, stored_session(expires_in=datetime.timedelta(days=20)), SessionSaver())

    with pytest.raises(TwoFactorAuthRequiredException) as raised:
        await connector.get_data()

    assert raised.value.url == VERIFICATION_URL
    assert raised.value.code_sent is False
    assert [r.url for r in cloud.requests if r.endpoint in CODE_SENDING] == []


@pytest.mark.parametrize(
    ("outcome", "error", "reason", "verification_url"),
    [
        ("captcha", CaptchaRequiredException, "captcha_required", None),
        ("two_factor", TwoFactorAuthRequiredException, "verification_required", VERIFICATION_URL),
        ("invalid", InvalidCredentialsException, "invalid_credentials", None),
    ],
)
async def test_login_that_needs_the_user_is_stored_and_not_retried_after_a_restart(
    outcome: str, error: type[Exception], reason: str, verification_url: str | None
) -> None:
    cloud = rejected_session_cloud(outcome)
    saver = SessionSaver()
    stored = stored_session(expires_in=datetime.timedelta(days=20))
    connector = make_connector(cloud, stored, saver)

    with pytest.raises(error):
        await connector.get_data()

    saved = saver.saved[-1]
    assert (saved.needs_user, saved.verification_url) == (reason, verification_url)
    # The session that may still be renewed later is kept as it was.
    assert (saved.service_token, saved.pass_token) == (stored.service_token, PASS_TOKEN)

    requests = len(cloud.requests)
    connector.force_refresh()
    with pytest.raises(UserActionRequiredException):
        await connector.get_data()

    restarted = make_connector(cloud, saved, SessionSaver())
    with pytest.raises(UserActionRequiredException) as raised:
        await restarted.get_data()
    assert (raised.value.reason, raised.value.verification_url) == (reason, verification_url)
    assert len(cloud.requests) == requests


async def test_outage_during_the_password_login_is_not_stored_as_needing_the_user() -> None:
    cloud = rejected_session_cloud("ok")
    cloud.on("POST", SERVICE_LOGIN_AUTH2, bad_gateway)
    saver = SessionSaver()
    connector = make_connector(cloud, stored_session(expires_in=datetime.timedelta(days=20)), saver)

    with pytest.raises(FailedConnectionException):
        await connector.get_data()

    assert all(saved.needs_user is None for saved in saver.saved)


async def test_session_stored_after_a_new_login_needs_nobody() -> None:
    """A store written before the user logged in again (reauth saves a fresh one) sets up normally."""
    cloud = vacuum_cloud()
    cloud.valid_service_tokens.add("stored-service-token")
    saver = SessionSaver()
    stored = dataclasses.replace(stored_session(expires_in=datetime.timedelta(days=20)), needs_user=None)

    data = await make_connector(cloud, stored, saver).get_data()

    assert data.map_data_raw == b"raw-map-bytes"


# --- Home Assistant: setup and reauth -----------------------------------------------------------


def store_data(**changes: Any) -> dict[str, Any]:
    return stored_session_data(dataclasses.replace(stored_session(expires_in=datetime.timedelta(days=20)), **changes))


@pytest.fixture
def ha_cloud() -> Generator[FakeXiaomiCloud]:
    """The entry sets up with the real connector against a cloud that refuses the stored session."""
    cloud = FakeXiaomiCloud()
    with patch(f"{PACKAGE}.async_create_clientsession", lambda _hass: cloud.session_creator()):
        yield cloud


async def setup_entry(hass: HomeAssistant) -> config_entries.ConfigEntry:
    entry = make_entry()
    entry.add_to_hass(hass)
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    return entry


@pytest.mark.parametrize("has_session", [False, True], ids=["first-login", "stored-session"])
@pytest.mark.parametrize(
    ("outcome", "reason", "step_id"),
    [
        ("captcha", "captcha_required", "reauth_captcha"),
        ("two_factor", "verification_required", "reauth_verification"),
        ("invalid", "invalid_credentials", "reauth_confirm"),
    ],
)
async def test_setup_after_a_restart_starts_reauth_without_calling_xiaomi(
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
    ha_cloud: FakeXiaomiCloud,
    has_session: bool,
    outcome: str,
    reason: str,
    step_id: str,
) -> None:
    if has_session:
        hass_storage[STORE_KEY] = store_data()
    else:
        assert STORE_KEY not in hass_storage
    refusing = rejected_session_cloud(outcome)
    ha_cloud.routes = refusing.routes

    entry = await setup_entry(hass)

    assert entry.state is ConfigEntryState.SETUP_ERROR
    [flow] = reauth_flows(hass)
    assert flow["step_id"] == step_id
    assert [r.endpoint for r in ha_cloud.requests if r.endpoint in CODE_SENDING] == []
    assert ha_cloud.password_login_count() == 1
    persisted = hass_storage.get(STORE_KEY)

    # Home Assistant restarts with the reauth still open: setup asks Xiaomi nothing.
    requests = len(ha_cloud.requests)
    hass.config_entries.flow.async_abort(flow["flow_id"])
    await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()

    assert ha_cloud.password_login_count() == 1
    assert len(ha_cloud.requests) == requests
    assert persisted is not None
    saved = persisted["data"]["connector_config"]
    assert saved["needs_user"] == reason
    if not has_session:
        assert saved["username"] is None
        assert saved["password"] is None
    assert entry.state is ConfigEntryState.SETUP_ERROR
    [flow] = reauth_flows(hass)
    assert flow["step_id"] == step_id
    await complete_reauth(hass, hass_storage, ha_cloud, entry, new_password=outcome == "invalid")


async def test_stored_verification_opens_reauth_with_its_link(
    hass: HomeAssistant, hass_storage: dict[str, Any], ha_cloud: FakeXiaomiCloud
) -> None:
    hass_storage[STORE_KEY] = store_data(needs_user="verification_required", verification_url=VERIFICATION_URL)

    await setup_entry(hass)

    assert ha_cloud.requests == []
    [flow] = reauth_flows(hass)
    result = await hass.config_entries.flow.async_configure(flow["flow_id"])
    assert result["step_id"] == "reauth_verification"
    assert result["description_placeholders"]["verification_url"] == VERIFICATION_URL


async def test_reauth_clears_the_stored_need_and_the_map_updates_again(
    hass: HomeAssistant, hass_storage: dict[str, Any], ha_cloud: FakeXiaomiCloud
) -> None:
    hass_storage[STORE_KEY] = store_data(needs_user="captcha_required")
    entry = await setup_entry(hass)
    assert ha_cloud.requests == []
    await complete_reauth(hass, hass_storage, ha_cloud, entry, new_password=False)


async def complete_reauth(
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
    ha_cloud: FakeXiaomiCloud,
    entry: config_entries.ConfigEntry,
    *,
    new_password: bool,
) -> None:
    working = vacuum_cloud()
    working.pass_token_login()
    working.password_login("ok")
    working.sts_issuing("password-service-token")
    ha_cloud.routes = working.routes
    [flow] = reauth_flows(hass)
    with patch(f"{PACKAGE}.flow.login.async_create_clientsession", lambda _hass: ha_cloud.session_creator()):
        configure = hass.config_entries.flow.async_configure
        await configure(flow["flow_id"], {})
        if new_password:
            await configure(flow["flow_id"], {"next_step_id": "auth_credentials"})
            result = await configure(
                flow["flow_id"], {CONF_USERNAME: entry.data[CONF_USERNAME], CONF_PASSWORD: PASSWORD}
            )
        else:
            result = await configure(flow["flow_id"], {"next_step_id": "auth_saved_credentials"})
        await hass.async_block_till_done()  # reauth only logs in: no form for the vacuum follows

    assert result["reason"] == "reauth_successful"
    if new_password:
        assert entry.data[CONF_PASSWORD] == PASSWORD
    stored = hass_storage[STORE_KEY]["data"]["connector_config"]
    assert stored["needs_user"] is None
    assert stored["service_token"] == "password-service-token"
    assert entry.state is ConfigEntryState.LOADED
    assert reauth_flows(hass) == []
