"""Users paste debug logs into public issues: no session secret may ever be logged (#778).

Every login path and the map download run at DEBUG level against the fake cloud, then the whole log
is searched for each secret the fake handed out.
"""

from __future__ import annotations

import ast
import base64
import dataclasses
import datetime
import hashlib
import json
import logging
import pathlib
import re
import struct
import traceback
import zlib
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from Crypto.Cipher import AES
from Crypto.Util.Padding import pad
from homeassistant.config_entries import SOURCE_USER
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers.update_coordinator import UpdateFailed
from miio.exceptions import DeviceException
from vacuum_map_parser_dreame.map_data_parser import DreameMapDataParser

from custom_components.better_xiaomi_cloud_map_extractor.connector import XiaomiCloudMapExtractorConnector
from custom_components.better_xiaomi_cloud_map_extractor.connector.utils.exceptions import (
    CaptchaRequiredException,
    FailedConnectionException,
    FailedLoginException,
    TwoFactorAuthRequiredException,
    XiaomiCloudMapExtractorException,
)
from custom_components.better_xiaomi_cloud_map_extractor.connector.vacuums.base.model import VacuumApi
from custom_components.better_xiaomi_cloud_map_extractor.connector.vacuums.vacuum_dreame import DreameCloudVacuum
from custom_components.better_xiaomi_cloud_map_extractor.connector.xiaomi_cloud.connector import XiaomiCloudConnector
from custom_components.better_xiaomi_cloud_map_extractor.const import DOMAIN
from custom_components.better_xiaomi_cloud_map_extractor.connector.vacuums.base.lan import call_lan
from custom_components.better_xiaomi_cloud_map_extractor.coordinator import (
    XiaomiCloudMapExtractorDataUpdateCoordinator,
)

from . import log_secrets
from .const import HOST, TOKEN, VACUUM_DEVICE
from .fake_xiaomi import ACCOUNT, API, SSECURITY, STS, USER_ID, FakeResponse, Request, FakeXiaomiCloud, connection_timeout
from .ijai_map import MAC as IJAI_MAC
from .ijai_map import WIFI_SN, encrypt_map, map_key
from .log_secrets import MAP_URL_SIGNATURE, PASSWORD
from .cloud import DEVICE_ID, make_connector, map_configuration, MAP_URL, SessionSaver, stored_config, stored_session, vacuum_cloud

# Map parsing is not under test; the session handling around the download is.
pytestmark = pytest.mark.usefixtures("no_map_parsing")

# The real parser, not the stub `no_map_parsing` puts in for the Viomi tests.
DREAME_DECODE_AND_PARSE = DreameCloudVacuum.decode_and_parse
IJAI_MODEL = "ijai.vacuum.v3"
IJAI_DEVICE_TOKEN = "f00dfeed" * 4
IJAI_HOST = "192.0.2.10"
IJAI_SECRETS = {
    "device token": IJAI_DEVICE_TOKEN,
    "vacuum IP": IJAI_HOST,
    "map key": map_key(IJAI_MODEL, WIFI_SN, USER_ID, DEVICE_ID, IJAI_MAC).hex(),
}


@pytest.fixture
def debug_log(caplog: pytest.LogCaptureFixture) -> pytest.LogCaptureFixture:
    caplog.set_level(logging.DEBUG)
    return caplog


def assert_no_secrets(caplog: pytest.LogCaptureFixture) -> None:
    log_secrets.assert_no_secrets(caplog, IJAI_SECRETS)


async def test_password_login_and_captcha(debug_log) -> None:
    cloud = FakeXiaomiCloud()
    cloud.password_login("captcha")
    cloud.pass_token_login(accepted=False)
    connector = XiaomiCloudConnector(cloud.session_creator, server="de")
    with pytest.raises(CaptchaRequiredException):
        await connector.login_with_credentials("user@example.com", PASSWORD)

    cloud.password_login("ok")
    cloud.sts_issuing("captcha-service-token")
    await connector.continue_login_with_captcha("abcd")
    assert connector.has_service_token()
    assert_no_secrets(debug_log)


