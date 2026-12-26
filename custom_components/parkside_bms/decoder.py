"""Decoders for Parkside X20V Smart BMS custom and stock Tuya DPs."""
from __future__ import annotations

from typing import Any

from .const import ADC_SCALE_MV, ADC_SCALE_V


def decode_adc_voltage_v(raw_val: int) -> float:
    """Decode raw 12-bit muxed ADC count (DP 3, DP 201..205) to Volts."""
    return round((int(raw_val) & 0xFFFF) * ADC_SCALE_V, 3)


def decode_dp206(raw_val: int) -> dict[str, Any]:
    """Decode packed DP 206 value (handles signed or unsigned int32 input).

    Layout: 0x[Flags:8][BalMask:8 (bits 4..0 = C5..C1)][DeltaV:16 (counts)]
    """
    u32 = int(raw_val) & 0xFFFFFFFF
    dv_counts = u32 & 0xFFFF
    bal_mask = (u32 >> 16) & 0x1F
    flags = (u32 >> 24) & 0xFF

    balancing_cells = [f"C{i + 1}" for i in range(5) if bal_mask & (1 << i)]
    return {
        "delta_v_counts": dv_counts,
        "delta_v_mv": round(dv_counts * ADC_SCALE_MV, 1),
        "delta_v_v": round(dv_counts * ADC_SCALE_V, 3),
        "bal_mask": bal_mask,
        "balancing_cells": ", ".join(balancing_cells) if balancing_cells else "None",
        "balancing_c1": bool(bal_mask & 0x01),
        "balancing_c2": bool(bal_mask & 0x02),
        "balancing_c3": bool(bal_mask & 0x04),
        "balancing_c4": bool(bal_mask & 0x08),
        "balancing_c5": bool(bal_mask & 0x10),
        "balancing_active": bool(flags & 0x80),
        "delta_v_fault": bool(flags & 0x40),
        "raw_flags": flags,
        "raw_hex": f"0x{u32:08X}",
    }
