"""Main window: a plot of 4 channels, Run, Stop, and Single, the control panel, measurements,
cursors, the signal generator panel, and the File menu (record save, replay, and CSV
export)."""

from __future__ import annotations

import collections
import dataclasses
import datetime
import logging
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

import pyqtgraph as pg
from PyQt6.QtCore import QByteArray, QMetaObject, QSize, Qt, QThread, pyqtSignal
from PyQt6.QtGui import QAction, QColor, QKeySequence, QPainter
from PyQt6.QtWidgets import (
    QAbstractItemView, QFileDialog, QHBoxLayout, QHeaderView, QLabel, QMainWindow, QMessageBox,
    QPushButton, QSizePolicy, QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget,
)

from ..acquisition.decode import CODES_PER_DIV, Waveform
from ..acquisition.interface import ScopeDevice
from ..acquisition.simulated import SimulatedScope
from ..analysis.measure import measure
from ..analysis.records import EXTENSION, Record, RecordError
from ..device.scope import Settings, Trigger
from .controls import (
    CHANNEL_COLORS, DEFAULT_TIMEBASE, DEPTH, DIVISIONS_Y, ControlPanel,
    format_rate, format_si, format_volts, timebase_rate, trigger_code,
)
from .cursors import Cursors
from .generator_panel import GeneratorPanel
from .state import WindowState
from .state import load as load_state
from .state import save as save_state
from .view import axis_label, view_limits, view_ticks, window_range
from .worker import RUNNING, SINGLE, STOPPED, AcquisitionWorker, CalStatus

log = logging.getLogger("hantek6254")
"""The logger of launcher.log (the log file when an entry has set it up)."""


class ElidedLabel(QLabel):
    """A label that shows its text elided at its width. text() and the tooltip keep the full
    text, and the label cannot make the window wider (stage 170)."""

    def __init__(self, text: str = ""):
        super().__init__(text)
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.setToolTip(text)

    def setText(self, text: str) -> None:  # noqa: N802  (Qt name)
        super().setText(text)
        self.setToolTip(text)

    def minimumSizeHint(self) -> QSize:  # noqa: N802  (Qt name)
        return QSize(0, super().minimumSizeHint().height())

    def displayed_text(self) -> str:
        """The text as the label paints it."""
        return self.fontMetrics().elidedText(self.text(), Qt.TextElideMode.ElideRight,
                                             self.contentsRect().width())

    def paintEvent(self, event) -> None:  # noqa: N802  (Qt name)
        painter = QPainter(self)
        painter.drawText(self.contentsRect(), int(self.alignment().value),
                         self.displayed_text())
        painter.end()


CAL_WORDS = (("zero", "zero", "Zero trim"), ("gain", "gain", "Gain match"),
             ("volts", "volts", "Volts correction"))
"""(CalStatus field, word in the label, name in the tooltip)."""


def cal_text(cal: CalStatus) -> str:
    """`Cal: zero gain volts`: a word becomes `-` when that file is not in use."""
    return "Cal: " + " ".join(word if getattr(cal, field) else "-"
                              for field, word, _ in CAL_WORDS)


def cal_tooltip(cal: CalStatus) -> str:
    lines = [f"Device: {cal.device_id or 'unknown'}"]
    for field, _, name in CAL_WORDS:
        count, path = getattr(cal, field), getattr(cal, f"{field}_path")
        if count:
            state = f"in use ({count} entries)"
        elif path is None or not path.is_file():
            state = "no file"
        else:
            state = "not used (another scope or empty)"
        lines.append(f"{name}: {state}" + (f", {path}" if path is not None else ""))
    lines.append(f"Generator trim: {'yes' if cal.generator else 'no'}")
    return "\n".join(lines)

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
MEASURE_INTERVAL_S = 0.25
"""While Running, the measurement table changes at most this often."""
COLUMNS = ("Vpp", "Max", "Min", "Mean", "RMS", "Freq", "Period", "")
RECORD_FILTER = f"Hantek 6254 records (*{EXTENSION});;All files (*)"
CSV_FILTER = "CSV files (*.csv);;All files (*)"


@dataclass(frozen=True)
class Capture:
    """The last capture: a live frame with the trigger settings at its arrival, or a record."""
    wave: Waveform
    record: Record


