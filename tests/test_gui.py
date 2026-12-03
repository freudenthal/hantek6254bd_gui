"""GUI tests. They run offscreen with the simulated device (invariants I-03 and I-04)."""

import dataclasses
import logging
import os
import sys
import threading
import time
import types

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest  # noqa: E402
from PyQt6.QtWidgets import QApplication, QFileDialog, QMessageBox  # noqa: E402

from hantek6254.acquisition import SimulatedScope  # noqa: E402
from hantek6254.device import CaptureError  # noqa: E402
from hantek6254.device.timing import RANGES  # noqa: E402
from hantek6254.gui.controls import TIMEBASES, timebase_rate  # noqa: E402
from hantek6254.gui.window import COLUMNS, MainWindow  # noqa: E402
from hantek6254.usb import DeviceNotFound, TransportError  # noqa: E402


@pytest.fixture(autouse=True)
def no_real_usb(monkeypatch):
    """I-03 guard: a Transport made without a finder reads usb.core.find at that time."""
    import usb.core

    def guard(*args, **kwargs):
        raise AssertionError("I-03: real USB access in a test")

    monkeypatch.setattr(usb.core, "find", guard)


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
        window.deleteLater()
    QApplication.processEvents()


@pytest.fixture
def app_env(monkeypatch, tmp_path):
    """For a test that calls app.main(): the user files in tmp_path; sys.excepthook and the
    stop action restored; the log handlers removed and closed after (stage 170)."""
    from hantek6254.gui import launcher

    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    monkeypatch.setattr(sys, "excepthook", sys.excepthook)
    monkeypatch.setattr(launcher, "on_error", None)
    yield tmp_path
    for handler in list(launcher.log.handlers):
        launcher.log.removeHandler(handler)
        handler.close()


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
    x, y = window.curves[0].getOriginalDataset()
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
    assert window.fps_label.text() == "" and window.trigger_label.text() == ""
    assert window.cal_label.text() == ""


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
    # Stage 170: the live labels do not keep the last values.
    assert window.fps_label.text() == "" and window.trigger_label.text() == ""
    assert window.cal_label.text() == ""
    assert not plug.devices[0].is_open
    plug.connected = True
    assert wait_until(lambda: window.device_ready)
    assert window.state == "Stopped" and buttons(window) == (True, False, True)
    count = window.frame_count
    window.single_button.click()
    assert wait_until(lambda: window.frame_count == count + 1)

class FirstFrameHigh(SimulatedScope):
    """The first frame after each open reads high (code 200 = +2.88 V at 1 V/div), as the
    real scope (G-18, stage 200: 10 to 16 % high)."""

    def open(self):
        super().open()
        self.frames = 0

    def poll(self):
        frame = super().poll()
        if frame is None:
            return None
        self.frames += 1
        if self.frames == 1:
            frame = dataclasses.replace(frame, data=tuple(bytes([200]) * len(d)
                                                          for d in frame.data))
        return frame


def test_first_frame_after_each_open_is_dropped(make_window):
    connected = {"now": True}
    devices = []

    class Device(FirstFrameHigh):
        def open(self):
            if not connected["now"]:
                raise DeviceNotFound("No scope found.")
            super().open()

        def poll(self):
            if not connected["now"]:
                raise DeviceNotFound("The scope is disconnected.")
            return super().poll()

    def factory():
        devices.append(Device())
        return devices[-1]

    window = make_window(factory, retry_ms=20)
    single(window)
    # Single shows the second frame of the device, not the high first frame.
    assert devices[0].frames == 2 and float(window.capture.wave.volts[0].max()) < 2.5
    connected["now"] = False
    window.run_button.click()
    assert wait_until(lambda: window.state_label.text() == "No device")
    connected["now"] = True
    assert wait_until(lambda: window.device_ready)
    count = window.frame_count
    window.single_button.click()
    assert wait_until(lambda: window.frame_count == count + 1 and window.state == "Stopped")
    # After the reconnect the same: the first frame of the new open is dropped.
    assert devices[-1].frames == 2 and float(window.capture.wave.volts[0].max()) < 2.5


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
    y = window.curves[0].getOriginalDataset()[1]
    assert y.max() == pytest.approx(4.0, abs=0.1)   # 2 V at 0.5 V/div
    assert "500 mV/div" in window.legend.getLabel(window.curves[0]).text


def test_probe_x10_changes_volts_not_divisions(make_window):
    window = make_window()
    window.controls.probe_boxes[0].setCurrentIndex(1)
    assert window.probes[0] == 10.0 and window.controls.level_volts == pytest.approx(10.0)
    assert wait_until(lambda: window.worker.probes[0] == 10.0)
    window.single_button.click()
    assert wait_until(lambda: window.frame_count == 1)
    assert window.curves[0].getOriginalDataset()[1].max() == pytest.approx(2.0, abs=0.05)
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


