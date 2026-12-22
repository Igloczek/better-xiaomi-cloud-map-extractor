"""Jonr P20 (`xtl.vacuum.xm2216`, upstream #621) map download and parsing.

The maps are synthetic (`tests/xtl_map.py` documents the format). The marker positions follow
the frame Maedrawd's fork fitted to real captures and three owners confirmed against the app.
"""

from __future__ import annotations

import base64
import json
from unittest.mock import AsyncMock, MagicMock

import pytest
from vacuum_map_parser_base.config.color import ColorsPalette, SupportedColor
from vacuum_map_parser_base.config.image_config import ImageConfig, TrimConfig
from vacuum_map_parser_base.config.size import Sizes

from custom_components.better_xiaomi_cloud_map_extractor.connector.health import HealthRecorder
from custom_components.better_xiaomi_cloud_map_extractor.connector.xiaomi_cloud.client import ApiReply, FileDownload
from custom_components.better_xiaomi_cloud_map_extractor.connector.utils.exceptions import FailedMapParseException
from custom_components.better_xiaomi_cloud_map_extractor.connector.platforms import AVAILABLE_VACUUM_PLATFORMS
from custom_components.better_xiaomi_cloud_map_extractor.connector.vacuums.base.model import (
    VacuumApi,
    VacuumConfig,
)

from .entries import make_device
from .xtl_map import (
    CHARGER,
    FLOOR,
    HEIGHT,
    KITCHEN,
    LIVING,
    TRACE,
    UNEXPLORED,
    VACUUM,
    WALL,
    WIDTH,
    grid,
    lz4_block,
    to_pixel,
    trace_field,
    xtl_map,
)

MODEL = "xtl.vacuum.xm2216"
DEVICE_ID = "123456789"
API_URL = "https://de.api.io.mi.com/app"
MAP_URL = "https://example.invalid/map"


def make_vacuum(raw_map: bytes, image_config: ImageConfig | None = None):
    connector = MagicMock()
    connector.get_api_url = MagicMock(return_value=API_URL)
    connector.call_api = AsyncMock(return_value=ApiReply({"result": {"url": MAP_URL}}))
    connector.download_file = AsyncMock(return_value=FileDownload(raw_map))
    config = VacuumConfig(
        client=connector,
        device_info=make_device(model=MODEL, device_id=DEVICE_ID, user_id=2),
        server="de",
        device_id=DEVICE_ID,
        host="192.168.1.50",
        token="0123456789abcdef0123456789abcdef",
        model=MODEL,
        palette=ColorsPalette(),
        drawables=[],
        image_config=image_config or ImageConfig(),
        sizes=Sizes(),
        texts=[],
    )
    vacuum = AVAILABLE_VACUUM_PLATFORMS[VacuumApi.detect(MODEL)](config)
    vacuum._health = HealthRecorder()
    return vacuum, connector


async def get_map(vacuum) -> tuple:
    """The parsed map and the raw map one `get_map` returned."""
    download = await vacuum.get_map()
    return download.map_data, download.raw_map_data


def health_stage(vacuum, stage: str) -> dict:
    return vacuum._health.as_dict()["stages"][stage]


def _rgba(color) -> tuple:
    return tuple(color) + (255,) if len(color) == 3 else tuple(color)


def test_jonr_p20_has_its_own_map_format() -> None:
    assert VacuumApi.detect(MODEL) == "XTL"
    assert VacuumApi.XTL.label == "XTL (Jonr)"
    assert VacuumApi.XTL.manufacturer == "Jonr"
    # Every other format keeps the text it always had, in the selector and as the manufacturer.
    assert [(api.label, api.manufacturer) for api in VacuumApi if api is not VacuumApi.XTL] == [
        (api.title(), api.title()) for api in VacuumApi if api is not VacuumApi.XTL
    ]


def test_other_xtl_models_stay_unsupported() -> None:
    """Only the P20's format is known; another model shows "not supported" and offers diagnostics."""
    assert VacuumApi.detect("xtl.vacuum.xm2217") is VacuumApi.UNSUPPORTED


