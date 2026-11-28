"""GUI tests. They run offscreen with the simulated device (invariants I-03 and I-04)."""

import os
import threading
import time

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest  # noqa: E402
from PyQt6.QtWidgets import QApplication  # noqa: E402

from hantek6254.acquisition import SimulatedScope  # noqa: E402
from hantek6254.device import CaptureError  # noqa: E402
from hantek6254.gui.window import MainWindow  # noqa: E402
from hantek6254.usb import DeviceNotFound  # noqa: E402


@pytest.fixture(scope="module")
def qapp():
    return QApplication.instance() or QApplication([])


def wait_until(condition, timeout=5.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        QApplication.processEvents()
        if condition():
            return True
        time.sleep(0.002)
    return False


@pytest.fixture
def make_window(qapp):
    windows = []

    def make(factory=SimulatedScope):
        window = MainWindow(device_factory=factory)
        windows.append(window)
        assert wait_until(lambda: window.device_ready or window.message_label.text())
        return window

    yield make
    for window in windows:
        window.close()


def buttons(window):
    return (window.run_button.isEnabled(), window.stop_button.isEnabled(),
            window.single_button.isEnabled())


def test_window_starts_with_simulated_device(make_window):
    window = make_window()
    assert window.device_ready and window.state_label.text() == "Stopped"
    assert window.rate_label.text() == "1 MSa/s"
    assert buttons(window) == (True, False, True)
    assert "Simulated" in window.windowTitle()
    assert all(curve.isVisible() for curve in window.curves)


def test_single_gives_one_frame_and_stops(make_window):
    window = make_window()
    window.single_button.click()
    assert wait_until(lambda: window.frame_count == 1 and window.state == "Stopped")
    for _ in range(20):
        QApplication.processEvents()
        time.sleep(0.005)
    assert window.frame_count == 1 and buttons(window) == (True, False, True)
    x, y = window.curves[0].getData()
    assert len(x) == 4096 and y.min() == pytest.approx(0.0, abs=0.05) \
        and y.max() == pytest.approx(2.0, abs=0.05)   # CH1 0 to 2 V square at 1 V/div


def test_run_gives_frames_until_stop(make_window):
    window = make_window()
    window.run_button.click()
    assert wait_until(lambda: window.state == "Running")
    assert buttons(window) == (False, True, False)
    assert wait_until(lambda: window.frame_count >= 5)
    window.stop_button.click()
    assert wait_until(lambda: window.state == "Stopped")
    count = window.frame_count
    for _ in range(30):
        QApplication.processEvents()
        time.sleep(0.005)
    assert window.frame_count <= count + 1 and buttons(window) == (True, False, True)


class Recording:
    """Wraps a device and records the thread of every call."""

    def __init__(self):
        self.inner = SimulatedScope()
        self.threads = set()

    def __getattr__(self, name):
        attr = getattr(self.inner, name)
        if not callable(attr):
            return attr

        def call(*args, **kwargs):
            self.threads.add(threading.get_ident())
            return attr(*args, **kwargs)
        return call


def test_device_calls_run_outside_gui_thread(make_window):
    devices = []

    def factory():
        devices.append(Recording())
        return devices[0]

    window = make_window(factory)
    window.single_button.click()
    assert wait_until(lambda: window.frame_count == 1)
    window.close()
    assert devices[0].threads and threading.get_ident() not in devices[0].threads


class FailingPoll(SimulatedScope):
    def poll(self):
        raise CaptureError("boom")


def test_device_error_shows_and_stops(make_window):
    window = make_window(FailingPoll)
    window.run_button.click()
    assert wait_until(lambda: "boom" in window.message_label.text())
    assert wait_until(lambda: window.state == "Stopped")
    assert window.message_label.text() == "Error: CaptureError: boom"
    assert buttons(window) == (True, False, True)


class NoDevice(SimulatedScope):
    def open(self):
        raise DeviceNotFound("No scope found.")


def test_open_error_shows_and_disables_buttons(make_window):
    window = make_window(NoDevice)
    assert window.message_label.text() == "Error: DeviceNotFound: No scope found."
    assert window.state_label.text() == "No device"
    assert buttons(window) == (False, False, False)


def test_close_ends_worker_thread_and_closes_device(make_window):
    devices = []

    def factory():
        devices.append(SimulatedScope())
        return devices[0]

    window = make_window(factory)
    window.run_button.click()
    assert wait_until(lambda: window.frame_count >= 1)
    window.close()
    assert window.thread.isFinished()
    assert not devices[0].is_open