# Stage 090: measurements, cursors, positions, depth, files, replay.

def single(window, count=1):
    window.single_button.click()
    assert wait_until(lambda: window.frame_count == count and window.state == "Stopped")


def cell(window, ch, column):
    return window.table.item(ch, COLUMNS.index(column)).text()


def test_measurement_table(make_window):
    window = make_window()
    assert not window.save_action.isEnabled()
    single(window)
    assert window.save_action.isEnabled() and window.export_action.isEnabled()
    assert cell(window, 0, "Freq") == "1 kHz" and cell(window, 0, "Period") == "1 ms"
    assert cell(window, 0, "Vpp") in ("2 V", "2.04 V", "2.08 V") and cell(window, 0, "Min") in ("0 V", "-40 mV")
    assert cell(window, 1, "Freq") in ("2.5 kHz", "2.501 kHz")
    assert cell(window, 3, "Freq") == "—" and cell(window, 3, "") == ""
    window.controls.channel_boxes[2].setChecked(False)
    assert window.table.isRowHidden(2) and not window.table.isRowHidden(0)


def test_measurement_shows_clipped(make_window):
    window = make_window()
    window.controls.range_boxes[0].setCurrentIndex(RANGES.index(0.2))   # 2 V is 10 div
    assert wait_until(lambda: window.worker.settings.ranges[0] == 0.2)
    single(window)
    assert cell(window, 0, "") == "Clipped"


def test_time_and_voltage_cursors(make_window):
    window = make_window()
    cursors = window.cursors
    assert not cursors.time_lines[0].isVisible() and not cursors.readout.isVisible()
    cursors.mode_box.setCurrentText("Time")
    assert cursors.time_lines[0].isVisible()
    assert cursors.time_values() == pytest.approx((-1e-3, 1e-3))   # ±2 div at 0.5 ms/div
    cursors.time_lines[1].setValue(0.0)
    assert "Δt = 1 ms" in cursors.readout.text() and "1/Δt = 1 kHz" in cursors.readout.text()
    cursors.mode_box.setCurrentText("Voltage")
    assert cursors.volt_lines[0].isVisible() and not cursors.time_lines[0].isVisible()
    cursors.channel_box.setCurrentIndex(1)
    window.controls.range_boxes[1].setCurrentIndex(RANGES.index(0.5))
    window.controls.offset_boxes[1].setValue(1.0)
    assert cursors.volt_values() == pytest.approx((0.5, -1.5))   # (2 - 1) and (-2 - 1) div
    assert "ΔV = 2 V" in cursors.readout.text()


def test_vertical_position_moves_trace_and_level_line(make_window):
    window = make_window()
    single(window)
    window.controls.offset_boxes[0].setValue(-2.0)
    y = window.curves[0].getOriginalDataset()[1]
    assert y.min() == pytest.approx(-2.0, abs=0.05) and y.max() == pytest.approx(0.0, abs=0.05)
    assert window.level_line.value() == pytest.approx(-1.0)
    assert "-2.0 div" in window.legend.getLabel(window.curves[0]).text
    window.level_line.setValue(-1.5)
    window.level_line.sigPositionChangeFinished.emit(window.level_line)
    assert window.controls.level_volts == pytest.approx(0.5)


def test_stopped_trace_follows_volts_per_div(make_window):
    window = make_window()
    single(window)
    window.controls.range_boxes[0].setCurrentIndex(RANGES.index(0.5))
    y = window.curves[0].getOriginalDataset()[1]
    assert y.max() == pytest.approx(4.0, abs=0.1)


def test_horizontal_position_and_depth(make_window):
    window = make_window()
    window.controls.depth_box.setCurrentIndex(2)
    window.controls.position_box.setValue(4.0)
    assert window.plot.getViewBox().viewRange()[0] == pytest.approx([-0.5e-3, 4.5e-3])
    assert wait_until(lambda: window.worker.settings.depth == 16384)
    assert window.settings.rate == timebase_rate(0.5e-3, 4, 16384, 4.0)
    single(window)
    x = window.curves[0].getOriginalDataset()[0]
    assert len(x) == 16384 and x[-1] >= 4.5e-3   # the record covers the screen


