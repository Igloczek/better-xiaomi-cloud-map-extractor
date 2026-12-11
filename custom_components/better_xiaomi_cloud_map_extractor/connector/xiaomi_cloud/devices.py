"""Homes and devices of the account, in one region or in every region."""
from __future__ import annotations
import asyncio
import json
import logging
from dataclasses import dataclass
from typing import Self

from .api import EncryptedApi
from .const import AVAILABLE_SERVERS
from ..utils.dict_operations import path_extractor
from ..utils.exceptions import (
    CloudRefusedException,
    FailedConnectionException,
    SessionExpiredException,
    UnexpectedResponseError,
)

# One logger for the whole cloud client, named after its old module (`connector.py`), so logger settings keep applying.
_LOGGER = logging.getLogger(f"{__package__}.connector")


@dataclass
class XiaomiCloudHome:
    home_id: int
    owner: int


@dataclass
class XiaomiCloudDeviceInfo:
    device_id: str
    name: str
    model: str
    token: str
    spec_type: str
    local_ip: str | None
    mac: str | None
    server: str
    home_id: int
    user_id: int
    # Whether Xiaomi marks this listing online (`isOnline`); None when it does not say.
    is_online: bool | None = None


def pick_listing(
    listings: list[XiaomiCloudDeviceInfo], configured_server: str | None = None
) -> XiaomiCloudDeviceInfo | None:
    """The listing to use of one vacuum that Xiaomi may list in several regions, or None if unclear.

    Xiaomi can list a vacuum in more than one region, e.g. a stale copy in `cn` next to the region it
    is bound to (#75). The order regions are asked in never decides: a listing Xiaomi marks online
    beats offline ones, then the configured region wins, and anything still ambiguous is the user's
    choice.
    """
    online = [listing for listing in listings if listing.is_online]
    candidates = online or listings
    if configured := next((listing for listing in candidates if listing.server == configured_server), None):
        return configured
    return candidates[0] if len(candidates) == 1 else None


class DeviceDiscovery:
    """Lists the homes and devices of the account through the encrypted API."""

    def __init__(self: Self, api: EncryptedApi) -> None:
        self._api = api

    async def _get_homes(self: Self, server: str) -> list[XiaomiCloudHome]:
        url = self._api.api_url(server) + "/v2/homeroom/gethome"
        params = {
            "data": '{"fg": true, "fetch_share": true, "fetch_share_dev": true, "limit": 300, "app_ver": 7}'
        }

        homes: list[XiaomiCloudHome] = []
        homes_response = (await self._api.call(url, params)).result
        if homes_response is None:
            return homes
        if homes_list := path_extractor(homes_response, "result.homelist"):
            homes.extend([XiaomiCloudHome(int(home["id"]), home["uid"]) for home in homes_list])
        if homes_list := path_extractor(homes_response, "result.share_home_list"):
            homes.extend([XiaomiCloudHome(int(home["id"]), home["uid"]) for home in homes_list])
        return homes

    async def _get_devices_from_home(
        self: Self, server: str, home_id: int, owner_id: int
    ) -> list[XiaomiCloudDeviceInfo]:
        url = self._api.api_url(server) + "/v2/home/home_device_list"
        params = {
            "data": json.dumps(
                {
                    "home_id": home_id,
                    "home_owner": owner_id,
                    "limit": 200,
                    "get_split_device": True,
                    "support_smart_home": True,
                }
            )
        }
        if (response := (await self._api.call(url, params)).result) is None:
            return []

        result = response.get("result") if isinstance(response, dict) else None
        if not isinstance(result, dict):
            # Not "no devices": Xiaomi answered without the list, so this home can't be trusted as empty.
            raise FailedConnectionException(UnexpectedResponseError(200))
        if (raw_devices := result.get("device_info")) is None:
            return []
        return [
            XiaomiCloudDeviceInfo(
                device_id=device["did"],
                # Xiaomi lists every device of the account; a row without a name or model is no reason
                # to fail the whole list.
                name=device.get("name") or device["did"],
                model=device.get("model") or "",
                token=device.get("token") or "",
                spec_type=device.get("spec_type") or "",
                local_ip=device.get("localip", None),
                mac=device.get("mac", None),
                server=server,
                user_id=owner_id,
                home_id=home_id,
                is_online=online if isinstance(online := device.get("isOnline"), bool) else None,
            )
            for device in raw_devices
            if isinstance(device, dict) and device.get("did")
        ]

    async def devices(self: Self, server: str | None = None) -> list[XiaomiCloudDeviceInfo]:
        """The account's devices on one server, or on every server when none is given.

        Errors always reach the caller for a single server (map updates): a timeout or an expired
        session is not "this account has no such device". Across every server (setup), a region that
        fails is skipped, but only while another one lists devices: an empty list built from failed
        regions would read as "no vacuums in this account".
        """
        if server is not None:
            return await self._get_devices_from_server(server)
        results = await asyncio.gather(
            *(self._get_devices_from_server(country) for country in AVAILABLE_SERVERS),
            return_exceptions=True,
        )
        devices = [device for result in results if isinstance(result, list) for device in result]
        failures: list[Exception] = []
        for failure in (result for result in results if isinstance(result, BaseException)):
            if not isinstance(failure, Exception):
                raise failure
            failures.append(failure)
            _LOGGER.debug("Device list of a region failed: %s", type(failure).__name__)
        if devices or not failures:
            return devices
        if session_error := next((f for f in failures if isinstance(f, SessionExpiredException)), None):
            raise session_error
        if refusal := next((f for f in failures if isinstance(f, CloudRefusedException)), None):
            raise refusal  # Xiaomi answered: never "could not be reached"
        if connection_error := next((f for f in failures if isinstance(f, FailedConnectionException)), None):
            raise connection_error
        raise FailedConnectionException(failures[0])

    async def _get_devices_from_server(self: Self, server: str) -> list[XiaomiCloudDeviceInfo]:
        homes = await self._get_homes(server)
        device_coro_list = [self._get_devices_from_home(server, home.home_id, home.owner) for home in homes]
        device_lists = await asyncio.gather(*device_coro_list)
        return [device for device_list in device_lists for device in device_list]

    async def device_details(self: Self, device_id: str, server: str | None = None) -> XiaomiCloudDeviceInfo | None:
        """The vacuum's listing in `server`, or across every region when none is given (see `pick_listing`)."""
        return pick_listing([d for d in await self.devices(server) if d.device_id == device_id], server)
