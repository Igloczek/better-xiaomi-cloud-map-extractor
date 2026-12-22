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
import time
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
    FailedMapParseException,
    FailedMapDownloadException,
    MapNameLookupFailedException,
    MapNotUploadedException,
    UnexpectedResponseError,
)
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
    assert health["map_name"]["detail"] == {"history": "unreadable", "map_request": "api_code_-2"}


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
    assert stage["detail"] == {"history": history_reason, "map_request": request_reason}


@pytest.mark.parametrize("history_case", [*HISTORY_FAILURES, "empty"])
async def test_a_map_the_vacuum_names_is_used_whatever_the_history_said(history_case: str) -> None:
    history_answer, history_reason = HISTORY_FAILURES.get(history_case, (EMPTY, "empty"))
    updates = Updates(history_answer, named_answer(OBJECT_NAME))

    assert await updates.run() == "7"
    record = updates.map_name()
    assert record["status"] == "ok"
    assert record["detail"] == {
        "mode": "action_6_1", "encrypted": True, "history": history_reason, "map_request": "ok", "upload_age_s": 0,
    }


@pytest.mark.parametrize("where", ["history", "map request"])
async def test_a_session_failure_is_left_to_the_session(where: str) -> None:
    """An expired session is renewed or reported by the cloud session, not taken for "no map"."""
    failure = FailedLoginException()
    client = lookup_client(failure if where == "history" else EMPTY, failure)

    with pytest.raises(FailedLoginException):
        await c102gl(client).get_map_name()


# --- an upload the history keeps naming ----------------------------------------------------------------


def upload(number: int) -> str:
    return f"{USER_ID}/{DEVICE_ID}/{number}"


def history_at(number: int, age: int) -> dict[str, Any]:
    """The history naming upload `number`, `age` seconds old."""
    return {"code": 0, "result": [{"time": int(time.time()) - age, "value": f"{upload(number)},{MAP_KEY}"}]}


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

    async def run(self, *, needed: bool = False) -> str | None:
        """One update: the name of the map drawn."""
        return (await self.vacuum.get_map(map_needed=needed)).map_data.map_name

    @property
    def requests(self) -> int:
        return self.client.call_device_rpc_reply.await_count

    def map_name(self) -> dict[str, Any]:
        return self.health.as_dict()["stages"]["map_name"]


async def test_the_vacuum_is_asked_only_when_the_history_will_not_do() -> None:
    updates = Updates(history_at(7, 600), named_answer(upload(8)))
    assert await updates.run(needed=True) == "7"
    assert updates.requests == 0, "a new upload needs no request"
    assert await updates.run() == "7"
    assert updates.requests == 0, "an idle vacuum with its map shown is left alone"

    assert await updates.run(needed=True) == "8"
    assert updates.requests == 1

    # The history still names the older one: never back to it, whether the vacuum is asked or not.
    updates.answers(request_answer=NAMES_NONE)
    assert await updates.run() == "8"
    assert updates.requests == 0
    assert await updates.run(needed=True) == "8"
    updates.answers(history_at(9, -60))
    assert await updates.run() == "9", "a new upload in the history"


async def test_a_history_catching_up_never_brings_an_older_map_back() -> None:
    updates = Updates(timeout(), named_answer(upload(9)))
    assert await updates.run() == "9"
    updates.answers(history_at(7, 600), NAMES_NONE)
    assert await updates.run() == "9", "the first history that could be read"
    updates.answers(history_at(8, 60))
    assert await updates.run() == "9", "a newer one, still older than the vacuum's"


async def test_a_failed_update_asks_the_vacuum_at_the_next_and_only_then() -> None:
    updates = Updates(history_at(6, 600), named_answer(upload(7)))
    updates.gone = {6}
    with pytest.raises(FailedMapDownloadException):
        await updates.run()
    assert updates.requests == 0

    assert await updates.run() == "7"
    assert updates.requests == 1
    assert await updates.run() == "7"
    assert updates.requests == 1, "drawn: an idle vacuum is left alone again"


async def test_an_upload_the_vacuum_names_too_early_does_not_cost_the_map() -> None:
    """The independent review of #191: the update stayed on an upload Xiaomi did not have, for good."""
    updates = Updates(history_at(7, 600), named_answer(upload(8)))
    updates.gone = {8}
    assert await updates.run(needed=True) == "7"

    for _ in range(3):
        assert await updates.run(needed=True) == "7"
        assert (updates.map_name()["status"], updates.map_name()["reason"]) == (
            "degraded", "vacuum_upload_unavailable")
    events = [e for e in updates.health.as_dict()["recent_events"] if e["stage"] == "map_name"]
    assert [e["count"] for e in events] == [3], "one record per update"

    updates.gone = set()
    updates.answers(history_at(8, 5), NAMES_NONE)
    assert await updates.run() == "8", "the history names it, dated before the vacuum's last answer"


