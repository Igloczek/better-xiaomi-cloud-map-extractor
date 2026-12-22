"""#188: the Xiaomi Robot Vacuum X20+ (xiaomi.vacuum.c102gl), a Dreame-built vacuum stored with the Xiaomi
map format, never got a map.

The reporter's diagnostics: map name "0" (`name_source` `default_0`, the c102gl spec has no Xiaomi map
property), then `map_url` `no_url` on `get_interim_file_url_pro`, which answered HTTP 200 without a URL.
The model announces its maps the Dreame way: object name and key in property 6/3, kept in the cloud's
history, or named by the map-req action 6/1. The map is a Dreame I-frame, AES-CBC encrypted with the
model's IV. Everything here is made up: no real account, key or map.
"""

from __future__ import annotations

import json
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
from freezegun.api import FrozenDateTimeFactory
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import issue_registry as ir
from vacuum_map_parser_base.config.color import ColorsPalette
from vacuum_map_parser_base.config.image_config import ImageConfig
from vacuum_map_parser_base.config.size import Sizes

from custom_components.better_xiaomi_cloud_map_extractor.connector.health import HealthRecorder
from custom_components.better_xiaomi_cloud_map_extractor.connector.platforms import vacuum_class
from custom_components.better_xiaomi_cloud_map_extractor.connector.utils.exceptions import (
    FailedConnectionException,
    FailedLoginException,
    FailedMapDownloadException,
    FailedMapParseException,
    MapNotUploadedException,
)
from custom_components.better_xiaomi_cloud_map_extractor.connector.vacuums.base.model import VacuumApi, VacuumConfig
from custom_components.better_xiaomi_cloud_map_extractor.connector.vacuums.vacuum_xiaomi import XiaomiCloudVacuum
from custom_components.better_xiaomi_cloud_map_extractor.connector.vacuums.vacuum_xiaomi_dreame import (
    NOT_UPLOADED,
    XiaomiDreameCloudVacuum,
    object_name_from_history,
    object_name_from_map_request,
    parse_object_name,
)
from custom_components.better_xiaomi_cloud_map_extractor.connector.xiaomi_cloud.api import ApiReply
from custom_components.better_xiaomi_cloud_map_extractor.connector.xiaomi_cloud.client import (
    XiaomiCloudClient,
    XiaomiCloudDeviceInfo,
)
from custom_components.better_xiaomi_cloud_map_extractor.const import DEFAULT_UPDATE_INTERVAL, DOMAIN
from custom_components.better_xiaomi_cloud_map_extractor.issues import FAILURE_THRESHOLD, NOT_UPLOADED_REPAIR_AFTER

from .const import TOKEN
from .dreame_map import build_frame, encrypted_map, plain_map
from .fake_miio import lan_vacuum
from .fake_xiaomi import API, USER_ID, rc4_request_value
from .harness import ClientSessionGenerator, get_diagnostics_for_config_entry
from .ijai_map import DEVICE_ID
from .log_secrets import MAP_URL_QUERY
from .vacuum_home import IMAGE, MAP_URL, Vendor

C102GL = "xiaomi.vacuum.c102gl"
# The c102gl IV. Written out here, not imported, so a typo in the integration's table fails the tests.
C102GL_IV = "OFULk9To37qRdXY3"
MAP_KEY = "made-up-c102gl-map-key"
OBJECT_NAME = f"{USER_ID}/{DEVICE_ID}/7"


def c102gl_map(version: int) -> bytes:
    """Map `version` uploads under key `MAP_KEY` (0) or `MAP_KEY-<version>`."""
    return encrypted_map(build_frame(map_id=version, width=3, height=2), upload_key(version), C102GL_IV)


def upload_key(version: int) -> str:
    return MAP_KEY if version == 0 else f"{MAP_KEY}-{version}"


# 2/1 is the status in the c102gl spec (the `_C102CN` layout): 6 charging, 1 sweeping.
C102GL_VENDOR = Vendor(C102GL, "XIAOMI", {(2, 1): 6}, {(2, 1): 1}, c102gl_map)


def history(*values: str) -> dict[str, Any]:
    """The cloud's answer to the history of property 6/3, newest first."""
    return {"code": 0, "message": "ok", "result": [
        {"did": DEVICE_ID, "key": "6.3", "type": "prop", "time": 1_700_000_000 - i, "value": json.dumps([value])}
        for i, value in enumerate(values)
    ]}


