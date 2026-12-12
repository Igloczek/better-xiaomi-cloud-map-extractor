"""Always-on, bounded, redacted health record in diagnostics.

One-click Download diagnostics answers what succeeded, fell back, or failed without needing
debug logging or reproduction (#80). No secret or identifier may ever appear in `health`.
"""

from __future__ import annotations

import dataclasses
import datetime
import json
from typing import Any
from unittest.mock import patch

import pytest
from homeassistant.core import HomeAssistant
from homeassistant.helpers import issue_registry as ir
from homeassistant.helpers.update_coordinator import UpdateFailed
from homeassistant.setup import async_setup_component
from miio.exceptions import DeviceException
from pytest_homeassistant_custom_component.common import MockConfigEntry
from pytest_homeassistant_custom_component.components.diagnostics import get_diagnostics_for_config_entry
from pytest_homeassistant_custom_component.typing import ClientSessionGenerator
from vacuum_map_parser_base.map_data import MapData

from custom_components.better_xiaomi_cloud_map_extractor.connector import XiaomiCloudMapExtractorConnector
from custom_components.better_xiaomi_cloud_map_extractor.connector.health import HealthRecorder
from custom_components.better_xiaomi_cloud_map_extractor.connector.model import (
    XiaomiCloudMapExtractorConnectorStatus,
    XiaomiCloudMapExtractorData,
)
from custom_components.better_xiaomi_cloud_map_extractor.connector.utils.exceptions import (
    CaptchaRequiredException,
    DeviceNotFoundException,
    FailedConnectionException,
    RetryLaterException,
)
from custom_components.better_xiaomi_cloud_map_extractor.connector.vacuums.base.model import VacuumApi
from custom_components.better_xiaomi_cloud_map_extractor.const import DOMAIN
from custom_components.better_xiaomi_cloud_map_extractor.issues import async_report_update

from .const import ENTRY_DATA, HOST, MAC, PASSWORD, TOKEN
from .fake_xiaomi import USER_ID, FakeResponse
from .ijai_map import MAC as IJAI_MAC
from .ijai_map import WIFI_SN, encrypt_map, map_key
from .log_secrets import MAP_URL_SIGNATURE
from .original_entries import OPTIONS
from .cloud import DEVICE_ID, make_connector, map_configuration, MAP_URL, SessionSaver, stored_session, vacuum_cloud
from .xiaomi_map import encrypt_xiaomi_map, fixture_map


def test_health_recorder_transitions_dedup_bounds_and_primitives() -> None:
    """Per-stage transitions, sticky failures, tail deduplication, maxlen=40, and primitive-only detail."""
    recorder = HealthRecorder()

    # First observation skipped -> status is "skipped"
    recorder.record("live_trajectory", "skipped", "docked", {"property": "10/2"})
    snap = recorder.as_dict()
    traj = snap["stages"]["live_trajectory"]
    assert traj["status"] == "skipped"
    assert traj["reason"] == "docked"
    assert traj["counts"] == {"ok": 0, "degraded": 0, "failed": 0, "skipped": 1}
    assert traj["consecutive_failures"] == 0
    assert traj["last_ok_at"] is None
    assert traj["last_failure_at"] is None
    assert snap["recent_events"] == []  # routine skips do not pollute recent_events

    # Repeated failures deduplicate in recent_events and track consecutive_failures
    for _ in range(5):
        recorder.record(
            "live_trajectory",
            "failed",
            "http_404",
            {"http_status": 404, "property": "10/2", "nested": {"bad": True}, "long": "x" * 200},
        )
    snap = recorder.as_dict()
    traj = snap["stages"]["live_trajectory"]
    assert traj["status"] == "failed"
    assert traj["reason"] == "http_404"
    assert traj["counts"]["failed"] == 5
    assert traj["consecutive_failures"] == 5
    assert traj["last_failure_reason"] == "http_404"
    assert traj["last_failure_detail"]["http_status"] == 404
    assert "nested" not in traj["detail"]
    assert len(traj["detail"]["long"]) == 120
    assert len(snap["recent_events"]) == 1
    assert snap["recent_events"][0]["count"] == 5
    assert snap["recent_events"][0]["at"].endswith("Z")
    assert snap["recent_events"][0]["last_at"].endswith("Z")

    # Subsequent skip after non-skipped preserves status/reason/last_failure_*
    recorder.record("live_trajectory", "skipped", "docked")
    snap = recorder.as_dict()
    traj = snap["stages"]["live_trajectory"]
    assert traj["status"] == "failed"
    assert traj["reason"] == "http_404"
    assert traj["counts"]["skipped"] == 2
    assert traj["last_failure_reason"] == "http_404"

    # Degraded resets consecutive_failures without touching last_ok_at or last_failure_*
    recorder.record("live_trajectory", "degraded", "account_path_fallback")
    snap = recorder.as_dict()
    traj = snap["stages"]["live_trajectory"]
    assert traj["status"] == "degraded"
    assert traj["consecutive_failures"] == 0
    assert traj["counts"]["degraded"] == 1
    assert traj["last_ok_at"] is None
    assert traj["last_failure_reason"] == "http_404"

    # Recovery to ok emits one recovery event, preserves sticky last_failure_*
    recorder.record("live_trajectory", "ok", "ok", {"points_count": 12})
    recorder.record("live_trajectory", "ok", "ok", {"points_count": 14})  # routine ok not added
    snap = recorder.as_dict()
    traj = snap["stages"]["live_trajectory"]
    assert traj["status"] == "ok"
    assert traj["counts"]["ok"] == 2
    assert traj["last_ok_at"] is not None
    assert traj["last_failure_reason"] == "http_404"
    assert [e["status"] for e in snap["recent_events"]] == ["failed", "degraded", "ok"]

    # Bounded to 40 events even with 60 distinct failures
    for i in range(60):
        recorder.record("map_download", "failed", f"err_{i}")
    snap = recorder.as_dict()
    assert len(snap["recent_events"]) == 40
    assert snap["recent_events"][-1]["reason"] == "err_59"


