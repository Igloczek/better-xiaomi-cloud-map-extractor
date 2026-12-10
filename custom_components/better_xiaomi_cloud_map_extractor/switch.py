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
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.restore_state import ExtraStoredData, RestoredExtraData, RestoreEntity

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
        restored = await self._restored_value()
        if restored is not None:
            await self.entity_description.set_fn(self.coordinator, restored)

    async def _restored_value(self) -> bool | None:
        # Saved apart from the state: the switch is unavailable while updates fail, and a restart
        # then must not lose an "off".
        if (extra := await self.async_get_last_extra_data()) is not None:
            value = extra.as_dict().get(self.entity_description.key)
            if isinstance(value, bool):
                return value
        if (last_state := await self.async_get_last_state()) is not None and last_state.state in (STATE_ON, STATE_OFF):
            return last_state.state == STATE_ON
        return None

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