async def test_email_verification(debug_log) -> None:
    cloud = FakeXiaomiCloud()
    cloud.pass_token_login(accepted=False)
    cloud.password_login("two_factor")
    cloud.email_verification("verified-service-token")
    connector = XiaomiCloudConnector(cloud.session_creator, server="de")
    with pytest.raises(TwoFactorAuthRequiredException) as verification:
        await connector.login_with_credentials("user@example.com", PASSWORD)

    assert await connector.continue_login_with_two_factor("123456", verification.value) is True
    assert connector.has_service_token()
    assert_no_secrets(debug_log)


async def test_qr_login(debug_log) -> None:
    cloud = FakeXiaomiCloud()
    cloud.qr_login("qr-service-token")
    connector = XiaomiCloudConnector(cloud.session_creator, server="de")

    await connector.login_with_qr_get_code()
    await connector.login_with_qr_wait_for_completion()

    assert connector.has_service_token()
    assert_no_secrets(debug_log)


async def test_renewal_and_map_download(debug_log) -> None:
    cloud = vacuum_cloud()
    cloud.valid_service_tokens.add("stored-service-token")
    cloud.pass_token_login()
    cloud.sts_issuing("renewed-service-token")
    connector = make_connector(cloud, stored_session(expires_in=datetime.timedelta(hours=6)), SessionSaver())

    data = await connector.get_data()

    assert data.map_data_raw == b"raw-map-bytes"
    assert cloud.calls("https://account.xiaomi.com/pass/serviceLogin")
    assert_no_secrets(debug_log)


async def test_renewal_from_restored_config(debug_log) -> None:
    cloud = FakeXiaomiCloud()
    cloud.pass_token_login()
    cloud.sts_issuing("renewed-service-token")
    connector = await XiaomiCloudConnector.from_config(stored_config(), cloud.session_creator)

    assert await connector.renew_session() is True
    assert_no_secrets(debug_log)


# Error pages echo what they were sent; failure branches must not log their bodies.


@pytest.mark.parametrize(
    ("status", "expected"),
    [(500, FailedConnectionException), (403, FailedLoginException)],
    ids=["outage", "refused"],
)
async def test_failed_qr_long_poll(debug_log, status: int, expected: type[Exception]) -> None:
    cloud = FakeXiaomiCloud()
    cloud.qr_login("qr-service-token")
    cloud.on("GET", f"{ACCOUNT}/longPolling/poll",
             lambda r: FakeResponse(status=status, body=f'{{"code": 70016, "desc": "error for {r.url}"}}'))
    connector = XiaomiCloudConnector(cloud.session_creator, server="de")
    await connector.login_with_qr_get_code()

    with pytest.raises(expected):
        await connector.login_with_qr_wait_for_completion()
    assert_no_secrets(debug_log)


@pytest.mark.usefixtures("map_connector")
@pytest.mark.parametrize("approved", [True, False], ids=["approved", "refused"])
async def test_qr_login_flow(hass, debug_log, approved: bool) -> None:
    """The whole QR config flow, as Home Assistant runs it, incl. the login link it resolves."""
    cloud = vacuum_cloud()
    cloud.qr_login("qr-service-token")
    if not approved:
        cloud.on("GET", f"{ACCOUNT}/longPolling/poll",
                 lambda r: FakeResponse(status=200, body=f'{{"code": 70016, "desc": "refused {r.url}"}}'))
    with (
        patch(
            "custom_components.better_xiaomi_cloud_map_extractor.flow.login.async_create_clientsession",
            lambda hass: cloud.session_creator(),
        ),
        patch("custom_components.better_xiaomi_cloud_map_extractor.flow.vacuum.save_connector_config"),
    ):
        result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": SOURCE_USER})
        result = await hass.config_entries.flow.async_configure(result["flow_id"], {"next_step_id": "auth_qr"})
        await hass.async_block_till_done()
        result = await hass.config_entries.flow.async_configure(result["flow_id"])
        if approved:
            result = await hass.config_entries.flow.async_configure(
                result["flow_id"], {"host": "192.168.1.14", "token": "0" * 32, "used_map_api": "VIOMI"}
            )
            await hass.async_block_till_done()

    assert result["type"] is (FlowResultType.CREATE_ENTRY if approved else FlowResultType.FORM)
    assert_no_secrets(debug_log)


