"""Xiaomi-format vacuums: what the MIoT properties add to the cloud map.

The cloud map object of the newer Xiaomi vacuums carries the floor plan, rooms and forbidden areas,
but no robot position or path (upstream #720: a decoded b108gl map had only `map_data`,
`map_room_info`, `room_attrs` and the dock). The vacuum publishes those as MIoT properties:
`vacuum-position` (`{"position": [x, y, yaw in mrad]}`) and `trajectory-obj-name`, the name of a
second cloud object with the path (upstream PR #781). Which service holds them, and where the
status is, differs between model families; `tests/fixtures/xiaomi/miot_spec.json` records them from
miot-spec.org.

The vacuum on the LAN is `FakeLanVacuum` under the real python-miio; the cloud is a mocked
connector that serves objects by name. Every map, trajectory and id here is synthetic.
"""

from __future__ import annotations

import base64
import json
import logging
import struct
import traceback
import zlib
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
from vacuum_map_parser_base.config.color import ColorsPalette
from vacuum_map_parser_base.config.image_config import ImageConfig
from vacuum_map_parser_base.config.size import Sizes

from custom_components.better_xiaomi_cloud_map_extractor.connector.health import HealthRecorder
from custom_components.better_xiaomi_cloud_map_extractor.connector.utils.exceptions import (
    InvalidDeviceTokenException,
    VacuumUnreachableException,
)
from custom_components.better_xiaomi_cloud_map_extractor.connector.vacuums.base.model import VacuumConfig
from custom_components.better_xiaomi_cloud_map_extractor.connector.vacuums.base.lan import OFF_UPDATES
from custom_components.better_xiaomi_cloud_map_extractor.connector.xiaomi_cloud.client import (
    ApiReply,
    FileDownload,
    XiaomiCloudClient,
)
from custom_components.better_xiaomi_cloud_map_extractor.connector.vacuums.vacuum_xiaomi import (
    XiaomiCloudVacuum,
)

from .fake_miio import FakeLanVacuum, lan_vacuum
from .log_secrets import assert_no_secrets, leaked
from .logs import integration_messages, integration_records
from .entries import make_device
from .xiaomi_map import app_key, DEVICE_ID, encrypt_xiaomi_map, fixture_map, FIXTURES, USER_ID

MIOT_SPEC = json.loads((FIXTURES / "miot_spec.json").read_text())["models"]
OBJECT_URL = "https://example.invalid/objects/"


TOKEN = "0123456789abcdef0123456789abcdef"
SCANNED_MODELS = ("xiaomi.vacuum.b108gl", "xiaomi.vacuum.ov81gl", "xiaomi.vacuum.ov32gl", "xiaomi.vacuum.ov21gl",
                  "xiaomi.vacuum.ov43gb", "xiaomi.vacuum.e101gb", "xiaomi.vacuum.c101")


@pytest.fixture(autouse=True)
def no_secrets_logged(caplog: pytest.LogCaptureFixture):
    """Every scenario runs at DEBUG and ends with the secrets scan: no device token or map key logged."""
    caplog.set_level(logging.DEBUG)
    yield
    if caplog.records:
        assert_no_secrets(caplog, {
            "device token": TOKEN, **{f"map key {m}": app_key(m, DEVICE_ID).hex() for m in SCANNED_MODELS},
        })




def obj_name(name: str, uid: str = str(USER_ID)) -> str:
    return json.dumps({"index": 1770000000, "obj_name": f"{uid}/{DEVICE_ID}/{name}"})


def encode_trajectory(points: list[tuple[int, int]], marker: int = 2) -> bytes:
    """A trajectory object as PR #781 reads it: zlib of a header and `<u8 marker, i32 x, i32 y>` records."""
    header = struct.pack("<HH", 1, len(points))
    return zlib.compress(header + b"".join(struct.pack("<Bii", marker, x, y) for x, y in points))


class Cloud:
    """The Xiaomi cloud: the vacuum's objects, and `/v2/home/rpc` forwarded to the vacuum (`cloud_rpc`).

    The objects live under `<owner_uid>/<did>/<name>`. Like the real cloud (upstream #762), it signs a
    URL for a path under any uid, and the download of a path where no object is answers 404 (None).
    """

    def __init__(self, objects: dict[str, bytes], vacuum: FakeLanVacuum | None = None,
                 owner_uid: str = str(USER_ID)) -> None:
        self.objects = objects
        self.vacuum = vacuum
        self.owner_uid = owner_uid
        # The real cloud signs a URL for any name too (#80): only the download answers 404.
        self.signs_missing_objects = False
        # Shaped like the real connector: what it does not stub, a vendor class cannot read either.
        self.connector = MagicMock(spec=XiaomiCloudClient)
        self.connector.get_api_url = MagicMock(return_value="https://de.api.io.mi.com/app")
        self.connector.call_api = AsyncMock(side_effect=self._file_url)
        self.connector.download_file = AsyncMock(side_effect=self._download)
        self.connector.call_device_rpc = AsyncMock(side_effect=self._rpc)

    async def _file_url(self, _url: str, params: dict[str, str]) -> ApiReply:
        path = json.loads(params["data"])["obj_name"]
        if path.split("/")[-1] not in self.objects and not self.signs_missing_objects:
            return ApiReply({"code": 0, "result": {}})
        return ApiReply({"code": 0, "result": {"url": OBJECT_URL + path}})

    async def _download(self, url: str | None) -> FileDownload:
        """Like `download_file`: a failed download says why (here, always "404 Object Not Found")."""
        if url is None:
            return FileDownload(None)
        uid, did, name = url.removeprefix(OBJECT_URL).split("/")
        if (uid, did) != (self.owner_uid, DEVICE_ID) or name not in self.objects:
            return FileDownload(None, http_status=404)
        return FileDownload(self.objects[name])

    async def _rpc(self, did: str, method: str, parameters: list[dict[str, Any]]) -> dict[str, Any]:
        assert did == DEVICE_ID
        if self.vacuum is None:
            return {"code": -2, "message": "device offline"}
        return self.vacuum.cloud_rpc({"method": method, "params": parameters})

    def requested(self) -> list[str]:
        """The object paths whose download was tried."""
        return [c.args[0].removeprefix(OBJECT_URL) for c in self.connector.download_file.await_args_list if c.args[0]]

    def downloaded(self) -> list[str]:
        return [path.split("/")[-1] for path in self.requested()]


def make_vacuum(model: str, cloud: Cloud, health: HealthRecorder | None = None) -> XiaomiCloudVacuum:
    config = VacuumConfig(
        client=cloud.connector,
        device_info=make_device(model=model, device_id=DEVICE_ID, user_id=USER_ID),
        server="de",
        device_id=DEVICE_ID,
        host="192.168.1.50",
        token=TOKEN,
        model=model,
        palette=ColorsPalette(),
        drawables=[],
        image_config=ImageConfig(),
        sizes=Sizes(),
        texts=[],
        health=health,
    )
    return XiaomiCloudVacuum(config)


# The three property layouts of the Xiaomi models with a trajectory (miot_spec.json).
CLEANING = {
    # S20+: map service 7, status 2/1 where 4 is "Sweeping" (upstream PR #781).
    "xiaomi.vacuum.b108gl": {(2, 1): 4, (7, 1): obj_name("3"), (7, 2): obj_name("traj-17"),
                             (7, 4): json.dumps({"position": [120, -80, 1571]})},
    # S40 / X20+ family: map service 10, 2/1 is the firmware version, the status is 2/2.
    "xiaomi.vacuum.ov81gl": {(2, 1): "4.3.3_0016", (2, 2): 4, (10, 1): obj_name("3"),
                             (10, 2): obj_name("traj-17"), (10, 4): json.dumps({"position": [120, -80, 1571]})},
    # Map service 9, status 2/2 is only Idle / Busy / Delay.
    "xiaomi.vacuum.ov32gl": {(2, 1): "1.2.0_0001", (2, 2): 2, (9, 1): obj_name("3"),
                             (9, 2): obj_name("traj-17"), (9, 4): json.dumps({"position": [120, -80, 1571]})},
}
DOCKED_STATUS = {"xiaomi.vacuum.b108gl": ((2, 1), 2), "xiaomi.vacuum.ov81gl": ((2, 2), 9)}
PATH = [(-100, -50), (0, 0), (120, -80)]


