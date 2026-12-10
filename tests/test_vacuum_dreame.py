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
from miio.exceptions import DeviceException
from vacuum_map_parser_base.config.color import ColorsPalette
from vacuum_map_parser_base.config.image_config import ImageConfig
from vacuum_map_parser_base.config.size import Sizes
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
from custom_components.better_xiaomi_cloud_map_extractor.connector.xiaomi_cloud.client import (
    XiaomiCloudClient,
    XiaomiCloudDeviceInfo,
)

from .const import TOKEN
from .dreame_map import (
    MD1808_IV,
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


def dreame(model: str, enc_key: str | None = None) -> DreameCloudVacuum:
    device_info = XiaomiCloudDeviceInfo(
        device_id=DEVICE_ID, name="Vacuum", model=model, token=TOKEN, spec_type="", local_ip="192.0.2.10",
        mac="aa:bb:cc:dd:ee:01", server="de", home_id=1, user_id=1,
    )
    config = VacuumConfig(
        client=MagicMock(spec=XiaomiCloudClient), device_info=device_info, server="de", device_id=DEVICE_ID,
        host="192.0.2.10", token=TOKEN, model=model,
        palette=ColorsPalette(), drawables=[], image_config=ImageConfig(), sizes=Sizes({}), texts=[],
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
