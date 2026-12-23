"""#188: the Xiaomi Robot Vacuum X20+ (xiaomi.vacuum.c102gl), a Dreame-built vacuum stored with the Xiaomi
map format, never got a map.

The reporter's diagnostics: map name "0" (`name_source` `default_0`, the c102gl spec has no Xiaomi map
property), then `map_url` `no_url` on `get_interim_file_url_pro`, which answered HTTP 200 without a URL.
The model announces its maps the Dreame way: object name and key in property 6/3, kept in the cloud's
history, or named by the map-req action 6/1. The map is a Dreame I-frame, AES-CBC encrypted with the
model's IV. Everything here is made up: no real account, key or map.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import threading
import time
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
from freezegun.api import FrozenDateTimeFactory
from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import issue_registry as ir
from vacuum_map_parser_base.config.color import ColorsPalette
from vacuum_map_parser_base.config.image_config import ImageConfig
from vacuum_map_parser_base.config.size import Sizes

from custom_components.better_xiaomi_cloud_map_extractor import connector as connector_module
from custom_components.better_xiaomi_cloud_map_extractor.connector.health import HealthRecorder
from custom_components.better_xiaomi_cloud_map_extractor.connector.platforms import vacuum_class
from custom_components.better_xiaomi_cloud_map_extractor.connector.utils.exceptions import (
    FailedConnectionException,
    FailedLoginException,
    FailedMapParseException,
    FailedMapDownloadException,
    MapNameLookupFailedException,
    MapNotUploadedException,
    UnexpectedResponseError,
)
from custom_components.better_xiaomi_cloud_map_extractor.connector.vacuums.base.cloud_run_state import OFF_UPDATES
from custom_components.better_xiaomi_cloud_map_extractor.connector.vacuums.base.model import VacuumApi, VacuumConfig
from custom_components.better_xiaomi_cloud_map_extractor.connector.vacuums.vacuum_xiaomi import XiaomiCloudVacuum
from custom_components.better_xiaomi_cloud_map_extractor.connector.vacuums.vacuum_xiaomi_dreame import (
    XiaomiDreameCloudVacuum,
    parse_object_name,
)
from custom_components.better_xiaomi_cloud_map_extractor.connector.xiaomi_cloud.api import ApiReply, FileDownload
from custom_components.better_xiaomi_cloud_map_extractor.connector.xiaomi_cloud.client import (
    XiaomiCloudClient,
    XiaomiCloudDeviceInfo,
)
from custom_components.better_xiaomi_cloud_map_extractor.const import DEFAULT_UPDATE_INTERVAL, DOMAIN
from custom_components.better_xiaomi_cloud_map_extractor.issues import FAILURE_THRESHOLD, NOT_UPLOADED_REPAIR_AFTER

from .const import TOKEN
from .dreame_map import build_frame, encrypted_map, plain_map
from .fake_miio import lan_vacuum
from .fake_xiaomi import API, USER_ID, FakeResponse, rc4_request_value
from .harness import ClientSessionGenerator, async_fire_time_changed, get_diagnostics_for_config_entry
from .ijai_map import DEVICE_ID
from .log_secrets import MAP_URL_QUERY
from .vacuum_home import IMAGE, MAP_URL, VENDORS, Vendor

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
class C102glVendor(Vendor):
    @property
    def secrets(self) -> dict[str, str]:
        return {"map key": MAP_KEY}  # every upload key starts with it


C102GL_VENDOR = C102glVendor(C102GL, "XIAOMI", {(2, 1): 6}, {(2, 1): 1}, c102gl_map)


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


def rpc_naming(vacuum: Any, obj_name: str):
    """The vacuum's cloud RPC, its map request answered with an object name."""
    def answer(request: dict[str, Any]) -> Any:
        if request["method"] == "action":
            return named_answer(obj_name)
        return vacuum.home.lan.cloud_rpc(request)
    return answer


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
    detail = stages["map_name"]["detail"]
    assert (detail["mode"], detail["encrypted"]) == ("history_6_3", True)
    assert detail["upload_age_s"] > 0  # an old upload shows in a report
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
    # Read before and after each map request: listed for the second one.
    answers = iter([EMPTY] * 3)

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
    assert health["map_name"]["detail"] == {"history": "unreadable"}
    assert health["map_request"]["reason"] == "api_code_-2"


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


async def test_c102gl_upload_gone_from_the_cloud_is_replaced_by_the_vacuums(
    hass: HomeAssistant, setup_vacuum
) -> None:
    """The independent review of #191: a history naming an upload Xiaomi no longer has kept the vacuum
    from ever being asked for its map."""
    vacuum = c102gl_home(setup_vacuum, history(f"{USER_ID}/{DEVICE_ID}/6,gone"))
    vacuum.home.cloud.encrypted_rpc(f"/v2/home/rpc/{DEVICE_ID}", rpc_naming(vacuum, OBJECT_NAME))
    await vacuum.setup()

    with lan_vacuum(vacuum.home.lan):
        await vacuum.entry.runtime_data.coordinator.force_update_data()
    await hass.async_block_till_done()

    assert vacuum.home.downloads == 1
    assert vacuum.entry.runtime_data.coordinator.data.map_data is not None


async def test_c102gl_history_failure_never_raises_the_not_uploaded_repair(
    hass: HomeAssistant, setup_vacuum, freezer: FrozenDateTimeFactory
) -> None:
    vacuum = c102gl_home(setup_vacuum, {"code": -8, "message": "refused"})
    await vacuum.setup()
    await vacuum.cycles(freezer, int(NOT_UPLOADED_REPAIR_AFTER * 1.2 / DEFAULT_UPDATE_INTERVAL), failing=None)

    issues = ir.async_get(hass)
    assert issues.async_get_issue(DOMAIN, f"map_not_uploaded_{vacuum.entry.entry_id}") is None
    assert issues.async_get_issue(DOMAIN, f"map_download_failing_{vacuum.entry.entry_id}") is not None


async def test_c102gl_force_update_asks_the_vacuum_past_an_unchanged_history(
    hass: HomeAssistant, setup_vacuum
) -> None:
    vacuum = c102gl_home(setup_vacuum, history(f"{OBJECT_NAME},{MAP_KEY}"))
    await vacuum.setup()
    assert not [c for c in vacuum.home.lan.cloud_calls if c["method"] == "action"]

    with lan_vacuum(vacuum.home.lan):
        await vacuum.entry.runtime_data.coordinator.force_update_data()

    assert len([c for c in vacuum.home.lan.cloud_calls if c["method"] == "action"]) == 1


async def test_c102gl_not_uploaded_counts_when_the_reask_fails(hass: HomeAssistant, setup_vacuum) -> None:
    """The vacuum said "not uploaded"; the same update's re-ask failing does not take that back."""
    vacuum = c102gl_home(setup_vacuum, EMPTY)
    answers = iter([{"code": 0, "message": "ok", "result": {"code": 0}}])
    real = vacuum.home.lan.cloud_rpc

    def answer(request: dict[str, Any]) -> Any:
        return next(answers, {"code": -2}) if request["method"] == "action" else real(request)

    vacuum.home.cloud.encrypted_rpc(f"/v2/home/rpc/{DEVICE_ID}", answer)
    await vacuum.setup()

    connector = vacuum.entry.runtime_data.coordinator.connector
    record = connector.health.as_dict()["stages"]["map_name"]
    assert (record["reason"], record["counts"]["failed"]) == ("map_not_uploaded", 1), "one record per update"
    assert vacuum.entry.runtime_data.coordinator.data.map_not_uploaded_answer


