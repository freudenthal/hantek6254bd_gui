"""GUI tests. They run offscreen with the simulated device (invariants I-03 and I-04)."""

import os
import threading
import time

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest  # noqa: E402
from PyQt6.QtWidgets import QApplication  # noqa: E402

from hantek6254.acquisition import SimulatedScope  # noqa: E402
from hantek6254.device import CaptureError  # noqa: E402
from hantek6254.device.timing import RANGES  # noqa: E402
from hantek6254.gui.controls import TIMEBASES  # noqa: E402
from hantek6254.gui.window import MainWindow  # noqa: E402
from hantek6254.usb import DeviceNotFound, TransportError  # noqa: E402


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

    def make(factory=SimulatedScope, **kwargs):
        window = MainWindow(device_factory=factory, **kwargs)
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
    assert window.rate_label.text() == "817 kSa/s"   # 0.5 ms/div, 4096 points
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


class SometimesFailingPoll(SimulatedScope):
    """Every second poll gives a CaptureError."""

    def __init__(self):
        super().__init__()
        self.polls = 0

    def poll(self):
        self.polls += 1
        if self.polls % 2:
            raise CaptureError("boom")
        return super().poll()


def test_capture_error_shows_and_run_continues(make_window):
    window = make_window(SometimesFailingPoll)
    window.run_button.click()
    assert wait_until(lambda: window.frame_count >= 3)
    assert window.state == "Running"
    assert window.message_label.text() == "Error: CaptureError: boom"


class BrokenPoll(SimulatedScope):
    def poll(self):
        raise RuntimeError("bug")


def test_unexpected_error_shows_and_stops(make_window):
    window = make_window(BrokenPoll)
    window.run_button.click()
    assert wait_until(lambda: "bug" in window.message_label.text())
    assert wait_until(lambda: window.state == "Stopped")
    assert window.message_label.text() == "Error: RuntimeError: bug"
    assert buttons(window) == (True, False, True)


class NoDevice(SimulatedScope):
    def open(self):
        raise DeviceNotFound("No scope found.")


def test_open_error_shows_and_disables_buttons(make_window):
    window = make_window(NoDevice)
    assert window.message_label.text() == "DeviceNotFound: No scope found. Trying again."
    assert window.state_label.text() == "No device"
    assert buttons(window) == (False, False, False)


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


def test_window_connects_when_scope_is_connected(make_window):
    plug = Plug(connected=False)
    window = make_window(plug, retry_ms=20)
    assert window.state_label.text() == "No device"
    assert wait_until(lambda: len(plug.devices) >= 3)   # it tries again
    plug.connected = True
    assert wait_until(lambda: window.device_ready)
    assert window.state_label.text() == "Stopped" and window.message_label.text() == ""
    window.single_button.click()
    assert wait_until(lambda: window.frame_count == 1)


def test_disconnect_during_run_and_reconnect(make_window):
    plug = Plug()
    window = make_window(plug, retry_ms=20)
    window.run_button.click()
    assert wait_until(lambda: window.frame_count >= 2)
    plug.connected = False
    assert wait_until(lambda: window.state_label.text() == "No device")
    assert window.message_label.text().startswith("DeviceNotFound: The scope is disconnected.")
    assert buttons(window) == (False, False, False)
    assert not plug.devices[0].is_open
    plug.connected = True
    assert wait_until(lambda: window.device_ready)
    assert window.state == "Stopped" and buttons(window) == (True, False, True)
    count = window.frame_count
    window.single_button.click()
    assert wait_until(lambda: window.frame_count == count + 1)


class FailingUsb(SimulatedScope):
    def poll(self):
        raise TransportError("USB bulk read failed")


def test_transport_error_closes_and_retries(make_window):
    devices = []

    def factory():
        devices.append(FailingUsb())
        return devices[-1]

    window = make_window(factory, retry_ms=20)
    window.run_button.click()
    assert wait_until(lambda: len(devices) >= 2)   # closed, then opened again
    assert not devices[0].is_open


