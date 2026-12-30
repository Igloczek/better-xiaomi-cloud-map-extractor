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
from PIL import ImageChops, ImageDraw
from vacuum_map_parser_base.config.color import ColorsPalette
from vacuum_map_parser_base.config.drawable import Drawable
from vacuum_map_parser_base.config.image_config import ImageConfig
from vacuum_map_parser_base.config.size import Sizes
from vacuum_map_parser_base.image_generator import ImageGenerator
from vacuum_map_parser_base.map_data import MapData

from custom_components.better_xiaomi_cloud_map_extractor.connector.health import HealthRecorder
from custom_components.better_xiaomi_cloud_map_extractor.connector.platforms import AVAILABLE_VACUUM_PLATFORMS
from custom_components.better_xiaomi_cloud_map_extractor.connector.vacuums import room_labels
from custom_components.better_xiaomi_cloud_map_extractor.connector.utils.exceptions import FailedMapParseException
from custom_components.better_xiaomi_cloud_map_extractor.connector.vacuums.base.model import VacuumApi, VacuumConfig
from custom_components.better_xiaomi_cloud_map_extractor.connector.vacuums.vacuum_roidmi import RoidmiCloudVacuum

from .entries import make_device

VIOMI_MODEL = "viomi.vacuum.v18"


def _config(model: str) -> VacuumConfig:
    return VacuumConfig(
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
        health=HealthRecorder(),
    )


def roidmi(model: str = VIOMI_MODEL) -> RoidmiCloudVacuum:
    return RoidmiCloudVacuum(_config(model))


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


def _label_map(name: str, vacuum=None):
    parser = (vacuum or roidmi()).map_data_parser
    meta = {
        "width": 160,
        "height": 60,
        "resolution": 0.05,
        "x_min": 0.0,
        "y_min": 0.0,
        "posX": 4000,
        "posY": 1500,
        "autoArea": [{"id": 1, "name": name, "pos": [4000, 1500]}],
    }
    grid = bytes([1]) * (160 * 60 - 1) + bytes([127])
    return parser.parse(bytes(16) + grid + json.dumps(meta).encode())


def test_viomi_draws_both_accents_on_the_map() -> None:
    data = _label_map("Living+%C3%A9%C5%91")
    assert data.rooms[1].name == data.vacuum_room_name == "Living éő"
    assert data.image.data.size == (160, 60)
    for alternative in ("\uffffő", "é\uffff", "őé", "eő", "éo"):
        other = _label_map("Living+" + alternative)
        assert data.calibration() == other.calibration()
        assert data.image.data.tobytes() != other.image.data.tobytes(), alternative

    # Each accent adds ink above its own letter, leaving the base letter intact.
    for plain in ("eő", "éo"):
        diff = ImageChops.difference(data.image.data, _label_map("Living+" + plain).image.data)
        box = diff.convert("RGB").getbbox()
        assert box is not None
        assert box[3] <= 29
        assert box[0] > 80


@pytest.mark.parametrize("name", ["Łazienka", "Oturma odası", "Kuchyň", "Phòng ngủ", "Κουζίνα", "Кухня", "Кімната", "Kitchen™"])
def test_room_label_letters_have_glyphs(name: str) -> None:
    pixels = _label_map(name).image.data.tobytes()
    for i, letter in enumerate(name):
        if not letter.isascii():
            assert pixels != _label_map(name[:i] + "\uffff" + name[i + 1:]).image.data.tobytes(), letter


def test_room_labels_without_system_fonts(monkeypatch) -> None:
    monkeypatch.setattr("os.walk", lambda *args, **kwargs: iter(()))
    room_labels._font_bytes.cache_clear()
    composed = _label_map("éő")
    decomposed = _label_map("e\u0301o\u030b")
    assert decomposed.rooms[1].name == "e\u0301o\u030b"
    assert composed.image.data.tobytes() == decomposed.image.data.tobytes()
    assert composed.image.data.tobytes() != _label_map("\uffff\uffff").image.data.tobytes()


@pytest.mark.parametrize("error", [FileNotFoundError(), b"broken font"])
def test_unavailable_room_font_keeps_the_map(error, caplog) -> None:
    vacuum = roidmi()
    with patch.object(room_labels, "_font_bytes", side_effect=[error]) as read_font:
        data = _label_map("Living+éő", vacuum)
        _label_map("Kitchen", vacuum)
    assert read_font.call_count == 1
    assert data.rooms[1].name == "Living éő"
    assert vacuum._health.as_dict()["stages"]["room_labels"]["reason"] == "font_unavailable"
    assert "Living" not in caplog.text


@pytest.mark.parametrize("api", [api for api in VacuumApi if api != VacuumApi.UNSUPPORTED])
def test_vendor_uses_shared_room_labels(api) -> None:
    vacuum = AVAILABLE_VACUUM_PLATFORMS[api](_config(VIOMI_MODEL))
    assert isinstance(vacuum.map_data_parser._image_generator, room_labels.RoomLabelGenerator)


def test_ascii_room_pixels_match_the_original_parser() -> None:
    vacuum = roidmi()
    vacuum.map_data_parser._image_generator = ImageGenerator(
        ColorsPalette(), Sizes(), [Drawable.ROOM_NAMES], ImageConfig(), []
    )
    original = _label_map("Living+room", vacuum)
    assert _label_map("Living+room").image.data.tobytes() == original.image.data.tobytes()


def test_new_renderers_warn_once_and_record_font_recovery(tmp_path, monkeypatch, caplog) -> None:
    room_labels._warn_font_unavailable.cache_clear()
    room_labels._font_bytes.cache_clear()
    real_font = room_labels._FONT.read_bytes()
    font_file = tmp_path / "better_xiaomi_room_names.ttf"
    font_file.write_bytes(b"broken font")
    monkeypatch.setattr(room_labels, "_FONT", font_file)
    config = _config(VIOMI_MODEL)
    for _ in range(2):
        _label_map("éő", RoidmiCloudVacuum(config))
    assert caplog.text.count("Room label font unavailable") == 1
    assert config.health.as_dict()["stages"]["room_labels"]["status"] == "degraded"
    font_file.write_bytes(real_font)
    recovered = _label_map("éő", RoidmiCloudVacuum(config))
    assert config.health.as_dict()["stages"]["room_labels"]["status"] == "ok"
    assert recovered.image.data.tobytes() != _label_map("\uffff\uffff", RoidmiCloudVacuum(config)).image.data.tobytes()
    room_labels._font_bytes.cache_clear()


def test_draw_room_names_skips_missing_rooms_or_image() -> None:
    generator = room_labels.RoomLabelGenerator(_config(VIOMI_MODEL), zoom=1)
    generator._draw_room_names(MapData())
