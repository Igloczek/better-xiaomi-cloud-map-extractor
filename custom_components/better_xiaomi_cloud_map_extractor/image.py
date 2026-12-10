from datetime import datetime
import logging
from typing import Self

from homeassistant.components.image import DOMAIN as IMAGE_DOMAIN, ImageEntity, ImageEntityDescription
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .const import CONTENT_TYPE
from .coordinator import XiaomiCloudMapExtractorDataUpdateCoordinator
from .entity import XiaomiCloudMapExtractorMapEntity
from .types import XiaomiCloudMapExtractorConfigEntry

# Entities only read the coordinator's data, so updates and actions are not serialised.
PARALLEL_UPDATES = 0

_LOGGER = logging.getLogger(__name__)
KEY = "live_map"


async def async_setup_entry(
        hass: HomeAssistant,
        config_entry: XiaomiCloudMapExtractorConfigEntry,
        async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    coordinator = config_entry.runtime_data.coordinator
    async_add_entities([XiaomiCloudMapExtractorImageEntity(hass, coordinator, config_entry)])


class XiaomiCloudMapExtractorImageEntity(XiaomiCloudMapExtractorMapEntity, ImageEntity):

    def __init__(
        self: Self,
        hass: HomeAssistant,
        coordinator: XiaomiCloudMapExtractorDataUpdateCoordinator,
        config_entry: XiaomiCloudMapExtractorConfigEntry,
    ) -> None:
        XiaomiCloudMapExtractorMapEntity.__init__(
            self, coordinator, config_entry, IMAGE_DOMAIN, KEY
        )
        ImageEntity.__init__(self, hass)
        self.content_type = CONTENT_TYPE
        self.entity_description = ImageEntityDescription(key=KEY, translation_key=KEY)

    async def async_image(self: Self) -> bytes | None:
        return self._map_image()

    @property
    def image_last_updated(self: Self) -> datetime | None:
        data = self._data()
        if data is None:
            return None
        return data.last_real_update_timestamp