def map_url_only_for(obj_name: str):
    """`get_interim_file_url(_pro)`: a URL for the object the vacuum uploaded; for any other, HTTP 200
    without one, as the reporter's cloud answered for map "0"."""
    def answer(data: dict[str, Any]) -> dict[str, Any]:
        if data.get("obj_name") == obj_name:
            return {"code": 0, "message": "ok", "result": {"url": f"{MAP_URL}?{MAP_URL_QUERY}"}}
        return {"code": 0, "message": "ok", "result": {}}
    return answer


def c102gl_home(setup_vacuum, history_answer: Any):
    vacuum = setup_vacuum(C102GL_VENDOR)
    for endpoint in ("/v2/home/get_interim_file_url", "/v2/home/get_interim_file_url_pro"):
        vacuum.home.cloud.encrypted_rpc(endpoint, map_url_only_for(OBJECT_NAME))
    vacuum.home.cloud.encrypted_api("/user/get_user_device_data", history_answer)
    return vacuum


# --- the update cycle --------------------------------------------------------------------------------


async def test_c102gl_map_named_in_the_object_name_history_is_drawn(
    hass: HomeAssistant, hass_client: ClientSessionGenerator, setup_vacuum
) -> None:
    """Red before #188: the Xiaomi class asked for `<uid>/<did>/0`, the cloud gave no URL, no map ever."""
    vacuum = c102gl_home(setup_vacuum, history(f"{OBJECT_NAME},{MAP_KEY}"))
    await vacuum.setup()

    data = vacuum.entry.runtime_data.coordinator.data
    assert data.map_data is not None
    assert (data.map_data.image.dimensions.width, data.map_data.image.dimensions.height) == (3, 2)
    assert hass.states.get(IMAGE).state not in ("unavailable", "unknown")
    requested = {
        json.loads(rc4_request_value(r, "data"))["obj_name"]
        for endpoint in ("get_interim_file_url", "get_interim_file_url_pro")
        for r in vacuum.home.cloud.calls(f"{API}/v2/home/{endpoint}")
    }
    assert requested == {OBJECT_NAME}

    diagnostics = await get_diagnostics_for_config_entry(hass, hass_client, vacuum.entry)
    health = diagnostics["health"]
    assert health["context"]["configured_map_api"] == "XIAOMI"  # the stored format is kept
    assert health["context"]["parser_package"] == "vacuum-map-parser-dreame"
    stages = health["stages"]
    assert stages["map_name"]["reason"] == "ok"
    assert stages["map_name"]["detail"] == {"mode": "history_6_3", "encrypted": True}
    assert stages["map_url"]["detail"]["endpoint"] == "get_interim_file_url_pro"
    assert stages["map_parse"]["status"] == "ok"
    assert stages["map_parse"]["detail"]["iv_source"] == "xiaomi_dreame"


async def test_c102gl_map_download_failing_repair_clears_once_the_map_downloads(
    hass: HomeAssistant, setup_vacuum, freezer: FrozenDateTimeFactory
) -> None:
    vacuum = c102gl_home(setup_vacuum, history(f"{OBJECT_NAME},{MAP_KEY}"))
    await vacuum.setup()
    vacuum.home.cloud.encrypted_rpc("/v2/home/get_interim_file_url_pro", map_url_only_for("nothing"))
    vacuum.home.cloud.encrypted_rpc("/v2/home/get_interim_file_url", map_url_only_for("nothing"))
    vacuum.home.map_version += 1  # a new upload under a new key: not the cached map
    vacuum.home.cloud.encrypted_api("/user/get_user_device_data", history(f"{OBJECT_NAME},{upload_key(1)}"))

    await vacuum.cycles(freezer, FAILURE_THRESHOLD, failing=None)
    issue_id = f"map_download_failing_{vacuum.entry.entry_id}"
    assert ir.async_get(hass).async_get_issue(DOMAIN, issue_id) is not None
    health = vacuum.entry.runtime_data.coordinator.connector.health.as_dict()["stages"]
    assert health["map_url"]["reason"] == "no_url"
    assert health["map_url"]["detail"]["api_code"] == 0  # the code Xiaomi answered, not None

    for endpoint in ("/v2/home/get_interim_file_url", "/v2/home/get_interim_file_url_pro"):
        vacuum.home.cloud.encrypted_rpc(endpoint, map_url_only_for(OBJECT_NAME))
    with lan_vacuum(vacuum.home.lan):  # "Force map update", past the backoff of a failing map
        await vacuum.entry.runtime_data.coordinator.force_update_data()
    await hass.async_block_till_done()
    assert vacuum.entry.runtime_data.coordinator.data.map_data is not None
    assert ir.async_get(hass).async_get_issue(DOMAIN, issue_id) is None