def test_save_export_and_replay(make_window, tmp_path, monkeypatch):
    window = make_window()
    single(window)
    saved = window.capture.record
    path = tmp_path / "one"
    monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda *a, **k: (str(path), ""))
    window.save_action.trigger()
    assert (tmp_path / "one.hk6254").exists() and "Saved one.hk6254" in window.message_label.text()
    window.export_action.trigger()
    assert (tmp_path / "one.csv").read_text().startswith("time_s,CH1_V,CH2_V,CH3_V,CH4_V,CH1_code")

    window.controls.range_boxes[0].setCurrentIndex(RANGES.index(2.0))
    window.controls.timebase_box.setCurrentIndex(TIMEBASES.index(1e-3))
    window.run_button.click()
    assert wait_until(lambda: window.frame_count >= 3)
    monkeypatch.setattr(QFileDialog, "getOpenFileName",
                        lambda *a, **k: (str(tmp_path / "one.hk6254"), ""))
    window.open_action.trigger()
    assert window.state_label.text() == "Replay: one.hk6254"
    assert wait_until(lambda: window.state == "Stopped")
    assert window.state_label.text() == "Replay: one.hk6254"
    assert window.capture.record.raw == saved.raw
    assert window.settings.ranges[0] == 1.0 and window.controls.timebase == 0.5e-3
    y = window.curves[0].getOriginalDataset()[1]
    assert y.max() == pytest.approx(2.0, abs=0.05)
    assert window.rate_label.text() == "817 kSa/s" and cell(window, 0, "Freq") != ""
    count = window.frame_count
    wait_until(lambda: False, 0.1)
    assert window.frame_count == count   # no live frame during replay
    window.run_button.click()
    assert wait_until(lambda: window.frame_count > count)
    assert window.state_label.text() == "Running"


def test_open_bad_record_shows_error(make_window, tmp_path, monkeypatch):
    window = make_window()
    (tmp_path / "bad.hk6254").write_text("{}")
    warnings = []
    monkeypatch.setattr(QMessageBox, "warning", lambda *a, **k: warnings.append(a[2]))
    assert not window.open_record(tmp_path / "bad.hk6254")
    assert warnings and "bad.hk6254" in warnings[0]
    assert window.message_label.text().startswith("Error: bad.hk6254")
    assert window.state_label.text() == "Stopped"


def test_app_opens_record_argument(qapp, monkeypatch, app_env):
    from hantek6254.gui import app

    class FakeWindow:
        request_stop = types.SimpleNamespace(emit=lambda: None)

        def __init__(self, **kwargs):
            self.kwargs, self.opened = kwargs, []
            windows.append(self)

        def resize(self, *size):
            pass

        def setAttribute(self, *args):
            pass

        def show(self):
            pass

        def open_record(self, path):
            self.opened.append(path)

    windows = []
    monkeypatch.setattr(app, "MainWindow", FakeWindow)
    monkeypatch.setattr(QApplication, "exec", lambda self: 0)
    assert app.main(["--simulated", "r.hk6254"]) == 0
    assert windows[0].opened == ["r.hk6254"]
    assert app.main(["--simulated"]) == 0 and windows[1].opened == []


def test_zero_calibration_command_saves_trim(tmp_path):
    from hantek6254.device.calibration import ZeroTrim
    from hantek6254.gui.app import zero_calibration

    class FakeScope:
        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def calibrate_zero(self, progress):
            progress("1 MSa/s, CH 1: ...")
            trim = ZeroTrim(device="DSO X")
            trim.set(0, 0.002, 1, -80)
            trim.residual = {(0, 0, 1): -0.1}
            return trim

    lines = []
    path = tmp_path / "zero-trim.json"
    assert zero_calibration(path, factory=FakeScope, out=lines.append) == 0
    assert ZeroTrim.load(path, "DSO X").get(0, 0.002, 1) == -80
    assert "Disconnect all four inputs" in lines[0] and "Saved 1 points" in lines[-1]

    def failing():
        raise DeviceNotFound("No Hantek 6254BD found.")

    lines.clear()
    assert zero_calibration(tmp_path / "other.json", factory=failing, out=lines.append) == 1
    assert "failed" in lines[-1] and not (tmp_path / "other.json").exists()


def test_gain_calibration_command_merges(tmp_path):
    from hantek6254.device.calibration import GainMatch
    from hantek6254.gui.app import gain_calibration

    old = GainMatch("DSO X")
    old.fullscale = {(2, 7, 1): 9}
    path = tmp_path / "gain-match.json"
    old.save(path)

    class FakeScope:
        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def calibrate_gain(self, progress):
            progress("Signal found: CH1 0.5 V/div")
            match = GainMatch("DSO X")
            match.fullscale = {(0, 7, 1): 3}
            return match

    lines = []
    assert gain_calibration(path, factory=FakeScope, out=lines.append) == 0
    merged = GainMatch.load(path, "DSO X")
    assert merged.fullscale == {(0, 7, 1): 3, (2, 7, 1): 9}
    assert "Saved 2 channel entries" in lines[-1]

    def failing():
        raise DeviceNotFound("No Hantek 6254BD found.")

    assert gain_calibration(tmp_path / "x.json", factory=failing, out=lines.append) == 1
    assert not (tmp_path / "x.json").exists()


