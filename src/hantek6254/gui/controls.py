"""Control panel: channels, timebase, and trigger. It makes Settings and Trigger values.

The vertical position of each channel and the horizontal position are view settings. The
vertical position moves the trace on the screen only. The horizontal position changes the sample
rate, so that the record (trigger at the centre) covers the screen.
"""

from __future__ import annotations

import math

from PyQt6.QtCore import pyqtSignal
from PyQt6.QtWidgets import (
    QCheckBox, QComboBox, QDoubleSpinBox, QFormLayout, QGridLayout, QGroupBox, QLabel,
    QVBoxLayout, QWidget,
)

from ..acquisition.decode import CODE_MAX, CODE_MIN, volts_to_code
from ..device.scope import Settings, Trigger
from ..device.timing import CLOCK, RANGES, depths_for, divider_rate, lane_count, max_rate

DIVISIONS_X = 10
"""Horizontal divisions on the screen."""
DIVISIONS_Y = 5
"""Vertical divisions above and below the centre."""
DEPTH = 4096
PROBES = (1.0, 10.0, 100.0)
POSITION_LIMIT = 50.0
"""Horizontal position limit in divisions."""
TIMEBASES = tuple(m * 10.0 ** e for e in range(-9, 0) for m in (1, 2, 5) if m * 10.0 ** e >= 5e-9
                  and m * 10.0 ** e <= 0.1 + 1e-12)
"""Seconds per division, 5 ns to 100 ms."""
DEFAULT_TIMEBASE = 0.5e-3
CHANNEL_COLORS = ("#f2c94c", "#56ccf2", "#eb5ea8", "#6fcf97")


def timebase_rate(seconds_per_div: float, lanes: int, depth: int = DEPTH,
                  position: float = 0.0) -> float:
    """The highest sample rate that is not more than depth / ((10 + 2 |position|) * time/div),
    so that the record fills the screen. The trigger is at the record centre, so a horizontal
    position (in divisions) needs a longer record. If the scope cannot sample so fast, the
    maximum rate."""
    target = depth / ((DIVISIONS_X + 2 * abs(position)) * seconds_per_div)
    top = max_rate(lanes)
    if target >= top:
        return top
    if target > CLOCK:
        return float(CLOCK * max(m for m in (1, 2, 4, 8) if CLOCK * m <= target))
    return divider_rate(math.ceil(CLOCK / target - 1e-9))


def trigger_code(volts: float, volts_per_div: float, probe: float = 1.0) -> float:
    """Trigger level as an ADC code, clamped to the ADC range."""
    return min(float(CODE_MAX), max(float(CODE_MIN), volts_to_code(volts, volts_per_div, probe)))


def format_volts(volts: float) -> str:
    return f"{volts * 1000:g} mV" if abs(volts) < 1 else f"{volts:g} V"


def format_rate(rate: float) -> str:
    for scale, unit in ((1e9, "GSa/s"), (1e6, "MSa/s"), (1e3, "kSa/s")):
        if rate >= scale:
            return f"{rate / scale:.4g} {unit}"
    return f"{rate:.4g} Sa/s"


def format_si(value: float | None, unit: str, digits: int = 4) -> str:
    """A value with an SI prefix, for example 1.234 kHz or -12.5 mV."""
    if value is None or not math.isfinite(value):
        return "—"
    value = float(f"{value:.{digits}g}")   # 999.99 is 1 k, not 1000
    if value == 0:
        return f"0 {unit}"
    for scale, prefix in ((1e9, "G"), (1e6, "M"), (1e3, "k"), (1.0, ""), (1e-3, "m"),
                          (1e-6, "µ"), (1e-9, "n")):
        if abs(value) >= scale * (1 - 1e-12):
            return f"{value / scale:.{digits}g} {prefix}{unit}"
    return f"{value / 1e-12:.{digits}g} p{unit}"


def format_seconds(seconds: float) -> str:
    for scale, unit in ((1.0, "s"), (1e-3, "ms"), (1e-6, "µs"), (1e-9, "ns")):
        if abs(seconds) >= scale * (1 - 1e-9):
            return f"{seconds / scale:.4g} {unit}"
    return "0 s" if seconds == 0 else f"{seconds / 1e-9:.4g} ns"


