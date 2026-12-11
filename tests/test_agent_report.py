"""Tests for scripts/agent-report (collection, redaction, rendering, validation)."""

from __future__ import annotations

import importlib.util
import json
import re
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
CORE_PATH = REPO_ROOT / "scripts" / "agent-report" / "core.py"
CLI_PATH = REPO_ROOT / "scripts" / "agent-report" / "cli.py"

spec = importlib.util.spec_from_file_location("agent_report_core", CORE_PATH)
assert spec and spec.loader
core = importlib.util.module_from_spec(spec)
spec.loader.exec_module(core)


def _sample_raw() -> dict[str, Any]:
    return {
        "raw_schema": 1,
        "ha_config": {"version": "2026.11.0", "safe_mode": False},
        "manifests": {
            "better_xiaomi_cloud_map_extractor": {"version": "1.0.0", "is_built_in": False},
            "xiaomi_cloud_map_extractor": {"version": "3.0.0-alpha-24", "is_built_in": False},
        },
        "config_entries": [
            {
                "entry_id": "01JABCDEF1234567890ABCDEF1",
                "domain": "better_xiaomi_cloud_map_extractor",
                "state": "loaded",
                "reason": None,
                "disabled_by": None,
                "source": "user",
                "version": 1,
                "minor_version": 1,
            },
            {
                "entry_id": "01JORIG9999999999999999999",
                "domain": "xiaomi_cloud_map_extractor",
                "state": "not_loaded",
                "disabled_by": "user",
                "source": "user",
            },
        ],
        "entity_registry": [
            {
                "entity_id": "image.kowalski_living_room_live_map",
                "unique_id": "aabbccddeeff_image_live_map",
                "platform": "better_xiaomi_cloud_map_extractor",
                "config_entry_id": "01JABCDEF1234567890ABCDEF1",
                "device_id": "dev-secret-uuid-12345",
                "translation_key": "live_map",
                "original_name": "Live map",
                "has_entity_name": True,
                "disabled_by": None,
                "name": "Kowalski Map",
            },
            {
                "entity_id": "sensor.kowalski_living_room_map_status",
                "unique_id": "aabbccddeeff_sensor_map_status",
                "platform": "better_xiaomi_cloud_map_extractor",
                "config_entry_id": "01JABCDEF1234567890ABCDEF1",
                "device_id": "dev-secret-uuid-12345",
                "translation_key": "map_status",
                "original_name": "Map status",
                "has_entity_name": True,
                "disabled_by": None,
            },
        ],
        "device_registry": [
            {
                "id": "dev-secret-uuid-12345",
                "config_entries": ["01JABCDEF1234567890ABCDEF1"],
                "manufacturer": "Xiaomi",
                "model": "xiaomi.vacuum.b106eu",
                "sw_version": "4.3.3_0050",
                "name_by_user": "Odkurzacz Jana",
            }
        ],
        "states": [
            {
                "entity_id": "image.kowalski_living_room_live_map",
                "state": "2026-11-25T12:00:00+00:00",
                "attributes": {
                    "friendly_name": "Odkurzacz Jana Live map",
                    "entity_picture": "/api/image_proxy/image.kowalski_living_room_live_map?token=abcdef1234567890",
                    "calibration_points": [{"vacuum": {"x": 0, "y": 0}, "map": {"x": 10, "y": 10}}],
                    "rooms": {"1": {"name": "Kitchen"}},
                },
            },
            {
                "entity_id": "sensor.unrelated_temp",
                "state": "21.5",
                "attributes": {"friendly_name": "Bedroom"},
            },
        ],
        "repairs": [
            {
                "domain": "better_xiaomi_cloud_map_extractor",
                "issue_id": "map_saving_disabled_01JABCDEF1234567890ABCDEF1",
                "translation_key": "map_saving_disabled",
                "severity": "warning",
                "is_fixable": False,
                "ignored": False,
            },
            {
                "domain": "other_integration",
                "issue_id": "ignore_me",
            },
        ],
        "diagnostics": {
            "01JABCDEF1234567890ABCDEF1": {
                "config_entry_data": {
                    "entry_id": "01JABCDEF1234567890ABCDEF1",
                    "title": "Odkurzacz Jana",
                    "unique_id": "AA:BB:CC:DD:EE:FF",
                    "data": {
                        "host": "192.168.1.77",
                        "token": "0123456789abcdef0123456789abcdef",
                        "username": "jan.kowalski@example.com",
                        "password": "SuperSecretPassword!",
                        "mac": "AA:BB:CC:DD:EE:FF",
                        "model": "xiaomi.vacuum.b106eu",
                        "server": "de",
                        "used_map_api": "IJAI",
                        "ssecurity": "ssec-secret-value-xyz",
                        "serviceToken": "stoken-secret-value-xyz",
                        "passToken": "ptoken-secret-value-xyz",
                    },
                    "options": {
                        "image_config": {"fit_to_explored": True, "scale": 1},
                    },
                },
                "device_data": {
                    "map_status": "MAP_SAVING_DISABLED",
                    "lan_reachable": False,
                    "enc_key": "deadbeef12345678",
                    "last_used_url": "https://fds.xiaomi.com/map/123?GalaxyAccessKeyId=AK123&Signature=SIG456",
                    "wifi_sn": "12345/6789012345678",
                },
            }
        },
        "system_log": [
            {
                "level": "WARNING",
                "name": "custom_components.better_xiaomi_cloud_map_extractor.connector.vacuums.vacuum_ijai",
                "message": [
                    "Failed for 192.168.1.77 user jan.kowalski@example.com "
                    "serviceToken=LEAKED_STOKEN ssecurity=LEAKED_SSEC "
                    "Enc Key: LEAKED_ENC_KEY "
                    "https://api.io.mi.com/x?clientSign=LEAKED_SIGN&foo=1 "
                    "in /Users/jankowalski/config/custom_components"
                ],
                "source": ["vacuum_ijai.py", 42],
                "count": 3,
            },
            {
                "level": "ERROR",
                "name": "homeassistant.components.mqtt",
                "message": ["Unrelated MQTT error"],
                "source": ["mqtt.py", 1],
                "count": 1,
            },
        ],
    }


