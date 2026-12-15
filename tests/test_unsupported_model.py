"""A vacuum no release reads yet shows the placeholder and one repair that says so, without the cloud.

Up to 1.0.x the unsupported class inherited the generic map download and asked Xiaomi Cloud for map
object "0" at every update. Where the cloud refused, the placeholder never appeared and, three updates
later, "map download failing" offered a region, IP and token fix that cannot help. Where it answered,
the placeholder showed with status OK and Repairs said nothing. The update-cycle harness only modelled
the second case, a cloud that serves any object, so the suite never saw the first.
"""

from __future__ import annotations

import asyncio
from unittest.mock import patch

import pytest
from freezegun.api import FrozenDateTimeFactory
from homeassistant.const import EVENT_STATE_CHANGED
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import issue_registry as ir
from homeassistant.setup import async_setup_component
from pytest_homeassistant_custom_component.common import async_capture_events
from pytest_homeassistant_custom_component.components.diagnostics import get_diagnostics_for_config_entry
from pytest_homeassistant_custom_component.typing import ClientSessionGenerator

from custom_components.better_xiaomi_cloud_map_extractor.connector.vacuums.base.model import UnsupportedCause
from custom_components.better_xiaomi_cloud_map_extractor.connector.vacuums.vacuum_unsupported import (
    UnsupportedMapDataParser,
    placeholder_text,
)
from custom_components.better_xiaomi_cloud_map_extractor.const import CONF_USED_MAP_API, DOMAIN
from custom_components.better_xiaomi_cloud_map_extractor.issues import DATA_CLOUD_OUTAGE, DATA_FAILURES, FAILURE_THRESHOLD, _async_raise

from .fake_miio import lan_vacuum
from .fake_xiaomi import FakeResponse
from .translations import TRANSLATIONS
from .vacuum_home import IMAGE, MAP_URL, opaque_map, UNSUPPORTED, Vendor

ISSUES_URL = "https://github.com/Igloczek/better-xiaomi-cloud-map-extractor/issues"
# What Xiaomi Cloud does with a map object the vacuum never uploads: no URL, or a URL that 404s.
CLOUD_ANSWERS = {
    "the cloud serves an object": None,
    "the cloud has no map": "no_url",
    "the map URL is not found": "not_found",
}


def _refuse(vacuum, answer: str | None) -> None:
    cloud = vacuum.home.cloud
    if answer == "no_url":
        for endpoint in ("/v2/home/get_interim_file_url", "/v2/home/get_interim_file_url_pro"):
            cloud.encrypted_api(endpoint, {"result": {}})
    elif answer == "not_found":
        cloud.on("GET", MAP_URL, lambda _r: FakeResponse(status=404, body=b"Not Found"))


def _issues(hass: HomeAssistant, entry_id: str) -> dict[str, ir.IssueEntry]:
    return {
        issue_id.removesuffix(f"_{entry_id}"): issue
        for (domain, issue_id), issue in ir.async_get(hass).issues.items()
        if domain == DOMAIN and issue_id.endswith(entry_id)
    }