async def test_c102gl_docked_with_its_map_shown_is_idle(
    hass: HomeAssistant, setup_vacuum, freezer: FrozenDateTimeFactory
) -> None:
    vacuum = c102gl_home(setup_vacuum, history(f"{OBJECT_NAME},{MAP_KEY}"))
    await vacuum.setup()
    await vacuum.cycles(freezer, 30)
    asked = len(vacuum.home.cloud.calls(f"{API}/user/get_user_device_data"))
    await vacuum.cycles(freezer, 30)

    assert len(vacuum.home.cloud.calls(f"{API}/user/get_user_device_data")) == asked
    assert vacuum.home.downloads == 1

    with lan_vacuum(vacuum.home.lan):
        await vacuum.entry.runtime_data.coordinator.force_update_data()
    assert vacuum.home.downloads == 1, "the same upload is not downloaded again"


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
    client = lookup_client(ApiReply({"code": 0, "result": []}), named_answer(OBJECT_NAME))
    vacuum = c102gl(client)

    assert await vacuum.get_map_name() == "7"
    assert (vacuum._object_path, vacuum._enc_key) == (OBJECT_NAME, MAP_KEY)
    sent = client.call_device_rpc_reply.call_args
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


def named_answer(obj_name: str, key: str = MAP_KEY) -> dict[str, Any]:
    """The vacuum's answer to a map request, naming an object."""
    return {"code": 0, "result": {"code": 0, "out": [
        {"piid": 1, "value": ""}, {"piid": 3, "value": f"{obj_name},{key}"},
    ]}}


def lookup_client(history_answer: Any, request_answer: Any) -> MagicMock:
    """A cloud whose history read and map request answer (or raise) as given."""
    def answering(answer: Any) -> AsyncMock:
        if isinstance(answer, Exception):
            return AsyncMock(side_effect=answer)
        return AsyncMock(return_value=answer if isinstance(answer, ApiReply) else ApiReply(answer))

    client = MagicMock(spec=XiaomiCloudClient)
    client.get_api_url.return_value = API
    client.call_api = answering(history_answer)
    client.call_device_rpc_reply = answering(request_answer)
    return client


def timeout() -> FailedConnectionException:
    """A timeout as the cloud session raises it."""
    return FailedConnectionException(TimeoutError())


EMPTY = {"code": 0, "result": []}
NAMES_NONE = {"code": 0, "result": {"code": 0, "out": []}}


@pytest.mark.parametrize("empty_history", [EMPTY, history("")], ids=["no entry", "empty value"])
@pytest.mark.parametrize(
    "nameless", [NAMES_NONE, {"code": 0, "result": {"code": 0}},
                 {"code": 0, "result": {"code": 0, "out": [{"piid": 3, "value": '[""]'}]}}],
    ids=["no out", "code only", "empty value"],
)
async def test_not_uploaded_needs_both_lookups_to_say_so(empty_history: Any, nameless: Any) -> None:
    health = HealthRecorder()
    vacuum = c102gl(lookup_client(empty_history, nameless), health=health)

    with pytest.raises(MapNotUploadedException) as raised:
        await vacuum.get_map()

    assert raised.value.explicit
    assert "map_name" not in health.as_dict()["stages"]  # recorded once, by the connector


# Every other pair of answers without a readable name: (answer, its reason in the health record).
HISTORY_FAILURES = {
    "timeout": (timeout(), "error_TimeoutError"),
    "http 500": (FailedConnectionException(UnexpectedResponseError(500)), "http_500"),
    "other error": (RuntimeError(), "error_RuntimeError"),
    "plain refusal": (ApiReply(None, -8), "api_code_-8"),
    "encrypted refusal": ({"code": -8, "message": "x"}, "api_code_-8"),
    "plain error without a code": (ApiReply(None), "no_response"),
    "no result": ({"code": 0}, "unreadable"),
    "null result": ({"code": 0, "result": None}, "unreadable"),
    "unknown form": (history("7"), "unreadable_name"),
    "unknown form, older readable": (history("7", f"{OBJECT_NAME},{MAP_KEY}"), "unreadable_name"),
    "unknown entry": ({"code": 0, "result": [None]}, "unreadable_name"),
    "entry without a value": ({"code": 0, "result": [{"time": 1}]}, "unreadable_name"),
}
REQUEST_FAILURES = {
    "timeout": (timeout(), "error_TimeoutError"),
    "http 500": (FailedConnectionException(UnexpectedResponseError(500)), "http_500"),
    "other error": (RuntimeError(), "error_RuntimeError"),
    "plain refusal": (ApiReply(None, -8), "api_code_-8"),
    "offline": ({"code": -2, "message": "device offline"}, "api_code_-2"),
    "plain error without a code": (ApiReply(None), "no_response"),
    "action refused": ({"code": 0, "result": {"code": -4004}}, "result_code_-4004"),
    "empty body": ({}, "unreadable"),
    "null result": ({"code": 0, "result": None}, "unreadable"),
    "no action code": ({"code": 0, "result": {"out": []}}, "unreadable"),
    "unreadable out": ({"code": 0, "result": {"code": 0, "out": "x"}}, "unreadable"),
    "unknown form": ({"code": 0, "result": {"code": 0, "out": [{"piid": 3, "value": "7"}]}}, "unreadable_name"),
}
OUTAGES = ("timeout", "http 500")


@pytest.mark.parametrize("request_case", [*REQUEST_FAILURES, "names none"])
@pytest.mark.parametrize("history_case", [*HISTORY_FAILURES, "empty"])
async def test_a_failed_lookup_is_never_not_uploaded(history_case: str, request_case: str) -> None:
    """The independent review of #191: a refused or unreachable history with a nameless map request
    raised "has stopped uploading its map" while newer uploads existed."""
    if (history_case, request_case) == ("empty", "names none"):
        return  # `test_not_uploaded_needs_both_lookups_to_say_so`
    history_answer, history_reason = HISTORY_FAILURES.get(history_case, (EMPTY, "empty"))
    request_answer, request_reason = REQUEST_FAILURES.get(request_case, (NAMES_NONE, "no_object_name"))
    health = HealthRecorder()
    vacuum = c102gl(lookup_client(history_answer, request_answer), health=health)
    # Only when Xiaomi answered neither is it the cloud that is out of reach.
    outage = history_case in OUTAGES and request_case in OUTAGES

    with pytest.raises(FailedConnectionException if outage else MapNameLookupFailedException):
        await vacuum.get_map()

    stage = health.as_dict()["stages"]["map_name"]
    assert (stage["status"], stage["reason"]) == ("failed", "lookup_failed")
    assert stage["detail"] == {"history": history_reason}
    request = health.as_dict()["stages"]["map_request"]
    if request_reason in ("no_object_name", "unreadable_name"):
        assert request["detail"] == {"named_upload": None if request_reason == "unreadable_name" else False}
    else:
        assert (request["status"], request["reason"], request["detail"]) == ("failed", request_reason, {})


@pytest.mark.parametrize("history_case", [*HISTORY_FAILURES, "empty"])
async def test_a_map_the_vacuum_names_is_used_whatever_the_history_said(history_case: str) -> None:
    history_answer, history_reason = HISTORY_FAILURES.get(history_case, (EMPTY, "empty"))
    updates = Updates(history_answer, named_answer(OBJECT_NAME))

    assert await updates.run() == "7"
    record = updates.map_name()
    assert record["status"] == "ok"
    assert record["detail"] == {
        "mode": "action_6_1", "encrypted": True, "history": history_reason,
    }


@pytest.mark.parametrize("where", ["history", "map request"])
async def test_a_session_failure_is_left_to_the_session(where: str) -> None:
    """An expired session is renewed or reported by the cloud session, not taken for "no map"."""
    failure = FailedLoginException()
    client = lookup_client(failure if where == "history" else EMPTY, failure)

    with pytest.raises(FailedLoginException):
        await c102gl(client).get_map_name()


# --- which upload is drawn ----------------------------------------------------------------


def upload(number: int) -> str:
    return f"{USER_ID}/{DEVICE_ID}/{number}"


NOW = int(time.time())  # one for all answers: an upload keeps its time