def test_two_stages_failing_every_update_keep_earlier_events() -> None:
    """#80 council: an S40 Pro while cleaning fails `live_trajectory` (404) and `map_path` at every
    update. Alternating, they never merged and pushed every earlier event out in ~20 updates."""
    recorder = HealthRecorder()
    recorder.record("cloud_session", "failed", "http_426")
    recorder.record("cloud_session", "ok", "ok")
    for _ in range(30):
        recorder.record("live_trajectory", "failed", "http_404")
        recorder.record("map_path", "failed", "unknown_format", {"length": 107})

    events = recorder.as_dict()["recent_events"]
    assert [(e["stage"], e["status"], e["count"]) for e in events] == [
        ("cloud_session", "failed", 1),
        ("cloud_session", "ok", 1),
        ("live_trajectory", "failed", 30),
        ("map_path", "failed", 30),
    ]


def test_an_outcome_after_another_of_its_stage_is_a_new_event() -> None:
    """Merging looks past other stages only: a stage's own failure, recovery, failure stays in order."""
    recorder = HealthRecorder()
    recorder.record("map_path", "failed", "unknown_format")
    recorder.record("map_path", "ok", "ok")
    recorder.record("map_path", "failed", "unknown_format")

    assert [e["status"] for e in recorder.as_dict()["recent_events"]] == ["failed", "ok", "failed"]


