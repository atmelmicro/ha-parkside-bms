"""Button platform for Parkside X20V Smart BMS."""
from __future__ import annotations

from homeassistant.components.button import ButtonEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import DOMAIN, DP_IDENTIFY, DP_MODEL
from .coordinator import ParksideBmsCoordinator
from .tuya_ble import DP_TYPE_BOOL


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up Parkside BMS button entities."""
    coordinator: ParksideBmsCoordinator = hass.data[DOMAIN][entry.entry_id]
    async_add_entities(
        [
            ParksideReadNowButton(coordinator, entry),
            ParksideIdentifyButton(coordinator, entry),
        ]
    )


class _BaseButton(CoordinatorEntity[ParksideBmsCoordinator], ButtonEntity):
    _attr_has_entity_name = True

    def __init__(self, coordinator: ParksideBmsCoordinator, entry: ConfigEntry) -> None:
        super().__init__(coordinator)
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, coordinator.client.device_id)},
            name=coordinator.device_name,
            manufacturer="Parkside",
            model=coordinator.data.get(DP_MODEL, "X20V Smart Battery"),
        )


class ParksideReadNowButton(_BaseButton):
    """Trigger an on-demand BLE read from the battery."""

    _attr_name = "Read Now"
    _attr_icon = "mdi:bluetooth-connect"

    def __init__(self, coordinator: ParksideBmsCoordinator, entry: ConfigEntry) -> None:
        super().__init__(coordinator, entry)
        self._attr_unique_id = f"{entry.entry_id}_read_now"

    async def async_press(self) -> None:
        await self.coordinator.async_request_refresh()


class ParksideIdentifyButton(_BaseButton):
    """Flash the battery LEDs via DP 115."""

    _attr_name = "Identify (Flash LEDs)"
    _attr_icon = "mdi:led-on"

    def __init__(self, coordinator: ParksideBmsCoordinator, entry: ConfigEntry) -> None:
        super().__init__(coordinator, entry)
        self._attr_unique_id = f"{entry.entry_id}_identify"

    async def async_press(self) -> None:
        await self.coordinator.async_write_dp(DP_IDENTIFY, DP_TYPE_BOOL, True)
