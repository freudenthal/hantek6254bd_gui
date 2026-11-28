"""Timing rule tests. Expected values are worked out by hand from the upstream formulas."""

import pytest

from hantek6254.device.timing import (
    capture_window,
    depths_for,
    lane_count,
    max_rate,
    sampling_clock,
)


def test_lane_count():
    assert [lane_count(c) for c in [(0,), (0, 1), (0, 1, 2), (0, 1, 2, 3)]] == [1, 2, 4, 4]


def test_depths_fit_memory():
    assert depths_for(1) == (4096, 8192, 16384, 32768, 65536)
    assert depths_for(2) == (4096, 8192, 16384, 32768)
    assert depths_for(4) == (4096, 8192, 16384)


@pytest.mark.parametrize("requested, lanes, expected", [
    (1_000_000, 4, (1_000_000.0, 125, 1)),
    (125_000_000, 1, (125_000_000.0, 1, 1)),
    (50_000_000, 4, (50_000_000.0, 2, 1)),     # divider 2 is divide by 2.5
    (62_500_000, 4, (50_000_000.0, 2, 1)),     # 62.5 MSa/s is not possible
    (41_666_667, 2, (125_000_000 / 3, 3, 1)),
    (1_000_000_000, 1, (1_000_000_000.0, 1, 8)),
    (1_000_000_000, 2, (500_000_000.0, 1, 4)),
    (1_000_000_000, 4, (250_000_000.0, 1, 2)),
    (500_000_000, 2, (500_000_000.0, 1, 4)),
])
def test_sampling_clock(requested, lanes, expected):
    assert sampling_clock(requested, lanes) == expected


@pytest.mark.parametrize("requested, lanes", [(0, 4), (-1, 1), (1e6, 3), (1e6, 0)])
def test_sampling_clock_rejects(requested, lanes):
    with pytest.raises(ValueError):
        sampling_clock(requested, lanes)


def test_max_rate():
    assert [max_rate(n) for n in (1, 2, 4)] == [1e9, 5e8, 2.5e8]


def test_capture_window():
    # 1 MSa/s: 125 ticks per sample. half = 2048 * 125, margin = 1024 * 125.
    assert capture_window(4096, 4, 1e6) == (256000 + 128000 + 9228, 256000 + 128000)
    # Full memory: no margin after the trigger.
    assert capture_window(65536, 1, 1e9) == (4096 + 128 + 9228, 4096)
    assert capture_window(16384, 4, 1e6) == (1024000 + 128000 + 9228, 1024000)
