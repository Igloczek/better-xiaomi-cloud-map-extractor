"""Xiaomi answering and refusing (a 4xx such as HTTP 426) is never read as "Xiaomi could not be reached".

#130: on the cn host, Mi Home answered `gethome` with HTTP 426 straight away for a session imported from
the original integration. It was read as an outage, so the entry retried setup forever and the repair
said Xiaomi Cloud could not be reached; no renewal or login was ever tried. The fake cloud only ever
answered 200, 401/403 or 5xx, so nothing covered an answer in between. Now a refusal gets the passToken
renewal, then at most one password login; a QR entry without a password gets reauth; and when even a
fresh session is refused, Repairs says so with the status, without a login on every update or restart.
"""

from __future__ import annotations

import dataclasses
import datetime
from collections.abc import Generator
from typing import Any
from unittest.mock import patch

import pytest
from homeassistant.components.repairs import repairs_flow_manager
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import CONF_PASSWORD, CONF_USERNAME
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import issue_registry as ir
from homeassistant.helpers.device_registry import format_mac
from homeassistant.setup import async_setup_component
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.better_xiaomi_cloud_map_extractor.connector import XiaomiCloudMapExtractorConnector
from custom_components.better_xiaomi_cloud_map_extractor.connector.utils.exceptions import (
    CloudRefusedException,
    FailedConnectionException,
    SessionRefusedException,
)
from custom_components.better_xiaomi_cloud_map_extractor.connector.xiaomi_cloud.client import XiaomiCloudClient
from custom_components.better_xiaomi_cloud_map_extractor.const import CONF_SERVER, DOMAIN, STORAGE_VERSION

from .cloud import MAP_URL, SessionSaver, list_vacuum_in, map_configuration, stored_session
from .entries import make_entry, reauth_flows
from .fake_xiaomi import (
    SERVICE_LOGIN,
    SERVICE_LOGIN_AUTH2,
    FakeResponse,
    FakeXiaomiCloud,
    api_host,
    bad_gateway,
)
from .log_secrets import MAP_URL_SIGNATURE

pytestmark = pytest.mark.usefixtures("no_map_parsing")

PACKAGE = "custom_components.better_xiaomi_cloud_map_extractor"
GETHOME_CN = f"{api_host('cn')}/v2/homeroom/gethome"
STORED_TOKEN = "stored-service-token"
RENEWED_TOKEN = "renewed-service-token"
LOGIN_TOKEN = "password-service-token"


def cn_cloud() -> FakeXiaomiCloud:
    """The reporter's setup: the vacuum in the cn region, where the API host has no region prefix."""
    cloud = FakeXiaomiCloud()
    list_vacuum_in(cloud, "cn")
    cloud.encrypted_api(
        "/v2/home/get_interim_file_url",
        {"result": {"url": f"{MAP_URL}?Expires=1&Signature={MAP_URL_SIGNATURE}"}},
        server="cn",
    )
    cloud.on("GET", MAP_URL, lambda r: FakeResponse(body=b"raw-map-bytes"))
    cloud.valid_service_tokens.add(STORED_TOKEN)
    return cloud


def renewing(cloud: FakeXiaomiCloud) -> None:
    """The passToken renews the session; the STS callback hands out RENEWED_TOKEN."""
    cloud.pass_token_login()
    cloud.sts_issuing(RENEWED_TOKEN)


def logging_in(cloud: FakeXiaomiCloud) -> None:
    """The passToken is refused (code 70016) and the password login goes through, issuing LOGIN_TOKEN."""
    cloud.pass_token_login(accepted=False)
    cloud.password_login("ok")
    cloud.sts_issuing(LOGIN_TOKEN)


def cn_session(**changes: Any):
    return dataclasses.replace(stored_session(expires_in=datetime.timedelta(days=20)), server="cn", **changes)


def cn_connector(cloud: FakeXiaomiCloud, session, saver: SessionSaver, **config: Any):
    configuration = dataclasses.replace(map_configuration(), server="cn", **config)
    return XiaomiCloudMapExtractorConnector(cloud.session_creator, configuration, session, saver)


def pass_token_renewals(cloud: FakeXiaomiCloud) -> int:
    return sum(1 for r in cloud.calls(SERVICE_LOGIN) if r.cookies.get("passToken"))