class ControlPanel(QWidget):
    """Controls for the channels, the timebase, and the trigger.

    `changed` sends (Settings, Trigger, probes) after each change by the user. `level_volts` is
    the trigger level at the probe tip.
    """

    changed = pyqtSignal(object, object, object)
    view_changed = pyqtSignal()
    """A vertical position changed. The settings did not change."""

    def __init__(self, settings: Settings, timebase: float = DEFAULT_TIMEBASE,
                 trigger: Trigger = Trigger(), level_volts: float = 1.0,
                 probes=(1.0, 1.0, 1.0, 1.0), parent=None, *, position: float = 0.0,
                 offsets=(0.0,) * 4):
        super().__init__(parent)
        self._updating = False
        self.enabled = [ch in settings.channels for ch in range(4)]
        self.ranges = list(settings.ranges)
        self.coupling = list(settings.coupling)
        self.probes = list(probes)
        self.timebase = timebase
        self.depth = settings.depth
        self.position = float(position)
        """Horizontal position in divisions: the time at the screen centre."""
        self.offsets = [float(v) for v in offsets]
        """Vertical position of each channel in divisions."""
        self.source = trigger.source
        self.falling = trigger.falling
        self.auto = trigger.auto
        self.level_volts = level_volts
        self._build()
        self._refresh()

    # Values

    def settings(self) -> Settings:
        channels = tuple(ch for ch in range(4) if self.enabled[ch])
        lanes = lane_count(channels)
        rate = timebase_rate(self.timebase, lanes, self.depth, self.position)
        return Settings(tuple(self.ranges), tuple(self.coupling), rate, self.depth, channels)

    def scale(self, ch: int) -> float:
        """Volts per division at the probe tip."""
        return self.ranges[ch] * self.probes[ch]

    def trigger(self) -> Trigger:
        code = trigger_code(self.level_volts, self.ranges[self.source], self.probes[self.source])
        return Trigger(self.source, self.falling, code, self.auto)

    def values(self):
        return self.settings(), self.trigger(), tuple(self.probes)

    def center_time(self) -> float:
        """Time at the screen centre in seconds."""
        return self.position * self.timebase

    def set_values(self, settings: Settings, timebase: float, source: int, falling: bool,
                   level_volts: float, probes) -> None:
        """Show other settings (for example of a record), then send `changed` once."""
        self.enabled = [ch in settings.channels for ch in range(4)]
        self.ranges = list(settings.ranges)
        self.coupling = list(settings.coupling)
        self.probes = [float(p) for p in probes]
        self.timebase = min(TIMEBASES, key=lambda t: abs(math.log(t / timebase)))
        lanes = lane_count(settings.channels)
        self.depth = settings.depth if settings.depth in depths_for(lanes) \
            else max(depths_for(lanes))
        self.position = 0.0
        self.source = source if self.enabled[source] else settings.channels[0]
        self.falling = bool(falling)
        self.level_volts = level_volts
        self._change()

    def set_level(self, volts: float) -> None:
        """Set the trigger level (for example from the level line), clamped to the screen."""
        limit = DIVISIONS_Y * self.scale(self.source)
        self.level_volts = min(limit, max(-limit, volts))
        self._refresh()
        self._emit()

    # User interface

    def _build(self) -> None:
        grid = QGridLayout()
        for column, text in enumerate(("", "V/div", "Coupling", "Probe", "Position")):
            grid.addWidget(QLabel(text), 0, column)
        self.channel_boxes, self.range_boxes, self.coupling_boxes, self.probe_boxes = [], [], [], []
        self.offset_boxes = []
        for ch in range(4):
            box = QCheckBox(f"CH{ch + 1}")
            box.setStyleSheet(f"color: {CHANNEL_COLORS[ch]}; font-weight: bold")
            box.toggled.connect(lambda on, ch=ch: self._on_channel(ch, on))
            ranges = QComboBox()
            ranges.currentIndexChanged.connect(lambda i, ch=ch: self._on_range(ch, i))
            coupling = QComboBox()
            coupling.addItems(("DC", "AC"))
            coupling.currentTextChanged.connect(lambda text, ch=ch: self._on_coupling(ch, text))
            probe = QComboBox()
            probe.addItems([f"×{p:g}" for p in PROBES])
            probe.currentIndexChanged.connect(lambda i, ch=ch: self._on_probe(ch, i))
            offset = QDoubleSpinBox()
            offset.setKeyboardTracking(False)
            offset.setRange(-DIVISIONS_Y, DIVISIONS_Y)
            offset.setSingleStep(0.1)
            offset.setDecimals(1)
            offset.setToolTip("Vertical position in divisions (screen only)")
            offset.valueChanged.connect(lambda value, ch=ch: self._on_offset(ch, value))
            for column, widget in enumerate((box, ranges, coupling, probe, offset)):
                grid.addWidget(widget, ch + 1, column)
            self.offset_boxes.append(offset)
            self.channel_boxes.append(box)
            self.range_boxes.append(ranges)
            self.coupling_boxes.append(coupling)
            self.probe_boxes.append(probe)
        channels = QGroupBox("Channels")
        channels.setLayout(grid)

        self.timebase_box = QComboBox()
        self.timebase_box.addItems([f"{format_seconds(t)}/div" for t in TIMEBASES])
        self.timebase_box.currentIndexChanged.connect(self._on_timebase)
        self.rate_hint = QLabel("")
        self.depth_box = QComboBox()
        self.depth_box.currentIndexChanged.connect(self._on_depth)
        self.position_box = QDoubleSpinBox()
        self.position_box.setKeyboardTracking(False)
        self.position_box.setRange(-POSITION_LIMIT, POSITION_LIMIT)
        self.position_box.setSingleStep(0.5)
        self.position_box.setDecimals(1)
        self.position_box.setSuffix(" div")
        self.position_box.setToolTip("Time at the screen centre, in divisions from the trigger")
        self.position_box.valueChanged.connect(self._on_position)
        horizontal = QGroupBox("Horizontal")
        form = QFormLayout()
        form.addRow("Time/div", self.timebase_box)
        form.addRow("Position", self.position_box)
        form.addRow("Depth", self.depth_box)
        form.addRow("Sample rate", self.rate_hint)
        horizontal.setLayout(form)

        self.source_box = QComboBox()
        self.source_box.currentIndexChanged.connect(self._on_source)
        self.edge_box = QComboBox()
        self.edge_box.addItems(("Rising", "Falling"))
        self.edge_box.currentIndexChanged.connect(self._on_edge)
        self.level_box = QDoubleSpinBox()
        self.level_box.setKeyboardTracking(False)
        self.level_box.setSuffix(" V")
        self.level_box.valueChanged.connect(self._on_level)
        self.mode_box = QComboBox()
        self.mode_box.addItems(("Auto", "Normal"))
        self.mode_box.currentIndexChanged.connect(self._on_mode)
        trigger = QGroupBox("Trigger")
        form = QFormLayout()
        form.addRow("Source", self.source_box)
        form.addRow("Edge", self.edge_box)
        form.addRow("Level", self.level_box)
        form.addRow("Mode", self.mode_box)
        trigger.setLayout(form)

        layout = QVBoxLayout()
        for group in (channels, horizontal, trigger):
            layout.addWidget(group)
        layout.addStretch(1)
        self.setLayout(layout)

    def _refresh(self) -> None:
        """Show the current values in the widgets, without change signals."""
        self._updating = True
        try:
            for ch in range(4):
                self.channel_boxes[ch].setChecked(self.enabled[ch])
                box = self.range_boxes[ch]
                box.clear()
                box.addItems([format_volts(v * self.probes[ch]) for v in RANGES])
                box.setCurrentIndex(RANGES.index(self.ranges[ch]))
                self.coupling_boxes[ch].setCurrentText(self.coupling[ch])
                self.probe_boxes[ch].setCurrentIndex(PROBES.index(self.probes[ch]))
                self.offset_boxes[ch].setValue(self.offsets[ch])
            self.timebase_box.setCurrentIndex(
                min(range(len(TIMEBASES)), key=lambda i: abs(TIMEBASES[i] - self.timebase)))
            depths = depths_for(lane_count([ch for ch in range(4) if self.enabled[ch]]))
            self.depth_box.clear()
            self.depth_box.addItems([f"{d} points" for d in depths])
            self.depth_box.setCurrentIndex(depths.index(self.depth))
            self.position_box.setValue(self.position)
            rate = self.settings().rate
            self.rate_hint.setText(format_rate(rate))
            self.source_box.clear()
            sources = [ch for ch in range(4) if self.enabled[ch]]
            self.source_box.addItems([f"CH{ch + 1}" for ch in sources])
            self.source_box.setCurrentIndex(sources.index(self.source))
            self.edge_box.setCurrentIndex(int(self.falling))
            scale = self.scale(self.source)
            self.level_box.setDecimals(max(0, 3 - math.floor(math.log10(scale))))
            self.level_box.setRange(-DIVISIONS_Y * scale, DIVISIONS_Y * scale)
            self.level_box.setSingleStep(scale / 5)
            self.level_box.setValue(self.level_volts)
            self.mode_box.setCurrentIndex(0 if self.auto else 1)
        finally:
            self._updating = False

    def _emit(self) -> None:
        self.changed.emit(*self.values())

    def _change(self) -> None:
        self._clamp_level()
        self._refresh()
        self._emit()

    def _clamp_level(self) -> None:
        limit = DIVISIONS_Y * self.scale(self.source)
        self.level_volts = min(limit, max(-limit, self.level_volts))

    # Widget handlers

    def _on_channel(self, ch: int, on: bool) -> None:
        if self._updating:
            return
        if not on and sum(self.enabled) == 1:
            self._refresh()  # keep one channel on
            return
        self.enabled[ch] = on
        depths = depths_for(lane_count([c for c in range(4) if self.enabled[c]]))
        if self.depth not in depths:
            self.depth = max(depths)
        if not self.enabled[self.source]:
            self.source = next(c for c in range(4) if self.enabled[c])
        self._change()

    def _on_range(self, ch: int, index: int) -> None:
        if self._updating or index < 0:
            return
        self.ranges[ch] = RANGES[index]
        self._change()

    def _on_coupling(self, ch: int, text: str) -> None:
        if self._updating or not text:
            return
        self.coupling[ch] = text
        self._change()

    def _on_probe(self, ch: int, index: int) -> None:
        if self._updating or index < 0:
            return
        if ch == self.source:  # keep the level at the same place on the screen
            self.level_volts *= PROBES[index] / self.probes[ch]
        self.probes[ch] = PROBES[index]
        self._change()

    def _on_timebase(self, index: int) -> None:
        if self._updating or index < 0:
            return
        self.timebase = TIMEBASES[index]
        self._change()

    def _on_depth(self, index: int) -> None:
        if self._updating or index < 0:
            return
        self.depth = depths_for(lane_count([c for c in range(4) if self.enabled[c]]))[index]
        self._change()

    def _on_position(self, value: float) -> None:
        if self._updating:
            return
        self.position = value
        self._change()

    def _on_offset(self, ch: int, value: float) -> None:
        if self._updating:
            return
        self.offsets[ch] = value
        self.view_changed.emit()

    def _on_source(self, index: int) -> None:
        if self._updating or index < 0:
            return
        self.source = [ch for ch in range(4) if self.enabled[ch]][index]
        self._change()

    def _on_edge(self, index: int) -> None:
        if self._updating or index < 0:
            return
        self.falling = bool(index)
        self._change()

    def _on_level(self, value: float) -> None:
        if self._updating:
            return
        self.level_volts = value
        self._change()

    def _on_mode(self, index: int) -> None:
        if self._updating or index < 0:
            return
        self.auto = index == 0
        self._change()
