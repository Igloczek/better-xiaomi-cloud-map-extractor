"""Dreame map decoding with the real vacuum-map-parser-dreame.

Maps are built by tests/dreame_map.py the way the vacuums upload them. Upstream #450, #757 and
#772: a dreame.vacuum.md1808 serves an AES-encrypted map, which the integration fed straight into
zlib ("incorrect header check", shown as an unknown error). Its IV comes from its Xiaomi Home plugin
and the key of its saved map from the cloud's object-name history.
"""

from __future__ import annotations

import json
import struct
from typing import Any

import base64
import logging
import zlib
from unittest.mock import MagicMock

from unittest.mock import AsyncMock

import pytest
from miio.exceptions import DeviceException
from vacuum_map_parser_base.config.color import ColorsPalette
from vacuum_map_parser_base.config.drawable import Drawable
from vacuum_map_parser_base.config.image_config import ImageConfig
from vacuum_map_parser_base.config.size import Sizes
from vacuum_map_parser_base.map_data import Point
from vacuum_map_parser_dreame.map_data_parser import DreameMapDataParser

from custom_components.better_xiaomi_cloud_map_extractor.connector.utils.exceptions import (
    EncryptedMapUnsupportedException,
    FailedConnectionException,
    FailedMapDownloadException,
    FailedMapParseException,
    MapNotUploadedException,
    SessionExpiredException,
    SessionRefusedException,
)
from custom_components.better_xiaomi_cloud_map_extractor.connector.vacuums.base.model import VacuumConfig
from custom_components.better_xiaomi_cloud_map_extractor.connector.vacuums.vacuum_dreame import (
    DreameCloudVacuum,
    saved_map_from_history,
)
from custom_components.better_xiaomi_cloud_map_extractor.connector.health import HealthRecorder
from custom_components.better_xiaomi_cloud_map_extractor.connector.xiaomi_cloud.api import ApiReply, FileDownload
from custom_components.better_xiaomi_cloud_map_extractor.connector.xiaomi_cloud.client import (
    XiaomiCloudClient,
    XiaomiCloudDeviceInfo,
)

from .const import TOKEN
from .dreame_map import (
    MD1808_IV,
    P_FRAME,
    UNKNOWN_IV_ENCRYPTED_MAP,
    build_frame,
    encrypted_map,
    object_name_history,
    plain_map,
)
from .log_secrets import assert_no_secrets

DEVICE_ID = "100000001"
MD1808 = "dreame.vacuum.md1808"
# A Dreame model whose IV is in no table: its encrypted map cannot be opened.
UNKNOWN_IV_MODEL = "dreame.vacuum.made-up"
ENCRYPTED_MODEL = "dreame.vacuum.r2209"
MAP_KEY = "made-up-dreame-map-key"


def dreame(
    model: str, enc_key: str | None = None, drawables: list[Drawable] | None = None,
    health: HealthRecorder | None = None,
) -> DreameCloudVacuum:
    device_info = XiaomiCloudDeviceInfo(
        device_id=DEVICE_ID, name="Vacuum", model=model, token=TOKEN, spec_type="", local_ip="192.0.2.10",
        mac="aa:bb:cc:dd:ee:01", server="de", home_id=1, user_id=1,
    )
    config = VacuumConfig(
        client=MagicMock(spec=XiaomiCloudClient), device_info=device_info, server="de", device_id=DEVICE_ID,
        host="192.0.2.10", token=TOKEN, model=model,
        palette=ColorsPalette(), drawables=drawables or [], image_config=ImageConfig(), sizes=Sizes({}), texts=[],
        health=health,
    )
    vacuum = DreameCloudVacuum(config)
    vacuum._enc_key = enc_key
    return vacuum


def test_unencrypted_map_is_drawn() -> None:
    data = dreame("dreame.vacuum.p2008").decode_and_parse(plain_map(build_frame(width=3, height=2)))

    assert (data.image.dimensions.width, data.image.dimensions.height) == (3, 2)


def test_encrypted_map_with_its_key_is_drawn() -> None:
    raw = encrypted_map(build_frame(), MAP_KEY, DreameMapDataParser.IVs[ENCRYPTED_MODEL])

    data = dreame(ENCRYPTED_MODEL, MAP_KEY).decode_and_parse(raw)

    assert data.image is not None


def test_unknown_iv_fixture_has_the_shape_of_the_reported_map() -> None:
    """The fixture has the shape of the map attached to upstream #450: standard base64, whole AES
    blocks, no zlib header."""
    text = UNKNOWN_IV_ENCRYPTED_MAP.read_bytes()
    raw = base64.b64decode(text, validate=True)

    assert b"\n" not in text and len(raw) % 16 == 0 and raw[0] != 0x78
    with pytest.raises(zlib.error, match="incorrect header check"):
        zlib.decompress(raw)


