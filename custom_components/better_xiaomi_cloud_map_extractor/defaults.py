"""The options a new config entry starts with: one source for the config flow and the v2 YAML import."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from vacuum_map_parser_base.config.color import Color, ColorsPalette, SupportedColor
from vacuum_map_parser_base.config.drawable import Drawable
from vacuum_map_parser_base.config.image_config import ImageConfig
from vacuum_map_parser_base.config.size import Sizes

from .const import (
    CONF_COLORS,
    CONF_DRAWABLES,
    CONF_IMAGE_CONFIG,
    CONF_IMAGE_CONFIG_ROTATE,
    CONF_IMAGE_CONFIG_SCALE,
    CONF_IMAGE_CONFIG_TRIM_BOTTOM,
    CONF_IMAGE_CONFIG_TRIM_LEFT,
    CONF_IMAGE_CONFIG_TRIM_RIGHT,
    CONF_IMAGE_CONFIG_TRIM_TOP,
    CONF_ROOM_COLORS,
    CONF_SIZES,
    CONF_TEXTS,
)

# Drawn only when the user turns them on in the options.
HIDDEN_DRAWABLES = (
    Drawable.ROOM_NAMES,
    Drawable.NO_CARPET_AREAS,
    Drawable.IGNORED_OBSTACLES,
    Drawable.IGNORED_OBSTACLES_WITH_PHOTO,
)


def default_image_config() -> dict[str, float]:
    image_config = ImageConfig()
    return {
        CONF_IMAGE_CONFIG_SCALE: image_config.scale,
        CONF_IMAGE_CONFIG_ROTATE: image_config.rotate,
        CONF_IMAGE_CONFIG_TRIM_LEFT: image_config.trim.left,
        CONF_IMAGE_CONFIG_TRIM_RIGHT: image_config.trim.right,
        CONF_IMAGE_CONFIG_TRIM_TOP: image_config.trim.top,
        CONF_IMAGE_CONFIG_TRIM_BOTTOM: image_config.trim.bottom,
    }


def rgba_colors(
    data: Mapping[str, Color] | Mapping[SupportedColor, Color],
) -> dict[str, list[int]]:
    """Colors with the alpha channel filled in (opaque) where it is missing, as stored and as the options flow saves them."""
    return {k: [*v] if len(v) == 4 else [*v, 255] for k, v in data.items()}


def default_colors() -> dict[str, list[int]]:
    return rgba_colors(ColorsPalette.COLORS)


def default_drawables() -> list[str]:
    return [e.value for e in Drawable if e not in HIDDEN_DRAWABLES]


def default_sizes() -> dict[str, float]:
    return {k.value: v for k, v in Sizes.SIZES.items()}


def default_options() -> dict[str, Any]:
    return {
        CONF_IMAGE_CONFIG: default_image_config(),
        CONF_COLORS: default_colors(),
        CONF_ROOM_COLORS: {},
        CONF_DRAWABLES: default_drawables(),
        CONF_SIZES: default_sizes(),
        CONF_TEXTS: [],
    }
