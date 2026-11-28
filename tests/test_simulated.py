"""Simulated device tests. The simulator must follow the same rules as the scope."""

import inspect

import numpy as np
import pytest

from hantek6254.acquisition import (
    ScopeDevice, SimulatedScope, constant, decode, sine, square, triangle, volts_to_code,
)
from hantek6254.device import CaptureError, Scope, Settings, SettingsError, Trigger

INTERFACE = ("open", "close", "__enter__", "__exit__", "apply", "arm", "poll", "capture",
             "read_frozen", "validate")


class Clock:
    def __init__(self):
        self.now = 0.0

    def sleep(self, seconds):
        self.now += seconds

    def __call__(self):
        return self.now


def sim(signals=None, seed=0, noise=0.0):
    clock = Clock()
    s = SimulatedScope(signals, seed=seed, noise_codes=noise, sleep=clock.sleep, clock=clock)
    s.open()
    return s


def settings(**kw):
    base = dict(ranges=(1.0,) * 4, coupling=("DC",) * 4, rate=500_000, depth=4096,
                channels=(0, 1))
    base.update(kw)
    return Settings(**base)


def test_both_devices_meet_the_interface():
    s = sim()
    assert isinstance(s, ScopeDevice)
    assert isinstance(Scope(transport=object()), ScopeDevice)
    for name in INTERFACE:
        sim_sig = inspect.signature(getattr(SimulatedScope, name))
        real_sig = inspect.signature(getattr(Scope, name))
        assert sim_sig.parameters == real_sig.parameters, name


def test_same_settings_rules_and_rate():
    s = sim()
    assert s.apply(settings(rate=62_500_000, channels=(0, 1, 2, 3), depth=16384)) == 50e6
    for bad in (settings(depth=65536), settings(channels=()), settings(ranges=(0.3,) * 4),
                settings(coupling=("GND",) * 4)):
        with pytest.raises(SettingsError):
            s.apply(bad)


def test_needs_open_apply_and_arm():
    s = SimulatedScope()
    with pytest.raises(CaptureError):
        s.apply(settings())
    s.open()
    with pytest.raises(CaptureError):
        s.arm(Trigger())
    s.apply(settings())
    with pytest.raises(CaptureError):
        s.poll()
    with pytest.raises(SettingsError):
        s.arm(Trigger(source=2))


@pytest.mark.parametrize("channels, depth", [((0,), 65536), ((0, 1), 32768),
                                             ((0, 1, 2), 16384), ((0, 1, 2, 3), 4096)])
def test_frame_shape(channels, depth):
    s = sim()
    s.apply(settings(channels=channels, depth=depth))
    f = s.capture(Trigger(auto=True))
    assert f.channels == channels and len(f.data) == len(channels)
    assert all(len(d) == depth for d in f.data)
    assert s.read_frozen(f.start_address) == f.data


@pytest.mark.parametrize("falling", [False, True])
def test_trigger_index_is_on_the_edge(falling):
    s = sim(noise=0.3)
    s.apply(settings())
    level = volts_to_code(1.0, 1.0)
    for _ in range(5):
        f = s.capture(Trigger(source=0, falling=falling, level=level, auto=False))
        codes = np.frombuffer(f.data[0], dtype=np.uint8).astype(int)
        i = f.trigger_index
        assert f.triggered and i == 4096 // 2
        if falling:
            assert codes[i - 1] > level >= codes[i]
        else:
            assert codes[i - 1] < level <= codes[i]


def test_default_signals_decode_to_expected_volts():
    s = sim()
    s.apply(settings(channels=(0, 1, 2, 3), depth=8192, rate=1_000_000))
    w = decode(s.capture(Trigger(source=0, level=volts_to_code(1.0, 1.0), auto=False)))
    ch1, ch2, ch3, ch4 = w.volts
    assert ch1.min() == pytest.approx(0.0) and ch1.max() == pytest.approx(2.0)
    assert ch2.max() == pytest.approx(1.0, abs=0.04) and ch2.min() == pytest.approx(-1.0, abs=0.04)
    assert ch3.max() == pytest.approx(0.5, abs=0.04) and ch3.min() == pytest.approx(-0.5, abs=0.04)
    assert np.all(ch4 == 0.0)
    # 1 kHz at 1 MSa/s: the rising edges are 1000 samples apart.
    edges = np.flatnonzero(np.diff((ch1 > 1.0).astype(int)) == 1)
    assert set(np.diff(edges)) <= {999, 1000, 1001}


def test_auto_without_edge_and_normal_timeout():
    s = sim([constant(0.0)] * 4)
    s.apply(settings())
    f = s.capture(Trigger(level=200, auto=True))
    assert not f.triggered and f.trigger_index is None
    with pytest.raises(CaptureError, match="No frame"):
        s.capture(Trigger(level=200, auto=False), timeout=0.1)


def test_ac_coupling_removes_offset():
    s = sim([square(1.0, 3.0, 1000.0)] * 4)
    s.apply(settings(coupling=("AC", "DC", "DC", "DC")))
    w = decode(s.capture(Trigger(auto=True)))
    assert abs(w.volts[0].mean()) < 0.1 and w.volts[1].mean() == pytest.approx(2.0, abs=0.1)


def test_clipping():
    s = sim([sine(3.0, 1000.0)] * 4)
    s.apply(settings(ranges=(0.2, 1.0, 1.0, 1.0)))
    w = decode(s.capture(Trigger(auto=True)))
    raw = np.frombuffer(s.read_frozen(s._last.start_address)[0], dtype=np.uint8)
    assert raw.min() == 0 and raw.max() == 255
    assert w.clipped == (True, False)


def test_same_seed_gives_same_frames():
    frames = []
    for _ in range(2):
        s = sim(seed=7, noise=0.3)
        s.apply(settings())
        frames.append([s.capture(Trigger(auto=True)).data for _ in range(3)])
    assert frames[0] == frames[1]
    s = sim(seed=8, noise=0.3)
    s.apply(settings())
    assert s.capture(Trigger(auto=True)).data != frames[0][0]


def test_triangle_shape():
    t = np.array([0.0, 0.25e-3, 0.5e-3, 0.75e-3])
    assert triangle(1.0, 1000.0)(t).tolist() == pytest.approx([0.0, 1.0, 0.0, -1.0])
