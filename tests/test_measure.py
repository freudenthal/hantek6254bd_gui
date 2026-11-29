import numpy as np
import pytest

from hantek6254.analysis import frequency, measure

RATE = 1e6


def t(n=4096, rate=RATE):
    return np.arange(n) / rate


def test_square_wave():
    v = np.where((t(4000) * 1000) % 1 < 0.5, 2.0, 0.0)   # whole periods
    m = measure(v, RATE)
    assert m.peak_to_peak == pytest.approx(2.0)
    assert m.maximum == 2.0 and m.minimum == 0.0
    assert m.mean == pytest.approx(1.0, rel=0.01)
    assert m.rms == pytest.approx(np.sqrt(2.0), rel=0.01)
    assert m.frequency == pytest.approx(1000.0, rel=0.005)
    assert m.period == pytest.approx(1e-3, rel=0.005)


def test_sine_with_offset_and_noise():
    rng = np.random.default_rng(1)
    v = 0.5 + 1.0 * np.sin(2 * np.pi * 2500 * t(4000)) + rng.normal(0, 0.02, 4000)
    m = measure(v, RATE)
    assert m.mean == pytest.approx(0.5, abs=0.01)
    assert m.rms == pytest.approx(np.sqrt(0.25 + 0.5), rel=0.01)
    assert m.frequency == pytest.approx(2500.0, rel=0.005)   # noise does not add crossings


def test_frequency_with_fractional_period():
    v = np.sin(2 * np.pi * 1234.5 * t(16384))
    assert frequency(v, RATE) == pytest.approx(1234.5, rel=0.001)


def test_dc_and_slow_signal_have_no_frequency():
    assert measure(np.full(4096, 0.3), RATE).frequency is None
    assert measure(np.full(4096, 0.3), RATE).period is None
    v = np.sin(2 * np.pi * 100 * t())   # 0.41 period in the record
    assert measure(v, RATE).frequency is None


def test_small_signal_below_resolution_has_no_frequency():
    v = 0.01 * np.sin(2 * np.pi * 2500 * t())
    assert measure(v, RATE, resolution=0.08).frequency is None
    assert measure(v, RATE).frequency == pytest.approx(2500.0, rel=0.005)


def test_clipped_flag_and_empty_record():
    assert measure([0.0, 1.0], RATE, clipped=True).clipped
    with pytest.raises(ValueError):
        measure([], RATE)
