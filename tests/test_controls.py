"""Timebase and trigger level functions, and the control panel."""

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest  # noqa: E402
from PyQt6.QtWidgets import QApplication  # noqa: E402

from hantek6254.device import Scope, Settings  # noqa: E402
from hantek6254.device.timing import CLOCK, max_rate  # noqa: E402
from hantek6254.gui.controls import (  # noqa: E402
    DEPTH, TIMEBASES, ControlPanel, format_rate, format_seconds, format_si, format_volts,
    timebase_rate, trigger_code,
)


@pytest.fixture(scope="module")
def qapp():
    return QApplication.instance() or QApplication([])


def test_timebases_are_1_2_5_from_5_ns_to_100_ms():
    assert len(TIMEBASES) == 23
    assert TIMEBASES[0] == pytest.approx(5e-9) and TIMEBASES[-1] == pytest.approx(0.1)
    assert TIMEBASES[1:4] == pytest.approx((10e-9, 20e-9, 50e-9))


@pytest.mark.parametrize("lanes", [1, 2, 4])
def test_timebase_rate_fills_screen_and_is_valid(lanes):
    channels = {1: (0,), 2: (0, 1), 4: (0, 1, 2, 3)}[lanes]
    for tdiv in TIMEBASES:
        rate = timebase_rate(tdiv, lanes)
        assert rate <= max_rate(lanes)
        if rate < max_rate(lanes):
            assert DEPTH / rate >= 10 * tdiv * (1 - 1e-9)   # the record fills 10 divisions
        _, actual, _, _ = Scope.validate(Settings(rate=rate, depth=DEPTH, channels=channels))
        assert actual == pytest.approx(rate)


def test_timebase_rate_examples():
    assert timebase_rate(0.5e-3, 4) == pytest.approx(CLOCK / 153)
    assert timebase_rate(1e-3, 4) == pytest.approx(CLOCK / 306)   # 305.2 rounded up
    assert timebase_rate(10e-9, 4) == 250e6          # maximum with 4 channels
    assert timebase_rate(5e-9, 1) == 1e9             # maximum with 1 channel
    assert timebase_rate(1e-6, 1) == 250e6           # 409.6 MSa/s needed, 250 is the next lower
    assert timebase_rate(5e-6, 4) == 50e6            # divider 2 is 125 MHz / 2.5


def test_trigger_code():
    assert trigger_code(1.0, 1.0) == 153
    assert trigger_code(-2.0, 1.0) == 78
    assert trigger_code(10.0, 1.0, 10.0) == 153
    assert trigger_code(100.0, 1.0) == 255 and trigger_code(-100.0, 1.0) == 0


def test_format():
    assert format_volts(0.002) == "2 mV" and format_volts(10.0) == "10 V"
    assert format_seconds(5e-9) == "5 ns" and format_seconds(2e-6) == "2 µs"
    assert format_seconds(0.5e-3) == "500 µs" and format_seconds(0.1) == "100 ms"
    assert format_seconds(-2.5e-3) == "-2.5 ms" and format_seconds(0) == "0 s"
    assert format_rate(CLOCK / 153) == "817 kSa/s" and format_rate(1e9) == "1 GSa/s"


def test_timebase_rate_with_depth_and_position():
    assert timebase_rate(0.5e-3, 4, 16384) == pytest.approx(CLOCK / 39)   # 3.2768 MSa/s
    # Position 5 div: the record must cover 20 divisions, so the rate is about half.
    assert timebase_rate(0.5e-3, 4, 4096, 5.0) == pytest.approx(CLOCK / 306)
    assert timebase_rate(0.5e-3, 4, 4096, -5.0) == timebase_rate(0.5e-3, 4, 4096, 5.0)
    assert timebase_rate(10e-9, 4, 16384, 50.0) == 250e6


def test_format_si():
    assert format_si(1234.5, "Hz") == "1.234 kHz" and format_si(-0.0125, "V") == "-12.5 mV"
    assert format_si(0, "V") == "0 V" and format_si(None, "Hz") == "—"
    assert format_si(2.5e-6, "s") == "2.5 µs" and format_si(1e-13, "s") == "0.1 ps"


def test_depth_and_position_in_panel(qapp):
    panel = ControlPanel(Settings(channels=(0, 1, 2, 3)))
    assert [panel.depth_box.itemText(i) for i in range(panel.depth_box.count())] == \
        ["4096 points", "8192 points", "16384 points"]
    seen = []
    panel.changed.connect(lambda s, t, p: seen.append(s))
    panel.depth_box.setCurrentIndex(2)
    assert seen[-1].depth == 16384 and seen[-1].rate == pytest.approx(CLOCK / 39)
    panel.channel_boxes[3].setChecked(False)    # 3 channels still use 4 lanes
    assert seen[-1].depth == 16384
    panel.channel_boxes[2].setChecked(False)    # 2 lanes: up to 32768
    assert panel.depth_box.count() == 4
    panel.depth_box.setCurrentIndex(3)
    panel.channel_boxes[2].setChecked(True)     # 4 lanes again: 32768 does not fit
    assert seen[-1].depth == 16384 and panel.depth_box.currentText() == "16384 points"
    panel.position_box.setValue(2.5)
    assert panel.position == 2.5 and panel.center_time() == pytest.approx(1.25e-3)
    assert seen[-1].rate == timebase_rate(0.5e-3, 4, 16384, 2.5)


def test_vertical_position_is_view_only(qapp):
    panel = ControlPanel(Settings())
    changes, views = [], []
    panel.changed.connect(lambda *a: changes.append(a))
    panel.view_changed.connect(lambda: views.append(1))
    panel.offset_boxes[1].setValue(-1.5)
    assert panel.offsets == [0.0, -1.5, 0.0, 0.0] and views and not changes


def test_set_values_shows_record_settings(qapp):
    panel = ControlPanel(Settings())
    seen = []
    panel.changed.connect(lambda s, t, p: seen.append((s, t, p)))
    panel.position_box.setValue(3.0)
    panel.set_values(Settings(ranges=(0.1, 0.2, 0.5, 0.5), coupling=("DC", "AC", "DC", "DC"),
                              depth=8192, channels=(0, 1)), 0.0002, 1, True, 0.11,
                     (1, 100, 1, 1))
    settings, trigger, probes = seen[-1]
    assert len(seen) == 2 and settings.channels == (0, 1) and settings.depth == 8192
    assert panel.timebase == pytest.approx(0.2e-3) and panel.position == 0.0
    assert trigger.source == 1 and trigger.falling and probes == (1.0, 100.0, 1.0, 1.0)
    assert panel.probe_boxes[1].currentText() == "×100"
    assert panel.level_volts == pytest.approx(0.11)
    assert trigger.level == pytest.approx(trigger_code(0.11, 0.2, 100))
