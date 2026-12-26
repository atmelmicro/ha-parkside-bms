"""Config flow for Parkside X20V Smart BMS."""
from __future__ import annotations

import logging
import re
from typing import Any

from tuya_sharing import LoginControl, Manager
import voluptuous as vol

from homeassistant import config_entries
from homeassistant.components import bluetooth
from homeassistant.components.bluetooth import BluetoothServiceInfoBleak
from homeassistant.const import CONF_NAME
from homeassistant.core import HomeAssistant, callback
from homeassistant.data_entry_flow import FlowResult
from homeassistant.helpers import selector

from .const import (
    CONF_ADDRESS,
    CONF_CONNECTION_MODE,
    CONF_DEVICE_ID,
    CONF_LOCAL_KEY,
    CONF_POLL_INTERVAL,
    CONF_PRODUCT_ID,
    CONF_USER_CODE,
    CONF_UUID,
    CONNECTION_MODE_MANUAL,
    CONNECTION_MODE_PERSISTENT,
    CONNECTION_MODE_SMART,
    DATA_TUYA_CACHE,
    DEFAULT_CONNECTION_MODE,
    DEFAULT_POLL_INTERVAL,
    DOMAIN,
    KNOWN_PRODUCT_IDS,
    TUYA_CLIENT_ID,
    TUYA_SCHEMA,
)
from .tuya_ble import (
    ParksideTuyaBleClient,
    TuyaBleAdvertisement,
    TuyaBleAuthError,
    TuyaBleConnectionError,
    TuyaBleTimeoutError,
    find_ble_advertisement_for_uuid,
    get_tuya_ble_advertisements,
    parse_tuya_ble_advertisement,
)

_LOGGER = logging.getLogger(__name__)

CONF_SKIP_TEST = "skip_test"
AUTO_MAC_OPTION = "__auto__"

_MAC_RE = re.compile(r"^[0-9A-F]{2}(:[0-9A-F]{2}){5}$")
_PARKSIDE_KEYWORDS = ("parkside", "paps", "akumul", "x20v", "smart battery")


def _is_parkside_battery(dev: dict[str, Any]) -> bool:
    """Return True if a Tuya cloud device looks like a Parkside Smart Battery."""
    pid = str(dev.get(CONF_PRODUCT_ID) or "").lower()
    if pid in KNOWN_PRODUCT_IDS:
        return True
    if str(dev.get("category") or "").lower() == "dcb":
        return True
    text = f"{dev.get(CONF_NAME, '')} {dev.get('product_name', '')}".lower()
    return any(kw in text for kw in _PARKSIDE_KEYWORDS)


def _fetch_tuya_devices_sync(
    user_code: str,
    terminal_id: str,
    endpoint: str,
    token_info: dict[str, Any],
) -> list[dict[str, Any]]:
    """Fetch devices and local BLE credentials via tuya-device-sharing-sdk."""
    manager = Manager(
        TUYA_CLIENT_ID,
        user_code,
        terminal_id,
        endpoint,
        token_response=token_info,
    )
    manager.update_device_cache()

    devices: list[dict[str, Any]] = []
    for dev in manager.device_map.values():
        device_id = getattr(dev, "id", None)
        uuid = getattr(dev, "uuid", None)
        local_key = getattr(dev, "local_key", None)
        if not (device_id and uuid and local_key):
            continue
        product_id = getattr(dev, "product_id", None) or ""
        product_name = getattr(dev, "product_name", None) or ""
        name = getattr(dev, "name", None) or KNOWN_PRODUCT_IDS.get(
            product_id, f"Parkside Battery ({device_id[-4:]})"
        )
        devices.append(
            {
                CONF_DEVICE_ID: str(device_id).strip(),
                CONF_UUID: str(uuid).strip(),
                CONF_LOCAL_KEY: str(local_key).strip(),
                CONF_PRODUCT_ID: str(product_id).strip(),
                CONF_NAME: str(name).strip(),
                "product_name": str(product_name).strip(),
                "category": str(getattr(dev, "category", None) or "").strip(),
            }
        )

    devices.sort(
        key=lambda d: (0 if _is_parkside_battery(d) else 1, d[CONF_NAME].lower())
    )
    return devices