async def test_an_unreadable_upload_of_the_vacuum_does_not_cost_the_map() -> None:
    updates = Updates(history_at(7, 600), named_answer(upload(8)))
    updates.garbled = {8}
    await updates.run(needed=True)
    for _ in range(3):
        assert await updates.run(needed=True) == "7"
        assert updates.map_name()["reason"] == "vacuum_upload_unreadable"

    updates.garbled = {7, 8}
    updates.answers(history_at(7, 5))
    updates.vacuum._last_download_key = None  # the history's upload is read again too: a wrong IV
    updates.vacuum._last_parse_key = None
    with pytest.raises(FailedMapParseException):
        await updates.run(needed=True)


async def test_an_older_upload_the_vacuum_names_is_not_drawn_over_the_newest() -> None:
    now = int(time.time())
    both = {"code": 0, "result": [
        {"time": now - age, "value": f"{upload(number)},{MAP_KEY}"} for number, age in ((9, 60), (8, 120))
    ]}
    updates = Updates(both, named_answer(upload(8)))
    await updates.run(needed=True)
    assert await updates.run(needed=True) == "9"
    assert updates.map_name()["detail"]["map_request"] == "older_upload"

    other = Updates(both, named_answer(upload(8)))
    other.gone = {9}
    with pytest.raises(FailedMapDownloadException):
        await other.run()
    assert await other.run() == "8", "the newest is gone: an older map beats none"
    assert other.map_name()["reason"] == "history_upload_unavailable"

    back = Updates(both, named_answer(upload(8)))
    back.gone = {9}
    with pytest.raises(FailedMapDownloadException):
        await back.run()
    back.gone = set()
    assert await back.run() == "9", "the newest is there again"


@pytest.mark.parametrize("history_answer", [history_at(7, 600), timeout(), EMPTY], ids=["lagging", "timeout", "empty"])
async def test_an_older_upload_the_vacuum_names_again_is_not_drawn_over_its_newer_one(history_answer: Any) -> None:
    """CodeRabbit on #191: the history's newest entry was not among the older uploads."""
    updates = Updates(history_at(7, 600), named_answer(upload(8)))
    await updates.run(needed=True)
    assert await updates.run(needed=True) == "8"

    updates.answers(history_answer, named_answer(upload(7)))
    assert await updates.run(needed=True) == "8"
    assert updates.map_name()["detail"]["map_request"] == "older_upload"


async def test_a_history_entry_losing_its_time_keeps_the_known_one() -> None:
    updates = Updates(history_at(9, 60), NAMES_NONE)
    await updates.run()
    untimed = history_at(9, 60)
    del untimed["result"][0]["time"]
    updates.answers(untimed)
    await updates.run()

    updates.answers(history_at(8, 120))
    assert await updates.run() == "9"


async def test_a_history_going_back_without_times_does_not_bring_an_older_map_back() -> None:
    def untimed(*numbers: int) -> dict[str, Any]:
        return {"code": 0, "result": [{"value": f"{upload(number)},{MAP_KEY}"} for number in numbers]}

    updates = Updates(untimed(8, 7), NAMES_NONE)
    await updates.run()
    updates.answers(untimed(9, 8))
    assert await updates.run() == "9"
    updates.answers(untimed(8, 7))
    assert await updates.run() == "9"


def listing(*uploads: tuple[int, int | None], key: str = MAP_KEY) -> dict[str, Any]:
    """A history of (upload, its age in seconds or None without a time), newest first."""
    now = int(time.time())
    return {"code": 0, "result": [
        {"value": f"{upload(number)},{key}", **({} if age is None else {"time": now - age})} for number, age in uploads
    ]}


HOUR = 3600


@pytest.mark.parametrize("key", ["", MAP_KEY], ids=["unencrypted", "same key"])
async def test_a_reused_upload_name_is_a_new_upload(key: str) -> None:
    """The independent review of #191: the map froze on the upload before, and Force did not help."""
    updates = Updates(listing((0, 900), key=key), NAMES_NONE)
    updates.unencrypted = not key
    assert await updates.run() == "0"
    downloads = updates.downloads
    updates.answers(listing((0, 600), key=key))
    assert await updates.run() == "0"
    assert updates.downloads == downloads + 1, "uploaded again under its name: not the cached map"
    assert updates.map_name()["detail"]["upload_age_s"] < 700

    updates.answers(listing((1, 500), key=key))
    assert await updates.run() == "1"
    updates.answers(listing((0, 300), key=key))
    assert await updates.run() == "0"


