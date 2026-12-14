"""Viomi map decoding with the real vacuum-map-parser-viomi.

Upstream #746: the Xiaomi cloud serves some Viomi maps (viomi.vacuum.v18, S9) gzip-compressed,
which the parser fed to zlib ("incorrect header check"). Newer firmware also uploads a grid and
JSON layout the parser cannot read; without a raw map it stays an unreadable map, named in
diagnostics. Maps are synthetic, built by tests/viomi_map.py.
"""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from vacuum_map_parser_base.config.color import ColorsPalette
from vacuum_map_parser_base.config.image_config import ImageConfig
from vacuum_map_parser_base.config.size import Sizes

from custom_components.better_xiaomi_cloud_map_extractor.connector.health import HealthRecorder
from custom_components.better_xiaomi_cloud_map_extractor.connector.utils.exceptions import FailedMapParseException
from custom_components.better_xiaomi_cloud_map_extractor.connector.vacuums.base.model import VacuumConfig
from custom_components.better_xiaomi_cloud_map_extractor.connector.vacuums.vacuum_viomi import ViomiCloudVacuum

from .entries import make_device
from .viomi_map import as_gzip, as_zlib, grid_json_map, sectioned_map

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
async def test_newer_grid_and_json_layout_is_an_unreadable_map_named_in_diagnostics(compress) -> None:
    vacuum = viomi()

    with pytest.raises(FailedMapParseException):
        await _get_map(vacuum, compress(grid_json_map()))

    stage = _stage(vacuum)
    assert (stage["status"], stage["reason"]) == ("failed", "unsupported_layout")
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