@pytest.mark.parametrize("answer", CLOUD_ANSWERS.values(), ids=CLOUD_ANSWERS.keys())
async def test_unsupported_model_shows_the_placeholder_and_its_own_repair_without_the_cloud(
    hass: HomeAssistant, setup_vacuum, freezer: FrozenDateTimeFactory, answer: str | None
) -> None:
    vacuum = setup_vacuum(UNSUPPORTED)
    _refuse(vacuum, answer)

    await vacuum.setup()
    image = hass.states.get(IMAGE)
    assert image is not None and image.state not in ("unknown", "unavailable"), "the placeholder is shown"
    assert image.attributes["calibration_points"] is None
    assert image.attributes["rooms"] == {}
    coordinator = vacuum.entry.runtime_data.coordinator
    assert coordinator.data.map_image, "the placeholder is drawn"
    assert coordinator.data.status.name == "UNSUPPORTED_MODEL"

    changes = async_capture_events(hass, EVENT_STATE_CHANGED)
    await vacuum.cycles(freezer, 10)
    assert vacuum.home.cloud.requests == [], "nothing is asked of Xiaomi Cloud, not even a login"
    assert [e.data["entity_id"] for e in changes] == [], "the same placeholder writes no new state"

    issues = _issues(hass, vacuum.entry.entry_id)
    assert list(issues) == ["unsupported_model"]
    issue = issues["unsupported_model"]
    assert not issue.is_fixable
    assert issue.severity is ir.IssueSeverity.WARNING
    assert issue.translation_placeholders == {
        "name": "Living room vacuum",
        "model": UNSUPPORTED.model,
        "issues_url": ISSUES_URL,
        "request_url": f"{ISSUES_URL}/new?template=new_platform_request.yml",
    }
    text = TRANSLATIONS["issues"]["unsupported_model"]
    for placeholder in ("{name}", "{model}"):
        assert placeholder in text["title"]
    for placeholder in ("{issues_url}", "{request_url}"):
        assert placeholder in text["description"]


async def test_force_map_update_answers_at_once_that_the_model_is_unsupported(
    hass: HomeAssistant, setup_vacuum
) -> None:
    vacuum = setup_vacuum(UNSUPPORTED)
    await vacuum.setup()

    with pytest.raises(HomeAssistantError) as raised:
        await vacuum.entry.runtime_data.coordinator.force_update_data()

    assert raised.value.translation_key == "unsupported_model"
    assert "unsupported_model" in TRANSLATIONS["exceptions"]
    assert vacuum.home.cloud.requests == []


async def test_diagnostics_say_the_model_is_unsupported(
    hass: HomeAssistant, setup_vacuum, hass_client: ClientSessionGenerator
) -> None:
    vacuum = setup_vacuum(UNSUPPORTED)
    await vacuum.setup()
    assert await async_setup_component(hass, "diagnostics", {})

    diagnostics = await get_diagnostics_for_config_entry(hass, hass_client, vacuum.entry)

    assert diagnostics["health"]["context"]["status"] == "unsupported_model"
    assert "unsupported_model" in diagnostics["health"]["context"]["active_repairs"]
    stages = diagnostics["health"]["stages"]
    for stage in ("cloud_session", "device_lookup", "map_download"):
        assert (stages[stage]["status"], stages[stage]["reason"]) == ("skipped", "unsupported_model"), stage
    assert diagnostics["health"]["updates"]["skipped_unsupported_model"] >= 1


async def test_no_stored_format_and_an_unknown_model_is_unsupported_too(
    hass: HomeAssistant, setup_vacuum
) -> None:
    """v2 YAML entries store no format; the model is detected at every setup."""
    vacuum = setup_vacuum(Vendor("unknown.vacuum.x1", None, {}, {}, opaque_map))
    await vacuum.setup()

    assert list(_issues(hass, vacuum.entry.entry_id)) == ["unsupported_model"]
    assert vacuum.home.cloud.requests == []


async def test_a_release_that_reads_the_model_replaces_the_issue_with_the_upgrade(
    hass: HomeAssistant, setup_vacuum, freezer: FrozenDateTimeFactory
) -> None:
    """Stored as unsupported, but this version reads the model: only the one-click upgrade shows."""
    vacuum = setup_vacuum(Vendor("ijai.vacuum.v19", "UNSUPPORTED", {}, {}, opaque_map))
    await vacuum.setup()
    await vacuum.cycles(freezer, 3)

    assert list(_issues(hass, vacuum.entry.entry_id)) == ["map_format_upgrade"]
    assert vacuum.home.cloud.requests == []