def password_logins(cloud: FakeXiaomiCloud) -> int:
    return len(cloud.calls(SERVICE_LOGIN_AUTH2))


def cloud_session_health(connector: XiaomiCloudMapExtractorConnector) -> dict[str, Any]:
    return connector._health.as_dict()["stages"]["cloud_session"]


# --- connector -------------------------------------------------------------------------------------


async def test_refused_session_is_renewed_and_the_map_downloads() -> None:
    """A stale session refused with 426 is recovered like a rejected one, not waited out as an outage."""
    cloud = cn_cloud()
    cloud.refuse(GETHOME_CN, service_tokens={STORED_TOKEN})
    renewing(cloud)
    saver = SessionSaver()

    data = await cn_connector(cloud, cn_session(), saver).get_data()

    assert data.map_data_raw == b"raw-map-bytes"
    assert pass_token_renewals(cloud) == 1
    assert password_logins(cloud) == 0
    assert saver.saved[-1].service_token == RENEWED_TOKEN


async def test_refusal_after_renewal_logs_in_once_then_says_xiaomi_refused() -> None:
    cloud = cn_cloud()
    cloud.refuse(GETHOME_CN)  # every session, fresh ones too
    renewing(cloud)
    cloud.password_login("ok")
    saver = SessionSaver()
    connector = cn_connector(cloud, cn_session(), saver)

    with pytest.raises(CloudRefusedException) as raised:
        await connector.get_data()

    assert raised.value.status == 426
    assert (pass_token_renewals(cloud), password_logins(cloud)) == (1, 1)
    assert saver.saved[-1].refused_status == 426
    health = cloud_session_health(connector)
    assert (health["status"], health["reason"]) == ("failed", "cloud_refused")
    assert health["detail"]["http_status"] == 426
    assert health["detail"]["after"] == "password_login"

    # The next update asks Xiaomi again, but neither renews nor logs in for the same refusal.
    connector.force_refresh()
    with pytest.raises(CloudRefusedException):
        await connector.get_data()

    assert (pass_token_renewals(cloud), password_logins(cloud)) == (1, 1)
    assert len(cloud.calls(GETHOME_CN)) == 4


async def test_refusal_without_a_pass_token_logs_in_once() -> None:
    cloud = cn_cloud()
    cloud.refuse(GETHOME_CN)
    logging_in(cloud)

    with pytest.raises(CloudRefusedException):
        await cn_connector(cloud, cn_session(pass_token=None), SessionSaver()).get_data()

    assert (pass_token_renewals(cloud), password_logins(cloud)) == (0, 1)


async def test_stored_refusal_survives_a_restart_and_clears_once_xiaomi_answers() -> None:
    cloud = cn_cloud()
    cloud.refuse(GETHOME_CN)
    renewing(cloud)
    cloud.password_login("ok")
    saver = SessionSaver()

    with pytest.raises(CloudRefusedException):
        await cn_connector(cloud, cn_session(), saver).get_data()
    stored = saver.saved[-1]
    assert stored.refused_status == 426

    # Home Assistant restarts (or setup retries): no login is tried for the stored refusal.
    requests = (pass_token_renewals(cloud), password_logins(cloud))
    with pytest.raises(CloudRefusedException):
        await cn_connector(cloud, stored, saver).get_data()
    assert (pass_token_renewals(cloud), password_logins(cloud)) == requests

    # Xiaomi stops refusing: the map comes back and the refusal is no longer stored.
    cloud.refusals.clear()
    data = await cn_connector(cloud, stored, saver).get_data()

    assert data.map_data_raw == b"raw-map-bytes"
    assert saver.saved[-1].refused_status is None


async def test_refusal_without_a_password_asks_the_user_to_log_in() -> None:
    """Signed in by QR code: after the renewal only the user can log in again (reauth)."""
    cloud = cn_cloud()
    cloud.refuse(GETHOME_CN)
    renewing(cloud)

    with pytest.raises(SessionRefusedException):
        await cn_connector(cloud, cn_session(), SessionSaver(), username=None, password=None).get_data()

    assert (pass_token_renewals(cloud), password_logins(cloud)) == (1, 0)