def _describe_ble_status(
    hass: HomeAssistant, uuid: str
) -> tuple[str, TuyaBleAdvertisement | None, str]:
    """Return (status_label, connectable_adv, status_code) for a Tuya UUID."""
    conn_adv, passive_adv = find_ble_advertisement_for_uuid(hass, uuid)
    if conn_adv is not None:
        rssi = f"{conn_adv.rssi} dBm" if conn_adv.rssi is not None else "n/a"
        if conn_adv.is_bound is False:
            return (
                f"BLE found (pairing mode): {conn_adv.address} ({rssi})",
                conn_adv,
                "unbound",
            )
        return (
            f"BLE ready: {conn_adv.address} ({rssi})",
            conn_adv,
            "ready",
        )
    if passive_adv is not None:
        return (
            f"Passive proxy only: {passive_adv.address} (enable active: true!)",
            None,
            "passive",
        )
    return ("Asleep / not advertising (will auto-detect MAC)", None, "asleep")


def _build_ble_picker_options(
    hass: HomeAssistant, current_address: str = ""
) -> list[selector.SelectOptionDict]:
    """Build dropdown options of nearby Tuya BLE devices for manual/reconfigure flows."""
    options: list[selector.SelectOptionDict] = [
        selector.SelectOptionDict(
            value=AUTO_MAC_OPTION,
            label="Auto-detect MAC from Tuya UUID (recommended)",
        )
    ]
    connectable, passive_only = get_tuya_ble_advertisements(hass)
    seen: set[str] = set()

    for adv in connectable:
        seen.add(adv.address)
        rssi = f"{adv.rssi} dBm" if adv.rssi is not None else "n/a"
        parts = [adv.address, rssi]
        if adv.uuid:
            parts.append(f"uuid={adv.uuid}")
        if adv.product_id:
            parts.append(f"pid={adv.product_id}")
        if adv.is_bound is False:
            parts.append("UNBOUND")
        options.append(
            selector.SelectOptionDict(value=adv.address, label=" | ".join(parts))
        )

    for adv in passive_only:
        seen.add(adv.address)
        rssi = f"{adv.rssi} dBm" if adv.rssi is not None else "n/a"
        parts = [adv.address, rssi, "PASSIVE ONLY (enable active: true)"]
        if adv.uuid:
            parts.append(f"uuid={adv.uuid}")
        options.append(
            selector.SelectOptionDict(value=adv.address, label=" | ".join(parts))
        )

    cur = current_address.strip().upper()
    if cur and cur not in seen:
        options.append(
            selector.SelectOptionDict(
                value=cur, label=f"{cur} (currently configured, asleep)"
            )
        )
    return options


