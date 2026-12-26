"""DataUpdateCoordinator for Parkside X20V Smart BMS."""
from __future__ import annotations

import asyncio
from datetime import timedelta
import logging
from typing import Any

from homeassistant.components import bluetooth
from homeassistant.core import HomeAssistant
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from .const import DOMAIN
from .decoder import decode_dp206
from .const import DP_BALANCE_STATUS
from .tuya_ble import ParksideTuyaBleClient

_LOGGER = logging.getLogger(__name__)


class ParksideBmsCoordinator(DataUpdateCoordinator[dict[int, Any]]):
    """Manage on-demand or periodic BLE reads from a Parkside Smart Battery.

    Uses Home Assistant's Bluetooth stack so connections automatically route
    through ESPHome Bluetooth Proxies or local BlueZ adapters.
    """

    def __init__(
        self,
        hass: HomeAssistant,
        name: str,
        address: str,
        device_id: str,
        uuid: str,
        local_key: str,
        poll_interval: int = 0,
    ) -> None:
        update_interval = timedelta(seconds=poll_interval) if poll_interval > 0 else None
        super().__init__(
            hass,
            _LOGGER,
            name=f"{DOMAIN}_{address}",
            update_interval=update_interval,
        )
        self.address = address.upper()
        self.device_name = name
        self.client = ParksideTuyaBleClient(device_id, uuid, local_key)
        self._lock = asyncio.Lock()
        self.data = {}

    def _get_ble_device(self):
        return bluetooth.async_ble_device_from_address(
            self.hass, self.address, connectable=True
        )

    async def _async_update_data(self) -> dict[int, Any]:
        """Connect, read all DPs, merge with last known data, and disconnect."""
        async with self._lock:
            ble_device = self._get_ble_device()
            if ble_device is None:
                # Keep previous data if battery is simply asleep and unreachable.
                if self.data:
                    _LOGGER.debug(
                        "Battery %s (%s) is not currently advertising; keeping cached values",
                        self.device_name,
                        self.address,
                    )
                    return self.data
                raise UpdateFailed(
                    f"Parkside battery {self.address} is not reachable via BLE or ESPHome proxy"
                )

            try:
                new_dps = await self.client.poll(ble_device)
            except Exception as err:
                if self.data:
                    _LOGGER.warning(
                        "Failed to poll %s (%s): %s; keeping cached values",
                        self.device_name,
                        self.address,
                        err,
                    )
                    return self.data
                raise UpdateFailed(
                    f"Error reading Parkside battery {self.address}: {err or type(err).__name__}"
                ) from err

            if not new_dps:
                if self.data:
                    return self.data
                raise UpdateFailed(
                    f"Connected to {self.address} but received no DP reports"
                )

            merged = dict(self.data)
            merged.update(new_dps)
            return merged

    async def async_write_dp(self, dp_id: int, dp_type: int, value: Any) -> None:
        """Write a single DP to the battery over BLE."""
        async with self._lock:
            ble_device = self._get_ble_device()
            if ble_device is None:
                raise UpdateFailed(
                    f"Parkside battery {self.address} is not reachable via BLE or ESPHome proxy"
                )
            await self.client.write_dp(ble_device, dp_id, dp_type, value)
            if dp_id != 115:  # Identify button is stateless
                updated = dict(self.data)
                updated[dp_id] = value
                self.async_set_updated_data(updated)

    @property
    def dp206(self) -> dict[str, Any] | None:
        """Return decoded DP 206 balancing/status dict, if received."""
        raw = self.data.get(DP_BALANCE_STATUS)
        if raw is None:
            return None
        return decode_dp206(raw)
