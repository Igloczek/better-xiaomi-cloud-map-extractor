"""Password login (three steps, with captcha and identity verification on the way)."""
from __future__ import annotations
import hashlib
import logging
from typing import Self

from .login_two_factor import TwoFactorLogin
from .network import _is_outage, _unavailable
from .session import XiaomiCloudSession
from ..utils.exceptions import (
    InvalidCredentialsException,
    CaptchaRequiredException,
)

# One logger for the whole cloud client, named after its old module (`connector.py`), so logger settings keep applying.
_LOGGER = logging.getLogger(f"{__package__}.connector")


class CredentialsLogin:
    """Logs in with the username and password; a captcha continues with `continue_with_captcha`."""

    def __init__(self: Self, session: XiaomiCloudSession, two_factor: TwoFactorLogin) -> None:
        self._session = session
        self._two_factor = two_factor
        # The `_sign` of the login a captcha interrupted; the captcha is sent with it.
        self._sign: str | None = None

    async def login(self: Self, username: str, password: str, *, send_verification_code: bool = True) -> str | None:
        """Logs in with the password. `send_verification_code=False` (background logins) only reports
        that Xiaomi wants identity verification, without making it email or text the user a code."""
        session = self._session
        session.username = username
        session.password = password
        session.send_verification_code = send_verification_code
        _LOGGER.debug("Logging in...")
        async with session.login_attempt(fresh=True):
            sign = await self._step_1()
            location = await self._step_2(sign)
            await self._step_3(location)
        _LOGGER.debug("Logged in.")
        return session.data.serviceToken

    async def continue_with_captcha(self: Self, captcha_code: str) -> str | None:
        _LOGGER.debug("Continuing login with captcha entered.")
        session = self._session
        session.send_verification_code = True

        async with session.login_attempt(fresh=False):
            location = await self._step_2(self._sign, captcha_code)
            await self._step_3(location)

        _LOGGER.debug("Logged in.")
        return session.data.serviceToken

    async def _step_1(self: Self) -> str:
        _LOGGER.debug("Xiaomi cloud login - step 1")
        response, response_json = await self._session.request_json(
            "GET",
            "https://account.xiaomi.com/pass/serviceLogin?sid=xiaomiio&_json=true",
            "Xiaomi cloud login - step 1",
            cookies={"userId": self._session.username},
        )
        if response.status == 200 and "_sign" in response_json:
            return response_json["_sign"]

        _LOGGER.debug("Xiaomi cloud login - step 1 sign missing")
        return ""

    async def _step_2(self: Self, sign: str | None, captcha_code: str | None = None) -> str:
        _LOGGER.debug("Xiaomi cloud login - step 2")
        session = self._session
        assert session.password is not None  # set by `login` before any step
        params = {
            "sid": "xiaomiio",
            "hash": hashlib.md5(str.encode(session.password)).hexdigest().upper(),
            "callback": "https://sts.api.io.mi.com/sts",
            "qs": "%3Fsid%3Dxiaomiio%26_json%3Dtrue",
            "user": session.username,
            "_sign": sign,
            "_json": "true"
        }
        if captcha_code:
            params["captCode"] = captcha_code
        # Only Xiaomi's JSON can say the password is wrong; anything else is an outage.
        response, response_json = await session.request_json(
            "POST", "https://account.xiaomi.com/pass/serviceLoginAuth2", "Xiaomi cloud login - step 2", params=params
        )
        _LOGGER.debug("Xiaomi cloud login - step 2 code: %s", response_json.get("code"))
        if response.status == 200:
            if "ssecurity" in response_json:
                data = session.data
                location = response_json["location"]
                data.ssecurity = response_json["ssecurity"]
                data.userId = response_json["userId"]
                data.cUserId = response_json["cUserId"]
                data.expiration = session.expiration_from(response)
                session.pass_token = response_json.get("passToken") or session.cookie("passToken") or session.pass_token
                return location
            if (two_factor_url := response_json.get("notificationUrl", None)) is not None:
                _LOGGER.warning("Xiaomi requires additional identity verification before logging in")
                await self._two_factor.raise_two_factor_exception(two_factor_url)
            elif response_json.get("code") == 70016:
                # Wrong password. Once Xiaomi guards the account with a captcha this answer carries a
                # captchaUrl too; taking it for a wrong captcha kept the user on the captcha form (#712).
                raise InvalidCredentialsException()
            elif (captcha_url := response_json.get("captchaUrl", None)) is not None:
                _LOGGER.warning("Xiaomi requires a captcha before logging in")
                self._sign = sign
                if captcha_url.startswith("/"):
                    captcha_url = "https://account.xiaomi.com" + response_json["captchaUrl"]
                _, captcha_data = await session.request(
                    "GET", captcha_url, "Xiaomi cloud login - captcha", read="bytes", check_outage=False
                )
                raise CaptchaRequiredException(captcha_url, captcha_data)
        raise InvalidCredentialsException()

    async def _step_3(self: Self, location: str) -> None:
        _LOGGER.debug("Xiaomi cloud login - step 3")
        session = self._session
        response, _ = await session.request(
            "GET", location, "Xiaomi cloud login - step 3", read=None, check_outage=False
        )
        try:
            if response.status == 200 and "serviceToken" in response.cookies:
                session.data.serviceToken = response.cookies["serviceToken"].value
                session.pass_token = session.pass_token or session.cookie("passToken")
            elif response.status == 200 or _is_outage(response.status):
                # The password was already accepted in step 2; STS not issuing the token is Xiaomi's problem.
                raise _unavailable(response.status)
            else:
                raise InvalidCredentialsException()
        finally:
            response.release()