async def test_diagnostics_includes_health_context_repairs_and_redacts_did_and_2fa(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    map_connector,
) -> None:
    """Diagnostics exposes health.context, redacts device_id & two_factor_url, and exports repair keys only."""
    map_connector.get_data.return_value = XiaomiCloudMapExtractorData(
        status=XiaomiCloudMapExtractorConnectorStatus.OK,
        map_data=MapData(),
        map_data_raw=b"raw map bytes",
        two_factor_url="https://account.xiaomi.com/identity/authStart?secret=12345",
        lan_reachable=False,
    )
    entry = MockConfigEntry(domain=DOMAIN, unique_id=MAC, title="Secret Room Name", data=ENTRY_DATA, options=OPTIONS)
    entry.add_to_hass(hass)
    assert await async_setup_component(hass, "diagnostics", {})
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    # Raise a persistent repair whose placeholders include host and title.
    for _ in range(30):
        async_report_update(
            hass,
            entry,
            XiaomiCloudMapExtractorData(
                status=XiaomiCloudMapExtractorConnectorStatus.OK,
                lan_reachable=False,
            ),
        )
    assert ir.async_get(hass).async_get_issue(DOMAIN, f"vacuum_unreachable_{entry.entry_id}") is not None

    diagnostics = await get_diagnostics_for_config_entry(hass, hass_client, entry)

    # Backwards-compatible top-level keys remain, with device_id and two_factor_url redacted.
    dumped = json.dumps(diagnostics)
    assert ENTRY_DATA["device_id"] not in dumped
    assert "Secret Room Name" not in dumped
    assert HOST not in dumped
    assert "identity/authStart" not in dumped

    health = diagnostics["health"]
    assert health["schema_version"] == 1
    assert health["started_at"].endswith("Z")
    assert health["collected_at"].endswith("Z")

    ctx = health["context"]
    assert ctx["integration_version"]
    assert ctx["home_assistant_version"]
    assert ctx["model"] == ENTRY_DATA["model"]
    assert ctx["server"] == ENTRY_DATA["server"]
    assert ctx["configured_map_api"] == ENTRY_DATA["used_map_api"]
    assert ctx["effective_map_api"] == "VIOMI"
    assert ctx["detected_map_api"] == "VIOMI"
    assert ctx["parser_package"] == "vacuum-map-parser-viomi"
    assert ctx["parser_version"]
    assert ctx["status"] == "ok"
    assert ctx["auto_updating"] is True
    assert ctx["coordinator_last_update_success"] is True
    assert ctx["coordinator_last_exception_key"] is None
    assert ctx["auth_issue_reason"] is None
    assert ctx["lan_reachable"] is False
    assert ctx["active_repairs"] == ["vacuum_unreachable"]
    assert ctx["failure_counters"] == {"vacuum_unreachable": 31}


async def test_diagnostics_when_coordinator_failed_preserves_translation_key(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    map_connector,
) -> None:
    """Wrapped UpdateFailed.translation_key is surfaced directly (never downgraded to unexpected_error)."""
    entry = MockConfigEntry(domain=DOMAIN, unique_id=MAC, title="Vacuum", data=ENTRY_DATA, options=OPTIONS)
    entry.add_to_hass(hass)
    assert await async_setup_component(hass, "diagnostics", {})
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    coordinator = entry.runtime_data.coordinator
    coordinator.data = None
    coordinator.last_update_success = False
    coordinator.last_exception = UpdateFailed(
        "cloud down", translation_domain=DOMAIN, translation_key="cloud_unavailable"
    )

    diagnostics = await get_diagnostics_for_config_entry(hass, hass_client, entry)

    assert diagnostics["device_data"] is None
    assert diagnostics["health"]["context"]["coordinator_last_update_success"] is False
    assert diagnostics["health"]["context"]["coordinator_last_exception_key"] == "cloud_unavailable"


