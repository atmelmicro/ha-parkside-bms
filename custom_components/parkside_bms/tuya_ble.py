"""Minimal self-contained Tuya BLE v3 client for Parkside Smart Batteries.

Works with both local BlueZ adapters and ESPHome Bluetooth Proxies via
bleak_retry_connector + Home Assistant's bluetooth integration.
"""
from __future__ import annotations

import asyncio
import hashlib
import logging
import os
import struct
import time
from typing import Any

from bleak import BleakClient
from bleak.backends.device import BLEDevice
from bleak_retry_connector import establish_connection
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

from .const import TUYA_NOTIFY_CHAR_UUID, TUYA_WRITE_CHAR_UUID

_LOGGER = logging.getLogger(__name__)

# Tuya BLE function codes
FUN_SENDER_DEVICE_INFO = 0x0000
FUN_SENDER_PAIR = 0x0001
FUN_SENDER_DPS = 0x0002
FUN_SENDER_DEVICE_STATUS = 0x0003
FUN_RECEIVE_DP = 0x8001
FUN_RECEIVE_TIME_DP = 0x8003
FUN_RECEIVE_TIME1_REQ = 0x8011
FUN_RECEIVE_TIME2_REQ = 0x8012

DP_TYPE_RAW = 0
DP_TYPE_BOOL = 1
DP_TYPE_INT = 2
DP_TYPE_STR = 3
DP_TYPE_ENUM = 4
DP_TYPE_BITMAP = 5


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
    while True:
        b = data[offset]
        offset += 1
        val |= (b & 0x7F) << shift
        if not (b & 0x80):
            break
        shift += 7
    return val, offset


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
    """Short-lived connect-read-disconnect Tuya BLE v3 client."""

    def __init__(self, device_id: str, uuid: str, local_key: str) -> None:
        self.device_id = device_id
        self.uuid = uuid
        self.local_key = local_key
        self._login_key_str = local_key[:6].encode("utf-8")
        self._login_key = hashlib.md5(self._login_key_str).digest()
        self.firmware_version: str | None = None
        self.protocol_version: str | None = None

    async def _run_session(
        self,
        ble_device: BLEDevice,
        write_dp: tuple[int, int, Any] | None = None,
        listen_timeout: float = 12.0,
        idle_cutoff: float = 3.0,
    ) -> dict[int, Any]:
        session_key: bytes | None = None
        seq = 1
        rx_buf = bytearray()
        rx_expected = 0
        got_info = asyncio.Event()
        got_pair = asyncio.Event()
        got_write_ack = asyncio.Event()
        dps: dict[int, Any] = {}
        last_rx = time.monotonic()
        ack_queue: asyncio.Queue[tuple[int, bytes, int]] = asyncio.Queue()

        async def send_cmd(
            client: BleakClient,
            code: int,
            data: bytes,
            key: bytes,
            sec_flag: int,
            response_to: int = 0,
        ) -> None:
            nonlocal seq
            this_seq = seq
            seq += 1
            for chunk in pack_tuya_packet(
                this_seq, code, data, key, sec_flag, response_to=response_to
            ):
                await client.write_gatt_char(TUYA_WRITE_CHAR_UUID, chunk, response=False)

        def handle_frame(full: bytes) -> None:
            nonlocal session_key, last_rx
            last_rx = time.monotonic()
            if len(full) < 17:
                return
            sec_flag = full[0]
            iv = full[1:17]
            enc = full[17:]
            key = (
                self._login_key
                if (sec_flag == 0x04 or session_key is None)
                else session_key
            )
            try:
                dec = aes_cbc_decrypt(key, iv, enc)
            except Exception as err:  # noqa: BLE001
                _LOGGER.debug("Failed to decrypt frame: %s", err)
                return
            if len(dec) < 14:
                return
            r_seq, _r_ack, r_code, r_len = struct.unpack(">IIHH", dec[:12])
            if 14 + r_len > len(dec):
                return
            payload = dec[12 : 12 + r_len]
            r_crc = struct.unpack(">H", dec[12 + r_len : 14 + r_len])[0]
            if r_crc != crc16_modbus(dec[: 12 + r_len]):
                _LOGGER.debug("CRC mismatch on code=0x%04x", r_code)
                return

            if r_code == FUN_SENDER_DEVICE_INFO and len(payload) >= 12:
                self.firmware_version = f"{payload[0]}.{payload[1]}"
                self.protocol_version = f"{payload[2]}.{payload[3]}"
                srand = payload[6:12]
                session_key = hashlib.md5(self._login_key_str + srand).digest()
                got_info.set()
            elif r_code == FUN_SENDER_PAIR:
                got_pair.set()
            elif r_code == FUN_SENDER_DPS:
                got_write_ack.set()
            elif r_code in (FUN_RECEIVE_TIME1_REQ, FUN_RECEIVE_TIME2_REQ):
                ts = str(int(time.time() * 1000)).encode("ascii") + struct.pack(">h", 0)
                ack_queue.put_nowait((r_code, ts, r_seq))
            elif r_code in (FUN_RECEIVE_DP, FUN_RECEIVE_TIME_DP):
                ack_queue.put_nowait((r_code, b"", r_seq))
                parsed = parse_dps(payload)
                if not parsed and len(payload) > 4:
                    parsed = parse_dps(payload[4:])
                if parsed:
                    dps.update(parsed)

        def on_notify(_sender: Any, data: bytearray) -> None:
            nonlocal rx_buf, rx_expected
            pos = 0
            pkt_num, pos = decode_varint(data, pos)
            if pkt_num == 0:
                rx_expected, pos = decode_varint(data, pos)
                pos += 1  # protocol version nibble
                rx_buf = bytearray()
            rx_buf.extend(data[pos:])
            if rx_expected and len(rx_buf) >= rx_expected:
                frame = bytes(rx_buf[:rx_expected])
                rx_buf = bytearray()
                rx_expected = 0
                handle_frame(frame)

        client = await establish_connection(
            BleakClient, ble_device, ble_device.name or ble_device.address
        )
        try:
            await client.start_notify(TUYA_NOTIFY_CHAR_UUID, on_notify)

            await send_cmd(client, FUN_SENDER_DEVICE_INFO, b"", self._login_key, 0x04)
            try:
                await asyncio.wait_for(got_info.wait(), timeout=10.0)
            except asyncio.TimeoutError as err:
                raise TimeoutError(
                    "Timed out waiting for DEVICE_INFO response "
                    "(check MAC/local_key match, battery awake, and phone disconnected)"
                ) from err
            assert session_key is not None

            pair_data = (
                self.uuid.encode("utf-8")
                + self._login_key_str
                + self.device_id.encode("utf-8")
            )
            pair_data = pair_data.ljust(44, b"\x00")[:44]
            await send_cmd(client, FUN_SENDER_PAIR, pair_data, session_key, 0x05)
            try:
                await asyncio.wait_for(got_pair.wait(), timeout=10.0)
            except asyncio.TimeoutError as err:
                raise TimeoutError(
                    "Timed out waiting for PAIR response (check device_id/uuid)"
                ) from err

            if write_dp is not None:
                dp_id, dp_type, value = write_dp
                payload = encode_dp_value(dp_id, dp_type, value)
                await send_cmd(client, FUN_SENDER_DPS, payload, session_key, 0x05)
                try:
                    await asyncio.wait_for(got_write_ack.wait(), timeout=4.0)
                except asyncio.TimeoutError:
                    pass
                return dps

            await send_cmd(client, FUN_SENDER_DEVICE_STATUS, b"", session_key, 0x05)

            start = time.monotonic()
            while time.monotonic() - start < listen_timeout:
                try:
                    code, data, r_seq = await asyncio.wait_for(
                        ack_queue.get(), timeout=0.5
                    )
                    await send_cmd(
                        client, code, data, session_key, 0x05, response_to=r_seq
                    )
                except asyncio.TimeoutError:
                    if dps and (time.monotonic() - last_rx > idle_cutoff):
                        break
            return dps
        finally:
            try:
                await client.stop_notify(TUYA_NOTIFY_CHAR_UUID)
            except Exception:  # noqa: BLE001
                pass
            await client.disconnect()

    async def poll(self, ble_device: BLEDevice) -> dict[int, Any]:
        """Connect, fetch all reported DPs, and disconnect."""
        return await self._run_session(ble_device)

    async def write_dp(
        self, ble_device: BLEDevice, dp_id: int, dp_type: int, value: Any
    ) -> None:
        """Connect, send a single DP write command, and disconnect."""
        await self._run_session(ble_device, write_dp=(dp_id, dp_type, value))
