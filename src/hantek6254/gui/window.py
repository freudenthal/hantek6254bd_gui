"""Main window: a plot of 4 channels, Run, Stop, and Single, and the control panel."""

from __future__ import annotations

import collections
import time
from typing import Callable

import pyqtgraph as pg
from PyQt6.QtCore import QMetaObject, Qt, QThread, pyqtSignal
from PyQt6.QtWidgets import (
    QHBoxLayout, QLabel, QMainWindow, QPushButton, QVBoxLayout, QWidget,
)

from ..acquisition.interface import ScopeDevice
from ..acquisition.simulated import SimulatedScope
from ..device.scope import Settings, Trigger
from .controls import (
    CHANNEL_COLORS, DEFAULT_TIMEBASE, DEPTH, DIVISIONS_X, DIVISIONS_Y, ControlPanel,
    format_rate, format_seconds, format_volts, timebase_rate, trigger_code,
)
from .worker import RUNNING, SINGLE, STOPPED, AcquisitionWorker

__all__ = ["MainWindow", "DEFAULT_SETTINGS", "DEFAULT_TRIGGER", "DEFAULT_LEVEL",
           "CHANNEL_COLORS", "format_volts", "format_rate"]

DEFAULT_SETTINGS = Settings(ranges=(1.0,) * 4, coupling=("DC",) * 4,
                            rate=timebase_rate(DEFAULT_TIMEBASE, 4), depth=DEPTH,
                            channels=(0, 1, 2, 3))
DEFAULT_LEVEL = 1.0
"""Trigger level in volts."""
DEFAULT_TRIGGER = Trigger(source=0, falling=False, level=trigger_code(DEFAULT_LEVEL, 1.0),
                          auto=True)
"""Rising edge on CH1 at 1 V (1 V/div), auto mode."""

SHUTDOWN_WAIT_MS = 3000
NO_DEVICE = "No device"


