"""The map update cycle inside Home Assistant, for every vendor.

Unlike the other setup tests, nothing between Home Assistant and the network is mocked: the entry
sets up with the real connector and vendor class, the Xiaomi cloud is `FakeXiaomiCloud`, and the
vacuum on the local network is `FakeLanVacuum` under the real python-miio. That is what lets
Home Assistant's own blocking-call detection see a python-miio call made on the event loop
(upstream #775, #769), and what lets these tests count the map downloads and state writes a docked
vacuum causes (upstream #764, #719).
"""

from __future__ import annotations

import contextlib
import datetime
import json
import logging
import re
from collections.abc import Callable, Iterator
from unittest.mock import AsyncMock, patch

import pytest
from freezegun.api import FrozenDateTimeFactory
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import EVENT_STATE_CHANGED
from homeassistant.core import HomeAssistant, State
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers import issue_registry as ir
from homeassistant.helpers.json import json_dumps
from homeassistant.helpers.update_coordinator import UpdateFailed
from homeassistant.setup import async_setup_component
from homeassistant.util import dt as dt_util
from .harness import (
    async_capture_events,
    async_fire_time_changed,
    mock_restore_cache,
    mock_restore_cache_with_extra_data,
)
from .harness import ClientSessionGenerator, get_diagnostics_for_config_entry

from custom_components.better_xiaomi_cloud_map_extractor.connector import (
    FAILURE_BACKOFF,
    FAILURE_BACKOFF_AFTER,
    UNCHANGED_MAP_DOWNLOADS,
)
from custom_components.better_xiaomi_cloud_map_extractor.connector.utils.exceptions import (
    CloudRefusedException,
    RetryLaterException,
)
from custom_components.better_xiaomi_cloud_map_extractor.connector.update_policy import (
    NOT_UPLOADED_RETRY,
    NOT_UPLOADED_STUCK_AFTER,
)
from custom_components.better_xiaomi_cloud_map_extractor.connector.vacuums.base.vacuum_base import NOT_UPLOADED_REASK
from custom_components.better_xiaomi_cloud_map_extractor.const import (
    CONF_USED_MAP_API,
    DEFAULT_UPDATE_INTERVAL,
    DOMAIN,
)
from custom_components.better_xiaomi_cloud_map_extractor.issues import (
    FAILURE_THRESHOLD,
    LAN_UNREACHABLE_UPDATES,
    NOT_UPLOADED_REPAIR_AFTER,
)

from custom_components.better_xiaomi_cloud_map_extractor.connector.vacuums.base.lan import OFF_UPDATES

from .const import HOST, MAC
from .fake_miio import ROBOROCK_MAP_NAME, lan_vacuum
from .dreame_map import object_name_history
from .fake_xiaomi import (
    API, SERVICE_LOGIN_AUTH2, USER_ID, FakeResponse, bad_gateway, connection_timeout, rc4_request_value,
)
from .ijai_map import DEVICE_ID
from .log_secrets import MAP_URL_QUERY, leaked
from .translations import TRANSLATIONS
from .vacuum_home import AsyncVacuum, IMAGE, MAP_URL, MD1808, MD1808_MAP_KEY, opaque_map, UNKNOWN_IV, UNSUPPORTED, VacuumHome, Vendor, VENDORS
from .logs import integration_records

BLOCKING_CALL = "Detected blocking call"
NO_MAPPING = "Neither the class nor the parameter defines the mapping"






























def _ids(vendors: list[Vendor]) -> list[str]:
    return [vendor.model for vendor in vendors]


# --- the event loop ------------------------------------------------------------------------------


@pytest.mark.parametrize("vendor", [*VENDORS, UNSUPPORTED], ids=_ids([*VENDORS, UNSUPPORTED]))
async def test_update_cycle_never_blocks_the_event_loop(
    hass: HomeAssistant, setup_vacuum, freezer: FrozenDateTimeFactory, caplog: pytest.LogCaptureFixture,
    vendor: Vendor,
) -> None:
    """Setup, docked cycles, cleaning cycles and a forced refresh: no vacuum call on the event loop."""
    vacuum = setup_vacuum(vendor)

    await vacuum.setup()
    await vacuum.cycles(freezer, 2)
    vacuum.home.start_cleaning()
    vacuum.home.map_version += 1
    await vacuum.cycles(freezer, 2)
    with lan_vacuum(vacuum.home.lan):
        if vendor is UNSUPPORTED:
            with pytest.raises(HomeAssistantError, match="Repairs"):  # says so at once
                await vacuum.entry.runtime_data.coordinator.force_update_data()
        else:
            await vacuum.entry.runtime_data.coordinator.force_update_data()
        await hass.async_block_till_done()

    assert BLOCKING_CALL not in caplog.text
    assert vacuum.home.lan.calls_on_event_loop == []
    if vendor is UNSUPPORTED:
        assert vacuum.home.cloud.requests == [], "no release reads it: the placeholder needs no cloud"
    else:
        assert vacuum.home.downloads >= 2


@pytest.mark.parametrize("vendor", [v for v in VENDORS if v.api in ("XIAOMI", "IJAI")], ids=str)
async def test_miot_device_needs_no_mapping(
    hass: HomeAssistant, setup_vacuum, freezer: FrozenDateTimeFactory, caplog: pytest.LogCaptureFixture,
    vendor: Vendor,
) -> None:
    """Upstream #791: "Neither the class nor the parameter defines the mapping" at every start."""
    caplog.set_level(logging.WARNING, logger="miio")
    vacuum = setup_vacuum(vendor)

    await vacuum.setup()

    assert NO_MAPPING not in caplog.text


# --- map downloads -------------------------------------------------------------------------------

DOCKED_MINUTES = 5
CYCLES_PER_MINUTE = int(datetime.timedelta(minutes=1) / DEFAULT_UPDATE_INTERVAL)


@pytest.mark.parametrize("vendor", VENDORS, ids=str)
async def test_docked_vacuum_stops_downloading_an_unchanged_map(
    hass: HomeAssistant, setup_vacuum, freezer: FrozenDateTimeFactory, vendor: Vendor
) -> None:
    """Upstream #764: a docked vacuum's map was downloaded and parsed every 10 s, forever."""
    vacuum = setup_vacuum(vendor)
    await vacuum.setup()
    await vacuum.cycles(freezer, CYCLES_PER_MINUTE)  # settle: a few more downloads after docking

    before = vacuum.home.downloads
    await vacuum.cycles(freezer, DOCKED_MINUTES * CYCLES_PER_MINUTE)

    # At most a check per minute (vendors that cannot tell docked from cleaning), not every 10 s.
    assert vacuum.home.downloads - before <= DOCKED_MINUTES


@pytest.mark.parametrize("vendor", VENDORS, ids=str)
async def test_cleaning_brings_back_a_download_every_cycle(
    hass: HomeAssistant, setup_vacuum, freezer: FrozenDateTimeFactory, vendor: Vendor
) -> None:
    vacuum = setup_vacuum(vendor)
    await vacuum.setup()
    await vacuum.cycles(freezer, 2 * CYCLES_PER_MINUTE)

    vacuum.home.start_cleaning()
    vacuum.home.cloud.on(
        "GET", MAP_URL, lambda _r: FakeResponse(body=vendor.raw_map(vacuum.home.downloads + 100))
    )
    await vacuum.cycles(freezer, CYCLES_PER_MINUTE)  # noticed within a minute at the latest

    before = vacuum.home.downloads
    await vacuum.cycles(freezer, 3)
    assert vacuum.home.downloads - before == 3


# Vendors that report whether they move; for the others the map is checked once a minute when docked.
# The H50 (ov43gb) has its status at 2/2, which vacuum-map-parser-xiaomi does not map yet.
NO_STATE = {"viomi.vacuum.x1", "xiaomi.vacuum.ov43gb"}
REPORTS_STATE = [v for v in VENDORS if v.model not in NO_STATE]
CLOUD_STATE = [v for v in REPORTS_STATE if v.api in ("VIOMI", "ROIDMI", "DREAME")]


async def _settle_docked(vacuum: AsyncVacuum, freezer: FrozenDateTimeFactory) -> None:
    # Long enough for a vendor that cannot report its state to be down to a check per minute, and to
    # end 40 s after that check: a clean starting now is the worst case for the minute check.
    await vacuum.cycles(freezer, 2 * CYCLES_PER_MINUTE)


@pytest.mark.parametrize("vendor", REPORTS_STATE, ids=str)
async def test_cleaning_start_is_followed_at_the_next_update(
    hass: HomeAssistant, setup_vacuum, freezer: FrozenDateTimeFactory, vendor: Vendor
) -> None:
    """A docked Viomi was checked once a minute, so the map started following a clean up to 60 s late."""
    vacuum = setup_vacuum(vendor)
    await vacuum.setup()
    await _settle_docked(vacuum, freezer)

    vacuum.home.start_cleaning()
    vacuum.home.map_version += 1
    before = vacuum.home.downloads
    shown = hass.states.get(IMAGE).state
    await vacuum.cycles(freezer, 1)

    assert vacuum.home.downloads - before == 1
    assert hass.states.get(IMAGE).state != shown


# A map edit in the app changes these vendors' map signal (Xiaomi: rooms, no-go zones; Roborock: the
# current map). The other vendors that report their state have none.
SIGNALLED = [v for v in REPORTS_STATE if v.edit is not None]
UNSIGNALLED = [v for v in REPORTS_STATE if v.edit is None]
HOUR_CYCLES = 60 * CYCLES_PER_MINUTE


@pytest.mark.parametrize("vendor", REPORTS_STATE, ids=str)
async def test_docked_vacuum_with_an_unchanged_map_is_not_downloaded(
    hass: HomeAssistant, setup_vacuum, freezer: FrozenDateTimeFactory, vendor: Vendor
) -> None:
    """1.0.8 downloaded a docked vacuum's map every minute (on a Roborock the vacuum uploads it for each),
    1440 times a day, to catch an edit made in the app. Idle, nothing is downloaded while the vacuum's
    map signal holds, until the hourly check."""
    vacuum = setup_vacuum(vendor)
    await vacuum.setup()
    await _settle_docked(vacuum, freezer)

    before = vacuum.home.downloads
    await vacuum.cycles(freezer, HOUR_CYCLES - 3 * CYCLES_PER_MINUTE)

    assert vacuum.home.downloads == before


@pytest.mark.parametrize("vendor", REPORTS_STATE, ids=str)
async def test_idle_map_is_still_downloaded_once_an_hour(
    hass: HomeAssistant, setup_vacuum, freezer: FrozenDateTimeFactory, vendor: Vendor
) -> None:
    """What no map signal shows (an edit on a vendor without one) reaches Home Assistant within an hour."""
    vacuum = setup_vacuum(vendor)
    await vacuum.setup()
    await _settle_docked(vacuum, freezer)
    vacuum.home.map_version += 1  # edited in the app, no signal changed
    shown = hass.states.get(IMAGE).state

    before = vacuum.home.downloads
    await vacuum.cycles(freezer, HOUR_CYCLES)

    assert vacuum.home.downloads - before == 1
    assert hass.states.get(IMAGE).state != shown


@pytest.mark.parametrize("vendor", SIGNALLED, ids=str)
async def test_map_edited_while_docked_shows_up_within_a_minute(
    hass: HomeAssistant, setup_vacuum, freezer: FrozenDateTimeFactory, vendor: Vendor
) -> None:
    """A map edited in the Xiaomi Home app while the vacuum sat on its dock (rooms, no-go zones, another
    map) never reached Home Assistant until the vacuum moved. Its map signal shows it without a download
    every minute."""
    vacuum = setup_vacuum(vendor)
    await vacuum.setup()
    await vacuum.cycles(freezer, DOCKED_MINUTES * CYCLES_PER_MINUTE)  # long docked: nothing moves

    vacuum.home.edit_map()
    shown = hass.states.get(IMAGE).state
    before = vacuum.home.downloads
    await vacuum.cycles(freezer, CYCLES_PER_MINUTE)

    assert hass.states.get(IMAGE).state != shown
    assert vacuum.home.downloads - before == 1


@pytest.mark.parametrize("vendor", SIGNALLED, ids=str)
async def test_changed_map_signal_is_followed_until_the_edited_map_is_uploaded(
    hass: HomeAssistant, setup_vacuum, freezer: FrozenDateTimeFactory, vendor: Vendor
) -> None:
    """The app changes the property first and the vacuum uploads the edited map after it: a download
    right after the signal changed may still get the old map, and must not lose the edit."""
    vacuum = setup_vacuum(vendor)
    await vacuum.setup()
    await _settle_docked(vacuum, freezer)

    vacuum.home.edit_map()
    vacuum.home.map_version -= 1  # not uploaded yet
    shown = hass.states.get(IMAGE).state
    before = vacuum.home.downloads
    for _ in range(CYCLES_PER_MINUTE):
        await vacuum.cycles(freezer, 1)
        if vacuum.home.downloads > before:
            break
    assert vacuum.home.downloads - before == 1  # the signal changed
    assert hass.states.get(IMAGE).state == shown

    vacuum.home.map_version += 1  # uploaded
    await vacuum.cycles(freezer, 1)  # the next update downloads again

    assert vacuum.home.downloads - before == 2
    assert hass.states.get(IMAGE).state != shown
    before = vacuum.home.downloads
    await vacuum.cycles(freezer, DOCKED_MINUTES * CYCLES_PER_MINUTE)
    assert vacuum.home.downloads == before  # followed, then quiet again


