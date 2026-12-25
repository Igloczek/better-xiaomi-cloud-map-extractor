import re
from abc import ABC
from dataclasses import dataclass, field

# A URL's query string: aiohttp quotes the whole request URL in its errors ("Connection timeout to
# host https://...?signature=...&ssecurity=..."), and the encrypted API and STS calls carry the
# session's secrets there.
_URL_QUERY = re.compile(r"(\b[a-z][a-z0-9+.-]*://[^\s?#'\"<>]*)\?[^\s'\"<>]*", re.IGNORECASE)
# The Xiaomi device id in the path of a cloud RPC call (`/v2/home/rpc/<did>`).
_RPC_DEVICE_ID = re.compile(r"(/rpc/)[^/\s?#'\"<>]+", re.IGNORECASE)
DEVICE_ID_PLACEHOLDER = "<device id>"


def redact_urls(text: str) -> str:
    """`text` with every URL's query string and RPC device id removed; the host and path stay for debugging."""
    without_queries = _URL_QUERY.sub(r"\1?<redacted>", text)  # first: the placeholder ends a URL match
    return _RPC_DEVICE_ID.sub(rf"\1{DEVICE_ID_PLACEHOLDER}", without_queries)


def redact_device_id(text: str, device_id: str | int | None) -> str:
    """`text` without the Xiaomi device id, e.g. Roborock's map name `robomap%2F<did>%2F4`."""
    if device_id is None or not str(device_id):
        return text
    return text.replace(str(device_id), DEVICE_ID_PLACEHOLDER)


class XiaomiCloudMapExtractorException(Exception, ABC):
    """Every exception of the integration shows the same redacted text in `repr()` as in `str()`.

    Its arguments can be a request URL with `ssecurity` and a signature, or python-miio's error naming
    the vacuum's address; a `%r` log line or a debugger must not print them. Dataclass subclasses
    pass `repr=False` so the generated `__repr__` does not replace this one.
    """

    def __repr__(self) -> str:
        return f"{type(self).__name__}({str(self)!r})"


@dataclass(repr=False)
class FailedConnectionException(XiaomiCloudMapExtractorException):
    """Xiaomi could not be reached (timeout, DNS, connection reset). Never a reason to log in again."""
    base_exception: Exception

    def __post_init__(self) -> None:
        # Raised inside `except`: a logged traceback would print the original error, URL and all.
        self.__suppress_context__ = True

    def __str__(self) -> str:
        reason = redact_urls(str(self.base_exception))
        return f"Could not connect to Xiaomi Cloud: {type(self.base_exception).__name__} {reason}".strip()


class UnexpectedResponseError(Exception):
    """Xiaomi answered with something other than its API's JSON: a 5xx, an HTML error page, an undecodable body."""

    def __init__(self, status: int) -> None:
        super().__init__(status)
        self.status = status

    def __str__(self) -> str:
        return f"unexpected response (HTTP {self.status})"


class RetryLaterException(XiaomiCloudMapExtractorException):
    """A password login failed moments ago; trying again now would only make Xiaomi ask for a captcha."""

    def __init__(self, retry_after: float | None = None, cause: str | None = None) -> None:
        super().__init__()
        # Seconds until the login may be tried again; None when unknown.
        self.retry_after = retry_after
        # Why the last password login failed (`cloud_session._login_failure_reason`): "cloud_unavailable"
        # when Xiaomi Cloud did not answer, so the update keeps the last map instead of failing.
        self.cause = cause

    def __str__(self) -> str:
        return "Waiting before logging in to Xiaomi Cloud again"


class DeviceNotFoundException(XiaomiCloudMapExtractorException):
    pass


class InvalidCredentialsException(XiaomiCloudMapExtractorException):
    pass


class FailedLoginException(XiaomiCloudMapExtractorException):
    pass


@dataclass(repr=False)
class UserActionRequiredException(FailedLoginException):
    """An earlier background login ran into something only the user can resolve; Xiaomi is not asked again."""
    reason: str
    verification_url: str | None = field(default=None, repr=False)

    def __str__(self) -> str:
        return "Xiaomi Cloud needs the user to log in again"


class SessionExpiredException(FailedLoginException):
    """Xiaomi Cloud rejected the stored serviceToken; the session has to be renewed."""

    def __str__(self) -> str:
        return "Xiaomi Cloud session expired"


class SessionRefusedException(SessionExpiredException):
    """Xiaomi answered the encrypted API with a refusal that is no outage (a 4xx such as HTTP 426).

    Not "could not be reached": waiting would not help. The session is recovered once like a rejected
    one; when even a fresh session is refused, the update ends in CloudRefusedException.
    """

    def __init__(self, status: int) -> None:
        super().__init__(status)
        self.status = status

    def __str__(self) -> str:
        return f"Xiaomi Cloud refused the request (HTTP {self.status})"


