"""DataUpdateCoordinator for Parkside X20V Smart BMS."""
from __future__ import annotations

import asyncio
from datetime import timedelta
import logging
from typing import Any

from bleak.backends.device import BLEDevice

from homeassistant.components import bluetooth
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from .const import CONF_ADDRESS, DOMAIN, DP_BALANCE_STATUS
from .decoder import decode_dp206
from .tuya_ble import (
    ParksideTuyaBleClient,
    TuyaBleError,
    find_ble_advertisement_for_uuid,
)

_LOGGER = logging.getLogger(__name__)


class ParksideBmsCoordinator(DataUpdateCoordinator[dict[int, Any]]):
    """Manage on-demand or periodic BLE reads from a Parkside Smart Battery.

    Uses Home Assistant's Bluetooth stack so connections automatically route
    through ESPHome Bluetooth Proxies or local BlueZ adapters, and automatically
    matches/heals the battery's BLE MAC address by decrypting its Tuya UUID
    from BLE advertisements.
    """

    def __init__(
        self,
        hass: HomeAssistant,
        entry: ConfigEntry,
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
            name=f"{DOMAIN}_{device_id}",
            update_interval=update_interval,
        )
        self.entry = entry
        self.address = address.strip().upper()
        self.device_name = name
        self.poll_interval = poll_interval
        self.client = ParksideTuyaBleClient(device_id, uuid, local_key)
        self._lock = asyncio.Lock()
        self.data = {}

    def _persist_discovered_address(self, new_address: str) -> None:
        """Persist an auto-discovered or healed BLE MAC into the config entry."""
        normalized = new_address.strip().upper()
        if not normalized or normalized == self.address:
            return
        old = self.address or "(unset)"
        _LOGGER.info(
            "Auto-matched Parkside battery %s (uuid=%s) to BLE MAC %s (was %s)",
            self.device_name,
            self.client.uuid,
            normalized,
            old,
        )
        self.address = normalized
        if self.entry.data.get(CONF_ADDRESS, "").upper() != normalized:
            self.hass.config_entries.async_update_entry(
                self.entry,
                data={**self.entry.data, CONF_ADDRESS: normalized},
            )

    def resolve_ble_device(self) -> tuple[BLEDevice | None, str | None]:
        """Resolve a connectable BLEDevice (by decrypted UUID first, then MAC).

        Returns (ble_device, diagnostic_error_message).
        """
        conn_adv, passive_adv = find_ble_advertisement_for_uuid(
            self.hass, self.client.uuid
        )
        if conn_adv is not None:
            self._persist_discovered_address(conn_adv.address)
            if conn_adv.is_bound is False:
                return (
                    None,
                    f"Battery {self.device_name} ({conn_adv.address}) is advertising "
                    "in unbound factory pairing mode. Pair it in the Tuya/Smart Life "
                    "app first, then run Reconfigure to refresh its local_key.",
                )
            ble_device = conn_adv.ble_device or bluetooth.async_ble_device_from_address(
                self.hass, conn_adv.address, connectable=True
            )
            if ble_device is not None:
                return ble_device, None

        if passive_adv is not None:
            self._persist_discovered_address(passive_adv.address)
            return (
                None,
                f"Battery {self.device_name} ({passive_adv.address}) is visible on "
                f"passive scanner '{passive_adv.source}' only. Enable 'active: true' "
                "under 'bluetooth_proxy:' in your ESPHome proxy configuration.",
            )

        if self.address:
            ble_device = bluetooth.async_ble_device_from_address(
                self.hass, self.address, connectable=True
            )
            if ble_device is not None:
                return ble_device, None

            passive_info = bluetooth.async_last_service_info(
                self.hass, self.address, connectable=False
            )
            if passive_info is not None:
                return (
                    None,
                    f"Battery {self.device_name} ({self.address}) is visible on "
                    f"passive scanner '{passive_info.source}' only. Enable 'active: true' "
                    "under 'bluetooth_proxy:' in your ESPHome proxy configuration.",
                )

        target_label = self.address or f"uuid={self.client.uuid}"
        return (
            None,
            f"Battery {self.device_name} ({target_label}) is not currently advertising "
            "(asleep or out of range). Press the battery button to wake it, then press Read Now.",
        )

    def _fresh_ble_device_callback(self, fallback: BLEDevice) -> BLEDevice:
        """Return the latest BLEDevice handle for bleak-retry-connector retries."""
        ble_device, _ = self.resolve_ble_device()
        return ble_device or fallback

    async def _async_update_data(self) -> dict[int, Any]:
        """Connect, read all DPs, merge with last known data, and disconnect."""
        async with self._lock:
            ble_device, diag_err = self.resolve_ble_device()
            if ble_device is None:
                # Keep previous data if battery is simply asleep and unreachable.
                if self.data:
                    _LOGGER.debug(
                        "Battery %s (%s) unavailable (%s); keeping cached values",
                        self.device_name,
                        self.address or self.client.uuid,
                        diag_err,
                    )
                    return self.data
                raise UpdateFailed(
                    diag_err
                    or f"Parkside battery {self.address or self.client.uuid} is not reachable via BLE"
                )

            try:
                new_dps = await self.client.poll(
                    ble_device,
                    ble_device_callback=lambda: self._fresh_ble_device_callback(
                        ble_device
                    ),
                )
            except (TuyaBleError, Exception) as err:  # noqa: BLE001
                if self.data:
                    _LOGGER.warning(
                        "Failed to poll %s (%s): %s; keeping cached values",
                        self.device_name,
                        ble_device.address,
                        err or type(err).__name__,
                    )
                    return self.data
                raise UpdateFailed(
                    f"Error reading Parkside battery {self.device_name} "
                    f"({ble_device.address}): {err or type(err).__name__}"
                ) from err

            if not new_dps:
                if self.data:
                    return self.data
                raise UpdateFailed(
                    f"Connected to {self.device_name} ({ble_device.address}) "
                    "but received no DP reports"
                )

            merged = dict(self.data)
            merged.update(new_dps)
            return merged

    async def async_write_dp(self, dp_id: int, dp_type: int, value: Any) -> None:
        """Write a single DP to the battery over BLE."""
        async with self._lock:
            ble_device, diag_err = self.resolve_ble_device()
            if ble_device is None:
                raise UpdateFailed(
                    diag_err
                    or f"Parkside battery {self.address or self.client.uuid} is not reachable via BLE"
                )
            await self.client.write_dp(
                ble_device,
                dp_id,
                dp_type,
                value,
                ble_device_callback=lambda: self._fresh_ble_device_callback(ble_device),
            )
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
