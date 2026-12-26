"""Parsed maps as the connector hands them to the coordinator."""

from __future__ import annotations

from PIL import Image
from vacuum_map_parser_base.config.image_config import ImageConfig
from vacuum_map_parser_base.map_data import ImageData, MapData

from custom_components.better_xiaomi_cloud_map_extractor.connector.model import (
    XiaomiCloudMapExtractorConnectorStatus,
    XiaomiCloudMapExtractorData,
)


def empty_map() -> MapData:
    """What the parsers return for a map without any area: a "NO MAP" picture."""
    map_data = MapData()
    map_data.image = ImageData.create_empty(Image.new("RGBA", (1, 1)))
    return map_data


def shown_map() -> XiaomiCloudMapExtractorData:
    """A successful update with a small map that has an area."""
    map_data = MapData()
    map_data.image = ImageData(16, 0, 0, 4, 4, ImageConfig(), Image.new("RGBA", (4, 4)), lambda point: point)
    return XiaomiCloudMapExtractorData(
        status=XiaomiCloudMapExtractorConnectorStatus.OK,
        map_data=map_data,
        map_data_raw=b"map",
        map_image=b"png",
        map_requested=True,
    )