class MainWindow(QMainWindow):
    request_run = pyqtSignal()
    request_single = pyqtSignal()
    request_stop = pyqtSignal()
    request_configure = pyqtSignal(object, object, object)
    request_generator = pyqtSignal(object)

    def __init__(self, device_factory: Callable[[], ScopeDevice] = SimulatedScope,
                 settings: Settings = DEFAULT_SETTINGS, trigger: Trigger = DEFAULT_TRIGGER,
                 probes=(1.0, 1.0, 1.0, 1.0), device_name: str = "Simulated device",
                 timebase: float = DEFAULT_TIMEBASE, level: float = DEFAULT_LEVEL,
                 retry_ms: int = 2000, state_path=None):
        super().__init__()
        # Stage 180: with a state path, the saved setup replaces the arguments. With no path
        # (simulated device, instruments, tests) no file is read or written.
        self.state_path = Path(state_path) if state_path is not None else None
        saved, self._state_message = (load_state(self.state_path) if self.state_path
                                      else (None, None))
        position, offsets = 0.0, (0.0,) * 4
        if saved is not None:
            settings = Settings(saved.ranges, saved.coupling, DEFAULT_SETTINGS.rate, saved.depth,
                                saved.channels)
            trigger = Trigger(saved.source, saved.falling, DEFAULT_TRIGGER.level, saved.auto)
            probes, timebase, level = saved.probes, saved.timebase, saved.level
            position, offsets = saved.position, saved.offsets
        self.controls = ControlPanel(settings, timebase, trigger, level, probes,
                                     position=position, offsets=offsets)
        self.settings, self.trigger, self.probes = self.controls.values()
        self.frame_count = 0
        self.device_ready = False
        self.state = STOPPED
        self.capture: Capture | None = None
        self.replay_name: str | None = None
        self.folder = Path.home()
        if saved is not None and Path(saved.folder).is_dir():
            self.folder = Path(saved.folder)
        self._saved = saved
        self._measured_at = -1.0
        self._frame_times: collections.deque[float] = collections.deque(maxlen=60)
        self._window: tuple[float, float] | None = None
        self._limits: tuple[float, float, float] | None = None
        self._log_last: str | None = None
        self._log_level = logging.INFO
        self._log_repeats = 0
        self.setWindowTitle(f"Hantek 6254BD — {device_name}")
        self._build_ui()
        if self.state_path is not None:
            if saved is not None:
                self.cursors.mode_box.setCurrentText(saved.cursor_mode)
            if saved is None or not saved.geometry \
                    or not self.restoreGeometry(QByteArray(saved.geometry)):
                self.resize(1400, 760)
        if self._state_message:
            log.warning(self._state_message)
            self.message_label.setText(self._state_message)

        self.thread = QThread(self)
        self.worker = AcquisitionWorker(device_factory, self.settings, self.trigger,
                                        self.probes, retry_ms=retry_ms,
                                        generator=self.generator.settings())
        self.worker.moveToThread(self.thread)
        self.thread.started.connect(self.worker.open_device)
        self.thread.finished.connect(self.worker.deleteLater)
        self.request_run.connect(self.worker.run)
        self.request_single.connect(self.worker.single)
        self.request_stop.connect(self.worker.stop)
        self.request_configure.connect(self.worker.configure)
        self.request_generator.connect(self.worker.set_generator)
        self.worker.opened.connect(self._on_opened)
        self.worker.closed.connect(self._on_closed)
        self.worker.configured.connect(self._on_configured)
        self.worker.frame_ready.connect(self._on_frame)
        self.worker.state_changed.connect(self._on_state)
        self.worker.failed.connect(self._on_failed)
        self.controls.changed.connect(self._on_controls)
        self.controls.view_changed.connect(self._show_settings)
        self.generator.changed.connect(self.request_generator)
        self.thread.start()

    # User interface

    def _build_ui(self) -> None:
        self.plot = pg.PlotWidget()
        self.plot.setYRange(-DIVISIONS_Y, DIVISIONS_Y, padding=0)
        self.plot.setLabel("left", "Divisions")
        self.plot.getAxis("bottom").enableAutoSIPrefix(False)
        self.plot.showGrid(x=True, y=True, alpha=0.3)
        # Zoom and scroll: the wheel zooms the time axis around the mouse pointer, a left drag
        # scrolls it, a right drag zooms it. The voltage axis does not move.
        self.plot.setMouseEnabled(x=True, y=False)
        self.plot.setMenuEnabled(False)
        self.plot.hideButtons()
        self.plot.getViewBox().sigXRangeChanged.connect(self._on_view_range)
        self.plot.scene().sigMouseClicked.connect(self._on_plot_clicked)
        self.plot.getAxis("left").setTicks(
            [[(d, str(d)) for d in range(-DIVISIONS_Y, DIVISIONS_Y + 1)]])
        self.legend = self.plot.addLegend(offset=(10, 10))
        self.curves = []
        for ch in range(4):
            curve = self.plot.plot([], [], pen=pg.mkPen(CHANNEL_COLORS[ch], width=1.5),
                                   name=f"CH{ch + 1}")
            curve.setDownsampling(auto=True, method="peak")
            curve.setClipToView(True)
            self.curves.append(curve)
        self.level_line = pg.InfiniteLine(angle=0, movable=True)
        self.level_line.setZValue(10)
        self.level_line.sigPositionChangeFinished.connect(self._on_level_dragged)
        self.plot.addItem(self.level_line)
        self.plot.addItem(pg.InfiniteLine(pos=0, angle=90, movable=False,
                                          pen=pg.mkPen("#888888", style=Qt.PenStyle.DashLine)))
        self.cursors = Cursors(self.plot)
        # The saved generator settings come back with the output off (decision §140).
        self.generator = GeneratorPanel(self._saved.generator) if self._saved else GeneratorPanel()

        self.run_button = QPushButton("Run")
        self.stop_button = QPushButton("Stop")
        self.single_button = QPushButton("Single")
        self.reset_zoom_button = QPushButton("Reset zoom")
        self.reset_zoom_button.setToolTip(
            "Show the time/div window again. Mouse wheel: zoom. Drag: scroll. "
            "Double-click: reset.")
        self.run_button.clicked.connect(self.request_run)
        self.stop_button.clicked.connect(self.request_stop)
        self.single_button.clicked.connect(self.request_single)
        self.reset_zoom_button.clicked.connect(self.reset_zoom)
        buttons = QHBoxLayout()
        for button in (self.run_button, self.stop_button, self.single_button,
                       self.reset_zoom_button):
            button.setMinimumWidth(90)
            buttons.addWidget(button)
        buttons.addStretch(1)

        self.table = QTableWidget(4, len(COLUMNS))
        self.table.setHorizontalHeaderLabels(COLUMNS)
        self.table.setVerticalHeaderLabels([f"CH{ch + 1}" for ch in range(4)])
        for ch in range(4):
            self.table.verticalHeaderItem(ch).setForeground(QColor(CHANNEL_COLORS[ch]))
            for column in range(len(COLUMNS)):
                item = QTableWidgetItem("")
                item.setTextAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
                self.table.setItem(ch, column, item)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.NoSelection)
        self.table.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        self.table.verticalHeader().setDefaultSectionSize(22)
        self.table.setFixedHeight(4 * 22 + self.table.horizontalHeader().sizeHint().height() + 4)

        left = QVBoxLayout()
        left.addLayout(buttons)
        left.addWidget(self.plot, 1)
        left.addWidget(self.table)
        left.addWidget(self.generator)
        side = QVBoxLayout()
        side.addWidget(self.controls)
        side.addWidget(self.cursors)
        side.addStretch(1)
        side_widget = QWidget()
        side_widget.setLayout(side)
        side_widget.setFixedWidth(380)
        layout = QHBoxLayout()
        layout.addLayout(left, 1)
        layout.addWidget(side_widget)
        central = QWidget()
        central.setLayout(layout)
        self.setCentralWidget(central)

        menu = self.menuBar().addMenu("&File")
        self.open_action = QAction("&Open record…", self)
        self.open_action.setShortcut(QKeySequence.StandardKey.Open)
        self.open_action.triggered.connect(self.ask_open_record)
        self.save_action = QAction("&Save record…", self)
        self.save_action.setShortcut(QKeySequence.StandardKey.Save)
        self.save_action.triggered.connect(self.ask_save_record)
        self.export_action = QAction("&Export CSV…", self)
        self.export_action.setShortcut(QKeySequence("Ctrl+E"))
        self.export_action.triggered.connect(self.ask_export_csv)
        quit_action = QAction("&Quit", self)
        quit_action.setShortcut(QKeySequence.StandardKey.Quit)
        quit_action.triggered.connect(self.close)
        for action in (self.open_action, self.save_action, self.export_action):
            menu.addAction(action)
        menu.addSeparator()
        menu.addAction(quit_action)

        self.state_label = QLabel("Opening device")
        self.rate_label = QLabel("")
        self.trigger_label = QLabel("")
        self.frames_label = QLabel("Frames: 0")
        self.fps_label = QLabel("")
        self.cal_label = QLabel("")
        self.message_label = ElidedLabel("")
        bar = self.statusBar()
        for label in (self.state_label, self.rate_label, self.trigger_label, self.frames_label,
                      self.fps_label, self.cal_label):
            label.setStyleSheet("padding: 0 12px 0 4px")
            bar.addWidget(label)
        bar.addWidget(self.message_label, 1)
        self._show_settings()
        self._update_buttons()

    def _show_settings(self) -> None:
        """Show the control values on the plot: legend, visible curves, axes, level line,
        cursors, and the last capture."""
        window = window_range(self.controls.center_time(), self.controls.timebase)
        if window != self._window:
            self._window = window
            self.reset_zoom()   # a time/div or horizontal position change
        else:
            self._update_limits()
        offsets = self.controls.offsets
        for ch, curve in enumerate(self.curves):
            on = ch in self.settings.channels
            curve.setVisible(on)
            label = self.legend.getLabel(curve)
            if label is not None:
                text = f"CH{ch + 1}  {format_volts(self.controls.scale(ch))}/div"
                if offsets[ch]:
                    text += f"  {offsets[ch]:+.1f} div"
                label.setText(text if on else "")
        source = self.trigger.source
        offset = offsets[source]
        self.level_line.setPen(pg.mkPen(CHANNEL_COLORS[source], width=1.5,
                                        style=Qt.PenStyle.DashLine))
        self.level_line.setBounds((max(-DIVISIONS_Y, offset - DIVISIONS_Y),
                                   min(DIVISIONS_Y, offset + DIVISIONS_Y)))
        self.level_line.blockSignals(True)
        self.level_line.setValue(self.controls.level_volts / self.controls.scale(source) + offset)
        self.level_line.blockSignals(False)
        self.cursors.set_view(self.view_range(),
                              [self.controls.scale(ch) for ch in range(4)], offsets)
        self._draw()

    # Zoom and scroll of the time axis. View only: the settings do not change.

    def view_range(self) -> tuple[float, float]:
        low, high = self.plot.getViewBox().viewRange()[0]
        return float(low), float(high)

    def reset_zoom(self) -> None:
        """Show the time/div window: centre ± 5 divisions of the setting."""
        self._update_limits()
        self.plot.setXRange(*self._window, padding=0)
        self._on_view_range()

    def _update_limits(self) -> None:
        """The view stays in the time/div window and the record of the last capture, and
        shows at least MIN_SAMPLES sample periods."""
        wave = self.capture.wave if self.capture is not None else None
        record = (float(wave.time[0]), float(wave.time[-1])) \
            if wave is not None and len(wave.time) > 1 else None
        rate = wave.rate if wave is not None else self.settings.rate
        limits = view_limits(self._window, record, rate)
        if limits != self._limits:
            self._limits = limits
            low, high, span = limits
            self.plot.getViewBox().setLimits(xMin=low, xMax=high, minXRange=span,
                                             maxXRange=high - low)

    def _on_view_range(self, *_args) -> None:
        if self._window is None:
            return
        view = self.view_range()
        timebase = self.controls.timebase
        self.plot.getAxis("bottom").setTicks([view_ticks(self._window, view, timebase)])
        self.plot.setLabel("bottom", axis_label(timebase, self._window, view))
        self.cursors.set_view(view, [self.controls.scale(ch) for ch in range(4)],
                              self.controls.offsets)

    def _on_plot_clicked(self, event) -> None:
        if event.double() and event.button() == Qt.MouseButton.LeftButton:
            self.reset_zoom()

    def _draw(self) -> None:
        """Draw the last capture with the V/div and the vertical positions of now."""
        if self.capture is None:
            return
        wave = self.capture.wave
        for ch, curve in enumerate(self.curves):
            if ch in wave.channels and ch in self.settings.channels:
                volts = wave.volts[wave.channels.index(ch)]
                curve.setData(wave.time, volts / self.controls.scale(ch)
                              + self.controls.offsets[ch])
            else:
                curve.setData([], [])

    def _update_measurements(self) -> None:
        self._measured_at = time.perf_counter()
        wave = self.capture.wave if self.capture else None
        for ch in range(4):
            shown = ch in self.settings.channels
            self.table.setRowHidden(ch, not shown)
            values = [""] * len(COLUMNS)
            if wave is not None and shown and ch in wave.channels:
                i = wave.channels.index(ch)
                resolution = 2 * self.capture.record.scales[ch] \
                    * self.capture.record.probes[ch] / CODES_PER_DIV
                m = measure(wave.volts[i], wave.rate, resolution, wave.clipped[i])
                values = [format_si(m.peak_to_peak, "V"), format_si(m.maximum, "V"),
                          format_si(m.minimum, "V"), format_si(m.mean, "V"),
                          format_si(m.rms, "V"), format_si(m.frequency, "Hz"),
                          format_si(m.period, "s"), "Clipped" if m.clipped else ""]
            for column, text in enumerate(values):
                self.table.item(ch, column).setText(text)

    def _update_buttons(self) -> None:
        stopped = self.state == STOPPED
        self.run_button.setEnabled(self.device_ready and stopped)
        self.single_button.setEnabled(self.device_ready and stopped)
        self.stop_button.setEnabled(self.device_ready and not stopped)
        self.save_action.setEnabled(self.capture is not None)
        self.export_action.setEnabled(self.capture is not None)

    # Controls. They run in the GUI thread.

    def _on_controls(self, settings: Settings, trigger: Trigger, probes) -> None:
        self.settings, self.trigger, self.probes = settings, trigger, tuple(probes)
        self._show_settings()
        if self.state != RUNNING and self.capture is not None:
            self._update_measurements()
        self.request_configure.emit(settings, trigger, self.probes)

    def _on_level_dragged(self, line) -> None:
        source = self.trigger.source
        self.controls.set_level((line.value() - self.controls.offsets[source])
                                * self.controls.scale(source))

    # Files

    def _default_name(self, suffix: str) -> str:
        if self.replay_name and suffix == EXTENSION:
            return str(self.folder / self.replay_name)
        stamp = datetime.datetime.now().strftime("%Y%m%d-%H%M%S")
        return str(self.folder / f"hantek6254-{stamp}{suffix}")

    def _warn(self, title: str, message: str) -> None:
        self.message_label.setText(f"Error: {message}")
        QMessageBox.warning(self, title, message)

    def ask_open_record(self) -> None:
        name, _ = QFileDialog.getOpenFileName(self, "Open record", str(self.folder),
                                              RECORD_FILTER)
        if name:
            self.open_record(name)

    def ask_save_record(self) -> None:
        if self.capture is None:
            return
        name, _ = QFileDialog.getSaveFileName(self, "Save record",
                                              self._default_name(EXTENSION), RECORD_FILTER)
        if name:
            self.save_record(name)

    def ask_export_csv(self) -> None:
        if self.capture is None:
            return
        name, _ = QFileDialog.getSaveFileName(self, "Export CSV", self._default_name(".csv"),
                                              CSV_FILTER)
        if name:
            self.export_csv(name)

    def open_record(self, filename) -> bool:
        """Stop the acquisition and show a record. Run or Single goes back to live frames."""
        path = Path(filename)
        try:
            record = Record.load(path)
        except RecordError as exc:
            self._warn("Open record", str(exc))
            return False
        self.folder = path.parent
        self.replay_name = path.name
        self.request_stop.emit()
        self.capture = Capture(record.waveform(), record)
        self.controls.set_values(record.settings, record.time_div, record.source,
                                 record.slope == "Falling", record.level, record.probes)
        self._show_settings()
        self.reset_zoom()
        self._update_measurements()
        self.state_label.setText(f"Replay: {path.name}")
        self.rate_label.setText(format_rate(record.rate))
        self.trigger_label.setText("Triggered" if record.trigger_index is not None
                                   else "Not triggered")
        self.message_label.setText(f"Opened {path.name}.")
        self._update_buttons()
        return True

    def save_record(self, filename) -> bool:
        path = Path(filename)
        if not path.suffix:
            path = path.with_suffix(EXTENSION)
        try:
            self.capture.record.save(path)
        except (OSError, ValueError) as exc:
            self._warn("Save record", f"Cannot save {path.name}: {exc}")
            return False
        self.folder = path.parent
        self.message_label.setText(f"Saved {path.name}.")
        return True

    def export_csv(self, filename) -> bool:
        path = Path(filename)
        if not path.suffix:
            path = path.with_suffix(".csv")
        try:
            self.capture.record.write_csv(path)
        except OSError as exc:
            self._warn("Export CSV", f"Cannot write {path.name}: {exc.strerror or exc}")
            return False
        self.folder = path.parent
        self.message_label.setText(f"Exported {path.name}.")
        return True

    # Worker signals. They run in the GUI thread.

    def _log(self, level: int, text: str) -> None:
        """Log a device event. A line equal to the last one only counts; the next different
        line (or the close) first writes the count."""
        if text == self._log_last:
            self._log_repeats += 1
            return
        self._log_flush()
        log.log(level, text)
        self._log_last, self._log_level = text, level

    def _log_flush(self) -> None:
        if self._log_repeats:
            log.log(self._log_level, "The last message repeated %d times.", self._log_repeats)
            self._log_repeats = 0

    def _on_opened(self, rate: float, cal: CalStatus | None = None) -> None:
        cal = cal or CalStatus()
        self.device_ready = True
        self.cal_label.setText(cal_text(cal))
        self.cal_label.setToolTip(cal_tooltip(cal))
        self._log(logging.INFO, f"Device opened: {format_rate(rate)}, "
                                f"{cal.device_id or 'no device id'}, {cal_text(cal)}")
        if not self.replay_name:
            self.rate_label.setText(format_rate(rate))
            self.state_label.setText(STOPPED)
            if self.message_label.text() != self._state_message:
                self.message_label.setText("")   # keep a window state file message
        self._update_buttons()

    def _on_closed(self, message: str) -> None:
        self._log(logging.WARNING, f"Device closed: {message}")
        self.device_ready = False
        self.state = STOPPED
        self.state_label.setText(NO_DEVICE)
        self.rate_label.setText("")
        for label in (self.fps_label, self.trigger_label, self.cal_label):
            label.setText("")
        self.cal_label.setToolTip("")
        self.message_label.setText(f"{message} Trying again.")
        self._update_buttons()

    def _on_configured(self, rate: float) -> None:
        if not self.replay_name:
            self.rate_label.setText(format_rate(rate))

    def _on_state(self, state: str) -> None:
        self.state = state
        if state in (RUNNING, SINGLE):
            self.replay_name = None
            self.message_label.setText("")
            self._frame_times.clear()
            self.fps_label.setText("")
        if self.device_ready and not self.replay_name:
            self.state_label.setText(state)
        if state == STOPPED and self.capture is not None:
            self._update_measurements()
        self._update_buttons()

    def _on_failed(self, message: str) -> None:
        self._log(logging.WARNING, f"Error: {message}")
        self.message_label.setText(f"Error: {message}")
        self._update_buttons()

    def _on_frame(self, frame, wave, probes) -> None:
        if self.replay_name:
            return   # a frame from before the replay started
        record = Record.from_frame(frame, probes, self.trigger, self.controls.level_volts,
                                   self.controls.timebase)
        first = self.capture is None
        self.capture = Capture(wave, record)
        self._update_limits()   # the zoom stays; the record ends may move
        self._draw()
        now = time.perf_counter()
        if self.state != RUNNING or now - self._measured_at >= MEASURE_INTERVAL_S:
            self._update_measurements()
        self.trigger_label.setText("Triggered" if wave.triggered else "Not triggered")
        self.frame_count += 1
        self.frames_label.setText(f"Frames: {self.frame_count}")
        self._frame_times.append(now)
        if len(self._frame_times) > 1:
            span = self._frame_times[-1] - self._frame_times[0]
            if span > 0:
                self.fps_label.setText(f"{(len(self._frame_times) - 1) / span:.1f} frames/s")
        if first:
            self._update_buttons()

    # Shut-down

    def shutdown(self) -> None:
        """Stop acquisition, close the device in the worker thread, and end the thread."""
        if self.thread.isRunning():
            QMetaObject.invokeMethod(self.worker, "shutdown",
                                     Qt.ConnectionType.BlockingQueuedConnection)
            self.thread.quit()
            self.thread.wait(SHUTDOWN_WAIT_MS)

    def window_state(self) -> WindowState:
        """The setup that the window shows, for the state file. Generator output off."""
        c = self.controls
        return WindowState(tuple(c.enabled), tuple(c.ranges), tuple(c.coupling),
                           tuple(float(p) for p in c.probes), tuple(c.offsets), c.position,
                           c.timebase, c.depth, c.source, c.falling, c.level_volts, c.auto,
                           dataclasses.replace(self.generator.settings(), enabled=False),
                           self.cursors.mode_box.currentText(), str(self.folder),
                           bytes(self.saveGeometry()))

    def closeEvent(self, event) -> None:  # noqa: N802  (Qt name)
        if self.state_path is not None:
            # closeEvent must not raise: the error hook would show a box at each close.
            try:
                save_state(self.window_state(), self.state_path)
            except Exception as exc:  # noqa: BLE001
                log.warning("Window state not saved to %s: %s", self.state_path, exc)
        self.shutdown()
        self._log_flush()
        super().closeEvent(event)
