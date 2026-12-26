"""Binary sensor platform for Parkside X20V Smart BMS."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Callable

from homeassistant.components.binary_sensor import (
    BinarySensorDeviceClass,
    BinarySensorEntity,
    BinarySensorEntityDescription,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import DOMAIN, DP_MODEL
from .coordinator import ParksideBmsCoordinator


@dataclass(frozen=True, kw_only=True)
class ParksideBinarySensorDescription(BinarySensorEntityDescription):
    """Describe a Parkside BMS binary sensor."""

    value_fn: Callable[[ParksideBmsCoordinator], bool | None]


def _dp206_flag(key: str) -> Callable[[ParksideBmsCoordinator], bool | None]:
    def _fn(c: ParksideBmsCoordinator) -> bool | None:
        d = c.dp206
        return bool(d[key]) if d is not None else None

    return _fn


BINARY_SENSORS: tuple[ParksideBinarySensorDescription, ...] = (
    ParksideBinarySensorDescription(
        key="ble_connected",
        name="Bluetooth Connected",
        device_class=BinarySensorDeviceClass.CONNECTIVITY,
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=lambda c: c.is_ble_connected,
    ),
    ParksideBinarySensorDescription(
        key="balancing_active",
        name="Balancing Active",
        icon="mdi:battery-sync",
        value_fn=_dp206_flag("balancing_active"),
    ),
    ParksideBinarySensorDescription(
        key="delta_v_fault",
        name="Cell Imbalance Lockout Fault",
        device_class=BinarySensorDeviceClass.PROBLEM,
        value_fn=_dp206_flag("delta_v_fault"),
    ),
    ParksideBinarySensorDescription(
        key="balancing_c1",
        name="Cell 1 Balancing",
        icon="mdi:battery-charging",
        entity_registry_enabled_default=False,
        value_fn=_dp206_flag("balancing_c1"),
    ),
    ParksideBinarySensorDescription(
        key="balancing_c2",
        name="Cell 2 Balancing",
        icon="mdi:battery-charging",
        entity_registry_enabled_default=False,
        value_fn=_dp206_flag("balancing_c2"),
    ),
    ParksideBinarySensorDescription(
        key="balancing_c3",
        name="Cell 3 Balancing",
        icon="mdi:battery-charging",
        entity_registry_enabled_default=False,
        value_fn=_dp206_flag("balancing_c3"),
    ),
    ParksideBinarySensorDescription(
        key="balancing_c4",
        name="Cell 4 Balancing",
        icon="mdi:battery-charging",
        entity_registry_enabled_default=False,
        value_fn=_dp206_flag("balancing_c4"),
    ),
    ParksideBinarySensorDescription(
        key="balancing_c5",
        name="Cell 5 Balancing",
        icon="mdi:battery-charging",
        entity_registry_enabled_default=False,
        value_fn=_dp206_flag("balancing_c5"),
    ),
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up Parkside BMS binary sensor entities."""
    coordinator: ParksideBmsCoordinator = hass.data[DOMAIN][entry.entry_id]
    async_add_entities(
        ParksideBmsBinarySensor(coordinator, entry, desc) for desc in BINARY_SENSORS
    )


class ParksideBmsBinarySensor(
    CoordinatorEntity[ParksideBmsCoordinator], BinarySensorEntity
):
    """Representation of a Parkside BMS binary sensor."""

    entity_description: ParksideBinarySensorDescription
    _attr_has_entity_name = True

    def __init__(
        self,
        coordinator: ParksideBmsCoordinator,
        entry: ConfigEntry,
        description: ParksideBinarySensorDescription,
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
        return self.entity_description.value_fn(self.coordinator)
