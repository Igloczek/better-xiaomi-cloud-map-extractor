"""The Xiaomi cloud client: one object for logging in, keeping the session and calling the API.

It is a facade over parts that share one `XiaomiCloudSession` (tokens, the stored config, and the one
request helper every call to Xiaomi goes through), each in its own module:

- `session`: tokens, the stored config, requests, and the login attempt that keeps a working session on failure
- `login_credentials` and `login_two_factor`: password login, captcha, identity verification
- `login_qr`: QR code login
- `renewal`: new serviceToken from the passToken
- `devices`: homes and devices per region
- `api`: encrypted API calls and file downloads
"""
from __future__ import annotations
import json
from collections.abc import Callable
from typing import Any, Self

from aiohttp import ClientSession

from .api import ApiReply, EncryptedApi, FileDownload
from .devices import DeviceDiscovery, XiaomiCloudDeviceInfo, XiaomiCloudHome, pick_listing
from .login_credentials import CredentialsLogin
from .login_qr import QrLogin
from .login_two_factor import TwoFactorLogin
from .network import NETWORK_ERRORS
from .renewal import SessionRenewal
from .session import (
    DEFAULT_SESSION_LIFETIME,
    SESSION_RENEWAL_MARGIN,
    XiaomiCloudClientConfig,
    XiaomiCloudSession,
    XiaomiCloudSessionData,
)
from ..utils.exceptions import TwoFactorAuthRequiredException

__all__ = [
    "DEFAULT_SESSION_LIFETIME",
    "NETWORK_ERRORS",
    "SESSION_RENEWAL_MARGIN",
    "ApiReply",
    "FileDownload",
    "XiaomiCloudClient",
    "XiaomiCloudClientConfig",
    "XiaomiCloudDeviceInfo",
    "XiaomiCloudHome",
    "XiaomiCloudSessionData",
    "pick_listing",
]


class XiaomiCloudClient:
    """Everything the integration does with the Xiaomi cloud; stored and restored with `to_config`/`from_config`."""

    def __init__(self: Self, session_creator: Callable[[], ClientSession], server: str | None = None) -> None:
        self._session = XiaomiCloudSession(session_creator, server)
        self._renewal = SessionRenewal(self._session)
        self._two_factor = TwoFactorLogin(self._session, self._renewal)
        self._credentials = CredentialsLogin(self._session, self._two_factor)
        self._qr = QrLogin(self._session)
        self._api = EncryptedApi(self._session)
        self._devices = DeviceDiscovery(self._api)

    # --- The session ----------------------------------------------------------------------------

    @property
    def server(self: Self) -> str | None:
        return self._session.server

    @server.setter
    def server(self: Self, server: str | None) -> None:
        self._session.server = server

    @property
    def device_id(self: Self) -> str:
        return self._session.device_id

    async def create_session(self: Self) -> None:
        await self._session.create_session()

    def has_service_token(self: Self) -> bool:
        return self._session.has_service_token()

    def is_session_expiring(self: Self) -> bool:
        return self._session.is_session_expiring()

    def has_pass_token(self: Self) -> bool:
        return self._session.current_pass_token() is not None

    def current_pass_token(self: Self) -> str | None:
        return self._session.current_pass_token()

    async def renew_session(self: Self) -> bool:
        return await self._renewal.renew()

    # --- Logging in -----------------------------------------------------------------------------

    async def login_with_credentials(
            self: Self, username: str, password: str, *, send_verification_code: bool = True
    ) -> str | None:
        return await self._credentials.login(username, password, send_verification_code=send_verification_code)

    async def continue_login_with_captcha(self: Self, captcha_code: str) -> str | None:
        return await self._credentials.continue_with_captcha(captcha_code)

    async def continue_login_with_two_factor(self: Self, code: str, exception: TwoFactorAuthRequiredException) -> bool:
        return await self._two_factor.continue_login(code, exception)

    async def login_with_qr_get_code(self: Self) -> tuple[bytes, str]:
        return await self._qr.get_code()

    async def login_with_qr_wait_for_completion(self: Self) -> None:
        await self._qr.wait_for_completion()

    # --- Devices and the API --------------------------------------------------------------------

    async def get_devices(self: Self, server: str | None = None) -> list[XiaomiCloudDeviceInfo]:
        return await self._devices.devices(server)

    async def get_device_details(self: Self, device_id: str, server: str | None = None) -> XiaomiCloudDeviceInfo | None:
        return await self._devices.device_details(device_id, server)

    def get_api_url(self: Self, server: str | None = None) -> str:
        return self._api.api_url(server)

    async def call_api(self: Self, url: str, params: dict[str, str]) -> ApiReply:
        """An encrypted API call: its result, or the error code Xiaomi answered with."""
        return await self._api.call(url, params)

    async def execute_api_call_encrypted(self: Self, url: str, params: dict[str, str]) -> Any:
        """The result of an encrypted API call, None when Xiaomi answered with an error."""
        return (await self._api.call(url, params)).result

    async def call_device_rpc(
            self: Self, device_id: str, method: str, parameters: dict[str, Any] | list[Any]
    ) -> Any:
        """A miIO or MIoT command (`method`) sent to the vacuum through the cloud: the result, or None."""
        return (await self.call_device_rpc_reply(device_id, method, parameters)).result

    async def call_device_rpc_reply(
            self: Self, device_id: str, method: str, parameters: dict[str, Any] | list[Any]
    ) -> ApiReply:
        """`call_device_rpc`, with the error code Xiaomi answered with."""
        url = self.get_api_url() + "/v2/home/rpc/" + device_id
        params = {
            "data": json.dumps({"method": method, "params": parameters}, separators=(",", ":"))
        }
        return await self.call_api(url, params)

    async def download_file(self: Self, url: str | None) -> FileDownload:
        """A file from an address the cloud handed out, or why the download failed."""
        return await self._api.download_file(url)

    async def get_raw_map_data(self: Self, map_url: str | None) -> bytes | None:
        return (await self._api.download_file(map_url)).data

    # --- Storing the session --------------------------------------------------------------------

    def to_config(self: Self) -> XiaomiCloudClientConfig:
        session = self._session
        return XiaomiCloudClientConfig(
            username=session.username,
            password=session.password,
            server=session.server,
            user_id=session.data.userId,
            c_user_id=session.data.cUserId,
            service_token=session.data.serviceToken,
            expiration=session.data.expiration,
            ssecurity=session.data.ssecurity,
            device_id=session.device_id,
            pass_token=session.current_pass_token(),
        )

    @staticmethod
    async def from_config(config: XiaomiCloudClientConfig, session_creator: Callable[[], ClientSession]):
        client = XiaomiCloudClient(session_creator, server=config.server)
        session = client._session
        session.username = config.username
        session.password = config.password
        session.device_id = config.device_id
        session.pass_token = config.pass_token

        await session.create_session()

        session.data.userId = config.user_id
        session.data.cUserId = config.c_user_id
        session.data.serviceToken = config.service_token
        session.data.ssecurity = config.ssecurity
        session.data.expiration = config.expiration

        session.data.apply_from_parameters()

        return client