def listing(*uploads: tuple[int, int | None], key: str = MAP_KEY) -> dict[str, Any]:
    """A history of (upload, its age in seconds or None without a time), newest first."""
    return {"code": 0, "result": [
        {"value": f"{upload(number)},{key}", **({} if age is None else {"time": NOW - age})} for number, age in uploads
    ]}


class Updates:
    """Updates of one vacuum against a cloud that serves every upload but those in `gone`."""

    def __init__(self, history_answer: Any, request_answer: Any) -> None:
        self.gone: set[int] = set()
        self.garbled: set[int] = set()
        self.unencrypted = False
        self.downloads = 0
        self.health = HealthRecorder()
        self.client = lookup_client(history_answer, request_answer)
        self._history = self.client.call_api
        self.client.call_api = self._call_api
        self.client.download_file = self._download
        self.vacuum = c102gl(self.client, health=self.health)

    async def _call_api(self, url: str, params: dict[str, str]) -> ApiReply:
        if url.endswith("/user/get_user_device_data"):
            return await self._history(url, params)
        number = int(json.loads(params["data"])["obj_name"].rsplit("/", 1)[-1])
        url = f"{MAP_URL}/{'garbled' if number in self.garbled else 'map'}"
        return ApiReply({"code": 0, "result": {} if number in self.gone else {"url": url}})

    async def _download(self, url: str | None) -> FileDownload:
        if url is None:
            return FileDownload(None)
        self.downloads += 1
        if self.unencrypted:
            return FileDownload(plain_map(build_frame()))
        return FileDownload(b"garbled" if url.endswith("garbled") else c102gl_map(0))

    def answers(self, history_answer: Any = None, request_answer: Any = None) -> None:
        fresh = lookup_client(history_answer, request_answer)
        if history_answer is not None:
            self._history = fresh.call_api
        if request_answer is not None:
            self.client.call_device_rpc_reply = fresh.call_device_rpc_reply

    def answers_in_turn(self, *history_answers: Any) -> None:
        """One history answer per read; the last one stays."""
        clients = [lookup_client(answer, None).call_api for answer in history_answers]

        async def answer(url: str, params: Any) -> ApiReply:
            return await (clients.pop(0) if len(clients) > 1 else clients[0])(url, params)

        self._history = answer

    async def run(self, *, needed: bool = False, rendered: bool = True) -> str | None:
        """One update: the name of the map drawn, which the connector could render or not."""
        name = (await self.vacuum.get_map(map_needed=needed)).map_data.map_name
        if rendered:
            self.vacuum.map_shown()
        return name

    @property
    def requests(self) -> int:
        return self.client.call_device_rpc_reply.await_count

    def map_name(self) -> dict[str, Any]:
        return self.health.as_dict()["stages"]["map_name"]


HOUR = 3600


async def test_the_history_decides_and_the_vacuum_is_only_asked_to_upload() -> None:
    updates = Updates(listing((7, 600)), named_answer(upload(8)))
    assert await updates.run(needed=True) == "7"
    assert updates.requests == 0, "a new upload needs no request"
    assert await updates.run() == "7"
    assert updates.requests == 0, "an idle vacuum with its map shown is left alone"

    assert await updates.run(needed=True) == "7", "not in the history: no telling whether it is newer"
    assert updates.requests == 1
    updates.answers(listing((8, 5), (7, 600)))
    assert await updates.run() == "8"


@pytest.mark.parametrize("rereads", [1, 2, 4])
async def test_a_requested_upload_is_drawn_as_soon_as_the_history_lists_it(rereads: int) -> None:
    updates = Updates(listing((7, 600)), named_answer(upload(8)))
    await updates.run()
    reads = 0

    async def answer(url: str, params: Any) -> ApiReply:
        nonlocal reads
        reads += 1
        return ApiReply(listing((8, 0), (7, 600)) if reads > rereads else listing((7, 600)))

    updates._history = answer
    assert await updates.run(needed=True) == "8"
    assert reads == rereads + 1


async def test_a_requested_upload_under_a_used_name_is_waited_for() -> None:
    before = listing((1, 300), (0, 600))
    updates = Updates(before, named_answer(upload(0)))
    await updates.run()
    updates.answers_in_turn(before, before, before, listing((0, 0), (1, 300)))
    assert await updates.run(needed=True) == "0"
    assert updates.health.as_dict()["stages"]["map_request"]["reason"] == "new_upload"


@pytest.mark.parametrize("needed", [False, True], ids=["idle", "needed"])
@pytest.mark.parametrize("bad", [listing((6, 900)), timeout(), {"code": -8}], ids=["older", "timeout", "refused"])
async def test_one_bad_history_answer_does_not_fail_the_update(bad: Any, needed: bool) -> None:
    updates = Updates(listing((7, 600), (6, 900)), NAMES_NONE)
    await updates.run()
    updates.answers_in_turn(bad, listing((8, 5), (7, 600)))
    assert await updates.run(needed=needed) == "8"
    assert updates.map_name()["counts"]["failed"] == 0
    assert updates.requests == 0


async def test_a_first_map_waits_for_the_second_history_answer() -> None:
    updates = Updates(EMPTY, named_answer(upload(9)))
    updates.answers_in_turn(timeout(), listing((8, 60)))
    assert await updates.run(needed=True) == "8"
    assert updates.requests == 0


@pytest.mark.parametrize("answer", [timeout(), {"code": -2}, NAMES_NONE], ids=["timeout", "offline", "names none"])
async def test_a_request_without_an_upload_leaves_the_historys_newest(answer: Any) -> None:
    updates = Updates(listing((7, 600)), answer)
    await updates.run(needed=True)
    assert await updates.run(needed=True) == "7"
    record = updates.map_name()
    assert (record["status"], record["reason"]) == ("ok", "ok")
    request = updates.health.as_dict()["stages"]["map_request"]
    assert request["status"] == ("degraded" if answer is NAMES_NONE else "failed")
    assert record["detail"]["mode"] == "history_6_3" and record["detail"]["upload_age_s"] >= 600


async def test_the_vacuums_name_gives_the_first_map_only() -> None:
    updates = Updates(EMPTY, named_answer(upload(8)))
    assert await updates.run(needed=True) == "8"
    updates.answers(request_answer=named_answer(upload(3)))
    with pytest.raises(MapNameLookupFailedException):
        await updates.run(needed=True)
    updates.answers(listing((9, 5), (8, 60)))
    assert await updates.run() == "9"


async def test_uploads_listed_before_the_vacuum_named_the_shown_one_are_older() -> None:
    updates = Updates(listing((6, 600), (5, 900)), named_answer(upload(7)))
    updates.gone = {5, 6}
    assert await updates.run(needed=True) == "7"
    updates.gone = set()
    for needed in (False, True):
        assert await updates.run(needed=needed) == "7"
    updates.answers(listing((8, 5), (6, 600)))
    assert await updates.run() == "8"


@pytest.mark.parametrize("needed", [False, True], ids=["idle", "needed"])
@pytest.mark.parametrize("history_case", HISTORY_FAILURES)
async def test_an_unreadable_history_never_freezes_the_map_in_silence(history_case: str, needed: bool) -> None:
    answer, reason = HISTORY_FAILURES[history_case]
    updates = Updates(listing((7, 600)), named_answer(upload(8)))
    await updates.run()
    updates.answers(answer)
    for _ in range(3):
        with pytest.raises(FailedConnectionException if history_case in OUTAGES else MapNameLookupFailedException):
            await updates.run(needed=needed)
        record = updates.map_name()
        assert (record["status"], record["reason"], record["detail"]) == ("failed", "lookup_failed", {"history": reason})
    assert updates.requests == 0, "no upload can be ordered: the vacuum is not asked for one"
    updates.answers(listing((8, 5), (7, 600)))
    assert await updates.run() == "8"


