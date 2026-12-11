"""The form error a failed login or device list shows: what the user can do about it."""
from __future__ import annotations

import string

from aiohttp import ClientError

from . import _LOGGER
from ..connector.utils.exceptions import (
    CloudRefusedException,
    SessionRefusedException,
    XiaomiCloudMapExtractorException,
    FailedLoginException,
    FailedConnectionException,
    RetryLaterException,
)


# Errors that mean Xiaomi could not be reached, whether or not the cloud client wrapped them.
CONNECTION_ERRORS = (FailedConnectionException, RetryLaterException, ClientError, TimeoutError)

def valid_token(value: object) -> str | None:
    """The vacuum's token without surrounding whitespace, or None unless it is 32 hexadecimal characters.

    The config flow and the token repair both check with this, so neither stores a token that
    python-miio cannot use (it would fail every update with an unexpected error).
    """
    if not isinstance(value, str):
        return None
    token = value.strip()
    if len(token) != 32 or any(char not in string.hexdigits for char in token):
        return None
    return token


def login_error(error: Exception) -> str:
    """The form error for a failed login: what the user can do about it."""
    if isinstance(error, CloudRefusedException):
        return "cloud_refused"
    if isinstance(error, CONNECTION_ERRORS):
        return "cannot_connect"
    if isinstance(error, XiaomiCloudMapExtractorException):
        return "cloud_login_error"
    _LOGGER.error("Xiaomi answered the login in an unexpected way", exc_info=error)
    return "unexpected_response"


def device_list_error(error: Exception) -> str:
    """The form error for a device list that failed right after logging in."""
    if isinstance(error, (CloudRefusedException, SessionRefusedException)):
        # Xiaomi answered and refused the fresh session: logging in again would not change that.
        return "cloud_refused"
    if isinstance(error, CONNECTION_ERRORS):
        return "cannot_connect"
    if isinstance(error, FailedLoginException):
        return "session_rejected"
    _LOGGER.error("Xiaomi answered the device list in an unexpected way", exc_info=error)
    return "unexpected_response"