def cleaning_cloud(model: str, map_file: str = "map_without_live_data.json", **objects: bytes) -> Cloud:
    return Cloud({
        "3": encrypt_xiaomi_map(fixture_map(map_file), model, DEVICE_ID),
        "traj-17": encode_trajectory(PATH),
        **objects,
    })


# --- live position and path ----------------------------------------------------------------------


@pytest.mark.parametrize("model", CLEANING)
async def test_cleaning_vacuum_shows_its_position_and_path(model: str) -> None:
    """Upstream #720 / PR #781: robot and path were missing while cleaning."""
    cloud = cleaning_cloud(model)
    lan = FakeLanVacuum(model, properties=dict(CLEANING[model]))
    with lan_vacuum(lan):
        vacuum = make_vacuum(model, cloud)
        map_data = (await vacuum.get_map()).map_data

    assert map_data.map_name == "3"
    assert [(p.x, p.y) for p in map_data.path.path[0]] == PATH
    position = map_data.vacuum_position
    assert (position.x, position.y) == (120, -80)
    assert round(position.a) == 90  # 1571 mrad


@pytest.mark.parametrize("model", DOCKED_STATUS)
async def test_docked_vacuum_does_not_show_the_last_trajectory(model: str) -> None:
    """Docked, the trajectory property still names the previous clean's path (PR #781)."""
    status, docked = DOCKED_STATUS[model]
    cloud = cleaning_cloud(model)
    lan = FakeLanVacuum(model, properties={**CLEANING[model], status: docked})
    with lan_vacuum(lan):
        vacuum = make_vacuum(model, cloud)
        map_data = (await vacuum.get_map()).map_data

    assert cloud.downloaded() == ["3"]
    assert map_data.path is None


async def test_path_in_the_cloud_map_is_kept() -> None:
    """A map that has its own path keeps it; the trajectory object only fills a gap."""
    model = "xiaomi.vacuum.ov81gl"
    payload = json.loads(fixture_map("map.json"))
    payload["paths"] = [{"x": 10, "y": 20}, {"x": 30, "y": 40}]
    cloud = Cloud({"3": encrypt_xiaomi_map(json.dumps(payload), model, DEVICE_ID),
                   "traj-17": encode_trajectory(PATH)})
    with lan_vacuum(FakeLanVacuum(model, properties=dict(CLEANING[model]))):
        map_data = (await make_vacuum(model, cloud).get_map()).map_data

    assert [(p.x, p.y) for p in map_data.path.path[0]] == [(10, 20), (30, 40)]


@pytest.mark.parametrize(
    "position",
    [json.dumps({"position": [1100, 1100, 0]}), json.dumps({"position": [0, 0, 0]}), "not json", None],
    ids=["unknown-marker", "origin", "garbage", "missing"],
)
async def test_unknown_position_keeps_the_map_position(position: str | None) -> None:
    """1100 is the parser's "position unknown" marker; nothing usable leaves the map's own position."""
    model = "xiaomi.vacuum.ov81gl"
    properties = {**CLEANING[model], (10, 4): position}
    if position is None:
        del properties[(10, 4)]
    cloud = Cloud({"3": encrypt_xiaomi_map(fixture_map("map.json"), model, DEVICE_ID)})
    with lan_vacuum(FakeLanVacuum(model, properties=properties)):
        map_data = (await make_vacuum(model, cloud).get_map()).map_data

    assert (map_data.vacuum_position.x, map_data.vacuum_position.y) == (50, 50)  # map.json


async def test_unreadable_trajectory_never_fails_the_map() -> None:
    model = "xiaomi.vacuum.ov81gl"
    cloud = cleaning_cloud(model, **{"traj-17": b"\x00garbage that is neither zlib nor a trajectory"})
    with lan_vacuum(FakeLanVacuum(model, properties=dict(CLEANING[model]))):
        map_data = (await make_vacuum(model, cloud).get_map()).map_data

    assert map_data.image.dimensions.width == 10
    assert map_data.path is None


async def test_missing_trajectory_object_never_fails_the_map() -> None:
    model = "xiaomi.vacuum.ov81gl"
    cloud = cleaning_cloud(model)
    del cloud.objects["traj-17"]
    with lan_vacuum(FakeLanVacuum(model, properties=dict(CLEANING[model]))):
        map_data = (await make_vacuum(model, cloud).get_map()).map_data

    assert map_data.path is None
    assert (map_data.vacuum_position.x, map_data.vacuum_position.y) == (120, -80)


def trajectory_lines(caplog: pytest.LogCaptureFixture) -> list[str]:
    return [m for m in integration_messages(caplog) if "trajectory" in m]


def assert_no_ids(lines: list[str], *ids: str) -> None:
    for line in lines:
        for secret in (DEVICE_ID, VACUUM_UID, OBJECT_URL, *ids):
            assert secret not in line, line


@pytest.mark.parametrize("model", CLEANING)
async def test_trajectory_object_not_found_says_so_once(model: str, caplog: pytest.LogCaptureFixture) -> None:
    """#80: on an S40 Pro the cloud signed the trajectory URL, the download answered 404 and no line said why.

    The line names the redacted shape of the property (its last segment, never uid, did or URL), once
    per vacuum and reason rather than at every update.
    """
    cloud = cleaning_cloud(model)
    del cloud.objects["traj-17"]
    cloud.signs_missing_objects = True  # the real cloud signs any name; the download is the 404
    with lan_vacuum(FakeLanVacuum(model, properties=dict(CLEANING[model]))):
        vacuum = make_vacuum(model, cloud)
        for _ in range(3):
            map_data = (await vacuum.get_map()).map_data

    assert map_data.path is None
    lines = trajectory_lines(caplog)
    assert len(lines) == 1, lines
    assert "not found" in lines[0]
    assert "<account uid>/<did>/traj-17" in lines[0]
    assert_no_ids(lines)


@pytest.mark.parametrize(
    ("value", "shape"),
    [
        (json.dumps({"index": 1770000000, "name": "traj-17"}), 'JSON with keys "index", "name"'),
        ("traj-17", "text of 7 characters"),
        (json.dumps({"obj_name": f"{USER_ID}/{DEVICE_ID}/"}), "JSON with keys \"obj_name\""),
        ([1, 2], "list"),
    ],
    ids=["json-without-obj_name", "plain-text", "path-without-name", "list"],
)
async def test_unreadable_trajectory_property_says_so_once(
    value: Any, shape: str, caplog: pytest.LogCaptureFixture
) -> None:
    """#80: a 10/2 value the integration cannot read as an object name was skipped without a word."""
    model = "xiaomi.vacuum.ov71gl"
    properties = {**CLEANING["xiaomi.vacuum.ov81gl"], (10, 2): value}
    cloud = cleaning_cloud(model)
    with lan_vacuum(FakeLanVacuum(model, properties=properties)):
        vacuum = make_vacuum(model, cloud)
        for _ in range(3):
            map_data = (await vacuum.get_map()).map_data

    assert map_data.map_name == "3"
    lines = trajectory_lines(caplog)
    assert len(lines) == 1, lines
    assert "could not read" in lines[0]
    assert shape in lines[0]
    assert_no_ids(lines, "traj-17" if value == "traj-17" else DEVICE_ID)


async def test_trajectory_property_not_reported_says_so_once(caplog: pytest.LogCaptureFixture) -> None:
    model = "xiaomi.vacuum.ov71gl"
    properties = dict(CLEANING["xiaomi.vacuum.ov81gl"])
    del properties[(10, 2)]
    with lan_vacuum(FakeLanVacuum(model, properties=properties)):
        vacuum = make_vacuum(model, cleaning_cloud(model))
        for _ in range(3):
            await vacuum.get_map()

    lines = trajectory_lines(caplog)
    assert len(lines) == 1, lines
    assert "reported no trajectory" in lines[0]