async def test_c102gl_without_any_map_object_says_it_has_not_uploaded_a_map(
    hass: HomeAssistant, setup_vacuum
) -> None:
    """No upload in the history and none named by the map request: Xiaomi Cloud holds no map of the
    vacuum, which Home Assistant says instead of "could not download"."""
    vacuum = c102gl_home(setup_vacuum, {"code": 0, "message": "ok", "result": []})
    await vacuum.setup()

    with lan_vacuum(vacuum.home.lan), pytest.raises(HomeAssistantError) as exc_info:
        await vacuum.entry.runtime_data.coordinator.force_update_data()
    await hass.async_block_till_done()

    assert exc_info.value.translation_key == "map_not_uploaded"
    assert vacuum.home.downloads == 0
    health = vacuum.entry.runtime_data.coordinator.connector.health.as_dict()
    # The vacuum's own answer: what the `map_not_uploaded` repair counts.
    assert health["stages"]["map_name"]["reason"] == "map_not_uploaded"
    assert health["map_name_requests"]["last_1h"]["not_uploaded"] >= 1
    # The map request went to the vacuum's map service.
    actions = [c for c in vacuum.home.lan.cloud_calls if c["method"] == "action"]
    assert actions and actions[-1]["params"]["siid"] == 6 and actions[-1]["params"]["aiid"] == 1


async def test_c102gl_upload_finishing_during_a_force_update_is_drawn_by_it(
    hass: HomeAssistant, setup_vacuum
) -> None:
    """CodeRabbit on #191: the vacuum answering the map request without an object name is its own "not
    uploaded", asked again within the update while a map is needed, so an upload finishing a moment
    later is drawn by that same "Force map update"."""
    answers = iter([{"code": 0, "message": "ok", "result": []}])

    def object_names(request: Any) -> dict[str, Any]:
        return next(answers, history(f"{OBJECT_NAME},{MAP_KEY}"))

    vacuum = c102gl_home(setup_vacuum, object_names)
    await vacuum.setup()

    assert vacuum.home.downloads == 1
    assert vacuum.entry.runtime_data.coordinator.data.map_data is not None
    requests = vacuum.entry.runtime_data.coordinator.connector.health.as_dict()["map_name_requests"]["last_1h"]
    assert (requests["not_uploaded"], requests["named"]) == (1, 1)


async def test_c102gl_offline_is_not_a_map_not_uploaded(hass: HomeAssistant, setup_vacuum) -> None:
    """CodeRabbit on #191: a map request answered without a result (the cloud's "device offline") is a
    failed lookup, not the vacuum saying it has no map."""
    vacuum = c102gl_home(setup_vacuum, {"code": 0, "message": "ok", "result": "unexpected"})
    vacuum.home.lan.online = False
    await vacuum.setup()

    with pytest.raises(HomeAssistantError) as exc_info:
        await vacuum.entry.runtime_data.coordinator.force_update_data()
    await hass.async_block_till_done()

    assert exc_info.value.translation_key != "map_not_uploaded"
    health = vacuum.entry.runtime_data.coordinator.connector.health.as_dict()["stages"]
    assert health["map_name"]["reason"] == "lookup_failed"
    assert health["map_name"]["detail"] == {"history": "unreadable", "map_request": "unreadable"}