async def test_map_downloads_and_parses() -> None:
    raw = xtl_map()
    vacuum, connector = make_vacuum(raw)

    map_data, returned = await get_map(vacuum)

    assert returned == raw
    connector.download_file.assert_awaited_once_with(MAP_URL)
    assert vacuum.additional_data()["last_used_url"] == API_URL + "/v2/home/get_interim_file_url"
    assert map_data.map_name == "0"
    assert (map_data.image.dimensions.width, map_data.image.dimensions.height) == (WIDTH, HEIGHT)
    assert map_data.image.data.size == (WIDTH, HEIGHT)


async def test_cells_are_drawn_in_their_colors_with_row_0_at_the_bottom() -> None:
    palette = ColorsPalette()
    vacuum, _ = make_vacuum(xtl_map())
    map_data, _ = await get_map(vacuum)
    pixels = map_data.image.data.load()
    cells = grid()

    def at(column: int, row: int) -> tuple:
        return pixels[column, HEIGHT - 1 - row]

    assert cells[5][3] == FLOOR and at(3, 5) == _rgba(palette.get_color(SupportedColor.MAP_INSIDE))
    assert cells[0][3] == WALL and at(3, 0) == _rgba(palette.get_color(SupportedColor.MAP_WALL_V2))
    assert cells[28][3] == UNEXPLORED and at(3, 28) == _rgba(palette.get_color(SupportedColor.MAP_OUTSIDE))
    assert at(10, 10) == _rgba(palette.get_room_color(LIVING))
    assert at(30, 10) == _rgba(palette.get_room_color(KITCHEN)), "room ids above 8 are rooms too"


async def test_charger_and_vacuum_land_on_their_cells() -> None:
    vacuum, _ = make_vacuum(xtl_map())
    map_data, _ = await get_map(vacuum)
    dimensions = map_data.image.dimensions

    charger = map_data.charger.to_img(dimensions)
    position = map_data.vacuum_position.to_img(dimensions)

    assert (charger.x, charger.y) == to_pixel(CHARGER["x"], CHARGER["y"])
    assert (position.x, position.y) == to_pixel(VACUUM["x"], VACUUM["y"])
    # Headings are centi-degrees; the drawing library wants degrees.
    assert map_data.charger.a == 180
    assert map_data.vacuum_position.a == 90


@pytest.mark.parametrize("scale", [1, 2, 3])
async def test_markers_stay_on_the_map_at_any_scale(scale: int) -> None:
    vacuum, _ = make_vacuum(xtl_map(), ImageConfig(scale=scale))
    map_data, _ = await get_map(vacuum)

    assert map_data.image.data.size == (WIDTH * scale, HEIGHT * scale)
    charger = map_data.charger.to_img(map_data.image.dimensions)
    x, y = to_pixel(CHARGER["x"], CHARGER["y"])
    assert (charger.x, charger.y) == (x * scale, y * scale)


async def test_trim_crops_the_picture_like_the_markers() -> None:
    trim = TrimConfig(left=10, right=0, top=0, bottom=20)  # 4 columns, 6 rows
    vacuum, _ = make_vacuum(xtl_map(), ImageConfig(trim=trim))
    map_data, _ = await get_map(vacuum)

    assert map_data.image.data.size == (WIDTH - 4, HEIGHT - 6)
    charger = map_data.charger.to_img(map_data.image.dimensions)
    x, y = to_pixel(CHARGER["x"], CHARGER["y"])
    assert (charger.x, charger.y) == (x - 4, y)


async def test_path_comes_from_the_trace() -> None:
    vacuum, _ = make_vacuum(xtl_map())
    map_data, _ = await get_map(vacuum)

    assert [[(p.x, p.y) for p in segment] for segment in map_data.path.path] == [[(x, y) for x, y, _ in TRACE]]
    assert map_data.path.path[0][2].a == 45
    first = map_data.path.path[0][0].to_img(map_data.image.dimensions)
    assert (first.x, first.y) == to_pixel(TRACE[0][0], TRACE[0][1])