async def test_map_signal_that_keeps_changing_without_a_new_map_is_ignored(
    hass: HomeAssistant, setup_vacuum, freezer: FrozenDateTimeFactory
) -> None:
    """A property that changes on its own (not only on edits) must not make an idle vacuum download more
    than 1.0.8 did: after three changes without a new map the signal is ignored until restart."""
    vendor = next(v for v in SIGNALLED if v.api == "XIAOMI")
    vacuum = setup_vacuum(vendor)
    await vacuum.setup()
    await _settle_docked(vacuum, freezer)

    before = vacuum.home.downloads
    for minute in range(DOCKED_MINUTES * 2):
        vacuum.home.lan.properties[(2, 13)] = json.dumps([[minute, 0, 10, 10]])
        await vacuum.cycles(freezer, CYCLES_PER_MINUTE)
        if minute == DOCKED_MINUTES:
            ignored_from = vacuum.home.downloads

    assert ignored_from - before <= 3 * UNCHANGED_MAP_DOWNLOADS
    assert vacuum.home.downloads == ignored_from


async def test_map_object_upload_index_alone_downloads_nothing(
    hass: HomeAssistant, setup_vacuum, freezer: FrozenDateTimeFactory
) -> None:
    """`map-obj-name` carries an `index` (a Unix time, upstream #720) that may change at every upload of
    the same map; only another object name is another map."""
    vendor = next(v for v in SIGNALLED if v.model == "xiaomi.vacuum.ov81gl")
    vacuum = setup_vacuum(vendor)
    await vacuum.setup()
    await _settle_docked(vacuum, freezer)

    before = vacuum.home.downloads
    for minute in range(DOCKED_MINUTES):
        vacuum.home.lan.properties[(10, 1)] = json.dumps(
            {"index": 1770742602 + minute, "obj_name": f"{USER_ID}/{DEVICE_ID}/0"})
        await vacuum.cycles(freezer, CYCLES_PER_MINUTE)
    assert vacuum.home.downloads == before

    vacuum.home.lan.properties[(10, 1)] = json.dumps({"index": 1770742700, "obj_name": f"{USER_ID}/{DEVICE_ID}/3"})
    vacuum.home.map_version += 1  # switched to map 3 in the app
    await vacuum.cycles(freezer, CYCLES_PER_MINUTE)
    assert vacuum.home.downloads > before


@pytest.mark.parametrize("vendor", UNSIGNALLED, ids=str)
async def test_map_edit_without_a_signal_shows_at_force_update(
    hass: HomeAssistant, setup_vacuum, freezer: FrozenDateTimeFactory, vendor: Vendor
) -> None:
    """Vendors without a map signal keep the shown map while docked, as before 1.0.8 (until the hourly
    check); "Force map update" downloads it at once."""
    vacuum = setup_vacuum(vendor)
    await vacuum.setup()
    await _settle_docked(vacuum, freezer)
    vacuum.home.edit_map()
    shown = hass.states.get(IMAGE).state
    await vacuum.cycles(freezer, DOCKED_MINUTES * CYCLES_PER_MINUTE)
    assert hass.states.get(IMAGE).state == shown

    with lan_vacuum(vacuum.home.lan):
        await vacuum.entry.runtime_data.coordinator.force_update_data()
        await hass.async_block_till_done()

    assert hass.states.get(IMAGE).state != shown


@pytest.mark.parametrize("vendor", CLOUD_STATE, ids=str)
async def test_cloud_state_works_without_the_lan(
    hass: HomeAssistant, setup_vacuum, freezer: FrozenDateTimeFactory, vendor: Vendor
) -> None:
    """The state is read through the Xiaomi cloud, so a vacuum on another network is followed too."""
    vacuum = setup_vacuum(vendor)
    vacuum.home.lan.reachable = False
    await vacuum.setup()
    await _settle_docked(vacuum, freezer)
    before = vacuum.home.downloads
    await vacuum.cycles(freezer, DOCKED_MINUTES * CYCLES_PER_MINUTE)
    assert vacuum.home.downloads == before, "a vacuum the cloud reports docked needs no map check"

    vacuum.home.start_cleaning()
    before = vacuum.home.downloads
    await vacuum.cycles(freezer, 3)

    assert vacuum.home.downloads - before == 3
    assert _lan_issue(hass, vacuum.entry.entry_id) is None


@pytest.mark.parametrize("vendor", CLOUD_STATE, ids=str)
async def test_cloud_state_is_read_with_the_python_miio_property(
    hass: HomeAssistant, setup_vacuum, freezer: FrozenDateTimeFactory, vendor: Vendor
) -> None:
    """One small cloud RPC per update: miIO `get_prop` for Viomi, MIoT `get_properties` for the others."""
    vacuum = setup_vacuum(vendor)
    await vacuum.setup()
    vacuum.home.lan.cloud_calls.clear()
    await vacuum.cycles(freezer, 1)

    (state_key,) = vendor.docked
    if isinstance(state_key, str):
        expected = {"method": "get_prop", "params": [state_key]}
    else:
        siid, piid = state_key
        expected = {"method": "get_properties", "params": [{"did": DEVICE_ID, "siid": siid, "piid": piid}]}
    assert vacuum.home.lan.cloud_calls == [expected]


@pytest.mark.parametrize("vendor", CLOUD_STATE, ids=str)
@pytest.mark.parametrize(
    "fault",
    ["offline", "unexpected", "session expired", "bad gateway"],
)
async def test_unreadable_cloud_state_falls_back_to_the_map_check(
    hass: HomeAssistant, setup_vacuum, freezer: FrozenDateTimeFactory, vendor: Vendor, fault: str
) -> None:
    """When the cloud cannot tell the state, the map is checked once a minute as before: never a failed
    update and never a map that stops following."""
    vacuum = setup_vacuum(vendor)
    await vacuum.setup()
    rpc = f"/v2/home/rpc/{DEVICE_ID}"
    if fault == "offline":
        vacuum.home.lan.online = False
    elif fault == "unexpected":
        vacuum.home.lan.properties = {key: "busy" for key in vendor.docked}
    elif fault == "bad gateway":
        vacuum.home.cloud.on("POST", f"{API}{rpc}", bad_gateway)
    else:
        # Only the state read is refused; the download that follows still works.
        vacuum.home.cloud.on("POST", f"{API}{rpc}", lambda _r: FakeResponse(
            status=401, body='{"code":3,"message":"auth err"}'))

    await _settle_docked(vacuum, freezer)
    before = vacuum.home.downloads
    await vacuum.cycles(freezer, DOCKED_MINUTES * CYCLES_PER_MINUTE)
    assert 0 < vacuum.home.downloads - before <= DOCKED_MINUTES

    vacuum.home.map_version += 1
    shown = hass.states.get(IMAGE).state
    await vacuum.cycles(freezer, CYCLES_PER_MINUTE)
    assert hass.states.get(IMAGE).state != shown


@pytest.mark.parametrize(
    "vendor", [v for v in VENDORS if v.api == "IJAI"],
    ids=str,
)
async def test_vacuum_unreachable_on_the_lan_still_gets_new_maps(
    hass: HomeAssistant, setup_vacuum, freezer: FrozenDateTimeFactory, vendor: Vendor
) -> None:
    """Ijai reads its status over the LAN but downloads the map from the cloud: without the status the
    map still follows the cloud, where it used to stop updating."""
    vacuum = setup_vacuum(vendor)
    await vacuum.setup()
    vacuum.home.lan.reachable = False
    await vacuum.cycles(freezer, CYCLES_PER_MINUTE)
    shown = hass.states.get(IMAGE).state

    vacuum.home.map_version += 1
    await vacuum.cycles(freezer, CYCLES_PER_MINUTE + 1)

    assert hass.states.get(IMAGE).state != shown


async def test_first_map_is_retried_while_docked(
    hass: HomeAssistant, setup_vacuum, freezer: FrozenDateTimeFactory
) -> None:
    """A docked vacuum whose first map failed to download keeps trying until there is a map."""
    vendor = next(v for v in VENDORS if v.model == "xiaomi.vacuum.ov81gl")
    vacuum = setup_vacuum(vendor)
    vacuum.home.cloud.on("GET", MAP_URL, lambda _r: FakeResponse(status=404, body=b""))
    await vacuum.setup()
    await vacuum.cycles(freezer, 6)

    vacuum.home.cloud.on("GET", MAP_URL, lambda _r: FakeResponse(body=vendor.raw_map(0)))
    await vacuum.cycles(freezer, int(FAILURE_BACKOFF[-1] / DEFAULT_UPDATE_INTERVAL))  # at the latest after the wait

    assert vacuum.entry.runtime_data.coordinator.data.map_data is not None


async def test_encrypted_dreame_map_says_it_cannot_be_decrypted(
    hass: HomeAssistant, setup_vacuum
) -> None:
    """Upstream #450, #757, #772: an AES-encrypted Dreame map went into zlib, and "incorrect header
    check" reached the user as an unknown error. For a model whose IV is in no table, setup is retried
    with a message that says the map of this model cannot be decrypted, and after a few updates Repairs
    says so too."""
    vacuum = setup_vacuum(UNKNOWN_IV)
    vacuum.entry.add_to_hass(hass)
    with lan_vacuum(vacuum.home.lan):
        await hass.config_entries.async_setup(vacuum.entry.entry_id)
        await hass.async_block_till_done()

    assert vacuum.entry.state is ConfigEntryState.SETUP_RETRY
    assert vacuum.entry.error_reason_translation_key == "map_encrypted"
    vacuum.failure_messages.append(str(vacuum.entry.reason))
    assert vacuum.home.downloads >= 1

    for _ in range(FAILURE_THRESHOLD - 1):  # the setup retries Home Assistant schedules
        with lan_vacuum(vacuum.home.lan):
            await hass.config_entries.async_reload(vacuum.entry.entry_id)
            await hass.async_block_till_done()
        vacuum.failure_messages.append(str(vacuum.entry.reason))
    assert vacuum.entry.state is ConfigEntryState.SETUP_RETRY
    issue = ir.async_get(hass).async_get_issue(DOMAIN, f"map_encrypted_{vacuum.entry.entry_id}")
    assert issue is not None and not issue.is_fixable
    assert issue.translation_placeholders["model"] == UNKNOWN_IV.model


async def test_md1808_saved_map_is_downloaded_and_drawn(hass: HomeAssistant, setup_vacuum) -> None:
    """Upstream #450, #757, #772: the md1808 map is found in the object-name history of property 23/3
    (newest saved map, slot 1), downloaded under that object name and opened with its key."""
    vacuum = setup_vacuum(MD1808)
    vacuum.home.cloud.encrypted_api(
        "/user/get_user_device_data",
        object_name_history(("0", "made-up-p-frame-key"), ("1", MD1808_MAP_KEY), user_id=int(USER_ID),
                            device_id=DEVICE_ID),
    )
    await vacuum.setup()

    assert vacuum.entry.runtime_data.coordinator.data.map_data is not None
    assert vacuum.home.downloads >= 1
    requested = {json.loads(rc4_request_value(r, "data"))["obj_name"]
                 for r in vacuum.home.cloud.calls(f"{API}/v2/home/get_interim_file_url")}
    assert requested == {f"{USER_ID}/{DEVICE_ID}/1"}


# --- times ----------------------------------------------------------------------------------------

# How the map card reads the download times (map-refresh-button.ts `timestampMs`).
CARD_TIMESTAMP = re.compile(r"^(\d{4})-(\d\d)-(\d\d)[T ](\d\d):(\d\d):(\d\d)(?:\.(\d+))?")


@pytest.fixture
def warsaw() -> Iterator[None]:
    """A zone whose wall clock is not UTC, so a naive time or a time in the wrong zone shows."""
    previous = dt_util.get_default_time_zone()
    dt_util.set_default_time_zone(dt_util.get_time_zone("Europe/Warsaw"))
    yield
    dt_util.set_default_time_zone(previous)


@pytest.mark.freeze_time("2026-06-01 10:00:00.250+00:00")  # 12:00 in Warsaw
# The unsupported placeholder sets its times on a path of its own.
@pytest.mark.parametrize("vendor", [*VENDORS, UNSUPPORTED], ids=str)
async def test_map_times_carry_their_timezone(
    hass: HomeAssistant, hass_client: ClientSessionGenerator, setup_vacuum, freezer: FrozenDateTimeFactory,
    warsaw: None, vendor: Vendor,
) -> None:
    """The image state is aware UTC, as Home Assistant's own images are; the download times are aware
    in Home Assistant's zone, so a template's `strftime` shows the same wall clock as before and a
    comparison with `now()` works; diagnostics use UTC, as the health record does.
    """
    vacuum = setup_vacuum(vendor)
    await vacuum.setup()

    registry = er.async_get(hass)
    for registry_entry in er.async_entries_for_config_entry(registry, vacuum.entry.entry_id):
        if registry_entry.domain == "camera" and registry_entry.disabled_by is not None:
            registry.async_update_entity(registry_entry.entity_id, disabled_by=None)
    with lan_vacuum(vacuum.home.lan):
        assert await hass.config_entries.async_reload(vacuum.entry.entry_id)
        await hass.async_block_till_done()

    states = {
        registry_entry.domain: hass.states.get(registry_entry.entity_id)
        for registry_entry in er.async_entries_for_config_entry(registry, vacuum.entry.entry_id)
        if registry_entry.domain in {"image", "camera"}
    }
    assert states["image"].state == "2026-06-01T10:00:00.250000+00:00"
    for domain, state in states.items():
        times = {key: state.attributes[key] for key in ("last_update_timestamp", "last_successful_update_timestamp")}
        for key, value in times.items():
            assert value == dt_util.utcnow(), (domain, key)
            assert value.utcoffset() == datetime.timedelta(hours=2), (domain, key)
            assert value.strftime("%H:%M") == "12:00", (domain, key)
            assert value <= dt_util.now(), (domain, key)
        # What reaches the frontend still matches the card, which compares the two with each other.
        sent = json.loads(json_dumps(times))
        assert {key: CARD_TIMESTAMP.match(text) is not None for key, text in sent.items()} == dict.fromkeys(times, True)

    diagnostics = await get_diagnostics_for_config_entry(hass, hass_client, vacuum.entry)
    shown = {key: value for key, value in json_walk(diagnostics) if key.endswith("update_timestamp")}
    assert shown
    assert set(shown.values()) == {"2026-06-01T10:00:00Z"}