def _complete_report(raw: dict[str, Any] | None = None) -> dict[str, Any]:
    report = core.build_report(
        raw or _sample_raw(),
        {"agent_name": "Claude Code", "agent_model": "claude-opus", "installation_type": "Home Assistant OS"},
    )
    report["problem"] = {
        "summary": "Ijai map fails to decrypt when map saving is off",
        "expected": "Live map displays the explored rooms",
        "actual": "Map shows MAP_SAVING_DISABLED and repair issue is raised",
        "reproduction": ["Install v1.0.0", "Configure xiaomi.vacuum.b106eu", "Trigger map update"],
        "diagnosis": "Diagnostics confirm remember-state returned 0 on the vacuum.",
        "workaround": "Enable map saving in Xiaomi Home.",
        "related": ["#9"],
    }
    report["testability"] = "device-specific"
    return report


def test_build_report_redacts_all_xiaomi_secrets_and_personal_data() -> None:
    report = _complete_report()
    dumped = json.dumps(report)

    # None of these secrets or personal identifiers may survive anywhere in the JSON.
    forbidden = [
        "192.168.1.77",
        "0123456789abcdef0123456789abcdef",
        "jan.kowalski@example.com",
        "SuperSecretPassword!",
        "AA:BB:CC:DD:EE:FF",
        "aabbccddeeff",
        "ssec-secret-value-xyz",
        "stoken-secret-value-xyz",
        "ptoken-secret-value-xyz",
        "deadbeef12345678",
        "SIG456",
        "AK123",
        "12345/6789012345678",
        "LEAKED_STOKEN",
        "LEAKED_SSEC",
        "LEAKED_ENC_KEY",
        "LEAKED_SIGN",
        "jankowalski",
        "kowalski_living_room",
        "Odkurzacz Jana",
        "dev-secret-uuid-12345",
        "01JABCDEF1234567890ABCDEF1",
        "abcdef1234567890",
        "sensor.unrelated_temp",
        "ignore_me",
        "Unrelated MQTT error",
    ]
    for secret in forbidden:
        assert secret not in dumped, f"secret or personal value leaked: {secret}"

    # Useful diagnostic data MUST survive.
    assert report["integration"]["version"] == "1.0.0"
    assert report["integration"]["original_installed"] is True
    assert report["vacuum"]["model"] == "xiaomi.vacuum.b106eu"
    assert report["vacuum"]["map_format"] == "IJAI"
    assert report["vacuum"]["server"] == "de"
    assert report["vacuum"]["map_status"] == "MAP_SAVING_DISABLED"
    assert report["vacuum"]["lan_reachable"] is False
    assert report["config_options"]["image_config"]["fit_to_explored"] is True
    assert "image.live_map" in report["states"]
    assert report["states"]["image.live_map"]["attributes"]["rooms"] == {"1": {"name": "Kitchen"}}
    assert len(report["repairs"]) == 1
    assert report["repairs"][0]["translation_key"] == "map_saving_disabled"
    assert len(report["logs"]["ha"]) == 1
    assert "cloud session store not collected" in report["redactions"]
    # The map image is dropped, but room names and map coordinates stay; say so accurately.
    assert "map image not collected; room names and map coordinates kept" in report["redactions"]


