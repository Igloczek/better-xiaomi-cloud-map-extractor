"""Xiaomi cloud connector: device discovery."""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock

from custom_components.better_xiaomi_cloud_map_extractor.connector.xiaomi_cloud.connector import (
    ApiReply,
    XiaomiCloudConnector,
)


async def test_device_row_without_a_model_or_name_does_not_break_the_list() -> None:
    """Xiaomi lists every device of the account, not only vacuums; one odd row must not end discovery."""
    connector = XiaomiCloudConnector(MagicMock())
    connector._api.call = AsyncMock(return_value=ApiReply({"result": {"device_info": [
        {"did": "1", "name": "Plug"},
        {"did": "2", "model": "viomi.vacuum.v8"},
        {"name": "No id"},
        {"did": "3", "name": "Vacuum", "model": "viomi.vacuum.v8"},
    ]}}))

    devices = await connector._devices._get_devices_from_home("de", 1, 2)

    assert [(d.device_id, d.name, d.model) for d in devices] == [
        ("1", "Plug", ""), ("2", "2", "viomi.vacuum.v8"), ("3", "Vacuum", "viomi.vacuum.v8"),
    ]