class MainWindow(QMainWindow):
    request_run = pyqtSignal()
    request_single = pyqtSignal()
    request_stop = pyqtSignal()
    request_configure = pyqtSignal(object, object, object)

    def __init__(self, device_factory: Callable[[], ScopeDevice] = SimulatedScope,
                 settings: Settings = DEFAULT_SETTINGS, trigger: Trigger = DEFAULT_TRIGGER,
                 probes=(1.0, 1.0, 1.0, 1.0), device_name: str = "Simulated device",
                 timebase: float = DEFAULT_TIMEBASE, level: float = DEFAULT_LEVEL,
                 retry_ms: int = 2000):
        super().__init__()
        self.controls = ControlPanel(settings, timebase, trigger, level, probes)
        self.settings, self.trigger, self.probes = self.controls.values()
        self.frame_count = 0
        self.device_ready = False
        self.state = STOPPED
        self._frame_times: collections.deque[float] = collections.deque(maxlen=60)
        self.setWindowTitle(f"Hantek 6254BD — {device_name}")
        self._build_ui()

        self.thread = QThread(self)
        self.worker = AcquisitionWorker(device_factory, self.settings, self.trigger,
                                        self.probes, retry_ms=retry_ms)
        self.worker.moveToThread(self.thread)
        self.thread.started.connect(self.worker.open_device)
        self.thread.finished.connect(self.worker.deleteLater)
        self.request_run.connect(self.worker.run)
        self.request_single.connect(self.worker.single)
        self.request_stop.connect(self.worker.stop)
        self.request_configure.connect(self.worker.configure)
        self.worker.opened.connect(self._on_opened)
        self.worker.closed.connect(self._on_closed)
        self.worker.configured.connect(self._on_configured)
        self.worker.frame_ready.connect(self._on_frame)
        self.worker.state_changed.connect(self._on_state)
        self.worker.failed.connect(self._on_failed)
        self.controls.changed.connect(self._on_controls)
        self.thread.start()

    # User interface

    def _build_ui(self) -> None:
        self.plot = pg.PlotWidget()
        self.plot.setYRange(-DIVISIONS_Y, DIVISIONS_Y, padding=0)
        self.plot.setLabel("left", "Divisions")
        self.plot.getAxis("bottom").enableAutoSIPrefix(False)
        self.plot.showGrid(x=True, y=True, alpha=0.3)
        self.plot.setMouseEnabled(x=False, y=False)
        self.plot.setMenuEnabled(False)
        self.plot.hideButtons()
        self.plot.getAxis("left").setTicks(
            [[(d, str(d)) for d in range(-DIVISIONS_Y, DIVISIONS_Y + 1)]])
        self.legend = self.plot.addLegend(offset=(10, 10))
        self.curves = []
        for ch in range(4):
            curve = self.plot.plot([], [], pen=pg.mkPen(CHANNEL_COLORS[ch], width=1.5),
                                   name=f"CH{ch + 1}")
            self.curves.append(curve)
        self.level_line = pg.InfiniteLine(angle=0, movable=True)
        self.level_line.setZValue(10)
        self.level_line.sigPositionChangeFinished.connect(self._on_level_dragged)
        self.plot.addItem(self.level_line)
        self.plot.addItem(pg.InfiniteLine(pos=0, angle=90, movable=False,
                                          pen=pg.mkPen("#888888", style=Qt.PenStyle.DashLine)))

        self.run_button = QPushButton("Run")
        self.stop_button = QPushButton("Stop")
        self.single_button = QPushButton("Single")
        self.run_button.clicked.connect(self.request_run)
        self.stop_button.clicked.connect(self.request_stop)
        self.single_button.clicked.connect(self.request_single)
        buttons = QHBoxLayout()
        for button in (self.run_button, self.stop_button, self.single_button):
            button.setMinimumWidth(90)
            buttons.addWidget(button)
        buttons.addStretch(1)

        left = QVBoxLayout()
        left.addLayout(buttons)
        left.addWidget(self.plot, 1)
        layout = QHBoxLayout()
        layout.addLayout(left, 1)
        self.controls.setFixedWidth(300)
        layout.addWidget(self.controls)
        central = QWidget()
        central.setLayout(layout)
        self.setCentralWidget(central)

        self.state_label = QLabel("Opening device")
        self.rate_label = QLabel("")
        self.trigger_label = QLabel("")
        self.frames_label = QLabel("Frames: 0")
        self.fps_label = QLabel("")
        self.message_label = QLabel("")
        bar = self.statusBar()
        for label in (self.state_label, self.rate_label, self.trigger_label, self.frames_label,
                      self.fps_label):
            label.setStyleSheet("padding: 0 12px 0 4px")
            bar.addWidget(label)
        bar.addWidget(self.message_label, 1)
        self._show_settings()
        self._update_buttons()

    def _show_settings(self) -> None:
        """Show the control values on the plot: legend, visible curves, axes, level line."""
        timebase = self.controls.timebase
        self.plot.setXRange(-DIVISIONS_X / 2 * timebase, DIVISIONS_X / 2 * timebase, padding=0)
        half = DIVISIONS_X // 2
        self.plot.getAxis("bottom").setTicks(
            [[(d * timebase, format_seconds(d * timebase)) for d in range(-half, half + 1)]])
        self.plot.setLabel("bottom", f"Time ({format_seconds(timebase)}/div)")
        for ch, curve in enumerate(self.curves):
            on = ch in self.settings.channels
            curve.setVisible(on)
            label = self.legend.getLabel(curve)
            if label is not None:
                label.setText(f"CH{ch + 1}  {format_volts(self.controls.scale(ch))}/div"
                              if on else "")
        source = self.trigger.source
        self.level_line.setPen(pg.mkPen(CHANNEL_COLORS[source], width=1.5,
                                        style=Qt.PenStyle.DashLine))
        self.level_line.setBounds((-DIVISIONS_Y, DIVISIONS_Y))
        self.level_line.blockSignals(True)
        self.level_line.setValue(self.controls.level_volts / self.controls.scale(source))
        self.level_line.blockSignals(False)

    def _update_buttons(self) -> None:
        stopped = self.state == STOPPED
        self.run_button.setEnabled(self.device_ready and stopped)
        self.single_button.setEnabled(self.device_ready and stopped)
        self.stop_button.setEnabled(self.device_ready and not stopped)

    # Controls. They run in the GUI thread.

    def _on_controls(self, settings: Settings, trigger: Trigger, probes) -> None:
        self.settings, self.trigger, self.probes = settings, trigger, tuple(probes)
        self._show_settings()
        self.request_configure.emit(settings, trigger, self.probes)

    def _on_level_dragged(self, line) -> None:
        self.controls.set_level(line.value() * self.controls.scale(self.trigger.source))

    # Worker signals. They run in the GUI thread.

    def _on_opened(self, rate: float) -> None:
        self.device_ready = True
        self.rate_label.setText(format_rate(rate))
        self.state_label.setText(STOPPED)
        self.message_label.setText("")
        self._update_buttons()

    def _on_closed(self, message: str) -> None:
        self.device_ready = False
        self.state = STOPPED
        self.state_label.setText(NO_DEVICE)
        self.rate_label.setText("")
        self.message_label.setText(f"{message} Trying again.")
        self._update_buttons()

    def _on_configured(self, rate: float) -> None:
        self.rate_label.setText(format_rate(rate))

    def _on_state(self, state: str) -> None:
        self.state = state
        if self.device_ready:
            self.state_label.setText(state)
        if state in (RUNNING, SINGLE):
            self.message_label.setText("")
            self._frame_times.clear()
            self.fps_label.setText("")
        self._update_buttons()

    def _on_failed(self, message: str) -> None:
        self.message_label.setText(f"Error: {message}")
        self._update_buttons()

    def _on_frame(self, wave, scales) -> None:
        for ch, volts in zip(wave.channels, wave.volts):
            if ch in self.settings.channels:
                self.curves[ch].setData(wave.time, volts / scales[ch])
        self.trigger_label.setText("Triggered" if wave.triggered else "Not triggered")
        self.frame_count += 1
        self.frames_label.setText(f"Frames: {self.frame_count}")
        now = time.perf_counter()
        self._frame_times.append(now)
        if len(self._frame_times) > 1:
            span = self._frame_times[-1] - self._frame_times[0]
            if span > 0:
                self.fps_label.setText(f"{(len(self._frame_times) - 1) / span:.1f} frames/s")

    # Shut-down

    def shutdown(self) -> None:
        """Stop acquisition, close the device in the worker thread, and end the thread."""
        if self.thread.isRunning():
            QMetaObject.invokeMethod(self.worker, "shutdown",
                                     Qt.ConnectionType.BlockingQueuedConnection)
            self.thread.quit()
            self.thread.wait(SHUTDOWN_WAIT_MS)

    def closeEvent(self, event) -> None:  # noqa: N802  (Qt name)
        self.shutdown()
        super().closeEvent(event)