async def test_failed_email_verification(debug_log) -> None:
    cloud = FakeXiaomiCloud()
    cloud.pass_token_login(accepted=False)
    cloud.password_login("two_factor")
    cloud.on("POST", f"{ACCOUNT}/identity/auth/verifyEmail",
             lambda r: FakeResponse(status=500, body=f"error for {r.url}"))
    connector = XiaomiCloudConnector(cloud.session_creator, server="de")
    with pytest.raises(TwoFactorAuthRequiredException) as verification:
        await connector.login_with_credentials("user@example.com", PASSWORD)

    with pytest.raises(FailedConnectionException):
        await connector.continue_login_with_two_factor("123456", verification.value)
    assert_no_secrets(debug_log)


async def test_refused_map_download(debug_log) -> None:
    """S3-style storage answers a bad signature with a page that quotes it."""
    cloud = vacuum_cloud()
    cloud.valid_service_tokens.add("stored-service-token")
    cloud.on("GET", MAP_URL, lambda r: FakeResponse(status=403, body=f"SignatureDoesNotMatch {r.url}"))
    connector = make_connector(cloud, stored_session(expires_in=datetime.timedelta(days=20)), SessionSaver())

    await connector.get_data()
    assert_no_secrets(debug_log)


@pytest.mark.parametrize("vacuum_on_lan", [True, False], ids=["serial from the vacuum", "serial from the cloud"])
async def test_ijai_map_download(debug_log, vacuum_on_lan: bool) -> None:
    """The Ijai map key is built from the device token's vacuum: neither may reach the log."""
    cloud = vacuum_cloud()
    cloud.valid_service_tokens.add("stored-service-token")
    cloud.encrypted_api(
        "/v2/home/home_device_list",
        {"result": {"device_info": [{
            "did": DEVICE_ID, "name": "Ijai", "model": IJAI_MODEL, "token": IJAI_DEVICE_TOKEN,
            "localip": IJAI_HOST, "mac": IJAI_MAC,
        }]}},
    )
    cloud.encrypted_api(
        "/v2/home/get_interim_file_url_pro", {"result": {"url": f"{MAP_URL}?Expires=1&Signature={MAP_URL_SIGNATURE}"}}
    )
    cloud.encrypted_api(f"/v2/home/rpc/{DEVICE_ID}", {"result": [
        {"did": DEVICE_ID, "siid": 1, "piid": 3, "code": 0, "value": WIFI_SN},
    ]})
    raw_map = encrypt_map(IJAI_MODEL, device_id=DEVICE_ID, owner_id=USER_ID)
    cloud.on("GET", MAP_URL, lambda r: FakeResponse(body=raw_map))
    config = dataclasses.replace(
        map_configuration(), used_api=VacuumApi.IJAI, model=IJAI_MODEL, token=IJAI_DEVICE_TOKEN, mac=IJAI_MAC,
        host=IJAI_HOST,
    )
    connector = XiaomiCloudMapExtractorConnector(
        cloud.session_creator, config, stored_session(expires_in=datetime.timedelta(days=20)), SessionSaver()
    )

    with patch(
        "custom_components.better_xiaomi_cloud_map_extractor.connector.vacuums.vacuum_ijai.MiotDevice"
    ) as miot:
        if vacuum_on_lan:
            miot.return_value.get_property_by.return_value = [{"siid": 1, "piid": 3, "code": 0, "value": WIFI_SN}]
        else:
            # python-miio names the vacuum's address in this message
            miot.return_value.get_property_by.side_effect = DeviceException(
                f"Unable to discover the device {IJAI_HOST}"
            )
        data = await connector.get_data()

    assert data.map_data is not None and data.map_data.rooms
    assert bool(cloud.calls(f"https://de.api.io.mi.com/app/v2/home/rpc/{DEVICE_ID}")) is not vacuum_on_lan
    assert_no_secrets(debug_log)