async def test_xiaomi_s40_pro_trajectory_404_recorded_without_tainting_map_download() -> None:
    """Issue #80: S40 Pro trajectory 404 is recorded in live_trajectory while map_download stays ok."""
    model = "xiaomi.vacuum.ov71gl"
    map_bytes = encrypt_xiaomi_map(fixture_map("map_without_live_data.json"), model, DEVICE_ID)
    traj_url = "https://cdn.example.invalid/maps/traj-obj"

    cloud = vacuum_cloud()
    cloud.valid_service_tokens.add("stored-service-token")
    cloud.encrypted_api(
        "/v2/home/home_device_list",
        {"result": {"device_info": [{
            "did": DEVICE_ID, "name": "S40 Pro", "model": model, "token": TOKEN,
            "localip": HOST, "mac": MAC,
        }]}},
    )

    def file_url_handler(payload: dict[str, Any]) -> dict[str, Any]:
        obj = payload["obj_name"]
        if "trajectory_" in obj:
            return {"code": 0, "result": {"url": f"{traj_url}?Signature={MAP_URL_SIGNATURE}"}}
        return {"code": 0, "result": {"url": f"{MAP_URL}?Signature={MAP_URL_SIGNATURE}"}}

    cloud.encrypted_rpc("/v2/home/get_interim_file_url_pro", file_url_handler)
    cloud.on("GET", MAP_URL, lambda _r: FakeResponse(status=200, body=map_bytes))
    cloud.on("GET", traj_url, lambda _r: FakeResponse(status=404, body="NoSuchKey"))

    config = dataclasses.replace(
        map_configuration(),
        used_api=VacuumApi.XIAOMI,
        model=model,
        token=TOKEN,
        mac=MAC,
        host=HOST,
    )
    connector = XiaomiCloudMapExtractorConnector(
        cloud.session_creator, config, stored_session(expires_in=datetime.timedelta(days=20)), SessionSaver()
    )

    miot_values = [
        {"siid": 2, "piid": 2, "code": 0, "value": 4},  # Sweeping
        {"siid": 10, "piid": 1, "code": 0, "value": json.dumps({"index": 1, "obj_name": f"{USER_ID}/{DEVICE_ID}/map_12345678"})},
        {"siid": 10, "piid": 6, "code": 0, "value": 1},
        {"siid": 10, "piid": 2, "code": 0, "value": json.dumps({"index": 2, "obj_name": f"{USER_ID}/{DEVICE_ID}/trajectory_87654321"})},
        {"siid": 10, "piid": 4, "code": 0, "value": json.dumps({"position": [100, 200, 1500]})},
    ]

    with patch(
        "custom_components.better_xiaomi_cloud_map_extractor.connector.vacuums.vacuum_xiaomi.MiotDevice"
    ) as miot:
        miot.return_value.send.return_value = miot_values
        await connector.get_data()
        connector.force_refresh()
        await connector.get_data()

    health = connector.health.as_dict()
    stages = health["stages"]

    assert stages["map_download"]["status"] == "ok"
    assert stages["map_download"]["counts"]["failed"] == 0
    assert stages["map_parse"]["status"] == "ok"
    assert stages["map_parse"]["detail"]["encoding"] == "aes_envelope"
    assert stages["live_position"]["status"] == "ok"

    traj = stages["live_trajectory"]
    assert traj["status"] == "failed"
    assert traj["reason"] == "http_404"
    assert traj["counts"]["failed"] == 2
    assert traj["detail"]["http_status"] == 404
    assert traj["detail"]["property"] == "10/2"
    assert "<account uid>" in traj["detail"]["shape"]
    assert "<did>" in traj["detail"]["shape"]

    # Repeated 404s collapse into 1 recent_event slot.
    traj_events = [e for e in health["recent_events"] if e["stage"] == "live_trajectory"]
    assert len(traj_events) == 1
    assert traj_events[0]["count"] == 2

    # No secrets or identifiers in health JSON.
    dumped = json.dumps(health)
    for secret in (PASSWORD, TOKEN, HOST, MAC, DEVICE_ID, str(USER_ID), MAP_URL_SIGNATURE, "cdn.example.invalid"):
        assert secret not in dumped, f"leaked {secret!r}"


async def test_ijai_cloud_fallback_and_secrets_never_reach_health() -> None:
    """Ijai LAN fallback records wifi_sn_lookup as degraded and never leaks wifi_sn/enc_key/token."""
    model = "ijai.vacuum.v3"
    ijai_token = "f00dfeed" * 4
    cloud = vacuum_cloud()
    cloud.valid_service_tokens.add("stored-service-token")
    cloud.encrypted_api(
        "/v2/home/home_device_list",
        {"result": {"device_info": [{
            "did": DEVICE_ID, "name": "Ijai", "model": model, "token": ijai_token,
            "localip": HOST, "mac": IJAI_MAC,
        }]}},
    )
    cloud.encrypted_api(
        "/v2/home/get_interim_file_url_pro",
        {"result": {"url": f"{MAP_URL}?Expires=1&Signature={MAP_URL_SIGNATURE}"}},
    )
    cloud.encrypted_api(
        f"/v2/home/rpc/{DEVICE_ID}",
        {"result": [{"did": DEVICE_ID, "siid": 1, "piid": 3, "code": 0, "value": WIFI_SN}]},
    )
    raw_map = encrypt_map(model, device_id=DEVICE_ID, owner_id=USER_ID)
    cloud.on("GET", MAP_URL, lambda _r: FakeResponse(body=raw_map))

    config = dataclasses.replace(
        map_configuration(), used_api=VacuumApi.IJAI, model=model, token=ijai_token, mac=IJAI_MAC, host=HOST,
    )
    connector = XiaomiCloudMapExtractorConnector(
        cloud.session_creator, config, stored_session(expires_in=datetime.timedelta(days=20)), SessionSaver()
    )

    with patch(
        "custom_components.better_xiaomi_cloud_map_extractor.connector.vacuums.vacuum_ijai.MiotDevice"
    ) as miot:
        miot.return_value.get_property_by.side_effect = DeviceException(f"Unable to reach {HOST} with {ijai_token}")
        data = await connector.get_data()

    assert data.status is XiaomiCloudMapExtractorConnectorStatus.OK
    health = connector.health.as_dict()
    assert health["stages"]["wifi_sn_lookup"]["status"] == "degraded"
    assert health["stages"]["wifi_sn_lookup"]["reason"] == "cloud_fallback"
    assert health["stages"]["map_parse"]["status"] == "ok"
    assert health["stages"]["map_parse"]["detail"]["key_kind"] == "digest"

    dumped = json.dumps(health)
    enc_key = map_key(model, WIFI_SN, USER_ID, DEVICE_ID, IJAI_MAC).hex()
    for secret in (WIFI_SN, enc_key, ijai_token, HOST, IJAI_MAC, DEVICE_ID, str(USER_ID), MAP_URL_SIGNATURE):
        assert secret not in dumped, f"leaked {secret!r}"


