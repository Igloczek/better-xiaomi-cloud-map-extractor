"""Requests and commands for the vacuum go to the entry's region, or to the one it was found in.

The region repair changes the entry only; the stored session keeps the region it was made with. An
entry without a region (a YAML import without `country`) takes the vacuum's own from its lookup (#206).
"""

from __future__ import annotations

import dataclasses
import datetime
from unittest.mock import AsyncMock, patch

import pytest
from freezegun.api import FrozenDateTimeFactory
from homeassistant.core import HomeAssistant
from vacuum_map_parser_dreame.map_data_parser import DreameMapDataParser

from custom_components.better_xiaomi_cloud_map_extractor.connector.cloud_session import CloudSession, StoredSessionOnly
from custom_components.better_xiaomi_cloud_map_extractor.connector.model import (
    XiaomiCloudMapExtractorConnectorStatus as Status,
)
from custom_components.better_xiaomi_cloud_map_extractor.connector.xiaomi_cloud.client import XiaomiCloudClient
from custom_components.better_xiaomi_cloud_map_extractor.connector.xiaomi_cloud.const import AVAILABLE_SERVERS
from custom_components.better_xiaomi_cloud_map_extractor.const import CONF_SERVER, DOMAIN

from .cloud import (
    SessionSaver, list_vacuum_in, map_configuration, other_regions_empty, pass_token_renewals, stored_session,
)
from .const import MAC
from .dreame_map import build_frame, encrypted_map
from .fake_xiaomi import FakeResponse, FakeXiaomiCloud, api_host, connection_timeout, rc4_request_value
from .harness import MockConfigEntry
from .vacuum_home import DEVICE_ID, USER_ID, VENDORS, Vendor

RPC = f"/v2/home/rpc/{DEVICE_ID}"
LOOKUP = ("/v2/homeroom/gethome", "/v2/home/home_device_list")
VACUUM_REQUESTS = (
    RPC, "/v2/home/get_interim_file_url", "/v2/home/get_interim_file_url_pro", "/home/getmapfileurl",
    "/v2/miotspec/action", "/user/get_user_device_data",
)
MAP_KEY = "made-up-map-key"
# The encrypted Dreame models ask the vacuum for the map's name and key.
DREAME = Vendor(
    "dreame.vacuum.r2209", "DREAME", {}, {},
    lambda version: encrypted_map(build_frame(map_id=version), MAP_KEY, DreameMapDataParser.IVs["dreame.vacuum.r2209"]),
)
COMMANDED = [DREAME, *(v for v in VENDORS if v.model in ("ijai.vacuum.v3", "xiaomi.vacuum.ov81gl"))]


def _session(server: str | None, *, valid_for: datetime.timedelta = datetime.timedelta(days=20)):
    return dataclasses.replace(stored_session(expires_in=valid_for), server=server)


def _without_region(entry: MockConfigEntry) -> MockConfigEntry:
    return MockConfigEntry(
        domain=DOMAIN, unique_id=MAC, title="Living room vacuum", options=entry.options,
        data={**entry.data, CONF_SERVER: None},
    )


@pytest.mark.parametrize("vendor", COMMANDED, ids=str)
async def test_a_command_goes_to_the_entrys_region_after_the_region_repair(
    hass: HomeAssistant, setup_vacuum, vendor: Vendor
) -> None:
    vacuum = setup_vacuum(vendor)
    vacuum.home.lan.reachable = False  # Ijai and Xiaomi then ask through the cloud
    cloud = vacuum.home.cloud
    if vendor is DREAME:
        name = f"{USER_ID}/{DEVICE_ID}/0,{MAP_KEY}"
        cloud.encrypted_api(RPC, {"result": {"out": [{"piid": 1, "value": ""}, {"piid": 3, "value": name}]}})
    cloud.encrypted_api(RPC, {"code": -1}, server="cn")

    with patch(
        "custom_components.better_xiaomi_cloud_map_extractor.restore_connector_config",
        AsyncMock(side_effect=lambda *_: _session("cn")),
    ):
        await vacuum.setup()  # the entry says "de"

    assert cloud.calls(f"{api_host('de')}{RPC}")
    assert not cloud.calls(f"{api_host('cn')}{RPC}")