async def test_a_history_emptied_while_idle_keeps_the_map() -> None:
    updates = Updates(listing((7, 600)), NAMES_NONE)
    await updates.run()
    updates.answers(EMPTY)
    with pytest.raises(MapNotUploadedException):  # an idle vacuum keeps its map on this one, without a failure
        await updates.run()
    assert updates.requests == 0


# --- order: the answer listing the shown upload, then what was listed below it, then Xiaomi's times ----


@pytest.mark.parametrize(
    ("drawn", "then"),
    [
        (listing((1, -86400)), listing((2, 60), (1, -86400))),
        (listing((1, 600)), listing((2, 1_700_000_000), (1, 600))),
        (listing((1, 600)), listing((2, None), (1, 600))),
        (listing((1, None)), listing((2, 60), (1, None))),
        (listing((1, None)), listing((2, 60), (1, 90))),
        (listing((1, 600)), listing((2, 60), (1, None))),
        (listing((1, 600)), listing((2, 600), (1, 600))),
        (listing((1, 600)), listing((2, 60))),
        (listing((1, None)), listing((2, None))),
    ],
    ids=["shown one dated ahead", "new one dated 1970", "new one without time", "shown one without time",
         "shown one dated since", "shown one losing its time", "same second", "shown one not listed", "no times"],
)
async def test_a_newer_upload_is_drawn(drawn: Any, then: Any) -> None:
    updates = Updates(drawn, NAMES_NONE)
    assert await updates.run() == "1"
    updates.answers(then)
    assert await updates.run() == "2"


@pytest.mark.parametrize("needed", [False, True], ids=["idle", "needed"])
@pytest.mark.parametrize(
    ("drawn", "then"),
    [
        (listing((9, 60), (8, 120)), listing((8, 120), (7, 600))),
        (listing((9, 60)), listing((8, 120))),
        (listing((9, None), (8, None)), listing((8, None), (7, None))),
        (listing((9, 60), (8, 60)), listing((8, 60), (7, 90))),
        (listing((9, 86400), (8, 60)), listing((8, 60))),
        (listing((9, 100), (8, 200)), listing((8, 200), (9, 300))),
        (listing((9, 100)), listing((8, 110), (9, 150))),
    ],
    ids=["times", "times only", "no times", "same second", "shown one dated wrong", "reused name",
         "reused name, unseen top"],
)
async def test_a_history_going_back_never_brings_an_older_map(drawn: Any, then: Any, needed: bool) -> None:
    """Every order defect the reviews of #191 found: none may draw an older map, nor pass as up to date."""
    updates = Updates(drawn, named_answer(upload(8)))
    assert await updates.run() == "9"
    updates.answers(then)
    with pytest.raises(MapNameLookupFailedException):
        await updates.run(needed=needed)
    assert updates.map_name()["detail"]["history"] == "older_answer"
    assert updates.downloads == 1
    updates.answers(drawn)
    assert await updates.run() == "9"
    assert updates.downloads == 1


@pytest.mark.parametrize("ahead", [HOUR, 0, -HOUR], ids=["ahead", "right", "behind"])
async def test_home_assistants_clock_never_orders_uploads(ahead: int) -> None:
    updates = Updates(timeout(), named_answer(upload(8)))
    assert await updates.run(needed=True) == "8"
    updates.answers(listing((9, 5 + ahead), (8, 60 + ahead)))
    assert await updates.run() == "9"


@pytest.mark.parametrize("key", ["", MAP_KEY], ids=["unencrypted", "same key"])
async def test_a_reused_upload_name_is_a_new_upload(key: str) -> None:
    """The independent review of #191: the map froze on the upload before, and Force did not help."""
    updates = Updates(listing((0, 900), key=key), NAMES_NONE)
    updates.unencrypted = not key
    await updates.run()
    await updates.run()
    assert updates.downloads == 1, "unchanged"
    updates.answers(listing((0, 600), key=key))
    assert await updates.run() == "0"
    assert updates.downloads == 2, "uploaded again under its name: not the cached map"
    assert 600 <= updates.map_name()["detail"]["upload_age_s"] < 900

    updates.answers(listing((1, 500), (0, 600), key=key))
    assert await updates.run() == "1"
    updates.answers(listing((0, 300), (1, 500), (0, 600), key=key))
    assert await updates.run() == "0"


# --- an upload that cannot be drawn --------------------------------------------------------------------


@pytest.mark.parametrize("why", ["unavailable", "unreadable"])
async def test_an_upload_that_cannot_be_drawn_gives_way_to_the_next(why: str) -> None:
    updates = Updates(listing((9, 60), (8, 120)), NAMES_NONE)
    (updates.gone if why == "unavailable" else updates.garbled).add(9)
    failure = FailedMapDownloadException if why == "unavailable" else FailedMapParseException
    assert await updates.run(needed=True) == "8"
    assert updates.map_name()["detail"]["upload_age_s"] >= 120, "describes the map drawn"
    for _ in range(2):
        with pytest.raises(failure):  # the shown map is not up to date
            await updates.run(needed=True)
        record = updates.map_name()
        assert (record["status"], record["reason"]) == ("degraded", f"history_upload_{why}")
    events = [e for e in updates.health.as_dict()["recent_events"] if e["stage"] == "map_name"]
    assert [e["count"] for e in events] == [3], "one record per update"

    requests = updates.requests
    with pytest.raises(failure):
        await updates.run()
    assert updates.requests == requests + 1, "an idle vacuum too is asked for another upload"
    updates.gone, updates.garbled = set(), set()
    assert await updates.run() == "9"
    assert await updates.run() == "9"
    assert updates.requests == requests + 1


async def test_an_upload_gone_is_replaced_by_the_one_requested() -> None:
    updates = Updates(listing((9, 60), (8, 120)), NAMES_NONE)
    await updates.run()
    updates.gone = {10}
    before, after = listing((10, 30), (9, 60)), listing((11, 0), (10, 30), (9, 60))
    updates.client.call_device_rpc_reply = AsyncMock(
        side_effect=lambda *_, **__: updates.answers(after) or ApiReply(named_answer(upload(11)))
    )
    updates.answers(before)
    assert await updates.run(needed=True) == "11"


async def test_no_upload_that_can_be_drawn_is_a_failure() -> None:
    updates = Updates(listing((9, 60)), NAMES_NONE)
    await updates.run()
    updates.gone = {10, 11}
    updates.answers(listing((11, 5), (10, 30)))
    with pytest.raises(FailedMapDownloadException):
        await updates.run(needed=True)
    updates.garbled, updates.gone = {10, 11}, set()
    with pytest.raises(FailedMapParseException):
        await updates.run(needed=True)


async def test_what_was_listed_below_the_shown_upload_stays_older_after_a_failed_update() -> None:
    updates = Updates(EMPTY, NAMES_NONE)
    updates.unencrypted = True  # without a key and a time, the shown upload is downloaded again
    updates.answers(request_answer=named_answer(upload(3), key=""))
    assert await updates.run(needed=True) == "3"
    updates.gone = {3}
    updates.answers(listing((3, None), (2, None), key=""), NAMES_NONE)
    with pytest.raises(FailedMapDownloadException):
        await updates.run()
    updates.answers(listing((2, None), key=""))
    with pytest.raises(MapNameLookupFailedException):
        await updates.run()


async def test_uploads_known_as_older_stay_so_when_the_history_moves_past_them() -> None:
    updates = Updates(listing((3, None), (2, None)), NAMES_NONE)
    await updates.run()
    updates.gone = {4, 5}
    updates.answers(listing((5, None), (4, None), (3, None)))
    assert await updates.run() == "3"
    updates.answers(listing((2, None)))
    with pytest.raises(MapNameLookupFailedException):
        await updates.run()


