"""Room names in the Roidmi map format with the real vacuum-map-parser-roidmi.

Issue 222: a Viomi S9 (viomi.vacuum.v18), read in this format, names a room "Living+room". The map is
synthetic: a 4x3 grid with one room, the vacuum standing in it. A real S9 sends `+` for a space, `%2B`
for a plus and percent-encoded UTF-8.
"""

from __future__ import annotations

import gzip
import json
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from PIL import ImageDraw
from vacuum_map_parser_base.config.color import ColorsPalette
from vacuum_map_parser_base.config.drawable import Drawable
from vacuum_map_parser_base.config.image_config import ImageConfig
from vacuum_map_parser_base.config.size import Sizes

from custom_components.better_xiaomi_cloud_map_extractor.connector.health import HealthRecorder
from custom_components.better_xiaomi_cloud_map_extractor.connector.utils.exceptions import FailedMapParseException
from custom_components.better_xiaomi_cloud_map_extractor.connector.vacuums.base.model import VacuumConfig
from custom_components.better_xiaomi_cloud_map_extractor.connector.vacuums.vacuum_roidmi import RoidmiCloudVacuum

from .entries import make_device

VIOMI_MODEL = "viomi.vacuum.v18"


def roidmi(model: str = VIOMI_MODEL) -> RoidmiCloudVacuum:
    vacuum = RoidmiCloudVacuum(
        VacuumConfig(
            client=MagicMock(),
            device_info=make_device(model=model),
            server="de",
            device_id="123456789",
            host="192.0.2.10",
            token="0123456789abcdef0123456789abcdef",
            model=model,
            palette=ColorsPalette(),
            drawables=[Drawable.ROOM_NAMES],
            image_config=ImageConfig(),
            sizes=Sizes(),
            texts=[],
        )
    )
    vacuum._health = HealthRecorder()
    return vacuum


def raw_map(name: object, rooms_key: str = "autoArea") -> bytes:
    grid = bytes([127, 127, 127, 127, 127, 1, 1, 127, 127, 127, 127, 127])
    meta = {
        "width": 4,
        "height": 3,
        "resolution": 0.05,
        "x_min": 0.0,
        "y_min": 0.0,
        "posX": 75,
        "posY": 75,
        rooms_key: [{"id": 1, "name": name, "pos": [100, 75]}],
    }
    return gzip.compress(bytes(16) + grid + json.dumps(meta).encode())


async def _read(vacuum: RoidmiCloudVacuum, raw: bytes):
    with (
        patch.object(RoidmiCloudVacuum, "get_map_name", AsyncMock(return_value="0")),
        patch.object(RoidmiCloudVacuum, "get_raw_map_data", AsyncMock(return_value=raw)),
        patch.object(ImageDraw.ImageDraw, "text", autospec=True) as draw_text,
    ):
        download = await vacuum.get_map()
    return download.map_data, [call.args[2] for call in draw_text.call_args_list]


@pytest.mark.parametrize("rooms_key", ["autoArea", "autoAreaValue"])
async def test_viomi_room_name_shows_spaces_everywhere(rooms_key: str) -> None:
    map_data, drawn = await _read(roidmi(), raw_map("Living+room", rooms_key))

    assert map_data.rooms[1].name == "Living room"
    assert map_data.vacuum_room_name == "Living room"
    assert drawn == ["Living room"]


@pytest.mark.parametrize(
    ("sent", "shown"),
    [("Caf%C3%A9+%2B+bar", "Café + bar"), ("100%", "100%"), ("Küche", "Küche")],
)
async def test_viomi_room_name_is_form_decoded(sent: str, shown: str) -> None:
    map_data, drawn = await _read(roidmi(), raw_map(sent))

    assert map_data.rooms[1].name == shown
    assert drawn == [shown]


async def test_roidmi_own_room_name_keeps_its_plus() -> None:
    map_data, drawn = await _read(roidmi("roidmi.vacuum.v60"), raw_map("Living+room"))

    assert map_data.rooms[1].name == "Living+room"
    assert map_data.vacuum_room_name == "Living+room"
    assert drawn == ["Living+room"]


async def test_viomi_room_without_a_text_name_is_still_read() -> None:
    map_data, drawn = await _read(roidmi(), raw_map(None))

    assert map_data.rooms[1].name is None
    assert drawn == []


async def test_viomi_map_the_parser_cannot_read_stays_a_parse_failure() -> None:
    vacuum = roidmi()

    with pytest.raises(FailedMapParseException):
        await _read(vacuum, gzip.compress(bytes(16) + b"not a map"))

    assert vacuum._health is not None
    stage = vacuum._health.as_dict()["stages"]["map_parse"]
    assert (stage["status"], stage["reason"]) == ("failed", "parse_failed")
