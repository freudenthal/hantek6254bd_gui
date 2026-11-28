"""Device control of the Hantek 6254BD: settings, trigger, and raw capture."""

from .calibration import Calibration, CalibrationError
from .scope import CaptureError, Frame, Scope, Settings, SettingsError, Trigger
from .timing import DEPTHS, RANGES, depths_for, lane_count, max_rate, sampling_clock

__all__ = [
    "Calibration",
    "CalibrationError",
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
