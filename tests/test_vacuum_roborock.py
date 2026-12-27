"""Roborock: the map name comes from the vacuum over the LAN (`get_map_v1`) before the cloud download,
or through the Xiaomi cloud (`/v2/home/rpc/<did>`) when Home Assistant can't reach it there (upstream #601).

A vacuum that does not answer costs python-miio's whole timeout and its own retries on every call
(5 s per try, up to four tries). The fake LAN vacuum answers at once, so a retry loop above it looked
free in the suite while on a real installation ten tries plus backoff held Home Assistant's start-up
for minutes (#75). These tests count the calls instead of the time:
an update asks once, and the update policy retries a failed download.
"""

from __future__ import annotations

from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from miio.exceptions import DeviceException
from vacuum_map_parser_base.config.color import ColorsPalette
from vacuum_map_parser_base.config.image_config import ImageConfig
from vacuum_map_parser_base.config.size import Sizes

from custom_components.better_xiaomi_cloud_map_extractor.connector.utils.exceptions import (
    InvalidDeviceTokenException,
    SessionExpiredException,
)
from custom_components.better_xiaomi_cloud_map_extractor.connector.vacuums.base.model import VacuumConfig
from custom_components.better_xiaomi_cloud_map_extractor.connector.vacuums.vacuum_roborock import (
    RoborockCloudVacuum,
)

from custom_components.better_xiaomi_cloud_map_extractor.connector.health import HealthRecorder

from .fake_miio import ROBOROCK_MAP_NAME, FakeLanVacuum, lan_vacuum
from .entries import make_device

MODEL = "rockrobo.vacuum.v1"


def _vacuum(health: HealthRecorder | None = None, *, cloud: FakeLanVacuum | None = None) -> RoborockCloudVacuum:
    """`cloud`: the vacuum the cloud forwards `/v2/home/rpc` to; without it, the cloud is never asked."""
    client = MagicMock()
    client.call_device_rpc = AsyncMock(side_effect=AssertionError("the cloud was asked"))
    if cloud is not None:
        async def rpc(device_id: str, method: str, params: Any, server: str | None = None) -> Any:
            assert (device_id, server) == ("123456789", "de")
            return cloud.cloud_rpc({"method": method, "params": params})

        client.call_device_rpc = AsyncMock(side_effect=rpc)
    return RoborockCloudVacuum(
        VacuumConfig(
            client=client,
            device_info=make_device(model=MODEL),
            server="de",
            device_id="123456789",
            host="192.168.1.50",
            token="0123456789abcdef0123456789abcdef",
            model=MODEL,
            palette=ColorsPalette(),
            drawables=[],
            image_config=ImageConfig(),
            sizes=Sizes(),
            texts=[],
            health=health,
        )
    )


class _MapNotReadyYet(FakeLanVacuum):
    """Answers `get_map_v1` with "retry" (the map is still being uploaded) a few times first."""

    not_ready: int = 2

    def _answer(self, command, parameters):
        if command == "get_map_v1" and self.not_ready:
            self.not_ready -= 1
            return ["retry"]
        return super()._answer(command, parameters)


def _map_name_calls(lan: FakeLanVacuum) -> int:
    return sum(call.command == "get_map_v1" for call in lan.calls)


async def test_vacuum_not_answering_is_asked_for_the_map_name_once(
    caplog: pytest.LogCaptureFixture
) -> None:
    lan = FakeLanVacuum(model=MODEL, reachable=False, online=False)  # the cloud can't reach it either
    health = HealthRecorder()
    vacuum = _vacuum(health, cloud=lan)

    with lan_vacuum(lan):
        name = await vacuum.get_map_name()

    # python-miio's error names the vacuum's address; users paste this warning into public issues
    assert "The vacuum did not give the map name over the local network" in caplog.text
    assert "192.168.1.50" not in caplog.text

    assert name is None  # no answer, not the vacuum saying "not uploaded" (#135)
    assert len(lan.calls) == 1  # python-miio's model lookup, which already got no answer
    assert lan.cloud_calls == [{"method": "get_map_v1", "params": []}]  # and the cloud once
    assert vacuum.lan_reachable is False
    assert vacuum.map_blocked_off_lan
    map_name = health.as_dict()["stages"]["map_name"]
    assert (map_name["status"], map_name["reason"]) == ("failed", "lan_unreachable")
    assert map_name["detail"] == {"api_code": -2, "error_type": "DeviceException"}


# --- off the local network: through the cloud (upstream #601) -------------------------------------