async def test_trajectory_without_points_says_so_once(caplog: pytest.LogCaptureFixture) -> None:
    """An object that downloads but holds no point in the S20+ record layout was silent too."""
    model = "xiaomi.vacuum.ov71gl"
    cloud = cleaning_cloud(model, **{"traj-17": zlib.compress(b"\x01" * 40)})
    with lan_vacuum(FakeLanVacuum(model, properties=dict(CLEANING["xiaomi.vacuum.ov81gl"]))):
        vacuum = make_vacuum(model, cloud)
        for _ in range(3):
            await vacuum.get_map()

    lines = trajectory_lines(caplog)
    assert len(lines) == 1, lines
    assert "no path points" in lines[0]
    assert "<account uid>/<did>/traj-17" in lines[0]
    assert_no_ids(lines)


async def test_trajectory_under_another_uid_is_named_without_it(caplog: pytest.LogCaptureFixture) -> None:
    model = "xiaomi.vacuum.ov71gl"
    properties = {**CLEANING["xiaomi.vacuum.ov81gl"], (10, 2): obj_name(f"traj-{VACUUM_UID}", VACUUM_UID)}
    with lan_vacuum(FakeLanVacuum(model, properties=properties)):
        await make_vacuum(model, cleaning_cloud(model)).get_map()

    lines = [line for line in trajectory_lines(caplog) if "not found" in line]
    assert len(lines) == 1, trajectory_lines(caplog)
    assert "<other uid>/<did>/traj-<10 digits>" in lines[0]
    assert_no_ids(lines)


def map_path_lines(caplog: pytest.LogCaptureFixture) -> list[str]:
    return [r.getMessage() for r in caplog.records if "map object of the current clean" in r.getMessage()]


# Coordinates no line may carry: they place the user's home.
X, Y = 31337, -27182


@pytest.mark.parametrize(
    ("paths", "shape"),
    [
        (None, 'no "paths" (map keys "map_id", "width", "height", "resolution", "origin_x"'),
        ({"points": [[X, Y, 1], [Y, X, 1]]}, '"paths" with keys "points"; points: a list of 2 lists of 3 numbers'),
        ({"points": []}, '"paths" with keys "points"; points: an empty list'),
        ([X, Y, Y, X], '"paths": a list of 4 numbers'),
        ("eJzLSM3JyVcozy/KSQEAGgQEXQ==", '"paths": text of 28 characters'),
    ],
    ids=["no-paths", "list-points", "empty", "flat-numbers", "text"],
)
async def test_cleaning_map_without_a_drawable_path_says_what_it_has(
    paths: Any, shape: str, caplog: pytest.LogCaptureFixture
) -> None:
    """#80: on service-10 models the live map object carries the path (`paths.points`, upstream #704);
    the S40 Pro's trajectory object answered 404 and its map drew no path, with nothing saying why.

    The line names the redacted shape of the map's `paths` (key names, counts, kinds; never a value),
    once per shape rather than at every update.
    """
    model = "xiaomi.vacuum.ov71gl"
    payload = json.loads(fixture_map("map_without_live_data.json"))
    if paths is not None:
        payload["paths"] = paths
    cloud = Cloud({"3": encrypt_xiaomi_map(json.dumps(payload), model, DEVICE_ID)})
    cloud.signs_missing_objects = True
    with lan_vacuum(FakeLanVacuum(model, properties=dict(CLEANING["xiaomi.vacuum.ov81gl"]))):
        vacuum = make_vacuum(model, cloud)
        for _ in range(3):
            map_data = (await vacuum.get_map()).map_data

    assert map_data.path is None
    lines = map_path_lines(caplog)
    assert len(lines) == 1, lines
    assert "no path is drawn" in lines[0]
    assert model in lines[0]
    assert shape in lines[0]
    assert_no_ids(lines, str(X), str(Y), str(abs(Y)))


async def test_map_path_is_not_described_when_a_path_is_drawn(caplog: pytest.LogCaptureFixture) -> None:
    model = "xiaomi.vacuum.ov71gl"
    payload = json.loads(fixture_map("map.json"))
    payload["paths"] = {"points": [{"x": 10, "y": 20, "type": 1}, {"x": 30, "y": 40, "type": 1}]}
    cloud = Cloud({"3": encrypt_xiaomi_map(json.dumps(payload), model, DEVICE_ID)})
    with lan_vacuum(FakeLanVacuum(model, properties=dict(CLEANING["xiaomi.vacuum.ov81gl"]))):
        map_data = (await make_vacuum(model, cloud).get_map()).map_data

    assert [(p.x, p.y) for p in map_data.path.path[0]] == [(10, 20), (30, 40)]
    assert map_path_lines(caplog) == []


ON_MAP = [(10, 20), (30, 40), (-100, -50)]


def text_points_map(model: str, points: Any, **objects: bytes) -> Cloud:
    payload = json.loads(fixture_map("map_without_live_data.json"))
    payload["paths"] = {"pose_id": 7, "points": points}
    cloud = Cloud({"3": encrypt_xiaomi_map(json.dumps(payload), model, DEVICE_ID), **objects})
    cloud.signs_missing_objects = True
    return cloud


async def cleaning_map(model: str, cloud: Cloud, health: HealthRecorder) -> Any:
    with lan_vacuum(FakeLanVacuum(model, properties=dict(CLEANING["xiaomi.vacuum.ov81gl"]))):
        return (await make_vacuum(model, cloud, health).get_map()).map_data


@pytest.mark.parametrize(
    ("points", "path_format"),
    [
        (json.dumps([{"x": x, "y": y, "type": 1} for x, y in ON_MAP]), "json_objects"),
        (json.dumps([[x, y] for x, y in ON_MAP]), "json_pairs"),
        (base64.b64encode(encode_trajectory(ON_MAP)).decode(), "base64_zlib_records"),
        (base64.b64encode(encode_trajectory(ON_MAP)).decode().rstrip("="), "base64_zlib_records"),
        (base64.urlsafe_b64encode(encode_trajectory(ON_MAP)).decode().rstrip("="), "base64_zlib_records"),
    ],
    ids=["json-objects", "json-pairs", "base64-zlib", "base64-zlib-unpadded", "base64url-zlib-unpadded"],
)
async def test_map_path_points_given_as_text_are_drawn(
    points: str, path_format: str, caplog: pytest.LogCaptureFixture
) -> None:
    """#80: the S40 Pro's live map holds `paths.points` as text (107 characters), not the list of
    points the parser reads, so its path was silently dropped. Text that holds the points in a
    form other Xiaomi objects use (JSON, or base64 of the zlib trajectory records) is drawn."""
    model = "xiaomi.vacuum.ov71gl"
    health = HealthRecorder()
    map_data = await cleaning_map(model, text_points_map(model, points), health)

    assert map_data.path is not None
    assert [(p.x, p.y) for p in map_data.path.path[0]] == ON_MAP
    assert map_path_lines(caplog) == []
    stage = health.as_dict()["stages"]["map_path"]
    assert (stage["status"], stage["reason"]) == ("ok", "ok")
    assert stage["detail"] == {"format": path_format, "points_count": 3}


async def test_map_path_list_is_recorded() -> None:
    """Every Xiaomi map with its own `paths` records where its path came from, not only text (#80)."""
    model = "xiaomi.vacuum.ov81gl"
    health = HealthRecorder()
    points = [{"x": x, "y": y, "type": 1} for x, y in ON_MAP]
    map_data = await cleaning_map(model, text_points_map(model, points), health)

    assert [(p.x, p.y) for p in map_data.path.path[0]] == ON_MAP
    stage = health.as_dict()["stages"]["map_path"]
    assert (stage["status"], stage["reason"], stage["detail"]) == ("ok", "ok", {"format": "list", "points_count": 3})


async def test_map_path_text_that_reads_off_the_map_is_not_drawn() -> None:
    model = "xiaomi.vacuum.ov71gl"
    far = [(90_000, 40_000), (-70_000, 120_000), (500_000, -300_000)]
    health = HealthRecorder()
    points = base64.b64encode(encode_trajectory(far)).decode()
    map_data = await cleaning_map(model, text_points_map(model, points), health)

    assert map_data.path is None
    stage = health.as_dict()["stages"]["map_path"]
    assert (stage["status"], stage["reason"]) == ("failed", "outside_map_bounds")
    assert stage["detail"] == {"format": "base64_zlib_records", "points_count": 3, "live_path_drawn": False}