async def test_a_jump_in_the_trace_starts_a_new_segment() -> None:
    """A gap is not drawn as a straight line across the flat."""
    points = [(390, 480, 0), (391, 481, 0), (410, 495, 0), (411, 495, 0)]
    vacuum, _ = make_vacuum(xtl_map(trace=trace_field(points)))
    map_data, _ = await get_map(vacuum)

    assert [[(p.x, p.y) for p in segment] for segment in map_data.path.path] == [
        [(390, 480), (391, 481)], [(410, 495), (411, 495)]
    ]


@pytest.mark.parametrize("trace", ["", "not base64 at all", trace_field([])], ids=["empty", "garbage", "no-points"])
async def test_a_bad_trace_costs_the_path_not_the_map(trace: str) -> None:
    vacuum, _ = make_vacuum(xtl_map(trace=trace))
    map_data, _ = await get_map(vacuum)

    assert map_data.path is None
    assert map_data.charger is not None


async def test_a_position_off_the_map_is_logged_at_debug_only(caplog: pytest.LogCaptureFixture) -> None:
    """The vacuum can report a position outside the map window while it explores; that must not put a
    warning in the log at every update."""
    far = {"x": VACUUM["x"] + 500, "y": VACUUM["y"], "a": 0, "i": 0}
    vacuum, _ = make_vacuum(xtl_map(position=far))

    await get_map(vacuum)

    assert not [r for r in caplog.records if r.levelname not in ("DEBUG", "INFO")]


async def test_a_corrupt_map_fails_to_parse() -> None:
    outer = json.loads(xtl_map())
    vacuum, _ = make_vacuum(json.dumps({**outer, "fields": ["eyJ3aWR0aCI6IDF9"]}).encode())

    # A map the parser cannot read is a parse failure: the last map stays.
    with pytest.raises(FailedMapParseException):
        await get_map(vacuum)


def test_lz4_runs_longer_than_a_length_byte() -> None:
    """A long run of unexplored cells (a 800 x 800 canvas has many) needs extra length bytes."""
    from custom_components.better_xiaomi_cloud_map_extractor.connector.vacuums.map_parser_xtl import (
        lz4_decompress_block,
    )

    data = bytes([0] * 1000 + [1, 2, 3] * 10 + [5] * 300 + list(range(20)))
    assert lz4_decompress_block(lz4_block(data), len(data)) == data
    with pytest.raises(ValueError):
        lz4_decompress_block(lz4_block(data), len(data) + 1)


async def test_rooms_are_empty_until_their_names_are_read() -> None:
    """Rooms are coloured by their grid value (the `room_id` of `fields[3]`), but not listed yet:
    `rooms` is an empty dict, never made up from the colours."""
    vacuum, _ = make_vacuum(xtl_map())
    map_data, _ = await get_map(vacuum)

    assert not map_data.rooms
    stage = health_stage(vacuum, "map_parse")
    assert (stage["status"], stage["detail"]["rooms_count"]) == ("ok", 0)


async def test_what_the_map_left_out_is_in_diagnostics() -> None:
    vacuum, _ = make_vacuum(xtl_map())
    await get_map(vacuum)
    detail = health_stage(vacuum, "map_parse")["detail"]
    assert (detail["path_status"], detail["off_map"], detail["has_path"]) == ("ok", "", True)

    far = {"x": VACUUM["x"] + 500, "y": VACUUM["y"], "a": 0, "i": 0}
    vacuum, _ = make_vacuum(xtl_map(trace="not base64 at all", position=far))
    await get_map(vacuum)
    detail = health_stage(vacuum, "map_parse")["detail"]
    assert (detail["path_status"], detail["off_map"], detail["has_path"]) == ("decode_failed", "vacuum", False)

    vacuum, _ = make_vacuum(xtl_map(trace=""))
    await get_map(vacuum)
    assert health_stage(vacuum, "map_parse")["detail"]["path_status"] == "absent"


