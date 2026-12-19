"""A vacuum of each vendor at home: the Xiaomi cloud (`FakeXiaomiCloud`) and the vacuum on the LAN
(`FakeLanVacuum`) behind one config entry set up with the real connector (test_update_cycle.py).
"""

from __future__ import annotations

import contextlib
import datetime
import json
import logging
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from unittest.mock import AsyncMock, patch

import pytest
from freezegun.api import FrozenDateTimeFactory
from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.better_xiaomi_cloud_map_extractor.connector.vacuums.base.vacuum_base import (
    BaseXiaomiCloudVacuum,
)
from custom_components.better_xiaomi_cloud_map_extractor.connector.vacuums.vacuum_roborock import (
    RoborockCloudVacuum,
)
from custom_components.better_xiaomi_cloud_map_extractor.connector.vacuums.vacuum_roidmi import RoidmiCloudVacuum
from custom_components.better_xiaomi_cloud_map_extractor.connector.vacuums.vacuum_viomi import ViomiCloudVacuum
from custom_components.better_xiaomi_cloud_map_extractor.const import (
    CONF_SERVER,
    CONF_USED_MAP_API,
    DEFAULT_UPDATE_INTERVAL,
    DOMAIN,
)
from custom_components.better_xiaomi_cloud_map_extractor.defaults import default_colors, default_image_config

from .cloud import stored_session
from .const import ENTRY_DATA, MAC, TOKEN
from .dreame_map import MD1808_IV, UNKNOWN_IV_ENCRYPTED_MAP, build_frame, encrypted_map, plain_map
from .fake_miio import FakeLanVacuum, lan_vacuum
from .fake_xiaomi import USER_ID, FakeResponse, FakeXiaomiCloud
from .ijai_map import DEVICE_ID, WIFI_SN, build_map, encrypt_map, map_key
from .log_secrets import MAP_URL_QUERY, assert_no_secrets
from .xiaomi_map import MAP_JSON, app_key, encrypt_xiaomi_map
from .xtl_map import xtl_map

# Where a Roborock's `getmapfileurl` points: Xiaomi's own file storage (FDS), pre-signed. The download goes there
# without the session's headers or cookies, or storage refuses it (403, #135).
MAP_URL = "https://awsde0.fds.api.xiaomi.com/map/0"


IMAGE = "image.living_room_vacuum_live_map"


# Vendors whose maps the tests cannot build stand in a map the parser draws itself, one image per
# map content, so a changed map still looks changed. Xiaomi, Ijai and Dreame maps are built the way
# the vacuums upload them and go through the real parser.
PARSER_DRAWN = (ViomiCloudVacuum, RoidmiCloudVacuum, RoborockCloudVacuum)


@dataclass(frozen=True)
class Vendor:
    model: str
    api: str
    # Properties the vacuum reports while docked and while cleaning: MIoT by (siid, piid), miIO by name.
    docked: dict[tuple[int, int] | str, object]
    cleaning: dict[tuple[int, int] | str, object]
    # Builds the map the cloud serves; `version` makes a different map.
    raw_map: Callable[[int], bytes]
    # What a map edit in the Xiaomi Home app changes on the vacuum besides the map object (its map
    # signal); None for vendors without one, whose edits show at the next clean or "Force map update".
    edit: Callable[[FakeLanVacuum], None] | None = None

    @property
    def secrets(self) -> dict[str, str]:
        """The map decryption key, for the vendors that have one: it must not be logged."""
        if self.api == "XIAOMI":
            return {"map key": app_key(self.model, DEVICE_ID).hex()}
        if self.api == "IJAI":
            return {"map key": map_key(self.model, WIFI_SN, USER_ID, DEVICE_ID, MAC).hex()}
        return {}

    def __str__(self) -> str:
        return self.model


def _xiaomi_map(model: str) -> Callable[[int], bytes]:
    def build(version: int) -> bytes:
        data = json.loads(MAP_JSON)
        data["version"] = version  # any change to the map JSON changes the upload
        return encrypt_xiaomi_map(json.dumps(data), model, DEVICE_ID)

    return build