async def test_cloud_session_renewal_and_download_failure_recorded() -> None:
    """Session renewal milestone and HTTP 403 download failure are captured cleanly without secrets."""
    cloud = vacuum_cloud()
    cloud.valid_service_tokens.add("stored-service-token")
    cloud.pass_token_login()
    cloud.sts_issuing("renewed-service-token")
    cloud.on("GET", MAP_URL, lambda r: FakeResponse(status=403, body=f"SignatureDoesNotMatch {r.url}"))
    connector = make_connector(cloud, stored_session(expires_in=datetime.timedelta(hours=6)), SessionSaver())

    data = await connector.get_data()

    assert data.status is XiaomiCloudMapExtractorConnectorStatus.FAILED_MAP_DOWNLOAD
    health = connector.health.as_dict()
    assert health["stages"]["cloud_session"]["status"] == "ok"
    assert health["stages"]["cloud_session"]["reason"] == "renewed"
    assert health["stages"]["map_download"]["status"] == "failed"
    assert health["stages"]["map_download"]["reason"] == "http_403"
    assert health["stages"]["map_download"]["detail"]["http_status"] == 403
    assert health["updates"]["failed"] == 1

    dumped = json.dumps(health)
    for secret in ("renewed-service-token", "stored-service-token", MAP_URL_SIGNATURE, PASSWORD, DEVICE_ID):
        assert secret not in dumped


async def test_ijai_standard_endpoint_after_realtime_upload_counted_once() -> None:
    """One map URL lookup is one `map_url` outcome, also when the standard endpoint answers."""
    model = "xiaomi.vacuum.b106eu"
    ijai_token = "f00dfeed" * 4
    cloud = vacuum_cloud()
    cloud.valid_service_tokens.add("stored-service-token")
    cloud.encrypted_api(
        "/v2/home/home_device_list",
        {"result": {"device_info": [{
            "did": DEVICE_ID, "name": "Ijai", "model": model, "token": ijai_token,
            "localip": HOST, "mac": IJAI_MAC,
        }]}},
    )
    cloud.encrypted_api("/v2/miotspec/action", {"code": 0, "result": {"code": 0}})
    cloud.encrypted_api("/v2/home/get_interim_file_url_pro", {"code": -8, "message": "get none fileStorageConfig"})
    cloud.encrypted_api(
        "/v2/home/get_interim_file_url",
        {"result": {"url": f"{MAP_URL}?Expires=1&Signature={MAP_URL_SIGNATURE}"}},
    )
    cloud.encrypted_api(
        f"/v2/home/rpc/{DEVICE_ID}",
        {"result": [{"did": DEVICE_ID, "siid": 1, "piid": 3, "code": 0, "value": WIFI_SN}]},
    )
    raw_map = encrypt_map(model, device_id=DEVICE_ID, owner_id=USER_ID)
    cloud.on("GET", MAP_URL, lambda _r: FakeResponse(body=raw_map))

    config = dataclasses.replace(
        map_configuration(), used_api=VacuumApi.IJAI, model=model, token=ijai_token, mac=IJAI_MAC, host=HOST,
    )
    connector = XiaomiCloudMapExtractorConnector(
        cloud.session_creator, config, stored_session(expires_in=datetime.timedelta(days=20)), SessionSaver()
    )

    with patch(
        "custom_components.better_xiaomi_cloud_map_extractor.connector.vacuums.vacuum_ijai.MiotDevice"
    ) as miot:
        miot.return_value.get_property_by.side_effect = DeviceException("unreachable")
        await connector.get_data()

    map_url = connector.health.as_dict()["stages"]["map_url"]
    assert sum(map_url["counts"].values()) == 1
    assert map_url["detail"]["endpoint"] == "get_interim_file_url"


