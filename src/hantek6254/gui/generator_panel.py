"""Signal generator panel: wave, frequency, amplitude, offset, duty, and output on/off.

The panel makes `GeneratorSettings` and emits them on `changed`. It does no device I/O: the
window sends the settings to the worker thread (invariant I-04).
"""

from __future__ import annotations

import math
import re

from PyQt6.QtCore import pyqtSignal
from PyQt6.QtGui import QValidator
from PyQt6.QtWidgets import (
    QAbstractSpinBox, QComboBox, QDoubleSpinBox, QHBoxLayout, QLabel, QPushButton, QWidget,
)

from ..device.generator import DUTY_MAX, DUTY_MIN, FREQUENCY_MAX, OUTPUT_MAX, GeneratorSettings
from .controls import format_si

__all__ = ["GeneratorPanel", "FrequencyBox", "WAVE_NAMES", "FREQUENCY_MIN", "parse_frequency",
           "format_frequency", "step_125"]

WAVE_NAMES = (("Sine", "sine"), ("Square", "square"), ("Ramp", "ramp"), ("DC", "dc"))
FREQUENCY_MIN = 0.001
"""Hz. The frequency box keeps 3 decimals."""
DEFAULT = GeneratorSettings("sine", 1000.0, 1.0, 0.0, 0.5, False)
"""Sine, 1 kHz, 2 Vpp, 0 V, 50 %, output off."""

_PREFIXES = {"": 1.0, "k": 1e3, "K": 1e3, "M": 1e6, "m": 1e-3}
_NUMBER = re.compile(r"^\s*([+-]?(?:\d+\.?\d*|\.\d+)(?:[eE][+-]?\d+)?)\s*([kKMm]?)\s*(?:[hH][zZ])?\s*$")


def parse_frequency(text: str) -> float | None:
    """Read a frequency in Hz from text such as "1000", "2.5k", "1 MHz" or "250 mHz".
    m is milli and M is mega. Returns None if the text is not a number."""
    match = _NUMBER.match(text)
    if match is None:
        return None
    return float(match.group(1)) * _PREFIXES[match.group(2)]


def format_frequency(hertz: float) -> str:
    return format_si(hertz, "Hz", 6)


def step_125(value: float, steps: int) -> float:
    """Go `steps` places up (or down, if negative) in the sequence 1, 2, 5, 10, 20, ..."""
    for _ in range(abs(steps)):
        exponent = math.floor(math.log10(value))
        if steps > 0:
            candidates = [d * 10.0 ** exponent for d in (1, 2, 5, 10)]
            value = next(c for c in candidates if c > value * (1 + 1e-9))
        else:
            candidates = [d * 10.0 ** exponent for d in (5, 2, 1, 0.5)]
            value = next(c for c in candidates if c < value * (1 - 1e-9))
        value = float(f"{value:.6g}")
    return value


class FrequencyBox(QDoubleSpinBox):
    """A spin box for a frequency that shows and reads SI text. The arrows and the mouse
    wheel step in a 1-2-5 sequence."""

    def __init__(self):
        super().__init__()
        self.setDecimals(3)
        self.setRange(FREQUENCY_MIN, FREQUENCY_MAX)
        self.setKeyboardTracking(False)
        self.setCorrectionMode(QAbstractSpinBox.CorrectionMode.CorrectToPreviousValue)

    def textFromValue(self, value: float) -> str:  # noqa: N802  (Qt name)
        return format_frequency(value)

    def valueFromText(self, text: str) -> float:  # noqa: N802
        value = parse_frequency(text)
        return self.value() if value is None else value

    def validate(self, text: str, pos: int):
        value = parse_frequency(text)
        if value is not None and self.minimum() <= value <= self.maximum():
            return QValidator.State.Acceptable, text, pos
        return QValidator.State.Intermediate, text, pos

    def stepBy(self, steps: int) -> None:  # noqa: N802
        self.setValue(min(self.maximum(), max(self.minimum(), step_125(self.value(), steps))))


def _volts_box(suffix: str, low: float, high: float, value: float) -> QDoubleSpinBox:
    box = QDoubleSpinBox()
    box.setDecimals(3)
    box.setSingleStep(0.1)
    box.setRange(low, high)
    box.setValue(value)
    box.setSuffix(suffix)
    box.setKeyboardTracking(False)
    return box