# Stage 160: a permanent error at open stops the retry loop.

def fake_usb_scope(**paths):
    """A real Scope on the fake USB device (no real USB)."""
    from fake_usb import finder_for, scope_device
    from hantek6254.device import Scope
    from hantek6254.usb import Transport

    def no_sleep(seconds):
        pass

    transport = Transport(backend=object(), finder=finder_for(scope_device()), sleep=no_sleep)
    return Scope(transport, sleep=no_sleep, **paths)


def settle(seconds=0.2):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        QApplication.processEvents()
        time.sleep(0.002)


def test_damaged_volts_file_reports_once_and_does_not_retry(make_window, tmp_path,
                                                             monkeypatch):
    from hantek6254.device.calibration import default_volts_path
    from hantek6254.gui.app import scope_factory

    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    path = default_volts_path()
    path.parent.mkdir(parents=True)
    path.write_text("{", encoding="utf-8")
    keywords = scope_factory().keywords
    calls = []

    def factory():
        calls.append(1)
        return fake_usb_scope(**keywords)

    window = make_window(factory, retry_ms=20)
    assert wait_until(lambda: window.message_label.text().startswith("Error:"))
    settle()
    text = window.message_label.text()
    assert len(calls) == 1
    assert str(path) in text and "Delete" in text and "Trying again" not in text
    assert window.state_label.text() == "No device"
    assert buttons(window) == (False, False, False)


class BrokenOpen(SimulatedScope):
    def open(self):
        raise RuntimeError("open went wrong")


def test_other_error_at_open_fails_without_retry(make_window):
    devices = []

    def factory():
        devices.append(BrokenOpen())
        return devices[-1]

    window = make_window(factory, retry_ms=20)
    assert wait_until(lambda: window.message_label.text().startswith("Error:"))
    settle()
    assert len(devices) == 1
    assert window.message_label.text() == "Error: RuntimeError: open went wrong"
    assert window.state_label.text() == "No device"
    assert buttons(window) == (False, False, False)


def damaged(path):
    path.write_text("{", encoding="utf-8")
    return path


def test_zero_calibration_with_damaged_gain_match_fails(tmp_path):
    from hantek6254.gui.app import zero_calibration

    bad = damaged(tmp_path / "gain-match.json")
    out = tmp_path / "zero-trim.json"
    lines = []
    code = zero_calibration(out, factory=lambda: fake_usb_scope(gain_match_path=bad),
                            out=lines.append)
    assert code == 1 and not out.exists()
    assert lines[-1].startswith("Zero calibration failed:") and str(bad) in lines[-1]


def test_gain_calibration_with_damaged_zero_trim_fails(tmp_path):
    from hantek6254.gui.app import gain_calibration

    bad = damaged(tmp_path / "zero-trim.json")
    out = tmp_path / "gain-match.json"
    lines = []
    code = gain_calibration(out, factory=lambda: fake_usb_scope(zero_trim_path=bad),
                            out=lines.append)
    assert code == 1 and not out.exists()
    assert lines[-1].startswith("Gain match failed:") and str(bad) in lines[-1]


def test_app_main_uses_the_scope_factory(qapp, monkeypatch, tmp_path, app_env):
    from hantek6254.device import Scope
    from hantek6254.device.calibration import (default_gain_path, default_trim_path,
                                               default_volts_path)
    from hantek6254.gui import app

    windows = []

    class FakeWindow:
        request_stop = types.SimpleNamespace(emit=lambda: None)

        def __init__(self, **kwargs):
            self.kwargs = kwargs
            windows.append(self)

        def resize(self, *size):
            pass

        def setAttribute(self, *args):
            pass

        def show(self):
            pass

    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    monkeypatch.setattr(app, "MainWindow", FakeWindow)
    monkeypatch.setattr(QApplication, "exec", lambda self: 0)
    assert app.main([]) == 0
    factory = windows[0].kwargs["device_factory"]
    assert windows[0].kwargs["device_name"] == "USB"
    assert factory.func is Scope
    assert factory.keywords == {"zero_trim_path": default_trim_path(),
                                "gain_match_path": default_gain_path(),
                                "volts_cal_path": default_volts_path()}
    assert default_volts_path().parent == tmp_path / "hantek6254"