@pytest.mark.parametrize(
    ("error", "outcome"),
    [
        (FailedConnectionException(OSError("reset")), "cloud_unavailable"),
        (RetryLaterException(), "login_retry_later"),
        (CaptchaRequiredException("https://account.xiaomi.com/captcha", b"png"), "captcha_required"),
        (DeviceNotFoundException(), "device_not_found"),
        (ValueError("bug"), "ValueError"),
    ],
    ids=lambda value: value if isinstance(value, str) else type(value).__name__,
)
async def test_failed_update_records_why_it_failed(error: Exception, outcome: str) -> None:
    """After a cloud outage the record counted a failed update but kept the last map status (`ok`) as its outcome."""
    cloud = vacuum_cloud()
    cloud.valid_service_tokens.add("stored-service-token")
    connector = make_connector(cloud, stored_session(expires_in=datetime.timedelta(days=20)), SessionSaver())

    with patch.object(connector, "_update", side_effect=error), pytest.raises(type(error)):
        await connector.get_data()

    updates = connector.health.as_dict()["updates"]
    assert updates["failed"] == 1
    assert updates["last_outcome"] == outcome


def test_map_name_requests_count_answers_per_window_and_the_not_uploaded_run(freezer) -> None:
    """#135: a report could not tell how often the vacuum was asked for its map, nor since when it said
    "not uploaded": the record now counts map-name lookups by answer for the last hour and day, and
    the current run of "not uploaded" answers since the last named map."""
    freezer.move_to("2026-12-11T12:00:00Z")
    health = HealthRecorder()
    assert health.as_dict()["map_name_requests"] == {
        "last_1h": {"named": 0, "not_uploaded": 0, "not_uploaded_idle": 0, "no_answer": 0},
        "last_24h": {"named": 0, "not_uploaded": 0, "not_uploaded_idle": 0, "no_answer": 0},
        "last_named_at": None,
        "not_uploaded_since": None,
        "not_uploaded_in_a_row": 0,
    }

    health.record_map_name_request("named")
    freezer.tick(datetime.timedelta(hours=2))
    health.record_map_name_request("not_uploaded")
    freezer.tick(datetime.timedelta(minutes=5))
    health.record_map_name_request("no_answer")  # off the LAN: the run goes on
    health.record_map_name_request("not_uploaded_idle")  # docked, map kept: neither counted nor ended
    health.record_map_name_request("not_uploaded")

    requests = health.as_dict()["map_name_requests"]
    assert requests["last_1h"] == {"named": 0, "not_uploaded": 2, "not_uploaded_idle": 1, "no_answer": 1}
    assert requests["last_24h"] == {"named": 1, "not_uploaded": 2, "not_uploaded_idle": 1, "no_answer": 1}
    assert requests["last_named_at"] == "2026-12-11T12:00:00Z"
    assert requests["not_uploaded_since"] == "2026-12-11T14:00:00Z"
    assert requests["not_uploaded_in_a_row"] == 2

    freezer.tick(datetime.timedelta(hours=23))
    health.record_map_name_request("named")
    requests = health.as_dict()["map_name_requests"]
    assert requests["last_24h"] == {"named": 1, "not_uploaded": 2, "not_uploaded_idle": 1, "no_answer": 1}
    assert (requests["not_uploaded_since"], requests["not_uploaded_in_a_row"]) == (None, 0)
    assert requests["last_named_at"] == "2026-12-12T13:05:00Z"


def test_map_name_requests_stay_bounded(freezer) -> None:
    freezer.move_to("2026-12-11T12:00:00Z")
    health = HealthRecorder()
    for _ in range(3 * 24 * 60):
        health.record_map_name_request("not_uploaded")
        health.record_map_name_request("not_uploaded")
        freezer.tick(datetime.timedelta(minutes=1))

    assert len(health._map_name_buckets) == 24 * 60
    assert health.as_dict()["map_name_requests"]["last_24h"]["not_uploaded"] == 2 * (24 * 60 - 1)
