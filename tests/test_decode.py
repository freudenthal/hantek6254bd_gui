"""Volts and time conversion tests (references/hantek6254bd-mac.md section 53)."""

import numpy as np
import pytest

from hantek6254.acquisition import codes_to_volts, decode, time_axis, volts_to_code
from hantek6254.device import Frame, Settings


def frame(data, channels, ranges=(1.0, 0.2, 0.002, 10.0), rate=1e6, triggered=True, index=2):
    depth = len(data[0])
    settings = Settings(ranges=ranges, coupling=("DC",) * 4, rate=rate, depth=depth,
                        channels=channels)
    return Frame(tuple(data), channels, rate, depth, triggered, index if triggered else None,
                 0, settings)


def test_codes_to_volts_by_hand():
    # 25 codes per division, code 128 = 0 V.
    assert codes_to_volts(bytes([128, 153, 103, 0, 255]), 1.0).tolist() == \
        [0.0, 1.0, -1.0, -5.12, 5.08]
    assert codes_to_volts([178], 0.2, probe=10).tolist() == pytest.approx([4.0])
    assert codes_to_volts(np.array([129], dtype=np.uint8), 0.002)[0] == pytest.approx(0.00008)


def test_volts_to_code_inverts():
    assert volts_to_code(1.0, 1.0) == 153
    assert volts_to_code(0.1, 0.2) == 140.5
    assert volts_to_code(4.0, 0.2, probe=10) == 178


def test_time_axis_with_and_without_trigger():
    f = frame([bytes(4)], (0,), rate=2.0, index=1)
    assert time_axis(f).tolist() == [-0.5, 0.0, 0.5, 1.0]
    f = frame([bytes(4)], (0,), rate=2.0, triggered=False)
    assert time_axis(f).tolist() == [-1.0, -0.5, 0.0, 0.5]   # origin depth // 2


def test_decode_uses_each_channel_range_and_probe():
    f = frame([bytes([128, 153]), bytes([128, 103])], (1, 3))
    w = decode(f, probes=(1, 10, 1, 1))
    assert w.channels == (1, 3)
    assert w.volts[0].tolist() == pytest.approx([0.0, 2.0])     # 0.2 V/div x10
    assert w.volts[1].tolist() == pytest.approx([0.0, -10.0])   # 10 V/div
    assert w.triggered and w.rate == 1e6 and w.time.tolist() == [-2e-6, -1e-6]


def test_decode_clipped_flag():
    f = frame([bytes([1, 254]), bytes([0, 128]), bytes([128, 255])], (0, 1, 2))
    assert decode(f).clipped == (False, True, True)


def test_decode_clipped_at_the_frame_clip_codes():
    f = frame([bytes([4, 251]), bytes([3, 128]), bytes([128, 252])], (0, 1, 2))
    assert decode(f).clipped == (False, False, False)   # (0, 255): not at a limit
    limits = ((4, 251), (3, 252), (3, 252), (0, 255))
    f = Frame(f.data, f.channels, f.rate, f.depth, f.triggered, f.trigger_index, 0,
              f.settings, clip_codes=limits)
    assert decode(f).clipped == (True, True, True)