def json_walk(value: object) -> Iterator[tuple[str, object]]:
    if isinstance(value, dict):
        for key, item in value.items():
            yield key, item
            yield from json_walk(item)
    elif isinstance(value, list):
        for item in value:
            yield from json_walk(item)


# --- secrets ---------------------------------------------------------------------------------------
# Every test in this file ends with the secret scan of `setup_vacuum`; these drive the failure paths,
# whose messages quote what the cloud or aiohttp said.

MAP_URL_ENDPOINTS = ("/v2/home/get_interim_file_url", "/v2/home/get_interim_file_url_pro", "/home/getmapfileurl")


def _api_times_out(home: VacuumHome) -> None:
    for endpoint in MAP_URL_ENDPOINTS:
        home.cloud.on("POST", f"{API}{endpoint}", connection_timeout)


def _storage_echoes_the_signature(home: VacuumHome) -> None:
    home.cloud.on("GET", MAP_URL, lambda r: FakeResponse(status=403, body=f"SignatureDoesNotMatch {r.url}"))


def _storage_times_out(home: VacuumHome) -> None:
    home.cloud.on("GET", MAP_URL, connection_timeout)


def _vacuum_off_the_lan(home: VacuumHome) -> None:
    home.lan.reachable = False


FAILURES = {
    "cloud API timeout": _api_times_out,
    "map refused": _storage_echoes_the_signature,
    "map download timeout": _storage_times_out,
    "vacuum off the LAN": _vacuum_off_the_lan,
}


@pytest.mark.parametrize("failure", FAILURES)
@pytest.mark.parametrize("vendor", VENDORS, ids=str)
async def test_failed_updates_show_no_secrets(
    hass: HomeAssistant, setup_vacuum, freezer: FrozenDateTimeFactory, vendor: Vendor, failure: str
) -> None:
    """A failed update's message reaches the UI and the log; neither may quote a secret (upstream #778)."""
    vacuum = setup_vacuum(vendor)
    await vacuum.setup()
    FAILURES[failure](vacuum.home)
    vacuum.home.start_cleaning()  # every cycle downloads
    vacuum.home.map_version += 1

    await vacuum.cycles(freezer, 3, failing=None)
    with lan_vacuum(vacuum.home.lan):
        try:
            await vacuum.entry.runtime_data.coordinator.force_update_data()
        except HomeAssistantError as err:
            vacuum.failure_messages.append(str(err))
        await hass.async_block_till_done()

    if failure == "cloud API timeout":
        assert vacuum.failure_messages, "the timeout never reached the coordinator"


@pytest.mark.parametrize("vendor", [*VENDORS, UNSUPPORTED], ids=_ids([*VENDORS, UNSUPPORTED]))
async def test_diagnostics_show_no_secrets(
    hass: HomeAssistant, hass_client: ClientSessionGenerator, setup_vacuum, freezer: FrozenDateTimeFactory,
    vendor: Vendor,
) -> None:
    """The diagnostics download after real updates, with what each vendor really reports."""
    assert await async_setup_component(hass, "diagnostics", {})
    vacuum = setup_vacuum(vendor)
    await vacuum.setup()
    await vacuum.cycles(freezer, 2)

    diagnostics = json.dumps(await get_diagnostics_for_config_entry(hass, hass_client, vacuum.entry))

    found = leaked([diagnostics], {**vendor.secrets, "map URL": MAP_URL, "host": HOST, "mac": MAC})
    assert found == set()
    assert vacuum.entry.data["model"] in diagnostics, "diagnostics still say which vacuum it is"


# --- the vacuum on the local network --------------------------------------------------------------

# Vendors that read the vacuum's status on the local network; the others only talk to the cloud.
LAN_STATUS = [v for v in VENDORS if v.api in ("ROBOROCK", "IJAI", "XIAOMI")]
CLOUD_ONLY = [v for v in VENDORS if v not in LAN_STATUS]


def _lan_issue(hass: HomeAssistant, entry_id: str) -> ir.IssueEntry | None:
    return ir.async_get(hass).async_get_issue(DOMAIN, f"vacuum_unreachable_{entry_id}")


async def test_roborock_off_the_lan_is_not_checked_while_docked(
    hass: HomeAssistant, setup_vacuum, freezer: FrozenDateTimeFactory
) -> None:
    """A Roborock names its current map only on the LAN: the minute check for a map edited while docked
    must not turn a vacuum off the LAN into failed downloads (the LAN repair says what to do)."""
    vendor = next(v for v in VENDORS if v.api == "ROBOROCK")
    vacuum = setup_vacuum(vendor)
    await vacuum.setup()
    vacuum.home.lan.reachable = False
    before = vacuum.home.downloads

    await vacuum.cycles(freezer, DOCKED_MINUTES * CYCLES_PER_MINUTE, failing=False)

    assert vacuum.home.downloads == before


@pytest.mark.parametrize("vendor", LAN_STATUS, ids=str)
async def test_vacuum_unreachable_on_the_lan_raises_a_repair_until_it_answers(
    hass: HomeAssistant, setup_vacuum, freezer: FrozenDateTimeFactory, vendor: Vendor
) -> None:
    """A vacuum that stops answering on the LAN (new IP address, new token after a reset) used to fail
    quietly: the map froze or went cloud-only and only the debug log said why."""
    vacuum = setup_vacuum(vendor)
    await vacuum.setup()
    vacuum.home.lan.reachable = False

    await vacuum.cycles(freezer, LAN_UNREACHABLE_UPDATES - 1)
    assert _lan_issue(hass, vacuum.entry.entry_id) is None, "a short Wi-Fi drop is not worth a repair"

    await vacuum.cycles(freezer, 1)
    issue = _lan_issue(hass, vacuum.entry.entry_id)
    assert issue is not None and issue.is_fixable
    assert issue.severity is ir.IssueSeverity.WARNING, "a vacuum on another network on purpose is not an error"
    assert issue.translation_placeholders["host"] == vacuum.entry.data["host"]

    vacuum.home.lan.reachable = True
    await vacuum.cycles(freezer, 1)
    assert _lan_issue(hass, vacuum.entry.entry_id) is None


@pytest.mark.parametrize("vendor", LAN_STATUS, ids=str)
async def test_vacuum_off_the_lan_from_setup_raises_the_lan_repair(
    hass: HomeAssistant, setup_vacuum, freezer: FrozenDateTimeFactory, vendor: Vendor
) -> None:
    """Every update downloads while there is no map yet, so the LAN status came only from the download.

    It was copied into the update only when the vacuum was asked whether it moves, which a vacuum
    without a map never is: a Roborock whose map name the LAN could not give showed only "the map
    cannot be downloaded", without the IP address and token fix the LAN repair offers.
    """
    vacuum = setup_vacuum(vendor)
    vacuum.home.lan.reachable = False
    await vacuum.setup()
    await vacuum.cycles(freezer, LAN_UNREACHABLE_UPDATES - 1, failing=None)

    issue = _lan_issue(hass, vacuum.entry.entry_id)
    assert issue is not None and issue.is_fixable
    download_issue = ir.async_get(hass).async_get_issue(DOMAIN, f"map_download_failing_{vacuum.entry.entry_id}")
    assert download_issue is None, "the vacuum not answering on the LAN is the cause to fix"


@pytest.mark.parametrize("vendor", LAN_STATUS, ids=str)
async def test_vacuum_refusing_its_token_raises_the_token_repair(
    hass: HomeAssistant, setup_vacuum, freezer: FrozenDateTimeFactory, vendor: Vendor
) -> None:
    """A vacuum whose token changed (reset, re-paired) refuses every LAN call. Roborock reported it as a
    refused token, while Ijai and Xiaomi wrapped python-miio's error as a cloud connection failure, so
    the diagnostics said "cloud_unavailable" and every consumer had to tell the two apart again."""
    vacuum = setup_vacuum(vendor)
    await vacuum.setup()
    vacuum.home.start_cleaning()  # the status is asked at every update
    vacuum.home.lan.token_refused = True

    await vacuum.cycles(freezer, FAILURE_THRESHOLD, failing=True)

    coordinator = vacuum.entry.runtime_data.coordinator
    assert coordinator.last_exception.translation_key == "vacuum_token_refused"
    assert coordinator.connector.health.as_dict()["updates"]["last_outcome"] == "InvalidDeviceTokenException"
    raised = {
        issue.translation_key for (domain, _), issue in ir.async_get(hass).issues.items() if domain == DOMAIN
    }
    assert raised == {"vacuum_token"}, "the token is the fix: not the LAN, the cloud or the login"

    vacuum.home.lan.token_refused = False
    await vacuum.cycles(freezer, 1)
    assert not [i for (domain, _), i in ir.async_get(hass).issues.items() if domain == DOMAIN]


@pytest.mark.parametrize("lan_reachable", [True, False], ids=["map not uploaded", "off the LAN"])
async def test_roborock_without_a_map_name_does_not_ask_the_cloud_for_a_url(
    hass: HomeAssistant, setup_vacuum, freezer: FrozenDateTimeFactory, lan_reachable: bool
) -> None:
    """A Roborock that has no map name answers "retry" (off the LAN it gives no name at all). Asking
    `/home/getmapfileurl` for an object named "retry" was one wasted cloud call per update that could
    only fail. Off the LAN the LAN repair stays; on it, the vacuum's own "not uploaded" never raises the
    generic "map download failing" (#135: a healthy S8 said "retry" three times at a clean's start), it
    gets `map_not_uploaded` after 30 minutes (`test_roborock_without_a_map_that_never_uploads_gets_its_repair`)."""
    vendor = next(v for v in VENDORS if v.api == "ROBOROCK")
    vacuum = setup_vacuum(vendor)
    vacuum.home.lan.roborock_map_name = "retry"
    vacuum.home.lan.reachable = lan_reachable
    updates = LAN_UNREACHABLE_UPDATES if not lan_reachable else FAILURE_THRESHOLD
    await vacuum.setup()
    await vacuum.cycles(freezer, updates - 1, failing=None)

    assert vacuum.home.cloud.calls(f"{API}/home/getmapfileurl") == []
    assert vacuum.home.downloads == 0
    issues = ir.async_get(hass)
    download_issue = issues.async_get_issue(DOMAIN, f"map_download_failing_{vacuum.entry.entry_id}")
    lan_issue = _lan_issue(hass, vacuum.entry.entry_id)
    if lan_reachable:
        assert download_issue is None and lan_issue is None
        assert vacuum.entry.runtime_data.coordinator.data.map_not_uploaded
    else:
        assert download_issue is None and lan_issue is not None


async def test_roborock_map_not_uploaded_yet_is_downloaded_by_a_later_update(
    hass: HomeAssistant, setup_vacuum, freezer: FrozenDateTimeFactory
) -> None:
    """A Roborock still uploading its map answers "retry". Upstream asked up to ten times with backoff
    inside one update (about 1.5 minutes holding the update lock); #117 asked once per update and left
    the rest to the failure backoff. It is asked again a few times within a few seconds of the same
    update (`NOT_UPLOADED_REASK`), then at every update while it moves, so the map shows up as soon as
    it is uploaded, with no failure backoff."""
    vendor = next(v for v in VENDORS if v.api == "ROBOROCK")
    vacuum = setup_vacuum(vendor)
    vacuum.home.start_cleaning()
    lan = vacuum.home.lan
    lan.roborock_map_name = "retry"
    await vacuum.setup()
    await vacuum.cycles(freezer, FAILURE_BACKOFF_AFTER + 1, failing=None)

    # Without a map shown it is not asked whether it moves, so its first "retry" answers count as failures;
    # once the backoff asks and it moves, its answers are a moving vacuum's and every update asks again.
    asks = await _asking_times(vacuum, freezer, 2 * CYCLES_PER_MINUTE)
    assert len(asks) >= 2 * CYCLES_PER_MINUTE - FAILURE_BACKOFF_AFTER, "asked at (nearly) every update"
    assert vacuum.home.downloads == 0

    lan.roborock_map_name = ROBOROCK_MAP_NAME
    await vacuum.cycles(freezer, 1)
    assert vacuum.home.downloads == 1
    assert vacuum.entry.runtime_data.coordinator.data.status.name == "OK"


ROBOROCK = next(v for v in VENDORS if v.api == "ROBOROCK")


# get_map_v1 requests of one update while a needed map is not uploaded: the ask and its re-asks.
ASKS_PER_UPDATE = 1 + len(NOT_UPLOADED_REASK)


def _map_name_asks(vacuum: AsyncVacuum) -> int:
    return sum(call.command == "get_map_v1" for call in vacuum.home.lan.calls)


