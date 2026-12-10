"""hacs.json, the README and CI's minimum leg name the same oldest Home Assistant.

HACS offers a release only to installations at or above hacs.json "homeassistant". CI runs the whole
suite on that version (requirements_test_min.txt) and on the latest pin (requirements_test.txt), so a
release never reaches an installation it fails on, and raising the minimum is a deliberate change.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

from awesomeversion import AwesomeVersion
from homeassistant.const import __version__ as HA_VERSION

ROOT = Path(__file__).parents[1]
MINIMUM = json.loads((ROOT / "hacs.json").read_text())["homeassistant"]
PIN = re.compile(r"^pytest-homeassistant-custom-component==\S+\s+#\s*homeassistant==(\S+)$", re.MULTILINE)


def test_minimum_leg_pins_the_declared_minimum() -> None:
    assert PIN.findall((ROOT / "requirements_test_min.txt").read_text()) == [MINIMUM]


def test_readme_states_the_minimum() -> None:
    major_minor = ".".join(MINIMUM.split(".")[:2])
    assert f"Home Assistant {major_minor} or newer" in (ROOT / "README.md").read_text()


def test_tested_home_assistant_is_not_below_the_minimum() -> None:
    assert AwesomeVersion(HA_VERSION) >= AwesomeVersion(MINIMUM)
