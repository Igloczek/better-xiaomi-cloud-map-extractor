"""The one gateway to python-miio for the vendors that ask the vacuum on the local network.

Roborock, Ijai and Xiaomi each copied the token-refusal check, the idle debounce, the thread hop and
the `lan_reachable` bookkeeping, and reported a refused token in two different shapes, so the
coordinator, the repairs and the connector each had to recognise python-miio's error again.
"""

from __future__ import annotations

import ast
import asyncio
from pathlib import Path

import pytest
from miio.exceptions import DeviceError, DeviceException, PayloadDecodeException

from custom_components.better_xiaomi_cloud_map_extractor.connector.utils.exceptions import (
    InvalidDeviceTokenException,
    VacuumRefusedCommandException,
    VacuumUnreachableException,
)
from custom_components.better_xiaomi_cloud_map_extractor.connector.vacuums.base.lan import (
    OFF_UPDATES,
    IdleDebounce,
    call_lan,
)

from .fake_miio import TOKEN_REFUSED

PACKAGE = Path(__file__).parent.parent / "custom_components" / "better_xiaomi_cloud_map_extractor"

# What reads an update's outcome: it knows the integration's exceptions, never python-miio's.
OUTCOME_READERS = ["coordinator.py", "issues.py", "connector/__init__.py", "connector/utils/exceptions.py"]


def _imports_miio(path: Path) -> list[int]:
    lines = []
    for node in ast.walk(ast.parse(path.read_text())):
        if isinstance(node, ast.Import) and any(a.name.split(".")[0] == "miio" for a in node.names):
            lines.append(node.lineno)
        if isinstance(node, ast.ImportFrom) and node.level == 0 and (node.module or "").split(".")[0] == "miio":
            lines.append(node.lineno)
    return lines


@pytest.mark.parametrize("module", OUTCOME_READERS)
def test_outcome_readers_do_not_know_python_miio(module: str) -> None:
    assert _imports_miio(PACKAGE / module) == []


async def test_call_lan_runs_off_the_event_loop() -> None:
    def blocking() -> bool:
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            return True
        return False

    assert await call_lan(blocking) is True


@pytest.mark.parametrize(
    ("raised", "expected", "error_type"),
    [
        (DeviceException(TOKEN_REFUSED), InvalidDeviceTokenException, "DeviceException"),
        (DeviceException("Unable to discover the device 192.168.1.50"), VacuumUnreachableException, "DeviceException"),
        (DeviceException("Unable to recover failed command"), VacuumUnreachableException, "DeviceException"),
        (DeviceError({"code": -32601, "message": "Method not found."}), VacuumRefusedCommandException, "DeviceError"),
        (PayloadDecodeException("not JSON"), VacuumRefusedCommandException, "PayloadDecodeException"),
        (OSError("Network is unreachable"), VacuumUnreachableException, "OSError"),
    ],
    ids=["token refused", "no answer", "retried error", "error answer", "unreadable answer", "socket error"],
)
async def test_call_lan_raises_the_integrations_exception(
    raised: Exception, expected: type[Exception], error_type: str
) -> None:
    def fail() -> None:
        raise raised

    with pytest.raises(expected) as caught:
        await call_lan(fail)

    assert type(caught.value) is expected
    assert caught.value.error_type == error_type
    assert caught.value.__cause__ is None and caught.value.__suppress_context__


def test_idle_debounce_follows_the_vacuum_for_a_few_reads_after_it_stops() -> None:
    debounce = IdleDebounce()

    reads = [debounce.read(idle=idle) for idle in [False] + [True] * (OFF_UPDATES + 2) + [False, True]]

    assert reads == [True] + [True] * OFF_UPDATES + [False, False] + [True, True]


@pytest.mark.parametrize("vendor", ["ROBOROCK", "IJAI", "XIAOMI"])
def test_lan_vendors_go_through_the_helper(vendor: str) -> None:
    """A vendor that imports python-miio's exception would be catching it itself again."""
    source = (PACKAGE / "connector" / "vacuums" / f"vacuum_{vendor.lower()}.py").read_text()
    assert "DeviceException" not in source
    assert "asyncio.to_thread(self._" not in source
