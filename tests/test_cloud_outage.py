"""A Xiaomi Cloud outage keeps the last map on screen, backs off, and is told in Repairs after a while.

One 502 or timeout on the cloud API used to fail the whole update, so every entity went unavailable
although a map was cached (an unavailable image has no picture: the map card drew nothing). The update
cycle through Home Assistant for every vendor is in `test_update_cycle.py`; these drive the connector
and the repair bookkeeping directly.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock, MagicMock

import pytest
from freezegun.api import FrozenDateTimeFactory
from homeassistant.core import HomeAssistant
from homeassistant.helpers import issue_registry as ir
from homeassistant.util import dt as dt_util
from .harness import MockConfigEntry

from custom_components.better_xiaomi_cloud_map_extractor.connector import FAILURE_BACKOFF_AFTER, IDLE_MAP_CHECK_INTERVAL
from custom_components.better_xiaomi_cloud_map_extractor.connector.cloud_session import (
    PASSWORD_LOGIN_RETRY_INTERVAL,
)
from custom_components.better_xiaomi_cloud_map_extractor.connector.model import (
    XiaomiCloudMapExtractorConnectorStatus as Status,
    XiaomiCloudMapExtractorData,
)
from custom_components.better_xiaomi_cloud_map_extractor.connector.utils.exceptions import (
    CloudRefusedException,
    DeviceNotFoundException,
    EncryptedMapUnsupportedException,
    MapFailedTokenRefusedException,
    MapSavingDisabledException,
    FailedConnectionException,
    InvalidDeviceTokenException,
    FailedLoginException,
    FailedMapDownloadException,
    RetryLaterException,
)
from custom_components.better_xiaomi_cloud_map_extractor.connector.vacuums.base.lan import OFF_UPDATES
from custom_components.better_xiaomi_cloud_map_extractor.const import DOMAIN
from custom_components.better_xiaomi_cloud_map_extractor.issues import (
    CLOUD_OUTAGE_REPAIR_AFTER,
    DATA_CLOUD_OUTAGE,
    async_report_update,
    entry_issue_id,
)

from .const import ENTRY_DATA
from .entries import failing_extractor
from .fake_miio import lan_vacuum
from .vacuum_home import DEVICE_ID, MAP_URL, VENDORS

OUTAGE = FailedConnectionException(TimeoutError())
LAST_MAP = datetime(2026, 12, 10, 9, 41, 7, tzinfo=UTC)


def _with_map(moving: bool | None = True):
    extractor = failing_extractor(moving=moving)
    extractor._map_cache.map_data = MagicMock(name="map_data")
    extractor._map_cache.map_image = b"image"
    return extractor


@pytest.mark.parametrize(
    "outage",
    [OUTAGE, RetryLaterException(840.0, "cloud_unavailable")],
    ids=["cloud API", "password login waiting after the cloud did not answer"],
)
async def test_outage_keeps_the_shown_map(outage: Exception) -> None:
    extractor = _with_map()
    extractor._vacuum.get_map = AsyncMock(side_effect=outage)

    data = await extractor.get_data()

    assert data.status is Status.CLOUD_UNAVAILABLE
    assert data.map_data is extractor._map_cache.map_data
    assert data.map_requested


async def test_outage_without_a_map_still_fails_the_update() -> None:
    extractor = failing_extractor(moving=True)
    extractor._vacuum.get_map = AsyncMock(side_effect=OUTAGE)

    with pytest.raises(FailedConnectionException):
        await extractor.get_data()


async def test_vacuum_refusing_its_token_on_the_lan_still_fails_the_update() -> None:
    """Not an outage: the vacuum_token repair counts it, and keeping the map would hide it."""
    extractor = _with_map()
    extractor._vacuum.get_map = AsyncMock(side_effect=InvalidDeviceTokenException("DeviceException"))

    with pytest.raises(InvalidDeviceTokenException):
        await extractor.get_data()


async def test_password_login_refused_still_fails_the_update() -> None:
    """A login that failed for another reason already asked for reauth: keeping the map would hide it."""
    extractor = _with_map()
    extractor._vacuum.get_map = AsyncMock(side_effect=RetryLaterException(840.0, "failed_login"))

    with pytest.raises(RetryLaterException):
        await extractor.get_data()
    assert extractor.retry_after() is None  # not counted: the exception says when to retry


async def test_outage_of_a_vacuum_off_the_lan_backs_off(freezer: FrozenDateTimeFactory) -> None:
    """A vacuum off the LAN is asked at every update because the cloud is not asked for its map; an outage
    did ask the cloud, so it backs off like any failing download."""
    extractor = _with_map(moving=None)
    vacuum = extractor._vacuum

    async def outage_off_the_lan(**_kwargs: object) -> None:
        vacuum.lan_reachable = False
        raise OUTAGE

    vacuum.get_map = AsyncMock(side_effect=outage_off_the_lan)
    for _ in range(FAILURE_BACKOFF_AFTER):
        await extractor.get_data()
        freezer.tick(timedelta(seconds=10))

    assert extractor.retry_after() is not None
    await extractor.get_data()
    assert vacuum.get_map.await_count == FAILURE_BACKOFF_AFTER


async def test_password_login_the_cloud_did_not_answer_waits_with_its_cause(freezer: FrozenDateTimeFactory) -> None:
    extractor = failing_extractor(moving=True)
    connector = extractor._cloud.client
    connector.has_service_token.return_value = False
    connector.has_pass_token.return_value = False
    connector.login_with_credentials = AsyncMock(side_effect=OUTAGE)
    extractor._cloud._config = MagicMock(username="user@example.com", password="made-up-password")

    with pytest.raises(FailedConnectionException):
        await extractor._cloud.recover()
    freezer.tick(timedelta(minutes=1))
    with pytest.raises(RetryLaterException) as err:
        await extractor._cloud.recover()
    assert err.value.cause == "cloud_unavailable"

    connector.login_with_credentials = AsyncMock(side_effect=FailedLoginException())
    freezer.tick(PASSWORD_LOGIN_RETRY_INTERVAL)
    with pytest.raises(FailedLoginException):
        await extractor._cloud.recover()
    with pytest.raises(RetryLaterException) as err:
        await extractor._cloud.recover()
    assert err.value.cause == "failed_login"


# --- the repair --------------------------------------------------------------------------------------


def _entry(hass: HomeAssistant) -> MockConfigEntry:
    entry = MockConfigEntry(domain=DOMAIN, title="Living room vacuum", data=ENTRY_DATA)
    entry.add_to_hass(hass)
    return entry


def _kept(status: Status = Status.CLOUD_UNAVAILABLE, *, requested: bool = True) -> XiaomiCloudMapExtractorData:
    return XiaomiCloudMapExtractorData(
        map_data=MagicMock(name="map_data"),
        last_successful_update_timestamp=LAST_MAP,
        status=status,
        map_requested=requested,
        cloud_map_answered=requested and status is not Status.CLOUD_UNAVAILABLE,
    )


def _issue(hass: HomeAssistant, entry: MockConfigEntry) -> ir.IssueEntry | None:
    return ir.async_get(hass).async_get_issue(DOMAIN, f"cloud_unavailable_{entry.entry_id}")


async def test_long_outage_raises_a_warning_that_clears_itself(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory
) -> None:
    entry = _entry(hass)
    elapsed = timedelta(0)
    while elapsed < CLOUD_OUTAGE_REPAIR_AFTER:
        async_report_update(hass, entry, _kept())
        # The backoff's skips show the cached map without asking: they neither start nor end the outage.
        async_report_update(hass, entry, _kept(requested=False))
        assert _issue(hass, entry) is None, f"raised after {elapsed}"
        freezer.tick(timedelta(minutes=5))
        elapsed += timedelta(minutes=5)
    async_report_update(hass, entry, _kept())

    issue = _issue(hass, entry)
    assert issue is not None
    assert issue.severity is ir.IssueSeverity.WARNING
    assert not issue.is_fixable
    assert issue.translation_key == "cloud_unavailable"
    assert issue.translation_placeholders == {
        "name": "Living room vacuum",
        "last_map": dt_util.as_local(LAST_MAP).strftime("%Y-%m-%d %H:%M"),
    }
    # Many more updates do not raise a second issue or a map_download_failing one.
    assert ir.async_get(hass).async_get_issue(DOMAIN, f"map_download_failing_{entry.entry_id}") is None

    # Any answer from the cloud ends it, even one that is not a map.
    async_report_update(hass, entry, _kept(Status.FAILED_MAP_DOWNLOAD))
    assert _issue(hass, entry) is None
    async_report_update(hass, entry, _kept())
    assert _issue(hass, entry) is None, "a new outage starts a new 30 minutes"


async def test_outage_since_startup_raises_the_warning_without_a_map(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory
) -> None:
    """Home Assistant restarted during an outage: no map to keep, every update fails, entities are unavailable."""
    entry = _entry(hass)
    async_report_update(hass, entry, OUTAGE)
    freezer.tick(CLOUD_OUTAGE_REPAIR_AFTER)
    async_report_update(hass, entry, OUTAGE)

    issue = _issue(hass, entry)
    assert issue is not None
    assert issue.translation_key == "cloud_unavailable_no_map"
    assert issue.translation_placeholders == {"name": "Living room vacuum"}


@pytest.mark.parametrize(
    "reply",
    [DeviceNotFoundException(), EncryptedMapUnsupportedException("dreame.vacuum.test"),
     MapSavingDisabledException(), MapFailedTokenRefusedException()],
    ids=["device missing", "encrypted map", "map saving off", "cloud fallback after token refusal"],
)
async def test_cloud_reply_without_a_first_map_ends_both_repairs(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory, reply: Exception
) -> None:
    entry = _entry(hass)
    refusal = entry_issue_id("cloud_refused", entry.entry_id)
    async_report_update(hass, entry, CloudRefusedException(426))
    async_report_update(hass, entry, OUTAGE)
    freezer.tick(CLOUD_OUTAGE_REPAIR_AFTER)
    async_report_update(hass, entry, OUTAGE)
    assert _issue(hass, entry)
    assert ir.async_get(hass).async_get_issue(DOMAIN, refusal)

    async_report_update(hass, entry, reply)
    assert _issue(hass, entry) is None
    assert ir.async_get(hass).async_get_issue(DOMAIN, refusal) is None
    assert entry.entry_id not in hass.data[DATA_CLOUD_OUTAGE]


@pytest.mark.parametrize("token_refused", [True, False], ids=["token refused", "unreachable"])
async def test_empty_cloud_properties_end_repairs_even_when_setup_raises_the_lan_error(
    hass: HomeAssistant, setup_vacuum, freezer: FrozenDateTimeFactory, token_refused: bool
) -> None:
    vacuum = setup_vacuum(next(v for v in VENDORS if v.model == "xiaomi.vacuum.ov81gl"))
    vacuum.home.lan.token_refused = token_refused
    vacuum.home.lan.reachable = token_refused
    vacuum.home.cloud.encrypted_rpc(f"/v2/home/rpc/{DEVICE_ID}", lambda _: {"code": 0, "result": []})
    entry = vacuum.entry
    entry.add_to_hass(hass)
    refusal = entry_issue_id("cloud_refused", entry.entry_id)
    async_report_update(hass, entry, CloudRefusedException(426))
    async_report_update(hass, entry, OUTAGE)
    freezer.tick(CLOUD_OUTAGE_REPAIR_AFTER)
    async_report_update(hass, entry, OUTAGE)
    assert _issue(hass, entry)
    assert ir.async_get(hass).async_get_issue(DOMAIN, refusal)

    with lan_vacuum(vacuum.home.lan):
        await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
    assert entry.error_reason_translation_key == ("vacuum_token_refused" if token_refused else "vacuum_unreachable")
    assert _issue(hass, entry) is None
    assert entry.entry_id not in hass.data[DATA_CLOUD_OUTAGE]
    assert ir.async_get(hass).async_get_issue(DOMAIN, refusal) is None


async def test_docked_roborock_retry_keeps_cloud_repairs(
    hass: HomeAssistant, setup_vacuum, freezer: FrozenDateTimeFactory
) -> None:
    vacuum = setup_vacuum(next(v for v in VENDORS if v.api == "ROBOROCK"))
    await vacuum.setup()
    await vacuum.cycles(freezer, OFF_UPDATES + 1)
    entry = vacuum.entry
    coordinator = entry.runtime_data.coordinator
    shown = coordinator.data.map_data
    assert shown is not None
    async_report_update(hass, entry, CloudRefusedException(426))
    async_report_update(hass, entry, OUTAGE)
    freezer.tick(CLOUD_OUTAGE_REPAIR_AFTER)
    async_report_update(hass, entry, OUTAGE)
    since = hass.data[DATA_CLOUD_OUTAGE][entry.entry_id]

    vacuum.home.lan.roborock_map_name = "retry"
    freezer.tick(IDLE_MAP_CHECK_INTERVAL)
    await vacuum.cycles(freezer)
    assert coordinator.connector.health.as_dict()["stages"]["map_name"]["reason"] == "idle_map_not_uploaded"
    assert coordinator.data.map_data is shown
    assert coordinator.data.status is Status.OK
    assert _issue(hass, entry)
    assert hass.data[DATA_CLOUD_OUTAGE][entry.entry_id] == since
    assert ir.async_get(hass).async_get_issue(DOMAIN, entry_issue_id("cloud_refused", entry.entry_id))


@pytest.mark.parametrize(
    "answer",
    [FailedMapDownloadException(), InvalidDeviceTokenException("DeviceException"),
     RetryLaterException(600.0, "failed_login")],
    ids=["unknown download failure", "vacuum token refused", "password login refused"],
)
async def test_failures_without_a_cloud_reply_do_not_restart_the_outage_clock(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory, answer: Exception
) -> None:
    entry = _entry(hass)
    async_report_update(hass, entry, OUTAGE)
    freezer.tick(CLOUD_OUTAGE_REPAIR_AFTER)
    async_report_update(hass, entry, answer)
    async_report_update(hass, entry, OUTAGE)

    assert _issue(hass, entry) is not None


async def test_another_refusal_ends_only_the_outage(hass: HomeAssistant, freezer: FrozenDateTimeFactory) -> None:
    entry = _entry(hass)
    refusal = entry_issue_id("cloud_refused", entry.entry_id)
    async_report_update(hass, entry, CloudRefusedException(426))
    async_report_update(hass, entry, OUTAGE)
    freezer.tick(CLOUD_OUTAGE_REPAIR_AFTER)
    async_report_update(hass, entry, OUTAGE)
    assert _issue(hass, entry)
    assert ir.async_get(hass).async_get_issue(DOMAIN, refusal)

    async_report_update(hass, entry, CloudRefusedException(426))
    assert _issue(hass, entry) is None
    assert ir.async_get(hass).async_get_issue(DOMAIN, refusal)


@pytest.mark.parametrize("error", [CloudRefusedException(426), FailedConnectionException(TimeoutError())],
                         ids=["cloud_refused", "cloud_unavailable"])
@pytest.mark.parametrize("name", [None, "retry", ""], ids=["offline", "retry", "empty"])
async def test_roborock_off_the_lan_keeps_the_repair_about_the_cloud(
    hass: HomeAssistant, setup_vacuum, freezer: FrozenDateTimeFactory, error: Exception, name: str | None
) -> None:
    """It names its map on the LAN: without an answer Xiaomi was not asked, so nothing says it works again."""
    vacuum = setup_vacuum(next(v for v in VENDORS if v.api == "ROBOROCK"))
    await vacuum.setup()
    async_report_update(hass, vacuum.entry, error)
    freezer.tick(CLOUD_OUTAGE_REPAIR_AFTER)
    async_report_update(hass, vacuum.entry, error)
    key = "cloud_refused" if isinstance(error, CloudRefusedException) else "cloud_unavailable"
    issue_id = entry_issue_id(key, vacuum.entry.entry_id)
    assert ir.async_get(hass).async_get_issue(DOMAIN, issue_id)

    since = hass.data[DATA_CLOUD_OUTAGE].get(vacuum.entry.entry_id)
    lan = vacuum.home.lan
    original = lan.roborock_map_name
    if name is None:
        lan.reachable = False
    else:
        lan.roborock_map_name = name
    requests = len(vacuum.home.cloud.calls(MAP_URL))
    vacuum.entry.runtime_data.coordinator.connector.force_refresh()
    await vacuum.cycles(freezer, failing=None)
    assert len(vacuum.home.cloud.calls(MAP_URL)) == requests
    assert ir.async_get(hass).async_get_issue(DOMAIN, issue_id)

    assert hass.data[DATA_CLOUD_OUTAGE].get(vacuum.entry.entry_id) == since
    lan.reachable = True
    lan.roborock_map_name = original
    vacuum.entry.runtime_data.coordinator.connector.force_refresh()
    await vacuum.cycles(freezer)
    assert ir.async_get(hass).async_get_issue(DOMAIN, issue_id) is None
    assert vacuum.entry.entry_id not in hass.data[DATA_CLOUD_OUTAGE]


async def test_cloud_map_name_reply_ends_repairs_even_off_lan(
    hass: HomeAssistant, setup_vacuum, freezer: FrozenDateTimeFactory, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Model the cloud fallback in #22 using the vacuum's real RPC client."""
    vacuum = setup_vacuum(next(v for v in VENDORS if v.api == "ROBOROCK"))
    await vacuum.setup()
    entry = vacuum.entry
    refusal = entry_issue_id("cloud_refused", entry.entry_id)
    async_report_update(hass, entry, CloudRefusedException(426))
    assert ir.async_get(hass).async_get_issue(DOMAIN, refusal)
    async_report_update(hass, entry, OUTAGE)
    freezer.tick(CLOUD_OUTAGE_REPAIR_AFTER)
    async_report_update(hass, entry, OUTAGE)
    assert _issue(hass, entry)

    connector = entry.runtime_data.coordinator.connector
    robot = connector._vacuum
    vacuum.home.lan.reachable = False
    vacuum.home.lan.roborock_map_name = "retry"

    async def cloud_name() -> str:
        robot.lan_reachable = False
        reply = await robot._client.call_device_rpc(robot._device_id, "get_map_v1", [])
        return reply["result"][0]

    monkeypatch.setattr(robot, "get_map_name", cloud_name)
    connector.force_refresh()
    await vacuum.cycles(freezer, failing=None)
    assert entry.runtime_data.coordinator.data.map_not_uploaded_answer
    assert _issue(hass, entry) is None
    assert ir.async_get(hass).async_get_issue(DOMAIN, refusal) is None