# A made-up Roborock device id; a real `map_name` is the cloud object name with it inside (upstream #697).
ROBOROCK_DID = "118000123"
ROBOROCK_MAP_NAME = f"robomap%2F{ROBOROCK_DID}%2F4"


def _roborock_raw() -> dict[str, Any]:
    """What an installation before the device id was redacted hands the collector for a Roborock."""
    raw = _sample_raw()
    for reg in raw["entity_registry"]:
        reg["unique_id"] = reg["unique_id"].replace("aabbccddeeff", ROBOROCK_DID)
    raw["entity_registry"].append({
        "entity_id": "sensor.kowalski_living_room_map_name",
        "unique_id": f"{ROBOROCK_DID}_sensor_map_name",
        "platform": "better_xiaomi_cloud_map_extractor",
        "config_entry_id": "01JABCDEF1234567890ABCDEF1",
        "device_id": "dev-secret-uuid-12345",
        "translation_key": "map_name",
    })
    raw["states"].append({"entity_id": "sensor.kowalski_living_room_map_name", "state": ROBOROCK_MAP_NAME})
    diagnostics = raw["diagnostics"]["01JABCDEF1234567890ABCDEF1"]
    diagnostics["config_entry_data"]["data"]["used_map_api"] = "ROBOROCK"
    diagnostics["device_data"]["map_data"] = {"map_name": ROBOROCK_MAP_NAME}
    raw["system_log"][0]["message"].append(
        f"Request URL: https://de.api.io.mi.com/app/v2/home/rpc/{ROBOROCK_DID}"
    )
    return raw


def test_report_carries_no_xiaomi_device_id() -> None:
    report = _complete_report(_roborock_raw())
    dumped = json.dumps(report)

    assert ROBOROCK_DID not in dumped
    assert ROBOROCK_DID not in core.render_issue_body(report)
    # Still says what kind of map name the vacuum reported, and that the RPC call failed.
    map_name = report["states"]["sensor.map_name"]["state"]
    assert map_name.startswith("robomap%2F") and map_name.endswith("%2F4")
    assert "/v2/home/rpc/" in dumped


