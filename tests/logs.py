"""The integration's own log records, apart from what anything else logged during a test.

`pytest-homeassistant-custom-component` runs every test loop in asyncio debug mode, so a callback
slower than 0.1 s on a busy runner logs "Executing <Task ... coro=<test_...>> took 0.1 seconds" at
WARNING, with the test's name in it. A test that counts or matches records must only look at the
integration's own loggers, or that warning lands in its count at random.
"""

from __future__ import annotations

import logging

import pytest

from custom_components.better_xiaomi_cloud_map_extractor.const import DOMAIN

INTEGRATION_LOGGER = f"custom_components.{DOMAIN}"


def is_integration_record(record: logging.LogRecord) -> bool:
    return record.name == INTEGRATION_LOGGER or record.name.startswith(f"{INTEGRATION_LOGGER}.")


def integration_records(caplog: pytest.LogCaptureFixture, level: int = logging.NOTSET) -> list[logging.LogRecord]:
    """What the integration logged at `level` or above."""
    return [r for r in caplog.records if is_integration_record(r) and r.levelno >= level]


def integration_messages(caplog: pytest.LogCaptureFixture, level: int = logging.NOTSET) -> list[str]:
    return [r.getMessage() for r in integration_records(caplog, level)]


def is_slow_callback_warning(record: logging.LogRecord) -> bool:
    """asyncio's debug-mode note that a callback was slow: its repr of a task, not something we logged."""
    return record.name == "asyncio" and record.msg == "Executing %s took %.3f seconds"
