"""Viomi map decoding with the real vacuum-map-parser-viomi.

Upstream #746: the Xiaomi cloud serves some Viomi maps (viomi.vacuum.v18, S9) gzip-compressed,
which the parser fed to zlib ("incorrect header check"). Newer firmware also uploads a grid and
JSON layout the parser cannot read, which `viomi_grid_map.py` reads. Maps are synthetic, built by tests/viomi_map.py.
"""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from vacuum_map_parser_base.config.color import ColorsPalette, SupportedColor
from vacuum_map_parser_base.config.image_config import ImageConfig
from vacuum_map_parser_base.config.size import Sizes

from custom_components.better_xiaomi_cloud_map_extractor.connector.health import HealthRecorder
from custom_components.better_xiaomi_cloud_map_extractor.connector.utils.exceptions import FailedMapParseException
from custom_components.better_xiaomi_cloud_map_extractor.connector.vacuums.base.model import VacuumConfig
from custom_components.better_xiaomi_cloud_map_extractor.connector.vacuums.vacuum_viomi import ViomiCloudVacuum

from .entries import make_device
from .viomi_map import GRID, as_gzip, as_zlib, grid_json_map, sectioned_map

MODEL = "viomi.vacuum.v18"


def viomi() -> ViomiCloudVacuum:
    vacuum = ViomiCloudVacuum(
        VacuumConfig(
            client=MagicMock(),
            device_info=make_device(model=MODEL),
            server="de",
            device_id="123456789",
            host="192.0.2.10",
            token="0123456789abcdef0123456789abcdef",
            model=MODEL,
            palette=ColorsPalette(),
            drawables=[],
            image_config=ImageConfig(),
            sizes=Sizes(),
            texts=[],
        )
    )
    vacuum._health = HealthRecorder()
    return vacuum


async def _get_map(vacuum: ViomiCloudVacuum, raw_map: bytes):
    with (
        patch.object(ViomiCloudVacuum, "get_map_name", AsyncMock(return_value="0")),
        patch.object(ViomiCloudVacuum, "get_raw_map_data", AsyncMock(return_value=raw_map)),
    ):
        return await vacuum.get_map()


def _rgba(color: tuple) -> tuple:
    return color if len(color) == 4 else (*color, 255)


def _stage(vacuum: ViomiCloudVacuum) -> dict:
    assert vacuum._health is not None
    return vacuum._health.as_dict()["stages"]["map_parse"]


@pytest.mark.parametrize(
    ("compress", "compression"), [(as_zlib, "zlib"), (as_gzip, "gzip")], ids=["zlib", "gzip"]
)
async def test_map_in_zlib_or_gzip_is_read(compress, compression: str) -> None:
    vacuum = viomi()

    download = await _get_map(vacuum, compress(sectioned_map()))

    assert download.map_data.image is not None
    assert download.map_data.image.dimensions.width == 4
    assert list(download.map_data.rooms) == [10]
    assert download.map_data.charger is not None
    stage = _stage(vacuum)
    assert (stage["status"], stage["reason"]) == ("ok", "ok")
    assert stage["detail"]["compression"] == compression


@pytest.mark.parametrize("compress", [as_zlib, as_gzip], ids=["zlib", "gzip"])
async def test_newer_grid_and_json_layout_is_read(compress) -> None:
    vacuum = viomi()

    map_data = (await _get_map(vacuum, compress(grid_json_map()))).map_data

    assert map_data.image is not None
    assert (map_data.image.dimensions.width, map_data.image.dimensions.height) == (4, 3)
    assert {number: room.name for number, room in map_data.rooms.items()} == {1: "Dining room", 2: "Office"}
    room = map_data.rooms[2]
    assert (room.x0, room.y0, room.x1, room.y1) == pytest.approx((0.0, 0.0, 0.05, 0.1))
    assert (room.pos_x, room.pos_y) == pytest.approx((0.025, 0.025))
    assert (map_data.charger.x, map_data.charger.y, map_data.charger.a) == pytest.approx((-0.05, 0.0, 90.01), abs=0.01)
    assert (map_data.vacuum_position.x, map_data.vacuum_position.a) == pytest.approx((0.025, -180.02), abs=0.01)
    assert map_data.vacuum_room == 2
    assert map_data.vacuum_room_name == "Office"
    assert [area.as_list() for area in map_data.no_go_areas] == [pytest.approx([0, 0, 0.05, 0, 0.05, 0.05, 0, 0.05])]
    assert [area.as_list() for area in map_data.no_mopping_areas] == [
        pytest.approx([-0.05, 0, 0, 0, 0, 0.05, -0.05, 0.05])
    ]
    assert _stage(vacuum)["status"] == "ok"


async def test_grid_image_has_the_bottom_row_at_the_bottom() -> None:
    vacuum = viomi()

    map_data = (await _get_map(vacuum, as_zlib(grid_json_map()))).map_data

    image = map_data.image.data.convert("RGBA")
    colors = ColorsPalette()
    assert image.getpixel((2, 1)) == _rgba(colors.get_room_color(2))
    assert image.getpixel((1, 0)) == _rgba(colors.get_color(SupportedColor.SCAN))
    assert image.getpixel((1, 2)) == _rgba(colors.get_color(SupportedColor.MAP_WALL_V2))


async def test_grid_map_calibration_is_in_metres() -> None:
    vacuum = viomi()

    map_data = (await _get_map(vacuum, as_zlib(grid_json_map()))).map_data

    calibration = map_data.calibration()
    assert calibration is not None
    origin, x_axis, _ = calibration
    assert origin["vacuum"] == {"x": 0, "y": 0}
    assert x_axis["map"]["x"] - origin["map"]["x"] == pytest.approx(10 / 0.05)


@pytest.mark.parametrize(
    "decoded_map",
    [
        grid_json_map(grid=GRID[:-1]),  # the grid does not fill width x height
        grid_json_map(meta={"width": 4}),
        grid_json_map()[:-5],  # cut off JSON
    ],
    ids=["grid_size_mismatch", "missing_keys", "truncated_json"],
)
async def test_broken_grid_map_is_a_parse_failure_naming_its_layout(decoded_map: bytes) -> None:
    vacuum = viomi()

    with pytest.raises(FailedMapParseException):
        await _get_map(vacuum, as_zlib(decoded_map))

    stage = _stage(vacuum)
    assert (stage["status"], stage["reason"]) == ("failed", "parse_failed")
    assert stage["detail"]["layout"] == "grid_json"


async def test_map_that_does_not_inflate_names_its_compression() -> None:
    vacuum = viomi()

    with pytest.raises(FailedMapParseException):
        await _get_map(vacuum, as_gzip(sectioned_map())[:30])

    stage = _stage(vacuum)
    assert (stage["status"], stage["reason"]) == ("failed", "unpack_failed")
    assert stage["detail"]["compression"] == "gzip"


@pytest.mark.parametrize(
    "decoded_map", [sectioned_map()[:-4], sectioned_map()[:8]], ids=["truncated", "shorter_than_a_header"]
)
async def test_sectioned_map_the_parser_cannot_read_stays_a_parse_failure(decoded_map: bytes) -> None:
    vacuum = viomi()

    with pytest.raises(FailedMapParseException):
        await _get_map(vacuum, as_zlib(decoded_map))

    stage = _stage(vacuum)
    assert (stage["status"], stage["reason"]) == ("failed", "parse_failed")
    assert stage["detail"]["layout"] == "sectioned"