async def test_docked_roborock_without_a_new_upload_keeps_its_map(
    hass: HomeAssistant, setup_vacuum, freezer: FrozenDateTimeFactory
) -> None:
    """#135: a docked S8 answered the hourly check with "retry" (it had uploaded nothing since the map
    shown). That counted as a failed download: retried every minute, three in a row raised "map download
    failing" and started the failure backoff, while the map shown was the vacuum's current one. An idle
    vacuum without a new upload keeps its map, says so in the health record, and is asked again at the
    next hourly check."""
    vacuum = setup_vacuum(ROBOROCK)
    await vacuum.setup()
    await _settle_docked(vacuum, freezer)
    shown = hass.states.get(IMAGE).state
    vacuum.home.lan.roborock_map_name = "retry"
    coordinator = vacuum.entry.runtime_data.coordinator
    failed_before = coordinator.connector.health.as_dict()["stages"]["map_name"]["counts"]["failed"]

    asked = _map_name_asks(vacuum)
    await vacuum.cycles(freezer, HOUR_CYCLES + FAILURE_THRESHOLD * CYCLES_PER_MINUTE)

    assert _map_name_asks(vacuum) - asked == 1, "asked at the hourly check only, not every minute"
    assert _download_issue(hass, vacuum.entry.entry_id) is None
    assert coordinator.data.status.name == "OK"
    assert coordinator.connector.retry_after() is None
    assert hass.states.get(IMAGE).state == shown
    health = coordinator.connector.health.as_dict()
    assert health["stages"]["map_name"]["status"] == "degraded"
    assert health["stages"]["map_name"]["reason"] == "idle_map_not_uploaded"
    assert health["updates"]["last_outcome"] in ("skipped_idle", "idle_map_not_uploaded")
    # The reporter's S8: the kept map also counted as a failed map name, the same second logged as both.
    assert health["stages"]["map_name"]["counts"]["failed"] == failed_before
    assert health["stages"]["map_name"]["counts"]["degraded"] == 1
    assert not [e for e in health["recent_events"] if e["stage"] == "map_name" and e["status"] == "failed"]

    # The upload shows up at the next hourly check.
    vacuum.home.lan.roborock_map_name = ROBOROCK_MAP_NAME
    vacuum.home.map_version += 1
    await vacuum.cycles(freezer, HOUR_CYCLES)
    assert hass.states.get(IMAGE).state != shown


async def test_cleaning_start_follows_at_once_after_retry_while_docked(
    hass: HomeAssistant, setup_vacuum, freezer: FrozenDateTimeFactory
) -> None:
    """#135, as reported: docked and answering "retry" at the hourly check, then cleaning. The first
    update of the clean still got "retry"; the 5-minute failure backoff that had started while docked
    then held the live map back although the vacuum was cleaning (and 1.2.0-beta.3's 30 s wait after
    it). A "retry" while moving is asked again at the next update."""
    vacuum = setup_vacuum(ROBOROCK)
    await vacuum.setup()
    await _settle_docked(vacuum, freezer)
    vacuum.home.lan.roborock_map_name = "retry"
    await vacuum.cycles(freezer, HOUR_CYCLES + FAILURE_THRESHOLD * CYCLES_PER_MINUTE, failing=None)

    vacuum.home.start_cleaning()
    await vacuum.cycles(freezer, 1, failing=None)  # still "retry": the vacuum is uploading its map
    vacuum.home.lan.roborock_map_name = ROBOROCK_MAP_NAME
    vacuum.home.map_version += 1
    shown = hass.states.get(IMAGE).state
    before = vacuum.home.downloads
    await vacuum.cycles(freezer, 1, failing=None)

    assert vacuum.home.downloads - before == 1
    assert hass.states.get(IMAGE).state != shown


@pytest.mark.parametrize("upload_seconds", [1.5, 5.0], ids=["upload done within the update", "upload slower"])
async def test_cleaning_roborock_that_answers_retry_shows_its_live_map(
    hass: HomeAssistant, setup_vacuum, freezer: FrozenDateTimeFactory, upload_seconds: float
) -> None:
    """#135, the reporter's healthy S8 on 1.2.0-beta.3: "retry" means the upload is under way, ask again
    shortly. A cleaning Roborock's map keeps changing, so an ask 30 s to 5 minutes later started a new
    upload and got "retry" again: 18 times in a row for a whole night clean, the 1- and 5-minute failure
    backoff, no live map, and a false "has stopped uploading its map" repair. A needed map is asked
    again within a few seconds in the same update, and at the next regular update after that, so the
    live map follows the clean with no backoff and no repair."""
    vacuum = setup_vacuum(ROBOROCK)
    await vacuum.setup()
    await _settle_docked(vacuum, freezer)
    lan = vacuum.home.lan
    lan.roborock_upload_seconds = upload_seconds
    vacuum.home.start_cleaning()
    connector = vacuum.entry.runtime_data.coordinator.connector
    skipped_before = connector.health.as_dict()["updates"]["skipped_failure_backoff"]
    before = vacuum.home.downloads

    await vacuum.cycles(freezer, 1 if upload_seconds < 3 else 2, failing=None)
    assert vacuum.home.downloads - before == 1, "the live map within one regular update interval"

    clean = int(NOT_UPLOADED_REPAIR_AFTER / DEFAULT_UPDATE_INTERVAL) + NOT_UPLOADED_CYCLES
    downloaded = vacuum.home.downloads
    for _ in range(clean):
        vacuum.home.map_version += 1
        await vacuum.cycles(freezer, 1, failing=None)
    # Every update while cleaning shows the live map, or the next one does when an upload is slower
    # than the re-asks; never a wait of 30 s or more.
    assert vacuum.home.downloads - downloaded >= clean // 2
    health = connector.health.as_dict()
    assert health["updates"]["skipped_failure_backoff"] == skipped_before
    assert _not_uploaded_issue(hass, vacuum.entry.entry_id) is None
    assert _download_issue(hass, vacuum.entry.entry_id) is None
    assert vacuum.entry.runtime_data.coordinator.data.status.name == "OK"
    requests = health["map_name_requests"]
    assert requests["last_1h"]["not_uploaded"] >= 1
    assert sum(requests["last_24h"].values()) == _map_name_asks(vacuum), "one count per get_map_v1 request"


async def test_re_asks_stop_as_soon_as_the_map_is_named(
    hass: HomeAssistant, setup_vacuum, freezer: FrozenDateTimeFactory, map_name_reask_waits: list[float]
) -> None:
    """The quick re-asks answer as soon as the data allows: no wait after the vacuum names its map, and
    none at all for a docked vacuum that keeps its shown map (a healthy S8's hourly "retry")."""
    vacuum = setup_vacuum(ROBOROCK)
    await vacuum.setup()
    await _settle_docked(vacuum, freezer)
    vacuum.home.lan.roborock_upload_seconds = 1.5
    vacuum.home.lan.roborock_upload_started = None
    map_name_reask_waits.clear()
    vacuum.home.start_cleaning()
    asked = _map_name_asks(vacuum)

    await vacuum.cycles(freezer, 1)

    assert map_name_reask_waits == list(NOT_UPLOADED_REASK[:2])  # named after 1.5 s
    assert _map_name_asks(vacuum) - asked == 3

    vacuum.home.dock()
    vacuum.home.lan.roborock_upload_seconds = None
    await vacuum.cycles(freezer, OFF_UPDATES + 1)  # the idle debounce settles
    vacuum.home.lan.roborock_map_name = "retry"
    map_name_reask_waits.clear()
    asked = _map_name_asks(vacuum)
    await vacuum.cycles(freezer, HOUR_CYCLES + CYCLES_PER_MINUTE, failing=None)
    assert map_name_reask_waits == []
    assert _map_name_asks(vacuum) - asked == 1, "the hourly check, asked once"


async def test_roborock_whose_upload_is_stuck_while_cleaning_gets_its_repair(
    hass: HomeAssistant, setup_vacuum, freezer: FrozenDateTimeFactory
) -> None:
    """#135, the S6 MaxV's second clean: "retry" from the first update while cleaning, for good. It is
    asked at every update (each with its quick re-asks) until the run has lasted NOT_UPLOADED_STUCK_AFTER,
    then every NOT_UPLOADED_RETRY: never more often, never the 5-minute failure backoff. Its repair comes
    after 30 minutes of these answers, never the generic one, and once docked it neither polls nor loses
    the repair."""
    vacuum = setup_vacuum(ROBOROCK)
    await vacuum.setup()
    await _settle_docked(vacuum, freezer)
    lan = vacuum.home.lan
    vacuum.home.start_cleaning()
    lan.roborock_map_name = "retry"

    asks = await _asking_times(vacuum, freezer, BACKOFF_SPAN)
    _assert_not_uploaded_spacing(asks)
    assert _download_issue(hass, vacuum.entry.entry_id) is None
    assert _not_uploaded_issue(hass, vacuum.entry.entry_id) is None, "not before 30 minutes"
    while dt_util.utcnow() - asks[0] < NOT_UPLOADED_REPAIR_AFTER + NOT_UPLOADED_RETRY + DEFAULT_UPDATE_INTERVAL:
        await vacuum.cycles(freezer, 1, failing=None)
    assert _not_uploaded_issue(hass, vacuum.entry.entry_id) is not None
    assert _download_issue(hass, vacuum.entry.entry_id) is None

    vacuum.home.dock()
    asks = []
    for cycle in range(HOUR_CYCLES - 2 * CYCLES_PER_MINUTE):
        asked = _map_name_asks(vacuum)
        await vacuum.cycles(freezer, 1, failing=None)
        if _map_name_asks(vacuum) > asked:
            asks.append(cycle)
    # Docked, the shown map is kept until the hourly check: never a try every 10 s.
    assert len(asks) <= OFF_UPDATES + 1, asks
    connector = vacuum.entry.runtime_data.coordinator.connector
    assert connector.health.as_dict()["stages"]["map_name"]["reason"] == "idle_map_not_uploaded"
    assert _not_uploaded_issue(hass, vacuum.entry.entry_id) is not None, "the answers while cleaning were real"


@pytest.mark.parametrize("vendor", REPORTS_STATE, ids=str)
async def test_cleaning_start_ends_a_backoff_that_began_while_docked(
    hass: HomeAssistant, setup_vacuum, freezer: FrozenDateTimeFactory, vendor: Vendor
) -> None:
    """A download that kept failing while docked backs off (up to 5 minutes between tries). The policy
    checked the backoff before asking the vacuum whether it moves, so a clean that started meanwhile was
    not followed until the wait ended. It now asks (a status read, no download) and downloads at once."""
    vacuum = setup_vacuum(vendor)
    await vacuum.setup()
    await _settle_docked(vacuum, freezer)
    vacuum.home.cloud.on("GET", MAP_URL, lambda _request: FakeResponse(status=502, body="Bad Gateway"))
    await vacuum.cycles(freezer, HOUR_CYCLES + FAILURE_THRESHOLD * CYCLES_PER_MINUTE, failing=None)
    assert vacuum.entry.runtime_data.coordinator.connector.retry_after() is not None, "backing off"

    vacuum.home.cloud.on("GET", MAP_URL, lambda _r: FakeResponse(body=vendor.raw_map(vacuum.home.map_version + 1)))
    vacuum.home.start_cleaning()
    vacuum.home.map_version += 1
    shown = hass.states.get(IMAGE).state
    before = vacuum.home.downloads
    await vacuum.cycles(freezer, 1)

    assert vacuum.home.downloads - before == 1
    assert hass.states.get(IMAGE).state != shown
    assert vacuum.entry.runtime_data.coordinator.data.status.name == "OK"


async def _force_update_failure(hass: HomeAssistant, vacuum: "AsyncVacuum") -> HomeAssistantError:
    with lan_vacuum(vacuum.home.lan), pytest.raises(HomeAssistantError) as exc_info:
        await vacuum.entry.runtime_data.coordinator.force_update_data()
    await hass.async_block_till_done()
    return exc_info.value


@pytest.mark.parametrize(
    ("lan_reachable", "expected_key"),
    [(True, "map_not_uploaded"), (False, "vacuum_unreachable")],
    ids=["map not uploaded", "off the LAN"],
)
async def test_force_update_of_a_roborock_without_a_map_name_says_why(
    hass: HomeAssistant, setup_vacuum, lan_reachable: bool, expected_key: str
) -> None:
    """#75: a Roborock that answers on the LAN but only ever says "retry" has not uploaded a map to
    Xiaomi Cloud (usually it lost its own cloud connection). Force map update said only "could not be
    downloaded, retried on the next update", with no cause and nothing to do. Off the LAN, the cause
    is the LAN."""
    vendor = next(v for v in VENDORS if v.api == "ROBOROCK")
    vacuum = setup_vacuum(vendor)
    vacuum.home.lan.roborock_map_name = "retry"
    vacuum.home.lan.reachable = lan_reachable
    await vacuum.setup()
    err = await _force_update_failure(hass, vacuum)

    assert err.translation_domain == DOMAIN
    assert err.translation_key == expected_key
    assert expected_key in TRANSLATIONS["exceptions"]


async def test_force_update_of_a_dreame_without_a_saved_map_says_why(hass: HomeAssistant, setup_vacuum) -> None:
    """The md1808 names its map only in the cloud's object-name history; with none there, Xiaomi Cloud
    has no map of the vacuum. Same blind spot as the Roborock "retry": say so, not "could not download"."""
    vacuum = setup_vacuum(MD1808)
    vacuum.home.cloud.encrypted_api("/user/get_user_device_data", {"code": 0, "message": "ok", "result": []})
    await vacuum.setup()

    err = await _force_update_failure(hass, vacuum)

    assert err.translation_key == "map_not_uploaded"
    assert vacuum.home.downloads == 0