async def test_a_corrupt_map_records_why_it_failed() -> None:
    outer = json.loads(xtl_map())
    vacuum, _ = make_vacuum(json.dumps({**outer, "fields": ["eyJ3aWR0aCI6IDF9"]}).encode())

    with pytest.raises(FailedMapParseException):
        await get_map(vacuum)

    stage = health_stage(vacuum, "map_parse")
    assert (stage["status"], stage["reason"]) == ("failed", "parse_failed")


BAD_POSITIONS = [
    json.dumps({"x": 400, "y": 485, "a": ""}),
    json.dumps({"x": None, "y": 485}),
    json.dumps({"x": "400", "y": 485}),
    json.dumps({"x": True, "y": 485}),
    json.dumps({"x": 400, "y": 485, "a": [1]}),
    '{"x": NaN, "y": 485}',
    '{"x": 400, "y": Infinity}',
    json.dumps({"x": 10**400, "y": 485}),
    json.dumps({"x": 400, "y": 485, "a": -(10**400)}),
]
BAD_POSITION_IDS = [
    "text-heading", "null-x", "text-x", "bool-x", "list-heading", "nan-x", "infinite-y", "huge-x", "huge-heading",
]


@pytest.mark.parametrize(
    "live",
    ["", "not json", json.dumps({"x": 1}), json.dumps([1, 2]), *BAD_POSITIONS],
    ids=["empty", "garbage", "no-y", "not-a-dict", *BAD_POSITION_IDS],
)
async def test_an_unreadable_live_position_costs_only_the_vacuum_marker(live: str) -> None:
    outer = json.loads(xtl_map())
    outer["fields"][2] = live
    vacuum, _ = make_vacuum(json.dumps(outer).encode())

    map_data, _ = await get_map(vacuum)

    assert map_data.vacuum_position is None
    assert map_data.charger is not None
    detail = health_stage(vacuum, "map_parse")["detail"]
    assert (detail["has_vacuum_position"], detail["has_charger"], detail["off_map"]) == (False, True, "")


async def test_a_live_position_without_a_heading_keeps_the_vacuum_marker() -> None:
    outer = json.loads(xtl_map())
    live = json.loads(outer["fields"][2])
    del live["a"]
    outer["fields"][2] = json.dumps(live)
    vacuum, _ = make_vacuum(json.dumps(outer).encode())

    map_data, _ = await get_map(vacuum)

    assert map_data.vacuum_position is not None
    assert map_data.vacuum_position.a is None


@pytest.mark.parametrize("charger", BAD_POSITIONS, ids=BAD_POSITION_IDS)
async def test_an_unreadable_charger_costs_only_the_charger_marker(charger: str) -> None:
    outer = json.loads(xtl_map())
    meta = json.loads(base64.b64decode(outer["fields"][0]))
    meta["chargePos"] = charger
    outer["fields"][0] = base64.b64encode(json.dumps(meta).encode()).decode()
    vacuum, _ = make_vacuum(json.dumps(outer).encode())

    map_data, _ = await get_map(vacuum)

    assert map_data.charger is None
    assert map_data.vacuum_position is not None
    assert health_stage(vacuum, "map_parse")["detail"]["has_charger"] is False


async def test_a_trace_header_without_points_has_no_path() -> None:
    header = base64.b64encode(json.dumps({"traceId": 1, "totalCount": 0}).encode()).decode()
    vacuum, _ = make_vacuum(xtl_map(trace=header))

    map_data, _ = await get_map(vacuum)

    assert map_data.path is None
    assert health_stage(vacuum, "map_parse")["detail"]["path_status"] == "absent"


async def test_a_trace_of_lone_jumps_has_no_path() -> None:
    """Every point more than 5 cells from the last: no segment has two points to draw a line."""
    points = [(390, 480, 0), (400, 480, 0), (410, 480, 0)]
    vacuum, _ = make_vacuum(xtl_map(trace=trace_field(points)))

    map_data, _ = await get_map(vacuum)

    assert map_data.path is None
    assert health_stage(vacuum, "map_parse")["detail"]["path_status"] == "absent"