class CloudRefusedException(XiaomiCloudMapExtractorException):
    """Xiaomi keeps refusing requests although it answers, also with a renewed or fresh session.

    Neither an outage (waiting does not help) nor a reason to log in again on every update: Repairs
    explains it (`cloud_refused`). `where` is the part of Xiaomi Cloud that refused: "api" (the Mi Home
    API) or "account" (the account server that logs in and renews sessions).
    """

    def __init__(self, status: int, where: str = "api", after: str | None = None) -> None:
        super().__init__(status, where)
        self.status = status
        self.where = where
        # What was tried before giving up, for diagnostics: "renewal", "password_login" or "earlier_login".
        self.after = after

    def __str__(self) -> str:
        return f"Xiaomi Cloud refused the request (HTTP {self.status})"


class InvalidDeviceTokenException(XiaomiCloudMapExtractorException):
    """The vacuum refused the configured token on the local network (it changes after a reset or re-pairing).

    Raised in place of python-miio's error, which names the vacuum's address; `error_type` is its kind.
    """

    def __init__(self, error_type: str | None = None) -> None:
        super().__init__()
        self.error_type = error_type


class MapFailedTokenRefusedException(InvalidDeviceTokenException):
    """The cloud stood in for a vacuum that refused the token, and that gave no map: a shown map stays."""


class VacuumUnreachableException(XiaomiCloudMapExtractorException):
    """The vacuum did not answer on the local network, and the cloud could not stand in for it.

    Raised in place of python-miio's error, which names the vacuum's address.
    """

    def __init__(self, error_type: str | None) -> None:
        super().__init__(error_type)
        self.error_type = error_type

    def __str__(self) -> str:
        return f"The vacuum did not answer on the local network ({self.error_type})"


class VacuumRefusedCommandException(VacuumUnreachableException):
    """The vacuum answered on the local network, with an error instead of what was asked for (a command it
    does not know). Handled like no answer where only the value matters; it is on the network, though."""

    def __str__(self) -> str:
        return f"The vacuum answered a local command with an error ({self.error_type})"


class FailedMapDownloadException(XiaomiCloudMapExtractorException):
    pass


class MapNameLookupFailedException(FailedMapDownloadException):
    """Nothing usable answered which map to download: neither a map name nor "not uploaded"."""


class MapNotUploadedException(FailedMapDownloadException):
    """The vacuum names no map to download (a Roborock's "retry"): it has not uploaded one to Xiaomi Cloud.

    `explicit`: the vacuum said so itself (a value in the vendor's `missing_map_names`), rather than
    giving no usable answer (none, empty, or not answering on the local network).
    `recorded`: the vendor already recorded why in the health record (off the LAN, no response).
    """

    def __init__(self, explicit: bool = False, recorded: bool = False) -> None:
        super().__init__()
        self.explicit = explicit
        self.recorded = recorded

    def __str__(self) -> str:
        return "The vacuum has not uploaded a map to Xiaomi Cloud"


class FailedMapParseException(XiaomiCloudMapExtractorException):
    pass


class MapSavingDisabledException(XiaomiCloudMapExtractorException):
    """The vacuum reports map saving off in the Xiaomi Home app, so the cloud has no usable map."""

    def __str__(self) -> str:
        return "Map saving is turned off on the vacuum. Turn on map saving in the Xiaomi Home app"


class InvalidTwoFactorCodeException(FailedLoginException):
    """Xiaomi did not accept the verification code (wrong, outdated, or the verification expired)."""

    def __str__(self) -> str:
        return "Xiaomi did not accept the verification code"


class VerificationIncompleteException(FailedLoginException):
    """Xiaomi accepted the verification code, but its redirects did not end in a session."""

    def __str__(self) -> str:
        return "Xiaomi accepted the verification code but did not complete the login"


@dataclass(repr=False)
class EncryptedMapUnsupportedException(XiaomiCloudMapExtractorException):
    """The cloud serves this model's map encrypted, and how to decrypt it for this model is not known."""

    model: str

    def __str__(self) -> str:
        return f"Xiaomi Cloud sends the map of {self.model} encrypted, and this integration cannot decrypt it yet"


@dataclass(repr=False)
class TwoFactorAuthRequiredException(XiaomiCloudMapExtractorException):
    url: str
    context: str = field(repr=False)
    # How Xiaomi sends the code (4 phone, 8 email) and whether it did: without a code, only the link helps.
    flag: int = 8
    code_sent: bool = True

    def __str__(self) -> str:
        return "Xiaomi requires additional identity verification"


@dataclass(repr=False)
class CaptchaRequiredException(XiaomiCloudMapExtractorException):
    url: str
    image_data: bytes = field(repr=False)

    def __str__(self) -> str:
        return "Xiaomi requires a captcha to log in"


class QrLoginTimeoutException(FailedLoginException):
    """The QR code expired before the login was approved in the Xiaomi Home app."""

    def __str__(self) -> str:
        return "The QR code was not scanned in time"