@pytest.mark.parametrize("login", ["cn", None, "de"], ids=["other region", "no region", "same region"])
@pytest.mark.parametrize("vendor", [DREAME, *VENDORS], ids=str)
async def test_an_entry_without_a_region_uses_the_one_its_vacuum_is_found_in(
    hass: HomeAssistant, setup_vacuum, vendor: Vendor, login: str | None
) -> None:
    vacuum = setup_vacuum(vendor)
    vacuum.entry = _without_region(vacuum.entry)
    cloud = vacuum.home.cloud
    if vendor.api != "ROBOROCK":  # a Roborock names its map only on the LAN
        vacuum.home.lan.reachable = False
    if vendor is DREAME:
        name = f"{USER_ID}/{DEVICE_ID}/0,{MAP_KEY}"
        cloud.encrypted_api(RPC, {"result": {"out": [{"piid": 1, "value": ""}, {"piid": 3, "value": name}]}})
    for server in AVAILABLE_SERVERS:
        if server != "de":  # the vacuum is only in "de"; nothing else there knows it
            cloud.encrypted_api("/v2/homeroom/gethome", {"result": {"homelist": []}}, server=server)
            for endpoint in VACUUM_REQUESTS:
                cloud.encrypted_api(endpoint, {"code": -1}, server=server)

    with patch(
        "custom_components.better_xiaomi_cloud_map_extractor.restore_connector_config",
        AsyncMock(side_effect=lambda *_: _session(login)),
    ):
        await vacuum.setup()

    assert vacuum.entry.runtime_data.coordinator.data.status is Status.OK
    asked = {
        request.endpoint for request in cloud.requests
        if "api.io.mi.com" in request.endpoint and not request.endpoint.endswith(LOOKUP)
    }
    assert asked and all(url.startswith(api_host("de")) for url in asked), asked


@pytest.mark.parametrize("auto_update", [True, False], ids=["automatic", "force press"])
@pytest.mark.parametrize("listed_offline", [True, None], ids=["offline", "Xiaomi does not say"])
async def test_a_stale_copy_is_left_once_the_vacuums_region_answers_again(
    hass: HomeAssistant, setup_vacuum, freezer: FrozenDateTimeFactory, listed_offline: bool | None, auto_update: bool
) -> None:
    """One region that fails during the lookup used to leave only its stale copy in another one, for good."""
    vacuum = setup_vacuum(next(v for v in VENDORS if v.model == "viomi.vacuum.v8"))
    vacuum.entry = _without_region(vacuum.entry)
    cloud = vacuum.home.cloud
    other_regions_empty(cloud)
    listing = {"did": DEVICE_ID, "model": vacuum.home.vendor.model}
    without = () if listed_offline else ("isOnline",)
    list_vacuum_in(cloud, "cn", isOnline=False, without=without, **listing)
    for endpoint in VACUUM_REQUESTS:
        cloud.encrypted_api(endpoint, {"code": -1}, server="cn")
    cloud.on("POST", f"{api_host('de')}/v2/homeroom/gethome", lambda _request: FakeResponse(status=502))
    await vacuum.setup()
    assert vacuum.entry.runtime_data.coordinator.data.status is Status.FAILED_MAP_DOWNLOAD

    list_vacuum_in(cloud, "de", **listing)
    connector = vacuum.entry.runtime_data.coordinator.connector
    connector.set_auto_updating(auto_update)
    if auto_update:
        await vacuum.cycles(freezer, 10, failing=None)
    else:
        connector.force_refresh()
        await vacuum.cycles(freezer, failing=None)

    assert vacuum.entry.runtime_data.coordinator.data.status is Status.OK
    stage = connector.health.as_dict()["stages"]["device_lookup"]
    assert (stage["status"], stage["detail"]["server"]) == ("ok", "de")
    lookups = len(cloud.calls(f"{api_host('de')}/v2/homeroom/gethome"))
    await vacuum.cycles(freezer, 60)
    assert len(cloud.calls(f"{api_host('de')}/v2/homeroom/gethome")) == lookups


async def test_an_offline_vacuum_loads_while_another_region_is_down(hass: HomeAssistant, setup_vacuum) -> None:
    """A region the user's network blocks never answers (#700)."""
    vacuum = setup_vacuum(next(v for v in VENDORS if v.model == "viomi.vacuum.v8"))
    vacuum.entry = _without_region(vacuum.entry)
    cloud = vacuum.home.cloud
    other_regions_empty(cloud)
    list_vacuum_in(cloud, "de", isOnline=False, did=DEVICE_ID, model=vacuum.home.vendor.model)
    cloud.on("POST", f"{api_host('ru')}/v2/homeroom/gethome", connection_timeout)

    await vacuum.setup()

    assert vacuum.entry.runtime_data.coordinator.data.status is Status.OK


