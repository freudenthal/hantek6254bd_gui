"""Sample rate, record depth, and capture window rules of the Hantek 6254BD.

Adapted from bench_driver.py of hantek6254bd-mac (MIT, Michael Rong). See
THIRD_PARTY_NOTICES.md.
"""

from __future__ import annotations

CLOCK = 125_000_000
"""Base sample clock in Hz."""

MEMORY = 65536
"""Sample memory in bytes. depth * lanes must not be more than this."""

DEPTHS = (4096, 8192, 16384, 32768, 65536)

RANGES = (0.002, 0.005, 0.01, 0.02, 0.05, 0.1, 0.2, 0.5, 1.0, 2.0, 5.0, 10.0)
"""Volts per division at the BNC (probe x1)."""

# HMCAD1511 coarse gain code for each range, from hantek6254bd-mac. Verified with the volts
# correction at 5 mV to 10 V/div: stage 100 measured the gain at 0.5 to 10 V/div, stage 135 is
# within ±0.5 % of the FNIRSI meter at 0.01 to 10 V/div, and stage 145 within ±0.35 % at
# 5 mV/div. ASSUMPTION: index 0 (2 mV/div, code 13). Stage 145 found code 13 at its nominal
# gain, but the volts factor repeats only to about ±2 % there (G-15).
GAINS = (13, 10, 7, 5, 2, 0, 5, 2, 0, 5, 2, 0)

# Capture window constants from hantek6254bd-mac (ticks of the 125 MHz clock). The `after`
# value of capture_window() is verified: in the stage 100 address replies, end - trigger is
# the post-trigger bytes + 8 to 56. ASSUMPTION: WINDOW_PRE_TICKS and the margin in `before`
# (not measured).
WINDOW_MARGIN_SAMPLES = 1024
WINDOW_PRE_TICKS = 9228


def lane_count(channels) -> int:
    """FPGA lanes for a set of enabled channels. Three channels use four lanes."""
    return 4 if len(channels) >= 3 else len(channels)


def depths_for(lanes: int) -> tuple[int, ...]:
    """Record depths per channel that fit the sample memory."""
    return tuple(depth for depth in DEPTHS if depth * lanes <= MEMORY)


def divider_rate(divider: int) -> float:
    # The FPGA implements register value 1 (divider 2) as divide by 2.5.
    return CLOCK / (2.5 if divider == 2 else divider)


def sampling_clock(requested: float, lanes: int) -> tuple[float, int, int]:
    """Return (actual rate in Hz, divider, multiplier) for a requested rate."""
    if requested <= 0 or lanes not in (1, 2, 4):
        raise ValueError("Invalid sample rate or lane count")
    if requested <= CLOCK:
        approximate = max(1, round(CLOCK / requested))
        choices = {1, 2, 3, approximate, max(1, approximate - 1), approximate + 1}
        divider = min(sorted(choices), key=lambda d: abs(divider_rate(d) - requested))
        return divider_rate(divider), divider, 1
    multiplier = min((m for m in (1, 2, 4, 8) if m * lanes <= 8),
                     key=lambda m: abs(CLOCK * m - requested))
    return float(CLOCK * multiplier), 1, multiplier


def max_rate(lanes: int) -> float:
    return float(CLOCK * max(m for m in (1, 2, 4, 8) if m * lanes <= 8))


def capture_window(depth: int, lanes: int, rate: float) -> tuple[int, int]:
    """Return (ticks before, ticks after) the trigger for cmd 0x10. The trigger is at the
    centre of the record."""
    ticks_per_sample = CLOCK / rate
    half = round(depth / 2 * ticks_per_sample)
    margin = round(WINDOW_MARGIN_SAMPLES * ticks_per_sample)
    before = half + margin + WINDOW_PRE_TICKS
    after = half + (margin if depth * lanes < MEMORY else 0)
    return before, after
