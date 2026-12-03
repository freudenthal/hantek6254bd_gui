"""Analog front end of the Hantek 6254BD: relay bits, offset DAC commands, and the HMCAD1511
input select and coarse gain values (stage 190: moved from scope.py).

Adapted from bench_driver.py of hantek6254bd-mac (MIT, Michael Rong), which uses register
knowledge from libhantek6xx4 (BSD-2-Clause, Phil Vachon). See THIRD_PARTY_NOTICES.md.
"""

from __future__ import annotations

from .timing import GAINS, RANGES

ADC_DELAY = 0.003
RELAY_DELAY = 0.004
RELAY_SETTLE = 0.05

# Front-end relay bits (hantek6254bd-mac and libhantek6xx4 are the same): bit 1 always 1, bit 2
# DC coupling, bit 3 range <= 0.1 V/div, bit 4 range > 0.1 V/div, bit 5 range <= 1 V/div, bit 6
# range > 1 V/div, bit 7 bandwidth limit (this code never sets it). The DC path is verified at
# 0.01 to 10 V/div (stage 135). ASSUMPTION: AC coupling (bit 2 clear) is not verified (G-07).
RELAY_ON = 0x02
RELAY_DC = 0x04
RELAY_KEEP_MASK = 0x86
"""Mask of the second relay write: it keeps bits 1, 2 and 7, clears the range bits 3 to 6, and
latches the relays (hantek6254bd-mac and libhantek6xx4 do the same)."""

# Power-on offsets that initialize_frontend() sends before the calibration midpoints.
DEFAULT_OFFSETS = ((0, 0x6201), (1, 0x7064), (2, 0x6980), (4, 0x72D9))
OFFSET_COMMAND = (0, 1, 2, 4)
"""Command ID of the offset DAC for channels 1 to 4."""


def relay_bits(volts_per_div: float, coupling: str) -> int:
    bits = RELAY_ON | (RELAY_DC if coupling == "DC" else 0)
    bits |= 0x20 if volts_per_div <= 1 else 0x40
    bits |= 0x08 if volts_per_div <= 0.1 else 0x10
    return bits


def adc_mux(adc_inputs: int, order: tuple[int, ...]) -> tuple[int, int]:
    """Return the HMCAD1511 input select values for registers 0x3A and 0x3B."""
    # On the 6254BD PCB the BNC inputs select ADC mux bits 4, 3, 2, 1.
    mux = [16 >> ch for ch in order[:adc_inputs] for _ in range(4 // adc_inputs)]
    return mux[0] | mux[1] << 8, mux[2] | mux[3] << 8


def gain_register(ranges, order, adc_inputs: int) -> tuple[int, int]:
    """Return (register, value) of the HMCAD1511 coarse gain for the lane order."""
    gain = sum(GAINS[RANGES.index(ranges[ch])] << (4 * lane) for lane, ch in enumerate(order))
    if adc_inputs == 4:
        return 0x2A, gain
    if adc_inputs == 2:
        return 0x2B, (gain & 0xFF) | ((gain & 0x0F) << 8)
    return 0x2B, (gain & 0x0F) * 0x111