async def test_c102gl_failed_lookup_keeps_the_not_uploaded_repair(
    hass: HomeAssistant, setup_vacuum, freezer: FrozenDateTimeFactory
) -> None:
    """CodeRabbit on #191: a lookup nothing answered cleared the repair as if the vacuum had named a map."""
    vacuum = c102gl_home(setup_vacuum, {"code": 0, "message": "ok", "result": []})
    await vacuum.setup()
    issue_id = f"map_not_uploaded_{vacuum.entry.entry_id}"

    def repair() -> ir.IssueEntry | None:
        return ir.async_get(hass).async_get_issue(DOMAIN, issue_id)

    # 30 minutes of answers, plus the wait for the first one past them.
    await vacuum.cycles(freezer, int(NOT_UPLOADED_REPAIR_AFTER * 1.2 / DEFAULT_UPDATE_INTERVAL), failing=None)
    assert repair() is not None

    connector = vacuum.entry.runtime_data.coordinator.connector
    vacuum.home.cloud.encrypted_api("/user/get_user_device_data", {"code": 0, "message": "ok", "result": "unexpected"})
    vacuum.home.lan.online = False
    await vacuum.cycles(freezer, int(NOT_UPLOADED_REPAIR_AFTER / 5 / DEFAULT_UPDATE_INTERVAL), failing=None)
    assert connector.health.as_dict()["stages"]["map_name"]["reason"] == "lookup_failed"
    assert repair() is not None

    vacuum.home.lan.online = True
    vacuum.home.cloud.encrypted_api("/user/get_user_device_data", history(f"{OBJECT_NAME},{MAP_KEY}"))
    with lan_vacuum(vacuum.home.lan):
        await vacuum.entry.runtime_data.coordinator.force_update_data()
    await hass.async_block_till_done()
    assert repair() is None, "the vacuum named a map"


# --- routing ------------------------------------------------------------------------------------------


def test_only_the_c102gl_stored_as_xiaomi_is_read_the_dreame_way() -> None:
    assert vacuum_class(VacuumApi.XIAOMI, C102GL) is XiaomiDreameCloudVacuum
    assert VacuumApi.detect(C102GL) is VacuumApi.XIAOMI  # new entries store what they did
    # The other `_C102CN` models are untested on a real vacuum and keep the Xiaomi class.
    for model in ("xiaomi.vacuum.c102cn", "xiaomi.vacuum.d103cn", "xiaomi.vacuum.d110ch", "xiaomi.vacuum.ov81gl"):
        assert vacuum_class(VacuumApi.XIAOMI, model) is XiaomiCloudVacuum


# --- the vacuum class ---------------------------------------------------------------------------------


def c102gl(client: MagicMock | None = None, health: HealthRecorder | None = None) -> XiaomiDreameCloudVacuum:
    device_info = XiaomiCloudDeviceInfo(
        device_id=DEVICE_ID, name="Vacuum", model=C102GL, token=TOKEN, spec_type="", local_ip="192.0.2.10",
        mac="aa:bb:cc:dd:ee:01", server="de", home_id=1, user_id=int(USER_ID),
    )
    config = VacuumConfig(
        client=client or MagicMock(spec=XiaomiCloudClient), device_info=device_info, server="de",
        device_id=DEVICE_ID, host="192.0.2.10", token=TOKEN, model=C102GL,
        palette=ColorsPalette(), drawables=[], image_config=ImageConfig(), sizes=Sizes({}), texts=[],
        health=health,
    )
    return XiaomiDreameCloudVacuum(config)


def test_encrypted_map_with_its_key_is_drawn() -> None:
    vacuum = c102gl()
    vacuum._enc_key = MAP_KEY

    data = vacuum.decode_and_parse(c102gl_map(0))

    assert (data.image.dimensions.width, data.image.dimensions.height) == (3, 2)


def test_unencrypted_map_is_drawn() -> None:
    """An object name without a key is an unencrypted upload."""
    data = c102gl().decode_and_parse(plain_map(build_frame(width=4, height=2)))

    assert (data.image.dimensions.width, data.image.dimensions.height) == (4, 2)


@pytest.mark.parametrize("wrong", ["key", "iv"])
def test_map_that_cannot_be_decrypted_is_a_parse_failure_with_its_reason(wrong: str) -> None:
    """A wrong key, or a wrong IV in the table (not checked against the plugin), is an unreadable map
    with a reason in Download diagnostics, never a crash or "cannot be decrypted yet"."""
    health = HealthRecorder()
    vacuum = c102gl(health=health)
    vacuum._enc_key = "another-key" if wrong == "key" else MAP_KEY
    raw = c102gl_map(0) if wrong == "key" else encrypted_map(build_frame(), MAP_KEY, "0123456789abcdef")

    with pytest.raises(FailedMapParseException):
        vacuum.decode_and_parse(raw)

    stage = health.as_dict()["stages"]["map_parse"]
    assert (stage["status"], stage["reason"]) == ("failed", "unpack_failed")
    assert stage["detail"]["iv_source"] == "xiaomi_dreame"