def test_encrypted_map_of_a_model_without_a_known_iv_says_it_cannot_be_decrypted(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Upstream #450: "incorrect header check" became an unknown error. The failure says the map is
    encrypted and names the model, and logs no map content."""
    caplog.set_level(logging.DEBUG)

    with pytest.raises(EncryptedMapUnsupportedException) as failure:
        dreame(UNKNOWN_IV_MODEL).decode_and_parse(UNKNOWN_IV_ENCRYPTED_MAP.read_bytes())

    assert failure.value.model == UNKNOWN_IV_MODEL
    assert UNKNOWN_IV_MODEL in str(failure.value) and "encrypted" in str(failure.value)
    assert_no_secrets(caplog, {"map key": "made-up-md1808-map-key",
                               "map": UNKNOWN_IV_ENCRYPTED_MAP.read_text()[:24]}, str(failure.value))


def test_md1808_map_with_its_key_is_drawn(caplog: pytest.LogCaptureFixture) -> None:
    """Upstream #450, #757, #772: the md1808 map opens with the IV of its Xiaomi Home plugin and the key
    that comes with its object name, and the key stays out of the log."""
    caplog.set_level(logging.DEBUG)
    raw = encrypted_map(build_frame(width=40, height=30), MAP_KEY, MD1808_IV)

    data = dreame(MD1808, MAP_KEY).decode_and_parse(raw)

    assert (data.image.dimensions.width, data.image.dimensions.height) == (40, 30)
    assert_no_secrets(caplog, {"map key": MAP_KEY})


def test_md1808_map_with_the_wrong_key_is_a_parse_failure() -> None:
    """md1808 is no longer a model whose map cannot be decrypted: a key that does not open the map is a
    map that could not be read, retried on the next update."""
    raw = encrypted_map(build_frame(), MAP_KEY, MD1808_IV)

    with pytest.raises(FailedMapParseException) as failure:
        dreame(MD1808, "another-made-up-key").decode_and_parse(raw)

    assert not isinstance(failure.value, EncryptedMapUnsupportedException)


async def test_md1808_map_name_and_key_come_from_the_newest_saved_map() -> None:
    """The md1808 answers no map request with its object name: the newest saved map (slot 1, an I-frame)
    and its key come from the cloud's history of property 23/3, newest first. Slot 0 holds P-frames."""
    vacuum = dreame(MD1808)
    vacuum._client.get_api_url = MagicMock(return_value="https://de.api.io.mi.com/app")
    vacuum._client.execute_api_call_encrypted = AsyncMock(return_value=object_name_history(
        ("0", "made-up-p-frame-key"), ("1", MAP_KEY), ("1", "made-up-older-key"),
    ))

    assert await vacuum.get_map_name() == "1"
    assert vacuum._enc_key == MAP_KEY

    url, params = vacuum._client.execute_api_call_encrypted.call_args.args
    assert url == "https://de.api.io.mi.com/app/user/get_user_device_data"
    request = json.loads(params["data"])
    assert {k: request[k] for k in ("did", "key", "type")} == {"did": DEVICE_ID, "key": "23.3", "type": "prop"}
    assert request["time_end"] > request["time_start"]


NO_SAVED_MAP = {
    "no answer": None,
    "an error": {"code": -1, "message": "error"},
    "empty history": object_name_history(),
    "only P-frames": object_name_history(("0", "made-up-p-frame-key")),
    "no key": {"result": [{"value": json.dumps(["1/100000001/1"])}]},
    "not JSON": {"result": [{"value": "not json"}, {"time": 1}]},
}


@pytest.mark.parametrize("response", NO_SAVED_MAP.values(), ids=NO_SAVED_MAP.keys())
def test_history_without_a_saved_map_gives_no_map_name(response: object) -> None:
    """No usable saved map in the history: no map name, so the download is retried on the next update."""
    assert saved_map_from_history(response) is None


def test_encrypted_model_with_the_wrong_key_is_a_parse_failure() -> None:
    """A model whose IV is known got a key that does not open the map: not "cannot decrypt this model"."""
    raw = encrypted_map(build_frame(), MAP_KEY, DreameMapDataParser.IVs[ENCRYPTED_MODEL])

    with pytest.raises(FailedMapParseException) as failure:
        dreame(ENCRYPTED_MODEL, "another-made-up-key").decode_and_parse(raw)

    assert not isinstance(failure.value, EncryptedMapUnsupportedException)


BROKEN_MAPS = {
    "not base64": b"not*base64*at*all!",
    "truncated zlib": plain_map(build_frame())[:12],
    "P-frame": plain_map(build_frame()[:4] + bytes([80]) + build_frame()[5:]),
    "too short for a header": plain_map(b"\x00" * 10),
    "image without its JSON": plain_map(build_frame()[:27 + 4] + b"{not json"),
}


@pytest.mark.parametrize("raw", BROKEN_MAPS.values(), ids=BROKEN_MAPS.keys())
def test_unreadable_map_is_a_parse_failure(raw: bytes) -> None:
    """Every map the parser cannot read is a map parse failure ("retried on the next update"), never an
    unknown error from inside the parser."""
    with pytest.raises(FailedMapParseException):
        dreame("dreame.vacuum.p2008").decode_and_parse(raw)


async def test_map_name_request_after_an_answer_without_a_time_stays_json() -> None:
    """The vacuum answers with no map and no time: the next request still sends valid JSON."""
    vacuum = dreame(ENCRYPTED_MODEL)
    vacuum._client.call_device_rpc = AsyncMock(return_value={"result": {"out": [{"value": ""}]}})

    assert await vacuum.get_map_name() is None
    assert await vacuum.get_map_name() is None

    sent = vacuum._client.call_device_rpc.call_args.kwargs["parameters"]["in"][0]["value"]
    json.loads(sent)


async def test_map_view_model_off_the_lan_logs_no_address(caplog: pytest.LogCaptureFixture) -> None:
    """python-miio names the vacuum's address in its errors; users paste debug logs into public issues."""
    caplog.set_level(logging.DEBUG)
    vacuum = dreame("dreame.vacuum.p2008")
    vacuum._dreame_vacuum = MagicMock()
    vacuum._dreame_vacuum.call_action.side_effect = DeviceException("Unable to discover the device 192.0.2.10")
    vacuum._client.call_device_rpc = AsyncMock(return_value=None)

    await vacuum.get_map_name()

    assert "Error while calling map_view (DeviceException)" in caplog.text
    assert "192.0.2.10" not in caplog.text


@pytest.mark.parametrize("value", ["no-slashes,key", "robomap/123", "a/b/name"], ids=["no-slashes", "short-path", "no-key"])
async def test_map_name_answer_in_an_unexpected_shape_gives_no_map_name(value: str) -> None:
    """An answer without the `<a>/<b>/<name>,<key>` shape is "no map yet", recorded, never IndexError."""
    from custom_components.better_xiaomi_cloud_map_extractor.connector.health import HealthRecorder

    vacuum = dreame(ENCRYPTED_MODEL)
    vacuum._health = HealthRecorder()
    vacuum._client.call_device_rpc = AsyncMock(
        return_value={"result": {"out": [{"value": ""}, {"value": value}]}}
    )

    assert await vacuum.get_map_name() is None
    stage = vacuum._health.as_dict()["stages"]["map_name"]
    assert (stage["status"], stage["reason"]) == ("failed", "unexpected_map_key")


async def test_md1808_run_state_comes_from_the_cloud() -> None:
    """The md1808 reports its status on MIoT 3/2, like the mc1808: 6 Charging is idle, 1 Sweeping moves."""
    vacuum = dreame(MD1808)
    vacuum._client.get_api_url = MagicMock(return_value="https://de.api.io.mi.com/app")
    status = 6

    async def rpc(url: str, params: dict) -> dict:
        assert url == f"https://de.api.io.mi.com/app/v2/home/rpc/{DEVICE_ID}"
        assert json.loads(params["data"]) == {
            "method": "get_properties", "params": [{"did": DEVICE_ID, "siid": 3, "piid": 2}],
        }
        return {"code": 0, "result": [{"did": DEVICE_ID, "siid": 3, "piid": 2, "code": 0, "value": status}]}

    vacuum._client.execute_api_call_encrypted = AsyncMock(side_effect=rpc)

    # The first OFF_UPDATES idle reads still download, so the map after a clean shows.
    assert [await vacuum.should_update_map() for _ in range(4)] == [True, True, True, False]
    assert vacuum._run_state.is_moving is False
    status = 1
    assert await vacuum.should_update_map() is True
    assert vacuum._run_state.is_moving is True


def _md1808_cloud(
    vacuum: DreameCloudVacuum,
    *,
    run_state: int,
    history: dict | None,
    slots: dict[str, bytes | None],
    action_error: Exception | None = None,
    action_answer: dict | None = None,
    url_errors: dict[str, Exception] | None = None,
) -> dict[str, list]:
    """A mocked Xiaomi cloud for an md1808; returns the calls it received, by kind. `calls["run_state"][0]`
    is the run state the cloud reports; a test changes it when the vacuum starts or stops."""
    calls: dict[str, list] = {"action": [], "history": [], "downloads": [], "run_state": [run_state]}
    vacuum._client.get_api_url = MagicMock(return_value="https://de.api.io.mi.com/app")

    async def call_api(url: str, params: dict) -> ApiReply:
        """As the client answers: the decrypted reply, or no result and the code of a plain error."""
        if url.endswith(f"/v2/home/rpc/{DEVICE_ID}"):
            return ApiReply({"code": 0, "result": [
                {"did": DEVICE_ID, "siid": 3, "piid": 2, "code": 0, "value": calls["run_state"][0]},
            ]})
        if url.endswith("/v2/miotspec/action"):
            calls["action"].append(json.loads(params["data"]))
            if action_error is not None:
                raise action_error
            answer = action_answer if action_answer is not None else {"code": 0, "result": {"code": 0}}
            return ApiReply(answer) if "result" in answer else ApiReply(None, answer.get("code"))
        if url.endswith("/user/get_user_device_data"):
            calls["history"].append(json.loads(params["data"]))
            return ApiReply(history)
        assert url.endswith("/v2/home/get_interim_file_url"), url
        slot = json.loads(params["data"])["obj_name"].rsplit("/", 1)[-1]
        if url_errors and slot in url_errors:
            raise url_errors[slot]
        return ApiReply({"code": 0, "result": {"url": f"https://maps.example.com/{slot}"}})

    async def encrypted(url: str, params: dict) -> Any:
        return (await call_api(url, params)).result

    async def download(url: str | None) -> FileDownload:
        if url is None:
            return FileDownload(None)
        slot = url.rsplit("/", 1)[-1]
        calls["downloads"].append(slot)
        data = slots.get(slot)
        return FileDownload(data, http_status=None if data is not None else 404)

    vacuum._client.execute_api_call_encrypted = AsyncMock(side_effect=encrypted)
    vacuum._client.call_api = AsyncMock(side_effect=call_api)
    vacuum._client.download_file = AsyncMock(side_effect=download)
    return calls


async def test_md1808_docked_draws_the_saved_map_without_a_live_request() -> None:
    """Docked, the md1808 draws its saved slot-1 map and sends no live map request (A 23.1)."""
    vacuum = dreame(MD1808)
    saved_raw = encrypted_map(build_frame(width=12, height=8), MAP_KEY, MD1808_IV)
    calls = _md1808_cloud(
        vacuum, run_state=6, history=object_name_history(("0", "made-up-live-key"), ("1", MAP_KEY)),
        slots={"1": saved_raw},
    )

    await vacuum.should_update_map()
    download = await vacuum.get_map()

    assert calls["action"] == []
    assert calls["downloads"] == ["1"]
    assert download.map_data.map_name == "1"
    assert (download.map_data.image.dimensions.width, download.map_data.image.dimensions.height) == (12, 8)
    assert download.raw_map_data == saved_raw


async def test_md1808_cleaning_draws_a_live_i_frame(caplog: pytest.LogCaptureFixture) -> None:
    """Cleaning, the md1808 is asked for a live I-frame (A 23.1); one in slot 0 is drawn as it is. The map
    keeps its saved map's name; `enc_key` is the key of the live frame returned."""
    caplog.set_level(logging.DEBUG)
    live_key = "made-up-live-iframe-key"
    live_raw = encrypted_map(
        build_frame(map_id=7, width=20, height=15, frame_id=42, vacuum_position=(350, -150, 90)), live_key, MD1808_IV,
    )
    saved_raw = encrypted_map(build_frame(map_id=1, width=10, height=10), MAP_KEY, MD1808_IV)
    vacuum = dreame(MD1808, drawables=[Drawable.VACUUM_POSITION])
    calls = _md1808_cloud(
        vacuum, run_state=1, history=object_name_history(("0", live_key), ("1", MAP_KEY)),
        slots={"0": live_raw, "1": saved_raw},
    )

    assert await vacuum.should_update_map() is True
    download = await vacuum.get_map()

    assert calls["action"] == [{
        "params": {"did": DEVICE_ID, "siid": 23, "aiid": 1, "in": [{"piid": 2, "value": '{"frame_type":"I"}'}]},
    }]
    assert calls["downloads"] == ["0"]
    data = download.map_data
    assert data.map_name == "1"
    vacuum.map_shown()
    assert vacuum.additional_data()["enc_key"] == live_key  # the key of the map file shown
    assert (data.image.dimensions.width, data.image.dimensions.height) == (20, 15)
    assert data.vacuum_position == Point(350, -150, 90)
    assert download.raw_map_data == live_raw
    assert download.timings.total_ms > 0
    assert_no_secrets(caplog, {"live key": live_key, "saved key": MAP_KEY})


async def test_md1808_cleaning_draws_a_live_p_frame_pose_on_the_saved_map(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A live slot-0 P-frame carries the robot pose only: it is drawn on the saved slot-1 map, which is
    downloaded once while its key stays the same."""
    caplog.set_level(logging.DEBUG)
    p1_key, p2_key = "made-up-pframe-key-1", "made-up-pframe-key-2"
    saved_raw = encrypted_map(build_frame(map_id=1, width=16, height=12), MAP_KEY, MD1808_IV)
    p1_raw = encrypted_map(
        build_frame(map_id=1, frame_id=5, frame_type=P_FRAME, vacuum_position=(120, -80, 90)), p1_key, MD1808_IV,
    )
    p2_raw = encrypted_map(
        build_frame(map_id=1, frame_id=6, frame_type=P_FRAME, vacuum_position=(240, -40, 180)), p2_key, MD1808_IV,
    )
    vacuum = dreame(MD1808, drawables=[Drawable.VACUUM_POSITION])
    slots: dict[str, bytes | None] = {"0": p1_raw, "1": saved_raw}
    history = object_name_history(("0", p1_key), ("1", MAP_KEY))
    calls = _md1808_cloud(vacuum, run_state=1, history=history, slots=slots)

    assert await vacuum.should_update_map() is True
    first = (await vacuum.get_map()).map_data

    assert first.vacuum_position == Point(120, -80, 90)
    assert (first.image.dimensions.width, first.image.dimensions.height) == (16, 12)
    assert calls["downloads"] == ["0", "1"]

    slots["0"] = p2_raw
    history["result"] = object_name_history(("0", p2_key), ("1", MAP_KEY))["result"]
    second = (await vacuum.get_map()).map_data

    assert second.vacuum_position == Point(240, -40, 180)
    assert calls["downloads"] == ["0", "1", "0"]
    assert_no_secrets(caplog, {"p1 key": p1_key, "p2 key": p2_key, "saved key": MAP_KEY})
    # Where the robot is indoors is drawn on the map, never logged by the integration.
    ours = [r.getMessage() for r in caplog.records if r.name.startswith("custom_components.")]
    assert not [m for m in ours if "120" in m or "240" in m]


@pytest.mark.parametrize(
    ("action_error", "history_entries", "slot0_data", "reason"),
    [
        (RuntimeError("refused"), (("0", "made-up-live-key"), ("1", MAP_KEY)), None, "live_download_failed"),
        (None, (("1", MAP_KEY),), None, "no_live_frame"),
        (None, (("0", "made-up-live-key"), ("1", MAP_KEY)), b"not-valid-base64***", "live_unpack_failed"),
    ],
    ids=["request_refused_and_no_slot0_file", "no_slot0_in_history", "unreadable_slot0"],
)
async def test_md1808_cleaning_without_a_usable_live_frame_draws_the_saved_map(
    action_error: Exception | None,
    history_entries: tuple[tuple[str, str], ...],
    slot0_data: bytes | None,
    reason: str,
) -> None:
    """No usable live frame while cleaning: the saved slot-1 map is drawn, the history is read once, and
    Download diagnostics records why."""
    saved_raw = encrypted_map(build_frame(width=14, height=10), MAP_KEY, MD1808_IV)
    health = HealthRecorder()
    vacuum = dreame(MD1808, health=health)
    calls = _md1808_cloud(
        vacuum, run_state=1, history=object_name_history(*history_entries),
        slots={"0": slot0_data, "1": saved_raw}, action_error=action_error,
    )

    assert await vacuum.should_update_map() is True
    download = await vacuum.get_map()

    assert download.map_data.map_name == "1"
    assert (download.map_data.image.dimensions.width, download.map_data.image.dimensions.height) == (14, 10)
    assert download.raw_map_data == saved_raw
    assert len(calls["history"]) == 1
    live = health.as_dict()["stages"]["live_position"]
    assert (live["status"], live["reason"]) == ("degraded", reason)


LIVE_KEY = "made-up-live-key"
SAVED_I_FRAME = encrypted_map(build_frame(width=14, height=10), MAP_KEY, MD1808_IV)
LIVE_P_FRAME = encrypted_map(build_frame(frame_type=P_FRAME, vacuum_position=(1, 2, 3)), LIVE_KEY, MD1808_IV)
LIVE_I_FRAME = encrypted_map(build_frame(width=4, height=4, vacuum_position=(1, 2, 3)), LIVE_KEY, MD1808_IV)
# Live frames that cannot be drawn, by the reason recorded, and what the update then does: the saved map
# is drawn (None), or the update fails as the saved map alone would.
UNDRAWABLE_LIVE_FRAMES = {
    "empty history": ((), {}, "no_live_frame", MapNotUploadedException),
    "short frame": (
        (("0", LIVE_KEY), ("1", MAP_KEY)),
        {"0": encrypted_map(bytes(10), LIVE_KEY, MD1808_IV), "1": SAVED_I_FRAME},
        "live_header_too_short", None,
    ),
    "unknown frame type": (
        (("0", LIVE_KEY), ("1", MAP_KEY)),
        {"0": encrypted_map(build_frame(frame_type=99), LIVE_KEY, MD1808_IV), "1": SAVED_I_FRAME},
        "live_frame_type_unsupported", None,
    ),
    "P-frame without a saved map": (
        (("0", LIVE_KEY),), {"0": LIVE_P_FRAME}, "no_saved_frame_for_p_frame", MapNotUploadedException,
    ),
    "P-frame, saved map not downloaded": (
        (("0", LIVE_KEY), ("1", MAP_KEY)), {"0": LIVE_P_FRAME, "1": None},
        "no_saved_frame_for_p_frame", FailedMapDownloadException,
    ),
    "P-frame, saved map unreadable": (
        (("0", LIVE_KEY), ("1", MAP_KEY)), {"0": LIVE_P_FRAME, "1": b"not-valid-base64***"},
        "no_saved_frame_for_p_frame", FailedMapParseException,
    ),
    "P-frame, saved map is a P-frame": (
        (("0", LIVE_KEY), ("1", MAP_KEY)),
        {"0": LIVE_P_FRAME, "1": encrypted_map(build_frame(frame_type=P_FRAME), MAP_KEY, MD1808_IV)},
        "no_saved_frame_for_p_frame", FailedMapParseException,
    ),
}


@pytest.mark.parametrize(
    ("history_entries", "slots", "reason", "failure"),
    UNDRAWABLE_LIVE_FRAMES.values(),
    ids=UNDRAWABLE_LIVE_FRAMES.keys(),
)
async def test_md1808_live_frame_that_cannot_be_drawn_says_why(
    history_entries: tuple[tuple[str, str], ...],
    slots: dict[str, bytes | None],
    reason: str,
    failure: type[Exception] | None,
) -> None:
    """A live frame that cannot be drawn never fails the update by itself: the saved map is drawn when
    it can be, and Download diagnostics names why the live frame was not."""
    health = HealthRecorder()
    vacuum = dreame(MD1808, health=health)
    _md1808_cloud(vacuum, run_state=1, history=object_name_history(*history_entries), slots=slots)
    assert await vacuum.should_update_map() is True

    if failure is None:
        download = await vacuum.get_map()
        assert download.raw_map_data == SAVED_I_FRAME
    else:
        with pytest.raises(failure):
            await vacuum.get_map()

    live = health.as_dict()["stages"]["live_position"]
    assert (live["status"], live["reason"]) == ("degraded", reason)
    assert live["detail"]["fallback"] == "saved_map"
    assert all(isinstance(value, (str, int)) for value in live["detail"].values())


@pytest.mark.parametrize("parsed", [ValueError("broken frame"), None], ids=["parser_raises", "nothing_parsed"])
async def test_md1808_live_frame_the_parser_cannot_draw_falls_back_to_the_saved_map(
    monkeypatch: pytest.MonkeyPatch, parsed: Exception | None,
) -> None:
    """A live frame the parser fails on, or parses to nothing, falls back to the saved map."""
    health = HealthRecorder()
    vacuum = dreame(MD1808, health=health)
    live_raw = encrypted_map(build_frame(width=3, height=3), LIVE_KEY, MD1808_IV)
    _md1808_cloud(
        vacuum, run_state=1, history=object_name_history(("0", LIVE_KEY), ("1", MAP_KEY)),
        slots={"0": live_raw, "1": SAVED_I_FRAME},
    )
    parse = vacuum.map_data_parser.parse
    calls = 0

    def first_parse_fails(frame: bytes) -> Any:
        nonlocal calls
        calls += 1
        if calls > 1:
            return parse(frame)
        if parsed is not None:
            raise parsed
        return None

    monkeypatch.setattr(vacuum.map_data_parser, "parse", first_parse_fails)
    assert await vacuum.should_update_map() is True

    download = await vacuum.get_map()

    assert download.raw_map_data == SAVED_I_FRAME
    live = health.as_dict()["stages"]["live_position"]
    assert (live["status"], live["reason"]) == ("degraded", "live_parse_failed")


async def test_md1808_long_clean_keeps_the_saved_map_when_it_leaves_the_history() -> None:
    """The cloud answers the newest 10 uploads of 23/3. A clean uploads a live frame every few seconds, so
    the saved slot-1 map soon drops out of that answer: the last saved map seen is still the newest one,
    so live P-frames keep being drawn on it and, back to the saved map, it is still named."""
    health = HealthRecorder()
    vacuum = dreame(MD1808, health=health)
    history = object_name_history(("0", LIVE_KEY), ("1", MAP_KEY))
    slots: dict[str, bytes | None] = {"0": LIVE_P_FRAME, "1": SAVED_I_FRAME}
    calls = _md1808_cloud(vacuum, run_state=1, history=history, slots=slots)
    assert await vacuum.should_update_map() is True
    await vacuum.get_map()

    later_keys = [f"made-up-live-key-{n}" for n in range(10)]
    history["result"] = object_name_history(*(("0", key) for key in later_keys))["result"]
    slots["0"] = encrypted_map(
        build_frame(frame_type=P_FRAME, vacuum_position=(7, 8, 9)), later_keys[0], MD1808_IV,
    )
    download = await vacuum.get_map()

    assert download.map_data.vacuum_position == Point(7, 8, 9)
    assert calls["downloads"].count("1") == 1

    # A newer live frame that cannot be downloaded: the saved map is drawn.
    history["result"] = object_name_history(*(("0", f"made-up-newer-key-{n}") for n in range(10)))["result"]
    slots["0"] = None
    download = await vacuum.get_map()

    assert download.raw_map_data == SAVED_I_FRAME
    assert download.map_data.map_name == "1"


async def test_md1808_history_the_cloud_does_not_answer_while_cleaning_says_why() -> None:
    """A history read that fails while cleaning fails the update as it does when docked, and Download
    diagnostics records it for the live map and counts the map-name request as unanswered."""
    health = HealthRecorder()
    vacuum = dreame(MD1808, health=health)
    _md1808_cloud(vacuum, run_state=1, history={}, slots={})
    assert await vacuum.should_update_map() is True
    encrypted = vacuum._client.execute_api_call_encrypted.side_effect

    async def history_fails(url: str, params: dict) -> Any:
        if url.endswith("/user/get_user_device_data"):
            raise TimeoutError
        return await encrypted(url, params)

    vacuum._client.execute_api_call_encrypted.side_effect = history_fails

    with pytest.raises(TimeoutError):
        await vacuum.get_map()

    record = health.as_dict()
    live = record["stages"]["live_position"]
    assert (live["status"], live["reason"], live["detail"]["error_type"]) == (
        "degraded", "history_failed", "TimeoutError",
    )
    assert record["map_name_requests"]["last_1h"]["no_answer"] == 1


async def test_md1808_unchanged_live_frame_is_not_downloaded_again() -> None:
    """While the newest live frame (and the saved map under it) stays the same, the next update reuses
    the drawn map instead of asking for a URL, downloading and parsing it again; a new saved map under
    the same live frame is drawn again."""
    health = HealthRecorder()
    vacuum = dreame(MD1808, health=health)
    history = object_name_history(("0", LIVE_KEY), ("1", MAP_KEY))
    slots: dict[str, bytes | None] = {"0": LIVE_P_FRAME, "1": SAVED_I_FRAME}
    calls = _md1808_cloud(vacuum, run_state=1, history=history, slots=slots)
    assert await vacuum.should_update_map() is True
    first = await vacuum.get_map()

    second = await vacuum.get_map()

    assert calls["downloads"] == ["0", "1"]
    assert second.map_data is first.map_data
    assert second.raw_map_data == LIVE_P_FRAME
    assert (second.timings.unchanged, second.timings.skipped_download, second.timings.skipped_parse) == (
        True, True, True,
    )
    vacuum.map_shown()
    assert vacuum.additional_data()["enc_key"] == LIVE_KEY
    assert health.as_dict()["stages"]["map_download"]["counts"]["skipped"] == 1

    newer_key = "made-up-newer-saved-key"
    history["result"] = object_name_history(("0", LIVE_KEY), ("1", newer_key))["result"]
    slots["1"] = encrypted_map(build_frame(width=6, height=6), newer_key, MD1808_IV)
    third = await vacuum.get_map()

    assert calls["downloads"] == ["0", "1", "0", "1"]
    assert (third.map_data.image.dimensions.width, third.map_data.image.dimensions.height) == (6, 6)


async def test_md1808_history_error_after_a_saved_map_gives_no_map_name() -> None:
    """Only a valid history answer falls back to the last saved map seen: an error answer is no map name."""
    vacuum = dreame(MD1808)
    vacuum._client.get_api_url = MagicMock(return_value="https://de.api.io.mi.com/app")
    vacuum._client.execute_api_call_encrypted = AsyncMock(return_value=object_name_history(("1", MAP_KEY)))
    assert await vacuum.get_map_name() == "1"

    vacuum._client.execute_api_call_encrypted = AsyncMock(return_value={"code": -1, "message": "error"})

    assert await vacuum.get_map_name() is None


async def test_md1808_force_update_reads_whether_it_moves() -> None:
    """"Force map update" downloads without the update's status read (with automatic updates off there is
    none at all), so the md1808 reads its run state itself before choosing the live map: a clean started
    since the last read draws the live frame, and one that ended sends no live map request."""
    vacuum = dreame(MD1808, drawables=[Drawable.VACUUM_POSITION])
    calls = _md1808_cloud(
        vacuum, run_state=1, history=object_name_history(("0", LIVE_KEY), ("1", MAP_KEY)),
        slots={"0": LIVE_P_FRAME, "1": SAVED_I_FRAME},
    )

    started = await vacuum.get_map(map_needed=True)

    assert len(calls["action"]) == 1
    assert started.map_data.vacuum_position == Point(1, 2, 3)

    calls["run_state"][0] = 6  # docked since
    docked = await vacuum.get_map(map_needed=True)

    assert len(calls["action"]) == 1
    assert docked.raw_map_data == SAVED_I_FRAME


async def test_md1808_status_read_of_the_update_is_not_read_again() -> None:
    """An update that read the run state (`should_update_map`) does not read it again for the map."""
    vacuum = dreame(MD1808)
    _md1808_cloud(
        vacuum, run_state=1, history=object_name_history(("0", LIVE_KEY), ("1", MAP_KEY)),
        slots={"0": LIVE_P_FRAME, "1": SAVED_I_FRAME},
    )
    rpc = f"/v2/home/rpc/{DEVICE_ID}"

    assert await vacuum.should_update_map() is True
    await vacuum.get_map()

    reads = [c for c in vacuum._client.execute_api_call_encrypted.call_args_list if c.args[0].endswith(rpc)]
    assert len(reads) == 1


async def test_md1808_live_frame_the_cloud_fails_to_hand_out_falls_back_to_the_saved_map() -> None:
    """A live-frame URL Xiaomi fails to hand out (an outage answer such as HTTP 502) is no reason to fail
    the update: the saved map is drawn, from the cache when it is unchanged."""
    health = HealthRecorder()
    vacuum = dreame(MD1808, health=health)
    url_errors: dict[str, Exception] = {}
    calls = _md1808_cloud(
        vacuum, run_state=6, history=object_name_history(("0", LIVE_KEY), ("1", MAP_KEY)),
        slots={"0": LIVE_P_FRAME, "1": SAVED_I_FRAME}, url_errors=url_errors,
    )
    await vacuum.should_update_map()
    await vacuum.get_map()  # docked: the saved map is drawn and cached
    calls["run_state"][0] = 1
    url_errors["0"] = FailedConnectionException("502")
    assert await vacuum.should_update_map() is True

    download = await vacuum.get_map()

    assert download.raw_map_data == SAVED_I_FRAME
    assert calls["downloads"] == ["1"]
    live = health.as_dict()["stages"]["live_position"]
    # Download diagnostics says why, with primitives only: no URL, key or message text.
    assert (live["status"], live["reason"], live["detail"]) == (
        "degraded", "live_download_failed", {"fallback": "saved_map", "error_type": "FailedConnectionException"},
    )


async def test_md1808_saved_frame_the_cloud_fails_to_hand_out_says_why() -> None:
    """A P-frame needs the saved map under it: when Xiaomi fails to hand that out, Download diagnostics
    says so, and the update fails as the saved map alone would."""
    health = HealthRecorder()
    vacuum = dreame(MD1808, health=health)
    _md1808_cloud(
        vacuum, run_state=1, history=object_name_history(("0", LIVE_KEY), ("1", MAP_KEY)),
        slots={"0": LIVE_P_FRAME, "1": SAVED_I_FRAME}, url_errors={"1": FailedConnectionException("502")},
    )
    assert await vacuum.should_update_map() is True

    with pytest.raises(FailedConnectionException):
        await vacuum.get_map()

    live = health.as_dict()["stages"]["live_position"]
    assert (live["status"], live["reason"], live["detail"]) == (
        "degraded",
        "no_saved_frame_for_p_frame",
        {"fallback": "saved_map", "why": "saved_download_failed", "error_type": "FailedConnectionException"},
    )


async def test_md1808_p_frame_reuses_the_saved_map_the_docked_update_downloaded() -> None:
    """The saved map a docked update downloaded is the one a clean's first P-frame is drawn on: it is not
    downloaded again while its key stays the same."""
    vacuum = dreame(MD1808, drawables=[Drawable.VACUUM_POSITION])
    calls = _md1808_cloud(
        vacuum, run_state=6, history=object_name_history(("0", LIVE_KEY), ("1", MAP_KEY)),
        slots={"0": LIVE_P_FRAME, "1": SAVED_I_FRAME},
    )
    await vacuum.should_update_map()
    await vacuum.get_map()
    calls["run_state"][0] = 1
    assert await vacuum.should_update_map() is True

    download = await vacuum.get_map()

    assert download.map_data.vacuum_position == Point(1, 2, 3)
    assert calls["downloads"] == ["1", "0"]


async def test_md1808_p_frame_of_another_map_is_not_drawn_on_the_saved_map() -> None:
    """A live P-frame whose map id differs from the saved I-frame's is for another map: its robot pose
    is not drawn onto the saved one, which is drawn as it is."""
    health = HealthRecorder()
    vacuum = dreame(MD1808, health=health, drawables=[Drawable.VACUUM_POSITION])
    other_map_p_frame = encrypted_map(
        build_frame(map_id=5, frame_type=P_FRAME, vacuum_position=(1, 2, 3)), LIVE_KEY, MD1808_IV,
    )
    _md1808_cloud(
        vacuum, run_state=1, history=object_name_history(("0", LIVE_KEY), ("1", MAP_KEY)),
        slots={"0": other_map_p_frame, "1": SAVED_I_FRAME},
    )
    assert await vacuum.should_update_map() is True

    download = await vacuum.get_map()

    assert download.raw_map_data == SAVED_I_FRAME
    live = health.as_dict()["stages"]["live_position"]
    assert (live["status"], live["reason"], live["detail"]) == (
        "degraded", "p_frame_of_another_map", {"fallback": "saved_map"},
    )


async def test_md1808_unanswered_history_is_not_asked_again_for_the_saved_map() -> None:
    """A history read the cloud does not answer while cleaning is the answer for the saved-map fallback
    too: the cloud is asked once per update."""
    vacuum = dreame(MD1808)
    calls = _md1808_cloud(vacuum, run_state=1, history=None, slots={})
    assert await vacuum.should_update_map() is True

    with pytest.raises(MapNotUploadedException):
        await vacuum.get_map()

    assert len(calls["history"]) == 1


async def test_md1808_failed_saved_map_keeps_the_key_of_the_map_shown() -> None:
    """A saved map that fails to download after a live map leaves the live map shown, and `enc_key`
    (diagnostics) stays the key of that map, not of the one that failed."""
    vacuum = dreame(MD1808)
    slots: dict[str, bytes | None] = {"0": LIVE_I_FRAME, "1": SAVED_I_FRAME}
    calls = _md1808_cloud(
        vacuum, run_state=1, history=object_name_history(("0", LIVE_KEY), ("1", MAP_KEY)), slots=slots,
    )
    assert await vacuum.should_update_map() is True
    await vacuum.get_map()
    vacuum.map_shown()
    assert vacuum.additional_data()["enc_key"] == LIVE_KEY
    calls["run_state"][0] = 6
    slots["1"] = None
    await vacuum.should_update_map()

    with pytest.raises(FailedMapDownloadException):
        await vacuum.get_map()

    assert vacuum.additional_data()["enc_key"] == LIVE_KEY


async def test_md1808_map_returned_but_not_shown_keeps_the_key_of_the_map_shown() -> None:
    """A map the connector could not show (its image failed to render, or the update was cancelled)
    leaves `enc_key` the key of the map still shown."""
    vacuum = dreame(MD1808)
    calls = _md1808_cloud(
        vacuum, run_state=6, history=object_name_history(("0", LIVE_KEY), ("1", MAP_KEY)),
        slots={"0": LIVE_I_FRAME, "1": SAVED_I_FRAME},
    )
    await vacuum.should_update_map()
    await vacuum.get_map()
    vacuum.map_shown()
    calls["run_state"][0] = 1
    assert await vacuum.should_update_map() is True

    await vacuum.get_map()  # the live frame, never shown

    assert vacuum.additional_data()["enc_key"] == MAP_KEY


async def test_md1808_saved_map_is_not_downloaded_again_after_a_clean() -> None:
    """The saved map a clean's P-frames were drawn on is the one shown once it docks: it is not
    downloaded again while its key stays the same."""
    vacuum = dreame(MD1808)
    calls = _md1808_cloud(
        vacuum, run_state=1, history=object_name_history(("0", LIVE_KEY), ("1", MAP_KEY)),
        slots={"0": LIVE_P_FRAME, "1": SAVED_I_FRAME},
    )
    assert await vacuum.should_update_map() is True
    await vacuum.get_map()
    calls["run_state"][0] = 6
    await vacuum.should_update_map()

    docked = await vacuum.get_map()

    assert docked.raw_map_data == SAVED_I_FRAME
    assert calls["downloads"] == ["0", "1"]


@pytest.mark.parametrize("run_state", [6, 1], ids=["docked", "cleaning"])
async def test_md1808_unreadable_saved_map_is_downloaded_again(run_state: int) -> None:
    """A saved map file that cannot be read is not kept: once the cloud serves a readable one under the
    same key, the next update downloads and draws it."""
    vacuum = dreame(MD1808)
    slots: dict[str, bytes | None] = {"0": LIVE_P_FRAME, "1": b"not-valid-base64***"}
    _md1808_cloud(
        vacuum, run_state=run_state, history=object_name_history(("0", LIVE_KEY), ("1", MAP_KEY)), slots=slots,
    )
    await vacuum.should_update_map()
    with pytest.raises(FailedMapParseException):
        await vacuum.get_map()
    slots["1"] = SAVED_I_FRAME

    download = await vacuum.get_map(map_needed=True)

    assert download.raw_map_data == (LIVE_P_FRAME if run_state == 1 else SAVED_I_FRAME)


async def test_md1808_saved_map_unreadable_past_its_header_is_unpacked_again() -> None:
    """A saved map whose header reads but whose body does not is dropped whole: once the cloud serves a
    readable one under the same key, the live position is drawn on it again."""
    vacuum = dreame(MD1808)
    good = build_frame(width=14, height=10)
    broken = encrypted_map(good[:struct.calcsize("<hhB3h3h5h") + 3], MAP_KEY, MD1808_IV)
    slots: dict[str, bytes | None] = {"0": LIVE_P_FRAME, "1": broken}
    _md1808_cloud(vacuum, run_state=1, history=object_name_history(("0", LIVE_KEY), ("1", MAP_KEY)), slots=slots)
    await vacuum.should_update_map()
    with pytest.raises(FailedMapParseException):
        await vacuum.get_map()
    slots["1"] = SAVED_I_FRAME

    download = await vacuum.get_map(map_needed=True)

    assert download.raw_map_data == LIVE_P_FRAME


async def test_md1808_live_map_request_refused_by_the_cloud_still_draws_the_map() -> None:
    """The live map request is optional: Xiaomi refusing it at the HTTP layer (which a refused
    session would do to the history read too) is recorded, and the history still decides."""
    health = HealthRecorder()
    vacuum = dreame(MD1808, health=health)
    _md1808_cloud(
        vacuum, run_state=1, history=object_name_history(("0", LIVE_KEY), ("1", MAP_KEY)),
        slots={"0": LIVE_P_FRAME, "1": SAVED_I_FRAME}, action_error=SessionRefusedException(403),
    )
    assert await vacuum.should_update_map() is True

    download = await vacuum.get_map()

    assert download.raw_map_data == LIVE_P_FRAME
    events = [e for e in health.as_dict()["recent_events"] if e["stage"] == "live_position"]
    assert (events[0]["reason"], events[0]["detail"]) == (
        "map_request_failed", {"error_type": "SessionRefusedException"},
    )


async def test_md1808_live_frame_refused_by_the_cloud_draws_the_saved_map() -> None:
    """The live frame is optional: Xiaomi refusing its URL at the HTTP layer (a refused session would
    refuse the saved map's too, which raises it) draws the saved map from the history already read."""
    health = HealthRecorder()
    vacuum = dreame(MD1808, health=health)
    _md1808_cloud(
        vacuum, run_state=1, history=object_name_history(("0", LIVE_KEY), ("1", MAP_KEY)),
        slots={"0": LIVE_P_FRAME, "1": SAVED_I_FRAME}, url_errors={"0": SessionRefusedException(403)},
    )
    assert await vacuum.should_update_map() is True

    download = await vacuum.get_map()

    assert download.raw_map_data == SAVED_I_FRAME
    live = health.as_dict()["stages"]["live_position"]
    assert (live["status"], live["reason"], live["detail"]) == (
        "degraded", "live_download_failed", {"fallback": "saved_map", "error_type": "SessionRefusedException"},
    )


async def test_md1808_forced_read_of_a_clean_restarts_the_idle_count() -> None:
    """A forced update that sees the vacuum clean restarts the idle count as an update's read does, so
    once it docks the saved map is downloaded again before the idle updates stop."""
    vacuum = dreame(MD1808)
    calls = _md1808_cloud(vacuum, run_state=6, history=object_name_history(("1", MAP_KEY)), slots={})
    for _ in range(10):
        await vacuum.should_update_map()
    calls["run_state"][0] = 1

    await vacuum._run_state.refresh()
    calls["run_state"][0] = 6

    assert await vacuum.should_update_map() is True


async def test_md1808_status_read_of_an_update_without_a_download_is_not_reused() -> None:
    """A status read only counts for its own update: a later "Force map update" (which skips it) reads
    the run state again, so a clean started since draws the live frame."""
    vacuum = dreame(MD1808, drawables=[Drawable.VACUUM_POSITION])
    calls = _md1808_cloud(
        vacuum, run_state=6, history=object_name_history(("0", LIVE_KEY), ("1", MAP_KEY)),
        slots={"0": LIVE_P_FRAME, "1": SAVED_I_FRAME},
    )
    vacuum.begin_update()
    await vacuum.should_update_map()  # idle: this update downloads nothing
    calls["run_state"][0] = 1

    vacuum.begin_update()
    download = await vacuum.get_map(map_needed=True)

    assert len(calls["action"]) == 1
    assert download.map_data.vacuum_position == Point(1, 2, 3)


async def test_md1808_forced_run_state_read_clears_an_earlier_failure() -> None:
    """A forced update's run state read that works replaces an earlier failed read in Download
    diagnostics, without counting toward the idle updates."""
    health = HealthRecorder()
    vacuum = dreame(MD1808, health=health)
    calls = _md1808_cloud(
        vacuum, run_state=1, history=object_name_history(("0", LIVE_KEY), ("1", MAP_KEY)), slots={},
    )
    calls["run_state"][0] = "unknown"
    await vacuum._run_state.refresh()
    assert health.as_dict()["stages"]["run_state"]["reason"] == "unknown_status"
    calls["run_state"][0] = 6

    await vacuum._run_state.refresh()

    run_state = health.as_dict()["stages"]["run_state"]
    assert (run_state["status"], run_state["reason"], run_state["detail"]) == (
        "ok", "ok", {"source": "cloud", "moving": False, "status_code": 6, "lan_reachable": None},
    )
    assert vacuum._run_state._off_counter == 0


SESSION_ERRORS_ON_THE_LIVE_MAP = {
    "live frame URL": {"url_errors": {"0": SessionExpiredException()}},
    "saved frame URL for a P-frame": {"url_errors": {"1": SessionExpiredException()}},
    "live map request": {"action_error": SessionExpiredException()},
}


@pytest.mark.parametrize("failure", SESSION_ERRORS_ON_THE_LIVE_MAP.values(), ids=SESSION_ERRORS_ON_THE_LIVE_MAP.keys())
async def test_md1808_session_error_on_the_live_frame_is_not_hidden(failure: dict) -> None:
    """A refused session is for the session layer to renew, not a reason to draw the saved map."""
    vacuum = dreame(MD1808)
    _md1808_cloud(
        vacuum, run_state=1, history=object_name_history(("0", LIVE_KEY), ("1", MAP_KEY)),
        slots={"0": LIVE_P_FRAME, "1": SAVED_I_FRAME}, **failure,
    )
    assert await vacuum.should_update_map() is True

    with pytest.raises(SessionExpiredException):
        await vacuum.get_map()


REFUSED_MAP_REQUESTS = {
    "refused by the vacuum": ({"code": 0, "result": {"code": -704002000}}, 0, -704002000),
    "refused by the cloud": ({"code": -8, "message": "refused"}, -8, None),
}


@pytest.mark.parametrize(
    ("answer", "api_code", "result_code"), REFUSED_MAP_REQUESTS.values(), ids=REFUSED_MAP_REQUESTS.keys()
)
async def test_md1808_refused_live_map_request_is_recorded(answer: dict, api_code: int, result_code: int | None) -> None:
    """A live map request (A 23.1) Xiaomi or the vacuum refuses is recorded with its codes; the history
    still decides what is drawn."""
    health = HealthRecorder()
    vacuum = dreame(MD1808, health=health)
    _md1808_cloud(
        vacuum, run_state=1, history=object_name_history(("0", LIVE_KEY), ("1", MAP_KEY)),
        slots={"0": LIVE_P_FRAME, "1": SAVED_I_FRAME}, action_answer=answer,
    )
    assert await vacuum.should_update_map() is True

    download = await vacuum.get_map()

    assert download.raw_map_data == LIVE_P_FRAME
    events = [e for e in health.as_dict()["recent_events"] if e["stage"] == "live_position"]
    assert events[0]["reason"] == "map_request_refused"
    assert events[0]["detail"] == {"api_code": api_code, "result_code": result_code}


async def test_md1808_force_update_without_a_readable_run_state_draws_the_saved_map() -> None:
    """A forced update whose run state read gives no number does not guess a clean: the saved map."""
    vacuum = dreame(MD1808)
    calls = _md1808_cloud(
        vacuum, run_state=1, history=object_name_history(("0", LIVE_KEY), ("1", MAP_KEY)),
        slots={"0": LIVE_P_FRAME, "1": SAVED_I_FRAME},
    )
    calls["run_state"][0] = "unknown"

    download = await vacuum.get_map(map_needed=True)

    assert calls["action"] == []
    assert download.raw_map_data == SAVED_I_FRAME
    assert vacuum._run_state.is_moving is None


async def test_force_update_of_a_model_without_a_run_state_reads_nothing() -> None:
    """A model with no run state mapping has nothing to read before a forced download."""
    vacuum = dreame("dreame.vacuum.made-up")

    await vacuum._run_state.refresh()

    assert vacuum._run_state.is_moving is None
