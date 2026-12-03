"""Acquisition worker. It owns the device and does all device I/O in its own thread.

The GUI thread never calls the device (invariant I-04). It sends requests through queued
signals, and it gets frames and state through the worker signals.

Errors:
* CaptureError (a bad or missing frame): `failed`, then arm again. Acquisition continues.
* Another TransportError (the scope is disconnected or USB failed), also at open: close the
  device, stop, emit `closed`, and try to open the device again every `retry_ms`.
* Any other exception at open (for example CalibrationFileError, a damaged calibration file):
  a permanent error. Close the device, stop, emit `closed`, then `failed`, and do not try
  again (stage 160). For a damaged file the text names the file.
* Any other exception after open: `failed`, then stop.

Generator: the worker sends the window's generator settings at each open (also after a
reconnect) and switches the output off at shut-down.

Calibration status (stage 170): after a successful open, `opened` carries the rate and a
`CalStatus` of the device: which per-unit files are in use. `cal_status()` reads attributes
only (getattr: the simulated device has none), in the worker thread, with no USB I/O.

First frame (stage 200, G-18): the first frame after each open (also after a reconnect) is
not used. On the real scope it reads 10 to 16 % more peak-to-peak than the next frame
(`capturecheck --first`). `_tick()` drops it and arms again; `open_device()` does not capture
(a Normal trigger with no edge would make the open fail).
"""

from __future__ import annotations

import dataclasses
import math
import time
from pathlib import Path
from typing import Callable

from PyQt6.QtCore import QObject, Qt, QTimer, pyqtSignal, pyqtSlot

from ..acquisition.decode import decode
from ..acquisition.interface import ScopeDevice
from ..device.calibration import CalibrationFileError
from ..device.generator import GeneratorSettings
from ..device.scope import CaptureError, Settings, Trigger
from ..usb.transport import TransportError

STOPPED = "Stopped"
RUNNING = "Running"
SINGLE = "Single"

AUTO_TIMEOUT_S = 2.0
"""In Auto mode, a frame must come in this time plus 3 record times."""


def describe(exc: Exception) -> str:
    return f"{type(exc).__name__}: {exc}"


@dataclasses.dataclass(frozen=True)
class CalStatus:
    """The per-unit calibration of an open device. A count of 0: not in use. A path of None:
    the device has no path for that file."""

    device_id: str = ""
    zero: int = 0
    gain: int = 0
    volts: int = 0
    zero_path: Path | None = None
    gain_path: Path | None = None
    volts_path: Path | None = None
    generator: bool = False
    """The volts correction file has a generator trim (stage 140)."""


def cal_status(device) -> CalStatus:
    """Read the calibration status of `device` from its attributes (no I/O)."""

    def count(name: str) -> int:
        data = getattr(device, name, None)
        return len(data) if data is not None else 0

    def path(name: str) -> Path | None:
        value = getattr(device, name, None)
        return Path(value) if value is not None else None

    return CalStatus(str(getattr(device, "device_id", "") or ""), count("zero_trim"),
                     count("gain_match"), count("volts_cal"), path("zero_trim_path"),
                     path("gain_match_path"), path("volts_cal_path"),
                     getattr(getattr(device, "volts_cal", None), "generator", None) is not None)


