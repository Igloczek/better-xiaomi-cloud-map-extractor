"""The fake Xiaomi cloud with one Viomi vacuum, and the stored sessions and connectors tests build on it."""

from __future__ import annotations

import dataclasses
import datetime
from typing import Any

from homeassistant.helpers.device_registry import format_mac
from vacuum_map_parser_base.config.color import ColorsPalette
from vacuum_map_parser_base.config.image_config import ImageConfig
from vacuum_map_parser_base.config.size import Sizes

from custom_components.better_xiaomi_cloud_map_extractor.connector import XiaomiCloudMapExtractorConnector
from custom_components.better_xiaomi_cloud_map_extractor.connector.model import (
    XiaomiCloudMapExtractorConnectorConfiguration,
)
from custom_components.better_xiaomi_cloud_map_extractor.connector.vacuums.base.model import VacuumApi
from custom_components.better_xiaomi_cloud_map_extractor.connector.xiaomi_cloud.client import (
    XiaomiCloudClientConfig,
)
from custom_components.better_xiaomi_cloud_map_extractor.const import DOMAIN, STORAGE_VERSION

from .const import VACUUM_DEVICE
from .fake_xiaomi import PASS_TOKEN, SERVICE_LOGIN, SSECURITY, USER_ID, FakeResponse, FakeXiaomiCloud
from .log_secrets import MAP_URL_SIGNATURE  # the interim map URL is signed: it must not reach the log


DEVICE_ID = "428789378"


MAP_URL = "https://maps.example.com/map/0"


def map_configuration() -> XiaomiCloudMapExtractorConnectorConfiguration:
    return XiaomiCloudMapExtractorConnectorConfiguration(
        host="192.168.1.14",
        token="0" * 32,
        username="user@example.com",
        password="made-up-password",
        server="de",
        used_api=VacuumApi.VIOMI,
        device_id=DEVICE_ID,
        mac="60:1d:9d:3b:87:37",
        model="viomi.vacuum.v8",
        image_config=ImageConfig(),
        colors=ColorsPalette(),
        drawables=[],
        sizes=Sizes(),
        texts=[],
    )


def stored_session(*, expires_in: datetime.timedelta, pass_token: str | None = PASS_TOKEN):
    return XiaomiCloudClientConfig(
        username="user@example.com",
        password="made-up-password",
        server="de",
        user_id=USER_ID,
        c_user_id="cUser-abc",
        service_token="stored-service-token",
        expiration=datetime.datetime.now() + expires_in,
        ssecurity=SSECURITY,
        device_id="abcdef",
        pass_token=pass_token,
    )


VACUUM_LISTING = {
    "did": DEVICE_ID,
    "name": "Viomi V8",
    "model": "viomi.vacuum.v8",
    "token": "0" * 32,
    "spec_type": "urn:miot-spec-v2:device:vacuum:0000A006:viomi-v8:1",
    "localip": "192.168.1.14",
    "mac": "60:1D:9D:3B:87:37",
    "isOnline": True,
}
# Where the vacuum of `entries.make_entry` keeps its session in `hass_storage` (`store.session_store`).
STORE_KEY = f"{DOMAIN}_{format_mac(VACUUM_LISTING['mac'])}"


def stored_session_data(session: XiaomiCloudClientConfig) -> dict[str, Any]:
    """`session` in `hass_storage` under STORE_KEY, as `store.save_connector_config` keeps it."""
    config = dataclasses.asdict(session)
    config["expiration"] = config["expiration"].isoformat()
    return {"version": STORAGE_VERSION, "key": STORE_KEY, "data": {"connector_config": config}}


def pass_token_renewals(cloud: FakeXiaomiCloud) -> int:
    """serviceLogin calls carrying the passToken (a password login's step 1 carries none)."""
    return sum(1 for r in cloud.calls(SERVICE_LOGIN) if r.cookies.get("passToken"))


def list_vacuum_in(cloud: FakeXiaomiCloud, server: str, *, without: tuple[str, ...] = (), **listing) -> None:
    """The account's home in `server` lists the vacuum too (fields of `listing` replace its own, and
    the fields named in `without` are left out, as Xiaomi leaves some out for some devices).

    The real cloud can list one vacuum in several regions, e.g. a stale `cn` copy next to the region
    it is bound to (#75); fixtures must not assume one region per vacuum.
    """
    device = {key: value for key, value in {**VACUUM_LISTING, **listing}.items() if key not in without}
    list_devices_in(cloud, server, device)


def list_devices_in(cloud: FakeXiaomiCloud, server: str, *devices: dict[str, Any]) -> None:
    """The account's one home in `server` lists these devices (`home_device_list` rows)."""
    cloud.encrypted_api(
        "/v2/homeroom/gethome", {"result": {"homelist": [{"id": "1", "uid": int(USER_ID)}]}}, server=server
    )
    cloud.encrypted_api("/v2/home/home_device_list", {"result": {"device_info": list(devices)}}, server=server)


def device_listing(device: dict[str, Any] = VACUUM_DEVICE, *, without: tuple[str, ...] = (), **fields) -> dict:
    """How `home_device_list` lists a device given in `XiaomiCloudDeviceInfo` fields (tests/const.py).

    `fields` are raw listing fields that replace its own; those named in `without` are left out.
    """
    listing = {
        "did": device["device_id"],
        "name": device["name"],
        "model": device["model"],
        "token": device["token"],
        "spec_type": device["spec_type"],
        "localip": device["local_ip"],
        "mac": device["mac"],
        "isOnline": True,
        **fields,
    }
    return {key: value for key, value in listing.items() if key not in without}


def vacuum_cloud() -> FakeXiaomiCloud:
    """A cloud that knows one Viomi vacuum (in the de region) and serves its map."""
    cloud = FakeXiaomiCloud()
    list_vacuum_in(cloud, "de")
    cloud.encrypted_api("/v2/home/get_interim_file_url", {"result": {"url": f"{MAP_URL}?Expires=1&Signature={MAP_URL_SIGNATURE}"}})
    cloud.on("GET", MAP_URL, lambda r: FakeResponse(body=b"raw-map-bytes"))
    return cloud


class SessionSaver:
    def __init__(self) -> None:
        self.saved: list[XiaomiCloudClientConfig] = []

    async def __call__(self, config: XiaomiCloudClientConfig) -> None:
        self.saved.append(config)


def make_connector(cloud: FakeXiaomiCloud, session: XiaomiCloudClientConfig | None, saver: SessionSaver):
    return XiaomiCloudMapExtractorConnector(cloud.session_creator, map_configuration(), session, saver)


def stored_config(**overrides) -> XiaomiCloudClientConfig:
    values = dict(
        username="user@example.com",
        password="made-up-password",
        server="de",
        user_id=USER_ID,
        c_user_id="cUser-abc",
        service_token="old-service-token",
        expiration=datetime.datetime.now() + datetime.timedelta(hours=6),
        ssecurity=SSECURITY,
        device_id="abcdef",
        pass_token=PASS_TOKEN,
    )
    values.update(overrides)
    return XiaomiCloudClientConfig(**values)


def other_regions_empty(cloud) -> None:
    for server in ("cn", "us", "ru", "tw", "sg", "in", "i2"):
        host = "https://api.io.mi.com/app" if server == "cn" else f"https://{server}.api.io.mi.com/app"
        cloud.on("POST", f"{host}/v2/homeroom/gethome",
                 lambda r: FakeResponse(status=200, body='{"code": 0, "result": {"homelist": []}}'))
