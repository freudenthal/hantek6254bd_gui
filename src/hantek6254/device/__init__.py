"""Device control of the Hantek 6254BD: settings, trigger, and raw capture."""

from .scope import CaptureError, Frame, Scope, Settings, SettingsError, Trigger
from .timing import DEPTHS, RANGES, depths_for, lane_count, max_rate, sampling_clock

__all__ = [
    "CaptureError",
    "DEPTHS",
    "Frame",
    "RANGES",
    "Scope",
    "Settings",
    "SettingsError",
    "Trigger",
    "depths_for",
    "lane_count",
    "max_rate",
    "sampling_clock",
]
