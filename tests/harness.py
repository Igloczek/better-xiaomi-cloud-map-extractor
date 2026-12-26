"""The Home Assistant test harness, whichever leg installed it.

Home Assistant publishes its own test plugin, `pytest-homeassistant`, versioned with each release
since 2026.11; the latest leg runs on it (requirements_test.txt). Older releases have none: the
minimum leg runs on `pytest-homeassistant-custom-component` (requirements_test_min.txt). Tests import
the harness from here so both legs run the same suite.
"""

from __future__ import annotations

try:
    from pytest_homeassistant.common import (
        MockConfigEntry,
        MockModule,
        async_capture_events,
        async_fire_time_changed,
        mock_integration,
        mock_platform,
        mock_restore_cache,
        mock_restore_cache_with_extra_data,
    )
    from pytest_homeassistant.components.diagnostics import get_diagnostics_for_config_entry
    from pytest_homeassistant.typing import ClientSessionGenerator
except ModuleNotFoundError:  # Home Assistant before 2026.11: the minimum leg
    from pytest_homeassistant_custom_component.common import (
        MockConfigEntry,
        MockModule,
        async_capture_events,
        async_fire_time_changed,
        mock_integration,
        mock_platform,
        mock_restore_cache,
        mock_restore_cache_with_extra_data,
    )
    from pytest_homeassistant_custom_component.components.diagnostics import get_diagnostics_for_config_entry
    from pytest_homeassistant_custom_component.typing import ClientSessionGenerator

__all__ = [
    "ClientSessionGenerator",
    "MockConfigEntry",
    "MockModule",
    "async_capture_events",
    "async_fire_time_changed",
    "get_diagnostics_for_config_entry",
    "mock_integration",
    "mock_platform",
    "mock_restore_cache",
    "mock_restore_cache_with_extra_data",
]