@pytest.mark.parametrize(
    ("drawn", "then"),
    [
        (listing((1, -86400)), listing((2, 60), (1, -86400))),
        (listing((1, 600)), listing((2, 1_700_000_000), (1, 600))),
        (listing((1, 600)), listing((2, None), (1, 600))),
        (listing((1, None)), listing((2, 60), (1, None))),
        (listing((1, 600)), listing((2, 600), (1, 600))),
    ],
    ids=["shown one dated ahead", "new one dated 1970", "new one without time", "shown one without time", "same second"],
)
async def test_the_order_of_one_history_answer_beats_its_times(drawn: Any, then: Any) -> None:
    updates = Updates(drawn, NAMES_NONE)
    assert await updates.run() == "1"
    updates.answers(then)
    assert await updates.run() == "2"
    updates.answers(drawn, named_answer(upload(1)))
    if then["result"][0].get("time", 0) > drawn["result"][0].get("time", 0):
        assert await updates.run(needed=True) == "2", "a history going back"


async def test_equal_times_keep_the_order_the_history_listed() -> None:
    updates = Updates(listing((9, 60), (8, 60)), NAMES_NONE)
    await updates.run()
    updates.answers(listing((8, 60), (7, 90)), named_answer(upload(8)))
    assert await updates.run() == "9"
    assert await updates.run(needed=True) == "9"


@pytest.mark.parametrize("ahead", [HOUR, 0, -HOUR], ids=["ahead", "right", "behind"])
async def test_the_vacuum_decides_when_only_the_clock_calls_an_upload_older(
    ahead: int, freezer: FrozenDateTimeFactory
) -> None:
    """Home Assistant's clock against Xiaomi's: a clock running ahead hid the last map of a clean."""
    updates = Updates(listing((7, 600 + ahead)), named_answer(upload(8)))
    await updates.run(needed=True)
    assert await updates.run(needed=True) == "8", "drawn from the vacuum's answer, dated by the clock"

    freezer.tick(10)
    updates.answers(listing((9, 5 + ahead)), named_answer(upload(9)))
    assert await updates.run() == "9", "an idle vacuum's new map"


async def test_a_vacuum_that_cannot_decide_keeps_the_shown_map() -> None:
    updates = Updates(timeout(), named_answer(upload(9)))
    await updates.run()
    updates.answers(listing((8, 60)), {"code": -2})
    assert await updates.run() == "9"
    assert updates.map_name()["status"] == "degraded"


async def test_an_upload_the_history_dates_later_is_not_downloaded_again() -> None:
    updates = Updates(EMPTY, named_answer(upload(8)))
    await updates.run()
    updates.gone = {8}
    updates.answers(listing((8, 60)))
    assert await updates.run() == "8"
    assert updates.downloads == 1


async def test_an_older_name_from_the_vacuum_does_not_go_before_a_newer_upload() -> None:
    updates = Updates(listing((2, 600), (1, 900)), NAMES_NONE)
    await updates.run()
    updates.answers(listing((3, 60), (2, 600), (1, 900)), named_answer(upload(1)))
    updates.gone = {3}
    with pytest.raises(FailedMapDownloadException):
        await updates.run()
    updates.gone = set()
    assert await updates.run() == "3"


@pytest.mark.parametrize("needed", [False, True], ids=["idle", "needed"])
@pytest.mark.parametrize(
    ("before", "then"),
    [
        ([], listing((17, HOUR), (15, 2 * HOUR))),
        ([listing((15, 2 * HOUR), (14, 3 * HOUR))], listing((17, HOUR))),
        ([listing((15, None))], listing((17, HOUR), (15, 2 * HOUR))),
    ],
    ids=["same answer", "earlier answer", "first listed without a time"],
)
async def test_a_name_older_than_the_historys_is_not_drawn_while_in_doubt(
    before: list[Any], then: Any, needed: bool
) -> None:
    """The independent review of #191: the clock set 17 aside, and the vacuum's older 15 was drawn over 18."""
    updates = Updates(EMPTY, named_answer(upload(18)))
    for answer in before:
        updates.answers(answer)
        await updates.run()
    updates.answers(EMPTY)
    assert await updates.run(needed=True) == "18"
    updates.answers(then, named_answer(upload(15)))
    assert await updates.run(needed=needed) == "18"
    assert updates.map_name()["detail"]["map_request"] == "older_upload"