@pytest.mark.parametrize(
    ("points", "line", "facts"),
    [
        (
            f"{X},{Y};{Y},{X};{X},{X}",
            ': "9,9;9,9;9,9", not base64',
            {"json": False, "base64_bytes": None, "zlib_bytes": None, "shape": "9,9;9,9;9,9"},
        ),
        (
            f"M{X} {Y}L{Y} {X}",
            ': "a9 9a9 9", not base64',
            {"json": False, "base64_bytes": None, "zlib_bytes": None, "shape": "a9 9a9 9"},
        ),
        (
            f"Küche\n{X};Ванная {Y}",
            ': "a?a?9;? 9", not base64',
            {"json": False, "base64_bytes": None, "zlib_bytes": None, "shape": "a?a?9;? 9"},
        ),
        (
            "Zm9vYmFy" + "x" * 99,
            ': "a9a", base64 of 80 bytes, not zlib',
            {"json": False, "base64_bytes": 80, "zlib_bytes": None, "shape": "a9a"},
        ),
        (
            base64.b64encode(zlib.compress(b"not trajectory records")).decode(),
            ", base64 of 30 bytes, zlib of 22 bytes",
            {"json": False, "base64_bytes": 30, "zlib_bytes": 22},
        ),
    ],
    ids=["delimited", "letters", "non-ascii", "alphanumeric-not-zlib", "base64-zlib-no-records"],
)
async def test_unreadable_map_path_text_says_its_shape(
    points: str, line: str, facts: dict[str, Any], caplog: pytest.LogCaptureFixture
) -> None:
    """#80: text the integration cannot read is described without a value: numbers become 9, ASCII
    letter runs a, any other character ?, punctuation stays; base64 text by its decoded sizes only.
    Diagnostics record the same facts, and keep them after a later update reads a path."""
    model = "xiaomi.vacuum.ov71gl"
    health = HealthRecorder()
    map_data = await cleaning_map(model, text_points_map(model, points), health)

    assert map_data.path is None
    lines = map_path_lines(caplog)
    assert len(lines) == 1, lines
    assert f"points: text of {len(points)} characters{line})" in lines[0]
    stage = health.as_dict()["stages"]["map_path"]
    assert (stage["status"], stage["reason"]) == ("failed", "unknown_format")
    expected = {"value_type": "text", "length": len(points), **facts, "live_path_drawn": False}
    assert stage["detail"] == expected
    assert stage["last_failure_detail"] == expected
    assert_no_ids([*lines, json.dumps(stage)], str(X), str(abs(Y)), "Küche", "Ванная")


async def test_unreadable_map_path_does_not_hide_the_live_trajectory() -> None:
    """A map `paths` the integration cannot draw no longer hides a readable trajectory object."""
    model = "xiaomi.vacuum.ov71gl"
    health = HealthRecorder()
    cloud = text_points_map(model, f"{X},{Y};{Y},{X}", **{"traj-17": encode_trajectory(PATH)})
    map_data = await cleaning_map(model, cloud, health)

    assert [(p.x, p.y) for p in map_data.path.path[0]] == PATH
    detail = health.as_dict()["stages"]["map_path"]["detail"]
    assert detail["live_path_drawn"] is True


async def test_empty_map_path_does_not_hide_the_live_trajectory() -> None:
    model = "xiaomi.vacuum.ov81gl"
    health = HealthRecorder()
    map_data = await cleaning_map(model, text_points_map(model, [], **{"traj-17": encode_trajectory(PATH)}), health)

    assert [(p.x, p.y) for p in map_data.path.path[0]] == PATH
    stage = health.as_dict()["stages"]["map_path"]
    assert (stage["status"], stage["detail"]) == ("ok", {"format": "list", "points_count": 0})


@pytest.mark.parametrize(
    "points",
    [[{"x": 10, "y": 20}, None, {"x": 30, "y": 40}], [{"x": 10, "y": 20}, {"x": 30}]],
    ids=["non-object-item", "missing-coordinate"],
)
async def test_map_path_list_the_parser_draws_is_left_to_it(points: list[Any]) -> None:
    """The parser skips items that are not objects and reads a missing coordinate as 0; such a
    list is drawn as before, never taken out for the live trajectory."""
    model = "xiaomi.vacuum.ov81gl"
    health = HealthRecorder()
    map_data = await cleaning_map(model, text_points_map(model, points, **{"traj-17": encode_trajectory(PATH)}), health)

    drawn = [p for p in points if isinstance(p, dict)]
    assert [(p.x, p.y) for p in map_data.path.path[0]] == [(p["x"], p.get("y", 0)) for p in drawn]
    stage = health.as_dict()["stages"]["map_path"]
    assert (stage["status"], stage["detail"]) == ("ok", {"format": "list", "points_count": len(drawn)})


@pytest.mark.parametrize(
    ("paths", "path_format"),
    [
        ({"pose_id": 7, "points": ""}, "empty"),
        ({"pose_id": 7, "points": " [] "}, "empty"),
        ({"pose_id": 7, "points": "[ ]"}, "empty"),
        ({"pose_id": 7, "points": "{}"}, "empty"),
        ({"pose_id": 7, "points": "null"}, "empty"),
        ({"pose_id": 7, "points": None}, "empty"),
        ({"pose_id": 7}, "empty"),
        (None, "empty"),
        ({"pose_id": 7, "points": []}, "list"),
    ],
    ids=["blank-text", "empty-json", "spaced-json", "empty-object", "json-null", "null-points", "no-points",
         "null-paths", "empty-list"],
)
async def test_empty_map_path_is_not_a_failure(paths: Any, path_format: str) -> None:
    """A docked or just-started vacuum's empty path is no failure: `failed` means data we could not read."""
    model = "xiaomi.vacuum.ov71gl"
    payload = json.loads(fixture_map("map_without_live_data.json"))
    payload["paths"] = paths
    cloud = Cloud({"3": encrypt_xiaomi_map(json.dumps(payload), model, DEVICE_ID)})
    cloud.signs_missing_objects = True
    health = HealthRecorder()
    map_data = await cleaning_map(model, cloud, health)

    assert map_data.path is None
    record = health.as_dict()
    stage = record["stages"]["map_path"]
    assert (stage["status"], stage["reason"], stage["detail"]) == (
        "ok", "ok", {"format": path_format, "points_count": 0}
    )
    assert [e for e in record["recent_events"] if e["stage"] == "map_path"] == []


async def test_map_path_failure_says_no_live_path_when_the_trajectory_is_off_the_map() -> None:
    model = "xiaomi.vacuum.ov71gl"
    far = [(90_000, 40_000), (-70_000, 120_000), (500_000, -300_000)]
    health = HealthRecorder()
    cloud = text_points_map(model, f"{X},{Y};{Y},{X}", **{"traj-17": encode_trajectory(far)})
    map_data = await cleaning_map(model, cloud, health)

    assert map_data.path is None
    stages = health.as_dict()["stages"]
    assert stages["map_path"]["detail"]["live_path_drawn"] is False
    assert stages["live_trajectory"]["reason"] == "outside_map_bounds"


@pytest.mark.parametrize(
    "points",
    [
        json.dumps([[x, y] for x, y in ON_MAP]),
        base64.b64encode(encode_trajectory(ON_MAP)).decode(),
        [[x, y] for x, y in ON_MAP],
    ],
    ids=["json-text", "base64-text", "native-pairs"],
)
async def test_map_paths_given_as_the_value_itself_are_drawn(points: Any) -> None:
    """`paths` may be the points themselves (the parser reads a list there): text or `[x, y]` pairs
    there are drawn too, not recorded as read while the map shows nothing."""
    model = "xiaomi.vacuum.ov71gl"
    payload = json.loads(fixture_map("map_without_live_data.json"))
    payload["paths"] = points
    cloud = Cloud({"3": encrypt_xiaomi_map(json.dumps(payload), model, DEVICE_ID)})
    cloud.signs_missing_objects = True
    health = HealthRecorder()
    map_data = await cleaning_map(model, cloud, health)

    assert [(p.x, p.y) for p in map_data.path.path[0]] == ON_MAP
    assert health.as_dict()["stages"]["map_path"]["status"] == "ok"


