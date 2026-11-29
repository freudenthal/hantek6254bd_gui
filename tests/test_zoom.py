"""Stage 115: zoom and scroll on the time axis. Offscreen, simulated device (I-03, I-04)."""

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest  # noqa: E402
import pyqtgraph as pg  # noqa: E402
from PyQt6.QtCore import QEvent, QPoint, QPointF, Qt  # noqa: E402
from PyQt6.QtGui import QMouseEvent, QWheelEvent  # noqa: E402
from PyQt6.QtWidgets import QApplication  # noqa: E402

from hantek6254.device.timing import RANGES  # noqa: E402
from hantek6254.gui.controls import TIMEBASES  # noqa: E402
from hantek6254.gui.view import (  # noqa: E402
    MIN_SAMPLES, axis_label, format_tick, tick_step, view_limits, view_ticks, window_range,
    zoom_factor,
)

from test_gui import make_window, qapp, single, wait_until  # noqa: E402,F401

LEFT = Qt.MouseButton.LeftButton
NO_BUTTON = Qt.MouseButton.NoButton
NO_KEY = Qt.KeyboardModifier.NoModifier


# Pure functions

def test_window_and_limits():
    assert window_range(1e-3, 0.5e-3) == pytest.approx((-1.5e-3, 3.5e-3))
    window = (-250e-9, 250e-9)
    assert view_limits(window, None, 1e9) == pytest.approx((-250e-9, 250e-9, 20e-9))
    assert view_limits(window, (-32.768e-6, 32.767e-6), 1e9) == \
        pytest.approx((-32.768e-6, 32.767e-6, 20e-9))
    assert view_limits(window, (-100e-9, 100e-9), 1e9)[:2] == pytest.approx(window)
    assert view_limits((0.0, 10e-9), None, 1e9)[2] == pytest.approx(10e-9)   # not > range
    assert MIN_SAMPLES == 20


def test_zoom_factor_ticks_and_label():
    window = (-2.5e-3, 2.5e-3)
    assert zoom_factor(window, (-0.625e-3, 0.625e-3)) == pytest.approx(4.0)
    assert tick_step(5e-3) == pytest.approx(0.5e-3)
    assert tick_step(1.25e-3) == pytest.approx(0.2e-3)
    assert tick_step(3e-6) == pytest.approx(0.5e-6)
    ticks = view_ticks(window, window, 0.5e-3)
    assert len(ticks) == 11 and ticks[0] == (pytest.approx(-2.5e-3), "-2.5 ms")
    ticks = view_ticks(window, (-0.625e-3, 0.625e-3), 0.5e-3)
    assert [t for t, _ in ticks] == pytest.approx([-0.6e-3, -0.4e-3, -0.2e-3, 0.0, 0.2e-3,
                                                   0.4e-3, 0.6e-3])
    assert [text for _, text in ticks][2:5] == ["-200 µs", "0 µs", "200 µs"]
    # Far from 0 with a small step: enough decimals.
    ticks = view_ticks(window, (30.0e-6, 30.02e-6), 0.5e-3)
    assert ticks[0][1] == "30.000 µs" and ticks[1][1] == "30.002 µs"
    assert format_tick(-1e-12, 1e-9, 1e-9, "ns") == "0 ns"
    assert axis_label(0.5e-3, window, window) == "Time (500 µs/div)"
    assert axis_label(0.5e-3, window, (-0.625e-3, 0.625e-3)) == \
        "Time (500 µs/div, zoom ×4.0, 200 µs/tick)"
    assert "zoom ×0.25" in axis_label(0.5e-3, window, (-10e-3, 10e-3))


# Window

def x_range(window):
    return window.view_range()


def plot_point(window, t, volts_div=0.0):
    """The viewport position of a plot point."""
    box = window.plot.getViewBox()
    scene = box.mapViewToScene(QPointF(t, volts_div))
    return window.plot.mapFromScene(scene)