async def test_a_vacuum_that_is_off_is_not_looked_up_at_every_update(
    hass: HomeAssistant, setup_vacuum, freezer: FrozenDateTimeFactory
) -> None:
    """A Roborock off the LAN fails every update without a backoff: the LAN repair counts them."""
    vacuum = setup_vacuum(next(v for v in VENDORS if v.api == "ROBOROCK"))
    vacuum.entry = _without_region(vacuum.entry)
    cloud = vacuum.home.cloud
    other_regions_empty(cloud)
    list_vacuum_in(cloud, "de", isOnline=False, did=DEVICE_ID, model=vacuum.home.vendor.model)
    vacuum.home.lan.reachable = False
    await vacuum.setup()
    lookup = f"{api_host('de')}/v2/homeroom/gethome"
    before = len(cloud.calls(lookup))

    await vacuum.cycles(freezer, 180, failing=None)  # half an hour

    assert 5 <= len(cloud.calls(lookup)) - before <= 7


@pytest.mark.parametrize("cn_lists", ["another device", "a stale copy"])
async def test_an_outage_of_the_vacuums_region_keeps_its_map(
    hass: HomeAssistant, setup_vacuum, freezer: FrozenDateTimeFactory, cn_lists: str
) -> None:
    """The lookup after a failed download answers without the region that is down: nothing to act on."""
    vacuum = setup_vacuum(next(v for v in VENDORS if v.model == "viomi.vacuum.v8"))
    vacuum.entry = _without_region(vacuum.entry)
    cloud = vacuum.home.cloud
    other_regions_empty(cloud)
    listing = {"did": DEVICE_ID, "model": vacuum.home.vendor.model, "isOnline": False}
    list_vacuum_in(cloud, "de", **listing)
    await vacuum.setup()
    down = {endpoint: cloud.routes[("POST", f"{api_host('de')}{endpoint}")] for endpoint in (*LOOKUP, *VACUUM_REQUESTS[:4])}
    for endpoint in down:
        cloud.on("POST", f"{api_host('de')}{endpoint}", lambda _request: FakeResponse(status=502))
    list_vacuum_in(cloud, "cn", **(listing if cn_lists == "a stale copy" else {"did": "1"}))
    vacuum.home.start_cleaning()

    await vacuum.cycles(freezer, 40)
    coordinator = vacuum.entry.runtime_data.coordinator
    assert coordinator.data.status is Status.CLOUD_UNAVAILABLE and coordinator.data.map_data is not None

    for endpoint, handler in down.items():
        cloud.on("POST", f"{api_host('de')}{endpoint}", handler)
    await vacuum.cycles(freezer, 40)
    assert coordinator.data.status is Status.OK


async def test_the_lookup_after_a_failure_keeps_what_the_vacuum_was_told(
    hass: HomeAssistant, setup_vacuum, freezer: FrozenDateTimeFactory
) -> None:
    """An encrypted Dreame answers first without a map name, with a stamp the next request must send back."""
    vacuum = setup_vacuum(DREAME)  # its listing does not say whether it is online
    vacuum.entry = _without_region(vacuum.entry)
    cloud = vacuum.home.cloud
    other_regions_empty(cloud)
    stamp = 1700000000

    def answer(request: dict) -> dict:
        if str(stamp) not in str(request):
            return {"result": {"out": [{"piid": 1, "value": ""}, {"piid": 3, "value": ""}, {"piid": 5, "value": stamp}]}}
        name = f"{USER_ID}/{DEVICE_ID}/0,{MAP_KEY}"
        return {"result": {"out": [{"piid": 1, "value": ""}, {"piid": 3, "value": name}]}}

    cloud.encrypted_rpc(RPC, answer)
    await vacuum.setup()

    await vacuum.cycles(freezer, 10, failing=None)

    assert vacuum.entry.runtime_data.coordinator.data.status is Status.OK