# aiohttp quotes the whole request URL in its errors, and the encrypted API and STS calls carry the
# session's secrets in the query string. The message reaches the UI ("Failed to update") and the log.


def assert_clean_exception(err: BaseException, caplog: pytest.LogCaptureFixture) -> None:
    """Neither the message nor a logged traceback of `err` carries a secret or a URL's query string."""
    logging.getLogger(__name__).error("Update failed", exc_info=err)
    for text in (str(err), repr(err)):
        assert not re.search(r"https?://\S+\?(?!<redacted>)", text), text
    log_secrets.assert_no_secrets(caplog, IJAI_SECRETS, str(err), repr(err), "".join(traceback.format_exception(err)))


async def test_api_timeout_message(debug_log) -> None:
    cloud = vacuum_cloud()
    cloud.valid_service_tokens.add("stored-service-token")
    cloud.on("POST", f"{API}/v2/homeroom/gethome", connection_timeout)
    connector = make_connector(cloud, stored_session(expires_in=datetime.timedelta(days=20)), SessionSaver())

    with pytest.raises(FailedConnectionException) as err:
        await connector.get_data()

    assert "de.api.io.mi.com/app/v2/homeroom/gethome" in str(err.value), "the message still says what failed"
    assert_clean_exception(err.value, debug_log)


async def test_qr_login_sts_timeout_message(debug_log) -> None:
    """The STS link of a finished login carries `clientSign`."""
    cloud = FakeXiaomiCloud()
    cloud.qr_login("qr-service-token")
    cloud.on("GET", STS, connection_timeout)
    connector = XiaomiCloudConnector(cloud.session_creator, server="de")
    await connector.login_with_qr_get_code()

    with pytest.raises(FailedConnectionException) as err:
        await connector.login_with_qr_wait_for_completion()

    assert_clean_exception(err.value, debug_log)


DREAME_MODEL = "dreame.vacuum.r2209"  # encrypted maps: the key comes with the map name
DREAME_MAP_KEY = "made-up-dreame-map-key"


def encrypt_dreame_map(model: str, key: str) -> bytes:
    """A 1x1 I-frame, encrypted the way the encrypted Dreame models upload it."""
    header = struct.pack("<hhB3h3h5h", 0, 0, 73, 0, 0, 0, 0, 0, 0, 50, 1, 1, 0, 0)
    frame = header + b"\x00" + json.dumps({}).encode()
    aes_key = hashlib.sha256(key.encode()).hexdigest()[:32].encode()
    iv = DreameMapDataParser.IVs[model].encode()
    return base64.b64encode(AES.new(aes_key, AES.MODE_CBC, iv=iv).encrypt(pad(zlib.compress(frame), 16)))


