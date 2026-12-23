"""Commands sent to the vacuum through the cloud go to the entry's region, like every other request.

The region repair changes the entry only; the stored session keeps the region it was made with.
"""

from __future__ import annotations

import dataclasses
import datetime
from unittest.mock import AsyncMock, patch

import pytest
from homeassistant.core import HomeAssistant
from vacuum_map_parser_dreame.map_data_parser import DreameMapDataParser

from custom_components.better_xiaomi_cloud_map_extractor.connector.cloud_session import CloudSession, StoredSessionOnly
from custom_components.better_xiaomi_cloud_map_extractor.connector.xiaomi_cloud.client import XiaomiCloudClient

from .cloud import SessionSaver, map_configuration, stored_session
from .dreame_map import build_frame, encrypted_map
from .fake_xiaomi import FakeXiaomiCloud, api_host
from .vacuum_home import DEVICE_ID, USER_ID, VENDORS, Vendor

RPC = f"/v2/home/rpc/{DEVICE_ID}"
MAP_KEY = "made-up-map-key"
# The encrypted Dreame models ask the vacuum for the map's name and key.
DREAME = Vendor(
    "dreame.vacuum.r2209", "DREAME", {}, {},
    lambda version: encrypted_map(build_frame(map_id=version), MAP_KEY, DreameMapDataParser.IVs["dreame.vacuum.r2209"]),
)
COMMANDED = [DREAME, *(v for v in VENDORS if v.model in ("ijai.vacuum.v3", "xiaomi.vacuum.ov81gl"))]


def _session(server: str | None, *, valid_for: datetime.timedelta = datetime.timedelta(days=20)):
    return dataclasses.replace(stored_session(expires_in=valid_for), server=server)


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