async def _failing_with_an_offline_listing(setup_vacuum, model: str):
    """A vacuum without a stored region, found offline in "de", whose map can't be downloaded."""
    vacuum = setup_vacuum(next(v for v in VENDORS if v.model == model))
    vacuum.entry = _without_region(vacuum.entry)
    cloud = vacuum.home.cloud
    other_regions_empty(cloud)
    listing = {"did": DEVICE_ID, "model": model}
    list_vacuum_in(cloud, "de", isOnline=False, **listing)
    map_urls = {url: cloud.routes[("POST", url)] for url in (f"{api_host('de')}{path}" for path in VACUUM_REQUESTS[1:4])}
    for path in VACUUM_REQUESTS[1:4]:
        cloud.encrypted_api(path, {"code": -1})
    await vacuum.setup()
    return vacuum, listing, map_urls


def _lookup_stage(vacuum) -> tuple[str, str]:
    stage = vacuum.entry.runtime_data.coordinator.connector.health.as_dict()["stages"]["device_lookup"]
    return stage["status"], stage["reason"]


@pytest.mark.parametrize("online", [True, False], ids=["online", "still offline"])
async def test_diagnostics_forget_a_failed_lookup_once_one_answers(
    hass: HomeAssistant, setup_vacuum, freezer: FrozenDateTimeFactory, online: bool
) -> None:
    vacuum, listing, _ = await _failing_with_an_offline_listing(setup_vacuum, "viomi.vacuum.v8")
    cloud = vacuum.home.cloud
    for server in AVAILABLE_SERVERS:
        cloud.on("POST", f"{api_host(server)}/v2/homeroom/gethome", lambda _request: FakeResponse(status=502))
    await vacuum.cycles(freezer, 40, failing=None)
    assert _lookup_stage(vacuum) == ("degraded", "cloud_unavailable")

    other_regions_empty(cloud)
    list_vacuum_in(cloud, "de", isOnline=online, **listing)
    await vacuum.cycles(freezer, 60, failing=None)

    assert _lookup_stage(vacuum) == ("ok", "ok")


@pytest.mark.parametrize("elsewhere", ["not listed", "offline copy"])
async def test_diagnostics_do_not_call_the_vacuum_missing_when_its_region_is_down(
    hass: HomeAssistant, setup_vacuum, freezer: FrozenDateTimeFactory, elsewhere: str
) -> None:
    vacuum, listing, _ = await _failing_with_an_offline_listing(setup_vacuum, "viomi.vacuum.v8")
    cloud = vacuum.home.cloud
    cloud.on("POST", f"{api_host('de')}/v2/homeroom/gethome", lambda _request: FakeResponse(status=502))
    list_vacuum_in(cloud, "cn", isOnline=False, **{**listing, **({"did": "1"} if elsewhere == "not listed" else {})})

    await vacuum.cycles(freezer, 60, failing=None)

    assert _lookup_stage(vacuum) == ("degraded", "not_found_online")


async def test_a_session_that_expired_before_the_second_lookup_is_renewed_once(
    hass: HomeAssistant, setup_vacuum, freezer: FrozenDateTimeFactory
) -> None:
    """The lookup leaves it to the map request, and diagnostics forget it once the map works again."""
    vacuum, _, map_urls = await _failing_with_an_offline_listing(setup_vacuum, "viomi.vacuum.v8")
    cloud = vacuum.home.cloud
    cloud.pass_token_login()
    cloud.sts_issuing("renewed-service-token")
    cloud.valid_service_tokens.clear()
    for url, handler in map_urls.items():
        cloud.on("POST", url, handler)

    await vacuum.cycles(freezer, 60, failing=None)

    coordinator = vacuum.entry.runtime_data.coordinator
    events = coordinator.connector.health.as_dict()["recent_events"]
    assert ("device_lookup", "session_expired") in {(event["stage"], event["reason"]) for event in events}
    assert pass_token_renewals(cloud) == 1
    assert coordinator.data.status is Status.OK
    assert _lookup_stage(vacuum) == ("ok", "ok")


