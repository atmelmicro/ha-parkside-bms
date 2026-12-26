"""Minimal self-contained Tuya BLE v3 client and advertisement parser for Parkside Smart Batteries.

Works with both local BlueZ adapters and ESPHome Bluetooth Proxies via
bleak_retry_connector + Home Assistant's bluetooth integration.
"""
from __future__ import annotations

import asyncio
from collections.abc import Callable
from dataclasses import dataclass
import hashlib
import logging
import os
import struct
import time
from typing import Any

from bleak.backends.device import BLEDevice
from bleak.exc import BleakCharacteristicNotFoundError, BleakError
from bleak_retry_connector import (
    BleakClientWithServiceCache,
    BleakNotFoundError,
    establish_connection,
)
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

from .const import (
    CORE_TELEMETRY_DPS,
    TUYA_ADV_SERVICE_UUID,
    TUYA_MANUFACTURER_ID,
    TUYA_NOTIFY_CHAR_UUID,
    TUYA_WRITE_CHAR_UUID,
)

_LOGGER = logging.getLogger(__name__)

# Serialize GATT connection setup across batteries sharing a single BLE proxy (e.g. Pico W)
_GLOBAL_CONNECT_LOCK = asyncio.Lock()

# Tuya BLE function codes
FUN_SENDER_DEVICE_INFO = 0x0000
FUN_SENDER_PAIR = 0x0001
FUN_SENDER_DPS = 0x0002
FUN_SENDER_DEVICE_STATUS = 0x0003
FUN_RECEIVE_DP = 0x8001
FUN_RECEIVE_TIME_DP = 0x8003
FUN_RECEIVE_SIGN_DP = 0x8006
FUN_RECEIVE_SIGN_TIME_DP = 0x8007
FUN_RECEIVE_TIME1_REQ = 0x8011
FUN_RECEIVE_TIME2_REQ = 0x8012

DP_TYPE_RAW = 0
DP_TYPE_BOOL = 1
DP_TYPE_INT = 2
DP_TYPE_STR = 3
DP_TYPE_ENUM = 4
DP_TYPE_BITMAP = 5


class TuyaBleError(Exception):
    """Base error for Tuya BLE communication."""


class TuyaBleAuthError(TuyaBleError):
    """Raised when local_key decryption or device pairing fails."""


class TuyaBleConnectionError(TuyaBleError):
    """Raised when BLE connection fails or drops unexpectedly."""


class TuyaBleTimeoutError(TuyaBleError, TimeoutError):
    """Raised when the battery does not respond in time."""


@dataclass(frozen=True)
class TuyaBleAdvertisement:
    """Parsed metadata from a Tuya BLE advertisement."""

    address: str
    name: str
    rssi: int | None
    connectable: bool
    source: str | None
    is_bound: bool | None
    protocol_version: int | None
    product_id: str | None
    uuid: str | None
    ble_device: BLEDevice | None = None


def crc16_modbus(data: bytes) -> int:
    """Compute Modbus CRC-16 used by Tuya BLE frames."""
    crc = 0xFFFF
    for byte in data:
        crc ^= byte
        for _ in range(8):
            if crc & 1:
                crc = (crc >> 1) ^ 0xA001
            else:
                crc >>= 1
    return crc & 0xFFFF


def aes_cbc_encrypt(key: bytes, iv: bytes, data: bytes) -> bytes:
    """Encrypt with AES-128-CBC and zero-byte padding."""
    pad_len = (16 - (len(data) % 16)) % 16
    if pad_len:
        data += b"\x00" * pad_len
    cipher = Cipher(algorithms.AES(key), modes.CBC(iv))
    enc = cipher.encryptor()
    return enc.update(data) + enc.finalize()


def aes_cbc_decrypt(key: bytes, iv: bytes, data: bytes) -> bytes:
    """Decrypt with AES-128-CBC."""
    cipher = Cipher(algorithms.AES(key), modes.CBC(iv))
    dec = cipher.decryptor()
    return dec.update(data) + dec.finalize()


