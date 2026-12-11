"""The cloud session: its tokens, the stored form of it, and the one way requests reach Xiaomi.

`XiaomiCloudSession` is one object that the login, renewal, device and API parts of
`XiaomiCloudClient` share. Every request goes through `request` (or `request_json`), which tells
"Xiaomi could not be reached" from an answer. A login runs inside `login_attempt`, so a failed one never
replaces the session in use.
"""
from __future__ import annotations
import datetime
import locale
import os
import logging
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass, field, fields
from typing import Any, Literal, Self

from aiohttp import ClientSession, ClientResponse, ClientTimeout
from aiohttp.typedefs import StrOrURL
from homeassistant.util import dt as dt_util
from yarl import URL

from .network import NETWORK_ERRORS, _is_outage, _is_refusal, _unavailable
from .utils import generate_agent, generate_device_id, passport_json
from ..utils.exceptions import CloudRefusedException, FailedConnectionException

# One logger for the whole cloud client, named after its old module (`connector.py`), so logger settings keep applying.
_LOGGER = logging.getLogger(f"{__package__}.connector")

# serviceLogin is asked to renew the session this long before the stored expiration.
SESSION_RENEWAL_MARGIN = datetime.timedelta(days=1)
DEFAULT_SESSION_LIFETIME = datetime.timedelta(days=20)
# Every request to Xiaomi that doesn't set its own. aiohttp's default waits 5 minutes for a host that accepts the
# connection and never answers, which a blocked region does (#700): setup then hung for minutes after the code.
REQUEST_TIMEOUT = ClientTimeout(total=20, sock_connect=10)


def _default_locale() -> str | None:
    """The language code `locale.getdefaultlocale` gave (it goes away in Python 3.15)."""
    for variable in ("LC_ALL", "LC_CTYPE", "LANG", "LANGUAGE"):
        if value := os.environ.get(variable):
            name = locale.normalize(value.split(":")[0])
            if name == "C" or name.upper() == "UTF-8":
                return None
            return name.split("@")[0].split(".")[0]
    return None


@dataclass(kw_only=True)
class XiaomiCloudClientConfig:
    # Secrets stay out of repr(): this object can reach debug logs.
    username: str | None = field(repr=False)
    password: str | None = field(repr=False)
    # Each None until a login has given it (a config written before logging in).
    server: str | None
    user_id: str | None
    c_user_id: str | None
    service_token: str | None = field(repr=False)
    expiration: datetime.datetime | None
    ssecurity: str | None = field(repr=False)
    device_id: str
    pass_token: str | None = field(default=None, repr=False)
    # Set when a background login ran into something only the user can resolve (a captcha, identity
    # verification, a wrong password): setup then starts reauth without asking Xiaomi again.
    needs_user: str | None = None
    verification_url: str | None = field(default=None, repr=False)
    # The HTTP status Xiaomi refused even a fresh session with: until a request works again, the map
    # update does not log in again for it, also not after a restart or a setup retry.
    refused_status: int | None = None

    @classmethod
    def from_dict(
        cls, data: dict[str, Any] | XiaomiCloudClientConfig
    ) -> XiaomiCloudClientConfig:
        _LOGGER.debug("Restoring the stored session...")
        if isinstance(data, XiaomiCloudClientConfig):
            return data
        expiration = data["expiration"]
        if isinstance(expiration, str):
            expiration = datetime.datetime.fromisoformat(expiration)
        if isinstance(expiration, datetime.datetime) and expiration.tzinfo is not None:
            # Sessions are compared with naive local time; a store written with a UTC offset must still load.
            expiration = expiration.astimezone().replace(tzinfo=None)
        known = {f.name for f in fields(cls)}
        return cls(**{**{k: v for k, v in data.items() if k in known}, "expiration": expiration})


