"""Switch platform for Parkside X20V Smart BMS."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from homeassistant.components.switch import SwitchEntity, SwitchEntityDescription
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import DOMAIN, DP_MODEL, DP_SECURITY_SWITCH, DP_UPPER_TEMP_SWITCH
from .coordinator import ParksideBmsCoordinator
from .tuya_ble import DP_TYPE_BOOL


@dataclass(frozen=True, kw_only=True)
class ParksideSwitchDescription(SwitchEntityDescription):
    """Describe a Parkside BMS switch."""

    dp_id: int


SWITCHES: tuple[ParksideSwitchDescription, ...] = (
    ParksideSwitchDescription(
        key="upper_temp_switch",
        name="Overheat Alarm",
        icon="mdi:thermometer-alert",
        dp_id=DP_UPPER_TEMP_SWITCH,
    ),
    ParksideSwitchDescription(
        key="security_switch",
        name="Safety Lock",
        icon="mdi:lock-outline",
        dp_id=DP_SECURITY_SWITCH,
    ),
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up Parkside BMS switch entities."""
    coordinator: ParksideBmsCoordinator = hass.data[DOMAIN][entry.entry_id]
    async_add_entities(
        ParksideBmsSwitch(coordinator, entry, desc) for desc in SWITCHES
    )


class ParksideBmsSwitch(CoordinatorEntity[ParksideBmsCoordinator], SwitchEntity):
    """Representation of a Parkside BMS boolean DP switch."""

    entity_description: ParksideSwitchDescription
    _attr_has_entity_name = True

    def __init__(
        self,
        coordinator: ParksideBmsCoordinator,
        entry: ConfigEntry,
        description: ParksideSwitchDescription,
    ) -> None:
        super().__init__(coordinator)
        self.entity_description = description
        self._attr_unique_id = f"{entry.entry_id}_{description.key}"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, coordinator.client.device_id)},
            name=coordinator.device_name,
            manufacturer="Parkside",
            model=coordinator.data.get(DP_MODEL, "X20V Smart Battery"),
        )

    @property
    def is_on(self) -> bool | None:
        raw = self.coordinator.data.get(self.entity_description.dp_id)
        return bool(raw) if raw is not None else None

    async def async_turn_on(self, **kwargs: Any) -> None:
        await self.coordinator.async_write_dp(
            self.entity_description.dp_id, DP_TYPE_BOOL, True
        )

    async def async_turn_off(self, **kwargs: Any) -> None:
        await self.coordinator.async_write_dp(
            self.entity_description.dp_id, DP_TYPE_BOOL, False
        )
