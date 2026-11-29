"""Automatic measurements of one channel: peak-to-peak, mean, RMS, frequency."""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np

HYSTERESIS = 0.1
"""Hysteresis of the crossing detector, as a part of the peak-to-peak value."""


@dataclass(frozen=True)
class Measurement:
    maximum: float
    minimum: float
    mean: float
    rms: float
    frequency: float | None
    """Hz. None if the record has fewer than 2 rising crossings."""
    clipped: bool = False
    """The record has codes at the ADC limit. The values are not valid."""

    @property
    def peak_to_peak(self) -> float:
        return self.maximum - self.minimum

    @property
    def period(self) -> float | None:
        return 1.0 / self.frequency if self.frequency else None


def rising_crossings(volts: np.ndarray, low: float, mid: float, high: float) -> np.ndarray:
    """Sample positions (with fractions) where the signal goes up through `mid`. A crossing
    counts only if the signal was below `low` before and goes above `high`."""
    n = volts.size
    index = np.arange(n)
    state = np.zeros(n, dtype=np.int8)
    state[volts < low] = -1
    state[volts > high] = 1
    # Fill each 0 with the last state that was not 0.
    last = np.maximum.accumulate(np.where(state != 0, index, 0))
    filled = state[last]
    filled[state[last] == 0] = 0
    edges = np.flatnonzero((filled[1:] == 1) & (filled[:-1] == -1)) + 1
    if edges.size == 0:
        return np.empty(0)
    # The crossing is between the last sample at or below mid and the next sample.
    below = np.maximum.accumulate(np.where(volts <= mid, index, -1))
    j = below[edges]
    j = j[(j >= 0) & (j < n - 1)]
    v0, v1 = volts[j], volts[j + 1]
    step = np.where(v1 != v0, v1 - v0, 1.0)
    return j + np.clip((mid - v0) / step, 0.0, 1.0)


def frequency(volts: np.ndarray, rate: float, resolution: float = 0.0) -> float | None:
    """Frequency in Hz from the rising crossings. None if the signal has no 2 crossings or if
    its peak-to-peak value is not more than `resolution`."""
    if volts.size < 3:
        return None
    top, bottom = float(volts.max()), float(volts.min())
    span = top - bottom
    if span <= resolution or span == 0:
        return None
    mid = (top + bottom) / 2
    crossings = rising_crossings(volts, mid - HYSTERESIS * span, mid, mid + HYSTERESIS * span)
    if crossings.size < 2 or crossings[-1] <= crossings[0]:
        return None
    return (crossings.size - 1) * rate / (crossings[-1] - crossings[0])


def measure(volts, rate: float, resolution: float = 0.0, clipped: bool = False) -> Measurement:
    """Measure one channel. `resolution` is the smallest peak-to-peak value in volts that has a
    frequency (use 2 ADC codes)."""
    data = np.asarray(volts, dtype=np.float64)
    if data.size == 0:
        raise ValueError("No samples to measure.")
    return Measurement(float(data.max()), float(data.min()), float(data.mean()),
                       float(np.sqrt(np.mean(data * data))),
                       frequency(data, rate, resolution), clipped)
