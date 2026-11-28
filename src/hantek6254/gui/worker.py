"""Acquisition worker. It owns the device and does all device I/O in its own thread.

The GUI thread never calls the device (invariant I-04). It sends requests through queued
signals, and it gets frames and state through the worker signals.
"""

from __future__ import annotations

import math
import time
from typing import Callable

from PyQt6.QtCore import QObject, QTimer, pyqtSignal, pyqtSlot

from ..acquisition.decode import decode
from ..acquisition.interface import ScopeDevice
from ..device.scope import Settings, Trigger

STOPPED = "Stopped"
RUNNING = "Running"
SINGLE = "Single"


class AcquisitionWorker(QObject):
    opened = pyqtSignal(float)
    """The device is open and the settings are applied. The value is the actual sample rate."""
    frame_ready = pyqtSignal(object)
    """A decoded Waveform."""
    state_changed = pyqtSignal(str)
    failed = pyqtSignal(str)

    def __init__(self, device_factory: Callable[[], ScopeDevice], settings: Settings,
                 trigger: Trigger, probes=(1.0, 1.0, 1.0, 1.0), poll_ms: int = 5,
                 max_fps: float = 30.0, clock: Callable[[], float] = time.monotonic):
        super().__init__()
        self._factory = device_factory
        self.settings = settings
        self.trigger = trigger
        self.probes = tuple(probes)
        self._poll_ms = poll_ms
        self._min_interval = 1.0 / max_fps if max_fps else 0.0
        self._clock = clock
        self.device: ScopeDevice | None = None
        self._timer: QTimer | None = None
        self.mode = STOPPED
        self._armed = False
        self._last_frame = -math.inf

    # Slots. They run in the worker thread.

    @pyqtSlot()
    def open_device(self) -> None:
        # The timer is made here, so that it belongs to the worker thread.
        self._timer = QTimer(self)
        self._timer.setInterval(self._poll_ms)
        self._timer.timeout.connect(self._tick)
        try:
            device = self._factory()
            device.open()
            self.device = device
            rate = device.apply(self.settings)
        except Exception as exc:  # noqa: BLE001  (every device error goes to the GUI)
            self._fail(exc)
            return
        self.opened.emit(rate)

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
        if self.mode != STOPPED:
            self.mode = STOPPED
            self.state_changed.emit(STOPPED)

    @pyqtSlot()
    def shutdown(self) -> None:
        self.stop()
        if self.device is not None:
            try:
                self.device.close()
            except Exception:  # noqa: BLE001  (the device can be gone already)
                pass
            self.device = None

    # Internals

    def _start(self, mode: str) -> None:
        if self.device is None or self._timer is None:
            return
        self._armed = False
        self.mode = mode
        self.state_changed.emit(mode)
        self._timer.start()

    def _fail(self, exc: Exception) -> None:
        self.stop()
        self.failed.emit(f"{type(exc).__name__}: {exc}")

    def _tick(self) -> None:
        if self.mode == STOPPED or self.device is None:
            return
        try:
            if not self._armed:
                if self._clock() - self._last_frame < self._min_interval:
                    return
                self.device.arm(self.trigger)
                self._armed = True
            frame = self.device.poll()
            if frame is None:
                return
            self._armed = False
            self._last_frame = self._clock()
            self.frame_ready.emit(decode(frame, self.probes))
        except Exception as exc:  # noqa: BLE001
            self._fail(exc)
            return
        if self.mode == SINGLE:
            self.stop()