@pytest.mark.parametrize(
    "text",
    [
        f"Map name {ROBOROCK_MAP_NAME}",
        f"Map name roboroommap%2F{ROBOROCK_DID}%2F8",
        f"https://de.api.io.mi.com/app/v2/home/rpc/{ROBOROCK_DID}",
    ],
)
def test_device_id_is_redacted_without_the_entity_registry(text: str) -> None:
    """A pasted log or a report without unique ids still loses the device id."""
    raw = _sample_raw()
    raw["system_log"][0]["message"] = [text]

    assert ROBOROCK_DID not in json.dumps(_complete_report(raw))


def test_render_and_review_complete_report() -> None:
    report = _complete_report()
    body = core.render_issue_body(report)
    assert core.MARKER in body
    assert core.DATA_START in body
    assert core.DATA_END in body
    assert "xiaomi.vacuum.b106eu" in body
    assert "Room names and map coordinates (rooms, calibration points, paths, zones) are kept." in body

    review = core.review_issue(body)
    assert review["isAgent"] is True
    assert review["complete"] is True
    assert review["error"] is None
    assert review["missing"] == []
    assert review["redactedBody"] is None
    assert review["secretHits"] == {}

    title = core.issue_title(report)
    assert title == "Ijai map fails to decrypt when map saving is off (xiaomi.vacuum.b106eu, 1.0.0)"


def test_review_detects_missing_fields_and_leaked_secrets() -> None:
    report = core.build_report(_sample_raw(), {})
    # Missing problem.* and agent.name
    missing = core.missing_fields(report)
    assert "agent.name" in missing
    assert "problem.summary" in missing

    leaked_body = (
        f"{core.MARKER}\n"
        "token=0123456789abcdef0123456789abcdef\n"
        "serviceToken=mySecretServiceToken123\n"
        "Bearer eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0NTY3ODkwIn0.signaturevaluehere123\n"
    )
    review = core.review_issue(leaked_body)
    assert review["isAgent"] is True
    assert review["complete"] is False
    assert review["redactedBody"] is not None
    assert "0123456789abcdef0123456789abcdef" not in review["redactedBody"]
    assert "mySecretServiceToken123" not in review["redactedBody"]
    assert "signaturevaluehere123" not in review["redactedBody"]


def test_fit_report_trims_huge_payload_under_body_limit() -> None:
    report = _complete_report()
    report["diagnostics"]["device_data"]["huge_path"] = [{"x": i, "y": i} for i in range(4000)]
    rendered = core.render_issue_body(report)
    assert len(rendered) <= core.BODY_LIMIT
    parsed = core.parse_issue_body(rendered)
    assert parsed["error"] is None
    assert parsed["report"] is not None


def test_cli_collect_render_check_end_to_end(tmp_path: Path) -> None:
    raw_path = tmp_path / "raw.json"
    report_path = tmp_path / "report.json"
    issue_path = tmp_path / "issue.md"
    raw_path.write_text(json.dumps(_sample_raw()), encoding="utf-8")

    res = subprocess.run(
        [
            sys.executable,
            str(CLI_PATH),
            "collect",
            "--raw",
            str(raw_path),
            "--agent",
            "Claude Code",
            "--model",
            "claude-opus",
            "--out",
            str(report_path),
        ],
        check=True,
        capture_output=True,
        text=True,
    )
    assert "collected: 1 entry(ies)" in res.stderr

    # Rendering before filling problem.* must fail cleanly.
    bad_render = subprocess.run(
        [sys.executable, str(CLI_PATH), "render", str(report_path)],
        capture_output=True,
        text=True,
    )
    assert bad_render.returncode != 0
    assert "problem.summary" in bad_render.stderr

    # Fill narrative fields and render + check.
    data = json.loads(report_path.read_text(encoding="utf-8"))
    data["problem"] = {
        "summary": "Map fails to decrypt",
        "expected": "Map renders",
        "actual": "MAP_SAVING_DISABLED",
        "reproduction": ["Install v1.0.0", "Trigger update"],
        "diagnosis": "Map saving is off.",
        "workaround": "",
        "related": [],
    }
    report_path.write_text(json.dumps(data, indent=2), encoding="utf-8")

    ok_render = subprocess.run(
        [sys.executable, str(CLI_PATH), "render", str(report_path)],
        check=True,
        capture_output=True,
        text=True,
    )
    assert "title: Map fails to decrypt" in ok_render.stderr
    issue_path.write_text(ok_render.stdout, encoding="utf-8")

    ok_check = subprocess.run(
        [sys.executable, str(CLI_PATH), "check", str(issue_path)],
        check=True,
        capture_output=True,
        text=True,
    )
    checked = json.loads(ok_check.stdout)
    assert checked["complete"] is True
    assert checked["redactedBody"] is None


