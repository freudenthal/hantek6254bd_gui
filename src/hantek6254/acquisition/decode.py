"""Conversion of raw frames to volts and time.

One division is 25 ADC codes and code 128 is 0 V (references section 53). The factory table
gives no gain correction. The volts correction of the frame (stage 135, measured against a DC
reference) multiplies the nominal scale; it is 1 when the scope has no correction file.
"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np

from ..device.scope import Frame

CODES_PER_DIV = 25
CENTER = 128
CODE_MIN = 0
CODE_MAX = 255


def codes_to_volts(codes, volts_per_div: float, probe: float = 1.0,
                   gain: float = 1.0) -> np.ndarray:
    """Convert ADC codes to volts at the probe tip. `gain` is the volts factor of the channel
    and range (true volts / nominal volts)."""
    data = np.frombuffer(codes, dtype=np.uint8) if isinstance(codes, (bytes, bytearray)) \
        else np.asarray(codes)
    return (data.astype(np.float64) - CENTER) * (volts_per_div * probe * gain / CODES_PER_DIV)


def volts_to_code(volts: float, volts_per_div: float, probe: float = 1.0) -> float:
    """Convert a voltage at the probe tip to an ADC code (not rounded, not clipped)."""
    return CENTER + volts * CODES_PER_DIV / (volts_per_div * probe)


def time_origin(frame: Frame) -> int:
    return frame.trigger_index if frame.trigger_index is not None else frame.depth // 2


def time_axis(frame: Frame) -> np.ndarray:
    """Time of each sample in seconds. 0 is the trigger point, or the record centre."""
    return (np.arange(frame.depth, dtype=np.float64) - time_origin(frame)) / frame.rate


@dataclass(frozen=True)
class Waveform:
    channels: tuple[int, ...]
    volts: tuple[np.ndarray, ...]
    """Volts at the probe tip, one array for each enabled channel, in channel order."""
    time: np.ndarray
    rate: float
    triggered: bool
    clipped: tuple[bool, ...]
    """True if the channel has a code at or past its limit codes (Frame.clip_codes; 0 and 255
    at stream gain 1024): the volts are not valid there."""


def decode(frame: Frame, probes=(1.0, 1.0, 1.0, 1.0)) -> Waveform:
    ranges = frame.settings.ranges
    volts, clipped = [], []
    for ch, codes in zip(frame.channels, frame.data):
        raw = np.frombuffer(codes, dtype=np.uint8)
        volts.append(codes_to_volts(raw, ranges[ch], probes[ch], frame.gains[ch]))
        low, high = frame.clip_codes[ch]
        clipped.append(bool(raw.size) and bool(raw.min() <= low or raw.max() >= high))
    return Waveform(frame.channels, tuple(volts), time_axis(frame), frame.rate,
                    frame.triggered, tuple(clipped))