# Stage 170: error box, device log, message label, calibration status.

def test_slot_error_gives_one_box_and_stops(make_window, app_env, monkeypatch):
    from hantek6254.gui import launcher

    path = launcher.setup_log()
    launcher.install_hook(path)   # before a slot can raise (else PyQt6 aborts)
    boxes = []

    def exec_(box):
        boxes.append(box.text())
        settle(0.3)   # the event loop runs while the box is open
        return 0

    def broken(self, frame, wave, probes):
        raise ValueError("draw failed")

    monkeypatch.setattr(QMessageBox, "exec", exec_)
    monkeypatch.setattr(MainWindow, "_on_frame", broken)
    window = make_window()
    monkeypatch.setattr(launcher, "on_error", window.request_stop.emit)
    window.run_button.click()
    assert wait_until(lambda: boxes)
    assert wait_until(lambda: window.state == "Stopped")
    settle(0.3)
    assert len(boxes) == 1 and "ValueError: draw failed" in boxes[0]
    text = path.read_text(encoding="utf-8")
    assert text.count("Unexpected error") >= 1 and "ValueError: draw failed" in text
    assert window.state == "Stopped" and buttons(window) == (True, False, True)


def test_device_events_go_to_the_log_with_repeats_collapsed(make_window, caplog):
    window = make_window()
    caplog.set_level(logging.INFO, logger="hantek6254")
    caplog.clear()
    for _ in range(10):
        window._on_failed("CaptureError: No frame in 2.0 s.")
    window._on_opened(1e6, None)
    records = [r for r in caplog.records if r.name == "hantek6254"]
    lines = [r.getMessage() for r in records]
    assert lines.count("Error: CaptureError: No frame in 2.0 s.") == 1
    assert lines[1] == "The last message repeated 9 times."
    assert len(lines) == 3 and lines[2].startswith("Device opened:")
    assert [r.levelno for r in records] == [logging.WARNING, logging.WARNING, logging.INFO]
    caplog.clear()
    window._on_closed("DeviceNotFound: The scope is disconnected.")
    assert [(r.levelno, r.getMessage()) for r in caplog.records if r.name == "hantek6254"] == [
        (logging.WARNING, "Device closed: DeviceNotFound: The scope is disconnected.")]


def test_long_message_is_elided_and_does_not_widen_the_window(make_window):
    window = make_window()
    before = window.minimumSizeHint().width()
    text = "DeviceNotFound: " + "no scope found, check the cable and the driver " * 7
    assert len(text) > 300
    window.message_label.setText(text)
    QApplication.processEvents()
    assert window.minimumSizeHint().width() <= before
    label = window.message_label
    assert label.text() == text and label.toolTip() == text
    label.resize(200, label.height())
    shown = label.displayed_text()
    assert shown.endswith("…") and len(shown) < len(text)
    assert not label.grab().isNull()   # paintEvent runs


def test_cal_label_with_the_simulated_device(make_window):
    window = make_window()
    assert window.cal_label.text() == "Cal: - - -"
    tip = window.cal_label.toolTip()
    assert "Zero trim: no file" in tip and "Generator trim: no" in tip


def test_cal_label_shows_the_volts_file_of_the_device(make_window, tmp_path):
    from hantek6254.device.calibration import VoltsCal

    probe = fake_usb_scope()
    probe.open()
    device_id = probe.device_id
    probe.close()
    path = tmp_path / "volts-cal.json"
    cal = VoltsCal(device=device_id)
    cal.set(0, 1.0, 1.02)
    cal.save(path)
    window = make_window(lambda: fake_usb_scope(volts_cal_path=path))
    assert wait_until(lambda: window.device_ready)
    assert window.cal_label.text() == "Cal: - - volts"
    tip = window.cal_label.toolTip()
    assert "Volts correction: in use (1 entries)" in tip and str(path) in tip
    assert f"Device: {device_id or 'unknown'}" in tip

    missing = tmp_path / "none.json"
    window = make_window(lambda: fake_usb_scope(volts_cal_path=missing))
    assert wait_until(lambda: window.device_ready)
    assert window.cal_label.text() == "Cal: - - -"
    assert f"Volts correction: no file, {missing}" in window.cal_label.toolTip()

    other = tmp_path / "other.json"
    VoltsCal({(0, 8): 1.02}, device="another scope").save(other)
    window = make_window(lambda: fake_usb_scope(volts_cal_path=other))
    assert wait_until(lambda: window.device_ready)
    assert window.cal_label.text() == "Cal: - - -"
    assert "Volts correction: not used (another scope or empty)" in window.cal_label.toolTip()