async def test_dreame_encrypted_map_download(debug_log) -> None:
    """The map key arrives with the map name and goes to the parser: neither may log it."""
    cloud = vacuum_cloud()
    cloud.valid_service_tokens.add("stored-service-token")
    cloud.encrypted_api(
        "/v2/home/home_device_list",
        {"result": {"device_info": [{
            "did": DEVICE_ID, "name": "Dreame", "model": DREAME_MODEL, "token": "0" * 32,
            "localip": "192.0.2.10", "mac": "AA:BB:CC:DD:EE:01",
        }]}},
    )
    cloud.encrypted_api(f"/v2/home/rpc/{DEVICE_ID}", {"result": {"out": [
        {"piid": 1, "value": 0},
        {"piid": 3, "value": f"{USER_ID}/{DEVICE_ID}/dreame-map-0,{DREAME_MAP_KEY}"},
    ]}})
    cloud.encrypted_api(
        "/v2/home/get_interim_file_url", {"result": {"url": f"{MAP_URL}?Expires=1&Signature={MAP_URL_SIGNATURE}"}}
    )
    cloud.on("GET", MAP_URL, lambda r: FakeResponse(body=encrypt_dreame_map(DREAME_MODEL, DREAME_MAP_KEY)))
    config = dataclasses.replace(
        map_configuration(), used_api=VacuumApi.DREAME, model=DREAME_MODEL, host="192.0.2.10",
    )
    connector = XiaomiCloudMapExtractorConnector(
        cloud.session_creator, config, stored_session(expires_in=datetime.timedelta(days=20)), SessionSaver()
    )

    with patch.object(DreameCloudVacuum, "decode_and_parse", DREAME_DECODE_AND_PARSE):
        data = await connector.get_data()

    assert data.map_data is not None and data.map_data.map_name == "dreame-map-0"
    log_secrets.assert_no_secrets(debug_log, {"map key": DREAME_MAP_KEY})


# A timeout can hit any request, and aiohttp's message quotes the whole URL with its query string:
# `ssecurity`, `signature`, `_nonce`, `clientSign`. Every endpoint a login or a map update reaches is
# timed out in turn; neither the log at any level nor the exception (its text, its `repr()`, its
# traceback) may carry a secret, whichever step's error handling caught it.


def _rpc_moving(cloud: FakeXiaomiCloud) -> None:
    """The run state the Viomi asks the cloud for before each later update: 3, cleaning."""
    cloud.encrypted_api(f"/v2/home/rpc/{DEVICE_ID}", {"result": [3]})


def _map_update_cloud() -> FakeXiaomiCloud:
    cloud = vacuum_cloud()
    cloud.valid_service_tokens.add("stored-service-token")
    cloud.pass_token_login()
    cloud.sts_issuing("renewed-service-token")
    _rpc_moving(cloud)
    return cloud


async def _map_updates(cloud: FakeXiaomiCloud) -> list[Exception]:
    """A renewal and a first download, then an update that asks the run state and downloads again."""
    connector = make_connector(cloud, stored_session(expires_in=datetime.timedelta(hours=6)), SessionSaver())
    errors: list[Exception] = []
    for _ in range(2):
        try:
            await connector.get_data()
        except Exception as err:
            errors.append(err)
    return errors


def _password_login_cloud() -> FakeXiaomiCloud:
    cloud = FakeXiaomiCloud()
    cloud.pass_token_login(accepted=False)
    cloud.password_login("captcha")
    return cloud


async def _password_login_with_captcha(cloud: FakeXiaomiCloud) -> list[Exception]:
    connector = XiaomiCloudConnector(cloud.session_creator, server="de")
    try:
        await connector.login_with_credentials("user@example.com", PASSWORD)
    except CaptchaRequiredException:
        pass
    except Exception as err:
        return [err]
    cloud.password_login("ok")
    cloud.sts_issuing("captcha-service-token")
    try:
        await connector.continue_login_with_captcha("abcd")
    except Exception as err:
        return [err]
    return []


def _email_verification_cloud() -> FakeXiaomiCloud:
    cloud = FakeXiaomiCloud()
    cloud.pass_token_login(accepted=False)
    cloud.password_login("two_factor")
    cloud.email_verification("verified-service-token")
    return cloud


async def _email_verification(cloud: FakeXiaomiCloud) -> list[Exception]:
    connector = XiaomiCloudConnector(cloud.session_creator, server="de")
    try:
        await connector.login_with_credentials("user@example.com", PASSWORD)
    except TwoFactorAuthRequiredException as verification:
        try:
            await connector.continue_login_with_two_factor("123456", verification)
        except Exception as err:
            return [err]
    except Exception as err:
        return [err]
    return []