async def test_account_server_refusing_the_renewal_is_no_outage_and_no_password_login() -> None:
    cloud = cn_cloud()
    cloud.refuse(GETHOME_CN, service_tokens={STORED_TOKEN})
    cloud.on("GET", SERVICE_LOGIN, lambda r: FakeResponse(status=426, body=""))
    cloud.password_login("ok")
    connector = cn_connector(cloud, cn_session(), SessionSaver())

    with pytest.raises(CloudRefusedException) as raised:
        await connector.get_data()

    assert (raised.value.status, raised.value.where) == (426, "account")
    assert password_logins(cloud) == 0
    assert cloud_session_health(connector)["detail"]["where"] == "account"


@pytest.mark.parametrize("outage", [502, 408, 429])
async def test_outage_statuses_stay_outages_and_never_log_in(outage: int) -> None:
    cloud = cn_cloud()
    cloud.refuse(GETHOME_CN, (outage, "busy"))
    cloud.password_login("ok")

    with pytest.raises(FailedConnectionException):
        await cn_connector(cloud, cn_session(), SessionSaver()).get_data()

    assert (pass_token_renewals(cloud), password_logins(cloud)) == (0, 0)


async def test_proactive_renewal_refused_by_the_account_server_keeps_the_session() -> None:
    cloud = cn_cloud()
    cloud.on("GET", SERVICE_LOGIN, lambda r: FakeResponse(status=426, body=""))

    data = await cn_connector(
        cloud, cn_session(expiration=datetime.datetime.now() + datetime.timedelta(hours=1)), SessionSaver()
    ).get_data()

    assert data.map_data_raw == b"raw-map-bytes"


async def test_refusal_in_the_only_region_with_devices_is_no_outage() -> None:
    """Setup lists every region: one refusing while the others are empty must not read as unreachable."""
    cloud = cn_cloud()
    cloud.refuse(GETHOME_CN)
    for server in ("de", "us", "ru", "tw", "sg", "in", "i2"):
        cloud.on("POST", f"{api_host(server)}/v2/homeroom/gethome", bad_gateway)
    client = await XiaomiCloudClient.from_config(cn_session(), cloud.session_creator)

    with pytest.raises(SessionRefusedException):
        await client.get_devices()


# --- Home Assistant: setup, Repairs and reauth ------------------------------------------------------


STORE_KEY = f"{DOMAIN}_{format_mac('60:1d:9d:3b:87:37')}"


def store_data(**changes: Any) -> dict[str, Any]:
    config = dataclasses.asdict(cn_session(**changes))
    config["expiration"] = config["expiration"].isoformat()
    return {"version": STORAGE_VERSION, "key": STORE_KEY, "data": {"connector_config": config}}


@pytest.fixture
def ha_cloud() -> Generator[FakeXiaomiCloud]:
    cloud = cn_cloud()
    with patch(f"{PACKAGE}.async_create_clientsession", lambda _hass: cloud.session_creator()):
        yield cloud


async def setup_cn_entry(hass: HomeAssistant, **data: Any) -> MockConfigEntry:
    template = make_entry()
    entry = MockConfigEntry(
        domain=template.domain, source=template.source, title=template.title, unique_id=template.unique_id,
        data={**template.data, CONF_SERVER: "cn", **data}, options=template.options,
    )
    entry.add_to_hass(hass)
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    return entry


def issue(hass: HomeAssistant, key: str, entry: MockConfigEntry) -> ir.IssueEntry | None:
    return ir.async_get(hass).async_get_issue(DOMAIN, f"{key}_{entry.entry_id}")


