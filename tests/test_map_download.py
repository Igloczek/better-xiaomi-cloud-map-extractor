"""Downloading the map file from the address the cloud hands out.

A download that hangs or breaks off is a failed download (the last map stays, the next update tries
again), never an aiohttp error reaching the coordinator, and it never waits aiohttp's five minutes.
"""

from __future__ import annotations


from custom_components.better_xiaomi_cloud_map_extractor.connector.xiaomi_cloud.client import XiaomiCloudClient

from .fake_xiaomi import FakeResponse, FakeXiaomiCloud

MAP_URL = "https://maps.example.invalid/map_0"


async def _connector(cloud: FakeXiaomiCloud) -> XiaomiCloudClient:
    connector = XiaomiCloudClient(cloud.session_creator, server="de")
    await connector.create_session()
    return connector


async def test_map_download_has_a_timeout() -> None:
    cloud = FakeXiaomiCloud()
    cloud.on("GET", MAP_URL, lambda r: FakeResponse(body=b"map"))
    connector = await _connector(cloud)

    assert await connector.get_raw_map_data(MAP_URL) == b"map"
    timeout = cloud.calls(MAP_URL)[0].timeout
    assert timeout is not None and timeout.total is not None and timeout.total <= 120


async def test_map_download_sends_none_of_the_session_headers_to_the_signed_url() -> None:
    """The map URL is pre-signed object storage: a Content-Type it was not signed with is a 403 (#135).

    Xiaomi's own servers get the session's User-Agent and form Content-Type; the download gets neither, as
    in v1.0.20, so every vendor's map download matches the signature the cloud handed out.
    """
    cloud = FakeXiaomiCloud()
    cloud.on("GET", MAP_URL, lambda r: FakeResponse(body=b"map"))
    connector = await _connector(cloud)

    assert await connector.get_raw_map_data(MAP_URL) == b"map"
    sent = cloud.calls(MAP_URL)[0].headers
    assert "Content-Type" not in sent
    assert "User-Agent" not in sent


async def test_map_download_breaking_off_while_reading_is_a_failed_download() -> None:
    class BrokenOff(FakeResponse):
        async def read(self) -> bytes:
            raise TimeoutError

    cloud = FakeXiaomiCloud()
    cloud.on("GET", MAP_URL, lambda r: BrokenOff(body=b""))
    connector = await _connector(cloud)

    assert await connector.get_raw_map_data(MAP_URL) is None
