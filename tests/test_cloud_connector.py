"""Xiaomi cloud connector: device discovery."""

from __future__ import annotations

import datetime
import json
from unittest.mock import AsyncMock, MagicMock

from custom_components.better_xiaomi_cloud_map_extractor.connector.xiaomi_cloud.connector import (
    ApiReply,
    XiaomiCloudConnector,
)

from .cloud import DEVICE_ID, VACUUM_LISTING, stored_session
from .fake_xiaomi import USER_ID, FakeXiaomiCloud, Request, rc4_request_value

# The account that shares a home with the logged-in one (Xiaomi Home "Share home"); made up.
SHARING_UID = 1987654321


async def test_device_row_without_a_model_or_name_does_not_break_the_list() -> None:
    """Xiaomi lists every device of the account, not only vacuums; one odd row must not end discovery."""
    connector = XiaomiCloudConnector(MagicMock())
    connector._api.call = AsyncMock(return_value=ApiReply({"result": {"device_info": [
        {"did": "1", "name": "Plug"},
        {"did": "2", "model": "viomi.vacuum.v8"},
        {"name": "No id"},
        {"did": "3", "name": "Vacuum", "model": "viomi.vacuum.v8"},
    ]}}))

    devices = await connector._devices._get_devices_from_home("de", 1, 2)

    assert [(d.device_id, d.name, d.model) for d in devices] == [
        ("1", "Plug", ""), ("2", "2", "viomi.vacuum.v8"), ("3", "Vacuum", "viomi.vacuum.v8"),
    ]


def _account_with_homes(
    own: list[dict], shared: list[dict], devices: dict[tuple[int, int], list[dict]]
) -> FakeXiaomiCloud:
    """The `de` region of an account with its own homes and the homes others share with it.

    `home_device_list` answers by (home_id, home_owner): Xiaomi lists a shared home's devices only when
    asked with the uid of the account that owns it.
    """
    cloud = FakeXiaomiCloud()
    cloud.encrypted_api("/v2/homeroom/gethome", {"result": {"homelist": own, "share_home_list": shared}})

    def device_list(request: Request) -> dict:
        asked = json.loads(rc4_request_value(request, "data"))
        return {"result": {"device_info": devices.get((asked["home_id"], asked["home_owner"]), [])}}

    cloud.encrypted_api("/v2/home/home_device_list", device_list)
    return cloud


async def _connector(cloud: FakeXiaomiCloud) -> XiaomiCloudConnector:
    session = stored_session(expires_in=datetime.timedelta(days=20))
    cloud.valid_service_tokens.add(session.service_token)
    return await XiaomiCloudConnector.from_config(session, cloud.session_creator)


async def test_vacuum_in_a_home_shared_by_another_account_is_found_under_its_owner() -> None:
    """The owner's uid is what the shared home's device list needs, and what vendors that key the map
    by account (Ijai) read from the listing."""
    cloud = _account_with_homes(
        own=[{"id": "1", "uid": int(USER_ID)}],
        shared=[{"id": "2", "uid": SHARING_UID}],
        devices={(2, SHARING_UID): [VACUUM_LISTING]},
    )

    [device] = await (await _connector(cloud)).get_devices("de")

    assert (device.device_id, device.home_id, device.user_id) == (DEVICE_ID, 2, SHARING_UID)


async def test_own_and_shared_homes_are_both_listed() -> None:
    other = {**VACUUM_LISTING, "did": "987", "name": "Upstairs", "mac": "11:22:33:44:55:66"}
    cloud = _account_with_homes(
        own=[{"id": "1", "uid": int(USER_ID)}],
        shared=[{"id": "2", "uid": SHARING_UID}],
        devices={(1, int(USER_ID)): [VACUUM_LISTING], (2, SHARING_UID): [other]},
    )

    devices = await (await _connector(cloud)).get_devices("de")

    assert {(d.device_id, d.home_id, d.user_id) for d in devices} == {
        (DEVICE_ID, 1, int(USER_ID)), ("987", 2, SHARING_UID),
    }


async def test_home_without_a_device_list_has_no_devices() -> None:
    """A home with nothing in it is answered without `device_info`: no devices, not an outage."""
    cloud = FakeXiaomiCloud()
    cloud.encrypted_api("/v2/homeroom/gethome", {"result": {"homelist": [{"id": "1", "uid": int(USER_ID)}]}})
    cloud.encrypted_api("/v2/home/home_device_list", {"result": {"has_more": False}})

    assert await (await _connector(cloud)).get_devices("de") == []
