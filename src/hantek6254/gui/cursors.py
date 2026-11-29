"""Time and voltage cursors: two movable lines on the plot and a readout."""

from __future__ import annotations

import pyqtgraph as pg
from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import QComboBox, QFormLayout, QGroupBox, QLabel

from .controls import CHANNEL_COLORS, DIVISIONS_X, DIVISIONS_Y, format_si

OFF, TIME, VOLTAGE = "Off", "Time", "Voltage"
MODES = (OFF, TIME, VOLTAGE)
START = 2.0
"""A new cursor pair is put at this many divisions from the screen centre."""


class Cursors(QGroupBox):
    """Cursor controls and lines. The window calls `set_view()` after each view change."""

    def __init__(self, plot: pg.PlotWidget, parent=None):
        super().__init__("Cursors", parent)
        self.plot = plot
        self.timebase = 1e-3
        self.center = 0.0
        self.scales = [1.0] * 4
        self.offsets = [0.0] * 4
        self.mode_box = QComboBox()
        self.mode_box.addItems(MODES)
        self.mode_box.currentTextChanged.connect(self._on_mode)
        self.channel_box = QComboBox()
        self.channel_box.addItems([f"CH{ch + 1}" for ch in range(4)])
        self.channel_box.currentIndexChanged.connect(self._on_channel)
        self.readout = QLabel("")
        self.readout.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        form = QFormLayout()
        form.addRow("Mode", self.mode_box)
        form.addRow("Channel", self.channel_box)
        form.addRow(self.readout)
        self.setLayout(form)

        pen = pg.mkPen("#dddddd", width=1, style=Qt.PenStyle.DotLine)
        self.time_lines = [pg.InfiniteLine(angle=90, movable=True, pen=pen,
                                           label=f"t{i + 1}", labelOpts={"position": 0.95})
                           for i in range(2)]
        self.volt_lines = [pg.InfiniteLine(angle=0, movable=True, pen=pen,
                                           label=f"V{i + 1}", labelOpts={"position": 0.03})
                           for i in range(2)]
        for line in self.time_lines + self.volt_lines:
            line.setVisible(False)
            line.setZValue(20)
            line.sigPositionChanged.connect(self._update)
            plot.addItem(line)
        self._on_channel(0)
        self._on_mode(OFF)

    @property
    def mode(self) -> str:
        return self.mode_box.currentText()

    @property
    def channel(self) -> int:
        return self.channel_box.currentIndex()

    def set_view(self, view: tuple[float, float], scales, offsets) -> None:
        """The visible time range in seconds, and the volts per division and vertical
        position in divisions of each channel. When neither time line is in the view, the
        two lines move into it. Thus a zoom or scroll that leaves one line keeps the pair."""
        low, high = view
        self.center = (low + high) / 2
        self.timebase = (high - low) / DIVISIONS_X
        self.scales, self.offsets = list(scales), list(offsets)
        if self.mode == TIME:
            if not any(low <= line.value() <= high for line in self.time_lines):
                self._place_time()
        self._update()

    def time_values(self) -> tuple[float, float]:
        return self.time_lines[0].value(), self.time_lines[1].value()

    def volt_values(self) -> tuple[float, float]:
        ch = self.channel
        return tuple((line.value() - self.offsets[ch]) * self.scales[ch]
                     for line in self.volt_lines)

    def _place_time(self) -> None:
        for line, sign in zip(self.time_lines, (-1, 1)):
            line.blockSignals(True)
            line.setValue(self.center + sign * START * self.timebase)
            line.blockSignals(False)

    def _on_mode(self, mode: str) -> None:
        if mode == TIME:
            self._place_time()
        elif mode == VOLTAGE:
            for line, value in zip(self.volt_lines, (START, -START)):
                line.blockSignals(True)
                line.setValue(value)
                line.blockSignals(False)
        for line in self.time_lines:
            line.setVisible(mode == TIME)
            line.setBounds((None, None))
        for line in self.volt_lines:
            line.setVisible(mode == VOLTAGE)
            line.setBounds((-DIVISIONS_Y, DIVISIONS_Y))
        self.channel_box.setEnabled(mode == VOLTAGE)
        self._update()

    def _on_channel(self, ch: int) -> None:
        color = CHANNEL_COLORS[ch]
        for line in self.volt_lines:
            line.setPen(pg.mkPen(color, width=1, style=Qt.PenStyle.DotLine))
        self._update()

    def _update(self, *_args) -> None:
        if self.mode == TIME:
            t1, t2 = self.time_values()
            dt = t2 - t1
            text = (f"t1 = {format_si(t1, 's')}\nt2 = {format_si(t2, 's')}\n"
                    f"Δt = {format_si(dt, 's')}\n"
                    f"1/Δt = {format_si(1 / abs(dt), 'Hz') if dt else '—'}")
        elif self.mode == VOLTAGE:
            v1, v2 = self.volt_values()
            text = (f"V1 = {format_si(v1, 'V')}\nV2 = {format_si(v2, 'V')}\n"
                    f"ΔV = {format_si(v1 - v2, 'V')}")
        else:
            text = ""
        self.readout.setText(text)
        self.readout.setVisible(bool(text))