@dataclass
class XiaomiCloudSessionData:
    session: ClientSession
    headers: dict[str, str]
    ssecurity: str | None = None
    userId: str | None = None
    cUserId: str | None = None
    serviceToken: str | None = None
    expiration: datetime.datetime | None = None

    def __repr__(self) -> str:
        # Never render the serviceToken or ssecurity, this object ends up in debug logs.
        return (f"XiaomiCloudSessionData(userId={self.userId}, has_service_token={self.serviceToken is not None}, "
                f"expiration={self.expiration})")

    def has_service_token(self) -> bool:
        return self.serviceToken is not None and self.ssecurity is not None

    def is_expiring(self) -> bool:
        return self.expiration is None or self.expiration < datetime.datetime.now() + SESSION_RENEWAL_MARGIN

    async def get(self: Self, url: StrOrURL, *, session_headers: bool = True, **kwargs: Any) -> ClientResponse:
        passed_headers = kwargs.pop("headers", {})
        kwargs.setdefault("timeout", REQUEST_TIMEOUT)
        headers = {**passed_headers, **self.headers} if session_headers else passed_headers
        return await self.session.get(url, headers=headers, **kwargs)

    async def post(self: Self, url: StrOrURL, **kwargs: Any) -> ClientResponse:
        passed_headers = kwargs.pop("headers", {})
        kwargs.setdefault("timeout", REQUEST_TIMEOUT)
        return await self.session.post(url, headers={**passed_headers, **self.headers}, **kwargs)

    def apply_from_parameters(self):
        cookie_jar = self.session.cookie_jar
        domains = [
            "https://account.xiaomi.com",
            "https://api.io.mi.com",
            "https://sts.api.io.mi.com",
        ]
        cookies = {
            k: str(v)
            for k, v in {
                "serviceToken": self.serviceToken,
                "yetAnotherServiceToken": self.serviceToken,
                "userId": self.userId,
                "cUserId": self.cUserId,
            }.items()
            if v is not None
        }
        for domain in domains:
            cookie_jar.update_cookies(cookies, URL(domain))



