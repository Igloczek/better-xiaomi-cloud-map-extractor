"""Floor that belongs to no room in the Roidmi map format, drawn by the real vacuum-map-parser-roidmi.

The parser draws grid value 255 in the Unknown colour, black by default, which it also uses for
values it does not recognise (#223). Maps are invented: no raw map of a real vacuum is available.
"""

from __future__ import annotations

import gzip
import json
import struct
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from PIL import Image
from vacuum_map_parser_base.config.color import Color, ColorsPalette, SupportedColor
from vacuum_map_parser_base.config.drawable import Drawable
from vacuum_map_parser_base.config.image_config import ImageConfig, TrimConfig
from vacuum_map_parser_base.config.size import Sizes
from vacuum_map_parser_base.map_data import MapData
from vacuum_map_parser_roidmi.map_data_parser import RoidmiMapDataParser

from custom_components.better_xiaomi_cloud_map_extractor.connector.vacuums.base.model import VacuumConfig
from custom_components.better_xiaomi_cloud_map_extractor.connector.vacuums.vacuum_roidmi import RoidmiCloudVacuum
from custom_components.better_xiaomi_cloud_map_extractor.defaults import default_colors

from .entries import make_device

OUT, WALL, FLOOR, UNRECOGNISED = 127, 0, 255, 99
# As drawn, top row first; the format stores the bottom row first. Nothing in it is symmetric.
GRID = [
    [OUT, OUT, OUT, OUT, OUT, OUT, OUT, OUT],
    [OUT, WALL, WALL, WALL, WALL, WALL, WALL, OUT],
    [OUT, WALL, 1, 1, FLOOR, 2, WALL, OUT],
    [OUT, WALL, 1, FLOOR, FLOOR, 2, WALL, OUT],
    [OUT, WALL, 1, FLOOR, FLOOR, UNRECOGNISED, WALL, OUT],
    [OUT, WALL, WALL, WALL, WALL, WALL, WALL, OUT],
    [OUT, OUT, OUT, OUT, OUT, OUT, OUT, OUT],
]
ROOMS = [{"id": 1, "name": "Kitchen", "pos": [150, 200]}, {"id": 2, "name": "Hall", "pos": [250, 200]}]
SCAN = (223, 223, 223, 255)
BLACK = (0, 0, 0, 255)
S9 = "viomi.vacuum.v18"


def _raw_map(grid: list[list[int]] = GRID, rooms: list[dict[str, Any]] = ROOMS, **extra: Any) -> bytes:
    cells = bytes(cell for row in reversed(grid) for cell in row)
    info = {
        "width": len(grid[0]), "height": len(grid), "resolution": 0.05, "x_min": 0.0, "y_min": 0.0,
        "autoArea": rooms, **extra,
    }
    header = struct.pack("<I", len(cells)) + bytes(12)
    return gzip.compress(header + cells + json.dumps(info, separators=(",", ":")).encode())


def _stored_palette(**changed: Color) -> ColorsPalette:
    """The palette of an entry with default options, as setup builds it, with some colours changed."""
    stored = {SupportedColor(key): tuple(value) for key, value in default_colors().items()}
    return ColorsPalette(stored | {SupportedColor(key): color for key, color in changed.items()})


async def _draw(
    raw_map: bytes,
    palette: ColorsPalette | None = None,
    image_config: ImageConfig | None = None,
    drawables: list[Drawable] | None = None,
    model: str = S9,
    upstream: bool = False,
) -> MapData:
    config = VacuumConfig(
        client=MagicMock(),
        device_info=make_device(model=model),
        server="de",
        device_id="123456789",
        host="192.0.2.10",
        token="0123456789abcdef0123456789abcdef",
        model=model,
        palette=palette or _stored_palette(),
        drawables=drawables or [],
        image_config=image_config or ImageConfig(),
        sizes=Sizes(),
        texts=[],
    )
    if upstream:
        parser = RoidmiMapDataParser(config.palette, config.sizes, config.drawables, config.image_config, config.texts)
        return parser.parse(parser.unpack_map(raw_map))
    vacuum = RoidmiCloudVacuum(config)
    with (
        patch.object(RoidmiCloudVacuum, "get_map_name", AsyncMock(return_value="0")),
        patch.object(RoidmiCloudVacuum, "get_raw_map_data", AsyncMock(return_value=raw_map)),
    ):
        return (await vacuum.get_map()).map_data


def _picture(map_data: MapData) -> Image.Image:
    assert map_data.image is not None
    return map_data.image.data


def _cells(map_data: MapData, value: int, grid: list[list[int]] = GRID) -> set[Any]:
    """The colours a grid value is drawn in, on an unscaled, untrimmed and unrotated map."""
    picture = _picture(map_data)
    assert picture.size == (len(grid[0]), len(grid))
    return {picture.getpixel((x, y)) for y, row in enumerate(grid) for x, cell in enumerate(row) if cell == value}


async def test_floor_in_no_room_is_not_black_with_default_colours() -> None:
    assert _cells(await _draw(_raw_map()), FLOOR) == {SCAN}


@pytest.mark.parametrize(
    "palette",
    [ColorsPalette(), ColorsPalette({SupportedColor.UNKNOWN: (0, 0, 0)}), _stored_palette(color_unknown=BLACK)],
    ids=["not stored", "stored without alpha", "stored with alpha"],
)
async def test_opaque_black_unknown_colour_leaves_the_floor_to_scan(palette: ColorsPalette) -> None:
    assert {color[:3] for color in _cells(await _draw(_raw_map(), palette), FLOOR)} == {SCAN[:3]}


