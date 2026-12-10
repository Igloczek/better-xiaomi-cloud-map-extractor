import logging
from typing import Self

from homeassistant.components.camera import DOMAIN as CAMERA_DOMAIN, Camera, CameraEntityDescription
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback, AddEntitiesCallback
from homeassistant.helpers.typing import ConfigType, DiscoveryInfoType

from .const import CONTENT_TYPE
from .coordinator import XiaomiCloudMapExtractorDataUpdateCoordinator
from .entity import XiaomiCloudMapExtractorMapEntity
from .types import XiaomiCloudMapExtractorConfigEntry
from .legacy import handle_old_config
from .legacy_schema import LEGACY_PLATFORM_SCHEMA

# Entities only read the coordinator's data, so updates and actions are not serialised.
PARALLEL_UPDATES = 0

_LOGGER = logging.getLogger(__name__)
KEY = "live_map"


PLATFORM_SCHEMA = LEGACY_PLATFORM_SCHEMA


async def async_setup_platform(
        hass: HomeAssistant,
        config: ConfigType,
        async_add_entities: AddEntitiesCallback,
        discovery_info: DiscoveryInfoType | None = None,
) -> None:
    """YAML init: import via config flow."""
    handle_old_config(hass, config)


async def async_setup_entry(
        hass: HomeAssistant,
        config_entry: XiaomiCloudMapExtractorConfigEntry,
        async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    coordinator = config_entry.runtime_data.coordinator
    async_add_entities([XiaomiCloudMapExtractorCamera(coordinator, config_entry)])


class XiaomiCloudMapExtractorCamera(XiaomiCloudMapExtractorMapEntity, Camera):

    def __init__(
            self: Self,
            coordinator: XiaomiCloudMapExtractorDataUpdateCoordinator,
            config_entry: XiaomiCloudMapExtractorConfigEntry
    ) -> None:
        XiaomiCloudMapExtractorMapEntity.__init__(self, coordinator, config_entry, CAMERA_DOMAIN, KEY)
        Camera.__init__(self)
        self.content_type = CONTENT_TYPE
        self.entity_description = CameraEntityDescription(
            key=KEY,
            translation_key=KEY,
            entity_registry_enabled_default=False,
            entity_registry_visible_default=False,
        )

    @property
    def frame_interval(self: Self) -> float:
        return 0.2

    async def async_camera_image(self: Self, width: int | None = None, height: int | None = None) -> bytes | None:
        return self._map_image()
