"""Dreame map decoding with the real vacuum-map-parser-dreame.

Maps are built by tests/dreame_map.py the way the vacuums upload them. Upstream #450, #757 and
#772: a dreame.vacuum.md1808 serves an AES-encrypted map, which the integration fed straight into
zlib ("incorrect header check", shown as an unknown error). Its IV comes from its Xiaomi Home plugin
and the key of its saved map from the cloud's object-name history.
"""

from __future__ import annotations

import json

import base64
import logging
import zlib
from unittest.mock import MagicMock

from unittest.mock import AsyncMock

import pytest
from vacuum_map_parser_base.config.color import ColorsPalette
from vacuum_map_parser_base.config.drawable import Drawable
from vacuum_map_parser_base.config.image_config import ImageConfig
from vacuum_map_parser_base.config.size import Sizes
from vacuum_map_parser_base.map_data import Point
from vacuum_map_parser_dreame.map_data_parser import DreameMapDataParser

from custom_components.better_xiaomi_cloud_map_extractor.connector.utils.exceptions import (
    EncryptedMapUnsupportedException,
    FailedMapParseException,
)
from custom_components.better_xiaomi_cloud_map_extractor.connector.vacuums.base.model import VacuumConfig
from custom_components.better_xiaomi_cloud_map_extractor.connector.vacuums.vacuum_dreame import (
    DreameCloudVacuum,
    saved_map_from_history,
)
from custom_components.better_xiaomi_cloud_map_extractor.connector.xiaomi_cloud.connector import (
    XiaomiCloudConnector,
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


def dreame(model: str, enc_key: str | None = None, drawables: list[Drawable] | None = None) -> DreameCloudVacuum:
    device_info = XiaomiCloudDeviceInfo(
        device_id=DEVICE_ID, name="Vacuum", model=model, token=TOKEN, spec_type="", local_ip="192.0.2.10",
        mac="aa:bb:cc:dd:ee:01", server="de", home_id=1, user_id=1,
    )
    config = VacuumConfig(
        MagicMock(spec=XiaomiCloudConnector), device_info, "de", DEVICE_ID, "192.0.2.10", TOKEN, model,
        ColorsPalette(), drawables or [], ImageConfig(), Sizes({}), [],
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
    vacuum._connector.get_api_url = MagicMock(return_value="https://de.api.io.mi.com/app")
    vacuum._connector.execute_api_call_encrypted = AsyncMock(return_value=object_name_history(
        ("0", "made-up-p-frame-key"), ("1", MAP_KEY), ("1", "made-up-older-key"),
    ))

    assert await vacuum.get_map_name() == "1"
    assert vacuum._enc_key == MAP_KEY

    url, params = vacuum._connector.execute_api_call_encrypted.call_args.args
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
    vacuum._connector.get_other_info = AsyncMock(return_value={"result": {"out": [{"value": ""}]}})

    assert await vacuum.get_map_name() is None
    assert await vacuum.get_map_name() is None

    sent = vacuum._connector.get_other_info.call_args.kwargs["parameters"]["in"][0]["value"]
    json.loads(sent)


async def test_md1808_cloud_run_state_idle_vs_cleaning() -> None:
    """md1808 reports its status on MIoT 3/2 (like mc1808): 6 Charging is idle, 1 Sweeping is moving."""
    vacuum = dreame(MD1808)
    vacuum._connector.get_api_url = MagicMock(return_value="https://de.api.io.mi.com/app")
    status = 6

    async def rpc(url: str, params: dict) -> dict:
        assert url == f"https://de.api.io.mi.com/app/v2/home/rpc/{DEVICE_ID}"
        req = json.loads(params["data"])
        assert req == {"method": "get_properties", "params": [{"did": DEVICE_ID, "siid": 3, "piid": 2}]}
        return {"code": 0, "result": [{"did": DEVICE_ID, "siid": 3, "piid": 2, "code": 0, "value": status}]}

    vacuum._connector.execute_api_call_encrypted = AsyncMock(side_effect=rpc)

    # First 3 idle reads (OFF_UPDATES) return True so the final map refreshes; 4th returns False.
    assert [await vacuum.should_update_map() for _ in range(4)] == [True, True, True, False]
    assert vacuum._run_state.is_moving is False

    status = 1
    assert await vacuum.should_update_map() is True
    assert vacuum._run_state.is_moving is True


def _wire_md1808_cloud(
    vacuum: DreameCloudVacuum,
    *,
    run_state: int,
    history: dict,
    slots: dict[str, bytes | None],
    action_error: Exception | None = None,
) -> dict[str, list]:
    """Wire a mocked Xiaomi cloud for md1808 unit tests; returns recorded calls by endpoint."""
    calls: dict[str, list] = {"action": [], "history": [], "downloads": []}
    vacuum._connector.get_api_url = MagicMock(return_value="https://de.api.io.mi.com/app")

    async def api_call(url: str, params: dict) -> dict:
        if url.endswith(f"/v2/home/rpc/{DEVICE_ID}"):
            return {"code": 0, "result": [{"did": DEVICE_ID, "siid": 3, "piid": 2, "code": 0, "value": run_state}]}
        if url.endswith("/v2/miotspec/action"):
            calls["action"].append(json.loads(params["data"]))
            if action_error is not None:
                raise action_error
            return {"code": 0, "result": {"code": 0}}
        if url.endswith("/user/get_user_device_data"):
            calls["history"].append(json.loads(params["data"]))
            return history
        if url.endswith("/v2/home/get_interim_file_url"):
            obj_name = json.loads(params["data"])["obj_name"]
            slot = obj_name.rsplit("/", 1)[-1]
            return {"code": 0, "result": {"url": f"https://maps.example.com/{slot}"}}
        raise AssertionError(f"Unexpected URL: {url}")

    async def download(url: str | None) -> bytes | None:
        if url is None:
            return None
        slot = url.rsplit("/", 1)[-1]
        calls["downloads"].append(slot)
        return slots.get(slot)

    vacuum._connector.execute_api_call_encrypted = AsyncMock(side_effect=api_call)
    vacuum._connector.get_raw_map_data = AsyncMock(side_effect=download)
    return calls


async def test_md1808_idle_uses_saved_slot1_without_calling_action() -> None:
    """While docked/idle, md1808 stays on the saved slot-1 path with zero extra A 23.1 requests."""
    vacuum = dreame(MD1808)
    saved_raw = encrypted_map(build_frame(width=12, height=8), MAP_KEY, MD1808_IV)
    calls = _wire_md1808_cloud(
        vacuum,
        run_state=6,
        history=object_name_history(("0", "made-up-live-key"), ("1", MAP_KEY)),
        slots={"1": saved_raw},
    )

    await vacuum.should_update_map()
    map_data, raw = await vacuum.get_map()

    assert calls["action"] == []
    assert calls["downloads"] == ["1"]
    assert map_data.map_name == "1"
    assert (map_data.image.dimensions.width, map_data.image.dimensions.height) == (12, 8)
    assert raw == saved_raw


async def test_md1808_cleaning_requests_live_iframe_and_draws_slot0_iframe(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """While cleaning, md1808 sends A 23.1 and draws a live slot-0 I-frame directly when returned."""
    caplog.set_level(logging.DEBUG)
    live_key = "made-up-live-iframe-key"
    live_raw = encrypted_map(
        build_frame(map_id=7, width=20, height=15, frame_id=42, vacuum_position=(350, -150, 90)),
        live_key,
        MD1808_IV,
    )
    saved_raw = encrypted_map(build_frame(map_id=1, width=10, height=10), MAP_KEY, MD1808_IV)
    vacuum = dreame(MD1808, drawables=[Drawable.VACUUM_POSITION])
    calls = _wire_md1808_cloud(
        vacuum,
        run_state=1,
        history=object_name_history(("0", live_key), ("1", MAP_KEY)),
        slots={"0": live_raw, "1": saved_raw},
    )

    assert await vacuum.should_update_map() is True
    map_data, raw = await vacuum.get_map()

    assert calls["action"] == [{
        "params": {
            "did": DEVICE_ID,
            "siid": 23,
            "aiid": 1,
            "in": [{"piid": 2, "value": '{"frame_type":"I"}'}],
        }
    }]
    assert calls["downloads"] == ["0"]
    assert map_data.map_name == "0"
    assert (map_data.image.dimensions.width, map_data.image.dimensions.height) == (20, 15)
    assert map_data.vacuum_position == Point(350, -150, 90)
    assert raw == live_raw
    # The live path reports its own per-update timings, not the previous docked update's.
    assert vacuum.last_timings is not None
    assert vacuum.last_timings.unchanged is False
    assert vacuum.last_timings.total_ms > 0
    assert_no_secrets(caplog, {"live key": live_key, "saved key": MAP_KEY})


async def test_md1808_cleaning_overlays_slot0_pframe_position_onto_saved_slot1_map(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """While cleaning, a slot-0 P-frame overlays its live vacuum_position onto the saved slot-1 map
    without crashing, and reuses the cached slot-1 map while the slot-1 key stays the same."""
    caplog.set_level(logging.DEBUG)
    p1_key = "made-up-pframe-key-1"
    p2_key = "made-up-pframe-key-2"
    saved_raw = encrypted_map(
        build_frame(map_id=1, width=16, height=12, vacuum_position=(0, 0, 0)),
        MAP_KEY,
        MD1808_IV,
    )
    p1_raw = encrypted_map(
        build_frame(map_id=1, frame_id=5, frame_type=P_FRAME, vacuum_position=(120, -80, 90)),
        p1_key,
        MD1808_IV,
    )
    p2_raw = encrypted_map(
        build_frame(map_id=1, frame_id=6, frame_type=P_FRAME, vacuum_position=(240, -40, 180)),
        p2_key,
        MD1808_IV,
    )
    vacuum = dreame(MD1808, drawables=[Drawable.VACUUM_POSITION])
    slots: dict[str, bytes | None] = {"0": p1_raw, "1": saved_raw}
    history = object_name_history(("0", p1_key), ("1", MAP_KEY))
    calls = _wire_md1808_cloud(vacuum, run_state=1, history=history, slots=slots)

    assert await vacuum.should_update_map() is True
    map_data_1, _ = await vacuum.get_map()

    assert map_data_1.vacuum_position == Point(120, -80, 90)
    assert (map_data_1.image.dimensions.width, map_data_1.image.dimensions.height) == (16, 12)
    assert calls["downloads"] == ["0", "1"]

    # Second poll: new P-frame in slot 0, same slot-1 key -> reuses cached slot 1 without re-downloading it.
    slots["0"] = p2_raw
    history["result"] = object_name_history(("0", p2_key), ("1", MAP_KEY))["result"]
    map_data_2, _ = await vacuum.get_map()

    assert map_data_2.vacuum_position == Point(240, -40, 180)
    assert (map_data_2.image.dimensions.width, map_data_2.image.dimensions.height) == (16, 12)
    assert calls["downloads"] == ["0", "1", "0"]
    assert_no_secrets(caplog, {"p1 key": p1_key, "p2 key": p2_key, "saved key": MAP_KEY})


@pytest.mark.parametrize(
    ("action_error", "history_entries", "slot0_data"),
    [
        (RuntimeError("action refused"), (("0", "made-up-live-key"), ("1", MAP_KEY)), None),
        (None, (("1", MAP_KEY),), None),
        (None, (("0", "made-up-live-key"), ("1", MAP_KEY)), b"not-valid-base64***"),
    ],
    ids=["action_error_and_missing_slot0", "no_slot0_in_history", "unreadable_slot0"],
)
async def test_md1808_cleaning_falls_back_to_saved_slot1_when_action_or_slot0_fails(
    action_error: Exception | None,
    history_entries: tuple[tuple[str, str], ...],
    slot0_data: bytes | None,
) -> None:
    """If A 23.1 errors or slot 0 is missing/unreadable while cleaning, fall back to saved slot 1."""
    saved_raw = encrypted_map(build_frame(width=14, height=10), MAP_KEY, MD1808_IV)
    vacuum = dreame(MD1808)
    _wire_md1808_cloud(
        vacuum,
        run_state=1,
        history=object_name_history(*history_entries),
        slots={"0": slot0_data, "1": saved_raw},
        action_error=action_error,
    )

    assert await vacuum.should_update_map() is True
    map_data, raw = await vacuum.get_map()

    assert map_data.map_name == "1"
    assert (map_data.image.dimensions.width, map_data.image.dimensions.height) == (14, 10)
    assert raw == saved_raw