async def test_older_uploads_are_remembered_past_a_new_one() -> None:
    updates = Updates(listing(*((n, None) for n in (6, 5, 4, 3, 2))), NAMES_NONE)
    await updates.run()
    updates.answers(listing(*((n, None) for n in (8, 7, 6, 5, 4))))
    assert await updates.run() == "8"
    for back in (listing((2, None), (1, None)), listing((6, None))):
        updates.answers(back)
        with pytest.raises(MapNameLookupFailedException):
            await updates.run()


async def test_a_shown_upload_dated_ahead_does_not_hold_back_a_history_that_moved_on() -> None:
    updates = Updates(listing((9, -86400), (8, 900), (7, 960)), NAMES_NONE)
    await updates.run()
    updates.answers(listing(*((n, 60 * (20 - n)) for n in (15, 14, 13, 12, 11))))
    assert await updates.run() == "15"
    updates.answers(listing((16, -90000), (15, 300), (14, 360)))
    assert await updates.run() == "16", "the next one dated ahead"
    updates.answers(listing(*((n, 30 - n) for n in (22, 21, 20, 19, 18))))
    assert await updates.run() == "22"


@pytest.mark.parametrize(("shown_age", "listed_age"), [(100, None), (None, 300), (None, None)])
async def test_an_older_upload_above_the_shown_ones_reused_name_stays_older(
    shown_age: int | None, listed_age: int | None
) -> None:
    """The review of #191: an entry that may be an earlier use of the shown name proves nothing above it is new."""
    updates = Updates(listing((9, shown_age), (8, 200)), NAMES_NONE)
    assert await updates.run() == "9"
    updates.answers(listing((8, 200), (9, listed_age)))
    with pytest.raises(MapNameLookupFailedException):
        await updates.run()
    updates.answers(listing((10, 50), (9, shown_age), (8, 200)))
    assert await updates.run() == "10"


async def test_a_short_answer_going_back_is_not_a_history_that_moved_on() -> None:
    updates = Updates(listing((10, 60), (8, 180)), NAMES_NONE)
    await updates.run()
    updates.answers(listing((9, 120)))
    with pytest.raises(MapNameLookupFailedException):
        await updates.run()


async def test_a_reused_name_once_known_without_a_time_is_new_when_dated_later() -> None:
    updates = Updates(EMPTY, named_answer(upload(0)))
    await updates.run(needed=True)
    updates.answers(listing((1, 600)))
    assert await updates.run() == "1"
    updates.answers(listing((0, 60), (4, 120), (3, 180), (2, 240), (5, 300)))
    assert await updates.run() == "0"


async def test_a_reused_name_is_new_although_an_older_upload_is_dated_later_than_the_shown_one() -> None:
    updates = Updates(listing((1, 600)), NAMES_NONE)
    await updates.run()
    updates.answers(listing((1, None), (0, 300), (2, None), (1, 600)))
    assert await updates.run() == "1", "the first one passes for the one shown"
    updates.answers(listing((2, 60), (1, 120)))
    assert await updates.run() == "2"


async def test_two_uploads_dated_ahead_in_a_row_do_not_hold_back_a_history_that_moved_on() -> None:
    updates = Updates(listing((9, -86400), (8, 900), (7, 960)), NAMES_NONE)
    await updates.run()
    updates.answers(listing((10, -90000), (9, -86400), (8, 900)))
    assert await updates.run() == "10"
    updates.answers(listing(*((n, 60 * (20 - n)) for n in (15, 14, 13, 12, 11))))
    assert await updates.run() == "15"


async def test_an_upload_dated_ahead_and_overtaken_in_the_list_blocks_nothing_later() -> None:
    updates = Updates(listing((9, -86400), (8, 900)), NAMES_NONE)
    await updates.run()
    updates.answers(listing((10, 600), (9, -86400), (8, 900)))
    assert await updates.run() == "10"
    updates.answers(listing((16, -90000), (10, 600), (9, -86400)))
    assert await updates.run() == "16"
    updates.answers(listing(*((n, 30 - n) for n in (22, 21, 20, 19, 18))))
    assert await updates.run() == "22"


async def test_a_repeat_download_that_fails_keeps_the_shown_map() -> None:
    """The independent review of #191: an upload first dated later is read again, in case its name was reused."""
    updates = Updates(EMPTY, named_answer(upload(8)))
    await updates.run(needed=True)
    updates.gone = {8}
    updates.answers(listing((8, 5)))
    assert await updates.run() == "8"
    assert updates.map_name()["reason"] == "history_upload_unavailable"
    updates.gone = set()
    for _ in range(3):
        assert await updates.run() == "8"
        assert updates.map_name()["reason"] == "ok"
    assert updates.downloads == 2


# --- whether requested uploads reach the history (`map_request` in Download diagnostics) ---------------


SHOWN = listing((7, 600))


@pytest.mark.parametrize(
    ("before", "answer", "after", "status", "reason", "detail", "map_name"),
    [
        (SHOWN, named_answer(upload(8)), listing((8, 0), (7, 600)), "ok", "new_upload", {"named_upload": True}, "ok"),
        (SHOWN, NAMES_NONE, listing((8, 0), (7, 600)), "ok", "new_upload", {"named_upload": False}, "ok"),
        (SHOWN, named_answer(upload(8)), SHOWN, "degraded", "no_new_upload", {"named_upload": True}, "ok"),
        (SHOWN, named_answer("7"), SHOWN, "degraded", "no_new_upload", {"named_upload": None}, "ok"),
        (SHOWN, NAMES_NONE, timeout(), "degraded", "history_unavailable", {"named_upload": False}, "ok"),
        (SHOWN, {"code": -2}, listing((8, 0), (7, 600)), "failed", "api_code_-2", {}, "ok"),
        (SHOWN, named_answer(upload(8)), listing((6, 900)),
         "degraded", "history_unavailable", {"named_upload": True}, "lookup_failed"),
        (listing((6, 900)), NAMES_NONE, listing((8, 300), (7, 600)),
         "degraded", "history_unavailable", {"named_upload": False}, "ok"),
        (EMPTY, NAMES_NONE, listing((8, 300), (7, 600)),
         "degraded", "history_unavailable", {"named_upload": False}, "ok"),
    ],
    ids=["listed", "listed, not named", "not listed", "unknown name", "history failed", "refused",
         "older answer after", "older answer before", "empty before"],
)
async def test_a_map_request_records_whether_the_history_listed_an_upload(
    before: Any, answer: Any, after: Any, status: str, reason: str, detail: dict[str, Any], map_name: str
) -> None:
    """The council on #188: an older or missing answer gives no verdict, or a redesign starts on a false one."""
    updates = Updates(SHOWN, NAMES_NONE)
    await updates.run()
    assert "map_request" not in updates.health.as_dict()["stages"]

    updates.answers(before)
    updates.client.call_device_rpc_reply = AsyncMock(
        side_effect=lambda *_, **__: updates.answers(after) or ApiReply(answer)
    )
    with contextlib.suppress(MapNameLookupFailedException):
        await updates.run(needed=True)
    assert updates.map_name()["reason"] == map_name
    record = updates.health.as_dict()["stages"]["map_request"]
    assert (record["status"], record["reason"], record["detail"]) == (status, reason, detail)
    assert sum(record["counts"].values()) == 1

    updates.answers(listing((8, 0), (7, 600)))
    await updates.run()
    await updates.run()
    assert updates.health.as_dict()["stages"]["map_request"] == record, "idle checks leave it for the diagnostics"


async def test_the_first_map_waits_for_the_requested_upload_to_be_listed() -> None:
    updates = Updates(EMPTY, named_answer(upload(8)))
    updates.answers_in_turn(EMPTY, EMPTY, EMPTY, listing((8, 1)))
    assert await updates.run(needed=True) == "8"
    record = updates.health.as_dict()["stages"]["map_request"]
    assert (record["status"], record["reason"]) == ("ok", "new_upload")
    assert updates.map_name()["detail"]["mode"] == "history_6_3"