@pytest.mark.parametrize("rows", [HEIGHT - 1, HEIGHT + 1], ids=["short", "long"])
async def test_a_grid_of_the_wrong_size_fails_to_parse(rows: int) -> None:
    """Cells are not drawn into the wrong rows, and the picture's size is bounded by the download."""
    cells = (grid() * 2)[:rows]
    vacuum, _ = make_vacuum(xtl_map(cells=cells))

    with pytest.raises(FailedMapParseException):
        await get_map(vacuum)

    assert health_stage(vacuum, "map_parse")["reason"] == "parse_failed"


def test_lz4_rejects_a_match_before_the_start_or_past_the_size() -> None:
    from custom_components.better_xiaomi_cloud_map_extractor.connector.vacuums.map_parser_xtl import (
        lz4_decompress_block,
    )

    # 2 literals "AB", then a match 3 bytes back: before the first byte.
    with pytest.raises(ValueError, match="offset"):
        lz4_decompress_block(bytes([0x20]) + b"AB" + bytes([3, 0]), 6)
    # A run of 255-length bytes far past the declared size stops at the next sequence.
    run = bytes([0x1F]) + b"A" + bytes([1, 0]) + b"\xff" * 20 + b"\x00"
    with pytest.raises(ValueError):
        lz4_decompress_block(run * 3 + bytes([0x10]) + b"Z", 10)


def test_lz4_rejects_literals_cut_short() -> None:
    from custom_components.better_xiaomi_cloud_map_extractor.connector.vacuums.map_parser_xtl import (
        lz4_decompress_block,
    )

    # The token promises 2 literals; only 1 byte is left.
    with pytest.raises(ValueError, match="literal"):
        lz4_decompress_block(b"\x20\x02", 1)
    assert lz4_decompress_block(b"\x10\x02", 1) == b"\x02"


def test_lz4_rejects_a_match_longer_than_the_declared_size_before_copying_it() -> None:
    from custom_components.better_xiaomi_cloud_map_extractor.connector.vacuums.map_parser_xtl import (
        lz4_decompress_block,
    )

    # One match of about 16.7 million bytes, for a block declared as 10.
    with pytest.raises(ValueError, match="longer than its declared size"):
        lz4_decompress_block(b"\x1fA\x01\x00" + b"\xff" * 65536 + b"\x00", 10)
    # Literals past the declared size are refused the same way.
    with pytest.raises(ValueError, match="longer than its declared size"):
        lz4_decompress_block(b"\x50ABCDE", 3)


def test_lz4_refuses_a_declared_size_past_any_real_map_before_decoding() -> None:
    from custom_components.better_xiaomi_cloud_map_extractor.connector.vacuums.map_parser_xtl import (
        MAX_DECODED_BYTES,
        lz4_decompress_block,
    )

    data = b"A" * 300
    assert lz4_decompress_block(lz4_block(data), len(data)) == data
    for size in (MAX_DECODED_BYTES + 1, -1):
        with pytest.raises(ValueError, match="declared size"):
            lz4_decompress_block(lz4_block(data), size)


async def test_a_grid_declared_past_any_real_map_fails_to_parse() -> None:
    from custom_components.better_xiaomi_cloud_map_extractor.connector.vacuums.map_parser_xtl import MAX_DECODED_BYTES

    outer = json.loads(xtl_map())
    meta = json.loads(base64.b64decode(outer["fields"][0]))
    meta["lz4Len"] = MAX_DECODED_BYTES + 1
    outer["fields"][0] = base64.b64encode(json.dumps(meta).encode()).decode()
    vacuum, _ = make_vacuum(json.dumps(outer).encode())

    with pytest.raises(FailedMapParseException):
        await get_map(vacuum)

    assert health_stage(vacuum, "map_parse")["reason"] == "parse_failed"