def decrypt_tuya_adv_uuid(svc_data: bytes | None, mfr_data: bytes | None) -> str | None:
    """Decrypt the 16-character Tuya device UUID from BLE advertisement bytes.

    Works for BOTH bound and unbound Tuya BLE v3 devices without needing any
    secret key:
      key = md5(service_data[1:])
      uuid = AES-128-CBC(key=key, iv=key).decrypt(manufacturer_data[6:])
    """
    if not svc_data or len(svc_data) < 2:
        return None
    if not mfr_data or len(mfr_data) < 22:
        return None
    enc_uuid = mfr_data[6:]
    if len(enc_uuid) % 16 != 0:
        return None
    try:
        key = hashlib.md5(svc_data[1:]).digest()
        raw = aes_cbc_decrypt(key, key, enc_uuid).rstrip(b"\x00")
        decoded = raw.decode("ascii")
    except Exception:  # noqa: BLE001
        return None
    if 8 <= len(decoded) <= 32 and all(c.isalnum() or c in "-_" for c in decoded):
        return decoded
    return None


def parse_tuya_ble_advertisement(service_info: Any) -> TuyaBleAdvertisement | None:
    """Parse a Home Assistant BluetoothServiceInfoBleak into a TuyaBleAdvertisement."""
    service_data = getattr(service_info, "service_data", None) or {}
    manufacturer_data = getattr(service_info, "manufacturer_data", None) or {}
    service_uuids = getattr(service_info, "service_uuids", None) or []

    svc_data = service_data.get(TUYA_ADV_SERVICE_UUID)
    mfr_data = manufacturer_data.get(TUYA_MANUFACTURER_ID)
    has_tuya_uuid = any(
        u.lower() == TUYA_ADV_SERVICE_UUID for u in service_uuids
    )

    if svc_data is None and mfr_data is None and not has_tuya_uuid:
        return None

    is_bound: bool | None = None
    protocol_version: int | None = None
    if mfr_data and len(mfr_data) >= 2:
        is_bound = bool(mfr_data[0] & 0x80)
        protocol_version = mfr_data[1]

    product_id: str | None = None
    if svc_data and len(svc_data) >= 2 and svc_data[0] == 0x00 and is_bound is False:
        try:
            candidate = svc_data[1:].decode("ascii")
            if 4 <= len(candidate) <= 16 and all(c.isalnum() for c in candidate):
                product_id = candidate
        except UnicodeDecodeError:
            pass

    uuid = decrypt_tuya_adv_uuid(svc_data, mfr_data)

    return TuyaBleAdvertisement(
        address=str(getattr(service_info, "address", "")).upper(),
        name=str(getattr(service_info, "name", "") or ""),
        rssi=getattr(service_info, "rssi", None),
        connectable=bool(getattr(service_info, "connectable", False)),
        source=getattr(service_info, "source", None),
        is_bound=is_bound,
        protocol_version=protocol_version,
        product_id=product_id,
        uuid=uuid,
        ble_device=getattr(service_info, "device", None),
    )


def get_tuya_ble_advertisements(
    hass: Any,
) -> tuple[list[TuyaBleAdvertisement], list[TuyaBleAdvertisement]]:
    """Return (connectable_advs, passive_only_advs) for nearby Tuya BLE devices."""
    from homeassistant.components import bluetooth  # pylint: disable=import-outside-toplevel

    connectable_map: dict[str, TuyaBleAdvertisement] = {}
    for info in bluetooth.async_discovered_service_info(hass, connectable=True):
        adv = parse_tuya_ble_advertisement(info)
        if adv is not None:
            connectable_map[adv.address] = adv

    passive_only: list[TuyaBleAdvertisement] = []
    for info in bluetooth.async_discovered_service_info(hass, connectable=False):
        adv = parse_tuya_ble_advertisement(info)
        if adv is not None and adv.address not in connectable_map:
            passive_only.append(adv)

    connectable_list = sorted(
        connectable_map.values(),
        key=lambda a: a.rssi if a.rssi is not None else -999,
        reverse=True,
    )
    passive_only.sort(
        key=lambda a: a.rssi if a.rssi is not None else -999,
        reverse=True,
    )
    return connectable_list, passive_only


