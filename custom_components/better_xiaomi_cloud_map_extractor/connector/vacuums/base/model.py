from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum

from vacuum_map_parser_base.config.color import ColorsPalette
from vacuum_map_parser_base.config.drawable import Drawable
from vacuum_map_parser_base.config.image_config import ImageConfig
from vacuum_map_parser_base.config.size import Sizes
from vacuum_map_parser_base.config.text import Text

from ...health import HealthRecorder
from ...xiaomi_cloud.connector import XiaomiCloudConnector, XiaomiCloudDeviceInfo


@dataclass
class VacuumConfig:
    connector: XiaomiCloudConnector
    device_info: XiaomiCloudDeviceInfo
    server: str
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
    UNSUPPORTED = "UNSUPPORTED"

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
        original (the Jonr P20 one stores XTL) or by a newer release before a downgrade."""
        try:
            return VacuumApi(used_map_api.upper())
        except ValueError:
            return None

    @staticmethod
    def detect(vacuum_model: str) -> VacuumApi | None:
        if vacuum_model in API_EXCEPTIONS:
            return API_EXCEPTIONS[vacuum_model]

        def list_contains_model(prefixes, model_to_check):
            return len(list(filter(lambda x: model_to_check.startswith(x), prefixes))) > 0

        filtered = list(filter(lambda x: list_contains_model(x[1], vacuum_model), AVAILABLE_APIS.items()))
        if len(filtered) > 0:
            return filtered[0][0]
        return VacuumApi.UNSUPPORTED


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
    # Roidmi EVE CC: an Ijai device (Ijai status values, map-encrypt and remember-state in its
    # miot-spec); its map is in the Ijai format (upstream #477, #790).
    "roidmi.vacuum.v62": VacuumApi.IJAI,
    "xiaomi.vacuum.b106eu": VacuumApi.IJAI,
    "xiaomi.vacuum.c103": VacuumApi.IJAI,
    "xiaomi.vacuum.d106gl": VacuumApi.IJAI,
}

# Formats an earlier release (or the original integration) detected for a model that can never read
# its maps. An entry storing one gets the `map_format_corrected` repair. Only a model whose detection
# was corrected on evidence belongs here; any other format a user picked is kept as it is.
SUPERSEDED_FORMATS: dict[str, frozenset[VacuumApi]] = {
    "roidmi.vacuum.v62": frozenset({VacuumApi.ROIDMI}),
}
