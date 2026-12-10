"""What the user sees when the background session can't be kept alive."""

from __future__ import annotations

import logging
from collections.abc import Generator
from unittest.mock import AsyncMock, patch

import pytest
from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.better_xiaomi_cloud_map_extractor.connector.utils.exceptions import (
    CaptchaRequiredException,
    FailedConnectionException,
    TwoFactorAuthRequiredException,
)
from custom_components.better_xiaomi_cloud_map_extractor.const import (
    CONF_TWO_FACTOR_CODE,
)
from .entries import make_entry, reauth_flows

PACKAGE = "custom_components.better_xiaomi_cloud_map_extractor"
CAPTCHA_BYTES = b"\xff\xd8\xff\xe0\x00\x10JFIF\x00captcha"
VERIFY_URL = "https://account.xiaomi.com/fe/service/identity/authStart?sid=xiaomiio&context=ctx123"




@pytest.fixture
def background_failure() -> Generator[AsyncMock]:
    """The map connector's update, as run by the coordinator."""
    with (
        patch(f"{PACKAGE}.restore_connector_config", return_value=None),
        patch(f"{PACKAGE}.connector.XiaomiCloudMapExtractorConnector.get_data") as get_data,
    ):
        yield get_data


async def setup_failing_entry(hass: HomeAssistant, error: Exception, get_data: AsyncMock) -> MockConfigEntry:
    get_data.side_effect = error
    entry = make_entry()
    entry.add_to_hass(hass)
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    return entry




async def test_network_failure_does_not_ask_user_to_reauthenticate(
    hass: HomeAssistant, background_failure: AsyncMock
) -> None:
    entry = await setup_failing_entry(hass, FailedConnectionException(TimeoutError()), background_failure)

    assert entry.state is ConfigEntryState.SETUP_RETRY
    assert reauth_flows(hass) == []


async def test_captcha_in_background_starts_reauth_without_logging_image_bytes(
    hass: HomeAssistant, background_failure: AsyncMock, caplog
) -> None:
    with caplog.at_level(logging.DEBUG):
        entry = await setup_failing_entry(
            hass, CaptchaRequiredException("https://account.xiaomi.com/pass/getCode", CAPTCHA_BYTES), background_failure
        )

    assert entry.state is ConfigEntryState.SETUP_ERROR
    assert "\\xff" not in caplog.text and "JFIF" not in caplog.text
    [flow] = reauth_flows(hass)
    assert flow["step_id"] == "reauth_captcha"


async def test_reauth_after_captcha_offers_login_with_saved_credentials(
    hass: HomeAssistant, background_failure: AsyncMock
) -> None:
    await setup_failing_entry(
        hass, CaptchaRequiredException("https://account.xiaomi.com/pass/getCode", CAPTCHA_BYTES), background_failure
    )
    [flow] = reauth_flows(hass)

    result = await hass.config_entries.flow.async_configure(flow["flow_id"], {})
    assert result["type"] is FlowResultType.MENU
    assert result["menu_options"][0] == "auth_saved_credentials"

    with patch(f"{PACKAGE}.flow.login.XiaomiCloudConnector", autospec=True) as connector_cls:
        connector_cls.return_value.login_with_credentials = AsyncMock(
            side_effect=CaptchaRequiredException("https://account.xiaomi.com/pass/getCode", CAPTCHA_BYTES)
        )
        result = await hass.config_entries.flow.async_configure(
            flow["flow_id"], {"next_step_id": "auth_saved_credentials"}
        )

    connector_cls.return_value.login_with_credentials.assert_awaited_once_with("user@example.com", "stored-password")
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "auth_captcha"


async def test_identity_verification_in_background_shows_the_link_in_reauth(
    hass: HomeAssistant, background_failure: AsyncMock
) -> None:
    await setup_failing_entry(
        hass, TwoFactorAuthRequiredException(VERIFY_URL, "ctx123"), background_failure
    )
    [flow] = reauth_flows(hass)

    assert flow["step_id"] == "reauth_verification"
    # Re-render the current step to read its placeholders.
    result = await hass.config_entries.flow.async_configure(flow["flow_id"])
    assert result["step_id"] == "reauth_verification"
    assert result["description_placeholders"]["verification_url"] == VERIFY_URL


async def test_two_factor_step_shows_the_link_and_can_retry_after_browser_verification(
    hass: HomeAssistant,
) -> None:
    entry = make_entry()
    entry.add_to_hass(hass)
    with patch(f"{PACKAGE}.flow.login.XiaomiCloudConnector", autospec=True) as connector_cls:
        connector = connector_cls.return_value
        connector.login_with_credentials = AsyncMock(
            side_effect=[
                TwoFactorAuthRequiredException(VERIFY_URL, "ctx123"),
                CaptchaRequiredException("https://account.xiaomi.com/pass/getCode", CAPTCHA_BYTES),
            ]
        )
        result = await entry.start_reauth_flow(hass)
        result = await hass.config_entries.flow.async_configure(result["flow_id"], {})
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {"next_step_id": "auth_saved_credentials"}
        )
        assert result["step_id"] == "auth_two_factor"
        assert result["description_placeholders"]["verification_url"] == VERIFY_URL

        # The user verified in the browser instead of typing a code: submitting empty retries the login.
        result = await hass.config_entries.flow.async_configure(result["flow_id"], {CONF_TWO_FACTOR_CODE: ""})

    assert connector.login_with_credentials.await_count == 2
    connector.continue_login_with_two_factor.assert_not_called()
    assert result["step_id"] == "auth_captcha"


def test_translations_cover_new_steps() -> None:
    import json
    from pathlib import Path

    translations = json.loads(
        (Path(__file__).parents[1] / "custom_components/better_xiaomi_cloud_map_extractor/translations/en.json").read_text()
    )
    steps = translations["config"]["step"]
    for step in ("reauth_captcha", "reauth_verification", "reauth_confirm"):
        assert step in steps
    assert "{verification_url}" in steps["reauth_verification"]["description"]
    assert "{verification_url}" in steps["auth_two_factor"]["description"]
    assert "auth_saved_credentials" in steps["auth_method_selection"]["menu_options"]
    for key in ("captcha_required", "verification_required", "invalid_credentials", "session_expired"):
        assert key in translations["exceptions"]