async def test_map_request_names_the_map_when_the_history_has_none() -> None:
    client = MagicMock(spec=XiaomiCloudClient)
    client.get_api_url.return_value = API
    client.call_api = AsyncMock(return_value=ApiReply({"code": 0, "result": []}))
    client.call_device_rpc = AsyncMock(return_value={"code": 0, "result": {"code": 0, "out": [
        {"piid": 1, "value": ""}, {"piid": 3, "value": f"{OBJECT_NAME},{MAP_KEY}"},
    ]}})
    vacuum = c102gl(client)

    assert await vacuum.get_map_name() == "7"
    assert vacuum._enc_key == MAP_KEY
    assert vacuum._object_path == OBJECT_NAME
    sent = client.call_device_rpc.call_args
    assert sent.args[1] == "action"
    assert sent.kwargs["parameters"]["in"] == [
        {"piid": 2, "value": '{"req_type":1,"frame_type":"I","force_type":1}'}
    ]


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (f"{OBJECT_NAME},{MAP_KEY}", (OBJECT_NAME, MAP_KEY)),
        (json.dumps([f"{OBJECT_NAME},{MAP_KEY}"]), (OBJECT_NAME, MAP_KEY)),
        (OBJECT_NAME, (OBJECT_NAME, None)),
        ("no-slashes,key", None),
        ("a//b,key", None),
        (7, None),
        (None, None),
    ],
)
def test_object_name_shapes(value: Any, expected: tuple[str, str | None] | None) -> None:
    assert parse_object_name(value) == expected


def test_only_the_newest_upload_in_the_history_is_taken() -> None:
    older = f"{USER_ID}/{DEVICE_ID}/6,older"
    assert object_name_from_history(history(f"{OBJECT_NAME},{MAP_KEY}", older)) == (OBJECT_NAME, MAP_KEY)
    assert object_name_from_history(history("unknown form", older)) is None
    assert object_name_from_history({"code": 0, "result": [None]}) is None
    assert object_name_from_history({"code": -1}) is None


async def test_unreadable_newest_upload_asks_the_vacuum_not_an_older_upload() -> None:
    """CodeRabbit on #191: the older upload's map was drawn as current, with nothing recorded."""
    health = HealthRecorder()
    named = {"code": 0, "result": {"code": 0, "out": [{"piid": 3, "value": f"{OBJECT_NAME},{MAP_KEY}"}]}}
    client = lookup_client(ApiReply(history("unknown form", f"{USER_ID}/{DEVICE_ID}/6,older")), named)

    assert await c102gl(client, health=health).get_map_name() == "7"
    assert health.as_dict()["stages"]["map_name"]["detail"] == {
        "mode": "action_6_1", "encrypted": True, "history": "unreadable_name",
    }


def test_map_request_answer_without_an_object_name() -> None:
    assert object_name_from_map_request({"result": {"code": 0, "out": [{"piid": 1, "value": "x"}]}}) is None
    assert object_name_from_map_request({"result": {"code": -1}}) is None


def lookup_client(history_answer: Any, request_answer: Any) -> MagicMock:
    """A cloud whose history read and map request answer (or raise) as given."""
    client = MagicMock(spec=XiaomiCloudClient)
    client.get_api_url.return_value = API
    client.call_api = AsyncMock(
        side_effect=history_answer if isinstance(history_answer, Exception) else None,
        return_value=history_answer,
    )
    client.call_device_rpc = AsyncMock(
        side_effect=request_answer if isinstance(request_answer, Exception) else None,
        return_value=request_answer,
    )
    return client


def timeout() -> FailedConnectionException:
    """A timeout as the cloud session raises it."""
    return FailedConnectionException(TimeoutError())