async def test_map_name_the_cloud_does_not_answer_is_counted_as_no_answer(
    hass: HomeAssistant, setup_vacuum
) -> None:
    """The md1808's map name comes from the cloud's object-name history. When Xiaomi Cloud does not answer
    that request, the update says the cloud could not be reached, not that the vacuum has not uploaded,
    and Download diagnostics counts the request as unanswered."""
    vacuum = setup_vacuum(MD1808)
    vacuum.home.cloud.encrypted_api(
        "/user/get_user_device_data",
        object_name_history(("1", MD1808_MAP_KEY), user_id=int(USER_ID), device_id=DEVICE_ID),
    )
    await vacuum.setup()
    connector = vacuum.entry.runtime_data.coordinator.connector
    named = connector.health.as_dict()["map_name_requests"]["last_1h"]["named"]
    vacuum.home.cloud.on("POST", f"{API}/user/get_user_device_data", bad_gateway)
    downloads = vacuum.home.downloads

    err = await _force_update_failure(hass, vacuum)

    assert err.translation_key == "cloud_unavailable"
    assert vacuum.home.downloads == downloads
    requests = connector.health.as_dict()["map_name_requests"]
    assert requests["last_1h"] == {"named": named, "not_uploaded": 0, "not_uploaded_idle": 0, "no_answer": 1}
    assert requests["not_uploaded_since"] is None
    assert hass.states.get(IMAGE).state not in ("unavailable", "unknown")


async def test_force_update_of_a_failed_download_with_a_map_name_stays_a_download_failure(
    hass: HomeAssistant, setup_vacuum
) -> None:
    """The vacuum named its map, but the cloud gave no URL for it: a real download failure."""
    vendor = next(v for v in VENDORS if v.api == "ROBOROCK")
    vacuum = setup_vacuum(vendor)
    vacuum.home.cloud.encrypted_rpc("/home/getmapfileurl", lambda _data: {"result": {}})
    await vacuum.setup()

    err = await _force_update_failure(hass, vacuum)

    assert err.translation_key == "map_download_failed"


@pytest.mark.parametrize("vendor", CLOUD_ONLY, ids=str)
async def test_cloud_only_vendors_never_raise_the_lan_repair(
    hass: HomeAssistant, setup_vacuum, freezer: FrozenDateTimeFactory, vendor: Vendor
) -> None:
    vacuum = setup_vacuum(vendor)
    await vacuum.setup()
    vacuum.home.lan.reachable = False

    await vacuum.cycles(freezer, LAN_UNREACHABLE_UPDATES + 1)

    assert _lan_issue(hass, vacuum.entry.entry_id) is None


async def test_vacuum_on_another_network_keeps_its_position_current(
    hass: HomeAssistant, setup_vacuum, freezer: FrozenDateTimeFactory
) -> None:
    """The LAN does not reach the vacuum, so the current map and the position come through the cloud.

    The cloud map object does not change while the robot drives (upstream #720), so its hash alone
    called every download "unchanged" and the image froze after UNCHANGED_MAP_DOWNLOADS.
    """
    vendor = next(v for v in VENDORS if v.model == "xiaomi.vacuum.ov81gl")
    vacuum = setup_vacuum(vendor, ["charger", "path", "vacuum_position"])
    vacuum.home.lan.reachable = False  # the cloud still forwards to the vacuum (FakeLanVacuum.cloud_rpc)
    await vacuum.setup()
    vacuum.home.start_cleaning()
    lan = vacuum.home.lan
    changes = async_capture_events(hass, EVENT_STATE_CHANGED)

    for step in range(8):
        lan.properties[(10, 4)] = json.dumps({"position": [-150 + 50 * step, 0, 0]})
        await vacuum.cycles(freezer, 1)

    assert any(call["method"] == "get_properties" for call in lan.cloud_calls)
    assert lan.calls_on_event_loop == []
    assert [e.data["entity_id"] for e in changes].count(IMAGE) == 8


# --- state writes --------------------------------------------------------------------------------


def _domain_entities(hass: HomeAssistant) -> set[str]:
    entry_id = hass.config_entries.async_entries(DOMAIN)[0].entry_id
    return {entry.entity_id for entry in er.async_entries_for_config_entry(er.async_get(hass), entry_id)}


@pytest.mark.parametrize("vendor", VENDORS, ids=str)
async def test_unchanged_map_writes_no_state(
    hass: HomeAssistant, setup_vacuum, freezer: FrozenDateTimeFactory, vendor: Vendor
) -> None:
    """Upstream #719: every update wrote new states (logbook, recorder) although nothing changed."""
    vacuum = setup_vacuum(vendor)
    await vacuum.setup()
    entities = _domain_entities(hass)
    changes = async_capture_events(hass, EVENT_STATE_CHANGED)

    await vacuum.cycles(freezer, 3 * CYCLES_PER_MINUTE)

    assert [e.data["entity_id"] for e in changes if e.data["entity_id"] in entities] == []


@pytest.mark.parametrize("vendor", VENDORS, ids=str)
async def test_changed_map_updates_the_image_once(
    hass: HomeAssistant, setup_vacuum, freezer: FrozenDateTimeFactory, vendor: Vendor
) -> None:
    vacuum = setup_vacuum(vendor)
    await vacuum.setup()
    shown = hass.states.get(IMAGE).state
    changes = async_capture_events(hass, EVENT_STATE_CHANGED)

    vacuum.home.start_cleaning()
    vacuum.home.map_version += 1
    await vacuum.cycles(freezer, CYCLES_PER_MINUTE + 3)

    assert hass.states.get(IMAGE).state != shown
    assert [e.data["entity_id"] for e in changes].count(IMAGE) == 1


async def test_auto_update_switch_shows_its_state(
    hass: HomeAssistant, setup_vacuum, freezer: FrozenDateTimeFactory
) -> None:
    vacuum = setup_vacuum(VENDORS[0])
    await vacuum.setup()
    registry = er.async_get(hass)
    switch = next(e for e in _domain_entities(hass) if e.startswith("switch."))
    registry.async_update_entity(switch, disabled_by=None)
    with lan_vacuum(vacuum.home.lan):
        await hass.config_entries.async_reload(vacuum.entry.entry_id)
        await hass.async_block_till_done()
        await hass.services.async_call("switch", "turn_off", {"entity_id": switch}, blocking=True)
        await hass.async_block_till_done()

    assert hass.states.get(switch).state == "off"


SWITCH = "switch.living_room_vacuum_update_map"


def _enable_switch(hass: HomeAssistant) -> None:
    """The switch is disabled by default; a user who uses it has enabled it before the restart."""
    er.async_get(hass).async_get_or_create(
        "switch", DOMAIN, f"{DEVICE_ID}_switch_auto_update", suggested_object_id="living_room_vacuum_update_map"
    )


async def _moves_without_download(vacuum: "AsyncVacuum", freezer: FrozenDateTimeFactory) -> bool:
    downloads = vacuum.home.downloads
    vacuum.home.start_cleaning()
    vacuum.home.map_version += 1
    await vacuum.cycles(freezer, 3)
    return vacuum.home.downloads == downloads


async def test_auto_update_switch_off_survives_reload(
    hass: HomeAssistant, setup_vacuum, freezer: FrozenDateTimeFactory
) -> None:
    """A reload (options change, repair, reauth) turned map updates back on without telling the user."""
    _enable_switch(hass)
    vacuum = setup_vacuum(VENDORS[0])
    await vacuum.setup()
    with lan_vacuum(vacuum.home.lan):
        await hass.services.async_call("switch", "turn_off", {"entity_id": SWITCH}, blocking=True)
        await hass.config_entries.async_reload(vacuum.entry.entry_id)
        await hass.async_block_till_done()

    assert hass.states.get(SWITCH).state == "off"
    assert vacuum.entry.runtime_data.coordinator.is_auto_updating() is False
    assert await _moves_without_download(vacuum, freezer)


async def test_auto_update_switch_off_survives_reload_during_an_outage(
    hass: HomeAssistant, setup_vacuum, freezer: FrozenDateTimeFactory
) -> None:
    """The switch is unavailable while updates fail; a reload or restart then must not lose the "off"."""
    _enable_switch(hass)
    vacuum = setup_vacuum(VENDORS[0])
    await vacuum.setup()
    with lan_vacuum(vacuum.home.lan):
        await hass.services.async_call("switch", "turn_off", {"entity_id": SWITCH}, blocking=True)
        vacuum.entry.runtime_data.coordinator.async_set_update_error(UpdateFailed("cloud outage"))
        assert hass.states.get(SWITCH).state == "unavailable"
        await hass.config_entries.async_reload(vacuum.entry.entry_id)
        await hass.async_block_till_done()

    assert hass.states.get(SWITCH).state == "off"
    assert await _moves_without_download(vacuum, freezer)


@pytest.mark.parametrize(
    ("state", "extra", "off"),
    [
        ("off", {"auto_update": False}, True),
        ("unavailable", {"auto_update": False}, True),  # stopped during an outage
        ("on", {"auto_update": True}, False),
        ("off", None, True),  # no extra data: the last state, when it is on or off
        ("on", None, False),
        ("unavailable", None, False),
        ("unknown", None, False),
        ("unavailable", {"auto_update": "off"}, False),  # anything but a bool is unreadable
        ("off", {"auto_update": "off"}, True),  # then the last state decides
        ("unavailable", {}, False),
    ],
)
async def test_auto_update_switch_restores_after_restart(
    hass: HomeAssistant, setup_vacuum, freezer: FrozenDateTimeFactory, state: str, extra: dict | None, off: bool
) -> None:
    """Only a switch the user left off stays off; anything unreadable updates the map as before."""
    _enable_switch(hass)
    if extra is None:
        mock_restore_cache(hass, [State(SWITCH, state)])
    else:
        mock_restore_cache_with_extra_data(hass, [(State(SWITCH, state), extra)])
    vacuum = setup_vacuum(VENDORS[0])
    await vacuum.setup()

    assert hass.states.get(SWITCH).state == ("off" if off else "on")
    # The map is still downloaded once at start, so the card shows it while updates are off.
    assert vacuum.home.downloads == 1
    assert vacuum.entry.runtime_data.coordinator.is_auto_updating() is not off
    assert await _moves_without_download(vacuum, freezer) is off
    if off:
        assert vacuum.entry.runtime_data.coordinator.connector.health.as_dict()["updates"]["last_outcome"] == "skipped_auto_update_off"


async def test_force_map_update_downloads_while_restored_off(
    hass: HomeAssistant, setup_vacuum, freezer: FrozenDateTimeFactory
) -> None:
    _enable_switch(hass)
    mock_restore_cache(hass, [State(SWITCH, "off")])
    vacuum = setup_vacuum(VENDORS[0])
    await vacuum.setup()
    downloads = vacuum.home.downloads
    vacuum.home.map_version += 1

    with lan_vacuum(vacuum.home.lan):
        await vacuum.entry.runtime_data.coordinator.force_update_data()
        await hass.async_block_till_done()

    assert vacuum.home.downloads == downloads + 1
    assert hass.states.get(SWITCH).state == "off"


async def test_update_map_off_asks_a_vacuum_without_a_map_once_per_start(
    hass: HomeAssistant, setup_vacuum, freezer: FrozenDateTimeFactory
) -> None:
    """#135: after a restart with "Update map" off, a Roborock without an uploaded map was asked for it
    6 times in 7 minutes (`skipped_auto_update_off` stayed 0), and every 5 minutes for good. It is asked
    once at start; then only "Force map update" asks, and switching updates back on resumes them."""
    _enable_switch(hass)
    mock_restore_cache(hass, [State(SWITCH, "off")])
    vacuum = setup_vacuum(ROBOROCK)
    vacuum.home.lan.roborock_map_name = "retry"
    await vacuum.setup()
    assert _map_name_asks(vacuum) == ASKS_PER_UPDATE  # no map: asked again within the update

    await vacuum.cycles(freezer, BACKOFF_SPAN, failing=None)

    assert _map_name_asks(vacuum) == ASKS_PER_UPDATE
    connector = vacuum.entry.runtime_data.coordinator.connector
    assert connector.health.as_dict()["updates"]["skipped_auto_update_off"] >= BACKOFF_SPAN - 1
    with lan_vacuum(vacuum.home.lan), contextlib.suppress(HomeAssistantError):
        await vacuum.entry.runtime_data.coordinator.force_update_data()
    assert _map_name_asks(vacuum) == 2 * ASKS_PER_UPDATE
    await vacuum.cycles(freezer, CYCLES_PER_MINUTE, failing=None)
    assert _map_name_asks(vacuum) == 2 * ASKS_PER_UPDATE

    with lan_vacuum(vacuum.home.lan):
        await hass.services.async_call("switch", "turn_on", {"entity_id": SWITCH}, blocking=True)
    vacuum.home.lan.roborock_map_name = ROBOROCK_MAP_NAME
    await vacuum.cycles(freezer, CYCLES_PER_MINUTE, failing=None)
    assert vacuum.home.downloads >= 1
    assert vacuum.entry.runtime_data.coordinator.data.status.name == "OK"


async def test_moving_roborock_whose_upload_looks_stuck_is_asked_every_30_seconds(
    hass: HomeAssistant, setup_vacuum, freezer: FrozenDateTimeFactory
) -> None:
    """A cleaning Roborock answering "retry" is asked at every update; once that has gone on for
    NOT_UPLOADED_STUCK_AFTER its upload looks stuck and it is asked every NOT_UPLOADED_RETRY, fewer
    requests while it lasts. Once it names its map, the live map is back at every update."""
    vacuum = setup_vacuum(ROBOROCK)
    await vacuum.setup()
    await _settle_docked(vacuum, freezer)
    vacuum.home.start_cleaning()
    vacuum.home.lan.roborock_map_name = "retry"

    wait = int(NOT_UPLOADED_RETRY / DEFAULT_UPDATE_INTERVAL)
    asks = await _asking_times(vacuum, freezer, int(NOT_UPLOADED_STUCK_AFTER / DEFAULT_UPDATE_INTERVAL) + 4 * wait)
    _assert_not_uploaded_spacing(asks)
    assert asks[-1] - asks[0] >= NOT_UPLOADED_STUCK_AFTER + 2 * NOT_UPLOADED_RETRY, "asked every 30 s once stuck"

    vacuum.home.lan.roborock_map_name = ROBOROCK_MAP_NAME
    await vacuum.cycles(freezer, wait, failing=None)
    before = vacuum.home.downloads
    for _ in range(3):
        vacuum.home.map_version += 1
        await vacuum.cycles(freezer, 1)
    assert vacuum.home.downloads - before == 3


