"""Downloading the map file from the address the cloud hands out.

A download that hangs or breaks off is a failed download (the last map stays, the next update tries
again), never an aiohttp error reaching the coordinator, and it never waits aiohttp's five minutes.
"""

from __future__ import annotations

import datetime

from custom_components.better_xiaomi_cloud_map_extractor.connector.xiaomi_cloud.client import XiaomiCloudClient

from .cloud import stored_session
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


# A Roborock's map as `getmapfileurl` hands it out: Xiaomi's own file storage (FDS), pre-signed.
FDS_MAP_URL = "https://awsde0.fds.api.xiaomi.com/rr-map/map_0"
FDS_SIGNATURE = "?GalaxyAccessKeyId=AK&Expires=1&Signature=SIG"


async def test_map_download_from_xiaomi_file_storage_carries_no_session() -> None:
    """v1.1.0 (#127) sent the signed map download through the session's request helper: every map download was
    refused with 403 (#135). A signed URL on Xiaomi's own FDS host is storage too, so the connector downloads it
    with a logged-in session and none of that session's headers or cookies reach it."""
    cloud = FakeXiaomiCloud()
    cloud.on("GET", FDS_MAP_URL, lambda r: FakeResponse(body=b"map"))
    # A restored, logged-in session: its cookies are in the jar and its headers on every request to Xiaomi.
    connector = await XiaomiCloudClient.from_config(
        stored_session(expires_in=datetime.timedelta(days=10)), cloud.session_creator
    )

    assert await connector.get_raw_map_data(FDS_MAP_URL + FDS_SIGNATURE) == b"map"
    assert cloud.violations == []
    assert cloud.responses[-1].status == 200


async def test_map_download_breaking_off_while_reading_is_a_failed_download() -> None:
    class BrokenOff(FakeResponse):
        async def read(self) -> bytes:
            raise TimeoutError

    cloud = FakeXiaomiCloud()
    cloud.on("GET", MAP_URL, lambda r: BrokenOff(body=b""))
    connector = await _connector(cloud)

    assert await connector.get_raw_map_data(MAP_URL) is None