async def test_a_format_this_version_does_not_know_gets_its_own_repair(
    hass: HomeAssistant, setup_vacuum, freezer: FrozenDateTimeFactory
) -> None:
    """Written by a newer release (downgrade) or another fork of the original."""
    vacuum = setup_vacuum(Vendor("unknown.vacuum.x1", "NO_SUCH_FORMAT", {}, {}, opaque_map))
    await vacuum.setup()
    await vacuum.cycles(freezer, 3)

    issues = _issues(hass, vacuum.entry.entry_id)
    assert list(issues) == ["unknown_map_format"]
    issue = issues["unknown_map_format"]
    assert not issue.is_fixable
    assert issue.translation_placeholders["stored"] == "NO_SUCH_FORMAT"
    assert "{stored}" in TRANSLATIONS["issues"]["unknown_map_format"]["description"]
    assert vacuum.home.cloud.requests == []


async def test_removing_the_entry_removes_the_issue(hass: HomeAssistant, setup_vacuum) -> None:
    vacuum = setup_vacuum(UNSUPPORTED)
    await vacuum.setup()
    assert _issues(hass, vacuum.entry.entry_id)

    assert await hass.config_entries.async_remove(vacuum.entry.entry_id)
    await hass.async_block_till_done()

    assert _issues(hass, vacuum.entry.entry_id) == {}


CAUSES = {
    "unsupported model": (UNSUPPORTED, "unsupported_model", "Vacuum\nunknown.vacuum.x1\nis not supported"),
    "unknown stored format": (
        Vendor("ijai.vacuum.v19", "NO_SUCH_FORMAT", {}, {}, opaque_map), "unknown_map_format", "Map of\nijai.vacuum.v19\nsee Repairs"
    ),
    "format upgrade available": (
        Vendor("ijai.vacuum.v19", "UNSUPPORTED", {}, {}, opaque_map),
        "format_upgrade_available",
        "Map of\nijai.vacuum.v19\nsee Repairs",
    ),
}


@pytest.mark.parametrize(("vendor", "reason", "text"), CAUSES.values(), ids=CAUSES.keys())
async def test_the_placeholder_and_the_health_record_name_the_cause(
    hass: HomeAssistant, setup_vacuum, vendor: Vendor, reason: str, text: str
) -> None:
    """Only a model no release reads is called unsupported; the stored format itself is never drawn."""
    vacuum = setup_vacuum(vendor)
    drawn: list[str] = []
    original = UnsupportedMapDataParser.create_empty

    def spy(self, placeholder: str):
        drawn.append(placeholder)
        return original(self, placeholder)

    with patch.object(UnsupportedMapDataParser, "create_empty", spy):
        await vacuum.setup()

    assert drawn == [text]
    stages = vacuum.entry.runtime_data.coordinator.connector.health.as_dict()["stages"]
    assert stages["map_download"]["reason"] == reason
    assert vacuum.home.cloud.requests == []


async def _change(hass: HomeAssistant, vacuum, **data) -> None:
    hass.config_entries.async_update_entry(vacuum.entry, data={**vacuum.entry.data, **data})
    with lan_vacuum(vacuum.home.lan):
        await hass.async_block_till_done()


SETUP_ISSUES = {"unsupported_model", "unknown_map_format", "map_format_upgrade"}
TRANSITIONS = {
    # Updated back to the release that wrote the format, or switched by hand.
    "unknown format becomes known": (Vendor("ijai.vacuum.v19", "NO_SUCH_FORMAT", {}, {}, opaque_map), {CONF_USED_MAP_API: "IJAI"}),
    # The map_format_upgrade repair stores the detected format.
    "unsupported becomes readable": (
        Vendor("ijai.vacuum.v19", "UNSUPPORTED", {}, {}, opaque_map), {CONF_USED_MAP_API: "IJAI"}
    ),
    # No stored format: a release that detects the model shows its map by itself.
    "undetected model becomes detected": (Vendor("unknown.vacuum.x1", None, {}, {}, opaque_map), {"model": "ijai.vacuum.v19"}),
}