async def _async_test_ble_handshake(
    hass: HomeAssistant,
    address: str,
    device_id: str,
    uuid: str,
    local_key: str,
) -> tuple[str, str | None, str]:
    """Test BLE connection + Tuya handshake.

    Returns (resolved_address, error_key_or_none, detail_message).
    """
    resolved_address = address.strip().upper()
    ble_device = None

    # Prefer exact cryptographic UUID match over user-supplied MAC
    is_unbound_adv = False
    conn_adv, passive_adv = find_ble_advertisement_for_uuid(hass, uuid)
    if conn_adv is not None:
        resolved_address = conn_adv.address
        is_unbound_adv = conn_adv.is_bound is False
        ble_device = conn_adv.ble_device or bluetooth.async_ble_device_from_address(
            hass, conn_adv.address, connectable=True
        )
    elif passive_adv is not None:
        resolved_address = passive_adv.address
        return (
            resolved_address,
            "passive_scanner_only",
            f"Seen at {passive_adv.address} via '{passive_adv.source}', which is passive-only. "
            "Add 'active: true' under 'bluetooth_proxy:' in your ESPHome config.",
        )

    if ble_device is None and resolved_address:
        ble_device = bluetooth.async_ble_device_from_address(
            hass, resolved_address, connectable=True
        )
        if ble_device is None:
            passive_info = bluetooth.async_last_service_info(
                hass, resolved_address, connectable=False
            )
            if passive_info is not None:
                return (
                    resolved_address,
                    "passive_scanner_only",
                    f"Seen at {resolved_address} via '{passive_info.source}', which is passive-only. "
                    "Add 'active: true' under 'bluetooth_proxy:' in your ESPHome config.",
                )

    if ble_device is None:
        target = resolved_address or f"uuid={uuid}"
        return (
            resolved_address,
            "device_asleep",
            f"Battery ({target}) is not currently advertising. Press the button on the battery to wake it, "
            "wait 2 seconds, and click Submit — or enable 'Skip live BLE test' to save now.",
        )

    unbound_hint = (
        " (Battery is advertising unbound/pairing flag 0x00 — if you long-pressed the button, "
        "wait for pairing mode to stop and short-press only, or open/re-pair it once in the Tuya/Smart Life app.)"
        if is_unbound_adv
        else ""
    )

    client = ParksideTuyaBleClient(device_id, uuid, local_key)
    try:
        await client.test_connection(ble_device)
    except TuyaBleAuthError as err:
        return (resolved_address, "auth_failed", f"{err}{unbound_hint}")
    except TuyaBleTimeoutError as err:
        return (
            resolved_address,
            "device_unbound" if is_unbound_adv else "ble_timeout",
            f"{err}{unbound_hint}",
        )
    except TuyaBleConnectionError as err:
        return (resolved_address, "cannot_connect", f"{err}{unbound_hint}")
    except Exception as err:  # noqa: BLE001
        _LOGGER.exception("Unexpected error during Parkside BLE connection test")
        return (
            resolved_address,
            "cannot_connect",
            f"{err or type(err).__name__}{unbound_hint}",
        )

    return (ble_device.address.upper(), None, "")