@pytest.mark.parametrize(
    ("paths", "facts"),
    [
        ({"pose_id": 7, "route": "[[10,20]]"}, {"value_type": "dict", "keys": '"pose_id", "route"'}),
        ({"points": '[{"x":"1","y":"2"}]'}, {
            "value_type": "text", "length": 19, "json": True, "base64_bytes": None, "zlib_bytes": None,
            "shape": '[{"a":"9","a":"9"}]',
        }),
        ({"points": [None, "x"]}, {"value_type": "list", "length": 2, "item_types": "NoneType,str"}),
        ({"points": [{"pos": "1,2"}]}, {"value_type": "list", "length": 1, "item_types": "dict", "keys": '"pos"'}),
        ({"points": '[{"pos":"1,2"}]'}, {
            "value_type": "text", "length": 15, "json": True, "base64_bytes": None, "zlib_bytes": None,
            "shape": '[{"a":"9,9"}]',
        }),
        ({"points": "ABCDE"}, {
            "value_type": "text", "length": 5, "json": False, "base64_bytes": None, "zlib_bytes": None,
            "shape": "a",
        }),
        ({"points": 42}, {"value_type": "int"}),
    ],
    ids=["other-key", "json-unknown", "list-without-points", "objects-without-coordinates",
         "json-objects-without-coordinates", "truncated-base64", "number"],
)
async def test_unreadable_map_paths_record_what_they_hold(paths: Any, facts: dict[str, Any]) -> None:
    """A path in a form not read here is a failure with value-free facts, never an empty `ok`."""
    model = "xiaomi.vacuum.ov71gl"
    payload = json.loads(fixture_map("map_without_live_data.json"))
    payload["paths"] = paths
    cloud = Cloud({"3": encrypt_xiaomi_map(json.dumps(payload), model, DEVICE_ID)})
    cloud.signs_missing_objects = True
    health = HealthRecorder()
    map_data = await cleaning_map(model, cloud, health)

    assert map_data.path is None
    stage = health.as_dict()["stages"]["map_path"]
    assert (stage["status"], stage["reason"]) == ("failed", "unknown_format")
    assert stage["detail"] == {**facts, "live_path_drawn": False}


async def test_each_update_records_the_trajectory_once() -> None:
    """#80 council: a readable trajectory was recorded `ok`, then `outside_map_bounds` by the parse of
    the same update, so three events per update flushed the buffer. Now one outcome per update."""
    model = "xiaomi.vacuum.ov71gl"
    far = [(90_000, 40_000), (-70_000, 120_000), (500_000, -300_000)]
    health = HealthRecorder()
    cloud = text_points_map(model, f"{X},{Y};{Y},{X}", **{"traj-17": encode_trajectory(far)})
    with lan_vacuum(FakeLanVacuum(model, properties=dict(CLEANING["xiaomi.vacuum.ov81gl"]))):
        vacuum = make_vacuum(model, cloud, health)
        for _ in range(3):
            await vacuum.get_map()

    record = health.as_dict()
    events = [(e["stage"], e["status"], e["reason"], e["count"]) for e in record["recent_events"]
              if e["stage"] in ("live_trajectory", "map_path")]
    assert sorted(events) == [
        ("live_trajectory", "failed", "outside_map_bounds", 3),
        ("map_path", "failed", "unknown_format", 1),
    ]
    assert record["stages"]["live_trajectory"]["counts"]["ok"] == 0


async def test_docked_map_without_a_path_says_nothing(caplog: pytest.LogCaptureFixture) -> None:
    model = "xiaomi.vacuum.ov81gl"
    status, docked = DOCKED_STATUS[model]
    with lan_vacuum(FakeLanVacuum(model, properties={**CLEANING[model], status: docked})):
        map_data = (await make_vacuum(model, cleaning_cloud(model)).get_map()).map_data

    assert map_data.path is None
    assert map_path_lines(caplog) == []


# --- the status that says whether the map moves --------------------------------------------------


@pytest.mark.parametrize(
    ("model", "cleaning", "docked"),
    [
        ("xiaomi.vacuum.b108gl", {(2, 1): 4}, {(2, 1): 2}),  # 4 is "Sweeping", was treated as idle (PR #781)
        ("xiaomi.vacuum.ov81gl", {(2, 1): "4.3.3_0016", (2, 2): 4}, {(2, 1): "4.3.3_0016", (2, 2): 9}),
        ("xiaomi.vacuum.ov43gb", {(2, 1): "4.3.3_0016", (2, 2): 16}, {(2, 1): "4.3.3_0016", (2, 2): 2}),
        ("xiaomi.vacuum.e101gb", {(2, 1): "4.1.0_0010", (2, 2): 17}, {(2, 1): "4.1.0_0010", (2, 2): 9}),
        ("xiaomi.vacuum.ov32gl", {(2, 1): "1.2.0_0001", (2, 2): 2}, {(2, 1): "1.2.0_0001", (2, 2): 1}),
        ("xiaomi.vacuum.c101", {(2, 1): 5}, {(2, 1): 4}),
    ],
)
async def test_status_comes_from_the_models_status_property(
    model: str, cleaning: dict, docked: dict
) -> None:
    """The status is 2/2 on most models, where 2/1 is the firmware version (upstream #764)."""
    lan = FakeLanVacuum(model, properties=dict(cleaning))
    with lan_vacuum(lan):
        vacuum = make_vacuum(model, Cloud({}))
        assert [await vacuum.should_update_map() for _ in range(OFF_UPDATES + 2)] == [True] * (OFF_UPDATES + 2)

        lan.properties = dict(docked)
        moving = [await vacuum.should_update_map() for _ in range(OFF_UPDATES + 1)]
    assert moving == [True] * OFF_UPDATES + [False]


async def test_vacuum_unreachable_on_the_lan_cannot_tell_whether_it_moves() -> None:
    """PR #748: a vacuum too busy to answer on the LAN stopped every map download (False)."""
    model = "xiaomi.vacuum.ov21gl"
    lan = FakeLanVacuum(model, reachable=False)
    with lan_vacuum(lan):
        vacuum = make_vacuum(model, Cloud({}))
        assert await vacuum.should_update_map() is None


async def test_status_refused_for_the_token_says_so_instead_of_unreachable() -> None:
    """A wrong token is not "busy or on another network": the update reports the token, and the
    health record says why."""
    model = "xiaomi.vacuum.ov81gl"
    health = HealthRecorder()
    with lan_vacuum(FakeLanVacuum(model, properties=dict(CLEANING[model]), token_refused=True)):
        vacuum = make_vacuum(model, Cloud({}), health)
        with pytest.raises(InvalidDeviceTokenException):
            await vacuum.should_update_map()

    run_state = health.as_dict()["stages"]["run_state"]
    assert (run_state["status"], run_state["reason"]) == ("failed", "invalid_token")
    assert run_state["detail"]["lan_reachable"] is False


# --- which map ------------------------------------------------------------------------------------


@pytest.mark.parametrize("model", CLEANING)
async def test_current_map_through_the_cloud_when_the_lan_does_not_answer(model: str) -> None:
    """Without the LAN the current map was unknown and the update failed ("vacuum unreachable")."""
    lan = FakeLanVacuum(model, properties=dict(CLEANING[model]), reachable=False)
    cloud = cleaning_cloud(model)
    cloud.vacuum = lan
    with lan_vacuum(lan):
        map_data = (await make_vacuum(model, cloud).get_map()).map_data

    assert [call["method"] for call in lan.cloud_calls] == ["get_properties"]

    assert map_data.map_name == "3"
    assert [(p.x, p.y) for p in map_data.path.path[0]] == PATH


async def test_current_map_id_when_the_map_object_name_is_missing() -> None:
    """Upstream #720: map "0" is a deleted map on a vacuum that had several; current-map-id knows."""
    model = "xiaomi.vacuum.ov81gl"
    cloud = cleaning_cloud(model)
    properties = {(2, 2): 1, (10, 6): 3}
    with lan_vacuum(FakeLanVacuum(model, properties=properties)):
        map_data = (await make_vacuum(model, cloud).get_map()).map_data

    assert map_data.map_name == "3"


