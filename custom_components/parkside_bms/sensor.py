"""Sensor platform for Parkside X20V Smart BMS."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Callable

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorEntityDescription,
    SensorStateClass,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import (
    PERCENTAGE,
    SIGNAL_STRENGTH_DECIBELS_MILLIWATT,
    EntityCategory,
    UnitOfElectricCurrent,
    UnitOfElectricPotential,
    UnitOfTemperature,
    UnitOfTime,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import (
    DOMAIN,
    DP_BALANCE_STATUS,
    DP_BATTERY_PERCENTAGE,
    DP_CELL_1,
    DP_CELL_2,
    DP_CELL_3,
    DP_CELL_4,
    DP_CELL_5,
    DP_CHARGE_CURRENT,
    DP_CHARGE_CYCLES,
    DP_DISCHARGE_CURRENT,
    DP_DISCHARGE_CYCLES,
    DP_FAULT_BITMAP,
    DP_LOW_VOLTAGE_CUTOFF,
    DP_MAX_DISCHARGE_CURRENT,
    DP_MODEL,
    DP_OVERCURRENT_EVENTS,
    DP_PACK_VOLTAGE,
    DP_PEAK_CURRENT_EVENTS,
    DP_RUNTIME_TOTAL,
    DP_SHORT_CIRCUIT_EVENTS,
    DP_TEMPERATURE,
    DP_USE_TIME,
    DP_WORK_STATUS,
    WORK_STATUS_MAP,
)
from .coordinator import ParksideBmsCoordinator
from .decoder import decode_adc_voltage_v


@dataclass(frozen=True, kw_only=True)
class ParksideSensorDescription(SensorEntityDescription):
    """Describe a Parkside BMS sensor."""

    value_fn: Callable[[ParksideBmsCoordinator], Any]
    attrs_fn: Callable[[ParksideBmsCoordinator], dict[str, Any]] | None = None


def _dp_val(dp_id: int) -> Callable[[ParksideBmsCoordinator], Any]:
    return lambda c: c.data.get(dp_id)


def _dp_adc_v(dp_id: int) -> Callable[[ParksideBmsCoordinator], float | None]:
    def _fn(c: ParksideBmsCoordinator) -> float | None:
        raw = c.data.get(dp_id)
        return decode_adc_voltage_v(raw) if raw is not None else None

    return _fn


def _dp206_delta_mv(c: ParksideBmsCoordinator) -> float | None:
    d = c.dp206
    return d["delta_v_mv"] if d is not None else None


def _dp206_attrs(c: ParksideBmsCoordinator) -> dict[str, Any]:
    d = c.dp206
    return dict(d) if d is not None else {}


def _dp206_cells(c: ParksideBmsCoordinator) -> str | None:
    d = c.dp206
    return d["balancing_cells"] if d is not None else None


def _work_status(c: ParksideBmsCoordinator) -> str | None:
    raw = c.data.get(DP_WORK_STATUS)
    if raw is None:
        return None
    return WORK_STATUS_MAP.get(int(raw), str(raw))


SENSORS: tuple[ParksideSensorDescription, ...] = (
    ParksideSensorDescription(
        key="battery_percentage",
        name="Battery",
        device_class=SensorDeviceClass.BATTERY,
        native_unit_of_measurement=PERCENTAGE,
        state_class=SensorStateClass.MEASUREMENT,
        value_fn=_dp_val(DP_BATTERY_PERCENTAGE),
    ),
    ParksideSensorDescription(
        key="pack_voltage",
        name="Pack Voltage",
        device_class=SensorDeviceClass.VOLTAGE,
        native_unit_of_measurement=UnitOfElectricPotential.VOLT,
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=3,
        value_fn=_dp_adc_v(DP_PACK_VOLTAGE),
    ),
    ParksideSensorDescription(
        key="cell_1_voltage",
        name="Cell 1 Voltage",
        device_class=SensorDeviceClass.VOLTAGE,
        native_unit_of_measurement=UnitOfElectricPotential.VOLT,
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=3,
        value_fn=_dp_adc_v(DP_CELL_1),
    ),
    ParksideSensorDescription(
        key="cell_2_voltage",
        name="Cell 2 Voltage",
        device_class=SensorDeviceClass.VOLTAGE,
        native_unit_of_measurement=UnitOfElectricPotential.VOLT,
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=3,
        value_fn=_dp_adc_v(DP_CELL_2),
    ),
    ParksideSensorDescription(
        key="cell_3_voltage",
        name="Cell 3 Voltage",
        device_class=SensorDeviceClass.VOLTAGE,
        native_unit_of_measurement=UnitOfElectricPotential.VOLT,
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=3,
        value_fn=_dp_adc_v(DP_CELL_3),
    ),
    ParksideSensorDescription(
        key="cell_4_voltage",
        name="Cell 4 Voltage",
        device_class=SensorDeviceClass.VOLTAGE,
        native_unit_of_measurement=UnitOfElectricPotential.VOLT,
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=3,
        value_fn=_dp_adc_v(DP_CELL_4),
    ),
    ParksideSensorDescription(
        key="cell_5_voltage",
        name="Cell 5 Voltage",
        device_class=SensorDeviceClass.VOLTAGE,
        native_unit_of_measurement=UnitOfElectricPotential.VOLT,
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=3,
        value_fn=_dp_adc_v(DP_CELL_5),
    ),
    ParksideSensorDescription(
        key="cell_delta_v",
        name="Cell Delta-V",
        device_class=SensorDeviceClass.VOLTAGE,
        native_unit_of_measurement=UnitOfElectricPotential.MILLIVOLT,
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=1,
        value_fn=_dp206_delta_mv,
        attrs_fn=_dp206_attrs,
    ),
    ParksideSensorDescription(
        key="balancing_cells",
        name="Balancing Cells",
        icon="mdi:battery-sync",
        value_fn=_dp206_cells,
    ),
    ParksideSensorDescription(
        key="temperature",
        name="Temperature",
        device_class=SensorDeviceClass.TEMPERATURE,
        native_unit_of_measurement=UnitOfTemperature.CELSIUS,
        state_class=SensorStateClass.MEASUREMENT,
        value_fn=_dp_val(DP_TEMPERATURE),
    ),
    ParksideSensorDescription(
        key="charge_current",
        name="Charge Current",
        device_class=SensorDeviceClass.CURRENT,
        native_unit_of_measurement=UnitOfElectricCurrent.MILLIAMPERE,
        state_class=SensorStateClass.MEASUREMENT,
        value_fn=_dp_val(DP_CHARGE_CURRENT),
    ),
    ParksideSensorDescription(
        key="discharge_current",
        name="Discharge Current",
        device_class=SensorDeviceClass.CURRENT,
        native_unit_of_measurement=UnitOfElectricCurrent.AMPERE,
        state_class=SensorStateClass.MEASUREMENT,
        value_fn=_dp_val(DP_DISCHARGE_CURRENT),
    ),
    ParksideSensorDescription(
        key="work_status",
        name="Work Status",
        icon="mdi:battery-charging-outline",
        value_fn=_work_status,
    ),
    ParksideSensorDescription(
        key="charge_cycles",
        name="Charge Cycles",
        icon="mdi:counter",
        state_class=SensorStateClass.TOTAL_INCREASING,
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=_dp_val(DP_CHARGE_CYCLES),
    ),
    ParksideSensorDescription(
        key="discharge_cycles",
        name="Discharge Cycles",
        icon="mdi:counter",
        state_class=SensorStateClass.TOTAL_INCREASING,
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=_dp_val(DP_DISCHARGE_CYCLES),
    ),
    ParksideSensorDescription(
        key="peak_current_events",
        name="Peak Current Events",
        icon="mdi:flash-alert",
        state_class=SensorStateClass.TOTAL_INCREASING,
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=_dp_val(DP_PEAK_CURRENT_EVENTS),
    ),
    ParksideSensorDescription(
        key="short_circuit_events",
        name="Short-Circuit Events",
        icon="mdi:alert-octagon",
        state_class=SensorStateClass.TOTAL_INCREASING,
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=_dp_val(DP_SHORT_CIRCUIT_EVENTS),
    ),
    ParksideSensorDescription(
        key="overcurrent_events",
        name="Overcurrent Events",
        icon="mdi:current-dc",
        state_class=SensorStateClass.TOTAL_INCREASING,
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=_dp_val(DP_OVERCURRENT_EVENTS),
    ),
    ParksideSensorDescription(
        key="use_time",
        name="Session Use Time",
        device_class=SensorDeviceClass.DURATION,
        native_unit_of_measurement=UnitOfTime.MINUTES,
        state_class=SensorStateClass.MEASUREMENT,
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=_dp_val(DP_USE_TIME),
    ),
    ParksideSensorDescription(
        key="runtime_total",
        name="Total Runtime",
        device_class=SensorDeviceClass.DURATION,
        native_unit_of_measurement=UnitOfTime.MINUTES,
        state_class=SensorStateClass.TOTAL_INCREASING,
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=_dp_val(DP_RUNTIME_TOTAL),
    ),
    ParksideSensorDescription(
        key="model",
        name="Model",
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=_dp_val(DP_MODEL),
    ),
    ParksideSensorDescription(
        key="low_voltage_cutoff",
        name="Low-Voltage Cutoff",
        device_class=SensorDeviceClass.VOLTAGE,
        native_unit_of_measurement=UnitOfElectricPotential.MILLIVOLT,
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=_dp_val(DP_LOW_VOLTAGE_CUTOFF),
    ),
    ParksideSensorDescription(
        key="max_discharge_current",
        name="Max Discharge Current",
        device_class=SensorDeviceClass.CURRENT,
        native_unit_of_measurement=UnitOfElectricCurrent.AMPERE,
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=_dp_val(DP_MAX_DISCHARGE_CURRENT),
    ),
    ParksideSensorDescription(
        key="fault_bitmap",
        name="Fault Bitmap",
        icon="mdi:alert-circle-outline",
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=lambda c: (
            f"0x{c.data[DP_FAULT_BITMAP]}"
            if DP_FAULT_BITMAP in c.data
            else None
        ),
    ),
    ParksideSensorDescription(
        key="ble_rssi",
        name="Bluetooth Signal",
        device_class=SensorDeviceClass.SIGNAL_STRENGTH,
        native_unit_of_measurement=SIGNAL_STRENGTH_DECIBELS_MILLIWATT,
        state_class=SensorStateClass.MEASUREMENT,
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=lambda c: c.last_rssi,
        attrs_fn=lambda c: {
            k: v
            for k, v in (
                ("scanner", c.ble_source),
                ("address", c.address),
                ("connection_mode", c.connection_mode),
            )
            if v
        },
    ),
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up Parkside BMS sensor entities."""
    coordinator: ParksideBmsCoordinator = hass.data[DOMAIN][entry.entry_id]
    async_add_entities(
        ParksideBmsSensor(coordinator, entry, desc) for desc in SENSORS
    )


class ParksideBmsSensor(CoordinatorEntity[ParksideBmsCoordinator], SensorEntity):
    """Representation of a Parkside BMS sensor."""

    entity_description: ParksideSensorDescription
    _attr_has_entity_name = True

    def __init__(
        self,
        coordinator: ParksideBmsCoordinator,
        entry: ConfigEntry,
        description: ParksideSensorDescription,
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
    def native_value(self) -> Any:
        return self.entity_description.value_fn(self.coordinator)

    @property
    def extra_state_attributes(self) -> dict[str, Any] | None:
        if self.entity_description.attrs_fn is None:
            return None
        return self.entity_description.attrs_fn(self.coordinator)
