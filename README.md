# Parkside X20V Smart BMS — Home Assistant Integration (HACS)

Custom Home Assistant integration for **Parkside X20V Performance Smart Batteries** running the custom `HP201202` BMS telemetry firmware (`DP 201–206`), with full support for **ESPHome Bluetooth Proxies** and local BlueZ adapters.

## Features
- **One-scan QR Pairing & Auto MAC Matching:**
  - Built-in Tuya / Smart Life QR code login directly in Home Assistant (no Tuya IoT Developer Cloud account or manual key extraction scripts required).
  - Cryptographically decrypts every Tuya BLE advertisement (`0xA201` + `0x07D0`) to its exact `uuid`, automatically matching each battery to its Bluetooth MAC address — even when multiple `TY` devices are nearby or if a battery was asleep during setup.
  - Live BLE handshake verification during setup, passive-only ESPHome proxy detection (`active: true` check), instant auth/disconnect diagnostics, and **Reconfigure** support.
  - Automatically surfaces additional batteries in your Tuya account as 1-click **Discovered** cards after a single QR scan.
- **100% Local BLE Communication:** Tuya cloud is only queried once during QR setup to retrieve local keys; all reads and writes run locally over Bluetooth.
- **ESPHome Bluetooth Proxy compatible** via Home Assistant's `bluetooth` stack + `bleak-retry-connector` (with GATT service cache, proxy write pacing, and automatic retries).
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

## ESPHome Bluetooth Proxy Requirement
Make sure active GATT connections are enabled on your ESPHome proxy:
```yaml
bluetooth_proxy:
  active: true
```

## Installation via HACS
1. Open **HACS** in Home Assistant.
2. Click the **⋮** menu (top right) → **Custom repositories**.
3. Add `https://github.com/atmelmicro/ha-parkside-bms` with category **Integration**.
4. Install **Parkside X20V Smart BMS** and restart Home Assistant.
5. Go to **Settings → Devices & Services → Add Integration → Parkside X20V Smart BMS**.
6. Choose **Link Tuya / Smart Life account (QR code — recommended)**, enter your User Code (found in Smart Life / Tuya app under *Me → Settings → Account and Security → User Code*), scan the QR code, and select your battery!
   - Press the button on your battery to wake it for live handshake verification, or check **Skip live BLE connection test** to add it while asleep (its MAC will auto-bind the first time it wakes).
   - If you have multiple Parkside batteries, the remaining ones will immediately appear as 1-click **Discovered** cards.
   - Manual credential entry (with a live BLE device picker) is also available, and existing entries can be updated anytime via **⋮ → Reconfigure**.
