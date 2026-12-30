"""The cloud session the map updates use: kept working without asking Xiaomi for a captcha.

A session about to expire is renewed ahead of time with the passToken, and kept in use while that is
not possible. When Xiaomi rejects it, the passToken is tried first; a password login is the last
resort, and one that failed is not repeated on every update, since that is what makes Xiaomi ask
for a captcha. A passToken Xiaomi refused is not tried again until it changes. A request Xiaomi refuses
although it answers (a 4xx such as HTTP 426, #130) gets the renewal, then at most one password login;
when the fresh session is refused too, the update ends in CloudRefusedException, and the refusal is
stored with the session, so no login is tried for it again (not after a restart either) until a request
works or the user logs in again. A background login that needs the user (captcha, identity
verification, wrong password) is stored with the session, so after a restart reauth starts without
asking Xiaomi again; it never makes Xiaomi send a verification code.
Every new session is handed to `on_session_changed` to be stored.
"""
import logging
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import timedelta
from typing import Protocol, Self, TypeVar

from aiohttp import ClientSession

from .health import HealthRecorder
from .utils.exceptions import (
    CaptchaRequiredException,
    CloudRefusedException,
    FailedConnectionException,
    FailedLoginException,
    InvalidCredentialsException,
    RetryLaterException,
    SessionExpiredException,
    SessionRefusedException,
    TwoFactorAuthRequiredException,
    UserActionRequiredException,
)
from .xiaomi_cloud.client import XiaomiCloudClient, XiaomiCloudClientConfig

# Logged under the update loop's name, as before the split, so logger settings keep applying.
_LOGGER = logging.getLogger(__package__)

# A proactive renewal that Xiaomi turned down is not retried on every 10 s update.
RENEWAL_RETRY_INTERVAL = timedelta(hours=1)
# Nor is a password login that failed: repeating it every 10 s is what makes Xiaomi ask for a captcha.
PASSWORD_LOGIN_RETRY_INTERVAL = timedelta(minutes=15)

# Login failures only the user can resolve: stored with the session, so a restart starts reauth.
NEEDS_USER_REASONS = frozenset({"captcha_required", "verification_required", "invalid_credentials"})

SessionSaver = Callable[[XiaomiCloudClientConfig], Awaitable[None]]
_T = TypeVar("_T")


class CloudAccount(Protocol):
    """The account a session belongs to: the entry's configuration, or a `StoredSessionOnly`."""

    @property
    def server(self) -> str | None: ...
    @property
    def username(self) -> str | None: ...
    @property
    def password(self) -> str | None: ...


@dataclass(frozen=True)
class StoredSessionOnly:
    """Works with the stored session and its passToken only: never a password login (Repairs)."""

    server: str | None
    username: str | None = field(default=None, init=False)
    password: str | None = field(default=None, init=False, repr=False)