def test_volts_per_div_change_rescales_trace(make_window):
    window = make_window()
    window.controls.range_boxes[0].setCurrentIndex(RANGES.index(0.5))
    assert window.settings.ranges[0] == 0.5
    assert wait_until(lambda: window.worker.settings.ranges[0] == 0.5)
    window.single_button.click()
    assert wait_until(lambda: window.frame_count == 1)
    y = window.curves[0].getData()[1]
    assert y.max() == pytest.approx(4.0, abs=0.1)   # 2 V at 0.5 V/div
    assert "500 mV/div" in window.legend.getLabel(window.curves[0]).text


def test_probe_x10_changes_volts_not_divisions(make_window):
    window = make_window()
    window.controls.probe_boxes[0].setCurrentIndex(1)
    assert window.probes[0] == 10.0 and window.controls.level_volts == pytest.approx(10.0)
    assert wait_until(lambda: window.worker.probes[0] == 10.0)
    window.single_button.click()
    assert wait_until(lambda: window.frame_count == 1)
    assert window.curves[0].getData()[1].max() == pytest.approx(2.0, abs=0.05)
    assert "10 V/div" in window.legend.getLabel(window.curves[0]).text
    assert window.trigger.level == pytest.approx(153)   # same place on the screen


def test_channel_off_hides_curve_and_moves_trigger_source(make_window):
    window = make_window()
    window.controls.channel_boxes[0].setChecked(False)
    assert window.settings.channels == (1, 2, 3)
    assert not window.curves[0].isVisible()
    assert window.trigger.source == 1
    assert window.controls.source_box.currentText() == "CH2"
    assert wait_until(lambda: window.worker.settings.channels == (1, 2, 3))
    window.single_button.click()
    assert wait_until(lambda: window.frame_count == 1)
    assert "Error" not in window.message_label.text()


def test_last_channel_stays_on(make_window):
    window = make_window()
    for ch in range(4):
        window.controls.channel_boxes[ch].setChecked(False)
    assert window.settings.channels == (3,)
    assert window.controls.channel_boxes[3].isChecked()


def test_timebase_sets_rate_and_axis(make_window):
    window = make_window()
    window.controls.timebase_box.setCurrentIndex(TIMEBASES.index(1e-3))
    assert window.settings.rate == pytest.approx(125e6 / 306)
    assert wait_until(lambda: window.rate_label.text() == "408.5 kSa/s")
    x_range = window.plot.getViewBox().viewRange()[0]
    assert x_range == pytest.approx([-5e-3, 5e-3])


def test_trigger_controls_reach_worker(make_window):
    window = make_window()
    window.controls.edge_box.setCurrentIndex(1)
    window.controls.mode_box.setCurrentIndex(1)
    window.controls.level_box.setValue(0.4)
    assert wait_until(lambda: window.worker.trigger.falling and not window.worker.trigger.auto
                      and window.worker.trigger.level == pytest.approx(138))
    window.single_button.click()
    assert wait_until(lambda: window.frame_count == 1)
    assert window.trigger_label.text() == "Triggered"


def test_level_line_drag_sets_level(make_window):
    window = make_window()
    assert window.level_line.value() == pytest.approx(1.0)   # 1 V at 1 V/div
    window.level_line.setValue(-2.0)
    window.level_line.sigPositionChangeFinished.emit(window.level_line)
    assert window.controls.level_volts == pytest.approx(-2.0)
    assert window.controls.level_box.value() == pytest.approx(-2.0)
    assert wait_until(lambda: window.worker.trigger.level == pytest.approx(78))
    window.controls.range_boxes[0].setCurrentIndex(RANGES.index(2.0))
    assert window.level_line.value() == pytest.approx(-1.0)   # -2 V at 2 V/div


def test_run_frame_rate(make_window):
    window = make_window()
    window.run_button.click()
    assert wait_until(lambda: window.frame_count >= 2)
    start, t0 = window.frame_count, time.perf_counter()
    wait_until(lambda: False, 1.0)
    rate = (window.frame_count - start) / (time.perf_counter() - t0)
    assert 25 <= rate <= 31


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