@pytest.mark.parametrize("unknown", [(10, 200, 30, 255), (10, 200, 30, 90), (0, 0, 0, 0), (0, 0, 0, 128)], ids=str)
async def test_changed_unknown_colour_still_colours_the_floor(unknown: Color) -> None:
    palette = _stored_palette(color_unknown=unknown, color_scan=(1, 2, 3, 255))

    assert _cells(await _draw(_raw_map(), palette), FLOOR) == {unknown}


async def test_changed_scan_colour_is_used_with_its_transparency() -> None:
    palette = _stored_palette(color_scan=(200, 100, 50, 77))

    assert _cells(await _draw(_raw_map(), palette), FLOOR) == {(200, 100, 50, 77)}


async def test_value_the_parser_does_not_recognise_stays_unknown(caplog: pytest.LogCaptureFixture) -> None:
    map_data = await _draw(_raw_map())

    assert _cells(map_data, UNRECOGNISED) == {BLACK}
    assert "unknown pixel_types: {99}" in caplog.text


@pytest.mark.parametrize("rotate", [0, 90, 180, 270])
@pytest.mark.parametrize("scale", [0.5, 1, 1.7, 4])
@pytest.mark.parametrize("trim", [TrimConfig(), TrimConfig(left=13, right=0, top=0, bottom=15)], ids=["whole", "trimmed"])
async def test_only_the_floor_changes_at_any_trim_scale_and_rotation(
    trim: TrimConfig, scale: float, rotate: int
) -> None:
    raw_map = _raw_map(robotPos=[125, 125], robotPhi=0)
    # A colour nothing else has finds the floor in the parser's own picture.
    marker = (1, 254, 3, 255)
    image_config = ImageConfig(scale, rotate, trim)
    # Without the unrecognised value, only the floor has the Unknown colour.
    plain = _raw_map([[1 if cell == UNRECOGNISED else cell for cell in row] for row in GRID], robotPos=[125, 125])

    ours = await _draw(plain, image_config=image_config)
    theirs = await _draw(plain, _stored_palette(color_unknown=marker), image_config, upstream=True)

    expected = _picture(theirs).copy()
    recoloured = 0
    for x in range(expected.width):
        for y in range(expected.height):
            if expected.getpixel((x, y)) == marker:
                expected.putpixel((x, y), SCAN)
                recoloured += 1
    assert recoloured > 0
    assert _picture(ours).size == expected.size
    assert _picture(ours).tobytes() == expected.tobytes()

    ours = await _draw(raw_map, image_config=image_config)
    theirs = await _draw(raw_map, image_config=image_config, upstream=True)
    assert ours.rooms == theirs.rooms
    assert ours.vacuum_room == theirs.vacuum_room
    assert ours.vacuum_room_name == theirs.vacuum_room_name
    assert ours.calibration() == theirs.calibration()


async def test_map_elements_are_drawn_over_the_floor() -> None:
    raw_map = _raw_map(
        [[OUT] * 30, *[[OUT, *[FLOOR] * 28, OUT] for _ in range(28)], [OUT] * 30], [],
        posArray=json.dumps([[200, 200], [1200, 200], [1200, 1200]]),
        robotPos=[1200, 1200], robotPhi=0, chargeHandlePos=[300, 1000], chargeHandlePhi=0,
    )
    drawables = [Drawable.PATH, Drawable.CHARGER, Drawable.VACUUM_POSITION]
    image_config = ImageConfig(scale=4)
    marker = (1, 254, 3, 255)

    ours = _picture(await _draw(raw_map, image_config=image_config, drawables=drawables))
    theirs = _picture(await _draw(
        raw_map, _stored_palette(color_unknown=marker), image_config, drawables, upstream=True
    ))
    bare = _picture(await _draw(raw_map, image_config=image_config))

    overlay = [
        (x, y) for x in range(theirs.width) for y in range(theirs.height)
        if theirs.getpixel((x, y)) != marker and bare.getpixel((x, y)) == SCAN
    ]
    assert overlay
    opaque = {ColorsPalette.COLORS[SupportedColor.PATH], ColorsPalette.COLORS[SupportedColor.ROBO]}
    for color in opaque:
        drawn = [point for point in overlay if theirs.getpixel(point) == (*color, 255)]
        assert drawn
        assert {ours.getpixel(point) for point in drawn} == {(*color, 255)}


async def test_map_without_rooms_shows_its_floor() -> None:
    grid = [[OUT, OUT, OUT, OUT], [OUT, FLOOR, FLOOR, OUT], [OUT, OUT, OUT, OUT]]

    map_data = await _draw(_raw_map(grid, []))

    assert _cells(map_data, FLOOR, grid) == {SCAN}
    assert map_data.rooms == {}


async def test_nothing_left_after_trimming_is_the_parsers_empty_map() -> None:
    raw_map = _raw_map(rooms=[])
    image_config = ImageConfig(trim=TrimConfig(left=50, right=50))

    ours = await _draw(raw_map, image_config=image_config)
    theirs = await _draw(raw_map, image_config=image_config, upstream=True)

    assert _picture(ours).tobytes() == _picture(theirs).tobytes()


async def test_every_model_in_the_format_is_drawn_the_same() -> None:
    s9 = await _draw(_raw_map())
    roidmi = await _draw(_raw_map(), model="roidmi.vacuum.v60")

    assert _picture(roidmi).tobytes() == _picture(s9).tobytes()