class AcquisitionWorker(QObject):
    opened = pyqtSignal(float, object)
    """The device is open and the settings are applied. The values are the actual sample rate
    and the CalStatus of the device (stage 170)."""
    closed = pyqtSignal(str)
    """The device did not open, or it was lost. After a TransportError the worker tries again
    every retry_ms. After a permanent error at open, `failed` follows and there is no retry."""
    configured = pyqtSignal(float)
    """New settings are applied. The value is the actual sample rate."""
    frame_ready = pyqtSignal(object, object, object)
    """The raw Frame, the decoded Waveform, and the probe factors (4) of the decode."""
    state_changed = pyqtSignal(str)
    failed = pyqtSignal(str)

    def __init__(self, device_factory: Callable[[], ScopeDevice], settings: Settings,
                 trigger: Trigger, probes=(1.0, 1.0, 1.0, 1.0), poll_ms: int = 5,
                 max_fps: float = 30.0, retry_ms: int = 2000,
                 clock: Callable[[], float] = time.perf_counter,
                 generator: GeneratorSettings | None = None):
        super().__init__()
        self._factory = device_factory
        self.settings = settings
        self.trigger = trigger
        self.probes = tuple(probes)
        self.generator = generator
        """The generator settings of the window. Sent at each open. None: not controlled."""
        self._poll_ms = poll_ms
        self._retry_ms = retry_ms
        self._min_interval = 1.0 / max_fps if max_fps else 0.0
        self._clock = clock
        self.device: ScopeDevice | None = None
        self._timer: QTimer | None = None
        self._retry: QTimer | None = None
        self.mode = STOPPED
        self._armed = False
        self._armed_at = 0.0
        self._pending = None
        self._last_frame = -math.inf
        self._ended = False
        self._drop_first = False
        """The next frame that poll() gives is the first after an open: drop it (G-18)."""

    # Slots. They run in the worker thread.

    @pyqtSlot()
    def open_device(self) -> None:
        # The timers are made here, so that they belong to the worker thread.
        if self._timer is None:
            self._timer = QTimer(self)
            self._timer.setTimerType(Qt.TimerType.PreciseTimer)
            self._timer.setInterval(self._poll_ms)
            self._timer.timeout.connect(self._tick)
            self._retry = QTimer(self)
            self._retry.setSingleShot(True)
            self._retry.setInterval(self._retry_ms)
            self._retry.timeout.connect(self.open_device)
        if self._ended or self.device is not None:
            return
        device = None
        try:
            device = self._factory()
            device.open()
            self.device = device
            rate = device.apply(self.settings)
            if self.generator is not None:
                # The output can be on from an earlier session: the window state wins.
                device.set_generator(self.generator)
        except TransportError as exc:
            self._lose(device, exc)
            return
        except Exception as exc:  # noqa: BLE001  (every device error goes to the GUI)
            self._fail_open(device, exc)
            return
        self._drop_first = True
        self.opened.emit(rate, cal_status(device))

    @pyqtSlot(object, object, object)
    def configure(self, settings: Settings, trigger: Trigger, probes) -> None:
        self.settings, self.trigger, self.probes = settings, trigger, tuple(probes)
        self._armed = False
        self._pending = None
        if self.device is None:
            return
        try:
            rate = self.device.apply(settings)
        except Exception as exc:  # noqa: BLE001
            self._handle(exc)
            return
        self.configured.emit(rate)

    @pyqtSlot(object)
    def set_generator(self, settings: GeneratorSettings) -> None:
        self.generator = settings
        if self.device is None:
            return   # sent at the next open
        try:
            self.device.set_generator(settings)
        except Exception as exc:  # noqa: BLE001
            self._handle(exc)
            return
        self._armed = False   # arm again at the next tick, as after configure

    @pyqtSlot()
    def run(self) -> None:
        self._start(RUNNING)

    @pyqtSlot()
    def single(self) -> None:
        self._start(SINGLE)

    @pyqtSlot()
    def stop(self) -> None:
        if self._timer is not None:
            self._timer.stop()
        self._armed = False
        self._pending = None
        if self.mode != STOPPED:
            self.mode = STOPPED
            self.state_changed.emit(STOPPED)

    @pyqtSlot()
    def shutdown(self) -> None:
        self._ended = True
        if self._retry is not None:
            self._retry.stop()
        self.stop()
        if self.device is not None and self.generator is not None and self.generator.enabled:
            try:
                self.device.set_generator(dataclasses.replace(self.generator, enabled=False))
            except Exception:  # noqa: BLE001  (the device can be gone already)
                pass
        self._close_device()

    # Internals

    def _start(self, mode: str) -> None:
        if self.device is None or self._timer is None:
            return
        self._armed = False
        self._pending = None
        self.mode = mode
        self.state_changed.emit(mode)
        self._timer.start()

    def _close_device(self, device: ScopeDevice | None = None) -> None:
        device = device or self.device
        self.device = None
        if device is not None:
            try:
                device.close()
            except Exception:  # noqa: BLE001  (the device can be gone already)
                pass

    def _lose(self, device: ScopeDevice | None, exc: Exception) -> None:
        """The device did not open or is lost. Close it and try again later."""
        self.stop()
        self._close_device(device)
        self.closed.emit(describe(exc))
        if not self._ended and self._retry is not None:
            self._retry.start()

    def _fail_open(self, device: ScopeDevice | None, exc: Exception) -> None:
        """A permanent error at open: report it once and do not try again."""
        self.stop()
        self._close_device(device)
        self.closed.emit(describe(exc))
        text = describe(exc)
        if isinstance(exc, CalibrationFileError):
            text += f" Delete the file or make it again: {exc.path}"
        self.failed.emit(text)

    def _handle(self, exc: Exception) -> None:
        if isinstance(exc, CaptureError):
            self._armed = False
            self.failed.emit(describe(exc))
        elif isinstance(exc, TransportError):
            self._lose(None, exc)
        else:
            self.stop()
            self.failed.emit(describe(exc))

    def _record_time(self) -> float:
        return self.settings.depth / self.settings.rate

    def _arm(self) -> None:
        self.device.arm(self.trigger)
        self._armed = True
        self._armed_at = self._clock()

    def _tick(self) -> None:
        # A frame is read as soon as it is ready, and the next capture is armed at once. The
        # frame waits in _pending until the frame interval ends. The scope reports "ready"
        # only from the third status poll after arm (stage 080), so the poll must not wait.
        if self.mode == STOPPED or self.device is None:
            return
        try:
            if self._pending is None:
                if not self._armed:
                    self._arm()
                frame = self.device.poll()
                if frame is None:
                    limit = AUTO_TIMEOUT_S + 3 * self._record_time()
                    if self.trigger.auto and self._clock() - self._armed_at > limit:
                        raise CaptureError(f"No frame in {limit:.1f} s.")
                    return
                self._armed = False
                if self._drop_first:
                    self._drop_first = False
                    self._arm()
                    return
                self._pending = (frame, decode(frame, self.probes), self.probes)
                if self.mode != SINGLE:
                    self._arm()  # the next capture runs while this frame waits and draws
            now = self._clock()
            if now - self._last_frame < self._min_interval:
                return
            frame, wave, probes = self._pending
            self._pending = None
            self._last_frame = now
            self.frame_ready.emit(frame, wave, probes)
            if self.mode == SINGLE:
                self.stop()
        except Exception as exc:  # noqa: BLE001
            self._handle(exc)