async def test_vacuum_unreachable_everywhere_is_reported_not_guessed() -> None:
    """No answer from the LAN or the cloud: the update fails as unreachable instead of showing map "0"."""
    model = "xiaomi.vacuum.ov81gl"
    cloud = cleaning_cloud(model)
    cloud.objects["0"] = cloud.objects["3"]
    cloud.vacuum = FakeLanVacuum(model, properties=dict(CLEANING[model]), reachable=False, online=False)
    with lan_vacuum(cloud.vacuum), pytest.raises(VacuumUnreachableException) as failure:
        await make_vacuum(model, cloud).get_map()

    assert cloud.downloaded() == []
    # python-miio's error names the vacuum's address; the integration's own exception does not.
    assert not leaked([str(failure.value), repr(failure.value), "".join(traceback.format_exception(failure.value))])


async def test_last_reported_map_is_kept_when_the_vacuum_stops_answering() -> None:
    """The LAN drops and the cloud has no properties: the map the vacuum last named, not map "0"."""
    model = "xiaomi.vacuum.ov81gl"
    cloud = cleaning_cloud(model)
    cloud.objects["0"] = cloud.objects["3"]
    lan = FakeLanVacuum(model, properties={(2, 2): 2, (10, 1): obj_name("3")})
    cloud.vacuum = lan
    with lan_vacuum(lan):
        vacuum = make_vacuum(model, cloud)
        await vacuum.get_map()
        assert vacuum.lan_reachable is True

        lan.reachable = False
        lan.online = False
        map_data = (await vacuum.get_map()).map_data

    assert map_data.map_name == "3"
    assert cloud.downloaded() == ["3", "3"]
    assert vacuum.lan_reachable is False


@pytest.mark.parametrize("cloud_answers", [True, False], ids=["cloud-fallback", "nothing"])
async def test_lan_reachable_says_whether_the_vacuum_answered_on_the_lan(cloud_answers: bool) -> None:
    """The vacuum_unreachable repair reads `lan_reachable`: False even when the cloud supplied the map."""
    model = "xiaomi.vacuum.ov81gl"
    lan = FakeLanVacuum(model, properties=dict(CLEANING[model]), online=cloud_answers)
    cloud = cleaning_cloud(model)
    cloud.vacuum = lan
    with lan_vacuum(lan):
        vacuum = make_vacuum(model, cloud)
        assert await vacuum.should_update_map() is True
        assert vacuum.lan_reachable is True

        lan.reachable = False
        assert await vacuum.should_update_map() is None
        assert vacuum.lan_reachable is False
        lan.reachable = True
        await vacuum.get_map()
        assert vacuum.lan_reachable is True

        lan.reachable = False
        map_data = (await vacuum.get_map()).map_data  # from the cloud, or the map of the previous answer
        assert map_data.map_name == "3"
        assert vacuum.lan_reachable is False


# Upstream #762: on an H40 the vacuum's objects sit under a uid other than the account's (scrubbed: the
# report's uids are replaced by made-up ones of the same length).
VACUUM_UID = "5550001111"


async def test_map_and_trajectory_come_from_the_path_the_vacuum_reports() -> None:
    """The path was rebuilt with the account's uid, signed fine, and downloaded "404 Object Not Found"."""
    model = "xiaomi.vacuum.ov51gl"
    cloud = cleaning_cloud(model)
    cloud.owner_uid = VACUUM_UID
    lan = FakeLanVacuum(model, properties={
        (2, 1): "4.5.6_0105", (2, 2): 4, (10, 1): obj_name("0", VACUUM_UID),
        (10, 2): obj_name("traj-17", VACUUM_UID), (10, 4): json.dumps({"position": [120, -80, 1571]}),
    })
    cloud.objects["0"] = cloud.objects.pop("3")
    with lan_vacuum(lan):
        map_data = (await make_vacuum(model, cloud).get_map()).map_data

    assert cloud.requested() == [f"{VACUUM_UID}/{DEVICE_ID}/traj-17", f"{VACUUM_UID}/{DEVICE_ID}/0"]
    assert map_data.map_name == "0"
    assert [(p.x, p.y) for p in map_data.path.path[0]] == PATH


async def test_account_path_is_tried_when_the_reported_path_has_no_object() -> None:
    """Never worse than before: if nothing is under the reported uid, the account's path is tried."""
    model = "xiaomi.vacuum.ov81gl"
    cloud = cleaning_cloud(model)
    lan = FakeLanVacuum(model, properties={(2, 2): 1, (10, 1): obj_name("3", VACUUM_UID)})
    with lan_vacuum(lan):
        map_data = (await make_vacuum(model, cloud).get_map()).map_data

    assert cloud.requested() == [f"{VACUUM_UID}/{DEVICE_ID}/3", f"{USER_ID}/{DEVICE_ID}/3"]
    assert map_data.map_name == "3"


async def test_map_name_without_a_path_uses_the_account_path() -> None:
    model = "xiaomi.vacuum.ov81gl"
    cloud = cleaning_cloud(model)
    with lan_vacuum(FakeLanVacuum(model, properties={(2, 2): 1, (10, 1): None, (10, 6): 3})):
        await make_vacuum(model, cloud).get_map()

    assert cloud.requested() == [f"{USER_ID}/{DEVICE_ID}/3"]


async def test_legacy_models_read_the_numeric_map_id() -> None:
    """b106/b112/c10x/e101gl report `cur-map-id` (10/2) as a number."""
    model = "xiaomi.vacuum.c101"
    cloud = Cloud({"5": encrypt_xiaomi_map(fixture_map("map.json"), model, DEVICE_ID)})
    with lan_vacuum(FakeLanVacuum(model, properties={(2, 1): 1, (10, 2): 5})):
        map_data = (await make_vacuum(model, cloud).get_map()).map_data

    assert map_data.map_name == "5"


# --- the property layouts against the MIoT spec ---------------------------------------------------

# Status descriptions during which the robot stands still, so the map cannot change.
STANDING = {"Sleep", "Sleeping", "Idle", "Paused", "Charging", "BreakCharging", "Charged", "Charge Done",
            "Charging Completed", "Upgrade", "Upgrading", "Updating", "Delay", "In The Dry"}
DOCKED = {"Charging", "Charged", "Charge Done", "Charging Completed"}


@pytest.mark.parametrize("model", sorted(MIOT_SPEC))
def test_property_layout_matches_the_miot_spec(model: str) -> None:
    from custom_components.better_xiaomi_cloud_map_extractor.connector.vacuums.xiaomi_miot import layout_for

    spec = MIOT_SPEC[model]
    layout = layout_for(model)

    assert layout.status == tuple(spec["status"])
    assert layout.map_obj_name == tuple_or_none(spec.get("map_obj_name"))
    assert layout.current_map_id == tuple_or_none(spec.get("current_map_id"))
    assert layout.trajectory_obj_name == tuple_or_none(spec.get("trajectory_obj_name"))
    assert layout.vacuum_position == tuple_or_none(spec.get("vacuum_position"))
    values = spec["status_values"]
    # A family shares one list; a value this model does not have never arrives.
    assert {values[str(v)] for v in layout.idle_at if str(v) in values} <= STANDING
    assert {values[str(v)] for v in layout.docked_at} <= DOCKED
    assert "Idle" in {values[str(v)] for v in layout.idle_at if str(v) in values}


# What an edit in the Xiaomi Home app changes, by MIoT spec property name (miot_spec.json `map_edit`).
ROOMS = {"room-information", "room-info"}
ZONES = {"restricted-sweep-areas", "restricted-walls"}


@pytest.mark.parametrize("model", sorted(MIOT_SPEC))
def test_map_signal_reads_the_properties_an_app_edit_changes(model: str) -> None:
    """An idle vacuum's map is downloaded when its map signal changes (connector/__init__.py). A property
    of another kind there (a firmware version, a battery level) would download it every minute; a
    missing rooms or zones property would never show an edit made in the app."""
    from custom_components.better_xiaomi_cloud_map_extractor.connector.vacuums.xiaomi_miot import layout_for

    edit = {name: tuple(prop) for name, prop in MIOT_SPEC[model].get("map_edit", {}).items()}
    layout = layout_for(model)

    assert set(layout.map_signal) <= set(edit.values())
    if layout.map_obj_name is not None:
        assert layout.map_obj_name in layout.map_signal
        assert {edit[name] for name in edit.keys() & (ROOMS | ZONES)} <= set(layout.map_signal)
    if layout.current_map_id is not None:
        assert layout.current_map_id in layout.map_signal
    if "restricted-sweep-areas" in edit:
        assert edit["restricted-sweep-areas"] in layout.map_signal


