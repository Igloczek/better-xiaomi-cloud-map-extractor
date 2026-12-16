from __future__ import annotations

from collections.abc import Callable, Coroutine
from dataclasses import dataclass
from typing import Any

from homeassistant.components.switch import (
    DOMAIN as SWITCH_DOMAIN,
    SwitchEntity,
    SwitchEntityDescription,
)
from homeassistant.const import STATE_OFF, STATE_ON, EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er, restore_state
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.restore_state import ExtraStoredData, RestoredExtraData, RestoreEntity

from .const import DOMAIN
from .coordinator import XiaomiCloudMapExtractorDataUpdateCoordinator
from .entity import XiaomiCloudMapExtractorEntity
from .types import XiaomiCloudMapExtractorConfigEntry


# Entities only read the coordinator's data, so updates and actions are not serialised.
PARALLEL_UPDATES = 0


@dataclass(frozen=True, kw_only=True)
class XiaomiCloudMapExtractorSwitchEntityDescription(SwitchEntityDescription):
    set_fn: Callable[[XiaomiCloudMapExtractorDataUpdateCoordinator, bool], Coroutine[Any, Any, None]]
    is_on_fn: Callable[[XiaomiCloudMapExtractorDataUpdateCoordinator], bool]


SWITCH_TYPES: tuple[XiaomiCloudMapExtractorSwitchEntityDescription, ...] = (
    XiaomiCloudMapExtractorSwitchEntityDescription(
        key="auto_update",
        translation_key="auto_update",
        set_fn=lambda coordinator, updating: coordinator.set_auto_updating(updating),
        is_on_fn=lambda coordinator: coordinator.is_auto_updating(),
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
        entity_registry_visible_default=False,
    ),
)


async def async_setup_entry(
        hass: HomeAssistant,
        config_entry: XiaomiCloudMapExtractorConfigEntry,
        async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    coordinator = config_entry.runtime_data.coordinator

    async_add_entities(
        XiaomiCloudMapExtractorSwitchEntity(coordinator, config_entry, description)
        for description in SWITCH_TYPES
    )


class XiaomiCloudMapExtractorSwitchEntity(XiaomiCloudMapExtractorEntity, SwitchEntity, RestoreEntity):
    entity_description: XiaomiCloudMapExtractorSwitchEntityDescription

    def __init__(
            self,
            coordinator: XiaomiCloudMapExtractorDataUpdateCoordinator,
            config_entry: XiaomiCloudMapExtractorConfigEntry,
            description: XiaomiCloudMapExtractorSwitchEntityDescription,
    ) -> None:
        super().__init__(coordinator, config_entry, SWITCH_DOMAIN, description.key)

        self.entity_description = description

    async def async_added_to_hass(self) -> None:
        """Keep the user's choice across restarts and reloads; anything unreadable means on."""
        await super().async_added_to_hass()
        if (restored := restored_value(self.hass, self.entity_id)) is not None:
            await self.entity_description.set_fn(self.coordinator, restored)

    @property
    def extra_restore_state_data(self) -> ExtraStoredData:
        return RestoredExtraData({self.entity_description.key: self.entity_description.is_on_fn(self.coordinator)})

    @property
    def is_on(self) -> bool | None:
        return self.entity_description.is_on_fn(self.coordinator)

    async def async_turn_on(self, **kwargs: Any) -> None:
        await self.entity_description.set_fn(self.coordinator, True)
        self.async_write_ha_state()  # a refresh with an unchanged map writes no state
        await self.coordinator.async_request_refresh()

    async def async_turn_off(self, **kwargs: Any) -> None:
        await self.entity_description.set_fn(self.coordinator, False)
        self.async_write_ha_state()
        await self.coordinator.async_request_refresh()


def restored_value(hass: HomeAssistant, entity_id: str) -> bool | None:
    """Extra data survives an unavailable state during an outage."""
    if (stored := restore_state.async_get(hass).last_states.get(entity_id)) is None:
        return None
    if stored.extra_data is not None:
        value = stored.extra_data.as_dict().get("auto_update")
        if isinstance(value, bool):
            return value
    if stored.state.state in (STATE_ON, STATE_OFF):
        return stored.state.state == STATE_ON
    return None


def restored_off(hass: HomeAssistant, device_id: str) -> bool:
    registry = er.async_get(hass)
    entity_id = registry.async_get_entity_id(SWITCH_DOMAIN, DOMAIN, f"{device_id}_switch_auto_update")
    return bool(entity_id and (entity := registry.async_get(entity_id)) and not entity.disabled
                and restored_value(hass, entity_id) is False)
