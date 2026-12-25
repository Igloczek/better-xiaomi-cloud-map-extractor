"""The vacuum on the local network, behind python-miio's UDP protocol.

python-miio talks to the vacuum with blocking UDP round trips (`MiIOProtocol.send`, 2 s timeout and
retries). The fake replaces exactly that call, so the real `MiotDevice`, `RoborockVacuum` and
`DreameVacuum` code runs above it, and it blocks the calling thread with `time.sleep` like a real
round trip does. Home Assistant's blocking-call detection (enabled in every test) raises on
`time.sleep` inside the event loop, so a python-miio call made on the event loop fails the update
the way it shows up as "Detected blocking call" on a real installation.
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from typing import Any
from unittest.mock import patch

from miio.exceptions import DeviceError, DeviceException
from miio.miioprotocol import MiIOProtocol

from .const import VACUUM_DEVICE

# What a real Roborock answers to `get_map_v1` (upstream #697): the object name in the Xiaomi cloud,
# which carries the device id, so every log and report scan sees it.
ROBOROCK_MAP_NAME = f"robomap%2F{VACUUM_DEVICE['device_id']}%2F4"
ROBOROCK_NEXT_MAP_NAME = f"robomap%2F{VACUUM_DEVICE['device_id']}%2F5"

# What python-miio raises when the vacuum's answer does not decrypt with the configured token.
TOKEN_REFUSED = "Got checksum error which indicates use of an invalid token. Please check your token!"

# Long enough to block, short enough to keep the suite fast.
ROUND_TRIP = 0.001


def _on_event_loop() -> bool:
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return False
    return True


@dataclass
class LanCall:
    command: str
    parameters: Any
    on_event_loop: bool


@dataclass
class FakeLanVacuum:
    model: str
    # MIoT properties by (siid, piid); a missing one answers code -4003 like the real vacuums.
    # miIO properties (`get_prop`, Viomi) by name, e.g. "run_state".
    properties: dict[tuple[int, int] | str, Any] = field(default_factory=dict)
    # Roborock `get_status` state: 8 is "Charging" (docked), 5 is "Cleaning".
    roborock_state: int = 8
    # Roborock `get_status` `map_status`: the current map flag is `map_status >> 2` (3 is map 0, 7 map 1).
    roborock_map_status: int = 3
    roborock_map_name: str = ROBOROCK_MAP_NAME
    # A Roborock's map upload as #135 showed it, when set: an ask starts an upload when none is current
    # and gets "retry" until the upload ends `roborock_upload_seconds` later; asks then get the map name.
    # While the vacuum moves its map keeps changing, so an upload older than
    # `roborock_upload_current_seconds` is stale: the next ask starts a new upload and gets "retry" again.
    # A prompt re-ask gets the name; one after a long pause while cleaning gets "retry" again, forever.
    # None: `get_map_v1` answers `roborock_map_name`.
    roborock_upload_seconds: float | None = None
    roborock_upload_current_seconds: float = 20.0
    roborock_upload_started: float | None = None
    reachable: bool = True
    # A vacuum whose token changed (reset, re-paired): python-miio cannot decrypt its answer.
    token_refused: bool = False
    # Commands this firmware does not know: it answers them with an error, which python-miio raises.
    unknown_commands: frozenset[str] = frozenset()
    # What python-miio raises for a read that asks for one of these MIoT properties; other reads work.
    failing_properties: dict[tuple[int, int], DeviceException] = field(default_factory=dict)
    # Whether the vacuum is connected to the Xiaomi cloud, which forwards `/v2/home/rpc` to it.
    online: bool = True
    calls: list[LanCall] = field(default_factory=list)
    cloud_calls: list[dict[str, Any]] = field(default_factory=list)

    def send(self, command: str, parameters: Any = None) -> Any:
        self.calls.append(LanCall(command, parameters, _on_event_loop()))
        time.sleep(ROUND_TRIP)  # the UDP round trip blocks the calling thread
        if not self.reachable:
            raise DeviceException("Unable to discover the device 192.168.1.50")
        if self.token_refused:
            raise DeviceException(TOKEN_REFUSED)
        if command in self.unknown_commands:
            raise DeviceError({"code": -32601, "message": "Method not found."})
        if command == "get_properties":
            for asked in parameters:
                if (error := self.failing_properties.get((asked["siid"], asked["piid"]))) is not None:
                    raise error
        if command == "miIO.info":  # python-miio asks once for the model it was not given
            return {"model": self.model, "fw_ver": "3.5.8_0000", "hw_ver": "Linux", "mac": "AA:BB:CC:DD:EE:FF",
                    "token": "0" * 32, "ap": {"ssid": "home", "rssi": -50}, "netif": {"localIp": "192.168.1.50"}}
        return self._answer(command, parameters)

    def cloud_rpc(self, request: dict[str, Any]) -> dict[str, Any]:
        """The Xiaomi cloud's `/v2/home/rpc/<did>`: the miIO command is forwarded to the vacuum over its
        own cloud connection, so it works whether or not Home Assistant reaches it on the LAN."""
        self.cloud_calls.append(request)
        if not self.online:
            return {"code": -2, "message": "device offline"}  # modelled, not captured
        return {"code": 0, "message": "ok", "result": self._answer(request["method"], request["params"])}

    def _answer(self, command: str, parameters: Any) -> Any:
        if command == "get_properties":
            return [self._property(p["siid"], p["piid"]) for p in parameters]
        if command == "get_prop":  # miIO properties by name; the vacuum answers values in order
            return [self.properties.get(name) for name in parameters]
        if command == "action":
            return {"code": 0}
        if command == "get_status":
            return [{"state": self.roborock_state, "map_status": self.roborock_map_status}]
        if command == "get_map_v1":
            return [self._roborock_map_name()]
        raise AssertionError(f"Unexpected miIO command {command}")

    def _roborock_map_name(self) -> str:
        if self.roborock_upload_seconds is None:
            return self.roborock_map_name
        now = time.monotonic()
        started = self.roborock_upload_started
        age = None if started is None else now - started
        stale = self.roborock_state != 8 and (
            age is not None and age >= self.roborock_upload_seconds + self.roborock_upload_current_seconds
        )
        if age is None or stale:
            self.roborock_upload_started = now
            return "retry"
        return "retry" if age < self.roborock_upload_seconds else self.roborock_map_name

    def _property(self, siid: int, piid: int) -> dict[str, Any]:
        answer: dict[str, Any] = {"did": f"{siid}-{piid}", "siid": siid, "piid": piid}
        if (siid, piid) not in self.properties:
            return {**answer, "code": -4003}
        return {**answer, "code": 0, "value": self.properties[(siid, piid)]}

    @property
    def calls_on_event_loop(self) -> list[str]:
        return [call.command for call in self.calls if call.on_event_loop]


@contextmanager
def lan_vacuum(vacuum: FakeLanVacuum) -> Iterator[FakeLanVacuum]:
    def send(_protocol, command, parameters=None, retry_count=3, *, extra_parameters=None):
        return vacuum.send(command, parameters)

    with patch.object(MiIOProtocol, "send", send):
        yield vacuum