async def test_disabled_auto_update_switch_keeps_updating(
    hass: HomeAssistant, setup_vacuum, freezer: FrozenDateTimeFactory
) -> None:
    """A switch left disabled (the default) has no say: a stale restored state must not stop updates."""
    mock_restore_cache(hass, [State(SWITCH, "off")])
    vacuum = setup_vacuum(VENDORS[0])
    await vacuum.setup()

    assert hass.states.get(SWITCH) is None
    assert not await _moves_without_download(vacuum, freezer)


async def test_disabling_the_switch_while_off_resumes_updates(
    hass: HomeAssistant, setup_vacuum, freezer: FrozenDateTimeFactory
) -> None:
    """A disabled control means the default: no hidden "off" that nothing in the UI shows."""
    _enable_switch(hass)
    vacuum = setup_vacuum(VENDORS[0])
    await vacuum.setup()
    with lan_vacuum(vacuum.home.lan):
        await hass.services.async_call("switch", "turn_off", {"entity_id": SWITCH}, blocking=True)
        er.async_get(hass).async_update_entity(SWITCH, disabled_by=er.RegistryEntryDisabler.USER)
        await hass.config_entries.async_reload(vacuum.entry.entry_id)
        await hass.async_block_till_done()

    assert hass.states.get(SWITCH) is None
    assert not await _moves_without_download(vacuum, freezer)


# --- a stored map format this version doesn't know ------------------------------------------------

# Written by another fork of the original and imported, or left by a newer release after a
# downgrade. No release has a format by this name.
UNKNOWN_FORMAT = Vendor("unknown.vacuum.x2", "NO_SUCH_FORMAT", {}, {}, opaque_map)


async def test_unknown_stored_map_format_sets_up_as_unsupported(
    hass: HomeAssistant, setup_vacuum, freezer: FrozenDateTimeFactory, caplog: pytest.LogCaptureFixture
) -> None:
    """`VacuumApi("XTL")` (Maedrawd's Jonr P20 fork) raised ValueError and the entry never set up."""
    vacuum = setup_vacuum(UNKNOWN_FORMAT)
    await vacuum.setup()
    await vacuum.cycles(freezer, 2)

    assert vacuum.entry.data[CONF_USED_MAP_API] == "NO_SUCH_FORMAT", "the stored value is kept for a release that knows it"
    image = hass.states.get(IMAGE)
    assert image is not None and image.state != "unavailable"
    entity = er.async_get(hass).async_get(IMAGE)
    device = dr.async_get(hass).async_get(entity.device_id)
    assert device.manufacturer == "Unsupported"
    # Once per Home Assistant run, not on every setup retry or reload.
    assert await hass.config_entries.async_reload(vacuum.entry.entry_id)
    await hass.async_block_till_done()
    warnings = [r for r in integration_records(caplog, logging.WARNING) if "NO_SUCH_FORMAT" in r.getMessage()]
    assert len(warnings) == 1, [r.getMessage() for r in warnings]


# --- one failed download while docked ------------------------------------------------------------
def _download_issue(hass: HomeAssistant, entry_id: str) -> ir.IssueEntry | None:
    return ir.async_get(hass).async_get_issue(DOMAIN, f"map_download_failing_{entry_id}")


def _not_uploaded_issue(hass: HomeAssistant, entry_id: str) -> ir.IssueEntry | None:
    return ir.async_get(hass).async_get_issue(DOMAIN, f"map_not_uploaded_{entry_id}")


# Updates until a vacuum that keeps saying it has not uploaded its map gets its repair: 30 minutes of
# answers, plus the wait to the first answer past them (5 minutes at most, FAILURE_BACKOFF).
NOT_UPLOADED_CYCLES = int((NOT_UPLOADED_REPAIR_AFTER + FAILURE_BACKOFF[-1]) / DEFAULT_UPDATE_INTERVAL)


@pytest.mark.parametrize("vendor", REPORTS_STATE, ids=str)
async def test_one_failed_download_while_docked_raises_no_repair(
    hass: HomeAssistant, setup_vacuum, freezer: FrozenDateTimeFactory, vendor: Vendor
) -> None:
    """1.0.18 raised "map download failing" (severity Error) on a working setup: a docked vacuum's hourly
    download failed once in a short Xiaomi Cloud hiccup, and every update after it, which downloaded
    nothing, counted the same failure again, three in 30 seconds. Only map downloads that were tried and
    failed count; the failed one is retried within a minute, and the map is back."""
    vacuum = setup_vacuum(vendor)
    await vacuum.setup()
    await _settle_docked(vacuum, freezer)
    vacuum.home.cloud.on("GET", MAP_URL, lambda _request: FakeResponse(status=502, body="Bad Gateway"))

    before = vacuum.home.downloads
    while vacuum.home.downloads == before:  # until the hourly check tries the map
        await vacuum.cycles(freezer, 1, failing=None)
    vacuum.home.cloud.on("GET", MAP_URL, lambda _r: FakeResponse(body=vendor.raw_map(vacuum.home.map_version)))
    await vacuum.cycles(freezer, FAILURE_THRESHOLD * CYCLES_PER_MINUTE, failing=None)

    assert _download_issue(hass, vacuum.entry.entry_id) is None
    assert vacuum.entry.runtime_data.coordinator.data.status.name == "OK", "the failed download is retried, not left failed for an hour"


@pytest.mark.parametrize("vendor", REPORTS_STATE, ids=str)
async def test_downloads_that_keep_failing_while_docked_still_raise_the_repair(
    hass: HomeAssistant, setup_vacuum, freezer: FrozenDateTimeFactory, vendor: Vendor
) -> None:
    """The other side: a docked vacuum whose map download really keeps failing gets the repair, from
    retried downloads, and the next good download clears it (once the failure backoff lets it try)."""
    vacuum = setup_vacuum(vendor)
    await vacuum.setup()
    await _settle_docked(vacuum, freezer)
    vacuum.home.cloud.on("GET", MAP_URL, lambda _request: FakeResponse(status=502, body="Bad Gateway"))

    await vacuum.cycles(freezer, HOUR_CYCLES + FAILURE_THRESHOLD * CYCLES_PER_MINUTE, failing=None)
    assert _download_issue(hass, vacuum.entry.entry_id) is not None

    vacuum.home.cloud.on("GET", MAP_URL, lambda _r: FakeResponse(body=vendor.raw_map(vacuum.home.map_version)))
    await vacuum.cycles(freezer, int(FAILURE_BACKOFF[-1] / DEFAULT_UPDATE_INTERVAL), failing=None)
    assert _download_issue(hass, vacuum.entry.entry_id) is None


# --- a download that keeps failing ---------------------------------------------------------------
# Upstream tried a failing download at every update (every 10 s), with an ERROR line each time, for
# every vendor without a map yet and for a vacuum that cannot report whether it moves: about 8,640 cloud
# calls and log lines a day. After FAILURE_BACKOFF_AFTER failures it waits 1 minute, then 5 minutes.
BACKOFF_SPAN = 20 * CYCLES_PER_MINUTE


async def _asking_times(vacuum: AsyncVacuum, freezer: FrozenDateTimeFactory, count: int) -> list[datetime.datetime]:
    """When each of `count` updates that asked the vacuum for its map name ended; each asks
    ASKS_PER_UPDATE times (the re-asks within an update move the clock on by their waits)."""
    times = []
    for _ in range(count):
        asked = _map_name_asks(vacuum)
        await vacuum.cycles(freezer, 1, failing=None)
        if _map_name_asks(vacuum) > asked:
            assert _map_name_asks(vacuum) - asked == ASKS_PER_UPDATE
            times.append(dt_util.utcnow())
    return times


def _assert_not_uploaded_spacing(times: list[datetime.datetime]) -> None:
    """A moving Roborock that keeps answering "retry" is asked at every update until the run has lasted
    NOT_UPLOADED_STUCK_AFTER, then NOT_UPLOADED_RETRY apart: never the failure backoff."""
    update = DEFAULT_UPDATE_INTERVAL + datetime.timedelta(seconds=sum(NOT_UPLOADED_REASK))
    stuck = False
    for earlier, later in zip(times, times[1:], strict=False):
        gap = later - earlier
        if earlier - times[0] < NOT_UPLOADED_STUCK_AFTER - update:
            assert gap <= update, (earlier - times[0], gap)
        elif gap <= update:
            assert not stuck, "never back to every update while it keeps answering \"retry\""
        else:
            stuck = True
            assert NOT_UPLOADED_RETRY <= gap <= NOT_UPLOADED_RETRY + update, (earlier - times[0], gap)
    assert stuck, "the run lasted long enough to look stuck"


def _backoff_attempts(first: int) -> list[int]:
    """The update cycles that try a download when the one at cycle `first` is the first to fail."""
    attempts = list(range(first, first + FAILURE_BACKOFF_AFTER))
    attempts.append(attempts[-1] + int(FAILURE_BACKOFF[0] / DEFAULT_UPDATE_INTERVAL))
    while (nxt := attempts[-1] + int(FAILURE_BACKOFF[-1] / DEFAULT_UPDATE_INTERVAL)) <= BACKOFF_SPAN:
        attempts.append(nxt)
    return attempts


def _loud_lines(caplog: pytest.LogCaptureFixture, level: int) -> list[str]:
    """What the integration logged at `level` or above, apart from the Repairs notice."""
    return [
        record.getMessage() for record in caplog.records
        if record.name.startswith(f"custom_components.{DOMAIN}") and record.levelno >= level
        and not record.name.endswith(".repairs")
    ]


@pytest.mark.parametrize(
    ("vendor", "has_map"),
    [
        # An unsupported model never downloads, so it never fails (test_unsupported_model.py).
        *[(vendor, False) for vendor in VENDORS],
        *[(vendor, True) for vendor in VENDORS],
    ],
    ids=[
        *[f"{vendor} no map yet" for vendor in VENDORS],
        *[f"{vendor} map shown" for vendor in VENDORS],
    ],
)
async def test_failing_download_backs_off_and_logs_once(
    hass: HomeAssistant, setup_vacuum, freezer: FrozenDateTimeFactory, caplog: pytest.LogCaptureFixture,
    vendor: Vendor, has_map: bool,
) -> None:
    vacuum = setup_vacuum(vendor)
    if not has_map:
        vacuum.home.cloud.on("GET", MAP_URL, lambda _r: FakeResponse(status=404, body=b"Not Found"))
    await vacuum.setup()
    if has_map:
        vacuum.home.start_cleaning()  # every update downloads; viomi.vacuum.x1 cannot tell, so it does too
        vacuum.home.cloud.on("GET", MAP_URL, lambda _r: FakeResponse(status=404, body=b"Not Found"))
    else:
        assert vacuum.home.downloads > 0, "setup tried the first map"
    caplog.clear()

    attempts = []
    for cycle in range(1, BACKOFF_SPAN + 1):
        before = vacuum.home.downloads
        await vacuum.cycles(freezer, 1, failing=None)
        if vacuum.home.downloads > before:
            attempts.append(cycle)

    # Without a map the download at setup was the first failure.
    assert attempts == (_backoff_attempts(1) if has_map else _backoff_attempts(0)[1:])
    assert vacuum.entry.runtime_data.coordinator.data.status.name == "FAILED_MAP_DOWNLOAD"
    assert _download_issue(hass, vacuum.entry.entry_id) is not None, "the repair still comes from real attempts"
    loud = _loud_lines(caplog, logging.WARNING)
    if has_map:
        assert len(loud) == 1, loud
        assert vendor.model in loud[0]
    else:
        assert loud == [], "the first failure was logged at setup"

    caplog.clear()
    vacuum.home.cloud.on("GET", MAP_URL, lambda _r: FakeResponse(body=vendor.raw_map(vacuum.home.map_version + 1)))
    await vacuum.cycles(freezer, int(FAILURE_BACKOFF[-1] / DEFAULT_UPDATE_INTERVAL), failing=None)
    assert vacuum.entry.runtime_data.coordinator.data.status.name == "OK"
    assert _download_issue(hass, vacuum.entry.entry_id) is None
    assert _loud_lines(caplog, logging.WARNING) == []
    assert [line for line in _loud_lines(caplog, logging.INFO) if "again" in line] == [
        f"The {vendor.model} map updates again"
    ]


async def test_force_map_update_ends_the_backoff(
    hass: HomeAssistant, setup_vacuum, freezer: FrozenDateTimeFactory
) -> None:
    vendor = next(v for v in VENDORS if v.model == "viomi.vacuum.x1")
    vacuum = setup_vacuum(vendor)
    await vacuum.setup()
    vacuum.home.cloud.on("GET", MAP_URL, lambda _r: FakeResponse(status=404, body=b"Not Found"))
    await vacuum.cycles(freezer, FAILURE_BACKOFF_AFTER + 2, failing=None)  # now waiting

    vacuum.home.map_version += 1
    vacuum.home.cloud.on("GET", MAP_URL, lambda _r: FakeResponse(body=vendor.raw_map(vacuum.home.map_version)))
    before = vacuum.home.downloads
    with lan_vacuum(vacuum.home.lan):
        await vacuum.entry.runtime_data.coordinator.force_update_data()
    await hass.async_block_till_done()

    assert vacuum.home.downloads == before + 1
    assert vacuum.entry.runtime_data.coordinator.data.status.name == "OK"