@pytest.mark.parametrize(
    ("history_answer", "request_answer", "map_name", "expected"),
    [
        (timeout(), {"code": 0, "result": {"code": 0, "out": []}}, NOT_UPLOADED,
         {"history": "error_TimeoutError", "map_request": "no_object_name"}),
        (ApiReply({"code": 0, "result": []}), {"code": 0, "result": {"code": 0}}, NOT_UPLOADED,
         {"history": "empty", "map_request": "no_object_name"}),
        (ApiReply({"code": 0, "result": []}), RuntimeError(), None,
         {"history": "empty", "map_request": "error_RuntimeError"}),
    ],
    ids=["history times out, vacuum names none", "history empty, vacuum names none", "history empty, request fails"],
)
async def test_an_answer_without_a_map_is_no_map_name(
    history_answer: Any, request_answer: Any, map_name: str | None, expected: dict[str, str]
) -> None:
    """Only the vacuum's own answer is its "not uploaded"; an empty history alone is no usable answer."""
    health = HealthRecorder()
    vacuum = c102gl(lookup_client(history_answer, request_answer), health=health)

    assert await vacuum.get_map_name() == map_name
    assert vacuum._map_name_answer(map_name) == ("not_uploaded" if map_name else "no_answer")
    stage = health.as_dict()["stages"]["map_name"]
    assert (stage["status"], stage["reason"], stage["detail"]) == ("failed", "no_object_name", expected)


@pytest.mark.parametrize(
    ("history_answer", "request_answer", "expected"),
    [
        (timeout(), None, {"history": "error_TimeoutError", "map_request": "no_response"}),
        (ApiReply(None, -8), RuntimeError(), {"history": "api_code_-8", "map_request": "error_RuntimeError"}),
        (ApiReply({"code": 0}), {"code": 0, "result": {"code": -2}},
         {"history": "unreadable", "map_request": "result_code_-2"}),
        (ApiReply(None, -8), {}, {"history": "api_code_-8", "map_request": "unreadable"}),
        (ApiReply(None, -8), {"code": -2, "message": "device offline"},
         {"history": "api_code_-8", "map_request": "unreadable"}),
        (RuntimeError(), None, {"history": "error_RuntimeError", "map_request": "no_response"}),
        (ApiReply(None, -8), {"code": 0, "result": None}, {"history": "api_code_-8", "map_request": "unreadable"}),
        (ApiReply(None, -8), {"code": 0, "result": {"out": []}},
         {"history": "api_code_-8", "map_request": "unreadable"}),
        (ApiReply({"code": 0, "result": []}), {"code": 0, "result": {"code": 0, "out": [{"piid": 3, "value": "7"}]}},
         {"history": "empty", "map_request": "unreadable_name"}),
        (ApiReply(history("7")), {"code": 0, "result": {"code": 0, "out": []}},
         {"history": "unreadable_name", "map_request": "no_object_name"}),
    ],
    ids=["history times out, no response", "history refused, request fails", "nothing readable",
         "request answers nothing", "vacuum offline", "history fails",
         "request result is null", "request result has no code",
         "request names an unknown form", "history names an unknown form"],
)
async def test_a_failed_lookup_is_a_download_failure_not_no_map(
    history_answer: Any, request_answer: Any, expected: dict[str, str]
) -> None:
    """CodeRabbit on #191: a lookup that failed must not read as "no map uploaded", which keeps an idle
    vacuum's shown map without counting a failure."""
    health = HealthRecorder()
    vacuum = c102gl(lookup_client(history_answer, request_answer), health=health)

    with pytest.raises(FailedMapDownloadException) as raised:
        await vacuum.get_map_name()
    assert not isinstance(raised.value, MapNotUploadedException)
    stage = health.as_dict()["stages"]["map_name"]
    assert (stage["status"], stage["reason"], stage["detail"]) == ("failed", "lookup_failed", expected)


@pytest.mark.parametrize(
    ("where", "failure"),
    [("history", FailedLoginException()), ("map request", FailedLoginException()), ("map request", timeout())],
    ids=["history session", "map request session", "map request out of reach"],
)
async def test_a_session_failure_is_left_to_the_session(where: str, failure: Exception) -> None:
    """An expired session is renewed or reported by the cloud session, and Xiaomi out of reach keeps the
    shown map (`cloud_unavailable`), neither taken for "no map"."""
    client = lookup_client(failure if where == "history" else ApiReply({"code": 0, "result": []}),
                           failure if where == "map request" else None)

    with pytest.raises(type(failure)):
        await c102gl(client).get_map_name()