def find_ble_advertisement_for_uuid(
    hass: Any, target_uuid: str
) -> tuple[TuyaBleAdvertisement | None, TuyaBleAdvertisement | None]:
    """Find (connectable_match, passive_only_match) for a Tuya device UUID."""
    target = target_uuid.strip().lower()
    if not target:
        return None, None
    connectable, passive_only = get_tuya_ble_advertisements(hass)
    conn_match = next(
        (a for a in connectable if a.uuid and a.uuid.lower() == target),
        None,
    )
    passive_match = next(
        (a for a in passive_only if a.uuid and a.uuid.lower() == target),
        None,
    )
    return conn_match, passive_match


def encode_varint(val: int) -> bytes:
    """Encode an unsigned integer as BLE frame varint."""
    out = bytearray()
    while True:
        b = val & 0x7F
        val >>= 7
        if val:
            out.append(b | 0x80)
        else:
            out.append(b)
            break
    return bytes(out)


def decode_varint(data: bytes | bytearray, offset: int) -> tuple[int, int]:
    """Decode a BLE frame varint starting at offset."""
    val = 0
    shift = 0
    while offset < len(data) and shift <= 28:
        b = data[offset]
        offset += 1
        val |= (b & 0x7F) << shift
        if not (b & 0x80):
            return val, offset
        shift += 7
    raise ValueError("Truncated or malformed varint in BLE packet")


def pack_tuya_packet(
    seq: int,
    code: int,
    data: bytes,
    key: bytes,
    security_flag: int,
    response_to: int = 0,
    max_chunk: int = 20,
) -> list[bytes]:
    """Encrypt, wrap, and fragment a Tuya BLE v3 command into GATT chunks."""
    inner = struct.pack(">IIHH", seq, response_to, code, len(data)) + data
    inner += struct.pack(">H", crc16_modbus(inner))
    iv = os.urandom(16)
    encrypted = aes_cbc_encrypt(key, iv, inner)
    full = bytes([security_flag]) + iv + encrypted

    chunks: list[bytes] = []
    pos = 0
    pkt_num = 0
    total_len = len(full)
    while pos < total_len:
        header = encode_varint(pkt_num)
        if pkt_num == 0:
            header += encode_varint(total_len)
            header += bytes([0x30])  # protocol version 3 << 4
        max_payload = max_chunk - len(header)
        chunks.append(header + full[pos : pos + max_payload])
        pos += max_payload
        pkt_num += 1
    return chunks


def encode_dp_value(dp_id: int, dp_type: int, value: Any) -> bytes:
    """Encode a single DP write payload."""
    if dp_type == DP_TYPE_BOOL:
        raw = b"\x01" if value else b"\x00"
    elif dp_type == DP_TYPE_INT:
        raw = int(value).to_bytes(4, "big", signed=True)
    elif dp_type == DP_TYPE_ENUM:
        raw = bytes([int(value) & 0xFF])
    elif dp_type == DP_TYPE_STR:
        raw = str(value).encode("utf-8")
    else:
        raise ValueError(f"Unsupported DP write type: {dp_type}")
    return bytes([dp_id, dp_type, len(raw)]) + raw


def _skip_tuya_timestamp(payload: bytes, start_pos: int) -> int | None:
    """Return byte offset immediately after a Tuya BLE timestamp header, or None."""
    if start_pos >= len(payload):
        return None
    time_type = payload[start_pos]
    if time_type == 0:
        end_pos = start_pos + 1 + 13
    elif time_type == 1:
        end_pos = start_pos + 1 + 4
    else:
        return None
    return end_pos if end_pos <= len(payload) else None


def parse_dps(data: bytes) -> dict[int, Any]:
    """Parse one or more Tuya BLE DP records from a decrypted payload."""
    parsed: dict[int, Any] = {}
    pos = 0
    while pos + 3 <= len(data):
        dp_id = data[pos]
        dp_type = data[pos + 1]
        if dp_type not in (0, 1, 2, 3, 4, 5):
            break
        dp_len = data[pos + 2]
        if pos + 3 + dp_len > len(data):
            break
        raw = data[pos + 3 : pos + 3 + dp_len]
        pos += 3 + dp_len

        if dp_type == DP_TYPE_BOOL:
            parsed[dp_id] = bool(raw[0]) if raw else False
        elif dp_type == DP_TYPE_INT:
            parsed[dp_id] = int.from_bytes(raw, "big", signed=True)
        elif dp_type == DP_TYPE_STR:
            parsed[dp_id] = raw.decode("utf-8", errors="replace")
        elif dp_type == DP_TYPE_ENUM:
            parsed[dp_id] = int.from_bytes(raw, "big", signed=False)
        else:
            parsed[dp_id] = raw.hex()
    return parsed