async def test_setup_refused_after_a_fresh_login_raises_the_refusal_repair(
    hass: HomeAssistant, hass_storage: dict[str, Any], ha_cloud: FakeXiaomiCloud
) -> None:
    """#130 end to end: the first refresh renews, logs in once, and Repairs names the refusal."""
    hass_storage[STORE_KEY] = store_data()
    ha_cloud.refuse(GETHOME_CN)
    renewing(ha_cloud)
    ha_cloud.password_login("ok")

    entry = await setup_cn_entry(hass)

    assert entry.state is ConfigEntryState.SETUP_RETRY
    assert reauth_flows(hass) == []
    refused = issue(hass, "cloud_refused", entry)
    assert refused is not None
    assert refused.translation_placeholders["status"] == "426"
    assert refused.translation_placeholders["server"] == "cn"
    assert issue(hass, "cloud_unavailable", entry) is None
    assert (pass_token_renewals(ha_cloud), password_logins(ha_cloud)) == (1, 1)
    assert hass_storage[STORE_KEY]["data"]["connector_config"]["refused_status"] == 426

    # Setup retries ask Xiaomi again, without another renewal or login.
    await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    assert (pass_token_renewals(ha_cloud), password_logins(ha_cloud)) == (1, 1)

    # The fix starts reauth: logging in again is what is left to try in Home Assistant.
    assert await async_setup_component(hass, "repairs", {})
    manager = repairs_flow_manager(hass)
    assert manager is not None
    result = await manager.async_init(DOMAIN, data={"issue_id": f"cloud_refused_{entry.entry_id}"})
    assert result["step_id"] == "confirm"
    assert result["description_placeholders"]["status"] == "426"
    result = await manager.async_configure(result["flow_id"], {})
    await hass.async_block_till_done()
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert len(reauth_flows(hass)) == 1

    # Xiaomi stops refusing: the map comes back and the issue goes away.
    ha_cloud.refusals.clear()
    await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.LOADED
    assert issue(hass, "cloud_refused", entry) is None


async def test_setup_refused_after_renewal_without_a_password_starts_reauth(
    hass: HomeAssistant, hass_storage: dict[str, Any], ha_cloud: FakeXiaomiCloud
) -> None:
    hass_storage[STORE_KEY] = store_data(username=None, password=None)
    ha_cloud.refuse(GETHOME_CN, service_tokens={STORED_TOKEN, RENEWED_TOKEN})
    renewing(ha_cloud)

    entry = await setup_cn_entry(hass, **{CONF_USERNAME: None, CONF_PASSWORD: None})

    assert entry.state is ConfigEntryState.SETUP_ERROR
    [flow] = reauth_flows(hass)
    assert flow["step_id"] == "reauth_confirm"
    assert issue(hass, "cloud_unavailable", entry) is None
    assert (pass_token_renewals(ha_cloud), password_logins(ha_cloud)) == (1, 0)


async def test_password_login_the_account_server_refuses_keeps_the_refusal_repair_while_it_waits(
    hass: HomeAssistant, hass_storage: dict[str, Any], ha_cloud: FakeXiaomiCloud
) -> None:
    """Xiaomi rejects the session, then its account server refuses the password login itself (HTTP 426).
    The update says Xiaomi refused and Repairs explains it; while the next login waits, updates keep
    saying so, the repair stays, and Xiaomi is asked for no further login."""
    hass_storage[STORE_KEY] = store_data()
    entry = await setup_cn_entry(hass)
    assert entry.state is ConfigEntryState.LOADED
    coordinator = entry.runtime_data.coordinator
    ha_cloud.valid_service_tokens.clear()  # Xiaomi stops honouring the stored session (401)
    logging_in(ha_cloud)
    ha_cloud.on("POST", SERVICE_LOGIN_AUTH2, lambda r: FakeResponse(status=426, body=""))

    with pytest.raises(HomeAssistantError) as refused:
        await coordinator.force_update_data()
    await hass.async_block_till_done()

    assert refused.value.translation_key == "cloud_refused"
    assert password_logins(ha_cloud) == 1
    repair = issue(hass, "cloud_refused", entry)
    assert repair is not None and repair.translation_placeholders["status"] == "426"
    health = cloud_session_health(coordinator.connector)
    assert (health["status"], health["reason"]) == ("failed", "cloud_refused")
    assert health["detail"]["where"] == "account"

    # The next update waits for the password login, still naming the refusal as the cause.
    with pytest.raises(HomeAssistantError) as waiting:
        await coordinator.force_update_data()
    await hass.async_block_till_done()

    assert waiting.value.translation_key == "cloud_refused"
    assert password_logins(ha_cloud) == 1
    assert issue(hass, "cloud_refused", entry) is not None
    assert issue(hass, "cloud_unavailable", entry) is None
    assert cloud_session_health(coordinator.connector)["reason"] == "password_login_throttled"