async def test_an_upload_first_listed_without_a_time_is_not_a_new_one() -> None:
    updates = Updates(listing((8, None), (7, 600)), NAMES_NONE)
    updates.gone = {8}
    assert await updates.run() == "7"
    updates.client.call_device_rpc_reply = AsyncMock(
        side_effect=lambda *_, **__: updates.answers(listing((8, 300), (7, 600))) or ApiReply(NAMES_NONE)
    )
    with pytest.raises(FailedMapDownloadException):
        await updates.run(needed=True)
    assert updates.health.as_dict()["stages"]["map_request"]["reason"] == "no_new_upload"


async def test_one_upload_that_cannot_be_drawn_after_another_failure_keeps_the_shown_map() -> None:
    updates = Updates(listing((8, 60)), NAMES_NONE)
    await updates.run()
    updates.answers(timeout())
    with pytest.raises(FailedConnectionException):
        await updates.run()
    updates.gone = {9}
    updates.answers(listing((9, 5), (8, 60)))
    assert await updates.run() == "8", "its file can come a moment later"
    with pytest.raises(FailedMapDownloadException):
        await updates.run()


async def test_an_upload_that_stays_unavailable_does_not_flush_the_diagnostics() -> None:
    updates = Updates(listing((9, 60), (8, 120)), NAMES_NONE)
    updates.gone = {9}
    for _ in range(30):
        with contextlib.suppress(FailedMapDownloadException):
            await updates.run(needed=True)
    assert len(updates.health.as_dict()["recent_events"]) <= 10


@pytest.mark.parametrize("pro_answers", [True, False], ids=["pro", "standard"])
async def test_the_url_is_asked_for_the_path_the_vacuum_named(pro_answers: bool) -> None:
    """The uploading account can be another one than the entry's (a shared vacuum)."""
    shared = f"1234/{DEVICE_ID}/7"
    vacuum = c102gl(lookup_client(history(f"{shared},{MAP_KEY}"), NAMES_NONE))
    name = await vacuum.get_map_name()
    assert name is not None
    asked: list[tuple[str, str]] = []

    async def call(url: str, params: dict[str, str]) -> Any:
        endpoint = url.rsplit("/", 1)[-1]
        asked.append((endpoint, json.loads(params["data"])["obj_name"]))
        served = pro_answers or endpoint == "get_interim_file_url"
        return {"code": 0, "result": {"url": MAP_URL} if served else {}}

    vacuum._call_api = call  # type: ignore[method-assign]
    assert await vacuum.get_map_url(name) == MAP_URL
    expected = ["get_interim_file_url_pro"] if pro_answers else ["get_interim_file_url_pro", "get_interim_file_url"]
    assert asked == [(endpoint, shared) for endpoint in expected]


async def test_the_fallback_endpoint_keeps_the_code_of_an_answer_without_a_url() -> None:
    """Shared by the Xiaomi vendors: the reporter's `no_url` had no code to go by."""
    client = lookup_client({"code": -6, "result": {}}, None)
    vacuum = c102gl(client)

    assert await vacuum.get_fallback_map_url("0") is None
    assert vacuum._api_error_code(None) == -6


# --- a map that is downloaded but not rendered --------------------------------------------------------


@pytest.mark.parametrize("needed", [False, True], ids=["idle", "needed"])
async def test_a_map_that_was_not_rendered_makes_nothing_older(needed: bool) -> None:
    updates = Updates(listing((7, 600), (6, 900)), NAMES_NONE)
    await updates.run()
    updates.answers(listing((8, 5), (7, 600), (6, 900)))
    assert await updates.run(needed=needed, rendered=False) == "8"

    updates.answers(listing((7, 600), (6, 900)))
    assert await updates.run(needed=needed) == "7", "the newest one listed, and the one on screen"
    updates.answers(listing((6, 900)))
    with pytest.raises(MapNameLookupFailedException):
        await updates.run(needed=needed)
    updates.answers(listing((8, 5), (7, 600)))
    assert await updates.run(needed=needed) == "8"


async def test_a_reused_name_that_was_not_rendered_leaves_the_shown_one_shown() -> None:
    before = listing((0, 600), (1, 900))
    updates = Updates(before, NAMES_NONE)
    await updates.run()
    updates.answers(listing((0, 5), (0, 600), (1, 900)))
    assert await updates.run(rendered=False) == "0"
    updates.answers(before)
    assert await updates.run() == "0"
    assert updates.map_name()["detail"]["upload_age_s"] >= 600
    updates.answers(listing((0, 5), (0, 600), (1, 900)))
    assert await updates.run() == "0"
    assert updates.map_name()["detail"]["upload_age_s"] < 600


async def test_a_map_that_was_not_rendered_is_not_downloaded_again() -> None:
    updates = Updates(listing((7, 600)), NAMES_NONE)
    await updates.run()
    updates.answers(listing((8, 5), (7, 600)))
    for rendered in (False, False, True, True):
        assert await updates.run(rendered=rendered) == "8"
    assert updates.downloads == 2


async def test_the_vacuums_name_gives_the_first_map_until_one_is_rendered() -> None:
    updates = Updates(EMPTY, named_answer(upload(8)))
    assert await updates.run(needed=True, rendered=False) == "8"
    updates.answers(request_answer=named_answer(upload(9)))
    assert await updates.run(needed=True) == "9"


def listed(*numbers: int) -> dict[str, Any]:
    """A history of uploads, each with its own time: a higher number is a later one."""
    return {"code": 0, "message": "ok", "result": [
        {"value": f"{upload(n)},{MAP_KEY}", "time": 1_700_000_000 + 100 * n} for n in numbers
    ]}