def test_unknown_model_keeps_the_previous_properties() -> None:
    """A model the spec fixture does not list reads what v3.0.0-alpha-24 read (map 10/1, status 2/1)."""
    from custom_components.better_xiaomi_cloud_map_extractor.connector.vacuums.xiaomi_miot import layout_for

    layout = layout_for("xiaomi.vacuum.zz99gl")

    assert layout.status == (2, 1)
    assert layout.map_obj_name == (10, 1)
    assert layout.current_map_id is None
    assert layout.map_signal == ()  # nothing known to read: the hourly check and the button


def tuple_or_none(value: list[int] | None) -> tuple[int, int] | None:
    return tuple(value) if value else None


# --- what the cloud map itself holds --------------------------------------------------------------


async def parse_fixture(model: str, payload: str) -> Any:
    cloud = Cloud({"3": encrypt_xiaomi_map(payload, model, DEVICE_ID)})
    with lan_vacuum(FakeLanVacuum(model, properties={(2, 2): 1, (10, 1): obj_name("3")})):
        map_data = (await make_vacuum(model, cloud).get_map()).map_data
    return map_data


async def test_rooms_with_room_id_zero_stay_separate() -> None:
    """Upstream #702 / PR #748: the ov21gl gives every room `room_id` 0, and all rooms became one."""
    map_data = await parse_fixture("xiaomi.vacuum.ov21gl", fixture_map("map_room_id_zero.json"))

    assert sorted(room.name for room in map_data.rooms.values()) == ["Hall", "Kitchen"]
    assert sorted(map_data.rooms) == [3, 4]  # the grid ids, which room_attrs use


async def test_rooms_with_a_repeated_room_id_stay_separate() -> None:
    """The same collapse for any repeated `room_id`, not only 0 on every room."""
    payload = json.loads(fixture_map("map.json"))
    for entry in payload["map_room_info"]:
        entry["room_id"] = 7
    payload["room_attrs"] = [{"id": 3, "room_id": 7, "name": "Kitchen"}, {"id": 4, "room_id": 7, "name": "Hall"}]
    map_data = await parse_fixture("xiaomi.vacuum.ov81gl", json.dumps(payload))

    assert sorted(room.name for room in map_data.rooms.values()) == ["Hall", "Kitchen"]


async def test_unique_room_ids_are_kept() -> None:
    """Room ids that are unique are the ids users clean rooms by; they stay as they are."""
    map_data = await parse_fixture("xiaomi.vacuum.ov81gl", fixture_map("map.json"))

    assert {room_id: room.name for room_id, room in map_data.rooms.items()} == {1: "Kitchen", 2: "Hall"}


# Room keys: the `rooms` attribute's keys are the room ids the map card sends back to the vacuum, so they
# must not depend on what one payload happens to contain. A map of four rooms, one per quadrant:
#   grid 3 | grid 4
#   grid 5 | grid 6
FOUR_ROOMS_PIXELS = bytes(
    [255] * 10
    + ([255, 3, 3, 3, 3, 4, 4, 4, 4, 255] * 3)
    + ([255, 5, 5, 5, 5, 6, 6, 6, 6, 255] * 3)
    + [255] * 10
)
TWO_ROOMS_PIXELS = bytes(p if p in (3, 4, 255) else 255 for p in FOUR_ROOMS_PIXELS)
ONE_ROOM_PIXELS = bytes([255] * 10 + [255, 3, 3, 3, 3, 3, 3, 3, 3, 255] * 6 + [255] * 10)


def rooms_map(rooms: list[tuple[int, int]], attrs: list[dict[str, Any]], pixels: bytes = FOUR_ROOMS_PIXELS) -> str:
    """A synthetic map whose `map_room_info` pairs each `(grid_id, room_id)` and whose `room_attrs` are `attrs`."""
    payload = json.loads(fixture_map("map_without_live_data.json"))
    payload["map_data"] = base64.b64encode(zlib.compress(pixels)).decode()
    payload["map_room_info"] = [{"grid_id": g, "room_id": r, "color": i} for i, (g, r) in enumerate(rooms, 1)]
    payload["room_attrs"] = attrs
    return json.dumps(payload)


def bounds(room: Any) -> tuple[float, float, float, float]:
    return room.x0, room.y0, room.x1, room.y1


async def grid_bounds(pixels: bytes = FOUR_ROOMS_PIXELS) -> dict[int, tuple[float, float, float, float]]:
    """Where each grid id's room lies: the same map with every room keyed by its own grid id."""
    grids = sorted(set(pixels) - {255})
    map_data = await parse_fixture("xiaomi.vacuum.ov81gl", rooms_map([(g, g) for g in grids], [], pixels))
    assert sorted(map_data.rooms) == grids
    return {room_id: bounds(room) for room_id, room in map_data.rooms.items()}


def names(map_data: Any) -> dict[int, str | None]:
    return {room_id: room.name for room_id, room in map_data.rooms.items()}


async def test_one_room_with_room_id_zero_keeps_key_zero() -> None:
    """One room with `room_id` 0 on a model other than the ov21gl: keyed 0, as in 1.0.0."""
    map_data = await parse_fixture("xiaomi.vacuum.ov81gl", rooms_map(
        [(3, 0)], [{"id": 3, "room_id": 0, "name": "Living room"}], ONE_ROOM_PIXELS))

    assert names(map_data) == {0: "Living room"}


async def test_ov21gl_one_room_is_keyed_by_grid_id() -> None:
    """The ov21gl's rooms are always keyed by grid id, also on a one-room map (its room ids are all 0)."""
    map_data = await parse_fixture("xiaomi.vacuum.ov21gl", rooms_map(
        [(3, 0)], [{"id": 3, "room_id": 0, "name": "Living room"}], ONE_ROOM_PIXELS))

    assert names(map_data) == {3: "Living room"}


async def test_ov21gl_four_rooms_are_keyed_by_grid_id_on_their_own_geometry() -> None:
    grid = await grid_bounds()
    map_data = await parse_fixture("xiaomi.vacuum.ov21gl", rooms_map(
        [(3, 0), (4, 0), (5, 0), (6, 0)],
        [{"id": 3, "room_id": 0, "name": "Kitchen"}, {"id": 4, "room_id": 0, "name": "Hall"},
         {"id": 5, "room_id": 0, "name": "Bed"}, {"id": 6, "room_id": 0, "name": "Bath"}]))

    assert names(map_data) == {3: "Kitchen", 4: "Hall", 5: "Bed", 6: "Bath"}
    assert {room_id: bounds(room) for room_id, room in map_data.rooms.items()} == grid


async def test_two_rooms_with_the_same_room_id_are_keyed_by_grid_id() -> None:
    """Every entry repeats one room id (two or more rooms): keyed by grid id, names on their own rooms."""
    grid = await grid_bounds(TWO_ROOMS_PIXELS)
    map_data = await parse_fixture("xiaomi.vacuum.ov81gl", rooms_map(
        [(3, 0), (4, 0)], [{"id": 3, "room_id": 0, "name": "Kitchen"}, {"id": 4, "room_id": 0, "name": "Hall"}],
        TWO_ROOMS_PIXELS))

    assert names(map_data) == {3: "Kitchen", 4: "Hall"}
    assert bounds(map_data.rooms[3]) == grid[3]
    assert bounds(map_data.rooms[4]) == grid[4]