async def test_a_retry_goes_to_the_historys_newest_not_back_to_the_shown_map() -> None:
    updates = Updates(listing((3, 600), (2, 700)), NAMES_NONE)
    await updates.run()
    updates.answers(listing((5, 60), (4, 120), (3, 600)))
    updates.gone = {5}
    with pytest.raises(FailedMapDownloadException):
        await updates.run()
    updates.gone = set()
    updates.answers(listing((5, 60), (4, 120)), named_answer(upload(3)))
    assert await updates.run() == "5"


async def test_a_history_going_back_past_a_reused_name_keeps_the_shown_map() -> None:
    updates = Updates(listing((0, 100), (1, 200)), NAMES_NONE)
    await updates.run()
    updates.answers(listing((1, 200), (0, 300)))
    assert await updates.run() == "0", "the 0 listed is the upload before the one shown"


async def test_a_reused_name_once_dated_ahead_is_still_newer_than_what_is_listed_below_it() -> None:
    updates = Updates(listing((2, 600), (1, -86400)), NAMES_NONE)
    assert await updates.run() == "2"
    updates.answers(listing((1, 60), (2, 600)))
    assert await updates.run() == "1"


async def test_a_current_answer_corrects_the_time_of_a_reused_name() -> None:
    updates = Updates(listing((1, -86400)), NAMES_NONE)
    assert await updates.run() == "1"
    updates.answers(listing((2, 60), (1, 90)))
    assert await updates.run() == "2"


async def test_a_wrong_time_does_not_undo_the_order_once_listed() -> None:
    updates = Updates(listing((2, 86400), (1, 60)), NAMES_NONE)
    assert await updates.run() == "2"
    updates.answers(listing((1, 60)))
    assert await updates.run() == "2"


async def test_an_upload_first_dated_after_the_vacuum_named_it_is_downloaded_once_more(
    freezer: FrozenDateTimeFactory,
) -> None:
    updates = Updates(EMPTY, named_answer(upload(0)))
    await updates.run()
    freezer.tick(600)
    updates.answers(listing((0, 60)))
    for _ in range(3):
        assert await updates.run() == "0"
    assert updates.downloads == 2, "its name can have been used again since"


async def test_the_record_of_a_fallback_describes_the_map_drawn() -> None:
    vacuums = Updates(listing((8, 60)), named_answer(upload(9)))
    vacuums.gone = {9}
    await vacuums.run()
    assert await vacuums.run(needed=True) == "8"
    detail = vacuums.map_name()["detail"]
    assert detail["mode"] == "history_6_3" and detail["upload_age_s"] >= 60

    historys = Updates(listing((9, 60), (8, 120)), named_answer(upload(8)))
    historys.gone = {9}
    with pytest.raises(FailedMapDownloadException):
        await historys.run()
    assert await historys.run() == "8"
    detail = historys.map_name()["detail"]
    assert detail["mode"] == "action_6_1" and detail["upload_age_s"] < 60


@pytest.mark.parametrize("unit", [1000, None], ids=["milliseconds", "no time"])
async def test_history_times_in_another_form_do_not_bring_an_older_map_back(unit: int | None) -> None:
    def answer(number: int, age: int) -> dict[str, Any]:
        reply = history_at(number, age)
        entry = reply["result"][0]
        entry["time"] = entry["time"] * unit if unit else None
        return reply

    updates = Updates(answer(7, 600), named_answer(upload(8)))
    await updates.run(needed=True)
    for _ in range(4):
        assert await updates.run(needed=True) == "8"
    updates.answers(answer(9, -60), NAMES_NONE)
    assert await updates.run() == "9"


async def test_an_upload_the_vacuum_named_early_is_drawn_once_xiaomi_has_it() -> None:
    updates = Updates(history_at(7, 600), named_answer(upload(8)))
    updates.gone = {8}
    await updates.run(needed=True)
    assert await updates.run(needed=True) == "7"
    updates.gone = set()
    assert await updates.run(needed=True) == "8"


@pytest.mark.parametrize(
    ("answer", "status"), [(timeout(), "degraded"), ({"code": -2}, "degraded"), (NAMES_NONE, "ok")],
    ids=["timeout", "offline", "names none"],
)
async def test_an_unchanged_history_stands_when_the_vacuum_names_no_other(answer: Any, status: str) -> None:
    updates = Updates(history_at(7, 600), answer)
    await updates.run(needed=True)

    assert await updates.run(needed=True) == "7"
    record = updates.map_name()
    assert record["status"] == status
    assert record["detail"]["mode"] == "history_6_3" and record["detail"]["map_request"] not in (None, "ok")
    assert record["detail"]["upload_age_s"] >= 600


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