class Rendering:
    """The connector's rendering, which can fail or hang."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.fails = False
        self.hangs = False
        self.started = asyncio.Event()
        self._loop = asyncio.get_running_loop()
        self._release = threading.Event()
        self._render = connector_module.to_image
        monkeypatch.setattr(connector_module, "to_image", self._to_image)

    def _to_image(self, map_data: Any) -> bytes:
        if self.fails:
            raise RuntimeError("made-up render failure")
        if self.hangs:
            self._loop.call_soon_threadsafe(self.started.set)
            self._release.wait(5)
        return self._render(map_data)

    async def cancel_an_update(self, vacuum: Any) -> None:
        """An update cancelled while its map is rendered."""
        self.hangs = True
        connector = vacuum.entry.runtime_data.coordinator.connector
        connector.force_refresh()
        with lan_vacuum(vacuum.home.lan):
            update = asyncio.create_task(connector.get_data())
            await asyncio.wait_for(self.started.wait(), 5)
            update.cancel()
            with pytest.raises(asyncio.CancelledError):
                await update
        self._release.set()
        self.hangs = False


@pytest.fixture
async def rendering(monkeypatch: pytest.MonkeyPatch) -> Rendering:
    return Rendering(monkeypatch)


def uploads_home(setup_vacuum: Any, history_answer: Any) -> Any:
    """A c102gl whose cloud serves every upload as a file of its own, `number` + 3 pixels wide."""
    vacuum = setup_vacuum(C102GL_VENDOR)
    cloud = vacuum.home.cloud

    def url(data: dict[str, Any]) -> dict[str, Any]:
        number = data["obj_name"].rsplit("/", 1)[-1]
        return {"code": 0, "message": "ok", "result": {"url": f"{MAP_URL}/{number}?{MAP_URL_QUERY}"}}

    for endpoint in ("/v2/home/get_interim_file_url", "/v2/home/get_interim_file_url_pro"):
        cloud.encrypted_rpc(endpoint, url)
    for number in range(1, 6):
        body = encrypted_map(build_frame(map_id=number, width=number + 3), MAP_KEY, C102GL_IV)
        cloud.on("GET", f"{MAP_URL}/{number}", lambda _request, body=body: FakeResponse(body=body))
    answers(vacuum, history_answer)
    return vacuum


def answers(vacuum: Any, history_answer: Any, named: int | None = None) -> None:
    """What the history lists and which upload the vacuum names when asked for one."""
    vacuum.home.cloud.encrypted_api("/user/get_user_device_data", history_answer)
    vacuum.home.cloud.encrypted_rpc(
        f"/v2/home/rpc/{DEVICE_ID}",
        lambda request: vacuum.home.lan.cloud_rpc(request) if request["method"] != "action"
        else NAMES_NONE if named is None else named_answer(upload(named)),
    )


def shown(vacuum: Any) -> int | None:
    """The upload on screen, None without a map."""
    data = vacuum.entry.runtime_data.coordinator.data
    if data.map_data is None:
        assert data.map_image is None
        return None
    assert data.map_data.image.dimensions.width == int(data.map_data.map_name) + 3
    return int(data.map_data.map_name)


async def force(vacuum: Any) -> None:
    """"Force map update"; what it raises tells the user."""
    with lan_vacuum(vacuum.home.lan):
        await vacuum.entry.runtime_data.coordinator.force_update_data()
    await vacuum.hass.async_block_till_done()


def repairs(vacuum: Any) -> set[str]:
    return {issue_id.removesuffix(f"_{vacuum.entry.entry_id}") for domain, issue_id in ir.async_get(vacuum.hass).issues
            if domain == DOMAIN}


# What Xiaomi and the vacuum say after upload 2 was not rendered: (history, named by the vacuum, map then shown).
AFTER_A_FIRST_MAP = {
    "same listed": (listed(2), None, 2),
    "newer listed": (listed(3, 2), None, 3),
    "only an older one listed": (listed(1), None, 1),
    "an older one listed, a newer one named": (listed(1), 3, 1),
    "same named": (EMPTY, 2, 2),
    "newer named": (EMPTY, 3, 3),
}


@pytest.mark.parametrize("then", AFTER_A_FIRST_MAP)
@pytest.mark.parametrize("first", ["listed", "named"])
@pytest.mark.parametrize("why", ["failed", "cancelled"])
async def test_c102gl_first_map_not_rendered_never_leaves_it_without_a_map(
    hass: HomeAssistant, setup_vacuum, freezer: FrozenDateTimeFactory, rendering: Rendering,
    why: str, first: str, then: str,
) -> None:
    """The review of #191: a first map that was not rendered counted as shown, so only a newer listed upload
    could replace it, and the vacuum had no map until a reload."""
    vacuum = uploads_home(setup_vacuum, EMPTY)
    await vacuum.setup()
    assert shown(vacuum) is None
    answers(vacuum, *((listed(2), None) if first == "listed" else (EMPTY, 2)))
    if why == "failed":
        rendering.fails = True
        with pytest.raises(HomeAssistantError):
            await force(vacuum)
        rendering.fails = False
    else:
        await rendering.cancel_an_update(vacuum)
    assert shown(vacuum) is None

    history_answer, named, expected = AFTER_A_FIRST_MAP[then]
    answers(vacuum, history_answer, named)
    await force(vacuum)
    assert shown(vacuum) == expected
    await vacuum.cycles(freezer, FAILURE_THRESHOLD)
    assert shown(vacuum) == expected
    if history_answer is not EMPTY:  # an empty history cannot say whether the shown map is still the newest
        assert repairs(vacuum) == set()

    answers(vacuum, listed(4, 3, 2, 1))
    await force(vacuum)
    assert shown(vacuum) == 4


@pytest.mark.parametrize("why", ["failed", "cancelled"])
async def test_c102gl_first_map_not_rendered_and_then_no_upload_is_not_uploaded(
    hass: HomeAssistant, setup_vacuum, rendering: Rendering, why: str
) -> None:
    vacuum = uploads_home(setup_vacuum, EMPTY)
    await vacuum.setup()
    answers(vacuum, EMPTY, 2)
    if why == "failed":
        rendering.fails = True
        with pytest.raises(HomeAssistantError):
            await force(vacuum)
        rendering.fails = False
    else:
        await rendering.cancel_an_update(vacuum)

    answers(vacuum, EMPTY)
    with pytest.raises(HomeAssistantError) as raised:
        await force(vacuum)
    assert raised.value.translation_key == "map_not_uploaded"
    answers(vacuum, EMPTY, 2)
    await force(vacuum)
    assert shown(vacuum) == 2


@pytest.mark.parametrize("cleaning", [False, True], ids=["docked", "cleaning"])
@pytest.mark.parametrize("why", ["failed", "cancelled"])
async def test_c102gl_later_map_not_rendered_leaves_the_shown_one_current(
    hass: HomeAssistant, setup_vacuum, freezer: FrozenDateTimeFactory, rendering: Rendering, why: str, cleaning: bool
) -> None:
    """The review of #191: the shown map counted as older than one that was not rendered, so updates failed while
    it was the newest one Xiaomi listed."""
    vacuum = uploads_home(setup_vacuum, listed(1))
    await vacuum.setup()
    coordinator = vacuum.entry.runtime_data.coordinator
    image = coordinator.data.map_image
    if cleaning:
        vacuum.home.start_cleaning()
    answers(vacuum, listed(2, 1))
    if why == "failed":
        rendering.fails = True
        with pytest.raises(HomeAssistantError):
            await force(vacuum)
        await vacuum.cycles(freezer, FAILURE_THRESHOLD, failing=None)
        rendering.fails = False
    else:
        await rendering.cancel_an_update(vacuum)

    answers(vacuum, listed(1))
    await force(vacuum)
    await vacuum.cycles(freezer, FAILURE_THRESHOLD * 3)
    assert shown(vacuum) == 1
    assert coordinator.data.map_image == image
    assert coordinator.data.status.name == "OK"
    assert hass.states.get(IMAGE).state not in ("unavailable", "unknown")
    assert repairs(vacuum) == set()

    for history_answer, expected in ((listed(2, 1), 2), (listed(3, 2, 1), 3)):
        answers(vacuum, history_answer)
        await force(vacuum)
        assert shown(vacuum) == expected
    answers(vacuum, listed(1))
    with pytest.raises(HomeAssistantError):  # older than the map shown now
        await force(vacuum)
    assert shown(vacuum) == 3


@pytest.mark.parametrize(("history_answer", "named", "expected"), AFTER_A_FIRST_MAP.values(), ids=AFTER_A_FIRST_MAP)
async def test_c102gl_map_not_rendered_during_setup_is_drawn_by_the_retry(
    hass: HomeAssistant, setup_vacuum, freezer: FrozenDateTimeFactory, rendering: Rendering,
    history_answer: Any, named: int | None, expected: int,
) -> None:
    vacuum = uploads_home(setup_vacuum, listed(2))
    vacuum.entry.add_to_hass(hass)
    rendering.fails = True
    with lan_vacuum(vacuum.home.lan):
        await hass.config_entries.async_setup(vacuum.entry.entry_id)
        await hass.async_block_till_done()
        assert vacuum.entry.state is ConfigEntryState.SETUP_RETRY

        rendering.fails = False
        answers(vacuum, history_answer, named)
        freezer.tick(60)
        async_fire_time_changed(hass)
        await hass.async_block_till_done(wait_background_tasks=True)
    assert vacuum.entry.state is ConfigEntryState.LOADED
    assert shown(vacuum) == expected
    assert hass.states.get(IMAGE).state not in ("unavailable", "unknown")


# --- a failure the user would otherwise see as success, or not at all ----------------------------------


OFFLINE = {"code": -2, "message": "device offline"}


def file_answers(vacuum: Any, number: int, answer: str) -> None:
    """Whether the cloud has the file of an upload: `ok`, `unavailable` or `unreadable`."""
    body = encrypted_map(build_frame(map_id=number, width=number + 3), MAP_KEY, C102GL_IV)
    response = {"ok": {"body": body}, "unavailable": {"status": 404}, "unreadable": {"body": b"garbled"}}[answer]
    vacuum.home.cloud.on("GET", f"{MAP_URL}/{number}", lambda _request: FakeResponse(**response))


def request_answers(vacuum: Any, answer: Any, *, then_history: Any = None) -> None:
    """The vacuum's answer to a map request (an exception: the call itself fails), and what the history says from then on."""
    def respond(request: dict[str, Any]) -> Any:
        if request["method"] != "action":
            return vacuum.home.lan.cloud_rpc(request)
        if then_history is not None:
            vacuum.home.cloud.encrypted_api("/user/get_user_device_data", then_history)
        if isinstance(answer, Exception):
            raise answer
        return answer
    vacuum.home.cloud.encrypted_rpc(f"/v2/home/rpc/{DEVICE_ID}", respond)