async def test_map_name_comes_through_the_cloud_off_the_lan() -> None:
    """A Roborock on another network (VLAN, guest network, changed IP address) had no map at all: its map
    name was asked only on the LAN. The cloud forwards the same `get_map_v1` to the vacuum."""
    lan = FakeLanVacuum(model=MODEL, reachable=False)
    health = HealthRecorder()
    vacuum = _vacuum(health, cloud=lan)

    with lan_vacuum(lan):
        name = await vacuum.get_map_name()

    assert name == ROBOROCK_MAP_NAME
    assert lan.cloud_calls == [{"method": "get_map_v1", "params": []}]
    assert vacuum.lan_reachable is False, "the LAN repair still tells the user"
    assert not vacuum.map_blocked_off_lan
    map_name = health.as_dict()["stages"]["map_name"]
    assert (map_name["status"], map_name["detail"]) == ("ok", {"source": "cloud"})


async def test_vacuum_answering_on_the_lan_never_asks_the_cloud() -> None:
    lan = FakeLanVacuum(model=MODEL)
    vacuum = _vacuum()  # the cloud raises if asked

    with lan_vacuum(lan):
        await vacuum.should_update_map()
        assert await vacuum.get_map_name() == ROBOROCK_MAP_NAME

    assert vacuum.lan_reachable is True


async def test_state_comes_through_the_cloud_off_the_lan() -> None:
    """Off the LAN the state said "not moving" and the map waited: a clean was never followed."""
    lan = FakeLanVacuum(model=MODEL, reachable=False, roborock_state=5, roborock_map_status=7)
    health = HealthRecorder()
    vacuum = _vacuum(health, cloud=lan)

    with lan_vacuum(lan):
        assert await vacuum.should_update_map() is True
        lan_calls = len(lan.calls)
        assert await vacuum.get_map_name() == ROBOROCK_MAP_NAME

    assert len(lan.calls) == lan_calls, "a LAN that did not answer this update is not asked again"
    assert [c["method"] for c in lan.cloud_calls] == ["get_status", "get_map_v1"]
    assert await vacuum.map_signal() == 7, "switching maps while docked is still noticed"
    assert vacuum.lan_reachable is False and not vacuum.map_blocked_off_lan
    run_state = health.as_dict()["stages"]["run_state"]
    assert (run_state["status"], run_state["detail"]) == (
        "ok", {"source": "cloud", "moving": True, "status_code": 5, "lan_reachable": False}
    )


async def test_docked_through_the_cloud_stops_following_after_the_last_updates() -> None:
    lan = FakeLanVacuum(model=MODEL, reachable=False, roborock_state=8)
    vacuum = _vacuum(cloud=lan)

    with lan_vacuum(lan):
        moving = [await vacuum.should_update_map() for _ in range(5)]

    assert moving == [True, True, True, False, False]  # OFF_UPDATES draw the way back to the dock


async def test_map_waits_when_neither_the_lan_nor_the_cloud_reaches_the_vacuum() -> None:
    """Without an answer the map waits as before; the LAN repair says what to do."""
    lan = FakeLanVacuum(model=MODEL, reachable=False, online=False)
    health = HealthRecorder()
    vacuum = _vacuum(health, cloud=lan)

    with lan_vacuum(lan):
        assert await vacuum.should_update_map() is False

    assert vacuum.map_blocked_off_lan
    assert vacuum.lan_explains_map_failure
    assert await vacuum.map_signal() is None
    run_state = health.as_dict()["stages"]["run_state"]
    assert (run_state["status"], run_state["detail"]["source"]) == ("failed", "cloud")


async def test_cloud_session_failure_for_the_state_is_left_to_the_map_download() -> None:
    """A session Xiaomi rejects is not the LAN's to explain: the state is unknown, so the update downloads
    the map, and that download (in the connector's session handling) renews the session. A map that
    waited for the LAN instead never reached the renewal."""
    lan = FakeLanVacuum(model=MODEL, reachable=False)
    health = HealthRecorder()
    vacuum = _vacuum(health, cloud=lan)
    vacuum._client.call_device_rpc = AsyncMock(side_effect=SessionExpiredException())

    with lan_vacuum(lan):
        assert await vacuum.should_update_map() is None

    assert not vacuum.map_blocked_off_lan
    run_state = health.as_dict()["stages"]["run_state"]
    assert (run_state["status"], run_state["detail"]["source"]) == ("failed", "cloud")


async def test_map_name_missing_after_the_cloud_gave_the_state_is_a_map_failure() -> None:
    """The cloud answered for the vacuum this update, so a map name it then does not give is a failed
    download the connector counts and backs off, not one the LAN explains (which repeats at every update)."""
    lan = FakeLanVacuum(model=MODEL, reachable=False, roborock_state=5)
    vacuum = _vacuum(cloud=lan)

    vacuum._client.call_device_rpc = _partial_cloud(lan)
    with lan_vacuum(lan):
        assert await vacuum.should_update_map() is True
        assert await vacuum.get_map_name() is None

    assert not vacuum.map_blocked_off_lan
    assert not vacuum.lan_explains_map_failure