class XiaomiCloudSession:
    """The account session that every part of `XiaomiCloudClient` works with, and its request helper."""

    username: str | None
    password: str | None
    server: str | None

    def __init__(self: Self, session_creator: Callable[[], ClientSession], server: str | None = None) -> None:
        self.username = None
        self.password = None
        self._session_creator = session_creator
        self.locale = _default_locale() or "en_GB"
        timezone = dt_util.now().strftime("%z")
        self.timezone = f"GMT{timezone[:-2]}:{timezone[-2:]}"
        self.server = server
        self._data: XiaomiCloudSessionData | None = None
        self.device_id = generate_device_id()
        self.pass_token: str | None = None
        # A captcha or identity verification continues on the session the login started on.
        self._pending_login: XiaomiCloudSessionData | None = None
        # Only the config flow asks Xiaomi to send a verification code; a background login must not email the user.
        self.send_verification_code = True

    @property
    def data(self: Self) -> XiaomiCloudSessionData:
        """The session in use; `create_session` (or a login) makes the first one."""
        if self._data is None:
            raise RuntimeError("No Xiaomi Cloud session yet: create_session() first")
        return self._data

    @data.setter
    def data(self: Self, data: XiaomiCloudSessionData) -> None:
        self._data = data

    async def create_session(self: Self) -> None:
        if self._data is not None and self._data.session is not None:
            self._data.session.detach()
        self._data = self._new_session_data()

    def _new_session_data(self: Self) -> XiaomiCloudSessionData:
        agent = generate_agent()
        session = self._session_creator()
        cookies = {
            "sdkVerdion": "accountsdk-18.8.15",
            "deviceId": self.device_id
        }
        session.cookie_jar.update_cookies(cookies, response_url=URL("mi.com"))
        session.cookie_jar.update_cookies(cookies, response_url=URL("xiaomi.com"))
        headers = {"User-Agent": agent, "Content-Type": "application/x-www-form-urlencoded"}
        return XiaomiCloudSessionData(session, headers)

    async def request(
        self: Self,
        method: Literal["GET", "POST"],
        url: StrOrURL,
        step: str,
        *,
        read: Literal["text", "bytes"] | None = "text",
        check_outage: bool = True,
        session_headers: bool = True,
        **kwargs: Any,
    ) -> tuple[ClientResponse, Any]:
        """Sends one request on the session in use and reads its body (`read=None` leaves it unread).

        `session_headers=False` sends a GET without the app's User-Agent and form Content-Type: a pre-signed
        storage URL covers Content-Type in its signature and refuses one it was not signed with (403).

        Xiaomi out of reach, or (with `check_outage`) answering with an outage status, raises
        FailedConnectionException: retry later, never log in again. Any other error is a bug and is
        raised as it is.
        """
        try:
            if method == "POST":
                response = await self.data.post(url, **kwargs)
            else:
                response = await self.data.get(url, session_headers=session_headers, **kwargs)
            if read == "text":
                body: Any = await response.text()
            elif read == "bytes":
                body = await response.read()
            else:
                body = None
        except NETWORK_ERRORS as e:
            raise FailedConnectionException(e)
        _LOGGER.debug("%s status: %s", step, response.status)
        if check_outage and _is_outage(response.status):
            raise _unavailable(response.status)
        return response, body

    @staticmethod
    async def read_body(response: ClientResponse) -> bytes:
        """The body of a response `request` left unread; Xiaomi out of reach raises FailedConnectionException."""
        try:
            return await response.read()
        except NETWORK_ERRORS as e:
            raise FailedConnectionException(e)

    async def request_json(
        self: Self, method: Literal["GET", "POST"], url: StrOrURL, step: str, **kwargs: Any
    ) -> tuple[ClientResponse, dict[str, Any]]:
        """`request` for an account answer: anything but Xiaomi's JSON object is never a reason to log in.

        Without Xiaomi's JSON, a 4xx refusal (`_is_refusal`, e.g. HTTP 426) raises CloudRefusedException,
        and anything else is an outage (FailedConnectionException).
        """
        response, text = await self.request(method, url, step, **kwargs)
        if (result := passport_json(text)) is None:
            if _is_refusal(response.status):
                _LOGGER.debug("%s: Xiaomi refused the request (status %s)", step, response.status)
                raise CloudRefusedException(response.status, "account")
            _LOGGER.debug("%s: Xiaomi unavailable (status %s)", step, response.status)
            raise _unavailable(response.status)
        return response, result

    @asynccontextmanager
    async def login_attempt(self: Self, *, fresh: bool) -> AsyncIterator[None]:
        """Runs a login on its own session; the current session stays in use until Xiaomi issues a new one.

        A login that fails (Xiaomi down, captcha, verification, wrong password) must not wipe the stored
        serviceToken and passToken: without them the session can't be renewed and only another password
        login, the one that makes Xiaomi ask for a captcha, would be left.
        """
        committed = (self._data, self.pass_token)
        if fresh or self._pending_login is None:
            self._data = self._new_session_data()
        else:
            self._data = self._pending_login
        succeeded = False
        try:
            yield
            succeeded = self.data.serviceToken is not None
        finally:
            if succeeded:
                if committed[0] is not None and committed[0] is not self._data:
                    committed[0].session.detach()
                self._pending_login = None
            else:
                self._pending_login = self._data
                self._data, self.pass_token = committed

    def has_service_token(self: Self) -> bool:
        return self._data is not None and self._data.has_service_token()

    def is_session_expiring(self: Self) -> bool:
        return self._data is None or self._data.is_expiring()

    def current_pass_token(self: Self) -> str | None:
        return self.cookie("passToken") or self.pass_token

    def cookie(self: Self, name: str) -> str | None:
        if self._data is None:
            return None
        for cookie in self._data.session.cookie_jar:
            if cookie.key == name and cookie.value:
                return cookie.value
        return None

    @staticmethod
    def expiration_from(response: ClientResponse) -> datetime.datetime:
        user_id_cookie = response.cookies.get("userId")
        max_age = 0
        if user_id_cookie is not None:
            try:
                max_age = int(user_id_cookie.get("max-age") or 0)
            except (TypeError, ValueError):
                max_age = 0
        lifetime = datetime.timedelta(seconds=max_age) if max_age > 0 else DEFAULT_SESSION_LIFETIME
        return datetime.datetime.now() + lifetime