def _qr_login_cloud() -> FakeXiaomiCloud:
    cloud = FakeXiaomiCloud()
    cloud.qr_login("qr-service-token")
    return cloud


async def _qr_login(cloud: FakeXiaomiCloud) -> list[Exception]:
    connector = XiaomiCloudConnector(cloud.session_creator, server="de")
    try:
        await connector.login_with_qr_get_code()
        await connector.login_with_qr_wait_for_completion()
    except Exception as err:
        return [err]
    return []


TIMEOUT_SCENARIOS = {
    "map update": (_map_update_cloud, _map_updates),
    "password login and captcha": (_password_login_cloud, _password_login_with_captcha),
    "email verification": (_email_verification_cloud, _email_verification),
    "QR login": (_qr_login_cloud, _qr_login),
}


def _time_out(cloud: FakeXiaomiCloud, endpoint: tuple[str, str]) -> None:
    """The first request to `endpoint` times out, whatever the scenario registers for it later.

    Once: the QR long poll waits again after a timeout, as it should, until the code expires.
    """
    dispatch = cloud.dispatch
    timed_out_once: list[Request] = []

    def timed_out(request):
        if (request.method, request.endpoint) == endpoint and not timed_out_once:
            timed_out_once.append(request)
            cloud.requests.append(request)
            return connection_timeout(request)
        return dispatch(request)

    cloud.dispatch = timed_out


def _exception_texts(err: BaseException) -> list[str]:
    return [str(err), repr(err), "".join(traceback.format_exception(err))]


@pytest.mark.parametrize(("make_cloud", "scenario"), TIMEOUT_SCENARIOS.values(), ids=TIMEOUT_SCENARIOS.keys())
async def test_timeout_at_every_cloud_endpoint(debug_log, make_cloud, scenario) -> None:
    cloud = make_cloud()
    assert await scenario(cloud) == [], "the scenario works when nothing times out"
    endpoints = sorted({(request.method, request.endpoint) for request in cloud.requests})
    assert endpoints

    for endpoint in endpoints:
        debug_log.clear()
        cloud = make_cloud()
        _time_out(cloud, endpoint)
        errors = await scenario(cloud)
        assert cloud.calls(endpoint[1]), f"{endpoint} was not reached"

        texts = [f"{record.getMessage()} {record.exc_text or ''}" for record in debug_log.records]
        for err in errors:
            texts += _exception_texts(err)
            for text in (str(err), repr(err)):
                assert not re.search(r"https?://\S+\?(?!<redacted>)", text), f"{endpoint}: {text}"
        found = log_secrets.leaked(texts, IJAI_SECRETS)
        assert not found, f"timeout at {endpoint} leaked {sorted(found)}"


def _subclasses(cls: type) -> list[type]:
    return [sub for direct in cls.__subclasses__() for sub in (direct, *_subclasses(direct))]


def test_every_exception_repr_is_its_redacted_text() -> None:
    """A dataclass exception gets a generated `__repr__` that prints its fields unless it passes
    `repr=False`; every one keeps the base class's, which shows the redacted `str()`."""
    own = XiaomiCloudMapExtractorException.__repr__
    assert [cls.__name__ for cls in _subclasses(XiaomiCloudMapExtractorException) if cls.__repr__ is not own] == []


def test_connection_failure_repr_is_redacted() -> None:
    err = FailedConnectionException(
        TimeoutError(f"Connection timeout to host {API}/v2/home/rpc/1?ssecurity={SSECURITY}&signature=s")
    )

    assert SSECURITY not in repr(err)
    assert repr(err) == f"FailedConnectionException({str(err)!r})"


