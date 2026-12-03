"""Device control of the Hantek 6254BD: settings, trigger, and raw capture.

Modules: `scope` (the Scope class: life cycle, settings, trigger, capture), `frontend` (relay
bits, offset DAC commands, ADC input select and coarse gain), `record` (status and address
commands, record start and trigger index), `autocal` (zero calibration and gain match),
`calibration` (EEPROM table and the user calibration files), `timing` (sample rate, depth and
capture window), `generator` (signal generator commands).
"""

from .calibration import Calibration, CalibrationError
from .generator import GeneratorError, GeneratorSettings
from .scope import CaptureError, Frame, Scope, Settings, SettingsError, Trigger
from .timing import DEPTHS, RANGES, depths_for, lane_count, max_rate, sampling_clock

__all__ = [
    "Calibration",
    "CalibrationError",
    "CaptureError",
    "DEPTHS",
    "Frame",
    "GeneratorError",
    "GeneratorSettings",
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