class ParksideBmsConfigFlow(config_entries.ConfigFlow, domain=DOMAIN):
    """Handle a config flow for Parkside X20V Smart BMS."""

    VERSION = 1

    def __init__(self) -> None:
        """Initialize flow state."""
        self._login_control = LoginControl()
        self._user_code: str = ""
        self._qr_token: str = ""
        self._discovered_device: dict[str, Any] | None = None

    def _get_cached_devices(self) -> list[dict[str, Any]]:
        """Return cached Tuya devices from this HA session."""
        return list(self.hass.data.get(DATA_TUYA_CACHE, []))

    def _get_unconfigured_cached_devices(self) -> list[dict[str, Any]]:
        """Return unconfigured Tuya devices (Parkside batteries first)."""
        configured = self._async_current_ids()
        remaining = [
            d
            for d in self._get_cached_devices()
            if d[CONF_DEVICE_ID] not in configured
        ]
        parkside_only = [d for d in remaining if _is_parkside_battery(d)]
        return parkside_only or remaining

    def _trigger_remaining_discoveries(self, just_added_device_id: str) -> None:
        """Surface any other unconfigured Parkside batteries as 1-click Discovered cards."""
        configured = set(self._async_current_ids()) | {just_added_device_id}
        for dev in self._get_cached_devices():
            if (
                _is_parkside_battery(dev)
                and dev[CONF_DEVICE_ID] not in configured
            ):
                self.hass.async_create_task(
                    self.hass.config_entries.flow.async_init(
                        DOMAIN,
                        context={"source": config_entries.SOURCE_INTEGRATION_DISCOVERY},
                        data=dict(dev),
                    )
                )

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> FlowResult:
        """Show setup method menu."""
        menu_options: dict[str, str] = {}
        if self._get_unconfigured_cached_devices():
            menu_options["tuya_select"] = "Add another battery from linked Tuya session"
        menu_options["tuya_qr"] = "Link Tuya / Smart Life account (QR code — recommended)"
        menu_options["manual"] = "Manual setup (BLE picker or credentials)"
        return self.async_show_menu(step_id="user", menu_options=menu_options)

    async def _async_request_qr(self, user_code: str) -> tuple[bool, dict[str, Any]]:
        """Request a Tuya QR login token in executor."""
        resp = await self.hass.async_add_executor_job(
            self._login_control.qr_code,
            TUYA_CLIENT_ID,
            TUYA_SCHEMA,
            user_code,
        )
        if resp.get("success") and resp.get("result", {}).get("qrcode"):
            self._user_code = user_code
            self._qr_token = resp["result"]["qrcode"]
            return True, resp
        return False, resp or {}

    async def async_step_tuya_qr(
        self, user_input: dict[str, Any] | None = None
    ) -> FlowResult:
        """Ask for Tuya / Smart Life User Code and request QR token."""
        errors: dict[str, str] = {}
        placeholders: dict[str, str] = {"msg": "", "code": ""}

        if user_input is not None:
            user_code = user_input[CONF_USER_CODE].strip()
            ok, resp = await self._async_request_qr(user_code)
            if ok:
                return await self.async_step_tuya_scan()
            errors["base"] = "qr_request_failed"
            placeholders = {
                "msg": str(resp.get("msg", "Unknown error")),
                "code": str(resp.get("code", "")),
            }

        schema = vol.Schema(
            {
                vol.Required(
                    CONF_USER_CODE,
                    default=(user_input or {}).get(CONF_USER_CODE, self._user_code),
                ): str,
            }
        )
        return self.async_show_form(
            step_id="tuya_qr",
            data_schema=schema,
            errors=errors,
            description_placeholders=placeholders,
        )

    async def async_step_tuya_scan(
        self, user_input: dict[str, Any] | None = None
    ) -> FlowResult:
        """Display QR code for Tuya / Smart Life app scan and fetch batteries."""
        errors: dict[str, str] = {}
        placeholders: dict[str, str] = {"msg": "", "code": ""}

        if user_input is not None:
            ok, info = await self.hass.async_add_executor_job(
                self._login_control.login_result,
                self._qr_token,
                TUYA_CLIENT_ID,
                self._user_code,
            )
            if ok and info:
                try:
                    devices = await self.hass.async_add_executor_job(
                        _fetch_tuya_devices_sync,
                        self._user_code,
                        info["terminal_id"],
                        info["endpoint"],
                        info,
                    )
                except Exception as err:  # noqa: BLE001
                    _LOGGER.exception("Failed fetching devices from Tuya account")
                    errors["base"] = "fetch_devices_failed"
                    placeholders = {"msg": str(err), "code": ""}
                else:
                    if not devices:
                        return self.async_abort(reason="no_tuya_devices")
                    self.hass.data[DATA_TUYA_CACHE] = devices
                    return await self.async_step_tuya_select()
            else:
                errors["base"] = "login_error"
                placeholders = {
                    "msg": str((info or {}).get("msg", "QR not confirmed yet")),
                    "code": str((info or {}).get("code", "")),
                }
                # Generate a fresh QR code for retry
                await self._async_request_qr(self._user_code)

        schema = vol.Schema(
            {
                vol.Optional("qr_code"): selector.QrCodeSelector(
                    selector.QrCodeSelectorConfig(
                        data=f"tuyaSmart--qrLogin?token={self._qr_token}",
                        scale=5,
                        error_correction_level=selector.QrErrorCorrectionLevel.QUARTILE,
                    )
                )
            }
        )
        return self.async_show_form(
            step_id="tuya_scan",
            data_schema=schema,
            errors=errors,
            description_placeholders=placeholders,
        )

    async def async_step_tuya_select(
        self, user_input: dict[str, Any] | None = None
    ) -> FlowResult:
        """Pick a Parkside battery fetched from Tuya and auto-match its BLE MAC."""
        candidates = self._get_unconfigured_cached_devices()
        if not candidates:
            return self.async_abort(reason="all_devices_configured")

        by_id = {d[CONF_DEVICE_ID]: d for d in candidates}
        errors: dict[str, str] = {}
        detail = ""

        if user_input is not None:
            selected_id = user_input[CONF_DEVICE_ID]
            dev = by_id[selected_id]
            name = (user_input.get(CONF_NAME) or "").strip() or dev[CONF_NAME]
            poll_interval = int(user_input.get(CONF_POLL_INTERVAL, DEFAULT_POLL_INTERVAL))
            skip_test = bool(user_input.get(CONF_SKIP_TEST, False))

            conn_adv, passive_adv = find_ble_advertisement_for_uuid(
                self.hass, dev[CONF_UUID]
            )
            matched_addr = (
                conn_adv.address
                if conn_adv is not None
                else (passive_adv.address if passive_adv is not None else "")
            )

            if not skip_test:
                matched_addr, err_key, detail = await _async_test_ble_handshake(
                    self.hass,
                    matched_addr,
                    dev[CONF_DEVICE_ID],
                    dev[CONF_UUID],
                    dev[CONF_LOCAL_KEY],
                )
                if err_key is not None:
                    errors["base"] = err_key

            if not errors:
                await self.async_set_unique_id(dev[CONF_DEVICE_ID])
                self._abort_if_unique_id_configured()
                self._trigger_remaining_discoveries(dev[CONF_DEVICE_ID])
                return self.async_create_entry(
                    title=name,
                    data={
                        CONF_NAME: name,
                        CONF_ADDRESS: matched_addr,
                        CONF_DEVICE_ID: dev[CONF_DEVICE_ID],
                        CONF_UUID: dev[CONF_UUID],
                        CONF_LOCAL_KEY: dev[CONF_LOCAL_KEY],
                        CONF_PRODUCT_ID: dev.get(CONF_PRODUCT_ID, ""),
                        CONF_POLL_INTERVAL: poll_interval,
                    },
                )

        options: list[selector.SelectOptionDict] = []
        for dev in candidates:
            badge, _, _ = _describe_ble_status(self.hass, dev[CONF_UUID])
            model_hint = KNOWN_PRODUCT_IDS.get(dev.get(CONF_PRODUCT_ID, ""), "")
            title = (
                f"{dev[CONF_NAME]} ({model_hint})"
                if model_hint and model_hint not in dev[CONF_NAME]
                else dev[CONF_NAME]
            )
            options.append(
                selector.SelectOptionDict(
                    value=dev[CONF_DEVICE_ID],
                    label=f"{title} — {badge}",
                )
            )

        default_dev_id = (user_input or {}).get(
            CONF_DEVICE_ID, candidates[0][CONF_DEVICE_ID]
        )
        schema = vol.Schema(
            {
                vol.Required(CONF_DEVICE_ID, default=default_dev_id): selector.SelectSelector(
                    selector.SelectSelectorConfig(
                        options=options,
                        mode=selector.SelectSelectorMode.DROPDOWN,
                    )
                ),
                vol.Optional(
                    CONF_NAME, default=(user_input or {}).get(CONF_NAME, "")
                ): str,
                vol.Optional(
                    CONF_POLL_INTERVAL,
                    default=(user_input or {}).get(
                        CONF_POLL_INTERVAL, DEFAULT_POLL_INTERVAL
                    ),
                ): vol.All(vol.Coerce(int), vol.Range(min=0, max=86400)),
                vol.Optional(
                    CONF_SKIP_TEST,
                    default=(user_input or {}).get(CONF_SKIP_TEST, False),
                ): bool,
            }
        )
        return self.async_show_form(
            step_id="tuya_select",
            data_schema=schema,
            errors=errors,
            description_placeholders={"detail": detail},
        )

    async def async_step_integration_discovery(
        self, discovery_info: dict[str, Any]
    ) -> FlowResult:
        """Handle 1-click discovery for additional Parkside batteries from QR login."""
        device_id = discovery_info[CONF_DEVICE_ID]
        await self.async_set_unique_id(device_id)
        self._abort_if_unique_id_configured()

        self._discovered_device = dict(discovery_info)
        self.context["title_placeholders"] = {
            "name": discovery_info[CONF_NAME],
        }
        return await self.async_step_discovery_confirm()

    async def async_step_bluetooth(
        self, discovery_info: BluetoothServiceInfoBleak
    ) -> FlowResult:
        """Handle Home Assistant Bluetooth discovery for recognized Parkside batteries."""
        adv = parse_tuya_ble_advertisement(discovery_info)
        if adv is None or not adv.uuid:
            return self.async_abort(reason="not_supported")

        # Abort if already configured by UUID or MAC
        for entry in self._async_current_entries():
            if (
                entry.data.get(CONF_UUID, "").lower() == adv.uuid.lower()
                or (
                    adv.address
                    and entry.data.get(CONF_ADDRESS, "").upper() == adv.address
                )
            ):
                return self.async_abort(reason="already_configured")

        # Only surface a discovery card if this UUID matches a known cached Tuya battery
        matched = next(
            (
                d
                for d in self._get_cached_devices()
                if d[CONF_UUID].lower() == adv.uuid.lower() and _is_parkside_battery(d)
            ),
            None,
        )
        if matched is None:
            return self.async_abort(reason="not_supported")

        await self.async_set_unique_id(matched[CONF_DEVICE_ID])
        self._abort_if_unique_id_configured()

        self._discovered_device = {**matched, CONF_ADDRESS: adv.address}
        self.context["title_placeholders"] = {"name": matched[CONF_NAME]}
        return await self.async_step_discovery_confirm()

    async def async_step_discovery_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> FlowResult:
        """Confirm adding a discovered Parkside battery."""
        assert self._discovered_device is not None
        dev = self._discovered_device
        errors: dict[str, str] = {}
        detail = ""

        badge, conn_adv, _ = _describe_ble_status(self.hass, dev[CONF_UUID])
        matched_addr = (
            conn_adv.address
            if conn_adv is not None
            else dev.get(CONF_ADDRESS, "")
        )

        if user_input is not None:
            name = (user_input.get(CONF_NAME) or "").strip() or dev[CONF_NAME]
            poll_interval = int(user_input.get(CONF_POLL_INTERVAL, DEFAULT_POLL_INTERVAL))
            skip_test = bool(user_input.get(CONF_SKIP_TEST, False))

            if not skip_test:
                matched_addr, err_key, detail = await _async_test_ble_handshake(
                    self.hass,
                    matched_addr,
                    dev[CONF_DEVICE_ID],
                    dev[CONF_UUID],
                    dev[CONF_LOCAL_KEY],
                )
                if err_key is not None:
                    errors["base"] = err_key

            if not errors:
                return self.async_create_entry(
                    title=name,
                    data={
                        CONF_NAME: name,
                        CONF_ADDRESS: matched_addr,
                        CONF_DEVICE_ID: dev[CONF_DEVICE_ID],
                        CONF_UUID: dev[CONF_UUID],
                        CONF_LOCAL_KEY: dev[CONF_LOCAL_KEY],
                        CONF_PRODUCT_ID: dev.get(CONF_PRODUCT_ID, ""),
                        CONF_POLL_INTERVAL: poll_interval,
                    },
                )

        schema = vol.Schema(
            {
                vol.Required(
                    CONF_NAME, default=(user_input or {}).get(CONF_NAME, dev[CONF_NAME])
                ): str,
                vol.Optional(
                    CONF_POLL_INTERVAL,
                    default=(user_input or {}).get(
                        CONF_POLL_INTERVAL, DEFAULT_POLL_INTERVAL
                    ),
                ): vol.All(vol.Coerce(int), vol.Range(min=0, max=86400)),
                vol.Optional(
                    CONF_SKIP_TEST,
                    default=(user_input or {}).get(CONF_SKIP_TEST, False),
                ): bool,
            }
        )
        return self.async_show_form(
            step_id="discovery_confirm",
            data_schema=schema,
            errors=errors,
            description_placeholders={
                "name": dev[CONF_NAME],
                "ble_status": badge,
                "detail": detail,
            },
        )

    async def async_step_manual(
        self, user_input: dict[str, Any] | None = None
    ) -> FlowResult:
        """Handle manual credential entry with live BLE device picker & verification."""
        errors: dict[str, str] = {}
        detail = ""

        if user_input is not None:
            raw_addr = str(user_input.get(CONF_ADDRESS, "")).strip()
            address = "" if raw_addr in ("", AUTO_MAC_OPTION) else raw_addr.upper()
            name = user_input[CONF_NAME].strip()
            device_id = user_input[CONF_DEVICE_ID].strip()
            uuid = user_input[CONF_UUID].strip()
            local_key = user_input[CONF_LOCAL_KEY].strip()
            poll_interval = int(user_input.get(CONF_POLL_INTERVAL, DEFAULT_POLL_INTERVAL))
            skip_test = bool(user_input.get(CONF_SKIP_TEST, False))

            if address and not _MAC_RE.match(address):
                errors[CONF_ADDRESS] = "invalid_mac"
            elif len(local_key) < 6:
                errors[CONF_LOCAL_KEY] = "invalid_local_key"
            else:
                if not address:
                    conn_adv, passive_adv = find_ble_advertisement_for_uuid(
                        self.hass, uuid
                    )
                    if conn_adv is not None:
                        address = conn_adv.address
                    elif passive_adv is not None:
                        address = passive_adv.address

                if not skip_test:
                    address, err_key, detail = await _async_test_ble_handshake(
                        self.hass, address, device_id, uuid, local_key
                    )
                    if err_key is not None:
                        errors["base"] = err_key

            if not errors:
                await self.async_set_unique_id(device_id)
                self._abort_if_unique_id_configured()
                return self.async_create_entry(
                    title=name,
                    data={
                        CONF_NAME: name,
                        CONF_ADDRESS: address,
                        CONF_DEVICE_ID: device_id,
                        CONF_UUID: uuid,
                        CONF_LOCAL_KEY: local_key,
                        CONF_POLL_INTERVAL: poll_interval,
                    },
                )

        ble_options = _build_ble_picker_options(self.hass)
        cur = user_input or {}
        schema = vol.Schema(
            {
                vol.Required(
                    CONF_NAME, default=cur.get(CONF_NAME, "Parkside Smart Battery")
                ): str,
                vol.Optional(
                    CONF_ADDRESS, default=cur.get(CONF_ADDRESS, AUTO_MAC_OPTION)
                ): selector.SelectSelector(
                    selector.SelectSelectorConfig(
                        options=ble_options,
                        mode=selector.SelectSelectorMode.DROPDOWN,
                        custom_value=True,
                    )
                ),
                vol.Required(CONF_DEVICE_ID, default=cur.get(CONF_DEVICE_ID, "")): str,
                vol.Required(CONF_UUID, default=cur.get(CONF_UUID, "")): str,
                vol.Required(CONF_LOCAL_KEY, default=cur.get(CONF_LOCAL_KEY, "")): str,
                vol.Optional(
                    CONF_POLL_INTERVAL,
                    default=cur.get(CONF_POLL_INTERVAL, DEFAULT_POLL_INTERVAL),
                ): vol.All(vol.Coerce(int), vol.Range(min=0, max=86400)),
                vol.Optional(
                    CONF_SKIP_TEST, default=cur.get(CONF_SKIP_TEST, False)
                ): bool,
            }
        )
        return self.async_show_form(
            step_id="manual",
            data_schema=schema,
            errors=errors,
            description_placeholders={"detail": detail},
        )

    async def async_step_reconfigure(
        self, user_input: dict[str, Any] | None = None
    ) -> FlowResult:
        """Allow re-matching BLE MAC or updating credentials on an existing entry."""
        entry = self._get_reconfigure_entry()
        errors: dict[str, str] = {}
        detail = ""

        if user_input is not None:
            raw_addr = str(user_input.get(CONF_ADDRESS, "")).strip()
            address = "" if raw_addr in ("", AUTO_MAC_OPTION) else raw_addr.upper()
            name = user_input[CONF_NAME].strip()
            device_id = user_input[CONF_DEVICE_ID].strip()
            uuid = user_input[CONF_UUID].strip()
            local_key = user_input[CONF_LOCAL_KEY].strip()
            skip_test = bool(user_input.get(CONF_SKIP_TEST, False))

            if address and not _MAC_RE.match(address):
                errors[CONF_ADDRESS] = "invalid_mac"
            elif len(local_key) < 6:
                errors[CONF_LOCAL_KEY] = "invalid_local_key"
            else:
                if not address:
                    conn_adv, passive_adv = find_ble_advertisement_for_uuid(
                        self.hass, uuid
                    )
                    if conn_adv is not None:
                        address = conn_adv.address
                    elif passive_adv is not None:
                        address = passive_adv.address

                if not skip_test:
                    address, err_key, detail = await _async_test_ble_handshake(
                        self.hass, address, device_id, uuid, local_key
                    )
                    if err_key is not None:
                        errors["base"] = err_key

            if not errors:
                return self.async_update_reload_and_abort(
                    entry,
                    title=name,
                    data_updates={
                        CONF_NAME: name,
                        CONF_ADDRESS: address,
                        CONF_DEVICE_ID: device_id,
                        CONF_UUID: uuid,
                        CONF_LOCAL_KEY: local_key,
                    },
                )

        cur_uuid = (user_input or {}).get(CONF_UUID, entry.data.get(CONF_UUID, ""))
        cur_addr = (user_input or {}).get(CONF_ADDRESS, entry.data.get(CONF_ADDRESS, ""))
        badge, conn_adv, _ = _describe_ble_status(self.hass, cur_uuid)
        ble_options = _build_ble_picker_options(self.hass, current_address=cur_addr)
        default_addr = (
            conn_adv.address
            if conn_adv is not None and user_input is None
            else (cur_addr or AUTO_MAC_OPTION)
        )

        schema = vol.Schema(
            {
                vol.Required(
                    CONF_NAME,
                    default=(user_input or {}).get(
                        CONF_NAME, entry.data.get(CONF_NAME, entry.title)
                    ),
                ): str,
                vol.Optional(
                    CONF_ADDRESS, default=default_addr
                ): selector.SelectSelector(
                    selector.SelectSelectorConfig(
                        options=ble_options,
                        mode=selector.SelectSelectorMode.DROPDOWN,
                        custom_value=True,
                    )
                ),
                vol.Required(
                    CONF_DEVICE_ID,
                    default=(user_input or {}).get(
                        CONF_DEVICE_ID, entry.data.get(CONF_DEVICE_ID, "")
                    ),
                ): str,
                vol.Required(CONF_UUID, default=cur_uuid): str,
                vol.Required(
                    CONF_LOCAL_KEY,
                    default=(user_input or {}).get(
                        CONF_LOCAL_KEY, entry.data.get(CONF_LOCAL_KEY, "")
                    ),
                ): str,
                vol.Optional(
                    CONF_SKIP_TEST,
                    default=(user_input or {}).get(CONF_SKIP_TEST, False),
                ): bool,
            }
        )
        return self.async_show_form(
            step_id="reconfigure",
            data_schema=schema,
            errors=errors,
            description_placeholders={
                "ble_status": badge,
                "detail": detail,
            },
        )

    @staticmethod
    @callback
    def async_get_options_flow(
        config_entry: config_entries.ConfigEntry,
    ) -> ParksideBmsOptionsFlow:
        """Return the options flow handler."""
        return ParksideBmsOptionsFlow()