def test_connection_failure_names_no_device_id() -> None:
    """aiohttp quotes the whole URL, and a cloud RPC call's path ends in the device id."""
    did = VACUUM_DEVICE["device_id"]
    err = FailedConnectionException(
        TimeoutError(f"Connection timeout to host {API}/v2/home/rpc/{did}?ssecurity={SSECURITY}&signature=s")
    )

    assert did not in str(err)
    assert SSECURITY not in str(err)
    assert "/v2/home/rpc/<device id>?<redacted>" in str(err)


_LOG_METHODS = {"debug", "info", "warning", "error", "exception", "critical", "log"}


def _percent_r_log_calls() -> list[str]:
    root = pathlib.Path(__file__).parents[1] / "custom_components" / DOMAIN
    found = []
    for path in sorted(root.rglob("*.py")):
        for node in ast.walk(ast.parse(path.read_text(), str(path))):
            if not (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Attribute)
                and node.func.attr in _LOG_METHODS
            ):
                continue
            for arg in node.args[:2]:  # `log(level, msg, ...)` has the message second
                if isinstance(arg, ast.Constant) and isinstance(arg.value, str) and "%r" in arg.value:
                    found.append(f"{path.relative_to(root)}:{node.lineno}")
    return found


def test_no_log_line_prints_a_repr() -> None:
    """`%r` prints what `str()` redacts: a third-party exception's arguments (aiohttp's URL with its
    query string, python-miio's vacuum address) or the whole buffer a `UnicodeDecodeError` carries,
    which can be the decoded map. Log the kind of failure, `type(err).__name__`, instead."""
    assert _percent_r_log_calls() == []


# python-miio names the vacuum's address in its errors ("Unable to discover the device 192.168.1.50").
# The address identifies the user's network: it stays out of the log and of "Failed to update".


VACUUM_ERRORS = {
    "vacuum off the LAN": (DeviceException(f"Unable to discover the device {HOST}"), "vacuum_unreachable"),
    "token refused on the LAN": (
        DeviceException(f"Got checksum error which indicates use of an invalid token ({HOST})"),
        "vacuum_token_refused"),
}


@pytest.mark.parametrize(("miio_error", "key"), VACUUM_ERRORS.values(), ids=VACUUM_ERRORS.keys())
async def test_vacuum_error_in_update_failure(hass, miio_error: Exception, key: str) -> None:
    """Home Assistant logs the update failure's message with every failed update; python-miio's error
    leaves the vendor classes only as the integration's own exception (`call_lan`)."""

    def lan_call() -> None:
        raise miio_error

    with pytest.raises(Exception) as caught:
        await call_lan(lan_call)
    raised = caught.value
    assert raised.__cause__ is None and raised.__suppress_context__, "a logged traceback would print it"
    connector = MagicMock()
    connector.get_data = AsyncMock(side_effect=raised)
    coordinator = XiaomiCloudMapExtractorDataUpdateCoordinator(hass, connector)

    with pytest.raises(UpdateFailed) as failure:
        await coordinator.update_data()

    assert failure.value.translation_key == key
    assert not log_secrets.leaked([str(failure.value), repr(failure.value), str(raised), repr(raised)])


@pytest.mark.usefixtures("no_store", "cloud_connector")
async def test_unreachable_roborock_in_config_flow(hass, debug_log) -> None:
    """The Roborock check of the config flow: an unreachable vacuum is a form error, not a traceback."""
    vacuum = MagicMock()
    vacuum.status.side_effect = DeviceException(f"Unable to discover the device {HOST}")
    with patch(
        "custom_components.better_xiaomi_cloud_map_extractor.flow.vacuum.RoborockVacuum", return_value=vacuum
    ):
        result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": SOURCE_USER})
        result = await hass.config_entries.flow.async_configure(result["flow_id"], {"next_step_id": "auth_credentials"})
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {"username": "user@example.com", "password": PASSWORD}
        )
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {"host": HOST, "token": TOKEN, "used_map_api": "ROBOROCK"}
        )

    assert result["errors"] == {"base": "invalid_vacuum"}
    assert vacuum.status.called
    log_secrets.assert_no_secrets(debug_log)
