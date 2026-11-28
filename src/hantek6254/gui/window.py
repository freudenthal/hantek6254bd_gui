"""Main window: a plot of 4 channels with Run, Stop, and Single."""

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
from .worker import RUNNING, SINGLE, STOPPED, AcquisitionWorker

DEFAULT_SETTINGS = Settings(ranges=(1.0,) * 4, coupling=("DC",) * 4, rate=1_000_000,
                            depth=4096, channels=(0, 1, 2, 3))
DEFAULT_TRIGGER = Trigger(source=0, falling=False, level=128 + 25 * 1.0 / 1.0, auto=True)
"""Rising edge on CH1 at 1 V (1 V/div), auto mode."""

CHANNEL_COLORS = ("#f2c94c", "#56ccf2", "#eb5ea8", "#6fcf97")
DIVISIONS = 5
SHUTDOWN_WAIT_MS = 3000


def format_volts(volts: float) -> str:
    return f"{volts * 1000:g} mV" if volts < 1 else f"{volts:g} V"


def format_rate(rate: float) -> str:
    for scale, unit in ((1e9, "GSa/s"), (1e6, "MSa/s"), (1e3, "kSa/s")):
        if rate >= scale:
            return f"{rate / scale:g} {unit}"
    return f"{rate:g} Sa/s"


class MainWindow(QMainWindow):
    request_run = pyqtSignal()
    request_single = pyqtSignal()
    request_stop = pyqtSignal()

    def __init__(self, device_factory: Callable[[], ScopeDevice] = SimulatedScope,
                 settings: Settings = DEFAULT_SETTINGS, trigger: Trigger = DEFAULT_TRIGGER,
                 probes=(1.0, 1.0, 1.0, 1.0), device_name: str = "Simulated device"):
        super().__init__()
        self.settings = settings
        self.probes = tuple(probes)
        self.frame_count = 0
        self.device_ready = False
        self.state = STOPPED
        self._frame_times: collections.deque[float] = collections.deque(maxlen=60)
        self.setWindowTitle(f"Hantek 6254BD — {device_name}")
        self._build_ui()

        self.thread = QThread(self)
        self.worker = AcquisitionWorker(device_factory, settings, trigger, probes)
        self.worker.moveToThread(self.thread)
        self.thread.started.connect(self.worker.open_device)
        self.thread.finished.connect(self.worker.deleteLater)
        self.request_run.connect(self.worker.run)
        self.request_single.connect(self.worker.single)
        self.request_stop.connect(self.worker.stop)
        self.worker.opened.connect(self._on_opened)
        self.worker.frame_ready.connect(self._on_frame)
        self.worker.state_changed.connect(self._on_state)
        self.worker.failed.connect(self._on_failed)
        self.thread.start()

    # User interface

    def _build_ui(self) -> None:
        self.plot = pg.PlotWidget()
        self.plot.setYRange(-DIVISIONS, DIVISIONS, padding=0)
        self.plot.setLabel("left", "Divisions")
        self.plot.setLabel("bottom", "Time", units="s")
        self.plot.showGrid(x=True, y=True, alpha=0.3)
        self.plot.setMouseEnabled(x=True, y=False)
        self.plot.addLegend(offset=(10, 10))
        self.curves = []
        for ch in range(4):
            name = f"CH{ch + 1}  {format_volts(self.settings.ranges[ch] * self.probes[ch])}/div"
            curve = self.plot.plot([], [], pen=pg.mkPen(CHANNEL_COLORS[ch], width=1.5), name=name)
            curve.setVisible(ch in self.settings.channels)
            self.curves.append(curve)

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

        layout = QVBoxLayout()
        layout.addLayout(buttons)
        layout.addWidget(self.plot, 1)
        central = QWidget()
        central.setLayout(layout)
        self.setCentralWidget(central)

        self.state_label = QLabel("Opening device")
        self.rate_label = QLabel("")
        self.frames_label = QLabel("Frames: 0")
        self.fps_label = QLabel("")
        self.message_label = QLabel("")
        bar = self.statusBar()
        for label in (self.state_label, self.rate_label, self.frames_label, self.fps_label):
            label.setStyleSheet("padding: 0 12px 0 4px")
            bar.addWidget(label)
        bar.addWidget(self.message_label, 1)
        self._update_buttons()

    def _update_buttons(self) -> None:
        stopped = self.state == STOPPED
        self.run_button.setEnabled(self.device_ready and stopped)
        self.single_button.setEnabled(self.device_ready and stopped)
        self.stop_button.setEnabled(self.device_ready and not stopped)

    # Worker signals. They run in the GUI thread.

    def _on_opened(self, rate: float) -> None:
        self.device_ready = True
        self.rate_label.setText(format_rate(rate))
        self.state_label.setText(STOPPED)
        self._update_buttons()

    def _on_state(self, state: str) -> None:
        self.state = state
        self.state_label.setText(state)
        if state in (RUNNING, SINGLE):
            self.message_label.setText("")
            self._frame_times.clear()
            self.fps_label.setText("")
        self._update_buttons()

    def _on_failed(self, message: str) -> None:
        self.message_label.setText(f"Error: {message}")
        if not self.device_ready:
            self.state_label.setText("No device")
        self._update_buttons()

    def _on_frame(self, wave) -> None:
        if wave.time.size:
            self.plot.setXRange(float(wave.time[0]), float(wave.time[-1]), padding=0)
        for ch, volts in zip(wave.channels, wave.volts):
            scale = self.settings.ranges[ch] * self.probes[ch]
            self.curves[ch].setData(wave.time, volts / scale)
        self.frame_count += 1
        self.frames_label.setText(f"Frames: {self.frame_count}")
        now = time.monotonic()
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
