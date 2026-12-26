# Parkside X20V Smart BMS — Home Assistant Integration (HACS)

Custom Home Assistant integration for **Parkside X20V Performance Smart Batteries** running the custom `HP201202` BMS telemetry firmware (`DP 201–206`), with full support for **ESPHome Bluetooth Proxies** and local BlueZ adapters.

## Features
- **Self-contained Tuya BLE v3 client** (no external `ha_tuya_ble` fork needed).
- **ESPHome Bluetooth Proxy compatible** via Home Assistant's `bluetooth` stack + `bleak-retry-connector`.
- **On-demand or periodic polling** (`poll_interval = 0` by default to keep battery standby drain near zero; use the **Read Now** button or an automation to poll).
- **Full Custom BMS Decoding (`DP 201–206`):**
  - Individual cell voltages (`DP 201–205 × 0.008127 V`)
  - Pack voltage (`DP 3 × 0.008127 V`)
  - Live cell Delta-V (`mV`) with signed/unsigned `int32` safety
  - Active balancing cells text (`C1..C5` / `None`)
  - `Balancing Active` binary sensor (`flags & 0x80`)
  - `Cell Imbalance Lockout Fault` binary sensor (`flags & 0x40`)
  - Optional per-cell balancing binary sensors (`C1..C5`)
- **Stock Parkside DPs:** Battery %, Temperature, Charge/Discharge Current, Work Status, Charge/Discharge Cycles, Peak/Short-Circuit/Overcurrent counters, Session Use Time, Total Runtime, Model, Low-Voltage Cutoff, Max Discharge Current, Fault Bitmap, Overheat Alarm switch, Safety Lock switch, and Identify (Flash LEDs) button.

## Supported Product IDs
- `z5ztlw3k` — PAPS 204 A1 (4 Ah)
- `ajrhf1aj` — PAPS 208 A1 (8 Ah)
- `r04rvmaq` — Smart Battery 20V / 8 Ah

## Installation via HACS (Marketplace)
1. Open **HACS / Marketplace** in Home Assistant.
2. Click the **⋮** menu (top right) → **Custom repositories**.
3. Add your GitHub repo URL (e.g. `https://github.com/<you>/ha-parkside-bms`) with category **Integration**.
4. Install **Parkside X20V Smart BMS** and restart Home Assistant.
5. Go to **Settings → Devices & Services → Add Integration → Parkside X20V Smart BMS**.
6. Enter:
   - **Name**
   - **Bluetooth MAC Address** (visible in ESPHome Proxy logs / nRF Connect / `bluetoothctl`)
   - **Tuya Device ID**, **UUID**, and **Local Key**
   - **Poll Interval** (`0` = manual/on-demand only via the **Read Now** button)
