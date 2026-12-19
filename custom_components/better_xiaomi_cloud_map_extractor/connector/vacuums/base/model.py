from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum

from vacuum_map_parser_base.config.color import ColorsPalette
from vacuum_map_parser_base.config.drawable import Drawable
from vacuum_map_parser_base.config.image_config import ImageConfig
from vacuum_map_parser_base.config.size import Sizes
from vacuum_map_parser_base.config.text import Text

from ...health import HealthRecorder
from ...xiaomi_cloud.client import XiaomiCloudClient, XiaomiCloudDeviceInfo


@dataclass(kw_only=True)
class VacuumConfig:
    client: XiaomiCloudClient
    device_info: XiaomiCloudDeviceInfo
    # None until the vacuum's region is known: the client then uses its own.
    server: str | None
    device_id: str
    host: str
    token: str
    model: str
    palette: ColorsPalette
    drawables: list[Drawable]
    image_config: ImageConfig
    sizes: Sizes
    texts: list[Text]
    # Crop the map to the explored area and zoom it (Ijai maps only; options image_config).
    fit_to_explored: bool = False
    health: HealthRecorder | None = None


class VacuumApi(StrEnum):
    ROBOROCK = "ROBOROCK"
    VIOMI = "VIOMI"
    ROIDMI = "ROIDMI"
    DREAME = "DREAME"
    IJAI = "IJAI"
    XIAOMI = "XIAOMI"
    XTL = "XTL"
    UNSUPPORTED = "UNSUPPORTED"

    @property
    def label(self) -> str:
        """The name shown in the map format selector, repairs and log lines; the stored value stays."""
        return _LABELS.get(self, self.value.title())

    @property
    def manufacturer(self) -> str:
        """The device's manufacturer in the device registry."""
        return _MANUFACTURERS.get(self, self.value.title())

    @staticmethod
    def configured(used_map_api: str | None, vacuum_model: str) -> VacuumApi:
        """The API stored in a config entry. The YAML import stores None unless the YAML set `force_api`.

        Entries imported before 0.1.5 hold `force_api` as the YAML spelled it, in lower case.
        A value this version doesn't know reads as UNSUPPORTED (see `known`)."""
        if used_map_api:
            return VacuumApi.known(used_map_api) or VacuumApi.UNSUPPORTED
        return VacuumApi.detect(vacuum_model)

    @staticmethod
    def known(used_map_api: str) -> VacuumApi | None:
        """A stored format, or None when this version doesn't know it: written by another fork of the
        original or by a newer release before a downgrade."""
        try:
            return VacuumApi(used_map_api.upper())
        except ValueError:
            return None

    @staticmethod
    def detect(vacuum_model: str) -> VacuumApi:
        if vacuum_model in API_EXCEPTIONS:
            return API_EXCEPTIONS[vacuum_model]

        def list_contains_model(prefixes, model_to_check):
            return len(list(filter(lambda x: model_to_check.startswith(x), prefixes))) > 0

        filtered = list(filter(lambda x: list_contains_model(x[1], vacuum_model), AVAILABLE_APIS.items()))
        if len(filtered) > 0:
            return filtered[0][0]
        return VacuumApi.UNSUPPORTED


class UnsupportedCause(StrEnum):
    """Why a config entry's map format is UNSUPPORTED, for its placeholder, repair and health record."""

    # No release reads this model yet.
    UNSUPPORTED_MODEL = "unsupported_model"
    # The stored format is unknown to this version: a newer release or another fork of the original wrote it.
    UNKNOWN_MAP_FORMAT = "unknown_map_format"
    # Stored as unsupported, but this version reads the model (the `map_format_upgrade` repair).
    FORMAT_UPGRADE_AVAILABLE = "format_upgrade_available"


def unsupported_cause(used_map_api: str | None, vacuum_model: str) -> UnsupportedCause | None:
    """Why the format stored in a config entry is UNSUPPORTED, or None when this version reads it."""
    if VacuumApi.configured(used_map_api, vacuum_model) is not VacuumApi.UNSUPPORTED:
        return None
    if used_map_api and VacuumApi.known(used_map_api) is None:
        return UnsupportedCause.UNKNOWN_MAP_FORMAT
    if VacuumApi.detect(vacuum_model) not in (None, VacuumApi.UNSUPPORTED):
        return UnsupportedCause.FORMAT_UPGRADE_AVAILABLE
    return UnsupportedCause.UNSUPPORTED_MODEL


AVAILABLE_APIS = {
    VacuumApi.DREAME: ["dreame.vacuum."],
    VacuumApi.ROIDMI: ["roidmi.vacuum.", "zhimi.vacuum.", "chuangmi.vacuum."],
    VacuumApi.VIOMI: ["viomi.vacuum."],
    VacuumApi.ROBOROCK: ["roborock.vacuum", "rockrobo.vacuum"],
    VacuumApi.IJAI: ["ijai.vacuum."],
    VacuumApi.XIAOMI: ["xiaomi.vacuum."],
}

API_EXCEPTIONS = {
    "viomi.vacuum.v18": VacuumApi.ROIDMI,
    "viomi.vacuum.v23": VacuumApi.ROIDMI,
    "viomi.vacuum.v38": VacuumApi.ROIDMI,
    "xiaomi.vacuum.b106eu": VacuumApi.IJAI,
    "xiaomi.vacuum.c103": VacuumApi.IJAI,
    "xiaomi.vacuum.d106gl": VacuumApi.IJAI,
    # Jonr P20 (upstream #621). Other xtl.vacuum models may use another format: unsupported until seen.
    "xtl.vacuum.xm2216": VacuumApi.XTL,
}

# XTL is the cloud vendor prefix (`xtl.vacuum.`); the vacuums are sold as Jonr.
_LABELS = {VacuumApi.XTL: "XTL (Jonr)"}
_MANUFACTURERS = {VacuumApi.XTL: "Jonr"}