def wheel(window, t, steps):
    """Mouse wheel at time t: steps > 0 zooms in."""
    pos = QPointF(plot_point(window, t))
    event = QWheelEvent(pos, QPointF(window.plot.mapToGlobal(pos.toPoint())), QPoint(0, 0),
                        QPoint(0, 120 * steps), NO_BUTTON, NO_KEY, Qt.ScrollPhase.NoScrollPhase,
                        False)
    QApplication.sendEvent(window.plot.viewport(), event)
    QApplication.processEvents()


def drag(window, start, end):
    """Left drag from start to end (viewport points) in small steps."""
    viewport = window.plot.viewport()

    def send(kind, pos, button, buttons):
        posf = QPointF(pos)
        QApplication.sendEvent(viewport, QMouseEvent(
            kind, posf, QPointF(viewport.mapToGlobal(pos)), button, buttons, NO_KEY))

    send(QEvent.Type.MouseButtonPress, start, LEFT, LEFT)
    for i in range(1, 11):
        pos = start + (end - start) * (i / 10)
        send(QEvent.Type.MouseMove, pos, NO_BUTTON, LEFT)
    send(QEvent.Type.MouseButtonRelease, end, LEFT, NO_BUTTON)
    QApplication.processEvents()


def double_click(window, t):
    viewport = window.plot.viewport()
    pos = plot_point(window, t, -3.0)
    posf = QPointF(pos)
    for kind in (QEvent.Type.MouseButtonPress, QEvent.Type.MouseButtonRelease,
                 QEvent.Type.MouseButtonDblClick, QEvent.Type.MouseButtonRelease):
        buttons = NO_BUTTON if kind == QEvent.Type.MouseButtonRelease else LEFT
        QApplication.sendEvent(viewport, QMouseEvent(
            kind, posf, QPointF(viewport.mapToGlobal(pos)), LEFT, buttons, NO_KEY))
    QApplication.processEvents()


@pytest.fixture
def long_record(make_window):
    """CH1 only, 50 ns/div, depth 65536: 1 GSa/s, the record is 65.5 µs, the screen 500 ns.
    The test events come faster than the pyqtgraph mouse rate limit, so the limit is off."""
    old = pg.getConfigOption("mouseRateLimit")
    pg.setConfigOption("mouseRateLimit", -1)
    window = make_window()
    window.resize(1400, 760)
    window.show()
    for ch in (1, 2, 3):
        window.controls.channel_boxes[ch].setChecked(False)
    window.controls.timebase_box.setCurrentIndex(TIMEBASES.index(50e-9))
    window.controls.depth_box.setCurrentIndex(window.controls.depth_box.count() - 1)
    assert window.settings.depth == 65536 and window.settings.rate == 1e9
    assert wait_until(lambda: window.worker.settings.depth == 65536)
    single(window)
    QApplication.processEvents()
    yield window
    pg.setConfigOption("mouseRateLimit", old)


def test_wheel_zooms_time_axis_around_pointer(long_record):
    window = long_record
    assert x_range(window) == pytest.approx((-250e-9, 250e-9))
    y_before = window.plot.getViewBox().viewRange()[1]
    wheel(window, 100e-9, -3)   # zoom out
    low, high = x_range(window)
    assert high - low > 500e-9
    assert (100e-9 - low) / (high - low) == pytest.approx(0.7, abs=0.01)   # pointer stays
    assert window.plot.getViewBox().viewRange()[1] == pytest.approx(y_before)
    assert "zoom ×0." in window.plot.getAxis("bottom").labelText
    for _ in range(40):
        wheel(window, 0.0, -5)
    record = window.capture.wave.time
    assert x_range(window) == pytest.approx((record[0], record[-1]), rel=1e-6)   # all of it
    for _ in range(60):
        wheel(window, 0.0, 5)
    low, high = x_range(window)
    assert high - low == pytest.approx(MIN_SAMPLES * 1e-9, rel=1e-3)   # 20 samples


def test_drag_scrolls_and_stops_at_record_end(long_record):
    window = long_record
    drag(window, plot_point(window, 100e-9, -3.0), plot_point(window, -100e-9, -3.0))
    assert x_range(window) == pytest.approx((-50e-9, 450e-9), abs=5e-9)
    assert window.plot.getViewBox().viewRange()[1] == pytest.approx([-5, 5])
    for _ in range(200):
        low, high = x_range(window)
        drag(window, plot_point(window, low + 0.9 * (high - low), -3.0),
             plot_point(window, low + 0.1 * (high - low), -3.0))
    end = window.capture.wave.time[-1]
    assert x_range(window)[1] == pytest.approx(end, rel=1e-6)