def _ijai_map(model: str) -> Callable[[int], bytes]:
    return lambda version: encrypt_map(model, owner_id=USER_ID, robot_map=build_map(map_id=version + 1))


def _dreame_map(version: int) -> bytes:
    return plain_map(build_frame(map_id=version))


def opaque_map(version: int) -> bytes:
    return f"map version {version}".encode()


OBJ_NAME = {(10, 1): json.dumps({"obj_name": f"{USER_ID}/{DEVICE_ID}/0"})}


IJAI_SN = {(1, 3): WIFI_SN}


# The rooms and no-go zones of the service-10 models (2/16 room-information, 2/13 restricted-sweep-areas)
# and the S20+ (6/10 room-info, 2/11); the app writes a no-go zone to the zones property.
SERVICE_10_MAP = {(2, 16): json.dumps([{"id": 1, "name": "Kitchen"}]), (2, 13): "[]"}


B108GL_MAP = {(6, 10): json.dumps([{"id": 1, "name": "Kitchen"}]), (2, 11): "[]"}


NO_GO_ZONE = json.dumps([[100, 100, 900, 900]])


def _write(prop: tuple[int, int], value: object) -> Callable[[FakeLanVacuum], None]:
    def edit(lan: FakeLanVacuum) -> None:
        lan.properties[prop] = value

    return edit


def _switch_roborock_map(lan: FakeLanVacuum) -> None:
    lan.roborock_map_status = 7  # map 1


VENDORS = [
    # Viomi, Roidmi and Dreame report their state only through the cloud (python-miio mappings):
    # Viomi miIO `run_state` 5 docked, 3 cleaning; Roidmi 2/1 6 charging, 4 sweeping; Dreame 2/1 6
    # charging, 1 sweeping.
    Vendor("viomi.vacuum.v8", "VIOMI", {"run_state": 5}, {"run_state": 3}, opaque_map),
    Vendor("roidmi.vacuum.v60", "ROIDMI", {(2, 1): 6}, {(2, 1): 4}, opaque_map),
    # Upstream #572: the sdj60 map comes from the pro endpoint; no known state property.
    Vendor("roidmi.vacuum.sdj60", "ROIDMI", {}, {}, opaque_map),
    # Upstream #621: Jonr P20, its own map format (parsed for real here); no known state property.
    Vendor("xtl.vacuum.xm2216", "XTL", {}, {}, xtl_map),
    Vendor("dreame.vacuum.p2008", "DREAME", {(2, 1): 6}, {(2, 1): 1}, _dreame_map),
    # A model with no known state property: the map tells whether it moves.
    Vendor("viomi.vacuum.x1", "VIOMI", {}, {}, opaque_map),
    # Roborock reports its state through miIO `get_status`, set on FakeLanVacuum.
    Vendor("roborock.vacuum.s5", "ROBOROCK", {}, {}, opaque_map, edit=_switch_roborock_map),
    Vendor("ijai.vacuum.v3", "IJAI", {**IJAI_SN, (2, 1): 2}, {**IJAI_SN, (2, 1): 5}, _ijai_map("ijai.vacuum.v3")),
    # Statuses where miot_spec.json has them: on the S40 and the H50, 2/1 is the firmware version and the
    # status is 2/2 (upstream #764); on the S20+ it is 2/1, where 4 is "Sweeping" (upstream PR #781).
    Vendor(
        "xiaomi.vacuum.ov81gl", "XIAOMI", {**OBJ_NAME, **SERVICE_10_MAP, (2, 1): "4.3.3_0016", (2, 2): 2},
        {**OBJ_NAME, **SERVICE_10_MAP, (2, 1): "4.3.3_0016", (2, 2): 4}, _xiaomi_map("xiaomi.vacuum.ov81gl"),
        edit=_write((2, 13), NO_GO_ZONE),
    ),
    Vendor(
        "xiaomi.vacuum.ov43gb", "XIAOMI", {**OBJ_NAME, **SERVICE_10_MAP, (2, 1): "4.3.3_0016", (2, 2): 9},
        {**OBJ_NAME, **SERVICE_10_MAP, (2, 1): "4.3.3_0016", (2, 2): 16}, _xiaomi_map("xiaomi.vacuum.ov43gb"),
        edit=_write((2, 16), json.dumps([{"id": 1, "name": "Kitchen"}, {"id": 2, "name": "Hall"}])),
    ),
    Vendor(
        "xiaomi.vacuum.b108gl", "XIAOMI", {(7, 1): OBJ_NAME[(10, 1)], **B108GL_MAP, (2, 1): 2},
        {(7, 1): OBJ_NAME[(10, 1)], **B108GL_MAP, (2, 1): 4}, _xiaomi_map("xiaomi.vacuum.b108gl"),
        edit=_write((2, 11), NO_GO_ZONE),
    ),
]