@pytest.mark.parametrize("body", ["Plain human issue without marker", ""])
def test_non_agent_issue_is_not_flagged_as_agent(body: str) -> None:
    review = core.review_issue(body)
    assert review["isAgent"] is False
    assert review["complete"] is False
    assert review["error"] is None


def test_report_problem_skill_requires_user_confirmation_before_filing() -> None:
    """Frenck's HACS review (hacs/default#14136): show the rendered report and wait for a yes."""
    skill_path = REPO_ROOT / ".agents" / "skills" / "report-problem" / "SKILL.md"
    skill = skill_path.read_text(encoding="utf-8")

    assert not re.search(r"do not ask for\s+confirmation before filing", skill, re.IGNORECASE)
    assert not re.search(r"without further human work", skill, re.IGNORECASE)
    assert re.search(r"show.*rendered report", skill, re.IGNORECASE)
    assert re.search(r"wait for.*(?:yes|confirmation)", skill, re.IGNORECASE)


def test_build_report_preserves_health_strips_map_blobs_and_renders_summary() -> None:
    """Agent reports keep diagnostics.health intact, strip map blobs, and render a ## Health section."""
    raw = _sample_raw()
    entry_id = "01JABCDEF1234567890ABCDEF1"
    raw["diagnostics"][entry_id]["device_data"].update({
        "map_data_raw": "A" * 80_000,
        "map_image": "B" * 80_000,
    })
    raw["diagnostics"][entry_id]["health"] = {
        "schema_version": 1,
        "started_at": "2026-12-07T09:00:00Z",
        "collected_at": "2026-12-07T10:57:19Z",
        "context": {
            "integration_version": "1.0.17",
            "home_assistant_version": "2026.12.0",
            "model": "xiaomi.vacuum.ov71gl",
            "server": "de",
            "configured_map_api": "XIAOMI",
            "effective_map_api": "XIAOMI",
            "detected_map_api": "XIAOMI",
            "parser_package": "vacuum-map-parser-xiaomi",
            "parser_version": "0.1.4",
            "status": "ok",
            "auto_updating": True,
            "coordinator_last_update_success": True,
            "coordinator_last_exception_key": None,
            "auth_issue_reason": None,
            "lan_reachable": False,
            "active_repairs": ["vacuum_unreachable"],
            "failure_counters": {"vacuum_unreachable": 30},
        },
        "updates": {
            "total": 50,
            "downloaded": 10,
            "skipped_idle": 40,
            "skipped_unchanged_throttle": 0,
            "skipped_auto_update_off": 0,
            "failed": 0,
            "last_outcome": "ok",
            "last_outcome_at": "2026-12-07T10:57:10Z",
            "last_timings_ms": None,
        },
        "stages": {
            "map_download": {
                "status": "ok",
                "reason": "ok",
                "detail": {"http_status": 200, "bytes": 1234},
                "counts": {"ok": 10, "degraded": 0, "failed": 0, "skipped": 0},
                "consecutive_failures": 0,
                "last_at": "2026-12-07T10:57:10Z",
                "last_ok_at": "2026-12-07T10:57:10Z",
                "last_failure_at": None,
                "last_failure_reason": None,
                "last_failure_detail": None,
            },
            "map_render": {
                "status": "ok",
                "reason": "ok",
                "detail": {"width": 100, "height": 100, "bytes": 4567},
                "counts": {"ok": 10, "degraded": 0, "failed": 0, "skipped": 0},
                "consecutive_failures": 0,
                "last_at": "2026-12-07T10:57:10Z",
                "last_ok_at": "2026-12-07T10:57:10Z",
                "last_failure_at": None,
                "last_failure_reason": None,
                "last_failure_detail": None,
            },
            "wifi_sn_lookup": {
                "status": "degraded",
                "reason": "cloud_fallback",
                "detail": {"source": "cloud_fallback", "length": 18},
                "counts": {"ok": 0, "degraded": 1, "failed": 0, "skipped": 0},
                "consecutive_failures": 0,
                "last_at": "2026-12-07T10:57:10Z",
                "last_ok_at": None,
                "last_failure_at": None,
                "last_failure_reason": None,
                "last_failure_detail": None,
            },
            "live_trajectory": {
                "status": "failed",
                "reason": "http_404",
                "detail": {"http_status": 404, "property": "10/2"},
                "counts": {"ok": 0, "degraded": 0, "failed": 10, "skipped": 0},
                "consecutive_failures": 10,
                "last_at": "2026-12-07T10:57:10Z",
                "last_ok_at": None,
                "last_failure_at": "2026-12-07T10:57:10Z",
                "last_failure_reason": "http_404",
                "last_failure_detail": {"http_status": 404, "property": "10/2"},
            },
        },
        "recent_events": [
            {
                "at": "2026-12-07T10:50:00Z",
                "last_at": "2026-12-07T10:57:10Z",
                "stage": "live_trajectory",
                "status": "failed",
                "reason": "http_404",
                "count": 10,
                "detail": {"http_status": 404, "property": "10/2"},
            }
        ],
    }

    report = core.build_report(raw, {"agent_name": "Agent", "agent_model": "model"})
    report["problem"] = {
        "summary": "No live path while cleaning",
        "expected": "Path drawn",
        "actual": "No path",
        "reproduction": ["Start clean"],
        "diagnosis": "Trajectory 404",
        "workaround": "",
        "related": [],
    }

    # Map blobs are stripped and replaced by byte lengths, not dumped into the report.
    dev_diag = report["diagnostics"]["device_data"]
    assert "map_data_raw" not in dev_diag
    assert "map_image" not in dev_diag
    assert dev_diag["map_data_raw_bytes"] == 80_000
    assert dev_diag["map_image_bytes"] == 80_000

    # Health is preserved intact (no DROP_KEYS_RE collisions on wifi_sn_lookup or bytes).
    health = report["diagnostics"]["health"]
    assert health["stages"]["wifi_sn_lookup"]["status"] == "degraded"
    assert health["stages"]["map_render"]["detail"]["bytes"] == 4567
    assert report["vacuum"]["lan_reachable"] is False
    assert report["vacuum"]["map_status"] == "ok"

    body = core.render_issue_body(report)
    assert "## Health" in body
    assert "live_trajectory" in body
    assert "http_404" in body
    assert len(body) <= core.BODY_LIMIT