@pytest.mark.parametrize(("vendor", "change"), TRANSITIONS.values(), ids=TRANSITIONS.keys())
async def test_the_setup_issue_goes_away_once_the_format_is_readable(
    hass: HomeAssistant, setup_vacuum, vendor: Vendor, change: dict
) -> None:
    vacuum = setup_vacuum(vendor)
    await vacuum.setup()
    assert set(_issues(hass, vacuum.entry.entry_id)) & SETUP_ISSUES

    await _change(hass, vacuum, **change)

    assert not set(_issues(hass, vacuum.entry.entry_id)) & SETUP_ISSUES
    assert vacuum.home.cloud.requests, "a readable format asks the cloud for the map again"


STALE = ("map_download_failing", "vacuum_token", "vacuum_unreachable", "wrong_map_format")


@pytest.mark.parametrize(
    ("model", "expected"),
    [("unknown.vacuum.x1", "unsupported_model"), ("ijai.vacuum.v19", "map_format_upgrade")],
    ids=["unsupported model", "format upgrade available"],
)
async def test_switching_to_unsupported_drops_map_failure_repairs_nothing_would_clear(
    hass: HomeAssistant, setup_vacuum, model: str, expected: str
) -> None:
    """The reconfigure flow offers every map format, Unsupported included. Map failure repairs raised
    before were cleared only by a good map, which an unsupported vacuum never downloads."""
    vacuum = setup_vacuum(Vendor(model, "VIOMI", {}, {}, opaque_map))
    await vacuum.setup()
    entry_id = vacuum.entry.entry_id
    for key in STALE[:-1]:
        _async_raise(hass, vacuum.entry, key, FAILURE_THRESHOLD)
    ir.async_create_issue(
        hass, DOMAIN, f"wrong_map_format_{entry_id}", is_fixable=True, severity=ir.IssueSeverity.ERROR,
        translation_key="wrong_map_format",
        translation_placeholders={"name": "Living room vacuum", "model": model, "used_api": "Xiaomi", "detected_api": "Viomi"},
        data={"entry_id": entry_id, "detected_api": "VIOMI"},
    )
    ir.async_create_issue(
        hass, DOMAIN, f"cloud_unavailable_{entry_id}", is_fixable=False, severity=ir.IssueSeverity.WARNING,
        translation_key="cloud_unavailable_no_map", translation_placeholders={"name": "Living room vacuum"},
    )
    hass.data[DATA_CLOUD_OUTAGE] = {entry_id: 0.0}
    assert set(_issues(hass, entry_id)) == {*STALE, "cloud_unavailable"}
    hass.data[DATA_FAILURES] = {entry_id: {"map_download_failing": FAILURE_THRESHOLD}}

    await _change(hass, vacuum, **{CONF_USED_MAP_API: "UNSUPPORTED"})

    assert list(_issues(hass, entry_id)) == [expected]
    assert not hass.data[DATA_FAILURES].get(entry_id), "no failure is counted towards a repair"
    assert entry_id not in hass.data[DATA_CLOUD_OUTAGE], "no outage is timed towards a repair"


def test_only_an_unsupported_model_is_called_unsupported() -> None:
    assert placeholder_text("a.vacuum.b", UnsupportedCause.UNSUPPORTED_MODEL) == "Vacuum\na.vacuum.b\nis not supported"
    for cause in (UnsupportedCause.UNKNOWN_MAP_FORMAT, UnsupportedCause.FORMAT_UPGRADE_AVAILABLE):
        assert "not supported" not in placeholder_text("a.vacuum.b", cause)


async def test_the_placeholder_is_drawn_off_the_event_loop(hass: HomeAssistant, setup_vacuum) -> None:
    """Pillow draws the placeholder (Image.new, ImageDraw, the font): never on Home Assistant's event loop."""
    vacuum = setup_vacuum(UNSUPPORTED)
    on_loop: list[bool] = []
    original = UnsupportedMapDataParser.create_empty

    def spy(self, placeholder: str):
        try:
            asyncio.get_running_loop()
            on_loop.append(True)
        except RuntimeError:
            on_loop.append(False)
        return original(self, placeholder)

    with patch.object(UnsupportedMapDataParser, "create_empty", spy):
        await vacuum.setup()

    assert on_loop == [False]
