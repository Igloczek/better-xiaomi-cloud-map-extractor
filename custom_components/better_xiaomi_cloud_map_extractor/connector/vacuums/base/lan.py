"""python-miio on the local network, for the vendors that ask the vacuum itself (Roborock, Ijai, Xiaomi).

python-miio blocks on UDP round trips and raises one `DeviceException` for every failure, the vacuum's
address in its message. `call_lan` runs the call off the event loop and turns a failure into the
integration's own exception: past the vendor classes nothing knows python-miio.
"""

import asyncio
import logging
from collections.abc import Callable
from typing import Any

from miio.exceptions import DeviceError, DeviceException, PayloadDecodeException

from ...utils.exceptions import (
    InvalidDeviceTokenException,
    VacuumRefusedCommandException,
    VacuumUnreachableException,
)

_LOGGER = logging.getLogger(__name__)

# Status reads that still download the map after the vacuum stops, so its last moves and its way back
# to the dock are drawn.
OFF_UPDATES = 3
# Either way the vacuum did not give an answer the integration can use.
LAN_FAILURES = (InvalidDeviceTokenException, VacuumUnreachableException)


def lan_failure_reason(err: InvalidDeviceTokenException | VacuumUnreachableException) -> str:
    """The health record's reason for one of `LAN_FAILURES`."""
    if isinstance(err, InvalidDeviceTokenException):
        return "invalid_token"
    return "command_refused" if isinstance(err, VacuumRefusedCommandException) else "lan_unreachable"


def is_token_refusal(err: DeviceException) -> bool:
    """python-miio's checksum error: the vacuum answered, but not to the configured token."""
    return "token" in repr(err)


async def call_lan[T](func: Callable[..., T], *args: Any) -> T:
    """`func(*args)`, a blocking python-miio call, on a worker thread.

    Raises InvalidDeviceTokenException when the vacuum refuses the token (it changed after a reset or
    re-pairing), VacuumRefusedCommandException when it answers with an error (or something unreadable),
    and VacuumUnreachableException when it does not answer. python-miio raises no `DeviceError` for the
    errors it retries ("user ack timeout": the Wi-Fi module answers, the vacuum behind it does not), so
    those stay no answer. None keeps python-miio's error, which names the vacuum's address, so a logged
    traceback cannot print it.
    """
    try:
        return await asyncio.to_thread(func, *args)
    except DeviceException as err:
        if is_token_refusal(err):
            raise InvalidDeviceTokenException(type(err).__name__) from None
        if isinstance(err, (DeviceError, PayloadDecodeException)):
            raise VacuumRefusedCommandException(type(err).__name__) from None
        raise VacuumUnreachableException(type(err).__name__) from None
    except OSError as err:
        raise VacuumUnreachableException(type(err).__name__) from None


class IdleDebounce:
    """Whether the map follows the vacuum, from its status reads: moving, or idle for at most OFF_UPDATES."""

    def __init__(self) -> None:
        self._idle_reads = 0

    def read(self, *, idle: bool) -> bool:
        if not idle:
            self._idle_reads = 0
            return True
        self._idle_reads += 1
        _LOGGER.debug("Vacuum is not moving. Off counter: %d", self._idle_reads)
        return self._idle_reads <= OFF_UPDATES
