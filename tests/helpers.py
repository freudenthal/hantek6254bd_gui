"""Helpers that two or more test files use (stage 230). This is not a test file.

The fixtures that two or more files use are in conftest.py.
"""

import contextlib
import time

import pyqtgraph as pg
from PyQt6.QtCore import QCoreApplication, QEvent
from PyQt6.QtWidgets import QApplication

from fake_usb import finder_for, scope_device
from hantek6254.acquisition import SimulatedScope
from hantek6254.device import Scope
from hantek6254.usb import DeviceNotFound, Transport


# Qt

def wait_until(condition, timeout=5.0):
    """Process Qt events until `condition()` is true. False after `timeout` seconds."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        QApplication.processEvents()
        if condition():
            return True
        time.sleep(0.002)
    return False


def close_windows(windows):
    """Close the windows and delete them now. deleteLater() alone waits for an event loop,
    so a window could live into the next test."""
    for window in windows:
        window.close()
        window.deleteLater()
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    QApplication.processEvents()


@contextlib.contextmanager
def pyqtgraph_options():
    """Put back the pyqtgraph config options as they were, also after an error."""
    saved = dict(pg.CONFIG_OPTIONS)
    try:
        yield
    finally:
        for key in set(pg.CONFIG_OPTIONS) - set(saved):
            del pg.CONFIG_OPTIONS[key]
        changed = {key: value for key, value in saved.items()
                   if pg.CONFIG_OPTIONS.get(key) != value}
        if changed:
            pg.setConfigOptions(**changed)


# GUI

class Plug:
    """A device factory. The scope is connected only when `connected` is True."""

    def __init__(self, connected=True):
        self.connected = connected
        self.devices = []

    def __call__(self):
        plug = self

        class Device(SimulatedScope):
            def open(self):
                if not plug.connected:
                    raise DeviceNotFound("No scope found.")
                super().open()

            def poll(self):
                if not plug.connected:
                    raise DeviceNotFound("The scope is disconnected.")
                return super().poll()

        self.devices.append(Device())
        return self.devices[-1]


def single(window, count=1):
    """Click Single and wait for frame `count` and the Stopped state."""
    window.single_button.click()
    assert wait_until(lambda: window.frame_count == count and window.state == "Stopped")


# Device layer

class Clock:
    """A clock and a sleep that only move when the code sleeps."""

    def __init__(self):
        self.now = 0.0
        self.sleeps = []

    def sleep(self, seconds):
        self.sleeps.append(seconds)
        self.now += seconds

    def __call__(self):
        return self.now


def make_scope(dev=None, **options):
    """A Scope on a fake device (`scope_device()` when None) and a fake clock."""
    dev = dev or scope_device()
    clock = Clock()
    transport = Transport(backend=object(), finder=finder_for(dev), sleep=clock.sleep)
    return Scope(transport, sleep=clock.sleep, clock=clock, **options), dev, clock


def writes(dev, start=0):
    """The bulk OUT data that the fake device got, from log entry `start`."""
    return [e[2] for e in dev.log[start:] if e[0] == "write"]
