"""The fake Xiaomi cloud is as strict as the real servers and aiohttp are.

A fake that answers more politely than the real thing lets bugs through: a request on a session
the connector already detached works here but raises on a real installation, and a request without
the headers Mi Home needs is answered here but refused there.
"""

from __future__ import annotations

import pytest

from .fake_xiaomi import ACCOUNT, API, FakeResponse, FakeXiaomiCloud

HEADERS = {"User-Agent": "Android-7.1.1-1.0.0-ONEPLUS A3010-136-0123456789ABCDEF APP/xiaomi.smarthome APPV/62830"}
RC4_HEADERS = {**HEADERS, "MIOT-ENCRYPT-ALGORITHM": "ENCRYPT-RC4"}


@pytest.fixture
def cloud() -> FakeXiaomiCloud:
    cloud = FakeXiaomiCloud()
    cloud.on("GET", f"{ACCOUNT}/page", lambda _request: FakeResponse(body="ok"))
    return cloud


async def test_detached_session_refuses_requests_like_aiohttp(cloud: FakeXiaomiCloud) -> None:
    session = cloud.session_creator()
    assert (await session.get(f"{ACCOUNT}/page", headers=HEADERS)).status == 200

    session.detach()

    assert session.closed
    with pytest.raises(RuntimeError, match="Session is closed"):
        await session.get(f"{ACCOUNT}/page", headers=HEADERS)
    # The connector catches broad exceptions, so the fake also records it for the test to fail on.
    assert cloud.violations == [f"GET {ACCOUNT}/page on a detached session"]
    cloud.violations.clear()


async def test_request_without_a_user_agent_is_recorded(cloud: FakeXiaomiCloud) -> None:
    session = cloud.session_creator()

    await session.get(f"{ACCOUNT}/page")

    assert cloud.violations == [f"GET {ACCOUNT}/page without a User-Agent"]
    cloud.violations.clear()


async def test_request_headers_are_recorded_and_kept_across_redirects(cloud: FakeXiaomiCloud) -> None:
    cloud.on("GET", f"{ACCOUNT}/moved", lambda _request: FakeResponse(status=302, headers={"Location": "/page"}))
    session = cloud.session_creator()

    await session.get(f"{ACCOUNT}/moved", headers=HEADERS)

    assert [request.headers["User-Agent"] for request in cloud.requests] == [HEADERS["User-Agent"]] * 2
    assert not cloud.violations


async def test_encrypted_api_without_the_rc4_header_is_refused(cloud: FakeXiaomiCloud) -> None:
    cloud.valid_service_tokens.add("token")
    cloud.encrypted_api("/v2/homeroom/gethome", {"result": {}})
    session = cloud.session_creator()
    params = {"_nonce": "AAAAAAAAAAAAAAAA", "ssecurity": "AAAAAAAAAAAAAAAAAAAAAA==", "data": "x"}
    cookies = {"serviceToken": "token", "cUserId": "cUser-abc"}

    response = await session.post(f"{API}/v2/homeroom/gethome", headers=HEADERS, params=params, cookies=cookies)

    assert response.status == 200
    assert await response.text() == '{"code":-1,"message":"unsupported encrypt algorithm"}'
    assert cloud.violations == [f"POST {API}/v2/homeroom/gethome without MIOT-ENCRYPT-ALGORITHM: ENCRYPT-RC4"]
    cloud.violations.clear()

    await session.post(f"{API}/v2/homeroom/gethome", headers=RC4_HEADERS, params=params, cookies=cookies)
    assert not cloud.violations


def test_every_cloud_of_the_test_is_checked(cloud: FakeXiaomiCloud) -> None:
    """The autouse fixture in conftest fails a test whose clouds recorded a violation."""
    assert cloud in FakeXiaomiCloud.created


async def test_signed_map_url_on_object_storage_needs_no_user_agent(cloud: FakeXiaomiCloud) -> None:
    cloud.on("GET", "https://maps.example.com/map/0", lambda _request: FakeResponse(body=b"map"))

    await cloud.session_creator().get("https://maps.example.com/map/0")

    assert not cloud.violations


async def test_signed_map_url_on_object_storage_refuses_a_content_type(cloud: FakeXiaomiCloud) -> None:
    """Like S3/OSS: Content-Type is part of the string-to-sign, so an unexpected one fails the signature (#135)."""
    cloud.on("GET", "https://maps.example.com/map/0", lambda _request: FakeResponse(body=b"map"))

    response = await cloud.session_creator().get(
        "https://maps.example.com/map/0", headers={"Content-Type": "application/x-www-form-urlencoded"}
    )

    assert response.status == 403
    assert cloud.violations == [
        "GET https://maps.example.com/map/0 with Content-Type on a pre-signed storage URL"
    ]
    cloud.violations.clear()