class ParksideBmsOptionsFlow(config_entries.OptionsFlow):
    """Handle options for Parkside X20V Smart BMS."""

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> FlowResult:
        """Manage integration options."""
        if user_input is not None:
            return self.async_create_entry(title="", data=user_input)

        current_interval = self.config_entry.options.get(
            CONF_POLL_INTERVAL,
            self.config_entry.data.get(CONF_POLL_INTERVAL, DEFAULT_POLL_INTERVAL),
        )
        current_mode = self.config_entry.options.get(
            CONF_CONNECTION_MODE,
            self.config_entry.data.get(CONF_CONNECTION_MODE, DEFAULT_CONNECTION_MODE),
        )
        mode_options = [
            selector.SelectOptionDict(
                value=CONNECTION_MODE_SMART,
                label="Smart auto-connect on wake (stay live while charging/balancing; disconnect when idle)",
            ),
            selector.SelectOptionDict(
                value=CONNECTION_MODE_PERSISTENT,
                label="Always stay connected while awake (like phone app — live updates, slightly higher standby draw)",
            ),
            selector.SelectOptionDict(
                value=CONNECTION_MODE_MANUAL,
                label="Manual Read Now / Poll Interval only (lowest standby draw)",
            ),
        ]
        schema = vol.Schema(
            {
                vol.Required(
                    CONF_CONNECTION_MODE, default=current_mode
                ): selector.SelectSelector(
                    selector.SelectSelectorConfig(
                        options=mode_options,
                        mode=selector.SelectSelectorMode.DROPDOWN,
                    )
                ),
                vol.Required(CONF_POLL_INTERVAL, default=current_interval): vol.All(
                    vol.Coerce(int), vol.Range(min=0, max=86400)
                ),
            }
        )
        return self.async_show_form(step_id="init", data_schema=schema)