def test_fit_report_never_drops_health_context_or_stages() -> None:
    """Even when device_data and states are enormous, fit_report keeps diagnostics.health."""
    raw = _sample_raw()
    entry_id = "01JABCDEF1234567890ABCDEF1"
    raw["diagnostics"][entry_id]["device_data"]["huge_list"] = ["item_" + "x" * 200 for _ in range(500)]
    raw["diagnostics"][entry_id]["health"] = {
        "schema_version": 1,
        "started_at": "2026-12-07T09:00:00Z",
        "collected_at": "2026-12-07T10:57:19Z",
        "context": {"status": "failed_map_download", "model": "xiaomi.vacuum.ov71gl"},
        "updates": {"total": 5, "downloaded": 0, "failed": 5},
        "stages": {"map_download": {"status": "failed", "reason": "http_404", "counts": {"failed": 5}}},
        "recent_events": [
            {"at": "2026-12-07T10:00:00Z", "last_at": "2026-12-07T10:00:00Z", "stage": "map_download",
             "status": "failed", "reason": f"err_{i}", "count": 1, "detail": {}}
            for i in range(40)
        ],
    }
    report = core.build_report(raw, {"agent_name": "Agent"})
    report["problem"] = {
        "summary": "Download fails",
        "expected": "Map loads",
        "actual": "404",
        "reproduction": ["Load integration"],
        "diagnosis": "404",
        "workaround": "",
        "related": [],
    }
    fitted = core.fit_report(report, limit=8_000)
    assert fitted["diagnostics"]["health"]["context"]["status"] == "failed_map_download"
    assert fitted["diagnostics"]["health"]["stages"]["map_download"]["reason"] == "http_404"