class CloudSession:
    """Owns the Xiaomi cloud client of one vacuum; callers serialize their calls (one update at a time)."""

    client: XiaomiCloudClient | None

    def __init__(
        self: Self,
        session_creator: Callable[[], ClientSession],
        config: CloudAccount,
        session_config: XiaomiCloudClientConfig | None,
        on_session_changed: SessionSaver | None = None,
        health: HealthRecorder | None = None,
    ) -> None:
        self._config = config
        self._session_creator = session_creator
        self._session_config = session_config
        self._on_session_changed = on_session_changed
        self._health = health
        # Both time.monotonic(): a wall-clock change must not stretch or shorten the waits.
        self._last_renewal_attempt: float | None = None
        self._last_failed_password_login: float | None = None
        # Why it failed (`_login_failure_reason`), told to the update while the next login waits.
        self._last_login_failure_reason: str | None = None
        # The passToken value Xiaomi last refused: asking again with it would only be refused again.
        self._refused_pass_token: str | None = None
        # The HTTP status Xiaomi refused a renewed or fresh session with: until a request works again,
        # a refusal ends the call without another renewal or login (they would only be refused again).
        self._refused_status: int | None = session_config.refused_status if session_config is not None else None
        # Why a background login needs the user, kept (and stored) until the user logs in again.
        self._needs_user: UserActionRequiredException | None = None
        if session_config is not None and session_config.needs_user:
            self._needs_user = UserActionRequiredException(
                session_config.needs_user, session_config.verification_url
            )
        self.client = None

    def _session_detail(self: Self, extra: dict | None = None) -> dict:
        detail: dict = {}
        if self.client is not None:
            detail["has_service_token"] = bool(self.client.has_service_token())
            detail["has_pass_token"] = bool(self.client.has_pass_token())
            detail["session_expiring"] = bool(self.client.is_session_expiring())
        if extra:
            detail.update(extra)
        return detail

    def _record(self: Self, status: str, reason: str, extra: dict | None = None) -> None:
        if self._health is not None:
            self._health.record("cloud_session", status, reason, self._session_detail(extra))  # type: ignore[arg-type]

    async def connect(self: Self) -> XiaomiCloudClient:
        """The client, created or restored from the stored session once, with a session to use."""
        if self._needs_user is not None:
            # Only the user can resolve it (reauth); asking Xiaomi again would only repeat the refusal.
            self._record("failed", "needs_user", {"needs_user": self._needs_user.reason})
            raise self._needs_user
        if self.client is None:
            if self._session_config is None:
                _LOGGER.debug("Creating a new cloud client...")
                client = XiaomiCloudClient(self._session_creator, server=self._config.server)
                # A refused login leaves only a pending session, but to_config reads the active one.
                await client.create_session()
                self.client = client
                self._record("ok", "new")
            else:
                _LOGGER.debug("Restoring the cloud client from the stored session...")
                self.client = await XiaomiCloudClient.from_config(
                    self._session_config, self._session_creator
                )
                if self._config.server is not None:
                    # The region repair changes the entry only; commands go to the session's region.
                    self.client.server = self._config.server
                self._record("ok", "restored")

        await self._ensure_session()
        return self.client

    async def call(self: Self, call: Callable[[XiaomiCloudClient], Awaitable[_T]]) -> _T:
        """Runs `call` with a working session; one Xiaomi rejects is recovered and the call made once more."""
        try:
            client = await self.connect()
            try:
                result = await call(client)
            except SessionExpiredException as err:
                result = await self._call_again(call, client, err)
        except CloudRefusedException as err:
            self._record("failed", "cloud_refused", {"http_status": err.status, "where": err.where, "after": err.after})
            raise
        if self._refused_status is not None:
            self._refused_status = None
            self._record("ok", "refusal_cleared")
            await self._save_session()
        return result

    async def _call_again(
        self: Self,
        call: Callable[[XiaomiCloudClient], Awaitable[_T]],
        client: XiaomiCloudClient,
        err: SessionExpiredException,
    ) -> _T:
        """Recovers the session `call` was rejected or refused with and makes the call once more."""
        if isinstance(err, SessionRefusedException):
            if self._refused_status is not None:
                # A renewed or fresh session was refused already: another login would only be refused too.
                raise CloudRefusedException(err.status, after="earlier_login") from err
            self._record("degraded", "session_refused", {"http_status": err.status})
            _LOGGER.info("Xiaomi Cloud refused the request (HTTP %d), renewing the session", err.status)
        else:
            # The serviceToken can stop working before its stored expiration.
            _LOGGER.info("Xiaomi Cloud rejected the session, renewing it")
        logged_in = await self.recover()
        try:
            return await call(client)
        except SessionRefusedException as again:
            if logged_in:
                raise await self._refused(again) from again
            if not self._has_credentials():
                # Signed in by QR code: only the user can log in again (reauth).
                self._record("failed", "session_refused", {"http_status": again.status, "after": "renewal"})
                raise
        # The renewed session is refused too: a fresh login is the one thing left that may help.
        _LOGGER.info("Xiaomi Cloud refused the renewed session too, logging in again")
        await self._login_with_password()
        try:
            return await call(client)
        except SessionRefusedException as last:
            raise await self._refused(last) from last

    async def _refused(self: Self, err: SessionRefusedException) -> CloudRefusedException:
        """Xiaomi refused a fresh session: no further login until a request works again (stored)."""
        _LOGGER.warning("Xiaomi Cloud refused the request (HTTP %d) right after logging in again; not logging "
                        "in again until a request works, see Settings → Repairs", err.status)
        self._refused_status = err.status
        await self._save_session()
        return CloudRefusedException(err.status, after="password_login")

    def _has_credentials(self: Self) -> bool:
        return self._config.username is not None and self._config.password is not None

    @property
    def _connected(self: Self) -> XiaomiCloudClient:
        """The client `connect` created; everything below runs after it."""
        assert self.client is not None
        return self.client

    async def _ensure_session(self: Self) -> None:
        """Makes sure there is a session to use, renewing it ahead of its expiration when possible.

        Like the Mi Home app, a session that is about to expire keeps being used when renewal is not
        possible right now; only Xiaomi rejecting it (SessionExpiredException) forces a new login.
        """
        if not self._connected.has_service_token():
            await self.recover()
            return
        if (not self._connected.is_session_expiring() or not self._renewal_allowed()
                or self._pass_token_refused()):
            return
        try:
            if not await self._renew_session():
                self._record("degraded", "renewal_refused")
        except (FailedConnectionException, CloudRefusedException) as e:
            # The current session keeps being used; the update asks Xiaomi with it.
            self._record("degraded", "proactive_renewal_failed", {"error_type": type(e).__name__})
            _LOGGER.debug("Could not renew the Xiaomi Cloud session now, keeping the current one: %s", e)

    async def recover(self: Self) -> bool:
        """Gets a working session: passToken renewal first, password login only when that is refused.

        Returns whether it logged in with the password (a fresh session) rather than renewing.
        """
        # Checked first: while waiting after a failed password login, the passToken was refused already.
        self._raise_if_password_login_throttled()
        if self._connected.has_pass_token() and not self._pass_token_refused():
            pass_token = self._connected.current_pass_token()
            if await self._renew_session():
                return False
            self._refused_pass_token = pass_token
            self._record("degraded", "renewal_refused")
        await self._login_with_password()
        return True

    def _pass_token_refused(self: Self) -> bool:
        return (self._refused_pass_token is not None
                and self._connected.current_pass_token() == self._refused_pass_token)

    def password_login_retry_after(self: Self) -> float | None:
        """Seconds remaining before another password login, or None when it may proceed."""
        if self._last_failed_password_login is None:
            return None
        wait = self._last_failed_password_login + PASSWORD_LOGIN_RETRY_INTERVAL.total_seconds() - time.monotonic()
        return wait if wait > 0 else None

    def _raise_if_password_login_throttled(self: Self) -> None:
        if (wait := self.password_login_retry_after()) is not None:
            self._record("failed", "password_login_throttled")
            raise RetryLaterException(wait, self._last_login_failure_reason)

    def _renewal_allowed(self: Self) -> bool:
        return (self._last_renewal_attempt is None
                or time.monotonic() - self._last_renewal_attempt >= RENEWAL_RETRY_INTERVAL.total_seconds())

    async def _renew_session(self: Self) -> bool:
        self._last_renewal_attempt = time.monotonic()
        if not await self._connected.renew_session():
            return False
        self._record("ok", "renewed")
        await self._save_session()
        return True

    async def _login_with_password(self: Self) -> None:
        if self._config.username is None or self._config.password is None:
            self._record("failed", "no_credentials")
            raise FailedLoginException()
        self._raise_if_password_login_throttled()
        _LOGGER.info("Logging in to Xiaomi Cloud with the stored credentials")
        try:
            await self._connected.login_with_credentials(
                self._config.username, self._config.password, send_verification_code=False
            )
        except Exception as err:
            self._last_failed_password_login = time.monotonic()
            reason = _login_failure_reason(err)
            self._last_login_failure_reason = reason
            self._record("failed", reason, {"error_type": type(err).__name__})
            if reason in NEEDS_USER_REASONS:
                self._needs_user = UserActionRequiredException(
                    reason, err.url if isinstance(err, TwoFactorAuthRequiredException) else None
                )
                await self._save_session()
            raise
        self._last_failed_password_login = None
        self._last_login_failure_reason = None
        if not self._connected.has_service_token():
            _LOGGER.error("Not authenticated!")
            self._record("failed", "session_expired")
            raise FailedLoginException()
        _LOGGER.debug("Logged in.")
        self._record("ok", "password_login_ok")
        await self._save_session()

    async def _save_session(self: Self) -> None:
        if self._on_session_changed is None:
            return
        try:
            config = self._connected.to_config()
            if self._needs_user is not None:
                config.needs_user = self._needs_user.reason
                config.verification_url = self._needs_user.verification_url
                if config.service_token is None and config.pass_token is None:
                    # Reauth reads credentials from the entry. A refusal alone needs no copy.
                    config.username = None
                    config.password = None
            config.refused_status = self._refused_status
            await self._on_session_changed(config)
        except Exception as e:
            self._record("degraded", "session_save_failed", {"error_type": type(e).__name__})
            _LOGGER.warning("Failed to store the Xiaomi Cloud session: %s", type(e).__name__)


def _login_failure_reason(err: Exception) -> str:
    if isinstance(err, CaptchaRequiredException):
        return "captcha_required"
    if isinstance(err, TwoFactorAuthRequiredException):
        return "verification_required"
    if isinstance(err, InvalidCredentialsException):
        return "invalid_credentials"
    if isinstance(err, FailedConnectionException):
        return "cloud_unavailable"
    if isinstance(err, CloudRefusedException):
        return "cloud_refused"
    return "failed_login"