UNSUPPORTED = Vendor("unknown.vacuum.x1", "UNSUPPORTED", {}, {}, opaque_map)


# Upstream #450: a Dreame model whose cloud map is encrypted with an IV in no table.
UNKNOWN_IV = Vendor("dreame.vacuum.made-up", "DREAME", {}, {}, lambda _version: UNKNOWN_IV_ENCRYPTED_MAP.read_bytes())


MD1808_MAP_KEY = "made-up-md1808-map-key"


# Upstream #450, #757, #772: the md1808 map, encrypted with its plugin's IV and the key of its saved map.
MD1808 = Vendor(
    "dreame.vacuum.md1808", "DREAME", {}, {},
    lambda version: encrypted_map(build_frame(map_id=version), MD1808_MAP_KEY, MD1808_IV),
)


class VacuumHome:
    """The Xiaomi cloud and the vacuum on the LAN for one config entry."""

    def __init__(self, vendor: Vendor) -> None:
        self.vendor = vendor
        self.map_version = 0
        self.lan = FakeLanVacuum(vendor.model, properties=dict(vendor.docked))
        self.cloud = FakeXiaomiCloud()
        self.cloud.valid_service_tokens.add("stored-service-token")
        self.cloud.encrypted_api(
            "/v2/homeroom/gethome", {"result": {"homelist": [{"id": "1", "uid": int(USER_ID)}]}}
        )
        self.cloud.encrypted_api(
            "/v2/home/home_device_list",
            {
                "result": {
                    "device_info": [
                        {
                            "did": DEVICE_ID,
                            "name": "Living room vacuum",
                            "model": vendor.model,
                            "token": TOKEN,
                            "localip": "192.168.1.50",
                            "mac": MAC.upper(),
                        }
                    ]
                }
            },
        )
        url = {"result": {"url": f"{MAP_URL}?{MAP_URL_QUERY}"}}
        for endpoint in ("/v2/home/get_interim_file_url", "/v2/home/get_interim_file_url_pro"):
            self.cloud.encrypted_api(endpoint, url)
        # Roborock: a URL only for an object the vacuum uploaded, not for the "retry" it answers on the LAN
        # (or the integration falls back to when the LAN does not answer).
        self.cloud.encrypted_rpc(
            "/home/getmapfileurl", lambda data: url if data.get("obj_name") != "retry" else {"result": {}}
        )
        self.cloud.encrypted_rpc(f"/v2/home/rpc/{DEVICE_ID}", self.lan.cloud_rpc)
        self.cloud.on("GET", MAP_URL, lambda _request: FakeResponse(body=vendor.raw_map(self.map_version)))

    @property
    def downloads(self) -> int:
        return len(self.cloud.calls(MAP_URL))

    def start_cleaning(self) -> None:
        self.lan.properties = dict(self.vendor.cleaning)
        self.lan.roborock_state = 5

    def dock(self) -> None:
        self.lan.properties = dict(self.vendor.docked)
        self.lan.roborock_state = 8

    def edit_map(self) -> None:
        """A map edited in the Xiaomi Home app while the vacuum stays where it is."""
        self.map_version += 1
        if self.vendor.edit is not None:
            self.vendor.edit(self.lan)