class GeneratorPanel(QWidget):
    """Signal generator controls in one row. `changed(GeneratorSettings)` after each user change.

    The amplitude is shown in Vpp (the settings hold Vpp / 2). The amplitude and offset
    ranges limit each other, so that Vpp / 2 + |offset| ≤ 3.5 V: the panel cannot make
    settings that `GeneratorSettings.validate()` refuses."""

    changed = pyqtSignal(object)

    def __init__(self, settings: GeneratorSettings = DEFAULT):
        super().__init__()
        settings.validate()
        self._busy = False
        self.wave_box = QComboBox()
        for name, key in WAVE_NAMES:
            self.wave_box.addItem(name, key)
        self.wave_box.setToolTip("Ramp: the duty is the rising part (50 % = triangle).")
        self.output_button = QPushButton()
        self.output_button.setCheckable(True)
        self.output_button.setToolTip("Switch the Gen Out output on or off. The output goes "
                                      "off when the window closes.")
        self.frequency_box = FrequencyBox()
        self.frequency_box.setToolTip("Type a value such as 1k, 2.5 MHz or 250 m (mHz). "
                                      "Arrows and wheel: 1-2-5 steps.")
        self.amplitude_box = _volts_box(" Vpp", 0.0, 2 * OUTPUT_MAX, 2 * settings.amplitude)
        self.offset_box = _volts_box(" V", -OUTPUT_MAX, OUTPUT_MAX, settings.offset)
        self.offset_box.setToolTip(f"Vpp / 2 + |offset| ≤ {OUTPUT_MAX:g} V. DC: the output "
                                   "voltage.")
        self.duty_box = QDoubleSpinBox()
        self.duty_box.setDecimals(1)
        self.duty_box.setSingleStep(1.0)
        self.duty_box.setRange(100 * DUTY_MIN, 100 * DUTY_MAX)
        self.duty_box.setSuffix(" %")
        self.duty_box.setKeyboardTracking(False)
        self.offset_label = QLabel("Offset")

        self._busy = True
        self.wave_box.setCurrentIndex([key for _, key in WAVE_NAMES].index(settings.wave))
        self.frequency_box.setValue(settings.frequency)
        self.duty_box.setValue(100 * settings.duty)
        self.output_button.setChecked(settings.enabled)
        self._refresh()
        self._busy = False
        self._sent = self.settings()

        title = QLabel("Signal generator")
        title.setStyleSheet("font-weight: bold")
        row = QHBoxLayout()
        row.setContentsMargins(0, 0, 0, 0)
        row.addWidget(title)
        for label, box, width in (("Wave", self.wave_box, 80),
                                  ("Frequency", self.frequency_box, 110),
                                  ("Amplitude", self.amplitude_box, 85),
                                  (self.offset_label, self.offset_box, 80),
                                  ("Duty", self.duty_box, 70)):
            row.addSpacing(10)
            row.addWidget(QLabel(label) if isinstance(label, str) else label)
            box.setMinimumWidth(width)
            row.addWidget(box)
        row.addSpacing(10)
        self.output_button.setMinimumWidth(90)
        row.addWidget(self.output_button)
        row.addStretch(1)
        self.setLayout(row)

        self.wave_box.currentIndexChanged.connect(self._change)
        self.output_button.toggled.connect(self._change)
        for box in (self.frequency_box, self.amplitude_box, self.offset_box, self.duty_box):
            box.valueChanged.connect(self._change)

    def wave(self) -> str:
        return self.wave_box.currentData()

    def settings(self) -> GeneratorSettings:
        return GeneratorSettings(self.wave(), self.frequency_box.value(),
                                 self.amplitude_box.value() / 2, self.offset_box.value(),
                                 self.duty_box.value() / 100, self.output_button.isChecked())

    def _refresh(self) -> None:
        """Enable the boxes for the wave, set the ranges that keep the settings valid, and
        show the output state."""
        wave = self.wave()
        dc = wave == "dc"
        self.amplitude_box.setEnabled(not dc)
        self.frequency_box.setEnabled(not dc)
        self.duty_box.setEnabled(wave in ("square", "ramp"))
        self.offset_label.setText("DC level" if dc else "Offset")
        # The amplitude first: a change from DC with a large offset makes the amplitude
        # smaller, not the offset.
        self.amplitude_box.setMaximum(2 * (OUTPUT_MAX - abs(self.offset_box.value())))
        limit = OUTPUT_MAX if dc else OUTPUT_MAX - self.amplitude_box.value() / 2
        self.offset_box.setRange(-limit, limit)
        on = self.output_button.isChecked()
        self.output_button.setText("Output on" if on else "Output off")
        self.output_button.setStyleSheet("background-color: #2e7d32; color: white"
                                         if on else "")

    def _change(self, *_args) -> None:
        if self._busy:
            return
        self._busy = True
        try:
            self._refresh()
        finally:
            self._busy = False
        settings = self.settings()
        if settings != self._sent:
            self._sent = settings
            self.changed.emit(settings)