async def test_another_region_that_rejects_the_session_starts_no_login(
    hass: HomeAssistant, setup_vacuum, freezer: FrozenDateTimeFactory
) -> None:
    """The vacuum's own region is down and one other region answers 403: the session is fine."""
    vacuum, _, _ = await _failing_with_an_offline_listing(setup_vacuum, "viomi.vacuum.v8")
    cloud = vacuum.home.cloud
    cloud.pass_token_login()
    cloud.sts_issuing("renewed-service-token")
    cloud.on("POST", f"{api_host('de')}/v2/homeroom/gethome", lambda _request: FakeResponse(status=502))
    cloud.on("POST", f"{api_host('ru')}/v2/homeroom/gethome", lambda _request: FakeResponse(status=403))

    await vacuum.cycles(freezer, 60, failing=None)

    assert _lookup_stage(vacuum)[0] == "degraded"
    assert pass_token_renewals(cloud) == cloud.password_login_count() == 0


async def test_a_refused_second_lookup_starts_no_login(
    hass: HomeAssistant, setup_vacuum, freezer: FrozenDateTimeFactory
) -> None:
    """Only the lookup is refused: the map requests still work, so a new session has nothing to fix."""
    vacuum, _, _ = await _failing_with_an_offline_listing(setup_vacuum, "viomi.vacuum.v8")
    cloud = vacuum.home.cloud
    for server in AVAILABLE_SERVERS:
        cloud.refuse(f"{api_host(server)}/v2/homeroom/gethome")

    await vacuum.cycles(freezer, 60, failing=None)

    assert _lookup_stage(vacuum) == ("degraded", "session_refused")
    assert pass_token_renewals(cloud) == cloud.password_login_count() == 0


async def test_a_vacuum_listed_under_another_owner_is_asked_for_by_that_owner(
    hass: HomeAssistant, setup_vacuum, freezer: FrozenDateTimeFactory
) -> None:
    """The map's name holds the owner's id: moving the vacuum to another home changes it."""
    vacuum, listing, map_urls = await _failing_with_an_offline_listing(setup_vacuum, "viomi.vacuum.v8")
    cloud = vacuum.home.cloud
    owner = int(USER_ID) + 1
    list_vacuum_in(cloud, "de", **listing)
    cloud.encrypted_api("/v2/homeroom/gethome", {"result": {"homelist": [{"id": "1", "uid": owner}]}})
    for url, handler in map_urls.items():
        cloud.on("POST", url, handler)
    asked = len(cloud.requests)

    await vacuum.cycles(freezer, 60, failing=None)

    names = [rc4_request_value(r, "data") for r in cloud.requests[asked:] if r.endpoint in map_urls]
    assert names and f"{owner}/{DEVICE_ID}/" in names[-1]


async def _connected(
    cloud: FakeXiaomiCloud, stored: str | None, entry: str | None, *, expired: bool = False
) -> tuple[XiaomiCloudClient, SessionSaver]:
    session = _session(stored)
    if not expired:
        cloud.valid_service_tokens.add("stored-service-token")
    else:
        session = dataclasses.replace(session, service_token=None)
    saver = SessionSaver()
    config = dataclasses.replace(map_configuration(), server=entry)
    return await CloudSession(cloud.session_creator, config, session, saver).connect(), saver


@pytest.mark.parametrize(
    ("stored", "entry", "used"),
    [("de", "de", "de"), ("cn", "de", "de"), ("de", "cn", "cn"), (None, "de", "de"), ("cn", None, "cn")],
)
async def test_the_entrys_region_wins_unless_it_has_none(stored: str | None, entry: str | None, used: str) -> None:
    client, _ = await _connected(FakeXiaomiCloud(), stored, entry)
    assert client.get_api_url() == api_host(used)


@pytest.mark.parametrize("pass_token", [True, False], ids=["renewal", "password login"])
async def test_a_new_session_is_stored_with_the_entrys_region(pass_token: bool) -> None:
    cloud = FakeXiaomiCloud()
    cloud.pass_token_login(accepted=pass_token)
    cloud.password_login()
    cloud.sts_issuing("new-service-token")

    client, saver = await _connected(cloud, "cn", "de", expired=True)

    assert cloud.password_login_count() == (0 if pass_token else 1)
    assert client.get_api_url() == api_host("de")
    assert [(config.server, config.service_token) for config in saver.saved] == [("de", "new-service-token")]


async def test_repairs_leave_the_stored_sessions_region_alone() -> None:
    cloud = FakeXiaomiCloud()
    cloud.valid_service_tokens.add("stored-service-token")
    session = _session("cn")
    client = await CloudSession(cloud.session_creator, StoredSessionOnly(session.server), session).connect()
    assert client.server == "cn"