def test_fit_report_drops_health_events_before_exceeding_body_limit() -> None:
    """The health record must not push a report over the issue body limit: events go first."""
    report = _complete_report()
    stages = {"map_download": {"status": "failed", "reason": "http_404", "counts": {"failed": 5}}}
    report["diagnostics"]["health"] = {"context": {"status": "failed_map_download"}, "stages": stages}
    limit = len(core._render_issue_body_unfitted(report)) + 200
    report["diagnostics"]["health"]["recent_events"] = [
        {"at": "2026-12-07T10:00:00Z", "last_at": "2026-12-07T10:00:00Z", "stage": "map_download",
         "status": "failed", "reason": f"err_{i}", "count": 1, "detail": {"note": "x" * 120}}
        for i in range(40)
    ]

    fitted = core.fit_report(report, limit=limit)

    assert len(core._render_issue_body_unfitted(fitted)) <= limit
    assert fitted["diagnostics"]["health"]["context"]["status"] == "failed_map_download"
    assert fitted["diagnostics"]["health"]["stages"] == stages


def test_health_summary_counts_every_kind_of_skipped_update() -> None:
    """A skip kind the integration added later (an unsupported model's placeholder) still counts."""
    lines = core._render_health_section({
        "context": {},
        "updates": {
            "total": 12,
            "downloaded": 1,
            "skipped_idle": 2,
            "skipped_failure_backoff": 3,
            "skipped_unsupported_model": 6,
            "failed": 0,
        },
        "stages": {},
        "recent_events": [],
    })

    assert any("1 downloaded, 11 skipped, 0 failed" in line for line in lines), lines


def test_health_section_shows_map_name_requests() -> None:
    """#135: the map-name lookup counts and the "not uploaded" run tell an upload quota from a firmware
    lock; a reader of the issue body sees them without opening the JSON."""
    lines = core._render_health_section({
        "context": {},
        "updates": {},
        "stages": {},
        "recent_events": [],
        "map_name_requests": {
            "last_1h": {"named": 0, "not_uploaded": 7, "not_uploaded_idle": 0, "no_answer": 1},
            "last_24h": {"named": 310, "not_uploaded": 9, "not_uploaded_idle": 2, "no_answer": 1},
            "last_named_at": "2026-12-11T14:40:02Z",
            "not_uploaded_since": "2026-12-11T14:47:16Z",
            "not_uploaded_in_a_row": 9,
        },
    })

    line = next(line for line in lines if line.startswith("Map-name requests"))
    assert "last 1 h: 0 named, 7 not uploaded, 0 not uploaded (idle), 1 no answer" in line
    assert "last 24 h: 310 named, 9 not uploaded, 2 not uploaded (idle), 1 no answer" in line
    assert "not uploaded 9 in a row since `2026-12-11T14:47:16Z`" in line
    assert "last named `2026-12-11T14:40:02Z`" in line


def test_health_section_without_map_name_requests_is_unchanged() -> None:
    """Diagnostics from releases before the counts render as before."""
    lines = core._render_health_section({"context": {}, "updates": {}, "stages": {}, "recent_events": []})

    assert not any(line.startswith("Map-name requests") for line in lines)
