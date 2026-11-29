"""Timebase and trigger level functions of the control panel."""

import pytest

from hantek6254.device import Scope, Settings
from hantek6254.device.timing import CLOCK, max_rate
from hantek6254.gui.controls import (
    DEPTH, TIMEBASES, format_rate, format_seconds, format_volts, timebase_rate, trigger_code,
)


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