class ParksideTuyaBleClient:
    """Tuya BLE v3 client supporting both complete snapshots and live streaming."""

    def __init__(self, device_id: str, uuid: str, local_key: str) -> None:
        self.device_id = device_id
        self.uuid = uuid
        self.local_key = local_key
        self._login_key_str = local_key[:6].encode("utf-8")
        self._login_key = hashlib.md5(self._login_key_str).digest()
        self.firmware_version: str | None = None
        self.protocol_version: str | None = None

    async def _connect_with_cache_fallback(
        self,
        ble_device: BLEDevice,
        on_disconnect: Callable[[Any], None],
        on_notify: Callable[[Any, bytearray], None],
        ble_device_callback: Callable[[], BLEDevice] | None = None,
    ) -> BleakClientWithServiceCache:
        """Connect via bleak-retry-connector and enable notifications.

        Serialized via _GLOBAL_CONNECT_LOCK so multiple batteries sharing one
        ESPHome Bluetooth Proxy (e.g. Raspberry Pi Pico W) don't collide during
        GATT connection setup.
        """
        last_err: Exception | None = None
        async with _GLOBAL_CONNECT_LOCK:
            for use_cache in (True, False):
                client: BleakClientWithServiceCache | None = None
                try:
                    client = await establish_connection(
                        BleakClientWithServiceCache,
                        ble_device,
                        ble_device.name or ble_device.address,
                        disconnected_callback=on_disconnect,
                        use_services_cache=use_cache,
                        ble_device_callback=ble_device_callback,
                        max_attempts=3,
                    )
                    await client.start_notify(TUYA_NOTIFY_CHAR_UUID, on_notify)
                    return client
                except BleakCharacteristicNotFoundError as err:
                    last_err = err
                    _LOGGER.debug(
                        "GATT characteristic not found with use_services_cache=%s; retrying",
                        use_cache,
                    )
                    if client is not None:
                        try:
                            await client.disconnect()
                        except Exception:  # noqa: BLE001
                            pass
                    if not use_cache:
                        break
                except (BleakNotFoundError, BleakError, TimeoutError) as err:
                    if client is not None:
                        try:
                            await client.disconnect()
                        except Exception:  # noqa: BLE001
                            pass
                    raise TuyaBleConnectionError(
                        f"Could not connect to {ble_device.address}: {err or type(err).__name__} "
                        "(verify battery is awake, ESPHome proxy has 'active: true', and phone Tuya app is closed)"
                    ) from err

        raise TuyaBleConnectionError(
            f"Connected to {ble_device.address} but Tuya GATT service (0x1910/0x2B10) was not found: {last_err}"
        )

    async def _run_session(
        self,
        ble_device: BLEDevice,
        write_dp: tuple[int, int, Any] | None = None,
        listen_timeout: float = 24.0,
        idle_cutoff: float = 3.0,
        handshake_only: bool = False,
        ble_device_callback: Callable[[], BLEDevice] | None = None,
        on_dps: Callable[[dict[int, Any]], None] | None = None,
        on_connected: Callable[[bool], None] | None = None,
        keep_alive: Callable[[dict[int, Any]], bool] | None = None,
        command_queue: asyncio.Queue[tuple[int, bytes, asyncio.Future[None] | None]]
        | None = None,
        stop_event: asyncio.Event | None = None,
    ) -> dict[int, Any]:
        session_key: bytes | None = None
        seq = 1
        rx_buf = bytearray()
        rx_expected = 0
        rx_next_pkt_num = 0
        got_info = asyncio.Event()
        got_pair = asyncio.Event()
        got_write_ack = asyncio.Event()
        disconnected_event = asyncio.Event()
        auth_error_event = asyncio.Event()
        auth_error_msg: str | None = None
        dps: dict[int, Any] = {}
        last_rx = time.monotonic()
        ack_queue: asyncio.Queue[tuple[int, bytes, int]] = asyncio.Queue()
        wakeup_event = asyncio.Event()
        write_lock = asyncio.Lock()

        def enqueue_ack(code: int, payload: bytes, r_seq: int) -> None:
            ack_queue.put_nowait((code, payload, r_seq))
            wakeup_event.set()

        def on_disconnect(_client: Any) -> None:
            disconnected_event.set()

        async def wait_for_step(
            event: asyncio.Event, timeout: float
        ) -> bool:
            """Wait for event, aborting immediately on auth error or BLE disconnect."""
            if event.is_set():
                return True
            if auth_error_event.is_set():
                raise TuyaBleAuthError(auth_error_msg or "Authentication failed")
            if disconnected_event.is_set():
                raise TuyaBleConnectionError(
                    "Battery disconnected during handshake "
                    "(it may have gone to sleep or your phone's Tuya app took the connection)"
                )

            t_target = asyncio.create_task(event.wait())
            t_auth = asyncio.create_task(auth_error_event.wait())
            t_disc = asyncio.create_task(disconnected_event.wait())
            tasks = {t_target, t_auth, t_disc}
            if stop_event is not None:
                tasks.add(asyncio.create_task(stop_event.wait()))
            try:
                done, _ = await asyncio.wait(
                    tasks, timeout=timeout, return_when=asyncio.FIRST_COMPLETED
                )
            finally:
                for t in tasks:
                    if not t.done():
                        t.cancel()
                await asyncio.gather(*tasks, return_exceptions=True)

            if t_auth in done:
                raise TuyaBleAuthError(auth_error_msg or "Authentication failed")
            if t_target in done:
                return True
            if t_disc in done:
                raise TuyaBleConnectionError(
                    "Battery disconnected during handshake "
                    "(it may have gone to sleep or your phone's Tuya app took the connection)"
                )
            return False

        async def send_cmd(
            client: BleakClientWithServiceCache,
            code: int,
            data: bytes,
            key: bytes,
            sec_flag: int,
            response_to: int = 0,
        ) -> None:
            nonlocal seq
            async with write_lock:
                this_seq = seq
                seq += 1
                chunks = pack_tuya_packet(
                    this_seq, code, data, key, sec_flag, response_to=response_to
                )
                for idx, chunk in enumerate(chunks):
                    if idx > 0:
                        await asyncio.sleep(0.02)
                    await client.write_gatt_char(
                        TUYA_WRITE_CHAR_UUID, chunk, response=False
                    )

        def handle_frame(full: bytes) -> None:
            nonlocal session_key, last_rx, auth_error_msg
            last_rx = time.monotonic()
            if len(full) < 17:
                return
            sec_flag = full[0]
            iv = full[1:17]
            enc = full[17:]
            if not enc or len(enc) % 16 != 0:
                return
            key = (
                self._login_key
                if (sec_flag == 0x04 or session_key is None)
                else session_key
            )
            try:
                dec = aes_cbc_decrypt(key, iv, enc)
            except Exception as err:  # noqa: BLE001
                _LOGGER.debug("Failed to decrypt frame: %s", err)
                if session_key is None:
                    auth_error_msg = (
                        "Battery replied, but decryption failed "
                        "(wrong local_key or battery was re-paired in Tuya app)"
                    )
                    auth_error_event.set()
                return
            if len(dec) < 14:
                return
            r_seq, _r_ack, r_code, r_len = struct.unpack(">IIHH", dec[:12])
            if 14 + r_len > len(dec):
                if session_key is None:
                    auth_error_msg = (
                        "Battery replied, but frame could not be decrypted "
                        "(wrong local_key or mismatched MAC address)"
                    )
                    auth_error_event.set()
                return
            payload = dec[12 : 12 + r_len]
            r_crc = struct.unpack(">H", dec[12 + r_len : 14 + r_len])[0]
            if r_crc != crc16_modbus(dec[: 12 + r_len]):
                _LOGGER.debug("CRC mismatch on code=0x%04x", r_code)
                if session_key is None:
                    auth_error_msg = (
                        "Battery replied, but CRC failed after decryption "
                        "(wrong local_key or battery was re-paired in Tuya app)"
                    )
                    auth_error_event.set()
                return

            if r_code == FUN_SENDER_DEVICE_INFO and len(payload) >= 12:
                self.firmware_version = f"{payload[0]}.{payload[1]}"
                self.protocol_version = f"{payload[2]}.{payload[3]}"
                srand = payload[6:12]
                session_key = hashlib.md5(self._login_key_str + srand).digest()
                got_info.set()
            elif r_code == FUN_SENDER_PAIR:
                if payload and payload[0] not in (0x00, 0x02):
                    auth_error_msg = (
                        f"Battery rejected PAIR command (status=0x{payload[0]:02x}) "
                        "— verify Tuya device_id and uuid"
                    )
                    auth_error_event.set()
                else:
                    got_pair.set()
            elif r_code == FUN_SENDER_DPS:
                got_write_ack.set()
            elif r_code == FUN_RECEIVE_TIME1_REQ:
                tz = -int(time.timezone / 36)
                ts = str(int(time.time() * 1000)).encode("ascii") + struct.pack(">h", tz)
                enqueue_ack(r_code, ts, r_seq)
            elif r_code == FUN_RECEIVE_TIME2_REQ:
                t = time.localtime()
                tz = -int(time.timezone / 36)
                ts = struct.pack(
                    ">BBBBBBBh",
                    t.tm_year % 100,
                    t.tm_mon,
                    t.tm_mday,
                    t.tm_hour,
                    t.tm_min,
                    t.tm_sec,
                    t.tm_wday,
                    tz,
                )
                enqueue_ack(r_code, ts, r_seq)
            elif r_code == FUN_RECEIVE_DP:
                enqueue_ack(r_code, b"", r_seq)
                parsed = parse_dps(payload)
                if parsed:
                    dps.update(parsed)
                    if on_dps is not None:
                        on_dps(parsed)
            elif r_code == FUN_RECEIVE_TIME_DP:
                enqueue_ack(r_code, b"", r_seq)
                offset = _skip_tuya_timestamp(payload, 0)
                parsed = parse_dps(payload[offset:]) if offset is not None else parse_dps(payload)
                if parsed:
                    dps.update(parsed)
                    if on_dps is not None:
                        on_dps(parsed)
            elif r_code == FUN_RECEIVE_SIGN_DP and len(payload) >= 3:
                dp_seq = int.from_bytes(payload[:2], "big")
                flags = payload[2]
                enqueue_ack(r_code, struct.pack(">HBB", dp_seq, flags, 0), r_seq)
                parsed = parse_dps(payload[3:])
                if not parsed:
                    parsed = parse_dps(payload[2:])
                if parsed:
                    dps.update(parsed)
                    if on_dps is not None:
                        on_dps(parsed)
            elif r_code == FUN_RECEIVE_SIGN_TIME_DP and len(payload) >= 4:
                dp_seq = int.from_bytes(payload[:2], "big")
                flags = payload[2]
                enqueue_ack(r_code, struct.pack(">HBB", dp_seq, flags, 0), r_seq)
                offset = _skip_tuya_timestamp(payload, 3)
                parsed = parse_dps(payload[offset:]) if offset is not None else {}
                if parsed:
                    dps.update(parsed)
                    if on_dps is not None:
                        on_dps(parsed)

        def on_notify(_sender: Any, data: bytearray) -> None:
            nonlocal rx_buf, rx_expected, rx_next_pkt_num
            if not data:
                return
            try:
                pos = 0
                pkt_num, pos = decode_varint(data, pos)
                if pkt_num == 0:
                    rx_expected, pos = decode_varint(data, pos)
                    if pos >= len(data):
                        rx_buf = bytearray()
                        rx_expected = 0
                        rx_next_pkt_num = 0
                        return
                    pos += 1  # protocol version nibble
                    rx_buf = bytearray()
                    rx_next_pkt_num = 1
                elif rx_expected == 0 or pkt_num != rx_next_pkt_num:
                    # Dropped packet in a multi-chunk frame; reset cleanly so we
                    # never corrupt the next incoming DP frame.
                    rx_buf = bytearray()
                    rx_expected = 0
                    rx_next_pkt_num = 0
                    return
                else:
                    rx_next_pkt_num += 1

                rx_buf.extend(data[pos:])
                if rx_expected and len(rx_buf) >= rx_expected:
                    frame = bytes(rx_buf[:rx_expected])
                    rx_buf = bytearray()
                    rx_expected = 0
                    rx_next_pkt_num = 0
                    handle_frame(frame)
            except Exception as err:  # noqa: BLE001
                _LOGGER.debug("Ignoring malformed BLE notification: %s", err)
                rx_buf = bytearray()
                rx_expected = 0
                rx_next_pkt_num = 0

        client = await self._connect_with_cache_fallback(
            ble_device,
            on_disconnect=on_disconnect,
            on_notify=on_notify,
            ble_device_callback=ble_device_callback,
        )
        connected_notified = False
        try:
            # Small breather so ESPHome proxy finishes CCCD notify setup cleanly
            await asyncio.sleep(0.1)

            await send_cmd(client, FUN_SENDER_DEVICE_INFO, b"", self._login_key, 0x04)
            if not await wait_for_step(got_info, timeout=4.5):
                _LOGGER.debug(
                    "No DEVICE_INFO reply from %s after 4.5s; retrying once",
                    ble_device.address,
                )
                await send_cmd(
                    client, FUN_SENDER_DEVICE_INFO, b"", self._login_key, 0x04
                )
                if not await wait_for_step(got_info, timeout=5.5):
                    raise TuyaBleTimeoutError(
                        "Timed out waiting for DEVICE_INFO response "
                        "(check local_key, ensure battery is awake, and close phone Tuya app)"
                    )
            assert session_key is not None

            pair_data = (
                self.uuid.encode("utf-8")
                + self._login_key_str
                + self.device_id.encode("utf-8")
            )
            pair_data = pair_data.ljust(44, b"\x00")[:44]
            await send_cmd(client, FUN_SENDER_PAIR, pair_data, session_key, 0x05)
            if not await wait_for_step(got_pair, timeout=8.0):
                raise TuyaBleTimeoutError(
                    "Timed out waiting for PAIR response (check Tuya device_id and uuid)"
                )

            if handshake_only:
                return {}

            if on_connected is not None:
                on_connected(True)
                connected_notified = True

            if write_dp is not None:
                dp_id, dp_type, value = write_dp
                payload = encode_dp_value(dp_id, dp_type, value)
                await send_cmd(client, FUN_SENDER_DPS, payload, session_key, 0x05)
                await wait_for_step(got_write_ack, timeout=4.0)
                return dps

            await send_cmd(client, FUN_SENDER_DEVICE_STATUS, b"", session_key, 0x05)

            start = time.monotonic()
            retried_status = False
            while not disconnected_event.is_set() and not (
                stop_event is not None and stop_event.is_set()
            ):
                # Drain any pending protocol ACKs first
                while not ack_queue.empty() and not disconnected_event.is_set():
                    code, data, r_seq = ack_queue.get_nowait()
                    try:
                        await send_cmd(
                            client, code, data, session_key, 0x05, response_to=r_seq
                        )
                    except Exception as err:  # noqa: BLE001
                        _LOGGER.debug("ACK send failed (%s): %s", ble_device.address, err)
                        disconnected_event.set()
                        break

                # Process any live commands (Identify / Safety Lock / Read Now)
                if command_queue is not None:
                    while not command_queue.empty() and not disconnected_event.is_set():
                        cmd_code, cmd_payload, fut = command_queue.get_nowait()
                        try:
                            await send_cmd(
                                client, cmd_code, cmd_payload, session_key, 0x05
                            )
                            if fut is not None and not fut.done():
                                fut.set_result(None)
                        except Exception as err:  # noqa: BLE001
                            if fut is not None and not fut.done():
                                fut.set_exception(err)
                            disconnected_event.set()
                            break

                if disconnected_event.is_set():
                    break

                elapsed = time.monotonic() - start
                has_all_core = CORE_TELEMETRY_DPS.issubset(dps.keys())

                # If cells were dropped in the initial burst, ask for status again
                # after 11s so a second telemetry cycle fills them in cleanly.
                if not has_all_core and not retried_status and elapsed >= 11.0:
                    retried_status = True
                    _LOGGER.debug(
                        "%s missing core DPs %s after %.1fs; requesting DEVICE_STATUS again",
                        ble_device.address,
                        sorted(CORE_TELEMETRY_DPS - dps.keys()),
                        elapsed,
                    )
                    try:
                        await send_cmd(
                            client, FUN_SENDER_DEVICE_STATUS, b"", session_key, 0x05
                        )
                    except Exception:  # noqa: BLE001
                        break

                should_stay_alive = keep_alive(dps) if keep_alive is not None else False
                if not should_stay_alive:
                    # Finish early ONLY once we have all 5 cells + pack voltage + SoC + DP206
                    if has_all_core and (time.monotonic() - last_rx > idle_cutoff):
                        break
                    if elapsed >= listen_timeout:
                        break

                # Wait briefly for next ACK, command, disconnect, or stop
                wakeup_event.clear()
                if not ack_queue.empty() or (
                    command_queue is not None and not command_queue.empty()
                ):
                    continue
                wait_tasks: list[asyncio.Task[Any]] = [
                    asyncio.create_task(wakeup_event.wait()),
                    asyncio.create_task(disconnected_event.wait()),
                ]
                if stop_event is not None:
                    wait_tasks.append(asyncio.create_task(stop_event.wait()))

                try:
                    await asyncio.wait(
                        wait_tasks, timeout=0.35, return_when=asyncio.FIRST_COMPLETED
                    )
                finally:
                    for t in wait_tasks:
                        if not t.done():
                            t.cancel()
                    await asyncio.gather(*wait_tasks, return_exceptions=True)

            return dps
        finally:
            if connected_notified and on_connected is not None:
                on_connected(False)
            try:
                if client.is_connected:
                    await client.stop_notify(TUYA_NOTIFY_CHAR_UUID)
            except Exception:  # noqa: BLE001
                pass
            try:
                await client.disconnect()
            except Exception:  # noqa: BLE001
                pass

    async def test_connection(
        self,
        ble_device: BLEDevice,
        ble_device_callback: Callable[[], BLEDevice] | None = None,
    ) -> dict[str, str | None]:
        """Verify BLE connectivity, local_key, device_id, and uuid via handshake."""
        await self._run_session(
            ble_device,
            handshake_only=True,
            ble_device_callback=ble_device_callback,
        )
        return {
            "firmware_version": self.firmware_version,
            "protocol_version": self.protocol_version,
        }

    async def poll(
        self,
        ble_device: BLEDevice,
        ble_device_callback: Callable[[], BLEDevice] | None = None,
        on_dps: Callable[[dict[int, Any]], None] | None = None,
        on_connected: Callable[[bool], None] | None = None,
        keep_alive: Callable[[dict[int, Any]], bool] | None = None,
        command_queue: asyncio.Queue[tuple[int, bytes, asyncio.Future[None] | None]]
        | None = None,
        stop_event: asyncio.Event | None = None,
        listen_timeout: float = 24.0,
    ) -> dict[int, Any]:
        """Connect, fetch all reported DPs (optionally staying live), and disconnect."""
        return await self._run_session(
            ble_device,
            listen_timeout=listen_timeout,
            ble_device_callback=ble_device_callback,
            on_dps=on_dps,
            on_connected=on_connected,
            keep_alive=keep_alive,
            command_queue=command_queue,
            stop_event=stop_event,
        )

    async def write_dp(
        self,
        ble_device: BLEDevice,
        dp_id: int,
        dp_type: int,
        value: Any,
        ble_device_callback: Callable[[], BLEDevice] | None = None,
    ) -> None:
        """Connect, send a single DP write command, and disconnect."""
        await self._run_session(
            ble_device,
            write_dp=(dp_id, dp_type, value),
            ble_device_callback=ble_device_callback,
        )