def _draw_map(self: BaseXiaomiCloudVacuum, raw_map: bytes):
    return self.map_data_parser.create_empty(raw_map.decode())


@contextlib.contextmanager
def vacuum_homes(
    hass: HomeAssistant, caplog: pytest.LogCaptureFixture
) -> Iterator[Callable[[Vendor], "AsyncVacuum"]]:
    """Sets up vacuums at home (the `setup_vacuum` fixture).

    Every test runs at DEBUG and ends with a scan: no secret in the log or a failure message.
    """
    caplog.set_level(logging.DEBUG)
    vacuums: list[AsyncVacuum] = []

    def make(vendor: Vendor, drawables: list[str] | None = None) -> AsyncVacuum:
        vacuum = AsyncVacuum(hass, VacuumHome(vendor), drawables)
        vacuums.append(vacuum)
        return vacuum

    homes = _Homes(vacuums)

    with (
        patch(
            "custom_components.better_xiaomi_cloud_map_extractor.async_create_clientsession",
            side_effect=lambda _hass: homes[-1].cloud.session_creator(),
        ),
        patch(
            "custom_components.better_xiaomi_cloud_map_extractor.restore_connector_config",
            AsyncMock(side_effect=lambda *_: stored_session(expires_in=datetime.timedelta(days=20))),
        ),
        patch("custom_components.better_xiaomi_cloud_map_extractor.save_connector_config", AsyncMock()),
    ):
        patches = [patch.object(cls, "decode_and_parse", _draw_map) for cls in PARSER_DRAWN]
        for active in patches:
            active.start()
        yield make
        for active in patches:
            active.stop()
    for vacuum in vacuums:
        assert_no_secrets(caplog, vacuum.home.vendor.secrets, *vacuum.failure_messages)


class _Homes:
    """The cloud of the vacuum set up last, for the patched client session."""

    def __init__(self, vacuums: list["AsyncVacuum"]) -> None:
        self._vacuums = vacuums

    def __getitem__(self, index: int) -> VacuumHome:
        return self._vacuums[index].home


class AsyncVacuum:
    def __init__(self, hass: HomeAssistant, home: VacuumHome, drawables: list[str] | None = None) -> None:
        self.hass = hass
        self.home = home
        # What Home Assistant showed for each failed update ("Failed to update", the entity's error).
        self.failure_messages: list[str] = []
        self.entry = MockConfigEntry(
            domain=DOMAIN,
            unique_id=MAC,
            title="Living room vacuum",
            data={
                **ENTRY_DATA,
                "device_id": DEVICE_ID,
                "model": home.vendor.model,
                CONF_USED_MAP_API: home.vendor.api,
                CONF_SERVER: "de",
            },
            options={
                "image_config": default_image_config(),
                "colors": default_colors(),
                "room_colors": {},
                "drawables": drawables or ["charger", "path"],
                "sizes": {},
                "texts": [],
            },
        )

    async def setup(self) -> None:
        self.entry.add_to_hass(self.hass)
        with lan_vacuum(self.home.lan):
            assert await self.hass.config_entries.async_setup(self.entry.entry_id)
            await self.hass.async_block_till_done()
        assert self.entry.state is ConfigEntryState.LOADED

    async def cycles(self, freezer: FrozenDateTimeFactory, count: int = 1, *, failing: bool | None = False) -> None:
        """`failing`: whether every update fails (True), succeeds (False), or either (None)."""
        coordinator = self.entry.runtime_data.coordinator
        with lan_vacuum(self.home.lan):
            for _ in range(count):
                freezer.tick(DEFAULT_UPDATE_INTERVAL)
                await coordinator.async_refresh()
                await self.hass.async_block_till_done()
                if coordinator.last_exception is not None:
                    self.failure_messages.append(str(coordinator.last_exception))
                if failing is not None:
                    assert coordinator.last_update_success is not failing, coordinator.last_exception
