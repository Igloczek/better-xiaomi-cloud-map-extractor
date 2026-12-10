"""Stored data this version can't fully read still sets the entry up.

A session file from another fork or an older version, or options naming a colour, drawable or size
the installed map parser does not know, used to end setup in an error with no reason and no repair.
"""

from __future__ import annotations

import logging
from typing import Any
from unittest.mock import MagicMock

import pytest
from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant
from pytest_homeassistant_custom_component.common import MockConfigEntry
from vacuum_map_parser_base.config.drawable import Drawable
from vacuum_map_parser_base.config.size import Size

from custom_components.better_xiaomi_cloud_map_extractor.const import DOMAIN

from .const import ENTRY_DATA, MAC
from .original_entries import OPTIONS, SESSION

STORE_KEY = f"{DOMAIN}_{MAC}"


def _connector_class() -> MagicMock:
    """The connector class `map_connector` patched, to read what setup built it with."""
    import custom_components.better_xiaomi_cloud_map_extractor as integration

    return integration.XiaomiCloudMapExtractorConnector


async def _set_up(hass: HomeAssistant, options: dict[str, Any] = OPTIONS) -> MockConfigEntry:
    entry = MockConfigEntry(domain=DOMAIN, unique_id=MAC, title="Vacuum", data=ENTRY_DATA, options=options)
    entry.add_to_hass(hass)
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    return entry


def _session_without(field: str) -> dict[str, Any]:
    return {"connector_config": {k: v for k, v in SESSION["connector_config"].items() if k != field}}


@pytest.mark.parametrize(
    "stored",
    [_session_without("ssecurity"), _session_without("expiration"), {"connector_config": ["not", "a", "dict"]},
     {"connector_config": {**SESSION["connector_config"], "expiration": "not a date"}}],
    ids=["no-ssecurity", "no-expiration", "list", "bad-expiration"],
)
async def test_unreadable_stored_session_is_no_stored_session(
    hass: HomeAssistant, hass_storage: dict[str, Any], map_connector: MagicMock, stored: dict[str, Any],
    caplog: pytest.LogCaptureFixture,
) -> None:
    hass_storage[STORE_KEY] = {"version": 1, "key": STORE_KEY, "data": stored}

    entry = await _set_up(hass)

    assert entry.state is ConfigEntryState.LOADED
    assert _connector_class().call_args.args[2] is None  # logs in again instead of crashing
    events = map_connector.health.as_dict()["recent_events"]
    assert any(e["stage"] == "cloud_session" and e["reason"] == "stored_session_unreadable" for e in events)
    assert "stored Xiaomi Cloud session" in caplog.text


async def test_unknown_option_keys_are_skipped_with_one_warning(
    hass: HomeAssistant, map_connector: MagicMock, caplog: pytest.LogCaptureFixture
) -> None:
    options = {
        **OPTIONS,
        "colors": {**OPTIONS["colors"], "color_from_a_newer_parser": [1, 2, 3]},
        "drawables": [*OPTIONS["drawables"], "drawable_from_a_newer_parser"],
        "sizes": {**OPTIONS["sizes"], "size_from_a_newer_parser": 3},
    }
    caplog.set_level(logging.WARNING)

    entry = await _set_up(hass, options)

    assert entry.state is ConfigEntryState.LOADED
    config = _connector_class().call_args.args[1]
    assert config.drawables == [Drawable(d) for d in OPTIONS["drawables"]]
    assert config.sizes.get_size(Size.CHARGER_RADIUS) == OPTIONS["sizes"]["charger_radius"]
    warnings = [
        r.getMessage() for r in caplog.records
        if r.levelno == logging.WARNING and r.name.startswith("custom_components.")
    ]
    assert len(warnings) == 1, warnings
    for name in ("color_from_a_newer_parser", "drawable_from_a_newer_parser", "size_from_a_newer_parser"):
        assert name in warnings[0]