def _partial_cloud(lan: FakeLanVacuum) -> AsyncMock:
    """The cloud forwards `get_status`, but `get_map_v1` gets no answer through it."""

    async def partial(device_id: str, method: str, params: list, server: str) -> dict:
        if method == "get_map_v1":
            return {"code": -2, "message": "device offline"}
        return lan.cloud_rpc({"method": method, "params": params})

    return AsyncMock(side_effect=partial)


async def test_lan_is_asked_for_the_map_name_when_the_cloud_has_none() -> None:
    """The LAN missed this update's status read and the cloud then gives no name: the LAN, which may
    answer again, is asked as before the cloud took over, so a pending map refresh is not lost."""
    lan = FakeLanVacuum(model=MODEL, reachable=False)
    vacuum = _vacuum(cloud=lan)
    vacuum._client.call_device_rpc = _partial_cloud(lan)

    with lan_vacuum(lan):
        await vacuum.should_update_map()
        lan.reachable = True
        assert await vacuum.get_map_name() == ROBOROCK_MAP_NAME


async def test_cloud_answer_of_an_earlier_update_does_not_explain_this_one() -> None:
    """A forced update skips the status read: an earlier update's cloud answer must not make a failure
    to reach the vacuum now look like a map failure."""
    lan = FakeLanVacuum(model=MODEL, reachable=False)
    vacuum = _vacuum(cloud=lan)

    with lan_vacuum(lan):
        await vacuum.should_update_map()
        assert not vacuum.lan_explains_map_failure
        vacuum.begin_update()
        lan.online = False
        assert await vacuum.get_map_name() is None

    assert vacuum.lan_explains_map_failure


async def test_cloud_session_failure_for_the_map_name_is_raised() -> None:
    """The connector renews the session (or reports the outage) and downloads again, as for the URL call."""
    lan = FakeLanVacuum(model=MODEL, reachable=False)
    vacuum = _vacuum(cloud=lan)
    vacuum._client.call_device_rpc = AsyncMock(side_effect=SessionExpiredException())

    with lan_vacuum(lan), pytest.raises(SessionExpiredException):
        await vacuum.get_map_name()


async def test_refused_token_is_not_handed_to_the_cloud() -> None:
    """A vacuum that refuses the token answered on the LAN: the token is the fix, not the cloud."""
    lan = FakeLanVacuum(model=MODEL, token_refused=True)
    vacuum = _vacuum()  # the cloud raises if asked

    with lan_vacuum(lan), pytest.raises(InvalidDeviceTokenException):
        await vacuum.should_update_map()
    with lan_vacuum(lan), pytest.raises(InvalidDeviceTokenException):
        await vacuum.get_map_name()


async def test_map_name_is_one_request_per_call() -> None:
    """"retry" (the map is still being uploaded) used to be asked again up to ten times with backoff
    inside `get_map_name`, about 1.5 minutes while the update held its lock. Each call is one request;
    `get_map` asks again for a few seconds when a map is needed
    (`test_cleaning_roborock_that_answers_retry_shows_its_live_map`)."""
    lan = _MapNotReadyYet(model=MODEL)
    vacuum = _vacuum()

    with lan_vacuum(lan):
        names = [await vacuum.get_map_name() for _ in range(3)]

    assert names == ["retry", "retry", ROBOROCK_MAP_NAME]
    assert _map_name_calls(lan) == 3
    assert vacuum.lan_reachable is True


async def test_refused_token_is_reported_instead_of_retried() -> None:
    lan = FakeLanVacuum(model=MODEL)

    def refuse(command, parameters=None):
        lan.calls.append(MagicMock(command=command))
        raise DeviceException("Got checksum error which indicates use of an invalid token. Please check your token!")

    with patch.object(lan, "send", refuse), lan_vacuum(lan), pytest.raises(InvalidDeviceTokenException):
        await _vacuum().get_map_name()

    assert len(lan.calls) == 1


async def test_status_refused_for_the_token_says_so_instead_of_unreachable() -> None:
    """A wrong token is not "on another network": the update reports the token, and the record says why."""
    health = HealthRecorder()
    vacuum = _vacuum(health)

    with lan_vacuum(FakeLanVacuum(model=MODEL, token_refused=True)), pytest.raises(InvalidDeviceTokenException):
        await vacuum.should_update_map()

    run_state = health.as_dict()["stages"]["run_state"]
    assert (run_state["status"], run_state["reason"]) == ("failed", "invalid_token")
    assert run_state["detail"] == {"source": "lan", "moving": False, "status_code": None, "lan_reachable": False}


async def test_map_name_refused_for_the_token_is_recorded() -> None:
    health = HealthRecorder()

    with lan_vacuum(FakeLanVacuum(model=MODEL, token_refused=True)), pytest.raises(InvalidDeviceTokenException):
        await _vacuum(health).get_map_name()

    map_name = health.as_dict()["stages"]["map_name"]
    assert (map_name["status"], map_name["reason"]) == ("failed", "invalid_token")