def test_line_drag_moves_line_not_view(long_record):
    window = long_record
    window.cursors.mode_box.setCurrentText("Time")
    t1 = window.cursors.time_values()[0]
    drag(window, plot_point(window, t1, -3.0), plot_point(window, t1 + 50e-9, -3.0))
    assert x_range(window) == pytest.approx((-250e-9, 250e-9))
    assert window.cursors.time_values()[0] == pytest.approx(t1 + 50e-9, abs=5e-9)
    level = window.level_line.value()
    drag(window, plot_point(window, 150e-9, level), plot_point(window, 150e-9, level - 1.0))
    assert x_range(window) == pytest.approx((-250e-9, 250e-9))
    assert window.controls.level_volts == pytest.approx(level - 1.0, abs=0.1)


def test_reset_by_double_click_button_and_timebase(long_record):
    window = long_record
    wheel(window, 0.0, -3)
    double_click(window, 0.0)
    assert x_range(window) == pytest.approx((-250e-9, 250e-9))
    wheel(window, 0.0, 3)
    window.reset_zoom_button.click()
    assert x_range(window) == pytest.approx((-250e-9, 250e-9))
    assert window.plot.getAxis("bottom").labelText == "Time (50 ns/div)"
    wheel(window, 0.0, -3)
    window.controls.timebase_box.setCurrentIndex(TIMEBASES.index(100e-9))
    assert x_range(window) == pytest.approx((-500e-9, 500e-9))
    wheel(window, 0.0, -3)
    window.controls.position_box.setValue(1.0)
    assert x_range(window) == pytest.approx((-400e-9, 600e-9))


def test_zoom_stays_at_volts_change_and_live_frames(long_record):
    window = long_record
    wheel(window, 0.0, -3)
    zoomed = x_range(window)
    window.controls.range_boxes[0].setCurrentIndex(RANGES.index(0.5))
    assert x_range(window) == pytest.approx(zoomed)
    window.run_button.click()
    count = window.frame_count
    assert wait_until(lambda: window.frame_count >= count + 3)
    window.stop_button.click()
    assert wait_until(lambda: window.state == "Stopped")
    assert x_range(window) == pytest.approx(zoomed)


def test_ticks_follow_zoom_and_cursors_stay(long_record):
    window = long_record
    window.cursors.mode_box.setCurrentText("Time")
    t1, t2 = window.cursors.time_values()
    wheel(window, t1, 4)   # zoom in on t1: t2 leaves the view, the pair stays
    low, high = x_range(window)
    assert low <= t1 <= high and not low <= t2 <= high
    assert window.cursors.time_values() == pytest.approx((t1, t2))
    ticks = window.plot.getAxis("bottom")._tickLevels[0]
    step = tick_step(high - low)
    assert all(low - 1e-15 <= t <= high + 1e-15 for t, _ in ticks)
    assert ticks[1][0] - ticks[0][0] == pytest.approx(step)
    window.reset_zoom_button.click()
    drag(window, plot_point(window, 200e-9, -3.0), plot_point(window, -200e-9, -3.0))
    drag(window, plot_point(window, 200e-9, -3.0), plot_point(window, -200e-9, -3.0))
    low, high = x_range(window)
    assert not any(low <= t <= high for t in (t1, t2))
    assert all(low <= t <= high for t in window.cursors.time_values())   # moved into the view


def test_replay_resets_zoom(long_record, tmp_path, monkeypatch):
    window = long_record
    path = tmp_path / "long.hk6254"
    assert window.save_record(path)
    wheel(window, 0.0, -3)
    assert window.open_record(path)
    assert x_range(window) == pytest.approx((-250e-9, 250e-9))
    wheel(window, 0.0, -20)
    assert x_range(window)[1] == pytest.approx(window.capture.wave.time[-1], rel=1e-6)
