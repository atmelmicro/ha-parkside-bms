"""Constants for the Parkside X20V Smart BMS integration."""
from __future__ import annotations

DOMAIN = "parkside_bms"
DATA_TUYA_CACHE = f"{DOMAIN}_tuya_cache"

CONF_ADDRESS = "address"
CONF_DEVICE_ID = "device_id"
CONF_UUID = "uuid"
CONF_LOCAL_KEY = "local_key"
CONF_POLL_INTERVAL = "poll_interval"
CONF_CONNECTION_MODE = "connection_mode"
CONF_PRODUCT_ID = "product_id"
CONF_USER_CODE = "user_code"

DEFAULT_POLL_INTERVAL = 0  # 0 = event-driven / on-demand (lowest standby drain)

# Connection modes
CONNECTION_MODE_SMART = "smart"  # Auto-connect on wake; stay live while charging/balancing; disconnect when idle after full snapshot
CONNECTION_MODE_PERSISTENT = "persistent"  # Stay connected like the phone app whenever battery is awake
CONNECTION_MODE_MANUAL = "manual"  # Only connect on Read Now button or poll_interval
DEFAULT_CONNECTION_MODE = CONNECTION_MODE_SMART

# Cooldown between automatic idle snapshots in smart mode (seconds)
SMART_IDLE_COOLDOWN_SECONDS = 90.0
AUTO_RECONNECT_BACKOFF_SECONDS = 15.0

# Tuya Device Sharing QR Login constants (same public client as HA Core Tuya integration)
TUYA_CLIENT_ID = "HA_3y9q4ak7g4ephrvke"
TUYA_SCHEMA = "haauthorize"

# Tuya BLE GATT & Advertisement UUIDs
TUYA_ADV_SERVICE_UUID = "0000a201-0000-1000-8000-00805f9b34fb"
TUYA_MANUFACTURER_ID = 0x07D0
TUYA_SERVICE_UUID = "00001910-0000-1000-8000-00805f9b34fb"
TUYA_NOTIFY_CHAR_UUID = "00002b10-0000-1000-8000-00805f9b34fb"
TUYA_WRITE_CHAR_UUID = "00002b11-0000-1000-8000-00805f9b34fb"

# Known Parkside Smart Battery Tuya Product IDs
KNOWN_PRODUCT_IDS: dict[str, str] = {
    "z5ztlw3k": "PAPS 204 A1 (4Ah)",
    "ajrhf1aj": "PAPS 208 A1 (8Ah)",
    "r04rvmaq": "Smart Battery 20V / 8Ah",
}

# Custom BMS ADC scale factor (12-bit muxed ADC, ~33.29V full scale)
ADC_SCALE_V = 0.008127
ADC_SCALE_MV = 8.127

# Stock Parkside DPs
DP_CHARGE_CURRENT = 2
DP_PACK_VOLTAGE = 3
DP_CHARGE_CYCLES = 8
DP_DISCHARGE_CYCLES = 9
DP_PEAK_CURRENT_EVENTS = 10
DP_TEMPERATURE = 11
DP_UPPER_TEMP_SWITCH = 12
DP_USE_TIME = 14
DP_RUNTIME_TOTAL = 15
DP_BATTERY_PERCENTAGE = 16
DP_MODEL = 19
DP_FAULT_BITMAP = 21
DP_SECURITY_SWITCH = 22
DP_DISCHARGE_CURRENT = 101
DP_WORK_STATUS = 102
DP_SHORT_CIRCUIT_EVENTS = 113
DP_OVERCURRENT_EVENTS = 114
DP_IDENTIFY = 115
DP_LOW_VOLTAGE_CUTOFF = 116
DP_MAX_DISCHARGE_CURRENT = 117

# Custom HP201202 BMS firmware DPs
DP_CELL_1 = 201
DP_CELL_2 = 202
DP_CELL_3 = 203
DP_CELL_4 = 204
DP_CELL_5 = 205
DP_BALANCE_STATUS = 206

# Core telemetry DPs we wait for before finishing a snapshot (ensures all 5 cells arrive)
CORE_TELEMETRY_DPS: frozenset[int] = frozenset(
    {
        DP_PACK_VOLTAGE,
        DP_BATTERY_PERCENTAGE,
        DP_CELL_1,
        DP_CELL_2,
        DP_CELL_3,
        DP_CELL_4,
        DP_CELL_5,
        DP_BALANCE_STATUS,
    }
)

WORK_STATUS_MAP: dict[int, str] = {
    0: "charging",
    1: "full",
    2: "standby",
    3: "discharging",
}

PLATFORMS = ["sensor", "binary_sensor", "switch", "button"]