async def test_cloud_outage_backs_off_in_home_assistant_scheduler(
    hass: HomeAssistant, setup_vacuum, freezer: FrozenDateTimeFactory
) -> None:
    """A cloud API that keeps timing out is asked FAILURE_BACKOFF_AFTER times, then after FAILURE_BACKOFF,
    on Home Assistant's own timer. With a map shown, no update fails meanwhile: the map stays. (A failure
    that does fail the update tells the scheduler when to retry, `test_update_failure_tells_home_assistant_when_to_retry`.)
    A vendor read only through the cloud: no LAN call runs in a thread the clock would not wait for."""
    vendor = next(v for v in VENDORS if v.model == "viomi.vacuum.v8")
    vacuum = setup_vacuum(vendor)
    # The clock starts on a whole second. Home Assistant's coordinator schedules on
    # `int(loop.time())` plus a random 0.05-0.5 s, and `async_fire_time_changed` fires every timer
    # due within 0.5 s. In Home Assistant the loop wakes at that fraction, so the update interval
    # stays exact; this test's whole-second ticks would keep the frozen clock's own fraction
    # instead, and one at or above the random one plus 0.5 s made every interval 9 s.
    freezer.move_to(dt_util.utcnow().replace(microsecond=0) + datetime.timedelta(seconds=1))
    await vacuum.setup()
    coordinator = vacuum.entry.runtime_data.coordinator
    vacuum.home.start_cleaning()
    _api_times_out(vacuum.home)

    def url_calls() -> int:
        return sum(len(vacuum.home.cloud.calls(f"{API}{endpoint}")) for endpoint in MAP_URL_ENDPOINTS)

    attempts: list[int] = []
    with lan_vacuum(vacuum.home.lan):
        for second in range(1, 11 * 60 + 1):  # Home Assistant's own timer, one second at a time
            before = url_calls()
            freezer.tick(datetime.timedelta(seconds=1))
            async_fire_time_changed(hass)
            # The scheduled update runs as a background task: wait for it, so its download lands in this
            # second and the next update is scheduled from it, not from a later tick.
            await hass.async_block_till_done(wait_background_tasks=True)
            if url_calls() > before:
                attempts.append(second)
            assert coordinator.last_update_success, coordinator.last_exception

    gaps = [later - earlier for earlier, later in zip(attempts, attempts[1:], strict=False)]
    interval = int(DEFAULT_UPDATE_INTERVAL.total_seconds())
    expected = [interval, interval, int(FAILURE_BACKOFF[0].total_seconds()), int(FAILURE_BACKOFF[-1].total_seconds())]
    assert gaps == expected, attempts
    assert hass.states.get(IMAGE).attributes.get("entity_picture")


# --- a Xiaomi Cloud outage keeps the last map ------------------------------------------------------
# One 502 or timeout on the cloud API made every entity unavailable although a map was cached; an
# unavailable image has no `entity_picture`, so the map card drew nothing. A map file the cloud refused
# kept the map all along: the suite never drove an outage after a map was shown.

CLOUD_OUTAGES = {"502": bad_gateway, "timeout": connection_timeout}


def _cloud_api_fails(home: VacuumHome, answer: Callable) -> None:
    for endpoint in MAP_URL_ENDPOINTS:
        home.cloud.on("POST", f"{API}{endpoint}", answer)


def _cloud_api_answers(home: VacuumHome) -> None:
    url = {"result": {"url": f"{MAP_URL}?{MAP_URL_QUERY}"}}
    for endpoint in ("/v2/home/get_interim_file_url", "/v2/home/get_interim_file_url_pro"):
        home.cloud.encrypted_api(endpoint, url)
    home.cloud.encrypted_rpc(
        "/home/getmapfileurl", lambda data: url if data.get("obj_name") != "retry" else {"result": {}}
    )


def _entry_states(hass: HomeAssistant, entry_id: str) -> dict[str, str]:
    return {
        entity.entity_id: hass.states.get(entity.entity_id).state
        for entity in er.async_entries_for_config_entry(er.async_get(hass), entry_id)
        if hass.states.get(entity.entity_id) is not None
    }


@pytest.mark.parametrize("outage", CLOUD_OUTAGES)
@pytest.mark.parametrize("vendor", VENDORS, ids=str)
async def test_cloud_outage_keeps_the_last_map(
    hass: HomeAssistant, setup_vacuum, freezer: FrozenDateTimeFactory, vendor: Vendor, outage: str
) -> None:
    vacuum = setup_vacuum(vendor)
    await vacuum.setup()
    vacuum.home.start_cleaning()  # every cycle downloads
    await vacuum.cycles(freezer, 1)
    shown = hass.states.get(IMAGE)
    last_map = vacuum.entry.runtime_data.coordinator.data.last_successful_update_timestamp

    _cloud_api_fails(vacuum.home, CLOUD_OUTAGES[outage])
    vacuum.home.map_version += 1
    await vacuum.cycles(freezer, FAILURE_THRESHOLD + 1, failing=False)

    image = hass.states.get(IMAGE)
    assert image.state == shown.state, "the last map stays on screen"
    assert image.attributes.get("entity_picture"), "the card draws the image from entity_picture"
    # What the card's refresh button reads as a failed refresh: the attempt moved, the success did not.
    assert image.attributes["last_successful_update_timestamp"] == last_map
    assert image.attributes["last_update_timestamp"] > last_map
    unavailable = [e for e, s in _entry_states(hass, vacuum.entry.entry_id).items() if s == "unavailable"]
    assert not unavailable
    # Xiaomi being down is not the map download failing: the region and token fix would be wrong advice.
    issues = ir.async_get(hass)
    assert issues.async_get_issue(DOMAIN, f"map_download_failing_{vacuum.entry.entry_id}") is None
    with lan_vacuum(vacuum.home.lan), pytest.raises(HomeAssistantError) as err:
        await vacuum.entry.runtime_data.coordinator.force_update_data()
    assert err.value.translation_key == "cloud_unavailable"

    _cloud_api_answers(vacuum.home)
    await vacuum.cycles(freezer, 1)
    assert hass.states.get(IMAGE).state != shown.state


@pytest.mark.parametrize("vendor", REPORTS_STATE, ids=str)
async def test_cloud_outage_of_a_docked_vacuum_is_retried_within_a_minute(
    hass: HomeAssistant, setup_vacuum, freezer: FrozenDateTimeFactory, vendor: Vendor
) -> None:
    """A docked vacuum's failed download was forgotten: the map status stayed "ok" and the next try
    waited for the hourly check."""
    vacuum = setup_vacuum(vendor)
    await vacuum.setup()
    await _settle_docked(vacuum, freezer)
    _cloud_api_fails(vacuum.home, bad_gateway)
    vacuum.home.map_version += 1  # edited while the cloud was down
    with lan_vacuum(vacuum.home.lan), contextlib.suppress(HomeAssistantError):
        await vacuum.entry.runtime_data.coordinator.force_update_data()

    _cloud_api_answers(vacuum.home)
    shown = hass.states.get(IMAGE).state
    before = vacuum.home.downloads
    await vacuum.cycles(freezer, CYCLES_PER_MINUTE + 1)

    assert vacuum.home.downloads - before == 1
    assert hass.states.get(IMAGE).state != shown


async def test_roborock_off_the_lan_is_not_recorded_as_not_uploaded(
    hass: HomeAssistant, setup_vacuum, freezer: FrozenDateTimeFactory
) -> None:
    """#135 council: a Roborock that did not answer on the LAN gave "retry" in its place, and the base
    class then overwrote its `lan_unreachable` record with `map_not_uploaded`: a report read "the
    vacuum has not uploaded" when it was unreachable. It is no answer, and counted as one."""
    vacuum = setup_vacuum(ROBOROCK)
    vacuum.home.lan.reachable = False
    await vacuum.setup()
    await vacuum.cycles(freezer, 2, failing=None)

    health = vacuum.entry.runtime_data.coordinator.connector.health.as_dict()
    assert health["stages"]["map_name"]["reason"] == "lan_unreachable"
    assert "map_not_uploaded" not in {e["reason"] for e in health["recent_events"]}
    requests = health["map_name_requests"]
    assert requests["last_1h"]["not_uploaded"] == 0 and requests["last_1h"]["no_answer"] >= 1
    assert requests["not_uploaded_since"] is None


async def test_stuck_roborock_health_shows_the_not_uploaded_run(
    hass: HomeAssistant, setup_vacuum, freezer: FrozenDateTimeFactory
) -> None:
    """#135: what tells a cloud upload quota from a firmware lock: how often the vacuum was asked, and
    since when it says it has not uploaded. Idle kept-map answers of a healthy docked vacuum are
    counted apart and never look like a stuck upload."""
    vacuum = setup_vacuum(ROBOROCK)
    await vacuum.setup()
    await _settle_docked(vacuum, freezer)
    connector = vacuum.entry.runtime_data.coordinator.connector
    vacuum.home.lan.roborock_map_name = "retry"
    await vacuum.cycles(freezer, HOUR_CYCLES, failing=None)  # docked: one hourly check, map kept

    requests = connector.health.as_dict()["map_name_requests"]
    assert requests["last_1h"]["not_uploaded_idle"] == 1
    assert (requests["not_uploaded_since"], requests["not_uploaded_in_a_row"]) == (None, 0)

    vacuum.home.start_cleaning()
    started = dt_util.utcnow()
    await vacuum.cycles(freezer, 2, failing=None)

    # Every get_map_v1 request counts, the quick re-asks within an update too.
    requests = connector.health.as_dict()["map_name_requests"]
    assert requests["not_uploaded_in_a_row"] == 2 * ASKS_PER_UPDATE
    since = dt_util.parse_datetime(requests["not_uploaded_since"])
    assert since is not None and abs((since - started).total_seconds()) <= DEFAULT_UPDATE_INTERVAL.total_seconds()
    assert requests["last_1h"]["not_uploaded"] == 2 * ASKS_PER_UPDATE
    assert requests["last_named_at"] is not None


async def test_roborock_without_a_map_that_never_uploads_gets_its_repair(
    hass: HomeAssistant, setup_vacuum, freezer: FrozenDateTimeFactory
) -> None:
    """#135, the S6 MaxV after a restart: docked, no map shown, "retry" for hours while the cloud session
    and the LAN work. Only the generic "map download failing" said anything, after three updates. The
    vacuum's own repair says what is wrong once it has lasted 30 minutes; the first map clears it."""
    vacuum = setup_vacuum(ROBOROCK)
    vacuum.home.lan.roborock_map_name = "retry"
    await vacuum.setup()
    entry_id = vacuum.entry.entry_id

    await vacuum.cycles(freezer, int(NOT_UPLOADED_REPAIR_AFTER / DEFAULT_UPDATE_INTERVAL) - 1, failing=None)
    assert _not_uploaded_issue(hass, entry_id) is None, "not before 30 minutes"
    assert _download_issue(hass, entry_id) is None
    await vacuum.cycles(freezer, NOT_UPLOADED_CYCLES, failing=None)

    issue = _not_uploaded_issue(hass, entry_id)
    assert issue is not None
    assert (issue.translation_key, issue.is_fixable, issue.severity) == (
        "map_not_uploaded_no_map", False, ir.IssueSeverity.WARNING,
    )
    assert _download_issue(hass, entry_id) is None
    assert set(issue.translation_placeholders) <= _placeholders(TRANSLATIONS["issues"][issue.translation_key])

    err = await _force_update_failure(hass, vacuum)
    assert err.translation_key == "map_not_uploaded_ongoing"
    assert "map_not_uploaded_ongoing" in TRANSLATIONS["exceptions"]

    vacuum.home.lan.roborock_map_name = ROBOROCK_MAP_NAME
    await vacuum.cycles(freezer, int(FAILURE_BACKOFF[-1] / DEFAULT_UPDATE_INTERVAL) + 1, failing=None)
    assert vacuum.entry.runtime_data.coordinator.data.status.name == "OK"
    assert _not_uploaded_issue(hass, entry_id) is None


def _placeholders(texts: dict) -> set[str]:
    return set(re.findall(r"{(\w+)}", json.dumps(texts)))


async def test_healthy_roborock_retries_raise_no_repair(
    hass: HomeAssistant, setup_vacuum, freezer: FrozenDateTimeFactory
) -> None:
    """The S8 answers "retry" once or twice after a restart and at the start of a clean, then uploads;
    docked, it answers "retry" at every hourly check. None of that is a stuck upload. Three answers at
    a clean's start raised "map download failing" within 30 seconds before."""
    vacuum = setup_vacuum(ROBOROCK)
    vacuum.home.lan.roborock_map_name = "retry"
    await vacuum.setup()
    await vacuum.cycles(freezer, 1, failing=None)
    vacuum.home.lan.roborock_map_name = ROBOROCK_MAP_NAME
    await vacuum.cycles(freezer, 2 * CYCLES_PER_MINUTE, failing=None)
    entry_id = vacuum.entry.entry_id

    for _ in range(3):  # docked for hours, then a clean that starts with "retry"
        vacuum.home.dock()
        vacuum.home.lan.roborock_map_name = "retry"
        await vacuum.cycles(freezer, 3 * HOUR_CYCLES, failing=None)
        vacuum.home.start_cleaning()
        await vacuum.cycles(freezer, 2 * int(NOT_UPLOADED_RETRY / DEFAULT_UPDATE_INTERVAL) + 1, failing=None)
        vacuum.home.lan.roborock_map_name = ROBOROCK_MAP_NAME
        vacuum.home.map_version += 1
        await vacuum.cycles(freezer, CYCLES_PER_MINUTE, failing=None)

    assert _not_uploaded_issue(hass, entry_id) is None
    assert _download_issue(hass, entry_id) is None


