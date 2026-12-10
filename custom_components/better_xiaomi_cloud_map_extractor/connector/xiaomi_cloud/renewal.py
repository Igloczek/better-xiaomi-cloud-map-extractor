"""Session renewal with the long-lived passToken: no password, so no captcha or two-factor."""
from __future__ import annotations
import logging
from typing import Self

from .network import _is_outage, _unavailable
from .session import XiaomiCloudSession

# One logger for the whole cloud client, named after its old module (`connector.py`), so logger settings keep applying.
_LOGGER = logging.getLogger(f"{__package__}.connector")


class SessionRenewal:
    """Gets a new serviceToken for the session from its passToken."""

    def __init__(self: Self, session: XiaomiCloudSession) -> None:
        self._session = session

    async def renew(self: Self) -> bool:
        """Gets a new serviceToken with the long-lived passToken: no password, so no captcha or 2FA.

        Returns False when there is no passToken or Xiaomi does not accept it (then only a full login helps).
        Raises FailedConnectionException when Xiaomi can't be reached, so callers don't fall back to a
        password login because of a network hiccup.
        """
        session = self._session
        data = session.data
        pass_token = session.current_pass_token()
        if pass_token is None or data is None or data.userId is None:
            _LOGGER.debug("Xiaomi cloud session renewal - no passToken stored")
            return False
        _LOGGER.debug("Xiaomi cloud session renewal - step 1")
        # Only Xiaomi's JSON can refuse the passToken; anything else must not cost a password login.
        response, response_json = await session.request_json(
            "GET",
            "https://account.xiaomi.com/pass/serviceLogin?sid=xiaomiio&_json=true",
            "Xiaomi cloud session renewal - step 1",
            cookies={"userId": str(data.userId), "passToken": pass_token},
        )
        if (response.status != 200 or response_json.get("code") != 0 or not response_json.get("ssecurity")
                or not response_json.get("location")):
            _LOGGER.info("Xiaomi did not renew the cloud session with the stored passToken (status %s, code %s)",
                         response.status, response_json.get("code"))
            return False

        _LOGGER.debug("Xiaomi cloud session renewal - step 2")
        sts_response, _ = await session.request(
            "GET", response_json["location"], "Xiaomi cloud session renewal - step 2", read=None, check_outage=False
        )
        try:
            service_token = sts_response.cookies.get("serviceToken")
            if sts_response.status == 200 and service_token is not None:
                token_value = service_token.value
            elif sts_response.status == 200 or _is_outage(sts_response.status):
                raise _unavailable(sts_response.status)
            else:
                _LOGGER.info("Xiaomi did not issue a new serviceToken (status %s)", sts_response.status)
                return False
        finally:
            sts_response.release()

        data.serviceToken = token_value
        data.ssecurity = response_json["ssecurity"]
        if (user_id := response_json.get("userId")) is not None:
            data.userId = str(user_id)
        data.cUserId = response_json.get("cUserId", data.cUserId)
        data.expiration = session.expiration_from(response)
        session.pass_token = response_json.get("passToken") or session.cookie("passToken") or pass_token
        data.apply_from_parameters()
        _LOGGER.info("Xiaomi cloud session renewed, valid until %s", data.expiration)
        return True
