"""Time axis view: limits, ticks, and zoom factor for the zoom and scroll of the plot.

The time/div window is the 10 divisions around the screen centre of the setting. The view is
the part of the time axis that the plot shows. Zoom and scroll change only the view, never the
settings that are sent to the scope.
"""

from __future__ import annotations

import math

from .controls import DIVISIONS_X, format_seconds

MIN_SAMPLES = 20
"""The view cannot show fewer sample periods than this."""
SAME_SPAN = 1e-6
"""Relative tolerance to find a view that is the time/div window."""
UNITS = ((1.0, "s"), (1e-3, "ms"), (1e-6, "µs"), (1e-9, "ns"))


def window_range(center: float, timebase: float) -> tuple[float, float]:
    """The time/div window: centre ± 5 divisions."""
    half = DIVISIONS_X / 2 * timebase
    return center - half, center + half


def view_limits(window: tuple[float, float], record: tuple[float, float] | None,
                rate: float) -> tuple[float, float, float]:
    """The lowest and highest time that the view can show (the time/div window and the
    record together) and the smallest view span (MIN_SAMPLES sample periods, but not more
    than the full range)."""
    low, high = window
    if record is not None:
        low, high = min(low, record[0]), max(high, record[1])
    return low, high, min(MIN_SAMPLES / rate, high - low)


def zoom_factor(window: tuple[float, float], view: tuple[float, float]) -> float:
    """Window span / view span: 1 at the time/div window, 4 when 4 times zoomed in."""
    return (window[1] - window[0]) / (view[1] - view[0])


def is_window(window: tuple[float, float], view: tuple[float, float]) -> bool:
    span = window[1] - window[0]
    return all(abs(v - w) <= SAME_SPAN * span for v, w in zip(view, window))


def tick_step(span: float) -> float:
    """The smallest step of 1, 2, or 5 × 10^n that puts at most 10 divisions in the span."""
    exponent = math.floor(math.log10(span / DIVISIONS_X))
    for mantissa in (1, 2, 5, 10):
        step = mantissa * 10.0 ** exponent
        if span / step <= DIVISIONS_X * (1 + 1e-9):
            return step
    return 10.0 ** (exponent + 1)


def format_tick(value: float, step: float, unit_scale: float, unit: str) -> str:
    """A tick label in the given unit, with the decimals that the step needs."""
    decimals = max(0, math.ceil(-math.log10(step / unit_scale) - 1e-9))
    text = f"{value / unit_scale:.{decimals}f}"
    if float(text) == 0:
        text = f"{0:.{decimals}f}"   # no "-0"
    return f"{text} {unit}"


def view_ticks(window: tuple[float, float], view: tuple[float, float],
               timebase: float) -> list[tuple[float, str]]:
    """Labelled ticks for the view. At the time/div window: one tick at each division of the
    setting. Zoomed: a tick at each multiple of `tick_step(view span)`."""
    if is_window(window, view):
        return [(window[0] + d * timebase, format_seconds(window[0] + d * timebase))
                for d in range(DIVISIONS_X + 1)]
    low, high = view
    step = tick_step(high - low)
    largest = max(abs(low), abs(high), step)
    unit_scale, unit = next(((s, u) for s, u in UNITS if largest >= s), UNITS[-1])
    first = math.ceil(low / step - 1e-9)
    last = math.floor(high / step + 1e-9)
    return [(k * step, format_tick(k * step, step, unit_scale, unit))
            for k in range(first, last + 1)]


def axis_label(timebase: float, window: tuple[float, float],
               view: tuple[float, float]) -> str:
    """`Time (50 µs/div)`, and when zoomed `Time (50 µs/div, zoom ×4.0, 10 µs/tick)`."""
    if is_window(window, view):
        return f"Time ({format_seconds(timebase)}/div)"
    factor = zoom_factor(window, view)
    zoom = f"{factor:.1f}" if factor >= 0.95 else f"{factor:.2g}"
    step = tick_step(view[1] - view[0])
    return (f"Time ({format_seconds(timebase)}/div, zoom ×{zoom}, "
            f"{format_seconds(step)}/tick)")