async def test_force_presses_alone_raise_no_not_uploaded_repair(
    hass: HomeAssistant, setup_vacuum, freezer: FrozenDateTimeFactory
) -> None:
    """With "Update map" off, a vacuum without a map is asked once at start; then only "Force map
    update" asks. A docked vacuum answers each press with "retry". The answer from the start hours ago
    and a few presses within a minute are no 30 minutes of a stuck upload, and each press says so mildly."""
    _enable_switch(hass)
    mock_restore_cache(hass, [State(SWITCH, "off")])
    vacuum = setup_vacuum(ROBOROCK)
    vacuum.home.lan.roborock_map_name = "retry"
    await vacuum.setup()
    await vacuum.cycles(freezer, 5 * HOUR_CYCLES, failing=None)

    for _ in range(6):
        err = await _force_update_failure(hass, vacuum)
        assert err.translation_key == "map_not_uploaded"
        await vacuum.cycles(freezer, 1, failing=None)

    assert _not_uploaded_issue(hass, vacuum.entry.entry_id) is None


async def _refused_while_docked(vacuum: AsyncVacuum, freezer: FrozenDateTimeFactory) -> None:
    await vacuum.setup()
    await _settle_docked(vacuum, freezer)
    freezer.tick(datetime.timedelta(hours=1))
    coordinator = vacuum.entry.runtime_data.coordinator
    with patch.object(coordinator.connector, "_update", side_effect=CloudRefusedException(426)):
        await vacuum.cycles(freezer, failing=True)
    assert coordinator.last_exception.translation_key == "cloud_refused"


async def test_lan_loss_after_refusal_warns_until_the_first_idle_retry(
    hass: HomeAssistant, setup_vacuum, freezer: FrozenDateTimeFactory
) -> None:
    vacuum = setup_vacuum(ROBOROCK)
    await _refused_while_docked(vacuum, freezer)
    coordinator = vacuum.entry.runtime_data.coordinator
    entry_id = vacuum.entry.entry_id
    lan = vacuum.home.lan
    lan.reachable = False
    before = len(lan.calls)
    asks = _map_name_asks(vacuum)
    await vacuum.cycles(freezer, LAN_UNREACHABLE_UPDATES - 1, failing=True)
    assert _lan_issue(hass, entry_id) is None
    await vacuum.cycles(freezer, failing=True)
    assert sum(call.command == "get_status" for call in lan.calls[before:]) == LAN_UNREACHABLE_UPDATES
    issue = _lan_issue(hass, entry_id)
    assert issue is not None and issue.severity is ir.IssueSeverity.WARNING

    await vacuum.cycles(freezer, 3 * HOUR_CYCLES - LAN_UNREACHABLE_UPDATES, failing=True)
    assert _lan_issue(hass, entry_id) is not None
    assert coordinator.last_exception.translation_key == "cloud_refused"
    assert hass.states.get(IMAGE).state == "unavailable"
    assert _map_name_asks(vacuum) == asks

    lan.reachable = True
    lan.roborock_map_name = "retry"
    await vacuum.cycles(freezer)
    assert _map_name_asks(vacuum) == asks + 1
    assert _lan_issue(hass, entry_id) is None
    assert hass.states.get(IMAGE).state != "unavailable"


async def test_only_fresh_skipped_lan_checks_during_refusal_change_the_warning(
    hass: HomeAssistant, setup_vacuum, freezer: FrozenDateTimeFactory
) -> None:
    vacuum = setup_vacuum(ROBOROCK)
    await _refused_while_docked(vacuum, freezer)
    coordinator = vacuum.entry.runtime_data.coordinator
    entry_id = vacuum.entry.entry_id
    lan = vacuum.home.lan
    lan.reachable = False
    await vacuum.cycles(freezer, LAN_UNREACHABLE_UPDATES - 1, failing=True)

    # A real download failure leaves the LAN counter alone, even though the status poll succeeded.
    lan.reachable = True
    with patch.object(coordinator.connector, "_update", side_effect=CloudRefusedException(426)) as attempt:
        await vacuum.cycles(freezer, failing=True)
        attempt.assert_awaited_once()
    with patch.object(coordinator.connector._vacuum, "should_update_map", return_value=False):
        await vacuum.cycles(freezer, failing=True)
    assert _lan_issue(hass, entry_id) is None

    lan.reachable = False
    await vacuum.cycles(freezer, failing=True)
    assert _lan_issue(hass, entry_id) is not None
    lan.reachable = True
    await vacuum.cycles(freezer, failing=True)
    assert _lan_issue(hass, entry_id) is None
    assert coordinator.last_exception.translation_key == "cloud_refused"
    assert hass.states.get(IMAGE).state == "unavailable"


async def test_transient_lan_loss_does_not_accumulate_across_replies(
    hass: HomeAssistant, setup_vacuum, freezer: FrozenDateTimeFactory
) -> None:
    vacuum = setup_vacuum(ROBOROCK)
    await _refused_while_docked(vacuum, freezer)
    lan = vacuum.home.lan
    lan.reachable = False
    await vacuum.cycles(freezer, 2, failing=True)
    lan.reachable = True
    await vacuum.cycles(freezer, failing=True)
    lan.reachable = False
    await vacuum.cycles(freezer, LAN_UNREACHABLE_UPDATES - 1, failing=True)
    assert _lan_issue(hass, vacuum.entry.entry_id) is None
    await vacuum.cycles(freezer, failing=True)
    assert _lan_issue(hass, vacuum.entry.entry_id) is not None


async def test_docked_retry_restores_current_map_after_refusal(
    hass: HomeAssistant, setup_vacuum, freezer: FrozenDateTimeFactory
) -> None:
    vacuum = setup_vacuum(ROBOROCK)
    await _refused_while_docked(vacuum, freezer)
    before = vacuum.home.downloads
    asks = _map_name_asks(vacuum)
    vacuum.home.lan.roborock_map_name = "retry"
    await vacuum.cycles(freezer, CYCLES_PER_MINUTE - 1, failing=True)
    assert hass.states.get(IMAGE).state == "unavailable"
    await vacuum.cycles(freezer, 2)
    assert _map_name_asks(vacuum) == asks + 1
    assert vacuum.home.downloads == before
    assert hass.states.get(IMAGE).state != "unavailable"


@pytest.mark.parametrize("offline_at_deadline", [False, True], ids=["online", "offline"])
async def test_login_retry_restores_current_map_when_nothing_was_uploaded(
    hass: HomeAssistant, setup_vacuum, freezer: FrozenDateTimeFactory, offline_at_deadline: bool
) -> None:
    freezer.move_to(dt_util.utcnow().replace(microsecond=0) + datetime.timedelta(seconds=1))
    vacuum = setup_vacuum(ROBOROCK)
    await vacuum.setup()
    await _settle_docked(vacuum, freezer)
    shown = hass.states.get(IMAGE).state
    before = vacuum.home.downloads
    coordinator = vacuum.entry.runtime_data.coordinator
    cloud = vacuum.home.cloud
    cloud.pass_token_login(accepted=False)
    cloud.on("POST", SERVICE_LOGIN_AUTH2, lambda _: FakeResponse(status=426, body=""))
    freezer.tick(datetime.timedelta(hours=1))
    with patch.object(coordinator.connector._cloud.client, "has_service_token", return_value=False):
        await vacuum.cycles(freezer, failing=True)
        assert coordinator.last_exception.translation_key == "cloud_refused"
        await vacuum.cycles(freezer, CYCLES_PER_MINUTE, failing=True)
        assert coordinator.last_exception.retry_after == 14 * 60
        assert cloud.password_login_count() == 1
        assert hass.states.get(IMAGE).state == "unavailable"

    if not offline_at_deadline:
        await vacuum.cycles(freezer, failing=True)
        assert coordinator.last_exception.retry_after == 14 * 60 - DEFAULT_UPDATE_INTERVAL.total_seconds()

    cloud.password_login()
    cloud.sts_issuing("new-session")
    lan = vacuum.home.lan
    lan.roborock_map_name = "retry"

    async def advance(delta: datetime.timedelta) -> None:
        freezer.tick(delta)
        async_fire_time_changed(hass)
        await hass.async_block_till_done(wait_background_tasks=True)

    with lan_vacuum(lan), patch.object(
        coordinator.connector._cloud.client, "has_service_token", side_effect=lambda: cloud.password_login_count() == 2
    ):
        start = len(lan.calls)
        await advance(datetime.timedelta(seconds=coordinator.last_exception.retry_after - 1))
        assert len(lan.calls) == start
        assert cloud.password_login_count() == 1
        lan.reachable = not offline_at_deadline
        await advance(datetime.timedelta(seconds=1))
        if offline_at_deadline:
            for missed in range(1, LAN_UNREACHABLE_UPDATES + 1):
                if missed > 1:
                    await advance(DEFAULT_UPDATE_INTERVAL)
                assert sum(call.command == "get_status" for call in lan.calls[start:]) == missed
                assert coordinator.last_exception.translation_key == "cloud_refused"
                assert hass.states.get(IMAGE).state == "unavailable"
                assert cloud.password_login_count() == 1
                assert (_lan_issue(hass, vacuum.entry.entry_id) is not None) == (missed == LAN_UNREACHABLE_UPDATES)
            lan.reachable = True
            await advance(DEFAULT_UPDATE_INTERVAL)
    assert _lan_issue(hass, vacuum.entry.entry_id) is None
    assert cloud.password_login_count() == 2
    assert vacuum.home.downloads == before
    assert hass.states.get(IMAGE).state == shown
    await vacuum.cycles(freezer)


@pytest.mark.parametrize("model", ["dreame.vacuum.p2008", "viomi.vacuum.x1"])
async def test_latest_failure_until_download(
    hass: HomeAssistant, setup_vacuum, freezer: FrozenDateTimeFactory, model: str
) -> None:
    vacuum = setup_vacuum(next(v for v in VENDORS if v.model == model))
    await _refused_while_docked(vacuum, freezer)
    coordinator = vacuum.entry.runtime_data.coordinator
    await vacuum.cycles(freezer, CYCLES_PER_MINUTE - 1, failing=True)
    with patch.object(coordinator.connector, "_update", side_effect=RuntimeError("bug")):
        await vacuum.cycles(freezer, 2, failing=True)
    assert coordinator.last_exception.translation_key == "unexpected_error"
    before = vacuum.home.downloads
    vacuum.home.start_cleaning()
    if model in NO_STATE:
        freezer.tick(datetime.timedelta(minutes=1))
    await vacuum.cycles(freezer, 2)
    assert vacuum.home.downloads > before


@pytest.mark.parametrize("cleaning", [False, True], ids=["docked", "cleaning"])
async def test_repeated_unexpected_error_logs_one_traceback_per_attempt(
    hass: HomeAssistant, setup_vacuum, freezer: FrozenDateTimeFactory, caplog: pytest.LogCaptureFixture,
    cleaning: bool,
) -> None:
    """Skipped updates repeat a saved failure; only a new attempt is news for the log."""
    vacuum = setup_vacuum(VENDORS[0])
    await vacuum.setup()
    await vacuum.cycles(freezer, 6)
    coordinator = vacuum.entry.runtime_data.coordinator
    freezer.tick(datetime.timedelta(hours=1))
    if cleaning:
        vacuum.home.start_cleaning()
    caplog.clear()

    with patch.object(coordinator.connector, "_update", AsyncMock(side_effect=RuntimeError("bug"))) as download:
        await vacuum.cycles(freezer, 8 * CYCLES_PER_MINUTE + 1, failing=True)
        assert 1 < download.await_count < 8 * CYCLES_PER_MINUTE, "some updates repeated a saved failure"
        with pytest.raises(HomeAssistantError):
            await coordinator.force_update_data()

    loud = integration_records(caplog, logging.WARNING)
    tracebacks = [r for r in loud if r.getMessage() == "Unexpected error while updating the map"]
    assert len(tracebacks) == download.await_count
    assert all(r.exc_info for r in tracebacks)
    others = [r.getMessage() for r in loud if r not in tracebacks and not r.name.endswith(".repairs")]
    assert len(others) == len(set(others)), others


@pytest.mark.parametrize(
    ("error", "key"),
    [
        (CloudRefusedException(426), "cloud_refused"),
        (RetryLaterException(60.0, "failed_login"), "login_retry_later"),
        (RuntimeError("bug"), "unexpected_error"),
    ],
    ids=["refused", "login waiting", "unexpected"],
)
async def test_docked_vacuum_keeps_showing_a_failure_no_map_status_tells(
    hass: HomeAssistant, setup_vacuum, freezer: FrozenDateTimeFactory, error: Exception, key: str
) -> None:
    """The next update skipped the download, so the entities came back "OK" until the hourly check."""
    vacuum = setup_vacuum(VENDORS[0])
    await vacuum.setup()
    await vacuum.cycles(freezer, 6)
    coordinator = vacuum.entry.runtime_data.coordinator
    freezer.tick(datetime.timedelta(hours=1))

    with patch.object(coordinator.connector, "_update", AsyncMock(side_effect=error)) as download:
        attempts = []
        for cycle in range(8 * CYCLES_PER_MINUTE + 1):
            before = download.await_count
            await vacuum.cycles(freezer, failing=True)
            assert coordinator.last_exception.translation_key == key
            if download.await_count > before:
                attempts.append(cycle)
    minutes = range(9) if isinstance(error, RetryLaterException) else (0, 1, 2, 3, 8)
    assert attempts == [minute * CYCLES_PER_MINUTE for minute in minutes]

    before = vacuum.home.downloads
    freezer.tick(FAILURE_BACKOFF[-1])
    await vacuum.cycles(freezer, 2)
    assert vacuum.home.downloads == before + 1
    assert coordinator.data.status.name == "OK"