async def test_a_partly_repeated_room_id_keeps_the_room_ids_the_vacuum_sends(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Ids 1, 2, 3 and a fourth grid repeating 3: keys stay 1, 2, 3 as in 1.0.0, names on their rooms.

    1.0.2 re-keyed every room by grid id here: key 3 was named "Bed" on the kitchen's geometry and
    4, 5, 6 had no name, so the card sent the vacuum room ids it does not know.
    """
    grid = await grid_bounds()
    map_data = await parse_fixture("xiaomi.vacuum.ov81gl", rooms_map(
        [(3, 1), (4, 2), (5, 3), (6, 3)],
        [{"room_id": 1, "name": "Kitchen"}, {"room_id": 2, "name": "Hall"}, {"room_id": 3, "name": "Bed"}]))

    assert sorted(map_data.rooms) == [1, 2, 3]
    assert map_data.rooms[1].name == "Kitchen"
    assert bounds(map_data.rooms[1]) == grid[3]
    assert map_data.rooms[2].name == "Hall"
    assert bounds(map_data.rooms[2]) == grid[4]
    assert map_data.rooms[3].name == "Bed"
    assert bounds(map_data.rooms[3]) in (grid[5], grid[6])
    assert any("xiaomi.vacuum.ov81gl" in r.getMessage() and "room id" in r.getMessage() for r in integration_records(caplog))


async def test_named_rooms_and_two_rooms_with_room_id_zero_keep_their_room_ids() -> None:
    """Named rooms 1 and 2 plus two rooms with 0: keys 1, 2, 0 as in 1.0.0, not four unnamed grid ids."""
    grid = await grid_bounds()
    map_data = await parse_fixture("xiaomi.vacuum.ov81gl", rooms_map(
        [(3, 1), (4, 2), (5, 0), (6, 0)],
        [{"id": 3, "room_id": 1, "name": "Kitchen"}, {"id": 4, "room_id": 2, "name": "Hall"}]))

    assert sorted(map_data.rooms) == [0, 1, 2]
    assert map_data.rooms[1].name == "Kitchen"
    assert bounds(map_data.rooms[1]) == grid[3]
    assert map_data.rooms[2].name == "Hall"
    assert bounds(map_data.rooms[2]) == grid[4]


async def test_partly_repeated_room_ids_are_logged_once_per_vacuum(caplog: pytest.LogCaptureFixture) -> None:
    model = "xiaomi.vacuum.ov81gl"
    cloud = Cloud({"3": encrypt_xiaomi_map(rooms_map([(3, 1), (4, 2), (5, 3), (6, 3)], []), model, DEVICE_ID)})
    with lan_vacuum(FakeLanVacuum(model, properties={(2, 2): 1, (10, 1): obj_name("3")})):
        vacuum = make_vacuum(model, cloud)
        await vacuum.get_map()
        await vacuum.get_map()

    logged = [r for r in integration_records(caplog) if model in r.getMessage() and "room id" in r.getMessage()]
    assert len(logged) == 1
    assert logged[0].levelno == logging.DEBUG


async def test_live_path_mostly_outside_the_map_is_dropped(caplog: pytest.LogCaptureFixture) -> None:
    """The trajectory decoder scans for marker bytes (confirmed on the S20+ only): a record layout it
    misreads gives points far outside the map, which must not be drawn or exposed as `path`."""
    model = "xiaomi.vacuum.ov81gl"
    garbage = [(-100, -50), (90_000, 40_000), (-70_000, 120_000), (500_000, -300_000)]
    cloud = cleaning_cloud(model, **{"traj-17": encode_trajectory(garbage)})
    with lan_vacuum(FakeLanVacuum(model, properties=dict(CLEANING[model]))):
        map_data = (await make_vacuum(model, cloud).get_map()).map_data

    assert map_data.path is None
    position = map_data.vacuum_position
    assert (position.x, position.y) == (120, -80)  # the position property is not the path
    assert any("path" in r.getMessage() and r.levelno == logging.DEBUG for r in integration_records(caplog))


async def test_live_path_with_a_few_points_outside_the_map_is_kept() -> None:
    model = "xiaomi.vacuum.ov81gl"
    points = [(-100, -50), (0, 0), (120, -80), (900, 0)]
    cloud = cleaning_cloud(model, **{"traj-17": encode_trajectory(points)})
    with lan_vacuum(FakeLanVacuum(model, properties=dict(CLEANING[model]))):
        map_data = (await make_vacuum(model, cloud).get_map()).map_data

    assert [(p.x, p.y) for p in map_data.path.path[0]] == points


async def test_no_go_and_no_mop_zones_and_virtual_walls() -> None:
    """Upstream #739 / PR #748: `fb_regions` with `fb_point` and `fb_walls` were not drawn (S40, 5 Pro)."""
    map_data = await parse_fixture("xiaomi.vacuum.ov81gl", fixture_map("map_forbidden_areas.json"))

    assert [a.as_list() for a in map_data.no_go_areas] == [[-200, -150, -100, -150, -100, -50, -200, -50]]
    assert [a.as_list() for a in map_data.no_mopping_areas] == [[100, 50, 200, 50, 200, 150, 100, 150]]
    assert [w.as_list() for w in map_data.walls] == [[0, -150, 0, 150]]


async def test_room_key_rule_is_logged_correctly_once_per_rule(caplog: pytest.LogCaptureFixture) -> None:
    """Each rule logs once per vacuum with what really happens; the ov21gl is re-keyed even when
    some of its ids repeat, and a model outside the quirk set re-keyed by the general rule says so."""
    caplog.set_level(logging.DEBUG)
    for model, rooms in [
        ("xiaomi.vacuum.ov21gl", [(3, 1), (4, 0), (5, 0), (6, 0)]),
        ("xiaomi.vacuum.ov21cn", [(3, 0), (4, 0)]),
    ]:
        cloud = Cloud({"3": encrypt_xiaomi_map(rooms_map(rooms, []), model, DEVICE_ID)})
        with lan_vacuum(FakeLanVacuum(model, properties={(2, 2): 1, (10, 1): obj_name("3")})):
            vacuum = make_vacuum(model, cloud)
            await vacuum.get_map()
            await vacuum.get_map()

    ov21gl = [m for m in integration_messages(caplog) if "ov21gl" in m and "room" in m]
    assert len(ov21gl) == 1 and "keeping" not in ov21gl[0] and "grid id" in ov21gl[0]
    ov21cn = [m for m in integration_messages(caplog) if "ov21cn" in m and "room" in m]
    assert len(ov21cn) == 1 and "grid id" in ov21cn[0]


async def test_room_key_log_is_not_used_up_while_debug_is_off(caplog: pytest.LogCaptureFixture) -> None:
    model = "xiaomi.vacuum.ov81gl"
    cloud = Cloud({"3": encrypt_xiaomi_map(rooms_map([(3, 1), (4, 2), (5, 3), (6, 3)], []), model, DEVICE_ID)})
    with lan_vacuum(FakeLanVacuum(model, properties={(2, 2): 1, (10, 1): obj_name("3")})):
        vacuum = make_vacuum(model, cloud)
        caplog.set_level(logging.INFO)
        await vacuum.get_map()
        caplog.set_level(logging.DEBUG)
        await vacuum.get_map()

    assert [r for r in integration_records(caplog) if model in r.getMessage() and "room id" in r.getMessage()]


@pytest.mark.parametrize(
    ("value", "position"),
    [
        ('{"position": [1200, -800, 1571]}', {"x": 1200, "y": -800, "yaw": 1.571}),
        ('{"position": [1200.5, -800]}', {"x": 1200.5, "y": -800, "yaw": 0}),
        ('{"position": [true, -800, 1571]}', None),
        ('{"position": [1200, -800, false]}', None),
        ('{"position": [1100, -800, 0]}', None),
        ('{"position": [0, 0, 0]}', None),
        ('{"position": [1200]}', None),
        ("not json", None),
    ],
    ids=["ints", "float-no-yaw", "bool-x", "bool-yaw", "unknown", "origin", "short", "text"],
)
def test_vacuum_position_reads_numbers_only(value: str, position: dict[str, Any] | None) -> None:
    """A JSON boolean is no coordinate (Python counts `True` as an int)."""
    from custom_components.better_xiaomi_cloud_map_extractor.connector.vacuums.xiaomi_miot import vacuum_position

    assert vacuum_position(value) == position


@pytest.mark.parametrize(
    ("paths", "shape"),
    [
        ([[1, 2], [3, 4]], '"paths": a list of 2 lists of 2 numbers'),
        ([[True, 2.5]], '"paths": a list of 1 lists of 2 bool/numbers'),
        ([True, False], '"paths": a list of 2 bool items'),
        ([2.5, 1], '"paths": a list of 2 numbers'),
    ],
    ids=["pairs", "bool-in-pair", "bools", "floats"],
)
def test_map_path_shape_tells_booleans_from_numbers(paths: Any, shape: str) -> None:
    from custom_components.better_xiaomi_cloud_map_extractor.connector.vacuums.xiaomi_miot import describe_map_paths

    assert describe_map_paths({"paths": paths}) == shape
