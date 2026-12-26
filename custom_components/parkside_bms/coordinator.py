"""DataUpdateCoordinator for Parkside X20V Smart BMS."""
from __future__ import annotations

import asyncio
from collections.abc import Callable
from datetime import timedelta
import logging
import time
from typing import Any

from bleak.backends.device import BLEDevice

from homeassistant.components import bluetooth
from homeassistant.components.bluetooth import (
    BluetoothCallbackMatcher,
    BluetoothChange,
    BluetoothScanningMode,
    BluetoothServiceInfoBleak,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.storage import Store
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from .const import (
    AUTO_RECONNECT_BACKOFF_SECONDS,
    CONF_ADDRESS,
    CONNECTION_MODE_MANUAL,
    CONNECTION_MODE_PERSISTENT,
    CONNECTION_MODE_SMART,
    CORE_TELEMETRY_DPS,
    DEFAULT_CONNECTION_MODE,
    DOMAIN,
    DP_BALANCE_STATUS,
    DP_WORK_STATUS,
    SMART_IDLE_COOLDOWN_SECONDS,
    TUYA_ADV_SERVICE_UUID,
)
from .decoder import decode_dp206
from .tuya_ble import (
    FUN_SENDER_DEVICE_STATUS,
    FUN_SENDER_DPS,
    ParksideTuyaBleClient,
    TuyaBleError,
    encode_dp_value,
    find_ble_advertisement_for_uuid,
    parse_tuya_ble_advertisement,
)

_LOGGER = logging.getLogger(__name__)
STORAGE_VERSION = 1


class ParksideBmsCoordinator(DataUpdateCoordinator[dict[int, Any]]):
    """Manage phone-like auto-connect, live DP streaming, and on-demand BLE reads.

    - Listens passively for the battery's BLE advertisements and connects
      automatically the moment it wakes up (in Smart or Persistent mode).
    - Streams every DP to Home Assistant entities live as it arrives.
    - Waits until all 5 cell voltages + pack voltage + SoC + DP 206 arrive so
      cells never stay stuck on Unknown after a noisy proxy burst.
    - Persists last-known readings across Home Assistant restarts.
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
        connection_mode: str = DEFAULT_CONNECTION_MODE,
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
        self.connection_mode = connection_mode
        self.client = ParksideTuyaBleClient(device_id, uuid, local_key)
        self._lock = asyncio.Lock()
        self.data: dict[int, Any] = {}

        # Live connection / radio diagnostics
        self.is_ble_connected: bool = False
        self.last_rssi: int | None = None
        self.ble_source: str | None = None

        # Background auto-connect / streaming state
        self._stop_event = asyncio.Event()
        self._unsub_ble: Callable[[], None] | None = None
        self._session_task: asyncio.Task[None] | None = None
        self._command_queue: asyncio.Queue[
            tuple[int, bytes, asyncio.Future[None] | None]
        ] = asyncio.Queue()
        self._last_idle_snapshot: float = 0.0
        self._last_auto_failure: float = 0.0

        # Persistent cache so cell voltages survive HA restarts while battery sleeps
        self._store: Store[dict[str, Any]] = Store(
            hass, STORAGE_VERSION, f"{DOMAIN}_{device_id}"
        )

    async def async_start(self) -> None:
        """Restore cached sensor readings and start BLE wake-up listener."""
        cached = await self._store.async_load()
        if isinstance(cached, dict) and cached:
            restored: dict[int, Any] = {}
            for k, v in cached.items():
                try:
                    restored[int(k)] = v
                except (ValueError, TypeError):
                    continue
            if restored:
                self.data = restored
                _LOGGER.debug(
                    "Restored %d cached DPs for %s from storage",
                    len(restored),
                    self.device_name,
                )

        # Register Bluetooth callback for instant phone-like wake-up detection
        self._unsub_ble = bluetooth.async_register_callback(
            self.hass,
            self._on_ble_advertisement,
            BluetoothCallbackMatcher(
                connectable=True,
                service_data_uuid=TUYA_ADV_SERVICE_UUID,
            ),
            BluetoothScanningMode.ACTIVE,
        )

    async def async_stop(self) -> None:
        """Stop Bluetooth callbacks, close any active BLE session, and flush cache."""
        self._stop_event.set()
        if self._unsub_ble is not None:
            self._unsub_ble()
            self._unsub_ble = None
        if self._session_task is not None and not self._session_task.done():
            self._session_task.cancel()
            try:
                await self._session_task
            except asyncio.CancelledError:
                pass
        if self.data:
            await self._store.async_save({str(k): v for k, v in self.data.items()})

    @callback
    def _schedule_cache_save(self) -> None:
        """Debounce saving latest DPs to HA storage."""
        self._store.async_delay_save(
            lambda: {str(k): v for k, v in self.data.items()},
            delay=5.0,
        )

    @callback
    def _on_live_dps(self, new_dps: dict[int, Any]) -> None:
        """Merge incoming DPs and push live updates to Home Assistant immediately."""
        if not new_dps:
            return
        merged = dict(self.data)
        merged.update(new_dps)
        self.async_set_updated_data(merged)
        self._schedule_cache_save()

    @callback
    def _on_connected_changed(self, connected: bool) -> None:
        """Update BLE connection state for diagnostic entities."""
        if self.is_ble_connected != connected:
            self.is_ble_connected = connected
            self.async_update_listeners()

    def _should_keep_alive(self, session_dps: dict[int, Any]) -> bool:
        """Decide whether to stay connected after receiving a full snapshot."""
        if self._stop_event.is_set():
            return False
        if self.connection_mode == CONNECTION_MODE_PERSISTENT:
            return True
        if self.connection_mode == CONNECTION_MODE_SMART:
            merged = {**self.data, **session_dps}
            # Stay live while charging (0), discharging (3), or actively balancing!
            work_status = merged.get(DP_WORK_STATUS)
            if work_status in (0, 3):
                return True
            raw_206 = merged.get(DP_BALANCE_STATUS)
            if raw_206 is not None and decode_dp206(raw_206)["balancing_active"]:
                return True
        return False

    @callback
    def _on_ble_advertisement(
        self,
        service_info: BluetoothServiceInfoBleak,
        _change: BluetoothChange,
    ) -> None:
        """Handle live BLE advertisements from HA Bluetooth / ESPHome proxies."""
        if self._stop_event.is_set():
            return
        adv = parse_tuya_ble_advertisement(service_info)
        if adv is None:
            return

        uuid_match = bool(
            adv.uuid and adv.uuid.lower() == self.client.uuid.lower()
        )
        addr_match = bool(
            not adv.uuid and self.address and adv.address == self.address
        )
        if not (uuid_match or addr_match):
            return

        self._persist_discovered_address(adv.address)
        rssi_changed = adv.rssi != self.last_rssi
        self.last_rssi = adv.rssi
        self.ble_source = adv.source
        if rssi_changed:
            self.async_update_listeners()

        if self.connection_mode == CONNECTION_MODE_MANUAL:
            return
        if self._session_task is not None and not self._session_task.done():
            return
        if self._lock.locked():
            return

        now = time.monotonic()
        if now - self._last_auto_failure < AUTO_RECONNECT_BACKOFF_SECONDS:
            return
        if (
            self.connection_mode == CONNECTION_MODE_SMART
            and now - self._last_idle_snapshot < SMART_IDLE_COOLDOWN_SECONDS
            and CORE_TELEMETRY_DPS.issubset(self.data.keys())
        ):
            return

        ble_device = adv.ble_device or bluetooth.async_ble_device_from_address(
            self.hass, adv.address, connectable=True
        )
        if ble_device is None:
            return

        _LOGGER.debug(
            "Battery %s (%s, %s dBm via %s) woke up; auto-connecting (%s mode)",
            self.device_name,
            adv.address,
            adv.rssi,
            adv.source,
            self.connection_mode,
        )
        self._session_task = self.hass.async_create_task(
            self._async_run_background_session(ble_device)
        )

    async def _async_run_background_session(self, ble_device: BLEDevice) -> None:
        """Run an automatic live/smart BLE session triggered by battery wake-up."""
        async with self._lock:
            if self._stop_event.is_set():
                return
            try:
                session_dps = await self.client.poll(
                    ble_device,
                    ble_device_callback=lambda: self._fresh_ble_device_callback(
                        ble_device
                    ),
                    on_dps=self._on_live_dps,
                    on_connected=self._on_connected_changed,
                    keep_alive=self._should_keep_alive,
                    command_queue=self._command_queue,
                    stop_event=self._stop_event,
                    listen_timeout=24.0,
                )
                if session_dps and CORE_TELEMETRY_DPS.issubset(
                    (self.data | session_dps).keys()
                ):
                    self._last_idle_snapshot = time.monotonic()
            except asyncio.CancelledError:
                raise
            except (TuyaBleError, Exception) as err:  # noqa: BLE001
                self._last_auto_failure = time.monotonic()
                _LOGGER.debug(
                    "Auto-connect session for %s (%s) ended/failed: %s",
                    self.device_name,
                    ble_device.address,
                    err or type(err).__name__,
                )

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
            self.last_rssi = conn_adv.rssi
            self.ble_source = conn_adv.source
            if conn_adv.is_bound is False:
                _LOGGER.debug(
                    "Battery %s (%s) advertises unbound flag (0x00); attempting BLE connection anyway",
                    self.device_name,
                    conn_adv.address,
                )
            ble_device = conn_adv.ble_device or bluetooth.async_ble_device_from_address(
                self.hass, conn_adv.address, connectable=True
            )
            if ble_device is not None:
                return ble_device, None

        if passive_adv is not None:
            self._persist_discovered_address(passive_adv.address)
            self.last_rssi = passive_adv.rssi
            self.ble_source = passive_adv.source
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
        """Handle manual Read Now or scheduled poll_interval refresh."""
        # If a live BLE session is already connected, request fresh DPs on it immediately!
        if self.is_ble_connected:
            fut: asyncio.Future[None] = self.hass.loop.create_future()
            self._command_queue.put_nowait((FUN_SENDER_DEVICE_STATUS, b"", fut))
            try:
                await asyncio.wait_for(fut, timeout=5.0)
            except Exception as err:  # noqa: BLE001
                _LOGGER.debug("Live status refresh failed: %s", err)
            return self.data

        # Bypass idle cooldown on explicit Read Now / scheduled poll
        self._last_idle_snapshot = 0.0
        self._last_auto_failure = 0.0

        async with self._lock:
            ble_device, diag_err = self.resolve_ble_device()
            if ble_device is None:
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
                    on_dps=self._on_live_dps,
                    on_connected=self._on_connected_changed,
                    keep_alive=None,  # Explicit poll returns once full snapshot arrives
                    stop_event=self._stop_event,
                    listen_timeout=24.0,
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

            if not new_dps and not self.data:
                raise UpdateFailed(
                    f"Connected to {self.device_name} ({ble_device.address}) "
                    "but received no DP reports"
                )

            merged = dict(self.data)
            merged.update(new_dps)
            if CORE_TELEMETRY_DPS.issubset(merged.keys()):
                self._last_idle_snapshot = time.monotonic()
            self._schedule_cache_save()
            return merged

    async def async_write_dp(self, dp_id: int, dp_type: int, value: Any) -> None:
        """Write a single DP to the battery over BLE (uses live session if open)."""
        if self.is_ble_connected:
            payload = encode_dp_value(dp_id, dp_type, value)
            fut: asyncio.Future[None] = self.hass.loop.create_future()
            self._command_queue.put_nowait((FUN_SENDER_DPS, payload, fut))
            await asyncio.wait_for(fut, timeout=8.0)
            if dp_id != 115:
                updated = dict(self.data)
                updated[dp_id] = value
                self.async_set_updated_data(updated)
                self._schedule_cache_save()
            return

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
                self._schedule_cache_save()

    @property
    def dp206(self) -> dict[str, Any] | None:
        """Return decoded DP 206 balancing/status dict, if received."""
        raw = self.data.get(DP_BALANCE_STATUS)
        if raw is None:
            return None
        return decode_dp206(raw)
