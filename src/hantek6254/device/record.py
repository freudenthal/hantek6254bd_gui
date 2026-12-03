"""Record addresses of the Hantek 6254BD: the status and address commands, the start address of
a frozen record, and the trigger index in it (stage 190: moved from scope.py).

Adapted from bench_driver.py of hantek6254bd-mac (MIT, Michael Rong), which uses register
knowledge from libhantek6xx4 (BSD-2-Clause, Phil Vachon). See THIRD_PARTY_NOTICES.md.
"""

from __future__ import annotations

import math

from .timing import CLOCK, MEMORY

CMD_STATUS = bytes([0x06, 0x00])
CMD_ADDRESSES = bytes([0x0D, 0x00])

STATUS_TRIGGERED = 0x01
STATUS_READY = 0x02

FULL_MEMORY_OVERRUN = 8
"""Bytes that the scope writes after the reported end address. Measured in stage 090 (1 and 4
lanes, 3.2 to 125 MSa/s): with a full-memory record these bytes overwrite the oldest bytes, so
the record starts 8 bytes after the end address. hantek6254bd-mac does not do this."""

TRIGGER_DELAY_TICKS = (27, 28)
"""Trigger pipeline delay in 125 MHz clock ticks, for a rising and a falling edge. Measured on
this scope in stage 100: 1, 2, and 4 lanes, 1.6 MSa/s to 1 GSa/s, trigger levels from 0.7 to
1.5 divisions. hantek6254bd-mac uses 142 ns from the trigger address."""


def start_address(trigger_addr: int, end_addr: int, length: int, triggered: bool) -> int:
    if length == MEMORY:
        return (end_addr + FULL_MEMORY_OVERRUN) & 0xFFFF
    if not triggered:
        return (end_addr - length) & 0xFFFF
    return (trigger_addr - length // 2) & 0xFFFF


def trigger_index(trigger_addr: int, end_addr: int, start: int, phase: int, lanes: int,
                  rate: float, after_ticks: int, falling: bool = False,
                  multiplier: int = 1) -> int:
    """Return the index of the first sample at or after the trigger edge.

    The end address is the trigger point plus the post-trigger window (cmd 0x10 ``after``). The
    trigger address alone is one sample group early or late in some captures (stage 100). The
    phase byte gives the place in the group of 8 // lanes samples. With 2 lanes and multiplier
    2 (250 MSa/s), phase bit 0 gives the sample in the clock, and bit 3 of end - trigger address
    gives the clock in the group (stage 100)."""
    post = round(after_ticks * rate / CLOCK)
    end = ((end_addr - start) & 0xFFFF) // lanes
    if lanes == 2 and multiplier == 2:
        extra = ((end_addr - trigger_addr) & 0xFFFF) - post * lanes
        offset = (1 - phase % 2) + (2 if extra // 8 % 2 == 0 else 0)
    else:
        offset = (7 - phase) % (8 // lanes)
    delay = TRIGGER_DELAY_TICKS[bool(falling)] * rate / CLOCK
    return math.ceil(end - post + offset - delay - 1e-9)
