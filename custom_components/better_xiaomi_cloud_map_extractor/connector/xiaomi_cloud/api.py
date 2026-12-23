"""Encrypted (RC4 signed) calls to the Xiaomi cloud API with the session, and the map download."""
from __future__ import annotations
import base64
import binascii
import hashlib
import json
import logging
import time
from dataclasses import dataclass
from typing import Any, Self

from aiohttp import ClientTimeout

from .const import SERVER_CN
from .network import _is_outage, _is_refusal, _unavailable
from .session import XiaomiCloudSession
from .utils import generate_nonce, generate_enc_params, decrypt_rc4
from ..utils.exceptions import (
    FailedConnectionException,
    SessionExpiredException,
    SessionRefusedException,
    redact_urls,
)

# One logger for the whole cloud client, named after its old module (`connector.py`), so logger settings keep applying.
_LOGGER = logging.getLogger(f"{__package__}.connector")
# A map file is larger than an API answer; aiohttp alone would wait five minutes.
MAP_DOWNLOAD_TIMEOUT = ClientTimeout(total=60, sock_connect=10)


@dataclass(frozen=True)
class FileDownload:
    """A downloaded file (a map or a trajectory), or why there is none."""

    data: bytes | None
    # The HTTP status of a download Xiaomi refused (404, 403, ...).
    http_status: int | None = None
    # The kind of error of a download that broke off (`TimeoutError`, `ClientPayloadError`, ...).
    error_type: str | None = None

    @property
    def storage_unavailable(self) -> bool:
        """The storage did not answer or was down or busy, rather than refusing or not having the file."""
        return self.error_type is not None or (self.http_status is not None and _is_outage(self.http_status))


@dataclass(frozen=True)
class ApiReply:
    """What an encrypted API call answered: its result, or the error code Xiaomi gave instead."""

    result: Any
    api_code: int | None = None


class EncryptedApi:
    """Signed API calls and file downloads with the session."""

    def __init__(self: Self, session: XiaomiCloudSession) -> None:
        self._session = session

    async def download_file(self: Self, url: str | None) -> FileDownload:
        """Downloads a file from an address the cloud handed out; a failed download is no error.

        The address is a pre-signed object storage URL: it is fetched without the session's headers, since a
        Content-Type it was not signed with makes storage refuse it (403).
        """
        if url is None:
            return FileDownload(None)
        _LOGGER.debug("Downloading raw map...")
        try:
            response, data = await self._session.request(
                "GET", url, "Map download", read=None, check_outage=False, session_headers=False,
                timeout=MAP_DOWNLOAD_TIMEOUT,
            )
            try:
                if response.status != 200:
                    _LOGGER.debug("Downloading the map failed. Status: (%d).", response.status)
                    return FileDownload(None, http_status=response.status)
                data = await self._session.read_body(response)
            finally:
                response.release()
        except FailedConnectionException as err:  # a failed download; the last map stays
            error_type = type(err.base_exception).__name__
            _LOGGER.debug("Downloading the map failed: %s", error_type)
            return FileDownload(None, error_type=error_type)
        _LOGGER.debug("Downloaded raw map (%d).", len(data))
        return FileDownload(data)

    async def call(self: Self, url: str, params: dict[str, str]) -> ApiReply:
        session = self._session
        data = session.data
        headers = {
            "Accept-Encoding": "identity",
            "x-xiaomi-protocal-flag-cli": "PROTOCAL-HTTP2",
            "MIOT-ENCRYPT-ALGORITHM": "ENCRYPT-RC4",
        }
        cookies = {
            k: str(v)
            for k, v in {
                "userId": data.userId,
                "cUserId": data.cUserId,
                "yetAnotherServiceToken": data.serviceToken,
                "serviceToken": data.serviceToken,
                "locale": session.locale,
                "timezone": session.timezone,
                "is_daylight": time.daylight,
                "dst_offset": time.localtime().tm_isdst * 60 * 60 * 1000,
                "channel": "MI_APP_STORE",
            }.items()
            if v is not None
        }
        millis = round(time.time() * 1000)
        nonce = generate_nonce(millis)
        signed_nonce = self._signed_nonce(nonce)
        assert data.ssecurity is not None  # _signed_nonce above needs it too
        fields = generate_enc_params(url, "POST", signed_nonce, nonce, params, data.ssecurity)

        _LOGGER.debug("Request URL: %s", redact_urls(url))
        response, response_text = await session.request(
            "POST", url, "API response", check_outage=False, headers=headers, cookies=cookies, params=fields
        )
        if response.status in [401, 403]:
            raise SessionExpiredException()
        if _is_refusal(response.status):
            # Xiaomi answered and refused (e.g. HTTP 426 to gethome, #130): not an outage to wait out.
            _LOGGER.debug("API request refused (status %d)", response.status)
            raise SessionRefusedException(response.status)
        if response.status != 200:
            # Not "no such home or device": an empty answer here would end in DeviceNotFound and a reauth.
            raise _unavailable(response.status)
        try:
            return ApiReply(json.loads(decrypt_rc4(self._signed_nonce(fields["_nonce"]), response_text)))
        except (ValueError, binascii.Error, UnicodeDecodeError):
            _LOGGER.debug("API response was not RC4-encrypted JSON, reading plain error payload")
        # An unencrypted body is an error report, e.g. {"code": 3, "message": "auth err"}.
        try:
            result = json.loads(response_text)
        except ValueError:
            _LOGGER.debug("API response could not be decoded")
            raise _unavailable(response.status)
        if self._is_session_error(result):
            raise SessionExpiredException()
        code = result.get("code") if isinstance(result, dict) else None
        _LOGGER.debug("API returned an error (code %s)", code)
        return ApiReply(None, code if isinstance(code, int) and not isinstance(code, bool) else None)

    @staticmethod
    def _is_session_error(result: Any) -> bool:
        if not isinstance(result, dict):
            return False
        message = str(result.get("message", ""))
        return (result.get("code") in (2, 3) or "auth err" in message
                or message in ("invalid signature", "SERVICETOKEN_EXPIRED"))

    def api_url(self: Self, server: str | None = None) -> str:
        if server is None:
            server = self._session.server
        return "https://" + ("" if server == SERVER_CN else (f"{server}.")) + "api.io.mi.com/app"

    def _signed_nonce(self: Self, nonce: str) -> str:
        ssecurity = self._session.data.ssecurity
        assert ssecurity is not None  # only a logged-in session makes API calls
        hash_object = hashlib.sha256(base64.b64decode(ssecurity) + base64.b64decode(nonce))
        return base64.b64encode(hash_object.digest()).decode()