def map_requests(vacuum: Any) -> int:
    calls = vacuum.home.cloud.calls(f"{API}/v2/home/rpc/{DEVICE_ID}")
    return sum(json.loads(rc4_request_value(call, "data"))["method"] == "action" for call in calls)


FAILED_REQUESTS = {
    "offline": (OFFLINE, "api_code_-2"),
    "refused": ({"code": 0, "result": {"code": -4004}}, "result_code_-4004"),
    "unreadable": ({"code": 0, "result": None}, "unreadable"),
    "outage": (TimeoutError(), "error_TimeoutError"),
}


@pytest.mark.parametrize("cleaning", [False, True], ids=["docked", "cleaning"])
@pytest.mark.parametrize(("answer", "reason"), FAILED_REQUESTS.values(), ids=FAILED_REQUESTS)
async def test_c102gl_force_update_says_when_the_vacuum_could_not_be_asked(
    hass: HomeAssistant, setup_vacuum, freezer: FrozenDateTimeFactory, answer: Any, reason: str, cleaning: bool
) -> None:
    """CodeRabbit on #191: the button succeeded although the vacuum refused, and the map stayed the old one."""
    vacuum = uploads_home(setup_vacuum, listed(1))
    await vacuum.setup()
    if cleaning:
        vacuum.home.start_cleaning()
    coordinator = vacuum.entry.runtime_data.coordinator
    request_answers(vacuum, answer)
    with pytest.raises(HomeAssistantError) as raised:
        await force(vacuum)
    assert raised.value.translation_key == "map_request_failed"
    stage = coordinator.connector.health.as_dict()["stages"]["map_request"]
    assert (stage["status"], stage["reason"]) == ("failed", reason)

    def is_untroubled() -> bool:
        return (
            shown(vacuum) == 1 and coordinator.last_update_success and coordinator.data.status.name == "OK"
            and hass.states.get(IMAGE).state not in ("unavailable", "unknown") and repairs(vacuum) == set()
        )

    assert is_untroubled()
    asked = map_requests(vacuum)
    await vacuum.cycles(freezer, FAILURE_THRESHOLD * 3)
    assert is_untroubled(), "automatic updates count no failure"
    if not cleaning:
        assert map_requests(vacuum) - asked <= OFF_UPDATES, "only while the vacuum counts as just stopped"

    answers(vacuum, listed(2, 1))
    request_answers(vacuum, answer)
    await force(vacuum)
    assert shown(vacuum) == 2, "a newer upload is drawn without asking"


@pytest.mark.parametrize("answer", [NAMES_NONE, named_answer(upload(2))], ids=["names none", "names one"])
async def test_c102gl_force_update_without_a_new_upload_listed_is_no_failure(
    hass: HomeAssistant, setup_vacuum, answer: Any
) -> None:
    vacuum = uploads_home(setup_vacuum, listed(1))
    await vacuum.setup()
    request_answers(vacuum, answer)
    await force(vacuum)
    assert shown(vacuum) == 1


@pytest.mark.parametrize("after", [{"code": -8, "message": "refused"}, {"code": 0, "result": None}],
                         ids=["refused", "unreadable"])
async def test_c102gl_force_update_says_when_xiaomi_did_not_tell_whether_a_new_map_came(
    hass: HomeAssistant, setup_vacuum, freezer: FrozenDateTimeFactory, after: Any
) -> None:
    vacuum = uploads_home(setup_vacuum, listed(1))
    await vacuum.setup()
    request_answers(vacuum, NAMES_NONE, then_history=after)
    with pytest.raises(HomeAssistantError) as raised:
        await force(vacuum)
    assert raised.value.translation_key == "map_download_failed"
    assert shown(vacuum) == 1

    answers(vacuum, listed(1))
    await vacuum.cycles(freezer, 1)
    await force(vacuum)
    assert shown(vacuum) == 1


@pytest.mark.parametrize("answer", [answer for answer, _ in FAILED_REQUESTS.values()], ids=FAILED_REQUESTS)
async def test_c102gl_force_update_without_a_map_keeps_its_errors(
    hass: HomeAssistant, setup_vacuum, answer: Any
) -> None:
    vacuum = uploads_home(setup_vacuum, EMPTY)
    await vacuum.setup()
    request_answers(vacuum, answer)
    with pytest.raises(HomeAssistantError) as raised:
        await force(vacuum)
    assert raised.value.translation_key == "map_download_failed"
    assert shown(vacuum) is None


@pytest.mark.parametrize(("why", "key"), [("unavailable", "map_download_failed"), ("unreadable", "map_parse_failed")])
async def test_c102gl_force_update_says_when_the_newer_map_cannot_be_drawn(
    hass: HomeAssistant, setup_vacuum, why: str, key: str
) -> None:
    vacuum = uploads_home(setup_vacuum, listed(1))
    await vacuum.setup()
    file_answers(vacuum, 2, why)
    answers(vacuum, listed(2, 1))
    for _ in range(2):
        with pytest.raises(HomeAssistantError) as raised:
            await force(vacuum)
        assert raised.value.translation_key == key
        assert shown(vacuum) == 1
    file_answers(vacuum, 2, "ok")
    await force(vacuum)
    assert shown(vacuum) == 2


@pytest.mark.parametrize(
    ("why", "status", "raised"),
    [("unavailable", "FAILED_MAP_DOWNLOAD", {"map_download_failing"}),
     ("unreadable", "FAILED_MAP_PARSING", set())],  # no vendor's unreadable map raises one, unless another format fits
)
async def test_c102gl_newer_maps_that_never_can_be_drawn_are_a_failure(
    hass: HomeAssistant, setup_vacuum, freezer: FrozenDateTimeFactory, why: str, status: str, raised: set[str]
) -> None:
    """The map froze in silence: every update went back to the shown map and passed as up to date."""
    vacuum = uploads_home(setup_vacuum, listed(1))
    await vacuum.setup()
    vacuum.home.start_cleaning()
    file_answers(vacuum, 2, why)
    answers(vacuum, listed(2, 1))
    await vacuum.cycles(freezer, 1)
    assert vacuum.entry.runtime_data.coordinator.data.status.name == "OK", "a file can come a moment later"
    await vacuum.cycles(freezer, FAILURE_THRESHOLD, failing=None)
    assert vacuum.entry.runtime_data.coordinator.data.status.name == status
    assert repairs(vacuum) == raised
    assert shown(vacuum) == 1
    assert hass.states.get(IMAGE).state not in ("unavailable", "unknown")

    answers(vacuum, listed(3, 2, 1))
    await force(vacuum)
    assert shown(vacuum) == 3
    assert repairs(vacuum) == set()


@pytest.mark.parametrize("vendor", VENDORS, ids=str)
async def test_force_update_of_the_other_vendors_succeeds_with_an_unchanged_map(
    hass: HomeAssistant, setup_vacuum, vendor: Vendor
) -> None:
    vacuum = setup_vacuum(vendor)
    await vacuum.setup()
    for _ in range(2):
        await force(vacuum)
        assert vacuum.entry.runtime_data.coordinator.connector.newer_map_failure is None
