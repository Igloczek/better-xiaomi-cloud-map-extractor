"""The cloud client's one request path: what reads as an outage, and what is a bug.

Every request to Xiaomi goes through one helper: a network error or an outage status is a
`FailedConnectionException` (retry later, never log in again), an answer that is not Xiaomi's JSON
object is one too, and anything else (a bug in the integration) is raised as it is instead of being
reported as an outage. Results come back from the call that produced them, not through attributes
the next call overwrites.
"""

from __future__ import annotations

import pytest

from custom_components.better_xiaomi_cloud_map_extractor.connector.utils.exceptions import FailedConnectionException
from custom_components.better_xiaomi_cloud_map_extractor.connector.xiaomi_cloud.connector import XiaomiCloudConnector
from custom_components.better_xiaomi_cloud_map_extractor.connector.xiaomi_cloud.utils import passport_json

from .fake_xiaomi import API, SERVICE_LOGIN, SERVICE_LOGIN_AUTH2, FakeResponse, FakeXiaomiCloud
from .test_cloud_session import stored_config

MAP_URL = "https://maps.example.invalid/map_0"
FILE_URL = f"{API}/v2/home/get_interim_file_url"


def _bug(_request):
    raise KeyError("a bug in the integration")


async def test_a_bug_while_calling_the_api_is_not_an_outage() -> None:
    cloud = FakeXiaomiCloud()
    cloud.on("POST", FILE_URL, _bug)
    connector = await XiaomiCloudConnector.from_config(stored_config(), cloud.session_creator)

    with pytest.raises(KeyError):
        await connector.execute_api_call_encrypted(FILE_URL, {"data": "{}"})


async def test_a_bug_while_downloading_the_map_is_not_a_failed_download() -> None:
    cloud = FakeXiaomiCloud()
    cloud.on("GET", MAP_URL, _bug)
    connector = await XiaomiCloudConnector.from_config(stored_config(), cloud.session_creator)

    with pytest.raises(KeyError):
        await connector.download_file(MAP_URL)


async def test_a_failed_download_is_returned_with_its_reason() -> None:
    cloud = FakeXiaomiCloud()
    cloud.on("GET", MAP_URL, lambda r: FakeResponse(status=404, body=b""))
    connector = await XiaomiCloudConnector.from_config(stored_config(), cloud.session_creator)

    download = await connector.download_file(MAP_URL)

    assert (download.data, download.http_status, download.error_type) == (None, 404, None)
    assert not hasattr(connector, "last_download_error")


async def test_an_api_error_is_returned_with_its_code() -> None:
    cloud = FakeXiaomiCloud()
    cloud.on("POST", FILE_URL, lambda r: FakeResponse(body='{"code":-8,"message":"not found"}'))
    connector = await XiaomiCloudConnector.from_config(stored_config(), cloud.session_creator)

    reply = await connector.call_api(FILE_URL, {"data": "{}"})

    assert (reply.result, reply.api_code) == (None, -8)
    assert not hasattr(connector, "last_api_error")


@pytest.mark.parametrize("body", ["&&&START&&&[]", "&&&START&&&\"text\"", "null"], ids=["list", "string", "null"])
async def test_renewal_answer_that_is_no_json_object_is_an_outage(body: str) -> None:
    """Only Xiaomi's JSON object can refuse the passToken; anything else must not cost a password login."""
    cloud = FakeXiaomiCloud()
    cloud.on("GET", SERVICE_LOGIN, lambda r: FakeResponse(body=body))
    connector = await XiaomiCloudConnector.from_config(stored_config(), cloud.session_creator)

    with pytest.raises(FailedConnectionException):
        await connector.renew_session()


@pytest.mark.parametrize("body", ["&&&START&&&[]", "&&&START&&&\"text\""], ids=["list", "string"])
async def test_password_answer_that_is_no_json_object_is_an_outage(body: str) -> None:
    """Only Xiaomi's JSON object can say the password is wrong."""
    cloud = FakeXiaomiCloud()
    cloud.pass_token_login(accepted=False)
    cloud.on("POST", SERVICE_LOGIN_AUTH2, lambda r: FakeResponse(body=body))
    connector = XiaomiCloudConnector(cloud.session_creator, server="de")

    with pytest.raises(FailedConnectionException):
        await connector.login_with_credentials("user@example.com", "made-up-password")


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ('&&&START&&&{"code":0}', {"code": 0}),
        ('{"code":0}', {"code": 0}),
        ("&&&START&&&[1]", None),
        ("<html/>", None),
        ("", None),
    ],
)
def test_one_parser_reads_every_passport_answer(text: str, expected: dict | None) -> None:
    assert passport_json(text) == expected
