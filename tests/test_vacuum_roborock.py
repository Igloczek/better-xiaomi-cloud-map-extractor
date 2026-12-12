"""Roborock: the map name comes from the vacuum over the LAN (`get_map_v1`) before the cloud download.

A vacuum that does not answer costs python-miio's whole timeout and its own retries on every call
(5 s per try, up to four tries). The fake LAN vacuum answers at once, so a retry loop above it looked
free in the suite while on a real installation ten tries plus backoff held Home Assistant's start-up
for minutes (#75). These tests count the calls instead of the time:
an update asks once, and the update policy retries a failed download.
"""

from __future__ import annotations

from unittest.mock import MagicMock, patch

import pytest
from miio.exceptions import DeviceException
from vacuum_map_parser_base.config.color import ColorsPalette
from vacuum_map_parser_base.config.image_config import ImageConfig
from vacuum_map_parser_base.config.size import Sizes

from custom_components.better_xiaomi_cloud_map_extractor.connector.utils.exceptions import (
    InvalidDeviceTokenException,
)
from custom_components.better_xiaomi_cloud_map_extractor.connector.vacuums.base.model import VacuumConfig
from custom_components.better_xiaomi_cloud_map_extractor.connector.vacuums.vacuum_roborock import (
    RoborockCloudVacuum,
)

from custom_components.better_xiaomi_cloud_map_extractor.connector.health import HealthRecorder

from .fake_miio import ROBOROCK_MAP_NAME, FakeLanVacuum, lan_vacuum
from .entries import make_device

MODEL = "rockrobo.vacuum.v1"


def _vacuum(health: HealthRecorder | None = None) -> RoborockCloudVacuum:
    return RoborockCloudVacuum(
        VacuumConfig(
            client=MagicMock(),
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
    lan = FakeLanVacuum(model=MODEL, reachable=False)
    vacuum = _vacuum()

    with lan_vacuum(lan):
        name = await vacuum.get_map_name()

    # python-miio's error names the vacuum's address; users paste this warning into public issues
    assert "The vacuum did not give the map name over the local network" in caplog.text
    assert "192.168.1.50" not in caplog.text

    assert name is None  # no answer, not the vacuum saying "not uploaded" (#135)
    assert len(lan.calls) == 1  # python-miio's model lookup, which already got no answer
    assert vacuum.lan_reachable is False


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
