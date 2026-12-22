import io

from vacuum_map_parser_base.map_data import MapData


def to_image(map_data: MapData) -> bytes:
    img_byte_arr = io.BytesIO()
    assert map_data.image is not None  # a parsed map always has its image
    map_data.image.data.save(img_byte_arr, format='PNG')
    return img_byte_arr.getvalue()


def same_value(value: object) -> object:
    """A stored or listed value as compared: a hex token typed in capitals or a host with spaces
    around it (v2 YAML) is the same as the cloud's."""
    return value.strip().lower() if isinstance(value, str) else value
